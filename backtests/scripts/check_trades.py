import json
import sys
from datetime import datetime

# Set output encoding to utf-8 to avoid CP1252 errors on Windows console
sys.stdout.reconfigure(encoding='utf-8')

with open('logs/upstox_trading.trades0605.json', 'r') as f:
    trades = json.load(f)

print(f"Total trades on 2026-06-05: {len(trades)}")

total_pnl = 0
wins = 0
losses = 0
flat = 0
open_trades = 0

for i, t in enumerate(trades, 1):
    status = t.get('status')
    symbol = t.get('symbol')
    label = t.get('label')
    pnl = t.get('pnl', {}).get('absolute', 0)
    
    entry_time_dict = t.get('entry', {}).get('time', {})
    entry_time = entry_time_dict.get('$date') if isinstance(entry_time_dict, dict) else None
    
    exit_dict = t.get('exit')
    exit_time = None
    exit_reason = None
    if isinstance(exit_dict, dict):
        exit_time_dict = exit_dict.get('time')
        if isinstance(exit_time_dict, dict):
            exit_time = exit_time_dict.get('$date')
        exit_reason = exit_dict.get('reason')
    
    print(f"\nTrade {i}:")
    print(f"  ID: {t.get('id')}")
    print(f"  Symbol/Strike: {symbol} ({label})")
    print(f"  Type: {t.get('trade_type')} | Qty: {t.get('quantity')}")
    print(f"  Status: {status}")
    print(f"  Entry: Price {t.get('entry', {}).get('price')} at {entry_time} (Index: {t.get('entry', {}).get('index_price')})")
    
    if status == 'CLOSED':
        print(f"  Exit: Price {t.get('exit', {}).get('price')} at {exit_time} ({exit_reason})")
        print(f"  PnL: {pnl}")
        total_pnl += pnl
        if pnl > 0:
            wins += 1
        elif pnl < 0:
            losses += 1
        else:
            flat += 1
    else:
        print(f"  Exit: Not closed (Open/Submitted)")
        open_trades += 1

print("\n" + "="*40)
print("SUMMARY FOR 2026-06-05")
print("="*40)
print(f"Closed Trades: {len(trades) - open_trades}")
print(f"Open/Submitted Trades: {open_trades}")
print(f"Wins: {wins} | Losses: {losses} | Flat: {flat}")
print(f"Win Rate: {wins / (wins + losses) * 100:.1f}%" if (wins + losses) > 0 else "Win Rate: N/A")
print(f"Total PnL: {total_pnl:.2f}")
print("="*40)

# Check today's logs for any errors or why the trade wasn't closed
print("\n" + "="*40)
print("ANALYZING LOG FOR LAST TRADE")
print("="*40)

last_trade = trades[-1]
trade_id = last_trade.get('id')
symbol = last_trade.get('symbol')

log_lines = []
with open('logs/trading_2026-06-05.log', 'r', encoding='utf-8', errors='ignore') as f:
    for line in f:
        # Check if the line is after 15:30:00
        if "2026-06-05 15:3" in line or "2026-06-05 15:4" in line or "2026-06-05 15:5" in line:
            # We want to print lines related to Trader, Exec, or errors/warnings
            if "[Trader" in line or "[Exec" in line or "error" in line.lower() or "exception" in line.lower() or "warning" in line.lower():
                log_lines.append(line.strip())

print(f"Found {len(log_lines)} relevant log lines after 15:30:00")
print("First 30 lines:")
for line in log_lines[:30]:
    print(line)

print("\nLast 30 lines:")
for line in log_lines[-30:]:
    print(line)
