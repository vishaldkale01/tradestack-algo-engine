import os
import sys
import unittest
from datetime import datetime, time, timedelta
import pandas as pd
import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")

from app.analyzer.config import Config, DEFAULT_CONFIG
from app.analyzer.context import MarketState
from app.analyzer.strategies import SignalContext, VwapBounceStrategy
from app.analyzer.filters import apply_filters, is_time_valid
from app.utils.chart_patterns import check_double_top_bottom
from app.utils.logger import CustomLogger

def create_mock_context(
    current_price=57300.0,
    vwap=57300.0,
    rsi=50.0,
    zscore=0.0,
    tf5_trend="BULLISH",
    tf15_trend="BULLISH",
    patterns=None,
    df=None
):
    state = MarketState("NSE_INDEX|Nifty Bank")
    if df is None:
        df = pd.DataFrame([{'close': current_price, 'high': current_price+10, 'low': current_price-10, 'open': current_price, 'zscore20': zscore}]*10)
    
    return SignalContext(
        symbol="NSE_INDEX|Nifty Bank",
        state=state,
        candles=df.to_dict('records'),
        df=df,
        current_price=current_price,
        last_candle=df.iloc[-1].to_dict(),
        timestamp=datetime(2026, 8, 18, 10, 20),
        vwap=vwap,
        current_regime="TRENDING",
        dow_bias="UPTREND",
        div_score=0,
        tf5_trend=tf5_trend,
        tf15_trend=tf15_trend,
        patterns=patterns or {},
        is_uptrend=(tf5_trend == "BULLISH"),
        is_downtrend=(tf5_trend == "BEARISH"),
        impulse_long_allowed=True,
        impulse_short_allowed=False,
        stoch_long_trigger=False,
        stoch_short_trigger=False,
        is_momentum_bull=False,
        is_momentum_bear=False,
        ema5=current_price,
        ema9=current_price,
        ema21=current_price,
        ema50=current_price,
        rsi=rsi,
        adx=30.0,
        atr=25.0,
        stoch_k=50.0,
        stoch_d=50.0,
        prev_stoch_k=50.0,
        prev_stoch_d=50.0,
        ema5_slope=0.1,
        macdh_slope=0.1,
        st_dir=1.0,
        alma9=current_price,
        zscore=zscore,
        upper_bb=current_price + 50.0
    )

class TestDefensiveFixes(unittest.TestCase):
    def setUp(self):
        self.logger = CustomLogger("TestDefensiveFixes")

    def test_1_vwap_bounce_htf_trend_gate(self):
        """Fix 1: VWAP_BOUNCE must be blocked if 15m trend contradicts signal direction."""
        strategy = VwapBounceStrategy()
        
        ctx_bearish_htf = create_mock_context(
            current_price=57300.0,
            vwap=57300.0,
            tf5_trend="BEARISH",
            tf15_trend="BEARISH", # 15m is BEARISH
            patterns={
                'is_hammer': True,
                'is_bullish_engulfing': False,
                'is_morning_star': False,
                'is_shooting_star': False,
                'is_bearish_engulfing': False,
                'is_evening_star': False,
                'has_volume_support': True
            }
        )

        res = strategy.evaluate(ctx_bearish_htf)
        self.assertIsNone(res, "VWAP_BOUNCE CALL should be blocked when 15m HTF Trend is BEARISH")
        print("🟢 [PASS] Fix 1: VWAP_BOUNCE HTF Trend Gate Verified!")

    def test_2_rsi_exhaustion_barrier(self):
        """Fix 2: Extreme RSI must block PUT (< 28) and CALL (> 72)."""
        df_oversold = pd.DataFrame(
            [{'close': 57230.0, 'high': 57240.0, 'low': 57225.0, 'open': 57235.0, 'zscore20': -1.2}] * 9 +
            [{'close': 57218.0, 'high': 57225.0, 'low': 57215.0, 'open': 57220.0, 'zscore20': -2.6}]
        )
        ctx_oversold = create_mock_context(
            current_price=57218.0,
            rsi=24.5, # Severely oversold
            zscore=-2.6,
            tf5_trend="BEARISH",
            tf15_trend="BEARISH",
            df=df_oversold
        )
        ctx_oversold.timestamp = datetime(2026, 8, 18, 11, 32)

        sig, reason = apply_filters(ctx_oversold, signal="BUY_PUT", setup="DOUBLE_TOP", config=DEFAULT_CONFIG, logger=self.logger)
        self.assertEqual(sig, "NEUTRAL")
        self.assertIn("Oversold Barrier", reason)
        print(f"🟢 [PASS] Fix 2: RSI Exhaustion Barrier Blocked Panic Selling ({reason})")

    def test_3_strict_double_top_confirmation(self):
        """Fix 3: Double Top must require confirmed bearish rejection or neckline breakdown."""
        candles = []
        base_price = 57300.0
        for i in range(30):
            candles.append({
                'open': base_price + (i % 5),
                'high': base_price + (i % 5) + 5,
                'low': base_price + (i % 5) - 5,
                'close': base_price + (i % 5) + 2,
                'volume': 1000
            })
        
        # High at index 10 = 57350, High at index 25 = 57350
        candles[10]['high'] = 57350.0
        candles[25]['high'] = 57350.0
        candles[-1]['close'] = 57348.0
        candles[-1]['open'] = 57340.0 # Green candle moving up into resistance

        is_dtop, is_dbottom = check_double_top_bottom(candles)
        self.assertFalse(is_dtop, "Double top should not trigger on a green candle rising into resistance without rejection")
        print("🟢 [PASS] Fix 3: Strict Double Top Confirmation Verified!")

    def test_4_low_volatility_compression_filter(self):
        """Fix 4: 5-bar range < 16.0 pts must block non-breakout entries to prevent theta bleed."""
        df_tight = pd.DataFrame([
            {'close': 57260.0, 'high': 57264.0, 'low': 57256.0, 'open': 57258.0, 'zscore20': -0.1}
        ]*10)

        ctx_tight = create_mock_context(
            current_price=57260.0,
            vwap=57260.0,
            df=df_tight
        )

        sig, reason = apply_filters(ctx_tight, signal="BUY_CALL", setup="VWAP_BOUNCE", config=DEFAULT_CONFIG, logger=self.logger)
        self.assertEqual(sig, "NEUTRAL")
        self.assertIn("Low Volatility Compression", reason)
        print(f"🟢 [PASS] Fix 4: Low Volatility Range Compression Filter Verified ({reason})")

    def test_5_midday_boundary_cutoff(self):
        """Fix 5: New entries between 11:45 and 14:00 must be blocked."""
        # 11:50 IST is invalid
        dt_1150_ist = datetime(2026, 8, 18, 11, 50)
        self.assertFalse(is_time_valid(dt_1150_ist), "11:50 IST must be invalid for new entries")
        
        # 10:30 IST is valid
        dt_1030_ist = datetime(2026, 8, 18, 10, 30)
        self.assertTrue(is_time_valid(dt_1030_ist), "10:30 IST must be valid")
        print("🟢 [PASS] Fix 5: Midday 11:45 Boundary Cutoff Verified!")

if __name__ == "__main__":
    unittest.main()
