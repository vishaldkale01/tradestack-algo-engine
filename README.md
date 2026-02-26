# Bank Nifty Scalping Service (TradeCore)

## 1. Overview
The Bank Nifty Scalping Service is a professional-grade automated trading system built for high-probability intraday scalping. It combines rule-based price action logic, multi-timeframe confirmation, and an optional AI-driven veto layer to navigate volatile markets safely.

---

## 2. Infrastructure & Architecture

### 2.1 Core Components
- **`TradingManager`**: The central orchestrator. It manages user sessions (`UserTrader`) and handles real-time data flows.
- **`UserTrader`**: A dedicated instance per user that maintains its own state (analyzers, execution services, risk engines, and active trades).
- **`UpstoxWebSocket`**: Manages the persistent socket connection to Upstox API for real-time OHLC and LTP feeds.
- **`TrendAnalyzer`**: The "Brain" of the system. Processes raw candle data into actionable technical signals.

### 2.2 Data Flow
```mermaid
graph TD
    WS[WebSocket Client] -->|Tick Data| UT[UserTrader]
    UT -->|Candle Data| TA[TrendAnalyzer]
    TA -->|Signal Generated| UT
    UT -->|Optional Check| AI[AI Validator]
    AI -->|Approved| RE[Risk Engine]
    RE -->|Passed| EX[Execution Service]
    EX -->|Order Placed| API[Upstox API]
```

---

## 3. Trading Strategy

### 3.1 Indicators
The system pre-warms with 5 days of historical data to ensure indicator accuracy:
- **EMA (9, 21, 200)**: Used for trend determination and pullback entries.
- **VWAP**: Primary benchmark for intraday trend direction (Bullish above, Bearish below).
- **Supertrend (10, 3)**: Provides directional bias and secondary exit points.
- **ADX (14)**: Volatility filter. Signals are only taken if ADX > 20, avoiding sideways/choppy markets.

### 3.2 Signal Logic
- **Directional Bias**: Derived from the 5-minute timeframe (resampled from 1-min ticks).
- **Pattern Detection**: Includes Hammer/Shooting Star, Engulfing, and Inside Bar detection at key locations (e.g., EMA9 pullback).
- **Open Interest (OI)**: Analyzes the Call/Put OI history to determine sentiment. A high PCR (Put-Call Ratio) trend supports long entries.

---

## 4. Execution Engine

### 4.1 Execution Modes
The system supports two distinct trading environments, configurable per user session:
- **Virtual (Paper) Trading**: Executes the full strategy logic, calculates PnL, and updates the dashboard, but skips the final Upstox API order placement. Ideal for forward-testing.
- **Live Trading**: Executes real orders directly with the Upstox broker API using the user's OAuth access token.

### 4.2 Order Lifecycle
The engine uses a State Machine to manage trades:
1.  **`PENDING_ENTRY`**: Signal detected, strike selected (ATM).
2.  **`OPEN`**: Order filled. Target and Initial SL are calculated based on ATR volatility.
3.  **`EXIT_PENDING`**: SL/Target hit or manual veto triggered.

### 4.2 Trade Management Rules
- **Break-Even**: If price moves in favor by 1.0x ATR, SL is moved to Entry Price.
- **Partial Exit**: At 1.2x ATR, 50% of the position is closed to lock in profits.
- **Trailing Stop**: Custom trailing starts at 1.5x ATR, using the previous 1-min candle's High/Low as an anchor.

---

## 5. Risk Management (`RiskEngine`)
To prevent catastrophic losses and manage exposure, the system integrates with **Redis** and implements several safety nets:
- **Daily Loss Limit**: Automatically locks trading if the cumulative loss exceeds the threshold.
- **Max Trades**: Limits the number of trades per day to prevent revenge trading.
- **State Persistence**: Unlike in-memory variables, Redis state survives application restarts.

---

## 6. Persistence & Auditing

### 6.1 MongoDB Collections
- **`trades`**: Stores full lifecycle of every trade (Entry/Exit price, PnL, Time).
- **`signals`**: Logs every generated signal with technical values (RSI, ADX, Patterns) and **processing latency**.
- **`snapshots`**: 5-minute snapshots of market state (PCR, Spot price) for historical charting.
- **`audit_logs`**: System-level events (Logins, WS connection errors, AI vetos).

---

## 7. AI Validation Layer (`AIValidator`)
An optional **Gemini 1.5 Flash** integration serves as a "Senior Trader" verification.
- **Veto Mechanism**: Before execution, the signal context (last 20 candles + pattern) is sent to the AI.
- **Reasoning**: If the AI detects a "Bull Trap" or "Chop," it returns a `NO_GO` with clear logic, which is then stored in the audit logs.

---

## 8. Market Replay Engine (Backtesting)
Built for rigorous backtesting without risk:
- **Historical Injector**: Plays back historical ^NSEBANK 1-min data.
- **Mock Services**: Simulates API responses for market data and trade execution.
- **PnL Analysis**: Tracks points gained/lost based on index levels or option approximations.

---

## 9. Operational Guide (Getting Started)

### 9.1 Prerequisites
1.  **Environment**: Python 3.10+
2.  **Databases**: 
    -   **Redis**: Standard installation (running on `localhost:6379`).
    -   **MongoDB**: Standard installation (running on `localhost:27017`).
3.  **Dependencies**:
    ```bash
    pip install pandas pandas_ta motor redis google-generativeai yfinance httpx
    ```

### 9.2 Configuration (`.env`)
Create a `.env` file in the root directory:
```env
UPSTOX_ACCESS_TOKEN=your_token_here
GEMINI_API_KEY=your_gemini_key_here
MONGODB_URI=mongodb://localhost:27017
REDIS_URL=redis://localhost:6379
DATABASE_NAME=upstox_trading
```

### 9.3 Running a Market Replay (Backtest)
```bash
python -m tests.run_replay
```
- **Edit Duration**: Modify `tests/run_replay.py` to change the `ticker.history(period="5d")` window.

### 9.4 Initiating Paper Trading
1.  **Configure `UserTrader`**: Ensure config has `PAPER_TRADING: True`.
    ```python
    config = {
        "PAPER_TRADING": True,
        "USE_AI_VALIDATION": True,
        "MAX_TRADES": 5
    }
    ```
2.  **Launch**: Initialize `TradingManager` and start user session.
    ```python
    manager = TradingManager()
    await manager.start_user_trading(user_id="user_1", access_token=token, config=config)
    ```

### 9.5 Troubleshooting
- **Unicode Errors**: Ensure you use the ASCII-safe logging versions for Windows compatibility.
- **Warm-up**: If indicators are empty, increase the historical data fetch window on startup.
