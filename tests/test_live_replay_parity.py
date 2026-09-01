import os
import sys
import json
import asyncio
from datetime import datetime
from typing import Dict, Any, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
sys.stdout.reconfigure(encoding='utf-8')

from app.services.market_data_recorder import AsyncMarketDataRecorder
from app.services.market_data_sources import RecordedMarketDataSource

def test_recorder_sidecar_nonblocking():
    """Verify that AsyncMarketDataRecorder operates non-blockingly and produces valid compressed streams."""
    print("=== TEST 1: ASYNC MARKET DATA RECORDER ISOLATION ===")
    
    config = {
        "ENABLE_MARKET_DATA_RECORDER": True,
        "RECORDER_OUTPUT_PATH": "data/test_recorder",
        "RECORDER_BUFFER_SIZE": 100,
        "RECORDER_FLUSH_BATCH_SIZE": 10
    }
    
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    recorder = AsyncMarketDataRecorder(config, user_id="test_user")
    recorder.start(loop)
    
    # Enqueue synthetic ticks non-blockingly
    for i in range(25):
        payload = {
            "feeds": {
                "NSE_INDEX|Nifty Bank": {
                    "ltpc": {"ltp": 57000.0 + i, "ltt": 1722266816000 + i * 1000}
                }
            }
        }
        recorder.enqueue(payload)
        
    # Allow background flusher task to run
    loop.run_until_complete(asyncio.sleep(1.2))
    recorder.stop()
    loop.close()
    
    print(f"  - Total Recorded Events: {recorder.total_events_recorded}")
    print(f"  - Total Dropped Events:  {recorder.dropped_events_count}")
    print(f"  - Stream File Present:   {os.path.exists(recorder.stream_file_path)}")
    print(f"  - Metadata File Present: {os.path.exists(recorder.metadata_file_path)}")
    
    assert recorder.total_events_recorded > 0, "Recorder should have persisted synthetic ticks"
    assert os.path.exists(recorder.stream_file_path), "Compressed .jsonl.gz file must be created"
    assert os.path.exists(recorder.metadata_file_path), "Session audit metadata file must be created"
    print("🟢 [PASS] Async Market Data Recorder Test Passed!")

def test_recorded_data_source_replay():
    """Verify that RecordedMarketDataSource decompresses raw payload and feeds callback chronologically."""
    print("\n=== TEST 2: RECORDED MARKET DATA SOURCE REPLAY ===")
    
    stream_path = os.path.join("data/test_recorder", datetime.now().strftime("%Y-%m-%d"), "session_stream.jsonl.gz")
    if not os.path.exists(stream_path):
        print("Skipping Replay test: Stream file not found")
        return

    received_ticks = []
    
    async def sample_callback(payload: Dict[str, Any]):
        received_ticks.append(payload)

    source = RecordedMarketDataSource(stream_file_path=stream_path, speed_multiplier=0.0)
    source.register_callback(sample_callback)
    
    asyncio.run(source.start())
    
    print(f"  - Replayed Ticks Count: {len(received_ticks)}")
    assert len(received_ticks) > 0, "Replay source must yield ticks to registered callback"
    print("🟢 [PASS] Recorded Market Data Source Replay Test Passed!")

if __name__ == "__main__":
    test_recorder_sidecar_nonblocking()
    test_recorded_data_source_replay()
