# Connecting to nas-timescaledb (for AI agents)

This file tells a coding agent how to connect market-stream, or an ad-hoc session, to the PostgreSQL + TimescaleDB server that runs on Dave's Synology NAS.
The deployment itself lives in the sibling repo `../nas-timescaledb/` (path relative to the market-stream folder).
Its `README.md` is the authoritative operations guide. This file is the short version for market-stream work.
The sibling repo is not mounted inside the market-stream dev container. An agent in the dev container cannot read it.

Facts in this file were checked on 2026-12-02. Sections 4, 5, 6, and 7 were updated on 2026-12-03.

## 1. Deployment status: check before you rely on it

1. Dave deployed the database container on 2026-12-01. Steps 1 to 18 of `nas-timescaledb/DEPLOY_CHECKLIST.md` passed.
2. Dave reported on 2026-12-03 that steps 19 to 23 are complete. Those steps include the source-address check (19), the reboot test (21), and starting market-stream on the NAS (23).
3. The server's start time on 2026-12-03 was 16:01 UTC, which matches the reboot test.
4. The server sees a connection from the dev container on Dave's PC as coming from `172.30.0.1`, which is the Docker bridge gateway. It does not see the PC's LAN address. Docker on the NAS rewrites the source address of LAN clients. As a result, `pg_hba.conf` matches LAN clients through its `172.30.0.0/24` rule, not its `192.168.1.0/24` rule.
5. All app tables were still empty on 2026-12-03. market-stream therefore had no symbols to track, and no bars had arrived yet.
6. The old database at `192.168.1.46:5434` is a different server. Do not confuse it with the NAS database.

## 2. Rules

1. Never connect as `postgres`. That role is the superuser, and Dave reserves it for admin work.
2. Use `trading_ro` for every read-only task, such as inspecting data or checking that bars arrive.
3. Use `market_stream` only when you run market-stream itself or test its write path.
4. Never write test rows into the live tables (`stock_bars`, `stock_trades_real_time`) without Dave's explicit approval.
5. Never ask for, print, log, or commit a password. Dave supplies passwords through `.env` or an environment variable.
6. Never commit `.env`. It is already listed in `.gitignore`.
7. The SSH alias `NAS-claude` gives read-only shell access as user `dphanks`, without sudo. Do not try to modify anything on the NAS. Dave runs every `sudo` and `docker` command on the NAS himself, and he must approve every upload and every service start.
8. Never delete anything on the NAS.

## 3. Connection values

The database name is `mlmarketdata`. The server runs in UTC.

The host and port depend on where the client runs.

| Client location | Host | Port | Notes |
|---|---|---|---|
| Dave's PC (bare Python, psql, pgAdmin) | `192.168.1.85` | `5433` | The NAS LAN address. Port 5432 on the NAS belongs to DSM's own PostgreSQL and refuses connections. |
| market-stream dev container on Dave's PC | `192.168.1.85` | `5433` | Docker Desktop containers reach the LAN directly. The `forwardPorts: [5434]` entry in `.devcontainer/devcontainer.json` is a leftover and is not needed. |
| A container on the NAS that joined the `trading-net` network | `timescaledb` | `5432` | The container name resolves through Docker DNS. Inside Docker the server listens on 5432. |

The roles available to an agent are listed below.

| Role | Purpose | Privileges |
|---|---|---|
| `trading_ro` | Read-only inspection | `SELECT` on every app table and on `stock_bars_5min`. |
| `market_stream` | The market-stream app | `SELECT, INSERT, UPDATE` on `stock_bars`. `SELECT, INSERT` on `stock_trades_real_time`. `SELECT` on `portfolio_configs`, `stock_targets`, `orders`, and `company`. Nothing else. Connection limit 20. |

The passwords live on the NAS in `/volume1/dockerConfigs/timescaledb/secrets/`. Those files are owned by UID 70 with mode 600, so only Dave can read them with `sudo cat`. Ask Dave to put the password into `.env` or into the `PGPASSWORD` environment variable.

## 4. The market-stream `.env` values

market-stream reads its database settings from `.env` through python-dotenv. Variables that are already set in the environment win over `.env`, because `load_dotenv()` runs with `override=False`.

As of 2026-12-03, `market-stream/.env` points at the NAS database as `market_stream` on port 5433. It matches the first block below. Ask Dave before you change it.

Use these values to run market-stream on Dave's PC against the NAS database.

```
MS_DB_URL=192.168.1.85
MS_DB_PORT=5433
MS_DB_NAME=mlmarketdata
MS_DB_USER=market_stream
MS_DB_PWD=<Dave supplies this>
```

Use these values in the NAS env file when market-stream runs as a container on `trading-net`.

```
MS_DB_URL=timescaledb
MS_DB_PORT=5432
MS_DB_NAME=mlmarketdata
MS_DB_USER=market_stream
MS_DB_PWD=<Dave supplies this>
```

`MS_DB_URL` holds a host name or IP address. It is not a connection URL.

## 5. Test the connection

Run the tests in this order. Each test narrows down a different failure.

### 5.1 Check that the port is reachable

This test needs no password and writes nothing.

```sh
python -c "import socket; s=socket.create_connection(('192.168.1.85', 5433), 3); print('OPEN'); s.close()"
```

The expected output is `OPEN`. A timeout means the PC cannot reach the NAS. See section 7.

### 5.2 Log in and run a read-only query

psql is not installed on Dave's PC. Use one of the two options below.

Option A uses Python. It needs `psycopg` from `requirements.txt` (install it with `pip install -r requirements.txt` in a virtual environment or in the dev container). Run it from the market-stream folder.

```sh
PGPASSWORD='<trading_ro password>' python -c "
import psycopg
with psycopg.connect(host='192.168.1.85', port=5433, dbname='mlmarketdata', user='trading_ro') as c:
    print(c.execute('SELECT current_user, now(), version()').fetchone())
    print(c.execute('SELECT symbol, max(time) FROM stock_bars GROUP BY symbol ORDER BY 2 DESC LIMIT 10').fetchall())
"
```

psycopg reads `PGPASSWORD` from the environment, so the password never appears in the code. The expected first line shows `trading_ro`, a UTC timestamp, and `PostgreSQL 18`.

An agent's shell is a separate process from Dave's VS Code terminal. A `PGPASSWORD` that Dave exports in his terminal is not visible to the agent. Ask Dave to run this test himself, or skip it when test 5.3 already passed.

Option B uses Docker Desktop, which is installed on Dave's PC. It runs psql in a throwaway container and prompts for the password.

```sh
docker run --rm -it postgres:18-alpine psql "host=192.168.1.85 port=5433 dbname=mlmarketdata user=trading_ro"
```

### 5.3 Check market-stream's own credentials

This test confirms that the `market_stream` role can log in and can read the tracking tables. It writes nothing. Run it from the market-stream folder after Dave has updated `.env`.

```sh
python -c "
from helpers.database import get_stocks_to_track, get_crypto_to_track
print('stocks:', get_stocks_to_track())
print('crypto:', get_crypto_to_track())
"
```

The expected output is two tuples of symbols. An empty tuple means the login worked but no active portfolio targets exist yet.

On 2026-12-03 this test returned two empty tuples. Every app table on the NAS database had zero rows, because nobody had copied data over from the old server.

## 6. Schema facts that change how market-stream behaves

1. `stock_bars` has the constraint `UNIQUE (symbol, "time")`. A duplicate bar can arrive after a stream reconnect. `add_bar_to_stock_bars()` handles it with `INSERT ... ON CONFLICT (symbol, "time") DO UPDATE`, which overwrites the stored bar. `update_bar_row_in_db()` uses the same upsert. Both bar handlers in `main.py` log and drop a bar when its write fails, so one database error does not stop the stream. This fix was made on 2026-12-03 and covers item 1 of "Recommended app changes" in `nas-timescaledb/README.md`.
2. The `market_stream` role allows at most 20 connections. market-stream opens a new connection for every bar. `add_bar_row_to_db()` and `update_bar_row_in_db()` open it in a `with` block, so psycopg closes it after each bar, even when the write fails. This fix was made on 2026-12-03 and covers item 2 of "Recommended app changes". If the server still reports `too many connections for role "market_stream"`, look for another code path that opens connections without closing them.
3. The `market_stream` role cannot refresh `stock_bars_5min`. The function `refresh_stock_bars_5min()` in `helpers/database.py` fails with a permission error under this role. A TimescaleDB refresh policy on the server refreshes the aggregate automatically.
4. `volume` and `size` are `double precision`, and `conditions` is `text[]`. These types match what Alpaca sends.
5. The connection does not use TLS. The login is protected by `scram-sha-256`, but query traffic crosses the LAN unencrypted.

## 7. Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `connection refused` on port 5432 | You used the default port. DSM's own PostgreSQL holds 5432 on the NAS loopback. | Use port 5433 from the LAN. |
| Timeout on port 5433 | The PC is not on the home LAN, or a VPN client blocks LAN traffic. Mullvad VPN and Tailscale are installed on Dave's PC. | Ask Dave to confirm he is on the home LAN. Mullvad must have "Local network sharing" enabled. |
| `pg_hba.conf rejects connection for host "<addr>"` | The client address is outside both allowed subnets (`192.168.1.0/24` and `172.30.0.0/24`). LAN clients normally arrive as `172.30.0.1` (see section 1, item 4), so this error is unlikely from the LAN. | Report the address to Dave. Do not ask him to widen `pg_hba.conf` without his own decision. |
| `password authentication failed for user ...` | The password is wrong, or it has a trailing newline or quote. | Ask Dave to re-copy the password from the secrets file. |
| `permission denied for table ...` | The role lacks that privilege. Section 3 lists what each role may do. | Use the right role. Do not ask for wider grants without Dave's decision. Grants are defined in `nas-timescaledb/init/05-grants.sql`. |
| `permission denied for database "mlmarketdata"` | The role has no `CONNECT` grant. Only `market_stream`, `ml_trader`, `trading_ro`, and `cagg_refresher` have it. | Use one of the roles in section 3. |
| `too many connections for role "market_stream"` | Leaked connections. The bar write path closes its connections as of 2026-12-03, so look for another code path. See section 6, item 2. | Ask Dave to run the cleanup query in `nas-timescaledb/README.md`, "Troubleshooting". |
| `could not translate host name "timescaledb"` | The client is not a container on `trading-net`. | From the PC, use `192.168.1.85:5433`. On the NAS, start the container with `--network trading-net`. |

## 8. Further reading

All paths below are in the sibling repo `../nas-timescaledb/`.

1. `README.md`, "Connecting the apps", covers connection settings and running market-stream on `trading-net`.
2. `README.md`, "Recommended app changes", lists the market-stream fixes which the deployment deliberately left undone. Items 1 and 2 were done in market-stream on 2026-12-03.
3. `README.md`, "Duplicate bars and the unique constraint", explains the `UniqueViolation` trade-off.
4. `SCHEMA_CHANGES.md` lists every column type that changed from the original `data/db_create*.sql` scripts.
5. `init/05-grants.sql` holds the exact privileges for each role.
