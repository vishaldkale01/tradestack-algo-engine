import asyncio
from datetime import datetime, timedelta
from unittest.mock import MagicMock, AsyncMock

import pytest

from app.analyzer.context import MarketState
from app.analyzer.indicators import calculate_vwap
from app.services.trading_manager import UserTrader
from app.utils.clock import SimulationClock, IST


def test_vwap_replaces_cumulative_candle_and_resets_session():
    state = MarketState()
    timestamp = datetime(2026, 10, 1, 10)
    def candle(at, price, volume):
        return dict(timestamp=at, high=price, low=price, close=price, volume=volume)
    assert calculate_vwap(state, candle(timestamp, 100, 10)) == 100
    assert calculate_vwap(state, candle(timestamp, 110, 20)) == 110
    assert state.vwap['cum_vol'] == 20
    assert calculate_vwap(state, candle(timestamp + timedelta(minutes=1), 120, 20)) == 115
    assert calculate_vwap(state, candle(timestamp + timedelta(days=1), 130, 10)) == 130
    assert state.vwap['cum_vol'] == 10


def test_public_callback_retains_stream_greeks_without_price_and_volume_alias():
    async def scenario():
        now = datetime(2026, 10, 1, 10, tzinfo=IST)
        trader = UserTrader('metadata-test', 'REPLAY_TEST', {'PAPER_TRADING': True}, clock=SimulationClock(initial_time=now))
        trader.logger = MagicMock()
        meta = {'instrument_key': 'NSE_FO|123', 'delta': .5, 'theta': -20}
        trader.strike_metadata = {'26000_CE': meta}
        await trader.on_market_data({'feeds': {'NSE_FO|123': {'fullFeed': {'marketFF': {'optionGreeks': {'delta': .6, 'gamma': .01}, 'iv': .12}}}}})
        assert meta['delta'] == .6
        assert meta['theta'] == -20
        assert meta['iv'] == .12
        assert meta['iv_unit'] == 'fraction'
        assert meta['greeks_source']['delta'] == 'STREAM'
        assert meta['greeks_updated_at']['delta'] == now.isoformat()
        index_feed = {'ltpc': {'ltp': 26000}, 'marketOHLC': {'ohlc': [dict(interval='I1', ts=int(now.timestamp()*1000), open=26000, high=26001, low=25999, close=26000, vol=123)]}}
        await trader.on_market_data({'feeds': {trader.target_symbol: {'fullFeed': {'indexFF': index_feed}}}})
        state = trader.analyzer._get_state(trader.target_symbol)
        assert state.candles[-1]['volume'] == 123
    asyncio.run(scenario())


@pytest.mark.parametrize('lots,multiplier,expected', [(1, .5, 0), (3, .5, 30), (2, 1, 60)])
def test_shared_entry_sizing_never_rounds_risk_up(lots, multiplier, expected):
    async def scenario():
        trader = UserTrader('size-test', 'REPLAY_TEST', {'PAPER_TRADING': True, 'lots': lots}, clock=SimulationClock(initial_time=datetime(2026, 10, 1, 10, tzinfo=IST)))
        trader.logger = MagicMock()
        trader.lot_size = 30
        trader.risk_engine.can_trade = AsyncMock(return_value=(True, 'OK'))
        trader.strike_map = {'26000_CE': 'NSE_FO|123'}
        trader.strike_metadata = {'26000_CE': {'instrument_key': 'NSE_FO|123', 'type': 'CE', 'delta': .65, 'ltp': 100}}
        trader.execution_service.place_order = AsyncMock(return_value={'status': 'error'})
        result = await trader.handle_signal(dict(signal='BUY_CALL', entry_price=26000, confidence=8, size_multiplier=multiplier))
        if expected == 0:
            assert result["event"] == "REJECTED_BY_SIZING"
            trader.execution_service.place_order.assert_not_awaited()
            return
        call = trader.execution_service.place_order.call_args
        assert call is not None
        assert call.kwargs.get('quantity', call.args[2] if len(call.args) > 2 else None) == expected
    asyncio.run(scenario())
