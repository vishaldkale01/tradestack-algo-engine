from datetime import datetime, timezone
from types import SimpleNamespace

from app.utils.snapshot_state import snapshot_decision


def _state(reason, indicator_ts, evaluation_ts):
    return SimpleNamespace(
        last_rejection_reason=reason,
        last_indicators={"timestamp": indicator_ts},
        last_evaluation={"timestamp": evaluation_ts} if evaluation_ts else None,
    )


def test_stale_snapshot_does_not_replay_old_signal():
    ts = datetime(2026, 10, 27, 10, 0)
    result = snapshot_decision(_state("SIGNAL_GENERATED", ts, ts), indicators_stale=True)
    assert result["last_decision"] == "SIGNAL_GENERATED"
    assert result["decision"] == "NO_SIGNAL"
    assert result["new_signal_generated"] is False
    assert result["evaluated_at"] is None


def test_current_evaluation_marks_new_signal():
    ts = datetime(2026, 10, 27, 10, 0)
    result = snapshot_decision(_state("SIGNAL_GENERATED", ts, ts), indicators_stale=False)
    assert result["decision"] == "SIGNAL_GENERATED"
    assert result["new_signal_generated"] is True
    assert result["evaluated_at"] == datetime(2026, 10, 27, 4, 30, tzinfo=timezone.utc)


def test_snapshot_without_current_evaluation_is_no_signal():
    ts = datetime(2026, 10, 27, 10, 0)
    result = snapshot_decision(_state("STOPPED", ts, None), indicators_stale=False)
    assert result["last_decision"] == "REJECTED"
    assert result["decision"] == "NO_SIGNAL"
    assert result["new_signal_generated"] is False
