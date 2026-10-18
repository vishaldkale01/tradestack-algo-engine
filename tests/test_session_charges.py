import asyncio
from datetime import date
import httpx
import pytest
from app.services.session_charges import SessionCharges
from app.services.fill_simulator import IndianDerivativesFeeEngine


def test_frozen_schedule_round_trip_and_sell_tax():
    costs = SessionCharges(date(2026, 9, 30))
    buy = costs.estimate('BUY', 1272, 30)
    sell = costs.estimate('SELL', 1243.9, 30)
    assert buy.stt == 0
    assert sell.stt == pytest.approx(55.9755)
    assert buy.total_fees + sell.total_fees == pytest.approx(136.053389554)
    snapshot = costs.snapshot()
    replay = IndianDerivativesFeeEngine.calculate_fees(
        'SELL', 1243.9, 30, trade_date=date(2024, 1, 1), schedule=snapshot['schedule'])
    assert replay.total_fees == sell.total_fees


def test_warmup_validation_only_two_requests_and_local_fills():
    costs = SessionCharges(date(2026, 9, 30))
    calls = []
    def handle(request):
        calls.append(request)
        side = request.url.params['transaction_type']
        total = costs.estimate(side, 100, 30).total_fees
        return httpx.Response(200, json={'data': {'charges': {'total': round(total, 2)}}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await costs.validate('secret-test-token', 'NSE_FO|123', 100, 30, client)
    asyncio.run(run())
    assert costs.validation['status'] == 'VALIDATED_ESTIMATE'
    assert len(calls) == 2
    for _ in range(10):
        assert costs.estimate('BUY', 110, 60).total_fees > 0
    assert len(calls) == 2
    assert 'secret-test-token' not in str(costs.snapshot())


@pytest.mark.parametrize('consistent', [True, False])
def test_explicit_broker_brokerage_adopted_only_when_both_sides_validate(consistent):
    costs = SessionCharges(date(2026, 10, 5))
    def handle(request):
        side = request.url.params['transaction_type']
        # Captured warmup totals from Oct 5, price 1522.45, qty 30.
        total = 55.92 if side == 'BUY' else 123.06
        brokerage = 30.0 if consistent or side == 'BUY' else 40.0
        return httpx.Response(200, json={'data': {'charges': {'total': total, 'brokerage': brokerage}}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await costs.validate('secret', 'NSE_FO|49411', 1522.45, 30, client)
    asyncio.run(run())
    assert costs.rates['brokerage'] == (30 if consistent else 20)
    assert costs.validation['status'] == ('VALIDATED_ESTIMATE' if consistent else 'LOCAL_ESTIMATE_BROKER_MISMATCH')
    if consistent:
        assert costs.validation['brokerage_adjusted_from_broker']
        assert all(abs(s['difference']) <= 0.10 for s in costs.validation['samples'])
        assert costs.estimate('BUY', 1522.45, 30).total_fees == pytest.approx(55.972897299)


@pytest.mark.parametrize('mode', ['mismatch', 'failure'])
def test_broker_mismatch_or_failure_retains_nonzero_labelled_estimate(mode):
    costs = SessionCharges(date(2026, 9, 30))
    def handle(request):
        if mode == 'failure':
            raise httpx.ReadTimeout('sensitive-error')
        return httpx.Response(200, json={'data': {'charges': {'total': 999}}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await costs.validate('secret', 'NSE_FO|123', 100, 30, client)
    asyncio.run(run())
    assert costs.validation['status'] != 'VALIDATED_ESTIMATE'
    assert costs.estimate('SELL', 100, 30).total_fees > 0
    assert 'sensitive-error' not in str(costs.snapshot())


def test_paper_exit_persists_net_costs_and_keeps_prior_partial_profit(monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from app.models.trade import VirtualTrade, TradeEntry, TradeType
    from app.services.trading_manager import UserTrader
    from app.services.trade_lifecycle_manager import ActiveTradeContext
    from app.utils.clock import SimulationClock, IST
    async def run():
        now = datetime(2026, 9, 30, 15, 21, tzinfo=IST)
        clock = SimulationClock(initial_recv_ts_ns=int(now.timestamp() * 1e9))
        trader = UserTrader('charge-test', 'REPLAY_TEST', {'PAPER_TRADING': True}, clock=clock)
        trade = VirtualTrade(user_id='charge-test', symbol='NSE_FO|123',
                             trade_type=TradeType.CALL, quantity=30,
                             entry=TradeEntry(price=100, order_id='PAPER_ENTRY'))
        trade.pnl.absolute = 300  # profit already booked on a partial exit
        trade.pnl.brokerage_est = 60  # entry + earlier partial-exit estimates
        trader.active_trade = ActiveTradeContext(trade, atr=10, sl=90, target=120, entry_order_id='PAPER_ENTRY')
        trader._persist_trade_update = AsyncMock(return_value=True)
        trader.risk_engine.record_trade = AsyncMock()
        monkeypatch.setattr('app.services.trading_manager.resolve_exit_quote', AsyncMock(return_value=(110, 'CACHED_LTP', 0)))
        message = {'feeds': {trader.target_symbol: {'fullFeed': {'indexFF': {
            'ltpc': {'ltp': 25000}, 'marketOHLC': {'ohlc': [{
                'interval': 'I1', 'ts': int(now.timestamp()*1000),
                'open': 25000, 'high': 25000, 'low': 25000, 'close': 25000}]}}}}}}
        await trader.on_market_data(message)
        assert trade.pnl.absolute == 600
        expected_cost = 60 + trader.session_charges.estimate('SELL', 110, 30).total_fees
        assert trade.pnl.brokerage_est == pytest.approx(expected_cost)
        assert trade.pnl.net_pnl == pytest.approx(600 - expected_cost)
        saved = trader._persist_trade_update.call_args.args[1]
        assert saved['pnl']['net_pnl'] == trade.pnl.net_pnl
        assert trader.active_trade is None
    asyncio.run(run())
