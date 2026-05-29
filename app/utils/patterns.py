from typing import List, Dict, Any, Tuple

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
    # 1. Retrieve candlestick metrics (open, close, body, wick ranges, color) for the previous candle
    prev_m = get_candle_metrics(previous)
    
    # 2. Retrieve candlestick metrics (open, close, body, wick ranges, color) for the current candle
    curr_m = get_candle_metrics(current)

    # 3. Check sequence constraints: previous candle must be RED (bearish) and current candle must be GREEN (bullish).
    # If the previous is green or the current is not green, this is not a valid bullish engulfing setup.
    if prev_m['is_green'] or not curr_m['is_green']:
        return False # Return False immediately to skip further calculations
    
    # 4. Strict engulfing comparison: the body of the green candle must completely envelop the prior red body.
    # Current open must be strictly lower than previous close (curr_m['open'] < prev_m['close']).
    # Current close must be strictly higher than previous open (curr_m['close'] > prev_m['open']).
    # NCFM guidelines: equal body levels do NOT qualify as true engulfing.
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
    # 1. Retrieve candlestick metrics (open, close, body, wick ranges, color) for the previous candle
    prev_m = get_candle_metrics(previous)
    
    # 2. Retrieve candlestick metrics (open, close, body, wick ranges, color) for the current candle
    curr_m = get_candle_metrics(current)

    # 3. Check sequence constraints: previous candle must be GREEN (bullish) and current candle must be RED (bearish).
    # If the previous is red or the current is green, this is not a valid bearish engulfing setup.
    if not prev_m['is_green'] or curr_m['is_green']:
        return False # Return False immediately to skip further calculations
    
    # 4. Strict engulfing comparison: the body of the red candle must completely envelop the prior green body.
    # Current open must be strictly higher than previous close (curr_m['open'] > prev_m['close']).
    # Current close must be strictly lower than previous open (curr_m['close'] < prev_m['open']).
    # NCFM guidelines: equal body levels do NOT qualify as true engulfing.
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

def is_range_compression(current: Dict[str, Any], recent_candles: List[Dict[str, Any]]) -> bool:
    """
    Range Compression (Consolidation):
    - Current Range < 50% of Average Range of last 5 candles
    """
    if not recent_candles:
        return False
    
    curr_range = current['high'] - current['low']
    
    # Calculate Avg Range of last N candles (excluding current)
    ranges = [(c['high'] - c['low']) for c in recent_candles]
    avg_range = sum(ranges) / len(ranges)
    
    if avg_range == 0: return False

    return curr_range < 0.5 * avg_range

def get_volume_ratio(current: Dict[str, Any], recent_candles: List[Dict[str, Any]]) -> float:
    """
    Calculate the ratio of current volume to average volume of recent candles.
    """
    if len(recent_candles) < 5:
        return 1.0 # Neutral
    
    vols = [float(c.get('volume', 0)) for c in recent_candles]
    avg_vol = sum(vols) / len(vols)
    if avg_vol == 0: return 1.0
    
    curr_vol = float(current.get('volume', 0))
    return curr_vol / avg_vol

def check_volume_breakout(current: Dict[str, Any], recent_candles: List[Dict[str, Any]], multiplier: float = 1.2) -> bool:
    """
    Fake Breakout Filter:
    - Current Volume > Multiplier * SMA(Volume, 20)
    """
    if len(recent_candles) < 5: # Need some history
        return True # Default to True if not enough data to filter, or handle as neutral
    
    # Calculate SMA Volume
    vols = [float(c.get('volume', 0)) for c in recent_candles]
    avg_vol = sum(vols) / len(vols)
    
    curr_vol = float(current.get('volume', 0))
    
    return curr_vol > multiplier * avg_vol

def is_doji(candle: Dict[str, Any]) -> bool:
    """
    Doji: The open and close prices must be almost identical, resulting in a very small or non-existent real body.
    """
    m = get_candle_metrics(candle)
    if m['total_range'] == 0: return True
    return m['body'] <= 0.05 * m['total_range']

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

def is_morning_star(current: Dict[str, Any], prev1: Dict[str, Any], prev2: Dict[str, Any]) -> bool:
    """
    Morning Star (Bullish): Three-candle pattern where a small "star" real body gaps away 
    from the first large candle, followed by a third candle that closes well into the first session's real body.
    """
    p2_m = get_candle_metrics(prev2)
    p1_m = get_candle_metrics(prev1)
    curr_m = get_candle_metrics(current)
    
    if p2_m['is_green']: return False # First candle must be red
    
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
    p1_m = get_candle_metrics(prev1)
    curr_m = get_candle_metrics(current)
    
    if not p2_m['is_green']: return False # First candle must be green
    
    p2_body_top = max(prev2['open'], prev2['close'])
    p1_body_bottom = min(prev1['open'], prev1['close'])
    
    # Gap away (up) from first large candle
    if p1_body_bottom <= p2_body_top: return False
    
    if curr_m['is_green']: return False
    p2_midpoint = prev2['open'] + (p2_m['body'] / 2)
    
    if current['close'] > p2_midpoint: return False
    
    return True

def check_double_top_bottom(candles: List[Dict[str, Any]]) -> Tuple[bool, bool]:
    """
    Identifies if a Double Top (M) or Double Bottom (W) structure exists in the recent history.
    We look for two recent pivot highs/lows that are roughly equal (within 0.3% of each other).
    """
    if len(candles) < 20: 
        return False, False
        
    recent = candles[-30:] # Last 30 mins
    highs = [c['high'] for c in recent]
    lows = [c['low'] for c in recent]
    
    pivot_highs = []
    pivot_lows = []
    
    for i in range(2, len(recent)-2):
        if highs[i] > highs[i-1] and highs[i] > highs[i-2] and highs[i] > highs[i+1] and highs[i] > highs[i+2]:
            pivot_highs.append(highs[i])
        if lows[i] < lows[i-1] and lows[i] < lows[i-2] and lows[i] < lows[i+1] and lows[i] < lows[i+2]:
            pivot_lows.append(lows[i])
            
    is_double_top = False
    is_double_bottom = False
    
    if len(pivot_highs) >= 2:
        last_ph = pivot_highs[-1]
        prev_ph = pivot_highs[-2]
        # Must be within 0.3% (e.g. 150 points on 50,000)
        if abs(last_ph - prev_ph) / prev_ph < 0.003:
            is_double_top = True
            
    if len(pivot_lows) >= 2:
        last_pl = pivot_lows[-1]
        prev_pl = pivot_lows[-2]
        if abs(last_pl - prev_pl) / prev_pl < 0.003:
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
        
    recent = candles[-50:] # Look further back for H&S
    highs = [c['high'] for c in recent]
    lows = [c['low'] for c in recent]
    
    pivot_highs = []
    pivot_lows = []
    
    for i in range(2, len(recent)-2):
        if highs[i] > highs[i-1] and highs[i] > highs[i-2] and highs[i] > highs[i+1] and highs[i] > highs[i+2]:
            pivot_highs.append(highs[i])
        if lows[i] < lows[i-1] and lows[i] < lows[i-2] and lows[i] < lows[i+1] and lows[i] < lows[i+2]:
            pivot_lows.append(lows[i])
            
    is_hs_top = False
    is_hs_bottom = False
    
    if len(pivot_highs) >= 3:
        rs = pivot_highs[-1]
        head = pivot_highs[-2]
        ls = pivot_highs[-3]
        
        # Head must be highest
        if head > ls and head > rs:
            # Shoulders roughly equal (within 0.5%)
            if abs(ls - rs) / max(ls, rs) < 0.005:
                is_hs_top = True
                
    if len(pivot_lows) >= 3:
        rs = pivot_lows[-1]
        head = pivot_lows[-2]
        ls = pivot_lows[-3]
        
        # Head must be lowest
        if head < ls and head < rs:
            # Shoulders roughly equal (within 0.5%)
            if abs(ls - rs) / max(ls, rs) < 0.005:
                is_hs_bottom = True
                
    return is_hs_top, is_hs_bottom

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
        "strong_candle": is_strong_candle(current),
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
