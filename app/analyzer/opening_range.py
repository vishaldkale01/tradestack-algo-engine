"""Opening entry checks using complete, same-session recorded candles."""
from datetime import datetime, time, timedelta
from app.utils.timezone import to_ist


def opening_candidate(ctx, config):
    if not config.get("ENABLE_OPENING_RANGE_ENTRY", False):
        return None, "DISABLED"
    now = to_ist(ctx.timestamp)
    start = datetime.combine(now.date(), time.fromisoformat(config.get("OPENING_RANGE_START", "09:20")), tzinfo=now.tzinfo)
    finish = start + timedelta(minutes=5)
    end = time.fromisoformat(config.get("OPENING_RANGE_END", "10:00"))
    if now < finish or now.time() > end:
        return None, "OUTSIDE_OPENING_WINDOW"
    candles = {}
    for candle in ctx.state.candles:
        stamp = candle.get("timestamp")
        if not isinstance(stamp, datetime):
            continue
        stamp = to_ist(stamp).replace(second=0, microsecond=0)
        if start <= stamp < finish and stamp < now.replace(second=0, microsecond=0):
            candles[stamp] = candle
    if any(start + timedelta(minutes=i) not in candles for i in range(5)):
        return None, "INCOMPLETE_OPENING_RANGE"
    if ctx.state.orb.get("entry_date") == now.date():
        return None, "OPENING_ENTRY_ALREADY_USED"
    if ctx.adx < float(config.get("OPENING_TREND_MIN_ADX", 30)):
        return None, "OPENING_ADX_NOT_CONFIRMED"
    high = max(float(c["high"]) for c in candles.values())
    low = min(float(c["low"]) for c in candles.values())
    if (ctx.tf5_trend == ctx.tf15_trend == "BULLISH" and ctx.ema9 > ctx.ema21
            and ctx.current_price > high and ctx.current_price > ctx.vwap):
        return "BUY_CALL", "OPENING_BREAKOUT_CONFIRMED"
    if (ctx.tf5_trend == ctx.tf15_trend == "BEARISH" and ctx.ema9 < ctx.ema21
            and ctx.current_price < low and ctx.current_price < ctx.vwap):
        return "BUY_PUT", "OPENING_BREAKOUT_CONFIRMED"
    return None, "OPENING_BREAKOUT_OR_ALIGNMENT_NOT_CONFIRMED"
