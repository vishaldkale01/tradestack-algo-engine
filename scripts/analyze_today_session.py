import os
import sys
import re
import json
from datetime import datetime
from collections import defaultdict, Counter
import pandas as pd
import duckdb

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")

def parse_today_trades_and_logs():
    log_file = "logs/trading_2026-08-18.log"
    if not os.path.exists(log_file):
        log_file = "logs/today.log"

    print(f"Analyzing log file: {log_file} (Size: {os.path.getsize(log_file)/1024/1024:.2f} MB)")

    # Data collectors
    signals = []
    trades_executed = []
    trade_exits = []
    evaluations = []
    rejections = Counter()
    regimes = Counter()
    setups = Counter()
    reconnects = 0
    warnings_errors = []

    # Regex patterns
    signal_pattern = re.compile(r"\[ANALYSIS\]\s+([^:]+):\s+(BUY_CALL|BUY_PUT)\s+\|\s+Setup:\s+([^\s|]+)\s+\|\s+Score:\s+(\d+)")
    trade_entry_pattern = re.compile(r"Placed\s+(PAPER|LIVE)\s+Entry Order\s+([^\s]+)\s+for\s+([^\s]+)\s+@\s+Rs\.([\d\.]+)")
    trade_exit_pattern = re.compile(r"(Target Hit|Stop Loss Hit|Trailing SL Hit|Exit Order Placed|FORCE_EXIT|Force close|Cutoff reached|Trade Closed)[^:]*:\s*(.*)", re.IGNORECASE)
    filter_pattern = re.compile(r"\[FILTERED\]|\[REJECTED\]|Blocked|Gated|Skipping|Cooldown active|Score too low|Spread too wide|Depth insufficient", re.IGNORECASE)
    regime_pattern = re.compile(r"Regime:\s*([A-Z_]+)", re.IGNORECASE)

    line_count = 0
    with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line_count += 1
            if "RECONNECT" in line or "Reconnected" in line:
                reconnects += 1
            if "ERROR" in line or "CRITICAL" in line:
                if len(warnings_errors) < 20:
                    warnings_errors.append(line.strip()[:160])

            # Signals
            sig_m = signal_pattern.search(line)
            if sig_m:
                signals.append({
                    "line": line.strip()[:140],
                    "symbol": sig_m.group(1),
                    "action": sig_m.group(2),
                    "setup": sig_m.group(3),
                    "score": int(sig_m.group(4))
                })
                setups[sig_m.group(3)] += 1

            # Trade Entries
            if "Placed" in line and ("Entry" in line or "order" in line.lower()) and "PAPER" in line or "LIVE" in line:
                trades_executed.append(line.strip())

            # Trade Exits
            if any(k in line for k in ["Exit Order", "Stop Loss Hit", "Target Hit", "Trailing SL", "Late-day cutoff", "Trade Closed", "PnL"]):
                trade_exits.append(line.strip())

            # Rejections
            if "Score too low" in line:
                rejections["Score < Threshold"] += 1
            elif "Depth" in line and ("Gated" in line or "insufficient" in line):
                rejections["Depth Gating"] += 1
            elif "Spread" in line and "wide" in line:
                rejections["Max Spread Exceeded"] += 1
            elif "Cooldown" in line or "cooldown" in line:
                rejections["SL Cooldown Active"] += 1
            elif "Late-day" in line or "15:15" in line or "15:20" in line:
                rejections["Late-Day Time Cutoff"] += 1
            elif "Dual Guard" in line:
                rejections["L2 Dual Guard"] += 1
            elif "AI" in line and ("Reject" in line or "Veto" in line):
                rejections["AI Validation Veto"] += 1

            # Regime
            reg_m = regime_pattern.search(line)
            if reg_m:
                regimes[reg_m.group(1).upper()] += 1

    print(f"\n--- Log Parsing Summary ---")
    print(f"Total Lines Processed: {line_count:,}")
    print(f"Total Signals Found: {len(signals)}")
    print(f"Total Trade Entries Found: {len(trades_executed)}")
    print(f"Total Trade Exit Mentions: {len(trade_exits)}")
    print(f"WebSocket Reconnect Events: {reconnects}")

    # Inspect trades_today.json if available
    trades_json_path = "logs/upstox_trading.trades_today.json"
    trades_json_data = []
    if os.path.exists(trades_json_path):
        try:
            with open(trades_json_path, "r", encoding="utf-8") as f:
                trades_json_data = json.load(f)
            print(f"Found {len(trades_json_data)} structured trade records in {trades_json_path}")
        except Exception as e:
            print(f"Error reading {trades_json_path}: {e}")

    # Market Data Analysis via DuckDB
    duck_stats = {}
    duckdb_path = "data/market_data/parquet/date=2026-08-18"
    if os.path.exists(duckdb_path):
        try:
            conn = duckdb.connect()
            parquet_glob = f"{duckdb_path}/*.parquet".replace("\\", "/")
            
            # Spot summary
            spot_df = conn.execute(f"""
                SELECT 
                    MIN(ltp) as day_low,
                    MAX(ltp) as day_high,
                    arg_min(ltp, recv_ts) as day_open,
                    arg_max(ltp, recv_ts) as day_close,
                    COUNT(*) as tick_count
                FROM read_parquet('{parquet_glob}', union_by_name=true)
                WHERE instrument_key = 'NSE_INDEX|Nifty Bank' AND ltp > 0
            """).df()

            # Active options summary
            opt_df = conn.execute(f"""
                SELECT 
                    instrument_key,
                    MIN(ltp) as min_p,
                    MAX(ltp) as max_p,
                    arg_min(ltp, recv_ts) as open_p,
                    arg_max(ltp, recv_ts) as close_p,
                    MAX(volume) as total_vol,
                    MAX(oi) as peak_oi,
                    COUNT(*) as ticks
                FROM read_parquet('{parquet_glob}', union_by_name=true)
                WHERE instrument_key LIKE 'NSE_FO|%' AND ltp > 0
                GROUP BY instrument_key
                ORDER BY total_vol DESC
                LIMIT 10
            """).df()

            duck_stats["spot"] = spot_df.to_dict(orient="records")[0] if not spot_df.empty else {}
            duck_stats["top_options"] = opt_df.to_dict(orient="records") if not opt_df.empty else []
            conn.close()
        except Exception as e:
            print(f"DuckDB Query Error: {e}")

    return {
        "signals": signals,
        "setups": dict(setups),
        "rejections": dict(rejections),
        "regimes": dict(regimes),
        "trades_executed": trades_executed,
        "trade_exits": trade_exits,
        "trades_json": trades_json_data,
        "duck_stats": duck_stats,
        "warnings_errors": warnings_errors
    }

if __name__ == "__main__":
    result = parse_today_trades_and_logs()
    
    print("\n" + "="*70)
    print("                 TODAY'S MARKET STRUCTURE (2026-08-18)                ")
    print("="*70)
    if "spot" in result["duck_stats"] and result["duck_stats"]["spot"]:
        s = result["duck_stats"]["spot"]
        range_pts = s['day_high'] - s['day_low']
        change_pts = s['day_close'] - s['day_open']
        pct_change = (change_pts / s['day_open']) * 100 if s['day_open'] else 0
        print(f"Bank Nifty Spot:")
        print(f"  - Open:  Rs. {s['day_open']:,.2f}")
        print(f"  - High:  Rs. {s['day_high']:,.2f}")
        print(f"  - Low:   Rs. {s['day_low']:,.2f}")
        print(f"  - Close: Rs. {s['day_close']:,.2f}")
        print(f"  - Range: {range_pts:,.2f} pts ({range_pts/s['day_low']*100:.2f}%)")
        print(f"  - Net Move: {change_pts:+,.2f} pts ({pct_change:+.2f}%)")
        print(f"  - Total Index Ticks: {s['tick_count']:,}")

    print("\n" + "="*70)
    print("                    SIGNALS & STRATEGY EVALUATION                     ")
    print("="*70)
    print(f"Setup Breakdown:")
    for setup, cnt in result["setups"].items():
        print(f"  - {setup:<25}: {cnt:>4} signals")
    if not result["setups"]:
        print("  - No signals met the high confidence score threshold (Score >= 6)")

    print(f"\nFilter & Rejection Gating Breakdown:")
    for reason, cnt in result["rejections"].items():
        print(f"  - {reason:<25}: {cnt:>5} occurrences")

    print("\n" + "="*70)
    print("                       EXECUTED TRADES & PNL                          ")
    print("="*70)
    if result["trades_json"]:
        for t in result["trades_json"]:
            print(json.dumps(t, indent=2))
    elif result["trades_executed"]:
        print("Raw Trade Log Entries:")
        for t in result["trades_executed"][:10]:
            print(f"  - {t}")
    else:
        print("  - No live/paper trade orders placed today.")

    if result["trade_exits"]:
        print("\nTrade Exits / Lifecycle Events:")
        for e in result["trade_exits"][:15]:
            print(f"  - {e}")

    print("\n" + "="*70)
    print("                   TOP TRADED OPTION CONTRACTS                        ")
    print("="*70)
    if "top_options" in result["duck_stats"] and result["duck_stats"]["top_options"]:
        opt_df = pd.DataFrame(result["duck_stats"]["top_options"])
        print(opt_df.to_string(index=False))
