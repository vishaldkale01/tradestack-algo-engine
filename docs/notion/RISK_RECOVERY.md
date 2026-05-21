# 🛡️ Risk & Recovery: Safety & Resilience

The **Algo-Execution-Service** is built for reliability. This document outlines the safeguards that protect capital and ensure the system can recover from crashes or internet disconnects.

---

## 🛑 1. Portfolio-Level Risk Control
The `RiskEngine` acts as a global "Circuit Breaker" before any order is placed.

| Setting | Default Value | Description |
| :--- | :--- | :--- |
| **Max Drawdown** | 5% | Global circuit breaker halting all trades if daily equity drops > 5%. |
| **Risk Per Trade** | 2% | Size of the capital dynamically risked on a single stop-loss. |

> [!CAUTION]
> The system calculates dynamic lot sizing `(Equity * Risk%) / Stop-Loss Distance` to natively equalize total monetary risk irrespective of the underlying option premium.

---

## 📉 2. Trade-Level Safety (Trailing SL & Target)
For every active trade, the `ActiveTradeContext` monitors price ticks for exit triggers.

1.  **Instant Momentum Exit (Impulse)**: The algorithm constantly checks the 5-EMA and MACD slope on every tick. The very millisecond either indicator crosses *against* the active position, a `MARKET` order is placed.
2.  **ATR-Based Stop Loss**: We use $1.5 \times ATR$ (Average True Range) to establish the initial logical hard stop.
3.  **Trailing Mechanism**: As the price moves in our direction, the stop-loss "trails" up or down to reliably lock in profits.
4.  **Target Exit**: A fixed profit target ($2.0 \times ATR$) is securely set at entry.

---

## ⚡ 3. Crash Recovery (The "Resurrection" Logic)
A mission-critical feature: if the Python service restarts while a trade is open, it **re-attaches** to the live trade.

```mermaid
graph TD
    A[Service Start] --> B[Check MongoDB for OPEN Trade]
    B -- Found --> C[Reconstruct VirtualTrade Object]
    C --> D[Subscribe to Symbol & Option WebSocket]
    D --> E[Resume Trailing SL & Target Management]
    B -- Not Found --> F[Normal Startup Flow]
```

> [!TIP]
> **Why?** This prevents "Ghost Trades" (orders open at the broker with no tracking logic) in case of a server crash.

---

## 🔄 4. Market Snapshots & Audit Trails
Every 5 minutes, the system saves a "Market Snapshot" into MongoDB.

-   **Snapshot includes**: Current Spot, PCR, CPR levels, Indicators, and **Rejection Reasons** (if no signal was generated).
-   **Why?** This allows for forensic analysis (Post-Mortem) of why a signal was or WASN'T triggered during a specific market move.

---
[Return to Home](docs/notion/NOTION_HOME.md)
