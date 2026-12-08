"""Unit tests for get_stocks_to_track and get_crypto_to_track.

These tests replace the database connection with a fake. They check the Python
code around the SQL: the parameters sent, the deduplication, the sort, the
return type, and the connection handling. The SQL itself is tested in
test_symbols_to_track_sql.py.
"""

from unittest.mock import MagicMock

import pytest

from helpers import database


def make_fake_connection(rows):
    """Return a fake psycopg connection whose execute().fetchall() returns rows."""
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchall.return_value = rows
    return connection


@pytest.fixture
def fake_db(monkeypatch):
    """Patch connect_to_db and let each test choose the rows that come back."""
    state = {"connection": make_fake_connection([])}
    monkeypatch.setattr(database, "connect_to_db", lambda *a, **kw: state["connection"])

    def set_rows(rows):
        state["connection"] = make_fake_connection(rows)
        return state["connection"]

    return set_rows


@pytest.mark.parametrize(
    "func, target_type, asset_class",
    [
        (database.get_stocks_to_track, "stock", "us_equity"),
        (database.get_crypto_to_track, "crypto", "crypto"),
    ],
)
def test_sends_the_matching_filters(fake_db, func, target_type, asset_class):
    connection = fake_db([])
    func()
    connection.execute.assert_called_once()
    _query, params = connection.execute.call_args.args
    assert params == {"target_type": target_type, "asset_class": asset_class}


@pytest.mark.parametrize("func", [database.get_stocks_to_track, database.get_crypto_to_track])
def test_returns_sorted_unique_tuple(fake_db, func):
    fake_db([("MSFT",), ("AAPL",), ("MSFT",), ("GOOG",)])
    result = func()
    assert result == ("AAPL", "GOOG", "MSFT")
    assert isinstance(result, tuple)


@pytest.mark.parametrize("func", [database.get_stocks_to_track, database.get_crypto_to_track])
def test_returns_empty_tuple_when_nothing_to_track(fake_db, func):
    fake_db([])
    assert func() == ()


@pytest.mark.parametrize("func", [database.get_stocks_to_track, database.get_crypto_to_track])
def test_closes_the_connection(fake_db, func):
    connection = fake_db([("AAPL",)])
    func()
    connection.__exit__.assert_called_once()


@pytest.mark.parametrize("func", [database.get_stocks_to_track, database.get_crypto_to_track])
def test_closes_the_connection_and_reraises_on_query_error(fake_db, func):
    connection = fake_db([])
    connection.execute.side_effect = RuntimeError("query failed")
    with pytest.raises(RuntimeError, match="query failed"):
        func()
    connection.__exit__.assert_called_once()
