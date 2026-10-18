"""
analyzer/trend_analyzer.py
--------------------------
The main orchestrator class that coordinates market state, indicator computation,
strategy evaluation, post-signal filtering, scoring, and diagnostics.
"""

from typing import List, Dict, Any, Tuple, Optional
from datetime import datetime, time, timedelta
import numpy as np
import pandas as pd

from app.models.trade import TradeType
from app.utils.patterns import identify_patterns, is_strong_candle
from app.utils.logger import CustomLogger

# Modular package imports
from app.analyzer.config import Config, DEFAULT_CONFIG
from app.analyzer.context import MarketState, get_state, update_context, calculate_cpr
from app.analyzer.regime import detect_market_regime
from app.analyzer.market_structure import check_dow_theory_and_divergence
from app.analyzer.indicators import (
    compute_indicators,
    resample_to_5min,
    resample_to_15min,
    calculate_vwap,
    check_momentum_exit
)
from app.analyzer.strategies import (
    SignalContext,
    ImpulseScalpStrategy,
    TrendPullbackContinuationStrategy,
    CprBounceStrategy,
    VwapBounceStrategy,
    EmaRetestStrategy,
    SupertrendReversalStrategy,
    InsideBarBreakoutStrategy,
    BreakoutRetestStrategy,
    CompressionBreakoutStrategy,
    DojiReversalStrategy,
    ReversalFormationStrategy
)
from app.analyzer.filters import is_time_valid, apply_filters
from app.analyzer.scoring import calculate_score
from app.analyzer.diagnostics import collect_candle_evaluation
from app.analyzer.signal_builder import build_neutral_placeholder, build_signal

class TrendAnalyzer:
    """
    Class-based Trend Analyzer (Per User/Session).
    Removes Global State pollution.
    """
    
    def __init__(self, user_id: str, config: dict = None):
        self.user_id = user_id
        self.config = {**DEFAULT_CONFIG, **(config or {})}
        self.state: Dict[str, MarketState] = {}  # instrument_key -> MarketState
        self.logger = CustomLogger("Analyzer")
        self.candle_evaluations = []
        
    def _get_state(self, symbol: str) -> MarketState:
        return get_state(self.state, symbol)

    def detect_market_regime(self, df: pd.DataFrame) -> str:
        return detect_market_regime(df)

    def update_context(self, symbol: str, pcr: float = None, cpr: Dict = None, oi_data: Dict = None):
        s = self._get_state(symbol)
        update_context(s, pcr=pcr, cpr=cpr, oi_data=oi_data)

    def calculate_cpr(self, daily_candle: Dict) -> Dict:
        return calculate_cpr(daily_candle)
    
    def resample_to_5min(self, candles: List[Dict]) -> pd.DataFrame:
        return resample_to_5min(candles)

    def resample_to_15min(self, candles: List[Dict]) -> pd.DataFrame:
        return resample_to_15min(candles)

    def analyze_oi_trends(self, state: MarketState) -> str:
        """
        Analyze OI History for sentiment and surges.
        Returns: BULLISH, BEARISH, NEUTRAL
        """
        if len(state.oi_history) < 2:
            return "NEUTRAL"
            
        # 1. PCR Trend
        curr_pcr = state.oi_history[-1]['pcr']
        prev_pcr = state.oi_history[0]['pcr']  # From start of window
        
        sentiment = "NEUTRAL"
        if curr_pcr > 1.2 and curr_pcr > prev_pcr:
            sentiment = "BULLISH"  # High PCR and Rising
        elif curr_pcr < 0.8 and curr_pcr < prev_pcr:
            sentiment = "BEARISH"  # Low PCR and Falling
            
        # 2. OI Surge Detection (Institutional Move)
        curr_total_oi = state.oi_history[-1]['call_oi'] + state.oi_history[-1]['put_oi']
        prev_total_oi = state.oi_history[-2]['call_oi'] + state.oi_history[-2]['put_oi']
        
        if prev_total_oi > 0:
            pct_change = (curr_total_oi - prev_total_oi) / prev_total_oi
            if pct_change >= 0.05:  # >= 5% surge in last snapshot
                state.last_oi_surge = {"pct": pct_change, "time": state.oi_history[-1]['timestamp']}
                
        return sentiment

    def process_tick(self, instrument_key: str, candle: Dict, is_index: bool = False) -> Dict:
        """
        Main entry point for processing a new 1-min candle.
        Returns a Signal Dict if opportunity found, else empty.
        """
        if is_index:
            self.logger.debug(f"Processing 1-min candle for {instrument_key} (C={candle['close']})")
        
        s = self._get_state(instrument_key)
        s.last_evaluation = None
        
        # 1. Update Candle Store
        # Ensure timestamp uniqueness
        if s.candles and s.candles[-1]['timestamp'] == candle['timestamp']:
            s.candles[-1] = candle  # Update current minute
        else:
            s.candles.append(candle)
            
        # Keep manageable history
        if len(s.candles) > 300:
            s.candles = s.candles[-300:]
            
        if not is_index or len(s.candles) < 50:
            return {}
            
        # 2. Analyze
        return self.analyze_scalping_signals(instrument_key, s)

    def analyze_scalping_signals(self, symbol: str, state: MarketState) -> Dict:
        candles = state.candles
        last_candle = candles[-1]
        timestamp = last_candle['timestamp']
        current_price = last_candle['close']

        # --- Multi-Timeframe Analysis (5min) ---
        df_5m = self.resample_to_5min(state.candles)
        tf5_trend = "NEUTRAL"
        if not df_5m.empty and len(df_5m) >= 3:
             df_5m['ema21'] = df_5m['close'].ewm(span=21, adjust=False).mean()
             last_5m = df_5m.iloc[-1]
             if pd.notna(last_5m['ema21']):
                 if last_5m['close'] > last_5m['ema21']:
                     tf5_trend = "BULLISH"
                 elif last_5m['close'] < last_5m['ema21']:
                     tf5_trend = "BEARISH"

        # --- Multi-Timeframe Analysis (15min) ---
        df_15m = self.resample_to_15min(state.candles)
        tf15_trend = "NEUTRAL"
        if not df_15m.empty and len(df_15m) >= 3:
             df_15m['ema21'] = df_15m['close'].ewm(span=21, adjust=False).mean()
             last_15m = df_15m.iloc[-1]
             if pd.notna(last_15m['ema21']):
                 if last_15m['close'] > last_15m['ema21']:
                     tf15_trend = "BULLISH"
                 elif last_15m['close'] < last_15m['ema21']:
                     tf15_trend = "BEARISH"

        # --- Indicator Calculation (1min) ---
        df = compute_indicators(candles, Config.ATR_PERIOD)
        if df.empty:
            return {}

        # VWAP (Intraday)
        vwap = self._calculate_vwap(state, last_candle)

        # --- Current Values ---
        c = df.iloc[-1]
        p = df.iloc[-2] if len(df) > 1 else c

        ema5, ema9, ema21, ema50 = c['ema5'], c['ema9'], c['ema21'], c['ema50']
        rsi, adx, atr = c['rsi'], c['adx'], c['atr']
        st_dir = c['st_dir']
        alma9 = c['alma9']
        zscore = c['zscore20']

        stoch_k, stoch_d = c['stoch_k'], c['stoch_d']
        prev_stoch_k, prev_stoch_d = p['stoch_k'], p['stoch_d']

        ema5_slope = ema5 - p['ema5']
        macdh_slope = c['macdh'] - p['macdh']

        dow_bias, div_score = check_dow_theory_and_divergence(df)
        current_regime = self.detect_market_regime(df)
        self.logger.debug(f"Market Regime: {current_regime} (Enabled: {self.config.get('ENABLE_REGIME_ENGINE', False)})")

        is_uptrend = dow_bias == "UPTREND" and current_price > vwap
        is_downtrend = dow_bias == "DOWNTREND" and current_price < vwap

        impulse_long_allowed = ema5_slope > 0 and macdh_slope > 0
        impulse_short_allowed = ema5_slope < 0 and macdh_slope < 0

        stoch_long_trigger = (prev_stoch_k <= prev_stoch_d) and (stoch_k > stoch_d) and (stoch_k < 20)
        stoch_short_trigger = (prev_stoch_k >= prev_stoch_d) and (stoch_k < stoch_d) and (stoch_k > 80)

        # Pattern Recognition
        levels = [vwap, ema9, ema21]
        patterns = identify_patterns(candles, key_levels=levels)

        # Always cache fresh indicators for snapshots and auditing
        state.last_indicators = {
            "timestamp": timestamp,
            "rsi": float(rsi) if not pd.isna(rsi) else 0.0,
            "adx": float(adx) if not pd.isna(adx) else 0.0,
            "atr": float(atr) if not pd.isna(atr) else 0.0,
            "ema9": float(ema9) if not pd.isna(ema9) else 0.0,
            "ema21": float(ema21) if not pd.isna(ema21) else 0.0,
            "alma9": float(alma9) if not pd.isna(alma9) else 0.0,
            "zscore": float(zscore) if not pd.isna(zscore) else 0.0,
            "st_dir": int(st_dir),
            "tf5_trend": tf5_trend,
            "tf15_trend": tf15_trend,
            "regime": current_regime,
            "vol_ratio": float(patterns.get('vol_ratio', patterns.get('volume_ratio', 1.0))),
            "dow_bias": dow_bias,
            "vwap": float(vwap)
        }

        # --- Signal Entry Filters ---
        # 1. Duplicate Signal Check
        if state.last_signal_time and state.last_signal_time == timestamp:
            return {}

        # 2. Time Check
        opening_only = not self._is_time_valid(timestamp)
        if opening_only and not (self.config.get("ENABLE_OPENING_RANGE_ENTRY", False) and time(9, 25) <= timestamp.time() <= time(10, 0)):
            return {}

        is_momentum_bull = adx > 40 and current_price > vwap and patterns['strong_candle'] == "STRONG_BULL"
        is_momentum_bear = adx > 40 and current_price < vwap and patterns['strong_candle'] == "STRONG_BEAR"
        
        active_patterns = [pat for pat, val in patterns.items() if val is True]
        if patterns.get("strong_candle") and patterns["strong_candle"] != "NEUTRAL":
            active_patterns.append(patterns["strong_candle"])
        pattern_str = ", ".join(active_patterns) if active_patterns else "None"
        
        self.logger.debug(f"🐛 Technical Context: RSI={rsi:.1f}, ADX={adx:.1f}, ALMA={alma9:.1f}, ZScore={zscore:.2f}, VWAP={vwap:.1f}, EMA21={ema21:.1f}, Pattern={pattern_str}")

        ctx = SignalContext(
            symbol=symbol,
            state=state,
            candles=candles,
            df=df,
            current_price=current_price,
            last_candle=last_candle,
            timestamp=timestamp,
            vwap=vwap,
            current_regime=current_regime,
            dow_bias=dow_bias,
            div_score=div_score,
            tf5_trend=tf5_trend,
            tf15_trend=tf15_trend,
            patterns=patterns,
            is_uptrend=is_uptrend,
            is_downtrend=is_downtrend,
            impulse_long_allowed=impulse_long_allowed,
            impulse_short_allowed=impulse_short_allowed,
            stoch_long_trigger=stoch_long_trigger,
            stoch_short_trigger=stoch_short_trigger,
            is_momentum_bull=is_momentum_bull,
            is_momentum_bear=is_momentum_bear,
            ema5=ema5,
            ema9=ema9,
            ema21=ema21,
            ema50=ema50,
            rsi=rsi,
            adx=adx,
            atr=atr,
            stoch_k=stoch_k,
            stoch_d=stoch_d,
            prev_stoch_k=prev_stoch_k,
            prev_stoch_d=prev_stoch_d,
            ema5_slope=ema5_slope,
            macdh_slope=macdh_slope,
            st_dir=st_dir,
            alma9=alma9,
            zscore=zscore,
            upper_bb=c.get('upper_bb', 0.0)
        )

        signal = "NEUTRAL"
        setup = ""
        score = 0
        rejection_reason = "No Setup/Pattern"

        strategies = [
            ImpulseScalpStrategy(),
            TrendPullbackContinuationStrategy(),
            CprBounceStrategy(),
            VwapBounceStrategy(),
            EmaRetestStrategy(),
            SupertrendReversalStrategy(),
            InsideBarBreakoutStrategy(),
            BreakoutRetestStrategy(),
            CompressionBreakoutStrategy(),
            DojiReversalStrategy(),
            ReversalFormationStrategy()
        ]

        for strat in strategies:
            if strat.requires_neutral_signal and signal != "NEUTRAL":
                continue
            
            res = strat.evaluate(ctx)
            if res is not None:
                if res.signal != "NEUTRAL" or res.rejection_reason != "":
                    signal = res.signal
                    setup = res.setup
                    score = res.score
                    if res.rejection_reason:
                        rejection_reason = res.rejection_reason

        from app.analyzer.opening_range import opening_candidate
        candidate, opening_reason = opening_candidate(ctx, self.config)
        state.last_indicators["opening_entry_reason"] = opening_reason
        if opening_only:
            signal, setup, score, rejection_reason = "NEUTRAL", "", 0, opening_reason
        if (signal == "NEUTRAL" or opening_only) and candidate:
            signal, setup, score, rejection_reason = candidate, "OPENING_RANGE_BREAKOUT", 7, ""
        if opening_only and not candidate:
            state.last_rejection_reason = opening_reason
            return {}

        # --- Rule 2: Trend-Continuation PUT Exception Candidate (Paper / Shadow Rule) ---
        enable_put_continuation = self.config.get("ENABLE_TREND_CONTINUATION_PUT", True) or self.config.get("ENABLE_TREND_CONTINUATION_PUT_PAPER", True)
        if signal == "NEUTRAL" and enable_put_continuation:
            if tf15_trend == "BEARISH" and adx >= 25 and zscore < -2.0:
                is_bear_candle = (
                    patterns.get('strong_candle') == "STRONG_BEAR" or 
                    patterns.get('is_bearish_engulfing') or 
                    patterns.get('is_shooting_star') or
                    (last_candle['close'] < last_candle['open'] and current_price < vwap)
                )
                if is_bear_candle and is_downtrend:
                    signal = "BUY_PUT"
                    setup = "TREND_CONTINUATION_PUT_EXCEPTION"
                    score = BASE_SCORES.get("TREND_CONTINUATION_PUT_EXCEPTION", 5)
                    rejection_reason = ""

        original_signal = signal
        signal, rejection_reason = apply_filters(ctx, signal, setup, self.config, self.logger)

        state.last_indicators.update({
            "vol_ratio": float(patterns.get('vol_ratio', patterns.get('volume_ratio', 1.0))),
            "dow_bias": dow_bias,
            "vwap": float(vwap)
        })

        score_components = {}
        if signal != "NEUTRAL":
            oi_sentiment = self.analyze_oi_trends(state)
            score, signal, score_rejection_reason = calculate_score(
                ctx, signal, setup, score, oi_sentiment, self.config, self.logger,
                audit=score_components,
            )
            if signal == "NEUTRAL":
                rejection_reason = score_rejection_reason

        eval_dict = collect_candle_evaluation(ctx, signal, setup, score, rejection_reason, original_signal)
        state.last_evaluation = dict(eval_dict, score_components=score_components or None,
                                     history_candles=len(candles), ema9=float(ema9),
                                     ema50=float(ema50))
        self.candle_evaluations.append(eval_dict)

        if signal == "NEUTRAL":
            if rejection_reason in (
                "blocked_by_vwap_time_window", 
                "blocked_by_reversal_morning_filter",
                "REJECTED_BY_COUNTER_TREND_CALL_GUARD"
            ):
                return build_neutral_placeholder(ctx, rejection_reason, original_signal, setup, self.logger)
            self.logger.info(f"[ANALYSIS] {symbol}: NEUTRAL | {rejection_reason}")
            state.last_rejection_reason = rejection_reason
            return {}

        state.last_rejection_reason = "SIGNAL_GENERATED"
        
        if score < Config.MIN_SCORE:
            reason = f"Low Score {score}"
            self.logger.info(f"[ANALYSIS] {symbol}: IGNORED | {reason}")
            return {
                "signal": "IGNORED",
                "decision": "IGNORED",
                "reason": reason,
                "rejection_reason": reason,
                "setup": setup,
                "confidence": score,
                "original_signal": original_signal,
            }

        return build_signal(ctx, signal, setup, score, self.config, self.logger)

    def _is_time_valid(self, dt: datetime) -> bool:
        return is_time_valid(dt)
        
    def check_momentum_exit(self, trade_type: TradeType, candles: List[Dict]) -> bool:
        return check_momentum_exit(trade_type, candles)

    def _calculate_vwap(self, state: MarketState, candle: Dict) -> float:
        return calculate_vwap(state, candle)
