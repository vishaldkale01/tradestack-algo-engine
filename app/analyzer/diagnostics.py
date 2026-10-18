"""
analyzer/diagnostics.py
----------------------
Diagnostics collection logic for candidate evaluation and auditing.
"""

from typing import Dict, Any, List
import pandas as pd

from app.analyzer.strategies import SignalContext
from app.analyzer.market_structure import get_pivots_with_indices
from app.analyzer.config import Config, BASE_SCORES
from app.analyzer.decision_outcome import normalize_decision_outcome

def collect_candle_evaluation(
    ctx: SignalContext,
    signal: str,
    setup: str,
    score: int,
    rejection_reason: str,
    original_signal: str
) -> Dict[str, Any]:
    """
    Generates a detailed diagnostic audit dictionary for the current candle evaluation.
    """
    eligible = []
    if signal != "NEUTRAL" and setup:
        eligible.append(setup)
    
    # 1. Reversals eligibility check
    if ctx.patterns.get('is_double_bottom') or ctx.patterns.get('is_hs_bottom'):
        eligible.append("DOUBLE_BOTTOM" if ctx.patterns.get('is_double_bottom') else "HS_BOTTOM")
    if ctx.patterns.get('is_double_top') or ctx.patterns.get('is_hs_top'):
        eligible.append("DOUBLE_TOP" if ctx.patterns.get('is_double_top') else "HS_TOP")
    
    # 2. VWAP Bounce eligibility check
    v_zone = ctx.vwap * 0.001
    if abs(ctx.current_price - ctx.vwap) <= v_zone:
        if (ctx.patterns.get('is_hammer') or ctx.patterns.get('is_bullish_engulfing') or ctx.patterns.get('is_morning_star')) and ctx.current_price >= ctx.vwap - v_zone:
            eligible.append("VWAP_BOUNCE")
        elif (ctx.patterns.get('is_shooting_star') or ctx.patterns.get('is_bearish_engulfing') or ctx.patterns.get('is_evening_star')) and ctx.current_price <= ctx.vwap + v_zone:
            eligible.append("VWAP_BOUNCE")
    
    # 3. EMA Retest eligibility check
    e21_zone = ctx.ema21 * 0.001
    if abs(ctx.current_price - ctx.ema21) <= e21_zone or abs(ctx.current_price - ctx.ema9) <= (ctx.ema9 * 0.001):
        if ctx.is_uptrend and (ctx.patterns.get('is_hammer') or ctx.patterns.get('is_bullish_engulfing')):
            eligible.append("EMA_RETEST")
        elif ctx.is_downtrend and (ctx.patterns.get('is_shooting_star') or ctx.patterns.get('is_bearish_engulfing')):
            eligible.append("EMA_RETEST")
    
    # 4. Supertrend Reversal eligibility check
    if len(ctx.df) > 2:
        prev_st = ctx.df.iloc[-2]['st_dir']
        if (prev_st == -1 and ctx.st_dir == 1 and ctx.current_price > ctx.vwap) or (prev_st == 1 and ctx.st_dir == -1 and ctx.current_price < ctx.vwap):
            eligible.append("ST_REVERSAL")
    
    # 5. Doji reversals eligibility check
    rsi_ob = 70 if ctx.tf5_trend == "BULLISH" else (60 if ctx.tf5_trend == "BEARISH" else 70)
    rsi_os = 40 if ctx.tf5_trend == "BULLISH" else (30 if ctx.tf5_trend == "BEARISH" else 30)
    if ctx.patterns.get('is_doji'):
        if ctx.rsi >= rsi_ob and ctx.current_price > ctx.vwap:
            eligible.append("DOJI_TOP_REVERSAL")
        elif ctx.rsi <= rsi_os and ctx.current_price < ctx.vwap:
            eligible.append("DOJI_BOTTOM_REVERSAL")

    # Finalize outcome details. Keep the decision separate from a genuine
    # rejection reason so successful signals cannot be counted as rejections.
    final_rejection = rejection_reason
    if signal != "NEUTRAL" and score < Config.MIN_SCORE:
        final_rejection = f"Low Score {score} < {Config.MIN_SCORE}"
    
    # Ensure we default to "No Setup/Pattern" if neutral and no setup
    if signal == "NEUTRAL" and (not final_rejection or final_rejection == "No Setup/Pattern"):
        if eligible:
            final_rejection = "Filtered by Trend/Structure/Score"
        else:
            final_rejection = "No Setup/Pattern"

    decision, final_rejection = normalize_decision_outcome(
        final_rejection,
        signal_generated=signal != "NEUTRAL" and score >= Config.MIN_SCORE,
    )

    ema_alignment = "NONE"
    if ctx.ema9 > ctx.ema21 > ctx.ema50:
        ema_alignment = "BULLISH"
    elif ctx.ema9 < ctx.ema21 < ctx.ema50:
        ema_alignment = "BEARISH"

    vwap_state = "EQUAL"
    if ctx.current_price > ctx.vwap:
        vwap_state = "ABOVE"
    elif ctx.current_price < ctx.vwap:
        vwap_state = "BELOW"

    # Dynamic 10-point trend score calculator
    diag_trend_score = 0
    diag_dir = "BULLISH" if (ctx.is_uptrend or ctx.current_price > ctx.vwap) else "BEARISH"
    if diag_dir == "BULLISH" and ctx.ema9 > ctx.ema21 > ctx.ema50:
        diag_trend_score += 3
    elif diag_dir == "BEARISH" and ctx.ema9 < ctx.ema21 < ctx.ema50:
        diag_trend_score += 3
    if diag_dir == "BULLISH" and ctx.current_price > ctx.vwap:
        diag_trend_score += 2
    elif diag_dir == "BEARISH" and ctx.current_price < ctx.vwap:
        diag_trend_score += 2
        
    ms_confirmed = False
    diag_highs = ctx.df['high'].values
    diag_lows = ctx.df['low'].values
    diag_p_highs = get_pivots_with_indices(diag_highs, True)
    diag_p_lows = get_pivots_with_indices(diag_lows, False)
    if len(diag_p_highs) >= 2 and len(diag_p_lows) >= 2:
        if diag_dir == "BULLISH":
            ms_confirmed = (diag_p_highs[-1][1] > diag_p_highs[-2][1]) and (diag_p_lows[-1][1] > diag_p_lows[-2][1])
        else:
            ms_confirmed = (diag_p_highs[-1][1] < diag_p_highs[-2][1]) and (diag_p_lows[-1][1] < diag_p_lows[-2][1])
            
    if ms_confirmed:
        diag_trend_score += 2
    if ctx.adx >= 25:
        diag_trend_score += 2
    elif ctx.adx >= 20:
        diag_trend_score += 1
        
    vol_ratio = ctx.patterns.get('vol_ratio', ctx.patterns.get('volume_ratio', 1.0))
    if vol_ratio > 1.2:
        diag_trend_score += 1

    cand_base_score = BASE_SCORES.get(setup, 0) if (signal != "NEUTRAL" or setup) else 0

    return {
        "timestamp": str(ctx.timestamp),
        "regime": ctx.current_regime,
        "adx": float(ctx.adx),
        "trend_score": diag_trend_score,
        "ema_alignment": ema_alignment,
        "dow_bias": ctx.dow_bias,
        "price": float(ctx.current_price),
        "vwap": float(ctx.vwap),
        "price_vs_vwap": f"{ctx.current_price - ctx.vwap:+.1f} ({vwap_state})",
        "setup_detected": setup if (signal != "NEUTRAL" or setup) else "None",
        "eligible_setups": list(sorted(list(set(eligible)))),
        "score_before_filters": cand_base_score,
        "score_after_filters": score if signal != "NEUTRAL" else 0,
        "score_threshold": Config.MIN_SCORE,
        "decision": decision,
        "rejection_reason": final_rejection,
        "signal": signal,
        "baseline_signal": getattr(ctx.state, 'baseline_signal', signal),
        "paper_signal": getattr(ctx.state, 'paper_signal', signal),
        "rule_applied": getattr(ctx.state, 'rule_applied', "NONE"),
        "shadow_decision": getattr(ctx.state, 'shadow_decision', None),
        "direction": "CALL" if "CALL" in original_signal else ("PUT" if "PUT" in original_signal else "NEUTRAL"),
        "atr": float(ctx.atr),
        "rsi": float(ctx.rsi),
        "zscore": float(ctx.zscore),
        "ema21": float(ctx.ema21),
        "vol_ratio": float(vol_ratio),
        "tf15_trend": ctx.tf15_trend
    }
