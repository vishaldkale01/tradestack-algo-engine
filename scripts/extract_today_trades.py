import os
import sys
import re
import json

sys.stdout.reconfigure(encoding="utf-8")

def extract_detailed_trade_log():
    log_file = "logs/trading_2026-08-18.log"
    print(f"=== DETAILED LOG INSPECTION FOR {log_file} ===")
    
    trades = []
    signals = []
    reconnect_lines = []
    warnings = []

    with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            # Look for trades
            if any(k in line for k in ["ENTRY Order Placed", "EXIT Trade CLOSED", "Placed PAPER", "Placed LIVE", "TRADE", "Active Trade"]):
                if not any(ign in line for line_ign in ["DEBUG"] for ign in [line_ign]):
                    trades.append(line.strip())

            # Look for signal generation
            if "[ANALYSIS]" in line:
                signals.append(line.strip())

            # Look for WebSocket disconnects/reconnects
            if "WS" in line and any(k in line for k in ["Reconnected", "Closed", "closed", "Error", "403", "401"]):
                if len(reconnect_lines) < 20:
                    reconnect_lines.append(line.strip())

    print(f"\n--- SIGNALS GENERATED ({len(signals)}) ---")
    for s in signals:
        print("  " + s)

    print(f"\n--- TRADE EXECUTION & LIFECYCLE EVENTS ({len(trades)}) ---")
    for t in trades:
        print("  " + t)

    print(f"\n--- WEBSOCKET CONNECTION PULSE ({len(reconnect_lines)} samples) ---")
    for r in reconnect_lines:
        print("  " + r)

if __name__ == "__main__":
    extract_detailed_trade_log()
