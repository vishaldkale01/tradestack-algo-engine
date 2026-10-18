# 🏦 Bank Nifty & Nifty 50 Options Scalping Service (`algo-execution-service`)

> **Version**: 3.0  
> **Platform**: Upstox V2 REST API + V3 Protobuf WebSocket  
> **Primary Assets**: Bank Nifty (`NSE_INDEX|Nifty Bank`) & Nifty 50 (`NSE_INDEX|Nifty 50`) Weekly Options  
> **Runtime**: Python 3.12+ / FastAPI / Redis / MongoDB
> **Default Execution Mode**: `PAPER_TRADING = True` (Simulated execution with live market data)  
> **System Architecture**: [SYSTEM_ARCHITECTURE.md](SYSTEM_ARCHITECTURE.md)  
> **Market Data Capture & Replay Engine**: [MARKET_DATA_RECORDER_AND_REPLAY_ENGINE.md](MARKET_DATA_RECORDER_AND_REPLAY_ENGINE.md) (Full spec on async Parquet capture, unified clock abstraction, and depth-aware fill simulation)

---

## 1. Overview
The **Algo Execution Service** is a real-time, low-latency automated trading engine built for high-probability intraday options scalping and trend-continuation trading on Indian equity indices (primarily **Bank Nifty**, with secondary support for **Nifty 50**).

It combines:
- Institutional price action based on **Dow Theory fractal swings** and **VWAP**.
- A multi-strategy pipeline of **11 Strategy Pattern classes** producing **16 named setups**.
- A **13-stage filter and guard chain** (including HTF 15m trend rules and ALMA/ATR overextension guards).
- An institutional NCFM scoring engine with **`MIN_SCORE = 7`** (Barry Johnson DMA standard).
- Multi-tier position management: 1.0x ATR stop loss, 1.0x ATR break-even, 1.2x ATR partial booking, 1.5x ATR trailing stop, and real-time adverse momentum exits.
- Strict risk limits: 5% daily loss auto kill-switch, 5-minute fixed post-SL cooldown, and market-depth/spread order book validation.

---

## 2. Infrastructure & Architecture

### 2.1 Core Components
- **`app.main`**: FastAPI application exposing HTTP control endpoints (`/start-trading`, `/stop-trading`, `/health`) and publishing commands to Redis.
- **`TradingManager`** ([`app/services/trading_manager.py`](app/services/trading_manager.py)): Central orchestrator listening to Redis commands and managing isolated `UserTrader` instances per user.
- **`UserTrader`**: User-scoped session managing the Upstox WebSocket feed, market depth tracking, analytical pipelines, risk checks, strike selection, and trade state.
- **`WebSocketClient`** ([`app/services/websocket_client.py`](app/services/websocket_client.py)): Manages the persistent Upstox V3 Protobuf WebSocket feed with eager option chain re-sync on reconnect.
- **`TrendAnalyzer`** ([`app/analyzer/trend_analyzer.py`](app/analyzer/trend_analyzer.py)): Modular analytical engine assembling 1-min candles, calculating indicators, running strategies, applying filters, and scoring signals. *(Note: [`app/services/trend_analyzer.py`](app/services/trend_analyzer.py) serves as a backward-compatibility shim).*
- **`ActiveTradeContext`** ([`app/services/trade_lifecycle_manager.py`](app/services/trade_lifecycle_manager.py)): State machine tracking real-time position lifecycle (SL, Target, Break-Even, Trailing ATR Stop).
- **`RiskEngine`** ([`app/services/risk_engine.py`](app/services/risk_engine.py)): Redis-backed capital exposure manager enforcing daily drawdown boundaries and session kill switches.
- **`OrderExecutionService`** ([`app/services/order_execution_service.py`](app/services/order_execution_service.py)): Handles broker order placement via Upstox REST API or local simulated fills in paper mode.
- **`AIValidator`** ([`app/services/ai_validator.py`](app/services/ai_validator.py)): Optional Google Gemini LLM veto layer (disabled by default).

### 2.2 Data Flow
```mermaid
graph TD
    WS[Upstox V3 Protobuf WebSocket] -->|Live Ticks & Depth| UT[UserTrader Session]
    UT -->|1-Min Candles| TA[TrendAnalyzer Engine]
    TA -->|Indicators & Dow Fractals| ST[11 Strategy Classes]
    ST -->|Candidate Signal| FC[13-Stage Filter Chain]
    FC -->|Passed| SC[NCFM Scoring: Min 7]
    SC -->|Approved Signal| RE[Risk Engine: Drawdown & Cooldown]
    RE -->|Approved| PM[Strike Pick & Depth Gating]
    PM -->|Valid Book| EX[Order Execution: LIMIT + 2% Buffer]
    EX -->|Submit Order| BR[Upstox API or Paper Simulation]
    BR -->|Active Context| LC[ActiveTradeContext: BE / Partial / Trailing / Momentum Exit]
    LC -->|Exit Triggered| CL[Market Sell & REST LTP Fetch]
    CL -->|PnL & Metrics| DB[(Redis TTL + MongoDB db.trades)]
```

---

## 3. Trading Strategy

### 3.1 Indicators & Warmup
The system pre-warms with **10 days of 1-minute historical data** via Upstox REST API:
- **VWAP**: Primary benchmark for intraday institutional trend direction (Bullish above, Bearish below). Resets at 09:15 IST daily.
- **EMA Suite (5, 9, 21, 50)**: Used for dynamic pullback entries, trend alignment, and micro-momentum.
- **ALMA (9)**: Arnaud Legoux Moving Average (offset 0.85, sigma 6.0) used for mean-overextension gating.
- **Supertrend (10, 3)**: Provides directional regime context and reversal signals.
- **ADX (14)**: Volatility and trend strength filter. Trend-following setups require **`ADX >= 25`**; inside bar and squeeze setups require `ADX >= 20`; breakout retests require `ADX >= 40`.
- **Additional Indicators**: MACD (12, 26, 9), RSI (14), Stochastic (14, 3, 3), Bollinger Bands (20, 2), and 20-period Z-Score.

### 3.2 Signal Logic & Strategy Taxonomy
- **Directional Bias**: Computed from **Dow Theory 5-bar fractal swing highs/lows + VWAP position** (`Higher Highs / Higher Lows` = Uptrend, `Lower Highs / Lower Lows` = Downtrend), with multi-timeframe 5m and 15m HTF resampled EMA21 trend confirmation.
- **11 Strategy Pattern Classes**:
  1. `ImpulseScalpStrategy` (`IMPULSE_SCALP`)
  2. `TrendPullbackContinuationStrategy` (`TREND_PULLBACK`, `TREND_CONTINUATION`, and `MOMENTUM_ENTRY` [disabled by flag])
  3. `CprBounceStrategy` (`CPR_BOUNCE`)
  4. `VwapBounceStrategy` (`VWAP_BOUNCE` — active 09:30–14:30 IST)
  5. `EmaRetestStrategy` (`EMA_RETEST`)
  6. `SupertrendReversalStrategy` (`ST_REVERSAL`)
  7. `InsideBarBreakoutStrategy` (`INSIDE_BAR_BREAKOUT`)
  8. `BreakoutRetestStrategy` (`BREAKOUT_RETEST`)
  9. `CompressionBreakoutStrategy` (`COMPRESSION_BREAKOUT`)
  10. `DojiReversalStrategy` (`DOJI_TOP_REVERSAL`, `DOJI_BOTTOM_REVERSAL`)
  11. `ReversalFormationStrategy` (`DOUBLE_TOP`, `DOUBLE_BOTTOM`, `HS_BOTTOM`, and `HS_TOP` [disabled by flag])
  * *Plus inline candidate*: `TREND_CONTINUATION_PUT_EXCEPTION` (evaluates when signal is NEUTRAL + 15m Bearish + ADX >= 25 + Z < -2.0).
- **13-Stage Filter Chain**: Evaluates feature flags, time gates, Rule 1 (Counter-Trend CALL Guard), Rule 2 (PUT Exception), hard ADX floor (>= 25), multi-bar sustained Z-score limits, BB exhaustion chase, and transient price impact / ALMA overextension guards.
- **NCFM Scoring Engine**: Signals require **`MIN_SCORE = 7`** (raised from 5 per Barry Johnson DMA standard), combining setup base scores with PCR/OI alignment, RSI bull/bear market shifts, and volume validation.

---

## 4. Execution Engine

### 4.1 Execution Modes
The current public session API supports two non-live environments:
- **Virtual/Paper Trading** (`PAPER_TRADING = True`, default): Executes full real-time market analysis, strike selection, depth validation, and state-machine tracking, but simulates fills locally without placing broker orders.
- **Live execution** is not enabled by the current public API contract. Broker order components exist in the codebase, but Live mode requires a separately verified rollout covering authentication, fills, partial fills, order modification, exits, and broker reconciliation.

### 4.2 Order Lifecycle & Order Types
- **Entry Orders**: Submitted as **`LIMIT`** orders with a **2% slippage buffer** above live option LTP (`round(option_ltp * 1.02, 1)`), falling back to `MARKET` only if live option LTP is unavailable.
- **Exit Orders**: All exits unconditionally use **`MARKET`** orders for guaranteed execution.
- **Market Depth & Spread Gating**: Option spread must be $\le 5.0$ points and 5-level cumulative ask quantity must be $\ge 30$ contracts before an order is submitted.
- **Dynamic Lot Sizing**: 30 contracts/lot for Bank Nifty, 75 contracts/lot for Nifty 50, with ceiling lot rounding to prevent fractional lots.

### 4.3 Trade Management Rules (`ActiveTradeContext`)
- **Initial Risk**: Stop Loss = Entry $\pm 1.0 \times \text{ATR}$; Target = Entry $\pm 2.0 \times \text{ATR}$.
- **Break-Even**: At **$1.0 \times \text{ATR}$** MFE, SL is moved to entry price.
- **Partial Exit**: At **$1.2 \times \text{ATR}$** MFE, closes 50% of the position if holding $\ge 2$ lots (safely skipped for 1-lot positions).
- **Trailing Stop**: Activates at **$1.5 \times \text{ATR}$** MFE and trails by $1.5 \times \text{ATR}$.
- **Real-Time Momentum Exit**: Closes position immediately if 5-EMA slope or MACD histogram slope turns adverse.
- **Late-Day Force Exit**: At **15:20 IST** (`FORCE_EXIT_ALL_AT`), any open trade triggers `EXIT_ALL` at market, and pending entry orders are cancelled.

---

## 5. Risk Management (`RiskEngine`)

Backed by **Redis** with persistent keys:
- **Daily Loss Limit**: 5% of capital (default ₹5,000 on ₹100,000 capital). Automatically locks trading via Redis kill switch (`KEY_LOCKED = "1"`) if breached.
- **Fixed SL Cooldown**: Mandatory **5-minute cooldown** following any stop-loss exit before new entries can be considered.
- **Single Active Trade**: Only one position can be open at a time per user session.
- **Redis Key TTLs**: Explicit 86,400-second (24-hour) TTL set on all daily risk keys (`trades`, `pnl`, `locked`) to prevent key leakage.
- **Trade Count Tracking**: Daily trade count is tracked in Redis (`KEY_TRADES`), though the 5 trades/day cap is currently unenforced in code.

---

## 6. Persistence & Auditing

### 6.1 MongoDB Collections
- **`trades`**: Stores full lifecycle of every trade (Entry/Exit price, order IDs, PnL, exit reasons, LTP source, quote staleness).
- **`signals`**: Stores strategy decisions, signal context, session/strategy identifiers, setup, indicators, rejection reasons, and opportunity IDs.
- **`candles`**: Stores 1-minute historical candle records for replay and analysis.
- **`daily_summaries`**: Pre-aggregated daily user metrics and PnL logs.
- **In-Memory Diagnostics Store**: Stores per-candle evaluation metrics and rejection reasons ([`app/analyzer/diagnostics.py`](app/analyzer/diagnostics.py)).

### 6.2 Redis and Parquet recordings
Redis provides execution-service coordination, cached session state, and short-lived risk locks. It is not the historical source for dashboard analytics; persisted paper history is read from MongoDB.

The market-data recorder writes tick and depth events to date-partitioned Parquet recordings under `data/market_data/`. Session manifests track coverage, dropped events, and completeness. The replay/backtest tools consume these recordings with the shared clock and depth-aware fill simulation. Incomplete recordings are excluded from primary performance analysis.

---

## 7. AI Validation Layer (`AIValidator`)

An optional **Gemini 1.5 Flash** integration serves as a "Senior Trader" verification layer:
- **Veto Mechanism**: Sends signal data, ADX, PCR trend, multi-timeframe EMA bias, and recent candles to the LLM.
- **Reasoning**: If the model detects chop or bull/bear traps, it returns `NO_GO` with chain-of-thought rationale.
- **Status**: Disabled by default (`USE_AI_VALIDATION = False`).

---

## 8. Trading Time Windows & Session Phasing

| Time (IST) | Session Phase | Behavior |
|:---|:---|:---|
| **09:15 – 09:30** | Pre-Market Warmup | Ticks ingested, candles assembled, indicators warmed up. **No trades**. |
| **09:30 – 12:00** | Morning Trading Session | Active signal generation and trade entries across all strategies. |
| **12:00 – 14:00** | Lunch Slump Block | **Strict block on all new entries**. Open positions continue to trail. |
| **14:00 – 15:15** | Afternoon Trading Session| Trade entries re-enabled. |
| **15:15** | `NO_NEW_ENTRY_AFTER` | **Hard cutoff**: `is_time_valid()` returns `False`. No new signals generated. |
| **15:15 – 15:20** | Position Runout Window | Open positions continue monitoring trailing stops and momentum exits. |
| **15:20** | `FORCE_EXIT_ALL_AT` | **Hard force exit**: All open trades closed at market. Pending orders cancelled. |
| **15:30** | `EOD_AUDIT_AT` | Database audit reconciles unclosed trades in MongoDB. |

---

## 9. Operational Guide (Getting Started)

### 9.1 Prerequisites
1. **Environment**: Python 3.12+
2. **Databases**:
   - **Redis**: Running on `localhost:6379`.
   - **MongoDB**: Running on `localhost:27017`.
3. **Dependencies**:
   ```bash
   pip install fastapi uvicorn redis motor httpx pandas pandas_ta numpy pydantic python-dotenv google-genai
   ```

### 9.2 Configuration (`.env`)
Create a `.env` file in the root directory:
```env
REDIS_URL=redis://localhost:6379
MONGO_URI=mongodb://localhost:27017
MONGO_DB=algo_trading
UPSTOX_ACCESS_TOKEN=your_token_here
UPSTOX_API_KEY=your_key_here
UPSTOX_API_SECRET=your_secret_here
GEMINI_API_KEY=your_gemini_key_here  # Optional
```

### 9.3 Starting the Service
Start the FastAPI server:
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### 9.4 Launching a Trading Session
Send a `POST` request to `/start-trading`:
```bash
curl -X POST "http://localhost:8000/start-trading" \
     -H "Content-Type: application/json" \
     -d '{
       "user_id": "trader_01",
       "access_token": "YOUR_UPSTOX_ACCESS_TOKEN",
       "capital": 100000,
       "trade_mode": "VIRTUAL",
       "DEBUG_MODE": false,
       "USE_AI_VALIDATION": false
     }'
```
*(Setting `trade_mode: "VIRTUAL"` runs in simulated paper trading mode. The public API currently rejects `"LIVE"`; do not use live orders.)*

To stop the session:
```bash
curl -X POST "http://localhost:8000/stop-trading?user_id=trader_01"
```

### 9.5 Troubleshooting
- **Windows Unicode / Encoding**: Log messages use ASCII-safe strings to prevent Windows cp1252 charmap errors.
- **Warmup Indicators**: If indicators appear uninitialized, verify connectivity to Upstox REST API during the 10-day historical data fetch.
- **Detailed Architecture Reference**: Refer to [SYSTEM_ARCHITECTURE.md](SYSTEM_ARCHITECTURE.md) for full component specifications, feature flag matrices, and data schemas.
- **Roadmap & Multi-Service Specs**: Refer to [PROJECT_DOCUMENTATION.md](PROJECT_DOCUMENTATION.md) for Node.js gateway and frontend architecture plans.
