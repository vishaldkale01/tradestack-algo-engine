import asyncio
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock, MagicMock
import sys
import os

# Add project root to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
sys.stdout.reconfigure(encoding='utf-8')

from app.services.trend_analyzer import TrendAnalyzer
from app.services.trading_manager import UserTrader
from app.models.trade import VirtualTrade, TradeType, TradeStatus, TradeEntry, RiskParams, TradeExit, TradePnL

def test_analyzer_late_entry():
    print("--- 1. Testing TrendAnalyzer entry cutoff at 15:15 IST ---")
    analyzer = TrendAnalyzer("test_user")

    # 15:16 IST in UTC is 09:46:00 UTC
    utc_dt = datetime(2026, 6, 15, 9, 46, 0, tzinfo=timezone.utc)
    ist_dt = utc_dt.astimezone(ZoneInfo("Asia/Kolkata"))
    print(f"Candle Time: {utc_dt.strftime('%H:%M:%S UTC')} -> {ist_dt.strftime('%H:%M:%S %Z')}")

    # Verify _is_time_valid returns False
    is_valid = analyzer._is_time_valid(utc_dt)
    print(f"Time validation check: {is_valid}")
    assert not is_valid, "Time validation should fail after 15:15 IST"
    print("[PASS] TrendAnalyzer successfully blocked signal generation after 15:15 IST.")
    print()

def test_trader_force_exit_and_cancel():
    async def _test():
        print("--- 2. Testing UserTrader force exit & cancellation at 15:20 IST ---")

        # Initialize trader with mock services
        config = {"lots": 1, "PAPER_TRADING": True}
        trader = UserTrader(user_id="test_user_123", access_token="mock_token", config=config)
        trader.execution_service = AsyncMock()
        trader.market_data_service = AsyncMock()
        trader.logger = MagicMock()

        # Create active trade mock
        v_trade = VirtualTrade(
            user_id="test_user_123",
            symbol="NSE_FO|75634",
            label="56800_CE",
            trade_type=TradeType.CALL,
            quantity=30,
            mode="PAPER",
            status=TradeStatus.SUBMITTED,
            entry=TradeEntry(price=100.0, order_id="PAPER_1", time=datetime.now(), index_price=57000.0),
            risk_params=RiskParams(initial_sl=90.0, trailing_sl=90.0, target=120.0),
            exit=TradeExit(),
            pnl=TradePnL()
        )

        from app.services.trade_lifecycle_manager import ActiveTradeContext
        trader.active_trade = ActiveTradeContext(
            v_trade,
            atr=20.0,
            sl=90.0,
            target=120.0,
            entry_order_id="PAPER_1"
        )

        # Candle at 15:21 IST (09:51:00 UTC)
        candle = {
            'timestamp': datetime(2026, 6, 15, 9, 51, 0, tzinfo=timezone.utc),
            'open': 57100.0,
            'high': 57150.0,
            'low': 57080.0,
            'close': 57120.0,
            'volume': 1000
        }

        from app.utils.clock import SimulationClock
        trader.clock = SimulationClock(initial_time=candle['timestamp'])

        # Mock cancel_order to return True
        trader.execution_service.cancel_order.return_value = True
        trader.execution_service.place_order.return_value = {"status": "success", "data": {"order_id": "PAPER_EXIT_1"}}

        # Stub internal methods or patch database calls
        async def mock_get_database():
            db = MagicMock()
            db.trades.update_one = AsyncMock()
            return db

        import app.services.trading_manager
        original_get_db = app.services.trading_manager.get_database
        app.services.trading_manager.get_database = mock_get_database

        try:
            # Run tick containing 15:21 IST candle
            message = {
                "feeds": {
                    trader.target_symbol: {
                        "ff": {
                            "marketFF": {
                                "ltpc": {"ltp": 57120.0},
                                "marketOHLC": {
                                    "ohlc": [{
                                        "interval": "I1",
                                        "open": 57100.0,
                                        "high": 57150.0,
                                        "low": 57080.0,
                                        "close": 57120.0,
                                        "ts": str(int(candle['timestamp'].timestamp() * 1000))
                                    }]
                                }
                            }
                        }
                    }
                }
            }

            await trader._on_market_data_internal(message)

            # Verify cancel_order was called
            trader.execution_service.cancel_order.assert_called_once_with("PAPER_1")
            # Verify place_order was called to exit (since the trade had active trade context)
            trader.execution_service.place_order.assert_called_once()
            print("[PASS] UserTrader successfully cancelled the pending order and placed a force close exit order.")

        finally:
            app.services.trading_manager.get_database = original_get_db
        print()

    asyncio.run(_test())

def test_eod_audit_at_1530():
    async def _test():
        print("--- 3. Testing EOD Audit at 15:30 IST ---")
        config = {"lots": 1, "PAPER_TRADING": True}
        trader = UserTrader(user_id="test_user_123", access_token="mock_token", config=config)
        trader.logger = MagicMock()

        # 15:31 IST (10:01:00 UTC)
        candle_time = datetime(2026, 6, 15, 10, 1, 0, tzinfo=timezone.utc)

        from app.utils.clock import SimulationClock
        trader.clock = SimulationClock(initial_time=candle_time)

        # Stub get_database and db query
        db_mock = MagicMock()
        cursor_mock = AsyncMock()
        cursor_mock.to_list.return_value = [] # Zero active trades returned
        db_mock.trades.find.return_value = cursor_mock

        async def mock_get_database():
            return db_mock

        import app.services.trading_manager
        original_get_db = app.services.trading_manager.get_database
        app.services.trading_manager.get_database = mock_get_database

        try:
            message = {
                "feeds": {
                    trader.target_symbol: {
                        "ff": {
                            "marketFF": {
                                "ltpc": {"ltp": 57120.0},
                                "marketOHLC": {
                                    "ohlc": [{
                                        "interval": "I1",
                                        "open": 57100.0,
                                        "high": 57150.0,
                                        "low": 57080.0,
                                        "close": 57120.0,
                                        "ts": str(int(candle_time.timestamp() * 1000))
                                    }]
                                }
                            }
                        }
                    }
                }
            }

            await trader._on_market_data_internal(message)

            # Verify db query was executed for unclosed trades
            db_mock.trades.find.assert_called_once()
            print("[PASS] UserTrader successfully executed EOD audit at 15:30 IST.")
        finally:
            app.services.trading_manager.get_database = original_get_db

    asyncio.run(_test())

if __name__ == "__main__":
    test_analyzer_late_entry()
    test_trader_force_exit_and_cancel()
    test_eod_audit_at_1530()
