"""Tests for four stream fixes in main.py.

1. The crypto task raises when its stream thread ends, so the process exits.
2. A failing update_sub() is logged and retried instead of killing the service.
3. update_sub() runs in a worker thread with a timeout.
4. A stream thread does not start until its client has symbols.

The tests use real alpaca-py client objects that never connect, or small fakes.
run_wss_client is always replaced, so no test opens a websocket or a database
connection. Every test runs under a wall-clock timeout, so no test can hang.
"""

import asyncio
import faulthandler
import sys
import threading
import types
from unittest.mock import MagicMock

import pytest
from alpaca.data.live import CryptoDataStream, StockDataStream

import main
from tests.test_refresh_symbols_loop import Harness, StopLoop, scripted_lookup

TIMEOUT_SEC = 5
WATCHDOG_SEC = 30


@pytest.fixture(autouse=True)
def watchdog():
    """Kill the test process if any single test runs longer than WATCHDOG_SEC."""
    faulthandler.dump_traceback_later(WATCHDOG_SEC, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


@pytest.fixture(autouse=True)
def quiet_logger(monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(main, "logger", logger)
    return logger


def crypto_client(*symbols):
    """Return a real CryptoDataStream that is not running, subscribed to symbols."""
    client = CryptoDataStream("key", "secret")
    if symbols:
        client.subscribe_bars(main.bar_data_handler, *symbols)
        client.subscribe_updated_bars(main.updatebar_data_handler, *symbols)
    return client


def run(coro):
    async def bounded():
        return await asyncio.wait_for(coro, TIMEOUT_SEC)

    return asyncio.run(bounded())


def scripted_update_sub(results):
    """Return a fake update_sub that raises or returns each scripted item in turn."""
    script = list(results)
    calls = []

    def fake(client, new, old):
        calls.append((client, new, old, threading.get_ident()))
        item = script[len(calls) - 1]
        if isinstance(item, BaseException):
            raise item

    fake.calls = calls
    return fake


# Fix 1: the crypto stream ending makes the task, and so the process, fail.


def test_crypto_stream_ending_raises(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "run_wss_client", lambda c, client_type: calls.append(client_type))

    with pytest.raises(RuntimeError, match="crypto stream ended unexpectedly"):
        run(main.run_crypto_stream(crypto_client("BTC/USD")))
    assert calls == ["crypto"]


def test_crypto_client_none_raises():
    with pytest.raises(RuntimeError, match="None"):
        run(main.run_crypto_stream(None))


def test_crypto_stream_cancel_stops_thread_and_does_not_raise_runtime_error(monkeypatch):
    stopped = threading.Event()

    class FakeClient:
        _handlers = {"bars": {"BTC/USD": main.bar_data_handler}}

        async def stop_ws(self):
            stopped.set()

    monkeypatch.setattr(
        main, "run_wss_client", lambda c, client_type: stopped.wait(TIMEOUT_SEC) or None
    )

    async def scenario():
        task = asyncio.ensure_future(main.run_crypto_stream(FakeClient()))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())
    assert stopped.is_set()


def _patch_sub_bars_dependencies(monkeypatch):
    """Make sub_bars() run offline. The crypto thread ends at once."""

    async def socket_ok(url):
        return True

    monkeypatch.setattr(main, "get_stocks_to_track", lambda: ["AAPL"])
    monkeypatch.setattr(main, "get_crypto_to_track", lambda: ["BTC/USD"])
    monkeypatch.setattr(main, "test_socket", socket_ok)
    monkeypatch.setattr(main, "is_trading_hours", lambda: False)
    monkeypatch.setattr(main, "API_KEY", "key")
    monkeypatch.setattr(main, "API_SECRET", "secret")
    monkeypatch.setattr(main, "run_wss_client", lambda c, client_type: None)


def test_sub_bars_fails_when_crypto_stream_ends(monkeypatch):
    _patch_sub_bars_dependencies(monkeypatch)

    with pytest.raises(ExceptionGroup) as info:
        run(main.sub_bars())
    assert info.group_contains(RuntimeError, match="crypto stream ended unexpectedly")


def test_main_exits_non_zero_when_crypto_stream_ends(monkeypatch):
    _patch_sub_bars_dependencies(monkeypatch)
    monkeypatch.setattr(main, "set_file_log_level", lambda level_str: None)
    monkeypatch.setattr(sys, "argv", ["main.py"])
    real_sub_bars = main.sub_bars

    async def bounded_sub_bars():
        # A hang becomes StopLoop, which main() does not catch, so the test fails.
        try:
            await asyncio.wait_for(real_sub_bars(), TIMEOUT_SEC)
        except TimeoutError:
            raise StopLoop() from None

    monkeypatch.setattr(main, "sub_bars", bounded_sub_bars)

    with pytest.raises(SystemExit) as info:
        main.main()
    assert info.value.code == 1


# Fix 2: a failing update_sub() is logged, the list is kept, and the next cycle retries.


@pytest.mark.parametrize(
    "error",
    [RuntimeError("Event loop is closed"), ConnectionError("closed"), KeyError("A")],
)
def test_update_sub_failure_is_logged_and_retried(monkeypatch, error):
    h = Harness(monkeypatch, cycles=3)
    monkeypatch.setattr(main, "get_crypto_to_track", scripted_lookup([("A", "B")] * 3))
    fake = scripted_update_sub([error, None])
    monkeypatch.setattr(main, "update_sub", fake)

    h.run(main.update_crypto_symbols("client", ("A",)))

    # Cycle 1 fails. Cycle 2 retries against the kept list and succeeds.
    # Cycle 3 sees no change.
    assert [c[:3] for c in fake.calls] == [
        ("client", ("A", "B"), {"A"}),
        ("client", ("A", "B"), {"A"}),
    ]
    assert len(h.sleep_calls) == 4
    assert h.logger.exception.call_count == 1
    message = h.logger.exception.call_args.args[0]
    assert "update_crypto_symbols" in message
    assert "('A',)" in message
    assert "update_crypto_symbols: No changes to crypto to track" in h.info_messages()


def test_update_sub_cancelled_error_propagates(monkeypatch):
    h = Harness(monkeypatch, cycles=5)
    monkeypatch.setattr(main, "get_stocks_to_track", scripted_lookup([("B",)]))
    monkeypatch.setattr(main, "update_sub", scripted_update_sub([asyncio.CancelledError()]))

    with pytest.raises(asyncio.CancelledError):
        run(main.update_symbols("client", ("A",)))
    assert len(h.sleep_calls) == 1
    assert h.error_messages() == []


def test_cancel_during_update_sub_wait_propagates(monkeypatch):
    """An external cancel() while update_sub() is running must not be logged as a
    failure. This is the SIGTERM case: the service is mid-resubscription when
    shutdown is requested, as opposed to update_sub() itself raising CancelledError.
    """
    h = Harness(monkeypatch, cycles=3)
    monkeypatch.setattr(main, "get_stocks_to_track", scripted_lookup([("B",)]))
    started = threading.Event()
    release = threading.Event()

    def blocking_update_sub(client, new, old):
        started.set()
        release.wait(TIMEOUT_SEC)

    monkeypatch.setattr(main, "update_sub", blocking_update_sub)

    async def scenario():
        task = asyncio.ensure_future(main.update_symbols("client", ("A",)))
        loop = asyncio.get_running_loop()
        assert await loop.run_in_executor(None, started.wait, TIMEOUT_SEC)
        task.cancel()
        # asyncio.wait does not cancel or block forever if the code swallows the cancel.
        await asyncio.wait({task}, timeout=1)
        outcome = task.cancelled()
        release.set()  # let the orphaned thread finish so it does not outlive the test
        if not outcome:
            await asyncio.wait({task}, timeout=TIMEOUT_SEC)
        return outcome

    try:
        cancelled = run(scenario())
    except TimeoutError:
        cancelled = False
    assert cancelled, "task kept running after cancel(); CancelledError was swallowed"
    assert h.error_messages() == []


def test_update_sub_skips_symbols_already_unsubscribed():
    """A retry after a partial failure must not raise KeyError inside the SDK."""
    client = CryptoDataStream("key", "secret")
    # State after a failed update from A to B: bars already moved, updatedBars did not.
    client.subscribe_bars(main.bar_data_handler, "B")
    client.subscribe_updated_bars(main.updatebar_data_handler, "A")

    main.update_sub(client, ("B",), {"A"})

    assert set(client._handlers["bars"]) == {"B"}
    assert set(client._handlers["updatedBars"]) == {"B"}


def test_update_sub_replaces_subscriptions_on_real_client():
    client = crypto_client("A", "B")

    main.update_sub(client, ("B", "C"), {"A", "B"})

    assert set(client._handlers["bars"]) == {"B", "C"}
    assert set(client._handlers["updatedBars"]) == {"B", "C"}
    assert client._handlers["bars"]["C"] is main.bar_data_handler
    assert client._handlers["updatedBars"]["C"] is main.updatebar_data_handler


# Fix 3: update_sub() runs in a worker thread, with a timeout.


def test_update_sub_runs_in_worker_thread(monkeypatch):
    h = Harness(monkeypatch, cycles=1)
    monkeypatch.setattr(main, "get_stocks_to_track", scripted_lookup([("B",)]))
    fake = scripted_update_sub([None])
    monkeypatch.setattr(main, "update_sub", fake)

    h.run(main.update_symbols("client", ("A",)))

    assert fake in h.to_thread_calls
    assert len(fake.calls) == 1
    assert fake.calls[0][3] != threading.get_ident()


def test_blocking_update_sub_does_not_block_event_loop(monkeypatch):
    h = Harness(monkeypatch, cycles=1)
    monkeypatch.setattr(main, "get_stocks_to_track", scripted_lookup([("B",)]))
    release = threading.Event()
    ticks = []

    def blocking_update_sub(client, new, old):
        assert release.wait(TIMEOUT_SEC), "update_sub was never released"

    monkeypatch.setattr(main, "update_sub", blocking_update_sub)

    async def ticker():
        for _ in range(5):
            ticks.append(1)
            await asyncio.sleep(0.01)  # the real module, not main's proxy
        release.set()

    async def scenario():
        await asyncio.gather(main.update_symbols("client", ("A",)), ticker())

    h.run(scenario())
    assert len(ticks) == 5
    assert h.logger.exception.call_count == 0


def test_update_sub_timeout_is_logged_and_list_kept(monkeypatch):
    h = Harness(monkeypatch, cycles=2)
    monkeypatch.setattr(main, "UPDATE_SUB_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(main, "get_stocks_to_track", scripted_lookup([("B",), ("B",)]))
    release = threading.Event()
    calls = []

    def update_sub(client, new, old):
        calls.append(old)
        if len(calls) == 1:
            release.wait(TIMEOUT_SEC)  # hang like an unanswered .result()

    monkeypatch.setattr(main, "update_sub", update_sub)

    try:
        h.run(main.update_symbols("client", ("A",)))
    finally:
        release.set()

    # The timed-out update is retried against the kept list on the next cycle.
    assert calls == [{"A"}, {"A"}]
    assert h.logger.exception.call_count == 1
    assert len(h.sleep_calls) == 3


# Fix 4: no stream thread starts until its client has symbols.


def test_has_subscriptions_mirrors_sdk_condition():
    client = CryptoDataStream("key", "secret")
    assert main.has_subscriptions(client) is False

    client._handlers["corrections"]["BTC/USD"] = main.bar_data_handler
    assert main.has_subscriptions(client) is False  # the SDK ignores this channel

    client.subscribe_updated_bars(main.updatebar_data_handler, "BTC/USD")
    assert main.has_subscriptions(client) is True


def test_has_subscriptions_false_after_start_sub_with_empty_list(monkeypatch):
    monkeypatch.setattr(main, "API_KEY", "key")
    monkeypatch.setattr(main, "API_SECRET", "secret")

    assert main.has_subscriptions(main.start_sub(stocks_to_track=[], asset="crypto")) is False
    assert main.has_subscriptions(main.start_sub(stocks_to_track=["AAPL"], asset="stock"))


def test_crypto_stream_waits_for_symbols_before_starting(monkeypatch):
    monkeypatch.setattr(main, "SYMBOL_WAIT_SEC", 0.01)
    calls = []
    monkeypatch.setattr(main, "run_wss_client", lambda c, client_type: calls.append(client_type))
    client = crypto_client()

    async def scenario():
        task = asyncio.ensure_future(main.run_crypto_stream(client))
        await asyncio.sleep(0.1)
        assert calls == []  # several wait cycles passed without a thread
        assert not task.done()
        client.subscribe_bars(main.bar_data_handler, "BTC/USD")
        with pytest.raises(RuntimeError, match="ended unexpectedly"):
            await task

    run(scenario())
    assert calls == ["crypto"]


def test_crypto_stream_cancel_while_waiting_for_symbols_does_not_start_thread(monkeypatch):
    """SIGTERM before any crypto symbol is tracked must not start a stream thread
    and must not raise RuntimeError, since no thread ever ran to completion.
    """
    monkeypatch.setattr(main, "SYMBOL_WAIT_SEC", 0.01)
    calls = []
    monkeypatch.setattr(main, "run_wss_client", lambda c, client_type: calls.append(client_type))
    client = crypto_client()

    async def scenario():
        task = asyncio.ensure_future(main.run_crypto_stream(client))
        await asyncio.sleep(0.1)  # several wait cycles pass without a thread
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())
    assert calls == []


def test_crypto_stream_starts_once_refresh_loop_finds_symbols(monkeypatch):
    """End to end with the real update_sub() and a real client that never connects."""
    monkeypatch.setattr(main, "SYMBOL_WAIT_SEC", 0.01)
    monkeypatch.setattr(main, "CHECK_FREQUENCY", 0.01)
    lookup = scripted_lookup([(), ("BTC/USD",)] + [("BTC/USD",)] * 1000)
    monkeypatch.setattr(main, "get_crypto_to_track", lookup)
    calls = []
    monkeypatch.setattr(main, "run_wss_client", lambda c, client_type: calls.append(client_type))
    client = crypto_client()

    async def scenario():
        async with asyncio.TaskGroup() as tg:
            tg.create_task(main.update_crypto_symbols(client, ()))
            tg.create_task(main.run_crypto_stream(client))

    with pytest.raises(ExceptionGroup) as info:
        run(scenario())
    assert info.group_contains(RuntimeError, match="ended unexpectedly")
    assert calls == ["crypto"]
    assert lookup.calls["n"] >= 2  # the thread started only after the second lookup
    assert set(client._handlers["bars"]) == {"BTC/USD"}


def test_stock_stream_does_not_start_without_symbols(monkeypatch):
    client = StockDataStream("key", "secret")
    monkeypatch.setattr(main, "is_trading_hours", lambda: True)
    calls = []
    monkeypatch.setattr(main, "run_wss_client", lambda c, client_type: calls.append(client_type))
    sleeps = []
    real_sleep = asyncio.sleep

    async def fake_sleep(delay, *args, **kwargs):
        sleeps.append(delay)
        if len(sleeps) == 3:
            # The refresh loop subscribes after the first trading-hours check.
            client.subscribe_bars(main.bar_data_handler, "AAPL")
        if len(sleeps) > 4:
            raise StopLoop()
        await real_sleep(0.01)

    proxy = types.SimpleNamespace(
        **{n: getattr(asyncio, n) for n in dir(asyncio) if not n.startswith("__")}
    )
    proxy.sleep = fake_sleep
    monkeypatch.setattr(main, "asyncio", proxy)

    with pytest.raises(StopLoop):
        run(main.start_stop_stock_stream(client, exit_off_hours=False))

    # sleeps: 5 (startup), 60 (no symbols), 60 (no symbols, then subscribe), 60, 60.
    # Only the check after the subscription starts a thread. Later checks see
    # it done and start it again, which is the existing restart behaviour.
    assert calls and set(calls) == {"stock"}
    no_symbol_logs = [
        c.args[0]
        for c in main.logger.info.call_args_list
        if c.args[0].startswith("No stock symbols to track")
    ]
    assert len(no_symbol_logs) == 2
