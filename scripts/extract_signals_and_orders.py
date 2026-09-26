import os
import sys
import re
import json

sys.stdout.reconfigure(encoding="utf-8")

def analyze_signals_and_trades():
    log_file = "logs/trading_2026-08-18.log"
    print(f"=== NON-NEUTRAL SIGNALS & ORDERS IN {log_file} ===")
    
    signals = []
    trade_entries = []
    trade_exits = []
    errors = []

    with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            # 1. Non-Neutral Signals
            if "[ANALYSIS]" in line and ("BUY_CALL" in line or "BUY_PUT" in line):
                signals.append(line.strip())

            # 2. Trade Entries
            if "ENTRY Order Placed" in line or "Placed PAPER Entry Order" in line or "Placed LIVE Entry Order" in line or "Order Executed" in line:
                trade_entries.append(line.strip())

            # 3. Trade Exits
            if "EXIT Trade CLOSED" in line or "Forcing exit of active trade" in line or "Target Hit" in line or "Stop Loss Hit" in line:
                trade_exits.append(line.strip())

            # 4. Critical Errors
            if "CRITICAL" in line or "Exception" in line or "Traceback" in line:
                if len(errors) < 15 and "market_data_feed_authorize_v3" not in line:
                    errors.append(line.strip())

    print(f"\n--- NON-NEUTRAL SIGNALS ({len(signals)}) ---")
    for s in signals[:25]:
        print("  " + s)

    print(f"\n--- TRADE ENTRIES ({len(trade_entries)}) ---")
    for e in trade_entries:
        print("  " + e)

    print(f"\n--- TRADE EXITS ({len(trade_exits)}) ---")
    for x in trade_exits:
        print("  " + x)

    print(f"\n--- RELEVANT ERRORS / EXCEPTIONS ({len(errors)}) ---")
    for err in errors:
        print("  " + err)

if __name__ == "__main__":
    analyze_signals_and_trades()
