"""Session-safe descriptive analytics; never changes trading decisions."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable


def group_opportunities(decisions: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group repeated evaluations while keeping session boundaries explicit."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for decision in decisions:
        session = decision.get("session_id") or "legacy"
        opportunity = decision.get("opportunity_id") or decision.get("signal_id") or "unidentified"
        groups[f"{session}:{opportunity}"].append(decision)
    return dict(groups)


def conditional_counts(decisions: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Count decisions by setup/regime/ADX/z-score/TF15 without treating missing as zero."""
    rows: dict[tuple, dict[str, Any]] = {}
    for item in decisions:
        key = (item.get("session_id") or "legacy", item.get("setup") or "UNKNOWN",
               item.get("regime") or "UNKNOWN", item.get("tf15_trend") or "UNKNOWN")
        row = rows.setdefault(key, {"session_id": key[0], "setup": key[1], "regime": key[2],
                                    "tf15_trend": key[3], "count": 0, "decisions": {}})
        row["count"] += 1
        label = item.get("decision") or ("SIGNAL_GENERATED" if item.get("signal") in {"BUY_CALL", "BUY_PUT"} else "NO_SIGNAL")
        row["decisions"][label] = row["decisions"].get(label, 0) + 1
    return list(rows.values())


def forward_returns(candles: Iterable[dict[str, Any]], decisions: Iterable[dict[str, Any]], horizons=(5, 10, 15, 30)) -> list[dict[str, Any]]:
    """Compute index forward returns where timestamps and closes exist; missing stays unavailable."""
    ordered = sorted((c for c in candles if c.get("timestamp") is not None and c.get("close") is not None), key=lambda c: c["timestamp"])
    result = []
    for d in decisions:
        ts, price = d.get("timestamp"), d.get("entry_price") or d.get("price")
        row = dict(d, forward_returns={})
        if ts is None or price is None:
            row["forward_returns"] = {str(h): None for h in horizons}
        else:
            for h in horizons:
                future = [c for c in ordered if c["timestamp"] >= ts]
                row["forward_returns"][str(h)] = future[h].get("close") - price if len(future) > h else None
        result.append(row)
    return result
