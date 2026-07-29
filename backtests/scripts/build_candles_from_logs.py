import re
from datetime import datetime
import pandas as pd
import json
import sys

log_path = 'logs/trading_2026-06-05.log'
ticks = []

# Regex to match: [2026-06-05 09:06:20.215] [Trader   ] [DEBUG    ] 🐛 Received Index Tick: NSE_INDEX|Nifty Bank @ 54307.85
pattern = re.compile(r'\[([\d\-]+\s[\d\:]+)\.\d+\]\s+\[Trader\s+\]\s+\[DEBUG\s+\]\s+.*Received Index Tick: NSE_INDEX\|Nifty Bank @ ([\d\.]+)')

print("Parsing log file for ticks...")
count = 0
with open(log_path, 'r', encoding='utf-8', errors='ignore') as f:
    for line in f:
        m = pattern.search(line)
        if m:
            ts_str, price_str = m.groups()
            dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
            price = float(price_str)
            ticks.append({'timestamp': dt, 'price': price})
            count += 1
            if count % 100000 == 0:
                print(f"  Processed {count} ticks...")

print(f"Total ticks found: {len(ticks)}")

if not ticks:
    sys.exit("No ticks found!")

# Convert to DataFrame
df = pd.DataFrame(ticks)
df.set_index('timestamp', inplace=True)

# Resample to 1-minute candles
print("Resampling ticks to 1-minute candles...")
df_1m = df['price'].resample('1min').ohlc()
df_1m['volume'] = 1000.0  # Dummy volume
df_1m.dropna(inplace=True)

print(f"Total 1-minute candles generated: {len(df_1m)}")
print("First 5 candles:")
print(df_1m.head())
print("Last 5 candles:")
print(df_1m.tail())

# Save to a JSON file for replay
candles_list = []
for ts, row in df_1m.iterrows():
    candles_list.append({
        'timestamp': ts.strftime("%Y-%m-%d %H:%M:%S"),
        'open': float(row['open']),
        'high': float(row['high']),
        'low': float(row['low']),
        'close': float(row['close']),
        'volume': float(row['volume'])
    })

with open('scratch/candles_20260605.json', 'w') as f:
    json.dump(candles_list, f, indent=2)

print("Saved candles to scratch/candles_20260605.json")
