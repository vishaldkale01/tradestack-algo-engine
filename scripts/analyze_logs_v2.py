import re
import os
import sys

# Ensure terminal can handle UTF-8 output
if sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

def analyze_logs(file_path):
    print(f"Analyzing {file_path}...")
    
    keywords = [
        "MANDATORY", "CRITICAL", "ERROR", 
        "SIGNAL:", "Verdict", "order", 
        "Trade Initialized", "WebSocket Connected",
        "too low for", "too high for", "Capping risk",
        "REJECTED", "VETO", "EXIT", "Entry",
        "Market Open", "Market Closed"
    ]
    
    results = {k: [] for k in keywords}
    
    try:
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            for i, line in enumerate(f, 1):
                # Optimization: check line once
                line_lower = line.lower()
                for k in keywords:
                    if k.lower() in line_lower:
                        results[k].append((i, line.strip()))
    except Exception as e:
        print(f"Error reading file: {e}")
        return

    for k, matches in results.items():
        if matches:
            print(f"\n--- Matches for '{k}' ({len(matches)}) ---")
            # Show first 5 and last 5 if too many to keep output clean
            if len(matches) > 10:
                for idx, text in matches[:5]:
                    print(f"Line {idx}: {text}")
                print("...")
                for idx, text in matches[-5:]:
                    print(f"Line {idx}: {text}")
            else:
                for idx, text in matches:
                    print(f"Line {idx}: {text}")

if __name__ == "__main__":
    log_path = r'./logs\trading_2026-02-24.log'
    analyze_logs(log_path)

if __name__ == "__main__":
    log_path = r'./logs\trading_2026-02-24.log'
    analyze_logs(log_path)
