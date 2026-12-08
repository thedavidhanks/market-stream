# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

market-stream is one service in the larger ML-Trading-System. It subscribes to Alpaca's market-data websockets and writes 1-minute OHLCV bars into a PostgreSQL + TimescaleDB database. It only reads the portfolio and order tables. Other services in the system populate those tables.

## Commands

The project targets Python 3.12. The dev container in `.devcontainer/` installs `requirements-dev.txt`, which pulls in `requirements.txt`. Its `postCreateCommand` then runs `pre-commit install` before `login.sh`.

```bash
pip install -r requirements.txt
python main.py                          # run the streamer (from the repo root)
python main.py --log-verbosity DEBUG    # file log level: DEBUG/INFO/WARNING/ERROR/CRITICAL
python helpers/alpaca_cryptos.py        # print Alpaca's current crypto symbols (needs `requests`, not in requirements.txt)
```

Install `requirements-dev.txt` to get `pytest`, `ruff`, and `pre-commit`.

```bash
python -m pytest              # run the tests in tests/, including the lint test
ruff check .                  # lint the code
ruff check --fix .            # lint the code and apply ruff's automatic fixes
ruff format .                 # format the code
pre-commit install            # once per clone; makes every commit run ruff check --fix and ruff format
pre-commit run --all-files    # run those same hooks against the whole repo on demand
```

`tests/test_lint.py` runs `ruff check .` and `ruff format --check .` as part of that same `pytest` run, so a lint or format failure shows up as a failing test. `pyproject.toml` holds the Ruff configuration for Python 3.12 and a line length of 100 characters. It selects the E, F, W, I, B, and UP rule sets. `.github/workflows/ci.yml` runs `ruff check .`, `ruff format --check .`, and `python -m pytest` on Python 3.12 for every push and pull request. The workflow sets dummy `MS_*` environment variables, so it needs no secrets and never touches the NAS.

The SQL tests start a throwaway local PostgreSQL through the `pgserver` package. They never connect to the NAS database. `Dockerfile` and `compose.yaml` build and run the service on the NAS, and README.md ("Run on the NAS with Docker") describes them.

The `-v/--verbosity` flag is parsed but has no effect. The console handler is fixed at INFO in `helpers/logger.py`.

## Configuration

Every module calls `load_dotenv()` and reads environment variables at import time. The `.env` file in the repo root must define `MS_ALPACA_API_KEY`, `MS_ALPACA_API_SECRET`, `MS_DB_URL`, `MS_DB_PORT`, `MS_DB_USER`, `MS_DB_PWD`, and `MS_DB_NAME`.

The logger is created on import and writes to `logs/app_YYYY-MM-DD.log` with a relative path. Run every script from the repo root, or the file handler will fail.

## Database

Read [docs/connecting-to-nas-timescaledb.md](docs/connecting-to-nas-timescaledb.md) before connecting to any database. It holds the host and port for each client location, the roles to use, and Dave's rules. The most important rules are listed below.

1. Never connect as `postgres`.
2. Use `trading_ro` for read-only work. Use `market_stream` only to run this service or test its write path.
3. Never write test rows into `stock_bars` or `stock_trades_real_time` without Dave's explicit approval.
4. Never print, log, or commit passwords or `.env`.

The schema lives in `data/` and must be applied in order: `db_create.sql`, then `db_create2.sql`, then `db_create3.sql`. The first file creates the hypertables and the portfolio and order tables. The second creates the `stock_bars_5min` continuous aggregate. The third adds its index and refresh policy.

## Architecture

`main.py` is the whole runtime. `main()` calls `asyncio.run(sub_bars())`, and `sub_bars()` does the following.

1. It runs `test_socket()` from `helpers/datastream_helper.py` against both the crypto and stock stream URLs. This pre-flight check authenticates and subscribes once, so the program exits early when Alpaca reports "connection limit exceeded".
2. It builds one `StockDataStream` and one `CryptoDataStream` through `start_sub()`. Both clients subscribe to bars and updated bars.
3. It runs four concurrent tasks in an `asyncio.TaskGroup`. If one task raises, the group cancels the others, and `main()` logs the error and exits with status 1.
   1. `start_stop_stock_stream` polls every 60 seconds. It starts the stock client inside the trading window and calls `stop_ws()` outside it. The window is weekdays from 04:00 to 20:00 US/Eastern, which covers extended hours. If the stock thread ends inside the window, the next poll starts it again.
   2. `update_symbols` re-reads the stock symbol list every `CHECK_FREQUENCY` (300 seconds). It re-subscribes the stock client when the list changes. Both refresh loops share `_refresh_symbols_loop()`.
   3. `run_crypto_stream` runs the crypto client in a thread through `run_wss_client`. If that thread ends without a shutdown request, the task raises `RuntimeError`. The process then exits, and Docker's `restart: unless-stopped` policy starts a fresh one.
   4. `update_crypto_symbols` does the same refresh as `update_symbols` for crypto.

Alpaca's `DataStream.run()` blocks, so the code always wraps it in `asyncio.to_thread`.

The refresh loop handles failures as follows.

1. The symbol lookup runs in a worker thread through `asyncio.to_thread`, so a slow database does not block the event loop.
2. `update_sub()` also runs in a worker thread. The SDK's subscribe and unsubscribe calls wait for Alpaca's own thread to answer, so the loop gives up after `UPDATE_SUB_TIMEOUT_SEC` (30 seconds).
3. If the lookup or `update_sub()` raises or times out, the loop logs the traceback. It keeps the current list, so the next cycle compares against that list and retries.
4. `update_sub()` unsubscribes only symbols that still have a handler. An earlier failed update can leave some symbols already removed, and the SDK raises `KeyError` for those.

A stream thread starts only when its client has at least one subscribed symbol. Without one, alpaca-py's `_run_forever()` spins on `asyncio.sleep(0)` and uses a full CPU core. `has_subscriptions()` checks the condition, and the stock poll and `run_crypto_stream` both wait until it is true. The refresh loop makes it true when it first finds symbols. `has_subscriptions()` and `update_sub()` read alpaca-py's private `_handlers` dict, so upgrading the pinned `alpaca-py` version requires checking them.

### Where the symbol lists come from

`get_stocks_to_track()` and `get_crypto_to_track()` in `helpers/database.py` both call `_get_symbols_to_track()`. It runs one `UNION` query, `_SYMBOLS_TO_TRACK_QUERY`, which combines two parts.

1. The first query returns symbols in `stock_targets` that have `weight > 0`, the matching `type` (`'stock'` or `'crypto'`), and an active `portfolio_configs` row.
2. The second query returns symbols in `orders` whose summed filled buy quantity exceeds summed filled sell quantity, filtered by `asset_class` (`'us_equity'` or `'crypto'`). It sums `filled_qty`, not `qty`, and it does not filter on status. A canceled order therefore counts 0, and a partly filled order counts only its filled shares.

The `filled_qty` column is text. The query treats any value that is not a finite number as NULL and ignores it silently. Examples include `''`, `'abc'`, `'NaN'`, and `'Infinity'`. The query also ignores any value whose magnitude is `1e100` or more, because summing such values can overflow `numeric`. The guard uses `pg_input_is_valid`, so the query needs PostgreSQL 16 or newer.

To change what the service tracks, change the database rows.

### Write path

1. `bar_data_handler` calls `add_bar_row_to_db`, which inserts into `stock_bars` with `interval = 1`.
2. `updatebar_data_handler` calls `update_bar_row_in_db`, which upserts the bar.

Stock bars and crypto bars both go into the same `stock_bars` table. Each bar opens a new database connection inside a `with` block, which closes it after the write.

Both functions write through `add_bar_to_stock_bars`, which runs `INSERT ... ON CONFLICT (symbol, "time") DO UPDATE`. A repeated bar therefore overwrites the stored row instead of raising `UniqueViolation`. Both handlers in `main.py` catch and log write errors, so one failed bar does not stop the stream.

`add_bar_row_to_db` accepts only an Alpaca `Bar`. Nothing in the code writes to `stock_trades_real_time`. The code does not subscribe to trades. The table still exists in `data/db_create.sql`.
