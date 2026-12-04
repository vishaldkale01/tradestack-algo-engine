# TradeStack / algo-execution-service

## 1. Purpose and current phase

This repository is an asynchronous Bank Nifty/Nifty options analysis and execution service using Upstox market data (`README.md`, `app/services/websocket_client.py`). It builds one-minute candles, evaluates configured setups, applies risk and market-depth gates, simulates paper fills, and persists trades/signals for review. The public FastAPI start contract accepts only `PAPER` and `VIRTUAL` (`app/main.py:25-29`); the control-panel response declares `paper_only: true` (`app/main.py:126-150`). Live broker code exists, but this project is development/paper mode only. Nothing should be treated as live trading.

## 2. Architecture

```text
Upstox V3 WebSocket / REST warm-up
          |
          v
UserTrader / TradingManager (app/services/trading_manager.py)
          |
  ticks -> candles -> indicators/context
          v
TrendAnalyzer + strategy classes + 13-stage filters
          |
CALL / PUT / NO-TRADE + score and rejection diagnostics
          v
RiskEngine -> cooldown/daily loss/position-size/depth gates
          v
Option-chain strike selection -> OrderExecutionService or FillSimulator
          v
ActiveTradeContext / PositionManager -> SL, BE, profit lock, trailing, exit
          |
MongoDB trades/signals/snapshots/audit + Redis state + Parquet recorder
```

The HTTP service is started in `app/main.py`; commands are published to Redis and consumed by `TradingManager` (`app/main.py`, `app/services/redis_manager.py`, `app/services/trading_manager.py`). `UserTrader` owns feed ingestion, analyzer state, option subscriptions, simulated orders, persistence queues, watchdogs, and session shutdown (`app/services/trading_manager.py`). Candle/indicator calculation is in `app/analyzer/indicators.py`, `app/analyzer/context.py`, and `app/analyzer/trend_analyzer.py`. Broker interaction is in `app/services/order_execution_service.py`; high-fidelity paper matching is in `app/services/fill_simulator.py`. Lifecycle exits are in `app/services/trade_lifecycle_manager.py`; risk controls are in `app/services/risk_engine.py`. Market recording/replay is in `app/services/parquet_recorder.py`, `app/services/parquet_market_data_writer.py`, `app/utils/replay_runner.py`, and `scripts/run_session_backtest.py`.

## 3. Folder structure

- `app/main.py`: FastAPI lifecycle and read-only/control endpoints.
- `app/analyzer/`: indicators, market context, strategy implementations, scoring, filters, diagnostics, and decision outcomes.
- `app/services/`: orchestration, Upstox clients, order/fill simulation, lifecycle/risk, recording, persistence, Redis, and manifests.
- `app/models/`: Pydantic trade, signal, and snapshot models (`app/models/trade.py`).
- `app/utils/`: clocks, timezone conversion, logging, replay helpers, memory DB, and Mongo time normalization.
- `app/analytics/`: research/session aggregation (`app/analytics/research_workflow.py`).
- `scripts/`: operational diagnostics, backtests, forensic reports, recorder tools, and daily research workflow.
- `tests/`: unit, integration-style, replay, recorder, risk, lifecycle, and research regression tests.
- `data/market_data/`: date/session Parquet recordings and metadata when recorder is enabled.
- `scratch/`, `reports/`, `logs/`: journals, generated reports, and runtime artifacts; contents are environment/session dependent.
- `docs/`: supporting technical documentation (third-party PDFs and raw market data dumps are excluded from public releases; see `README.md` for bibliographic citations).

## 4. Signal logic

The single source of defaults is `app/analyzer/config.py`; the implementation is `app/analyzer/trend_analyzer.py` plus `app/analyzer/strategies.py`, `app/analyzer/filters.py`, `app/analyzer/scoring.py`, and `app/analyzer/signal_builder.py`.

Indicators include EMA5/9/21/50, VWAP, ALMA(9), Supertrend(10,3), RSI(14), ADX(14), ATR(14), MACD(12,26,9), Stochastic(14,3,3), Bollinger Bands(20,2), CPR, Dow/fractal context, and Z-score (`README.md`, `app/analyzer/indicators.py`). The analyzer maintains 5m/15m higher-timeframe context and applies feature flags such as HTF confirmation, RSI barriers, depth/OFI gating, ALMA/candle overextension guards, and counter-trend protections (`app/analyzer/config.py`).

Signals are generated only when the selected setup and time window pass the filter chain and the final score is at least `Config.MIN_SCORE == 7` (`app/analyzer/config.py`). Direction is `BUY_CALL`, `BUY_PUT`, or no actionable signal; rejected/ignored decisions retain diagnostics and reasons (`app/analyzer/decision_outcome.py`, `app/analyzer/diagnostics.py`). Time gates are 09:30–11:45 and 14:00–15:30, with `NO_NEW_ENTRY_AFTER=15:15` (`app/analyzer/config.py`). Enabled setup flags and setup score table are configuration, not dynamic strategy generation (`app/analyzer/config.py`, `app/analyzer/strategies.py`).

## 5. Risk and exit logic

- Risk defaults are capped at 2% per trade and 5% daily loss; the API validates those maxima (`app/main.py`, `app/services/risk_engine.py`).
- One active trade per session, cooldowns after stop-loss/direction flip/post-exit, and kill-switch state are enforced by `RiskEngine` and `TradingManager` (`app/services/risk_engine.py`, `app/services/trading_manager.py`).
- `ActiveTradeContext` evaluates option/index prices and returns exit actions (`app/services/trade_lifecycle_manager.py`). Current code defaults are configured through `app/services/trading_manager.py` and lifecycle construction; the documented milestones are initial SL/target, break-even at 1.0 ATR, profit lock/partial milestone at 1.2 ATR, trailing activation at 1.5 ATR, and target handling at the configured target multiplier. Exact live/replay values must be verified against the session config because `app/analyzer/config.py` currently defines `SL_MULTIPLIER=1.5` and `TARGET_MULTIPLIER=2.25`.
- Exit reasons represented in code include `STOP_LOSS`, `TRAILING_STOP_LOSS`, `TARGET_TRAIL_HIT`, `PROFIT_LOCK`, `BREAK_EVEN`, `TARGET_HIT`, and forced/session exits (`app/services/trade_lifecycle_manager.py`, `app/services/trading_manager.py`).
- Position sizing and statutory charge estimation are implemented in `app/services/risk_engine.py`, `app/services/trading_manager.py`, and `app/services/fill_simulator.py`.

## 6. Execution

`OrderExecutionService` calls Upstox V2 order endpoints only when `paper_trading=False`; paper mode returns simulated order IDs (`app/services/order_execution_service.py`). The public API prevents selecting `LIVE` (`app/main.py`). Entry handling in `TradingManager` applies option quote/depth/spread checks and paper pricing; exits resolve fresh quotes and must not invent missing prices (`app/services/trading_manager.py`, `app/services/persistence_safety.py`). `OrderBookFillSimulator` models L2 levels, latency, queue/depth consumption, partial fills, market impact, and Indian fees (`app/services/fill_simulator.py`). Cached LTP and quote freshness are tracked in trade fields (`app/models/trade.py`, `app/services/trading_manager.py`).

## 7. Data and MongoDB

The configured database is `upstox_trading` (`.env.example`, `app/database.py`). The following collection contracts are visible in code; fields not explicitly validated by a model are marked as schema-sensitive.

| Collection | Main fields / writer | Known quality notes |
|---|---|---|
| `trades` | `VirtualTrade` fields: `trade_id`, user/session/strategy/opportunity IDs, symbol/label/type/mode, status/quantity, nested `entry`, `exit`, `risk_params`, `pnl`, timestamps; writes through `TradingManager` and `persistence_safety.py` | Historical documents may contain legacy timestamp/exit-source variants; verify before aggregating. |
| `signals` | session/user/strategy/opportunity IDs, instrument, timestamp, strategy, direction, confidence, status, rejection reason, technical context, AI validation; `TradingManager` writes and journals | Rejected and executed decisions use different status/reason combinations; schema is not centralized in one Mongo model. |
| `snapshots` | symbol, timestamp, spot price, decision/rejection, option-chain summary, CPR; `MarketSnapshot` and `TradingManager` | Availability depends on active session and persistence timing. |
| `observations` | Research workflow documents, observation ID, date/session, findings/evidence/status, improvement plan/backlog fields (`app/analytics/research_workflow.py`, `scripts/daily_research_workflow.py`) | Research schema is application-defined and should be treated as evolving. |
| `virtualtrades` | Legacy/alternate paper-trade collection referenced by older tools and models | Exact current writer and production use are UNKNOWN - needs confirmation. |
| `audit_logs` | timestamped lifecycle/evaluation/audit payloads written by `app/services/audit_logger.py` and manager paths | Timestamp normalization and historical mixed timezone values require care. |

Redis stores command transport, short-lived risk/session state, and optional market-data stream data (`app/main.py`, `app/services/redis_manager.py`, `app/services/redis_stream_manager.py`). Parquet is the intended durable market-data source for replay, date-partitioned under `data/market_data/`; metadata/manifests are produced by `app/services/parquet_recorder.py` and `app/services/session_manifest.py`.

## 8. Configuration

Environment variable names (values intentionally omitted): `UPSTOX_API_KEY`, `UPSTOX_API_SECRET`, `UPSTOX_REDIRECT_URI`, `MONGODB_URI`, `DATABASE_NAME`, `PORT`, `HOST`, `WS_RECONNECT_DELAY`, `WS_MAX_RETRIES`, `LOG_LEVEL` (`.env.example`). Runtime session controls are request fields in `app/main.py` and analyzer defaults in `app/analyzer/config.py`. Strategy identity is `Config.STRATEGY_VERSION` and is copied into session/signals/trades for audit comparisons.

## 9. How to run

Install Python 3.12+ dependencies from `requirements.txt`; provide MongoDB and Redis services. Start the API with `uvicorn app.main:app --host 0.0.0.0 --port 8000` (or `python app/main.py`). Start a paper/virtual session through `POST /start-trading`; stop with `POST /stop-trading` (`app/main.py`, `README.md`). Never pass live credentials to logs or commit them. List/run backtests with `python scripts/run_session_backtest.py --list-dates` and `python scripts/run_session_backtest.py --date YYYY-MM-DD --speed 0 --lots 1` (`scripts/run_session_backtest.py`). Run daily research with `python scripts/daily_research_workflow.py` after reviewing its arguments. Run tests with `pytest tests/ -v`.

## 10. Testing and backtesting

The test suite covers analyzer pipeline, parity clocks, lifecycle/risk, fill simulation, recorder/finalization, replay services, Mongo diagnostics/time, paper-only startup, session manifests, and research workflow (`tests/`). Backtest and forensic scripts exist for recorded sessions (`scripts/run_session_backtest.py`, `scripts/research_entry_quality_replay.py`, `scripts/forensic_*.py`). Missing or incomplete areas include a universally reproducible live Upstox integration test, complete Mongo schema migration tests, and a guaranteed end-to-end replay of every recording size. Test count stated by the repository instructions must be verified at execution time; do not assume an old count.

## 11. Known issues and technical debt

1. `VirtualTrade` and several models still default timestamps with `datetime.now()` (`app/models/trade.py`); clock parity is safer in trading paths, but model construction and historical records need audit.
2. `app/analyzer/config.py` and older README language disagree on some ATR/target values; session config must be captured with each report.
3. The `BASE_SCORES` mapping contains a duplicate `EMA_RETEST` key (`app/analyzer/config.py`), so the latter value wins silently.
4. `virtualtrades`/legacy collection ownership is unclear (`app/models/trade.py`, scripts); this can split paper history.
5. Mongo schemas are spread across Pydantic models, manager payloads, and scripts; schema drift is possible.
6. Replay/metadata validation has historically disagreed about canonical metadata filenames and progress; bounded diagnostics are required before causal conclusions (`scripts/run_session_backtest.py`, `app/utils/replay_runner.py`).
7. Recorder initialization uses wall-clock construction in places (`app/services/parquet_recorder.py`); date partitioning can be wrong around timezone/session boundaries.
8. Broker order code contains a live path even though public API is paper-only; accidental enablement would be high impact (`app/services/order_execution_service.py`, `app/main.py`).
9. Charge and fill calculations differ between simple paper handling and the L2 simulator; reports must state which source was used (`app/services/trading_manager.py`, `app/services/fill_simulator.py`).
10. Redis/Mongo availability failures can make dashboard state appear unavailable even while local counters continue; operational health and data freshness need separate interpretation (`app/main.py`, `app/services/trading_manager.py`).

## 12. Open questions

- UNKNOWN - needs confirmation: Is `virtualtrades` still written in any production/paper path, or only retained for compatibility?
- UNKNOWN - needs confirmation: Which exact ATR/target multipliers are approved for the current deployed session configuration?
- UNKNOWN - needs confirmation: What is the canonical metadata filename/contract for every Parquet recording generation?
- UNKNOWN - needs confirmation: Are all historical Mongo timestamps now normalized, or only new writes?
- UNKNOWN - needs confirmation: Is Redis intended as a durable market-data source or only coordination/cache?
- UNKNOWN - needs confirmation: Which exact Upstox API version/endpoint is approved for any future live rollout?
