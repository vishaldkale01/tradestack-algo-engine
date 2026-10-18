# DuckDB + Parquet Market Data Architecture & High-Parity Replay Engine

> **Document Version:** 4.0 (updated 2026-10-03)<br>
> **Status:** Development / paper mode; session replay and diagnostic capture implemented in the working tree, awaiting complete-session fidelity validation<br>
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
| **Phase 2: Session Manifest** | Effective config, timestamped chain snapshots, decision context and raw feed diagnostics. | **IMPLEMENTED; session validation pending** | Replay consumes dated chain/config snapshots; raw diagnostics preserve provider values without unit inference. |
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
   Configured simulator costs computed per fill slice (verify date-specific rates):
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

### 3.4 Session manifest and raw diagnostics

`app/services/session_manifest.py` writes an append-only
`session_manifest_<user>_<session-id>.jsonl` alongside the dated recording.
It captures session start/stop, effective configuration snapshots, chain refresh
attempts/failures, successful chain snapshots and decision context. Replay applies
config and chain snapshots as of event time. Refresh timestamps preserve stale
PCR/OI context; replay must not substitute a newer snapshot for an earlier decision.

The `market_data_diagnostic` records added on 2026-10-03 retain raw Greeks, IV,
market depth, cumulative volume (`vtt`), OI, candles and LTPC where supplied.
Each record carries observation time and the raw provider `currentTs` timestamp.
Missing values remain missing. Observation time does not establish when each
Greek or depth field was refreshed. Units are marked `PROVIDER_RAW_UNVERIFIED`;
normalization and per-field freshness validation still require recorded evidence.
The payload is copied before queueing to prevent subsequent mutation.

Capture uses the manifest's existing background writer thread. No database or
network await was added to the market-data callback. These records are separate
from Mongo trade/signal documents and do not change strategy decisions or risk
limits. The manifest queue is currently unbounded; sustained writer throughput,
disk usage and capture overhead still need measurement during a paper session.
Raw diagnostics are audit evidence, not a new strategy or a normalized feature engine.

### Warmup charge validation and local paper accounting (2026-10-03)

After the initial option-chain load and before WebSocket startup, the trader sends
one BUY and one SELL charge-estimate request to Upstox for a valid recorded option
and one lot. The startup validation has a seven-second overall timeout and compares
broker totals with the local dated schedule (ten-paise tolerance). This validates
only the sampled order totals; it does not infer new rates from rounded amounts or
prove every possible order has identical charges. When both responses explicitly
return the same finite nonnegative brokerage amount, warmup may adopt that amount
only if the complete BUY and SELL estimates then match within the tolerance. The
manifest records the original estimate, adjusted estimate and broker adjustment.
October 5 broker samples returned Rs.30 per order, rather than the Rs.20 local
default; the adjustment belongs to that account/session, not all historical dates.

Session status is `VALIDATED_ESTIMATE`, `LOCAL_ESTIMATE_BROKER_MISMATCH`, or
`LOCAL_ESTIMATE_UNVALIDATED`. A missing contract or failed request retains nonzero
local estimates. The manifest records a `fee_schedule_snapshot`, including rates,
reference inputs, broker responses and validation status. Per-paper-execution
`fee_estimate` records retain the itemized local breakdown and trade linkage.
These are estimates, not actual broker charges; no historical Mongo records are
rewritten. No charge endpoint is called during tick handling or order execution.

Normal paper entries accumulate estimated BUY costs in the existing
`pnl.brokerage_est` field. Partial exits accumulate gross booked P&L and SELL costs;
final exits include that booked P&L and calculate `pnl.net_pnl = absolute -
brokerage_est`. Despite its legacy name, `brokerage_est` holds all estimated charges,
not brokerage alone. Unpriced exits keep unknown P&L and the existing risk block;
missing prices never become zero-cost break-even exits. Core risk thresholds and
existing paper gross-P&L risk accounting are unchanged. Real broker charge
reconciliation is not implemented by this change.

Replay applies captured fee schedules as of their timestamps before processing
fills. Older manifests without fee snapshots use the existing dated local model,
labelled unvalidated in the report. Replay makes no charge API requests. Brokerage
is currently modeled per simulated fill slice; multi-fill orders still require
order-level charge reconciliation to prevent duplicate flat brokerage.

### 3.5 Running a session backtest

Use the shared `UserTrader` decision logic through its public market-data callback.
Replay supplies recorded inputs, a simulation clock and simulated execution services.

```powershell
python scripts/run_session_backtest.py --help
python scripts/run_session_backtest.py --list-dates
python scripts/run_session_backtest.py --interactive
python scripts/run_session_backtest.py --date 2026-10-05 --start-time 09:30:00 --end-time 09:40:00 --speed 0 --lots 1
```

The date above is an example, not an assertion that a recording exists. A bare
`python scripts/run_session_backtest.py` also enters interactive selection.
`--speed 0` requests fastest processing; it does not guarantee a particular runtime.
Progress output distinguishes preparation from event replay and shows counts,
elapsed time, throughput and replay ETA where calculable.

For dates with restarts, select a service run explicitly:

```powershell
python scripts/run_session_backtest.py --date 2026-10-05 --list-sessions
python scripts/run_session_backtest.py --date 2026-10-05 --session-id RUN_ID --speed 0 --lots 1
```

Replace `RUN_ID` with the exact ID shown by the list command. Each run uses its own
manifest and Parquet file. Pairing requires a unique recording start within five
seconds of manifest startup, an explicit safe recording filename, matching row
counts, and all recorded event timestamps inside the closed run interval.
Ambiguous associations, mixed identities, overlaps, missing stop markers and
windows crossing run boundaries are rejected as INCOMPLETE. Config, option-chain
and fee snapshots come only from the selected manifest. Reports include run scope,
run ID and the date’s manifest inventory; output filenames include the selected ID.
Inventory reports elapsed gaps/overlaps between known stop/start boundaries;
missing boundary markers keep the gap UNKNOWN rather than filling it in.
Full-day continuous replay across restarts is not implemented: resetting/recovering
strategy, risk and position state needs separate recorded evidence. A selected run
report is not a faithful full-day comparison.

October 5 restart audit: the first recording was preserved (1,115 rows / 1,058
source events / zero reported drops), and the restarted run uses a new Parquet
segment. The first manifest lacks a session_stop marker; it remains INCOMPLETE.
The active run cannot pass completion preflight while it is still recording.

Preflight requires a valid completed recording, a completed manifest with effective
config and successful contract snapshots, and required contract coverage. Merely
listing a Parquet date does not establish replay readiness. Missing or invalid
inputs stop replay rather than silently substituting hard-coded mappings.
Validate a short known-good window before running a full day.

The report reads signals/trades from the isolated database used by the replay
trader. It writes JSON under `scratch/backtest_reports/`, including signal outcomes
and rejection reasons, contract coverage, dropped events, fill assumptions,
trade linkage and gross/fees/net P&L. Simulated trade records carry structural
`fill_source: "SIMULATED"`; these are not broker-confirmed fills.

### 3.6 Fidelity boundaries and remaining work

- Old Parquet files cannot reconstruct missing effective config or dated chain
  history. October 1 lacks the required manifest and remains INCOMPLETE for a
  faithful live comparison; no successful faithful replay is claimed for it.
- Shared strategy code alone does not establish identical outcomes. Warmup,
  configuration restoration, clock ordering and input freshness need parity checks.
- Replay currently uses market entries while live may submit buffered limit orders.
  This execution difference must be resolved or explicitly reported in comparisons.
- Displayed depth cannot prove actual passive queue position. Depth-exhaustion
  extrapolation is a model assumption, not recorded liquidity or a guaranteed fill.
- Fee settings are simulator assumptions; validate rates for the replay date.
  The fee examples below describe implementation values, not current legal rates.
- Monday, 2026-10-05: capture a complete paper session, inspect field coverage,
  timestamps/units and writer health, then validate a short known-good replay.
- Multi-day batch analytics and new microstructure/Greek strategy features remain
  future work. Existing strategy thresholds, risk limits and Mongo schemas remain
  unchanged by diagnostic capture.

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

Latest service-run replay check on 2026-10-05: **135 passed, 1 failed, 8 warnings**
(136 collected) with `python -m pytest tests/ -v --import-mode=importlib --tb=short`.
All five restart-selection tests passed: selected recording/context isolation,
one-event synthetic replay, measured restart gap, overlap rejection, missing stop,
row-count mismatch and mixed-identity rejection (four parametrized rejection cases).
The focused replay/CLI run passed 14 tests. All seven charge tests passed, including explicit Rs.30
brokerage adoption, rejection of inconsistent BUY/SELL brokerage, and paper exit persistence with earlier
partial profit, frozen schedule replay, warmup request count and broker failures.
The failure is `test_05_sustained_ticks_during_outage_latency_profiling` in
`tests/test_resilience_session.py`. This latency-threshold test has failed in a
previous full run and passed in isolation; its cause remains unresolved. The
full suite is not currently green. The isolated rerun after this change passed
(1 test in 10.96 seconds); that does not erase the full-suite failure. The preceding implementation run collected
123 tests and passed; the payload-copy test was subsequently run separately. The newly added
manifest payload-copy/raw-value test was also verified in a focused run:
**2 manifest tests passed**. These tests do not establish complete-session fidelity.
The 23-test output below is historical component evidence, not the current total.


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

### Opening-entry verification and warmup history
Live warmup now records an indicator_warmup manifest event containing the actual historical candles loaded. Replay restores that snapshot at its recorded event time before evaluating later callbacks. Older sessions without this event report MISSING_LIVE_HISTORY_REPLAY_INCOMPLETE; an opening replay cannot establish live indicator parity for those sessions. The opening module uses five distinct completed same-date minutes, records a diagnostic reason, and reserves one opening entry per running trader session. Fractional order sizing rounds down to legal lots and rejects requests below one lot.
