"""
analyzer/context.py
-------------------
Per-instrument market state container and lifecycle management.

Responsibilities:
  - MarketState dataclass — holds candle history, VWAP accumulator,
    OI history, CPR levels, last signal metadata.
  - _get_state helper — lazy initialisation of per-symbol state.
  - update_context — update slowly-changing context data (PCR, CPR, OI).
  - calculate_cpr — pure CPR math from previous day's candle.

No strategy logic, no indicator computation — just data containers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional


# ---------------------------------------------------------------------------
# MarketState
# ---------------------------------------------------------------------------

@dataclass
class MarketState:
    """Holds intraday state for a single instrument."""

    candles: List[Dict] = field(default_factory=list)

    # Running VWAP accumulator (reset per session)
    vwap: Dict = field(
        default_factory=lambda: {"cum_pv": 0.0, "cum_vol": 0.0, "last_reset": None}
    )

    # Opening Range Breakout levels
    orb: Dict = field(default_factory=lambda: {"high": 0.0, "low": 0.0, "set": False})

    # Put/Call Ratio
    pcr: float = 1.0

    # Central Pivot Range
    cpr: Dict = field(default_factory=lambda: {"tc": 0, "bc": 0, "pivot": 0})

    # OI history — list of {'timestamp', 'pcr', 'call_oi', 'put_oi'}
    oi_history: List[Dict] = field(default_factory=list)

    # Most recent institutional OI surge event
    last_oi_surge: Optional[Dict] = None

    # Duplicate-signal guard
    last_signal_time: Optional[datetime] = None

    # Snapshot of last computed indicators (for external inspection)
    last_indicators: Dict = field(default_factory=dict)

    # Audit details for the most recently completed candle evaluation.
    last_evaluation: Optional[Dict] = None

    # Reason the last analysis was rejected/neutral
    last_rejection_reason: str = "N/A"

    # Paper trading & Shadow telemetry
    shadow_decision: Optional[Dict] = None
    baseline_signal: str = ""
    baseline_setup: str = ""
    paper_signal: str = ""
    rule_applied: str = "NONE"


# ---------------------------------------------------------------------------
# State registry helpers
# ---------------------------------------------------------------------------

def get_state(registry: Dict[str, MarketState], symbol: str) -> MarketState:
    """
    Lazily create and return the MarketState for *symbol* from *registry*.

    Parameters
    ----------
    registry:
        The TrendAnalyzer.state dict (``instrument_key → MarketState``).
    symbol:
        Instrument key for the desired state entry.
    """
    if symbol not in registry:
        registry[symbol] = MarketState()
    return registry[symbol]


# ---------------------------------------------------------------------------
# Context update
# ---------------------------------------------------------------------------

def update_context(
    state: MarketState,
    pcr: Optional[float] = None,
    cpr: Optional[Dict] = None,
    oi_data: Optional[Dict] = None,
    max_oi_history: int = 20,
) -> None:
    """
    Update slowly-changing context data on an existing MarketState.

    Parameters
    ----------
    state:
        The MarketState to mutate.
    pcr:
        Latest put/call ratio.  ``None`` → no change.
    cpr:
        CPR dict ``{'tc', 'bc', 'pivot', 'width'}``.  ``None`` → no change.
    oi_data:
        OI snapshot ``{'timestamp', 'call_oi', 'put_oi', 'pcr'}``.
        Appended only when the timestamp is new.
    max_oi_history:
        Maximum number of OI snapshots to retain (default 20 ≈ 100 min
        at a 5-min polling interval).
    """
    if pcr is not None:
        state.pcr = pcr

    if cpr is not None:
        state.cpr = cpr

    if oi_data:
        if not state.oi_history or state.oi_history[-1]["timestamp"] != oi_data["timestamp"]:
            state.oi_history.append(oi_data)
            if len(state.oi_history) > max_oi_history:
                state.oi_history = state.oi_history[-max_oi_history:]


# ---------------------------------------------------------------------------
# CPR calculation
# ---------------------------------------------------------------------------

def calculate_cpr(daily_candle: Dict) -> Dict:
    """
    Calculate Central Pivot Range from the previous day's High/Low/Close.

    Parameters
    ----------
    daily_candle:
        Dict with keys ``'high'``, ``'low'``, ``'close'``.

    Returns
    -------
    dict
        ``{'pivot', 'bc', 'tc', 'width'}`` where *bc* ≤ *tc* always.
    """
    h = daily_candle["high"]
    l = daily_candle["low"]
    c = daily_candle["close"]

    pivot = (h + l + c) / 3
    bc    = (h + l) / 2
    tc    = (pivot - bc) + pivot

    return {
        "pivot": pivot,
        "bc":    min(bc, tc),  # BC is always the lower visual level
        "tc":    max(bc, tc),
        "width": abs(tc - bc),
    }
