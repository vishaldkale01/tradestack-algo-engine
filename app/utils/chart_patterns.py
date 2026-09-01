"""
app/utils/chart_patterns.py
----------------------------
Multi-candle chart formation detection: Double Top/Bottom, Head & Shoulders.
These functions require a sequence of candles (price history) and return
booleans based on structural pivot analysis.

All logic follows NCFM Technical Analysis standards.
"""

from typing import List, Dict, Any, Tuple


def check_double_top_bottom(candles: List[Dict[str, Any]]) -> Tuple[bool, bool]:
    """
    Identifies if a Double Top (M) or Double Bottom (W) structure exists in the recent history
    AND the current close price is within a valid breakout or rebound zone.
    We look for two recent pivot highs/lows that are roughly equal (within 0.3% of each other).
    """
    if len(candles) < 20:
        return False, False

    recent = candles[-30:]  # Last 30 mins
    highs = [c['high'] for c in recent]
    lows = [c['low'] for c in recent]
    closes = [c['close'] for c in recent]
    current_close = closes[-1]

    pivot_highs_idx = []
    pivot_lows_idx = []

    for i in range(2, len(recent) - 2):
        if highs[i] > highs[i-1] and highs[i] > highs[i-2] and highs[i] > highs[i+1] and highs[i] > highs[i+2]:
            pivot_highs_idx.append(i)
        if lows[i] < lows[i-1] and lows[i] < lows[i-2] and lows[i] < lows[i+1] and lows[i] < lows[i+2]:
            pivot_lows_idx.append(i)

    is_double_top = False
    is_double_bottom = False

    if len(pivot_highs_idx) >= 2:
        ph1_idx = pivot_highs_idx[-2]
        ph2_idx = pivot_highs_idx[-1]
        ph1 = highs[ph1_idx]
        ph2 = highs[ph2_idx]
        # Must be within 0.3% (e.g. 150 points on 50,000)
        if abs(ph2 - ph1) / ph1 < 0.003:
            # Found a double top structure. Now validate the close price zone.
            resistance_val = (ph1 + ph2) / 2.0
            # Neckline is the lowest low between the two peaks
            neckline_val = min(lows[ph1_idx:ph2_idx + 1])

            # Valid zones:
            # 1. Resistance Rebound: close is near resistance AND showing confirmed bearish rejection
            is_near_resistance = resistance_val * 0.995 <= current_close <= resistance_val * 1.002
            has_bearish_confirmation = (current_close < recent[-1]['open']) or (current_close < closes[-2])
            
            # 2. Neckline Breakdown: close is breaking below neckline
            is_neckline_breakdown = current_close <= neckline_val * 1.001 and (current_close < recent[-1]['open'])

            if (is_near_resistance and has_bearish_confirmation) or is_neckline_breakdown:
                is_double_top = True

    if len(pivot_lows_idx) >= 2:
        pl1_idx = pivot_lows_idx[-2]
        pl2_idx = pivot_lows_idx[-1]
        pl1 = lows[pl1_idx]
        pl2 = lows[pl2_idx]
        # Must be within 0.3%
        if abs(pl2 - pl1) / pl1 < 0.003:
            # Found a double bottom structure. Validate close price zone.
            support_val = (pl1 + pl2) / 2.0
            # Neckline is the highest high between the two bottoms
            neckline_val = max(highs[pl1_idx:pl2_idx + 1])

            # Valid zones:
            # 1. Support Rebound: close is near support AND showing confirmed bullish rejection
            is_near_support = support_val * 0.998 <= current_close <= support_val * 1.005
            has_bullish_confirmation = (current_close > recent[-1]['open']) or (current_close > closes[-2])
            
            # 2. Neckline Breakout: close is breaking above neckline
            is_neckline_breakout = current_close >= neckline_val * 0.999 and (current_close > recent[-1]['open'])

            if (is_near_support and has_bullish_confirmation) or is_neckline_breakout:
                is_double_bottom = True

    return is_double_top, is_double_bottom


def check_head_and_shoulders(candles: List[Dict[str, Any]]) -> Tuple[bool, bool]:
    """
    Identifies if a Head and Shoulders (Top Reversal) or Inverse H&S (Bottom Reversal)
    structure exists in the recent history.
    Requires 3 peaks (L_Shoulder, Head, R_Shoulder) where Head is highest/lowest,
    and shoulders are roughly equal.
    """
    if len(candles) < 30:
        return False, False

    recent = candles[-50:]  # Look further back for H&S
    highs = [c['high'] for c in recent]
    lows = [c['low'] for c in recent]
    closes = [c['close'] for c in recent]
    current_close = closes[-1]

    pivot_highs_idx = []
    pivot_lows_idx = []

    for i in range(2, len(recent) - 2):
        if highs[i] > highs[i-1] and highs[i] > highs[i-2] and highs[i] > highs[i+1] and highs[i] > highs[i+2]:
            pivot_highs_idx.append(i)
        if lows[i] < lows[i-1] and lows[i] < lows[i-2] and lows[i] < lows[i+1] and lows[i] < lows[i+2]:
            pivot_lows_idx.append(i)

    is_hs_top = False
    is_hs_bottom = False

    if len(pivot_highs_idx) >= 3:
        rs_idx = pivot_highs_idx[-1]
        head_idx = pivot_highs_idx[-2]
        ls_idx = pivot_highs_idx[-3]

        rs = highs[rs_idx]
        head = highs[head_idx]
        ls = highs[ls_idx]

        # Head must be highest
        if head > ls and head > rs:
            # Shoulders roughly equal (within 0.5%)
            if abs(ls - rs) / max(ls, rs) < 0.005:
                # Found a Head & Shoulders Top. Now validate neckline breakout.
                # Trough 1 is the lowest low between Left Shoulder and Head
                t1_val = min(lows[ls_idx:head_idx + 1])
                # Trough 2 is the lowest low between Head and Right Shoulder
                t2_val = min(lows[head_idx:rs_idx + 1])

                # Neckline level is the average of the two troughs
                neckline_val = (t1_val + t2_val) / 2.0

                # Breakdown Check: close is breaking or retesting neckline
                if neckline_val * 0.997 <= current_close <= neckline_val * 1.002:
                    is_hs_top = True

    if len(pivot_lows_idx) >= 3:
        rs_idx = pivot_lows_idx[-1]
        head_idx = pivot_lows_idx[-2]
        ls_idx = pivot_lows_idx[-3]

        rs = lows[rs_idx]
        head = lows[head_idx]
        ls = lows[ls_idx]

        # Head must be lowest
        if head < ls and head < rs:
            # Shoulders roughly equal (within 0.5%)
            if abs(ls - rs) / max(ls, rs) < 0.005:
                # Found an Inverse H&S. Validate neckline breakout.
                # Peak 1 is the highest high between Left Shoulder and Head
                p1_val = max(highs[ls_idx:head_idx + 1])
                # Peak 2 is the highest high between Head and Right Shoulder
                p2_val = max(highs[head_idx:rs_idx + 1])

                # Neckline level is the average of the two peaks
                neckline_val = (p1_val + p2_val) / 2.0

                # Breakout Check: close is breaking or retesting neckline
                if neckline_val * 0.998 <= current_close <= neckline_val * 1.003:
                    is_hs_bottom = True

    return is_hs_top, is_hs_bottom
