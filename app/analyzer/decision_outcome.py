"""Normalize analyzer outcomes for persistence and reporting."""

from typing import Optional, Tuple


_NO_REASON_VALUES = {"", "N/A", "No Setup/Pattern", "SIGNAL_GENERATED"}


def normalize_decision_outcome(
    rejection_reason: Optional[str],
    *,
    signal_generated: bool = False,
) -> Tuple[str, Optional[str]]:
    """Return a decision label and a genuine rejection reason.

    Older analyzer state uses ``SIGNAL_GENERATED`` as a sentinel in the
    rejection-reason field. Persistence must keep the outcome and reason as
    separate concepts so successful signals are never counted as rejected.
    """
    reason = rejection_reason.strip() if isinstance(rejection_reason, str) else rejection_reason

    if signal_generated or reason == "SIGNAL_GENERATED":
        return "SIGNAL_GENERATED", None
    if reason in _NO_REASON_VALUES or reason is None:
        return "NO_SIGNAL", None
    return "REJECTED", reason
