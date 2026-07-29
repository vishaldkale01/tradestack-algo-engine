import json
import sys
from datetime import datetime
from app.services.trend_analyzer import TrendAnalyzer

# Support UTF-8 console output
sys.stdout.reconfigure(encoding='utf-8')

# Load June 5th candles
with open('scratch/candles_20260605.json', 'r') as f:
    candles = json.load(f)

print(f"Loaded {len(candles)} candles.")

analyzer = TrendAnalyzer("verification_user")
symbol = "NSE_INDEX|Nifty Bank"

# Update CPR and PCR to match context if needed, but in backtester they were defaults.
# Let's process each candle
for candle in candles:
    # Convert timestamp string to datetime object
    candle_copy = candle.copy()
    candle_copy['timestamp'] = datetime.strptime(candle['timestamp'], "%Y-%m-%d %H:%M:%S")
    
    res = analyzer.process_tick(symbol, candle_copy, is_index=True)
    if res and res.get('signal') in ['BUY_CALL', 'BUY_PUT']:
        print(f"\n[SIGNAL] {candle['timestamp']} | {res['signal']} ({res['setup']}) | Price: {res['entry_price']:.2f}")
        print(f"  SL: {res['stop_loss']:.2f} | Target: {res['target']:.2f} | Confidence Score: {res['confidence']}")
