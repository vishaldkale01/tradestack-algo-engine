import sys
import os
from pprint import pprint

# Add app to path
sys.path.append(os.getcwd())

from app.utils.patterns import check_double_top_bottom, check_head_and_shoulders

def build_mock_candles(prices):
    return [{"high": p, "low": p} for p in prices]

print("--- Testing Double Top ---")
# Need 30 candles minimum to be safe (code requires at least 20, uses last 30)
# A double top has two peaks separated by a trough
base_prices = [100] * 10
# Peak 1
base_prices += [105, 110, 115, 110, 105]
# Trough
base_prices += [100, 95, 100]
# Peak 2 (Should be roughly equal to Peak 1: 115)
base_prices += [105, 110, 115, 110, 105]

candles = build_mock_candles(base_prices)
dtop, dbot = check_double_top_bottom(candles)
print(f"Prices: {base_prices}")
print(f"Is Double Top: {dtop} (Expected: True)")
print(f"Is Double Bottom: {dbot} (Expected: False)")

print("\n--- Testing Head and Shoulders ---")
# Need 50 candles minimum
base_prices = [100] * 20
# Left Shoulder (115)
base_prices += [105, 110, 115, 110, 105]
# Trough
base_prices += [100, 95]
# Head (125)
base_prices += [105, 115, 125, 115, 105]
# Trough
base_prices += [95, 100]
# Right Shoulder (115 or very close)
base_prices += [105, 110, 115, 110, 105]

# Add a few trailing candles
base_prices += [100, 95, 90]

candles = build_mock_candles(base_prices)
hstop, hsbot = check_head_and_shoulders(candles)
print(f"Prices: {base_prices}")
print(f"Is H&S Top: {hstop} (Expected: True)")
print(f"Is H&S Bottom: {hsbot} (Expected: False)")
