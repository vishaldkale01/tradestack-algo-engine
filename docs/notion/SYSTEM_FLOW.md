# 🔄 System Flow: Tick-to-Trade Lifecycle

This document explains the high-level data flow and the precise sequence of events that occurrence from the moment a price tick arrives from the broker to the final trade execution.

---

## 📈 1. Market Data Ingestion
The system uses a persistent WebSocket connection to capture real-time market data.

> [!NOTE]
> **Why WebSocket?** Real-time ticks are essential for calculated indicators (VWAP, ALMA) that change per minute.

```mermaid
sequenceDiagram
    participant B as Upstox API
    participant W as WebSocket Client
    participant T as UserTrader
    participant A as TrendAnalyzer

    B->>W: Raw Tick (LTP + OHLC)
    W->>T: on_market_data(message)
    T->>T: Normalize Data (PIPE format)
    T->>A: process_tick(candle)
    A->>T: Returns Signal (BUY_CALL/PE)
```

---

## 🚦 2. Signal Processing & Risk Gate
If the `TrendAnalyzer` generates a signal, several "safety check" gates must be passed.

1.  **Risk Check**: `RiskEngine` verifies if we've hit daily loss limits or max active trades.
2.  **Duplicate Check**: A signal lock prevents double-buying during rapid ticks.
3.  **AI Validation (Optional)**: If enabled, the Gemini AI reviews the context (PCR, 5m Bias) to "Veto" or "Approve" the setup.

---

## 🎯 3. Smart Strike Selection
We don't just buy "at-the-money". We use a delta-matching algorithm for optimal premium stability.

> [!TIP]
> **The Delta Formula:**
> -   **Strong Signal (Score 7+)**: Target Delta ~0.65 (Slightly In-The-Money)
> -   **Normal Signal**: Target Delta ~0.50 (At-The-Money)

---

## ⚡ 4. Execution & Persistence
Once the strike is selected, the `OrderExecutionService` places a **Limit Order** (with a 2% slippage buffer) for maximum protection.

```mermaid
flowchart LR
    E[Execution Service] -- Limit Order --> B[Upstox API]
    B -- OrderID --> E
    E -- Success --> V[Virtual Trade Wrapper]
    V -- Save --> M[(MongoDB)]
    V -- Broadcast --> R[Redis Pub/Sub]
```

---

## 🛠️ Summary Table

| Step | Component | Key Logic |
| :--- | :--- | :--- |
| **Ingestion** | `UpstoxWebSocket` | Raw bytes → Normalized JSON. |
| **Aggregation** | `on_market_data` | Ticks → 1-min OHLC candles. |
| **Analysis** | `TrendAnalyzer` | Technical Pattern Recognition. |
| **Gating** | `RiskEngine` | Portfolio-level safety checks. |
| **Execution** | `OrderExecutionService` | API order placement & SL setup. |
| **Sync** | `RedisManager` | Updates the Frontend Dashboard. |

---
[Return to Home](docs/notion/NOTION_HOME.md)
