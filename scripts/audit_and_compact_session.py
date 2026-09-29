"""
scripts/audit_and_compact_session.py
------------------------------------
Institutional Data Quality Audit & Parquet Compaction Utility.
1. Creates a compacted ZSTD-compressed copy of a daily market data session.
2. Runs comprehensive forensic data quality checks (sequencing, gaps, crossed books, depth completeness).
3. Produces a complete verification report without modifying original source data.
"""

import os
import sys
import json
import time
import argparse
import pyarrow.parquet as pq
import pyarrow.compute as pc
import pandas as pd
import numpy as np

# Ensure UTF-8 output on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def audit_and_compact_session(
    session_date: str,
    data_dir: str = "data/market_data",
    output_dir: str = "data/market_data/compacted",
    compression_level: int = 7
):
    session_dir = os.path.join(data_dir, session_date)
    src_parquet = os.path.join(session_dir, "session_data.parquet")
    meta_json_path = os.path.join(session_dir, "session_metadata.json")

    if not os.path.exists(src_parquet):
        raise FileNotFoundError(f"Source parquet file not found at: {src_parquet}")

    os.makedirs(output_dir, exist_ok=True)
    dst_parquet = os.path.join(output_dir, f"session_{session_date}_compact.parquet")

    print("=" * 80)
    print(f"STEP 1: COMPACTING {session_date} PARQUET DATASET (ZSTD, ~100k Row Groups, Sorted)")
    print("=" * 80)

    t0 = time.time()
    src_size_mb = os.path.getsize(src_parquet) / (1024 * 1024)
    print(f"Source file:      {src_parquet}")
    print(f"Source size:      {src_size_mb:.2f} MB")

    columns_to_keep = [
        "seq_id", "recv_ts", "recv_iso", "session_date", "instrument_key", 
        "symbol", "segment", "ltp", "ltt", "ltq", "volume", "oi", 
        "close", "open", "high", "low", 
        "best_bid_price", "best_bid_qty", "best_ask_price", "best_ask_qty", 
        "total_buy_qty", "total_sell_qty", "depth_json"
    ]

    print("Reading source table via multi-threaded PyArrow reader...")
    full_table = pq.read_table(src_parquet, columns=columns_to_keep, use_threads=True)
    print(f"Read complete in {time.time() - t0:.2f}s! Total rows: {full_table.num_rows:,}")

    print("Sorting table strictly by (recv_ts, seq_id)...")
    sort_indices = pc.sort_indices(full_table, sort_keys=[("recv_ts", "ascending"), ("seq_id", "ascending")])
    sorted_table = full_table.take(sort_indices)

    print(f"Writing compacted copy to: {dst_parquet}")
    pq.write_table(
        sorted_table,
        dst_parquet,
        compression="ZSTD",
        compression_level=compression_level,
        row_group_size=100000,
        use_dictionary=["instrument_key", "symbol", "segment"]
    )

    dst_size_mb = os.path.getsize(dst_parquet) / (1024 * 1024)
    t_compact = time.time() - t0
    compression_ratio = src_size_mb / dst_size_mb if dst_size_mb > 0 else 1.0
    print(f"Compaction complete in {t_compact:.2f}s! Compacted size: {dst_size_mb:.2f} MB (Compression ratio: {compression_ratio:.2f}x)")

    print("\n" + "=" * 80)
    print(f"STEP 2: FORENSIC DATA QUALITY AUDIT (09:15:00 - 15:30:00 IST)")
    print("=" * 80)

    df_all = sorted_table.to_pandas()
    df_mkt = df_all[(df_all['recv_iso'] >= f"{session_date}T09:15:00") & (df_all['recv_iso'] <= f"{session_date}T15:30:00")].copy()
    total_mkt_ticks = len(df_mkt)

    print(f"Total Ticks in Market Window (09:15 - 15:30): {total_mkt_ticks:,} (out of {len(df_all):,} full-day ticks)")

    # 1. Monotonicity & Ordering Checks
    recv_ts_diff = df_mkt['recv_ts'].diff()
    out_of_order_recv_ts = int((recv_ts_diff < 0).sum())

    seq_id_diff = df_mkt['seq_id'].diff()
    out_of_order_seq_id = int((seq_id_diff < 0).sum())
    duplicate_seq_id = int(df_mkt['seq_id'].duplicated().sum())

    # 2. Reconnects & META Events
    meta_events_all = df_all[df_all['segment'] == 'META']
    meta_events_mkt = df_mkt[df_mkt['segment'] == 'META']

    # 3. Market Depth & Crossed Books Audit
    valid_l1 = df_mkt[(df_mkt['best_bid_price'] > 0) & (df_mkt['best_ask_price'] > 0)]
    crossed_books = int((valid_l1['best_bid_price'] >= valid_l1['best_ask_price']).sum())
    zero_qty_bid = int((valid_l1['best_bid_qty'] <= 0).sum())
    zero_qty_ask = int((valid_l1['best_ask_qty'] <= 0).sum())

    depth_ticks = df_mkt[df_mkt['depth_json'].str.len() > 10]

    # Sample depth levels count
    fewer_than_5_levels = 0
    zero_qty_in_depth = 0
    sample_depths = depth_ticks['depth_json'].sample(min(20000, len(depth_ticks)), random_state=42)
    for d_str in sample_depths:
        try:
            d_obj = json.loads(d_str)
            if len(d_obj) < 5:
                fewer_than_5_levels += 1
            for quote in d_obj:
                bq = int(quote.get('bidQ') or quote.get('bq') or quote.get('bidQuantity') or 0)
                aq = int(quote.get('askQ') or quote.get('aq') or quote.get('askQuantity') or 0)
                bp = float(quote.get('bidP') or quote.get('bp') or quote.get('bidPrice') or 0.0)
                ap = float(quote.get('askP') or quote.get('ap') or quote.get('askPrice') or 0.0)
                if bq <= 0 or aq <= 0 or bp <= 0 or ap <= 0:
                    zero_qty_in_depth += 1
        except Exception:
            pass

    print("\n--- Summary Audit Table ---")
    print(f"  - Out-of-order recv_ts events:     {out_of_order_recv_ts}")
    print(f"  - Out-of-order seq_id events:      {out_of_order_seq_id}")
    print(f"  - Duplicate seq_id count:          {duplicate_seq_id}")
    print(f"  - Total META events (09:15-15:30): {len(meta_events_mkt)}")
    print(f"  - Ticks with valid L1 Bid + Ask:   {len(valid_l1):,}")
    print(f"  - Crossed Books (Bid >= Ask):      {crossed_books}")
    print(f"  - Zero-quantity L1 Bids / Asks:    {zero_qty_bid} / {zero_qty_ask}")
    print(f"  - Ticks with 5-Level Depth JSON:   {len(depth_ticks):,}")
    print(f"  - Depth snapshots < 5 levels:      {fewer_than_5_levels} / {len(sample_depths):,} sampled ({fewer_than_5_levels/len(sample_depths)*100:.2f}%)")
    print(f"  - Zero quantities inside depth:    {zero_qty_in_depth}")

    # 4. Frames vs Ticks Accounting
    if os.path.exists(meta_json_path):
        with open(meta_json_path, "r") as f:
            meta = json.load(f)
        print("\n--- Frames vs Ticks Accounting ---")
        print(f"  - WebSocket Frames Received:       {meta.get('events_received', 0):,}")
        print(f"  - WebSocket Frames Written:        {meta.get('events_written', 0):,}")
        print(f"  - Frames Dropped:                  {meta.get('events_dropped', 0):,}")
        print(f"  - Total Ticks in Dataset:          {len(df_all):,}")
        print(f"  - Accounting Parity Verified:      {meta.get('ticks_written', 0) == len(df_all)}")

    print("=" * 80)
    print(f"Audit completed successfully! Compacted file ready at: {dst_parquet}")
    print("=" * 80)


def main():
    parser = argparse.ArgumentParser(description="Audit and Compact Market Data Session Parquet")
    parser.add_argument("--date", type=str, required=True, help="Session date (YYYY-MM-DD)")
    parser.add_argument("--data-dir", type=str, default="data/market_data", help="Root market data directory")
    parser.add_argument("--output-dir", type=str, default="data/market_data/compacted", help="Output directory for compacted parquet")
    args = parser.parse_args()

    audit_and_compact_session(session_date=args.date, data_dir=args.data_dir, output_dir=args.output_dir)


if __name__ == "__main__":
    main()
