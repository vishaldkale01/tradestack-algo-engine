import json
from scripts.validate_paper_session import validate


def test_incomplete_session_is_not_valid(tmp_path):
    folder = tmp_path / "2026-10-15"
    folder.mkdir(parents=True)
    (folder / "session_metadata_x.json").write_text(json.dumps({"status": "INCOMPLETE", "is_valid_session": False}), encoding="utf-8")
    assert validate(tmp_path, "2026-10-15")["valid"] is False


def test_complete_session_reports_decision_counts(tmp_path):
    folder = tmp_path / "2026-10-14"
    folder.mkdir(parents=True)
    (folder / "session_metadata_x.json").write_text(json.dumps({"status": "COMPLETED_CLEAN", "is_valid_session": True, "events_dropped": 0}), encoding="utf-8")
    rows = [
        {"event": "session_start", "session_id": "s1"},
        {"event": "decision", "session_id": "s1", "strategy_version": "strategy-v2026.10.15", "decision": "SIGNAL_GENERATED"},
        {"event": "session_stop", "session_id": "s1"},
    ]
    (folder / "session_manifest_user_s1.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    report = validate(tmp_path, "2026-10-14")
    assert report["valid"] is True
    assert report["sessions"][0]["decision_counts"] == {"SIGNAL_GENERATED": 1}
