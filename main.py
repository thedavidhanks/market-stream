import argparse
import asyncio
import datetime
import os
import signal
import sys

import pytz
from alpaca.data.live import CryptoDataStream, StockDataStream
from alpaca.data.live.websocket import DataStream
from dotenv import load_dotenv

from helpers.database import (
    add_bar_row_to_db,
    get_crypto_to_track,
    get_stocks_to_track,
    update_bar_row_in_db,
)
from helpers.datastream_helper import get_wss_url, test_socket
from helpers.logger import logger, set_file_log_level
from helpers.stringHelper import bar_to_oneline_string

load_dotenv()

# Alpaca API key ID and secret
API_KEY = os.getenv("MS_ALPACA_API_KEY", default="")
API_SECRET = os.getenv("MS_ALPACA_API_SECRET", default="")

CHECK_FREQUENCY = 300  # 5 minutes
STREAM_STOP_TIMEOUT_SEC = 10  # compose.yaml's stop_grace_period must exceed this
UPDATE_SUB_TIMEOUT_SEC = 30  # longest wait for Alpaca to confirm a re-subscription
SYMBOL_WAIT_SEC = 60  # how often a stream without symbols checks again before starting

# Alpaca supports extended trading hours from 4:00 AM to 8:00 PM EST
# https://docs.alpaca.markets/docs/orders-at-alpaca#orders-submitted-outside-of-eligible-trading-hours
# Define the trading hours
trade_start_hour = 4
trade_start_min = 00
trade_end_hour = 20
trade_end_min = 00
est = pytz.timezone("US/Eastern")


def is_trading_hours():
    # True if it is a weekday and the current time is between 9:30 AM and 4:00 PM EST

    # Convert the UTC time to Eastern Standard Time
    current_time = datetime.datetime.now(est)
    start_time = current_time.replace(
        hour=trade_start_hour, minute=trade_start_min, second=0, microsecond=0
    )
    end_time = current_time.replace(
        hour=trade_end_hour, minute=trade_end_min, second=0, microsecond=0
    )

    # It is a weekday and the current time is between 9:30 AM and 4:00 PM EST
    if current_time.weekday() < 5 and start_time <= current_time <= end_time:
        return True
    return False


def run_wss_client(wss_client: DataStream, client_type="unknown"):
    if wss_client is None:
        logger.error("Error: WebSocket client is None. Exiting run_wss_client.")
        return
    try:
        wss_client.run()
    except ValueError as e:
        if "connection limit exceeded" in str(e):
            logger.error(f"run_wss_client: ValueError (connection limit) {e}")
        else:
            logger.error(f"ValueError run_wss_client: {e}")
        return
    except Exception as e:
        logger.error(f"Error run_wss_client: {e}")
    finally:
        logger.info(f"{client_type} stream ended.")


# Get the OHLCV 1 min bars for the given symbol
async def bar_data_handler(data):
    logger.info(f"BAR_1MIN: {bar_to_oneline_string(data)}")
    try:
        add_bar_row_to_db(data)
    except Exception:
        # Log and drop the bar so one database error does not break the stream.
        logger.exception(f"bar_data_handler: failed to write bar {bar_to_oneline_string(data)}")


async def updatebar_data_handler(data):
    logger.info(f"UPDATE_BAR: {bar_to_oneline_string(data)}")
    try:
        update_bar_row_in_db(data)
    except Exception:
        logger.exception(
            f"updatebar_data_handler: failed to write bar {bar_to_oneline_string(data)}"
        )


def start_sub(stocks_to_track=None, asset="stock"):
    """
    Start the WebSocket client and subscribe to the bars for the symbols to track.
    """
    stock_url = get_wss_url("stock")
    crypto_url = get_wss_url("crypto")

    # if stocks_to_track is None, get the stocks to track from the database.
    # if asset is crypto, then use get_crypto_to_track() otherwise use get_stocks_to_track()
    if stocks_to_track is None:
        if asset == "crypto":
            symbols = get_crypto_to_track()
        else:
            symbols = get_stocks_to_track()
    else:
        symbols = stocks_to_track

    try:
        if asset == "stock":
            wss_client = StockDataStream(API_KEY, API_SECRET, url_override=stock_url)
        elif asset == "crypto":
            wss_client = CryptoDataStream(API_KEY, API_SECRET, url_override=crypto_url)
        else:
            logger.error(f"Unknown asset type: {asset}")
            return None
    except Exception as e:
        logger.error(f"Failed to connect to the data stream: {e}")
        return None
    finally:
        logger.info(f"Connected to the {asset} data stream")

    wss_client.subscribe_bars(bar_data_handler, *symbols)
    wss_client.subscribe_updated_bars(updatebar_data_handler, *symbols)
    return wss_client


def _subscribed(client, channel, symbols):
    """
    Return the symbols that still have a handler on the client's channel.

    A failed update_sub() can leave some old symbols already unsubscribed. The SDK
    raises KeyError when it is asked to remove a symbol it does not have, so the
    retry must skip those symbols. This reads alpaca-py's private _handlers dict,
    which is why requirements.txt pins the alpaca-py version.
    """
    return [s for s in symbols if s in client._handlers[channel]]


def has_subscriptions(client) -> bool:
    """
    Return True if the client has at least one data handler.

    alpaca-py's _run_forever() spins on asyncio.sleep(0) at 100% CPU until a
    handler exists, so a stream thread must not start before this is True.
    The check mirrors the SDK's own condition.
    """
    return any(
        handlers
        for channel, handlers in client._handlers.items()
        if channel not in ("cancelErrors", "corrections")
    )


def update_sub(client, new_symbols, old_symbols):
    # update the subscriptions to the new symbols
    client.unsubscribe_bars(*_subscribed(client, "bars", old_symbols))
    client.subscribe_bars(bar_data_handler, *new_symbols)

    # update the corrected subscriptions to the new symbols
    client.unsubscribe_updated_bars(*_subscribed(client, "updatedBars", old_symbols))
    client.subscribe_updated_bars(updatebar_data_handler, *new_symbols)


async def _refresh_symbols_loop(wss_client, symbols_to_track, lookup, name, kind):
    """
    Re-read the symbol list every CHECK_FREQUENCY seconds and re-subscribe on change.

    lookup and update_sub() are synchronous, so both run in a worker thread to keep
    the event loop free. update_sub() can block until Alpaca's thread answers, so it
    also has a timeout. A failed lookup or update_sub() is logged and the current
    list is kept, so the next cycle retries.
    name is the log prefix, and kind ('stocks' or 'crypto') appears in messages.
    """
    current_to_track = symbols_to_track

    while True:
        logger.info(f"{name}: sleeping for {CHECK_FREQUENCY} secs...")
        await asyncio.sleep(CHECK_FREQUENCY)  # Sleep for 5 minutes

        # Check if the symbols to track have changed.
        # except Exception does not catch asyncio.CancelledError, so shutdown still works.
        try:
            new_to_track = await asyncio.to_thread(lookup)
        except Exception:
            logger.exception(
                f"{name}: Failed to read {kind} to track; keeping current list {current_to_track}"
            )
            continue

        if sorted(current_to_track) != sorted(new_to_track):
            logger.info(f"{name}: Updating {kind} to track...now tracking {new_to_track}")
            old_symbols = set(current_to_track)
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(update_sub, wss_client, new_to_track, old_symbols),
                    UPDATE_SUB_TIMEOUT_SEC,
                )
            except Exception:
                logger.exception(
                    f"{name}: Failed to update {kind} subscriptions; "
                    f"keeping current list {current_to_track}"
                )
                continue
            current_to_track = new_to_track
        else:
            logger.info(f"{name}: No changes to {kind} to track")


async def update_symbols(wss_client, symbols_to_track=()):
    await _refresh_symbols_loop(
        wss_client, symbols_to_track, get_stocks_to_track, "update_symbols", "stocks"
    )


async def update_crypto_symbols(wss_client, symbols_to_track=()):
    await _refresh_symbols_loop(
        wss_client, symbols_to_track, get_crypto_to_track, "update_crypto_symbols", "crypto"
    )


def start_stream_thread(wss_client: DataStream, client_type: str) -> asyncio.Task:
    """
    Run the blocking Alpaca client in a worker thread.

    The caller must keep the returned task. The event loop holds only a weak
    reference to it, and stop_stream() needs it to wait for the thread.
    """
    return asyncio.create_task(
        asyncio.to_thread(run_wss_client, wss_client, client_type=client_type)
    )


async def stop_stream(wss_client: DataStream, stream_thread: asyncio.Task, client_type: str):
    """
    Signal the Alpaca client to close, then wait for its thread to finish.

    stop_ws() only sets a flag and queues a stop message, so it is safe to call
    whether or not run() ever started. Alpaca checks the queue at least every
    5 seconds, so the thread normally ends well within STREAM_STOP_TIMEOUT_SEC.
    """
    await wss_client.stop_ws()
    done, _ = await asyncio.wait({stream_thread}, timeout=STREAM_STOP_TIMEOUT_SEC)
    if not done:
        logger.warning(
            f"{client_type} stream did not stop within {STREAM_STOP_TIMEOUT_SEC} seconds"
        )


async def run_crypto_stream(wss_client: DataStream | None):
    """
    Run the crypto client until its stream ends or this task is cancelled.

    The stream thread starts only once the client has symbols, because the SDK
    busy-waits without them. If the thread ends without a cancellation, this
    raises RuntimeError. The TaskGroup in sub_bars() then stops the other tasks,
    and the process exits non-zero so Docker's restart policy starts a fresh one.
    """
    if wss_client is None:
        raise RuntimeError("crypto WebSocket client is None")
    if not has_subscriptions(wss_client):
        logger.info("No crypto symbols to track. Waiting before starting the crypto stream.")
        while not has_subscriptions(wss_client):
            await asyncio.sleep(SYMBOL_WAIT_SEC)
    stream_thread = start_stream_thread(wss_client, "crypto")
    try:
        # shield() keeps a cancellation from cancelling stream_thread itself,
        # so the finally block can still wait for the thread to end.
        await asyncio.shield(stream_thread)
    finally:
        if not stream_thread.done():
            await stop_stream(wss_client, stream_thread, "crypto")
    raise RuntimeError("crypto stream ended unexpectedly")


async def start_stop_stock_stream(wss_client: DataStream | None, exit_off_hours: bool = True):
    if wss_client is None:
        logger.error("Error: WebSocket client is None. Exiting start_stop_stock_stream.")
        return
    # sleep for 5 seconds to allow the client to start
    await asyncio.sleep(5)

    # Track the thread instead of wss_client._running. Alpaca sets _running to
    # False while it reconnects, which used to start a second thread.
    stream_thread: asyncio.Task | None = None
    try:
        while True:
            if is_trading_hours():
                if stream_thread is None or stream_thread.done():
                    if has_subscriptions(wss_client):
                        logger.info("Starting the stock stream...")
                        stream_thread = start_stream_thread(wss_client, "stock")
                    else:
                        logger.info("No stock symbols to track. Not starting the stock stream.")
            else:
                if stream_thread is not None and not stream_thread.done():
                    str_tmp = "temporarily" if not exit_off_hours else ""
                    logger.info(
                        f"Trading hours have ended. Closing stock stream connection {str_tmp}..."
                    )
                    await stop_stream(wss_client, stream_thread, "stock")
                    if exit_off_hours:
                        break
                else:
                    logger.info(
                        "Currently outside of trading hours. Stock stream connection is closed."
                    )

            await asyncio.sleep(60)  # Check every minute
    finally:
        if stream_thread is not None and not stream_thread.done():
            await stop_stream(wss_client, stream_thread, "stock")


async def sub_bars():
    """
    start 4 tasks:
    - start_stop_stock_stream: starts and stops a stock tracking client that is connected to
      alpaca's websocket
    - update_symbols: updates the symbols to track at a specified interval.
    - run_crypto_stream: runs a crypto tracking client that is connected to alpaca's websocket
    - update_crypto_symbols: updates the crypto symbols to track at a specified interval.

    SIGINT (Ctrl+C) and SIGTERM (docker stop) both cancel this task. Each stream
    task then stops its Alpaca client and waits for its thread before exiting.
    """
    # asyncio.run() already turns SIGINT into a cancellation. Do the same for SIGTERM.
    main_task = asyncio.current_task()
    assert main_task is not None  # sub_bars always runs inside a task
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, main_task.cancel)
    except NotImplementedError:
        logger.warning("SIGTERM handler is not supported on this platform")

    stock_symbols = get_stocks_to_track()
    crypto_symbols = get_crypto_to_track()

    # A check for the connection limit exceeded error
    crypto_stream_url = get_wss_url("crypto")
    stock_stream_url = get_wss_url("stock")
    connection_available = await test_socket(url=crypto_stream_url)
    if connection_available:
        connection_available = await test_socket(url=stock_stream_url)
    if not connection_available:
        logger.error("No connection available. Exiting sub_bars.")
        return

    # A stock data stream client
    wss_stock_client = start_sub(stocks_to_track=stock_symbols, asset="stock")

    # A crypto data stream client
    wss_crypto_client = start_sub(stocks_to_track=crypto_symbols, asset="crypto")

    # TaskGroup cancels the other tasks when one fails, unlike gather().
    # A failure surfaces as an ExceptionGroup, which main() logs.
    try:
        async with asyncio.TaskGroup() as tg:
            # stock data
            tg.create_task(update_symbols(wss_stock_client, symbols_to_track=stock_symbols))
            tg.create_task(start_stop_stock_stream(wss_stock_client, exit_off_hours=False))

            # crypto data
            tg.create_task(run_crypto_stream(wss_crypto_client))
            tg.create_task(
                update_crypto_symbols(wss_crypto_client, symbols_to_track=crypto_symbols)
            )
    except asyncio.CancelledError:
        logger.info("Shutdown requested. Stream clients are stopped.")
        raise  # Re-raise so asyncio.run() reports the interruption.


def main():
    # Create an ArgumentParser object
    parser = argparse.ArgumentParser(description="Capture the market data in a database.")

    # Add arguments
    parser.add_argument(
        "-v",
        "--verbosity",
        help="Set console output verbosity level. 0 None, 1 Errors, 2 Info, 3 Debug",
        type=int,
        default=0,
    )
    parser.add_argument(
        "--log-verbosity",
        help=(
            "Set log file verbosity level. "
            'Options are "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL". Default is "INFO".'
        ),
        type=str,
        default="INFO",
    )

    # Parse the arguments
    args = parser.parse_args()

    # Set the logger level based on verbosity
    set_file_log_level(level_str=args.log_verbosity)

    try:
        asyncio.run(sub_bars())
    except (KeyboardInterrupt, asyncio.CancelledError):
        # Ctrl+C surfaces as KeyboardInterrupt. SIGTERM surfaces as CancelledError.
        logger.info("Program stopped")
    except Exception:
        logger.exception("Error in main")
        sys.exit(1)


if __name__ == "__main__":
    main()
