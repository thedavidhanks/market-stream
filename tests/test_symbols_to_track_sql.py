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
        conn.execute("DROP TABLE IF EXISTS public.orders, public.stock_targets, public.portfolio_configs")
        conn.execute(SCHEMA)
        monkeypatch.setattr(database, "connect_to_db", lambda *a, **kw: psycopg.connect(pg_uri))

        class Db:
            def portfolio(self, active=True):
                return conn.execute(
                    "INSERT INTO portfolio_configs (name, active) VALUES ('p', %s) RETURNING id", (active,)
                ).fetchone()[0]

            def target(self, portfolio_id, symbol, weight=0.1, type="stock"):
                conn.execute(
                    "INSERT INTO stock_targets (portfolio_id, symbol, weight, type) VALUES (%s, %s, %s, %s)",
                    (portfolio_id, symbol, weight, type),
                )

            def order(self, symbol, side, qty, asset_class="us_equity", status="filled", filled_qty=None):
                conn.execute(
                    "INSERT INTO orders (symbol, side, qty, asset_class, status, filled_qty) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (symbol, side, qty, asset_class, status, filled_qty if filled_qty is not None else qty),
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


def test_unfilled_orders_count_as_position_current_behavior(db):
    """Document current behavior: the query sums qty and ignores status.

    A canceled buy order therefore counts as an open position. If the query
    changes to use filled_qty, change this test to expect ().
    """
    db.order("MSFT", "buy", "10", status="canceled", filled_qty="0")
    assert database.get_stocks_to_track() == ("MSFT",)


# ---- Both sources together ----

def test_union_of_targets_and_orders_is_sorted_and_unique(db):
    pid = db.portfolio()
    db.target(pid, "TSLA")
    db.target(pid, "AAPL")
    db.order("AAPL", "buy", "3")
    db.order("GOOG", "buy", "2")
    assert database.get_stocks_to_track() == ("AAPL", "GOOG", "TSLA")
