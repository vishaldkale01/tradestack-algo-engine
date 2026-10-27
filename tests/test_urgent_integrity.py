import asyncio
import pytest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.services.trading_manager import UserTrader
from app.services.persistence_safety import write_trade, recoverable_trade
from app.services.exit_quotes import resolve_exit_quote
from app.services.risk_engine import RiskEngine


def trader(tmp_path):
    t = UserTrader.__new__(UserTrader)
    t._persistence_lock = asyncio.Lock()
    t._persistence_event = asyncio.Event()
    t._pending_trade_persistence = {}
    t._pending_signals = {}
    t._signal_journal = str(tmp_path / 'signals.json')
    t._save_outbox_to_journal = MagicMock()
    t.logger = MagicMock()
    return t


def test_serialized_writes_preserve_newer_close(tmp_path):
    async def run():
        t = trader(tmp_path)
        entered, release = asyncio.Event(), asyncio.Event()
        writes = []
        async def update(query, payload, upsert=False):
            writes.append(payload['$set'].copy())
            if len(writes) == 1:
                entered.set()
                await release.wait()
        t._get_database = AsyncMock(return_value=SimpleNamespace(trades=SimpleNamespace(update_one=update)))
        first = asyncio.create_task(t._persist_trade_update('T', {'id': 'T', 'status': 'OPEN'}))
        await entered.wait()
        worker = asyncio.create_task(t.flush_pending_persistence())
        close = asyncio.create_task(t._persist_trade_update('T', {'id': 'T', 'status': 'CLOSED'}))
        await asyncio.sleep(0)
        assert len(writes) == 1
        release.set()
        await asyncio.gather(first, worker, close)
        assert [w['status'] for w in writes] == ['OPEN', 'CLOSED']
        assert not t._pending_trade_persistence
    asyncio.run(run())


def test_unique_id_collision_retries_update_only():
    async def run():
        collection = SimpleNamespace(update_one=AsyncMock(side_effect=[DuplicateKeyError('race'), None]))
        payload = {
            'id': 'T', 'user_id': 'U', 'symbol': 'NSE_FO|T',
            'trade_type': 'CALL', 'status': 'OPEN',
            'created_at': datetime(2026, 9, 30), 'entry': {'price': 100.0},
        }
        await write_trade(collection, 'T', payload)
        first, second = collection.update_one.call_args_list
        assert first.args[1]['$set']['created_at'] == datetime(2026, 9, 29, 18, 30, tzinfo=timezone.utc)
        assert first.kwargs['upsert'] is True
        assert second.kwargs['upsert'] is False
    asyncio.run(run())


def test_partial_trade_update_cannot_create_sparse_document():
    async def run():
        result = SimpleNamespace(matched_count=0)
        collection = SimpleNamespace(update_one=AsyncMock(return_value=result))
        with pytest.raises(LookupError, match="does not exist"):
            await write_trade(collection, 'T', {'id': 'T', 'updated_at': datetime(2026, 9, 29, 10, 19)})
        assert collection.update_one.call_args.kwargs['upsert'] is False
    asyncio.run(run())


def test_unpriced_exit_block_is_scoped_to_session_date():
    from app.utils.clock import SimulationClock

    first = RiskEngine('U', clock=SimulationClock(initial_time=datetime(2026, 10, 1, 10, 0)))
    next_day = RiskEngine('U', clock=SimulationClock(initial_time=datetime(2026, 10, 2, 10, 0)))

    assert first.KEY_UNPRICED == 'risk:U:2026-10-01:unpriced_exit_block'
    assert next_day.KEY_UNPRICED == 'risk:U:2026-10-02:unpriced_exit_block'
    assert first.KEY_UNPRICED != next_day.KEY_UNPRICED


def test_recovery_skips_closed_sibling_and_finds_real_open():
    async def run():
        collection = SimpleNamespace(find_one=AsyncMock(side_effect=[{'id': 'duplicate'}, {'id': 'duplicate', 'status': 'CLOSED'}, {'id': 'real'}, None]))
        assert (await recoverable_trade(collection, 'U', datetime(2026, 9, 30)))['id'] == 'real'
        assert collection.find_one.call_args_list[2].args[0]['id'] == {'$nin': ['duplicate']}
    asyncio.run(run())


def test_quote_retry_then_success_and_stale_rejection():
    async def run():
        clock = SimpleNamespace(now=lambda: datetime(2026, 9, 30, 12))
        service = SimpleNamespace(get_market_status=AsyncMock(side_effect=[0, RuntimeError('temporary'), 123]))
        assert await resolve_exit_quote(service, 'NSE_FO|1', {}, clock) == (123., 'LIVE_LTP', 0.)
        assert service.get_market_status.await_count == 3
        service.get_market_status = AsyncMock(return_value=0)
        metadata = {'label': {'instrument_key': 'NSE_FO|1', 'ltp': 999, 'last_update_time': clock.now()-timedelta(seconds=3)}}
        assert await resolve_exit_quote(service, 'NSE_FO|1', metadata, clock) == (None, 'UNAVAILABLE', None)
    asyncio.run(run())


def test_quote_timeout_is_bounded(monkeypatch):
    async def run():
        from app.services import exit_quotes
        calls = []
        async def timeout(coro, timeout):
            calls.append(timeout)
            coro.close()
            raise asyncio.TimeoutError
        monkeypatch.setattr(exit_quotes.asyncio, 'wait_for', timeout)
        service = SimpleNamespace(get_market_status=AsyncMock())
        assert (await resolve_exit_quote(service, 'X', {}, SimpleNamespace(now=datetime.now)))[0] is None
        assert calls == [1., 1., 1.]
    asyncio.run(run())


def test_unpriced_exit_counts_once_and_locks_without_zero_profit():
    async def run():
        risk = RiskEngine('U', in_memory=True)
        risk._local_stats['pnl'] = -42
        await risk.record_unpriced_trade()
        assert await risk.get_stats() == {'trades': 1, 'pnl': -42, 'locked': True}
        assert not (await risk.can_trade())[0]
    asyncio.run(run())


def test_signal_journal_retries_same_id_and_bson_timestamp(tmp_path):
    async def run():
        t = trader(tmp_path)
        oid = ObjectId()
        record = {'_id': oid, 'timestamp': datetime(2026, 9, 30), 'signal_data': {'signal_id': str(oid)}}
        t._queue_signal(record)
        collection = SimpleNamespace(update_one=AsyncMock(side_effect=[TimeoutError(), None]))
        t._get_database = AsyncMock(return_value=SimpleNamespace(signals=collection))
        assert await t._persist_signal(record) is None
        assert str(oid) in t._pending_signals
        import json
        restored = json.loads(open(t._signal_journal).read())
        assert await t._persist_signal(restored[str(oid)]) == str(oid)
        assert not t._pending_signals
        for call in collection.update_one.call_args_list:
            assert call.args[0]['_id'] == oid
            assert isinstance(call.args[1]['$set']['timestamp'], datetime)
            assert 'signal_id' not in call.args[1]['$set']['signal_data']
    asyncio.run(run())


def test_tick_links_signal_before_trade_dispatch_and_unpriced_exit_is_not_repeated(tmp_path, monkeypatch):
    from app.models.trade import VirtualTrade, TradeType, TradeEntry, RiskParams
    from app.services.trade_lifecycle_manager import ActiveTradeContext
    from app.utils.clock import SimulationClock, IST
    monkeypatch.chdir(tmp_path)
    async def run():
        now = datetime(2026, 9, 30, 10, 4)
        t = UserTrader('URGENT_TEST', 'REPLAY_OFFLINE', {'PAPER_TRADING': True}, clock=SimulationClock(initial_time=now))
        t.analyzer.process_tick = lambda *args: {'signal': 'BUY_PUT', 'setup': 'TEST', 'confidence': 9}
        t.handle_signal = AsyncMock()
        ms = str(int(now.replace(tzinfo=IST).timestamp()*1000))
        tick = {'feeds': {t.target_symbol: {'ff': {'marketFF': {
            'ltpc': {'ltp': 53960}, 'marketOHLC': {'ohlc': [
                {'interval': 'I1', 'open': 53950, 'high': 53970, 'low': 53945, 'close': 53960, 'ts': ms}]}}}}}}
        await t._on_market_data_internal(tick)
        signal = t.handle_signal.call_args.args[0]
        oid = signal['signal_id']
        assert ObjectId.is_valid(oid)
        # Entry dispatch already has the reference even if Mongo task has not run.
        assert oid in t._pending_signals or any(str(d['_id']) == oid for d in t._memory_db.recorded_signals)
        await asyncio.sleep(0)
        saved = list(t._pending_signals.values()) + t._memory_db.recorded_signals
        assert saved
        assert all(record['signal_id'] == str(record['_id']) for record in saved)
        assert all('signal_id' not in record['signal_data'] for record in saved)
        trade = VirtualTrade(user_id='URGENT_TEST', symbol='NSE_FO|X', trade_type=TradeType.PUT,
            quantity=30, entry=TradeEntry(price=300, time=now, index_price=53860, signal_id=oid),
            risk_params=RiskParams(initial_sl=53950, trailing_sl=53950, target=53600))
        t.active_trade = ActiveTradeContext(trade, atr=50, sl=53950, target=53600, entry_order_id='ENTRY')
        t.execution_service.place_order = AsyncMock(return_value={'status': 'success', 'data': {'order_id': 'EXIT'}})
        await t._on_market_data_internal(tick)
        assert t.active_trade is None
        assert 'pricing_pending' not in trade.exit.model_dump()
        assert trade.exit.price is None and trade.pnl.absolute is None
        assert trade.exit.order_id == 'EXIT'
        stats = await t.risk_engine.get_stats()
        assert stats['trades'] == 1 and stats['locked']
        await t._on_market_data_internal(tick)
        assert t.execution_service.place_order.await_count == 1
        await asyncio.sleep(0)
    asyncio.run(run())
