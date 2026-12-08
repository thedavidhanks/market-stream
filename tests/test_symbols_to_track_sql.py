"""SQL tests for get_stocks_to_track and get_crypto_to_track.

These tests start a throwaway local PostgreSQL server through the pgserver
package. They never connect to the NAS database. Each test creates the three
source tables, inserts rows, and runs the real query.

The tables below copy the column types of data/db_create.sql for the columns
the query reads. The file itself cannot be applied because it needs TimescaleDB.
"""

import psycopg
import pytest

from helpers import database

pgserver = pytest.importorskip("pgserver")

SCHEMA = """
CREATE TABLE public.portfolio_configs (
    id serial PRIMARY KEY,
    name text NOT NULL,
    active boolean
);
CREATE TABLE public.stock_targets (
    id serial PRIMARY KEY,
    symbol text NOT NULL,
    weight real,
    portfolio_id integer REFERENCES public.portfolio_configs(id),
    type text
);
CREATE TABLE public.orders (
    id serial PRIMARY KEY,
    symbol text,
    asset_class text,
    qty text,
    filled_qty text,
    side text,
    status text
);
"""


@pytest.fixture(scope="session")
def pg_uri(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    yield server.get_uri()
    server.cleanup()


@pytest.fixture
def db(pg_uri, monkeypatch):
    """Give each test empty tables, and point connect_to_db at the local server."""
    with psycopg.connect(pg_uri, autocommit=True) as conn:
        conn.execute(
            "DROP TABLE IF EXISTS public.orders, public.stock_targets, public.portfolio_configs"
        )
        conn.execute(SCHEMA)
        monkeypatch.setattr(database, "connect_to_db", lambda *a, **kw: psycopg.connect(pg_uri))

        class Db:
            def portfolio(self, active=True):
                return conn.execute(
                    "INSERT INTO portfolio_configs (name, active) VALUES ('p', %s) RETURNING id",
                    (active,),
                ).fetchone()[0]

            def target(self, portfolio_id, symbol, weight=0.1, type="stock"):
                conn.execute(
                    "INSERT INTO stock_targets (portfolio_id, symbol, weight, type) "
                    "VALUES (%s, %s, %s, %s)",
                    (portfolio_id, symbol, weight, type),
                )

            def order(
                self, symbol, side, qty, asset_class="us_equity", status="filled", filled_qty=None
            ):
                conn.execute(
                    "INSERT INTO orders (symbol, side, qty, asset_class, status, filled_qty) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        symbol,
                        side,
                        qty,
                        asset_class,
                        status,
                        filled_qty if filled_qty is not None else qty,
                    ),
                )

            def order_raw(
                self, symbol, side, filled_qty, qty="10", asset_class="us_equity", status="filled"
            ):
                """Insert an order with filled_qty exactly as given, including None."""
                conn.execute(
                    "INSERT INTO orders (symbol, side, qty, asset_class, status, filled_qty) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (symbol, side, qty, asset_class, status, filled_qty),
                )

        yield Db()


# ---- Rows from stock_targets ----


def test_empty_tables_return_empty_tuple(db):
    assert database.get_stocks_to_track() == ()
    assert database.get_crypto_to_track() == ()


def test_target_in_active_portfolio_is_tracked(db):
    db.target(db.portfolio(), "AAPL")
    assert database.get_stocks_to_track() == ("AAPL",)


@pytest.mark.parametrize("active", [False, None])
def test_target_in_inactive_portfolio_is_ignored(db, active):
    db.target(db.portfolio(active=active), "AAPL")
    assert database.get_stocks_to_track() == ()


@pytest.mark.parametrize("weight", [0, -0.5, None])
def test_target_without_positive_weight_is_ignored(db, weight):
    db.target(db.portfolio(), "AAPL", weight=weight)
    assert database.get_stocks_to_track() == ()


def test_target_type_separates_stocks_from_crypto(db):
    pid = db.portfolio()
    db.target(pid, "AAPL", type="stock")
    db.target(pid, "BTC/USD", type="crypto")
    db.target(pid, "SPY", type="etf")
    assert database.get_stocks_to_track() == ("AAPL",)
    assert database.get_crypto_to_track() == ("BTC/USD",)


def test_symbol_in_two_active_portfolios_appears_once(db):
    db.target(db.portfolio(), "AAPL")
    db.target(db.portfolio(), "AAPL")
    assert database.get_stocks_to_track() == ("AAPL",)


# ---- Rows from orders ----


def test_open_position_is_tracked(db):
    db.order("MSFT", "buy", "10")
    db.order("MSFT", "sell", "4")
    assert database.get_stocks_to_track() == ("MSFT",)


@pytest.mark.parametrize("sell_qty", ["10", "12"])
def test_closed_or_oversold_position_is_ignored(db, sell_qty):
    db.order("MSFT", "buy", "10")
    db.order("MSFT", "sell", sell_qty)
    assert database.get_stocks_to_track() == ()


def test_fractional_crypto_quantities_are_summed(db):
    db.order("ETH/USD", "buy", "0.5", asset_class="crypto")
    db.order("ETH/USD", "buy", "0.25", asset_class="crypto")
    db.order("ETH/USD", "sell", "0.7", asset_class="crypto")
    assert database.get_crypto_to_track() == ("ETH/USD",)


def test_asset_class_separates_stocks_from_crypto(db):
    db.order("MSFT", "buy", "1", asset_class="us_equity")
    db.order("BTC/USD", "buy", "1", asset_class="crypto")
    assert database.get_stocks_to_track() == ("MSFT",)
    assert database.get_crypto_to_track() == ("BTC/USD",)


def test_order_with_null_qty_is_ignored(db):
    # Alpaca notional orders can have no qty.
    db.order("MSFT", "buy", None)
    assert database.get_stocks_to_track() == ()


def test_order_with_null_symbol_is_ignored(db):
    db.order(None, "buy", "5")
    db.order("MSFT", "buy", "5")
    assert database.get_stocks_to_track() == ("MSFT",)


def test_canceled_order_with_zero_fill_is_ignored(db):
    """A canceled buy with filled_qty '0' is not a position, although qty is 10."""
    db.order("MSFT", "buy", "10", status="canceled", filled_qty="0")
    assert database.get_stocks_to_track() == ()


# ---- Both sources together ----


def test_union_of_targets_and_orders_is_sorted_and_unique(db):
    pid = db.portfolio()
    db.target(pid, "TSLA")
    db.target(pid, "AAPL")
    db.order("AAPL", "buy", "3")
    db.order("GOOG", "buy", "2")
    assert database.get_stocks_to_track() == ("AAPL", "GOOG", "TSLA")


# ---- filled_qty, not qty ----


def test_query_sums_filled_qty_not_qty_open(db):
    # By qty the position is closed (10 - 10). By filled_qty it is open (10 - 4).
    db.order("MSFT", "buy", "10", filled_qty="10")
    db.order("MSFT", "sell", "10", filled_qty="4")
    assert database.get_stocks_to_track() == ("MSFT",)


def test_query_sums_filled_qty_not_qty_closed(db):
    # By qty the position is open (10 - 5). By filled_qty it is closed (5 - 5).
    db.order("MSFT", "buy", "10", filled_qty="5")
    db.order("MSFT", "sell", "5", filled_qty="5")
    assert database.get_stocks_to_track() == ()


@pytest.mark.parametrize("sell_filled, expected", [("3", ()), ("2", ("MSFT",))])
def test_partly_filled_order_counts_only_filled_shares(db, sell_filled, expected):
    db.order("MSFT", "buy", "10", status="partially_filled", filled_qty="3")
    db.order("MSFT", "sell", "10", status="filled", filled_qty=sell_filled)
    assert database.get_stocks_to_track() == expected


@pytest.mark.parametrize("status", ["canceled", "expired", "partially_filled", "new", None])
def test_status_is_not_filtered(db, status):
    # A buy that filled 5 shares counts whatever its final status says.
    db.order("MSFT", "buy", "10", status=status, filled_qty="5")
    assert database.get_stocks_to_track() == ("MSFT",)


def test_null_filled_qty_is_ignored_even_when_qty_is_set(db):
    db.order_raw("MSFT", "buy", None, qty="10")
    assert database.get_stocks_to_track() == ()


# ---- filled_qty values that are not finite numbers ----

NOT_FINITE = [
    "",
    " ",
    "   ",
    "\t\n",
    "abc",
    "null",
    "None",
    "N/A",
    "-",
    ".",
    "e",
    "1e",
    "5abc",
    "1,000",
    "1.5.2",
    "\u00a05",
    "\uff15",
    "NaN",
    "nan",
    "NAN",
    " NaN ",
    "+NaN",
    "-NaN",
    "Infinity",
    "infinity",
    "INFINITY",
    "inf",
    "Inf",
    "+inf",
    "-inf",
    "+Infinity",
    "-Infinity",
    "-INFINITY",
    " infinity ",
    "1e1000000",
    "-1e1000000",
    "1e-1000000",
    "9" * 140000,
]


def _ids(values):
    return [repr(v)[:20] for v in values]


@pytest.mark.parametrize("bad", NOT_FINITE, ids=_ids(NOT_FINITE))
def test_bad_buy_alone_is_ignored_without_error(db, bad):
    db.order_raw("MSFT", "buy", bad)
    assert database.get_stocks_to_track() == ()


@pytest.mark.parametrize("bad", NOT_FINITE, ids=_ids(NOT_FINITE))
def test_bad_buy_does_not_reopen_closed_position(db, bad):
    # Valid rows close the position. A bad buy row must add nothing.
    db.order_raw("MSFT", "buy", "5")
    db.order_raw("MSFT", "buy", bad)
    db.order_raw("MSFT", "sell", "5")
    assert database.get_stocks_to_track() == ()


@pytest.mark.parametrize("bad", NOT_FINITE, ids=_ids(NOT_FINITE))
def test_bad_sell_does_not_hide_open_position(db, bad):
    # Valid rows leave 5 - 2 = 3 open. A bad sell row must subtract nothing.
    db.order_raw("MSFT", "buy", "5")
    db.order_raw("MSFT", "sell", "2")
    db.order_raw("MSFT", "sell", bad)
    assert database.get_stocks_to_track() == ("MSFT",)


@pytest.mark.parametrize("bad", NOT_FINITE, ids=_ids(NOT_FINITE))
def test_bad_value_is_treated_exactly_like_null(db, bad):
    """The same rows with the bad value and with NULL give the same answer."""
    for filled in (bad, None):
        db.order_raw("AAA", "buy", "1")
        db.order_raw("AAA", "sell", filled)
        db.order_raw("BBB", "buy", filled)
        db.order_raw("CCC", "buy", filled)
        db.order_raw("CCC", "sell", "1")
    # Both copies are present now, so compare against the NULL-only result.
    assert database.get_stocks_to_track() == ("AAA",)


def test_many_bad_rows_mixed_with_good_rows_for_one_symbol(db):
    for bad in ("", "abc", "NaN", "Infinity", "-Infinity", "1e1000000"):
        db.order_raw("MSFT", "buy", bad)
        db.order_raw("MSFT", "sell", bad)
    db.order_raw("MSFT", "buy", "2.5")
    db.order_raw("MSFT", "buy", "0.5")
    db.order_raw("MSFT", "sell", "2.9")
    db.order_raw("GOOG", "buy", "1")
    db.order_raw("GOOG", "sell", "1")
    assert database.get_stocks_to_track() == ("MSFT",)


def test_bad_rows_in_other_asset_class_do_not_affect_result(db):
    db.order_raw("BTC/USD", "buy", "NaN", asset_class="crypto")
    db.order_raw("BTC/USD", "buy", "abc", asset_class="crypto")
    db.order_raw("MSFT", "buy", "1", asset_class="us_equity")
    assert database.get_stocks_to_track() == ("MSFT",)
    assert database.get_crypto_to_track() == ()


def test_bad_filled_qty_does_not_break_stock_targets_part(db):
    db.target(db.portfolio(), "AAPL")
    db.order_raw("MSFT", "buy", "abc")
    db.order_raw("TSLA", "buy", "NaN")
    assert database.get_stocks_to_track() == ("AAPL",)


def test_sum_of_valid_huge_values_does_not_raise(db):
    # Each value is a finite number that numeric accepts. Their sum overflows numeric.
    # Requirement 2 says filled_qty values must never make the query raise.
    db.order_raw("MSFT", "buy", "9e131071")
    db.order_raw("MSFT", "buy", "9e131071")
    db.order_raw("GOOG", "buy", "1")
    database.get_stocks_to_track()


# ---- filled_qty values that are finite numbers in unusual spellings ----

FINITE_SPELLINGS = [" 5", "5 ", " 5 ", "+5", "5.0", "5.", "05", "5e0", "0.5e1", "50E-1"]


@pytest.mark.parametrize("value", FINITE_SPELLINGS)
def test_finite_numbers_in_unusual_spellings_are_counted(db, value):
    # Each value equals 5. A buy of 5 against a sell of 4.9 is open, and against 5 is closed.
    db.order_raw("OPEN", "buy", value)
    db.order_raw("OPEN", "sell", "4.9")
    db.order_raw("SHUT", "buy", value)
    db.order_raw("SHUT", "sell", "5")
    assert database.get_stocks_to_track() == ("OPEN",)


def test_tiny_fraction_is_counted(db):
    db.order_raw("ETH/USD", "buy", ".000000001", asset_class="crypto")
    assert database.get_crypto_to_track() == ("ETH/USD",)


# ---- Sorting, uniqueness, and NULL symbols still hold ----


def test_orders_result_is_sorted_unique_and_skips_null_symbols(db):
    db.order_raw(None, "buy", "5")
    db.order_raw(None, "buy", "NaN")
    for sym in ("ZM", "AMD", "MSFT", "AMD"):
        db.order_raw(sym, "buy", "1")
    db.target(db.portfolio(), "MSFT")
    result = database.get_stocks_to_track()
    assert result == ("AMD", "MSFT", "ZM")
    assert isinstance(result, tuple)
