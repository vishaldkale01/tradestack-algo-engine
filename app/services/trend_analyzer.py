from typing import List, Dict, Any, Tuple, Optional
from datetime import datetime, time, timedelta
import numpy as np
import pandas as pd
import pandas_ta as ta
from dataclasses import dataclass, field
from app.models.trade import TradeType
from app.utils.patterns import identify_patterns, is_strong_candle
from app.utils.math_utils import calculate_alma, calculate_zscore
from app.utils.logger import CustomLogger

def get_pivots_with_indices(series: np.ndarray, is_high: bool) -> List[Tuple[int, float]]:
    pivots = []
    # Using a 5-bar fractal window: 2 bars on each side for professional use
    for i in range(2, len(series) - 2):
        if is_high:
            if series[i] > series[i-1] and series[i] > series[i-2] and series[i] > series[i+1] and series[i] > series[i+2]:
                pivots.append((i, series[i]))
        else:
            if series[i] < series[i-1] and series[i] < series[i-2] and series[i] < series[i+1] and series[i] < series[i+2]:
                pivots.append((i, series[i]))
    return pivots

def check_dow_theory_and_divergence(df: pd.DataFrame) -> Tuple[str, int]:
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

# -----------------------------------------------------------------------------
# CONSTANTS & CONFIGURATION
# -----------------------------------------------------------------------------

class Config:
    # Risk & Strategy
    ATR_PERIOD = 14
    ATR_MIN_THRESHOLD = 5.0
    SL_MULTIPLIER = 1.5 # Increased from 1.2
    TARGET_MULTIPLIER = 2.25 # Enforcing >1.5 RR ratio per NCFM workbook
    
    
    # Time Windows
    TIME_MORNING_START = time(9, 15) # From open
    TIME_MORNING_END = time(10, 15) # First Hour cutoff
    TIME_AFTERNOON_START = time(14, 30) # Final Hour restart
    TIME_AFTERNOON_END = time(15, 30) # Until close
    
    # Selection
    MIN_SCORE = 6 # Stricter (Raised from 5)

@dataclass
class MarketState:
    """Holds state for a single instrument"""
    candles: List[Dict] = field(default_factory=list)
    vwap: Dict = field(default_factory=lambda: {'cum_pv': 0.0, 'cum_vol': 0.0, 'last_reset': None})
    orb: Dict = field(default_factory=lambda: {'high': 0.0, 'low': 0.0, 'set': False})
    pcr: float = 1.0
    cpr: Dict = field(default_factory=lambda: {'tc': 0, 'bc': 0, 'pivot': 0})
    oi_history: List[Dict] = field(default_factory=list) # [{'timestamp': ..., 'pcr': ..., 'call_oi': ..., 'put_oi': ...}]
    last_oi_surge: Optional[Dict] = None
    last_signal_time: Optional[datetime] = None
    last_indicators: Dict = field(default_factory=dict)
    last_rejection_reason: str = "N/A"

class TrendAnalyzer:
    """
    Class-based Trend Analyzer (Per User/Session).
    Removes Global State pollution.
    """
    
    def __init__(self, user_id: str):
        self.user_id = user_id
        self.state: Dict[str, MarketState] = {} # instrument_key -> MarketState
        self.logger = CustomLogger("Analyzer")
        
    def _get_state(self, symbol: str) -> MarketState:
        if symbol not in self.state:
            self.state[symbol] = MarketState()
        return self.state[symbol]

    def update_context(self, symbol: str, pcr: float = None, cpr: Dict = None, oi_data: Dict = None):
        """
        Update slowly changing context (PCR, CPR, OI).
        """
        s = self._get_state(symbol)
        
        if pcr is not None:
            s.pcr = pcr
            
        if cpr is not None:
            s.cpr = cpr
            
        if oi_data:
            # oi_data expected: {'timestamp': datetime, 'call_oi': float, 'put_oi': float, 'pcr': float}
            # Append if new timestamp
            if not s.oi_history or s.oi_history[-1]['timestamp'] != oi_data['timestamp']:
                s.oi_history.append(oi_data)
                # Keep last 20 records (approx 100 mins if 5 min poll)
                if len(s.oi_history) > 20: 
                    s.oi_history = s.oi_history[-20:]

    def calculate_cpr(self, daily_candle: Dict) -> Dict:
        """Calculate CPR from previous day's High/Low/Close"""
        h = daily_candle['high']
        l = daily_candle['low']
        c = daily_candle['close']
        
        pivot = (h + l + c) / 3
        bc = (h + l) / 2
        tc = (pivot - bc) + pivot
        
        return {
            "pivot": pivot,
            "bc": min(bc, tc), # BC is always lower level visually for calculation
            "tc": max(bc, tc),
            "width": abs(tc - bc)
        }
    
    def resample_to_5min(self, candles: List[Dict]) -> pd.DataFrame:
        """Resample 1-min candles to 5-min DataFrame"""
        if not candles:
            return pd.DataFrame()
            
        df = pd.DataFrame(candles)
        df['timestamp'] = pd.to_datetime(df['timestamp'])
        df.set_index('timestamp', inplace=True)
        
        # Resample
        df_5m = df.resample('5min').agg({
            'open': 'first',
            'high': 'max',
            'low': 'min',
            'close': 'last',
            'volume': 'sum'
        }).dropna()
        
        return df_5m

    def analyze_oi_trends(self, state: MarketState) -> str:
        """
        Analyze OI History for sentiment and surges.
        Returns: BULLISH, BEARISH, NEUTRAL
        """
        if len(state.oi_history) < 2:
            return "NEUTRAL"
            
        # 1. PCR Trend
        curr_pcr = state.oi_history[-1]['pcr']
        prev_pcr = state.oi_history[0]['pcr'] # From start of window
        
        sentiment = "NEUTRAL"
        if curr_pcr > 1.2 and curr_pcr > prev_pcr:
            sentiment = "BULLISH" # High PCR and Rising
        elif curr_pcr < 0.8 and curr_pcr < prev_pcr:
            sentiment = "BEARISH" # Low PCR and Falling
            
        # 2. OI Surge Detection (Institutional Move)
        # Calculate % Change in total OI over last 5 mins (or history)
        curr_total_oi = state.oi_history[-1]['call_oi'] + state.oi_history[-1]['put_oi']
        prev_total_oi = state.oi_history[-2]['call_oi'] + state.oi_history[-2]['put_oi']
        
        if prev_total_oi > 0:
            pct_change = (curr_total_oi - prev_total_oi) / prev_total_oi
            if pct_change >= 0.05: # >= 5% surge in last snapshot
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
        
        # 1. Update Candle Store
        # Ensure timestamp uniqueness
        if s.candles and s.candles[-1]['timestamp'] == candle['timestamp']:
            s.candles[-1] = candle # Update current minute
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
        
        # --- Filters ---
        # 1. Duplicate Signal Check
        if state.last_signal_time and state.last_signal_time == timestamp:
            return {}
            
        # 2. Time Check
        if not self._is_time_valid(timestamp.time()):
            return {}
            
        # 3. Stale Data Check (Max 10s lag allowed for processing)
        lag = (datetime.now() - timestamp).total_seconds()
        if lag > 65: # Allow 1 min candle + 5s buffer
             # In backtest this will trigger, so careful. 
             # For live, we expect 'timestamp' to be close to 'now'
             pass 
             
        # --- Multi-Timeframe Analysis (5min) ---
        df_5m = self.resample_to_5min(state.candles)
        tf5_trend = "NEUTRAL"
        
        if not df_5m.empty and len(df_5m) > 10:
             # TA-Lib/Pandas-TA EMA might return Series or DataFrame depending on version/config
             ema_series = df_5m.ta.ema(length=21)
             if isinstance(ema_series, pd.DataFrame):
                 ema_series = ema_series.iloc[:, 0]
                 
             df_5m['ema21'] = ema_series
             
             last_5m = df_5m.iloc[-1]
             # Simple trend check: Close > EMA21 on 5m
             # Handle NaN (if not enough data for EMA21)
             if pd.notna(last_5m['ema21']):
                 if last_5m['close'] > last_5m['ema21']:
                     tf5_trend = "BULLISH"
                 elif last_5m['close'] < last_5m['ema21']:
                     tf5_trend = "BEARISH"

        # --- Indicator Calculation (1min) ---
        df = pd.DataFrame(candles)
        df['ema5'] = df.ta.ema(length=5)
        df['ema9'] = df.ta.ema(length=9)
        df['ema21'] = df.ta.ema(length=21)
        df['rsi'] = df.ta.rsi(length=14)
        df['atr'] = df.ta.atr(length=Config.ATR_PERIOD)
        
        # Stochastics (14, 3, 3)
        stoch_df = df.ta.stoch(k=14, d=3, smooth_k=3)
        if stoch_df is not None and not stoch_df.empty:
            df['stoch_k'] = stoch_df.iloc[:, 0]
            df['stoch_d'] = stoch_df.iloc[:, 1]
        else:
            df['stoch_k'] = 50
            df['stoch_d'] = 50
        
        # --- SciPy/NumPy Advanced Indicators ---
        prices = df['close'].values
        df['alma9'] = calculate_alma(prices, window=9, offset=0.85, sigma=6)
        df['zscore20'] = calculate_zscore(prices, window=20)
        
        # MACD
        macd_df = df.ta.macd(fast=12, slow=26, signal=9)
        if macd_df is not None and not macd_df.empty:
            macdh_col = [c for c in macd_df.columns if 'MACDh' in c]
            if macdh_col:
                df['macdh'] = macd_df[macdh_col[0]]
            else:
                df['macdh'] = 0
        else:
            df['macdh'] = 0
        
        # ADX
        adx_df = df.ta.adx(length=14)
        if adx_df is not None and not adx_df.empty:
            df['adx'] = adx_df['ADX_14']
        else:
            df['adx'] = 0

        # Bollinger Bands
        bb_df = df.ta.bbands(length=20, std=2)
        upper_bb = 0.0
        if bb_df is not None and not bb_df.empty:
            bb_bw_col = [c for c in bb_df.columns if 'BBB_' in c]
            if bb_bw_col:
                df['bb_width'] = bb_df[bb_bw_col[0]]
            else:
                df['bb_width'] = 100
            
            bbu_col = [c for c in bb_df.columns if 'BBU_' in c]
            if bbu_col:
                upper_bb = float(bb_df[bbu_col[0]].iloc[-1])
        else:
            df['bb_width'] = 100

        # Supertrend (7, 3) - New Addition
        st = df.ta.supertrend(length=7, multiplier=3)
        # supertrend returns 4 columns usually, we need the direction/value
        # pandas_ta columns: SUPERT_7_3.0 vs SUPERT_7_3
        if st is not None:
             # Dynamically check columns to be safe across versions
             cols = st.columns
             if 'SUPERT_7_3.0' in cols:
                 df['st_val'] = st['SUPERT_7_3.0']
                 df['st_dir'] = st['SUPERTd_7_3.0'] 
             elif 'SUPERT_7_3' in cols:
                 df['st_val'] = st['SUPERT_7_3']
                 df['st_dir'] = st['SUPERTd_7_3']
             else:
                 # Fallback: Index 0=Value, 1=Direction
                 df['st_val'] = st.iloc[:, 0]
                 df['st_dir'] = st.iloc[:, 1]
        else:
             df['st_val'] = 0
             df['st_dir'] = 0

        # VWAP (Intraday)
        vwap = self._calculate_vwap(state, last_candle)
        
        # --- Current Values ---
        c = df.iloc[-1]
        p = df.iloc[-2] if len(df) > 1 else c
        
        ema5, ema9, ema21 = c['ema5'], c['ema9'], c['ema21']
        rsi, adx, atr = c['rsi'], c['adx'], c['atr']
        st_dir = c['st_dir']
        alma9 = c['alma9']
        zscore = c['zscore20']
        
        stoch_k, stoch_d = c['stoch_k'], c['stoch_d']
        prev_stoch_k, prev_stoch_d = p['stoch_k'], p['stoch_d']
        
        ema5_slope = ema5 - p['ema5']
        macdh_slope = c['macdh'] - p['macdh']
        
        dow_bias, div_score = check_dow_theory_and_divergence(df)
        
        # --- Logic ---
        signal = "NEUTRAL"
        setup = ""
        score = 0
        
        if div_score != 0:
            score += div_score
            self.logger.debug(f"🐛 MACD Divergence detected: score adjustment {div_score}")
        
        # Bias Detection: Dow Theory implementation replacing simple EMA filter
        is_uptrend = dow_bias == "UPTREND" and current_price > vwap
        is_downtrend = dow_bias == "DOWNTREND" and current_price < vwap
        
        # Impulse System Rules
        impulse_long_allowed = ema5_slope > 0 and macdh_slope > 0
        impulse_short_allowed = ema5_slope < 0 and macdh_slope < 0
        
        # Stochastics triggering
        stoch_long_trigger = (prev_stoch_k <= prev_stoch_d) and (stoch_k > stoch_d) and (stoch_k < 20)
        stoch_short_trigger = (prev_stoch_k >= prev_stoch_d) and (stoch_k < stoch_d) and (stoch_k > 80)

        # Cache indicators for snapshots (ensures standard floats)
        state.last_indicators = {
            "rsi": float(rsi) if not pd.isna(rsi) else 0.0,
            "adx": float(adx) if not pd.isna(adx) else 0.0,
            "atr": float(atr) if not pd.isna(atr) else 0.0,
            "ema9": float(ema9) if not pd.isna(ema9) else 0.0,
            "ema21": float(ema21) if not pd.isna(ema21) else 0.0,
            "alma9": float(alma9) if not pd.isna(alma9) else 0.0,
            "zscore": float(zscore) if not pd.isna(zscore) else 0.0,
            "st_dir": int(st_dir),
            "tf5_trend": tf5_trend
        }

        # Pattern Recognition with Location Sensitivity
        # Identify key levels for current candle
        levels = [vwap, ema9, ema21]
        patterns = identify_patterns(candles, key_levels=levels)

        # Momentum Reversal / Breakthrough
        # If ADX is very high, we might catch a strong reversal before EMA cross
        is_momentum_bull = adx > 40 and current_price > vwap and patterns['strong_candle'] == "STRONG_BULL"
        is_momentum_bear = adx > 40 and current_price < vwap and patterns['strong_candle'] == "STRONG_BEAR"
        
        # Log Technical Context for Parser
        active_patterns = [p for p, val in patterns.items() if val is True]
        if patterns.get("strong_candle") and patterns["strong_candle"] != "NEUTRAL":
            active_patterns.append(patterns["strong_candle"])
        pattern_str = ", ".join(active_patterns) if active_patterns else "None"
        
        self.logger.debug(f"🐛 Technical Context: RSI={rsi:.1f}, ADX={adx:.1f}, ALMA={alma9:.1f}, ZScore={zscore:.2f}, VWAP={vwap:.1f}, EMA21={ema21:.1f}, Pattern={pattern_str}")

        # Strategy 1: Trend Pullback / Continuation / Momentum Reversal
        # Pre-req: ADX >= 20 (Trend exists)
        if adx < 25:
            rejection_reason = f"No Trend (ADX={adx:.1f} < 25, trend-following strategies require 25+)"
        else:
            # Specific rejection tests
            if current_price <= vwap:
                rejection_reason = "Trend Filter: Price below VWAP"
            elif not is_uptrend and not is_downtrend:
                rejection_reason = "Trend Filter: Dow Theory bias is SIDEWAYS"
            else:
                rejection_reason = "No Setup/Pattern"

            # Strict Impulse System & Stochastic Validation (Hyper-Scalping)
            if impulse_long_allowed and stoch_long_trigger and is_uptrend:
                 signal = "BUY_CALL"
                 setup = "IMPULSE_SCALP"
                 score += 5
            elif impulse_short_allowed and stoch_short_trigger and is_downtrend:
                 signal = "BUY_PUT"
                 setup = "IMPULSE_SCALP"
                 score += 5
                 
            # Fallback to existing momentum breakouts if impulse not triggered
            if signal == "NEUTRAL":
                # 1. Bullish Opportunities
                if is_uptrend or is_momentum_bull:
                    # Hammer or Bullish Engulfing or Momentum
                    if patterns['is_bullish_engulfing'] or patterns['is_hammer'] or patterns['strong_candle'] == "STRONG_BULL":
                        is_momentum = is_momentum_bull or (adx > 45 and patterns['strong_candle'] == "STRONG_BULL")
                        if patterns['volume_ratio'] < 1.3 and not is_momentum: 
                            rejection_reason = f"Low Volume Confirmation ({patterns['volume_ratio']:.2f}x)"
                        elif patterns.get('ham_at_level') or patterns['is_bullish_engulfing'] or is_momentum:
                            signal = "BUY_CALL"
                            setup = "MOMENTUM_ENTRY" if is_momentum_bull else ("TREND_CONTINUATION" if adx > 40 else "TREND_PULLBACK")
                            score += 4 
                            if tf5_trend == "BULLISH": score += 2
                            elif tf5_trend == "BEARISH": score -= 2

                # 2. Bearish Opportunities
                elif is_downtrend or is_momentum_bear:
                    if current_price >= vwap:
                        rejection_reason = "Trend Filter: Price above VWAP"
                    elif not is_downtrend and not is_momentum_bear:
                        rejection_reason = "Trend Filter: Dow Theory bias is not DOWNTREND"
                    
                    if patterns['is_bearish_engulfing'] or patterns['is_shooting_star'] or patterns['strong_candle'] == "STRONG_BEAR":
                         is_momentum = is_momentum_bear or (adx > 45 and patterns['strong_candle'] == "STRONG_BEAR")
                         if patterns['volume_ratio'] < 1.3 and not is_momentum:
                            rejection_reason = f"Low Volume Confirmation ({patterns['volume_ratio']:.2f}x)"
                         elif patterns.get('ss_at_level') or patterns['is_bearish_engulfing'] or is_momentum:
                            signal = "BUY_PUT"
                            setup = "MOMENTUM_ENTRY" if is_momentum_bear else ("TREND_CONTINUATION" if adx > 40 else "TREND_PULLBACK")
                            score += 4
                            if tf5_trend == "BEARISH": score += 2
                            elif tf5_trend == "BULLISH": score -= 2
        
        # Strategy 2: CPR Rejection / Bounce
        # If price touches CPR Top/Bottom and reverses
        if state.cpr['pivot'] > 0:
             tc, bc = state.cpr['tc'], state.cpr['bc']
             # Rejection from Top Central (TC) in Uptrend
             if is_uptrend and abs(last_candle['low'] - tc) < 15:
                  if patterns['is_hammer'] or patterns['is_bullish_engulfing']:
                       signal = "BUY_CALL"
                       setup = "CPR_BOUNCE"
                       score += 5 
             # Rejection from Bottom Central (BC) in Downtrend
             elif is_downtrend and abs(last_candle['high'] - bc) < 15:
                  if patterns['is_shooting_star'] or patterns['is_bearish_engulfing']:
                       signal = "BUY_PUT"
                       setup = "CPR_BOUNCE"
                       score += 5

        # Strategy 3: Supertrend Reversal
        # Aggressive entry on ST flip
        # Check previous candle ST
        if len(df) > 2:
            prev_st = df.iloc[-2]['st_dir']
            if prev_st == -1 and st_dir == 1 and current_price > vwap:
                 signal = "BUY_CALL"
                 setup = "ST_REVERSAL"
                 score += 2
            elif prev_st == 1 and st_dir == -1 and current_price < vwap:
                 signal = "BUY_PUT"
                 setup = "ST_REVERSAL"
                 score += 2

        # Strategy 4: Inside Bar Breakout
        # Previous candle was an Inside Bar, current candle breaks out in trend direction
        if len(candles) >= 3 and signal == "NEUTRAL" and adx >= 20: # Require baseline trend
            prev_candle = candles[-2]
            mother_candle = candles[-3]
            
            # Requires volume spike AND a completely established trend
            valid_momentum = patterns.get('has_volume_support') and adx > 20
            
            # Check if previous was inside bar
            if prev_candle['high'] < mother_candle['high'] and prev_candle['low'] > mother_candle['low']:
                if is_uptrend and current_price > mother_candle['high']: # Broke mother bar high
                    if patterns['strong_candle'] == "STRONG_BULL" and valid_momentum:
                        signal = "BUY_CALL"
                        setup = "INSIDE_BAR_BREAKOUT"
                        score += 4
                        if tf5_trend == "BULLISH": score += 2
                        elif tf5_trend == "BEARISH": score -= 2
                
                elif is_downtrend and current_price < mother_candle['low']: # Broke mother bar low
                    if patterns['strong_candle'] == "STRONG_BEAR" and valid_momentum:
                        signal = "BUY_PUT"
                        setup = "INSIDE_BAR_BREAKOUT"
                        score += 4
                        if tf5_trend == "BEARISH": score += 2
                        elif tf5_trend == "BULLISH": score -= 2

        # Strategy 5: Compression Breakout
        # Breaking out of a tight range with strong momentum (Bollinger Band Squeeze)
        if len(candles) >= 6 and signal == "NEUTRAL" and adx >= 20: # Require baseline trend
            # Requires volume spike AND a completely established trend
            valid_momentum = patterns.get('has_volume_support') and adx > 20
            
            # Bollinger Band Squeeze Check
            bb_widths = df['bb_width'].tail(10).values
            if len(bb_widths) > 5:
                # Is the previous period's bandwidth significantly tighter than the 10-period average?
                curr_bw = bb_widths[-2] 
                avg_bw = np.mean(bb_widths[:-1])
                is_squeezed = curr_bw < (avg_bw * 0.8)
            else:
                is_squeezed = False
            
            if is_squeezed:
                if is_uptrend and patterns['strong_candle'] == "STRONG_BULL" and valid_momentum:
                    signal = "BUY_CALL"
                    setup = "COMPRESSION_BREAKOUT"
                    score += 4
                    if tf5_trend == "BULLISH": score += 2
                    elif tf5_trend == "BEARISH": score -= 2
                elif is_downtrend and patterns['strong_candle'] == "STRONG_BEAR" and valid_momentum:
                    signal = "BUY_PUT"
                    setup = "COMPRESSION_BREAKOUT"
                    score += 4
                    if tf5_trend == "BEARISH": score += 2
                    elif tf5_trend == "BULLISH": score -= 2

        # Strategy 6: Extreme Doji Reversal (Exhaustion signal at tops/bottoms)
        # NCFM Zone Shift: In bull markets RSI support is 40, resistance is 70.
        # In bear markets RSI resistance is 60, support is 30.
        # Neutral markets use conventional 70 / 30 levels.
        if tf5_trend == "BULLISH":
            rsi_overbought = 70   # Bull market: extended overbought
            rsi_oversold = 40     # Bull market: pullback support zone
        elif tf5_trend == "BEARISH":
            rsi_overbought = 60   # Bear market: resistance rally zone
            rsi_oversold = 30     # Bear market: extended oversold
        else:
            rsi_overbought = 70   # Neutral: conventional levels
            rsi_oversold = 30

        if signal == "NEUTRAL" and patterns.get('is_doji'):
            if rsi >= rsi_overbought and current_price > vwap:  # Top exhausted
                signal = "BUY_PUT"
                setup = "DOJI_TOP_REVERSAL"
                score += 5
            elif rsi <= rsi_oversold and current_price < vwap:  # Bottom exhausted
                signal = "BUY_CALL"
                setup = "DOJI_BOTTOM_REVERSAL"
                score += 5


        # Strategy 7: Double Top / Bottom & Head and Shoulders (M / W formations)
        # Requires ADX >= 25: these patterns are only reliable in a confirmed trending market.
        # In choppy/ranging conditions (ADX < 25) they produce frequent false breakouts.
        if signal == "NEUTRAL":
            if (patterns.get('is_double_top') or patterns.get('is_hs_top')) and macdh_slope < 0:
                 if adx >= 25:
                      signal = "BUY_PUT"
                      setup = "HS_TOP" if patterns.get('is_hs_top') else "DOUBLE_TOP"
                      score += 5
            elif (patterns.get('is_double_bottom') or patterns.get('is_hs_bottom')) and macdh_slope > 0:
                 if patterns.get('is_hs_bottom'):
                      if adx >= 25:
                           signal = "BUY_CALL"
                           setup = "HS_BOTTOM"
                           score += 5
                 elif patterns.get('is_double_bottom') and adx >= 20:
                      signal = "BUY_CALL"
                      setup = "DOUBLE_BOTTOM"
                      score += 5

        # Hard 5m Trend Filter (Rejects setup if contrary to larger momentum)
        if signal == "BUY_CALL" and tf5_trend == "BEARISH":
            rejection_reason = "Multi-Timeframe: 5m Trend is Bearish"
            signal = "NEUTRAL"
        elif signal == "BUY_PUT" and tf5_trend == "BULLISH":
            rejection_reason = "Multi-Timeframe: 5m Trend is Bullish"
            signal = "NEUTRAL"

        # --- Scoring & Filtering ---
        if signal == "NEUTRAL":
            self.logger.info(f"[ANALYSIS] {symbol}: NEUTRAL | {rejection_reason}")
            state.last_rejection_reason = rejection_reason
            return {}
        
        state.last_rejection_reason = "SIGNAL_GENERATED"
            
        # Confluence Bonuses
        # OI Trend Analysis
        oi_sentiment = self.analyze_oi_trends(state)
        
        if state.pcr > 1.2 and signal == "BUY_CALL": score += 2
        if state.pcr < 0.8 and signal == "BUY_PUT": score += 2
        
        if oi_sentiment == "BULLISH" and signal == "BUY_CALL": score += 1
        if oi_sentiment == "BEARISH" and signal == "BUY_PUT": score += 1
        if oi_sentiment == "BEARISH" and signal == "BUY_CALL": score -= 2 # Contra OI
        if oi_sentiment == "BULLISH" and signal == "BUY_PUT": score -= 2 # Contra OI
        
        # --- NCFM RSI Zone Shift Filter ---
        # Per NCFM TA Workbook Chapter 9 (RSI Support/Resistance Zone Shifts):
        # In trending markets, the RSI oscillates in a SHIFTED RANGE, not the standard 30-70.
        #
        # BULL MARKET (tf5_trend = BULLISH):
        #   RSI typically ranges between 40 and 80.
        #   - Support zone: RSI 35–45  → buying pullbacks here is HIGH CONVICTION (+2 NCFM bonus)
        #   - Resistance zone: RSI >= 70 → entries here carry overbought risk (-3 penalty)
        #   - Note: Shorting at RSI 30 in a bull market is explicitly discouraged by NCFM.
        #
        # BEAR MARKET (tf5_trend = BEARISH):
        #   RSI typically ranges between 20 and 60.
        #   - Resistance zone: RSI 55–65  → shorting rallies here is HIGH CONVICTION (+2 NCFM bonus)
        #   - Support zone: RSI <= 30 → entries here carry oversold risk (-3 penalty)
        #   - Note: Buying at RSI 70 in a bear market is explicitly discouraged by NCFM.
        #
        # NEUTRAL market: use conventional RSI 50 crossover logic.

        # 1. Fetch volume ratio parameter from the detected candlestick patterns to evaluate if volume supports the move.
        vol_boost = patterns.get('volume_ratio', 1.0)

        # 2. Check if the 5-minute trend bias is BULLISH (determined by 5m price being above 5m EMA21).
        if tf5_trend == "BULLISH":
            # 3. Setup HSL-adapted RSI support range: 35 to 45 is the prime pullback buying zone.
            rsi_support_low, rsi_support_high = 35, 45
            # 4. Setup overbought warning threshold: RSI 70+ indicates standard trend exhaustion.
            rsi_overbought_penalty = 70

            # 5. Evaluate long (BUY_CALL) opportunities in a Bull Market
            if signal == "BUY_CALL":
                # 6. Check if 1-minute RSI falls perfectly within the dynamic support zone (35-45).
                if rsi_support_low <= rsi <= rsi_support_high:
                    # 7. Apply NCFM Pullback Bonus (+2) for catching a high-conviction dip in a strong uptrend.
                    score += 2
                    # 8. Log the bonus event with target details for diagnostics.
                    self.logger.info(f"[NCFM BONUS] RSI Pullback Zone ({rsi:.1f}) in Bull Market -> +2")
                # 9. Otherwise, if the RSI is simply above the midline (50), apply standard momentum confirmation (+1).
                elif rsi > 50:
                    score += 1
                
                # 10. Check for overbought exhaustion: if RSI > 70, apply overbought penalty strictly to prevent chasing tops.
                if rsi > rsi_overbought_penalty:
                    # 11. Apply NCFM Overbought Penalty (-3) to prevent chasing tops on weak momentum.
                    score -= 3
                    # 12. Log the penalty event for audit trails.
                    self.logger.info(f"[NCFM PENALTY] RSI Overbought ({rsi:.1f} > {rsi_overbought_penalty}) in Bull Market -> -3")
                elif rsi > 67 and zscore > 1.5 and adx < 35:
                    # 11b. Apply Combined RSI Penalty (-2) for high-risk momentum spikes
                    score -= 2
                    self.logger.info(f"[RSI PENALTY] RSI Combined Penalty ({rsi:.1f} > 67 + Z-Score={zscore:.2f} + ADX={adx:.1f}) -> -2")

            # 13. Evaluate short (BUY_PUT) opportunities in a Bull Market
            elif signal == "BUY_PUT":
                # 14. Check if we are attempting to short when RSI is extremely low (< 40), near the bull market support floor.
                if rsi < 40:
                    # 15. Enforce strong counter-trend penalty (-3) to prevent shorting the support zone of a bull market.
                    score -= 3
                    # 16. Log the counter-trend protection block.
                    self.logger.info(f"[NCFM PENALTY] BUY_PUT near bull market support RSI ({rsi:.1f}) -> -3")

        # 17. Check if the 5-minute trend bias is BEARISH (determined by 5m price being below 5m EMA21).
        elif tf5_trend == "BEARISH":
            # 18. Setup HSL-adapted RSI resistance range: 55 to 65 is the prime rally shorting zone.
            rsi_resistance_low, rsi_resistance_high = 55, 65
            # 19. Setup oversold warning threshold: RSI 30 or lower indicates standard exhaustion.
            rsi_oversold_penalty = 30

            # 20. Evaluate short (BUY_PUT) opportunities in a Bear Market
            if signal == "BUY_PUT":
                # 21. Check if 1-minute RSI rises perfectly into the dynamic resistance zone (55-65).
                if rsi_resistance_low <= rsi <= rsi_resistance_high:
                    # 22. Apply NCFM Rally Shorting Bonus (+2) for catching a high-conviction pullup in a strong bear trend.
                    score += 2
                    # 23. Log the bonus event with details.
                    self.logger.info(f"[NCFM BONUS] RSI Resistance Zone ({rsi:.1f}) in Bear Market -> +2")
                # 24. Otherwise, if the RSI is simply below the midline (50), apply standard momentum confirmation (+1).
                elif rsi < 50:
                    score += 1
                
                # 25. Check for oversold exhaustion: if RSI < 30, apply oversold penalty strictly to prevent chasing bottoms.
                if rsi < rsi_oversold_penalty:
                    # 26. Apply NCFM Oversold Penalty (-3) to prevent chasing bottoms on weak momentum.
                    score -= 3
                    # 27. Log the penalty event.
                    self.logger.info(f"[NCFM PENALTY] RSI Oversold ({rsi:.1f} < {rsi_oversold_penalty}) in Bear Market -> -3")

            # 28. Evaluate long (BUY_CALL) opportunities in a Bear Market
            elif signal == "BUY_CALL":
                # 29. Check if we are attempting to buy calls when RSI is extremely high (> 60), near the bear market resistance ceiling.
                if rsi > 60:
                    # 30. Enforce strong counter-trend penalty (-3) to prevent buying calls near the resistance zone of a bear market.
                    score -= 3
                    # 31. Log the counter-trend protection block.
                    self.logger.info(f"[NCFM PENALTY] BUY_CALL near bear market resistance RSI ({rsi:.1f}) -> -3")

        # 32. Handle neutral markets when no strong EMA21 trend bias exists.
        else:
            # 33. Apply standard midline confirmation logic (+1 if price above/below 50 matching signal).
            if rsi > 50 and signal == "BUY_CALL": score += 1
            if rsi < 50 and signal == "BUY_PUT": score += 1

        # Volume Support Filter
        if patterns.get('has_volume_support'):
            score += 1
        else:
            score -= 1  # Penalize if low volume

        # OI Surge Bonus
        if state.last_oi_surge:
            time_since_surge = (timestamp - state.last_oi_surge['time']).total_seconds()
            if time_since_surge < 600:  # Surge in last 10 mins
                score += 2
                self.logger.info(f"[BONUS] OI Surge detected ({state.last_oi_surge['pct']:.1%}) → +2")

        # --- SciPy Z-Score Filter (Extreme Move Check) ---
        # Purpose: Avoid CHASING sudden spikes (1-2 candle moves).
        # In a SUSTAINED trend, Z-Score stays extreme naturally — don't penalize that.
        # If 3+ of the last 5 candles had extreme Z-Score + ADX ≥ 25 → it's a trend, not a spike.
        recent_z = df['zscore20'].dropna().tail(5).values
        z_sustained = (len(recent_z) >= 3) and (np.sum(np.abs(recent_z) > 2.0) >= 3)

        # --- HARD BLOCK: Extreme Z-Score in a Weak Trend ---
        # Root cause: Morning SL hits were caused by entering BUY_PUT trades when RSI=25 and
        # Z-Score=-3.0 (extreme oversold) — a classic mean reversion bounce, not continuation.
        # When Z-Score is extreme AND the trend is weak (ADX < 25) AND it's not a sustained
        # trending move, the market is statistically likely to snap back — hard reject the signal.
        if zscore < -2.5 and signal == "BUY_PUT" and adx < 25 and not z_sustained:
            rejection_reason = (
                f"HARD BLOCK: Z-Score Extreme ({zscore:.2f}) + Weak Trend (ADX={adx:.1f} < 25) — "
                f"market is deeply oversold, counter-trend entry risk"
            )
            self.logger.mandatory(f"[Z-BLOCK] BUY_PUT rejected: {rejection_reason}")
            signal = "NEUTRAL"
        elif zscore > 2.5 and signal == "BUY_CALL" and adx < 25 and not z_sustained:
            rejection_reason = (
                f"HARD BLOCK: Z-Score Extreme ({zscore:.2f}) + Weak Trend (ADX={adx:.1f} < 25) — "
                f"market is deeply overbought, counter-trend entry risk"
            )
            self.logger.mandatory(f"[Z-BLOCK] BUY_CALL rejected: {rejection_reason}")
            signal = "NEUTRAL"

        # --- MODERATE Z-SCORE BLOCK ---
        if signal == "BUY_CALL" and zscore > 1.5 and adx < 35 and not z_sustained:
            rejection_reason = (
                f"Moderate Z-Score Block: Z-Score={zscore:.2f} > 1.5 and ADX={adx:.1f} < 35"
            )
            self.logger.mandatory(f"[Z-BLOCK] BUY_CALL rejected: {rejection_reason}")
            signal = "NEUTRAL"

        # --- EXHAUSTION / CHASE FILTER ---
        if signal == "BUY_CALL":
            body = last_candle['close'] - last_candle['open']
            if current_price > upper_bb and zscore > 1.5 and body > (1.5 * atr):
                rejection_reason = (
                    f"Exhaustion Filter: Price={current_price:.2f} > UpperBB={upper_bb:.2f}, "
                    f"Z-Score={zscore:.2f} > 1.5, Body={body:.2f} > 1.5*ATR={1.5*atr:.2f}"
                )
                self.logger.mandatory(f"[EXHAUSTION-BLOCK] BUY_CALL rejected: {rejection_reason}")
                signal = "NEUTRAL"

        # Soft Penalty: moderate Z-Score extremes in stronger trends still get penalized
        if signal != "NEUTRAL" and zscore > 2.0 and signal == "BUY_CALL":
            if z_sustained and adx >= 25:
                penalty = 1  # Sustained uptrend — barely penalize
            elif adx >= 40:
                penalty = 2  # Strong trend — light penalty
            else:
                penalty = 4  # Sudden spike in weak trend — penalize
            score -= penalty
            self.logger.mandatory(f"Z-Score {zscore:.2f} high for BUY_CALL. Penalty: {penalty} (sustained={z_sustained})")

        if signal != "NEUTRAL" and zscore < -2.0 and signal == "BUY_PUT":
            if z_sustained and adx >= 25:
                penalty = 1  # Sustained downtrend — barely penalize
            elif adx >= 40:
                penalty = 2  # Strong trend — light penalty
            else:
                penalty = 4  # Sudden spike in weak trend — penalize
            score -= penalty
            self.logger.mandatory(f"Z-Score {zscore:.2f} low for BUY_PUT. Penalty: {penalty} (sustained={z_sustained})")
            
        if is_strong_candle(last_candle): score += 1
        
        if score < Config.MIN_SCORE:
            reason = f"Low Score {score}"
            self.logger.info(f"[ANALYSIS] {symbol}: IGNORED | {reason}")
            return {"signal": "IGNORED", "reason": reason}
            
        # --- Targets (Phase 2: Dynamic ATR-based) ---
        sl_points = atr * Config.SL_MULTIPLIER 
        tg_points = atr * Config.TARGET_MULTIPLIER
        
        # Fallback if ATR is nan/zero
        if pd.isna(sl_points) or sl_points == 0:
            sl_points = current_price * 0.002 # 0.2%
            tg_points = current_price * 0.004

        res = {
            "signal": signal,
            "setup": setup,
            "confidence": score,
            "entry_price": current_price,
            "stop_loss": current_price - sl_points if "CALL" in signal else current_price + sl_points,
            "target": current_price + tg_points if "CALL" in signal else current_price - tg_points,
            "atr": atr,
            "timestamp": timestamp,
            "adx": adx,
            "vol_ratio": patterns['volume_ratio']
        }
        
        # Mark as signaled to prevent duplicates on the same candle
        state.last_signal_time = timestamp
        
        self.logger.mandatory(f"[ANALYSIS] {symbol}: {signal} | Setup: {setup} | Score: {score} | Vol: {patterns['volume_ratio']:.2f}x")
        return res

    def _is_time_valid(self, t: time) -> bool:
        if time(12, 0) <= t <= time(14, 0): return False # Strict Lunch Slump Avoidance
        if Config.TIME_MORNING_START <= t <= Config.TIME_MORNING_END: return True
        if Config.TIME_AFTERNOON_START <= t <= Config.TIME_AFTERNOON_END: return True
        return False
        
    def check_momentum_exit(self, trade_type: TradeType, candles: List[Dict]) -> bool:
        """
        Momentum Exit Strategy:
        Instantly close the position if either EMA slope or MACD histogram slope 
        turns against the trade direction.
        """
        if len(candles) < 2: return False
        
        df = pd.DataFrame(candles[-30:]) # Use last 30 to compute MACD and EMA
        if len(df) < 5: return False
        
        df['ema5'] = df.ta.ema(length=5)
        macd_df = df.ta.macd(fast=12, slow=26, signal=9)
        
        if macd_df is not None and not macd_df.empty:
            macdh_col = [c for c in macd_df.columns if 'MACDh' in c]
            if macdh_col:
                df['macdh'] = macd_df[macdh_col[0]]
            else:
                return False
        else:
            return False
            
        c = df.iloc[-1]
        p = df.iloc[-2]
        
        if pd.isna(c['ema5']) or pd.isna(p['ema5']) or pd.isna(c['macdh']) or pd.isna(p['macdh']):
            return False
            
        ema_slope = c['ema5'] - p['ema5']
        macd_slope = c['macdh'] - p['macdh']
        
        if trade_type == TradeType.CALL:
            return ema_slope < 0 or macd_slope < 0
        elif trade_type == TradeType.PUT:
            return ema_slope > 0 or macd_slope > 0
            
        return False

    def _calculate_vwap(self, state: MarketState, candle: Dict) -> float:
        """Accumulate VWAP safely"""
        # Reset if new day (handled by caller passing fresh data usually? 
        # No, we must handle day change here if we sustain state)
        # For simplicity, we assume one process run = one day or reset explicitly.
        
        typ = (candle['high'] + candle['low'] + candle['close']) / 3
        vol = candle['volume']
        
        state.vwap['cum_pv'] += typ * vol
        state.vwap['cum_vol'] += vol
        
        if state.vwap['cum_vol'] == 0: return typ
        return state.vwap['cum_pv'] / state.vwap['cum_vol']
