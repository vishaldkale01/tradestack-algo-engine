import asyncio
import json
from datetime import datetime, timedelta
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from scripts.run_session_backtest import preflight_replay_session, ReplayPreflightError, list_recorded_runs
from app.services.parquet_recorder import DuckDBParquetDataSource


def write_run(root, run_id, hour, minute, brokerage=20):
    folder = root / '2026-10-05'
    folder.mkdir(exist_ok=True)
    start = datetime.fromisoformat(f'2026-10-05T{hour:02}:{minute:02}:00+05:30')
    stop = start + timedelta(minutes=5)
    tick = start + timedelta(seconds=10)
    filename = f'session_data_{run_id}.parquet'
    pq.write_table(pa.table({'seq_id': [1], 'recv_ts': [int(tick.timestamp()*1e9)],
        'recv_iso': [tick.isoformat()], 'raw_payload_json': [json.dumps({'feeds': {}, 'run': run_id})],
        'instrument_key': ['NSE_INDEX|Nifty Bank']}), folder / filename)
    (folder / f'session_metadata_{run_id}.json').write_text(json.dumps({
        'start_time': start.isoformat(), 'end_time': stop.isoformat(), 'parquet_file': filename,
        'events_received': 1, 'events_written': 1, 'events_dropped': 0, 'ticks_written': 1,
        'write_failures': 0, 'is_valid_session': True, 'status': 'COMPLETED_CLEAN'}))
    contracts = [{'contract_key': f'NSE_FO|{run_id}{side}', 'label': f'26000_{side}',
                  'strike': 26000, 'option_type': side, 'expiry': '2026-10-27', 'delta': 0.5}
                 for side in ('CE', 'PE')]
    events = [
        {'event': 'session_start', 'timestamp': start.isoformat(), 'session_date': '2026-10-05'},
        {'event': 'effective_config_snapshot', 'timestamp': start.isoformat(), 'effective_config': {'run': run_id}},
        {'event': 'option_chain_snapshot', 'timestamp': start.isoformat(), 'refreshed_at': start.isoformat(),
         'status': 'SUCCESS', 'contracts': contracts},
        {'event': 'fee_schedule_snapshot', 'timestamp': start.isoformat(), 'schedule': {'brokerage': brokerage}},
        {'event': 'session_stop', 'timestamp': stop.isoformat()}]
    path = folder / f'session_manifest_{run_id}.jsonl'
    path.write_text(''.join(json.dumps({**e, 'session_id': run_id})+'\n' for e in events))
    return path


def test_restart_selection_replays_only_matching_file_and_context(tmp_path):
    write_run(tmp_path, 'first', 9, 0)
    write_run(tmp_path, 'second', 9, 6, 30)
    with pytest.raises(ReplayPreflightError, match='multiple service runs'):
        preflight_replay_session(str(tmp_path), '2026-10-05')
    result = preflight_replay_session(str(tmp_path), '2026-10-05', 'second')
    assert result['config_snapshots'][0]['effective_config'] == {'run': 'second'}
    assert result['chain_snapshots'][0]['contracts'][0]['contract_key'] == 'NSE_FO|secondCE'
    fees = next(e for e in result['manifest_events'] if e['event'] == 'fee_schedule_snapshot')
    assert fees['schedule']['brokerage'] == 30
    assert result['parquet_rows'] == 1
    inventory = list_recorded_runs(str(tmp_path), '2026-10-05')
    assert len(inventory) == 2
    assert inventory[1]['gap_before_seconds'] == 60
    fed = []
    async def run():
        source = DuckDBParquetDataSource(parquet_file_path=result['parquet_files'][0], speed_multiplier=0)
        async def callback(event):
            fed.append(event['run'])
        source.register_callback(callback)
        await source.start()
    asyncio.run(run())
    assert fed == ['second']


def test_finalized_unclosed_old_manifest_does_not_poison_later_closed_run(tmp_path):
    first_path = write_run(tmp_path, 'first', 9, 0)
    first_events = [json.loads(line) for line in first_path.read_text().splitlines()]
    first_path.write_text(''.join(json.dumps(event) + '\n' for event in first_events[:-1]))
    write_run(tmp_path, 'second', 9, 6)

    result = preflight_replay_session(str(tmp_path), '2026-10-05', 'second')

    assert result['session_start']['session_id'] == 'second'
    inventory = list_recorded_runs(str(tmp_path), '2026-10-05')
    assert inventory[0]['status'] == 'INCOMPLETE_OR_RUNNING'


@pytest.mark.parametrize('issue', ['overlap', 'missing_stop', 'wrong_rows', 'mixed_identity'])
def test_restart_preflight_rejects_ambiguous_or_incomplete_data(tmp_path, issue):
    write_run(tmp_path, 'first', 9, 0)
    path = write_run(tmp_path, 'second', 9, 3 if issue == 'overlap' else 6)
    events = [json.loads(line) for line in path.read_text().splitlines()]
    if issue == 'missing_stop':
        events = events[:-1]
    if issue == 'mixed_identity':
        events[1]['session_id'] = 'first'
    path.write_text(''.join(json.dumps(e)+'\n' for e in events))
    if issue == 'wrong_rows':
        meta = tmp_path / '2026-10-05' / 'session_metadata_second.json'
        data = json.loads(meta.read_text()); data['ticks_written'] = 2
        meta.write_text(json.dumps(data))
    with pytest.raises(ReplayPreflightError):
        preflight_replay_session(str(tmp_path), '2026-10-05', 'second')
