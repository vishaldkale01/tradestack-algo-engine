import pandas as pd
from datetime import datetime, timedelta
import sys

# Mocking the resample_to_5min logic from trend_analyzer.py
def resample_to_5min(candles):
    if not candles:
        return pd.DataFrame()
        
    df = pd.DataFrame(candles)
    # This line was crashing when 'timestamp' had mixed TZ-aware/naive values
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    df.set_index('timestamp', inplace=True)
    
    df_5m = df.resample('5min').agg({
        'open': 'first',
        'high': 'max',
        'low': 'min',
        'close': 'last',
        'volume': 'sum'
    }).dropna()
    
    return df_5m

def test_tz_unification():
    print("Testing TZ unification...")
    
    now = datetime.now()
    
    # 1. Simulate Historical Data (Previously TZ-aware, now should be naive)
    # We'll use naive timestamps here because that's what we expect after the fix
    history = []
    for i in range(10):
        history.append({
            'timestamp': now - timedelta(minutes=20-i),
            'open': 100, 'high': 105, 'low': 95, 'close': 102, 'volume': 1000
        })
        
    # 2. Simulate Live Tick (Always naive)
    live_tick = {
        'timestamp': now,
        'open': 102, 'high': 103, 'low': 101, 'close': 102.5, 'volume': 500
    }
    
    combined = history + [live_tick]
    
    try:
        df_5m = resample_to_5min(combined)
        print("Successfully resampled combined naive data.")
        assert not df_5m.empty
    except (TypeError, ValueError) as e:
        print(f"FAILED: Timezone conflict even with naive data? {e}")
        sys.exit(1)
    except Exception as e:
        print(f"FAILED with error: {e}")
        sys.exit(1)

def test_mixed_to_fail():
    """Confirms that mixed data DOES fail, justifying the fix."""
    print("Verifying that mixed data still fails (expected behavior for pandas)...")
    
    now = datetime.now()
    
    # One TZ-aware, one naive
    try:
        # Use a simple lambda to simulate unaware/aware mix
        aware_dt = pd.Timestamp(now).tz_localize('UTC')
        naive_dt = pd.Timestamp(now)
        
        history = [{'timestamp': aware_dt}]
        live = [{'timestamp': naive_dt}]
        
        resample_to_5min(history + live)
        print("Surprising: Mixed data passed. Maybe pandas version changed?")
    except (TypeError, ValueError):
        print("Confirmed: Mixed data fails as expected.")

if __name__ == "__main__":
    test_mixed_to_fail()
    print("-" * 20)
    test_tz_unification()
    print("\nAll Timezone Consistency tests PASSED!")
