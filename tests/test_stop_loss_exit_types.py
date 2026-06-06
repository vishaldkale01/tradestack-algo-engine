import sys
import os
import asyncio
from datetime import datetime

# Add project root to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.models.trade import VirtualTrade, TradeType, TradeEntry, RiskParams, TradeStatus
from app.services.trade_lifecycle_manager import ActiveTradeContext

def test_stop_loss_exit_reasons():
    print("\n--- Testing Stop-Loss Exit Reasons ---")

    # Common parameters
    atr = 50.0
    initial_sl = 53950.0
    entry_index = 54000.0
    target = 54200.0

    # 1. Test standard initial stop-loss
    v_trade_1 = VirtualTrade(
        user_id="DEV0",
        symbol="NSE_FO|57722",
        trade_type=TradeType.CALL,
        quantity=30,
        entry=TradeEntry(price=100.0, index_price=entry_index),
        risk_params=RiskParams(initial_sl=initial_sl, trailing_sl=initial_sl, target=target)
    )
    ctx_1 = ActiveTradeContext(v_trade_1, atr=atr, sl=initial_sl, target=target)
    
    # Move price directly to SL
    actions_1 = ctx_1.update(current_price=53940.0, high=53940.0, low=53940.0)
    print(f"Initial SL Hit Actions: {actions_1}")
    assert actions_1.get("action") == "EXIT_ALL"
    assert actions_1.get("reason") == "STOP_LOSS"
    
    # 2. Test Break-Even SL Hit
    # For break-even logic: Move SL to Entry if not already moved and mfe >= 1.5 * ATR (1.5 * 50 = 75 points)
    # Entry is 54000. Price moves in favor to 54080 (MFE = 80 points)
    v_trade_2 = VirtualTrade(
        user_id="DEV0",
        symbol="NSE_FO|57722",
        trade_type=TradeType.CALL,
        quantity=30,
        entry=TradeEntry(price=100.0, index_price=entry_index),
        risk_params=RiskParams(initial_sl=initial_sl, trailing_sl=initial_sl, target=target)
    )
    ctx_2 = ActiveTradeContext(v_trade_2, atr=atr, sl=initial_sl, target=target)
    
    # Price goes up to 54075, triggering Break-Even
    actions_2a = ctx_2.update(current_price=54075.0, high=54075.0, low=54075.0)
    print(f"BE Trigger Actions: {actions_2a}")
    assert ctx_2.be_moved is True
    assert ctx_2.current_sl == entry_index # SL is moved to entry price
    
    # Price returns to entry price (54000), hitting the BE stop loss
    actions_2b = ctx_2.update(current_price=54000.0, high=54000.0, low=54000.0)
    print(f"BE Hit Actions: {actions_2b}")
    assert actions_2b.get("action") == "EXIT_ALL"
    assert actions_2b.get("reason") == "BREAK_EVEN"

    # 3. Test Trailing SL Hit
    # Trailing active at mfe >= 1.5 * ATR (75 points).
    # If trailing_active is True:
    #   vol_trail_sl = current_price - atr_buffer (1.5 * 50 = 75 points)
    #   new_sl = max(current_sl, vol_trail_sl)
    # Entry 54000. Move price to 54100 (mfe = 100 points, vol_trail_sl = 54100 - 75 = 54025)
    v_trade_3 = VirtualTrade(
        user_id="DEV0",
        symbol="NSE_FO|57722",
        trade_type=TradeType.CALL,
        quantity=30,
        entry=TradeEntry(price=100.0, index_price=entry_index),
        risk_params=RiskParams(initial_sl=initial_sl, trailing_sl=initial_sl, target=target)
    )
    ctx_3 = ActiveTradeContext(v_trade_3, atr=atr, sl=initial_sl, target=target)
    
    # Price moves to 54100
    actions_3a = ctx_3.update(current_price=54100.0, high=54100.0, low=54100.0)
    print(f"Trailing Update Actions: {actions_3a}")
    assert ctx_3.trailing_active is True
    assert ctx_3.current_sl == 54025.0 # Trailed SL should be 54100 - 75 = 54025
    
    # Price falls back to 54020, hitting the Trailing SL
    actions_3b = ctx_3.update(current_price=54020.0, high=54020.0, low=54020.0)
    print(f"Trailing SL Hit Actions: {actions_3b}")
    assert actions_3b.get("action") == "EXIT_ALL"
    assert actions_3b.get("reason") == "TRAILING_STOP_LOSS"

    print("[SUCCESS] All stop-loss exit reasons tests passed!")

if __name__ == "__main__":
    test_stop_loss_exit_reasons()
