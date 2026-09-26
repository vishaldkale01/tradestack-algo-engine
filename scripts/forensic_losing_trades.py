import os
import sys
import re
import json
import duckdb
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")

def forensic_analysis():
    log_file = "logs/trading_2026-08-18.log"
    parquet_path = "data/market_data/parquet/date=2026-08-18/*.parquet".replace("\\", "/")
    conn = duckdb.connect()

    losing_orders = {
        'PAPER_4286c803': {'setup': 'VWAP_BOUNCE', 'type': 'CALL', 'exit_time': '2026-08-18 10:24:34', 'loss_inr': -837.0, 'loss_pts': -27.90},
        'PAPER_a8e29f7a': {'setup': 'INSIDE_BAR_BREAKOUT', 'type': 'CALL', 'exit_time': '2026-08-18 10:29:54', 'loss_inr': -708.0, 'loss_pts': -23.60},
        'PAPER_f388e8e0': {'setup': 'VWAP_BOUNCE', 'type': 'CALL', 'exit_time': '2026-08-18 11:07:24', 'loss_inr': -1048.5, 'loss_pts': -34.95},
        'PAPER_1c88b709': {'setup': 'DOUBLE_TOP', 'type': 'PUT', 'exit_time': '2026-08-18 11:14:46', 'loss_inr': -492.0, 'loss_pts': -16.40},
        'PAPER_c61c1db4': {'setup': 'DOUBLE_TOP', 'type': 'PUT', 'exit_time': '2026-08-18 11:34:54', 'loss_inr': -702.0, 'loss_pts': -23.40},
        'PAPER_9647da1b': {'setup': 'VWAP_BOUNCE', 'type': 'CALL', 'exit_time': '2026-08-18 11:50:18', 'loss_inr': -616.5, 'loss_pts': -20.55}
    }

    # Pass 1: Collect log context for all 6 trades in single scan
    log_context = {oid: [] for oid in losing_orders}
    print("Reading log file (single pass)...")
    with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if "NEUTRAL" in line:
                continue
            for oid in losing_orders:
                if oid in line or any(k in line for k in ["[ANALYSIS]", "Trailing SL Updated", "STOP_LOSS", "EXIT Trade CLOSED"]):
                    # match time window around this order
                    exit_dt = losing_orders[oid]['exit_time']
                    date_prefix = exit_dt[:10]
                    exit_h = int(exit_dt[11:13])
                    exit_m = int(exit_dt[14:16])
                    
                    if line.startswith(f"[{date_prefix}"):
                        try:
                            l_h = int(line[12:14])
                            l_m = int(line[15:17])
                            # within 15 mins before exit
                            if l_h == exit_h and (exit_m - 12 <= l_m <= exit_m):
                                log_context[oid].append(line.strip()[:140])
                            elif l_h == exit_h - 1 and (l_m >= 60 + exit_m - 12):
                                log_context[oid].append(line.strip()[:140])
                        except Exception:
                            pass

    print("==================================================================================")
    print("                 FORENSIC AUDIT OF 6 LOSING TRADES (2026-08-18)                  ")
    print("==================================================================================")

    for oid, meta in losing_orders.items():
        print(f"\n" + "="*85)
        print(f"🔴 ORDER: {oid} | Setup: {meta['setup']} ({meta['type']})")
        print(f"   Exit Time: {meta['exit_time']} | Loss: Rs. {meta['loss_inr']} ({meta['loss_pts']:.2f} pts)")
        print("="*85)

        exit_dt_str = meta['exit_time']
        exit_h = int(exit_dt_str[11:13])
        exit_m = int(exit_dt_str[14:16])
        
        # Pull 1m candle series around this trade
        if exit_m >= 12:
            start_t = f"{exit_dt_str[:11]} {exit_h:02d}:{exit_m-12:02d}:00"
        else:
            start_t = f"{exit_dt_str[:11]} {exit_h-1:02d}:{60+exit_m-12:02d}:00"
        end_t = f"{exit_dt_str[:19]}"

        candles_df = conn.execute(f"""
            SELECT 
                time_bucket(INTERVAL '1 minute', to_timestamp(recv_ts / 1000000000)) as candle_time,
                arg_min(ltp, recv_ts) as open,
                MAX(ltp) as high,
                MIN(ltp) as low,
                arg_max(ltp, recv_ts) as close,
                (MAX(ltp) - MIN(ltp)) as range
            FROM read_parquet('{parquet_path}', union_by_name=true)
            WHERE instrument_key = 'NSE_INDEX|Nifty Bank' 
              AND to_timestamp(recv_ts / 1000000000) >= '{start_t}'
              AND to_timestamp(recv_ts / 1000000000) <= '{end_t}'
              AND ltp > 0
            GROUP BY candle_time
            ORDER BY candle_time ASC;
        """).df()

        print("\nCandle Price Trajectory (1-Min Index):")
        print(candles_df.to_string(index=False))

        print("\nRelevant Signals & Execution Logs:")
        unique_logs = list(dict.fromkeys(log_context[oid]))
        for l in unique_logs[-6:]:
            print("  " + l)

    conn.close()

if __name__ == "__main__":
    forensic_analysis()
