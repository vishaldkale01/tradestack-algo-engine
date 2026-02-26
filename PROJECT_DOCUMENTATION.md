# Trading System — Technical Documentation

<aside>
📘

**Document:** Trading System Architectural Analysis & Roadmap

**Audience:** Investors, developers, and technical stakeholders

**Stage:** Late prototype / early production

</aside>

### Project overview

This project is an automated trading platform built on a multi-service architecture:

- A **Python analysis and signal engine** that ingests real-time market data, computes indicators, generates signals, and enforces risk checks.
- A **Node.js broker integration service** that handles **Upstox OAuth2**, broker API calls (place/modify/cancel orders), and execution status updates.
- Shared infrastructure for **Redis Pub/Sub** (asynchronous command bus) and **MongoDB** (persistence for trades, signals, snapshots, and metrics).

### Problem statement

Building a reliable trading system requires:

- Low-latency **real-time market ingestion** and indicator computation.
- Deterministic, testable **strategy execution** with guardrails.
- Broker connectivity right now we only focused on upstox.
- A dashboard for **monitoring, control, and auditability we use Vue js or react Js**.

### Proposed solution

A decoupled, event-driven design:

- Python focuses on **market analysis + signal generation + risk gating + order execution** .
- Node.js focuses on **broker execution + error handling + trade status sync**.
- Redis Pub/Sub provides the **handoff bridge** for trade requests and execution updates.
- MongoDB stores the **system of record** for trades, signals, snapshots, and daily metrics.

---

## System architecture

### High-level components

- **Frontend (Planned):** A Vue.js or React.js dashboard for real-time monitoring and system control.
    
    Users will configure trade setups, manage strategies, adjust risk parameters, track live trades, view performance metrics, and access system logs.
    
- **Python service (algo-execution-service):** Market data → indicators → strategies → risk engine → publish commands.
- **Node.js Service (Upstox Integration Layer)**
    
    Responsible for user authentication, secure broker API communication, order execution, and real-time event publishing via WebSocket/Redis.
    
    This service also collects and processes trading analytics across all users.
    
    - **Redis:** Pub/Sub channels for trade commands and execution updates.
- **MongoDB:** Persistence layer for backtesting, audits, and dashboard queries.
- **External:** Upstox V3 Market Data + Order APIs.

### Production wireframe (service connectivity)

```mermaid
flowchart TD
    %% Colors
    classDef react fill:#282c34,stroke:#61dafb,stroke-width:2px,color:#fff;
    classDef node fill:#1a1a2e,stroke:#339933,stroke-width:2px,color:#fff;
    classDef redis fill:#2b191a,stroke:#dc382d,stroke-width:2px,color:#fff;
    classDef py fill:#1e2530,stroke:#3776ab,stroke-width:2px,color:#fff;
    classDef mongo fill:#1a2b1f,stroke:#4DB33D,stroke-width:2px,color:#fff;

    A[React User Login]:::react --> B[Node.js Generates Token]:::node
    
    B --> C[Node sends START Signal + Token + Config]:::node
    C --> D[Redis Pub/Sub]:::redis
    D --> E[Python Algo Service]:::py
    
    E --> F[Python Initializes Socket]:::py
    F --> G[Python Fetches Contract & Option Chain Data]:::py
    G --> H[Python Subscribes to Instruments]:::py
    
    H --> I((Python Continuously <br/>Analyzes Tick Data)):::py
    
    I -- "If Signal" --> J[Python Executes Trade]:::py
    
    J --> K[Python adds it to MongoDB]:::mongo
    J --> L[Python sends Update Command]:::py
    
    L --> M[Redis Pub/Sub]:::redis
    M --> N[Node.js updates frontend]:::node

```

---

## Service breakdown

### 1) Python service: `algo-execution-service`

**Responsibilities**

- Market data ingestion over WebSocket (Upstox V3 SDK).
- Build 1-minute OHLC candles and maintain strategy context.
- Compute indicators:
    - VWAP, EMA, RSI, ADX, ALMA, Z-Score, Supertrend.
- Execute strategy logic:
    - Trend Pullbacks, CPR Bounce, Supertrend Reversal (and candlestick patterns like Hammer/Engulfing/Shooting Star).
- Risk engine checks (position sizing, SL/target constraints, daily risk limits).
- Optional AI validation layer (Gemini) for additional context.
- Persist signals and snapshots in MongoDB.
- **Execute trades directly** via the Upstox API for minimum latency.
- **Publish trade execution updates** to Redis Pub/Sub (so the Node.js backend can instantly update the React dashboard).
- Subscribe to Upstox order updates (to keep the internal risk engine state in sync with actual fills/rejections).

**Key risks noted in the analysis**

- CPU-heavy `on_market_data` loop can become a **latency bottleneck** under high-frequency ticks.
- In-memory trade state (e.g., per-user trader instances) increases risk during crashes, despite MongoDB persistence.

### 2) Node.js service: `upstox`

**Responsibilities**

- OAuth2 authentication and token lifecycle.
- Upstox SDK wrapper for:
    - Profile, funds, and order placement.
- Subscribe to Redis `trading:commands` and execute broker actions:
    - `placeOrder`, `modifyOrder`, `cancelOrder`.
- Normalize broker errors (margins, timeouts, partial fills).
- Publish execution status updates back to Redis.
- Persist trades and aggregated metrics to MongoDB.

### 3) Redis (message bus)

**Purpose**

- Decouples analysis from execution so each service can scale and restart independently.

**Recommended channels (example)**

- `trading:commands` (Python → Node.js)
- `execution:updates` (Node.js → Python)
- `system:alerts` (optional, for monitoring hooks)

### 4) MongoDB (system of record)

**Purpose**

- Store immutable event history for audits and backtesting.
- Provide fast reads for dashboard.

---

## Data flow explanation

1. **Upstox → Python**: WebSocket ticks stream into Python.
2. **Python** computes candles, indicators, and evaluates strategies.
3. **Python risk engine** approves or rejects a signal.
4. **Python → Upstox**: Python Risk Engine executes the trade **directly via Upstox API** (for ultra-low latency).
5. **Upstox → Python**: Python receives immediate order acknowledgment and execution status.
6. **Python → Redis**: Python publishes trade execution updates (submitted/filled/rejected) to Redis.
7. **Redis → Node.js**: Node.js consumes the execution updates and instantly pushes them to the React Dashboard via WebSocket.
8. **Python → MongoDB**: Signals, trades, snapshots, and daily metrics are written for analytics + UI persistence.

### Runtime flow (live trading)

1. Recovery and safety (planned)
- On restart, Node.js will query Upstox and MongoDB to rebuild open trade state.
- Node.js can implement safety square-off when Python is down.

---

## API structure (planned)

The roadmap proposes Node.js as the API gateway for the dashboard.

### REST endpoints (examples)

- `GET /api/metrics/today`
    - Returns daily_metrics for the user.
- `GET /api/trades/active`
    - Returns open/partial trades.
- `GET /api/signals/history?date=YYYY-MM-DD`
    - Returns signal history with status and context.

### WebSockets ([Socket.io](http://Socket.io)) events (examples)

- `signal:new`
- `trade:update`
- `pnl:tick`

---

## Database structure (MongoDB)

### Collection: `trades`

Stores the full lifecycle of a trade execution (submitted → open/partial → closed/cancelled/rejected).

**Suggested fields (as per the analysis)**

- trade identifiers: `trade_id (UUID)`, `user_id`, `symbol`, `trade_type`, `mode`, `status`, `quantity`
- entry/exit blocks with `order_id`, `price`, `time`, `signal_id`, `reason`
- risk parameters: `initial_sl`, `trailing_sl`, `target`
- pnl: `absolute`, `percentage`, `brokerage_est`, `net_pnl`

**Indexes (recommended)**

- `{ user_id: 1, created_at: -1 }`
- `{ status: 1 }`
- `{ trade_id: 1 }`

### Collection: `signals`

Stores every generated signal (executed/rejected/ignored) for backtesting and refinement.

**Key fields**

- `user_id`, `instrument_key`, `timestamp`
- `strategy`, `direction`, `confidence_score`
- `status`, `rejection_reason`
- `technical_context` (snapshot of indicators/price)
- `ai_validation` (requested/verdict/reason)

### Collection: `daily_metrics`

Pre-aggregated per-user daily metrics for fast dashboard loads.

- `user_id`, `date`
- `win_rate`, `gross_pnl`, `net_pnl`, `max_drawdown`

### Collection: `market_snapshots`

Periodic market context (e.g., 5-minute snapshots) to enable replay and charting.

---

## Technology stack

### Core

- **Python**: strategy engine, indicators, risk engine, market ingestion
    - `pandas_ta`, SciPy utilities (Z-score), custom math utilities
- **Node.js**: broker integration, OAuth2, execution APIs, realtime server
    - Upstox SDK wrapper, [Socket.io](http://Socket.io) (planned)

### Infrastructure

- **Redis**: Pub/Sub command and status bus
- **MongoDB**: trades, signals, snapshots, metrics

### Frontend (planned)

- **Vue 3 + Vite**
- Charts: Lightweight Charts (TradingView)

### AI (optional)

- Gemini for AI signal validation

---

## Deployment architecture (target)

### Containerized stack (planned)

- Python container
- Node.js container
- Redis container
- MongoDB container

### Environments

- dev
- staging
- production

### Observability (recommended)

- Centralized logs for both services
- Metrics and alerts for:
    - WebSocket disconnects
    - broker API error rates
    - PnL/risk limit breaches
    - service health and lag in Redis queues

---

## Future improvements (roadmap)

**Phase 1: Communication & Execution Bridge (1–2 weeks)**

- Standardize Redis payload for trade execution statuses.
- Python handles all API order execution directly for minimum latency.
- Python publishes Trade Status updates natively to Redis.
- Node.js consumes execution statuses from Redis and immediately broadcasts them.
- Integrate MongoDB `trades` and `daily_metrics` directly into Python's execution flow.

**Phase 2: Live Trade Management & Sync (2–3 weeks)**

- State recovery on Python startup (Upstox open orders vs MongoDB).
- Safety net: Python daemon manages its own square-off if risk limits are breached.
- Python risk engine pulls real MTM from the broker (Upstox) natively rather than relying only on local simulated math.

**Phase 3: Frontend API + React Dashboard (3–4 weeks)**

- REST endpoints on Node.js for metrics, active trades, signal history.
- WebSocket streaming from Node.js to React UI for real-time updates.
- UI modules: Overview, Signal Feed, Control Panel, Charts.

**Phase 4: Productionization & DevOps (1–2 weeks)**

- Dockerize all services (Python, Node, UI).
- Central logging.
- Deploy to AWS/GCP.
- Uptime monitoring and alerting (Telegram/Slack).

---

## Known risks and mitigations

- **Latency in Python tick loop**
    - Mitigation: Batching, vectorization (NumPy/Pandas), offloading heavy indicator computation to worker processes, or handling WebSocket and Execution on entirely separate threads (AsyncIO).
- **In-memory trade state**
    - Mitigation: Treat Upstox as the absolute source of truth for open orders, backed by MongoDB for historical logging. Implement a startup reconciliation function in Python to match local state with Upstox API state before resuming trading.
- **Broker/API instability**
    - Mitigation: Target specific API limits (e.g., Upstox rate limits). Implement retry policies, circuit breakers, idempotency keys, and robust error taxonomy directly in the Python execution service.