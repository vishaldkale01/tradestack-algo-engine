import sys
import os
import asyncio
from unittest.mock import MagicMock

# Add project root to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

def test_partial_exit_lots_math():
    # Simulate UserTrader partial exit logic with different quantities and lot sizes
    
    def calculate_partial_qty(trade_qty, partial_ratio, lot_size):
        raw_partial_qty = trade_qty * partial_ratio
        partial_lots = round(raw_partial_qty / lot_size)
        partial_qty = int(partial_lots * lot_size)
        return raw_partial_qty, partial_qty
        
    # Scenario A: 30 contracts (1 lot of Bank Nifty), 50% partial exit
    raw, qty = calculate_partial_qty(30, 0.5, 30)
    print(f"Scenario A: Position=30, Ratio=0.5, Lot=30 -> Raw={raw}, Round Qty={qty}")
    assert qty == 0, f"Expected 0 (no partial exit possible with 1 lot), got {qty}"

    # Scenario B: 60 contracts (2 lots of Bank Nifty), 50% partial exit
    raw, qty = calculate_partial_qty(60, 0.5, 30)
    print(f"Scenario B: Position=60, Ratio=0.5, Lot=30 -> Raw={raw}, Round Qty={qty}")
    assert qty == 30, f"Expected 30, got {qty}"

    # Scenario C: 75 contracts (1 lot of Nifty 50), 50% partial exit
    raw, qty = calculate_partial_qty(75, 0.5, 75)
    print(f"Scenario C: Position=75, Ratio=0.5, Lot=75 -> Raw={raw}, Round Qty={qty}")
    assert qty == 0, f"Expected 0, got {qty}"

    # Scenario D: 150 contracts (2 lots of Nifty 50), 50% partial exit
    raw, qty = calculate_partial_qty(150, 0.5, 75)
    print(f"Scenario D: Position=150, Ratio=0.5, Lot=75 -> Raw={raw}, Round Qty={qty}")
    assert qty == 75, f"Expected 75, got {qty}"

    print("[SUCCESS] Partial exit lot size logic verified successfully!")

if __name__ == "__main__":
    test_partial_exit_lots_math()
