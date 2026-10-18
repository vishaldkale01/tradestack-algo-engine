import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from app.services.exit_quotes import resolve_exit_quote
from app.services.trading_manager import UserTrader
from app.services.audit_logger import AuditLogger
from app.utils.clock import SimulationClock
from app.models.trade import TradeExit


def test_fresh_stream_quote_never_waits_for_rest():
    async def run():
        clock = SimulationClock(initial_time=datetime(2026,10,1,10,34,21))
        service = SimpleNamespace(get_market_status=AsyncMock(side_effect=TimeoutError))
        meta = {'X': {'instrument_key': 'NSE_FO|49423', 'ltp': 1395.,
                      'last_update_time': clock.now()-timedelta(seconds=1.5)}}
        assert await resolve_exit_quote(service, 'NSE_FO|49423', meta, clock) == (1395., 'CACHED_LTP', 1.5)
        service.get_market_status.assert_not_awaited()
    asyncio.run(run())


def test_stream_cache_refreshes_while_lifecycle_waits_and_ignores_zero():
    async def run():
        t = UserTrader.__new__(UserTrader)
        t.clock = SimulationClock(initial_time=datetime(2026,10,1,10,34,21))
        t.access_token = 'LIVE_TEST'
        t.strike_metadata = {'X': {'instrument_key': 'NSE_FO|49423', 'ltp': 10,
                                  'last_update_time': t.clock.now()-timedelta(seconds=30)}}
        t._market_data_lock = asyncio.Lock()
        t._on_market_data_internal = AsyncMock()
        await t._market_data_lock.acquire()
        tick = {'feeds': {'NSE_FO|49423': {'ff': {'marketFF': {'ltpc': {'ltp': 1395.}}}}}}
        task = asyncio.create_task(t.on_market_data(tick))
        await asyncio.sleep(0)
        assert t.strike_metadata['X']['ltp'] == 1395.
        assert t.strike_metadata['X']['last_update_time'] == t.clock.now()
        t._on_market_data_internal.assert_not_awaited()
        service = SimpleNamespace(get_market_status=AsyncMock())
        assert (await resolve_exit_quote(service,'NSE_FO|49423',t.strike_metadata,t.clock))[0] == 1395.
        t._refresh_stream_quotes({'feeds': {'NSE_FO|49423': {'ltpc': {'ltp': 0}}}})
        assert t.strike_metadata['X']['ltp'] == 1395.
        t._market_data_lock.release()
        await task
        t._on_market_data_internal.assert_awaited_once()
    asyncio.run(run())


def test_strategy_skips_identical_candles_but_evaluates_intraminute_updates(tmp_path, monkeypatch):
    from app.utils.clock import IST

    monkeypatch.chdir(tmp_path)

    async def run():
        now = datetime(2026, 10, 1, 10, 0)
        trader = UserTrader(
            "CANDLE_DEDUPE",
            "REPLAY_TEST",
            {"PAPER_TRADING": True},
            clock=SimulationClock(initial_time=now),
        )
        trader.analyzer.process_tick = MagicMock(return_value={})

        def tick_for(candle_time):
            stamp = str(int(candle_time.replace(tzinfo=IST).timestamp() * 1000))
            return {"feeds": {trader.target_symbol: {"ff": {"indexFF": {
                "ltpc": {"ltp": 55000},
                "marketOHLC": {"ohlc": [{
                    "interval": "I1", "open": 54990, "high": 55010,
                    "low": 54980, "close": 55000, "ts": stamp,
                }]},
            }}}}}

        first = tick_for(now - timedelta(minutes=1))
        await trader._on_market_data_internal(first)
        await trader._on_market_data_internal(first)
        import copy
        revised = copy.deepcopy(first)
        revised["feeds"][trader.target_symbol]["ff"]["indexFF"]["marketOHLC"]["ohlc"][0]["close"] = 55005
        await trader._on_market_data_internal(revised)
        await trader._on_market_data_internal(tick_for(now))

        assert trader.analyzer.process_tick.call_count == 3
        assert trader.evaluations_count == 3

    asyncio.run(run())


def test_quote_failure_diagnostics_and_schema():
    async def run():
        log = MagicMock()
        service = SimpleNamespace(get_market_status=AsyncMock(side_effect=TimeoutError('secret')))
        assert (await resolve_exit_quote(service,'X',{},SimpleNamespace(now=datetime.now),logger=log))[0] is None
        messages = ' '.join(c.args[0] for c in log.warning.call_args_list)
        assert 'TimeoutError' in messages and 'secret' not in messages
        assert 'pricing_pending' not in TradeExit().model_dump()
    asyncio.run(run())


def test_audit_failure_retries_same_id_without_losing_reason(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    async def run():
        collection = SimpleNamespace(update_one=AsyncMock(side_effect=[TimeoutError(),None]))
        audit = AuditLogger('TEST',AsyncMock(return_value=SimpleNamespace(audit_logs=collection)))
        await audit.log('SIGNAL_REJECTED',details={'signal_id':'S','reason':'RISK_LOCKED'})
        assert 'RISK_LOCKED' in audit.path.read_text()
        assert collection.update_one.await_count == 0  # tick path is not blocked on Mongo
        for _ in range(20):
            if collection.update_one.await_count:
                break
            await asyncio.sleep(.001)
        assert collection.update_one.await_count == 1
        await audit.flush()
        calls=collection.update_one.call_args_list
        assert len(calls) == 2 and calls[0].args[0] == calls[1].args[0]
        assert audit.path.read_text() == '{}'
    asyncio.run(run())


def test_old_trade_journal_preserves_dates_and_does_not_reintroduce_schema():
    from app.services.persistence_safety import write_trade
    async def run():
        collection = SimpleNamespace(update_one=AsyncMock())
        payload = {'id':'T','_id':'trade:T','created_at':'2026-10-01T10:00:00',
                   'exit':{'time':'2026-10-01T10:05:00','pricing_pending':True}}
        await write_trade(collection,'T',payload)
        saved=collection.update_one.call_args.args[1]['$set']
        assert '_id' not in saved and 'pricing_pending' not in saved['exit']
        assert isinstance(saved['created_at'],datetime) and isinstance(saved['exit']['time'],datetime)
        assert payload['exit']['pricing_pending']  # caller/outbox snapshot untouched
    asyncio.run(run())


def test_reconciliation_requires_evidence_and_does_not_invent_price():
    import importlib.util
    from pathlib import Path
    path=Path(__file__).resolve().parents[1]/'scripts/reconcile_exit_price.py'
    spec=importlib.util.spec_from_file_location('exit_reconciliation_test',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    trade={'status':'CLOSED','entry':{'price':100},'quantity':30,
           'exit':{'order_id':'PAPER_X','ltp_source':'UNAVAILABLE','price':None}}
    import pytest
    with pytest.raises(ValueError): module.reconciliation_plan(trade,0,'recorded evidence')
    with pytest.raises(ValueError): module.reconciliation_plan(trade,110,'')
    plan=module.reconciliation_plan(trade,110,'recorded evidence')
    assert plan['pnl.absolute']==300 and plan['exit.price']==110
    assert trade['exit']['price'] is None


def test_risk_store_failure_after_exit_never_resends_order(tmp_path, monkeypatch):
    from app.models.trade import VirtualTrade, TradeType, TradeEntry, RiskParams
    from app.services.trade_lifecycle_manager import ActiveTradeContext
    from app.utils.clock import IST
    monkeypatch.chdir(tmp_path)
    async def run():
        now=datetime(2026,10,1,10,34)
        t=UserTrader('RISK_FAILURE','REPLAY_TEST',{'PAPER_TRADING':True},clock=SimulationClock(initial_time=now))
        trade=VirtualTrade(user_id=t.user_id,symbol='NSE_FO|X',trade_type=TradeType.PUT,quantity=30,
            entry=TradeEntry(price=300,time=now,index_price=53860),
            risk_params=RiskParams(initial_sl=53950,trailing_sl=53950,target=53600))
        t.active_trade=ActiveTradeContext(trade,atr=50,sl=53950,target=53600,entry_order_id='ENTRY')
        t.execution_service.place_order=AsyncMock(return_value={'status':'success','data':{'order_id':'EXIT'}})
        t.risk_engine.record_unpriced_trade=AsyncMock(side_effect=ConnectionError('redis unavailable'))
        t.analyzer.process_tick=lambda *args: None
        stamp=str(int(now.replace(tzinfo=IST).timestamp()*1000))
        tick={'feeds':{t.target_symbol:{'ff':{'marketFF':{'ltpc':{'ltp':53960},
             'marketOHLC':{'ohlc':[{'interval':'I1','open':53950,'high':53970,'low':53945,'close':53960,'ts':stamp}]}}}}}}
        await t._on_market_data_internal(tick)
        assert t.active_trade is None and trade.status=='CLOSED'
        assert t.risk_engine._local_stats['locked']
        await t._on_market_data_internal(tick)
        assert t.execution_service.place_order.await_count==1
        events={record['event'] for record in t._memory_db.recorded_audit_logs}
        assert 'EXIT_RISK_ACCOUNTING_FAILED' in events and 'EXIT_PRICE_UNAVAILABLE' in events
    asyncio.run(run())


def test_unpriced_block_survives_ttl_and_generic_reset():
    from app.services.risk_engine import RiskEngine
    from app.utils.clock import SimulationClock
    async def run():
        clock=SimulationClock(initial_time=datetime(2026,10,1,10))
        risk=RiskEngine('PERSISTENT',clock=clock,in_memory=True)
        await risk.record_unpriced_trade()
        clock.set_time(datetime(2026,10,2,12))
        assert (await risk.get_stats())['locked'] is True
        await risk.reset()
        assert (await risk.get_stats())['locked'] is True
    asyncio.run(run())


def test_corrupt_signal_journal_does_not_abort_startup(tmp_path,monkeypatch):
    monkeypatch.chdir(tmp_path)
    journal=tmp_path/'scratch'/'outbox_CORRUPT.json.signals'
    journal.parent.mkdir(parents=True)
    journal.write_text('{truncated')
    t=UserTrader('CORRUPT','REPLAY_OFFLINE',{'PAPER_TRADING':True},clock=SimulationClock(initial_time=datetime(2026,10,1,9,15)))
    assert t._pending_signals == {}
    assert journal.exists()  # preserve the unreadable file for inspection
