import os
import sys
import re

sys.stdout.reconfigure(encoding="utf-8")

def analyze_trade_chronology():
    log_file = "logs/trading_2026-08-18.log"
    print(f"Tracing trade chronology in {log_file}...")

    trades_history = []
    current_trade = {}

    order_ids = [
        'PAPER_21ae818b', 'PAPER_4b071a55', 'PAPER_4286c803', 'PAPER_a8e29f7a',
        'PAPER_f388e8e0', 'PAPER_1c88b709', 'PAPER_1ec7c186', 'PAPER_5e45f9ed',
        'PAPER_c61c1db4', 'PAPER_9647da1b'
    ]

    # Map signals around entry times
    with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if any(oid in line for oid in order_ids) or "EXIT Trade CLOSED" in line:
                print(line.strip())

if __name__ == "__main__":
    analyze_trade_chronology()
