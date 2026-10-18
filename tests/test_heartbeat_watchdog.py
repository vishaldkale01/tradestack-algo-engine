import asyncio
from datetime import datetime, timedelta, time
from unittest.mock import AsyncMock, MagicMock
import pytest

from app.models.trade import VirtualTrade, TradeType, TradeStatus, TradeEntry, RiskParams, TradeExit, TradePnL
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.services.trading_manager import UserTrader
from app.utils.clock import SimulationClock, SystemClock


class TestHeartbeatWatchdog:
    """Test suite for the observational heartbeat and evaluation-gap watchdog."""

    def test_01_healthy_heartbeat_telemetry_on_active_ticks_and_evaluations(self):
        """Verify that incoming ticks and candles update telemetry and produce a HEALTHY heartbeat."""
        async def _test():
            sim_time = datetime(2026, 9, 29, 10, 0, 0)
            clock = SimulationClock(initial_time=sim_time)
            config = {"lots": 1, "PAPER_TRADING": True}
            trader = UserTrader("test_user", "mock_token", config=config, clock=clock)
            trader.logger = MagicMock()
            trader.execution_service = AsyncMock()

            # Process 1-min index tick with candle
            candle_ts = sim_time
            msg = {
                "feeds": {
                    trader.target_symbol: {
                        "ff": {
                            "marketFF": {
                                "ltpc": {"ltp": 54000.0},
                                "marketOHLC": {
                                    "ohlc": [{
                                        "interval": "I1",
                                        "open": 53950.0,
                                        "high": 54020.0,
                                        "low": 53940.0,
                                        "close": 54000.0,
                                        "ts": str(int(candle_ts.timestamp() * 1000))
                                    }]
                                }
                            }
                        }
                    }
                }
            }

            await trader._on_market_data_internal(msg)

            assert trader.ticks_count == 1
            assert trader.candles_count == 1
            assert trader.evaluations_count == 1
            assert trader.last_tick_time == sim_time
            assert trader.last_candle_time == sim_time
            assert trader.last_evaluation_time == sim_time

            # Run watchdog check immediately
            report = await trader.check_watchdog(now=sim_time + timedelta(seconds=10))
            assert report["status"] == "HEALTHY"
            assert report["gap_detected"] is False
            assert report["ticks_count"] == 1
            assert report["evaluations_count"] == 1
            assert report["tick_gap_seconds"] == 10.0

        asyncio.run(_test())

    def test_02_detect_feed_gap_during_market_hours(self):
        """Verify that when no ticks arrive for >120s during market hours, a FEED_GAP is detected."""
        async def _test():
            # Market hours: 11:00:00 IST
            sim_time = datetime(2026, 9, 29, 11, 0, 0)
            clock = SimulationClock(initial_time=sim_time)
            config = {"lots": 1, "PAPER_TRADING": True, "TICK_GAP_THRESHOLD_SEC": 120.0}
            trader = UserTrader("test_user", "mock_token", config=config, clock=clock)
            trader.logger = MagicMock()

            # Record initial tick at 11:00:00
            trader.last_tick_time = sim_time
            trader.last_candle_time = sim_time
            trader.last_evaluation_time = sim_time
            trader.ticks_count = 50

            # Advance clock by 130s (silence gap -> 11:02:10 IST)
            check_time = sim_time + timedelta(seconds=130)
            clock.set_time(check_time)

            report = await trader.check_watchdog(now=check_time)
            assert report["gap_detected"] is True
            assert report["status"] in ["FEED_GAP", "FEED_AND_EVALUATION_GAP"]
            assert report["tick_gap_seconds"] == 130.0
            assert any("No ticks for 130.0s" in detail for detail in report["gap_details"])

        asyncio.run(_test())

    def test_03_detect_evaluation_gap_when_candles_stop(self):
        """Verify that when ticks arrive without candle evaluations for >180s, an EVALUATION_GAP is detected."""
        async def _test():
            sim_time = datetime(2026, 9, 29, 11, 30, 0)
            clock = SimulationClock(initial_time=sim_time)
            config = {"lots": 1, "PAPER_TRADING": True, "EVAL_GAP_THRESHOLD_SEC": 180.0}
            trader = UserTrader("test_user", "mock_token", config=config, clock=clock)
            trader.logger = MagicMock()

            # Initial evaluation at 11:30:00
            trader.last_evaluation_time = sim_time
            # Regular ticks continue arriving at 11:33:15
            current_tick_time = sim_time + timedelta(seconds=195)
            trader.last_tick_time = current_tick_time
            trader.ticks_count = 100

            clock.set_time(current_tick_time)

            report = await trader.check_watchdog(now=current_tick_time)
            assert report["gap_detected"] is True
            assert report["status"] == "EVALUATION_GAP"
            assert report["eval_gap_seconds"] == 195.0
            assert report["tick_gap_seconds"] == 0.0
            assert any("No evaluations for 195.0s" in detail for detail in report["gap_details"])

        asyncio.run(_test())

    def test_04_watchdog_is_purely_observational_and_preserves_active_trade(self):
        """Verify that watchdog gap detection does NOT modify active trade state, cancel orders, or alter SL."""
        async def _test():
            sim_time = datetime(2026, 9, 29, 12, 0, 0)
            clock = SimulationClock(initial_time=sim_time)
            config = {"lots": 1, "PAPER_TRADING": True}
            trader = UserTrader("test_user", "mock_token", config=config, clock=clock)
            trader.logger = MagicMock()
            trader.execution_service = AsyncMock()

            # Active trade setup
            v_trade = VirtualTrade(
                user_id="test_user",
                symbol="NSE_FO|99999",
                label="54000_CE",
                trade_type=TradeType.CALL,
                quantity=30,
                mode="PAPER",
                status=TradeStatus.OPEN,
                created_at=sim_time,
                updated_at=sim_time,
                entry=TradeEntry(price=300.0, order_id="ENTRY_ORD_1", time=sim_time, index_price=54000.0),
                risk_params=RiskParams(initial_sl=250.0, trailing_sl=260.0, target=400.0),
                exit=TradeExit(),
                pnl=TradePnL()
            )
            trader.active_trade = ActiveTradeContext(
                v_trade,
                atr=50.0,
                sl=260.0,
                target=400.0,
                entry_order_id="ENTRY_ORD_1"
            )

            # Last tick was 300 seconds ago (severe gap)
            trader.last_tick_time = sim_time - timedelta(seconds=300)
            trader.last_evaluation_time = sim_time - timedelta(seconds=300)

            # Run watchdog check
            report = await trader.check_watchdog(now=sim_time)
            assert report["gap_detected"] is True

            # Assert ZERO modification to trade context
            assert trader.active_trade is not None
            assert trader.active_trade.trade.status == TradeStatus.OPEN
            assert trader.active_trade.current_sl == 260.0
            assert trader.active_trade.entry_price == 300.0
            trader.execution_service.cancel_order.assert_not_called()
            trader.execution_service.place_order.assert_not_called()

        asyncio.run(_test())

    def test_05_watchdog_skips_gap_alerts_outside_market_hours(self):
        """Verify that watchdog does not flag gaps when current time is outside 09:15-15:30 IST."""
        async def _test():
            # Before market open: 08:30:00 IST
            pre_market_time = datetime(2026, 9, 29, 8, 30, 0)
            clock = SimulationClock(initial_time=pre_market_time)
            config = {"lots": 1, "PAPER_TRADING": True}
            trader = UserTrader("test_user", "mock_token", config=config, clock=clock)
            trader.logger = MagicMock()

            report = await trader.check_watchdog(now=pre_market_time)
            assert report["is_market_hours"] is False
            assert report["gap_detected"] is False
            assert report["status"] == "HEALTHY"

        asyncio.run(_test())
