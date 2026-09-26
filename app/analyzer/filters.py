"""
analyzer/filters.py
-------------------
All post-signal validation gates and filters (time, ADX, Z-score, HTF trend, BB exhaustion).
"""

from datetime import datetime, time
from typing import Dict, Any, Tuple, Optional
import numpy as np
import pandas as pd

from app.utils.timezone import to_ist
from app.analyzer.strategies import SignalContext
from app.analyzer.config import NO_NEW_ENTRY_AFTER, Config

def is_time_valid(dt: datetime) -> bool:
    """Check if the given time is within allowed trading hours (excluding lunch slump)"""
    ist_dt = to_ist(dt)
    t = ist_dt.time()
    if time(12, 0) <= t <= time(14, 0):
        return False  # Strict Lunch Slump Avoidance
        
    if Config.TIME_MORNING_START <= t <= Config.TIME_MORNING_END:
        return True
        
    h_entry, m_entry = map(int, NO_NEW_ENTRY_AFTER.split(":"))
    if Config.TIME_AFTERNOON_START <= t <= time(h_entry, m_entry):
        return True
        
    return False

def apply_filters(
    ctx: SignalContext,
    signal: str,
    setup: str,
    config: Dict[str, Any],
    logger: Any
) -> Tuple[str, str]:
    """
    Applies all post-signal filters and gating logic.
    Returns: Tuple of (new_signal, rejection_reason).
    """
    if signal == "NEUTRAL":
        return signal, ctx.state.last_rejection_reason

    # Initialize baseline / shadow state
    ctx.state.baseline_signal = signal
    ctx.state.baseline_setup = setup
    ctx.state.shadow_decision = None
    ctx.state.rule_applied = "NONE"
    ctx.state.paper_signal = signal

    rejection_reason = "SIGNAL_GENERATED"

    # --- Feature flag config options ---
    enable_momentum_entry = config.get("ENABLE_MOMENTUM_ENTRY", False)
    enable_hs_top = config.get("ENABLE_HS_TOP", False)
    enable_vwap_bounce = config.get("ENABLE_VWAP_BOUNCE", True)

    # 1. Feature Flag checks
    if setup == "MOMENTUM_ENTRY" and not enable_momentum_entry:
        return "NEUTRAL", "MOMENTUM_ENTRY disabled via config"
    if setup == "HS_TOP" and not enable_hs_top:
        return "NEUTRAL", "HS_TOP disabled via config"
    if setup == "VWAP_BOUNCE" and not enable_vwap_bounce:
        return "NEUTRAL", "VWAP_BOUNCE disabled via config"

    # 2. VWAP_BOUNCE Time Window Check
    if setup == "VWAP_BOUNCE":
        ist_dt = to_ist(ctx.timestamp)
        ist_time = ist_dt.time()
        
        allowed_start_str = config.get("VWAP_BOUNCE_ALLOWED_START", "09:30")
        allowed_end_str = config.get("VWAP_BOUNCE_ALLOWED_END", "14:30")
        
        sh, sm = map(int, allowed_start_str.split(":"))
        eh, em = map(int, allowed_end_str.split(":"))
        
        allowed_start = time(sh, sm)
        allowed_end = time(eh, em)
        
        if ist_time < allowed_start or ist_time > allowed_end:
            return "NEUTRAL", "blocked_by_vwap_time_window"

    # 3. Reversal Setups Morning Time Filter
    reversal_setups_list = config.get("REVERSAL_SETUPS_TO_FILTER", [
        "ST_REVERSAL", "HS_BOTTOM", "DOJI_BOTTOM_REVERSAL", 
        "DOUBLE_TOP", "DOUBLE_BOTTOM", "DOJI_TOP_REVERSAL", "HS_TOP"
    ])
    if setup in reversal_setups_list:
        ist_dt = to_ist(ctx.timestamp)
        ist_time = ist_dt.time()
        
        allowed_start_str = config.get("REVERSAL_ALLOWED_START", "09:30")
        sh, sm = map(int, allowed_start_str.split(":"))
        allowed_start = time(sh, sm)
        
        if ist_time < allowed_start:
            return "NEUTRAL", "blocked_by_reversal_morning_filter"

    # --- Rule 1: Counter-Trend CALL Guard (Paper / Shadow Rule) ---
    enable_call_guard = config.get("ENABLE_COUNTER_TREND_CALL_GUARD", True) or config.get("ENABLE_COUNTER_TREND_CALL_GUARD_PAPER", True)
    enable_shadow = config.get("ENABLE_SHADOW_LOGGING", False)
    if (enable_call_guard or enable_shadow) and signal == "BUY_CALL" and setup in reversal_setups_list and ctx.tf15_trend == "BEARISH" and ctx.adx >= 30:
        shadow_decision = {
            "original_signal": "BUY_CALL",
            "regime_decision": "REJECT" if enable_call_guard else "SHADOW_LOG",
            "rule": "RULE_1_CALL_GUARD",
            "reason": "COUNTER_TREND_CALL",
            "adx": float(ctx.adx),
            "zscore": float(ctx.zscore),
            "tf15_trend": ctx.tf15_trend,
            "setup": setup
        }
        ctx.state.shadow_decision = shadow_decision
        if enable_call_guard:
            ctx.state.rule_applied = "RULE_1_CALL_GUARD"
            logger.mandatory(f"[SHADOW GUARD] Counter-trend BUY_CALL rejected: HTF Bearish + ADX={ctx.adx:.1f} >= 30 | Setup: {setup}")
            ctx.state.paper_signal = "NEUTRAL"
            return "NEUTRAL", "REJECTED_BY_COUNTER_TREND_CALL_GUARD"

    # --- Rule 2: Trend Continuation PUT Exception (Paper / Shadow Rule) ---
    enable_put_continuation = config.get("ENABLE_TREND_CONTINUATION_PUT", True) or config.get("ENABLE_TREND_CONTINUATION_PUT_PAPER", True)
    is_rule2_put_exception = (
        (enable_put_continuation or enable_shadow)
        and signal == "BUY_PUT" 
        and ctx.tf15_trend == "BEARISH" 
        and ctx.adx >= 25 
        and ctx.zscore < -2.0
    )
    if is_rule2_put_exception:
        shadow_decision = {
            "original_signal": "BUY_PUT",
            "regime_decision": "ALLOW_EXCEPTION" if enable_put_continuation else "SHADOW_LOG",
            "rule": "RULE_2_PUT_EXCEPTION",
            "reason": "TREND_CONTINUATION_PUT_EXCEPTION",
            "adx": float(ctx.adx),
            "zscore": float(ctx.zscore),
            "tf15_trend": ctx.tf15_trend,
            "setup": setup
        }
        ctx.state.shadow_decision = shadow_decision
        if enable_put_continuation:
            ctx.state.rule_applied = "RULE_2_PUT_EXCEPTION"
            logger.mandatory(f"[SHADOW EXCEPTION] Trend-Continuation BUY_PUT allowed: HTF Bearish + ADX={ctx.adx:.1f} >= 25 + Z-Score={ctx.zscore:.2f} < -2.0 | Setup: {setup}")

    # 4. Hard Regime Gate for VWAP_BOUNCE
    enable_regime = config.get("ENABLE_REGIME_ENGINE", False)
    enable_vwap_gate = config.get("ENABLE_VWAP_REGIME_GATE", False)
    if enable_regime and enable_vwap_gate and setup == "VWAP_BOUNCE":
        vwap_allowed = config.get("VWAP_ALLOWED_REGIMES", ["WEAK_TREND", "PARABOLIC"])
        if ctx.current_regime not in vwap_allowed:
            return "NEUTRAL", f"VWAP_BOUNCE blocked in {ctx.current_regime} regime"

    # 5. Hard ADX Filter Rejections
    if setup in ("MOMENTUM_ENTRY", "TREND_CONTINUATION", "TREND_PULLBACK", "IMPULSE_SCALP", "HS_TOP", "DOUBLE_TOP", "HS_BOTTOM", "DOUBLE_BOTTOM") and ctx.adx < 25:
        return "NEUTRAL", f"No Trend (ADX={ctx.adx:.1f} < 25, trend-following strategies require 25+)"

    # 6. Z-Score Sustained Check
    recent_z = ctx.df['zscore20'].dropna().tail(5).values
    z_sustained = (len(recent_z) >= 3) and (np.sum(np.abs(recent_z) > 2.0) >= 3)

    # 7. Hard Z-Score Blocks
    if not (is_rule2_put_exception and enable_put_continuation):
        if ctx.zscore < -2.5 and signal == "BUY_PUT" and ctx.adx < 25 and not z_sustained:
            rejection_reason = f"HARD BLOCK: Z-Score Extreme ({ctx.zscore:.2f}) + Weak Trend (ADX={ctx.adx:.1f} < 25) — market is deeply oversold, counter-trend entry risk"
            logger.mandatory(f"[Z-BLOCK] BUY_PUT rejected: {rejection_reason}")
            return "NEUTRAL", rejection_reason
    if ctx.zscore > 2.5 and signal == "BUY_CALL" and ctx.adx < 25 and not z_sustained:
        rejection_reason = f"HARD BLOCK: Z-Score Extreme ({ctx.zscore:.2f}) + Weak Trend (ADX={ctx.adx:.1f} < 25) — market is deeply overbought, counter-trend entry risk"
        logger.mandatory(f"[Z-BLOCK] BUY_CALL rejected: {rejection_reason}")
        return "NEUTRAL", rejection_reason

    # 8. Moderate Z-Score Block
    if signal == "BUY_CALL" and ctx.zscore > 1.5 and ctx.adx < 35 and not z_sustained:
        rejection_reason = f"Moderate Z-Score Block: Z-Score={ctx.zscore:.2f} > 1.5 and ADX={ctx.adx:.1f} < 35"
        logger.mandatory(f"[Z-BLOCK] BUY_CALL rejected: {rejection_reason}")
        return "NEUTRAL", rejection_reason

    # 9. Exhaustion / BB Chase Filter
    enable_exhaustion_bypass = config.get("ENABLE_EXHAUSTION_BYPASS", False)
    if signal == "BUY_CALL":
        body = ctx.last_candle['close'] - ctx.last_candle['open']
        if ctx.current_price > ctx.upper_bb and ctx.zscore > 1.5 and body > (1.5 * ctx.atr):
            bypass_granted = False
            if enable_exhaustion_bypass and ctx.current_regime == "PARABOLIC":
                ema_aligned_bull = ctx.ema9 > ctx.ema21 > ctx.ema50
                above_vwap = ctx.current_price > ctx.vwap
                adx_vals = ctx.df['adx'].dropna().tail(4).values
                adx_rising_3 = len(adx_vals) >= 4 and all(
                    adx_vals[i] > adx_vals[i-1] for i in range(1, len(adx_vals))
                )
                vol_ratio_check = ctx.patterns.get('volume_ratio', 1.0) >= 1.2
                prior_high = ctx.df['high'].iloc[-11:-1].max() if len(ctx.df) >= 11 else 0
                above_swing_high = ctx.current_price > prior_high

                bypass_granted = (
                    ema_aligned_bull and above_vwap and adx_rising_3
                    and vol_ratio_check and above_swing_high
                )
                if bypass_granted:
                    logger.mandatory("[EXHAUSTION-BYPASS] BUY_CALL allowed — PARABOLIC+EMA+VWAP+ADXslope+Vol+SwingHigh all confirmed")
                else:
                    failed = []
                    if not ema_aligned_bull:    failed.append("EMA_align")
                    if not above_vwap:          failed.append("VWAP")
                    if not adx_rising_3:        failed.append("ADX_slope_3")
                    if not vol_ratio_check:     failed.append("volume<1.2x")
                    if not above_swing_high:    failed.append("below_swing_high")
                    logger.mandatory(f"[EXHAUSTION-BYPASS] Bypass DENIED — failed: {', '.join(failed)}")

            if not bypass_granted:
                rejection_reason = f"Exhaustion Filter: Price={ctx.current_price:.2f} > UpperBB={ctx.upper_bb:.2f}, Z-Score={ctx.zscore:.2f} > 1.5, Body={body:.2f} > 1.5*ATR={1.5*ctx.atr:.2f}"
                logger.mandatory(f"[EXHAUSTION-BLOCK] BUY_CALL rejected: {rejection_reason}")
                return "NEUTRAL", rejection_reason

    # 10. Hard 5m Trend Filter (Applied to trend-following strategies; reversal setups exempted)
    reversal_setups = config.get("REVERSAL_SETUPS_TO_FILTER", [
        "ST_REVERSAL", "HS_BOTTOM", "DOJI_BOTTOM_REVERSAL", 
        "DOUBLE_TOP", "DOUBLE_BOTTOM", "DOJI_TOP_REVERSAL", "HS_TOP"
    ])
    if setup not in reversal_setups:
        if signal == "BUY_CALL" and ctx.tf5_trend == "BEARISH":
            return "NEUTRAL", "Multi-Timeframe: 5m Trend is Bearish"
        elif signal == "BUY_PUT" and ctx.tf5_trend == "BULLISH":
            return "NEUTRAL", "Multi-Timeframe: 5m Trend is Bullish"

    # 11. Hard 15m Trend Filter (Applied to trend-following strategies)
    enable_htf = config.get("ENABLE_HTF_CONFIRMATION", False)
    if enable_htf and setup not in reversal_setups:
        if signal == "BUY_CALL" and ctx.tf15_trend == "BEARISH":
            return "NEUTRAL", "Multi-Timeframe: 15m HTF Trend is Bearish"
        elif signal == "BUY_PUT" and ctx.tf15_trend == "BULLISH":
            return "NEUTRAL", "Multi-Timeframe: 15m HTF Trend is Bullish"

    # 12. Transient Price Impact & Over-Extension Guard (Bouchaud et al. Microstructure)
    enable_overextension_guard = config.get("ENABLE_OVEREXTENSION_GUARD", True)
    if enable_overextension_guard and ctx.atr > 0 and ctx.last_candle is not None:
        max_candle_atr = config.get("MAX_CANDLE_ATR_RATIO", 2.5)
        max_alma_atr = config.get("MAX_ALMA_ATR_DISTANCE", 3.0)

        candle_high = ctx.last_candle.get('high', ctx.current_price)
        candle_low = ctx.last_candle.get('low', ctx.current_price)
        last_candle_range = abs(candle_high - candle_low)
        
        if last_candle_range > (max_candle_atr * ctx.atr):
            rejection_reason = f"blocked_by_transient_impact_overextension (Candle range {last_candle_range:.1f} > {max_candle_atr}x ATR {ctx.atr:.1f})"
            logger.mandatory(f"[MICROSTRUCTURE BLOCK] {signal} rejected: {rejection_reason}")
            return "NEUTRAL", rejection_reason

        alma_val = getattr(ctx, 'alma9', ctx.current_price)
        distance_from_alma = abs(ctx.current_price - alma_val)
        if distance_from_alma > (max_alma_atr * ctx.atr):
            rejection_reason = f"blocked_by_mean_overextension (Distance {distance_from_alma:.1f} > {max_alma_atr}x ATR {ctx.atr:.1f} from ALMA)"
            logger.mandatory(f"[MICROSTRUCTURE BLOCK] {signal} rejected: {rejection_reason}")
            return "NEUTRAL", rejection_reason

    ctx.state.paper_signal = signal
    return signal, rejection_reason
