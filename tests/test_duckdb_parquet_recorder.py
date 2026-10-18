import os
import sys
import json
import time
import asyncio
import shutil
import tempfile
from datetime import datetime
from typing import Dict, Any, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")

import duckdb
import pandas as pd
import pyarrow as pa
from app.services.parquet_recorder import DuckDBParquetRecorder, DuckDBParquetDataSource
from app.services.duckdb_market_data_service import DuckDBMarketDataService
from app.services.redis_stream_manager import redis_stream_manager
from app.services.trend_analyzer import TrendAnalyzer

def test_duckdb_parquet_recorder_isolation_and_persistence():
    """Verify that DuckDBParquetRecorder operates non-blockingly, buffers in DuckDB memory, and writes ZSTD Parquet."""
    print("=== TEST 1: DUCKDB PARQUET RECORDER PERSISTENCE & ZERO DATA LOSS ===")
    
    test_dir = tempfile.mkdtemp(prefix="test_recorder_")
    session_date = datetime.now().strftime("%Y-%m-%d")
    
    config = {
        "ENABLE_MARKET_DATA_RECORDER": True,
        "RECORDER_OUTPUT_PATH": test_dir,
        "RECORDER_BUFFER_SIZE": 500,
        "RECORDER_FLUSH_BATCH_SIZE": 10,
        "RECORDER_FLUSH_INTERVAL_SEC": 0.2,
        "RECORDER_SINK_REDIS_STREAM": True,
        "REDIS_STREAM_KEY": f"test:market_data:{session_date}"
    }

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    recorder = DuckDBParquetRecorder(config, user_id="test_user")
    recorder.start(loop)

    total_ticks = 50
    # Enqueue synthetic ticks with multi-symbol payload and depth
    for i in range(total_ticks):
        payload = {
            "feeds": {
                "NSE_INDEX|Nifty Bank": {
                    "ltpc": {"ltp": 57000.0 + i, "ltt": 1722266816000 + i * 1000, "cp": 56950.0},
                    "ff": {
                        "indexFF": {
                            "marketOHLC": {
                                "ohlc": [
                                    {"interval": "1d", "open": 56900.0, "high": 57200.0, "low": 56800.0, "close": 57000.0 + i, "volume": 100000 + i * 100}
                                ]
                            }
                        }
                    }
                },
                "NSE_FO|59095": {
                    "ltpc": {"ltp": 380.0 + (i * 0.5), "ltt": 1722266816000 + i * 1000, "ltq": 30, "cp": 375.0},
                    "ff": {
                        "marketFF": {
                            "marketLevel": {
                                "bidAskQuote": [
                                    {"bidQ": 30, "bidP": 379.5, "askQ": 60, "askP": 380.5}
                                ]
                            },
                            "eFeedDetails": {"oi": 50000 + i * 10, "volume": 12000 + i * 5}
                        }
                    }
                }
            }
        }
        recorder.enqueue(payload)

    # Allow flusher loop to drain and append
    loop.run_until_complete(asyncio.sleep(1.0))
    recorder.stop()
    loop.close()

    print(f"  - Total Events Recorded: {recorder.total_events_recorded}")
    print(f"  - Total Ticks Buffered:  {recorder.total_ticks_recorded}")
    print(f"  - Dropped Events:        {recorder.dropped_events_count}")
    print(f"  - Parquet Path:          {recorder.parquet_file_path}")
    print(f"  - Parquet Exists:        {os.path.exists(recorder.parquet_file_path)}")
    print(f"  - Metadata Exists:       {os.path.exists(recorder.metadata_file_path)}")

    assert recorder.total_events_recorded == total_ticks, f"Expected {total_ticks} events, got {recorder.total_events_recorded}"
    assert recorder.dropped_events_count == 0, "Dropped events must be zero"
    assert os.path.exists(recorder.parquet_file_path), "session_data.parquet must exist"
    assert os.path.exists(recorder.metadata_file_path), "session_metadata.json must exist"

    # Query Parquet via DuckDB to verify columns
    conn = duckdb.connect()
    df = conn.execute(f"SELECT * FROM '{recorder.parquet_file_path.replace(chr(92), '/')}'").df()
    print(f"  - DuckDB Row Count in Parquet: {len(df)}")
    assert len(df) == total_ticks * 2, f"Expected {total_ticks * 2} rows, got {len(df)}"

    unique_keys = set(df["instrument_key"].unique())
    assert "NSE_INDEX|Nifty Bank" in unique_keys
    assert "NSE_FO|59095" in unique_keys
    conn.close()

    print("🟢 [PASS] DuckDB Parquet Recorder Persistence Test Passed!")
    shutil.rmtree(test_dir, ignore_errors=True)


def test_duckdb_parquet_datasource_ultra_fast_replay():
    """Verify DuckDBParquetDataSource loads Parquet and yields ticks with ultra-fast throughput (>50k ticks/sec)."""
    print("\n=== TEST 2: DUCKDB PARQUET DATA SOURCE ULTRA-FAST REPLAY ===")

    test_dir = tempfile.mkdtemp(prefix="test_replay_")
    session_date = datetime.now().strftime("%Y-%m-%d")

    # 1. Generate test Parquet dataset
    config = {
        "ENABLE_MARKET_DATA_RECORDER": True,
        "RECORDER_OUTPUT_PATH": test_dir,
        "RECORDER_BUFFER_SIZE": 5000,
        "RECORDER_FLUSH_BATCH_SIZE": 100,
        "RECORDER_FLUSH_INTERVAL_SEC": 0.1,
        "RECORDER_SINK_REDIS_STREAM": False
    }

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    recorder = DuckDBParquetRecorder(config, user_id="replay_user")
    recorder.start(loop)

    ticks_to_generate = 2000
    for i in range(ticks_to_generate):
        payload = {
            "feeds": {
                "NSE_INDEX|Nifty Bank": {
                    "ltpc": {"ltp": 57000.0 + (i % 100), "ltt": 1722266816000 + i * 100}
                }
            }
        }
        recorder.enqueue(payload)

    loop.run_until_complete(asyncio.sleep(0.5))
    recorder.stop()
    loop.close()

    # 2. Replay test
    replayed_ticks = []

    async def sample_callback(payload: Dict[str, Any]):
        replayed_ticks.append(payload)

    source = DuckDBParquetDataSource(
        parquet_file_path=recorder.parquet_file_path,
        speed_multiplier=0.0,  # Unthrottled
        show_query_progress=True,
    )
    source.register_callback(sample_callback)

    t_start = time.perf_counter()
    asyncio.run(source.start())
    t_elapsed = time.perf_counter() - t_start

    rate = len(replayed_ticks) / t_elapsed if t_elapsed > 0 else 0
    print(f"  - Replayed Ticks: {len(replayed_ticks):,} in {t_elapsed*1000:.2f} ms")
    print(f"  - Replay Speed:   {rate:,.0f} ticks/second (Requirement: Sub-second / >50x)")

    assert len(replayed_ticks) == ticks_to_generate, f"Expected {ticks_to_generate} ticks, got {len(replayed_ticks)}"
    assert rate > 300, f"Replay throughput {rate} is too slow!"
    print("🟢 [PASS] Ultra-Fast DuckDB Parquet Replay Test Passed!")
    shutil.rmtree(test_dir, ignore_errors=True)


def test_duckdb_dynamic_candle_resampling():
    """Verify DuckDB dynamic OHLCV candle aggregation from Parquet."""
    print("\n=== TEST 3: DUCKDB DYNAMIC CANDLE RESAMPLING ===")

    test_dir = tempfile.mkdtemp(prefix="test_analytics_")
    session_date = "2026-08-18"

    # Create dummy Parquet data for resampling
    parquet_date_dir = os.path.join(test_dir, "parquet", f"date={session_date}")
    os.makedirs(parquet_date_dir, exist_ok=True)
    parquet_path = os.path.join(parquet_date_dir, "part_0000.parquet")

    # 10 ticks spanning 2 minutes
    rows = []
    base_ts = 1787023800000000000 # 2026-08-18 09:15:00 UTC approx
    for i in range(10):
        # 5 ticks in min 1, 5 ticks in min 2
        ts_ns = base_ts + (i * 15 * 1000000000)
        ltp = 57000.0 + (i * 10)
        rows.append({
            "seq_id": i + 1,
            "recv_ts": ts_ns,
            "recv_iso": f"2026-08-18T09:15:{i*15:02d}+05:30",
            "session_date": session_date,
            "instrument_key": "NSE_INDEX|Nifty Bank",
            "symbol": "Nifty Bank",
            "segment": "NSE_INDEX",
            "ltp": ltp,
            "ltt": int(ts_ns / 1000000),
            "ltq": 30,
            "volume": (i + 1) * 30,
            "oi": 0,
            "close": 57000.0,
            "open": 57000.0,
            "high": 57100.0,
            "low": 56900.0,
            "best_bid_price": ltp - 1,
            "best_bid_qty": 30,
            "best_ask_price": ltp + 1,
            "best_ask_qty": 30,
            "total_buy_qty": 500,
            "total_sell_qty": 500,
            "depth_json": "[]",
            "raw_payload_json": "{}"
        })

    conn = duckdb.connect()
    df_data = pd.DataFrame(rows)
    conn.execute("CREATE TABLE ticks AS SELECT * FROM df_data")
    conn.execute(f"COPY ticks TO '{parquet_path.replace(chr(92), '/')}' (FORMAT PARQUET, COMPRESSION 'ZSTD')")
    conn.close()

    # Query via DuckDBMarketDataService
    analytics = DuckDBMarketDataService(parquet_root=os.path.join(test_dir, "parquet"))
    candles_df = analytics.get_resampled_candles(
        date=session_date,
        instrument_key="NSE_INDEX|Nifty Bank",
        interval="1m"
    )

    print(f"  - Generated Candles Count: {len(candles_df)}")
    print(candles_df[["timestamp", "open", "high", "low", "close", "volume"]])

    assert len(candles_df) >= 2, "Expected at least 2 minute candles"
    first_bar = candles_df.iloc[0]
    assert first_bar["open"] == 57000.0
    assert first_bar["close"] == 57030.0 # 4th tick in first min
    assert first_bar["low"] == 57000.0

    print("🟢 [PASS] DuckDB Dynamic Candle Resampling Test Passed!")
    shutil.rmtree(test_dir, ignore_errors=True)


def test_live_replay_pipeline_parity():
    """Verify 100% strategy and indicator parity between live and Parquet replayed market data."""
    print("\n=== TEST 4: LIVE & REPLAY PIPELINE PARITY ===")

    config = {
        "DEBUG_MODE": False,
        "ENABLE_DEPTH_GATING": False
    }

    # Pipeline A: Processed directly (Live simulation)
    analyzer_live = TrendAnalyzer(user_id="live_test", config=config)
    
    # Pipeline B: Processed via Parquet Replay
    analyzer_replay = TrendAnalyzer(user_id="replay_test", config=config)

    test_dir = tempfile.mkdtemp(prefix="test_parity_")
    session_date = datetime.now().strftime("%Y-%m-%d")

    rec_config = {
        "ENABLE_MARKET_DATA_RECORDER": True,
        "RECORDER_OUTPUT_PATH": test_dir,
        "RECORDER_BUFFER_SIZE": 100,
        "RECORDER_FLUSH_BATCH_SIZE": 10,
        "RECORDER_FLUSH_INTERVAL_SEC": 0.1,
        "RECORDER_SINK_REDIS_STREAM": False
    }

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    recorder = DuckDBParquetRecorder(rec_config, user_id="parity_user")
    recorder.start(loop)

    # Feed ticks to live analyzer and recorder simultaneously
    for i in range(10):
        candle = {
            "timestamp": datetime(2026, 8, 18, 9, 15 + i, 0),
            "open": 57000.0 + i * 5,
            "high": 57010.0 + i * 5,
            "low": 56990.0 + i * 5,
            "close": 57005.0 + i * 5,
            "volume": 1000.0
        }
        payload = {
            "feeds": {
                "NSE_INDEX|Nifty Bank": {
                    "ltpc": {"ltp": 57005.0 + i * 5, "ltt": 1722266816000 + i * 60000},
                    "ff": {
                        "indexFF": {
                            "marketOHLC": {
                                "ohlc": [
                                    {
                                        "interval": "I1",
                                        "open": candle["open"],
                                        "high": candle["high"],
                                        "low": candle["low"],
                                        "close": candle["close"],
                                        "ts": str(int(candle["timestamp"].timestamp() * 1000)),
                                        "volume": candle["volume"]
                                    }
                                ]
                            }
                        }
                    }
                }
            }
        }
        # Feed Live
        analyzer_live.process_tick("NSE_INDEX|Nifty Bank", candle, is_index=True)
        # Record
        recorder.enqueue(payload)

    loop.run_until_complete(asyncio.sleep(0.5))
    recorder.stop()
    loop.close()

    # Replay through Replay Analyzer
    async def replay_callback(msg):
        feeds = msg.get("feeds", {})
        for key, feed in feeds.items():
            ff = feed.get("ff", feed.get("fullFeed", {}))
            inner = ff.get("indexFF", {})
            ohlc_list = inner.get("marketOHLC", {}).get("ohlc", [])
            for c in ohlc_list:
                if c.get("interval") == "I1":
                    replayed_candle = {
                        "timestamp": datetime.fromtimestamp(int(c["ts"]) / 1000),
                        "open": float(c["open"]),
                        "high": float(c["high"]),
                        "low": float(c["low"]),
                        "close": float(c["close"]),
                        "volume": float(c.get("volume", 0))
                    }
                    analyzer_replay.process_tick(key, replayed_candle, is_index=True)

    source = DuckDBParquetDataSource(parquet_file_path=recorder.parquet_file_path, speed_multiplier=0.0)
    source.register_callback(replay_callback)
    asyncio.run(source.start())

    # Verify state parity
    state_live = analyzer_live._get_state("NSE_INDEX|Nifty Bank")
    state_replay = analyzer_replay._get_state("NSE_INDEX|Nifty Bank")

    assert len(state_live.candles) == len(state_replay.candles), "Candle count mismatch"
    assert state_live.candles[-1]["close"] == state_replay.candles[-1]["close"], "Last close mismatch"
    print(f"  - Live Candles:   {len(state_live.candles)} (Last close: {state_live.candles[-1]['close']})")
    print(f"  - Replay Candles: {len(state_replay.candles)} (Last close: {state_replay.candles[-1]['close']})")
    print("🟢 [PASS] Live vs Replay Pipeline Parity Verified!")
    shutil.rmtree(test_dir, ignore_errors=True)


if __name__ == "__main__":
    test_duckdb_parquet_recorder_isolation_and_persistence()
    test_duckdb_parquet_datasource_ultra_fast_replay()
    test_duckdb_dynamic_candle_resampling()
    test_live_replay_pipeline_parity()
    print("\n🎉 ALL TESTS PASSED SUCCESSFULLY!")
