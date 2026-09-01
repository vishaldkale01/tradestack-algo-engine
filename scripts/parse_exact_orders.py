import os
import sys
import re
import json

sys.stdout.reconfigure(encoding="utf-8")

def parse_exact_orders():
    order_ids = [
        'PAPER_21ae818b', 'PAPER_4b071a55', 'PAPER_4286c803', 'PAPER_a8e29f7a',
        'PAPER_f388e8e0', 'PAPER_1c88b709', 'PAPER_1ec7c186', 'PAPER_5e45f9ed',
        'PAPER_c61c1db4', 'PAPER_9647da1b'
    ]
    found = {oid: [] for oid in order_ids}

    with open('logs/trading_2026-08-18.log', 'r', encoding='utf-8', errors='ignore') as f:
        for line in f:
            for oid in order_ids:
                if oid in line:
                    found[oid].append(line.strip())

    for oid, lines in found.items():
        print(f"\n==================== {oid} ====================")
        for l in lines:
            if any(k in l for k in ["Placed", "ENTRY", "EXIT", "Trade Update", "CLOSED", "Order Executed"]):
                print("  " + l)

if __name__ == "__main__":
    parse_exact_orders()
