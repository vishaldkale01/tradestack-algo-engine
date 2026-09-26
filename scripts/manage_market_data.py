import os
import sys
import time
import argparse
import asyncio
import json
from datetime import datetime

# Set path so imports from 'app' work cleanly
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")

from app.services.duckdb_market_data_service import duckdb_service
from app.services.fast_replay_engine import DuckDBParquetReplaySource, RedisStreamMarketDataSource
from app.services.redis_stream_manager import redis_stream_manager

def cmd_list(args):
    """List all recorded sessions and format breakdown."""
    sessions = duckdb_service.get_available_sessions()
    print(f"\n{'='*60}")
    print(f"{'AVAILABLE MARKET DATA SESSIONS':^60}")
    print(f"{'='*60}")
    print(f"{'DATE':<12} | {'PARQUET CHUNKS':<14} | {'PARQUET SIZE':<12} | {'JSONL SIZE':<12}")
    print(f"{'-'*60}")
    for s in sessions:
        p_mb = f"{s['parquet_size_bytes'] / (1024*1024):.1f} MB" if s['has_parquet'] else "None"
        j_mb = f"{s['jsonl_size_bytes'] / (1024*1024):.1f} MB" if s['has_jsonl'] else "None"
        print(f"{s['date']:<12} | {s['parquet_files']:<14} | {p_mb:<12} | {j_mb:<12}")
    print(f"{'='*60}\n")

def cmd_summary(args):
    """Show session summary via DuckDB analytics."""
    print(f"\n[INFO] Querying session summary for date: {args.date}...")
    summary = duckdb_service.get_session_summary(args.date)
    print(json.dumps(summary, indent=2, default=str))

def cmd_convert(args):
    """Convert legacy .jsonl.gz file to strongly-typed Parquet dataset."""
    print(f"\n[INFO] Converting {args.input} to Parquet...")
    res = duckdb_service.convert_jsonl_to_parquet(
        jsonl_gz_path=args.input,
        session_date=args.date,
        output_parquet_dir=args.output
    )
    print(f"\n[OK] Conversion result:")
    print(json.dumps(res, indent=2, default=str))

def cmd_candles(args):
    """Query dynamic resampled OHLCV candles from DuckDB."""
    print(f"\n[INFO] Resampling candles for {args.symbol} on {args.date} (Interval: {args.interval})...")
    df = duckdb_service.get_resampled_candles(
        date=args.date,
        instrument_key=args.symbol,
        interval=args.interval,
        start_time_iso=args.start_time,
        end_time_iso=args.end_time
    )
    if df.empty:
        print("[WARN] No candles found for given criteria.")
    else:
        print(f"\nShowing {len(df)} candles:")
        print(df.to_string(index=False))

def cmd_vwap(args):
    """Compute and display dynamic VWAP series from DuckDB."""
    print(f"\n[INFO] Computing VWAP for {args.symbol} on {args.date}...")
    df = duckdb_service.get_vwap_series(date=args.date, instrument_key=args.symbol, interval=args.interval)
    if df.empty:
        print("[WARN] No VWAP data available.")
    else:
        cols = ["timestamp", "open", "high", "low", "close", "volume", "vwap"]
        print(df[cols].tail(20).to_string(index=False))

def cmd_oi_matrix(args):
    """Display Option Chain OI & Volume surface."""
    print(f"\n[INFO] Querying Option Chain OI dynamics for {args.date}...")
    df = duckdb_service.get_option_oi_surface(date=args.date, strike_pattern=args.pattern)
    if df.empty:
        print("[WARN] No option chain data found.")
    else:
        print(df.head(25).to_string(index=False))

async def _async_replay(args):
    """Execute asynchronous replay engine."""
    received = 0
    start_t = time.time()

    async def dummy_callback(payload):
        nonlocal received
        received += 1

    source = DuckDBParquetReplaySource(
        date=args.date,
        parquet_root=args.parquet_root or "data/market_data/parquet",
        speed_multiplier=args.speed,
        symbols=args.symbols.split(",") if args.symbols else None,
        start_time_iso=args.start_time,
        end_time_iso=args.end_time,
        publish_to_redis=args.publish_redis,
        redis_stream_key=args.redis_stream_key
    )
    source.register_callback(dummy_callback)

    await source.start()
    total_time = time.time() - start_t
    rate = received / total_time if total_time > 0 else 0
    print(f"\n🏆 [BENCHMARK] Replayed {received:,} ticks in {total_time:.3f}s -> {rate:,.0f} ticks/sec!")

def cmd_replay(args):
    """Run replay from command line."""
    asyncio.run(_async_replay(args))

def main():
    parser = argparse.ArgumentParser(description="DuckDB + Parquet + Redis Stream Market Data CLI")
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    # List
    subparsers.add_parser("list", help="List all recorded sessions")

    # Summary
    p_sum = subparsers.add_parser("summary", help="Show session summary")
    p_sum.add_argument("--date", required=True, help="Session date (YYYY-MM-DD)")

    # Convert
    p_conv = subparsers.add_parser("convert", help="Convert .jsonl.gz to Parquet")
    p_conv.add_argument("--input", required=True, help="Path to session_stream.jsonl.gz")
    p_conv.add_argument("--date", default=None, help="Session date override")
    p_conv.add_argument("--output", default="data/market_data/parquet", help="Parquet output root directory")

    # Candles
    p_can = subparsers.add_parser("candles", help="Query dynamic OHLCV candles")
    p_can.add_argument("--date", required=True, help="Session date")
    p_can.add_argument("--symbol", default="NSE_INDEX|Nifty Bank", help="Instrument key")
    p_can.add_argument("--interval", default="1m", help="Interval (1s, 5s, 1m, 5m, 15m, 1h)")
    p_can.add_argument("--start-time", default=None, help="Start ISO string")
    p_can.add_argument("--end-time", default=None, help="End ISO string")

    # VWAP
    p_vwap = subparsers.add_parser("vwap", help="Compute dynamic VWAP")
    p_vwap.add_argument("--date", required=True, help="Session date")
    p_vwap.add_argument("--symbol", default="NSE_INDEX|Nifty Bank", help="Instrument key")
    p_vwap.add_argument("--interval", default="1m", help="Interval")

    # OI Matrix
    p_oi = subparsers.add_parser("oi", help="Show Option Chain OI & Volume Matrix")
    p_oi.add_argument("--date", required=True, help="Session date")
    p_oi.add_argument("--pattern", default="NSE_FO|%", help="SQL LIKE pattern for strikes")

    # Replay
    p_rep = subparsers.add_parser("replay", help="Run Ultra-Fast Replay Engine")
    p_rep.add_argument("--date", required=True, help="Session date")
    p_rep.add_argument("--speed", type=float, default=0.0, help="Speed multiplier (0.0=unthrottled)")
    p_rep.add_argument("--symbols", default=None, help="Comma-separated symbols filter")
    p_rep.add_argument("--start-time", default=None, help="Start time ISO")
    p_rep.add_argument("--end-time", default=None, help="End time ISO")
    p_rep.add_argument("--publish-redis", action="store_true", help="Publish ticks to Redis Stream")
    p_rep.add_argument("--redis-stream-key", default=None, help="Redis Stream destination key")
    p_rep.add_argument("--parquet-root", default="data/market_data/parquet", help="Parquet base path")

    args = parser.parse_args()

    if args.command == "list":
        cmd_list(args)
    elif args.command == "summary":
        cmd_summary(args)
    elif args.command == "convert":
        cmd_convert(args)
    elif args.command == "candles":
        cmd_candles(args)
    elif args.command == "vwap":
        cmd_vwap(args)
    elif args.command == "oi":
        cmd_oi_matrix(args)
    elif args.command == "replay":
        cmd_replay(args)
    else:
        parser.print_help()

if __name__ == "__main__":
    main()
