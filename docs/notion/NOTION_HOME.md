# 🏦 Algo-Execution-Service: Notion Dashboard

Welcome to the central hub for the **Algo-Execution-Service**. This documentation is designed to give you a "Notion-style" interactive experience, explaining how our high-frequency trading automated system works from tick to trade.

---

## 🧭 Navigation
Explore the deep-dive sections below. Each document is optimized for a direct import into Notion.

| Section | Description | Link |
| :--- | :--- | :--- |
| **🔄 System Flow** | The lifecycle of a trade: Tick → Logic → Order. | [View Flow](docs/notion/SYSTEM_FLOW.md) |
| **🧠 Signal Logic** | Indicators, scoring systems, and multi-timeframe bias. | [View Logic](docs/notion/SIGNAL_LOGIC.md) |
| **🕯️ Pattern Strategy** | Detailed candlestick pattern recognition (Hammer, Engulfing). | [View Patterns](docs/notion/CANDLESTICK_STRATEGY.md) |
| **🛡️ Risk & Recovery** | Trailing SL, daily limits, and crash recovery. | [View Safety](docs/notion/RISK_RECOVERY.md) |
| **💻 Codebase Guide** | Mapping features to files and core implementation snippets. | [View Code](docs/notion/CODEBASE_GUIDE.md) |
| **⚡ Market Data Engine** | DuckDB + Parquet Recorder & >35k ticks/sec Replay Engine. | [View Engine](docs/notion/MARKET_DATA_ENGINE.md) |

---

## 🚀 Project Overview
The **Algo-Execution-Service** is a mission-critical Python backend that handles:
-   **Low Latency Ingestion**: Direct WebSocket ingestion from Upstox V3.
-   **Technical Analysis**: Real-time 1-min candle processing with 7+ indicators.
-   **Smart Execution**: Delta-based option strike selection and limit order protection.
-   **Persistence**: Complete audit trail in MongoDB for backtesting and UI syncing.

> [!TIP]
> **Notion Tip**: To import these into your workspace, simply click "Import" in Notion, select "Markdown", and point to these files. Mermaid diagrams and callouts will convert automatically!

---

## 🛠️ Technology Stack
-   **Core**: Python 3.10+ (AsyncIO)
-   **Broker**: Upstox V3 API
-   **Database**: MongoDB (Event Log) & Redis (Real-time Bus)
-   **Indicators**: `pandas_ta`, `NumPy`, `SciPy`
-   **Dashboard**: React/Vue (External Integration)

---
© 2024 Trading Intelligence System
