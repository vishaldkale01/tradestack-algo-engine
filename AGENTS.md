# 🤖 AI Agent Engineering & Architecture Guidelines

> **Repository**: `algo-execution-service`
> **Application**: Asynchronous Algorithmic Options Execution & Backtesting Engine for Indian Derivatives (NSE: BANKNIFTY / NIFTY 50)
> **Target Python Version**: Python 3.12+
> **Primary Frameworks**: `asyncio`, `FastAPI`, `Motor` (MongoDB), `redis.asyncio`, `DuckDB`, `PyArrow`, `pytest`

---

## 1. ⚠️ Non-Negotiable Invariants (Golden Rules)

Any agent modifying this codebase **MUST STRICTLY ADHERE** to these invariants. Violating any of these rules will result in immediate strategy corruption, financial risk, or test regression.

### 🚫 Rule 1: NEVER Alter Strategy Rules, Setups, or Thresholds
- Do **NOT** modify or relax entry formulas, indicator weights, or threshold gates in [`app/analyzer/trend_analyzer.py`](app/analyzer/trend_analyzer.py) unless explicitly instructed by the user.
- The `MIN_SCORE >= 7` cutoff gate, ADX > 40 momentum requirements, regime-specific setups, and the 13-stage filter chain must remain **100% intact**.
- The 11 core strategy setups must remain preserved:
  1. `MOMENTUM_ENTRY`
  2. `VWAP_BOUNCE`
  3. `EMA_CROSSOVER`
  4. `BREAKOUT`
  5. `RANGE_BOUNCE`
  6. `SQUEEZE_BREAKOUT`
  7. `REVERSAL_EXHAUSTION`
  8. `MULTI_TF_CONFLUENCE`
  9. `ORB_BREAKOUT`
  10. `DIVERGENCE_REVERSAL`
  11. `PULLBACK_CONTINUATION`

### 🚫 Rule 2: NEVER Alter Core Risk Limits & Stop Multipliers
- Max risk per trade (default 2% of capital), max daily loss (5% of capital), and capital drawdown kill switches in [`app/services/risk_engine.py`](app/services/risk_engine.py) must never be bypassed.
- Default ATR stop multipliers in [`app/services/trade_lifecycle_manager.py`](app/services/trade_lifecycle_manager.py) are:
  - Stop Loss: `1.0 * ATR`
  - Breakeven Move: `1.0 * ATR`
  - Partial Exit (50% qty): `1.2 * ATR`
  - Trailing Stop: `1.5 * ATR`
  - Target Hit: `2.0 * ATR`

### 🚫 Rule 3: NEVER Block the Market Data Path on Database or Network I/O
- Market tick processing in [`app/services/trading_manager.py`](app/services/trading_manager.py) holds `_market_data_lock`.
- **Database operations (MongoDB writes, snapshots, audit logs) must NEVER be awaited synchronously inside the tick processing path without a timeout or delegation to background workers.**
- Snapshots and audit logs must be persisted asynchronously or queued in non-blocking outbox journals.

### 🚫 Rule 4: NEVER Invent Fill Prices or Exit PnL on Missing Quotes
- If market depth or quotes are unavailable at exit time, do **NOT** invent arbitrary fallback prices (e.g., assuming entry price or 100.0).
- Unpriced exits must record `exit.price = None`, `exit.ltp_source = "UNAVAILABLE"`, and trigger `risk_engine.block_unpriced_entries()` until reconciled.

### 🚫 Rule 5: Maintain 100% Live vs. Replay Clock Parity
- **NEVER** call raw `datetime.now()` directly in trading logic or position management.
- Always use `self.clock.now()` via the [`IClock`](app/utils/clock.py) interface. This guarantees deterministic behavior during ultra-fast historical Parquet replay.

---

## 2. System Architecture & Key Components

```
                        ┌─────────────────────────────────┐
                        │   Upstox WebSocket / Parquet    │
                        │         Replay Source           │
                        └───────────────┬─────────────────┘
                                        │ (Ticks / L2 Depth)
                                        ▼
                        ┌─────────────────────────────────┐
                        │           UserTrader            │
                        │  (Tick Ingestion & Dispatch)    │
                        └───────┬───────────────┬─────────┘
                                │               │
          ┌─────────────────────┴──────┐ ┌──────┴────────────────────┐
          │      TrendAnalyzer         │ │     PositionManager       │
          │  - Indicators computed 1st │ │  - Live/Cached LTP check  │
          │  - 11 Strategy Setups      │ │  - Profit Lock / Trailing │
          │  - Gate Filters (Score>=7) │ │  - Safe DB persistence    │
          └────────────────────────────┘ └──────────────┬────────────┘
                                                        │
                        ┌───────────────────────────────┴─┐
                        │       Persistence Safety        │
                        │  - Disk Journal Outbox Retry    │
                        │  - Non-blocking Mongo worker    │
                        │  - Duplicate-aware recovery     │
                        └─────────────────────────────────┘
```

### Module Responsibilities:
1. **[`app/analyzer/trend_analyzer.py`](app/analyzer/trend_analyzer.py)**:
   - Computes technical indicators (`EMA5/9/21/50`, `RSI`, `ADX`, `ATR`, `SuperTrend`, `VWAP`, `Stochastics`, `CPR`, `Dow Theory`).
   - Caches indicators continuously in `state.last_indicators` (for real-time dashboard and snapshot freshness).
   - Evaluates setups and returns signal dictionary when all filters pass.

2. **[`app/services/trading_manager.py`](app/services/trading_manager.py)**:
   - Central coordinator orchestrating WebSocket/Replay feeds, indicator evaluation, position tracking, and persistence outboxes.
   - Implements diagnostic `check_watchdog()` for feed/evaluation gap detection.
   - Manages restart-durable outbox (`scratch/outbox_{user_id}.json`).

3. **[`app/services/position_manager.py`](app/services/position_manager.py)**:
   - Manages active trade entries, partial booking, trailing stops, and full market exits.
   - Resolves exit quotes via `resolve_exit_quote()` (<2.0s freshness guard).

4. **[`app/services/risk_engine.py`](app/services/risk_engine.py)**:
   - Enforces daily loss limits, per-trade position sizing, and kill switches.
   - Manages 24-hour Redis TTL keys and in-memory local state fallbacks.

5. **[`app/services/fill_simulator.py`](app/services/fill_simulator.py)**:
   - Realistic L2 order book matching engine with depth consumption and queue position tracking.
   - Computes accurate Indian derivatives statutory charges (STT, GST, SEBI, exchange fees).

6. **[`app/services/parquet_recorder.py`](app/services/parquet_recorder.py)**:
   - Async sidecar recording market tick events to DuckDB Parquet datasets.
   - Deduplicates frames using `QUALIFY row_number()` and supports ultra-fast vectorized replay.

7. **[`app/services/persistence_safety.py`](app/services/persistence_safety.py)**:
   - Atomic, idempotent trade writes to MongoDB.
   - `recoverable_trade()` prevents resurrecting stale trades during crash recovery.

---

## 3. Important Operating Schedules (IST)

- **09:15**: Market Open — Feed connection & initial warmup.
- **09:20**: Strategy Evaluation Starts (first 5 minutes skipped for opening volatility).
- **15:15**: `NO_NEW_ENTRY_AFTER` — Hard gate blocking new trade signals.
- **15:20**: `FORCE_EXIT_ALL_AT` — Automatic force exit for all open positions.
- **15:30**: `EOD_AUDIT_AT` — Final end-of-day reconciliation and open trade audit.
- **17:05**: `RECORDER_FINALIZE_AT` — DuckDB Parquet writer close & footer emission.

---

## 4. Testing & Verification Requirements

Whenever making changes to this codebase, you **MUST** run the full test suite and confirm that **all 112 tests pass** with zero failures.

### Running the Test Suite:
```powershell
# Always specify tests/ directory to avoid collecting scratch reports
pytest tests/ -v
```

### Running Backtests:
```powershell
# List available recorded market sessions
python scripts/run_session_backtest.py --list-dates

# Run an ultra-fast backtest on a specific session
python scripts/run_session_backtest.py --date 2026-08-18 --speed 0 --lots 1
```

### Running MongoDB Diagnostics:
```powershell
# Run the read-only gap diagnostic tool
python scripts/mongodb_diagnostics.py --date 2026-09-29 --start 11:18:39 --end 12:53:10
```

---

## 5. Coding Style & Conventions

1. **Async Safety**: Always use non-blocking `asyncio` constructs. Never use `time.sleep()` in core async loops (use `await asyncio.sleep()`).
2. **Date & Timezone**: All internal operations align with **IST (Asia/Kolkata)**. Use `app.utils.timezone.to_ist()` when converting UTC or timestamps.
3. **Pydantic Models**: Ensure data validation models in [`app/models/trade.py`](app/models/trade.py) remain backward compatible with BSON document schemas.
4. **Idempotence**: Database operations must be safe to retry multiple times without creating duplicate records or corrupted lifecycle states.
