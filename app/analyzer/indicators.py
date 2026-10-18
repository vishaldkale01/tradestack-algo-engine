"""
analyzer/indicators.py
----------------------
Compute technical indicators (EMA, RSI, ATR, Stochastic, VWAP, ALMA, Z-Score,
Bollinger Bands, Supertrend) and handle candle resampling.
"""

from typing import List, Dict, Any, Optional
import pandas as pd
import numpy as np
import pandas_ta as ta

from app.models.trade import TradeType
from app.utils.math_utils import calculate_alma, calculate_zscore
from app.analyzer.context import MarketState

def resample_candles(candles: List[Dict], interval: str) -> pd.DataFrame:
    """Resample raw 1-min candles to a custom interval DataFrame (e.g. '5min', '15min')"""
    if not candles:
        return pd.DataFrame()
        
    df = pd.DataFrame(candles)
    df['timestamp'] = pd.to_datetime(df['timestamp'])
    df.set_index('timestamp', inplace=True)
    
    resampled_df = df.resample(interval).agg({
        'open': 'first',
        'high': 'max',
        'low': 'min',
        'close': 'last',
        'volume': 'sum'
    }).dropna()
    
    return resampled_df

def resample_to_5min(candles: List[Dict]) -> pd.DataFrame:
    """Resample 1-min candles to 5-min DataFrame"""
    return resample_candles(candles, '5min')

def resample_to_15min(candles: List[Dict]) -> pd.DataFrame:
    """Resample 1-min candles to 15-min DataFrame"""
    return resample_candles(candles, '15min')

def calculate_vwap(state: MarketState, candle: Dict) -> float:
    """Accumulate VWAP safely onto the MarketState object"""
    typ = (candle['high'] + candle['low'] + candle['close']) / 3
    vol = candle['volume']
    
    # Feed candles are cumulative snapshots: replace each minute's contribution.
    session = candle['timestamp'].date()
    if state.vwap.get('session') != session:
        state.vwap.update(session=session, contributions={}, cum_pv=0.0, cum_vol=0.0)
    contributions = state.vwap.setdefault('contributions', {})
    previous_pv, previous_vol = contributions.get(candle['timestamp'], (0.0, 0.0))
    contributions[candle['timestamp']] = (typ * vol, vol)
    state.vwap['cum_pv'] += typ * vol - previous_pv
    state.vwap['cum_vol'] += vol - previous_vol
    
    if state.vwap['cum_vol'] == 0:
        return typ
    return state.vwap['cum_pv'] / state.vwap['cum_vol']

def compute_htf_trend(candles: List[Dict], timeframe: str) -> str:
    """
    Computes trend direction (BULLISH, BEARISH, NEUTRAL) for a high timeframe
    using Close > EMA21.
    """
    df_htf = resample_candles(candles, timeframe)
    trend = "NEUTRAL"
    if not df_htf.empty and len(df_htf) >= 3:
        df_htf['ema21'] = df_htf['close'].ewm(span=21, adjust=False).mean()
        last_bar = df_htf.iloc[-1]
        
        if pd.notna(last_bar['ema21']):
            if last_bar['close'] > last_bar['ema21']:
                trend = "BULLISH"
            elif last_bar['close'] < last_bar['ema21']:
                trend = "BEARISH"
    return trend

def compute_indicators(candles: List[Dict], atr_period: int = 14) -> pd.DataFrame:
    """
    Compute all technical indicators for the 1-minute candle sequence.
    Returns a pandas DataFrame with computed indicator columns.
    """
    df = pd.DataFrame(candles)
    if df.empty:
        return df

    # EMA
    df['ema5'] = df.ta.ema(length=5)
    df['ema9'] = df.ta.ema(length=9)
    df['ema21'] = df.ta.ema(length=21)
    df['ema50'] = df.ta.ema(length=50)
    
    # RSI & ATR
    df['rsi'] = df.ta.rsi(length=14)
    df['atr'] = df.ta.atr(length=atr_period)
    
    # Stochastics (14, 3, 3)
    stoch_df = df.ta.stoch(k=14, d=3, smooth_k=3)
    if stoch_df is not None and not stoch_df.empty:
        df['stoch_k'] = stoch_df.iloc[:, 0]
        df['stoch_d'] = stoch_df.iloc[:, 1]
    else:
        df['stoch_k'] = 50.0
        df['stoch_d'] = 50.0
    
    # SciPy/NumPy Advanced Indicators
    prices = df['close'].values
    df['alma9'] = calculate_alma(prices, window=9, offset=0.85, sigma=6)
    df['zscore20'] = calculate_zscore(prices, window=20)
    
    # MACD
    macd_df = df.ta.macd(fast=12, slow=26, signal=9)
    if macd_df is not None and not macd_df.empty:
        macdh_col = [col for col in macd_df.columns if 'MACDh' in col]
        if macdh_col:
            df['macdh'] = macd_df[macdh_col[0]]
        else:
            df['macdh'] = 0.0
    else:
        df['macdh'] = 0.0
    
    # ADX
    adx_df = df.ta.adx(length=14)
    if adx_df is not None and not adx_df.empty:
        df['adx'] = adx_df['ADX_14']
    else:
        df['adx'] = 0.0

    # Bollinger Bands
    bb_df = df.ta.bbands(length=20, std=2)
    if bb_df is not None and not bb_df.empty:
        bb_bw_col = [col for col in bb_df.columns if 'BBB_' in col]
        if bb_bw_col:
            df['bb_width'] = bb_df[bb_bw_col[0]]
        else:
            df['bb_width'] = 100.0
            
        bbu_col = [col for col in bb_df.columns if 'BBU_' in col]
        if bbu_col:
            df['upper_bb'] = bb_df[bbu_col[0]]
        else:
            df['upper_bb'] = 0.0
    else:
        df['bb_width'] = 100.0
        df['upper_bb'] = 0.0

    # Supertrend (7, 3)
    st = df.ta.supertrend(length=7, multiplier=3)
    if st is not None:
         cols = st.columns
         if 'SUPERT_7_3.0' in cols:
             df['st_val'] = st['SUPERT_7_3.0']
             df['st_dir'] = st['SUPERTd_7_3.0'] 
         elif 'SUPERT_7_3' in cols:
             df['st_val'] = st['SUPERT_7_3']
             df['st_dir'] = st['SUPERTd_7_3']
         else:
             df['st_val'] = st.iloc[:, 0]
             df['st_dir'] = st.iloc[:, 1]
    else:
         df['st_val'] = 0.0
         df['st_dir'] = 0.0

    return df

def check_momentum_exit(trade_type: TradeType, candles: List[Dict]) -> bool:
    """
    Momentum Exit Strategy:
    Instantly close the position if either EMA slope or MACD histogram slope 
    turns against the trade direction.
    """
    if len(candles) < 2:
        return False
    
    df = pd.DataFrame(candles[-30:]) # Use last 30 to compute MACD and EMA
    if len(df) < 5:
        return False
    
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
