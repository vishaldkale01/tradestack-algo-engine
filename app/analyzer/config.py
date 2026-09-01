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
    MIN_SCORE = 6   # Stricter (Raised from 5)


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
    "MIN_5BAR_AVG_RANGE":         16.0,   # Minimum 5-bar candle range (points)
    "VWAP_BOUNCE_ALLOWED_START":  "09:30",
    "VWAP_BOUNCE_ALLOWED_END":    "14:30",
    "REVERSAL_ALLOWED_START":     "09:30",
    "REVERSAL_SETUPS_TO_FILTER": [
        "ST_REVERSAL", "HS_BOTTOM", "DOJI_BOTTOM_REVERSAL",
        "DOUBLE_TOP", "DOUBLE_BOTTOM", "DOJI_TOP_REVERSAL", "HS_TOP",
    ],
    "ENABLE_DEPTH_GATING":  True,
    "MIN_DEPTH_QTY":        30,
    "MAX_SPREAD_WIDTH":     5.0,
    "ENABLE_L2_DUAL_GUARD": True,
    "MAX_L2_SPREAD":        3.50,
    "MIN_L2_BID_IMBALANCE": 0.15,
    "L2_DUAL_GUARD_SETUPS": ["VWAP_BOUNCE", "EMA_RETEST"],
    "USE_DUCKDB_PARQUET_RECORDER": True,
    "RECORDER_FORMAT":             "parquet",
    "RECORDER_BUFFER_SIZE":        50000,
    "RECORDER_FLUSH_BATCH_SIZE":   1000,
    "RECORDER_FLUSH_INTERVAL_SEC": 0.5,
    "RECORDER_SINK_REDIS_STREAM":  False,
    "REDIS_STREAM_KEY":            "stream:market_data",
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
