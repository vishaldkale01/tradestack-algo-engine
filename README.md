# TradeStack Algorithmic Trading Engine (`tradestack-algo-engine`)

> **Website:** https://tradestacks.dev
> **Execution Mode:** `PAPER` / `VIRTUAL` research mode only (`paper_only: true` in the public API contract)
> **Platform:** Upstox V2 REST API + V3 Protobuf WebSocket
> **Primary Assets:** Bank Nifty (`NSE_INDEX|Nifty Bank`) & Nifty 50 (`NSE_INDEX|Nifty 50`) Options
> **Runtime:** Python 3.12+ / FastAPI / Redis / MongoDB / DuckDB / PyArrow
> **System Architecture:** [SYSTEM_ARCHITECTURE.md](SYSTEM_ARCHITECTURE.md)
> **Market Data Capture & Replay Engine:** [MARKET_DATA_RECORDER_AND_REPLAY_ENGINE.md](MARKET_DATA_RECORDER_AND_REPLAY_ENGINE.md)

> [!IMPORTANT]
> **Research & Simulation Notice:** This repository is for quantitative research, software engineering, and reproducible paper-mode simulation only. It does **not** claim verified profitability, strategy edge, or live-trading readiness, and it is not financial or investment advice. The public FastAPI contract accepts only `PAPER` and `VIRTUAL` session modes.

---

## 1. Overview

`tradestack-algo-engine` is an asynchronous quantitative market-analysis, signal-processing, risk-gating, and paper-execution research engine developed independently from scratch for Indian equity index derivatives (**Bank Nifty** and **Nifty 50**).

Key engineering components:
- **Market Structure & Price Action:** 5-bar fractal swing highs/lows (Dow Theory bias) combined with daily-reset VWAP and multi-timeframe (5m / 15m) EMA21 trend confirmation.
- **Multi-Strategy Signal Pipeline:** 11 `BaseStrategy` classes producing structured setups evaluated through a post-signal filter chain.
- **Confidence Scoring Engine:** Evaluates candidate setups with PCR/OI alignment, RSI zone shifts, volume confirmation, and Z-score penalties against a minimum threshold of **`MIN_SCORE = 7`** (`app/analyzer/config.py`).
- **ATR Risk & Position Lifecycle (`ActiveTradeContext`):** Initial signal sizing via `SL_MULTIPLIER = 1.5` and `TARGET_MULTIPLIER = 2.25` (`app/analyzer/config.py`), paired with lifecycle milestones at `1.0x ATR` (break-even), `1.2x ATR` (50% partial exit for multi-lot positions and `+0.3x ATR` profit-lock floor), and `1.5x ATR` (trailing stop activation using a `1.2x ATR` trail buffer, tightened to `0.8x ATR` after target reach).
- **Risk Controls (`RiskEngine`):** Up to 2% risk per trade and 5% max daily loss kill switch enforced in the API contract, post-SL cooldowns, unpriced-exit entry blocks, and option spread/depth gating.
- **Deterministic Replay & L2 Fill Simulation:** Shared `IClock` abstraction (`SystemClock` / `SimulationClock`), DuckDB + ZSTD Parquet session recorder, and 5-level order-book fill simulation with latency and Indian statutory cost estimation (`OrderBookFillSimulator`).

---

## 2. Infrastructure & Architecture

### 2.1 Core Components
- **`app.main`**: FastAPI service exposing authenticated control and read-only inspection endpoints (`/health`, `/start-trading`, `/stop-trading`, `/control-panel/config`, `/trading-status/{user_id}`, `/market-snapshot/{user_id}`) via `X-Engine-Token` and Redis command publication.
- **`TradingManager`** ([`app/services/trading_manager.py`](app/services/trading_manager.py)): Central orchestrator consuming Redis commands and managing per-session `UserTrader` instances.
- **`UserTrader`**: Manages WebSocket/replay ingestion, 1-minute candle aggregation, option-chain refreshes, depth/risk gating, simulated fills, non-blocking persistence queues, and session watchdogs.
- **`WebSocketClient`** ([`app/services/websocket_client.py`](app/services/websocket_client.py)): Upstox V3 Protobuf WebSocket ingestion with exponential-backoff reconnection and eager option-chain re-sync.
- **`TrendAnalyzer`** ([`app/analyzer/trend_analyzer.py`](app/analyzer/trend_analyzer.py)): Modular analytical pipeline computing indicators, evaluating strategy classes, running filters, and scoring signals.
- **`ActiveTradeContext`** ([`app/services/trade_lifecycle_manager.py`](app/services/trade_lifecycle_manager.py)): Tick-level state machine for stop-loss, break-even, partial exit, profit lock, trailing stops, and target handling.
- **`RiskEngine`** ([`app/services/risk_engine.py`](app/services/risk_engine.py)): Redis-backed daily loss limit, session kill-switch lock, and unpriced-exit block manager.
- **`OrderExecutionService`** ([`app/services/order_execution_service.py`](app/services/order_execution_service.py)) & **`OrderBookFillSimulator`** ([`app/services/fill_simulator.py`](app/services/fill_simulator.py)): Paper/simulated execution and depth-aware backtest fill matching.
- **`AIValidator`** ([`app/services/ai_validator.py`](app/services/ai_validator.py)): Optional Gemini (`gemini-1.5-flash`) signal check, disabled by default (`USE_AI_VALIDATION = False`).

### 2.2 Data Flow
```mermaid
graph TD
    WS[Upstox V3 Protobuf WebSocket / Parquet Replay] -->|Ticks & L5 Depth| UT[UserTrader Session]
    UT -->|1-Min Candles| TA[TrendAnalyzer Engine]
    TA -->|Indicators & Dow Fractals| ST[11 Strategy Classes]
    ST -->|Candidate Signal| FC[Post-Signal Filter Chain]
    FC -->|Passed| SC[Scoring Engine: MIN_SCORE >= 7]
    SC -->|Approved Signal| RE[Risk Engine: Daily Loss & Cooldowns]
    RE -->|Approved| PM[Strike Selection & Depth Gating]
    PM -->|Valid Book| EX[Paper / Simulated Order Execution]
    EX -->|Active Context| LC[ActiveTradeContext: BE / Partial / Trail / Momentum Exit]
    LC -->|Exit Triggered| CL[Exit Quote Resolution & PnL Accounting]
    CL -->|Metrics & Audit| DB[(Redis TTL + MongoDB)]
```

---

## 3. Signal Processing & Strategy Pipeline

### 3.1 Indicators & Warmup
When connected to live market feeds, the engine warms up with up to **10 days of 1-minute historical index candles** via Upstox REST API (`app/services/market_data_service.py`). Computed indicators (`app/analyzer/indicators.py`) include:
- **VWAP:** Intraday cumulative typical-price VWAP resetting daily at `09:15` IST.
- **EMA Suite (5, 9, 21, 50):** Short-term momentum and trend alignment.
- **ALMA (9):** Arnaud Legoux Moving Average (`offset = 0.85`, `sigma = 6.0`) for overextension gating.
- **Supertrend (7, 3):** Directional trend state and reversal detection.
- **ADX (14), RSI (14), ATR (14), MACD (12, 26, 9), Stochastic (14, 3, 3), Bollinger Bands (20, 2), and 20-period Z-Score.**

### 3.2 Strategy Classes & Setups
- **Directional Bias:** Derived from 5-bar Dow Theory fractal swing highs/lows (`app/analyzer/market_structure.py`) combined with VWAP position and resampled 5m/15m EMA21 trends.
- **11 Strategy Classes (`app/analyzer/strategies.py`):**
  1. `ImpulseScalpStrategy` (`IMPULSE_SCALP`)
  2. `TrendPullbackContinuationStrategy` (`TREND_PULLBACK`, `TREND_CONTINUATION`, `MOMENTUM_ENTRY`)
  3. `CprBounceStrategy` (`CPR_BOUNCE`)
  4. `VwapBounceStrategy` (`VWAP_BOUNCE` — active `09:30–14:30` IST by default)
  5. `EmaRetestStrategy` (`EMA_RETEST` — active `09:20–12:30` IST by default)
  6. `SupertrendReversalStrategy` (`ST_REVERSAL`)
  7. `InsideBarBreakoutStrategy` (`INSIDE_BAR_BREAKOUT`)
  8. `BreakoutRetestStrategy` (`BREAKOUT_RETEST`)
  9. `CompressionBreakoutStrategy` (`COMPRESSION_BREAKOUT`)
  10. `DojiReversalStrategy` (`DOJI_TOP_REVERSAL`, `DOJI_BOTTOM_REVERSAL`)
  11. `ReversalFormationStrategy` (`DOUBLE_TOP`, `DOUBLE_BOTTOM`, `HS_BOTTOM`, and `HS_TOP` [disabled by default via `ENABLE_HS_TOP = False`])
  * Plus inline rule candidate `TREND_CONTINUATION_PUT_EXCEPTION` in `app/analyzer/trend_analyzer.py`.
- **Filters & Scoring (`app/analyzer/filters.py`, `app/analyzer/scoring.py`):** Applies feature-flag gates, time-window filters, counter-trend CALL/PUT guards, ADX floors, Z-score/Bollinger exhaustion guards, ALMA distance limits (`3.0 * ATR`), and confidence scoring (`MIN_SCORE = 7`). See `app/analyzer/config.py` for the authoritative defaults.

---

## 4. Paper Execution, Risk & Lifecycle Rules

### 4.1 Execution Modes
- **Paper / Virtual Mode (`PAPER` / `VIRTUAL`):** Runs real-time or replayed analysis, strike selection, spread/depth checks, and lifecycle state tracking without routing live broker orders.
- **Live Execution Status:** The public FastAPI contract (`app/main.py`) rejects `LIVE` mode. Although `OrderExecutionService` contains broker REST scaffolding, live execution is **not enabled or certified** and has documented broker-reconciliation gaps (`docs/research/live_execution_readiness.md`).

### 4.2 Order Sizing & Depth Gates
- **Lot Sizing:** `30` contracts/lot for Bank Nifty and `75` contracts/lot for Nifty 50 (`app/services/trading_manager.py`).
- **Entry & Exit Order Handling:** Replay simulator paths submit `MARKET` orders to `OrderBookFillSimulator`; non-simulator paper paths construct `LIMIT` entries with a 2% buffer (`round(option_ltp * 1.02, 1)`) when LTP is available (`MARKET` fallback otherwise), and exits submit `MARKET` orders subject to market liquidity.
- **Depth & Spread Gating:** Defaults require option bid-ask spread $\le 5.0$ points and top-5 cumulative ask quantity $\ge 30$ (`app/analyzer/config.py`, `app/main.py`).
- **Unpriced Exit Safety:** If exit quotes are unavailable or stale, exits record `price = None`, `ltp_source = "UNAVAILABLE"` and block subsequent entries until reconciled.

### 4.3 Lifecycle & Risk Defaults
- **Signal SL / Target (`app/analyzer/config.py`):** `SL_MULTIPLIER = 1.5 * ATR`, `TARGET_MULTIPLIER = 2.25 * ATR`.
- **Lifecycle Milestones (`app/services/trade_lifecycle_manager.py`):**
  - Break-Even move at `1.0 * ATR` MFE
  - Partial exit (50% qty on multi-lot positions) and `+0.3 * ATR` profit-lock floor at `1.2 * ATR` MFE
  - Trailing stop activation at `1.5 * ATR` MFE (`1.2 * ATR` trail buffer; tightened to `0.8 * ATR` after target reached)
  - Adverse 5-EMA / MACD-histogram momentum exit check (`app/analyzer/indicators.py`)
- **Risk Limits (`RiskEngine` & `app/main.py`):** Max `2%` risk per trade (`risk_per_trade <= 0.02`), max `5%` daily loss kill switch (`max_daily_loss <= 0.05`), 5-minute default post-SL cooldown, single active trade per session, and 86,400s Redis TTL keys.

---

## 5. Persistence & Session Phasing

### 5.1 MongoDB, Redis & Parquet
- **MongoDB (`upstox_trading`):** Active collections include `trades`, `signals`, `snapshots`, `audit_logs`, and research `observations` (plus compatibility helpers for legacy `virtualtrades`). Writes from the tick loop are bounded/queued via disk-backed outbox journals (`app/services/persistence_safety.py`).
- **Redis:** Command pub/sub (`trading:commands`), ephemeral daily risk locks/counters, and optional stream transport.
- **Parquet Recordings:** Date-partitioned tick/depth files written locally under `data/market_data/` (not distributed in this repository) alongside `session_metadata.json` and `session_manifest_*.jsonl` audit manifests.

### 5.2 Session Time Gates (IST, `app/analyzer/config.py`)

| Time (IST) | Session Phase | Behavior |
|:---|:---|:---|
| **09:15 – 09:30** | Pre-Market Warmup | Feed warmup and candle assembly; `is_time_valid()` blocks entries. |
| **09:30 – 11:45** | Morning Session | Signal generation permitted within setup windows. |
| **11:45 – 14:00** | Midday Cutoff | `is_time_valid()` blocks new entries; open positions remain monitored. |
| **14:00 – 15:15** | Afternoon Session | New signal evaluation re-enabled (`NO_NEW_ENTRY_AFTER = "15:15"`). |
| **15:15 – 15:20** | Position Runout | No new entries; open trades continue exit/trailing monitoring. |
| **15:20** | `FORCE_EXIT_ALL_AT` | Forced market exit for open positions and cancellation of pending orders. |
| **15:30** | `EOD_AUDIT_AT` | End-of-day audit check for unclosed trades. |

---

## 6. Setup, Tests & Replay

Follow [SETUP.md](SETUP.md) for Python 3.12 setup, `.env` configuration, MongoDB/Redis prerequisites, and local gateway integration.

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests/ -v
python scripts/run_session_backtest.py --help
python scripts/run_session_backtest.py --list-dates
```

* Tests run against synthetic fixtures; no real broker credentials or market recordings are included in this repository.
* Before publishing updates from private development to this public repository, follow [PUBLIC_RELEASE.md](PUBLIC_RELEASE.md).

---

## 7. References & Citations

This engine is implemented independently from scratch. The following books, technical standards, and research papers are cited as conceptual and quantitative references (third-party PDFs are intentionally excluded from this repository):

1. **Barry Johnson**, *Algorithmic Trading & DMA: An Introduction to Direct Access Trading Strategies* (4Myeloma Press, 2010) — execution algorithms (TWAP/VWAP/POV), market depth, price impact, and multi-factor scoring thresholds (`MIN_SCORE = 7`).
2. **National Stock Exchange of India (NSE / NCFM)**, *Technical Analysis Workbook* and *Bank Nifty Option Strategies* reference materials — indicator interpretation, reward-to-risk ratios, and option payoff structure.
3. **Emmanuel Bacry, Iacopo Mastromatteo, and Jean-François Muzy**, *"Hawkes Processes in Finance"*, *Market Microstructure and Liquidity* (2015), [arXiv:1502.04592](https://arxiv.org/abs/1502.04592) — point-process intensity and seasonality/throttled-data caveats.
4. **Bence Tóth, Yves Lempérière, Cyril Deremble, Joachim de Lataillade, Julien Kockelkoren, and Jean-Philippe Bouchaud**, *"Anomalous Price Impact and the Critical Nature of Liquidity in Financial Markets"*, *Physical Review X* **1**, 021006 (2011), [arXiv:1105.1694](https://arxiv.org/abs/1105.1694) — metaorder square-root impact and latent liquidity concepts.
5. **Fabrizio Lillo, Szabolcs Mike, and J. Doyne Farmer**, *"Theory for Long Memory in Supply and Demand"*, *Physical Review E* **71**, 066122 (2005), [arXiv:cond-mat/0502572](https://arxiv.org/abs/cond-mat/0502572) — order-sign persistence and detrended fluctuation caveats.
6. **Supplemental Microstructure References:** Rama Cont, Arseniy Kukanov, and Sasha Stoikov, *"The Price Impact of Order Book Events"* ([arXiv:1011.6402](https://arxiv.org/abs/1011.6402)); Sasha Stoikov, *"The Micro-Price: A High-Frequency Estimator of Future Prices"* ([SSRN 2970694](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2970694)).

---

## 8. License

Licensed under the **Apache License, Version 2.0**. See [LICENSE](LICENSE) for full terms and conditions.
