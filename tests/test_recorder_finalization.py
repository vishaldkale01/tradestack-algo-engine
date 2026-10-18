import asyncio
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock
import pyarrow.parquet as pq
from app.services.parquet_recorder import DuckDBParquetRecorder


def make(tmp_path):
    return DuckDBParquetRecorder({'ENABLE_MARKET_DATA_RECORDER': True,
        'RECORDER_OUTPUT_PATH': str(tmp_path), 'RECORDER_SINK_REDIS_STREAM': False,
        'RECORDER_MIN_DISK_FREE_GB': 0, 'RECORDER_FLUSH_BATCH_SIZE': 1})


def test_close_waits_for_in_progress_write_and_preserves_footer(tmp_path):
    async def run():
        recorder = make(tmp_path)
        original = recorder._process_batch
        written, release = asyncio.Event(), asyncio.Event()
        async def slow(batch):
            result = await original(batch)
            written.set()
            await release.wait()
            return result
        recorder._process_batch = slow
        recorder.start(asyncio.get_running_loop())
        recorder.enqueue({'feeds': {'NSE_INDEX|Nifty Bank': {'ltpc': {'ltp': 55000}}}})
        await written.wait()
        closing = asyncio.create_task(recorder.aclose())
        await asyncio.sleep(0)
        assert not closing.done()
        release.set()
        await closing
        assert recorder._worker_task.done() and recorder._supervisor_task.done()
        assert recorder.events_written == recorder.events_received == 1
        assert pq.read_table(recorder.parquet_file_path).num_rows == 1
        assert Path(recorder.parquet_file_path).read_bytes()[-4:] == b'PAR1'
        assert recorder.get_health_status()['accounting_invariant_valid']
        await recorder.aclose()  # idempotent
    asyncio.run(asyncio.wait_for(run(), 30))


def test_immediate_close_drains_queue_and_existing_file_is_preserved(tmp_path):
    async def run():
        recorder = make(tmp_path)
        recorder.start(asyncio.get_running_loop())
        for i in range(3):
            recorder.enqueue({'feeds': {'NSE_INDEX|Nifty Bank': {'ltpc': {'ltp': 55000+i}}}})
        await recorder.aclose()
        path = Path(recorder.parquet_file_path)
        before = path.read_bytes()
        assert pq.read_table(path).num_rows == 3
        other = make(tmp_path)
        other.start(asyncio.get_running_loop())
        assert path.read_bytes() == before
        assert other.is_valid_session and other._is_running
        assert other.parquet_file_path != str(path)
        other.enqueue({'feeds': {'NSE_INDEX|Nifty Bank': {'ltpc': {'ltp': 55100}}}})
        await other.aclose()
        assert pq.read_table(other.parquet_file_path).num_rows == 1
        assert other.metadata_file_path != recorder.metadata_file_path
        from app.services.parquet_recorder import DuckDBParquetDataSource
        source = DuckDBParquetDataSource(date=recorder.session_date, parquet_root=str(tmp_path))
        assert len(source._resolve_parquet_paths()) == 2
    asyncio.run(asyncio.wait_for(run(), 30))


def test_scheduled_finalize_and_rollover(tmp_path):
    r = make(tmp_path)
    r.session_date = '2026-09-30'
    r._finalize_at = '17:05'
    assert not r.should_finalize(datetime(2026,9,30,17,4))
    assert r.should_finalize(datetime(2026,9,30,17,5))
    assert r.should_finalize(datetime(2026,10,1,9))


def test_write_failure_is_accounted_as_data_loss(tmp_path):
    async def run():
        r = make(tmp_path)
        r._process_batch = AsyncMock(return_value=False)
        r.start(asyncio.get_running_loop())
        r.enqueue({'feeds': {'NSE_INDEX|Nifty Bank': {'ltpc': {'ltp': 55000}}}})
        for _ in range(100):
            if r.events_dropped:
                break
            await asyncio.sleep(.005)
        await r.aclose()
        assert r.events_dropped == 1 and not r.is_valid_session
        assert r.get_health_status()['accounting_invariant_valid']
    asyncio.run(asyncio.wait_for(run(), 30))
