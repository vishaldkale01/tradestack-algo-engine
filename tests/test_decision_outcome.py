from app.analyzer.decision_outcome import normalize_decision_outcome
from app.analyzer.filters import apply_filters
from types import SimpleNamespace
from unittest.mock import MagicMock


def test_generated_signal_has_no_rejection_reason():
    assert normalize_decision_outcome("SIGNAL_GENERATED") == ("SIGNAL_GENERATED", None)
    assert normalize_decision_outcome("stale legacy reason", signal_generated=True) == (
        "SIGNAL_GENERATED",
        None,
    )


def test_real_rejection_preserves_reason():
    reason = "No Trend (ADX=16.9 < 18.0)"
    assert normalize_decision_outcome(reason) == ("REJECTED", reason)


def test_absent_or_no_setup_reason_is_no_signal():
    for reason in (None, "", "N/A", "  ", "No Setup/Pattern"):
        assert normalize_decision_outcome(reason) == ("NO_SIGNAL", None)


def test_neutral_filter_does_not_inherit_previous_signal_sentinel():
    ctx = SimpleNamespace(state=SimpleNamespace(last_rejection_reason="SIGNAL_GENERATED"))
    assert apply_filters(ctx, "NEUTRAL", "", {}, MagicMock()) == (
        "NEUTRAL",
        "No Setup/Pattern",
    )
