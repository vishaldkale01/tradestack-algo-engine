# 🛡️ Risk & Recovery: Safety & Resilience

The **Algo-Execution-Service** is built for reliability. This document outlines the safeguards that protect capital and ensure the system can recover from crashes or internet disconnects.

---

## 🛑 1. Portfolio-Level Risk Control
The `RiskEngine` acts as a global "Circuit Breaker" before any order is placed.

| Setting | Default Value | Description |
| :--- | :--- | :--- |
| **Max Trades** | 5 | Total active trades allowed per session. |
| **Max Loss** | ₹2500 | Daily loss threshold at which the system stops trading. |
| **Check Max Trades** | TRUE | If enabled, the system enforces a strict per-user trade limit. |

> [!CAUTION]
> Once the **Max Loss** threshold is reached, the system will set `can_trade = FALSE` for the remainder of the trading day.

---

## 📉 2. Trade-Level Safety (Trailing SL & Target)
For every active trade, the `ActiveTradeContext` monitors price ticks for exit triggers.

1.  **ATR-Based Stop Loss**: We use $1.5 \times ATR$ (Average True Range) to determine initial stop-loss.
2.  **Trailing Mechanism**: As the price moves in our direction, the stop-loss "trails" up or down to lock in profits.
3.  **Target Exit**: A fixed profit target ($2.0 \times ATR$) is set at entry.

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
