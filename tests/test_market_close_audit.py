import asyncio
from datetime import datetime, date, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.services.persistence_safety import unclosed_logical_trades
from app.services.trading_manager import UserTrader
from app.utils.clock import SimulationClock, IST


def test_audit_deduplicates_and_bounds_session():
    async def run():
        collection = MagicMock()
        collection.find.return_value.to_list = AsyncMock(return_value=[
            {'id': 'duplicate'}, {'id': 'real'}, {'id': 'real'}])
        collection.find_one = AsyncMock(side_effect=[{'status': 'CLOSED'}, None])
        result = await unclosed_logical_trades(collection, 'U', date(2026, 10, 1))
        assert result == [{'id': 'real'}]
        query = collection.find.call_args.args[0]
        ist = timezone(timedelta(hours=5, minutes=30))
        assert query['created_at'] == {
            '$gte': datetime(2026, 10, 1, tzinfo=ist).astimezone(timezone.utc),
            '$lt': datetime(2026, 10, 2, tzinfo=ist).astimezone(timezone.utc),
        }
        assert query['status']['$nin'] == ['CLOSED', 'REJECTED', 'CANCELLED', 'ERROR']
    asyncio.run(run())


def test_audit_clock_gate_retry_and_next_session():
    async def run():
        t = UserTrader.__new__(UserTrader)
        t.clock = SimulationClock(initial_time=datetime(2026, 10, 1, 8, 55))
        t.user_id = 'U'
        t.active_trade = None
        t.logger = MagicMock()
        collection = MagicMock()
        collection.find.return_value.to_list = AsyncMock(return_value=[{'id': 'real', 'status': 'OPEN'}])
        collection.find_one = AsyncMock(return_value=None)
        t._get_database = AsyncMock(return_value=SimpleNamespace(trades=collection))
        await t._audit_market_close(datetime(2026, 9, 30, 15, 30))
        await t._audit_market_close(datetime(2026, 10, 1, 15, 30))
        t._get_database.assert_not_awaited()
        assert not hasattr(t, 'eod_audit_date')
        t.clock.set_time(datetime(2026, 10, 1, 15, 30))
        collection.find.return_value.to_list.side_effect = RuntimeError('offline')
        try:
            await t._audit_market_close(t.clock.now())
        except RuntimeError:
            pass
        assert not hasattr(t, 'eod_audit_date')
        collection.find.return_value.to_list.side_effect = None
        await t._audit_market_close(t.clock.now())
        await t._audit_market_close(t.clock.now())
        assert t.logger.critical.call_count == 1
        assert 'real' in t.logger.critical.call_args.args[0]
        t.clock.set_time(datetime(2026, 10, 2, 15, 30))
        await t._audit_market_close(t.clock.now())
        assert t.logger.critical.call_count == 2
    asyncio.run(run())


def test_previous_session_candle_cannot_drive_decisions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    async def run():
        t = UserTrader('AUDIT_TEST', 'REPLAY_OFFLINE', {'PAPER_TRADING': True},
                       clock=SimulationClock(initial_time=datetime(2026, 10, 1, 8, 55)))
        t.analyzer.process_tick = MagicMock()
        t.handle_signal = AsyncMock()
        t._audit_market_close = AsyncMock()
        t.execution_service.place_order = AsyncMock()
        # Any attempted active-trade processing would access this sentinel.
        t.active_trade = SimpleNamespace()
        ms = str(int(datetime(2026, 9, 30, 15, 30, tzinfo=IST).timestamp() * 1000))
        tick = {'feeds': {t.target_symbol: {'ff': {'marketFF': {
            'ltpc': {'ltp': 54633}, 'marketOHLC': {'ohlc': [
                {'interval': 'I1', 'open': 54630, 'high': 54640, 'low': 54620, 'close': 54633, 'ts': ms}]}}}}}}
        t.logger = MagicMock()
        await t._on_market_data_internal(tick)
        t.analyzer.process_tick.assert_not_called()
        t._audit_market_close.assert_not_awaited()
        t.handle_signal.assert_not_awaited()
        t.execution_service.place_order.assert_not_awaited()
        t.logger.error.assert_not_called()
    asyncio.run(run())
