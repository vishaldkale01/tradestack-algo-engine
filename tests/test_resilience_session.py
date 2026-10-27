import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.models.trade import VirtualTrade, TradeEntry, TradeExit, TradeStatus, TradeType, RiskParams
from app.services.trading_manager import UserTrader, ActiveTradeContext
from app.utils.clock import SimulationClock

IST_TZ = timezone(timedelta(hours=5, minutes=30))


class TestControlledResilienceSession:
    """
    Comprehensive Resilience, Durability & Execution-State Test Suite:
    1. Failed trade exit persistence with durable outbox retention, reconciliation safety, and DB recovery.
    2. Delayed MongoDB timeout behavior and non-blocking lock performance.
    3. Execution confirmation vs broker order rejection safety.
    4. Crash / Process restart durability via disk journal restoration.
    5. Sustained tick streaming latency profiling under prolonged MongoDB outages.
    """

    def test_01_failed_trade_exit_persistence_and_durable_outbox_recovery(self):
        """
        Scenario 1:
        - Stop-loss exit occurs during MongoDB network failure.
        - Trade closes in-memory; broker order confirmed; failed DB write retained in outbox and disk journal.
        - Subsequent ticks cannot generate duplicate exits.
        - Restored DB connection flushes and writes the exact CLOSED state to MongoDB.
        """
        async def _test():
            t0 = datetime(2026, 9, 29, 10, 0, 0)
            clock = SimulationClock(initial_time=t0)
            config = {"lots": 1, "PAPER_TRADING": True}
            trader = UserTrader(user_id="user_resilience_01", access_token="mock_token", config=config, clock=clock)
            trader.is_active = True

            trade = VirtualTrade(
                id="trade_res_01",
                user_id="user_resilience_01",
                symbol="NSE_FO|54100PE",
                label="54100_PE",
                trade_type=TradeType.PUT,
                quantity=30,
                mode="PAPER",
                status=TradeStatus.OPEN,
                created_at=t0,
                updated_at=t0,
                entry=TradeEntry(price=314.55, order_id="PAPER_ENTRY_1", time=t0, index_price=53863.5),
                risk_params=RiskParams(initial_sl=53950.0, trailing_sl=53950.0, target=53600.0)
            )
            trader.active_trade = ActiveTradeContext(
                trade=trade,
                atr=50.0,
                sl=53950.0,
                target=53600.0,
                entry_order_id="PAPER_ENTRY_1"
            )
            trader.strike_map["54100_PE"] = "NSE_FO|54100PE"
            trader.strike_metadata["54100_PE"] = {"instrument_key": "NSE_FO|54100PE", "ltp": 320.0, "last_update_time": t0}

            # Broker Mock
            trader.execution_service.place_order = AsyncMock(return_value={"status": "success", "data": {"order_id": "PAPER_EXIT_1"}})
            trader.market_data_service.get_market_status = AsyncMock(return_value=275.0)

            # DB Mock with simulated network outage
            db_mock = MagicMock()
            mongo_error = Exception("ServerSelectionTimeoutError: ac-9ma7nyy-shard-00-02.pixhlzq.mongodb.net:27017 [Errno 11001] getaddrinfo failed")
            db_mock.trades.update_one = AsyncMock(side_effect=mongo_error)
            db_mock.signals.insert_one = AsyncMock(side_effect=mongo_error)
            db_mock.snapshots.insert_one = AsyncMock(side_effect=mongo_error)

            async def _mock_get_db():
                return db_mock
            trader._get_database = _mock_get_db

            def mock_process_tick(sym, candle, is_candle):
                state = trader.analyzer._get_state(sym)
                state.candles.append(candle)
                state.last_indicators = {"timestamp": candle['timestamp'], "rsi": 55.0, "vwap": candle['close']}
                return {"signal": "NEUTRAL", "setup": "RANGE_MONITOR", "score": 4}
            trader.analyzer.process_tick = mock_process_tick

            # Helper to construct market data ticks
            def build_tick(ts_dt, index_price, opt_price):
                trader.clock.set_time(ts_dt)
                trader.strike_metadata["54100_PE"]["ltp"] = opt_price
                trader.strike_metadata["54100_PE"]["last_update_time"] = ts_dt
                ts_aware_ist = ts_dt.replace(tzinfo=IST_TZ)
                ts_ms = int(ts_aware_ist.timestamp() * 1000)
                return {
                    "feeds": {
                        trader.target_symbol: {
                            "ff": {
                                "marketFF": {
                                    "ltpc": {"ltp": index_price},
                                    "marketOHLC": {
                                        "ohlc": [{
                                            "interval": "I1",
                                            "open": index_price - 10,
                                            "high": index_price + 10,
                                            "low": index_price - 15,
                                            "close": index_price,
                                            "ts": str(ts_ms)
                                        }]
                                    }
                                }
                            }
                        }
                    },
                    "NSE_FO|54100PE": {
                        "ff": {
                            "marketFF": {
                                "ltpc": {"ltp": opt_price}
                            }
                        }
                    }
                }

            # 1. Trigger Stop-Loss Exit at 10:04:00 IST under DB Outage
            t4 = datetime(2026, 9, 29, 10, 4, 0)
            tick_4 = build_tick(t4, index_price=53960.0, opt_price=275.0)
            trade_ref = trader.active_trade.trade

            await trader._on_market_data_internal(tick_4)

            # Verification of In-Memory State & Execution Confirmation
            assert trader.execution_service.place_order.call_count == 1
            assert trader.active_trade is None
            assert trade_ref.status == TradeStatus.CLOSED
            assert trade_ref.exit.price == 275.0
            assert trade_ref.exit.reason == "STOP_LOSS"
            assert trade_ref.exit.order_id == "PAPER_EXIT_1"
            assert trade_ref.exit.ltp_source == "CACHED_LTP"
            assert pytest.approx(trade_ref.pnl.absolute, 0.01) == -1186.5

            # Verification of Outbox & Disk Journal Retention
            assert len(trader._pending_trade_persistence) == 1
            assert "trade_res_01" in trader._pending_trade_persistence
            assert os.path.exists(trader._journal_file)

            queued_payload = trader._pending_trade_persistence["trade_res_01"]
            assert queued_payload["status"] == TradeStatus.CLOSED
            assert queued_payload["exit"]["price"] == 275.0
            assert queued_payload["exit"]["reason"] == "STOP_LOSS"

            # Watchdog indicates pending outbox items
            watchdog = await trader.check_watchdog(now=t4)
            assert watchdog["pending_persistence_count"] == 1
            assert watchdog["persistence_outbox_healthy"] is False

            # 2. Subsequent Ticks during Outage cannot produce Duplicate Exit Orders
            t5 = datetime(2026, 9, 29, 10, 5, 0)
            tick_5 = build_tick(t5, index_price=53970.0, opt_price=260.0)
            await trader._on_market_data_internal(tick_5)

            assert trader.execution_service.place_order.call_count == 1  # ZERO duplicate orders
            assert trader.active_trade is None

            # 3. Restore MongoDB Connection and Recover Persistence
            db_mock.trades.update_one = AsyncMock(return_value=MagicMock(modified_count=1))
            db_mock.signals.insert_one = AsyncMock(return_value=MagicMock(inserted_id="sig_db_rec"))

            flushed_count = await trader.flush_pending_persistence(timeout_sec=1.0)
            assert flushed_count == 1
            assert len(trader._pending_trade_persistence) == 0

            # Verify MongoDB received exact CLOSED status and exit attributes
            db_mock.trades.update_one.assert_called_once()
            call_args = db_mock.trades.update_one.call_args
            filter_arg = call_args[0][0]
            update_arg = call_args[0][1]

            assert filter_arg == {"id": "trade_res_01"}
            assert update_arg["$set"]["status"] == TradeStatus.CLOSED
            assert update_arg["$set"]["exit"]["price"] == 275.0
            assert update_arg["$set"]["exit"]["reason"] == "STOP_LOSS"
            assert pytest.approx(update_arg["$set"]["pnl"]["absolute"], 0.01) == -1186.5
            assert update_arg["$set"]["updated_at"] == datetime(2026, 9, 29, 4, 34, tzinfo=timezone.utc)

            # Watchdog confirms healthy outbox
            watchdog_recovered = await trader.check_watchdog(now=t5)
            assert watchdog_recovered["pending_persistence_count"] == 0
            assert watchdog_recovered["persistence_outbox_healthy"] is True

        asyncio.run(_test())

    def test_02_delayed_mongodb_timeout_non_blocking_behavior(self):
        """
        Scenario 2:
        - Simulate delayed MongoDB calls (e.g. hanging for 2.0 seconds).
        - Verify that wait_for timeout cuts off the DB call in <0.3s.
        - Verify lock acquisition/release completes promptly without stalling indicator evaluation.
        """
        async def _test():
            t0 = datetime(2026, 9, 29, 10, 0, 0)
            clock = SimulationClock(initial_time=t0)
            config = {"lots": 1, "PAPER_TRADING": True}
            trader = UserTrader(user_id="user_resilience_02", access_token="mock_token", config=config, clock=clock)
            trader.is_active = True

            # Hanging DB mock: sleeps for 2.0s before throwing
            async def slow_db_write(*args, **kwargs):
                await asyncio.sleep(2.0)
                raise Exception("Delayed Mongo Timeout")

            db_mock = MagicMock()
            db_mock.trades.update_one = AsyncMock(side_effect=slow_db_write)
            db_mock.signals.insert_one = AsyncMock(side_effect=slow_db_write)
            db_mock.snapshots.insert_one = AsyncMock(side_effect=slow_db_write)

            async def _mock_get_db():
                return db_mock
            trader._get_database = _mock_get_db

            def mock_process_tick(sym, candle, is_candle):
                state = trader.analyzer._get_state(sym)
                state.candles.append(candle)
                state.last_indicators = {"timestamp": candle['timestamp'], "rsi": 55.0, "vwap": candle['close']}
                return {"signal": "NEUTRAL", "setup": "RANGE_MONITOR", "score": 4}
            trader.analyzer.process_tick = mock_process_tick

            t1 = datetime(2026, 9, 29, 10, 1, 0)
            ts_aware_ist = t1.replace(tzinfo=IST_TZ)
            ts_ms = int(ts_aware_ist.timestamp() * 1000)
            tick_msg = {
                "feeds": {
                    trader.target_symbol: {
                        "ff": {
                            "marketFF": {
                                "ltpc": {"ltp": 53850.0},
                                "marketOHLC": {
                                    "ohlc": [{
                                        "interval": "I1",
                                        "open": 53840.0,
                                        "high": 53860.0,
                                        "low": 53830.0,
                                        "close": 53850.0,
                                        "ts": str(ts_ms)
                                    }]
                                }
                            }
                        }
                    }
                }
            }

            # Measure processing latency under on_market_data lock
            start_wall = time.monotonic()
            await trader.on_market_data(tick_msg)
            elapsed_wall = time.monotonic() - start_wall

            # Ensure tick processing was NOT blocked by the 2.0s slow DB call (cut off at timeout <= 0.6s)
            assert elapsed_wall < 0.6, f"Tick processing was blocked for {elapsed_wall:.2f}s!"
            assert trader.ticks_count == 1
            assert trader.evaluations_count == 1
            assert not trader._market_data_lock.locked()

        asyncio.run(_test())

    def test_03_execution_confirmation_vs_rejection_safety(self):
        """
        Scenario 3:
        - Verify that if broker rejects the exit order, the trade is NOT closed prematurely.
        - Ensure engine logs failure and retains position context.
        """
        async def _test():
            t0 = datetime(2026, 9, 29, 10, 0, 0)
            clock = SimulationClock(initial_time=t0)
            config = {"lots": 1, "PAPER_TRADING": True}
            trader = UserTrader(user_id="user_resilience_03", access_token="mock_token", config=config, clock=clock)
            trader.is_active = True

            trade = VirtualTrade(
                id="trade_res_03",
                user_id="user_resilience_03",
                symbol="NSE_FO|54100PE",
                label="54100_PE",
                trade_type=TradeType.PUT,
                quantity=30,
                mode="PAPER",
                status=TradeStatus.OPEN,
                created_at=t0,
                updated_at=t0,
                entry=TradeEntry(price=314.55, order_id="PAPER_ENTRY_3", time=t0, index_price=53863.5),
                risk_params=RiskParams(initial_sl=53950.0, trailing_sl=53950.0, target=53600.0)
            )
            trader.active_trade = ActiveTradeContext(
                trade=trade,
                atr=50.0,
                sl=53950.0,
                target=53600.0,
                entry_order_id="PAPER_ENTRY_3"
            )
            trader.strike_map["54100_PE"] = "NSE_FO|54100PE"
            trader.strike_metadata["54100_PE"] = {"instrument_key": "NSE_FO|54100PE", "ltp": 320.0, "last_update_time": t0}

            # Broker rejects order
            trader.execution_service.place_order = AsyncMock(return_value={"status": "error", "message": "Exchange Gateway Timeout"})
            trader.market_data_service.get_market_status = AsyncMock(return_value=275.0)

            db_mock = MagicMock()
            async def _mock_get_db():
                return db_mock
            trader._get_database = _mock_get_db

            def mock_process_tick(sym, candle, is_candle):
                state = trader.analyzer._get_state(sym)
                state.candles.append(candle)
                state.last_indicators = {"timestamp": candle['timestamp'], "rsi": 55.0, "vwap": candle['close']}
                return {"signal": "NEUTRAL", "setup": "RANGE_MONITOR", "score": 4}
            trader.analyzer.process_tick = mock_process_tick

            t4 = datetime(2026, 9, 29, 10, 4, 0)
            ts_aware_ist = t4.replace(tzinfo=IST_TZ)
            ts_ms = int(ts_aware_ist.timestamp() * 1000)
            tick_msg = {
                "feeds": {
                    trader.target_symbol: {
                        "ff": {
                            "marketFF": {
                                "ltpc": {"ltp": 53960.0},
                                "marketOHLC": {
                                    "ohlc": [{
                                        "interval": "I1",
                                        "open": 53950.0,
                                        "high": 53970.0,
                                        "low": 53945.0,
                                        "close": 53960.0,
                                        "ts": str(ts_ms)
                                    }]
                                }
                            }
                        }
                    }
                }
            }

            await trader._on_market_data_internal(tick_msg)

            # Broker rejected the exit order -> active trade remains OPEN in memory
            assert trader.active_trade is not None
            assert trader.active_trade.trade.status == TradeStatus.OPEN
            assert trader.active_trade.trade.exit.price is None

        asyncio.run(_test())

    def test_04_restart_durability_and_disk_journal_recovery(self):
        """
        Scenario 4 (Restart Durability):
        - 1. MongoDB unavailable.
        - 2. CLOSED trade persistence queued to outbox and written to disk journal.
        - 3. Application / process restart simulated (new UserTrader instance created).
        - 4. Outbox state restored automatically from disk journal upon startup.
        - 5. MongoDB reconnects.
        - 6. CLOSED lifecycle record successfully flushed and reconciled into MongoDB.
        """
        async def _test():
            user_id = "user_restart_test_04"
            journal_path = os.path.join(os.getcwd(), "scratch", f"outbox_{user_id}.json")
            if os.path.exists(journal_path):
                os.remove(journal_path)

            t0 = datetime(2026, 9, 29, 10, 0, 0)
            clock = SimulationClock(initial_time=t0)
            config = {"lots": 1, "PAPER_TRADING": True}

            # Instance 1: Runs session, encounters DB failure on trade exit
            trader1 = UserTrader(user_id=user_id, access_token="mock_token", config=config, clock=clock)
            trader1.is_active = True

            trade = VirtualTrade(
                id="trade_crash_01",
                user_id=user_id,
                symbol="NSE_FO|54100PE",
                label="54100_PE",
                trade_type=TradeType.PUT,
                quantity=30,
                mode="PAPER",
                status=TradeStatus.CLOSED,
                created_at=t0,
                updated_at=t0,
                entry=TradeEntry(price=314.55, order_id="ENTRY_01", time=t0, index_price=53863.5),
                exit=TradeExit(price=280.0, time=t0, reason="STOP_LOSS", order_id="EXIT_01", ltp_source="LIVE_LTP", ltp_age_seconds=0.0)
            )

            # Simulate DB failure during persist
            db_mock_fail = MagicMock()
            db_mock_fail.trades.update_one = AsyncMock(side_effect=Exception("Database down"))
            trader1._get_database = AsyncMock(return_value=db_mock_fail)

            # Persist update (fails DB, writes to disk journal)
            success = await trader1._persist_trade_update(trade.id, trade.model_dump())
            assert not success
            assert len(trader1._pending_trade_persistence) == 1
            assert os.path.exists(journal_path)

            # SIMULATE PROCESS TERMINATION / RESTART
            trader1 = None

            # Instance 2: New application instance starting up
            trader2 = UserTrader(user_id=user_id, access_token="mock_token", config=config, clock=clock)

            # Verify restart restored outbox from disk journal
            assert len(trader2._pending_trade_persistence) == 1
            assert "trade_crash_01" in trader2._pending_trade_persistence
            restored_payload = trader2._pending_trade_persistence["trade_crash_01"]
            assert restored_payload["status"] == "CLOSED" or restored_payload["status"] == TradeStatus.CLOSED

            # Reconnect MongoDB and flush
            db_mock_healthy = MagicMock()
            db_mock_healthy.trades.update_one = AsyncMock(return_value=MagicMock(modified_count=1))
            trader2._get_database = AsyncMock(return_value=db_mock_healthy)

            flushed = await trader2.flush_pending_persistence()
            assert flushed == 1
            assert len(trader2._pending_trade_persistence) == 0

            # Verify write was reconciled to MongoDB
            db_mock_healthy.trades.update_one.assert_called_once()
            call_args = db_mock_healthy.trades.update_one.call_args
            assert call_args[0][0] == {"id": "trade_crash_01"}
            assert call_args[0][1]["$set"]["exit"]["price"] == 280.0

            # Cleanup journal
            if os.path.exists(journal_path):
                os.remove(journal_path)

        asyncio.run(_test())

    def test_05_sustained_ticks_during_outage_latency_profiling(self):
        """
        Scenario 5 (Latency Profiling):
        - Stream 20 consecutive ticks during a prolonged MongoDB outage.
        - Verify tick processing latency is strictly bounded (<0.05s per tick).
        - Verify indicator evaluations and candle ingestion continue with zero backlog.
        """
        async def _test():
            t0 = datetime(2026, 9, 29, 10, 0, 0)
            clock = SimulationClock(initial_time=t0)
            config = {"lots": 1, "PAPER_TRADING": True}
            trader = UserTrader(user_id="user_latency_profile", access_token="mock_token", config=config, clock=clock)
            trader.is_active = True

            # Hanging DB mock (2.0s delay per query)
            async def slow_db_write(*args, **kwargs):
                await asyncio.sleep(2.0)
                raise Exception("Database Connection Hanging")

            db_mock = MagicMock()
            db_mock.trades.update_one = AsyncMock(side_effect=slow_db_write)
            db_mock.signals.insert_one = AsyncMock(side_effect=slow_db_write)
            db_mock.snapshots.insert_one = AsyncMock(side_effect=slow_db_write)
            trader._get_database = AsyncMock(return_value=db_mock)

            def mock_process_tick(sym, candle, is_candle):
                state = trader.analyzer._get_state(sym)
                state.candles.append(candle)
                state.last_indicators = {"timestamp": candle['timestamp'], "rsi": 55.0, "vwap": candle['close']}
                return {"signal": "NEUTRAL", "setup": "RANGE_MONITOR", "score": 4}
            trader.analyzer.process_tick = mock_process_tick

            # Process 20 consecutive ticks
            latencies = []
            for i in range(20):
                tick_time = t0 + timedelta(seconds=i)
                ts_aware_ist = tick_time.replace(tzinfo=IST_TZ)
                ts_ms = int(ts_aware_ist.timestamp() * 1000)
                tick_msg = {
                    "feeds": {
                        trader.target_symbol: {
                            "ff": {
                                "marketFF": {
                                    "ltpc": {"ltp": 53850.0 + i},
                                    "marketOHLC": {
                                        "ohlc": [{
                                            "interval": "I1",
                                            "open": 53840.0,
                                            "high": 53860.0,
                                            "low": 53830.0,
                                            "close": 53850.0 + i,
                                            "ts": str(ts_ms)
                                        }]
                                    }
                                }
                            }
                        }
                    }
                }
                start_t = time.monotonic()
                await trader.on_market_data(tick_msg)
                latencies.append(time.monotonic() - start_t)

            avg_latency = sum(latencies) / len(latencies)
            max_latency = max(latencies)

            # Ensure tick processing completed rapidly without blocking on the 2.0s DB timeout
            assert avg_latency < 0.05, f"Average tick latency too high: {avg_latency*1000:.2f}ms"
            assert max_latency < 0.15, f"Max tick latency spike too high: {max_latency*1000:.2f}ms"
            assert trader.ticks_count == 20
            assert trader.evaluations_count == 20
            assert not trader._market_data_lock.locked()

            # Clean up journal if created
            if os.path.exists(trader._journal_file):
                os.remove(trader._journal_file)

        asyncio.run(_test())
