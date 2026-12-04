# TradeStack Algorithmic Trading Engine — System Architecture & Technical Reference

> **Document Version**: 3.0  
> **Effective Date**: 2026-09-26  
> **Source of Truth**: Repository Implementation (`tradestack-algo-engine`, private dev: `algo-execution-service`)  
> **Primary Instruments**: Bank Nifty (`NSE_INDEX|Nifty Bank`) & Nifty 50 (`NSE_INDEX|Nifty 50`) Options  
> **Broker Integration**: Upstox V2 REST API + V3 WebSocket (Protobuf)  
> **Default Trading Mode**: `PAPER_TRADING = True` (Simulated execution with live market data)  
> **Project Overview & Setup**: [README.md](README.md)

---

## 📋 Table of Contents

1. [System Overview](#1-system-overview)
2. [High-Level Architecture](#2-high-level-architecture)
3. [Repository Structure & Module Responsibilities](#3-repository-structure--module-responsibilities)
4. [Market Data Pipeline & Ingestion](#4-market-data-pipeline--ingestion)
5. [Market Analysis Engine](#5-market-analysis-engine)
6. [Trading Strategies & Setup Taxonomy](#6-trading-strategies--setup-taxonomy)
7. [Post-Signal Filter & Guard Pipeline](#7-post-signal-filter--guard-pipeline)
8. [Signal Scoring System (NCFM Scoring Engine)](#8-signal-scoring-system-ncfm-scoring-engine)
9. [Trading Time Windows & Session Phasing](#9-trading-time-windows--session-phasing)
10. [Risk Management Engine](#10-risk-management-engine)
11. [Order Execution & Position Lifecycle](#11-order-execution--position-lifecycle)
12. [AI Validation Layer](#12-ai-validation-layer)
13. [Configuration Constants & Feature Flags](#13-configuration-constants--feature-flags)
14. [Redis Command Bus & Data Schemas](#14-redis-command-bus--data-schemas)
15. [Crash Recovery & Fault Tolerance](#15-crash-recovery--fault-tolerance)
16. [Known Gaps, Dead Code & Technical Debt](#16-known-gaps-dead-code--technical-debt)

---

## 1. System Overview

The **Algo Execution Service** is a real-time, low-latency automated options trading engine designed for intraday scalping and momentum capture on Indian indices (primarily **Bank Nifty**, with secondary support for **Nifty 50**).

### Core Capabilities
* **Live Market Ingestion**: Consumes high-frequency tick data via Upstox V3 Protobuf WebSockets, building synchronized 1-minute OHLCV candles with real-time Option Chain depth and Greeks tracking.
* **Modular Analytical Brain**: Calculates 10+ core technical indicators, detects candlestick formations, evaluates fractal swing highs/lows using **Dow Theory**, and resamples multi-timeframe trends (5m and 15m HTF).
* **Multi-Strategy Pipeline**: Executes 11 `BaseStrategy` subclasses implementing the Strategy Pattern, producing 16 distinct named setups.
* **13-Stage Filter Chain**: Subjected to time-window gates, ADX trend strength minimums, sustained Z-score overextension barriers, ALMA transient impact checks, and shadow regime rules.
* **Execution & Lifecycle Management**: Converts approved index signals into option strikes (ATM/ITM), enforces market-depth/spread gating, submits buffered limit orders, and manages dynamic trailing stops, break-even triggers, partial profit bookings, and adverse momentum exits.
* **Operational Mode**: Defaults to **Paper Trading** (`PAPER_TRADING = True`), which runs full analytical and state pipelines against live WebSocket data while simulating order fills locally. The public FastAPI contract (`app/main.py`) restricts sessions to `PAPER` / `VIRTUAL` mode (`paper_only: true`). Live broker routing is disabled pending broker reconciliation fixes (`docs/research/live_execution_readiness.md`).

---

## 2. High-Level Architecture

The end-to-end data and execution pipeline follows a strictly ordered, event-driven flow:

```
Upstox Market Data (V3 Protobuf WebSocket)
       │
       ▼
WebSocket Client & Market Data Service
       │  (Extract LTP, Quote, Market Depth)
       ▼
UserTrader Tick & Candle Processing
       │  (1-minute Candle Assembly & Deduplication)
       ▼
Market State & Context Aggregation (SignalContext)
       │
       ▼
Indicators & Market Structure
       │  (VWAP, EMA, ALMA, MACD, RSI, ADX, Z-Score, Dow Fractals)
       ▼
Strategy Evaluation Loop (11 BaseStrategy Classes)
       │
       ▼
Signal & Setup Selection
       │
       ▼
Post-Signal Filter & Guard Pipeline (13 Gating Rules)
       │
       ▼
NCFM Scoring Engine (Score >= 7 Required)
       │
       ▼
Risk Validation (Daily Drawdown <= 5%, Kill Switch, SL Cooldown)
       │
       ▼
Strike Selection (ATM / ITM Option Selection via Strike Map)
       │
       ▼
Market Depth & Spread Gating (Spread <= 5.0, 5-Level Ask Qty >= 30)
       │
       ▼
Order Construction (LIMIT + 2% Buffer; Lot Size = 30 Bank Nifty / 75 Nifty)
       │
       ▼
Order Execution Service (Upstox API or Paper Simulation)
       │
       ▼
Active Trade Context Management
       │  ├── Break-Even Trigger (1.5x ATR MFE)
       │  ├── Partial Exit (1.2x ATR MFE for 50% Qty)
       │  ├── Trailing ATR Stop (1.5x ATR, tightened to 0.5x ATR after target)
       │  ├── Momentum Exit (Adverse 5-EMA / MACDh slope)
       │  └── Force Exit (15:20 IST Late-Day Cutoff)
       ▼
Trade Close & PnL Settlement
       │  (Live REST LTP Fetch + Cached Staleness Detection)
       ▼
Persistence & Telemetry (Redis Risk State + MongoDB db.trades)
```

---

## 3. Repository Structure & Module Responsibilities

The codebase underwent a major architectural migration, transitioning from a monolithic script into a clean, modular design.

### Directory Layout

```

├── app/
│   ├── main.py                         # FastAPI web server, lifecycle hooks, Redis command dispatch
│   ├── database.py                     # Motor/MongoDB connection management
│   ├── analyzer/                       # ACTIVE ANALYTICAL PACKAGE
│   │   ├── __init__.py
│   │   ├── config.py                   # Central Config, thresholds, time constants, DEFAULT_CONFIG
│   │   ├── context.py                  # MarketState, Candle, and OptionData dataclasses
│   │   ├── diagnostics.py              # Per-candle audit evaluation & rejection telemetry store
│   │   ├── filters.py                  # 13-stage post-signal filter chain & shadow rules
│   │   ├── indicators.py               # Pure math functions for VWAP, ATR, ALMA, Supertrend, etc.
│   │   ├── market_structure.py         # 5-bar fractal swings, Dow Theory, and divergence scoring
│   │   ├── patterns.py                 # Candlestick pattern detection algorithms
│   │   ├── regime.py                   # 4-tier market regime detection based on ADX
│   │   ├── scoring.py                  # NCFM scoring engine, PCR/OI modifiers, RSI zone shifts
│   │   ├── signal_builder.py           # Trade signal dictionary construction & SL/Target sizing
│   │   ├── strategies.py               # 11 BaseStrategy subclass implementations
│   │   └── trend_analyzer.py           # TrendAnalyzer class coordinating candle processing
│   ├── models/
│   │   └── trade.py                    # Pydantic models: VirtualTrade, TradeEntry, TradeExit, etc.
│   ├── services/                       # OPERATIONAL & INFRASTRUCTURE SERVICES
│   │   ├── trading_manager.py          # TradingManager & UserTrader session orchestration
│   │   ├── trade_lifecycle_manager.py  # ActiveTradeContext managing SL, BE, trailing stops
│   │   ├── risk_engine.py              # Redis-backed risk monitoring, daily drawdown, kill switch
│   │   ├── order_execution_service.py  # Upstox REST API wrapper & paper trading simulator
│   │   ├── market_data_service.py      # Upstox REST market status & 10-day historical warmup
│   │   ├── websocket_client.py         # Upstox V3 Protobuf WebSocket client
│   │   ├── redis_manager.py            # Redis client connection manager
│   │   ├── ai_validator.py             # Optional Gemini LLM signal veto service (DISABLED by default)
│   │   ├── daily_comparator.py         # EXPERIMENTAL: Offline baseline vs paper comparative analytics
│   │   ├── trend_analyzer.py           # COMPATIBILITY SHIM: Re-exports app.analyzer.TrendAnalyzer
│   │   ├── position_manager.py         # DEAD CODE: Unused PositionManager class (OFI gating)
│   │   └── crash_recovery_service.py   # DEAD CODE: Unused CrashRecoveryService class
│   └── utils/
│       ├── logger.py                   # Custom ANSI logger with mandatory & debug levels
│       ├── timezone.py                 # IST timezone conversion helpers
│       └── patterns.py                 # Candlestick pattern helpers (is_strong_candle)
```

---

## 4. Market Data Pipeline & Ingestion

### 1. Ingestion via WebSocket (`websocket_client.py`)
* Connects to Upstox V3 Protobuf market data feeds using the user's OAuth `access_token`.
* Subscribes to index instruments (e.g., `NSE_INDEX|Nifty Bank`) and option strike contracts.
* Handles auto-reconnection with exponential backoff (initial delay 2s, max 60s, max 10 attempts).
* **Reconnection Re-Sync**: Defines `on_reconnect_callback = self._refresh_option_chain_eagerly` in [`trading_manager.py:922`](app/services/trading_manager.py#L922), forcing an immediate re-fetch of option strikes and re-subscription rather than waiting for the standard 5-minute background polling loop.

### 2. Historical Warmup (`market_data_service.py`)
* On session start ([`trading_manager.py:961`](app/services/trading_manager.py#L961)), fetches up to **10 days of 1-minute historical candles** for the index from Upstox REST API.
* Feeds historical bars sequentially into `TrendAnalyzer` to pre-seed rolling VWAP, EMAs, ALMA, and ATR buffers before live market processing begins.

### 3. Candle Aggregation & State Deduplication
* In [`trend_analyzer.py:120-135`](app/analyzer/trend_analyzer.py#L120-L135), ticks arriving for the current minute update the active candle. Once the minute advances, a new candle is appended.
* Memory bounded to the latest **300 candles**.
* Minimum of **50 candles** required before analytical signal generation activates.
* **Duplicate Candle Guard**: If `state.last_signal_time == timestamp`, signal evaluation is bypassed to prevent re-signaling on repeated ticks within the same candle.

### 4. Option Chain Management & Distance-Based Refresh
* [`trading_manager.py:770-870`](app/services/trading_manager.py#L770-L870) loads the option chain via `market_data_service`.
* Tracks 5 strikes above and 5 strikes below the spot price.
* Updates an in-memory `strike_metadata` dictionary with real-time LTP, 5-level market depth bids/asks, and `last_update_time`.
* **Distance-Based Polling Trigger**: If index spot moves more than **150 points** from the last baseline (`abs(current_spot - self.last_spot_price) > 150`), an eager chain refresh task is spawned immediately.

---

## 5. Market Analysis Engine

All indicators and market structure analytics are computed dynamically on each completed candle within [`app/analyzer/`](app/analyzer/).

### Technical Indicator Suite

| Indicator | Configuration / Parameters | Source File | Purpose |
|:---|:---|:---|:---|
| **VWAP** | Cumulative volume-weighted typical price (Reset at 09:15 daily) | [`indicators.py:10-38`](app/analyzer/indicators.py#L10-L38) | Primary institutional fair-value benchmark and directional baseline |
| **ATR** | Period = 14, Minimum threshold = 5.0 points | [`indicators.py:53-56`](app/analyzer/indicators.py#L53-L56) | Volatility metric driving stop-loss, target, and trailing calculations |
| **EMA Suite** | Periods: 5, 9, 21, 50 (Exponential) | [`indicators.py:45-48`](app/analyzer/indicators.py#L45-L48) | Multi-period dynamic support/resistance and trend alignment |
| **ALMA** | Period = 9, Offset = 0.85, Sigma = 6.0 | [`indicators.py:83-88`](app/analyzer/indicators.py#L83-L88) | Low-latency Arnaud Legoux Moving Average used for mean-overextension guards |
| **MACD** | Fast = 12, Slow = 26, Signal = 9 | [`indicators.py:75-81`](app/analyzer/indicators.py#L75-L81) | Momentum histogram slope and swing divergence detection |
| **RSI** | Period = 14 | [`indicators.py:50-51`](app/analyzer/indicators.py#L50-L51) | Overbought/oversold momentum and NCFM zone-shift evaluation |
| **Stochastic** | K = 14, D = 3, Smooth = 3 | [`indicators.py:68-73`](app/analyzer/indicators.py#L68-L73) | Micro-reversals and impulse trigger validation |
| **Supertrend** | Period = 7, Multiplier = 3.0 (`df.ta.supertrend(length=7, multiplier=3)`) | [`indicators.py:58-66`](app/analyzer/indicators.py#L58-L66) | Trend regime shifts and Supertrend reversal strategies |
| **Bollinger Bands**| Period = 20, StdDev = 2.0 | [`indicators.py:90-97`](app/analyzer/indicators.py#L90-L97) | Bandwidth squeeze detection and volatility breakouts |
| **Z-Score** | 20-period: `(Price - SMA20) / StdDev20` | [`indicators.py:99-106`](app/analyzer/indicators.py#L99-L106) | Statistical stretch relative to mean; counter-trend risk limiter |

### Market Structure & Dow Theory (`market_structure.py`)
Instead of relying solely on simple moving average crosses, trend bias is determined using **Dow Theory fractal swing highs and lows**:
* **Fractal Detection**: Uses a 5-bar fractal window (2 bars preceding, 2 bars succeeding) in [`market_structure.py:12-25`](app/analyzer/market_structure.py#L12-L25).
* **Bias Classification**:
  * **UPTREND**: Last Pivot High > Previous Pivot High **AND** Last Pivot Low > Previous Pivot Low (`Higher Highs + Higher Lows`).
  * **DOWNTREND**: Last Pivot High < Previous Pivot High **AND** Last Pivot Low < Previous Pivot Low (`Lower Highs + Lower Lows`).
  * **SIDEWAYS**: Conflicting or consolidating pivot relationships.
* **Trend Synthesis**: In [`trend_analyzer.py:203-204`](app/analyzer/trend_analyzer.py#L203-L204):
  * `is_uptrend = (dow_bias == "UPTREND") and (current_price > vwap)`
  * `is_downtrend = (dow_bias == "DOWNTREND") and (current_price < vwap)`
* **Oscillator Divergence**: Checks for divergences between price swing pivots and MACD Histogram, RSI, or Stochastic K ([`market_structure.py:60-73`](app/analyzer/market_structure.py#L60-L73)), producing a divergence score adjustment between **-4 and +4**.

### Higher Timeframe (HTF) Analysis
Every 1-minute candle triggers resampling into higher timeframes:
* **5-Minute HTF** ([`trend_analyzer.py:152-162`](app/analyzer/trend_analyzer.py#L152-L162)): Resamples candles to 5m and checks `close vs EMA21`. Used for setup score bonuses (+2) or penalties (-2).
* **15-Minute HTF** ([`trend_analyzer.py:164-174`](app/analyzer/trend_analyzer.py#L164-L174)): Resamples candles to 15m and checks `close vs EMA21`.
  * **Direct Impact on Production Rules**:
    * **Rule 1 (Counter-Trend CALL Guard)**: If `15m HTF == BEARISH` and `ADX >= 30`, all BUY_CALL reversal setups are blocked ([`filters.py:104`](app/analyzer/filters.py#L104)).
    * **Rule 2 (Trend-Continuation PUT Exception)**: If `15m HTF == BEARISH`, `ADX >= 25`, and `Z-Score < -2.0`, grants an exception to trade trend-continuation PUTs even in oversold territory ([`filters.py:127`](app/analyzer/filters.py#L127)).

---

## 6. Trading Strategies & Setup Taxonomy

The strategy engine uses the **Strategy Pattern**. Each strategy inherits from [`BaseStrategy`](app/analyzer/strategies.py#L71-L88) and defines its evaluation criteria on `SignalContext`.

There are **11 Strategy Classes** producing **16 distinct named setups** (15 from classes, 1 from inline rule):

| Strategy Class | Named Setup | Direction | Entry Condition / Gating | Base Score | Operational Status |
|:---|:---|:---|:---|:---|:---|
| `ImpulseScalpStrategy` | `IMPULSE_SCALP` | CALL / PUT | Stoch trigger + 5-EMA/MACDh impulse allowed + Uptrend/Downtrend + `ADX >= 25` | 5 | **ACTIVE** |
| `TrendPullbackContinuationStrategy` | `TREND_PULLBACK` | CALL / PUT | Pullback to EMA9/21 or VWAP + reversal candle + `Vol >= 1.3x` + `ADX >= 25` | 4 | **ACTIVE** |
| `TrendPullbackContinuationStrategy` | `TREND_CONTINUATION` | CALL / PUT | Continuation breakout in trend + `ADX > 40` + `Vol >= 1.3x` | 4 | **ACTIVE** |
| `TrendPullbackContinuationStrategy` | `MOMENTUM_ENTRY` | CALL / PUT | Momentum surge (`is_momentum_bull/bear`); controlled by `ENABLE_MOMENTUM_ENTRY` (default `True` in `config.py`) | 4 | **ACTIVE** |
| `CprBounceStrategy` | `CPR_BOUNCE` | CALL / PUT | Price touches Central Pivot Range TC/BC within 15 pts + hammer/engulfing | 5 | **ACTIVE** (Can overwrite prior signal) |
| `VwapBounceStrategy` | `VWAP_BOUNCE` | CALL / PUT | Price within 0.1% of VWAP + reversal candle; Time gate 09:30–14:30 | 5 | **ACTIVE** |
| `EmaRetestStrategy` | `EMA_RETEST` | CALL / PUT | Price touches EMA9 or EMA21 within 0.1% + reversal candle | 4 | **ACTIVE** |
| `SupertrendReversalStrategy` | `ST_REVERSAL` | CALL / PUT | Supertrend flips direction (-1 to +1 or +1 to -1) and aligns with VWAP; Time >= 09:30 | 2 | **ACTIVE** (Can overwrite prior signal) |
| `InsideBarBreakoutStrategy` | `INSIDE_BAR_BREAKOUT`| CALL / PUT | Inside bar breakout + strong candle + volume support + `ADX >= 20` | 4 | **ACTIVE** |
| `BreakoutRetestStrategy` | `BREAKOUT_RETEST` | CALL / PUT | Retest of 10-bar prior High/Low band + strong candle + `ADX >= 40` + vol support | 6 | **ACTIVE** |
| `CompressionBreakoutStrategy`| `COMPRESSION_BREAKOUT`| CALL / PUT | Bollinger Band width squeeze (< 80% 10-bar avg) followed by strong expansion candle + `ADX >= 20` | 4 | **ACTIVE** |
| `DojiReversalStrategy` | `DOJI_TOP_REVERSAL` | PUT | Doji candle + `RSI >= 70` (overbought) + Price > VWAP; Time >= 09:30 | 5 | **ACTIVE** |
| `DojiReversalStrategy` | `DOJI_BOTTOM_REVERSAL`| CALL | Doji candle + `RSI <= 30` (oversold) + Price < VWAP; Time >= 09:30 | 5 | **ACTIVE** |
| `ReversalFormationStrategy` | `DOUBLE_TOP` | PUT | Double top swing pattern + adverse MACD histogram slope (`macdh_slope < 0`) | 5 | **ACTIVE** |
| `ReversalFormationStrategy` | `DOUBLE_BOTTOM` | CALL | Double bottom swing pattern + positive MACD slope; Blocked if below VWAP in downtrend | 5 | **ACTIVE** |
| `ReversalFormationStrategy` | `HS_BOTTOM` | CALL | Head & Shoulders bottom pattern + positive MACD slope | 5 | **ACTIVE** |
| `ReversalFormationStrategy` | `HS_TOP` | PUT | Head & Shoulders top pattern. Blocked by flag `ENABLE_HS_TOP=False` | 5 | **DISABLED BY FLAG** |
| *Inline Candidate (Rule 2)* | `TREND_CONTINUATION_PUT_EXCEPTION` | PUT | Evaluates when signal is NEUTRAL + `15m HTF Bearish` + `ADX >= 25` + `Z-Score < -2.0` | 5 | **ACTIVE** |

### Priority & Overwrite Rules
* Strategies run sequentially as instantiated in [`trend_analyzer.py:288-300`](app/analyzer/trend_analyzer.py#L288-L300).
* Most strategies check `if strat.requires_neutral_signal and signal != "NEUTRAL": continue`.
* **Important Exceptions**: `CprBounceStrategy` and `SupertrendReversalStrategy` have `requires_neutral_signal = False`, meaning strong level bounces or regime flips can deliberately **overwrite** earlier lower-conviction signals.

---

## 7. Post-Signal Filter & Guard Pipeline

Once a strategy generates a candidate signal, it passes through the **13-stage filter chain** in [`app/analyzer/filters.py`](app/analyzer/filters.py):

```mermaid
flowchart TD
    S[Candidate Signal] --> F1{1. Feature Flags}
    F1 -- Disabled --> N[Reject: NEUTRAL]
    F1 -- Enabled --> F2{2. VWAP Time Window}
    F2 -- Outside 09:30-14:30 --> N
    F2 -- Valid --> F3{3. Reversal Morning Gate}
    F3 -- Before 09:30 --> N
    F3 -- Valid --> F4{4. Rule 1: Call Guard}
    F4 -- 15m Bear + ADX>=30 --> N
    F4 -- Passed --> F5{5. Rule 2: Put Exception}
    F5 -- 15m Bear + Z<-2.0 --> P5[Bypass Z-Block]
    F5 -- Standard --> F6{6. Hard ADX Filter}
    P5 --> F6
    F6 -- ADX < 25 on Trend Setups --> N
    F6 -- Passed --> F7{7. Hard Z-Score Block}
    F7 -- |Z| > 2.5 + ADX < 25 --> N
    F7 -- Passed --> F8{8. Moderate Z-Score Block}
    F8 -- Z > 1.5 + ADX < 35 on CALL --> N
    F8 -- Passed --> F9{9. BB Exhaustion Chase}
    F9 -- Overextended Body > 1.5 ATR --> N
    F9 -- Passed --> F10{10. Overextension Guard}
    F10 -- Range > 2.5x ATR or ALMA > 3x ATR --> N
    F10 -- Passed --> AP[Signal Approved for Scoring]
```

### Detailed Filter Specifications:
1. **Feature Flag Gates**: Checks `ENABLE_MOMENTUM_ENTRY` and `ENABLE_HS_TOP` (both default `False`).
2. **VWAP Bounce Time Window**: Restricts `VWAP_BOUNCE` to between `09:30` and `14:30` IST.
3. **Reversal Morning Filter**: Reversal setups (`ST_REVERSAL`, `HS_BOTTOM`, `DOJI_BOTTOM_REVERSAL`, `DOUBLE_TOP`, `DOUBLE_BOTTOM`) blocked before `09:30` IST to avoid opening whip.
4. **Rule 1: Counter-Trend CALL Guard**: Hard-rejects any `BUY_CALL` from reversal setups when `15m HTF == BEARISH` and `ADX >= 30`.
5. **Rule 2: Trend Continuation PUT Exception**: Detects strong downward momentum (`15m Bearish`, `ADX >= 25`, `Z-Score < -2.0`) and exempts the trade from oversold blocks.
6. **Hard ADX Floor**: Trend-following setups (`IMPULSE_SCALP`, `TREND_PULLBACK`, `TREND_CONTINUATION`, `DOUBLE_TOP/BOTTOM`) require `ADX >= 25`.
7. **Hard Z-Score Blocks**: If `|Z-Score| > 2.5` with `ADX < 25` and not sustained, entries in the direction of the stretch are blocked as severe mean-reversion risks.
8. **Moderate Z-Score Block**: `BUY_CALL` blocked if `Z-Score > 1.5` and `ADX < 35` (without sustained momentum).
9. **Bollinger Band Exhaustion Chase**: Blocks `BUY_CALL` if price breaks Upper BB with candle body > 1.5x ATR and Z > 1.5 (unless parabolic bypass granted).
10. **Transient Price Impact & Overextension Guard**:
    * **Candle Range Check**: `last_candle_range > 2.5 * ATR` blocks entry (prevents chasing spike exhaustion).
    * **ALMA Distance Check**: `abs(price - ALMA9) > 3.0 * ATR` blocks entry (prevents extreme mean divergence).

---

## 8. Signal Scoring System (NCFM Scoring Engine)

In [`app/analyzer/scoring.py`](app/analyzer/scoring.py), approved signals are scored against a confluence checklist. The minimum score required to trade is **`MIN_SCORE = 7`** (per Barry Johnson, *Algorithmic Trading & DMA*):

$$\text{Final Score} = \text{Base Score} + \Delta\text{Divergence} + \Delta\text{PCR/OI} + \Delta\text{RSI} + \Delta\text{Volume} + \Delta\text{Z-Score} + \Delta\text{Candle}$$

### Score Modifiers Table

| Factor | Condition | Adjustment |
|:---|:---|:---:|
| **Base Score** | Defined per setup in [`config.py:77-95`](app/analyzer/config.py#L77-L95) | +2 to +6 |
| **Divergence** | Dow Theory oscillator divergence confirmed at pivots | -2 to +2 |
| **PCR Alignment** | PCR > 1.2 on BUY_CALL or PCR < 0.8 on BUY_PUT | +2 |
| **OI Trend Confluence**| Option chain OI sentiment aligns with trade direction | +1 |
| **OI Trend Conflict** | Option chain OI sentiment opposes trade direction | -2 |
| **RSI Bull Pullback** | 5m Trend Bullish + RSI in pullback zone [35, 45] on CALL | +2 |
| **RSI Bear Pullback** | 5m Trend Bearish + RSI in resistance zone [55, 65] on PUT | +2 |
| **RSI Overbought** | RSI > 70 on BUY_CALL (non-parabolic) | -3 |
| **RSI Oversold** | RSI < 30 on BUY_PUT (non-parabolic) | -3 |
| **Volume Support** | Volume ratio > 1.2x 20-period moving average | +1 |
| **Low Volume Penalty**| Volume ratio <= 1.2x | -1 |
| **OI Surge Bonus** | Open interest surge detected within last 10 minutes | +2 |
| **Moderate Z-Score** | Z > 2.0 (CALL) or Z < -2.0 (PUT):<br>• Sustained trend (3 of 5 bars > 2.0 + ADX >= 25)<br>• Strong trend (ADX >= 40)<br>• Weak trend (ADX < 40) | <br>-1<br>-2<br>-4 |
| **Strong Candle** | Candle body > 60% of total range closing near extreme | +1 |

---

## 9. Trading Time Windows & Session Phasing

The system operates across **5 distinct time phases** (IST) throughout the market day, defined in [`config.py`](app/analyzer/config.py) and enforced in [`filters.py`](app/analyzer/filters.py) and [`trading_manager.py`](app/services/trading_manager.py):

| Time (IST) | Phase Name | System Behavior | Source Code Reference |
|:---|:---|:---|:---|
| **09:15 – 09:30** | **Pre-Trading / Warmup** | Ingests live ticks, builds initial candles, warms up VWAP & indicators. **No orders allowed**. | [`config.py:32`](app/analyzer/config.py#L32) |
| **09:30 – 11:45** | **Morning Trading Session** | Active signal generation and trade entry within setup windows. | [`filters.py:23`](app/analyzer/filters.py#L23) |
| **11:45 – 14:00** | **Midday Cutoff** | **Strict block on all new entries**. Existing positions continue to be monitored. | [`filters.py:20-21`](app/analyzer/filters.py#L20-L21) |
| **14:00 – 15:15** | **Afternoon Trading Session**| New trade entries permitted. Reversals active. | [`filters.py:27-28`](app/analyzer/filters.py#L27-L28) |
| **15:15** | **`NO_NEW_ENTRY_AFTER`** | **Hard gate**: `is_time_valid()` returns `False`. No new signals can be generated. | [`config.py:16`](app/analyzer/config.py#L16), [`filters.py:26`](app/analyzer/filters.py#L26) |
| **15:15 – 15:20** | **Position Runout Window** | Open trades continue trailing stops and checking momentum exit. | [`trading_manager.py:224-258`](app/services/trading_manager.py#L224-L258) |
| **15:20** | **`FORCE_EXIT_ALL_AT`** | **Hard force exit**: Any open position triggers `EXIT_ALL` (`reason="LATE_DAY_CUTOFF"`). Unfilled entry limit orders are cancelled. | [`config.py:17`](app/analyzer/config.py#L17), [`trading_manager.py:224-237`](app/services/trading_manager.py#L224-L237) |
| **15:30** | **`EOD_AUDIT_AT`** | **Database Audit**: Queries MongoDB `db.trades` for unclosed records, logs critical alerts, reconciles state. | [`config.py:18`](app/analyzer/config.py#L18), [`trading_manager.py:430-460`](app/services/trading_manager.py#L430-L460) |

### 9.1 DuckDB + Parquet + Redis Stream Recorder & Ultra-Fast Replay Engine
> **Detailed Documentation**: See [MARKET_DATA_RECORDER_AND_REPLAY_ENGINE.md](MARKET_DATA_RECORDER_AND_REPLAY_ENGINE.md)

1. **Zero-Latency Ingestion Tap**: Asynchronous memory queue decouples file persistence and Redis streaming from the live execution path (<1µs overhead).
2. **DuckDB In-Memory Buffering**: Vectorized SIMD buffering via `DuckDBParquetRecorder` with periodic atomic flushes to ZSTD-compressed Parquet.
3. **Redis Stream Ingestion & Fanout**: Real-time broadcast to `stream:market_data:YYYY-MM-DD` via `RedisStreamManager` with bounded memory (`MAXLEN ~ 200,000`).
4. **Ultra-Fast Replay Engine (>35,000+ Ticks/Sec)**: `DuckDBParquetDataSource` and `DuckDBParquetReplaySource` feed raw ticks into `UserTrader.on_market_data` for 50x faster backtesting with 100% live-replay parity.
5. **Vectorized SQL Analytics & Resampling**: `DuckDBMarketDataService` generates arbitrary OHLCV timeframes (`1s` to `1d`) on the fly via DuckDB `time_bucket()`.

---

## 10. Risk Management Engine

Risk parameters are enforced at runtime via [`RiskEngine`](app/services/risk_engine.py) (backed by Redis) and [`UserTrader`](app/services/trading_manager.py).

### Enforced Risk Rules
1. **Max Daily Loss Limit**:
   * Configured as a percentage of total capital: `max_daily_loss = 0.05` (5%).
   * On default ₹100,000 capital, maximum allowable daily loss is **₹5,000**.
   * When cumulative daily PnL drops below `-₹5,000`, [`risk_engine.py:55-58`](app/services/risk_engine.py#L55-L58) sets the Redis kill switch (`KEY_LOCKED = "1"`), permanently locking new trades for the session.
2. **Fixed Stop-Loss Cooldown**:
   * Following any trade closed on `STOP_LOSS`, [`trading_manager.py:400-420`](app/services/trading_manager.py#L400-L420) records `last_sl_time`.
   * For the next **5 minutes** (`sl_cooldown_minutes = 5`), all incoming signals are rejected ([`trading_manager.py:512-518`](app/services/trading_manager.py#L512-L518)).
3. **Single Active Trade Invariant**:
   * System enforces `if self.active_trade is not None: return`. Only one position can be open at a time per user session.
4. **Redis State TTLs**:
   * All daily risk keys in Redis (`trades`, `pnl`, `locked`) have an explicit **86,400-second (24-hour) TTL** set upon every update, preventing key leakage.

### Unenforced & Dead Risk Code
* **Max Trades Per Day Limit**: The Redis key `risk:{user}:{date}:trades` is incremented on every trade, but [`RiskEngine.can_trade()`](app/services/risk_engine.py#L46-L60) **does not check trade count**. The 5 trades/day limit is **CONFIGURED BUT NOT ENFORCED**.
* **Capital-Based Share Calculation**: [`RiskEngine.calculate_trade_size()`](app/services/risk_engine.py#L62-L80) calculates share quantities based on a 2% risk formula. This method is **DEAD CODE** and is never called in the runtime path.

---

## 11. Order Execution & Position Lifecycle

### Lot Sizing & Quantity Construction
Order quantities are derived strictly from contract lot sizes:
* **Bank Nifty**: `30` contracts per lot ([`trading_manager.py:81`](app/services/trading_manager.py#L81)).
* **Nifty 50**: `75` contracts per lot ([`trading_manager.py:83`](app/services/trading_manager.py#L83)).
* **Calculation**:
  $$\text{Raw Qty} = \text{lots} \times \text{size\_multiplier} \times \text{lot\_size}$$
  $$\text{Full Lots} = \max\left(1, \lceil \text{Raw Qty} / \text{lot\_size} \rceil\right)$$
  $$\text{Final Order Qty} = \text{Full Lots} \times \text{lot\_size}$$
  *Enforces ceiling rounding to ensure orders are always submitted in full, valid market lots.*

### Order Placement & Slippage Buffer
In [`trading_manager.py:700-717`](app/services/trading_manager.py#L700-L717):
* **Entry Orders**: Submitted as **`LIMIT`** orders with a **2% slippage buffer** above the live option LTP:
  $$\text{Limit Price} = \text{round}(\text{option\_ltp} \times 1.02, 1)$$
  *Falls back to `MARKET` only if live option LTP is unavailable ($\le 0$).*
* **Exit Orders**: All exits (SL, Target, Partial Exit, Force Exit) use **`MARKET`** orders to seek immediate fill completion subject to market liquidity.
* **Fill Polling Reality**: The system treats an order as active immediately upon receiving an `order_id` from Upstox. There is **no background fill-confirmation polling loop**. If the limit order remains pending without a fill, it is cancelled at the 15:20 force exit.

### Market Depth & Spread Gating
Before placing an entry order, [`trading_manager.py:630-664`](app/services/trading_manager.py#L630-L664) validates option order-book depth:
1. **Spread Check**: $\text{Best Ask} - \text{Best Bid} \le 5.0$ points. If spread exceeds ₹5.00, entry is blocked (`blocked_by_wide_spread`).
2. **Liquidity Check**: Cumulative ask quantity across the top 5 book levels must be $\ge 30$ contracts (or order quantity). If book is thin, entry is blocked (`blocked_by_thin_depth`).

### Trade Lifecycle State Machine (`trade_lifecycle_manager.py`)

```
   ┌─────────────────────────────────────────────────────────┐
   │                     ORDER SUBMITTED                     │
   │      Entry Price, Initial SL = 1.5 ATR, Target = 2.25 ATR │
   └────────────────────────────┬────────────────────────────┘
                                │
                                ▼
   ┌─────────────────────────────────────────────────────────┐
   │                   POSITION MONITORING                   │
   │  Checks every incoming tick for High/Low/LTP            │
   └───────┬─────────────────┬─────────────────┬─────────────┘
           │                 │                 │
           ▼                 ▼                 ▼
   ┌───────────────┐ ┌───────────────┐ ┌───────────────┐
   │  PARTIAL EXIT │ │  BREAK-EVEN   │ │ MOMENTUM EXIT │
   │  MFE >= 1.2 ATR│ │ MFE >= 1.5 ATR│ │ Adverse EMA / │
   │  Sells 50% Qty│ │ Move SL to BE │ │ MACDh Slope   │
   └───────────────┘ └───────┬───────┘ └───────┬───────┘
                             │                 │
                             ▼                 │
   ┌───────────────────────────────────┐       │
   │         TRAILING ATR STOP         │       │
   │  Trails at Current Price - 1.5 ATR│       │
   │  (Tightened to 0.5 ATR on Target) │       │
   └─────────────────┬─────────────────┘       │
                     │                         │
                     ▼                         ▼
   ┌─────────────────────────────────────────────────────────┐
   │                       TRADE EXIT                        │
   │  Market Sell -> Live LTP REST Fetch -> PnL Recorded     │
   │  SL Cooldown Triggered (if SL) -> Position Cleared      │
   └─────────────────────────────────────────────────────────┘
```

* **Initial Risk**: $\text{Stop Loss} = \text{Entry} \pm 1.5 \times \text{ATR}$; $\text{Target} = \text{Entry} \pm 2.25 \times \text{ATR}$ (Reward:Risk = 1.5).
* **Break-Even**: At **$1.0 \times \text{ATR}$** MFE, SL is moved to index entry price.
* **Partial Exit & Profit Lock**: At **$1.2 \times \text{ATR}$** MFE, triggers 50% partial exit for multi-lot positions and applies a $+0.3 \times \text{ATR}$ profit-lock SL floor.
* **Trailing Stop**: Activates at **$1.5 \times \text{ATR}$** MFE. Trails with a $1.2 \times \text{ATR}$ buffer, tightening to $0.8 \times \text{ATR}$ after target is reached (unless `target_action == "HARD_EXIT"`).
* **Momentum Exit**: Independent of ATR, closes the position immediately if 5-EMA slope or MACD histogram slope turns adverse.
* **PnL Staleness & Sanity Guards**: On exit, live LTP is fetched from Upstox REST API. If cached WebSocket LTP is used and age exceeds 2.0s, a warning is logged. If a trade exits on `STOP_LOSS` but calculated PnL is positive (corrupted quote), PnL is forced to ₹0.00 to prevent inflating daily capital statistics.

---

## 12. AI Validation Layer

The [`AIValidator`](app/services/ai_validator.py) class integrates Google Gemini (`gemini-1.5-flash`) to act as an automated senior trader veto:
* Formulates a structured JSON prompt with index trend, ADX, PCR 5-min trend, multi-timeframe EMA bias, and the last 5 1-minute candle OHLCV records.
* Prompts the LLM for Chain-of-Thought reasoning, returning a verdict (`GO` / `NO_GO`), confidence score (1–10), and rationale.
* **Operational Status**: **CURRENT BUT DISABLED BY DEFAULT** (`USE_AI_VALIDATION = False`). Can be enabled via `StartTradingRequest`.

---

## 13. Configuration Constants & Feature Flags

All core parameters are consolidated in [`app/analyzer/config.py`](app/analyzer/config.py):

### Core Numeric Constants

```python
class Config:
    ATR_PERIOD           = 14
    ATR_MIN_THRESHOLD    = 5.0
    SL_MULTIPLIER        = 1.5       # Stop Loss = 1.5x ATR
    TARGET_MULTIPLIER    = 2.25      # Target = 2.25x ATR (>1.5 Reward:Risk)
    MIN_SCORE            = 7         # Minimum NCFM confidence score to trade

    TIME_MORNING_START   = time(9, 30)
    TIME_MORNING_END     = time(11, 45)
    TIME_AFTERNOON_START = time(14, 0)
    TIME_AFTERNOON_END   = time(15, 30)

NO_NEW_ENTRY_AFTER       = "15:15"
FORCE_EXIT_ALL_AT        = "15:20"
EOD_AUDIT_AT             = "15:30"
```

### Complete Feature Flag Matrix

| Feature Flag Key | Default | Where Consumed | Impact / Behavior |
|:---|:---:|:---|:---|
| `ENABLE_VWAP_BOUNCE` | `True` | `filters.py:58` | Enables/disables Strategy 4 (`VWAP_BOUNCE`) |
| `ENABLE_OVEREXTENSION_GUARD` | `True` | `filters.py:237` | Enforces candle-range (2.5x ATR) and ALMA (3x ATR) bounds |
| `ENABLE_COUNTER_TREND_CALL_GUARD` | `True` | `filters.py:102` | Rule 1: Rejects counter-trend CALLs when 15m HTF is Bearish |
| `ENABLE_TREND_CONTINUATION_PUT` | `True` | `filters.py:123`, `trend_analyzer.py:316` | Rule 2: Allows PUT exception and inline PUT generator in strong downtrends |
| `ENABLE_DEPTH_GATING` | `True` | `trading_manager.py:630` | Validates option spread ($\le 5.0$) and depth qty ($\ge 30$) before order placement |
| `ENABLE_SHADOW_LOGGING` | `True` | `filters.py:103` | Records rule applied and shadow decision metadata in candle state |
| `PAPER_TRADING` | `True` | `trading_manager.py:43` | Controls simulated vs live broker order placement |
| `ENABLE_MOMENTUM_ENTRY` | `False` | `filters.py:56` | Disables `MOMENTUM_ENTRY` setup in Strategy 2 |
| `ENABLE_HS_TOP` | `False` | `filters.py:57` | Disables Head & Shoulders Top setup in Strategy 11 |
| `ENABLE_DYNAMIC_COOLDOWN` | `False` | `trading_manager.py:405` | Disables dynamic cooldown escalation (1m, 3m, 5m); uses fixed 5m |
| `ENABLE_REGIME_ENGINE` | `False` | `trend_analyzer.py:201` | Disables 4-tier ADX market regime scoring modifiers |
| `ENABLE_TREND_SCORE` | `False` | `scoring.py:59` | Disables 10-point trend checklist gate |
| `ENABLE_HTF_CONFIRMATION` | `True` | `filters.py` | Enables 15m HTF alignment filter |
| `ENABLE_EXHAUSTION_BYPASS` | `False` | `filters.py:181` | Disables Bollinger Band overextension bypass in parabolic regimes |
| `ENABLE_VWAP_REGIME_GATE` | `False` | `filters.py:149` | Disables regime-specific filtering for VWAP bounce |
| `USE_AI_VALIDATION` | `False` | `trading_manager.py:527` | Disables Gemini LLM trade validation calls |

---

## 14. Redis Command Bus & Data Schemas

### Redis Command Protocol (`trading:commands`)
Commands are published to Redis pub/sub channel `trading:commands` by FastAPI in [`app/main.py`](app/main.py):

```json
{
  "action": "START_TRADING",
  "user_id": "usr_12345",
  "data": {
    "access_token": "eyJ...",
    "strategy_config": {
      "trade_mode": "VIRTUAL",
      "capital": 100000.0,
      "PAPER_TRADING": true,
      "DEBUG_MODE": false,
      "AI_VALIDATION": false,
      "ENABLE_HS_TOP": false,
      "ENABLE_DEPTH_GATING": true,
      "MIN_DEPTH_QTY": 30,
      "MAX_SPREAD_WIDTH": 5.0
    }
  }
}
```

* Supported Actions: `START_TRADING`, `STOP_TRADING`, `UPDATE_SETTINGS`.

### Redis State Cache Keys
* `risk:{user_id}:{YYYY-MM-DD}:trades` — Daily trade count counter (`INCR`, TTL = 86,400s).
* `risk:{user_id}:{YYYY-MM-DD}:pnl` — Daily accumulated PnL float (`INCRBYFLOAT`, TTL = 86,400s).
* `risk:{user_id}:{YYYY-MM-DD}:locked` — Kill switch lock flag (`"1"`, TTL = 86,400s).

### MongoDB Data Schema (`db.trades`)
Persisted via Pydantic model [`VirtualTrade`](app/models/trade.py):
* `id`: UUID string.
* `user_id`: Target user identifier.
* `symbol`: Traded option instrument key (e.g., `NSE_FO|45000_CE`).
* `label`: Human-readable strike label (e.g., `45000_CE`).
* `trade_type`: `"CALL"` or `"PUT"`.
* `quantity`: Executed contract quantity.
* `mode`: `"PAPER"` or `"LIVE"`.
* `status`: `"SUBMITTED"`, `"OPEN"`, `"CLOSED"`, `"CANCELLED"`, `"REJECTED"`.
* `entry`: Nested object with `price`, `order_id`, `time`, `index_price`.
* `exit`: Nested object with `price`, `order_id`, `time`, `reason`, `ltp_source`, `ltp_age_seconds`.
* `risk_params`: `initial_sl`, `trailing_sl`, `target`.
* `pnl`: `absolute` and `percentage`.

---

## 15. Crash Recovery & Fault Tolerance

1. **Inline Crash Recovery (`trading_manager.py:924-955`)**:
   * On `UserTrader.start()`, queries MongoDB `db.trades` for any trade matching `user_id`, created today, with status not in `[CLOSED, REJECTED, CANCELLED, ERROR]`.
   * Rebuilds [`ActiveTradeContext`](app/services/trade_lifecycle_manager.py) in memory, restoring initial stop loss, trailing stop loss, and target levels.
   * Populates `strike_map` and resumes real-time trailing stop management seamlessly across process restarts.
2. **WebSocket Reconnection & Re-Sync**:
   * On connection drop, reconnects automatically and triggers `_refresh_option_chain_eagerly()` to re-fetch live strike mappings and re-subscribe immediately.
3. **Signal & Tick Concurrency Locks**:
   * `self._signal_lock = asyncio.Lock()`: Prevents concurrent race conditions when multiple ticks arrive while placing an order.
   * `self._market_data_lock = asyncio.Lock()`: Serializes WebSocket tick processing.
4. **End-of-Day Reconciliation (15:30 IST)**:
   * Catches any orphaned trades in the database and logs critical administrative alerts.

---

## 16. Known Gaps, Dead Code & Technical Debt

### Resolved Gaps (Fixed since Version 2.0)
* ✅ **Partial Exits Wired**: Partial exits execute real/simulated broker SELL orders and properly decrement active trade quantity.
* ✅ **Redis TTLs Implemented**: 24-hour expiration (86,400s) set on all daily risk keys.
* ✅ **Crash Recovery Active**: Resumes open positions from MongoDB upon startup.
* ✅ **Duplicate Signal Prevention**: Timestamp checks and signal locks prevent multi-tick re-entry on the same candle.
* ✅ **Slippage Protection**: Implemented via 2% buffered LIMIT orders rather than blind MARKET orders.

### Current Gaps & Technical Debt
1. **Lack of Broker Fill Polling**:
   * The system transitions trade state to active immediately upon receiving an `order_id` from Upstox. There is no asynchronous fill confirmation listener. If an entry limit order rests on the book without filling, the system monitors it as an active trade until cancelled at 15:20.
2. **Unenforced Trade Count Limit**:
   * The 5 trades/day limit is configured in documentation and tracked in Redis, but never evaluated in `RiskEngine.can_trade()`.
3. **Dead / Unused Code Modules**:
   * [`app/services/position_manager.py`](app/services/position_manager.py): Imported in `trading_manager.py` but never instantiated. Depth gating was reimplemented inline.
   * [`app/services/crash_recovery_service.py`](app/services/crash_recovery_service.py): Imported in `trading_manager.py` but never instantiated. Crash recovery was reimplemented inline.
   * `RiskEngine.calculate_trade_size()`: Orphaned method; runtime sizing uses fixed lots.
4. **Sub-Lot Partial Exit Limitation**:
   * If trading a single lot (e.g. 30 qty on Bank Nifty), a 50% partial exit cannot execute without breaking lot size rules, so partial profit booking is safely skipped.

---

## 17. References & Project Documentation

* **Project Overview & Setup**: [README.md](README.md)
* **Roadmap & System Analysis**: [PROJECT_DOCUMENTATION.md](PROJECT_DOCUMENTATION.md)

