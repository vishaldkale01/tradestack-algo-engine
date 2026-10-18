"""
analyzer/config.py
------------------
Single source of truth for all constants, thresholds, time windows,
feature-flag defaults, scoring tables, and regime modifier tables
that were previously scattered across trend_analyzer.py.

Nothing in this module has side-effects; it is safe to import anywhere.
"""

from datetime import time

# ---------------------------------------------------------------------------
# Late-day protection (IST timezone)
# ---------------------------------------------------------------------------
NO_NEW_ENTRY_AFTER = "15:15"
FORCE_EXIT_ALL_AT  = "15:20"
EOD_AUDIT_AT       = "15:30"


# ---------------------------------------------------------------------------
# Core trading parameters
# ---------------------------------------------------------------------------
class Config:
    # Explicit identifier for audit/replay comparisons.  Bump only when the
    # effective strategy implementation or its defaults change.
    STRATEGY_VERSION = "strategy-v2026.10.15"
    # Risk & Strategy
    ATR_PERIOD        = 14
    ATR_MIN_THRESHOLD = 5.0
    SL_MULTIPLIER     = 1.5          # Increased from 1.2
    TARGET_MULTIPLIER = 2.25         # Enforcing >1.5 RR ratio per NCFM workbook

    # Time Windows (IST)
    TIME_MORNING_START   = time(9, 30)   # 15-min post-open start gate
    TIME_MORNING_END     = time(11, 45)  # Pre-lunch cutoff (shifted from 12:00 to avoid illiquid midday chop)
    TIME_AFTERNOON_START = time(14, 0)   # Post-lunch restart
    TIME_AFTERNOON_END   = time(15, 30)  # Until close

    # Selection
    MIN_SCORE = 7   # Stricter (Raised to 7 per Barry Johnson DMA & live empirical proof: +Rs.1,785 profit)


# ---------------------------------------------------------------------------
# Default feature-flag configuration (injected via TrendAnalyzer.__init__)
# ---------------------------------------------------------------------------
DEFAULT_CONFIG: dict = {
    "ENABLE_HS_TOP":              False,
    "ENABLE_MOMENTUM_ENTRY":      True,
    "ENABLE_VWAP_BOUNCE":         True,
    "ENABLE_EMA_RETEST":          True,
    "EMA_RETEST_ALLOWED_START":   "09:20",
    "EMA_RETEST_ALLOWED_END":     "12:30",
    "ENABLE_VWAP_REGIME_GATE":    False,
    "ENABLE_EXHAUSTION_BYPASS":   False,
    "ENABLE_HTF_CONFIRMATION":    True,   # Multi-Timeframe 15m Trend Gate
    "ENABLE_RSI_BARRIER":         True,   # Reject BUY_PUT < 28 RSI / BUY_CALL > 72 RSI
    "ENABLE_OPENING_TREND_RSI_EXCEPTION": True,
    "OPENING_TREND_RSI_MAX":      80.0,
    "OPENING_TREND_MIN_ADX":      30.0,
    "ENABLE_OPENING_RANGE_ENTRY": False,
    "OPENING_RANGE_START":        "09:20",
    "OPENING_RANGE_END":          "10:00",
    "MIN_5BAR_AVG_RANGE":         16.0,   # Minimum 5-bar candle range (points)
    "VWAP_BOUNCE_ALLOWED_START":  "09:30",
    "VWAP_BOUNCE_ALLOWED_END":    "14:30",
    "REVERSAL_ALLOWED_START":     "09:30",
    # Reversal formations need a directional reclaim before they can open a
    # position.  This prevents a high pattern score from overriding a weak
    # trend (for example the 10:35 DOUBLE_BOTTOM entry on 2026-10-13).
    "ENABLE_DOUBLE_BOTTOM_CONFIRMATION": True,
    "REVERSAL_SETUPS_TO_FILTER": [
        "ST_REVERSAL", "HS_BOTTOM", "DOJI_BOTTOM_REVERSAL",
        "DOUBLE_TOP", "DOUBLE_BOTTOM", "DOJI_TOP_REVERSAL", "HS_TOP",
    ],
    "ENABLE_DEPTH_GATING":          True,
    "MIN_DEPTH_QTY":                30,
    "MAX_SPREAD_WIDTH":             5.0,
    "ENABLE_OFI_DEPTH_GATING":      True,
    "MAX_DEPTH_IMBALANCE_RATIO":    3.0,
    "ENABLE_OVEREXTENSION_GUARD":   True,
    "MAX_CANDLE_ATR_RATIO":         2.5,
    "MAX_ALMA_ATR_DISTANCE":        3.0,
    # --- Paper Trading & Shadow Regime Rules ---
    "ENABLE_COUNTER_TREND_CALL_GUARD":       True,
    "ENABLE_COUNTER_TREND_PUT_GUARD":        True,
    "ENABLE_TREND_CONTINUATION_PUT":         True,
    "ENABLE_COUNTER_TREND_CALL_GUARD_PAPER": True,
    "ENABLE_COUNTER_TREND_PUT_GUARD_PAPER":  True,
    "ENABLE_TREND_CONTINUATION_PUT_PAPER":   True,
    "ENABLE_SHADOW_LOGGING":                 True,
}


# ---------------------------------------------------------------------------
# Base scores per setup (used by diagnostics & signal_builder)
# ---------------------------------------------------------------------------
BASE_SCORES: dict = {
    "IMPULSE_SCALP":        5,
    "MOMENTUM_ENTRY":       4,
    "TREND_CONTINUATION":   4,
    "TREND_PULLBACK":       4,
    "CPR_BOUNCE":           5,
    "VWAP_BOUNCE":          5,
    "EMA_RETEST":           5,
    "EMA_RETEST":           4,
    "ST_REVERSAL":          2,
    "INSIDE_BAR_BREAKOUT":  4,
    "BREAKOUT_RETEST":      6,
    "DOUBLE_TOP":           5,
    "DOUBLE_BOTTOM":        5,
    "HS_TOP":               5,
    "HS_BOTTOM":            5,
    "DOJI_TOP_REVERSAL":    5,
    "DOJI_BOTTOM_REVERSAL": 5,
    "TREND_CONTINUATION_PUT_EXCEPTION": 5,
}


# ---------------------------------------------------------------------------
# Regime score modifiers applied to setup scores (when ENABLE_REGIME_ENGINE)
# ---------------------------------------------------------------------------
REGIME_MODIFIERS: dict = {
    "DOUBLE_BOTTOM": {
        "RANGE":      1,
        "WEAK_TREND": 1,
        "TRENDING":   1,
        "PARABOLIC": -1,
    },
    "DOUBLE_TOP": {
        "RANGE":      1,
        "WEAK_TREND": 1,
        "TRENDING":   1,
        "PARABOLIC": -1,
    },
    "VWAP_BOUNCE": {
        "WEAK_TREND": 1,
        "TRENDING":   1,
    },
    "TREND_PULLBACK": {
        "TRENDING": 1,
    },
    "TREND_CONTINUATION": {
        "TRENDING": 1,
    },
    "TREND_CONTINUATION_PUT_EXCEPTION": {
        "RANGE":      -1,
        "WEAK_TREND":  0,
        "TRENDING":    2,
        "PARABOLIC":   2,
    },
}



# ---------------------------------------------------------------------------
# Default position sizing multipliers by regime for VWAP_BOUNCE
# ---------------------------------------------------------------------------
VWAP_BOUNCE_SIZING: dict = {
    "RANGE":      0.50,
    "TRENDING":   0.50,
    "WEAK_TREND": 1.00,
    "PARABOLIC":  1.00,
}
