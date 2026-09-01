# 🏦 Algo Execution Service — Deep Dive Documentation

> **Version**: 2.0 | **Platform**: Upstox | **Asset**: Bank Nifty Options  
> **Runtime**: Python 3.11+ | **Deployment**: Render (Cloud)

---

## 📋 Table of Contents

1. [System Overview](#1-system-overview)
2. [Architecture & Data Flow](#2-architecture--data-flow)
3. [Service Breakdown](#3-service-breakdown)
4. [Signal Engine (The Brain)](#4-signal-engine-the-brain)
5. [Candlestick Pattern Engine](#5-candlestick-pattern-engine)
6. [Trade Lifecycle Management](#6-trade-lifecycle-management)
7. [Risk Management Engine](#7-risk-management-engine)
8. [Order Execution Service](#8-order-execution-service)
9. [Market Data & Option Chain](#9-market-data--option-chain)
10. [AI Validation Layer](#10-ai-validation-layer)
11. [Configuration & Strategy Parameters](#11-configuration--strategy-parameters)
12. [Deployment & Infrastructure](#12-deployment--infrastructure)
13. [Redis Command Protocol](#13-redis-command-protocol)
14. [MongoDB Data Schema](#14-mongodb-data-schema)
15. [⚠️ Known Gaps & Recommended Improvements](#15-️-known-gaps--recommended-improvements)

---

## 1. System Overview

This is a **fully automated, real-time algorithmic trading engine** that trades **Bank Nifty (and optionally Nifty 50) weekly options** on the Upstox platform. It:

- Receives live market data via **WebSocket (Upstox Protobuf Feed)**
- Calculates **10+ technical indicators** per 1-minute candle
- Executes **5 parallel trading strategies** and scores each signal
- Applies **multi-layer filters** (time, ADX, Z-Score, volume, AI)
- Manages trade lifecycle: **entry → break-even → partial exit → trailing stop → full exit**
- Operates in **Paper Trading** (simulated) or **Live** mode
- Is controlled via **HTTP API** (Postman / Node.js) through a Redis command bus

---

## 2. Architecture & Data Flow

```
┌─────────────────────────────────────────────────────────┐
│                     CONTROL PLANE                        │
│   Postman / Node.js → POST /start-trading               │
│              ↓                                           │
│         FastAPI (app/main.py)                            │
│              ↓  publishes to Redis                       │
│     Redis pub/sub → trading:commands channel            │
└───────────────────────┬─────────────────────────────────┘
                        │
                        ▼
┌─────────────────────────────────────────────────────────┐
│                  TRADING ENGINE                          │
│                                                          │
│  TradingManager                                          │
│    └── UserTrader (one per user)                         │
│         ├── WebSocket (live Upstox feed)                 │
│         │     └── Protobuf decode → OHLC + LTP           │
│         ├── TrendAnalyzer.process_tick()                 │
│         │     └── Signal (BUY_CALL / BUY_PUT)            │
│         ├── RiskEngine.can_trade()                       │
│         ├── AIValidator.validate_signal() [optional]     │
│         └── OrderExecutionService.place_order()          │
│                    ↓                                     │
│              Upstox REST API                             │
│              (or Paper Trade simulation)                 │
└─────────────────────────────────────────────────────────┘
                        │
                        ▼
┌─────────────────────────────────────────────────────────┐
│                  PERSISTENCE                             │
│   MongoDB: trades / signals / snapshots                  │
│   Redis: risk stats (daily PnL, trade count, lock)       │
└─────────────────────────────────────────────────────────┘
```

---

## 3. Service Breakdown

| File | Role |
|---|---|
| `app/main.py` | Entry point — FastAPI server + Redis listener startup |
| `app/services/trading_manager.py` | Manages `UserTrader` instances per user |
| `app/services/trend_analyzer.py` | **Signal brain** — all indicator + strategy logic |
| `app/services/websocket_client.py` | Upstox WebSocket connection + Protobuf decoding |
| `app/services/market_data_service.py` | REST API calls: option chain, expiry, historical OHLC |
| `app/services/trade_lifecycle_manager.py` | Tracks active trade: BE, partial exit, trailing SL |
| `app/services/risk_engine.py` | Redis-backed daily limits (trades, loss, kill switch) |
| `app/services/order_execution_service.py` | Upstox order placement, modification, cancellation |
| `app/services/ai_validator.py` | Gemini AI sanity check before order placement |
| `app/services/audit_logger.py` | MongoDB event logger |
| `app/services/redis_manager.py` | Pub/Sub and key-value store abstraction |
| `app/utils/patterns.py` | Candlestick pattern detection functions |
| `app/utils/math_utils.py` | ALMA, Z-Score custom implementations (SciPy/NumPy) |
| `app/utils/logger.py` | `CustomLogger` with DEBUG/MANDATORY/INFO levels |
| `app/database.py` | Motor (async MongoDB) connection manager |
| `app/config.py` | `.env` settings loader |

---

## 4. Signal Engine (The Brain)

> **File**: `app/services/trend_analyzer.py`

### Indicators Calculated (per 1-minute candle)

| Indicator | Parameters | Purpose |
|---|---|---|
| **EMA** | Length 9, 21 | Short/long-term trend direction |
| **ALMA** | Window 9, σ=6 | Smoother, less-lag price proxy |
| **RSI** | Length 14 | Momentum / overbought-oversold zones |
| **ATR** | Length 14 | Dynamic SL and Target calculation |
| **ADX** | Length 14 | Trend strength filter (must be ≥ 20) |
| **Supertrend** | Length 7, Mult 3 | Trend direction + flip signal |
| **VWAP** | Cumulative intraday | Intraday fair value anchor |
| **Z-Score** | Window 20 | Detects over-extended moves (chasing prevention) |
| **5-min EMA21** | Resampled from 1-min | Multi-timeframe trend bias |
| **CPR** | Previous day H/L/C | Central Pivot Range support/resistance |
| **PCR** | Live from option chain | Put-Call OI sentiment ratio |

### Bias Detection
```python
is_uptrend   = price > VWAP AND ALMA9 > EMA21
is_downtrend = price < VWAP AND ALMA9 < EMA21
```

### 5 Trading Strategies

#### Strategy 1 — Trend Pullback / Continuation
- **Condition**: ADX ≥ 20 + Trend bias + Pattern confirmation
- **Bullish Patterns**: Bullish Engulfing, Hammer, Strong Bull candle
- **Bearish Patterns**: Bearish Engulfing, Shooting Star, Strong Bear candle
- **Entry Filter**: Hammer/SS must be at EMA9/EMA21/VWAP level OR momentum trade (ADX > 40)
- **Score**: +4 base

#### Strategy 2 — CPR Bounce
- **Condition**: Price within 15 points of CPR TC or BC + reversal pattern
- **Score**: +5 (highest confidence)

#### Strategy 3 — Supertrend Reversal
- **Condition**: ST direction flips (-1→1 for CALL, 1→-1 for PUT) + price on correct side of VWAP
- **Score**: +2 (aggressive, early entry)

#### Strategy 4 — Inside Bar Breakout
- **Condition**: Previous candle is an Inside Bar, current candle breaks the mother bar in trend direction
- **Score**: +4

#### Strategy 5 — Compression Breakout
- **Condition**: Previous candle range < 50% of last 5-candle average range + strong breakout candle with volume
- **Score**: +4

### Signal Scoring System (Minimum 5 to trade)

| Condition | Score |
|---|---|
| Base strategy score | +2 to +5 |
| 5-min TF aligned | +2 |
| 5-min TF opposing | -2 |
| PCR confirms direction | +2 |
| OI sentiment confirms | +1 |
| OI sentiment opposes | -2 |
| RSI confirms (>50 CALL / <50 PUT) | +1 |
| Volume > 1.2x average | +1 |
| No volume support | -1 |
| OI Surge in last 10 mins | +2 |
| Strong candle body (>60%) | +1 |
| RSI overbought (>70) for CALL | -3 |
| RSI oversold (<30) for PUT | -3 |
| Z-Score > 2.0 for CALL | -5 (or -2 in strong trend) |
| Z-Score < -2.0 for PUT | -5 (or -2 in strong trend) |

### Trading Time Windows
| Session | Start | End |
|---|---|---|
| Morning | 09:20 AM | 11:30 AM |
| Afternoon | 01:15 PM | 03:00 PM |

> **Why 09:20?** — 5-minute buffer after market open (09:15) for price settlement.  
> **Why no 11:30–13:15?** — Midday low-volatility zone; signals tend to be false.

---

## 5. Candlestick Pattern Engine

> **File**: `app/utils/patterns.py`

### Patterns Detected

| Pattern | Logic |
|---|---|
| **Hammer** | Lower wick ≥ 2× Body, Upper wick ≤ 0.3× Body, Body ≤ 30% of range |
| **Shooting Star** | Upper wick ≥ 2× Body, Lower wick ≤ 0.3× Body, Body ≤ 30% of range |
| **Bullish Engulfing** | Prev RED → Curr GREEN, wraps previous body fully |
| **Bearish Engulfing** | Prev GREEN → Curr RED, wraps previous body fully |
| **Inside Bar** | Current High < Prev High AND Current Low > Prev Low |
| **Range Compression** | Current range < 50% of 5-candle average |
| **Strong Bull/Bear** | Body ≥ 60% of range + close in top/bottom 25% |

### Location Sensitivity
Patterns at **key levels** (EMA9, EMA21, VWAP) within **15 points** are flagged as high conviction.

### Volume Validation
- Volume ratio tracked (current vs. 20-candle average)
- Required: > 1.2x average (`has_volume_support = True`)

---

## 6. Trade Lifecycle Management

> **File**: `app/services/trade_lifecycle_manager.py`

The `ActiveTradeContext` tracks every open trade and manages exits automatically:

```
Entry Price Set
      │
      ▼ (MFE ≥ 1.0 ATR)
Break-Even: SL moved to Entry Price
      │
      ▼ (MFE ≥ 1.2 ATR)
Partial Exit: 50% quantity booked
      │
      ▼ (MFE ≥ 1.5 ATR)
Trailing Stop ACTIVATED
      │
      ▼ (Ongoing)
Trailing SL = max(current_sl, price - 1.5×ATR, candle_low)  ← CALL
Trailing SL = min(current_sl, price + 1.5×ATR, candle_high) ← PUT
      │
      ▼ (Price crosses SL)
EXIT_ALL → SELL order placed
```

**Key Metrics Tracked:**
- `highest_mfe` — Maximum Favorable Excursion (best point reached in trade)
- `be_moved` — Flag for break-even move (fires only once)
- `is_partial_booked` — Flag for 50% exit (fires only once)
- `trailing_active` — Whether trailing stop is engaged

> ⚠️ **Note**: Partial exit is currently defined but not fully wired to execute a real SELL order — only sets a flag.

---

## 7. Risk Management Engine

> **File**: `app/services/risk_engine.py`

Redis-backed, per-user, per-day risk controls.

### Daily Limits (Configurable)
| Rule | Default |
|---|---|
| Max Trades | 5 per day |
| Max Daily Loss | ₹2,500 |

### Redis Keys (Auto-expire via prefix with date)
```
risk:{user_id}:{YYYY-MM-DD}:trades   → integer counter
risk:{user_id}:{YYYY-MM-DD}:pnl      → float (negative = loss)
risk:{user_id}:{YYYY-MM-DD}:locked   → "0" or "1"
```

### Kill Switch
- Automatically triggered when daily loss ≥ max_loss_amt
- Can be manually triggered via `lock_trading()` 
- Resets via `reset()` (admin use)

### ⚠️ Missing: TTL/Expiry on Redis Keys
Currently the redis keys do NOT have an explicit TTL. If Redis persists data across days, the trade count from yesterday could incorrectly block trading today.

---

## 8. Order Execution Service

> **File**: `app/services/order_execution_service.py`

### Paper Trading vs. Live
| Mode | Behavior |
|---|---|
| **Paper** | Returns `PAPER_<uuid>` order ID, logs only |
| **Live** | Calls `POST https://api.upstox.com/v2/order/place` |

### Order Parameters
```python
{
  "instrument_token": "NSE_FO|...",
  "transaction_type": "BUY" / "SELL",
  "quantity": 15,          # Hardcoded (Bank Nifty lot size)
  "order_type": "MARKET",
  "product": "I",          # Intraday
  "validity": "DAY"
}
```

### Available Methods
- `place_order()` — Entry + Exit orders
- `cancel_order()` — Cancel pending order
- `modify_order()` — Modify SL order price (for bracket orders)
- `get_order_history()` — Fetch order status

> ⚠️ **Note**: Quantity is hardcoded to `15` (Bank Nifty lot size). This should be config-driven.

---

## 9. Market Data & Option Chain

> **File**: `app/services/market_data_service.py`

### Operations (runs every 5 minutes in background)
1. **Discover canonical keys** — Maps symbol names to Upstox instrument keys
2. **Get spot price** — Current Bank Nifty index value
3. **Get next expiry** — Current week's Thursday expiry date
4. **Fetch option chain** — Pulls all strikes for that expiry
5. **Extract ±4 ATM strikes** — CE + PE for each
6. **Calculate PCR** — `sum(Put OI) / sum(Call OI)`
7. **Subscribe WebSocket** — Update live feed to these new strikes

### Historical Warmup (On Startup)
- Loads **10 days of 1-minute OHLC** data on startup
- Populates `TrendAnalyzer` state so indicators are warm from minute 1
- Prevents the "50-candle blind spot" that existed in earlier versions

### 9.1 DuckDB + Parquet + Redis Stream Recorder & Ultra-Fast Replay Engine
> **Detailed Documentation**: See [MARKET_DATA_RECORDER_AND_REPLAY_ENGINE.md](MARKET_DATA_RECORDER_AND_REPLAY_ENGINE.md)

1. **Zero-Latency Ingestion Tap**: Asynchronous memory queue decouples file persistence and Redis streaming from the live execution path (<1µs overhead).
2. **DuckDB In-Memory Buffering**: Vectorized SIMD buffering via `DuckDBParquetRecorder` with periodic atomic flushes to ZSTD-compressed Parquet.
3. **Redis Stream Ingestion & Fanout**: Real-time broadcast to `stream:market_data:YYYY-MM-DD` via `RedisStreamManager` with bounded memory (`MAXLEN ~ 200,000`).
4. **Ultra-Fast Replay Engine (>35,000+ Ticks/Sec)**: `DuckDBParquetDataSource` and `DuckDBParquetReplaySource` feed raw ticks into `UserTrader.on_market_data` for 50x faster backtesting with 100% live-replay parity.
5. **Vectorized SQL Analytics & Resampling**: `DuckDBMarketDataService` generates arbitrary OHLCV timeframes (`1s` to `1d`) on the fly via DuckDB `time_bucket()`.

---

## 10. AI Validation Layer

> **File**: `app/services/ai_validator.py`  
> **SDK**: `google-genai` (Gemini 1.5 Flash)

### When Active
Only when `USE_AI_VALIDATION: true` is set in the start command.

### Context Sent to Gemini
```
- Signal direction (BUY_CALL / BUY_PUT)
- ADX value
- PCR (and 5-min trend)
- 5-min EMA bias
- Last 20 candles (time, close, volume)
- Detected pattern
```

### Gemini Response Schema
```json
{
  "thought_process": "step-by-step chain-of-thought",
  "verdict": "GO" or "NO_GO",
  "reason": "concise explanation",
  "confidence": 1-10
}
```

### AI Guidelines Prompted
1. ADX < 20 → NO_GO (unless clear range breakout)
2. BUY_CALL + falling PCR < 0.7 → NO_GO preferred
3. Pattern must match actual candle shapes
4. Prefer signals aligning with 5-min EMA bias

---

## 11. Configuration & Strategy Parameters

> **File**: `app/services/trend_analyzer.py → class Config`

```python
ATR_PERIOD       = 14
ATR_MIN_THRESHOLD= 5.0
SL_MULTIPLIER    = 1.2    # ATR × 1.2 for stop-loss
TARGET_MULTIPLIER= 1.8    # ATR × 1.8 for target

MIN_SCORE        = 5      # Minimum score to fire a trade

TIME_MORNING_START   = 09:20
TIME_MORNING_END     = 11:30
TIME_AFTERNOON_START = 13:15
TIME_AFTERNOON_END   = 15:00
```

### Strategy-Level Configurable Parameters (Hardcoded — Recommend Externalizing)
| Parameter | Current Value | Location |
|---|---|---|
| Lot Quantity | 15 | `trading_manager.py:271` |
| Max Trades/Day | 5 | `trading_manager.py:39` |
| Max Daily Loss | ₹2,500 | `trading_manager.py:39` |
| Trailing SL Buffer | 1.5× ATR | `trade_lifecycle_manager.py:74` |
| Break-Even Trigger | 1.0× ATR | `trade_lifecycle_manager.py:53` |
| Partial Exit Trigger | 1.2× ATR | `trade_lifecycle_manager.py:60` |
| Volume Filter | 1.3× average | `trend_analyzer.py:298` |
| CPR Proximity | 15 points | `trend_analyzer.py:329` |
| Max Candle History | 300 candles | `trend_analyzer.py:164` |

---

## 12. Deployment & Infrastructure

### Render Configuration
| Setting | Value |
|---|---|
| Service Type | Web Service |
| Start Command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| Python Version | `3.11.9` (via `runtime.txt`) |
| Environment | `PYTHON_VERSION=3.11.9` |

### Required Environment Variables (`.env`)
```env
MONGODB_URI=mongodb+srv://...
DATABASE_NAME=upstox_trading
REDIS_URL=redis://...
GEMINI_API_KEY=...          # Optional (for AI validation)
```

### Render Services Needed
1. **Web Service** — Runs `app/main.py`
2. **Redis** — Render Redis or Upstash Redis (for command bus + risk state)
3. **MongoDB** — MongoDB Atlas (for persistence)

---

## 13. Redis Command Protocol

The system communicates via the `trading:commands` pub/sub channel.

### START_TRADING
```json
{
  "action": "START_TRADING",
  "user_id": "trader_01",
  "data": {
    "access_token": "Bearer ...",
    "strategy_config": {
      "trade_mode": "VIRTUAL",
      "capital": 100000,
      "PAPER_TRADING": true,
      "DEBUG_MODE": false,
      "AI_VALIDATION": false,
      "target_symbol": "NSE_INDEX|Nifty Bank"
    }
  }
}
```

### STOP_TRADING
```json
{
  "action": "STOP_TRADING",
  "user_id": "trader_01",
  "data": {}
}
```

### HTTP Endpoints (app/main.py)
| Endpoint | Method | Description |
|---|---|---|
| `/start-trading` | POST | Sends START_TRADING to Redis |
| `/stop-trading` | POST | Sends STOP_TRADING to Redis |
| `/docs` | GET | FastAPI auto-generated Swagger UI |

---

## 14. MongoDB Data Schema

### `trades` Collection
```json
{
  "id": "uuid",
  "symbol": "NSE_FO|BANKNIFTY...",
  "tradeType": "CALL" | "PUT",
  "entryPrice": 50000.0,
  "exitPrice": 50150.0,
  "stopLoss": 49900.0,
  "targetPrice": 50225.0,
  "quantity": 15,
  "status": "CLOSED",
  "pnl": 2250.0,
  "entryTime": "2026-02-28T09:35:00",
  "exitTime": "2026-02-28T09:47:00"
}
```

### `signals` Collection
```json
{
  "user_id": "trader_01",
  "timestamp": "...",
  "instrument": "NSE_INDEX|Nifty Bank",
  "candle": { "open": 50000, "high": 50100, "low": 49950, "close": 50080 },
  "signal_data": { "signal": "BUY_CALL", "confidence": 8, "setup": "TREND_PULLBACK" },
  "latency_ms": 42.3
}
```

### `snapshots` Collection
```json
{
  "user_id": "trader_01",
  "timestamp": "...",
  "symbol": "NSE_INDEX|Nifty Bank",
  "pcr": 1.12,
  "spot_price": 50000.0,
  "indicators": { "vwap": 49950.0 }
}
```

---

## 15. ⚠️ Known Gaps & Recommended Improvements

### 🔴 Critical (Should Fix Before Live Trading)

| # | Issue | File | Recommendation |
|---|---|---|---|
| 1 | **Partial Exit not wired** | `trading_manager.py` | When `partial_exit: 0.5` action is returned, no actual SELL order is placed. Wire it up. |
| 2 | **Redis keys have no TTL** | `risk_engine.py` | Add `EXPIRE` on risk keys (e.g., 86400 seconds = 24h) so they auto-clear each day. |
| 3 | **Lot size hardcoded** | `trading_manager.py:271` | Move `qty = 15` to `strategy_config`. Bank Nifty lot size changes periodically. |
| 4 | **No position size calculation** | `trading_manager.py` | Capital utilization is not tracked. Add capital-based position sizing. |
| 5 | **Access token refresh not implemented** | `websocket_client.py` | Upstox tokens expire daily. Add auto-refresh logic using refresh token. |

### 🟡 Important (Production Quality)

| # | Issue | File | Recommendation |
|---|---|---|---|
| 6 | **No duplicate signal guard** | `trend_analyzer.py` | `last_signal_time` exists in `MarketState` but is never checked/set. Can fire multiple trades in same candle. |
| 7 | **SL order not placed at exchange** | `trading_manager.py` | SL is only software-tracked. In real trading, a bracket/SL order should be placed at the exchange. |
| 8 | **`target` exit is manual** | `trading_manager.py` | Target price is calculated but there's no logic to exit when it's hit. Trail handles it, but add explicit target exit. |
| 9 | **OI surge references undefined key** | `trend_analyzer.py:142` | `state.last_oi_surge` is set dynamically but not declared in `MarketState` dataclass. Will cause AttributeError. |
| 10 | **AI validation runs sync in thread** | `ai_validator.py` | Gemini SDK call is wrapped in `asyncio.to_thread`. Consider using async HTTP directly for lower latency. |

### 🟢 Nice to Have (Enhancements)

| # | Feature | Benefit |
|---|---|---|
| 11 | **Backtesting mode** | Validate strategies on historical data before going live |
| 12 | **Telegram/WhatsApp alerts** | Real-time trade notifications to the trader |
| 13 | **Dashboard API** | `GET /status` endpoint showing active trades, daily PnL, system health |
| 14 | **`/reset-risk` endpoint** | Allow resetting kill switch via API without code changes |
| 15 | **Strategy config via API** | Change `MIN_SCORE`, time windows, ATR multipliers per session via Postman |
| 16 | **Multiple symbol support** | Currently only one index. Could support Nifty 50 via `target_symbol` config |
| 17 | **Option premium tracking** | Currently tracks index price for PnL, not actual option LTP |
| 18 | **Performance Metrics API** | Win rate, average RR, Sharpe ratio over time |

---

*Last Updated: 2026-02-28 | Generated by Antigravity AI*
