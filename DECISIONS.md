# Documented design decisions

| Decision | Where | Likely reason | Confidence |
|---|---|---|---|
| Keep the public session API paper-only (`PAPER`/`VIRTUAL`) | `app/main.py` | Safety while broker/live reconciliation is unfinished | High |
| Require final signal score >= 7 | `app/analyzer/config.py` | Stricter quality gate and auditability | High |
| Use 09:30 warm-up, 11:45 morning cutoff, 14:00 restart, 15:15 no-entry, 15:20 force exit, 15:30 audit | `app/analyzer/config.py` | Avoid opening/lunch/late-day liquidity and settlement risk; reason partly inferred | High for behavior, Med for rationale |
| Use Upstox WebSocket plus REST warm-up | `app/services/websocket_client.py`, `app/services/market_data_service.py` | Live ticks need low latency while indicators need history | High |
| Decouple recorder and persistence from tick processing | `app/services/parquet_recorder.py`, `app/services/trading_manager.py` | Protect market-data latency; rationale is explicit in comments | High |
| Use Parquet/DuckDB sidecar for replay | `app/services/parquet_recorder.py`, `scripts/run_session_backtest.py` | Columnar, repeatable research without changing live state; likely reason | High |
| Use a shared clock abstraction for replay/live | `app/utils/clock.py`, `app/services/trading_manager.py` | Deterministic replay and no lookahead | High |
| Enforce depth/spread/OFI gates before option entry | `app/analyzer/config.py`, `app/services/trading_manager.py` | Avoid illiquid or adverse books; rationale inferred | High behavior, Med rationale |
| Model L2 fills, latency, partial fills, impact, and statutory fees in simulator | `app/services/fill_simulator.py` | More realistic paper/backtest P&L; explicit in class docs | High |
| Store stable session/strategy/opportunity identifiers with signals/trades | `app/services/trading_manager.py`, `app/models/trade.py` | Joinable forensic audit trail; likely reason | High behavior, Med rationale |
| Queue Mongo writes and retain a disk journal | `app/services/trading_manager.py`, `app/services/persistence_safety.py` | Restart durability without blocking tick path | High |
| Normalize new Mongo datetime boundaries to UTC | `app/utils/mongo_time.py`, `app/services/persistence_safety.py` | Prevent mixed naive/aware comparison errors; explicit recent repair | High |
| Defer strategy changes until a multi-session research cohort | `app/analytics/research_workflow.py`, `scripts/daily_research_workflow.py` | Avoid overfitting one session; likely research policy | Med |
