"""
tests/test_trade_lifecycle_persistence.py
-----------------------------------------
Unit tests for Task 2: Trade status, timestamps, and trailing SL persistence.

Verifies:
1. Trade status is OPEN while live and transitions to CLOSED upon exit (never stuck at SUBMITTED).
2. updated_at changes on every state transition (entry -> trailing SL update -> exit).
3. Every trailing SL update is persisted to the database and reflected in trade.risk_params.trailing_sl.
"""

import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from app.models.trade import VirtualTrade, TradeType, TradeStatus, TradeEntry, RiskParams
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.services.position_manager import PositionManager
from app.services.trading_manager import UserTrader
from app.utils.clock import SimulationClock, IST


class TestTradeLifecyclePersistence(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.entry_time = datetime(2026, 9, 29, 10, 0, 0)
        dt_sim = datetime(2026, 9, 29, 10, 0, 0, tzinfo=IST)
        self.start_ns = int(dt_sim.timestamp() * 1e9)
        self.clock = SimulationClock(initial_recv_ts_ns=self.start_ns)

        self.mock_execution_service = MagicMock()
        self.mock_execution_service.place_order = AsyncMock(
            return_value={"status": "success", "data": {"order_id": "ORD_123"}}
        )

        self.mock_market_data_service = MagicMock()
        self.mock_market_data_service.get_market_status = AsyncMock(return_value=320.0)

        self.mock_db = MagicMock()
        self.mock_db.trades = MagicMock()
        self.mock_db.trades.insert_one = AsyncMock()
        self.mock_db.trades.update_one = AsyncMock()

    async def test_01_trade_creation_sets_status_open_and_initial_timestamps(self):
        """Trade created via PositionManager must have status=OPEN and matching created_at/updated_at."""
        pos_mgr = PositionManager(
            user_id="U_TEST",
            config={"PAPER_TRADING": True},
            lot_size=30,
            execution_service=self.mock_execution_service,
            market_data_service=self.mock_market_data_service,
            logger=MagicMock(),
            clock=self.clock,
        )

        signal = {
            "signal": "BUY_CALL",
            "signal_id": "SIG_001",
            "entry_price": 53800.0,
            "stop_loss": 53750.0,
            "target": 53900.0,
            "atr": 25.0,
            "timestamp": self.entry_time,
        }

        with patch("app.services.position_manager.get_database", AsyncMock(return_value=self.mock_db)):
            active_trade, order_id = await pos_mgr.place_entry(
                instrument_key="NSE_FO|54000CE",
                qty=30,
                option_ltp=300.0,
                signal=signal,
                strike_label="54000_CE",
                strike_key="54000_CE",
            )

        self.assertIsNotNone(active_trade)
        self.assertEqual(active_trade.trade.status, TradeStatus.OPEN, "Position must be OPEN when live")
        self.assertEqual(active_trade.trade.created_at, self.entry_time)
        self.assertEqual(active_trade.trade.updated_at, self.entry_time)
        self.assertEqual(active_trade.trade.risk_params.initial_sl, 53750.0)
        self.assertEqual(active_trade.trade.risk_params.trailing_sl, 53750.0)
        self.mock_db.trades.update_one.assert_called_once()
        call = self.mock_db.trades.update_one.call_args
        self.assertNotIn("$setOnInsert", call.args[1])
        self.assertNotIn("_id", call.args[1]["$set"])

    async def test_02_trailing_sl_update_persists_to_db_and_updates_timestamp(self):
        """Trailing SL movement must update risk_params.trailing_sl, updated_at, and persist to DB."""
        pos_mgr = PositionManager(
            user_id="U_TEST",
            config={"PAPER_TRADING": True},
            lot_size=30,
            execution_service=self.mock_execution_service,
            market_data_service=self.mock_market_data_service,
            logger=MagicMock(),
            clock=self.clock,
        )

        trade = VirtualTrade(
            id="TRADE_TRAIL_TEST",
            user_id="U_TEST",
            symbol="NSE_FO|54000CE",
            trade_type=TradeType.CALL,
            quantity=30,
            status=TradeStatus.OPEN,
            created_at=self.entry_time,
            updated_at=self.entry_time,
        )
        trade.risk_params.initial_sl = 53750.0
        trade.risk_params.trailing_sl = 53750.0

        ctx = ActiveTradeContext(trade, atr=25.0, sl=53750.0, target=53900.0)

        # Advance virtual clock by 3 minutes (10:03:00)
        self.clock.set_from_recv_ts(self.start_ns + int(180 * 1e9))
        time_1003 = self.clock.now()

        with patch("app.services.position_manager.get_database", AsyncMock(return_value=self.mock_db)):
            await pos_mgr.update_trailing_sl(ctx, 53780.0)

        self.assertEqual(trade.risk_params.trailing_sl, 53780.0)
        self.assertEqual(trade.updated_at, time_1003)
        self.assertGreater(trade.updated_at, trade.created_at)

        self.mock_db.trades.update_one.assert_called_once_with(
            {"id": "TRADE_TRAIL_TEST"},
            {"$set": {
                "risk_params.trailing_sl": 53780.0,
                "updated_at": time_1003,
            }},
        )

    async def test_03_trade_exit_sets_status_closed_and_final_updated_at(self):
        """Trade exit must set status=CLOSED, updated_at=exit_time, and persist final model to DB."""
        pos_mgr = PositionManager(
            user_id="U_TEST",
            config={"PAPER_TRADING": True},
            lot_size=30,
            execution_service=self.mock_execution_service,
            market_data_service=self.mock_market_data_service,
            logger=MagicMock(),
            clock=self.clock,
        )

        trade = VirtualTrade(
            id="TRADE_EXIT_TEST",
            user_id="U_TEST",
            symbol="NSE_FO|54000CE",
            trade_type=TradeType.CALL,
            quantity=30,
            status=TradeStatus.OPEN,
            created_at=self.entry_time,
            updated_at=self.entry_time,
        )
        trade.entry.price = 300.0
        trade.entry.time = self.entry_time
        trade.entry.index_price = 53800.0
        trade.risk_params.initial_sl = 53750.0
        trade.risk_params.trailing_sl = 53780.0

        ctx = ActiveTradeContext(trade, atr=25.0, sl=53780.0, target=53900.0)

        # Advance virtual clock by 10 minutes (10:10:00)
        self.clock.set_from_recv_ts(self.start_ns + int(600 * 1e9))
        exit_time = self.clock.now()

        with patch("app.services.position_manager.get_database", AsyncMock(return_value=self.mock_db)):
            await pos_mgr.execute_full_exit(
                active_trade=ctx,
                strike_metadata={},
                reason="TRAILING_STOP_LOSS",
                ltp=53775.0,
            )

        self.assertEqual(trade.status, TradeStatus.CLOSED)
        self.assertEqual(trade.exit.time, exit_time)
        self.assertEqual(trade.updated_at, exit_time)
        self.assertEqual(trade.exit.reason, "TRAILING_STOP_LOSS")
        self.assertEqual(trade.risk_params.trailing_sl, 53780.0)
        self.mock_db.trades.update_one.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class TestSubmittedLiveEntryStatus(unittest.IsolatedAsyncioTestCase):
    async def test_live_order_acknowledgement_is_not_marked_filled(self):
        manager=PositionManager(user_id='U',config={'PAPER_TRADING':False},lot_size=30,
            execution_service=MagicMock(place_order=AsyncMock(return_value={'status':'success','data':{'order_id':'LIVE_1'}})),
            market_data_service=MagicMock(),logger=MagicMock(),clock=SimulationClock(initial_time=datetime(2026,9,29,10)))
        db=MagicMock();db.trades.update_one=AsyncMock()
        signal={'signal':'BUY_CALL','signal_id':'S','entry_price':100,'stop_loss':90,'target':120,
                'atr':5,'timestamp':datetime(2026,9,29,10)}
        with patch('app.services.position_manager.get_database',AsyncMock(return_value=db)):
            active,order=await manager.place_entry('NSE_FO|X',30,10,signal,'100_CE','X')
        assert order=='LIVE_1' and active.trade.status==TradeStatus.SUBMITTED

    async def test_unaccepted_entry_order_does_not_create_trade(self):
        manager=PositionManager(user_id='U',config={'PAPER_TRADING':False},lot_size=30,
            execution_service=MagicMock(place_order=AsyncMock(return_value={'status':'pending'})),
            market_data_service=MagicMock(),logger=MagicMock(),clock=SimulationClock(initial_time=datetime(2026,9,29,10)))
        with patch('app.services.position_manager.get_database',AsyncMock()) as get_db:
            active,order=await manager.place_entry('NSE_FO|X',30,10,{'signal':'BUY_CALL'},'100_CE','X')
        assert active is None and order is None and not get_db.await_count
