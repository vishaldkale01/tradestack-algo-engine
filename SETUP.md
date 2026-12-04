# Local setup: TradeStack algorithmic trading engine

This Python service analyzes market data, runs paper sessions, and records data for replay.
It runs behind the companion Node.js gateway on a private loopback boundary. These instructions do not enable live trading.

## Prerequisites

- Python **3.12** (tested with 3.12.14).
- MongoDB and Redis reachable locally.
- An Upstox developer application and your own Upstox account for live market data in paper mode.
- The companion [Node.js gateway](https://github.com/vishaldkale01/upstox_api_integration).
- Internet access for dependency installation and Upstox instrument/market data.

No credentials or historical option recordings are supplied. Tests use synthetic data.
Optional AI validation is off by default.

## Install

Clone this repository (`vishaldkale01/tradestack-algo-engine`) using the URL shown by GitHub's **Code** button
(private development origin: `vishaldkale01/algo-execution-service`). Enter the cloned directory, then:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

On Windows, use `py -3.12 -m venv .venv`, `.venv\Scripts\Activate.ps1`,
and `Copy-Item .env.example .env`.

Edit `.env`:

| Variable | Purpose |
|---|---|
| `MONGODB_URI` | MongoDB server URI; credentials belong only in your local environment |
| `DATABASE_NAME` | Database name, normally `upstox_trading` |
| `REDIS_URL` | Redis connection URL |
| `ENGINE_API_TOKEN` | Random shared gateway secret of at least 32 characters |
| `GEMINI_API_KEY` | Optional AI validation credential |

Generate the shared secret with `openssl rand -hex 32` or
`python -c "import secrets; print(secrets.token_hex(32))"`.
Set the **same** `ENGINE_API_TOKEN` in the gateway. Never put this secret in browser JavaScript.
The active database module reads `MONGODB_URI` and `DATABASE_NAME`, not `MONGO_URI` or `MONGO_DB`.

The gateway's `MONGO_DB` URI must select this same database, for example
`mongodb://127.0.0.1:27017/upstox_trading`.

## Start and verify

Start MongoDB and Redis first. Then:

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Configuration is checked at startup. A missing/placeholder engine secret prevents startup.
The service binds to loopback in this guide; do not expose port 8000 publicly.
HTTP endpoints, including `/health`, require the `X-Engine-Token` header.

Verify without placing a trade:

```bash
python -c "import os,httpx; from dotenv import load_dotenv; load_dotenv(); r=httpx.get('http://127.0.0.1:8000/health',headers={'X-Engine-Token':os.environ['ENGINE_API_TOKEN']}); r.raise_for_status(); print(r.json())"
```

Expected: `{'status': 'ok', 'paper_only': True}`.

Now complete the gateway's [setup guide](https://github.com/vishaldkale01/upstox_api_integration/blob/master/SETUP.md).
Sign in at `http://localhost:3000/login`, configure a **Paper** session, and start it from the dashboard.
The gateway supplies the authenticated account and broker token server-side.
Outside market hours, a running application may show no new market ticks.

## Tests and replay

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests/ -v
python scripts/run_session_backtest.py --help
python scripts/run_session_backtest.py --list-dates
```

Tests must not use production databases. Do not set `ALLOW_LIVE_DB_IN_TESTS=1`.
Recorded sessions are local files under `data/market_data/`; no dates are expected on a fresh clone.
Use the recorder/replay documentation to capture a complete session before backtesting.
There is no promise of profitability.

## Troubleshooting

- **401:** gateway and engine secrets differ, or the request lacks `X-Engine-Token`.
- **503 / startup failure:** verify environment variables and local MongoDB/Redis availability.
- **No historical data:** ensure both services use the same database.
- **Import/replay failure:** use Python 3.12 and the tested versions in `requirements.txt`.
- **Upstox authorization failure:** sign in again; tokens can expire independently of your dashboard session.

## Before publishing a copy

Read [PUBLIC_RELEASE.md](PUBLIC_RELEASE.md). Current-tree checks do not certify full Git history,
other branches, binary references, or deployment logs. Renaming does not remove old sensitive content.
