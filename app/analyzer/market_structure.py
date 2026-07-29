"""
analyzer/market_structure.py
----------------------------
Detect pivot points, Dow Theory trend bias, and oscillator divergence.
Pure analytical functions operating on arrays/DataFrames.
"""

from typing import List, Tuple
import numpy as np
import pandas as pd

def get_pivots_with_indices(series: np.ndarray, is_high: bool) -> List[Tuple[int, float]]:
    """
    Using a 5-bar fractal window: 2 bars on each side for professional use
    """
    pivots = []
    for i in range(2, len(series) - 2):
        if is_high:
            if series[i] > series[i-1] and series[i] > series[i-2] and series[i] > series[i+1] and series[i] > series[i+2]:
                pivots.append((i, series[i]))
        else:
            if series[i] < series[i-1] and series[i] < series[i-2] and series[i] < series[i+1] and series[i] < series[i+2]:
                pivots.append((i, series[i]))
    return pivots

def check_dow_theory_and_divergence(df: pd.DataFrame) -> Tuple[str, int]:
    """
    Checks Dow Theory trend bias (UPTREND, DOWNTREND, SIDEWAYS) and
    calculates MACD/RSI/Stochastic divergence score.
    """
    if len(df) < 15:
        return "SIDEWAYS", 0
        
    highs = df['high'].values
    lows = df['low'].values
    if 'macdh' not in df.columns:
        df['macdh'] = 0
    macdh = df['macdh'].values
    
    rsi = df['rsi'].values if 'rsi' in df.columns else np.zeros_like(highs)
    stoch_k = df['stoch_k'].values if 'stoch_k' in df.columns else np.zeros_like(highs)
    
    pivot_highs = get_pivots_with_indices(highs, True)
    pivot_lows = get_pivots_with_indices(lows, False)
    
    dow_bias = "SIDEWAYS"
    divergence_score = 0
    
    if len(pivot_highs) >= 2 and len(pivot_lows) >= 2:
        last_ph_idx, last_ph = pivot_highs[-1]
        prev_ph_idx, prev_ph = pivot_highs[-2]
        last_pl_idx, last_pl = pivot_lows[-1]
        prev_pl_idx, prev_pl = pivot_lows[-2]
        
        if last_ph > prev_ph and last_pl > prev_pl:
            dow_bias = "UPTREND"
        elif last_ph < prev_ph and last_pl < prev_pl:
            dow_bias = "DOWNTREND"
            
        # Divergence checks (+/- 4 score)
        if dow_bias == "UPTREND" or (last_ph > prev_ph):
            if macdh[last_ph_idx] < macdh[prev_ph_idx]:
                divergence_score -= 2
            if rsi[last_ph_idx] < rsi[prev_ph_idx] or stoch_k[last_ph_idx] < stoch_k[prev_ph_idx]:
                divergence_score -= 2
                
        if dow_bias == "DOWNTREND" or (last_pl < prev_pl):
            if macdh[last_pl_idx] > macdh[prev_pl_idx]:
                divergence_score += 2
            if rsi[last_pl_idx] > rsi[prev_pl_idx] or stoch_k[last_pl_idx] > stoch_k[prev_pl_idx]:
                divergence_score += 2
                
    return dow_bias, divergence_score
