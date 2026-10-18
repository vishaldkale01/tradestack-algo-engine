import json
from scripts.observation_summary import summarize


def test_summary_counts_only_valid_sessions(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"date": "2026-10-20", "valid": True,
        "sessions": [{"session_id": "s1", "valid": True, "reasons": []}]}), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps({"date": "2026-10-21", "valid": False,
        "reasons": ["missing stop"], "sessions": []}), encoding="utf-8")
    result = summarize(tmp_path)
    assert result["valid_session_count"] == 1
    assert result["invalid_session_count"] == 1
    assert result["remaining_sessions"] == 14
    assert result["sessions"][0]["session_id"] == "s1"
