import json
import pandas as pd

with open('./logs/upstox_trading.trades_today.json', 'r') as f:
    data = json.load(f)

for i, t in enumerate(data):
    trade_type = t.get('trade_type')
    status = t.get('status')
    entry_idx = t.get('entry', {}).get('index_price', 0)
    sl = t.get('risk_params', {}).get('initial_sl', 0)
    tgt = t.get('risk_params', {}).get('target', 0)
    pnl = t.get('pnl', {}).get('absolute', 0)
    
    # Check RR
    risk = abs(sl - entry_idx) if sl else 0
    reward = abs(tgt - entry_idx) if tgt else 0
    rr = reward / risk if risk > 0 else 0
    
    # Extract signal info if available
    setup = "N/A"
    if 'signal' in t and len(t['signal']) > 0 and 'signal_data' in t['signal'][0]:
        setup = t['signal'][0]['signal_data'].get('setup', 'N/A')
    
    print(f"Trade {i} ({trade_type} {status}): Entry {entry_idx:.2f}, SL {sl:.2f}, Tgt {tgt:.2f} -> Risk: {risk:.2f}, Reward: {reward:.2f} (RR: {rr:.2f}) | PnL: {pnl:.2f} | Setup: {setup}")
