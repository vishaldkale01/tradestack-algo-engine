"""Regressions derived from September 2026 session evidence; all services mocked."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import json

import pytest
from app.models.trade import VirtualTrade, TradeType
from app.services.trade_lifecycle_manager import ActiveTradeContext
from app.services.trading_manager import UserTrader
from app.services.fill_simulator import OrderBookFillSimulator, IndianDerivativesFeeEngine
from app.services.parquet_recorder import DuckDBParquetDataSource
from app.utils.clock import SimulationClock
from app.analyzer.context import MarketState
from app.analyzer.filters import apply_filters
from app.utils.candlesticks import check_volume_breakout


@pytest.mark.parametrize('confidence,expected', [(8,False),(9,True),(16,True),(None,False)])
def test_normal_signal_schema_reaches_risk_gate(confidence, expected):
    now=datetime(2026,9,28,14,7)
    risk=AsyncMock(return_value=(False,'STOP_TEST'))
    trader=SimpleNamespace(_signal_lock=asyncio.Lock(), active_trade=None, last_sl_time=now-timedelta(hours=1),
        clock=SimpleNamespace(now=lambda:now),config={'ENABLE_DYNAMIC_COOLDOWN':True},
        consecutive_losses=2,sl_cooldown_minutes=5,logger=MagicMock(),
        risk_engine=SimpleNamespace(can_trade=risk), audit_log=SimpleNamespace(log=AsyncMock()))
    asyncio.run(UserTrader.handle_signal(trader,{'signal':'BUY_PUT','setup':'VWAP_BOUNCE','confidence':confidence}))
    assert risk.called is expected


def _filter_context(**overrides):
    values = dict(
        state=MarketState(), timestamp=datetime(2026, 10, 6, 9, 36, 59),
        tf15_trend='BULLISH', adx=35.8, zscore=.95, current_regime='TRENDING',
        ema9=100, ema21=99, ema50=98, rsi=60, atr=30, current_price=100,
        upper_bb=120, alma9=100, last_candle={'open': 99, 'high': 101, 'low': 98, 'close': 100},
        df=__import__('pandas').DataFrame({'zscore20': [0, 0, 0, 0, 0],
                                         'high': [101] * 5, 'low': [98] * 5}),
        patterns={},
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def test_bullish_htf_blocks_strong_countertrend_put_reversal():
    ctx = _filter_context()
    signal, reason = apply_filters(ctx, 'BUY_PUT', 'DOUBLE_TOP', {}, MagicMock())
    assert signal == 'NEUTRAL'
    assert reason == 'REJECTED_BY_COUNTER_TREND_PUT_GUARD'
    assert ctx.state.rule_applied == 'RULE_1_PUT_GUARD'


def test_bullish_htf_blocks_weak_adx_countertrend_put_reversal():
    ctx = _filter_context(adx=21.64564506551736, current_regime='WEAK_TREND')
    signal, reason = apply_filters(ctx, 'BUY_PUT', 'DOUBLE_TOP', {}, MagicMock())
    assert signal == 'NEUTRAL'
    assert reason == 'REJECTED_BY_COUNTER_TREND_PUT_GUARD'


def test_documented_rsi_barrier_blocks_ema_aligned_overbought_call():
    ctx = _filter_context(rsi=73.9, tf15_trend='BULLISH', adx=41.4,
                          current_regime='PARABOLIC', ema9=101, ema21=100)
    signal, reason = apply_filters(ctx, 'BUY_CALL', 'EMA_RETEST', {}, MagicMock())
    assert signal == 'NEUTRAL'
    assert reason.startswith('Overbought Barrier: RSI=73.9')


def test_missing_index_volume_is_not_confirmation():
    candles = [{'volume': 0} for _ in range(20)]
    assert check_volume_breakout({'volume': 0}, candles) is False


def test_opposite_direction_is_blocked_immediately_after_exit():
    now = datetime(2026, 10, 6, 10, 21, 59)
    risk = AsyncMock(return_value=(True, 'OK'))
    trader = SimpleNamespace(
        _signal_lock=asyncio.Lock(), active_trade=None, last_sl_time=None,
        last_exit_time=now - timedelta(seconds=7), last_exit_direction='CALL',
        direction_flip_cooldown_minutes=2.0, post_exit_cooldown_minutes=2.0,
        clock=SimpleNamespace(now=lambda: now), config={}, consecutive_losses=0,
        sl_cooldown_minutes=5, logger=MagicMock(),
        risk_engine=SimpleNamespace(can_trade=risk), audit_log=SimpleNamespace(log=AsyncMock()),
    )
    result = asyncio.run(UserTrader.handle_signal(
        trader, {'signal': 'BUY_PUT', 'setup': 'DOUBLE_TOP', 'confidence': 11}
    ))
    assert result['event'] == 'REJECTED_BY_POST_EXIT_COOLDOWN'
    risk.assert_not_awaited()


def test_same_direction_reentry_is_blocked_immediately_after_exit():
    now = datetime(2026, 10, 6, 10, 35, 59)
    risk = AsyncMock(return_value=(True, 'OK'))
    trader = SimpleNamespace(
        _signal_lock=asyncio.Lock(), active_trade=None, last_sl_time=None,
        last_exit_time=now - timedelta(seconds=61), last_exit_direction='CALL',
        direction_flip_cooldown_minutes=2.0, post_exit_cooldown_minutes=2.0,
        clock=SimpleNamespace(now=lambda: now), config={}, consecutive_losses=0,
        sl_cooldown_minutes=5, logger=MagicMock(),
        risk_engine=SimpleNamespace(can_trade=risk), audit_log=SimpleNamespace(log=AsyncMock()),
    )
    result = asyncio.run(UserTrader.handle_signal(
        trader, {'signal': 'BUY_CALL', 'setup': 'EMA_RETEST', 'confidence': 7}
    ))
    assert result['event'] == 'REJECTED_BY_POST_EXIT_COOLDOWN'
    risk.assert_not_awaited()


def test_concurrent_signal_journal_flushes_use_atomic_unique_files(tmp_path):
    trader = SimpleNamespace(
        _signal_journal=str(tmp_path / 'signals.json'),
        _signal_journal_lock=asyncio.Lock(),
        _pending_signals={'a': {'value': 1}},
        logger=MagicMock(),
    )

    async def flush_twice():
        trader._save_signal_journal = lambda snapshot: UserTrader._save_signal_journal(trader, snapshot)
        await asyncio.gather(
            UserTrader._save_signal_journal_async(trader),
            UserTrader._save_signal_journal_async(trader),
        )

    asyncio.run(flush_twice())
    assert json.loads((tmp_path / 'signals.json').read_text()) == {'a': {'value': 1}}
    assert list(tmp_path.glob('*.tmp')) == []


@pytest.mark.parametrize('side', [TradeType.CALL,TradeType.PUT])
def test_profit_lock_has_distinct_reason(side):
    sign=1 if side==TradeType.CALL else -1
    trade=VirtualTrade(user_id='AUDIT',symbol='X',trade_type=side,quantity=30)
    trade.entry.price=100;trade.entry.index_price=1000
    ctx=ActiveTradeContext(trade,atr=20,sl=1000-sign*40,target=1000+sign*60)
    price=1000+sign*24
    ctx.update(price,price,price)
    assert ctx.update(ctx.current_sl,ctx.current_sl,ctx.current_sl)['reason']=='PROFIT_LOCK'


@pytest.mark.parametrize('side', [TradeType.CALL, TradeType.PUT])
def test_one_atr_move_protects_trade_at_break_even(side):
    sign = 1 if side == TradeType.CALL else -1
    trade = VirtualTrade(user_id='AUDIT', symbol='X', trade_type=side, quantity=30)
    trade.entry.price = 100
    trade.entry.index_price = 1000
    ctx = ActiveTradeContext(
        trade,
        atr=20,
        sl=1000 - sign * 40,
        target=1000 + sign * 60,
    )

    one_atr_price = 1000 + sign * 20
    actions = ctx.update(one_atr_price, one_atr_price, one_atr_price)

    assert ctx.be_moved is True
    assert ctx.is_partial_booked is False
    assert ctx.trailing_active is False
    assert ctx.current_sl == 1000
    assert actions['update_sl'] == 1000
    assert ctx.update(1000, 1000, 1000)['reason'] == 'BREAK_EVEN'


@pytest.mark.parametrize('metadata_key', ['NSE_FO|X','54100_PE'])
def test_option_tick_updates_quote_freshness_and_ignores_zero(tmp_path, monkeypatch,metadata_key):
    monkeypatch.chdir(tmp_path)
    clock=SimulationClock(initial_time=datetime(2026,9,28,10))
    trader=UserTrader('AUDIT','REPLAY_OFFLINE',{'PAPER_TRADING':True,'ENABLE_MARKET_DATA_RECORDER':False},clock=clock)
    metadata={'instrument_key':'NSE_FO|X','ltp':100,'last_update_time':None}
    trader.strike_metadata[metadata_key]=metadata
    async def run():
        await trader._on_market_data_internal({'feeds':{'NSE_FO|X':{'ltpc':{'ltp':125}}}})
        assert metadata['ltp']==125
        assert metadata['last_update_time']==clock.now()
        old_time=metadata['last_update_time'];clock.set_time(clock.now()+timedelta(seconds=5))
        await trader._on_market_data_internal({'feeds':{'NSE_FO|X':{'ltpc':{'ltp':0}}}})
        assert metadata['ltp']==125
        assert metadata['last_update_time']==old_time
    asyncio.run(run())


@pytest.mark.parametrize('side', ['BUY','SELL'])
def test_limit_never_crosses_price_cap(side):
    sim=OrderBookFillSimulator(latency_ms=0)
    sim.update_book('X',[{'bp':100,'bq':10,'ap':100,'aq':10},
                         {'bp':90,'bq':10,'ap':110,'aq':10}],ltp=100,recv_ts=100)
    result=asyncio.run(sim.place_order('X',side,30,'LIMIT',100))['fill']
    assert result.filled_qty==10
    assert result.remaining_qty==20
    assert result.avg_fill_price==100
    assert result.status=='PARTIALLY_FILLED'
    assert not result.impact_penalty_applied


def test_no_quote_repetition_or_stale_ltp_passive_fill():
    sim=OrderBookFillSimulator(latency_ms=0)
    quote=[{'bp':100,'bq':50,'ap':101,'aq':50}]
    sim.update_book('X',quote,ltp=99,recv_ts=100)
    order=asyncio.run(sim.place_order('X','BUY',30,'LIMIT',100))['data']['order_id']
    for t in range(101,150): sim.update_book('X',quote,ltp=99,recv_ts=t)
    assert order in sim.passive_orders
    assert not sim.fill_audit_log


def test_missing_depth_does_not_invent_price():
    sim=OrderBookFillSimulator(latency_ms=0)
    fill=asyncio.run(sim.place_order('MISSING','BUY',30,'MARKET'))['fill']
    assert fill.filled_qty==0
    assert fill.status=='REJECTED'
    assert fill.avg_fill_price==0


@pytest.mark.parametrize('when,stt', [
    (datetime(2026,2,28),15.0),
    (datetime(2026,3,1),15.0),
    (datetime(2026,4,1),22.5),
])
def test_historical_cost_rates_use_execution_date(when,stt):
    fees=IndianDerivativesFeeEngine.calculate_fees('SELL',250,60,trade_date=when.date())
    assert fees.stt==stt
    assert fees.exchange_txn_charge==pytest.approx(5.3295)


def test_raw_replay_emits_one_event_and_injects_clock(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    path=tmp_path/'ticks.parquet'
    payload=json.dumps({'feeds':{'A':{'ltpc':{'ltp':1}},'B':{'ltpc':{'ltp':2}}}})
    pq.write_table(pa.Table.from_pylist([
        dict(seq_id=2,recv_ts=200,recv_iso='b',instrument_key='A',raw_payload_json=payload),
        dict(seq_id=1,recv_ts=100,recv_iso='a',instrument_key='A',raw_payload_json=payload),
        dict(seq_id=1,recv_ts=100,recv_iso='a',instrument_key='B',raw_payload_json=payload),
    ]),path)
    source=DuckDBParquetDataSource(parquet_file_path=str(path),batch_size=1)
    received=[]
    async def collect(event): received.append(event)
    source.register_callback(collect);asyncio.run(source.start())
    assert [event['recv_ts'] for event in received]==[100,200]
    assert source.processed_records_count==2


def test_raw_replay_prefers_index_payload_when_deduplicating(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    path = tmp_path / 'index-preferred.parquet'
    option_payload = json.dumps({'feeds': {'NSE_FO|1': {'ltpc': {'ltp': 10}}}})
    index_payload = json.dumps({'feeds': {'NSE_INDEX|Nifty Bank': {
        'fullFeed': {'indexFF': {'ltpc': {'ltp': 100}}}
    }}})
    pq.write_table(pa.Table.from_pylist([
        dict(seq_id=1, recv_ts=100, recv_iso='a', instrument_key='NSE_FO|1', raw_payload_json=option_payload),
        dict(seq_id=1, recv_ts=100, recv_iso='a', instrument_key='NSE_INDEX|Nifty Bank', raw_payload_json=index_payload),
    ]), path)
    source = DuckDBParquetDataSource(parquet_file_path=str(path), batch_size=1)
    received = []
    async def collect(event): received.append(event)
    source.register_callback(collect)
    asyncio.run(source.start())
    assert list(received[0]['feeds']) == ['NSE_INDEX|Nifty Bank']


def test_raw_replay_fails_on_malformed_recorded_event_json(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    path=tmp_path/'invalid-ticks.parquet'
    pq.write_table(pa.Table.from_pylist([
        dict(seq_id=1,recv_ts=100,recv_iso='a',instrument_key='A',raw_payload_json='not-json'),
    ]),path)
    source=DuckDBParquetDataSource(parquet_file_path=str(path),batch_size=1)
    async def ignore(_event): pass
    source.register_callback(ignore)
    with pytest.raises(ValueError, match='Invalid raw market event JSON'):
        asyncio.run(source.start())
