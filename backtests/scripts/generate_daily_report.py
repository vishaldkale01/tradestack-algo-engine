import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from datetime import time

if sys.version_info >= (3, 7):
    sys.stdout.reconfigure(encoding='utf-8')

# Dynamic path resolution
script_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.dirname(script_dir)

trades_json_path = os.path.join(project_root, "logs", "upstox_trading.trades150626.json")
log_path = os.path.join(project_root, "logs", "trading_2026-06-15.log")

# Allow overrides via CLI arguments
if len(sys.argv) > 1:
    trades_json_path = sys.argv[1]
if len(sys.argv) > 2:
    log_path = sys.argv[2]

print("=============================================================")
print(f"             DAILY REPORT GENERATOR: {os.path.basename(trades_json_path)}           ")
print("=============================================================\n")

if not os.path.exists(trades_json_path):
    sys.exit(f"Error: Trade JSON file not found at {trades_json_path}")

with open(trades_json_path, 'r', encoding='utf-8', errors='ignore') as f:
    trades = json.load(f)

# Counters
total_trades = len(trades)
status_counts = defaultdict(int)
gross_profit = 0.0
gross_loss = 0.0
closed_net_pnl = 0.0
wins = 0
losses = 0

setup_pnl = defaultdict(float)
option_pnl = defaultdict(float)
unclosed_warnings = []
volume_warnings = []

# Exits audit
cached_exits_count = 0
unreliable_exits_count = 0
exits_list = []

# Sizing & rounding audit
sizing_audit_records = []

# Read log file for details not in JSON (e.g., cached LTP warnings, sizing audits)
log_cached_entries = set()
if os.path.exists(log_path):
    with open(log_path, 'r', encoding='utf-8', errors='ignore') as lf:
        for line in lf:
            if "Using cached LTP" in line:
                log_cached_entries.add(line.strip())
            if "[SIZING_AUDIT]" in line or "[PARTIAL_EXIT_AUDIT]" in line:
                sizing_audit_records.append(line.strip())

# Map trade symbols to cached entries from log if JSON is old
def check_log_cached(symbol):
    for entry in log_cached_entries:
        if symbol in entry:
            return True
    return False

for i, t in enumerate(trades, 1):
    status = t.get('status', 'UNKNOWN')
    status_counts[status] += 1
    
    symbol = t.get('symbol', 'UNKNOWN')
    label = t.get('label', 'UNKNOWN')
    pnl_val = t.get('pnl', {}).get('absolute', 0.0)
    
    # Extract setup
    setup = "UNKNOWN"
    results = t.get('result', [])
    if results and isinstance(results, list):
        signal_data = results[0].get('signal_data', {})
        setup = signal_data.get('setup', 'UNKNOWN')
        vol = signal_data.get('volume', 0)
        v_ratio = signal_data.get('vol_ratio', 1.0)
        if vol == 0 and v_ratio > 1.0:
            volume_warnings.append(
                f"WARNING: Trade {t.get('id')} ({label}) has volume = 0 but vol_ratio = {v_ratio:.2f}!"
            )
    
    # Process exits
    exit_data = t.get('exit', {})
    ltp_source = "UNKNOWN"
    ltp_age = None
    
    if exit_data and isinstance(exit_data, dict):
        ltp_source = exit_data.get('ltp_source', 'UNKNOWN')
        ltp_age = exit_data.get('ltp_age_seconds')
    
    # If the JSON doesn't contain the new fields, try to match from log
    if ltp_source == "UNKNOWN" and status == "CLOSED":
        if check_log_cached(symbol):
            ltp_source = "CACHED_LTP"
            ltp_age = 0.0 # Age unknown from log, default to 0.0
            cached_exits_count += 1
            exits_list.append((label, ltp_source, ltp_age, "OK (Historical log)"))
        else:
            ltp_source = "LIVE_LTP"
            exits_list.append((label, ltp_source, 0.0, "OK"))
    else:
        if ltp_source == "CACHED_LTP":
            cached_exits_count += 1
            quality = "OK"
            if ltp_age is not None:
                if ltp_age > 5.0:
                    quality = "UNRELIABLE (Age > 5s)"
                    unreliable_exits_count += 1
                elif ltp_age > 2.0:
                    quality = "STALE (Age > 2s)"
            exits_list.append((label, ltp_source, ltp_age, quality))
        elif ltp_source == "LIVE_LTP":
            exits_list.append((label, ltp_source, 0.0, "OK"))

    # Process Closed Trades Stats
    if status == 'CLOSED':
        closed_net_pnl += pnl_val
        setup_pnl[setup] += pnl_val
        option_pnl[label] += pnl_val
        
        if pnl_val > 0:
            gross_profit += pnl_val
            wins += 1
        elif pnl_val < 0:
            gross_loss += pnl_val
            losses += 1
    elif status in ['OPEN', 'SUBMITTED']:
        unclosed_warnings.append(
            f"CRITICAL WARNING: Trade {t.get('id')} ({label}) left in status {status}!"
        )

# Win rate and profit factor calculations
win_rate = (wins / (wins + losses) * 100) if (wins + losses) > 0 else 0.0
profit_factor = (gross_profit / abs(gross_loss)) if gross_loss != 0 else (gross_profit if gross_profit > 0 else 1.0)

print("--- TRADE STATUS SUMMARY ---")
print(f"Total Trades:       {total_trades}")
for st, count in status_counts.items():
    print(f"  * {st:<15}: {count}")
print()

print("--- CLOSED TRADES FINANCIALS ---")
print(f"Gross Profit:       ₹{gross_profit:,.2f}")
print(f"Gross Loss:         ₹{gross_loss:,.2f}")
print(f"Closed Net PnL:     ₹{closed_net_pnl:,.2f}")
print(f"Win Rate:           {win_rate:.2f}% ({wins} wins, {losses} losses)")
if gross_loss != 0:
    print(f"Profit Factor:      {profit_factor:.2f}")
else:
    print("Profit Factor:      Undefined (No losses)")
print()

print("--- SETUP-WISE PNL ---")
for setup_name, val in setup_pnl.items():
    print(f"  * {setup_name:<22}: ₹{val:>+10,.2f}")
print()

print("--- OPTION-WISE PNL ---")
for opt, val in option_pnl.items():
    print(f"  * {opt:<22}: ₹{val:>+10,.2f}")
print()

print("--- EXIT PRICE RELIABILITY AUDIT ---")
print(f"Total Closed Exits: {len(exits_list)}")
print(f"Cached LTP Exits:   {cached_exits_count}")
print(f"Unreliable Exits:   {unreliable_exits_count}")
for label, src, age, qual in exits_list:
    age_str = f"{age:.2f}s" if age is not None else "N/A"
    print(f"  * {label:<15} | Source: {src:<12} | Age: {age_str:<6} | Quality: {qual}")
print()

print("--- OPEN/SUBMITTED TRADE WARNINGS ---")
if unclosed_warnings:
    for warn in unclosed_warnings:
        print(f"  🚨 {warn}")
else:
    print("  ✅ No open/submitted trade violations found.")
print()

print("--- SIZING & ROUNDING AUDIT ---")
if sizing_audit_records:
    print(f"Found {len(sizing_audit_records)} sizing logs in today's execution:")
    for record in sizing_audit_records:
        print(f"  * {record}")
else:
    print("  No sizing audit records found in raw log.")
print()

print("--- HS_TOP VIOLATION STATUS ---")
hs_top_trades = [t for t in trades if len(t.get('result', [{}])) > 0 and t.get('result', [{}])[0].get('signal_data', {}).get('setup') == 'HS_TOP']
if hs_top_trades:
    print(f"  ⚠️ VIOLATION: Found {len(hs_top_trades)} HS_TOP trade(s) executed today!")
    for hst in hs_top_trades:
        print(f"    - Trade ID: {hst.get('id')} ({hst.get('label')}) | PnL: {hst.get('pnl', {}).get('absolute')}")
else:
    print("  ✅ HS_TOP Violation Status: Clean (No trades generated).")
print()

print("--- LATE-DAY ENTRY VIOLATIONS ---")
late_entries = []
for t in trades:
    entry_time_dict = t.get('entry', {}).get('time', {})
    entry_ts_str = entry_time_dict.get('$date') if isinstance(entry_time_dict, dict) else None
    if not entry_ts_str and 'entry' in t and isinstance(t['entry'], dict) and 'time' in t['entry']:
        entry_ts_str = t['entry']['time']
    if entry_ts_str:
        try:
            clean_ts = str(entry_ts_str).replace('Z', '')
            if '.' in clean_ts:
                clean_ts = clean_ts.split('.')[0]
            dt_utc = datetime.fromisoformat(clean_ts).replace(tzinfo=timezone.utc)
            dt_ist = dt_utc.astimezone(ZoneInfo("Asia/Kolkata"))
            if dt_ist.time() > time(15, 15):
                late_entries.append((t.get('label'), dt_ist.strftime('%H:%M:%S IST')))
        except Exception as e:
            pass

if late_entries:
    print(f"  ⚠️ VIOLATION: Found {len(late_entries)} trade(s) entered after 15:15 IST cutoff:")
    for opt, tm in late_entries:
        print(f"    - {opt} at {tm}")
else:
    print("  ✅ Late-Day Entry: Clean (No violations).")
print()

print("--- VOLUME ANOMALY AUDIT ---")
if volume_warnings:
    for warn in volume_warnings:
        print(f"  🚨 {warn}")
else:
    print("  ✅ No volume ratio anomalies found.")
print()
