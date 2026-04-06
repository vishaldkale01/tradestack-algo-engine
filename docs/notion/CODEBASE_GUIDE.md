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

## 🔐 5. Security & Persistence
-   **Environment Blocks**: All API keys and tokens are pulled from `.env`.
-   **MongoDB Schemas**: Signals and trades are stored in flexible JSON documents for easy querying.

---
[Return to Home](docs/notion/NOTION_HOME.md)
