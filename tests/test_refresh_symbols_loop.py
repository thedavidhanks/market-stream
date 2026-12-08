"""Tests for the symbol refresh loops in main.py.

The loops run forever in production. Each test replaces asyncio.sleep, as seen
by main.py, with a fake that returns at once and stops the loop after a fixed
number of cycles. Every test also runs under a wall-clock timeout, so no test
can hang. No test opens a database connection or a websocket.
"""

import asyncio
import faulthandler
import inspect
import threading
import types
from unittest.mock import MagicMock

import psycopg
import pytest

import main

TIMEOUT_SEC = 5
WATCHDOG_SEC = 30


@pytest.fixture(autouse=True)
def watchdog():
    """Kill the test process if any single test runs longer than WATCHDOG_SEC."""
    faulthandler.dump_traceback_later(WATCHDOG_SEC, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


class StopLoop(BaseException):
    """Raised by the fake sleep to end the loop after the allowed cycles.

    It derives from BaseException so that an over-broad except clause in the
    code under test cannot swallow it and spin forever.
    """


class Harness:
    """Patch main's asyncio, logger, and update_sub, and record what happens."""

    def __init__(self, monkeypatch, cycles):
        self.cycles = cycles
        self.sleep_calls = []
        self.to_thread_calls = []
        self.update_sub_calls = []
        self.logger = MagicMock()

        real_asyncio = asyncio

        async def fake_sleep(delay, *args, **kwargs):
            self.sleep_calls.append(delay)
            if len(self.sleep_calls) > self.cycles:
                raise StopLoop()
            await real_asyncio.sleep(0)

        async def spy_to_thread(func, *args, **kwargs):
            self.to_thread_calls.append(func)
            return await real_asyncio.to_thread(func, *args, **kwargs)

        proxy = types.SimpleNamespace(
            **{n: getattr(real_asyncio, n) for n in dir(real_asyncio) if not n.startswith("__")}
        )
        proxy.sleep = fake_sleep
        proxy.to_thread = spy_to_thread
        monkeypatch.setattr(main, "asyncio", proxy)
        monkeypatch.setattr(main, "logger", self.logger)
        monkeypatch.setattr(
            main,
            "update_sub",
            lambda client, new, old: self.update_sub_calls.append((client, new, old)),
        )

    def run(self, coro):
        """Run coro until the fake sleep stops it. Return normally only on StopLoop."""

        async def bounded():
            await asyncio.wait_for(coro, TIMEOUT_SEC)

        with pytest.raises(StopLoop):
            asyncio.run(bounded())

    def info_messages(self):
        return [c.args[0] for c in self.logger.info.call_args_list]

    def error_messages(self):
        calls = self.logger.exception.call_args_list + self.logger.error.call_args_list
        return [c.args[0] for c in calls]


def scripted_lookup(results):
    """Return a sync lookup that yields each result in turn, raising exceptions."""
    script = list(results)
    calls = {"n": 0, "threads": []}

    def lookup():
        calls["threads"].append(threading.get_ident())
        item = script[calls["n"]]
        calls["n"] += 1
        if isinstance(item, BaseException):
            raise item
        return item

    lookup.calls = calls
    return lookup


WRAPPERS = [
    pytest.param(
        main.update_symbols, "get_stocks_to_track", "update_symbols", "stocks", id="stocks"
    ),
    pytest.param(
        main.update_crypto_symbols,
        "get_crypto_to_track",
        "update_crypto_symbols",
        "crypto",
        id="crypto",
    ),
]


# Requirement 6: names and signatures.


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_wrapper_signature_is_unchanged(wrapper, lookup_name, name, kind):
    assert wrapper.__name__ == name
    assert inspect.iscoroutinefunction(wrapper)
    params = list(inspect.signature(wrapper).parameters.values())
    assert [p.name for p in params] == ["wss_client", "symbols_to_track"]
    assert params[1].default == ()


# Requirement 1: each wrapper uses its own lookup every CHECK_FREQUENCY seconds.


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_wrapper_calls_its_lookup_each_cycle_after_sleeping(
    monkeypatch, wrapper, lookup_name, name, kind
):
    h = Harness(monkeypatch, cycles=3)
    lookup = scripted_lookup([("A",)] * 3)
    monkeypatch.setattr(main, lookup_name, lookup)
    other = "get_crypto_to_track" if lookup_name == "get_stocks_to_track" else "get_stocks_to_track"
    monkeypatch.setattr(main, other, MagicMock(side_effect=AssertionError("wrong lookup used")))

    h.run(wrapper("client", ("A",)))

    assert lookup.calls["n"] == 3
    assert h.sleep_calls == [main.CHECK_FREQUENCY] * 4


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_wrapper_default_symbols_is_empty(monkeypatch, wrapper, lookup_name, name, kind):
    h = Harness(monkeypatch, cycles=1)
    monkeypatch.setattr(main, lookup_name, scripted_lookup([("A",)]))

    h.run(wrapper("client"))

    assert h.update_sub_calls == [("client", ("A",), set())]


# Requirement 2: the lookup runs through asyncio.to_thread in a worker thread.


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_lookup_runs_through_to_thread_off_the_loop_thread(
    monkeypatch, wrapper, lookup_name, name, kind
):
    h = Harness(monkeypatch, cycles=2)
    lookup = scripted_lookup([("A",), ("A",)])
    monkeypatch.setattr(main, lookup_name, lookup)

    h.run(wrapper("client", ("A",)))

    assert h.to_thread_calls == [lookup, lookup]
    assert lookup.calls["threads"]
    assert threading.get_ident() not in lookup.calls["threads"]


def test_slow_lookup_does_not_block_event_loop(monkeypatch):
    """Another coroutine keeps running while the lookup is blocked."""
    h = Harness(monkeypatch, cycles=1)
    release = threading.Event()
    ticks = []

    def blocking_lookup():
        assert release.wait(TIMEOUT_SEC), "lookup was never released"
        return ("A",)

    monkeypatch.setattr(main, "get_stocks_to_track", blocking_lookup)

    async def ticker():
        real_sleep = asyncio.sleep  # the real module, not main's proxy
        for _ in range(5):
            ticks.append(1)
            await real_sleep(0.01)
        release.set()

    async def scenario():
        await asyncio.gather(main.update_symbols("client", ("A",)), ticker())

    h.run(scenario())
    assert len(ticks) == 5


# Requirement 5: change detection and update_sub arguments.


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_changed_list_calls_update_sub_and_is_adopted(
    monkeypatch, wrapper, lookup_name, name, kind
):
    h = Harness(monkeypatch, cycles=3)
    monkeypatch.setattr(main, lookup_name, scripted_lookup([("A", "B"), ("A", "C"), ("C", "A")]))

    h.run(wrapper("client", ("A",)))

    # Cycle 1: A -> A,B. Cycle 2: A,B -> A,C (old set is the adopted list).
    # Cycle 3: same set, reordered.
    assert h.update_sub_calls == [
        ("client", ("A", "B"), {"A"}),
        ("client", ("A", "C"), {"A", "B"}),
    ]


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_reordered_list_does_not_call_update_sub(monkeypatch, wrapper, lookup_name, name, kind):
    h = Harness(monkeypatch, cycles=2)
    monkeypatch.setattr(main, lookup_name, scripted_lookup([("B", "A"), ["A", "B"]]))

    h.run(wrapper("client", ("A", "B")))

    assert h.update_sub_calls == []


def test_list_shrinking_to_empty_unsubscribes_old_symbols(monkeypatch):
    h = Harness(monkeypatch, cycles=1)
    monkeypatch.setattr(main, "get_crypto_to_track", scripted_lookup([()]))

    h.run(main.update_crypto_symbols("client", ("BTC/USD", "ETH/USD")))

    assert h.update_sub_calls == [("client", (), {"BTC/USD", "ETH/USD"})]


# Requirement 3: ordinary exceptions are logged, the list is kept, the loop continues.


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_failure_keeps_list_and_loop_continues(monkeypatch, wrapper, lookup_name, name, kind):
    h = Harness(monkeypatch, cycles=3)
    lookup = scripted_lookup(
        [
            psycopg.OperationalError("connection refused"),
            RuntimeError("boom"),
            ("A",),
        ]
    )
    monkeypatch.setattr(main, lookup_name, lookup)

    h.run(wrapper("client", ("A",)))

    assert lookup.calls["n"] == 3
    assert h.update_sub_calls == []  # the kept list equals the recovered one
    assert len(h.sleep_calls) == 4  # the loop slept again after each failure
    errors = h.error_messages()
    assert len(errors) == 2
    assert all(name in m for m in errors)


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_failure_then_change_compares_against_kept_list(
    monkeypatch, wrapper, lookup_name, name, kind
):
    h = Harness(monkeypatch, cycles=4)
    lookup = scripted_lookup(
        [
            ("A", "B"),
            psycopg.OperationalError("db down"),
            ("A", "B"),
            ("B",),
        ]
    )
    monkeypatch.setattr(main, lookup_name, lookup)

    h.run(wrapper("client", ("A",)))

    assert h.update_sub_calls == [
        ("client", ("A", "B"), {"A"}),
        ("client", ("B",), {"A", "B"}),
    ]


def test_failure_uses_logger_exception_with_traceback(monkeypatch):
    h = Harness(monkeypatch, cycles=1)
    monkeypatch.setattr(
        main, "get_stocks_to_track", scripted_lookup([psycopg.OperationalError("x")])
    )

    h.run(main.update_symbols("client", ("A",)))

    logged_with_trace = h.logger.exception.called or any(
        c.kwargs.get("exc_info") for c in h.logger.error.call_args_list
    )
    assert logged_with_trace


def test_repeated_failures_do_not_exit_loop(monkeypatch):
    h = Harness(monkeypatch, cycles=10)
    lookup = scripted_lookup([ValueError("bad")] * 10)
    monkeypatch.setattr(main, "get_crypto_to_track", lookup)

    h.run(main.update_crypto_symbols("client", ("BTC/USD",)))

    assert lookup.calls["n"] == 10
    assert len(h.sleep_calls) == 11


# Requirement 4: CancelledError propagates.


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_cancel_during_sleep_propagates(monkeypatch, wrapper, lookup_name, name, kind):
    Harness(monkeypatch, cycles=3)
    monkeypatch.setattr(main, lookup_name, scripted_lookup([("A",)] * 3))
    # Make the fake sleep actually wait so the task is parked in sleep when cancelled.
    real_sleep = asyncio.sleep

    async def parked_sleep(delay, *a, **k):
        await real_sleep(TIMEOUT_SEC)

    main.asyncio.sleep = parked_sleep

    async def scenario():
        task = asyncio.ensure_future(wrapper("client", ("A",)))
        await real_sleep(0.01)
        task.cancel()
        await asyncio.wait({task}, timeout=TIMEOUT_SEC)
        assert task.cancelled()

    asyncio.run(scenario())


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_cancel_during_lookup_propagates(monkeypatch, wrapper, lookup_name, name, kind):
    h = Harness(monkeypatch, cycles=3)
    started = threading.Event()
    release = threading.Event()

    def blocking_lookup():
        started.set()
        release.wait(TIMEOUT_SEC)
        return ("A",)

    monkeypatch.setattr(main, lookup_name, blocking_lookup)

    async def scenario():
        task = asyncio.ensure_future(wrapper("client", ("A",)))
        loop = asyncio.get_running_loop()
        assert await loop.run_in_executor(None, started.wait, TIMEOUT_SEC)
        task.cancel()
        # asyncio.wait does not cancel or block forever if the code swallows the cancel.
        await asyncio.wait({task}, timeout=1)
        outcome = task.cancelled()
        release.set()  # let a loop that swallowed the cancel run on and hit StopLoop
        if not outcome:
            await asyncio.wait({task}, timeout=TIMEOUT_SEC)
        return outcome

    try:
        cancelled = asyncio.run(scenario())
    except StopLoop:
        cancelled = False
    assert cancelled, "task kept running after cancel(); CancelledError was swallowed"
    assert h.error_messages() == []  # cancellation is not logged as a lookup failure


def test_cancelled_error_raised_by_lookup_propagates(monkeypatch):
    h = Harness(monkeypatch, cycles=5)
    monkeypatch.setattr(main, "get_stocks_to_track", scripted_lookup([asyncio.CancelledError()]))

    async def scenario():
        await asyncio.wait_for(main.update_symbols("client", ("A",)), TIMEOUT_SEC)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scenario())
    assert len(h.sleep_calls) == 1


# Requirement 7: log messages stay recognizable.


@pytest.mark.parametrize("wrapper, lookup_name, name, kind", WRAPPERS)
def test_log_messages(monkeypatch, wrapper, lookup_name, name, kind):
    h = Harness(monkeypatch, cycles=2)
    monkeypatch.setattr(main, lookup_name, scripted_lookup([("A", "B"), ("A", "B")]))

    h.run(wrapper("client", ("A",)))

    msgs = h.info_messages()
    assert f"{name}: sleeping for {main.CHECK_FREQUENCY} secs..." in msgs
    assert f"{name}: Updating {kind} to track...now tracking ('A', 'B')" in msgs
    assert f"{name}: No changes to {kind} to track" in msgs
