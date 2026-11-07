import asyncio
from app.analytics.research_workflow import analyze_session, build_backlog, observation_document, persist_observation


def test_session_analysis_identifies_fee_drag_and_directional_concentration():
    report = analyze_session("2026-10-23", "s1", [
        {"gross_pnl": 75, "fees": 116, "exit_reason": "TRAILING_STOP_LOSS"},
        {"gross_pnl": -100, "fees": 10, "exit_reason": "STOP_LOSS"},
    ], [{"signal": "BUY_PUT", "confidence": 7, "adx": 25}, {"signal": "BUY_PUT", "confidence": 7, "adx": 15}])
    assert report["metrics"]["net_pnl"] == -151
    assert any("gross-positive" in item for item in report["observations"])
    assert any("one-sided" in item for item in report["observations"])
    assert report["hypotheses"]


def test_observation_document_preserves_no_strategy_change():
    report = analyze_session("2026-10-23", "s1", [], [])
    document = observation_document(report, "OBS-TEST-001")
    assert document["finding_id"] == "OBS-TEST-001"
    assert document["strategy_modified"] is False


def test_backlog_counts_reviewed_sessions():
    result = build_backlog([{"date": "2026-10-19", "session_id": "s1", "metrics": {"net_pnl": -1}, "hypotheses": ["x"]}])
    assert result["sessions_reviewed"] == 1
    assert result["remaining_sessions"] == 14
    assert result["open_findings"] == 1


def test_observation_persistence_is_injected_and_idempotent():
    class Result:
        acknowledged = True
    class Collection:
        async def replace_one(self, *args, **kwargs):
            self.args = args
            return Result()
    collection = Collection()
    assert asyncio.run(persist_observation(collection, {"finding_id": "x"})) is True
    assert collection.args[0] == {"finding_id": "x"}
