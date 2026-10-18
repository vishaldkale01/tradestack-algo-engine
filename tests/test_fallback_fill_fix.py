"""
tests/test_fallback_fill_fix.py
-------------------------------
Unit tests for Task 1: Fallback-fill / fake stop-loss bug fix.

Verifies:
1. An exit with reason='STOP_LOSS' where live premium is higher than entry price (e.g. 338.0 vs 314.55)
   records the REAL exit price (338.0) and real PnL (+703.50) without being wiped out by bogus sanity checks.
2. Cached LTP is only accepted if both ltp > 0 and last_update_time is present, recording true age.
3. Placeholders in strike_metadata (missing timestamp or ltp=0) are not treated as fresh cached quotes.
4. Exhausted retries return an unknown price, never the entry premium.
"""

import unittest
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from app.models.trade import VirtualTrade, TradeType, TradeStatus, TradeEntry, RiskParams
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.services.position_manager import PositionManager
from app.utils.clock import SimulationClock, IST


class TestFallbackFillFix(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.entry_time = datetime(2026, 9, 29, 10, 0, 59)
        self.exit_time = datetime(2026, 9, 29, 10, 15, 53)
        dt_sim = datetime(2026, 9, 29, 10, 15, 53, tzinfo=IST)
        self.clock = SimulationClock(initial_recv_ts_ns=int(dt_sim.timestamp() * 1e9))

        self.trade = VirtualTrade(
            id="TEST_REPRO_54100_PE",
            user_id="U_TEST",
            symbol="NSE_FO|54100PE",
            label="54100_PE",
            trade_type=TradeType.PUT,
            quantity=30,
            status=TradeStatus.OPEN,
            created_at=self.entry_time,
        )
        self.trade.entry.price = 314.55
        self.trade.entry.time = self.entry_time
        self.trade.entry.index_price = 53863.5

        self.ctx = ActiveTradeContext(
            trade=self.trade,
            atr=25.0,
            sl=53913.5,
            target=53763.5,
            entry_order_id="ORD_ENTRY_01",
        )

        self.mock_execution_service = MagicMock()
        self.mock_execution_service.place_order = AsyncMock(return_value={"status": "success", "data": {"order_id": "EXIT_ORD_99"}})

        self.mock_market_data_service = MagicMock()
        self.mock_market_data_service.get_market_status = AsyncMock(return_value=0.0)

        self.pos_mgr = PositionManager(
            user_id="U_TEST",
            config={},
            lot_size=30,
            execution_service=self.mock_execution_service,
            market_data_service=self.mock_market_data_service,
            logger=MagicMock(),
            clock=self.clock,
        )

    async def test_01_repro_case_live_premium_gain_on_stop_loss(self):
        """
        Repro Case: 2026-09-29 54100 PE entry 314.55, exit on STOP_LOSS when real market premium is 338.0.
        Must record exit price 338.0, PnL +703.50, LIVE_LTP, ltp_age_seconds=0.0.
        """
        self.mock_market_data_service.get_market_status = AsyncMock(return_value=338.0)

        with patch("app.services.position_manager.get_database", AsyncMock()):
            with patch("app.services.position_manager.get_database", return_value=MagicMock(trades=MagicMock(update_one=AsyncMock()))):
                pnl = await self.pos_mgr.execute_full_exit(
                    active_trade=self.ctx,
                    strike_metadata={},
                    reason="STOP_LOSS",
                    ltp=53915.0,
                )

        self.assertEqual(self.trade.exit.price, 338.0, "Exit price must be real market quote (338.0), not entry price")
        self.assertEqual(self.trade.exit.reason, "STOP_LOSS")
        self.assertEqual(self.trade.exit.ltp_source, "LIVE_LTP")
        self.assertEqual(self.trade.exit.ltp_age_seconds, 0.0)
        expected_pnl = (338.0 - 314.55) * 30  # +703.50
        self.assertAlmostEqual(pnl, expected_pnl, places=2)
        self.assertAlmostEqual(self.trade.pnl.absolute, expected_pnl, places=2)

    async def test_02_cached_ltp_requires_valid_timestamp_and_computes_age(self):
        """Cached LTP is accepted with positive ltp and valid timestamp, calculating true age."""
        cached_time = datetime(2026, 9, 29, 10, 15, 52)  # 1 second before exit_time (10:15:53)
        strike_metadata = {
            "54100_PE": {
                "instrument_key": "NSE_FO|54100PE",
                "ltp": 335.0,
                "last_update_time": cached_time,
            }
        }
        self.mock_market_data_service.get_market_status = AsyncMock(return_value=0.0)

        exit_price, source, age = await self.pos_mgr.fetch_exit_ltp(self.ctx, strike_metadata)

        self.assertEqual(exit_price, 335.0)
        self.assertEqual(source, "CACHED_LTP")
        self.assertAlmostEqual(age, 1.0, places=1)

    async def test_03_placeholder_metadata_without_timestamp_does_not_mask_as_cached(self):
        """Placeholder strike metadata with ltp=0 or missing timestamp must not be used as fresh CACHED_LTP."""
        strike_metadata = {
            "54100_PE": {
                "instrument_key": "NSE_FO|54100PE",
                "ltp": 0.0,
                "last_update_time": None,
            }
        }
        self.mock_market_data_service.get_market_status = AsyncMock(return_value=0.0)

        exit_price, source, age = await self.pos_mgr.fetch_exit_ltp(self.ctx, strike_metadata)

        self.assertEqual(source, "UNAVAILABLE")
        self.assertIsNone(exit_price)
        # No valid quote exists from which to calculate quote age.
        self.assertIsNone(age)
        self.assertEqual(self.mock_market_data_service.get_market_status.await_count, 3)

    async def test_04_exhausted_retries_return_unknown_price(self):
        """When all market data fails, price and quote age remain unknown."""
        self.mock_market_data_service.get_market_status = AsyncMock(side_effect=Exception("REST API Down"))

        exit_price, source, age = await self.pos_mgr.fetch_exit_ltp(self.ctx, strike_metadata={})

        self.assertEqual(source, "UNAVAILABLE")
        self.assertIsNone(exit_price)
        self.assertIsNone(age)


if __name__ == "__main__":
    unittest.main()
