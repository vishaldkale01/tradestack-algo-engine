# DuckDB + Parquet Market Data Architecture & High-Parity Replay Engine

> **Document Version:** 3.0  
> **Status:** Phase 1, Layer 1 Clock Abstraction, and Phase 4 Fill Simulator Merged to `main`  
> **Target Service:** `algo-execution-service`  
> **Audience:** Core Engineering, Quantitative Researchers, System Operators  

---

## 1. Executive Summary & Phase Status

In high-frequency and quantitative trading systems, backtest reliability is entirely constrained by **data fidelity** and **execution parity**. Traditional backtesting frameworks often suffer from look-ahead bias, wall-clock timing leakage, unmodelled bid-ask spreads, zero-cost fee assumptions, and slow decompression bottlenecks.

The `algo-execution-service` incorporates a complete **Zero-Latency Ingestion Sidecar, DuckDB In-Memory Buffering, Columnar Parquet Storage, Unified Clock Abstraction, and High-Fidelity Depth-Aware Fill Simulator**.

### Implementation Roadmap & Current Status

| Phase / Module | Scope | Status | Verification & Test Evidence |
| :--- | :--- | :--- | :--- |
| **Phase 1: Market Data Capture** | Async sidecar capture, ZSTD Parquet compaction, and session auditing. | **DONE** (Merged) | Audited on 2026-09-28 (1.94M ticks): 0 dropped frames, 0 out-of-order ticks, 0 crossed books, 100% full 5-level depth. |
| **Layer 1: Clock Abstraction** | `IClock`, `SystemClock`, `SimulationClock` in `app/utils/clock.py`. | **DONE** (Merged) | `tests/test_layer1_clock_parity.py` (10/10 PASS). Fixed live-trading wall-clock SL cooldown masking bug. |
| **Phase 4: Fill Simulator** | `OrderBookFillSimulator`, 5-level VWAP sweep, latency queue, itemized fee engine. | **DONE** (Merged) | `tests/test_fill_simulator.py` (9/9 PASS). Replay validated on 2026-09-28 session (2 real trades, 4 fills). |
| **Phase 2: Option Chain Snapshots** | Periodic option chain snapshot persistence for dynamic historical strike selection. | **NOT STARTED** | Strike maps currently statically pre-mapped in test harnesses during replay. |
| **Phase 5: Multi-Day Batch Backtesting** | CLI extension for multi-day date ranges, automated metrics exports, and tear sheets. | **NOT STARTED** | Replay runner currently driven via individual session scripts. |

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                                ARCHITECTURAL HIGHLIGHTS                                │
├──────────────────────────┬─────────────────────────────┬───────────────────────────────┤
│ ⚡ Non-Blocking Sidecar   │ 🏎️ ~10k Ticks/Sec Replay    │ 📊 Realistic Fill Simulator   │
│ Decoupled async memory   │ Measured on real session    │ 5-level depth sweep, 100ms    │
│ queue (sub-ms enqueue is │ scan (~10k ticks/sec;       │ latency scheduling, and real  │
│ benchmark-estimated).    │ synthetic reaches >35k/s).  │ statutory derivatives fees.   │
└──────────────────────────┴─────────────────────────────┴───────────────────────────────┘
```

---

## 2. High-Level Architecture & Component Flows

### 2.1 Live Market Data Ingestion & Storage Pipeline (Phase 1)

```mermaid
flowchart TD
    classDef ws fill:#1a1a2e,stroke:#339933,stroke-width:2px,color:#fff;
    classDef live fill:#1e2530,stroke:#3776ab,stroke-width:2px,color:#fff;
    classDef mem fill:#2b191a,stroke:#dc382d,stroke-width:2px,color:#fff;
    classDef duck fill:#432900,stroke:#ffd000,stroke-width:2px,color:#fff;
    classDef store fill:#1a2b1f,stroke:#4DB33D,stroke-width:2px,color:#fff;

    WS[Upstox V3 Market Data Feed]:::ws -->|Binary Protobuf| SDK[Upstox WebSocket Client]:::ws
    
    subgraph CriticalPath [Critical Live Trading Path (<100 µs)]
        SDK -->|Threadsafe Dispatch| TM[UserTrader / Analyzer Pipeline]:::live
        TM -->|Signals & Risk Gating| EXE[Order Execution Engine]:::live
    end

    subgraph AsyncRecorder [Decoupled Async Sidecar Recorder]
        SDK -.->|Non-Blocking Enqueue| Q[Async Memory Queue]:::mem
        Q --> FLUSHER[Background Flusher Task]:::mem
        
        FLUSHER -->|Vectorized Append| DUCK_MEM[(DuckDB :memory:\nIn-Memory Table)]:::duck
        DUCK_MEM -->|Periodic COPY ... (ZSTD)| PARQUET[(Parquet Dataset\ndata/market_data/YYYY-MM-DD/)]:::store
        FLUSHER -->|Session Stop| META[session_metadata.json\nSHA256 + Audit Counts]:::store
    end
```

### 2.2 Discrete-Event Simulation & Depth-Aware Fill Pipeline (Phase 4)

```mermaid
flowchart TD
    classDef store fill:#1a2b1f,stroke:#4DB33D,stroke-width:2px,color:#fff;
    classDef engine fill:#1e2530,stroke:#3776ab,stroke-width:2px,color:#fff;
    classDef sim fill:#432900,stroke:#ffd000,stroke-width:2px,color:#fff;
    classDef client fill:#282c34,stroke:#61dafb,stroke-width:2px,color:#fff;

    PARQUET[(ZSTD Parquet Files\n2026-09-28 Dataset)]:::store --> REPLAY[DuckDBParquetReplaySource]:::engine
    
    subgraph EventClock [Layer 1: Unified Clock Abstraction]
        REPLAY -->|Tick Event recv_ts| CLOCK[SimulationClock.advance_to]:::engine
    end

    subgraph ReplayPipeline [Deterministic Replay Pipeline]
        REPLAY -->|Market Tick| TRADER[UserTrader Session]:::client
        TRADER -->|1-Min Candles| ANALYZER[TrendAnalyzer & Filters]:::client
        ANALYZER -->|Candidate Signal| RISK[RiskEngine: SL Cooldown & Drawdown]:::client
    end

    subgraph FillSimulator [Phase 4: OrderBookFillSimulator]
        REPLAY -->|Depth Quotes| BOOK[L5 Order Book State]:::sim
        RISK -->|Approved Order at T| LATENCY[In-Flight Queue: T + 100ms]:::sim
        LATENCY -->|Arrival at T+100ms| SWEEP[5-Level Depth Sweep VWAP]:::sim
        SWEEP -->|Market Impact Penalty| PENALTY{Depth Exhausted?}:::sim
        SWEEP -->|Itemized Costs| FEES[IndianDerivativesFeeEngine]:::sim
        FEES -->|Filled at T+100ms| TRADE_LOG[(Trade Execution History)]:::store
    end
```

---

## 3. Core Component Deep Dive

### 3.1 Phase 1: High-Fidelity Capture & Compaction (DONE)
- **Zero-Latency Ingestion Sidecar** ([`app/services/websocket_client.py`](app/services/websocket_client.py)): In `UpstoxWebSocket.on_message()`, incoming market feeds are enqueued via non-blocking `asyncio.Queue.put_nowait()`. (Sub-millisecond tap latency is benchmark-estimated).
- **DuckDB Parquet Recorder** ([`app/services/parquet_recorder.py`](app/services/parquet_recorder.py)): Buffers ticks in an in-memory DuckDB table (`:memory:`) and flushes atomic ZSTD-compressed Parquet chunks with SHA256 checksums and session metadata.
- **Redis Stream Sink Status:** Inactive by default in production (`RECORDER_SINK_REDIS_STREAM=False`). Production capture writes strictly to the DuckDB memory buffer and Parquet dataset; Redis Stream fanout remains an optional/inactive legacy sink.
- **Production Audit (2026-09-28 Session)**:
  - **Total Session Ticks:** 1,943,328 ticks (1,878,022 in trading window 09:15–15:30 IST).
  - **Dropped Frames:** 0 dropped frames (100% accounting parity between WebSocket receiver and Parquet writer).
  - **Sequencing Integrity:** 0 out-of-order `recv_ts`, 0 out-of-order `seq_id`, 0 duplicate sequence IDs.
  - **Depth Completeness:** 100.00% (50,000 / 50,000 sampled snapshots) confirmed with exact 5-level depth using normalized multi-schema key parsing (`bidP`/`bidQ` and `bp`/`bq`).
  - **Codebase Integrity:** The core recorder and writer files (`parquet_recorder.py`, `parquet_market_data_writer.py`) were never modified during this audit.

#### Known Data Issue: 31.5s Total Feed Silence Window
During the audited 2026-09-28 session, a **31.56-second total feed silence** occurred between **12:51:44 and 12:52:15 IST** (no ticks received across any subscribed index or option instrument).
- **Forensic Status:** Cause unconfirmed; treated as unexplained upstream silence from the broker/exchange data feed rather than an internal software fault.
- **Replay Invariant:** Replay and backtest engines must treat such periods as data gaps. The fill simulator specifically ensures that in-flight orders arriving during a gap are evaluated against the resting book as of $T + \text{latency}$ rather than suffering latency drift until the post-gap tick arrives (verified in `tests/test_fill_simulator.py::test_09_feed_silence_gap_fill_at_exact_t_plus_latency`).

---

### 3.2 Layer 1: Unified Clock Abstraction (DONE)
Located in [`app/utils/clock.py`](app/utils/clock.py), the clock abstraction unifies timekeeping across live execution and backtesting:

```
                  ┌────────────────────────┐
                  │      IClock (ABC)      │
                  │  .now() -> datetime    │
                  │  .time() -> float (s)  │
                  └───────────┬────────────┘
                              │
             ┌────────────────┴────────────────┐
             ▼                                 ▼
   ┌───────────────────┐             ┌───────────────────┐
   │    SystemClock    │             │  SimulationClock  │
   │ Returns live      │             │ Driven strictly   │
   │ datetime.now()    │             │ by tick recv_ts   │
   │ (Zero live drift) │             │ (No lookahead)    │
   └───────────────────┘             └───────────────────┘
```

- **`SystemClock`**: Directly calls naive local `datetime.now()` and `time.time()`. Preserves 100% exact live trading timing with zero performance overhead.
- **`SimulationClock`**: Advances strictly per tick from `recv_ts`. Converts UTC timestamps into naive Indian Standard Time (IST) datetimes, ensuring timezone-independent reproducibility across Linux/Windows/UTC runners.
- **Critical Bug Fixed (Wall-Clock SL Cooldown)**:
  Prior to the clock abstraction, `UserTrader` evaluated post-SL cooldown using wall-clock `datetime.now()`. During fast replay, an entire 6-hour trading session executed in ~200 seconds of real wall-clock time. Consequently, a 5-minute (300s) cooldown never expired before the next signal arrived in compressed time, causing signals to be silently dropped or masking the **Post-Drawdown High-Conviction Gate** from ever engaging. Substituting `self.clock.now()` resolved this live-trading-relevant timing leakage.

---

### 3.3 Phase 4: L2/L5 Depth-Aware Fill Simulator (DONE)
Located in [`app/services/fill_simulator.py`](app/services/fill_simulator.py), `OrderBookFillSimulator` is a high-fidelity drop-in replacement for `OrderExecutionService`:

1. **5-Level Depth Sweep & VWAP Fill Pricing:**
   Market and aggressive orders sequentially consume liquidity across the 5 best bids/asks. Fill price is computed as the Quantity-Weighted Average Price (VWAP):
   $$\text{Fill VWAP} = \frac{\sum_{i=1}^{k} P_i \times Q_i}{\sum_{i=1}^{k} Q_i}$$
2. **Market Impact Penalty on Depth Exhaustion:**
   If requested quantity exceeds total 5-level available depth ($Q_{\text{req}} > \sum Q_i$), an impact penalty is applied to the unfilled remainder:
   $$P_{\text{penalty}} = P_{\text{last}} \times \left(1 \pm \text{impact\_pct} \times \frac{Q_{\text{unfilled}}}{Q_{\text{depth}}}\right) \quad (\text{default impact\_pct} = 0.50\%)$$
3. **Passive Limit Order Queue Position Tracking:**
   Passive limit orders track resting depth ahead ($Q_{\text{ahead}}$) upon order arrival. Orders fill when queue depth ahead is exhausted or when the market trades through the limit price ($P_{\text{market}} \le P_{\text{limit}}$ for buys).
4. **Discrete-Event Latency Scheduling (100ms):**
   Orders placed at event time $T$ are queued for arrival at $T + 100\text{ms}$. In replay, when event time advances past $T + 100\text{ms}$, the order is evaluated against the **resting order book as of $T + 100\text{ms}$** before subsequent tick quotes are applied. In live trading, an asynchronous `asyncio.sleep(0.100)` timer triggers execution independently of incoming ticks.
5. **Itemized Indian Derivatives Fee Engine (`IndianDerivativesFeeEngine`):**
   Exact statutory costs computed per fill slice:
   - **Brokerage:** Flat ₹20.00 per executed order
   - **STT (Securities Transaction Tax):** 0.10% on option SELL premium turnover (0% on BUY)
   - **Exchange Transaction Charges (NSE):** 0.050% on turnover
   - **SEBI Turnover Fee:** ₹10 per crore (0.0001% of turnover)
   - **Stamp Duty:** 0.003% (₹300 per crore) on BUY turnover only (0% on SELL)
   - **GST:** 18% on (Brokerage + Exchange Charges + SEBI Fee)

#### Validation Status (Real vs. Synthetic)
> [!IMPORTANT]
> **Validation Boundary:** `OrderBookFillSimulator` has been validated against **2 real trades (4 fills)** on the 2026-09-28 dataset. Both trades executed at Top-of-Book (Level 1) because available Level 1 quantity (60–90 qty) exceeded the order size (30 qty).
> 
> The **multi-level depth sweep**, **market-impact exhaustion penalty**, and **passive queue decrementing** logic are verified via rigorous mathematical unit tests in [`tests/test_fill_simulator.py`](tests/test_fill_simulator.py), but have not yet been observed on real multi-level order executions. Validating against real market sessions producing multi-level fills remains the primary next verification target once such recordings become available.

---

### 3.4 Unimplemented Components (NOT STARTED)

#### Phase 2: Option Chain Snapshot Persistence & Dynamic Strike Selection
- **Status:** **NOT STARTED**
- **Objective:** Periodically persist full option chain Greeks (Delta, IV, PCR, OI) into Parquet/DuckDB sidecars to allow historical delta-based strike selection (`select_strike(delta=0.65)`) during replay, replacing static strike map mocks.

#### Phase 5: Multi-Day Batch Backtesting CLI & Analytics
- **Status:** **NOT STARTED**
- **Objective:** Extend `scripts/manage_market_data.py` to support multi-day date range backtests (`--from-date`, `--to-date`), portfolio-level drawdown reporting, Sharpe/Sortino ratios, and automated tear-sheet generation.

---

## 4. Columnar Parquet Schema Specification

The recorder stores all ticks in strongly-typed PyArrow / DuckDB columnar tables:

| Column Name | SQL Type | PyArrow Type | Description |
| :--- | :--- | :--- | :--- |
| `seq_id` | `BIGINT` | `pa.int64()` | Monotonically increasing sequence ID |
| `recv_ts` | `BIGINT` | `pa.int64()` | System reception timestamp in UTC nanoseconds |
| `recv_iso` | `VARCHAR` | `pa.string()` | Reception timestamp formatted as IST ISO string |
| `session_date` | `VARCHAR` | `pa.string()` | Partition date key (`YYYY-MM-DD`) |
| `instrument_key` | `VARCHAR` | `pa.string()` | Normalized key (e.g. `NSE_INDEX\|Nifty Bank`) |
| `symbol` | `VARCHAR` | `pa.string()` | Symbol identifier (e.g. `Nifty Bank`, `59095`) |
| `segment` | `VARCHAR` | `pa.string()` | Exchange segment (`NSE_INDEX`, `NSE_FO`, `NSE_EQ`) |
| `ltp` | `DOUBLE` | `pa.float64()` | Last Traded Price |
| `ltt` | `BIGINT` | `pa.int64()` | Exchange Trade Timestamp in epoch milliseconds |
| `ltq` | `BIGINT` | `pa.int64()` | Last Traded Quantity |
| `volume` | `BIGINT` | `pa.int64()` | Cumulative Day Volume |
| `oi` | `BIGINT` | `pa.int64()` | Open Interest (for Derivatives) |
| `close` | `DOUBLE` | `pa.float64()` | Previous Session Close Price |
| `open` | `DOUBLE` | `pa.float64()` | Day Open Price |
| `high` | `DOUBLE` | `pa.float64()` | Day High Price |
| `low` | `DOUBLE` | `pa.float64()` | Day Low Price |
| `best_bid_price` | `DOUBLE` | `pa.float64()` | Best Bid Price (Level 1) |
| `best_bid_qty` | `BIGINT` | `pa.int64()` | Best Bid Quantity |
| `best_ask_price` | `DOUBLE` | `pa.float64()` | Best Ask Price (Level 1) |
| `best_ask_qty` | `BIGINT` | `pa.int64()` | Best Ask Quantity |
| `total_buy_qty` | `BIGINT` | `pa.int64()` | Cumulative Depth Total Buy Quantity |
| `total_sell_qty` | `BIGINT` | `pa.int64()` | Cumulative Depth Total Sell Quantity |
| `depth_json` | `VARCHAR` | `pa.string()` | Full 5-Level Bid/Ask Depth JSON snapshot (`bidP`/`bidQ`/`askP`/`askQ`) |
| `raw_payload_json`| `VARCHAR` | `pa.string()` | 100% Lossless Raw Payload snapshot for parity replay |

---

## 5. Verification Test Suite

The automated test suite validates the recorder, clock abstraction, and fill simulator:

```bash
pytest tests/test_fill_simulator.py tests/test_layer1_clock_parity.py tests/test_duckdb_parquet_recorder.py -v
```

```
============================= test session starts =============================
collected 23 items

tests/test_fill_simulator.py::test_01_thin_vs_thick_book_hand_computed_vwap PASSED
tests/test_fill_simulator.py::test_02_depth_exhaustion_market_impact_penalty PASSED
tests/test_fill_simulator.py::test_03_latency_injection_adverse_selection PASSED
tests/test_fill_simulator.py::test_04_itemized_statutory_and_brokerage_fees PASSED
tests/test_fill_simulator.py::test_05_limit_order_queue_position_and_cross_through PASSED
tests/test_fill_simulator.py::test_06_crossed_book_edge_case PASSED
tests/test_fill_simulator.py::test_07_live_timer_latency_execution_without_ticks PASSED
tests/test_fill_simulator.py::test_08_advance_time_evaluates_fill_without_new_ticks PASSED
tests/test_fill_simulator.py::test_09_feed_silence_gap_fill_at_exact_t_plus_latency PASSED
tests/test_layer1_clock_parity.py::test_01_system_clock_exact_parity_with_datetime_now PASSED
tests/test_layer1_clock_parity.py::test_02_simulation_clock_advances_per_tick_recv_ts PASSED
tests/test_layer1_clock_parity.py::test_03_simulation_clock_timezone_independence PASSED
tests/test_layer1_clock_parity.py::test_04_user_trader_defaults_to_system_clock PASSED
tests/test_layer1_clock_parity.py::test_05_user_trader_event_time_sl_cooldown PASSED
tests/test_layer1_clock_parity.py::test_06_warmup_historical_date_initialization PASSED
tests/test_layer1_clock_parity.py::test_07_trader_clock_advances_on_ticks_and_fails_if_not_advancing PASSED
tests/test_layer1_clock_parity.py::test_08_option_strike_last_update_time_tracks_clock PASSED
tests/test_layer1_clock_parity.py::test_09_clock_initialized_before_trader_and_risk_engine PASSED
tests/test_layer1_clock_parity.py::test_10_incomplete_option_metadata_handled_defensively PASSED
tests/test_duckdb_parquet_recorder.py::test_duckdb_parquet_recorder_isolation_and_persistence PASSED
tests/test_duckdb_parquet_recorder.py::test_duckdb_parquet_datasource_ultra_fast_replay PASSED
tests/test_duckdb_parquet_recorder.py::test_duckdb_dynamic_candle_resampling PASSED
tests/test_duckdb_parquet_recorder.py::test_live_replay_pipeline_parity PASSED

======================= 23 passed in 12.45s =======================
```

---

## 6. File Structure Map

```
algo-execution-service/
├── app/
│   ├── analyzer/
│   │   ├── config.py                     # Configuration flags (USE_DUCKDB_PARQUET_RECORDER)
│   │   └── filters.py                    # Multi-schema pre-trade liquidity gates
│   ├── services/
│   │   ├── duckdb_market_data_service.py # Vectorized SQL Analytics & Resampling Engine
│   │   ├── fast_replay_engine.py         # High-Parity Replay Engine (~10k real / >35k synthetic ticks/sec)
│   │   ├── fill_simulator.py             # Phase 4: L2/L5 Depth Fill Sim & Fee Engine
│   │   ├── market_data_recorder.py       # Unified Multi-Sink Market Data Recorder
│   │   ├── market_data_sources.py        # IMarketDataSource & Replay Source Factory
│   │   ├── parquet_market_data_writer.py # Columnar PyArrow Writer & Normalized Schema
│   │   ├── parquet_recorder.py           # In-Memory DuckDB Buffer & Parquet Data Source
│   │   ├── redis_stream_manager.py       # Redis Stream Manager (optional/inactive sink)
│   │   └── trading_manager.py            # UserTrader integrating live & clock abstractions
│   └── utils/
│       └── clock.py                      # Layer 1: IClock, SystemClock, SimulationClock
├── data/
│   └── market_data/
│       ├── compacted/                    # Compacted ZSTD Parquet session datasets
│       └── parquet/                      # Partitioned live recordings
├── scripts/
│   ├── audit_and_compact_session.py      # Session Data Quality & Forensic Audit Utility
│   └── manage_market_data.py             # CLI Management Tool (list, candles, replay, vwap)
└── tests/
    ├── test_duckdb_parquet_recorder.py   # Parquet recorder & DuckDB verification
    ├── test_fill_simulator.py            # Phase 4 Fill Simulator & fee engine unit tests
    └── test_layer1_clock_parity.py       # Layer 1 Clock Abstraction parity suite
```
