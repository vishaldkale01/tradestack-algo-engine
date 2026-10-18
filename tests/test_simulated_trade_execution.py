import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

from app.models.trade import TradeEntry, TradeStatus, TradeType, VirtualTrade
from app.services.fill_simulator import OrderBookFillSimulator
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.services.trading_manager import UserTrader
from app.utils.clock import IST, SimulationClock


def test_replay_trade_uses_delayed_depth_fills_fees_and_structural_marker():
    async def scenario():
        started = datetime(2026, 9, 30, 10, 0, tzinfo=IST)
        start_ns = int(started.timestamp() * 1_000_000_000)
        clock = SimulationClock(initial_recv_ts_ns=start_ns)
        trader = UserTrader(
            "replay-test",
            "REPLAY_TEST",
            {"PAPER_TRADING": True, "target_symbol": "NSE_INDEX|Nifty Bank"},
            clock=clock,
        )
        trader._persist_trade_update = AsyncMock(return_value=True)
        trader.risk_engine.record_trade = AsyncMock()
        simulator = OrderBookFillSimulator(clock=clock, latency_ms=100, market_impact_penalty_pct=0)
        trader.execution_service = simulator

        symbol = "NSE_FO|BANKNIFTY26000CE"
        book = [{"bp": 300.0, "bq": 60, "ap": 301.0, "aq": 60}]
        simulator.update_book(symbol, book, ltp=300.5, recv_ts=start_ns)
        entry_order = await simulator.place_order(symbol, "BUY", 30, order_type="MARKET")
        trade = VirtualTrade(
            user_id="replay-test",
            symbol=symbol,
            label="26000_CE",
            trade_type=TradeType.CALL,
            fill_source="SIMULATED",
            status=TradeStatus.SUBMITTED,
            quantity=30,
            entry=TradeEntry(price=0, order_id=entry_order["data"]["order_id"]),
            created_at=started,
        )
        trader.active_trade = ActiveTradeContext(
            trade, atr=10, sl=25000, target=27000, entry_order_id=entry_order["data"]["order_id"]
        )
        trader._simulated_original_quantity[trade.id] = 30

        await trader.sync_simulated_order_fills()
        assert trader.active_trade.trade.status == TradeStatus.SUBMITTED
        simulator.advance_time(start_ns + 100_000_001)
        await trader.sync_simulated_order_fills()
        assert trader.active_trade.trade.status == TradeStatus.OPEN
        assert trader.active_trade.trade.entry.price == 301.0
        assert trader.active_trade.trade.fill_source == "SIMULATED"
        entry_fees = trader.active_trade.trade.pnl.brokerage_est
        assert entry_fees > 0

        clock.set_from_recv_ts(start_ns + 100_000_001)
        exit_order = await simulator.place_order(symbol, "SELL", 30, order_type="MARKET")
        trader._pending_simulated_exit = {
            "order_id": exit_order["data"]["order_id"],
            "reason": "TEST_EXIT",
        }
        simulator.advance_time(start_ns + 200_000_002)
        await trader.sync_simulated_order_fills()

        saved_trade = trade.model_dump()
        assert trader.active_trade is None
        assert trade.status == TradeStatus.CLOSED
        assert trade.exit.price == 300.0
        assert trade.exit.ltp_source == "SIMULATED_DEPTH"
        assert trade.pnl.absolute == -30.0
        assert trade.pnl.brokerage_est > entry_fees
        assert trade.pnl.net_pnl < trade.pnl.absolute
        assert saved_trade["fill_source"] == "SIMULATED"
        trader.risk_engine.record_trade.assert_awaited_once_with(trade.pnl.net_pnl)

    asyncio.run(scenario())
