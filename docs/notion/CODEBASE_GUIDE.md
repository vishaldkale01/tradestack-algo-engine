# 💻 Codebase Guide: Developer Reference

The **Algo-Execution-Service** is a modular Python system. This guide maps core features to specific files and provides critical code snippets for technical reference.

---

## 📂 1. Project Map (Folder Structure)

| Directory | Feature | Description |
| :--- | :--- | :--- |
| `app/services/` | **Core Engines** | `trading_manager.py`, `trend_analyzer.py`, `risk_engine.py`. |
| `app/models/` | **Data Objects** | `trade.py` (VirtualTrade, Signal). |
| `app/utils/` | **Helpers** | `patterns.py` (Candlestick Logic), `math_utils.py`. |
| `app/database/` | **Persistence** | MongoDB connection & snapshot logic. |
| `scripts/` | **Tools** | `parse_logs.py`, `warmup_history.py`. |

---

## 🏗️ 2. Key Class: `UserTrader`
The `UserTrader` is the primary orchestrator for a single user's session.

> [!NOTE]
> **Key Method: `on_market_data`**
> This is the high-frequency entry point. It receives ticks, forms candles, and triggers the analyzer.

```python
async def on_market_data(self, message):
    # 1. Extract LTP & OHLC
    # 2. Update Multi-Timeframe State
    # 3. Analyze for Signals
    signal = await asyncio.to_thread(self.analyzer.process_tick, symbol, candle)
```

---

## 🧠 3. Key Class: `TrendAnalyzer`
The `TrendAnalyzer` contains the "Strategy Brain".

> [!TIP]
> **Performance Optimization**: We offload `TrendAnalyzer.process_tick` to a separate thread (`asyncio.to_thread`) to avoid blocking the WebSocket ingestion loop.

---

## 🚀 4. Critical Logic: Signal Scoring
The most important logic block in `trend_analyzer.py`:

```python
# Confidence Scoring logic
if state.pcr > 1.2 and signal == "BUY_CALL": score += 2
if state.pcr < 0.8 and signal == "BUY_PUT": score += 2
if rsi > 50 and signal == "BUY_CALL": score += 1
if rsi < 50 and signal == "BUY_PUT": score += 1

# Scoring Penalty for RSI Extremes
if adx < 45 or vol_boost <= 1.1:
    if rsi > 70 and signal == "BUY_CALL": score -= 3
    if rsi < 30 and signal == "BUY_PUT": score -= 3
```

---

## ⚡ 5. Bank Nifty Scalping Optimizations (Impulse)
The system incorporates strict rule-based constraints customized for momentum option buying on Bank Nifty:

1. **Impulse Filter**: Entries demand both the EMA-5 and MACD histogram to slope favorably (`impulse_long_allowed`). Exits are ruthless: the moment **either** turns against the trade, a Market Exit is triggered (`check_momentum_exit` in `trend_analyzer.py`).
2. **Time Exclusions**: Execution restricts solely to the most volatile windows: Open (9:15-10:15) and Final Hour (14:30-15:30), explicitly avoiding the noise of the 12-2 PM lunch slump.
3. **Hard 5-Min Alignment**: Signals must be strictly supported by the 5-Minute timeframe's EMA-21 trend bias.
4. **Delta & Risk Constraints**: ATM options strictly target a Delta of `0.65` for optimal gamma tracking, protected by an immediate 1.5x ATR trailing stop (`trade_lifecycle_manager.py`).

---

## 🔐 6. Security & Persistence
-   **Environment Blocks**: All API keys and tokens are pulled from `.env`.
-   **MongoDB Schemas**: Signals and trades are stored in flexible JSON documents for easy querying.

---
[Return to Home](docs/notion/NOTION_HOME.md)
