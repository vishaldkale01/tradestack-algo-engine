from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo
IST = ZoneInfo("Asia/Kolkata")
from app.analyzer.opening_range import opening_candidate


def context():
    start = datetime(2026, 10, 9, 9, 20, tzinfo=IST)
    return SimpleNamespace(timestamp=start + timedelta(minutes=6),
        state=SimpleNamespace(candles=[dict(timestamp=start + timedelta(minutes=i), high=100, low=90) for i in range(5)], orb={}),
        adx=35, tf5_trend="BULLISH", tf15_trend="BULLISH", ema9=99, ema21=95, current_price=101, vwap=98)


def test_complete_range_allows_breakout_and_entry_limit_resets_next_day():
    ctx = context()
    config = {"ENABLE_OPENING_RANGE_ENTRY": True}
    assert opening_candidate(ctx, config)[0] == "BUY_CALL"
    ctx.state.orb["entry_date"] = ctx.timestamp.date()
    assert opening_candidate(ctx, config)[1] == "OPENING_ENTRY_ALREADY_USED"
    ctx.state.orb["entry_date"] -= timedelta(days=1)
    assert opening_candidate(ctx, config)[0] == "BUY_CALL"


def test_missing_minute_and_prior_date_cannot_build_range():
    ctx = context()
    config = {"ENABLE_OPENING_RANGE_ENTRY": True}
    ctx.state.candles[0]["timestamp"] -= timedelta(days=1)
    assert opening_candidate(ctx, config)[1] == "INCOMPLETE_OPENING_RANGE"


def test_range_must_finish_before_entry():
    ctx = context()
    ctx.timestamp -= timedelta(minutes=3)
    assert opening_candidate(ctx, {"ENABLE_OPENING_RANGE_ENTRY": True})[1] == "OUTSIDE_OPENING_WINDOW"
