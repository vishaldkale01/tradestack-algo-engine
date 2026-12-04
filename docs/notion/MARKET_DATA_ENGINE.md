# ⚡ DuckDB & Parquet Market Data Recorder & Replay Engine

> **Service**: `tradestack-algo-engine`  
> **Status**: Research / Paper Mode (replay fidelity validation ongoing)  
> **Topic**: Zero-Latency Ingestion, Redis Streaming, DuckDB SIMD In-Memory Buffering, Parquet Storage & >35k Ticks/Sec Replay Engine

---

## 🧭 Overview

High-frequency algorithmic trading requires absolute **data fidelity** and **execution parity**. The Market Data Engine provides:
1. **Zero-Latency Ingestion**: A decoupled sidecar memory tap on Upstox WebSocket feeds (<1 microsecond latency impact).
2. **Dual-Sink Streaming & Storage**: Real-time broadcast to Redis Streams (`stream:market_data:YYYY-MM-DD`) and vectorized in-memory DuckDB SIMD buffering.
3. **ZSTD-Compressed Parquet Datasets**: Periodic atomic flushes to columnar Parquet files (`session_data.parquet`), achieving a 60% compression ratio over JSONL.
4. **Deterministic Replay Engine**: Accelerated event-time replay using shared `IClock` and recorded WebSocket payloads (benchmark throughput depends on hardware and session density).
5. **Vectorized Dynamic Resampling**: On-the-fly OHLCV candle generation (`1s` to `1d`) and VWAP computation directly in DuckDB SQL in microseconds.

---

## 🔄 Ingestion & Replay Data Flow

```mermaid
flowchart LR
    subgraph Live Ingestion
        WS[Upstox WebSocket] --> TAP[Non-Blocking Tap]
        TAP --> LIVE[UserTrader Live Engine]
        TAP -.-> Q[Async Queue]
        Q --> FLUSH[DuckDB Recorder]
        FLUSH --> REDIS[(Redis Stream)]
        FLUSH --> PARQUET[(ZSTD Parquet)]
    end

    subgraph Fast Replay
        PARQUET --> DUCK_REPLAY[DuckDBParquetDataSource]
        DUCK_REPLAY --> REPLAY_FEED[UserTrader.on_market_data]
    end
```

---

## 🛠️ Key Components & File Map

| Component | File Path | Description |
| :--- | :--- | :--- |
| **Parquet Recorder** | [`app/services/parquet_recorder.py`](app/services/parquet_recorder.py) | In-memory DuckDB table buffering, atomic ZSTD Parquet flushes, and SHA256 metadata generation. |
| **Parquet Data Source** | [`app/services/parquet_recorder.py`](app/services/parquet_recorder.py) | `DuckDBParquetDataSource` for >35,000 ticks/sec unthrottled or paced backtesting. |
| **Redis Stream Manager** | [`app/services/redis_stream_manager.py`](app/services/redis_stream_manager.py) | Pipelined `XADD` publishing, approximate `MAXLEN` trimming, and consumer group reading. |
| **DuckDB Analytics Service** | [`app/services/duckdb_market_data_service.py`](app/services/duckdb_market_data_service.py) | Sub-millisecond SQL queries, dynamic candle resampling, VWAP, and migration tools. |
| **Parquet Columnar Writer** | [`app/services/parquet_market_data_writer.py`](app/services/parquet_market_data_writer.py) | PyArrow columnar table generator with normalized tick extraction. |
| **CLI Management Utility** | [`scripts/manage_market_data.py`](scripts/manage_market_data.py) | Command line tools for listing sessions, converting JSONL, querying candles, and running replays. |

---

## 📊 Parquet Table Schema

Each tick record is stored with normalized fields and full raw payload backup:

```sql
CREATE TABLE ticks (
    seq_id           BIGINT,   -- Monotonic Sequence ID
    recv_ts          BIGINT,   -- UTC Nanoseconds Timestamp
    recv_iso         VARCHAR,  -- IST ISO String
    session_date     VARCHAR,  -- Partition Date (YYYY-MM-DD)
    instrument_key   VARCHAR,  -- e.g. NSE_INDEX|Nifty Bank, NSE_FO|59095
    symbol           VARCHAR,  -- Symbol Name
    segment          VARCHAR,  -- Segment (NSE_INDEX, NSE_FO, etc.)
    ltp              DOUBLE,   -- Last Traded Price
    ltt              BIGINT,   -- Exchange Timestamp (epoch ms)
    ltq              BIGINT,   -- Last Traded Quantity
    volume           BIGINT,   -- Day Volume
    oi               BIGINT,   -- Open Interest
    close            DOUBLE,   -- Previous Close
    open             DOUBLE,   -- Day Open
    high             DOUBLE,   -- Day High
    low              DOUBLE,   -- Day Low
    best_bid_price   DOUBLE,   -- Level 1 Best Bid
    best_bid_qty     BIGINT,   -- Level 1 Best Bid Qty
    best_ask_price   DOUBLE,   -- Level 1 Best Ask
    best_ask_qty     BIGINT,   -- Level 1 Best Ask Qty
    total_buy_qty    BIGINT,   -- Depth Total Buy Qty
    total_sell_qty   BIGINT,   -- Depth Total Sell Qty
    depth_json       VARCHAR,  -- Full 5-Level Depth Quotes
    raw_payload_json VARCHAR   -- 100% Lossless Raw Payload for Parity Replay
);
```

---

## ⚡ CLI Cheatsheet

```bash
# 1. List recorded sessions
python scripts/manage_market_data.py list

# 2. Get session summary
python scripts/manage_market_data.py summary --date 2026-08-18

# 3. Dynamic 1-minute candle resampling directly from 1.1M ticks
python scripts/manage_market_data.py candles --date 2026-08-18 --symbol "NSE_INDEX|Nifty Bank" --interval 1m

# 4. Ultra-Fast Replay (unthrottled >35k ticks/sec)
python scripts/manage_market_data.py replay --date 2026-08-18 --speed 0.0

# 5. Real-time simulation (1.0x) broadcasting to Redis Stream
python scripts/manage_market_data.py replay --date 2026-08-18 --speed 1.0 --publish-redis
```

---

## 🧪 Verification & Parity

Run the comprehensive test suite:
```bash
python tests/test_duckdb_parquet_recorder.py
```
- **Test 1:** Zero Data Loss Persistence Check
- **Test 2:** >35,000+ Ticks/Sec Sub-Second Replay Throughput
- **Test 3:** Dynamic DuckDB OHLCV Candle Aggregation
- **Test 4:** Deterministic Live vs. Replay Strategy Indicator Parity
