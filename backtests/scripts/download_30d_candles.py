import asyncio
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from scratch.fetch_candles import fetch_candles_for_date

async def main():
    start_date = datetime(2026, 4, 27)
    end_date = datetime(2026, 6, 12)
    
    current = start_date
    dates = []
    while current <= end_date:
        # Check if weekday (0 = Monday, ..., 4 = Friday)
        if current.weekday() < 5:
            dates.append(current.strftime("%Y-%m-%d"))
        current += timedelta(days=1)
        
    print(f"Plan to fetch {len(dates)} dates from {dates[0]} to {dates[-1]}...")
    
    results = {}
    for d in dates:
        date_clean = d.replace('-', '')
        filename = f"scratch/candles_{date_clean}.json"
        
        if os.path.exists(filename):
            print(f"  [OK] {d} already exists.")
            results[d] = True
            continue
            
        print(f"  Fetching {d}...", end="", flush=True)
        try:
            candles = await fetch_candles_for_date(d)
            if candles:
                import json
                with open(filename, 'w') as f:
                    json.dump(candles, f, indent=2)
                print(f" saved {len(candles)} candles.")
                results[d] = True
            else:
                print(" no data (holiday?).")
                results[d] = False
        except Exception as e:
            print(f" error: {e}")
            results[d] = False
            
        await asyncio.sleep(0.5)
        
    success_count = sum(1 for v in results.values() if v)
    print(f"\nCompleted! Successfully fetched {success_count} days of candle data.")

if __name__ == "__main__":
    asyncio.run(main())
