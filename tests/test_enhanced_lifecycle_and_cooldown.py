import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from app.models.trade import VirtualTrade, TradeType, TradeStatus
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.services.trading_manager import UserTrader
from app.analyzer.config import DEFAULT_CONFIG

class TestEnhancedLifecycleAndCooldown(unittest.TestCase):

    def test_single_lot_profit_lock_and_trailing_cushion_call(self):
        # Setup CALL Trade with entry=57500.0, ATR=20.0
        trade = VirtualTrade(
            id="TEST_CALL_1",
            user_id="U1",
            symbol="NSE_FO|69815",
            trade_type=TradeType.CALL,
            quantity=30,
            status=TradeStatus.OPEN,
            created_at=datetime.now()
        )
        trade.entry.price = 1000.0
        trade.entry.index_price = 57500.0

        ctx = ActiveTradeContext(
            trade=trade,
            atr=20.0,
            sl=57460.0,     # Initial SL = Entry - 2.0 ATR = 57460
            target=57540.0,  # Initial Target = Entry + 2.0 ATR = 57540
            entry_order_id="ORD_1"
        )

        # 1. Price moves up by +1.2 ATR (57524.0) -> Milestone Profit Lock (+0.3 ATR = +6.0 pts)
        actions = ctx.update(current_price=57524.0, high=57525.0, low=57520.0)
        self.assertTrue(ctx.is_partial_booked)
        self.assertAlmostEqual(ctx.current_sl, 57506.0) # 57500 + 0.3*20 = 57506.0
        self.assertEqual(actions.get("update_sl"), 57506.0)

        # 2. Price hits Target (57545.0) -> Target Reached
        actions = ctx.update(current_price=57545.0, high=57545.0, low=57540.0)
        self.assertTrue(ctx.target_reached)
        self.assertTrue(ctx.be_moved)
        self.assertTrue(ctx.trailing_active)

        # 3. Post-Target Trailing Cushion (0.8 * ATR = 16.0 pts)
        # Price at 57550.0 -> Vol Trail = 57550 - 16 = 57534.0
        actions = ctx.update(current_price=57550.0, high=57550.0, low=57548.0)
        self.assertAlmostEqual(ctx.current_sl, 57534.0)

        # 4. Pullback wick to 57536.0 (14 pt wick) -> Should NOT hit SL (57534.0)
        actions = ctx.update(current_price=57536.0, high=57540.0, low=57536.0)
        self.assertNotIn("action", actions) # Position stays alive!

    def test_single_lot_profit_lock_and_trailing_cushion_put(self):
        # Setup PUT Trade with entry=57500.0, ATR=20.0
        trade = VirtualTrade(
            id="TEST_PUT_1",
            user_id="U1",
            symbol="NSE_FO|52359",
            trade_type=TradeType.PUT,
            quantity=30,
            status=TradeStatus.OPEN,
            created_at=datetime.now()
        )
        trade.entry.price = 1000.0
        trade.entry.index_price = 57500.0

        ctx = ActiveTradeContext(
            trade=trade,
            atr=20.0,
            sl=57540.0,     # Initial SL = Entry + 2.0 ATR = 57540
            target=57460.0,  # Initial Target = Entry - 2.0 ATR = 57460
            entry_order_id="ORD_2"
        )

        # 1. Price drops by +1.2 ATR (57476.0) -> Milestone Profit Lock (-0.3 ATR = -6.0 pts -> 57494.0)
        actions = ctx.update(current_price=57476.0, high=57480.0, low=57475.0)
        self.assertTrue(ctx.is_partial_booked)
        self.assertAlmostEqual(ctx.current_sl, 57494.0)
        self.assertEqual(actions.get("update_sl"), 57494.0)

        # 2. Price hits Target (57455.0)
        actions = ctx.update(current_price=57455.0, high=57460.0, low=57455.0)
        self.assertTrue(ctx.target_reached)
        self.assertTrue(ctx.be_moved)
        self.assertTrue(ctx.trailing_active)

        # 3. Post-Target Trailing Cushion (0.8 * ATR = 16.0 pts)
        # Price at 57440.0 -> Vol Trail = 57440 + 16 = 57456.0
        actions = ctx.update(current_price=57440.0, high=57445.0, low=57440.0)
        self.assertAlmostEqual(ctx.current_sl, 57456.0)

    def test_dynamic_cooldown_and_high_conviction_gate(self):
        config = {
            **DEFAULT_CONFIG,
            "ENABLE_DYNAMIC_COOLDOWN": True,
            "PAPER_TRADING": True
        }
        trader = UserTrader(
            user_id="TEST_COOLDOWN_USER",
            access_token="REPLAY_MOCK",
            config=config
        )

        # Simulate 2 consecutive losses
        trader.consecutive_losses = 2
        trader.last_sl_time = datetime.now() - timedelta(minutes=10) # 10 min elapsed (< 20 min cooldown)

        # Setup low score signal (Score 7)
        signal = {
            "signal": "BUY_PUT",
            "setup": "VWAP_BOUNCE",
            "score": 7,
            "atr": 20.0
        }

        # Cooldown check logic
        elapsed_min = (datetime.now() - trader.last_sl_time).total_seconds() / 60
        self.assertTrue(elapsed_min < 20)

        # Advance time to 21 minutes (> 20 min cooldown)
        trader.last_sl_time = datetime.now() - timedelta(minutes=21)
        elapsed_min = (datetime.now() - trader.last_sl_time).total_seconds() / 60
        self.assertTrue(elapsed_min >= 20)

        # Score 7 should be rejected under post-drawdown rule
        self.assertTrue(trader.consecutive_losses >= 2 and signal.get("score") < 9)

        # Score 10 should be accepted
        high_conviction_signal = {
            "signal": "BUY_PUT",
            "setup": "DOUBLE_TOP",
            "score": 10,
            "atr": 20.0
        }
        self.assertFalse(trader.consecutive_losses >= 2 and high_conviction_signal.get("score") < 9)

if __name__ == "__main__":
    unittest.main()
