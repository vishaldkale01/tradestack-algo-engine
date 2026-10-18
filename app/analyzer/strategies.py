"""
analyzer/strategies.py
----------------------
Strategy implementations using the Strategy Pattern.
Each setup is a separate class implementing evaluate().
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import List, Dict, Any, Optional, Tuple
import pandas as pd
import numpy as np

from app.analyzer.context import MarketState

@dataclass
class SignalContext:
    """Holds all calculated indicators and context needed for strategy evaluation."""
    symbol: str
    state: MarketState
    candles: List[Dict]
    df: pd.DataFrame
    current_price: float
    last_candle: Dict
    timestamp: datetime
    vwap: float
    current_regime: str
    dow_bias: str
    div_score: int
    tf5_trend: str
    tf15_trend: str
    patterns: Dict[str, Any]
    
    # Pre-calculated boolean signals
    is_uptrend: bool
    is_downtrend: bool
    impulse_long_allowed: bool
    impulse_short_allowed: bool
    stoch_long_trigger: bool
    stoch_short_trigger: bool
    is_momentum_bull: bool
    is_momentum_bear: bool
    
    # Indicators for easy access
    ema5: float
    ema9: float
    ema21: float
    ema50: float
    rsi: float
    adx: float
    atr: float
    stoch_k: float
    stoch_d: float
    prev_stoch_k: float
    prev_stoch_d: float
    ema5_slope: float
    macdh_slope: float
    st_dir: float
    alma9: float
    zscore: float
    upper_bb: float

@dataclass
class SignalResult:
    signal: str           # "BUY_CALL", "BUY_PUT", "NEUTRAL"
    setup: str            # setup name
    score: int            # base confidence score
    rejection_reason: str = ""

class BaseStrategy(ABC):
    """Abstract Base Class for all trading strategies."""
    
    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    @abstractmethod
    def requires_neutral_signal(self) -> bool:
        """If True, this strategy only evaluates if no signal has been generated yet."""
        pass

    @abstractmethod
    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        pass

# ---------------------------------------------------------------------------
# Strategy 1: Impulse Scalp Strategy
# ---------------------------------------------------------------------------
class ImpulseScalpStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "IMPULSE_SCALP"

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        if ctx.impulse_long_allowed and ctx.stoch_long_trigger and ctx.is_uptrend:
            return SignalResult(signal="BUY_CALL", setup=self.name, score=5)
        elif ctx.impulse_short_allowed and ctx.stoch_short_trigger and ctx.is_downtrend:
            return SignalResult(signal="BUY_PUT", setup=self.name, score=5)
        return None

# ---------------------------------------------------------------------------
# Strategy 2: Trend Pullback / Continuation / Momentum Reversal
# ---------------------------------------------------------------------------
class TrendPullbackContinuationStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "TREND_PULLBACK"  # Dynamic setup name determined on evaluate

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        # Pre-req checking & rejection reasons tracking
        rejection_reason = "No Setup/Pattern"
        
        # 1. Bullish Opportunities
        if ctx.is_uptrend or ctx.is_momentum_bull:
            if ctx.current_price <= ctx.vwap:
                rejection_reason = "Trend Filter: Price below VWAP"
            elif ctx.dow_bias == "SIDEWAYS":
                rejection_reason = "Trend Filter: Dow Theory bias is SIDEWAYS"
            elif ctx.patterns['is_bullish_engulfing'] or ctx.patterns['is_hammer'] or ctx.patterns['strong_candle'] == "STRONG_BULL":
                is_momentum = ctx.is_momentum_bull or (ctx.adx > 45 and ctx.patterns['strong_candle'] == "STRONG_BULL")
                if ctx.patterns['volume_ratio'] < 1.3 and not is_momentum:
                    rejection_reason = f"Low Volume Confirmation ({ctx.patterns['volume_ratio']:.2f}x)"
                elif ctx.patterns.get('ham_at_level') or ctx.patterns['is_bullish_engulfing'] or is_momentum:
                    setup_name = "MOMENTUM_ENTRY" if ctx.is_momentum_bull else ("TREND_CONTINUATION" if ctx.adx > 40 else "TREND_PULLBACK")
                    score = 4
                    if ctx.tf5_trend == "BULLISH":
                        score += 2
                    elif ctx.tf5_trend == "BEARISH":
                        score -= 2
                    return SignalResult(signal="BUY_CALL", setup=setup_name, score=score)
                    
        # 2. Bearish Opportunities
        elif ctx.is_downtrend or ctx.is_momentum_bear:
            if ctx.current_price >= ctx.vwap:
                rejection_reason = "Trend Filter: Price above VWAP"
            elif ctx.dow_bias == "SIDEWAYS":
                rejection_reason = "Trend Filter: Dow Theory bias is not DOWNTREND"
            elif ctx.patterns['is_bearish_engulfing'] or ctx.patterns['is_shooting_star'] or ctx.patterns['strong_candle'] == "STRONG_BEAR":
                 is_momentum = ctx.is_momentum_bear or (ctx.adx > 45 and ctx.patterns['strong_candle'] == "STRONG_BEAR")
                 if ctx.patterns['volume_ratio'] < 1.3 and not is_momentum:
                     rejection_reason = f"Low Volume Confirmation ({ctx.patterns['volume_ratio']:.2f}x)"
                 elif ctx.patterns.get('ss_at_level') or ctx.patterns['is_bearish_engulfing'] or is_momentum:
                     setup_name = "MOMENTUM_ENTRY" if ctx.is_momentum_bear else ("TREND_CONTINUATION" if ctx.adx > 40 else "TREND_PULLBACK")
                     score = 4
                     if ctx.tf5_trend == "BEARISH":
                         score += 2
                     elif ctx.tf5_trend == "BULLISH":
                         score -= 2
                     return SignalResult(signal="BUY_PUT", setup=setup_name, score=score)

        return SignalResult(signal="NEUTRAL", setup="No Setup/Pattern", score=0, rejection_reason=rejection_reason)

# ---------------------------------------------------------------------------
# Strategy 3: CPR Rejection / Bounce
# ---------------------------------------------------------------------------
class CprBounceStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "CPR_BOUNCE"

    @property
    def requires_neutral_signal(self) -> bool:
        return False  # Runs regardless of current signal and can overwrite

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        if ctx.state.cpr['pivot'] > 0:
            tc, bc = ctx.state.cpr['tc'], ctx.state.cpr['bc']
            if ctx.is_uptrend and abs(ctx.last_candle['low'] - tc) < 15:
                if ctx.patterns['is_hammer'] or ctx.patterns['is_bullish_engulfing']:
                    return SignalResult(signal="BUY_CALL", setup=self.name, score=5)
            elif ctx.is_downtrend and abs(ctx.last_candle['high'] - bc) < 15:
                if ctx.patterns['is_shooting_star'] or ctx.patterns['is_bearish_engulfing']:
                    return SignalResult(signal="BUY_PUT", setup=self.name, score=5)
        return None

# ---------------------------------------------------------------------------
# Strategy 4: VWAP Bounce
# ---------------------------------------------------------------------------
class VwapBounceStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "VWAP_BOUNCE"

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        vwap_zone = ctx.vwap * 0.001
        if abs(ctx.current_price - ctx.vwap) <= vwap_zone:
            if (ctx.patterns['is_hammer'] or ctx.patterns['is_bullish_engulfing'] or
                    ctx.patterns['is_morning_star']) and ctx.current_price >= ctx.vwap - vwap_zone:
                # Multi-Timeframe Alignment: Do not buy CALL if higher-timeframe trend is Bearish
                if ctx.tf15_trend == "BEARISH" or ctx.tf5_trend == "BEARISH":
                    return None
                score = 5
                if ctx.patterns.get('has_volume_support'):
                    score += 1
                if ctx.tf5_trend == "BULLISH":
                    score += 1
                return SignalResult(signal="BUY_CALL", setup=self.name, score=score)
            elif (ctx.patterns['is_shooting_star'] or ctx.patterns['is_bearish_engulfing'] or
                      ctx.patterns['is_evening_star']) and ctx.current_price <= ctx.vwap + vwap_zone:
                # Multi-Timeframe Alignment: Do not buy PUT if higher-timeframe trend is Bullish
                if ctx.tf15_trend == "BULLISH" or ctx.tf5_trend == "BULLISH":
                    return None
                score = 5
                if ctx.patterns.get('has_volume_support'):
                    score += 1
                if ctx.tf5_trend == "BEARISH":
                    score += 1
                return SignalResult(signal="BUY_PUT", setup=self.name, score=score)
        return None

# ---------------------------------------------------------------------------
# Strategy 5: EMA Retest
# ---------------------------------------------------------------------------
class EmaRetestStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "EMA_RETEST"

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        # BUY_CALL: Trend EMA9 > EMA21 and Price > VWAP
        # Retest: Low <= EMA9 * 1.001 and Close > Open and Close > EMA9
        if (ctx.ema9 > ctx.ema21) and (ctx.current_price > ctx.vwap):
            if (ctx.last_candle['low'] <= ctx.ema9 * 1.001) and (ctx.current_price > ctx.last_candle['open']) and (ctx.current_price > ctx.ema9):
                if ctx.tf15_trend == "BEARISH" or ctx.tf5_trend == "BEARISH":
                    return None
                score = 5
                if ctx.patterns.get('has_volume_support'):
                    score += 1
                if ctx.tf5_trend == "BULLISH":
                    score += 1
                return SignalResult(signal="BUY_CALL", setup=self.name, score=score)

        # BUY_PUT: Trend EMA9 < EMA21 and Price < VWAP
        # Retest: High >= EMA9 * 0.999 and Close < Open and Close < EMA9
        elif (ctx.ema9 < ctx.ema21) and (ctx.current_price < ctx.vwap):
            if (ctx.last_candle['high'] >= ctx.ema9 * 0.999) and (ctx.current_price < ctx.last_candle['open']) and (ctx.current_price < ctx.ema9):
                if ctx.tf15_trend == "BULLISH" or ctx.tf5_trend == "BULLISH":
                    return None
                score = 5
                if ctx.patterns.get('has_volume_support'):
                    score += 1
                if ctx.tf5_trend == "BEARISH":
                    score += 1
                return SignalResult(signal="BUY_PUT", setup=self.name, score=score)

        return None

# ---------------------------------------------------------------------------
# Strategy 6: Supertrend Reversal
# ---------------------------------------------------------------------------
class SupertrendReversalStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "ST_REVERSAL"

    @property
    def requires_neutral_signal(self) -> bool:
        return False  # Runs regardless of current signal and can overwrite

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        if len(ctx.df) > 2:
            prev_st = ctx.df.iloc[-2]['st_dir']
            if prev_st == -1 and ctx.st_dir == 1 and ctx.current_price > ctx.vwap:
                return SignalResult(signal="BUY_CALL", setup=self.name, score=2)
            elif prev_st == 1 and ctx.st_dir == -1 and ctx.current_price < ctx.vwap:
                return SignalResult(signal="BUY_PUT", setup=self.name, score=2)
        return None

# ---------------------------------------------------------------------------
# Strategy 7: Inside Bar Breakout
# ---------------------------------------------------------------------------
class InsideBarBreakoutStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "INSIDE_BAR_BREAKOUT"

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        if len(ctx.candles) >= 3 and ctx.adx >= 20:
            prev_candle   = ctx.candles[-2]
            mother_candle = ctx.candles[-3]
            valid_momentum = ctx.patterns.get('has_volume_support') and ctx.adx > 20
            if prev_candle['high'] < mother_candle['high'] and prev_candle['low'] > mother_candle['low']:
                if ctx.is_uptrend and ctx.current_price > mother_candle['high']:
                    if ctx.patterns['strong_candle'] == "STRONG_BULL" and valid_momentum:
                        score = 4
                        if ctx.tf5_trend == "BULLISH":
                            score += 2
                        elif ctx.tf5_trend == "BEARISH":
                            score -= 2
                        return SignalResult(signal="BUY_CALL", setup=self.name, score=score)
                elif ctx.is_downtrend and ctx.current_price < mother_candle['low']:
                    if ctx.patterns['strong_candle'] == "STRONG_BEAR" and valid_momentum:
                        score = 4
                        if ctx.tf5_trend == "BEARISH":
                            score += 2
                        elif ctx.tf5_trend == "BULLISH":
                            score -= 2
                        return SignalResult(signal="BUY_PUT", setup=self.name, score=score)
        return None

# ---------------------------------------------------------------------------
# Strategy 8: Breakout Retest
# ---------------------------------------------------------------------------
class BreakoutRetestStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "BREAKOUT_RETEST"

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        if ctx.adx >= 40 and ctx.patterns.get('has_volume_support'):
            prior_10_high = float(ctx.df['high'].iloc[-12:-2].max()) if len(ctx.df) >= 12 else 0
            prior_10_low  = float(ctx.df['low'].iloc[-12:-2].min())  if len(ctx.df) >= 12 else float('inf')
            retest_band   = ctx.current_price * 0.001
            
            if (ctx.last_candle['high'] > prior_10_high and
                    abs(ctx.last_candle['close'] - prior_10_high) <= retest_band and
                    ctx.patterns['strong_candle'] == "STRONG_BULL"):
                return SignalResult(signal="BUY_CALL", setup=self.name, score=6)
            elif (ctx.last_candle['low'] < prior_10_low and
                      abs(ctx.last_candle['close'] - prior_10_low) <= retest_band and
                      ctx.patterns['strong_candle'] == "STRONG_BEAR"):
                return SignalResult(signal="BUY_PUT", setup=self.name, score=6)
        return None

# ---------------------------------------------------------------------------
# Strategy 9: Compression Breakout
# ---------------------------------------------------------------------------
class CompressionBreakoutStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "COMPRESSION_BREAKOUT"

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        if len(ctx.candles) >= 6 and ctx.adx >= 20:
            valid_momentum = ctx.patterns.get('has_volume_support') and ctx.adx > 20
            
            bb_widths = ctx.df['bb_width'].tail(10).values
            if len(bb_widths) > 5:
                curr_bw = bb_widths[-2] 
                avg_bw = np.mean(bb_widths[:-1])
                is_squeezed = curr_bw < (avg_bw * 0.8)
            else:
                is_squeezed = False
                
            if is_squeezed:
                if ctx.is_uptrend and ctx.patterns['strong_candle'] == "STRONG_BULL" and valid_momentum:
                    score = 4
                    if ctx.tf5_trend == "BULLISH":
                        score += 2
                    elif ctx.tf5_trend == "BEARISH":
                        score -= 2
                    return SignalResult(signal="BUY_CALL", setup=self.name, score=score)
                elif ctx.is_downtrend and ctx.patterns['strong_candle'] == "STRONG_BEAR" and valid_momentum:
                    score = 4
                    if ctx.tf5_trend == "BEARISH":
                        score += 2
                    elif ctx.tf5_trend == "BULLISH":
                        score -= 2
                    return SignalResult(signal="BUY_PUT", setup=self.name, score=score)
        return None

# ---------------------------------------------------------------------------
# Strategy 10: Doji Reversal
# ---------------------------------------------------------------------------
class DojiReversalStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "DOJI_REVERSAL"  # Setup names will be DOJI_TOP_REVERSAL / DOJI_BOTTOM_REVERSAL

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        if ctx.tf5_trend == "BULLISH":
            rsi_overbought = 70
            rsi_oversold = 40
        elif ctx.tf5_trend == "BEARISH":
            rsi_overbought = 60
            rsi_oversold = 30
        else:
            rsi_overbought = 70
            rsi_oversold = 30

        if ctx.patterns.get('is_doji'):
            if ctx.rsi >= rsi_overbought and ctx.current_price > ctx.vwap:
                return SignalResult(signal="BUY_PUT", setup="DOJI_TOP_REVERSAL", score=5)
            elif ctx.rsi <= rsi_oversold and ctx.current_price < ctx.vwap:
                return SignalResult(signal="BUY_CALL", setup="DOJI_BOTTOM_REVERSAL", score=5)
        return None

# ---------------------------------------------------------------------------
# Strategy 11: Reversal Formations (Double Top/Bottom, H&S)
# ---------------------------------------------------------------------------
class ReversalFormationStrategy(BaseStrategy):
    @property
    def name(self) -> str:
        return "REVERSAL_FORMATIONS"

    @property
    def requires_neutral_signal(self) -> bool:
        return True

    def evaluate(self, ctx: SignalContext) -> Optional[SignalResult]:
        if (ctx.patterns.get('is_double_top') or ctx.patterns.get('is_hs_top')) and ctx.macdh_slope < 0:
            setup_name = "HS_TOP" if ctx.patterns.get('is_hs_top') else "DOUBLE_TOP"
            return SignalResult(signal="BUY_PUT", setup=setup_name, score=5)
        elif (ctx.patterns.get('is_double_bottom') or ctx.patterns.get('is_hs_bottom')) and ctx.macdh_slope > 0:
            if ctx.patterns.get('is_hs_bottom'):
                return SignalResult(signal="BUY_CALL", setup="HS_BOTTOM", score=5)
            elif ctx.patterns.get('is_double_bottom'):
                if ctx.current_price >= ctx.vwap or ctx.dow_bias != "DOWNTREND":
                    if not (ctx.current_price >= ctx.vwap and ctx.ema9 >= ctx.ema21):
                        return SignalResult(
                            signal="NEUTRAL",
                            setup="DOUBLE_BOTTOM",
                            score=0,
                            rejection_reason=(
                                "DOUBLE_BOTTOM awaiting bullish confirmation: "
                                f"price={ctx.current_price:.1f}, VWAP={ctx.vwap:.1f}, "
                                f"EMA9={ctx.ema9:.1f}, EMA21={ctx.ema21:.1f}"
                            ),
                        )
                    return SignalResult(signal="BUY_CALL", setup="DOUBLE_BOTTOM", score=5)
                else:
                    return SignalResult(signal="NEUTRAL", setup="DOUBLE_BOTTOM", score=0,
                                        rejection_reason="DOUBLE_BOTTOM blocked: Counter-trend BUY_CALL in DOWNTREND below VWAP")
        return None
