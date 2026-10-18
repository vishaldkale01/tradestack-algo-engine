import argparse
import os
import sys
import time
import asyncio
import json
import math
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
import pyarrow.parquet as pq

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.stdout.reconfigure(encoding="utf-8")

from app.analyzer.config import DEFAULT_CONFIG
from app.services.trading_manager import UserTrader
from app.services.parquet_recorder import DuckDBParquetDataSource
from app.services.fill_simulator import OrderBookFillSimulator
from app.models.trade import TradeStatus
from app.utils.memory_db import MemoryDatabaseMock
from app.utils.logger import CustomLogger
from app.utils.clock import SimulationClock
from app.utils.timezone import to_ist


class ReplayPreflightError(ValueError):
    """Raised when a session cannot support an auditable replay."""


REPLAY_MANIFEST_EVENT_TYPES = frozenset({
    "indicator_warmup",
    "session_start",
    "session_stop",
    "effective_config_snapshot",
    "config_change",
    "option_chain_snapshot",
    "option_chain_refresh_started",
    "option_chain_refresh_failed",
    "fee_schedule_snapshot",
    "fee_estimate",
})


def _read_replay_manifest_events(path: Path, event_types=REPLAY_MANIFEST_EVENT_TYPES) -> list:
    """Stream a manifest and retain only events that can affect replay state.

    Live manifests contain a diagnostic record for almost every market update. Those
    records are useful for audit, but replay reads ticks from Parquet and does not use
    them. Avoiding JSON decoding for those large lines keeps memory bounded and makes
    short-window replay startup proportional to disk scan speed.
    """
    selected = []
    encoded_event_names = tuple(
        f'"{event_type}"'.encode("utf-8") for event_type in event_types
    )
    try:
        with path.open("rb", buffering=1024 * 1024) as stream:
            for line_number, raw_line in enumerate(stream, start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                if not stripped.startswith(b"{") or not stripped.endswith(b"}"):
                    raise ValueError(f"line {line_number} is not a JSON object")
                if b'"event"' not in stripped or not any(
                    marker in stripped for marker in encoded_event_names
                ):
                    continue
                event = json.loads(stripped)
                if not isinstance(event, dict):
                    raise ValueError(f"line {line_number} is not a JSON object")
                if event.get("event") in event_types:
                    selected.append(event)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise ReplayPreflightError(
            f"session manifest {path.name} is unreadable or invalid: {exc}"
        ) from exc
    return selected


def list_recorded_runs(data_root: str, session_date: str) -> list:
    runs = []
    for path in sorted(_session_artifact_dir(data_root, session_date).glob('session_manifest*.jsonl')):
        try:
            events = _read_replay_manifest_events(path, {"session_start", "session_stop"})
            start = next(e for e in events if e.get('event') == 'session_start')
            stop = next((e for e in events if e.get('event') == 'session_stop'), {})
            runs.append({'session_id': start.get('session_id'), 'start': start.get('timestamp'),
                         'stop': stop.get('timestamp'), 'manifest': path.name,
                         'status': 'CLOSED_REQUIRES_PREFLIGHT' if stop else 'INCOMPLETE_OR_RUNNING'})
        except (OSError, ValueError, StopIteration):
            runs.append({'manifest': path.name, 'status': 'INCOMPLETE_INVALID_MANIFEST'})
    runs.sort(key=lambda run: run.get('start') or '')
    for previous, current in zip(runs, runs[1:]):
        if previous.get('stop') and current.get('start'):
            delta = (_manifest_timestamp_ns(current['start']) - _manifest_timestamp_ns(previous['stop'])) / 1e9
            current['gap_before_seconds'] = max(0, delta)
            current['overlap_before_seconds'] = max(0, -delta)
        else:
            current['gap_before_status'] = 'UNKNOWN_INCOMPLETE_BOUNDARY'
    return runs


def _session_artifact_dir(data_root: str, session_date: str) -> Path:
    root = Path(data_root)
    candidates = (root / session_date, root / "parquet" / f"date={session_date}")
    return next((path for path in candidates if path.is_dir() and list(path.glob("*.parquet"))), candidates[0])


def _completed_recording_end_ns(session_dir: Path, run_start_ns: int) -> int | None:
    """Return a proven recorder boundary for an unclosed adjacent manifest.

    This never makes that manifest replayable. It only prevents an old manifest
    missing its stop marker from being treated as overlapping every later run.
    """
    matches = []
    for path in [session_dir / "session_metadata.json", *sorted(session_dir.glob("session_metadata_*.json"))]:
        if not path.is_file():
            continue
        try:
            metadata = json.loads(path.read_text(encoding="utf-8"))
            start = metadata.get("start_time")
            end = metadata.get("end_time")
            if not start or not end:
                continue
            start_stamp = datetime.fromisoformat(start.replace("Z", "+00:00"))
            end_stamp = datetime.fromisoformat(end.replace("Z", "+00:00"))
            if start_stamp.tzinfo is None:
                start_stamp = start_stamp.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
            if end_stamp.tzinfo is None:
                end_stamp = end_stamp.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
            metadata_start_ns = int(start_stamp.timestamp() * 1_000_000_000)
            if abs(metadata_start_ns - run_start_ns) > 5_000_000_000:
                continue
            received = metadata.get("events_received", metadata.get("records_received"))
            written = metadata.get("events_written", metadata.get("records_written"))
            if (
                metadata.get("is_valid_session") is not True
                or metadata.get("status") != "COMPLETED_CLEAN"
                or received is None
                or written is None
                or int(received) != int(written)
                or int(metadata.get("events_dropped", metadata.get("records_dropped", 0)) or 0) != 0
                or int(metadata.get("write_failures", 0) or 0) != 0
            ):
                continue
            parquet_name = metadata.get("parquet_file")
            if not parquet_name or Path(parquet_name).name != parquet_name:
                continue
            parquet_path = session_dir / parquet_name
            if not parquet_path.is_file():
                continue
            footer = pq.read_metadata(str(parquet_path))
            expected_rows = metadata.get("ticks_written", metadata.get("total_ticks_recorded"))
            if expected_rows is None or footer.num_rows != int(expected_rows):
                continue
            matches.append(int(end_stamp.timestamp() * 1_000_000_000))
        except (OSError, ValueError, TypeError):
            continue
    return matches[0] if len(matches) == 1 else None


def load_session_manifest(data_root: str, session_date: str, session_id: str = None) -> list:
    session_dir = _session_artifact_dir(data_root, session_date)
    files = sorted(session_dir.glob("session_manifest*.jsonl"))
    if not files:
        raise ReplayPreflightError(
            f"no session manifest found for {session_date}"
        )
    if len(files) > 1 and session_id is None:
        raise ReplayPreflightError(
            "INCOMPLETE: multiple service runs exist; use --list-sessions and --session-id "
            "to replay one run. Continuous restart-state reconstruction is not supported.")
    events = []
    for manifest_file in files:
        current = _read_replay_manifest_events(manifest_file)
        starts = [e for e in current if e.get('event') == 'session_start']
        if session_id is None or any(e.get('session_id') == session_id for e in starts):
            if events:
                raise ReplayPreflightError('ambiguous duplicate session_id across manifests')
            events = current
    if not events:
        raise ReplayPreflightError(f"no manifest matches session-id {session_id}")
    return events


def preflight_replay_session(data_root: str, session_date: str, session_id: str = None) -> dict:
    """Validate the closed recording and date-specific live context before replay."""
    session_dir = _session_artifact_dir(data_root, session_date)
    parquet_files = sorted(session_dir.glob("*.parquet"))
    if not parquet_files:
        raise ReplayPreflightError(f"no Parquet recording found for {session_date}")

    metadata_paths = [session_dir / "session_metadata.json"]
    metadata_paths.extend(sorted(session_dir.glob("session_metadata_*.json")))
    manifest_events = load_session_manifest(data_root, session_date, session_id)
    selected_start = next((e for e in manifest_events if e.get('event') == 'session_start'), {})
    metadata_path = next((path for path in metadata_paths if path.is_file()), None)
    multiple_runs = len(list(session_dir.glob('session_manifest*.jsonl'))) > 1
    if multiple_runs:
        if not selected_start.get('timestamp'):
            raise ReplayPreflightError('INCOMPLETE: selected run has no start timestamp')
        selected_ns = _manifest_timestamp_ns(selected_start['timestamp'])
        matches = []
        for path in metadata_paths:
            if not path.is_file():
                continue
            try:
                candidate = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                raise ReplayPreflightError(f'INCOMPLETE: unreadable run metadata {path.name}') from exc
            start = candidate.get('start_time')
            if not start:
                continue
            stamp = datetime.fromisoformat(start)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=ZoneInfo('Asia/Kolkata'))
            # Recorder starts immediately before its manifest; validate actual row
            # coverage below as well. Never choose a metadata file by filename order.
            if abs(int(stamp.timestamp() * 1e9) - selected_ns) <= 5_000_000_000:
                matches.append(path)
        if len(matches) != 1:
            raise ReplayPreflightError('INCOMPLETE: selected run has no unique completed recording metadata')
        metadata_path = matches[0]
    if metadata_path is None:
        raise ReplayPreflightError(f"session_metadata.json is missing for {session_date}")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReplayPreflightError(f"recording metadata is unreadable: {exc}") from exc
    if multiple_runs:
        filename = metadata.get('parquet_file')
        if not filename or Path(filename).name != filename:
            raise ReplayPreflightError('INCOMPLETE: run metadata has no safe recording filename')
        parquet_files = [session_dir / filename]
        if not parquet_files[0].is_file():
            raise ReplayPreflightError('INCOMPLETE: selected recording is missing')

    received = metadata.get("events_received", metadata.get("records_received"))
    written = metadata.get("events_written", metadata.get("records_written"))
    dropped = metadata.get("events_dropped", metadata.get("records_dropped", 0))
    if (
        metadata.get("is_valid_session") is not True
        or metadata.get("status") != "COMPLETED_CLEAN"
        or received is None
        or written is None
        or int(received) != int(written)
        or int(dropped or 0) != 0
        or int(metadata.get("write_failures", 0) or 0) != 0
    ):
        raise ReplayPreflightError(
            "recording metadata does not prove a clean, complete recording "
            f"(status={metadata.get('status')}, received={received}, written={written}, dropped={dropped})"
        )

    row_count = 0
    for parquet_path in parquet_files:
        try:
            parquet_metadata = pq.read_metadata(str(parquet_path))
        except Exception as exc:
            raise ReplayPreflightError(f"invalid Parquet file {parquet_path.name}: {exc}") from exc
        required_columns = {"seq_id", "recv_ts", "raw_payload_json", "instrument_key"}
        missing = required_columns.difference(parquet_metadata.schema.names)
        if missing:
            raise ReplayPreflightError(
                f"Parquet file {parquet_path.name} is missing required columns: {sorted(missing)}"
            )
        row_count += parquet_metadata.num_rows
    expected_rows = metadata.get("ticks_written", metadata.get("total_ticks_recorded"))
    if expected_rows is None or row_count != int(expected_rows):
        raise ReplayPreflightError(
            f"Parquet row count mismatch: footer has {row_count}, metadata says {expected_rows}"
        )

    starts = [event for event in manifest_events if event.get("event") == "session_start"]
    stops = [event for event in manifest_events if event.get("event") == "session_stop"]
    configs = [event for event in manifest_events if event.get("event") == "effective_config_snapshot"]
    chains = [
        event for event in manifest_events
        if event.get("event") == "option_chain_snapshot" and event.get("status") == "SUCCESS"
    ]
    if len(starts) != 1 or len(stops) != 1 or not configs or not chains:
        raise ReplayPreflightError(
            "session manifest is incomplete: requires one start, one stop, effective config, "
            "and successful option-chain snapshots"
        )
    if starts[0].get("session_date") != session_date:
        raise ReplayPreflightError("session manifest date does not match the requested replay date")
    if multiple_runs:
        start_ns = _manifest_timestamp_ns(starts[0]['timestamp'])
        stop_ns = _manifest_timestamp_ns(stops[0]['timestamp'])
        if stop_ns <= start_ns:
            raise ReplayPreflightError('INCOMPLETE: invalid run time range')
        for event in manifest_events:
            if event.get('session_id') != starts[0].get('session_id'):
                raise ReplayPreflightError('INCOMPLETE: mixed session identities in manifest')
            stamp = event.get('timestamp', event.get('refreshed_at'))
            if stamp and not start_ns <= _manifest_timestamp_ns(stamp) <= stop_ns:
                raise ReplayPreflightError('INCOMPLETE: manifest event outside its run')
        for path in parquet_files:
            recorded = pq.read_table(path, columns=['recv_ts'])['recv_ts'].to_pylist()
            if not recorded or min(recorded) < start_ns or max(recorded) > stop_ns:
                raise ReplayPreflightError('INCOMPLETE: recording events outside selected run')
        # Reject overlapping manifests even when one is explicitly selected.
        for path in session_dir.glob('session_manifest*.jsonl'):
            others = _read_replay_manifest_events(path, {"session_start", "session_stop"})
            other_start = next((e for e in others if e.get('event') == 'session_start'), {})
            if other_start.get('session_id') == starts[0].get('session_id'):
                continue
            other_stop = next((e for e in others if e.get('event') == 'session_stop'), {})
            if other_start.get('timestamp'):
                a = _manifest_timestamp_ns(other_start['timestamp'])
                if other_stop.get('timestamp'):
                    b = _manifest_timestamp_ns(other_stop['timestamp'])
                else:
                    b = _completed_recording_end_ns(session_dir, a)
                    if b is None:
                        b = float('inf')
                if max(a, start_ns) < min(b, stop_ns):
                    raise ReplayPreflightError('INCOMPLETE: overlapping or unclosed adjacent service run')

    usable_contracts = []
    for snapshot in chains:
        for contract in snapshot.get("contracts", []):
            if (
                contract.get("contract_key")
                and contract.get("label")
                and contract.get("strike") is not None
                and contract.get("option_type") in {"CE", "PE"}
                and contract.get("expiry")
                and contract.get("delta") is not None
            ):
                usable_contracts.append(contract)
    if not usable_contracts or not {item["option_type"] for item in usable_contracts} >= {"CE", "PE"}:
        raise ReplayPreflightError(
            "date-specific option-chain contract data is missing or incomplete (need keyed CE and PE contracts)"
        )

    return {
        "metadata": metadata,
        "manifest_events": manifest_events,
        "session_start": starts[0],
        "config_snapshots": sorted(configs, key=lambda event: event["timestamp"]),
        "chain_snapshots": sorted(chains, key=lambda event: event["refreshed_at"]),
        "parquet_files": [str(path) for path in parquet_files],
        "parquet_rows": row_count,
        "contract_count": len(usable_contracts),
        "run_scope": "SELECTED_SERVICE_RUN" if multiple_runs else "SINGLE_SERVICE_RUN",
    }


def _manifest_timestamp_ns(value: str) -> int:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1_000_000_000)


def get_replay_database(user_trader):
    """Return the same isolated store that UserTrader writes to during replay."""
    database = getattr(user_trader, "_memory_db", None)
    if not isinstance(database, MemoryDatabaseMock):
        raise RuntimeError("Backtest must use UserTrader's isolated in-memory database")
    return database


def summarize_replay_report(signal_events, manifest_contract_keys, observed_contract_keys, fills, dropped_events):
    """Build auditable per-replay signal, mapping, drop, and fill summaries."""
    outcomes = [event for event in signal_events if event.get("event") != "SIGNAL_GENERATED"]
    generated = [event for event in signal_events if event.get("event") == "SIGNAL_GENERATED"]
    outcome_ids = {event.get("signal_id") for event in outcomes}
    manifest_keys, observed_keys = set(manifest_contract_keys), set(observed_contract_keys)
    matched = manifest_keys & observed_keys
    return {
        "signals_generated": generated,
        "signal_outcomes": outcomes,
        "signals_without_outcome": [event for event in generated if event.get("signal_id") not in outcome_ids],
        "outcome_counts": {name: sum(event.get("event") == name for event in outcomes)
                           for name in sorted({event.get("event") for event in outcomes})},
        "option_chain_mapping": {
            "manifest_contract_keys": len(manifest_keys), "observed_contract_keys": len(observed_keys),
            "matched_contract_keys": len(matched),
            "coverage_pct": round(100 * len(matched) / len(manifest_keys), 2) if manifest_keys else 0.0,
            "manifest_only": sorted(manifest_keys - observed_keys),
            "observed_only": sorted(observed_keys - manifest_keys),
        },
        "dropped_events": dropped_events,
        "fill_assumptions": fills,
    }

async def run_parquet_backtest(
    session_date: str = "2026-09-28",
    speed_multiplier: float = 0.0,
    lots: int = 1,
    parquet_root: str = "data/market_data",
    start_time_iso: str = None,
    end_time_iso: str = None,
    latency_ms: float = 100.0,
    market_impact_penalty_pct: float = 0.005,
    session_id: str = None,
    research_history_file: str = None,
    research_analyzer_overrides: dict = None,
):
    preflight = preflight_replay_session(parquet_root, session_date, session_id)
    if preflight['run_scope'] == 'SELECTED_SERVICE_RUN':
        print(f"[REPLAY SCOPE] Selected run {session_id}; whole-date comparison INCOMPLETE across restarts.")
        run_start = _manifest_timestamp_ns(preflight['session_start']['timestamp'])
        run_stop = _manifest_timestamp_ns(next(e['timestamp'] for e in preflight['manifest_events'] if e['event'] == 'session_stop'))
        if any(bound and not run_start <= _manifest_timestamp_ns(bound) <= run_stop
               for bound in (start_time_iso, end_time_iso)):
            raise ReplayPreflightError('INCOMPLETE: requested window extends outside the selected service run')
    print(
        f"[PREFLIGHT PASS] {session_date}: {len(preflight['parquet_files'])} Parquet file(s), "
        f"{preflight['parquet_rows']:,} rows, {preflight['contract_count']} manifest contract entries.",
        flush=True,
    )
    print("=" * 85)
    print(f"       ULTRA-FAST PARQUET BACKTEST ENGINE: SESSION {session_date}       ")
    print("=" * 85)

    # Disable verbose logging during backtest for max replay speed
    CustomLogger._log = lambda *args, **kwargs: None

    # 2. Configure UserTrader with our new defensive defaults
    first_config = preflight["config_snapshots"][0].get("effective_config", {})
    recorded_config = first_config.get("trader_config", {})
    target_symbol = preflight["session_start"].get("target_symbol")
    config = {
        **DEFAULT_CONFIG,
        **recorded_config,
        "ENABLE_MARKET_DATA_RECORDER": False, # Do not re-record during backtesting
        "USE_DUCKDB_PARQUET_RECORDER": False,
        "PAPER_TRADING": True,
        "DEBUG_MODE": False,
        "target_symbol": target_symbol or recorded_config.get("target_symbol", "NSE_INDEX|Nifty Bank"),
        "lots": lots
    }

    user_trader = UserTrader(
        user_id=f"BACKTEST_{session_date}_{uuid.uuid4().hex[:10]}",
        access_token="REPLAY_BACKTEST_TOKEN",
        config=config,
        clock=SimulationClock(initial_date=session_date),
    )
    fill_simulator = OrderBookFillSimulator(
        access_token="REPLAY_SIMULATOR",
        paper_trading=True,
        user_id=user_trader.user_id,
        clock=user_trader.clock,
        latency_ms=latency_ms,
        market_impact_penalty_pct=market_impact_penalty_pct,
    )
    user_trader.execution_service = fill_simulator
    fee_snapshots = sorted(
        (event for event in preflight['manifest_events'] if event.get('event') == 'fee_schedule_snapshot'),
        key=lambda event: event['timestamp'])
    fee_snapshot_index = 0
    print(
        f"[BACKTEST EXECUTION] Depth-based SIMULATED fills | latency={latency_ms:g}ms | "
        f"market-impact penalty={market_impact_penalty_pct:g} | fees=dated NSE option schedule",
        flush=True,
    )
    # REPLAY_* access tokens force UserTrader to use its isolated MemoryDatabaseMock.
    # Read results from that same database so the report reflects persisted replay trades.
    db_mock = get_replay_database(user_trader)
    replay_report_events = []
    user_trader.replay_report_sink = replay_report_events.append
    initial_analyzer_config = first_config.get("analyzer_config")
    if isinstance(initial_analyzer_config, dict):
        user_trader.analyzer.config.update(initial_analyzer_config)

    research_analyzer_overrides = research_analyzer_overrides or {}
    user_trader.analyzer.config.update(research_analyzer_overrides)
    if research_history_file:
        recovered = json.loads(Path(research_history_file).read_text(encoding="utf-8"))
        history = []
        for c in recovered["candles"]:
            stamp = datetime.fromisoformat(c[0])
            if stamp.date().isoformat() >= session_date:
                raise ReplayPreflightError("Research history includes the replay date or future candles")
            history.append(dict(timestamp=stamp.replace(tzinfo=None), open=float(c[1]), high=float(c[2]), low=float(c[3]), close=float(c[4]), volume=float(c[5])))
        user_trader.analyzer._get_state(user_trader.target_symbol).candles = sorted(history, key=lambda c: c["timestamp"])
        print(f"[RESEARCH RECONSTRUCTION] Loaded {len(history)} broker-refetched candles; original warmup parity NOT established.")

    # Short-window diagnostics are observational: record each callback feed and
    # each analyzer return value without changing strategy decisions.
    diagnostic_feed_count = 0
    diagnostic_eval_counts = {}
    diagnostic_stream = None
    diagnostic_path = None
    if start_time_iso or end_time_iso:
        diagnostic_dir = Path("scratch/backtest_diagnostics")
        diagnostic_dir.mkdir(parents=True, exist_ok=True)
        safe_start = (start_time_iso or "session-start").replace(":", "").replace("+", "")
        safe_end = (end_time_iso or "session-end").replace(":", "").replace("+", "")
        diagnostic_path = diagnostic_dir / f"{session_date}_{safe_start}_{safe_end}.jsonl"
        diagnostic_stream = diagnostic_path.open("w", encoding="utf-8")

        original_process_tick = user_trader.analyzer.process_tick

        def diagnostic_process_tick(instrument_key, candle, is_index=False):
            result = original_process_tick(instrument_key, candle, is_index)
            label = result.get("signal", "EMPTY") if isinstance(result, dict) else str(result)
            diagnostic_eval_counts[label] = diagnostic_eval_counts.get(label, 0) + 1
            diagnostic_stream.write(json.dumps({
                "event": "signal_data_result",
                "candle_timestamp": str(candle.get("timestamp")),
                "instrument_key": instrument_key,
                "signal_data": result,
                "history_candle_count": len(user_trader.analyzer._get_state(instrument_key).candles),
                "evaluation_stage": "WARMUP" if len(user_trader.analyzer._get_state(instrument_key).candles) < 50 else "ANALYZER",
                "last_rejection_reason": user_trader.analyzer._get_state(instrument_key).last_rejection_reason,
                "indicators": user_trader.analyzer._get_state(instrument_key).last_indicators,
            }, default=str) + "\n")
            return result

        user_trader.analyzer.process_tick = diagnostic_process_tick

    # Replay state is advanced from captured manifest snapshots before each public callback.
    config_snapshots = preflight["config_snapshots"]
    chain_snapshots = preflight["chain_snapshots"]
    manifest_contract_keys = {
        contract["contract_key"].replace(":", "|")
        for snapshot in chain_snapshots for contract in snapshot.get("contracts", [])
        if contract.get("contract_key")
    }
    observed_contract_keys = set()
    config_index = 0
    chain_index = 0
    warmup_index = 0
    warmup_snapshots = sorted((e for e in preflight["manifest_events"] if e.get("event") == "indicator_warmup"), key=lambda e: e["timestamp"])
    last_event_ns = None

    def apply_chain_snapshot(snapshot):
        strike_map = {}
        strike_metadata = {}
        instrument_key_map = {}
        for contract in snapshot.get("contracts", []):
            key = contract["contract_key"].replace(":", "|")
            label = contract["label"]
            item = {
                **contract,
                "instrument_key": key,
                "instrument_token": key,
                "trading_symbol": key,
                "strike_price": contract["strike"],
                "type": contract["option_type"],
                "instrument_type": contract["option_type"],
            }
            strike_map[label] = key
            strike_metadata[label] = item
            instrument_key_map[key] = item
        user_trader.strike_map = strike_map
        user_trader.strike_metadata = strike_metadata
        user_trader._instrument_key_map = instrument_key_map
        refreshed_at = datetime.fromisoformat(snapshot["refreshed_at"].replace("Z", "+00:00"))
        user_trader.analyzer.update_context(
            snapshot.get("symbol") or user_trader.target_symbol,
            pcr=snapshot.get("pcr"),
            oi_data={
                "timestamp": refreshed_at,
                "pcr": snapshot.get("pcr"),
                "call_oi": snapshot.get("total_call_oi", 0),
                "put_oi": snapshot.get("total_put_oi", 0),
            },
        )

    def apply_config_snapshot(snapshot):
        effective = snapshot.get("effective_config", {})
        captured_trader = effective.get("trader_config")
        if isinstance(captured_trader, dict):
            selected_lots = user_trader.config.get("lots", lots)
            user_trader.config.update(captured_trader)
            user_trader.config.update({
                "PAPER_TRADING": True,
                "ENABLE_MARKET_DATA_RECORDER": False,
                "USE_DUCKDB_PARQUET_RECORDER": False,
                "lots": selected_lots,
            })
        captured_analyzer = effective.get("analyzer_config")
        if isinstance(captured_analyzer, dict):
            user_trader.analyzer.config.update(captured_analyzer)
        user_trader.analyzer.config.update(research_analyzer_overrides)

    # Use UserTrader.on_market_data, the same public callback bound by live WebSocket.
    async def replay_trading_callback(raw_payload):
        nonlocal diagnostic_feed_count, config_index, chain_index, last_event_ns, fee_snapshot_index, warmup_index
        diagnostic_feed_count += 1
        event_ns = raw_payload.get("recv_ts")
        if event_ns is not None:
            event_ns = int(event_ns)
            last_event_ns = event_ns
            while warmup_index < len(warmup_snapshots) and _manifest_timestamp_ns(warmup_snapshots[warmup_index]["timestamp"]) <= event_ns:
                snapshot = warmup_snapshots[warmup_index]
                state = user_trader.analyzer._get_state(snapshot["symbol"])
                # Live UserTrader stores candle timestamps as naive IST values.
                # Manifest JSON uses ISO timestamps with an explicit +05:30
                # offset; normalize on restore so replay state has identical
                # timestamp semantics and pandas comparisons cannot fail.
                restored_candles = []
                for candle in snapshot["candles"]:
                    restored_ts = datetime.fromisoformat(candle["timestamp"])
                    restored_candles.append({
                        **candle,
                        "timestamp": to_ist(restored_ts).replace(tzinfo=None),
                    })
                state.candles = restored_candles
                for candle in state.candles:
                    if candle["timestamp"].date().isoformat() == session_date:
                        user_trader.analyzer._calculate_vwap(state, candle)
                warmup_index += 1
            while (fee_snapshot_index < len(fee_snapshots)
                   and _manifest_timestamp_ns(fee_snapshots[fee_snapshot_index]['timestamp']) <= event_ns):
                fill_simulator.fee_schedule = dict(fee_snapshots[fee_snapshot_index]['schedule'])
                fee_snapshot_index += 1
            while (
                config_index < len(config_snapshots)
                and _manifest_timestamp_ns(config_snapshots[config_index]["timestamp"]) <= int(event_ns)
            ):
                apply_config_snapshot(config_snapshots[config_index])
                config_index += 1
            while (
                chain_index < len(chain_snapshots)
                and _manifest_timestamp_ns(chain_snapshots[chain_index]["refreshed_at"]) <= int(event_ns)
            ):
                apply_chain_snapshot(chain_snapshots[chain_index])
                chain_index += 1
            fill_simulator.advance_time(event_ns)
            for raw_key, feed in raw_payload.get("feeds", {}).items():
                instrument_key = raw_key.replace(":", "|")
                if "INDEX" in instrument_key:
                    continue
                observed_contract_keys.add(instrument_key)
                ff = feed.get("ff", feed.get("fullFeed", {}))
                market = ff.get("marketFF", {})
                market_level = market.get("marketLevel", {})
                oc = feed.get("oc", feed.get("optionChain", {}))
                quotes = market_level.get("bidAskQuote", [])
                if not quotes:
                    quotes = oc.get("bidAskQuote", [])
                if isinstance(quotes, dict):
                    quotes = [quotes]
                ltpc = feed.get("ltpc") or market.get("ltpc") or oc.get("ltpc") or {}
                ltp = ltpc.get("ltp", ltpc.get("cp"))
                if not ltp:
                    ltp = market.get("ltpc", {}).get("ltp")
                if quotes:
                    fill_simulator.update_book(instrument_key, quotes, ltp=ltp, recv_ts=event_ns)
                elif ltp:
                    fill_simulator.update_ltp(instrument_key, ltp=ltp, recv_ts=event_ns)
            active = user_trader.active_trade
            has_pending_fills = bool(
                user_trader._pending_simulated_exit
                or user_trader._pending_simulated_partial_exits
                or (active is not None and active.trade.status == TradeStatus.SUBMITTED)
            )
            if has_pending_fills:
                await user_trader.sync_simulated_order_fills()
        await user_trader.on_market_data(raw_payload)

    # 4. Create DuckDB Parquet Data Source
    replay_source = DuckDBParquetDataSource(
        date=session_date,
        parquet_file_path=preflight["parquet_files"][0] if preflight["run_scope"] == "SELECTED_SERVICE_RUN" else None,
        speed_multiplier=speed_multiplier,
        batch_size=50000,
        parquet_root=parquet_root,
        start_time_iso=start_time_iso,
        end_time_iso=end_time_iso,
        show_query_progress=True,
    )

    # 5. Bind market data callback
    replay_source.register_callback(replay_trading_callback)

    print(
        f"\n[BACKTEST] Replaying {session_date} Parquet dataset into UserTrader. "
        "Progress and estimated time remaining update every 5 seconds; Ctrl+C stops the run.",
        flush=True,
    )
    # Use only the recording paired by preflight, never every file for the date.
    sys.stdout.flush()
    start_time = time.time()
    expected_events = None if start_time_iso or end_time_iso else preflight['metadata'].get('events_written', preflight['metadata'].get('records_written'))
    if expected_events:
        print(f"[BACKTEST] Expected replay size from session metadata: {expected_events:,} source events.", flush=True)
    if start_time_iso or end_time_iso:
        print(f"[BACKTEST] Replay window: {start_time_iso or 'session start'} to {end_time_iso or 'session end'} (IST).", flush=True)
    heartbeat_stop = threading.Event()

    def report_progress():
        while not heartbeat_stop.wait(5):
            processed = replay_source.processed_records_count
            elapsed = time.time() - start_time
            rate = processed / elapsed if elapsed > 0 else 0
            phase = "Preparing/ordering Parquet data" if processed == 0 else "Replaying market events"
            if expected_events:
                percent = min(100.0, processed * 100 / expected_events)
                eta = format_duration((expected_events - processed) / rate) if rate > 0 else "calculating"
                progress = f"{percent:5.1f}% ({processed:,}/{expected_events:,}) | ETA {eta}"
            else:
                progress = f"{processed:,} events processed | ETA unavailable (session total not recorded)"
            print(
                f"[BACKTEST] {phase} | {progress} | "
                f"{elapsed:.0f}s elapsed | {rate:,.0f} events/sec",
                flush=True,
            )

    heartbeat = threading.Thread(target=report_progress, name="backtest-progress", daemon=True)
    heartbeat.start()
    try:
        await replay_source.start()
        if last_event_ns is not None:
            fill_simulator.advance_time(
                last_event_ns + int(fill_simulator.latency_ms * 1_000_000) + 1
            )
            await user_trader.sync_simulated_order_fills()
    finally:
        heartbeat_stop.set()
        heartbeat.join(timeout=1)
        if diagnostic_stream is not None:
            diagnostic_stream.close()

    pending_signals_before_drain = len(user_trader._pending_signals)
    await user_trader.flush_pending_persistence(timeout_sec=2.0)
    pending_signals_after_drain = len(user_trader._pending_signals)
    if pending_signals_before_drain or pending_signals_after_drain:
        print(
            "[BACKTEST PERSISTENCE] Pending signals before/after final drain: "
            f"{pending_signals_before_drain}/{pending_signals_after_drain}",
            flush=True,
        )

    elapsed = time.time() - start_time
    total_ticks = replay_source.processed_records_count
    rate = total_ticks / elapsed if elapsed > 0 else 0

    print(f"\n✅ [BACKTEST COMPLETE] Replayed {total_ticks:,} ticks in {elapsed:.2f}s ({rate:,.0f} ticks/sec)")
    if diagnostic_path is not None:
        print(f"[BACKTEST DIAGNOSTICS] Events fed to callback: {diagnostic_feed_count:,}")
        print(f"[BACKTEST DIAGNOSTICS] Analyzer candle evaluations/results: {sum(diagnostic_eval_counts.values()):,}")
        print(f"[BACKTEST DIAGNOSTICS] signal_data result counts: {json.dumps(diagnostic_eval_counts, sort_keys=True)}")
        print(f"[BACKTEST DIAGNOSTICS] Full signal_data results: {diagnostic_path}")
    print(f"[BACKTEST] Signals persisted: {len(db_mock.recorded_signals):,}")
    print(f"[BACKTEST] Trades persisted: {len(db_mock.recorded_trades):,}")

    fill_assumptions = {
        "research_history_source": "BROKER_REFETCH_NOT_ORIGINAL_SNAPSHOT" if research_history_file else None,
        "research_analyzer_overrides": research_analyzer_overrides,
        "run_scope": preflight['run_scope'],
        "session_id": preflight['session_start'].get('session_id'),
        "whole_date_fidelity": "INCOMPLETE_ACROSS_RESTARTS" if preflight['run_scope'] == 'SELECTED_SERVICE_RUN' else 'NOT_ESTABLISHED',
        "service_runs": list_recorded_runs(parquet_root, session_date),
        "indicator_warmup": "RECORDED" if any(e.get("event") == "indicator_warmup" for e in preflight["manifest_events"]) else "MISSING_LIVE_HISTORY_REPLAY_INCOMPLETE",
        "fill_source": "SIMULATED",
        "order_model": "market order sweeps up to five recorded depth levels; fill price is quantity-weighted average",
        "arrival_model": "order arrives at event time plus latency and uses the last-known book at arrival",
        "latency_ms": latency_ms,
        "depth_exhaustion_impact_pct": market_impact_penalty_pct,
        "fees": "date-based NSE option brokerage, STT, exchange transaction charge, SEBI turnover fee, stamp duty, and GST",
        "paper_only": True,
        "fee_schedule_snapshots": fee_snapshots,
        "fee_schedule_source": "RECORDED_SESSION" if fee_snapshots else "LOCAL_DATED_ESTIMATE_UNVALIDATED",
    }
    replay_report = summarize_replay_report(
        replay_report_events, manifest_contract_keys, observed_contract_keys, fill_assumptions,
        {"recording_metadata_dropped": int(preflight["metadata"].get("events_dropped", preflight["metadata"].get("records_dropped", 0)) or 0),
         "replay_events_dropped": 0},
    )
    replay_report["session"] = {
        "date": session_date, "start": start_time_iso, "end": end_time_iso,
        "events_fed_to_callback": diagnostic_feed_count,
        "analyzer_evaluations": sum(diagnostic_eval_counts.values()),
    }

    # 6. Extract and Analyze Completed Trades
    completed_trades = [t for t in db_mock.recorded_trades if t.get("status") == "CLOSED"]
    all_trades = db_mock.recorded_trades
    
    print("\n" + "=" * 85)
    print(f"                       BACKTEST TRADE BOOK ({len(completed_trades)} Closed / {len(all_trades)} Total)                     ")
    print("=" * 85)

    trade_rows = []
    for t in all_trades:
        entry = t.get("entry", {})
        exit_info = t.get("exit", {})
        pnl = t.get("pnl", {})
        risk = t.get("risk_params", {})
        results = t.get("result", [{}])
        setup_name = results[0].get("signal_data", {}).get("setup", "UNKNOWN") if results else "UNKNOWN"

        trade_rows.append({
            "order_id": entry.get("order_id", "N/A"),
            "symbol": t.get("symbol", "N/A"),
            "label": t.get("label", "N/A"),
            "type": t.get("trade_type", "N/A"),
            "status": t.get("status", "N/A"),
            "setup": setup_name,
            "entry_time": str(entry.get("time", "N/A"))[:19],
            "entry_price": entry.get("price", 0.0),
            "exit_time": str(exit_info.get("time", "N/A"))[:19],
            "exit_price": exit_info.get("price", 0.0),
            "exit_reason": exit_info.get("reason", "N/A"),
            "gross_pnl_inr": pnl.get("absolute", 0.0),
            "fees_inr": pnl.get("brokerage_est", 0.0),
            "net_pnl_inr": pnl.get("net_pnl", pnl.get("absolute", 0.0) - pnl.get("brokerage_est", 0.0)),
            "pnl_pts": pnl.get("absolute", 0.0) / 30.0 if t.get("quantity", 30) == 30 else pnl.get("absolute", 0.0) / t.get("quantity", 1)
        })

    replay_report["trades"] = [{
        "trade_id": t.get("_id") or t.get("id"), "status": t.get("status"),
        "fill_source": t.get("fill_source"), "signal_id": (t.get("entry") or {}).get("signal_id"),
        "gross_pnl": (t.get("pnl") or {}).get("absolute", 0.0),
        "fees": (t.get("pnl") or {}).get("brokerage_est", 0.0),
        "net_pnl": (t.get("pnl") or {}).get("net_pnl", (t.get("pnl") or {}).get("absolute", 0.0) - (t.get("pnl") or {}).get("brokerage_est", 0.0)),
    } for t in all_trades]
    report_dir = Path("scratch/backtest_reports")
    report_dir.mkdir(parents=True, exist_ok=True)
    report_window = f"_{start_time_iso[11:19].replace(':', '')}_{end_time_iso[11:19].replace(':', '')}" if start_time_iso and end_time_iso else ""
    safe_run_id = ''.join(c for c in str(preflight['session_start'].get('session_id')) if c.isalnum() or c in '-_')
    run_suffix = f"_{safe_run_id}" if session_id else ''
    report_path = report_dir / f"{session_date}{run_suffix}{report_window}.json"
    report_path.write_text(json.dumps(replay_report, indent=2, default=str), encoding="utf-8")
    print(f"[BACKTEST REPORT] Auditable replay report: {report_path}")
    print(f"[BACKTEST SIGNAL OUTCOMES] {json.dumps(replay_report['outcome_counts'], sort_keys=True)}")
    for outcome in replay_report["signal_outcomes"]:
        print(f"  {outcome.get('timestamp')} | {outcome.get('direction')} | {outcome.get('event')} | {outcome.get('reason') or ''}")
    print(f"[BACKTEST OPTION MAPPING] {json.dumps(replay_report['option_chain_mapping'], sort_keys=True)}")
    print(f"[BACKTEST DROPPED EVENTS] {json.dumps(replay_report['dropped_events'], sort_keys=True)}")
    print(f"[BACKTEST FILL ASSUMPTIONS] {json.dumps(fill_assumptions, sort_keys=True)}")

    if trade_rows:
        df_trades = pd.DataFrame(trade_rows)
        print(df_trades.to_string(index=False))

        # Key Quantitative Metrics
        total_trades = len(df_trades)
        wins = df_trades[df_trades["net_pnl_inr"] > 0]
        losses = df_trades[df_trades["net_pnl_inr"] <= 0]
        win_count = len(wins)
        loss_count = len(losses)
        win_rate = (win_count / total_trades) * 100 if total_trades else 0
        gross_profit = wins["gross_pnl_inr"].sum() if not wins.empty else 0
        gross_loss = abs(losses["gross_pnl_inr"].sum()) if not losses.empty else 0
        net_pnl = df_trades["net_pnl_inr"].sum() if not df_trades.empty else 0
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")
        avg_win = wins["net_pnl_inr"].mean() if not wins.empty else 0
        avg_loss = losses["net_pnl_inr"].mean() if not losses.empty else 0

        print("\n" + "=" * 60)
        print("                 BACKTEST PERFORMANCE REPORT                ")
        print("=" * 60)
        print(f"Total Trades Taken:       {total_trades}")
        print(f"Winning Trades:           {win_count} ({win_rate:.1f}%)")
        print(f"Losing Trades:            {loss_count} ({100-win_rate:.1f}%)")
        print(f"Gross Profit:             Rs. {gross_profit:,.2f}")
        print(f"Gross Loss:               Rs. {gross_loss:,.2f}")
        print(f"Net Realized PnL:         Rs. {net_pnl:,.2f}")
        print(f"Profit Factor:            {profit_factor:.2f}")
        print(f"Average Win:              Rs. {avg_win:,.2f} (+{avg_win/30:.2f} pts)")
        print(f"Average Loss:             Rs. {avg_loss:,.2f} ({avg_loss/30:.2f} pts)")
        print("=" * 60)
    else:
        print("  - Zero trades were taken during this replay backtest.")

def discover_available_sessions(parquet_root: str = "data/market_data"):
    """Return recorded sessions that contain at least one Parquet file."""
    root = Path(parquet_root)
    candidates = {}
    for pattern in ("????-??-??/*.parquet", "parquet/date=????-??-??/*.parquet"):
        for parquet_file in root.glob(pattern):
            date_dir = parquet_file.parent.name
            session_date = date_dir.removeprefix("date=")
            try:
                datetime.strptime(session_date, "%Y-%m-%d")
            except ValueError:
                continue
            candidates.setdefault(session_date, set()).add(parquet_file)

    sessions = []
    for session_date in sorted(candidates):
        metadata_path = root / session_date / "session_metadata.json"
        metadata = {}
        if metadata_path.is_file():
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                metadata = {}
        sessions.append({
            "date": session_date,
            "files": len(candidates[session_date]),
            "ticks": metadata.get("total_ticks_recorded", metadata.get("ticks_written")),
            "status": metadata.get("status"),
        })
    return sessions


def expected_session_events(session_date: str, parquet_root: str = "data/market_data"):
    """Read original event count (not expanded quote rows) when metadata exists."""
    root = Path(parquet_root)
    metadata_paths = (
        root / session_date / "session_metadata.json",
        root / "parquet" / f"date={session_date}" / "session_metadata.json",
    )
    for metadata_path in metadata_paths:
        if not metadata_path.is_file():
            continue
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        count = metadata.get("events_written", metadata.get("records_written"))
        if isinstance(count, int) and count > 0:
            return count
    return None


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def build_session_time_bounds(session_date: str, start_time: str = None, end_time: str = None):
    """Convert CLI wall-clock times to validated IST ISO bounds for recorded recv_iso."""
    try:
        start = datetime.strptime(start_time, "%H:%M:%S") if start_time else None
        end = datetime.strptime(end_time, "%H:%M:%S") if end_time else None
    except ValueError as exc:
        raise ValueError("Replay times must use HH:MM:SS in IST") from exc
    if start and end and end <= start:
        raise ValueError("--end-time must be later than --start-time")
    return (
        f"{session_date}T{start_time}+05:30" if start_time else None,
        f"{session_date}T{end_time}+05:30" if end_time else None,
    )


def _prompt_choice(label, default, validator, input_fn=input):
    while True:
        raw = input_fn(f"{label} [{default}]: ").strip()
        value = raw or str(default)
        try:
            return validator(value)
        except (TypeError, ValueError):
            print("Please enter a valid value.")


def _positive_session_choice(value, maximum):
    choice = int(value)
    if not 1 <= choice <= maximum:
        raise ValueError
    return choice


def _nonnegative_speed(value):
    speed = float(value)
    if not math.isfinite(speed) or speed < 0:
        raise ValueError
    return speed


def _positive_lots(value):
    lots = int(value)
    if lots <= 0:
        raise ValueError
    return lots


def collect_interactive_options(sessions, speed=None, lots=None, input_fn=input):
    if not sessions:
        raise ValueError("No recorded Parquet sessions were found.")

    print("\nAvailable recorded sessions:")
    for index, session in enumerate(sessions, start=1):
        details = [session["date"]]
        if session.get("ticks") is not None:
            details.append(f'{session["ticks"]:,} ticks')
        if session.get("status"):
            details.append(str(session["status"]))
        print(f"  {index}. " + " | ".join(details))

    default_index = len(sessions)
    selected_index = _prompt_choice(
        f"Choose session number (1-{len(sessions)})",
        default_index,
        lambda value: _positive_session_choice(value, len(sessions)),
        input_fn,
    )
    selected_date = sessions[selected_index - 1]["date"]
    speed_value = _prompt_choice(
        "Replay speed (0 = fastest, 1 = real-time, 2 = 2x)",
        0.0 if speed is None else speed,
        _nonnegative_speed,
        input_fn,
    )
    lots_value = _prompt_choice(
        "Number of lots",
        1 if lots is None else lots,
        _positive_lots,
        input_fn,
    )
    return selected_date, speed_value, lots_value


def build_argument_parser():
    parser = argparse.ArgumentParser(
        description="Replay a recorded Parquet session through the paper-trading strategy.",
        epilog=(
            "Run with no options in a terminal for interactive prompts. "
            "Speed 0 is fastest; 1 is real-time; 2 is twice real-time."
        ),
    )
    parser.add_argument("--date", help="Session date (YYYY-MM-DD)")
    parser.add_argument("--session-id", help="Exact service run ID from --list-sessions; required when a date has multiple manifests")
    parser.add_argument("--list-sessions", action="store_true", help="List service runs for --date without starting replay")
    parser.add_argument("--start-time", help="Optional replay start time in IST (HH:MM:SS), for short-window validation")
    parser.add_argument("--end-time", help="Optional replay end time in IST (HH:MM:SS), for short-window validation")
    parser.add_argument("--speed", type=float, help="Replay speed multiplier (0=fastest, 1=real-time)")
    parser.add_argument("--lots", type=int, help="Number of lots (positive integer)")
    parser.add_argument("--latency-ms", type=float, default=100.0, help="Simulated order latency in milliseconds")
    parser.add_argument(
        "--market-impact-penalty-pct", type=float, default=0.005,
        help="Impact fraction applied when a market order exhausts displayed depth (default: 0.005)",
    )
    parser.add_argument("--data-root", default="data/market_data", help="Root folder containing recorded Parquet sessions")
    parser.add_argument("--interactive", action="store_true", help="Prompt for date, speed, and lots")
    parser.add_argument("--list-dates", action="store_true", help="List available recorded Parquet sessions and exit")
    return parser


def main(argv=None):
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    sessions = discover_available_sessions(args.data_root)
    if args.list_sessions:
        if not args.date:
            parser.error('--list-sessions requires --date')
        for run in list_recorded_runs(args.data_root, args.date):
            print(json.dumps(run))
        return 0

    if args.list_dates:
        if not sessions:
            print(f"No recorded Parquet sessions found under {args.data_root}.")
        else:
            for session in sessions:
                details = [session["date"]]
                if session.get("ticks") is not None:
                    details.append(f'{session["ticks"]:,} ticks')
                if session.get("status"):
                    details.append(str(session["status"]))
                print(" | ".join(details))
        return 0

    wants_prompt = args.interactive or (not any((args.date, args.start_time, args.end_time, args.speed is not None, args.lots is not None)) and sys.stdin.isatty())
    if wants_prompt:
        try:
            session_date, speed, lots = collect_interactive_options(
                sessions, speed=args.speed, lots=args.lots
            )
        except ValueError as exc:
            parser.error(str(exc))
    else:
        if not args.date:
            parser.error("provide --date, or run without options in an interactive terminal")
        session_date = args.date
        speed = 0.0 if args.speed is None else args.speed
        lots = 1 if args.lots is None else args.lots

    if not math.isfinite(speed) or speed < 0:
        parser.error("--speed must be a finite number greater than or equal to zero")
    if lots <= 0:
        parser.error("--lots must be a positive integer")
    if not math.isfinite(args.latency_ms) or args.latency_ms < 0:
        parser.error("--latency-ms must be a finite number greater than or equal to zero")
    if not math.isfinite(args.market_impact_penalty_pct) or args.market_impact_penalty_pct < 0:
        parser.error("--market-impact-penalty-pct must be a finite non-negative number")
    if session_date not in {session["date"] for session in sessions}:
        available = ", ".join(session["date"] for session in sessions) or "none"
        parser.error(f"no Parquet data found for {session_date}; available dates: {available}")

    try:
        start_time_iso, end_time_iso = build_session_time_bounds(
            session_date, args.start_time, args.end_time
        )
    except ValueError as exc:
        parser.error(str(exc))

    print(f"\nStarting backtest: date={session_date}, speed={speed}x, lots={lots}")
    try:
        asyncio.run(run_parquet_backtest(
            session_date=session_date,
            speed_multiplier=speed,
            lots=lots,
            parquet_root=args.data_root,
            start_time_iso=start_time_iso,
            end_time_iso=end_time_iso,
            latency_ms=args.latency_ms,
            market_impact_penalty_pct=args.market_impact_penalty_pct,
            session_id=args.session_id,
        ))
    except ReplayPreflightError as exc:
        parser.error(f"INCOMPLETE: replay preflight failed: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
