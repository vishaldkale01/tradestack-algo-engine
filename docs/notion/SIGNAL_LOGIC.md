# 🧠 Signal Logic: Indicator & Scoring System

The **Signal Logic** is the core brain of the system. It combines multi-timeframe analysis (5m Bias) with 1-min scalping signals and a robust scoring engine.

---

## 📊 1. Core Indicators Table

| Indicator | Period | Purpose | Value Source |
| :--- | :--- | :--- | :--- |
| **VWAP** | Daily | Intraday Trend Anchor | Tick-by-Tick Cumulative |
| **ALMA** | 9 | Smoothed Trend Confirmation | `NumPy/SciPy` (Custom) |
| **EMA** | 9 / 21 | Short-to-Mid Momentum | `pandas_ta` |
| **RSI** | 14 | Momentum Divergence & Extremes | `pandas_ta` |
| **ADX** | 14 | Trend Strength Filter (Min 20) | `pandas_ta` |
| **Z-Score** | 20 | Volatility & Spike Detection | `NumPy/SciPy` |
| **Supertrend** | 7, 3.0 | Aggressive Reversal Identification | `pandas_ta` |

---

## 🧭 2. Multi-Timeframe Bias (5-min)
Before checking individual 1-min signals, the **TrendAnalyzer** resamples data to a 5-minute timeframe.

-   **BULLISH BIAS**: If Price is above 5m EMA-21.
-   **BEARISH BIAS**: If Price is below 5m EMA-21.

> [!IMPORTANT]
> **Scoring Impact**: If the 1-min signal aligns with the 5-min bias, it receives a **+2 bonus**. If it's "Counter-Trend", it gets a **-2 penalty**.

---

## 📈 3. The Scoring Matrix (How we get to Score 6+)
Every signal starts with a base score (usually 4) and then goes through a weighting engine.

### ✅ Bonuses (The "Green Flags")
-   **OI Trend Alignment**: +1 if signal matches rising PCR trend.
-   **Extreme PCR (> 1.2 for Call)**: +2 for high options momentum.
-   **Volume Surge**: +1 if candle volume is > 1.2x SMA-20.
-   **Strong Candle**: +1 for "Marubozu-style" strong bodies.
-   **OI Surge (Institutional)**: +2 if institutional OI spikes > 5% in 5 minutes.

### 🛑 Penalties (The "Red Flags")
-   **RSI Overbought/Oversold**: -3 if RSI > 70 for Calls or < 30 for Puts (unless ADX is very strong).
-   **Sudden Spikes (Z-Score > 2.0)**: Up to -4 points if price jumps too fast in a weak trend (to avoid "Chasing").
-   **Low Volume Confirmation**: -1 if signal lacks volume support.

---

## ⚙️ 4. The Threshold Principle
The system requires a **minimum score (Config.MIN_SCORE = 6)** to trigger a signal.

> [!TIP]
> **Why 6?** This ensures at least TWO "Green Flags" or "Confluences" exist alongside the base technical setup (e.g., ADX + Volume + 5-min Bias).

---
[Return to Home](docs/notion/NOTION_HOME.md)
