import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
import numpy as np
import pandas as pd
import pytest

from app.analyzer.trend_analyzer import TrendAnalyzer
from app.models.trade import VirtualTrade, TradeType, TradeStatus, TradeEntry, RiskParams, TradeExit, TradePnL
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.services.trading_manager import UserTrader
from app.services.option_chain_manager import OptionChainManager
from app.utils.clock import SimulationClock, SystemClock
from app.utils.timezone import to_ist


def _generate_candles(count: int, start_price: float = 50000.0, start_time: datetime = None) -> list:
    """Generate a series of realistic 1-minute OHLCV candles."""
    if start_time is None:
        start_time = datetime(2026, 9, 29, 9, 15, 0)

    candles = []
    price = start_price
    for i in range(count):
        ts = start_time + timedelta(minutes=i)
        drift = (i % 5 - 2) * 10.0 + 5.0
        open_p = price
        close_p = price + drift
        high_p = max(open_p, close_p) + 15.0
        low_p = min(open_p, close_p) - 15.0
        vol = 1000.0 + (i * 20.0)

        candles.append({
            'timestamp': ts,
            'open': open_p,
            'high': high_p,
            'low': low_p,
            'close': close_p,
            'volume': vol
        })
        price = close_p
    return candles


class TestIndicatorFreshness:
    """Test suite for indicator computation freshness, continuous updates, and staleness detection."""

    def test_01_indicators_update_continuously_during_active_trade(self):
        """Verify that indicators advance and update across candles even while an active trade is open."""
        async def _test():
            config = {"lots": 1, "PAPER_TRADING": True}
            sim_clock = SimulationClock(initial_time=datetime(2026, 9, 29, 10, 0, 0))
            trader = UserTrader(user_id="test_freshness_user", access_token="mock_token", config=config, clock=sim_clock)
            trader.execution_service = AsyncMock()
            trader.market_data_service = AsyncMock()
            trader.logger = MagicMock()

            # Generate 60 warmup candles
            candles = _generate_candles(60, start_price=53000.0, start_time=datetime(2026, 9, 29, 9, 15, 0))
            state = trader.analyzer._get_state(trader.target_symbol)
            state.candles = candles.copy()

            # Process candle 59 to establish baseline indicators
            last_c = candles[-1]
            trader.analyzer.process_tick(trader.target_symbol, last_c, is_index=True)
            baseline_ind = dict(state.last_indicators)
            assert baseline_ind, "Indicators should be populated after warmup"
            assert baseline_ind["timestamp"] == last_c["timestamp"]

            # Simulate opening an active trade
            now_ts = sim_clock.now()
            v_trade = VirtualTrade(
                user_id="test_freshness_user",
                symbol="NSE_FO|12345",
                label="53000_CE",
                trade_type=TradeType.CALL,
                quantity=30,
                mode="PAPER",
                status=TradeStatus.OPEN,
                created_at=now_ts,
                updated_at=now_ts,
                entry=TradeEntry(price=250.0, order_id="ENTRY_1", time=now_ts, index_price=53000.0),
                risk_params=RiskParams(initial_sl=200.0, trailing_sl=200.0, target=350.0),
                exit=TradeExit(),
                pnl=TradePnL()
            )
            trader.active_trade = ActiveTradeContext(
                v_trade,
                atr=50.0,
                sl=200.0,
                target=350.0,
                entry_order_id="ENTRY_1"
            )

            # Feed next 5 candles through trader._on_market_data_internal while trade remains active
            prev_ema9 = baseline_ind["ema9"]
            prev_ts = baseline_ind["timestamp"]

            for i in range(1, 6):
                next_ts = last_c["timestamp"] + timedelta(minutes=i)
                sim_clock.set_time(next_ts)

                # New candle with distinct price movement
                new_c = {
                    'timestamp': next_ts,
                    'open': 53000.0 + (i * 30.0),
                    'high': 53000.0 + (i * 30.0) + 20.0,
                    'low': 53000.0 + (i * 30.0) - 10.0,
                    'close': 53000.0 + (i * 30.0) + 15.0,
                    'volume': 1500.0
                }

                msg = {
                    "feeds": {
                        trader.target_symbol: {
                            "ff": {
                                "marketFF": {
                                    "ltpc": {"ltp": new_c["close"]},
                                    "marketOHLC": {
                                        "ohlc": [{
                                            "interval": "I1",
                                            "open": new_c["open"],
                                            "high": new_c["high"],
                                            "low": new_c["low"],
                                            "close": new_c["close"],
                                            "ts": str(int(to_ist(next_ts).timestamp() * 1000))
                                        }]
                                    }
                                }
                            }
                        }
                    }
                }

                await trader._on_market_data_internal(msg)

                # Indicators MUST have updated on every candle
                current_ind = state.last_indicators
                assert current_ind["timestamp"] == next_ts, f"Indicator timestamp {current_ind['timestamp']} must match candle {next_ts}"
                assert current_ind["ema9"] != prev_ema9, f"EMA9 must change across candles (was {prev_ema9}, now {current_ind['ema9']})"

                prev_ema9 = current_ind["ema9"]
                prev_ts = current_ind["timestamp"]

        asyncio.run(_test())

    def test_02_indicators_update_even_when_signal_gated_or_out_of_time(self):
        """Verify that indicator calculations run and state.last_indicators updates even outside trading hours or on duplicate signals."""
        analyzer = TrendAnalyzer("test_analyzer_user")
        state = analyzer._get_state("NSE_INDEX|Nifty Bank")

        # 60 candles in early morning before valid trading time (e.g. 09:00 - 09:14 IST)
        early_start = datetime(2026, 9, 29, 9, 0, 0)
        early_candles = _generate_candles(60, start_price=53000.0, start_time=early_start)
        state.candles = early_candles[:-1]

        last_c = early_candles[-1] # timestamp 09:59 early candle
        sig = analyzer.process_tick("NSE_INDEX|Nifty Bank", last_c, is_index=True)

        # Signal might be empty due to time filters or setup gating, but indicators MUST be calculated and fresh
        assert state.last_indicators, "state.last_indicators must be populated"
        assert state.last_indicators["timestamp"] == last_c["timestamp"]
        assert state.last_indicators["ema9"] > 0
        assert state.last_indicators["adx"] >= 0
        assert state.last_indicators["atr"] > 0
        assert state.last_indicators["vwap"] > 0

    def test_03_snapshot_records_freshness_age_and_staleness_flag(self):
        """Verify that option chain snapshots record indicators_age_seconds and correctly set indicators_stale."""
        async def _test():
            sim_clock = SimulationClock(initial_time=datetime(2026, 9, 29, 10, 30, 0))
            config = {"lots": 1, "PAPER_TRADING": True}
            trader = UserTrader(user_id="test_snap_user", access_token="mock_token", config=config, clock=sim_clock)
            trader.logger = MagicMock()
            trader.market_data_service = AsyncMock()
            trader.market_data_service.get_market_status = AsyncMock(return_value=53500.0)
            trader.market_data_service.normalize_instrument_key = lambda k: k
            trader.market_data_service.get_next_expiry = AsyncMock(return_value="2026-10-01")
            trader.market_data_service.fetch_option_chain = AsyncMock(return_value=[])
            trader.market_data_service.extract_target_strikes = MagicMock(return_value=(["NSE_FO|53500CE"], {"pcr": 1.0, "strikes": {}}))

            # Setup analyzer state with fresh indicators at 10:29:00 (age = 60s)
            state = trader.analyzer._get_state(trader.target_symbol)
            state.last_indicators = {
                "timestamp": datetime(2026, 9, 29, 10, 29, 0),
                "rsi": 55.0,
                "adx": 28.0,
                "atr": 35.0,
                "ema9": 53500.0,
                "ema21": 53450.0,
            }
            state.vwap = {"cum_pv": 53480.0 * 10000, "cum_vol": 10000}

            # Mock DB
            captured_snapshots = []
            db_mock = MagicMock()
            async def mock_insert_one(doc):
                captured_snapshots.append(doc)
            db_mock.snapshots.insert_one = mock_insert_one

            trader._get_database = AsyncMock(return_value=db_mock)

            # Case A: Fresh indicators (60s old)
            await trader._initialize_or_refresh_option_chain()
            assert len(captured_snapshots) == 1
            snap_a = captured_snapshots[0]
            assert snap_a["indicators"]["indicators_age_seconds"] == 60.0
            assert snap_a["indicators"]["indicators_stale"] is False
            assert snap_a["decision"] == "NO_SIGNAL"
            assert snap_a["rejection_reason"] is None

            # Case B: Stale indicators (sim clock advanced to 10:35:00, gap of 6 mins = 360s)
            sim_clock.set_time(datetime(2026, 9, 29, 10, 35, 0))
            await trader._initialize_or_refresh_option_chain()
            assert len(captured_snapshots) == 2
            snap_b = captured_snapshots[1]
            assert snap_b["indicators"]["indicators_age_seconds"] == 360.0
            assert snap_b["indicators"]["indicators_stale"] is True

            # Case C: Missing timestamp handles defensively
            state.last_indicators = {"rsi": 50.0}
            await trader._initialize_or_refresh_option_chain()
            assert len(captured_snapshots) == 3
            snap_c = captured_snapshots[2]
            assert snap_c["indicators"]["indicators_age_seconds"] == 999.0
            assert snap_c["indicators"]["indicators_stale"] is True

        asyncio.run(_test())

    def test_04_option_chain_manager_parity_staleness(self):
        """Verify that OptionChainManager also computes indicators_age_seconds and flags staleness identically."""
        async def _test():
            sim_clock = SimulationClock(initial_time=datetime(2026, 9, 29, 11, 0, 0))
            analyzer = TrendAnalyzer("test_ocm_user")
            state = analyzer._get_state("NSE_INDEX|Nifty Bank")

            # Indicator timestamp at 10:59:00 (60s ago)
            state.last_indicators = {
                "timestamp": datetime(2026, 9, 29, 10, 59, 0),
                "rsi": 62.0,
                "adx": 30.0,
                "atr": 40.0
            }

            captured_snapshots = []
            db_mock = MagicMock()
            async def mock_insert_one(doc):
                captured_snapshots.append(doc)
            db_mock.snapshots.insert_one = mock_insert_one

            import app.services.option_chain_manager
            orig_get_db = app.services.option_chain_manager.get_database
            app.services.option_chain_manager.get_database = AsyncMock(return_value=db_mock)

            try:
                mds = AsyncMock()
                mds.get_market_status = AsyncMock(return_value=54000.0)
                mds.normalize_instrument_key = lambda k: k
                mds.get_next_expiry = AsyncMock(return_value="2026-10-01")
                mds.fetch_option_chain = AsyncMock(return_value=[])
                mds.extract_target_strikes = MagicMock(return_value=(["NSE_FO|54000CE"], {"pcr": 1.2, "strikes": {}}))
                logger = MagicMock()
                ocm = OptionChainManager(
                    user_id="test_ocm_user",
                    target_symbol="NSE_INDEX|Nifty Bank",
                    market_data_service=mds,
                    ws_client=MagicMock(),
                    analyzer=analyzer,
                    config={"lots": 1},
                    logger=logger,
                    clock=sim_clock
                )

                # Sync chain at 11:00:00 -> 60s age
                await ocm.refresh()
                assert len(captured_snapshots) == 1
                assert captured_snapshots[0]["indicators"]["indicators_age_seconds"] == 60.0
                assert captured_snapshots[0]["indicators"]["indicators_stale"] is False
                assert captured_snapshots[0]["decision"] == "NO_SIGNAL"
                assert captured_snapshots[0]["rejection_reason"] is None

                # Advance clock by 5 minutes without new indicators -> 360s age -> stale
                sim_clock.set_time(datetime(2026, 9, 29, 11, 5, 0))
                await ocm.refresh()
                assert len(captured_snapshots) == 2
                assert captured_snapshots[1]["indicators"]["indicators_age_seconds"] == 360.0
                assert captured_snapshots[1]["indicators"]["indicators_stale"] is True
            finally:
                app.services.option_chain_manager.get_database = orig_get_db

        asyncio.run(_test())
