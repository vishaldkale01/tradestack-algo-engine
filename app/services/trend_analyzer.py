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

# -----------------------------------------------------------------------------
# CONSTANTS & CONFIGURATION
# -----------------------------------------------------------------------------

class Config:
    # Risk & Strategy
    ATR_PERIOD = 14
    ATR_MIN_THRESHOLD = 5.0
    SL_MULTIPLIER = 1.5 # Increased from 1.2
    TARGET_MULTIPLIER = 2.0 # Increased from 1.5
    
    # Time Windows
    TIME_MORNING_START = time(9, 20) # Allow 5 mins for settlement
    TIME_MORNING_END = time(11, 30)
    TIME_AFTERNOON_START = time(13, 15)
    TIME_AFTERNOON_END = time(15, 0)
    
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
        df['ema9'] = df.ta.ema(length=9)
        df['ema21'] = df.ta.ema(length=21)
        df['rsi'] = df.ta.rsi(length=14)
        df['atr'] = df.ta.atr(length=Config.ATR_PERIOD)
        
        # --- SciPy/NumPy Advanced Indicators ---
        prices = df['close'].values
        df['alma9'] = calculate_alma(prices, window=9, offset=0.85, sigma=6)
        df['zscore20'] = calculate_zscore(prices, window=20)
        
        # ADX
        adx_df = df.ta.adx(length=14)
        if adx_df is not None and not adx_df.empty:
            df['adx'] = adx_df['ADX_14']
        else:
            df['adx'] = 0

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
        ema9, ema21 = c['ema9'], c['ema21']
        rsi, adx, atr = c['rsi'], c['adx'], c['atr']
        st_dir = c['st_dir']
        alma9 = c['alma9']
        zscore = c['zscore20']
        
        # --- Logic ---
        signal = "NEUTRAL"
        setup = ""
        score = 0
        
        # Bias Detection
        # Use ALMA for more stable bias (less lag than EMA, more smooth than Price)
        is_uptrend = current_price > vwap and alma9 > ema21
        is_downtrend = current_price < vwap and alma9 < ema21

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
        if adx < 20:
            rejection_reason = f"No Trend (ADX={adx:.1f} < 20)"
        else:
            # Determine specific rejection reason if no setups trigger
            if current_price <= vwap:
                rejection_reason = "Trend Filter: Price below VWAP"
            elif alma9 <= ema21:
                rejection_reason = "Trend Filter: ALMA below EMA21"
            else:
                rejection_reason = "No Setup/Pattern"

            # 1. Bullish Opportunities
            if is_uptrend or is_momentum_bull:
                # Hammer or Bullish Engulfing or Momentum
                if patterns['is_bullish_engulfing'] or patterns['is_hammer'] or patterns['strong_candle'] == "STRONG_BULL":
                    # Validation: Must be near EMA 9/21 (Value Area) OR Strong Momentum
                    # Momentum reversal doesn't need "Value Area" since it's an aggressive breakout/turn
                    is_momentum = is_momentum_bull or (adx > 45 and patterns['strong_candle'] == "STRONG_BULL")
                    
                    # Phase 2: Volume Confirmation
                    if patterns['volume_ratio'] < 1.3 and not is_momentum: 
                        rejection_reason = f"Low Volume Confirmation ({patterns['volume_ratio']:.2f}x)"
                    elif patterns.get('ham_at_level') or patterns['is_bullish_engulfing'] or is_momentum:
                        signal = "BUY_CALL"
                        setup = "MOMENTUM_ENTRY" if is_momentum_bull else ("TREND_CONTINUATION" if adx > 40 else "TREND_PULLBACK")
                        score += 4 
                        
                        # TF5 Confirmation
                        if tf5_trend == "BULLISH": score += 2
                        elif tf5_trend == "BEARISH": score -= 2

            # 2. Bearish Opportunities
            elif is_downtrend or is_momentum_bear:
                if current_price >= vwap:
                    rejection_reason = "Trend Filter: Price above VWAP"
                elif alma9 >= ema21:
                    rejection_reason = "Trend Filter: ALMA above EMA21"
                
                if patterns['is_bearish_engulfing'] or patterns['is_shooting_star'] or patterns['strong_candle'] == "STRONG_BEAR":
                     is_momentum = is_momentum_bear or (adx > 45 and patterns['strong_candle'] == "STRONG_BEAR")
                     
                     if patterns['volume_ratio'] < 1.3 and not is_momentum:
                        rejection_reason = f"Low Volume Confirmation ({patterns['volume_ratio']:.2f}x)"
                     elif patterns.get('ss_at_level') or patterns['is_bearish_engulfing'] or is_momentum:
                        signal = "BUY_PUT"
                        setup = "MOMENTUM_ENTRY" if is_momentum_bear else ("TREND_CONTINUATION" if adx > 40 else "TREND_PULLBACK")
                        score += 4
                        
                        # TF5 Confirmation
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
        if len(candles) >= 3 and signal == "NEUTRAL":
            prev_candle = candles[-2]
            mother_candle = candles[-3]
            
            # Check if previous was inside bar
            if prev_candle['high'] < mother_candle['high'] and prev_candle['low'] > mother_candle['low']:
                if is_uptrend and current_price > mother_candle['high']: # Broke mother bar high
                    if patterns['strong_candle'] == "STRONG_BULL" or patterns.get('has_volume_support'):
                        signal = "BUY_CALL"
                        setup = "INSIDE_BAR_BREAKOUT"
                        score += 4
                        if tf5_trend == "BULLISH": score += 2
                        elif tf5_trend == "BEARISH": score -= 2
                
                elif is_downtrend and current_price < mother_candle['low']: # Broke mother bar low
                    if patterns['strong_candle'] == "STRONG_BEAR" or patterns.get('has_volume_support'):
                        signal = "BUY_PUT"
                        setup = "INSIDE_BAR_BREAKOUT"
                        score += 4
                        if tf5_trend == "BEARISH": score += 2
                        elif tf5_trend == "BULLISH": score -= 2

        # Strategy 5: Compression Breakout
        # Breaking out of a tight range with strong momentum
        if len(candles) >= 6 and signal == "NEUTRAL":
            # Manually check if the previous candle was experiencing range compression
            prev_candle = candles[-2]
            curr_range = prev_candle['high'] - prev_candle['low']
            ranges = [(c['high'] - c['low']) for c in candles[-7:-2]]
            avg_range = sum(ranges) / len(ranges) if ranges else 1
            
            if curr_range < 0.5 * avg_range: # Previous was compressed
                if is_uptrend and patterns['strong_candle'] == "STRONG_BULL" and patterns.get('has_volume_support'):
                    signal = "BUY_CALL"
                    setup = "COMPRESSION_BREAKOUT"
                    score += 4
                    if tf5_trend == "BULLISH": score += 2
                    elif tf5_trend == "BEARISH": score -= 2
                elif is_downtrend and patterns['strong_candle'] == "STRONG_BEAR" and patterns.get('has_volume_support'):
                    signal = "BUY_PUT"
                    setup = "COMPRESSION_BREAKOUT"
                    score += 4
                    if tf5_trend == "BEARISH": score += 2
                    elif tf5_trend == "BULLISH": score -= 2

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
        
        if rsi > 50 and signal == "BUY_CALL": score += 1
        if rsi < 50 and signal == "BUY_PUT": score += 1
        
        # New Filter: Volume Support
        if patterns.get('has_volume_support'):
            score += 1
        else:
            score -= 1 # Penalize if low volume
            
        # New Filter: OI Surge Support
        if state.last_oi_surge:
             time_since_surge = (timestamp - state.last_oi_surge['time']).total_seconds()
             if time_since_surge < 600: # Surge in last 10 mins
                  score += 2
                  print(f"[BONUS] OI Surge detected ({state.last_oi_surge['pct']:.1%}) - boosting confidence")
            
        # New Filter: RSI Extremes
        # Only penalize RSI extremes in WEAK trends (ADX < 45).
        # In strong trends, RSI can stay extreme for a long time — that's normal momentum.
        # New Filter: RSI Extremes
        # Stricter for "Perfect" signals as requested by user.
        # Penalize RSI extremes especially when volume is baseline (<= 1.0x).
        vol_boost = patterns.get('volume_ratio', 1.0)
        
        if adx < 45 or vol_boost <= 1.1:
            if rsi > 70 and signal == "BUY_CALL": # Tightened from 75
                score -= 3 # Increased penalty
            if rsi < 30 and signal == "BUY_PUT": # Tightened from 25
                score -= 3

        # --- SciPy Z-Score Filter (Extreme Move Check) ---
        # Purpose: Avoid CHASING sudden spikes (1-2 candle moves).
        # In a SUSTAINED trend, Z-Score stays extreme naturally — don't penalize that.
        # If 3+ of the last 5 candles had extreme Z-Score + ADX ≥ 25 → it's a trend, not a spike.
        recent_z = df['zscore20'].dropna().tail(5).values
        z_sustained = (len(recent_z) >= 3) and (np.sum(np.abs(recent_z) > 2.0) >= 3)

        if zscore > 2.0 and signal == "BUY_CALL":
            if z_sustained and adx >= 25:
                penalty = 1  # Sustained uptrend — barely penalize
            elif adx >= 40:
                penalty = 2  # Strong trend — light penalty
            else:
                penalty = 4  # Sudden spike in weak trend — penalize
            score -= penalty
            self.logger.mandatory(f"Z-Score {zscore:.2f} high for BUY_CALL. Penalty: {penalty} (sustained={z_sustained})")

        if zscore < -2.0 and signal == "BUY_PUT":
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
        if Config.TIME_MORNING_START <= t <= Config.TIME_MORNING_END: return True
        if Config.TIME_AFTERNOON_START <= t <= Config.TIME_AFTERNOON_END: return True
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
