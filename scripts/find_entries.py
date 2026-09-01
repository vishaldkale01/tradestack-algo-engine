import os
import sys
import re

sys.stdout.reconfigure(encoding="utf-8")

def find_entries():
    with open('logs/trading_2026-08-18.log', 'r', encoding='utf-8', errors='ignore') as f:
        for line in f:
            if any(k in line for k in ["Target Symbol:", "ENTRY", "Executing", "Virtual trade", "ActiveTradeContext", "Placed", "Order ID", "Executing order", "Submitted"]):
                if not any(ign in line for ign in ["DEBUG", "Raw Feed", "Tick Received", "Checking"]):
                    print(line.strip())

if __name__ == "__main__":
    find_entries()
