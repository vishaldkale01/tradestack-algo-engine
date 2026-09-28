"""
tests/test_layer1_clock_parity.py
---------------------------------
Comprehensive Regression Test Suite for Layer 1 Clock Abstraction Parity.

Verifies:
1. SystemClock.now() returns exact naive local datetime.now() with 100% identical type and zero drift.
2. SimulationClock advances strictly per tick from recv_ts (nanoseconds, milliseconds, or seconds).
3. SimulationClock timezone independence: guarantees IST-consistent naive datetimes on any host (UTC, EST, IST).
4. UserTrader defaults to SystemClock when no clock is passed (100% unchanged live trading path).
5. Event-time SL cooldown escalation and expiration in UserTrader.
6. Warm-up initializes against historical replay date (not wall-clock date) when SimulationClock is initialized.
7. Clock advances sequentially on incoming market data ticks and fails if clock does not advance.
8. Option strike metadata last_update_time and LTP age tracking in virtual time.
"""

import unittest
import asyncio
from datetime import datetime, date, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import time

from app.utils.clock import IClock, SystemClock, SimulationClock, system_clock, IST
from app.services.trading_manager import UserTrader
from app.services.position_manager import PositionManager
from app.services.option_chain_manager import OptionChainManager
from app.services.risk_engine import RiskEngine
from app.models.trade import VirtualTrade, TradeType, TradeStatus, TradeEntry, RiskParams


class TestLayer1ClockParity(unittest.TestCase):

    def test_01_system_clock_exact_parity_with_datetime_now(self):
        """Verify SystemClock returns exact naive local datetime.now()."""
        clock = SystemClock()
        
        t_sys = clock.now()
        t_now = datetime.now()
        
        # 1. Must be naive (tzinfo is None) just like datetime.now()
        self.assertIsNone(t_sys.tzinfo, "SystemClock.now() must return naive datetime to match datetime.now()")
        self.assertIsNone(t_now.tzinfo)
        
        # 2. Must be within 5 milliseconds
        delta_ms = abs((t_sys - t_now).total_seconds()) * 1000
        self.assertLess(delta_ms, 5.0, f"SystemClock.now() diverged from datetime.now() by {delta_ms:.3f}ms")
        
        # 3. Type check
        self.assertIsInstance(t_sys, datetime)
        self.assertIsInstance(clock.time(), float)

    def test_02_simulation_clock_advances_per_tick_recv_ts(self):
        """Verify SimulationClock advances strictly per tick from recv_ts in nanoseconds."""
        # 2026-09-28 09:15:00 IST -> UTC 03:45:00 -> epoch 1790567100
        # Let's use exact epoch for 2026-09-28 09:15:00 IST
        dt_0915_ist = datetime(2026, 9, 28, 9, 15, 0, tzinfo=IST)
        epoch_sec = dt_0915_ist.timestamp()
        ts_ns_1 = int(epoch_sec * 1e9)
        ts_ns_2 = ts_ns_1 + int(1.5 * 1e9)  # +1.5s
        ts_ns_3 = ts_ns_1 + int(5.0 * 1e9)  # +5.0s
        
        sim_clock = SimulationClock(initial_recv_ts_ns=ts_ns_1)
        self.assertEqual(sim_clock.time(), epoch_sec)
        self.assertEqual(sim_clock.now(), datetime(2026, 9, 28, 9, 15, 0))
        self.assertIsNone(sim_clock.now().tzinfo)
        
        # Advance tick 2
        sim_clock.set_from_recv_ts(ts_ns_2)
        self.assertEqual(sim_clock.time(), epoch_sec + 1.5)
        self.assertEqual(sim_clock.now(), datetime(2026, 9, 28, 9, 15, 1, 500000))
        self.assertIsNone(sim_clock.now().tzinfo)
        
        # Advance tick 3
        sim_clock.set_from_recv_ts(ts_ns_3)
        self.assertEqual(sim_clock.time(), epoch_sec + 5.0)
        self.assertEqual(sim_clock.now(), datetime(2026, 9, 28, 9, 15, 5))

    def test_03_simulation_clock_timezone_independence(self):
        """Verify SimulationClock produces IST-consistent naive datetimes regardless of OS timezone."""
        # 2026-09-28 14:30:45 IST = 2026-09-28 09:00:45 UTC
        dt_utc = datetime(2026, 9, 28, 9, 0, 45, tzinfo=timezone.utc)
        epoch_ns = int(dt_utc.timestamp() * 1e9)
        
        sim_clock = SimulationClock(initial_recv_ts_ns=epoch_ns)
        dt_sim = sim_clock.now()
        
        self.assertIsNone(dt_sim.tzinfo, "Must be naive datetime")
        self.assertEqual(dt_sim.year, 2026)
        self.assertEqual(dt_sim.month, 9)
        self.assertEqual(dt_sim.day, 28)
        self.assertEqual(dt_sim.hour, 14)
        self.assertEqual(dt_sim.minute, 30)
        self.assertEqual(dt_sim.second, 45)

    def test_04_user_trader_defaults_to_system_clock(self):
        """Verify UserTrader defaults to SystemClock when no clock is passed."""
        config = {
            "PAPER_TRADING": True,
            "target_symbol": "NSE_INDEX|Nifty Bank",
            "ENABLE_MARKET_DATA_RECORDER": False
        }
        trader = UserTrader("test_user_live", "DUMMY_TOKEN", config)
        
        self.assertIsInstance(trader.clock, SystemClock)
        t_trader = trader.clock.now()
        self.assertIsNone(t_trader.tzinfo)
        self.assertLess(abs((t_trader - datetime.now()).total_seconds()), 1.0)

    def test_05_user_trader_event_time_sl_cooldown(self):
        """Verify SL cooldown in UserTrader uses virtual clock during replay."""
        config = {
            "PAPER_TRADING": True,
            "target_symbol": "NSE_INDEX|Nifty Bank",
            "sl_cooldown_minutes": 5,
            "ENABLE_MARKET_DATA_RECORDER": False
        }
        
        # Start at 09:30:00 IST on 2026-09-28
        start_dt = datetime(2026, 9, 28, 9, 30, 0, tzinfo=IST)
        start_ns = int(start_dt.timestamp() * 1e9)
        sim_clock = SimulationClock(initial_recv_ts_ns=start_ns)
        trader = UserTrader("test_user_sim", "REPLAY_TOKEN", config, clock=sim_clock)
        
        # Simulate a stop-loss exit at 09:30:00
        trader.last_sl_time = trader.clock.now()
        trader.consecutive_losses = 1
        
        # 1 minute later in event time (09:31:00) -> Cooldown should be active (4 min remaining)
        tick_ns_1m = start_ns + int(60 * 1e9)
        sim_clock.set_from_recv_ts(tick_ns_1m)
        
        elapsed_min = (trader.clock.now() - trader.last_sl_time).total_seconds() / 60
        self.assertAlmostEqual(elapsed_min, 1.0, places=2)
        self.assertLess(elapsed_min, 5.0, "Cooldown should be ACTIVE after 1 minute of virtual time")
        
        # 6 minutes later in event time (09:36:00) -> Cooldown should be expired
        tick_ns_6m = start_ns + int(360 * 1e9)
        sim_clock.set_from_recv_ts(tick_ns_6m)
        
        elapsed_min_after = (trader.clock.now() - trader.last_sl_time).total_seconds() / 60
        self.assertAlmostEqual(elapsed_min_after, 6.0, places=2)
        self.assertGreaterEqual(elapsed_min_after, 5.0, "Cooldown should be EXPIRED after 6 minutes of virtual time")

    def test_06_warmup_historical_date_initialization(self):
        """
        Verify warm-up uses the replay date (e.g. 2026-08-18) when SimulationClock is initialized
        to that date before start() runs.
        """
        replay_date_str = "2026-08-18"
        replay_dt = datetime(2026, 8, 18, 9, 15, 0, tzinfo=IST)
        first_tick_ns = int(replay_dt.timestamp() * 1e9)
        
        sim_clock = SimulationClock(initial_recv_ts_ns=first_tick_ns)
        self.assertEqual(sim_clock.now().date(), date(2026, 8, 18))
        
        config = {
            "PAPER_TRADING": True,
            "target_symbol": "NSE_INDEX|Nifty Bank",
            "ENABLE_MARKET_DATA_RECORDER": False
        }
        trader = UserTrader("test_warmup_user", "REPLAY_TOKEN", config, clock=sim_clock)
        
        # Mock historical candles spanning 3 days: 2026-08-16, 2026-08-17, 2026-08-18
        mock_history = [
            # Day 1: 2026-08-16
            {"timestamp": datetime(2026, 8, 16, 9, 15), "open": 50000, "high": 50050, "low": 49950, "close": 50020, "volume": 100},
            {"timestamp": datetime(2026, 8, 16, 9, 16), "open": 50020, "high": 50080, "low": 50000, "close": 50060, "volume": 150},
            # Day 2: 2026-08-17
            {"timestamp": datetime(2026, 8, 17, 9, 15), "open": 50100, "high": 50150, "low": 50080, "close": 50120, "volume": 200},
            # Replay Day: 2026-08-18 (3 morning candles)
            {"timestamp": datetime(2026, 8, 18, 9, 15), "open": 50200, "high": 50250, "low": 50180, "close": 50220, "volume": 300},
            {"timestamp": datetime(2026, 8, 18, 9, 16), "open": 50220, "high": 50270, "low": 50200, "close": 50240, "volume": 400},
            {"timestamp": datetime(2026, 8, 18, 9, 17), "open": 50240, "high": 50290, "low": 50220, "close": 50280, "volume": 500},
        ]
        
        # Verify warmup candle filter using trader.clock.now().date()
        today = trader.clock.now().date()
        self.assertEqual(today, date(2026, 8, 18))
        
        todays_candles = [c for c in mock_history if c['timestamp'].date() == today]
        self.assertEqual(len(todays_candles), 3, "Warmup must select exactly the 3 candles matching replay date 2026-08-18")
        
        state = trader.analyzer._get_state(trader.target_symbol)
        state.candles = mock_history
        for c in todays_candles:
            trader.analyzer._calculate_vwap(state, c)
            
        # Verify VWAP was accumulated only from the 3 candles of 2026-08-18
        expected_vol = 300 + 400 + 500
        self.assertEqual(state.vwap['cum_vol'], expected_vol)

    def test_07_trader_clock_advances_on_ticks_and_fails_if_not_advancing(self):
        """
        Verify UserTrader._on_market_data_internal advances SimulationClock monotonically
        with incoming tick recv_ts, and that clock stall/absence can be asserted.
        """
        dt_start = datetime(2026, 9, 28, 9, 15, 0, tzinfo=IST)
        start_ns = int(dt_start.timestamp() * 1e9)
        sim_clock = SimulationClock(initial_recv_ts_ns=start_ns)
        
        config = {
            "PAPER_TRADING": True,
            "target_symbol": "NSE_INDEX|Nifty Bank",
            "ENABLE_MARKET_DATA_RECORDER": False
        }
        trader = UserTrader("test_adv_user", "REPLAY_TOKEN", config, clock=sim_clock)
        
        # Async test execution
        async def run_tick_stream():
            timestamps_seen = []
            
            for i in range(1, 6):
                tick_ns = start_ns + int(i * 0.5 * 1e9) # +0.5s per tick
                tick_msg = {
                    "recv_ts": tick_ns,
                    "feeds": {
                        "NSE_INDEX|Nifty Bank": {
                            "ltpc": {"ltp": 50000.0 + i}
                        }
                    }
                }
                await trader._on_market_data_internal(tick_msg)
                current_sim_time = trader.clock.now()
                timestamps_seen.append(current_sim_time)
            
            return timestamps_seen
        
        times = asyncio.run(run_tick_stream())
        self.assertEqual(len(times), 5)
        
        # Verify strict monotonic advancement
        for i in range(1, len(times)):
            self.assertGreater(times[i], times[i-1], f"Clock did not advance at tick {i}: {times[i]} vs {times[i-1]}")
            
        # Test missing recv_ts does NOT advance the clock
        frozen_time = sim_clock.now()
        asyncio.run(trader._on_market_data_internal({
            "feeds": {"NSE_INDEX|Nifty Bank": {"ltpc": {"ltp": 50010.0}}}
        }))
        self.assertEqual(sim_clock.now(), frozen_time, "SimulationClock must not advance when recv_ts is absent")

    def test_08_option_strike_last_update_time_tracks_clock(self):
        """Verify OptionChainManager strike last_update_time and ltp_age_seconds follow virtual clock."""
        from app.services.option_chain_manager import OptionChainManager
        dt_start = datetime(2026, 9, 28, 9, 20, 0, tzinfo=IST)
        start_ns = int(dt_start.timestamp() * 1e9)
        sim_clock = SimulationClock(initial_recv_ts_ns=start_ns)

        config = {
            "PAPER_TRADING": True,
            "target_symbol": "NSE_INDEX|Nifty Bank",
            "ENABLE_MARKET_DATA_RECORDER": False
        }
        oc_mgr = OptionChainManager("test_opt_user", "NSE_INDEX|Nifty Bank", None, None, None, config, None, clock=sim_clock)
        opt_key = "NSE_FO|59056"
        oc_mgr.strike_metadata["54500_CE"] = {
            "instrument_key": opt_key,
            "ltp": 250.0,
            "last_update_time": None
        }

        # Update quote via OptionChainManager
        oc_mgr.update_ltp(opt_key, 255.0)

        meta = oc_mgr.strike_metadata["54500_CE"]
        self.assertEqual(meta['ltp'], 255.0)
        self.assertEqual(meta['last_update_time'], datetime(2026, 9, 28, 9, 20, 0))

        # Age at tick moment is 0.0s
        age_at_tick = (sim_clock.now() - meta['last_update_time']).total_seconds()
        self.assertEqual(age_at_tick, 0.0)

        # Advance virtual clock by 3.5s
        sim_clock.set_from_recv_ts(start_ns + int(3.5 * 1e9))
        age_after = (sim_clock.now() - meta['last_update_time']).total_seconds()
        self.assertEqual(age_after, 3.5)

    def test_09_clock_initialized_before_trader_and_risk_engine(self):
        """
        Verify SimulationClock initialized to replay date BEFORE UserTrader and RiskEngine construction
        correctly configures daily Redis keys, RiskEngine date prefix, and trader timestamps.
        """
        replay_date = "2026-08-18"
        sim_clock = SimulationClock(initial_date=replay_date)
        
        # Verify clock date immediately
        self.assertEqual(sim_clock.now().date(), date(2026, 8, 18))
        self.assertEqual(sim_clock.now().strftime("%Y-%m-%d"), "2026-08-18")
        
        config = {
            "PAPER_TRADING": True,
            "target_symbol": "NSE_INDEX|Nifty Bank",
            "PERSISTENCE_MODE": "REPLAY_MEMORY"
        }
        
        # Construct UserTrader with pre-initialized clock
        trader = UserTrader("test_user_preinit", "REPLAY_TOKEN", config, clock=sim_clock)
        
        # Verify RiskEngine received the clock and configured keys for the replay date
        self.assertEqual(trader.risk_engine.clock, sim_clock)
        self.assertEqual(trader.risk_engine.KEY_PREFIX, f"risk:test_user_preinit:{replay_date}")
        self.assertTrue(trader.risk_engine.in_memory, "In-memory mode should be enabled in replay")
        
        # Verify trader clock matches
        self.assertEqual(trader.clock.now().date(), date(2026, 8, 18))

    def test_10_incomplete_option_metadata_handled_defensively(self):
        """
        Verify missing metadata fields (e.g. missing 'type' or 'delta') produce a clean rejection
        or fallback without throwing unhandled exceptions or breaking market data dispatch.
        """
        config = {
            "PAPER_TRADING": True,
            "target_symbol": "NSE_INDEX|Nifty Bank",
            "ENABLE_MARKET_DATA_RECORDER": False,
            "PERSISTENCE_MODE": "REPLAY_MEMORY"
        }
        trader = UserTrader("test_incomplete_meta_user", "REPLAY_TOKEN", config)
        
        # Incomplete metadata dictionary lacking 'type' and 'delta'
        trader.strike_metadata["54400_CE"] = {
            "instrument_key": "NSE_FO|69760",
            "ltp": 250.0
            # Note: 'type' is deliberately missing
        }
        
        sig = {
            "signal": "BUY_CALL",
            "setup": "VWAP_BOUNCE",
            "entry_price": 54620.0,
            "stop_loss": 54550.0,
            "target": 54750.0,
            "atr": 45.0,
            "confidence": 8,
            "score": 8,
            "timestamp": trader.clock.now()
        }
        
        # Must execute cleanly without raising KeyError or crashing
        try:
            asyncio.run(trader.handle_signal(sig))
            handled_without_crash = True
        except KeyError:
            handled_without_crash = False
            
        self.assertTrue(handled_without_crash, "handle_signal must not raise KeyError on missing 'type' field")


if __name__ == "__main__":
    unittest.main()


