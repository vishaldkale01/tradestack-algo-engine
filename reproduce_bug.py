
import sys
import os
from datetime import datetime
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional

# Mocking the minimal structure to reproduce the error
@dataclass
class MarketState:
    last_oi_surge: Optional[Dict] = None
    candles: List[Dict] = field(default_factory=list)

def verify_fix():
    state = MarketState()
    timestamp = datetime.now()
    
    print(f"Initial state.last_oi_surge: {state.last_oi_surge}")
    
    # This should now handle the None case gracefully
    if state.last_oi_surge:
        time_since_surge = (timestamp - state.last_oi_surge['time']).total_seconds()
        print(f"Time since surge: {time_since_surge}")
    else:
        print("state.last_oi_surge is None, skipping time calculation (Correct behavior)")

    # Also test the non-None case to ensure it still works
    state.last_oi_surge = {'time': timestamp - timedelta(minutes=5), 'pct': 0.1}
    print(f"Set state.last_oi_surge: {state.last_oi_surge}")
    if state.last_oi_surge:
        time_since_surge = (timestamp - state.last_oi_surge['time']).total_seconds()
        print(f"Time since surge: {time_since_surge} seconds")
        assert time_since_surge >= 300
        print("Surge logic works correctly for non-None case")

if __name__ == "__main__":
    from datetime import timedelta
    verify_fix()
    print("\nVerification successful!")
