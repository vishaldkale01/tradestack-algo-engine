from app.analytics.phase3_reporting import conditional_counts, forward_returns, group_opportunities


def test_opportunities_are_isolated_by_session_and_grouped_without_rejection():
    rows = [{"session_id": "a", "opportunity_id": "x", "decision": "SIGNAL_GENERATED"},
            {"session_id": "a", "opportunity_id": "x", "decision": "REJECTED"},
            {"session_id": "b", "opportunity_id": "x", "decision": "SIGNAL_GENERATED"}]
    groups = group_opportunities(rows)
    assert len(groups) == 2
    assert len(groups["a:x"]) == 2


def test_conditional_counts_preserve_missing_dimensions():
    rows = conditional_counts([{"session_id": "a", "setup": "VWAP_BOUNCE", "decision": "REJECTED"}])
    assert rows[0]["regime"] == "UNKNOWN"
    assert rows[0]["decisions"] == {"REJECTED": 1}


def test_forward_returns_mark_unavailable_horizon_as_none():
    rows = forward_returns([{"timestamp": 1, "close": 100}, {"timestamp": 2, "close": 101}],
                           [{"timestamp": 1, "entry_price": 100}], horizons=(5,))
    assert rows[0]["forward_returns"]["5"] is None
