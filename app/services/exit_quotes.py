"""Bounded exit quotes, preferring a fresh stream quote before REST waits."""
import asyncio
import math
import logging


async def resolve_exit_quote(service, symbol, metadata, clock, *, replay=False, logger=None):
    logger = logger or logging.getLogger(__name__)

    def cached():
        for meta in list(metadata.values()):
            if str(meta.get('instrument_key', '')).replace(':', '|') != symbol.replace(':', '|'):
                continue
            stamp, value = meta.get('last_update_time'), meta.get('ltp')
            if stamp is not None and positive(value):
                age = (clock.now() - stamp).total_seconds()
                if 0 <= age <= 2:
                    return float(value), 'CACHED_LTP', age
        return None

    def positive(value):
        return isinstance(value, (int, float)) and math.isfinite(value) and value > 0

    for attempt in range(3 if not replay else 1):
        quote = cached()
        if quote:
            return quote
        if not replay:
            try:
                value = await asyncio.wait_for(service.get_market_status(symbol), timeout=1.0)
                if positive(value):
                    return float(value), 'LIVE_LTP', 0.0
                logger.warning(f"[EXIT_QUOTE] {symbol} attempt {attempt + 1}/3: no valid REST price")
            except Exception as exc:
                # Log type, not exception text which may contain request credentials.
                logger.warning(f"[EXIT_QUOTE] {symbol} attempt {attempt + 1}/3: {type(exc).__name__}")
        quote = cached()
        if quote:
            return quote
        if not replay and attempt < 2:
            await asyncio.sleep(0.1 * 2 ** attempt)
    logger.warning(f"[EXIT_QUOTE] {symbol}: all fresh quote sources unavailable")
    return None, 'UNAVAILABLE', None
