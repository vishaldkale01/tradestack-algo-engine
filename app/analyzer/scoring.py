"""
analyzer/scoring.py
-------------------
NCFM Scoring Engine.
Computes final confidence scores, applying trend filters, PCR/OI confluence,
RSI zone shifts, volume validation, and Z-score penalties.
"""

from typing import Dict, Any, Tuple
import numpy as np
import pandas as pd

from app.utils.patterns import is_strong_candle
from app.analyzer.strategies import SignalContext
from app.analyzer.market_structure import get_pivots_with_indices
from app.analyzer.config import REGIME_MODIFIERS

def calculate_score(
    ctx: SignalContext,
    signal: str,
    setup: str,
    base_score: int,
    oi_sentiment: str,
    config: Dict[str, Any],
    logger: Any,
    audit: Dict[str, Any] = None,
) -> Tuple[int, str, str]:
    """
    Evaluates and updates the strategy score based on various filters and conditions.
    Returns: Tuple of (final_score, new_signal, rejection_reason).
    """
    if audit is not None:
        audit.clear()
        audit["base"] = base_score
    if signal == "NEUTRAL":
        return 0, signal, ctx.state.last_rejection_reason

    score = base_score
    rejection_reason = "SIGNAL_GENERATED"

    # 1. Divergence score adjustment
    if ctx.div_score != 0:
        score += ctx.div_score
        logger.debug(f"🐛 MACD Divergence detected: score adjustment {ctx.div_score}")

    if audit is not None:
        audit["divergence"] = score - base_score
    before_regime = score
    # 2. Regime Engine Modifier Application
    enable_regime = config.get("ENABLE_REGIME_ENGINE", False)
    if enable_regime:
        if setup in REGIME_MODIFIERS:
            modifier = REGIME_MODIFIERS[setup].get(ctx.current_regime, 0)
            score += modifier
            logger.info(f"[REGIME SCORE] Setup '{setup}' modified by {modifier:+d} in {ctx.current_regime} regime. New score: {score}")

    if audit is not None:
        audit["regime"] = score - before_regime
    before_vwap = score
    # 3. VWAP_BOUNCE Soft Score Penalty
    vwap_score_penalty = config.get("VWAP_BOUNCE_SCORE_PENALTY", {})
    if vwap_score_penalty and setup == "VWAP_BOUNCE":
        penalty = vwap_score_penalty.get(ctx.current_regime, 0)
        if penalty != 0:
            score += penalty
            logger.info(f"[VWAP PENALTY] Setup 'VWAP_BOUNCE' soft penalty {penalty:+d} in {ctx.current_regime} regime. New score: {score}")

    if audit is not None:
        audit["vwap_penalty"] = score - before_vwap
    # 4. Trend Score Filter
    enable_trend_score = config.get("ENABLE_TREND_SCORE", False)
    if enable_trend_score and setup in {
        "TREND_PULLBACK", "TREND_CONTINUATION", "CPR_BOUNCE", "EMA_RETEST", 
        "MOMENTUM_ENTRY", "IMPULSE_SCALP", "COMPRESSION_BREAKOUT", "STRONG_CONTINUATION"
    }:
        trend_score = 0
        
        # A. EMA Alignment (3 pts)
        if signal == "BUY_CALL":
            if ctx.ema9 > ctx.ema21 > ctx.ema50:
                trend_score += 3
        elif signal == "BUY_PUT":
            if ctx.ema9 < ctx.ema21 < ctx.ema50:
                trend_score += 3
                
        # B. VWAP Position (2 pts)
        if signal == "BUY_CALL":
            if ctx.current_price > ctx.vwap:
                trend_score += 2
        elif signal == "BUY_PUT":
            if ctx.current_price < ctx.vwap:
                trend_score += 2
                
        # C. Market Structure (2 pts)
        highs = ctx.df['high'].values
        lows = ctx.df['low'].values
        pivot_highs = get_pivots_with_indices(highs, True)
        pivot_lows = get_pivots_with_indices(lows, False)
        
        market_structure_confirmed = False
        if len(pivot_highs) >= 2 and len(pivot_lows) >= 2:
            last_ph_idx, last_ph = pivot_highs[-1]
            prev_ph_idx, prev_ph = pivot_highs[-2]
            last_pl_idx, last_pl = pivot_lows[-1]
            prev_pl_idx, prev_pl = pivot_lows[-2]
            
            if signal == "BUY_CALL":
                market_structure_confirmed = (last_ph > prev_ph) and (last_pl > prev_pl)
            elif signal == "BUY_PUT":
                market_structure_confirmed = (last_ph < prev_ph) and (last_pl < prev_pl)
                
        if market_structure_confirmed:
            trend_score += 2
            
        # D. ADX Strength (2 pts)
        if ctx.adx >= 25:
            trend_score += 2
        elif ctx.adx >= 20:
            trend_score += 1
            
        # E. Volume Confirmation (1 pt)
        vol_ratio = ctx.patterns.get('vol_ratio', ctx.patterns.get('volume_ratio', 1.0))
        if vol_ratio > 1.2:
            trend_score += 1
            
        logger.info(f"[TREND SCORE] Calculated score: {trend_score}/10 (Required: 7) | Setup: {setup} | EMA: {ctx.ema9 > ctx.ema21 > ctx.ema50 if signal == 'BUY_CALL' else ctx.ema9 < ctx.ema21 < ctx.ema50} | VWAP: {ctx.current_price > ctx.vwap if signal == 'BUY_CALL' else ctx.current_price < ctx.vwap} | MS: {market_structure_confirmed} | ADX: {ctx.adx:.1f} | Vol: {vol_ratio:.2f}")
        
        if trend_score < 7:
            if audit is not None:
                audit["trend_gate"] = -score
                audit["final"] = 0
            return 0, "NEUTRAL", f"Trend Score Block: Score {trend_score} < 7"

    before_oi = score
    # 5. PCR and OI Sentiment alignment modifiers
    if ctx.state.pcr > 1.2 and signal == "BUY_CALL":
        score += 2
    if ctx.state.pcr < 0.8 and signal == "BUY_PUT":
        score += 2
    
    if oi_sentiment == "BULLISH" and signal == "BUY_CALL":
        score += 1
    if oi_sentiment == "BEARISH" and signal == "BUY_PUT":
        score += 1
    if oi_sentiment == "BEARISH" and signal == "BUY_CALL":
        score -= 2
    if oi_sentiment == "BULLISH" and signal == "BUY_PUT":
        score -= 2

    if audit is not None:
        audit["pcr_oi"] = score - before_oi
    before_rsi = score
    # 6. NCFM RSI Zone Shift Filter
    if ctx.tf5_trend == "BULLISH":
        rsi_support_low, rsi_support_high = 35, 45
        rsi_overbought_penalty = 70

        if signal == "BUY_CALL":
            if rsi_support_low <= ctx.rsi <= rsi_support_high:
                score += 2
                logger.info(f"[NCFM BONUS] RSI Pullback Zone ({ctx.rsi:.1f}) in Bull Market -> +2")
            elif ctx.rsi > 50:
                score += 1
            
            if enable_regime and ctx.current_regime == "PARABOLIC":
                if ctx.rsi > 70:
                    score += 1
                    logger.info(f"[PARABOLIC BOOST] RSI Overbought ({ctx.rsi:.1f} > 70) in Parabolic -> +1")
            else:
                if ctx.rsi > rsi_overbought_penalty:
                    score -= 3
                    logger.info(f"[NCFM PENALTY] RSI Overbought ({ctx.rsi:.1f} > {rsi_overbought_penalty}) in Bull Market -> -3")
                elif ctx.rsi > 67 and ctx.zscore > 1.5 and ctx.adx < 35:
                    score -= 2
                    logger.info(f"[RSI PENALTY] RSI Combined Penalty ({ctx.rsi:.1f} > 67 + Z-Score={ctx.zscore:.2f} + ADX={ctx.adx:.1f}) -> -2")

        elif signal == "BUY_PUT":
            if ctx.rsi < 40:
                score -= 3
                logger.info(f"[NCFM PENALTY] BUY_PUT near bull market support RSI ({ctx.rsi:.1f}) -> -3")

    elif ctx.tf5_trend == "BEARISH":
        rsi_resistance_low, rsi_resistance_high = 55, 65
        rsi_oversold_penalty = 30

        if signal == "BUY_PUT":
            if rsi_resistance_low <= ctx.rsi <= rsi_resistance_high:
                score += 2
                logger.info(f"[NCFM BONUS] RSI Resistance Zone ({ctx.rsi:.1f}) in Bear Market -> +2")
            elif ctx.rsi < 50:
                score += 1
            
            if enable_regime and ctx.current_regime == "PARABOLIC":
                if ctx.rsi < 30:
                    score += 1
                    logger.info(f"[PARABOLIC BOOST] RSI Oversold ({ctx.rsi:.1f} < 30) in Parabolic -> +1")
            else:
                if ctx.rsi < rsi_oversold_penalty:
                    score -= 3
                    logger.info(f"[NCFM PENALTY] RSI Oversold ({ctx.rsi:.1f} < {rsi_oversold_penalty}) in Bear Market -> -3")

        elif signal == "BUY_CALL":
            if ctx.rsi > 60:
                score -= 3
                logger.info(f"[NCFM PENALTY] BUY_CALL near bear market resistance RSI ({ctx.rsi:.1f}) -> -3")
    else:
        if ctx.rsi > 50 and signal == "BUY_CALL":
            score += 1
        if ctx.rsi < 50 and signal == "BUY_PUT":
            score += 1

    if audit is not None:
        audit["rsi"] = score - before_rsi
    before_volume = score
    # 7. Volume Support Filter
    if ctx.patterns.get('has_volume_support'):
        score += 1
    else:
        score -= 1  # Penalize if low volume

    if audit is not None:
        audit["volume"] = score - before_volume
    before_surge = score
    # 8. OI Surge Bonus
    if ctx.state.last_oi_surge:
        time_since_surge = (ctx.timestamp - ctx.state.last_oi_surge['time']).total_seconds()
        if time_since_surge < 600:  # Surge in last 10 mins
            score += 2
            logger.info(f"[BONUS] OI Surge detected ({ctx.state.last_oi_surge['pct']:.1%}) → +2")

    if audit is not None:
        audit["oi_surge"] = score - before_surge
    before_z = score
    # 9. Moderate Z-Score Soft Penalties
    recent_z = ctx.df['zscore20'].dropna().tail(5).values
    z_sustained = (len(recent_z) >= 3) and (np.sum(np.abs(recent_z) > 2.0) >= 3)
    
    if z_sustained and ctx.adx >= 25:
        sustained_trend = True
    else:
        sustained_trend = False

    if ctx.zscore > 2.0 and signal == "BUY_CALL":
        if sustained_trend:
            penalty = 1
        elif ctx.adx >= 40:
            penalty = 2
        else:
            penalty = 4
        score -= penalty
        logger.mandatory(f"Z-Score {ctx.zscore:.2f} high for BUY_CALL. Penalty: {penalty} (sustained={z_sustained})")

    elif ctx.zscore < -2.0 and signal == "BUY_PUT":
        if sustained_trend:
            penalty = 1
        elif ctx.adx >= 40:
            penalty = 2
        else:
            penalty = 4
        score -= penalty
        logger.mandatory(f"Z-Score {ctx.zscore:.2f} low for BUY_PUT. Penalty: {penalty} (sustained={z_sustained})")

    if audit is not None:
        audit["zscore"] = score - before_z
    before_candle = score
    # 10. Strong Candle Bonus
    if is_strong_candle(ctx.last_candle):
        score += 1

    if audit is not None:
        audit["strong_candle"] = score - before_candle
        audit["final"] = score
    return score, signal, rejection_reason
