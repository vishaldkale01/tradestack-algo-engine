"""
analyzer/regime.py
------------------
Market regime classification based on ADX thresholds.
"""

import pandas as pd

def detect_market_regime(df: pd.DataFrame) -> str:
    """
    Four-tier regime classification based on ADX thresholds:

      RANGE      : ADX < 20   — choppy, reversals only
      WEAK_TREND : 20 ≤ ADX < 25 — trend forming, level plays only
      TRENDING   : 25 ≤ ADX < 40 — confirmed trend, pullbacks/continuation
      PARABOLIC  : ADX ≥ 40   — momentum acceleration, impulse plays only
    """
    if len(df) < 50:
        return "RANGE"

    c   = df.iloc[-1]
    adx = float(c['adx']) if not pd.isna(c['adx']) else 0.0

    if adx >= 40:
        return "PARABOLIC"
    if adx >= 25:
        return "TRENDING"
    if adx >= 20:
        return "WEAK_TREND"
    return "RANGE"
