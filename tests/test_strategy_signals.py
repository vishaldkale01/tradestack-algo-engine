import asyncio
import os
import sys
from datetime import datetime, timedelta
import pandas as pd
import numpy as np

# Add project root to sys.path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app.services.trend_analyzer import TrendAnalyzer, MarketState, Config

def create_mock_candle(timestamp, open_p, high_p, low_p, close_p, volume=1000):
    return {
        "timestamp": timestamp,
        "open": float(open_p),
        "high": float(high_p),
        "low": float(low_p),
        "close": float(close_p),
        "volume": float(volume)
    }

def generate_base_candles(start_time, count, start_price, trend="FLAT"):
    candles = []
    price = start_price
    for i in range(count):
        ts = start_time + timedelta(minutes=i)
        if trend == "UP":
            open_p = price
            close_p = price + 5
            high_p = close_p + 2
            low_p = open_p - 2
            price = close_p
        elif trend == "DOWN":
            open_p = price
            close_p = price - 5
            high_p = open_p + 2
            low_p = close_p - 2
            price = close_p
        else: # FLAT
            open_p = price
            close_p = price + (1 if i % 2 == 0 else -1)
            high_p = max(open_p, close_p) + 1
            low_p = min(open_p, close_p) - 1
            price = close_p
            
        candles.append(create_mock_candle(ts, open_p, high_p, low_p, close_p, volume=1000))
    return candles, price

async def test_momentum_entry_oversold_protection():
    """Verify that a Momentum Entry short signal is blocked (penalized) when RSI is extremely oversold"""
    print("\n--- Test Case 1: Momentum Entry with RSI Oversold Protection ---")
    analyzer = TrendAnalyzer("test_user")
    symbol = "NSE_INDEX|Nifty Bank"
    state = analyzer._get_state(symbol)
    
    # 1. Generate strong downtrend to drive ADX high and RSI down
    base_time = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0) - timedelta(minutes=100)
    candles, price = generate_base_candles(base_time, 80, 50000, trend="DOWN")
    
    for c in candles:
        analyzer.process_tick(symbol, c, is_index=True)
        
    # Latest indicators in state
    rsi = state.last_indicators.get("rsi")
    adx = state.last_indicators.get("adx")
    print(f"      Initial indicators -> RSI: {rsi:.1f}, ADX: {adx:.1f}")
    
    # 2. Add an extreme bearish impulse candle (chasing bottom)
    last_ts = state.candles[-1]['timestamp'] + timedelta(minutes=1)
    # Open 49500 -> Close 49400 (extreme drop)
    climax_candle = create_mock_candle(last_ts, 49500, 49505, 49395, 49400, volume=5000)
    result = analyzer.process_tick(symbol, climax_candle, is_index=True)
    
    post_rsi = state.last_indicators.get("rsi")
    post_adx = state.last_indicators.get("adx")
    print(f"      After climax candle -> RSI: {post_rsi:.1f}, ADX: {post_adx:.1f}")
    print(f"      Signal generated: {result.get('signal', 'NONE')} | Confidence: {result.get('confidence', 0)} | Reason: {result.get('reason', 'N/A')}")
    
    # Since RSI is extremely oversold (< 30), it must trigger NCFM penalty and be blocked
    if result.get('signal') == "IGNORED" and "Low Score" in result.get('reason'):
        print("[PASS] Oversold protection strictly blocked high-risk Momentum entry at climax!")
    else:
        print("[FAIL] Oversold protection failed or did not block the signal.")

async def test_inside_bar_breakout_volume_confirmation():
    """Verify that Inside Bar breakout requires volume confirmation as per refined rules"""
    print("\n--- Test Case 2: Inside Bar Breakout with Volume Confirmation ---")
    analyzer = TrendAnalyzer("test_user")
    symbol = "NSE_INDEX|Nifty Bank"
    state = analyzer._get_state(symbol)
    
    # 1. Generate flat/moderately trending base
    base_time = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0) - timedelta(minutes=100)
    candles, price = generate_base_candles(base_time, 80, 50000, trend="DOWN")
    for c in candles:
        analyzer.process_tick(symbol, c, is_index=True)
        
    last_ts = state.candles[-1]['timestamp']
    
    # 2. Simulate Inside Bar pattern
    # Mother candle (Index 81)
    last_ts += timedelta(minutes=1)
    mother_candle = create_mock_candle(last_ts, price, price + 40, price - 40, price - 30, volume=1000)
    analyzer.process_tick(symbol, mother_candle, is_index=True)
    
    # Inside candle (Index 82) - completely inside mother
    last_ts += timedelta(minutes=1)
    inside_candle = create_mock_candle(last_ts, price - 20, price - 10, price - 25, price - 15, volume=1000)
    analyzer.process_tick(symbol, inside_candle, is_index=True)
    
    # 3. Scenario A: Breakout candle with LOW volume (vol_ratio <= 1.0)
    last_ts += timedelta(minutes=1)
    # Breaks out below mother candle's low (price - 40)
    low_vol_breakout = create_mock_candle(last_ts, price - 15, price - 10, price - 60, price - 55, volume=800)
    
    # Capture state before to reuse for Scenario B
    candles_backup = state.candles.copy()
    
    result_low_vol = analyzer.process_tick(symbol, low_vol_breakout, is_index=True)
    print(f"      Scenario A (Low Volume Breakout) -> Signal: {result_low_vol.get('signal', 'NONE')} | Reason: {result_low_vol.get('reason', 'N/A')}")
    
    # Restore candles to retest with high volume
    state.candles = candles_backup
    state.last_signal_time = None
    
    # 4. Scenario B: Breakout candle with HIGH volume (vol_ratio >= 1.3)
    high_vol_breakout = create_mock_candle(last_ts, price - 15, price - 10, price - 60, price - 55, volume=5000)
    result_high_vol = analyzer.process_tick(symbol, high_vol_breakout, is_index=True)
    print(f"      Scenario B (High Volume Breakout) -> Signal: {result_high_vol.get('signal', 'NONE')} | Confidence: {result_high_vol.get('confidence', 0)}")
    
    if result_low_vol.get('signal') != "BUY_PUT" and result_high_vol.get('signal') == "BUY_PUT":
        print("[PASS] Inside Bar breakout successfully filtered by volume confirmation!")
    else:
        print("[FAIL] Inside Bar volume filtering logic failed.")

async def test_doji_reversal():
    """Verify that Doji top/bottom reversals are triggered at extreme RSI levels"""
    print("\n--- Test Case 3: Doji Top Reversal at Extreme Overbought ---")
    analyzer = TrendAnalyzer("test_user")
    symbol = "NSE_INDEX|Nifty Bank"
    state = analyzer._get_state(symbol)
    
    # 1. Generate strong uptrend to make RSI overbought (> 70) and 5m trend bullish
    base_time = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0) - timedelta(minutes=100)
    candles, price = generate_base_candles(base_time, 80, 50000, trend="UP")
    for c in candles:
        analyzer.process_tick(symbol, c, is_index=True)
        
    last_ts = state.candles[-1]['timestamp']
    
    # Verify overbought state
    rsi = state.last_indicators.get("rsi")
    print(f"      Uptrend complete -> RSI: {rsi:.1f}, Spot: {price:.1f}")
    
    # 2. Add a Doji candle at the top (Open & Close almost identical, tiny body)
    last_ts += timedelta(minutes=1)
    doji_candle = create_mock_candle(last_ts, price, price + 5, price - 5, price, volume=1500)
    result = analyzer.process_tick(symbol, doji_candle, is_index=True)
    
    print(f"      Doji Reversal Signal: {result.get('signal', 'NONE')} | Setup: {result.get('setup', 'N/A')} | Confidence: {result.get('confidence', 0)}")
    
    if result.get('signal') == "BUY_PUT" and result.get('setup') == "DOJI_TOP_REVERSAL":
        print("[PASS] Doji Top Reversal signal generated correctly at overbought level!")
    else:
        print("[FAIL] Doji Reversal signal generation failed.")

async def run_all_tests():
    print("============================================================")
    print("           STRATEGY SIGNAL SUITE UNIT TESTS                 ")
    print("============================================================")
    await test_momentum_entry_oversold_protection()
    await test_inside_bar_breakout_volume_confirmation()
    await test_doji_reversal()
    print("============================================================")

if __name__ == "__main__":
    asyncio.run(run_all_tests())
