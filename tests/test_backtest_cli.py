import json

from scripts.run_session_backtest import (
    collect_interactive_options,
    build_session_time_bounds,
    discover_available_sessions,
    expected_session_events,
    format_duration,
    get_replay_database,
    preflight_replay_session,
    ReplayPreflightError,
    summarize_replay_report,
    main,
)
from app.utils.memory_db import MemoryDatabaseMock
import pyarrow as pa
import pyarrow.parquet as pq


def test_discovers_only_sessions_with_parquet_and_reads_metadata(tmp_path):
    session_dir = tmp_path / "2026-10-01"
    session_dir.mkdir()
    (session_dir / "session_data.parquet").write_bytes(b"placeholder")
    (session_dir / "session_metadata.json").write_text(
        json.dumps({"ticks_written": 1234, "status": "COMPLETED_CLEAN"}),
        encoding="utf-8",
    )
    (tmp_path / "2026-10-02").mkdir()

    assert discover_available_sessions(str(tmp_path)) == [{
        "date": "2026-10-01",
        "files": 1,
        "ticks": 1234,
        "status": "COMPLETED_CLEAN",
    }]


def test_interactive_selection_returns_date_speed_and_lots(tmp_path):
    sessions = [
        {"date": "2026-09-30", "files": 1},
        {"date": "2026-10-01", "files": 1},
    ]
    answers = iter(["1", "1.5", "2"])

    selected = collect_interactive_options(sessions, input_fn=lambda _prompt: next(answers))

    assert selected == ("2026-09-30", 1.5, 2)


def test_list_dates_cli_does_not_start_backtest(tmp_path, capsys):
    session_dir = tmp_path / "2026-10-01"
    session_dir.mkdir()
    (session_dir / "session_data.parquet").write_bytes(b"placeholder")

    assert main(["--list-dates", "--data-root", str(tmp_path)]) == 0
    assert "2026-10-01" in capsys.readouterr().out


def test_eta_uses_event_count_instead_of_expanded_tick_count(tmp_path):
    session_dir = tmp_path / "2026-10-01"
    session_dir.mkdir()
    (session_dir / "session_metadata.json").write_text(
        json.dumps({"events_written": 157359, "ticks_written": 1402641}),
        encoding="utf-8",
    )

    assert expected_session_events("2026-10-01", str(tmp_path)) == 157359
    assert format_duration(2102.9) == "00:35:02"


def test_report_reads_the_same_isolated_database_that_trader_writes_to():
    class ReplayTrader:
        _memory_db = MemoryDatabaseMock()

    assert get_replay_database(ReplayTrader()) is ReplayTrader._memory_db


def test_replay_report_summarizes_signal_reasons_mapping_drops_and_fill_assumptions():
    report = summarize_replay_report(
        [
            {"event": "SIGNAL_GENERATED", "signal_id": "s1", "direction": "BUY_CALL"},
            {"event": "REJECTED_BY_RISK", "signal_id": "s1", "reason": "daily limit"},
            {"event": "SIGNAL_GENERATED", "signal_id": "s2", "direction": "NEUTRAL"},
            {"event": "IGNORED", "signal_id": "s2", "reason": "non-entry result"},
        ],
        {"NSE_FO|A", "NSE_FO|B"}, {"NSE_FO|A", "NSE_FO|C"},
        {"fill_source": "SIMULATED", "latency_ms": 100},
        {"recording_metadata_dropped": 0, "replay_events_dropped": 0},
    )

    assert report["outcome_counts"] == {"IGNORED": 1, "REJECTED_BY_RISK": 1}
    assert report["option_chain_mapping"]["matched_contract_keys"] == 1
    assert report["option_chain_mapping"]["coverage_pct"] == 50.0
    assert report["dropped_events"]["replay_events_dropped"] == 0
    assert report["fill_assumptions"]["fill_source"] == "SIMULATED"
    assert report["signals_without_outcome"] == []


def test_short_replay_time_bounds_are_validated_and_ist_qualified():
    assert build_session_time_bounds("2026-09-28", "09:15:00", "09:20:00") == (
        "2026-09-28T09:15:00+05:30",
        "2026-09-28T09:20:00+05:30",
    )
    try:
        build_session_time_bounds("2026-09-28", "09:20:00", "09:15:00")
    except ValueError as exc:
        assert "later" in str(exc)
    else:
        raise AssertionError("Reversed short replay window should be rejected")


def test_preflight_accepts_only_complete_recording_with_date_contract_manifest(tmp_path):
    session_dir = tmp_path / "2026-10-01"
    session_dir.mkdir()
    parquet_path = session_dir / "session_data.parquet"
    pq.write_table(pa.table({
        "seq_id": [1],
        "recv_ts": [1790847000000000000],
        "raw_payload_json": ['{"feeds":{}}'],
        "instrument_key": ["NSE_INDEX|Nifty Bank"],
    }), parquet_path)
    (session_dir / "session_metadata.json").write_text(json.dumps({
        "events_received": 1,
        "events_written": 1,
        "events_dropped": 0,
        "ticks_written": 1,
        "write_failures": 0,
        "is_valid_session": True,
        "status": "COMPLETED_CLEAN",
    }), encoding="utf-8")
    contract_fields = []
    for label, option_type in (("26000_CE", "CE"), ("26000_PE", "PE")):
        contract_fields.append({
            "contract_key": f"NSE_FO|{option_type}26000",
            "label": label,
            "strike": 26000,
            "option_type": option_type,
            "expiry": "2026-10-01",
            "delta": 0.5 if option_type == "CE" else -0.5,
        })
    manifest = [
        {"event": "session_start", "session_id": "session-1", "session_date": "2026-10-01",
         "target_symbol": "NSE_INDEX|Nifty Bank"},
        {"event": "effective_config_snapshot", "session_id": "session-1",
         "timestamp": "2026-10-01T09:00:00+05:30",
         "effective_config": {"trader_config": {}, "analyzer_config": {}}},
        {"event": "option_chain_snapshot", "session_id": "session-1",
         "refreshed_at": "2026-10-01T09:00:00+05:30", "status": "SUCCESS",
         "contracts": contract_fields},
        {"event": "session_stop", "session_id": "session-1",
         "timestamp": "2026-10-01T15:30:00+05:30"},
    ]
    (session_dir / "session_manifest_paper.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in manifest), encoding="utf-8"
    )

    result = preflight_replay_session(str(tmp_path), "2026-10-01")
    assert result["parquet_rows"] == 1
    assert result["contract_count"] == 2
    assert len(result["chain_snapshots"]) == 1


def test_preflight_rejects_recording_without_completed_manifest(tmp_path):
    session_dir = tmp_path / "2026-10-01"
    session_dir.mkdir()
    pq.write_table(pa.table({
        "seq_id": [1], "recv_ts": [1], "raw_payload_json": ['{"feeds":{}}'],
        "instrument_key": ["NSE_INDEX|Nifty Bank"],
    }), session_dir / "session_data.parquet")
    (session_dir / "session_metadata.json").write_text(json.dumps({
        "events_received": 1, "events_written": 1, "events_dropped": 0,
        "ticks_written": 1, "write_failures": 0, "is_valid_session": True,
        "status": "COMPLETED_CLEAN",
    }), encoding="utf-8")
    try:
        preflight_replay_session(str(tmp_path), "2026-10-01")
    except ReplayPreflightError as exc:
        assert "manifest" in str(exc)
    else:
        raise AssertionError("Preflight must reject sessions without date-specific manifests")
