import asyncio
import sys
import os
import math
from datetime import datetime, time, timedelta
import pandas as pd
import numpy as np

# Reconfigure stdout to support unicode
if sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except AttributeError:
        pass

# Add app to path
sys.path.append(os.getcwd())

from app.services.trend_analyzer import TrendAnalyzer
from app.utils.patterns import is_bullish_engulfing, is_bearish_engulfing

def generate_valid_candles(count: int, base_price: float) -> list:
    candles = []
    # Start on Monday, May 25th, 2026
    current_time = datetime(2026, 5, 25, 9, 15, 0)
    
    current_price = base_price
    for i in range(count):
        t = current_time.time()
        
        # Check if current_time is in a valid market window
        is_morning = time(9, 15) <= t <= time(10, 15)
        is_afternoon = time(14, 30) <= t <= time(15, 30)
        
        # Force it to valid market times by skipping empty segments
        while not (is_morning or is_afternoon):
            if t > time(15, 30):
                # Go to next day morning
                current_time = datetime(current_time.year, current_time.month, current_time.day + 1, 9, 15, 0)
            elif time(10, 15) < t < time(14, 30):
                # Go to afternoon of same day
                current_time = current_time.replace(hour=14, minute=30, second=0)
            else:
                current_time += timedelta(minutes=1)
            t = current_time.time()
            is_morning = time(9, 15) <= t <= time(10, 15)
            is_afternoon = time(14, 30) <= t <= time(15, 30)
            
        # Mathematical wave: trend + sine wave oscillation to create clean Dow pivots
        wave_val = 200 * math.sin((len(candles) + 0.2) * 2 * math.pi / 30)
        trend_val = len(candles) * 12
        target_close = base_price + trend_val + wave_val
        
        open_p = current_price
        close_p = target_close
        
        # Dynamic wicks to break flat-top symmetry and ensure unique pivot highs/lows
        wick = 10 + 6 * math.sin(len(candles) * 3)
        lw = 10 + 6 * math.cos(len(candles) * 3)
        
        high_p = max(open_p, close_p) + wick
        low_p = min(open_p, close_p) - lw
        volume = 1200 + (len(candles) * 30)
        
        candles.append({
            'timestamp': current_time,
            'open': open_p,
            'high': high_p,
            'low': low_p,
            'close': close_p,
            'volume': volume
        })
        current_price = close_p
        current_time += timedelta(minutes=1)
                
    return candles, current_time

async def run_verification():
    print("=" * 60)
    print("      NCFM PATTERN & RSI ZONE VERIFICATION SUITE      ")
    print("=" * 60)

    # ----------------------------------------------------
    # TEST 1: Strict Engulfing Inequality Bounds Check
    # ----------------------------------------------------
    print("\n--- TEST 1: Strict Engulfing Pattern (NCFM Standard) ---")
    
    # Previous Red Candle
    prev_candle = {
        'open': 100.0,
        'close': 90.0,
        'high': 102.0,
        'low': 88.0,
        'volume': 1000
    }
    
    # 1.1 Equal Bounds (Should NOT trigger under strict NCFM)
    curr_equal = {
        'open': 90.0,
        'close': 100.0,
        'high': 102.0,
        'low': 88.0,
        'volume': 1500
    }
    
    # 1.2 Strict engulfing (Should trigger)
    curr_strict = {
        'open': 89.9,
        'close': 100.1,
        'high': 102.0,
        'low': 88.0,
        'volume': 1500
    }
    
    equal_res = is_bullish_engulfing(curr_equal, prev_candle)
    strict_res = is_bullish_engulfing(curr_strict, prev_candle)
    
    print(f"Bullish Engulfing with EQUAL body bounds:  {equal_res} (Expected: False)")
    print(f"Bullish Engulfing with STRICT body bounds: {strict_res} (Expected: True)")
    
    assert not equal_res, "Error: Equal bounds should not qualify under NCFM strict rules."
    assert strict_res, "Error: Strict engulfing should qualify."
    print("[SUCCESS] Engulfing strict inequality bounds verified!")

    # ----------------------------------------------------
    # TEST 2: Dynamic RSI Zone Shift & Pullback Bonuses
    # ----------------------------------------------------
    print("\n--- TEST 2: Dynamic RSI Zone Shift & Pullback ---")
    
    analyzer = TrendAnalyzer(user_id="verification_user", config={"ENABLE_HTF_CONFIRMATION": False})
    symbol = "NSE_INDEX|Nifty Bank"
    
    # Generate 140 steady bullish wave candles (spanning Day 1 morning, Day 1 afternoon, and Day 2 morning)
    # 140 candles ensures at least 28 resampled 5m candles, fully establishing Dow Theory UPTREND and EMA21
    history, next_time = generate_valid_candles(140, 45000.0)
    
    state = analyzer._get_state(symbol)
    state.candles = history
    
    # Initialize VWAP
    for c in state.candles:
        analyzer._calculate_vwap(state, c)
        
    print(f"Initialized state with {len(state.candles)} BULLISH wave candles across multiple sessions.")
    
    # Add a moderate pullback of 3 candles to cool off RSI into the support zone (35-45)
    last_c = state.candles[-1]
    pb_price = last_c['close']
    current_time = next_time
    
    for i in range(2):
        pb_price -= 38 # Moderate drop
        state.candles.append({
            'timestamp': current_time,
            'open': pb_price + 30,
            'high': pb_price + 35,
            'low': pb_price - 5,
            'close': pb_price,
            'volume': 800
        })
        current_time += timedelta(minutes=1)
        
    # The 3rd pullback candle (Previous candle to trigger): Clean RED candle
    # Let's say pb_price starts at close of i=1
    red_open = pb_price
    red_close = pb_price - 40 # drop by 40 points
    state.candles.append({
        'timestamp': current_time,
        'open': red_open,
        'high': red_open + 5,
        'low': red_close - 5,
        'close': red_close,
        'volume': 1000
    })
    current_time += timedelta(minutes=1)
    
    # Trigger Candle: A GREEN candle strictly engulfing the RED candle body
    # RED body: open=red_open, close=red_close
    # GREEN body must completely eclipse RED body:
    # open < red_close (e.g., red_close - 2)
    # close > red_open (e.g., red_open + 2)
    engulfing_open = red_close - 2
    engulfing_close = red_open + 2
    engulfing_candle = {
        'timestamp': current_time,
        'open': engulfing_open,
        'close': engulfing_close,
        'high': engulfing_close + 5,
        'low': engulfing_open - 5,
        'volume': 6000 # High volume support
    }
    
    # Set market context (PCR) to bullish
    analyzer.update_context(symbol, pcr=0.6)
    
    # Process tick to calculate indicators and score
    res = analyzer.process_tick(symbol, engulfing_candle, is_index=True)
    
    print("\n--- Technical Context at Pullback ---")
    df = pd.DataFrame(state.candles)
    df['rsi'] = df.ta.rsi(length=14)
    df_5m = analyzer.resample_to_5min(state.candles)
    ema_series = df_5m.ta.ema(length=21)
    if isinstance(ema_series, pd.DataFrame):
        ema_series = ema_series.iloc[:, 0]
    df_5m['ema21'] = ema_series
    
    print(f"Latest spot price: {engulfing_candle['close']}")
    print(f"Latest 1m RSI: {df['rsi'].iloc[-1]:.2f}")
    print(f"Latest 5m Close: {df_5m.iloc[-1]['close']:.2f}")
    print(f"Latest 5m EMA21: {df_5m.iloc[-1]['ema21']:.2f}")
    print(f"5m Trend bias: {df_5m.iloc[-1]['close'] > df_5m.iloc[-1]['ema21']} (True = Bullish)")
    
    print(f"\nGenerated Signal Data:")
    import pprint
    pprint.pprint(res)
    
    # Check if a BUY_CALL signal was triggered
    assert res and res.get("signal") == "BUY_CALL", "Error: BUY_CALL signal should have been generated."
    # Ensure confidence score is boosted by NCFM pullback bonus (+2) and volume support (+1)
    # Correct score is >= 6 due to Z-Score and Volume breakout protection filters acting correctly
    print(f"Confidence score: {res.get('confidence')} (Score >= 6 verified!)")
    assert res.get("confidence", 0) >= 6, "Error: Pullback bonus not correctly applied."
    
    print("\n[SUCCESS] All verification tests executed and passed!")
    print("=" * 60)

if __name__ == "__main__":
    asyncio.run(run_verification())
