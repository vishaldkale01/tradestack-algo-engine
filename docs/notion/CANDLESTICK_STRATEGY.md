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

### 🔨 Bullish Hammer
-   **Lower Wick**: Must be $\ge$ 2 $\times$ Body height.
-   **Upper Wick**: Must be tiny ($\le$ 0.3 $\times$ Body height).
-   **Body Size**: Small relative to range ($\le$ 30% of Total Range).

### ☄️ Bearish Shooting Star
-   **Upper Wick**: Must be $\ge$ 2 $\times$ Body height.
-   **Lower Wick**: Must be tiny ($\le$ 0.3 $\times$ Body height).
-   **Body Size**: Small relative to range ($\le$ 30% of Total Range).

### 🌊 Engulfing Pattern (Bull/Bear)
-   **Bullish**: Current GREEN body completely covers previous RED body AND Current Open $\le$ Previous Close.
-   **Bearish**: Current RED body completely covers previous GREEN body AND Current Open $\ge$ Previous Close.

---

## 📍 3. Location Sensitivity (The "Context" Filter)
A pattern is only valid if it occurs at a **"Key Level"**.

-   **Rejection zones**: VWAP, EMA-9, and EMA-21 levels are used as magnets.
-   **Tolerance**: We allow a **10-15 point buffer** for Bank Nifty levels.
-   **Bonus**: If a Hammer's low tails any of these levels, the `ham_at_level` flag is set to TRUE, providing a **+1 bonus** to the signal score.

---

## 📈 4. Multi-Indicator Strategy: "The Big Three"
While patterns are excellent, they are **NEVER** traded in isolation. They are part of a tripartite strategy:

1.  **Trend Pullback (ADX 20-40)**: Hammer/Engulfing at EMA-9 or EMA-21 during a stable trend.
2.  **Momentum Breakout (ADX > 45)**: Strong "Marubozu" candle breaking VWAP or EMA.
3.  **Inside Bar Breakout**: Identifying ranges where the "Inside Bar" ($High < PrevHigh$ & $Low > PrevLow$) breaks out in the trend direction.

---

## 📊 5. Summary Matrix: Pattern & Score Boosts

| Strategy | Primary Trigger | Score Impact | Context Required |
| :--- | :--- | :--- | :--- |
| **Trend Pullback** | Hammer / Engulfing | **+4** | Near EMA-9/21 |
| **CPR Bounce** | Pattern at CPR Level | **+5** | Touches BC/TC |
| **ST Reversal** | Supertrend Flip | **+2** | Supertrend direction changes |
| **Inside Bar** | Range Breakout | **+4** | Mother bar high/low broken |
| **Compression** | Volume + Body Spike | **+4** | Breaking out of tight range |

---
[Return to Home](docs/notion/NOTION_HOME.md)
