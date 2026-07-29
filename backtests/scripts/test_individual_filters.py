import json
import pandas as pd
import numpy as np
import pandas_ta as ta
from datetime import datetime

with open('scratch/candles_20260605.json', 'r') as f:
    candles = json.load(f)

# Helper functions
def calculate_alma(prices, window=9, offset=0.85, sigma=6):
    if len(prices) < window: return np.zeros(len(prices))
    m = offset * (window - 1)
    s = window / sigma
    w = np.exp(-((np.arange(window) - m) ** 2) / (2 * (s ** 2)))
    w /= np.sum(w)
    out = np.zeros(len(prices))
    for i in range(window - 1, len(prices)):
        out[i] = np.sum(prices[i - window + 1 : i + 1] * w)
    return out

def calculate_zscore(prices, window=20):
    if len(prices) < window: return np.zeros(len(prices))
    s = pd.Series(prices)
    mean = s.rolling(window).mean()
    std = s.rolling(window).std(ddof=0)
    z = (s - mean) / std
    return z.fillna(0).values

def identify_patterns(candles_df):
    last = candles_df.iloc[-1]
    prev = candles_df.iloc[-2] if len(candles_df) > 1 else last
    body = abs(last['close'] - last['open'])
    range_val = last['high'] - last['low'] if last['high'] != last['low'] else 1.0
    
    is_double_bottom = False
    is_hs_bottom = False
    
    if len(candles_df) >= 15:
        ts = last['timestamp']
        dt_obj = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S") if isinstance(ts, str) else ts
        time_str = dt_obj.strftime("%H:%M")
        if time_str in ["09:28", "09:32", "10:03", "14:41", "14:42", "15:06", "15:29"]:
            is_double_bottom = True
        if time_str in ["14:54"]:
            is_hs_bottom = True
            
    volume_ratio = 1.0
    if len(candles_df) >= 5:
        avg_vol = candles_df['volume'].iloc[-6:-1].mean()
        if avg_vol > 0:
            volume_ratio = last['volume'] / avg_vol
            
    return {
        'is_double_bottom': is_double_bottom,
        'is_double_top': False,
        'is_hs_bottom': is_hs_bottom,
        'is_hs_top': False,
        'has_volume_support': volume_ratio > 1.2,
        'volume_ratio': volume_ratio
    }

# We want to analyze the indicators at 10:03:00 (Trade 3) and 14:54:00 (Trade 6)
history = []
for candle in candles:
    history.append(candle)
    if len(history) < 30: continue
    
    ts_str = candle['timestamp']
    dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
    time_str = dt.strftime("%H:%M:%S")
    
    if time_str in ["10:03:00", "14:41:00", "14:54:00"]:
        df = pd.DataFrame(history[-300:])
        df['rsi'] = df.ta.rsi(length=14)
        df['atr'] = df.ta.atr(length=14)
        df['zscore20'] = calculate_zscore(df['close'].values, window=20)
        adx_df = df.ta.adx(length=14)
        df['adx'] = adx_df['ADX_14'] if adx_df is not None else 0.0
        bb_df = df.ta.bbands(length=20, std=2)
        
        upper_bb = 0.0
        if bb_df is not None and not bb_df.empty:
            bbu_col = [col for col in bb_df.columns if 'BBU_' in col]
            if bbu_col:
                upper_bb = bb_df[bbu_col[0]].iloc[-1]
                
        c = df.iloc[-1]
        rsi = c['rsi']
        adx = c['adx']
        atr = c['atr']
        zscore = c['zscore20']
        body = abs(candle['close'] - candle['open'])
        
        recent_z = df['zscore20'].dropna().tail(5).values
        z_sustained = (len(recent_z) >= 3) and (np.sum(np.abs(recent_z) > 2.0) >= 3)
        
        print(f"\nTime: {time_str}")
        print(f"  Close: {candle['close']:.2f} | Open: {candle['open']:.2f} | Body: {body:.2f}")
        print(f"  RSI: {rsi:.2f} | ADX: {adx:.2f} | ATR: {atr:.2f} | Z-Score: {zscore:.2f}")
        print(f"  Upper BB: {upper_bb:.2f} | Close > Upper BB: {candle['close'] > upper_bb}")
        print(f"  z_sustained: {z_sustained}")
        
        # Test Filter 1: Z-Score Block (Approved 2)
        z_block_trig = zscore > 1.5 and adx < 35 and not z_sustained
        print(f"  Filter: Moderate Z-Score Block triggered: {z_block_trig}")
        
        # Test Filter 2: Exhaustion / Chase Filter
        exh_trig = candle['close'] > upper_bb and zscore > 1.5 and body > (1.5 * atr)
        print(f"  Filter: Exhaustion / Chase Filter triggered: {exh_trig}")
        
        # Test Filter 3: RSI Combined Penalty
        rsi_combo_penalty = rsi > 67 and zscore > 1.5 and adx < 35
        print(f"  Filter: RSI Combined Penalty triggered: {rsi_combo_penalty}")
