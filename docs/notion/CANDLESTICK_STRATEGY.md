# 🕯️ Candlestick Strategy: Pattern Recognition Logic

This document provides a deep dive into how the system identifies specific candlestick patterns (Hammer, Engulfing, etc.) and integrates them into the final trading signal.

---

## 📏 1. Base Multi-Metric Calculation
For every 1-minute candle, we calculate **"Body"**, **"Upper Wick"**, and **"Lower Wick"** as a percentage of the **"Total Range" (H-L)**.

> [!NOTE]
> **Body% = Body / (High - Low)**
> **Wick% = Wick / (High - Low)**

---

## 🏗️ 2. Core Pattern Definitions

### 🔨 Bullish Hammer / ☄️ Bearish Shooting Star
-   **Structure**: Small body ($\le$ 30%), long wick ($\ge$ 2 $\times$ Body height) indicating rejection.

### 🌊 Engulfing Pattern (Bull/Bear)
-   **Structure**: Current body completely covers previous body.

### 🎌 Advanced Patterns
-   **Doji**: Open and close are almost identical, indicating extreme indecision. A deeply exhausted trend accompanied with a Doji in extreme RSI zones serves as a powerful reversal.
-   **Double Top / Bottom (M/W)**: Two adjacent pivot highs/lows separated by a trough, indicating major trend exhaustion. Highly reliable reversal indicator.
-   **Head & Shoulders (H&S)**: Three adjacent pivot highs/lows where the middle (Head) is the highest/lowest, indicating a failed attempt to make a new high. Highly reliable reversal.
-   **Harami**: Inside bar pattern where the second smaller body is contained within the previous large body.
-   **Piercing Pattern**: Bullish reversal where second candle gaps lower but closes $\ge$ 50% into previous candle's body.
-   **Morning/Evening Star**: 3-candle reversal pattern featuring a gap-away small "star" body.

---

## 📍 3. Location Sensitivity (The "Context" Filter)
A pattern is only valid if it occurs at a **"Key Level"**.

-   **Rejection zones**: VWAP, EMA-9, and EMA-21 levels are used as magnets.
-   **Tolerance**: S/R lines are historically proven to be **Zones**, not exact levels. We allow a dynamic **0.05% zone buffer** for validating rejections.
-   **Bonus**: If a Hammer's low tails any of these levels, the `ham_at_level` flag is set to TRUE, providing a **+1 bonus** to the signal score.

---

## 📈 4. Multi-Indicator Strategy: "The Big Three"
While patterns are excellent, they are **NEVER** traded in isolation. They are part of a tripartite strategy:

1.  **Trend Pullback (ADX 20-40)**: Hammer/Engulfing at EMA-9 or EMA-21 during a stable trend.
2.  **Momentum Breakout (ADX > 45)**: Strong "Marubozu" candle breaking VWAP or EMA.
3.  **Inside Bar Breakout**: Identifying ranges where the "Inside Bar" ($High < PrevHigh$ & $Low > PrevLow$) breaks out in the trend direction.
4.  **Bollinger Band Squeeze**: Using `pandas_ta` bollinger bandwidth. When the bands contract tightly (width Drops 20%+ below its 10-period average) and a strong momentum candle occurs, it signals an explosive volatility expansion.
5.  **RSI Dynamic Zone Shift**: Bull markets shift RSI extremes higher (Overbought: 70, Oversold: 40), while Bear markets shift them lower (Overbought: 60, Oversold: 30). Our algorithm dynamically shifts the Doji exhaustion rules based on the 5-minute trend.

---

## 📊 5. Summary Matrix: Pattern & Score Boosts

| Strategy | Primary Trigger | Score Impact | Context Required |
| :--- | :--- | :--- | :--- |
| **Impulse Scalp** | 5-EMA/MACD Alignment | **+5** | Stoch %K / %D Crossover |
| **Doji Reversal** | Doji Formation | **+5** | Dynamic RSI Extremes based on Bull/Bear Market |
| **Double Top/Bottom** | M / W Formation | **+5** | MACD Diverging |
| **Head & Shoulders** | H&S Peak Failure | **+5** | MACD Diverging |
| **Trend Pullback** | Hammer / Engulfing | **+4** | Near EMA-9/21 |
| **CPR Bounce** | Pattern at CPR Level | **+5** | Touches BC/TC |
| **ST Reversal** | Supertrend Flip | **+2** | Supertrend direction changes |
| **Inside Bar** | Range Breakout | **+4** | Mother bar high/low broken |
| **BB Squeeze** | Bollinger Bandwidth < 0.8x avg | **+4** | Breaking out of BB Squeeze |

---
[Return to Home](docs/notion/NOTION_HOME.md)
