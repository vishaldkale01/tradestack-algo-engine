"""
analyzer/signal_builder.py
--------------------------
Build final signal result dictionary, target calculations, sizing multipliers,
and handle explicit neutral placeholders.
"""

from typing import Dict, Any
import pandas as pd

from app.analyzer.strategies import SignalContext
from app.analyzer.config import Config, VWAP_BOUNCE_SIZING

def build_neutral_placeholder(
    ctx: SignalContext,
    rejection_reason: str,
    original_signal: str,
    setup: str,
    logger: Any
) -> Dict[str, Any]:
    """
    Constructs a detailed dictionary representing a neutral state,
    used for specific time-window blocks in analysis.
    """
    original_direction = "BUY_CALL" if "CALL" in original_signal else ("BUY_PUT" if "PUT" in original_signal else "NEUTRAL")
    logger.info(f"[ANALYSIS] NEUTRAL | {rejection_reason} | setup={setup} | direction={original_direction} | price={ctx.current_price:.2f} | atr={ctx.atr:.2f}")
    
    ctx.state.last_rejection_reason = rejection_reason
    return {
        "signal": "NEUTRAL",
        "setup": setup,
        "rejection_reason": rejection_reason,
        "original_signal": original_direction,
        "entry_price": ctx.current_price,
        "atr": ctx.atr,
        "timestamp": ctx.timestamp,
        "regime": ctx.current_regime
    }

def build_signal(
    ctx: SignalContext,
    signal: str,
    setup: str,
    score: int,
    config: Dict[str, Any],
    logger: Any
) -> Dict[str, Any]:
    """
    Builds the final trade signal dictionary with targets, stop loss,
    and sizing multipliers.
    """
    sl_points = ctx.atr * Config.SL_MULTIPLIER 
    tg_points = ctx.atr * Config.TARGET_MULTIPLIER
    
    # Fallback if ATR is nan/zero
    if pd.isna(sl_points) or sl_points == 0:
        sl_points = ctx.current_price * 0.002  # 0.2%
        tg_points = ctx.current_price * 0.004

    # Determine position size multiplier
    size_mult = 1.0
    if setup == "VWAP_BOUNCE":
        size_mult = config.get("VWAP_BOUNCE_SIZING", VWAP_BOUNCE_SIZING).get(ctx.current_regime, 1.0)

    res = {
        "signal": signal,
        "setup": setup,
        "confidence": score,
        "entry_price": ctx.current_price,
        "stop_loss": ctx.current_price - sl_points if "CALL" in signal else ctx.current_price + sl_points,
        "target": ctx.current_price + tg_points if "CALL" in signal else ctx.current_price - tg_points,
        "atr": ctx.atr,
        "timestamp": ctx.timestamp,
        "adx": ctx.adx,
        "vol_ratio": ctx.patterns.get('vol_ratio', ctx.patterns.get('volume_ratio', 1.0)),
        "volume": float(ctx.last_candle.get('volume', 0.0)),
        "regime": ctx.current_regime,
        "size_multiplier": size_mult,
    }
    
    # Mark as signaled to prevent duplicates on the same candle
    ctx.state.last_signal_time = ctx.timestamp
    
    logger.mandatory(f"[ANALYSIS] {ctx.symbol}: {signal} | Setup: {setup} | Score: {score} | Vol: {res['vol_ratio']:.2f}x")
    return res
