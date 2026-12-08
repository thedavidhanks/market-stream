import os
from psycopg import sql, connect
from dotenv import load_dotenv

from alpaca.data.models.bars import Bar

from helpers.barConversion import bars_string_to_BarClass
from helpers.logger import logger

load_dotenv()

# Database info
DB_PWD = os.getenv("MS_DB_PWD")
DB_URL = os.getenv("MS_DB_URL")
DB_USER = os.getenv("MS_DB_USER")
DB_NAME = os.getenv("MS_DB_NAME")
DB_PORT = os.getenv("MS_DB_PORT")

def connect_to_db(user=DB_USER, password=DB_PWD, url=DB_URL, db_name=DB_NAME, port=DB_PORT, connect_timeout=10):
    """
    Open a psycopg connection to the database.

    connect_timeout is the number of seconds to wait for the server before giving up.
    Without it, an unreachable database blocks the caller for a long time.
    """
    # REFERENCE - https://www.psycopg.org/psycopg3/docs/api/connections.html#psycopg.Connection.connect
    db_connection = connect(
        host=url, port=port, dbname=db_name, user=user, password=password,
        connect_timeout=connect_timeout,
    )

    return db_connection

def add_bar_to_stock_bars(data_bar, connection):
    required_props = ['timestamp', 'symbol', 'open', 'high', 'low', 'close', 'volume', 'trade_count', 'vwap']
    
    # Check if all required properties are present in the data_bar
    missing_props = [prop for prop in required_props if not hasattr(data_bar, prop)]
    
    if missing_props:
        raise ValueError(f'All required properties are not present in the data_bar. Missing properties: {missing_props}')
    
    # Insert the bar, or overwrite the existing bar for the same symbol and minute.
    # stock_bars has UNIQUE (symbol, "time"). Alpaca can resend a bar after a reconnect,
    # and updated bars always repeat an existing minute, so a plain INSERT would raise
    # UniqueViolation.
    with connection.cursor() as cursor:
        query = sql.SQL(
            "INSERT INTO {table} (time, symbol, open, high, low, close, volume, trade_count, vwap, interval) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (symbol, \"time\") DO UPDATE SET "
            "open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close, "
            "volume = EXCLUDED.volume, trade_count = EXCLUDED.trade_count, vwap = EXCLUDED.vwap, "
            "interval = EXCLUDED.interval"
        ).format(
            table=sql.Identifier('stock_bars')
        )
        cursor.execute(
            query,
            (data_bar.timestamp, data_bar.symbol, data_bar.open, data_bar.high, data_bar.low, data_bar.close, data_bar.volume, data_bar.trade_count, data_bar.vwap, 1)
        )

    connection.commit()

def add_trade_to_stock_trades(data, connection):
    required_props = ['symbol', 'timestamp', 'exchange', 'price', 'size', 'id', 'conditions']

    # Check if all required properties are present in the data
    missing_props = [prop for prop in required_props if not hasattr(data, prop)]

    if missing_props:
        raise ValueError(f'All required properties are not present in the data. Missing properties: {missing_props}')
    
    # Insert the data into the database
    with connection.cursor() as cursor:
        query = sql.SQL(
            "INSERT INTO {table} (symbol, time, exchange, price, size, trade_id, conditions) VALUES (%s, %s, %s, %s, %s, %s, %s)"
        ).format(
            table=sql.Identifier('stock_trades_real_time')
        )
        cursor.execute(
            query,
            (data.symbol, data.timestamp, data.exchange, data.price, data.size, data.id, data.conditions)
        )

    connection.commit()
    
# Connect to the database and refresh the view stock_bars_5min
def refresh_stock_bars_5min(connection):
    with connection.cursor() as cursor:
        cursor.execute(
            "CALL refresh_continuous_aggregate('stock_bars_5min', NULL, NULL)"
        )
    connection.commit()

# Connect to the database and print 10 rows from the stock_bars_5min view
def print_stock_bars_5min(connection):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT * FROM stock_bars_5min LIMIT 10"
        )
        rows = cursor.fetchall()
        for row in rows:
            print(row)

# Symbols to track are the union of two sets.
# 1. Symbols in stock_targets with weight > 0 in an active portfolio.
# 2. Symbols in orders whose summed filled buy quantity exceeds summed filled sell
#    quantity (an open position). The query sums filled_qty, not qty, so a canceled
#    order counts 0 and a partly filled order counts only its filled shares.
#    The query does not filter on status.
# orders.filled_qty is a text column. The inner query turns any value that is not a
# finite number into NULL, which SUM ignores. Without that guard, a value such as ''
# or 'abc' would make ::numeric raise and fail the whole lookup.
# pg_input_is_valid (PostgreSQL 16+) rejects text that numeric cannot parse.
# The digit check rejects 'NaN' and 'Infinity', which numeric accepts. NaN compares
# greater than every number, so it would wrongly mark a position open.
# The nested CASE also drops values whose magnitude is 1e100 or more. Each such value
# is a valid numeric, but SUM over two of them can overflow and fail the lookup.
# The cast sits in a nested CASE, not in the AND chain, because Postgres guarantees
# CASE evaluation order but does not guarantee that AND short-circuits.
# UNION removes duplicates. The query skips NULL symbols because sorted() cannot compare None with str.
_SYMBOLS_TO_TRACK_QUERY = """
    SELECT st.symbol
    FROM public.portfolio_configs pc
    JOIN public.stock_targets st ON pc.id = st.portfolio_id
    WHERE pc.active = TRUE
      AND st.type = %(target_type)s
      AND st.weight > 0
    UNION
    SELECT symbol
    FROM (
        SELECT symbol,
               side,
               CASE
                   WHEN pg_input_is_valid(filled_qty, 'numeric')
                    AND filled_qty ~ '[0-9]'
                   THEN CASE
                            WHEN abs(filled_qty::numeric) < 1e100
                            THEN filled_qty::numeric
                        END
               END AS filled
        FROM public.orders
        WHERE asset_class = %(asset_class)s
          AND symbol IS NOT NULL
    ) AS o
    GROUP BY symbol
    HAVING SUM(CASE WHEN side = 'buy'  THEN filled ELSE 0 END)
         > SUM(CASE WHEN side = 'sell' THEN filled ELSE 0 END)
"""

def _get_symbols_to_track(target_type: str, asset_class: str) -> tuple[str, ...]:
    """
    Return the symbols to track as an alphabetically sorted tuple.

    INPUTS:
        target_type: str - The stock_targets.type value, 'stock' or 'crypto'.
        asset_class: str - The orders.asset_class value, 'us_equity' or 'crypto'.
    """
    with connect_to_db(DB_USER, DB_PWD, DB_URL, DB_NAME, port=DB_PORT) as connection:
        rows = connection.execute(
            _SYMBOLS_TO_TRACK_QUERY,
            {"target_type": target_type, "asset_class": asset_class},
        ).fetchall()

    # Sort in Python, not in SQL, so the order does not depend on the database collation.
    return tuple(sorted({row[0] for row in rows}))

def get_stocks_to_track() -> tuple[str, ...]:
    """Return the sorted tuple of stock symbols to track. See _SYMBOLS_TO_TRACK_QUERY."""
    return _get_symbols_to_track(target_type="stock", asset_class="us_equity")

def get_crypto_to_track() -> tuple[str, ...]:
    """Return the sorted tuple of crypto symbols to track. See _SYMBOLS_TO_TRACK_QUERY."""
    return _get_symbols_to_track(target_type="crypto", asset_class="crypto")

def add_bar_row_to_db(data):
    """
    Connect to the database.
    Add the data_dict keys timestamp, symbol, open, high, low, close, volume, trade_count, vwap to the table, stock_bars
        as time, symbol, open, high, low, close, volume, trade_count, vwap
    
    INPUTS:
        data: string - The data string received from the Alpaca API
        Example data string: "symbol='AAPL' timestamp=datetime.datetime(2024, 9, 23, 19, 59, tzinfo=datetime.timezone.utc) open=226.375 high=226.63 low=226.3 close=226.49 volume=15052.0 trade_count=208.0 vwap=226.463702"
    """
    # Convert the string to a dictionary
    if type(data) == str:
        data_bar = bars_string_to_BarClass(data)
    elif type(data) == Bar:
        data_bar = data
    else:
        logger.warning(f'Data is not a string or Bar object as expected.  Data type: {type(data)}')
        return
    logger.debug(data_bar)

    # The with block closes the connection even if the insert raises.
    # The market_stream role allows only 20 connections, so a leaked
    # connection per bar exhausts the limit within minutes.
    with connect_to_db(DB_USER, DB_PWD, DB_URL, DB_NAME, port=DB_PORT) as db_connection:
        add_bar_to_stock_bars(data_bar, db_connection)

def update_bar_row_in_db(data: Bar):
    """
    Adds the bar to the database, or updates the existing row for the same symbol and timestamp.

    INPUTS:
        data: Bar - The data to add or update in the database
    """
    # add_bar_to_stock_bars upserts on (symbol, time), so one statement covers both cases.
    with connect_to_db(DB_USER, DB_PWD, DB_URL, DB_NAME, port=DB_PORT) as db_connection:
        add_bar_to_stock_bars(data, db_connection)