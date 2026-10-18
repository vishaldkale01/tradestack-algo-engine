import json
from datetime import datetime, timedelta

from app.services.session_manifest import SessionManifestRecorder


def test_market_diagnostic_preserves_raw_units_and_copies_payload(tmp_path):
    now = datetime.fromisoformat("2026-10-05T09:30:00+05:30")
    recorder = SessionManifestRecorder(str(tmp_path), "2026-10-05", "paper")
    recorder.start(now, "NIFTY", {})
    market = {"optionGreeks": {"delta": 0.5, "theta": -24},
              "iv": 0.11, "vtt": 500,
              "marketLevel": {"bidAskQuote": [{"bidQ": 30, "askQ": 60}]}}
    assert recorder.record_market_diagnostic(
        now, "NSE_FO|123", {"fullFeed": {"marketFF": market}}, 123456)
    market["optionGreeks"]["delta"] = 0.9
    recorder.close(now)
    records = [json.loads(line) for line in recorder.path.read_text().splitlines()]
    diagnostic = next(row for row in records if row["event"] == "market_data_diagnostic")
    assert diagnostic["greeks_raw"]["delta"] == 0.5
    assert diagnostic["iv_raw"] == 0.11
    assert diagnostic["volume_raw"] == 500
    assert diagnostic["provider_timestamp_raw"] == 123456
    assert diagnostic["units"] == "PROVIDER_RAW_UNVERIFIED"
    assert diagnostic["depth_raw"]["bidAskQuote"][0]["bidQ"] == 30


def test_market_diagnostics_are_rate_limited_per_instrument(tmp_path):
    now = datetime.fromisoformat("2026-10-05T09:30:00+05:30")
    recorder = SessionManifestRecorder(
        str(tmp_path), "2026-10-05", "paper", diagnostic_interval_seconds=60
    )
    recorder.start(now, "NIFTY", {})
    feed = {"ltpc": {"ltp": 100.0}}

    assert recorder.record_market_diagnostic(now, "NSE_FO|1", feed)
    assert not recorder.record_market_diagnostic(
        now + timedelta(seconds=10), "NSE_FO|1", feed
    )
    assert recorder.record_market_diagnostic(
        now + timedelta(seconds=60), "NSE_FO|1", feed
    )
    assert recorder.record_market_diagnostic(
        now + timedelta(seconds=10), "NSE_FO|2", feed
    )
    recorder.close(now + timedelta(seconds=61))

    records = [json.loads(line) for line in recorder.path.read_text().splitlines()]
    diagnostics = [row for row in records if row["event"] == "market_data_diagnostic"]
    assert len(diagnostics) == 3


def test_execution_outcome_keeps_signal_traceability(tmp_path):
    now = datetime.fromisoformat("2026-10-16T09:30:00+05:30")
    recorder = SessionManifestRecorder(str(tmp_path), "2026-10-16", "paper")
    recorder.start(now, "NSE_INDEX|Nifty Bank", {"PAPER_TRADING": True})
    recorder.record_execution_outcome({
        "event": "REJECTED_BY_SPREAD",
        "timestamp": now,
        "signal_id": "signal-1",
        "session_id": recorder.session_id,
        "strategy_version": "strategy-v2026.10.15",
        "opportunity_id": "opp-1",
        "reason": "spread 5.15 > 5.00",
    })
    recorder.close(now)

    records = [json.loads(line) for line in recorder.path.read_text().splitlines()]
    outcome = next(row for row in records if row["event"] == "execution_outcome")
    assert outcome["outcome"] == "REJECTED_BY_SPREAD"
    assert outcome["signal_id"] == "signal-1"
    assert outcome["session_id"] == recorder.session_id
    assert outcome["opportunity_id"] == "opp-1"


def test_manifest_preserves_chain_staleness_and_context(tmp_path):
    started = datetime.fromisoformat("2026-09-30T09:30:00+05:30")
    manifest = SessionManifestRecorder(str(tmp_path), "2026-09-30", "paper-user")
    manifest.start(
        started,
        "NSE_INDEX|Nifty 50",
        {"PAPER_TRADING": True, "access_token": "do-not-write"},
    )
    refreshed = started + timedelta(minutes=1)
    manifest.record_option_chain_refresh_started(started)
    manifest.record_option_chain_snapshot(
        refresh_started_at=started,
        refreshed_at=refreshed,
        symbol="NSE_INDEX|Nifty 50",
        expiry="2026-10-01",
        spot_price=26000,
        pcr=1.23,
        total_call_oi=1000,
        total_put_oi=1230,
        strikes={
            "26000_CE": {
                "instrument_key": "NSE_FO|CE26000",
                "strike": 26000,
                "type": "CE",
                "expiry": "2026-10-01",
                "delta": 0.51,
                "theta": -24.0,
                "iv": 12.0,
                "iv_unit": "percent",
                "greeks_updated_at": {"theta": refreshed.isoformat()},
                "oi": 500,
                "ltp": 125.5,
            }
        },
    )

    decision_at = refreshed + timedelta(minutes=16)
    manifest.record_decision(
        decision_at=decision_at,
        candle={"timestamp": decision_at, "close": 26010},
        signal_data={"signal": "IGNORED", "reason": "stale context"},
        effective_config={"PAPER_TRADING": True},
        pcr_context={"pcr_age_seconds": 960},
    )
    manifest.record_option_chain_refresh_failed(decision_at, "TimeoutError")
    later_decision = decision_at + timedelta(minutes=1)
    manifest.record_decision(
        decision_at=later_decision,
        candle={"timestamp": later_decision},
        signal_data={"signal": "NEUTRAL"},
        effective_config={"PAPER_TRADING": True},
    )
    manifest.close(later_decision)

    records = [json.loads(line) for line in manifest.path.read_text(encoding="utf-8").splitlines()]
    start_config = next(row for row in records if row["event"] == "effective_config_snapshot")
    chain = next(row for row in records if row["event"] == "option_chain_snapshot")
    decisions = [row for row in records if row["event"] == "decision"]

    assert start_config["effective_config"]["access_token"] == "<redacted>"
    assert chain["contracts"][0] == {
        "contract_key": "NSE_FO|CE26000",
        "label": "26000_CE",
        "strike": 26000,
        "option_type": "CE",
        "expiry": "2026-10-01",
        "delta": 0.51,
        "theta": -24.0,
        "iv": 12.0,
        "iv_unit": "percent",
        "greeks_updated_at": {"theta": refreshed.isoformat()},
        "oi": 500,
        "ltp_at_refresh": 125.5,
    }
    assert decisions[0]["chain_age_seconds"] == 960
    assert decisions[0]["chain_snapshot_id"] == chain["snapshot_id"]
    assert decisions[0]["chain_context"]["pcr"] == 1.23
    assert decisions[1]["chain_age_seconds"] == 1020
    assert decisions[1]["chain_snapshot_id"] == chain["snapshot_id"]
    assert any(row["event"] == "option_chain_refresh_failed" for row in records)
    assert records[-1]["event"] == "session_stop"
