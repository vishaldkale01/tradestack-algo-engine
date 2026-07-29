import re
from datetime import datetime
import pandas as pd
import numpy as np
import json
import sys

# Support UTF-8 console output
sys.stdout.reconfigure(encoding='utf-8')

log_path = 'logs/trading_2026-06-12.log'
ticks = []

# Regex to match: [2026-06-12 09:15:11.707] [Trader   ] [DEBUG    ] 🐛 Received Index Tick: NSE_INDEX|Nifty Bank @ 55905.70
pattern = re.compile(r'\[([\d\-]+\s[\d\:]+)\.\d+\]\s+\[Trader\s+\]\s+\[DEBUG\s+\]\s+.*Received Index Tick: NSE_INDEX\|Nifty Bank @ ([\d\.]+)')

print("Parsing today's log file for Bank Nifty ticks...")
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

print(f"Total ticks found today: {len(ticks)}")

if not ticks:
    sys.exit("No ticks found in today's log!")

# Convert to DataFrame
df = pd.DataFrame(ticks)
df.set_index('timestamp', inplace=True)

# Resample to 1-minute candles
print("Resampling ticks to 1-minute candles...")
df_1m = df['price'].resample('1min').ohlc()
df_1m.dropna(inplace=True)

total_candles = len(df_1m)
print(f"Total 1-minute candles generated: {total_candles}")

# Overall Stats
day_open = df_1m.iloc[0]['open']
day_close = df_1m.iloc[-1]['close']
day_high = df_1m['high'].max()
day_low = df_1m['low'].min()
total_range = day_high - day_low

print(f"\n=== Bank Nifty Price Action Stats for 2026-06-12 ===")
print(f"Day Open:  {day_open:.2f}")
print(f"Day High:  {day_high:.2f} (at {df_1m['high'].idxmax()})")
print(f"Day Low:   {day_low:.2f} (at {df_1m['low'].idxmin()})")
print(f"Day Close: {day_close:.2f}")
print(f"Total Range: {total_range:.2f} points ({(total_range/day_open)*100:.2f}%)")
print(f"Net Change (Close - Open): {day_close - day_open:.2f} points")

# Let's inspect the market trend at different phases
# Morning phase: 09:15 to 10:30
morn_df = df_1m.between_time('09:15', '10:30')
# Mid-day phase: 10:30 to 13:30
mid_df = df_1m.between_time('10:30', '13:30')
# Afternoon phase: 13:30 to 15:30
aft_df = df_1m.between_time('13:30', '15:30')

print(f"\n--- Morning Phase (09:15 - 10:30) ---")
if not morn_df.empty:
    print(f"Open: {morn_df.iloc[0]['open']:.2f} | Close: {morn_df.iloc[-1]['close']:.2f} | High: {morn_df['high'].max():.2f} | Low: {morn_df['low'].min():.2f}")
    print(f"Trend: {'BULLISH' if morn_df.iloc[-1]['close'] > morn_df.iloc[0]['open'] else 'BEARISH'} (Diff: {morn_df.iloc[-1]['close'] - morn_df.iloc[0]['open']:.2f})")

print(f"\n--- Mid-Day Phase (10:30 - 13:30) ---")
if not mid_df.empty:
    print(f"Open: {mid_df.iloc[0]['open']:.2f} | Close: {mid_df.iloc[-1]['close']:.2f} | High: {mid_df['high'].max():.2f} | Low: {mid_df['low'].min():.2f}")
    print(f"Trend: {'BULLISH' if mid_df.iloc[-1]['close'] > mid_df.iloc[0]['open'] else 'BEARISH'} (Diff: {mid_df.iloc[-1]['close'] - mid_df.iloc[0]['open']:.2f})")

print(f"\n--- Afternoon Phase (13:30 - 15:30) ---")
if not aft_df.empty:
    print(f"Open: {aft_df.iloc[0]['open']:.2f} | Close: {aft_df.iloc[-1]['close']:.2f} | High: {aft_df['high'].max():.2f} | Low: {aft_df['low'].min():.2f}")
    print(f"Trend: {'BULLISH' if aft_df.iloc[-1]['close'] > aft_df.iloc[0]['open'] else 'BEARISH'} (Diff: {aft_df.iloc[-1]['close'] - aft_df.iloc[0]['open']:.2f})")

# Check the first hour trend in detail since our trades occurred then
print("\n--- Minute-by-Minute Details (09:15 - 10:15) ---")
first_hour = df_1m.between_time('09:15', '10:15')
for idx, r in first_hour.iterrows():
    print(f"Time: {idx.strftime('%H:%M:%S')} | O: {r['open']:.2f} | H: {r['high']:.2f} | L: {r['low']:.2f} | C: {r['close']:.2f}")
