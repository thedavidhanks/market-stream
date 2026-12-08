"""Unit tests for connect_to_db and its connect_timeout parameter.

psycopg's connect is replaced with a mock, so no database is contacted.
"""

import inspect
from unittest.mock import MagicMock

import pytest

from helpers import database


@pytest.fixture
def fake_connect(monkeypatch):
    mock = MagicMock(name="connect")
    monkeypatch.setattr(database, "connect", mock)
    return mock


def test_default_connect_timeout_is_10(fake_connect):
    database.connect_to_db(user="u", password="p", url="h", db_name="d", port="5432")
    fake_connect.assert_called_once()
    assert fake_connect.call_args.kwargs["connect_timeout"] == 10


def test_explicit_connect_timeout_is_passed_through(fake_connect):
    database.connect_to_db(
        user="u", password="p", url="h", db_name="d", port="5432", connect_timeout=3
    )
    assert fake_connect.call_args.kwargs["connect_timeout"] == 3


def test_old_positional_call_still_maps_every_argument(fake_connect):
    database.connect_to_db("u", "p", "h", "d", "5432")
    fake_connect.assert_called_once_with(
        host="h", port="5432", dbname="d", user="u", password="p", connect_timeout=10
    )


def test_old_keyword_call_still_works(fake_connect):
    database.connect_to_db(user="u", password="p", url="h", db_name="d", port="5432")
    fake_connect.assert_called_once_with(
        host="h", port="5432", dbname="d", user="u", password="p", connect_timeout=10
    )


def test_call_with_no_arguments_uses_module_defaults(fake_connect):
    # Defaults are bound at import time from environment variables.
    # Only the timeout is checked here.
    database.connect_to_db()
    assert fake_connect.call_args.kwargs["connect_timeout"] == 10
    assert not fake_connect.call_args.args


def test_returns_the_connection_from_connect(fake_connect):
    assert database.connect_to_db("u", "p", "h", "d", "5432") is fake_connect.return_value


def test_signature_has_keyword_connect_timeout_default_10():
    param = inspect.signature(database.connect_to_db).parameters["connect_timeout"]
    assert param.default == 10
    assert param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
