"""
app/utils/candlesticks.py
--------------------------
Single-candle and two/three-candle candlestick detection functions.
All functions are pure / stateless — they take candle dicts and return
bool/str values without modifying any external state.

Pattern definitions follow NCFM Technical Analysis Workbook standards.
"""

from typing import List, Dict, Any


# ---------------------------------------------------------------------------
# Candle Metrics Helper
# ---------------------------------------------------------------------------

def get_candle_metrics(candle: Dict[str, Any]) -> Dict[str, float]:
    """
    Calculate basic metrics for a single candle.
    Returns:
        Dict with keys: 'body', 'upper_wick', 'lower_wick', 'total_range', 'is_green'
    """
    open_p = candle['open']
    close_p = candle['close']
    high_p = candle['high']
    low_p = candle['low']

    body = abs(close_p - open_p)
    total_range = high_p - low_p
    is_green = close_p > open_p

    if is_green:
        upper_wick = high_p - close_p
        lower_wick = open_p - low_p
    else:
        upper_wick = high_p - open_p
        lower_wick = close_p - low_p

    return {
        "body": body,
        "upper_wick": upper_wick,
        "lower_wick": lower_wick,
        "total_range": total_range,
        "is_green": is_green,
        "high": high_p,
        "low": low_p,
        "close": close_p,
        "open": open_p
    }


# ---------------------------------------------------------------------------
# Single-Candle Patterns
# ---------------------------------------------------------------------------

def is_strong_candle(candle: Dict[str, Any]) -> str:
    """
    Check if candle is STRONG_BULL or STRONG_BEAR.
    Definition:
    - Body >= 60% of Total Range
    - Bullish: Close in top 25% of range
    - Bearish: Close in bottom 25% of range
    """
    m = get_candle_metrics(candle)
    if m['total_range'] == 0:
        return "NEUTRAL"

    body_pct = m['body'] / m['total_range']
    if body_pct < 0.6:
        return "NEUTRAL"

    # Check close position relative to range
    # Position: (Close - Low) / Range
    close_pos = (m['close'] - m['low']) / m['total_range']

    if m['is_green'] and close_pos >= 0.75:
        return "STRONG_BULL"
    elif not m['is_green'] and close_pos <= 0.25:
        return "STRONG_BEAR"

    return "NEUTRAL"


def is_hammer(candle: Dict[str, Any]) -> bool:
    """
    Bullish Hammer:
    - Lower Wick >= 2 * Body
    - Upper Wick <= 0.3 * Body (Tiny/No upper wick)
    - Body <= 0.3 * Total Range (Small body)
    """
    m = get_candle_metrics(candle)
    if m['total_range'] == 0: return False

    return (
        m['lower_wick'] >= 2 * m['body'] and
        m['upper_wick'] <= 0.3 * m['body'] and
        m['body'] <= 0.3 * m['total_range']
    )


def is_shooting_star(candle: Dict[str, Any]) -> bool:
    """
    Bearish Shooting Star:
    - Upper Wick >= 2 * Body
    - Lower Wick <= 0.3 * Body (Tiny/No lower wick)
    - Body <= 0.3 * Total Range (Small body)
    """
    m = get_candle_metrics(candle)
    if m['total_range'] == 0: return False

    return (
        m['upper_wick'] >= 2 * m['body'] and
        m['lower_wick'] <= 0.3 * m['body'] and
        m['body'] <= 0.3 * m['total_range']
    )


def is_doji(candle: Dict[str, Any]) -> bool:
    """
    Doji: The open and close prices must be almost identical, resulting in a very small or non-existent real body.
    """
    m = get_candle_metrics(candle)
    if m['total_range'] == 0: return True
    return m['body'] <= 0.05 * m['total_range']


# ---------------------------------------------------------------------------
# Two-Candle Patterns
# ---------------------------------------------------------------------------

def is_bullish_engulfing(current: Dict[str, Any], previous: Dict[str, Any]) -> bool:
    """
    Bullish Engulfing (NCFM Standard):
    The current GREEN candle must COMPLETELY eclipse the previous RED candle's body.
    - Previous candle: RED (bearish)
    - Current candle: GREEN (bullish)
    - Current Open STRICTLY BELOW Previous Close (gaps below or opens inside)
    - Current Close STRICTLY ABOVE Previous Open (surpasses the prior body top)
    Per NCFM TA Workbook: the white candle must 'engulf' the entire body of the prior
    black candle — equal boundaries do NOT qualify as a true engulfing pattern.
    """
    prev_m = get_candle_metrics(previous)
    curr_m = get_candle_metrics(current)

    if prev_m['is_green'] or not curr_m['is_green']:
        return False

    return (
        curr_m['open'] < prev_m['close'] and
        curr_m['close'] > prev_m['open']
    )


def is_bearish_engulfing(current: Dict[str, Any], previous: Dict[str, Any]) -> bool:
    """
    Bearish Engulfing (NCFM Standard):
    The current RED candle must COMPLETELY eclipse the previous GREEN candle's body.
    - Previous candle: GREEN (bullish)
    - Current candle: RED (bearish)
    - Current Open STRICTLY ABOVE Previous Close (gaps above or opens inside)
    - Current Close STRICTLY BELOW Previous Open (surpasses the prior body bottom)
    Per NCFM TA Workbook: the black candle must 'engulf' the entire body of the prior
    white candle — equal boundaries do NOT qualify as a true engulfing pattern.
    """
    prev_m = get_candle_metrics(previous)
    curr_m = get_candle_metrics(current)

    if not prev_m['is_green'] or curr_m['is_green']:
        return False

    return (
        curr_m['open'] > prev_m['close'] and
        curr_m['close'] < prev_m['open']
    )


def is_inside_bar(current: Dict[str, Any], previous: Dict[str, Any]) -> bool:
    """
    Inside Bar:
    - Current High < Previous High
    - Current Low > Previous Low
    """
    return (
        current['high'] < previous['high'] and
        current['low'] > previous['low']
    )


def is_piercing_pattern(current: Dict[str, Any], previous: Dict[str, Any]) -> bool:
    """
    Piercing Pattern (Bullish): A two-candle pattern in a downtrend where the second white candle
    gaps lower on the open but closes at least halfway into the prior black candle's body.
    """
    prev_m = get_candle_metrics(previous)
    curr_m = get_candle_metrics(current)

    if prev_m['is_green'] or not curr_m['is_green']:
        return False

    prev_midpoint = previous['close'] + (prev_m['body'] / 2)
    return (
        curr_m['open'] < previous['close'] and
        curr_m['close'] >= prev_midpoint
    )


def is_harami(current: Dict[str, Any], previous: Dict[str, Any]) -> str:
    """
    Harami: A two-candle pattern where the second smaller candle body is entirely contained
    within the vertical range of the previous larger candle body.
    Returns 'BULLISH', 'BEARISH', or 'NEUTRAL'
    """
    prev_m = get_candle_metrics(previous)
    curr_m = get_candle_metrics(current)

    prev_top = max(previous['open'], previous['close'])
    prev_bottom = min(previous['open'], previous['close'])
    curr_top = max(current['open'], current['close'])
    curr_bottom = min(current['open'], current['close'])

    if (curr_top <= prev_top) and (curr_bottom >= prev_bottom):
        if not prev_m['is_green'] and curr_m['is_green']:
            return "BULLISH"
        elif prev_m['is_green'] and not curr_m['is_green']:
            return "BEARISH"

    return "NEUTRAL"


# ---------------------------------------------------------------------------
# Three-Candle Patterns
# ---------------------------------------------------------------------------

def is_morning_star(current: Dict[str, Any], prev1: Dict[str, Any], prev2: Dict[str, Any]) -> bool:
    """
    Morning Star (Bullish): Three-candle pattern where a small "star" real body gaps away
    from the first large candle, followed by a third candle that closes well into the first session's real body.
    """
    p2_m = get_candle_metrics(prev2)
    curr_m = get_candle_metrics(current)

    if p2_m['is_green']: return False  # First candle must be red

    p2_body_bottom = min(prev2['open'], prev2['close'])
    p1_body_top = max(prev1['open'], prev1['close'])

    # Gap away from first large candle
    if p1_body_top >= p2_body_bottom: return False

    # Third candle must be green and close well into first session's body
    if not curr_m['is_green']: return False
    p2_midpoint = prev2['close'] + (p2_m['body'] / 2)

    if current['close'] < p2_midpoint: return False

    return True


def is_evening_star(current: Dict[str, Any], prev1: Dict[str, Any], prev2: Dict[str, Any]) -> bool:
    """
    Evening Star (Bearish): Three-candle pattern where a small "star" real body gaps away
    from the first large candle, followed by a third candle that closes well into the first session's real body.
    """
    p2_m = get_candle_metrics(prev2)
    curr_m = get_candle_metrics(current)

    if not p2_m['is_green']: return False  # First candle must be green

    p2_body_top = max(prev2['open'], prev2['close'])
    p1_body_bottom = min(prev1['open'], prev1['close'])

    # Gap away (up) from first large candle
    if p1_body_bottom <= p2_body_top: return False

    if curr_m['is_green']: return False
    p2_midpoint = prev2['open'] + (p2_m['body'] / 2)

    if current['close'] > p2_midpoint: return False

    return True


# ---------------------------------------------------------------------------
# Volume & Range Utilities
# ---------------------------------------------------------------------------

def is_range_compression(current: Dict[str, Any], recent_candles: List[Dict[str, Any]]) -> bool:
    """
    Range Compression (Consolidation):
    - Current Range < 50% of Average Range of last 5 candles
    """
    if not recent_candles:
        return False

    curr_range = current['high'] - current['low']

    ranges = [(c['high'] - c['low']) for c in recent_candles]
    avg_range = sum(ranges) / len(ranges)

    if avg_range == 0: return False

    return curr_range < 0.5 * avg_range


def get_volume_ratio(current: Dict[str, Any], recent_candles: List[Dict[str, Any]]) -> float:
    """
    Calculate the ratio of current volume to average volume of recent candles.
    """
    if len(recent_candles) < 5:
        return 1.0  # Neutral

    curr_vol = float(current.get('volume', 0))
    vols = [float(c.get('volume', 0)) for c in recent_candles]
    avg_vol = sum(vols) / len(vols)

    if curr_vol == 0 or avg_vol == 0:
        return 1.0

    return curr_vol / avg_vol


def check_volume_breakout(current: Dict[str, Any], recent_candles: List[Dict[str, Any]], multiplier: float = 1.2) -> bool:
    """
    Fake Breakout Filter:
    - Current Volume > Multiplier * SMA(Volume, 20)
    """
    if len(recent_candles) < 5:
        return False  # Insufficient evidence is not volume confirmation.

    vols = [float(c.get('volume', 0)) for c in recent_candles]
    avg_vol = sum(vols) / len(vols)

    curr_vol = float(current.get('volume', 0))

    if curr_vol == 0 or avg_vol == 0:
        return False  # Index feeds without volume cannot confirm a breakout.

    return curr_vol > multiplier * avg_vol
