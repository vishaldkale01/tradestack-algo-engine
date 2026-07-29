"""
app/utils/patterns.py
----------------------
Backward-compatible shim.

All candlestick and chart-pattern logic has been split into two focused modules:
  - app.utils.candlesticks  — single/two/three-candle pattern detection
  - app.utils.chart_patterns — multi-candle formations (Double Top/Bottom, H&S)

This file re-exports everything so existing callers continue to work without changes.
"""

from app.utils.candlesticks import (
    get_candle_metrics,
    is_strong_candle,
    is_hammer,
    is_shooting_star,
    is_doji,
    is_bullish_engulfing,
    is_bearish_engulfing,
    is_inside_bar,
    is_piercing_pattern,
    is_harami,
    is_morning_star,
    is_evening_star,
    is_range_compression,
    get_volume_ratio,
    check_volume_breakout,
)

from app.utils.chart_patterns import (
    check_double_top_bottom,
    check_head_and_shoulders,
)

from typing import List, Dict, Any


def identify_patterns(candles: List[Dict[str, Any]], key_levels: List[float] = None) -> Dict[str, Any]:
    """
    Main aggregator function to check for patterns on the latest candle.
    If key_levels provided, it checks if patterns occur AT those levels (Rejection).
    """
    if len(candles) < 2:
        return {}

    current = candles[-1]
    previous = candles[-2]

    # Recent history for averages
    history_5 = candles[-6:-1] if len(candles) >= 6 else candles[:-1]
    history_20 = candles[-21:-1] if len(candles) >= 21 else candles[:-1]

    # Pattern Basic Checks
    is_ham = is_hammer(current)
    is_ss = is_shooting_star(current)
    is_bull_eng = is_bullish_engulfing(current, previous)
    is_bear_eng = is_bearish_engulfing(current, previous)

    is_doji_candle = is_doji(current)
    is_piercing = is_piercing_pattern(current, previous)
    harami_status = is_harami(current, previous)

    is_m_star = False
    is_e_star = False
    if len(candles) >= 3:
        prev2 = candles[-3]
        is_m_star = is_morning_star(current, previous, prev2)
        is_e_star = is_evening_star(current, previous, prev2)

    is_dtop, is_dbottom = check_double_top_bottom(candles)
    is_hs_top, is_hs_bottom = check_head_and_shoulders(candles)

    # Mutual exclusion rules
    if is_hs_top:
        is_dtop = False
    if is_hs_bottom:
        is_dbottom = False

    if is_dtop and is_dbottom:
        if current['close'] >= previous['close']:
            is_dtop = False
        else:
            is_dbottom = False

    # Location Validation (Dynamic S/R Zone)
    # The book defines support/resistance as 'zones', not exact prices. Use 0.05% buffer (~25 pts on Bank Nifty)
    ham_rejected_level = False
    ss_rejected_level = False
    zone_buffer = current['close'] * 0.0005

    if key_levels:
        for lvl in key_levels:
            if is_ham and abs(current['low'] - lvl) < zone_buffer:
                ham_rejected_level = True
            if is_ss and abs(current['high'] - lvl) < zone_buffer:
                ss_rejected_level = True

    result = {
        "strong_candle": "NEUTRAL" if is_doji_candle else is_strong_candle(current),
        "is_hammer": is_ham,
        "ham_at_level": ham_rejected_level,
        "is_shooting_star": is_ss,
        "ss_at_level": ss_rejected_level,
        "is_bullish_engulfing": is_bull_eng,
        "is_bearish_engulfing": is_bear_eng,
        "is_inside_bar": is_inside_bar(current, previous),
        "is_range_compression": is_range_compression(current, history_5),
        "has_volume_support": check_volume_breakout(current, history_20, multiplier=1.2),
        "volume_ratio": get_volume_ratio(current, history_20),
        "is_doji": is_doji_candle,
        "is_piercing_pattern": is_piercing,
        "harami": harami_status,
        "is_morning_star": is_m_star,
        "is_evening_star": is_e_star,
        "is_double_top": is_dtop,
        "is_double_bottom": is_dbottom,
        "is_hs_top": is_hs_top,
        "is_hs_bottom": is_hs_bottom
    }

    return result
