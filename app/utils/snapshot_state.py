"""Helpers for separating current evaluation events from retained analyzer state."""

from datetime import datetime
from typing import Any, Dict

from app.analyzer.decision_outcome import normalize_decision_outcome
from app.utils.mongo_time import to_mongo_datetime
from app.utils.timezone import to_ist


def _same_local_timestamp(left: Any, right: Any) -> bool:
    if not isinstance(left, datetime) or not isinstance(right, datetime):
        return False
    return to_mongo_datetime(left) == to_mongo_datetime(right)


def as_ist_naive(value: Any) -> datetime:
    """Normalize a datetime-like indicator timestamp for the naive IST clock."""
    if isinstance(value, (int, float)):
        from datetime import timezone as _timezone
        value = datetime.fromtimestamp(value / 1000 if value > 1e11 else value, tz=_timezone.utc)
    elif isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise TypeError("unsupported timestamp")
    return to_ist(value).replace(tzinfo=None)


def snapshot_decision(state: Any, indicators_stale: bool) -> Dict[str, Any]:
    """Return explicit last-state/current-event fields for a market snapshot."""
    last_decision, last_reason = normalize_decision_outcome(
        getattr(state, "last_rejection_reason", None)
    )
    indicators = getattr(state, "last_indicators", {}) or {}
    indicator_ts = indicators.get("timestamp")
    evaluation = getattr(state, "last_evaluation", None) or {}
    evaluated_at = evaluation.get("timestamp") if isinstance(evaluation, dict) else None
    current_evaluation = not indicators_stale and _same_local_timestamp(indicator_ts, evaluated_at)
    return {
        "last_decision": last_decision,
        "last_rejection_reason": last_reason,
        "decision": last_decision if current_evaluation else "NO_SIGNAL",
        "rejection_reason": last_reason if current_evaluation else None,
        "new_signal_generated": bool(current_evaluation and last_decision == "SIGNAL_GENERATED"),
        "evaluated_at": to_mongo_datetime(evaluated_at) if current_evaluation else None,
    }
