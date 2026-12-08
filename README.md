This project gets 1 min bars and real-time data from alpaca and writes them to a database.

# Installation

1. Start the container.
This project utilizes Dev Containers extension for Visual Studio Code.  If you're running VS code start up is as follows.
- Start Docker Desktop
- In VS Code, install Dev Containers extension
- Open this project in VS code
- F1 `Dev Containers: Rebuild Container`
If you're not running VS code, this project runs Python 3.12.  Python module versions are in requirements.txt

2. Create a postgreSQL server


3. Install the TimescaleDB extension

4. Create the tables, views, and refresh policy
   - Create the database and enable the timescaledb extension
   ```
   CREATE DATABASE mlmarketdata;
   \c mlmarketdata
   CREATE EXTENSION IF NOT EXISTS timescaledb;
   ```
   - in psql run the following files:  
      -  `\i ./data/db_create.sql`
      -  `\i ./data/db_create2.sql`
      -  `\i ./data/db_create3.sql`

7. Add a .env file to the root directory with the following constants:

```
MS_ALPACA_API_KEY = "Your API"
MS_ALPACA_API_SECRET = "YOUR_API_SECRET"
MS_DB_PWD = "DATABASE_PASSWORD"
MS_DB_URL="DATABASE URL"
MS_DB_PORT=5432
MS_DB_USER="DATABASE USER"
MS_DB_NAME="DATABASE NAME"
```

# Run

Run the program using the following command:   

`$ python main.py`

## Run on the NAS with Docker

On the Synology NAS, market-stream runs as a container next to the `timescaledb` project. `compose.yaml` and `Dockerfile` in this folder build and run it. The image copies the checked-out code, so the running version always matches `git log -1` in the clone.

### Requirements

1. The `timescaledb` project runs, and its `trading-net` network exists.
2. A file named `market-stream.env` sits next to `compose.yaml`, with mode 600 (`chmod 600 market-stream.env`). Git ignores this file. It needs these lines:

```
MS_DB_URL=timescaledb
MS_DB_PORT=5432
MS_DB_NAME=mlmarketdata
MS_DB_USER=market_stream
MS_DB_PWD=<market_stream password>
MS_ALPACA_API_KEY=<your Alpaca key>
MS_ALPACA_API_SECRET=<your Alpaca secret>
```

Docker reads this file differently from `python-dotenv`. Do not put spaces around `=`, and do not use quotes. Docker keeps quotes as part of the value.

On `trading-net`, the database is reachable as `timescaledb` on port 5432. The published port 5433 on the NAS address is only for clients outside Docker.

### First start and updates

Run these commands in the clone on the NAS:

```sh
git pull
sudo docker compose up -d --build
```

`git pull` fetches the newest commit. `--build` rebuilds the image from that code, and `up -d` replaces the running container with one from the new image. The log files in `logs/` and the database are not affected.

### Roll back to an earlier commit

```sh
git log --oneline -5
git checkout <commit>
sudo docker compose up -d --build
```

Run `git checkout main` and the same `up` command to return to the newest version.

### Logs

The application log is in `logs/app_YYYY-MM-DD.log` in the clone. The console output is available with `sudo docker logs market-stream`.

Each rebuild leaves the previous image behind as an untagged `<none>` image. Remove old images with `sudo docker image prune` when you no longer need them.

## Help info
To view other arguments a --help argument is available.

```
$ python main.py --help

usage: main.py [-h] [-v VERBOSITY] [--log-verbosity LOG_VERBOSITY]

Capture the market data in a database.

options:
  -h, --help            show this help message and exit
  -v VERBOSITY, --verbosity VERBOSITY
                        Set console output verbosity level. 0 None, 1 Errors, 2 Info, 3 Debug
  --log-verbosity LOG_VERBOSITY
                        Set log file verbosity level. Options are "DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL". Default is "INFO".
```

# Development

Install `requirements-dev.txt` to get `pytest`, `ruff`, and `pre-commit`.

```
$ pip install -r requirements-dev.txt
```

Run `python -m pytest` from the repo root to run the tests in `tests/`. The suite includes a lint test, so it also runs `ruff check .` and `ruff format --check .`. The SQL tests start a throwaway local PostgreSQL through the `pgserver` package. They never connect to the NAS database.

Run `pre-commit install` once per clone. After that, every commit runs `ruff check --fix` and `ruff format` automatically. Run `pre-commit run --all-files` to apply those same checks to the whole repository on demand.

# License

This project is licensed under the MIT License. See the [LICENSE](LICENSE) file for more details.