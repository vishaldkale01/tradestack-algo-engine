import os
import sys
import duckdb
import pandas as pd

sys.stdout.reconfigure(encoding="utf-8")

def analyze_market_dynamics():
    parquet_path = "data/market_data/parquet/date=2026-08-18/*.parquet".replace("\\", "/")
    conn = duckdb.connect()

    print("================================================================================")
    print("                     BANK NIFTY 15-MINUTE OHLCV BREAKDOWN                       ")
    print("================================================================================")
    
    df_15m = conn.execute(f"""
        SELECT 
            time_bucket(INTERVAL '15 minutes', to_timestamp(recv_ts / 1000000000)) as time_window,
            arg_min(ltp, recv_ts) as open,
            MAX(ltp) as high,
            MIN(ltp) as low,
            arg_max(ltp, recv_ts) as close,
            (MAX(ltp) - MIN(ltp)) as range_pts,
            COUNT(*) as tick_count
        FROM read_parquet('{parquet_path}', union_by_name=true)
        WHERE instrument_key = 'NSE_INDEX|Nifty Bank' AND ltp > 0
        GROUP BY time_window
        ORDER BY time_window ASC;
    """).df()

    print(df_15m.to_string(index=False))

    print("\n================================================================================")
    print("                     SESSION VOLATILITY & INTRADAY REGIME DYNAMICS              ")
    print("================================================================================")
    
    # Analyze morning session vs afternoon session
    session_split = conn.execute(f"""
        SELECT 
            CASE 
                WHEN time_bucket(INTERVAL '1 hour', to_timestamp(recv_ts / 1000000000)) < '2026-08-18 11:30:00' THEN 'Morning Session (09:15-11:30)'
                WHEN time_bucket(INTERVAL '1 hour', to_timestamp(recv_ts / 1000000000)) < '2026-08-18 13:30:00' THEN 'Midday Chop (11:30-13:30)'
                ELSE 'Afternoon Session (13:30-15:30)'
            END as session_phase,
            arg_min(ltp, recv_ts) as open,
            MAX(ltp) as high,
            MIN(ltp) as low,
            arg_max(ltp, recv_ts) as close,
            (MAX(ltp) - MIN(ltp)) as session_range,
            COUNT(*) as total_ticks
        FROM read_parquet('{parquet_path}', union_by_name=true)
        WHERE instrument_key = 'NSE_INDEX|Nifty Bank' AND ltp > 0
        GROUP BY session_phase
        ORDER BY MIN(recv_ts) ASC;
    """).df()

    print(session_split.to_string(index=False))

    conn.close()

if __name__ == "__main__":
    analyze_market_dynamics()
