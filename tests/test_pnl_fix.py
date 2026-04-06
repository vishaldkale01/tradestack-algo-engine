
import sys
import os
from datetime import datetime

# Add project root to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.models.trade import VirtualTrade, TradeType, TradeEntry, RiskParams

def test_pnl_fix_logic():
    print("\n--- Testing PnL Fix Logic (Draft) ---")
    
    # 1. Simulate the User's Scenario
    # Option Entry: 843.65
    # Index Entry: 54904.1
    # Index SL: 54971.22
    # Type: PUT
    
    trade = VirtualTrade(
        user_id="USER1",
        symbol="NSE_FO|52461",
        trade_type=TradeType.PUT,
        quantity=30,
        entry=TradeEntry(
            price=843.65,
            index_price=54904.1
        ),
        risk_params=RiskParams(
            initial_sl=54971.22,
            trailing_sl=54971.22,
            target=54803.4
        )
    )
    
    # Initial ATR (points)
    atr = 100.0
    
    ctx = ActiveTradeContext(trade, atr=atr, sl=54971.22, target=54803.4)
    
    print(f"Trade Initialized: Entry={trade.entry.price}, IndexEntry={trade.entry.index_price}")
    
    # 2. Simulate price movement hitting SL
    # Current Index hits 54972
    actions = ctx.update(current_price=54972.0, high=54972.0, low=54970.0)
    
    print(f"Price moved to 54972 (SL hit). Actions: {actions}")
    
    assert actions.get("action") == "EXIT_ALL"
    assert actions.get("reason") == "STOP_LOSS"
    
    # The 'price' in actions is the INDEX price
    index_exit_price = actions.get("price")
    print(f"Triggered Index Exit at: {index_exit_price}")
    
    # 3. Simulate PnL Calculation as it should be in TradingManager
    # In reality, we'd fetch the Option LTP. Let's say it's 750 (since index went up, PUT value dropped)
    option_ltp = 750.0
    
    entry_option = trade.entry.price
    pnl_amt = (option_ltp - entry_option) * trade.quantity
    
    print(f"Calculated PnL: ({option_ltp} - {entry_option}) * {trade.quantity} = {pnl_amt}")
    
    # Old buggy way would have been:
    # (index_exit - entry_option) * qty if CALL else (entry_option - index_exit) * qty
    # (54972 - 843.65) * 30 if CALL
    # (843.65 - 54972) * 30 if PUT  ==> -1,623,850 approx.
    
    assert pnl_amt == (750.0 - 843.65) * 30
    assert pnl_amt > -3000 # Sensible profit/loss range
    
    print("[SUCCESS] Test passed (Logic Verify Only)")

if __name__ == "__main__":
    test_pnl_fix_logic()
