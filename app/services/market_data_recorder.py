import os
import sys
import json
import time
import gzip
import asyncio
import hashlib
import shutil
from datetime import datetime, timezone
from typing import Dict, Any, Optional

from app.utils.logger import CustomLogger
from app.utils.timezone import to_ist

class AsyncMarketDataRecorder:
    """
    Asynchronous, Non-Blocking Market Data Recorder.
    Operates as an independent sidecar tap on incoming WebSocket data streams.
    Persists raw lossless market data using compressed JSON Lines (.jsonl.gz).
    """
    def __init__(self, config: Dict[str, Any], user_id: str = "DEV0"):
        self.config = config or {}
        self.user_id = user_id
        self.logger = CustomLogger("RECORDER", debug_enabled=self.config.get("DEBUG_MODE", False))
        
        self.is_enabled = self.config.get("ENABLE_MARKET_DATA_RECORDER", True)
        self.output_root = self.config.get("RECORDER_OUTPUT_PATH", "data/market_data")
        self.buffer_size = self.config.get("RECORDER_BUFFER_SIZE", 10000)
        self.flush_interval_sec = self.config.get("RECORDER_FLUSH_INTERVAL_SEC", 1.0)
        self.flush_batch_size = self.config.get("RECORDER_FLUSH_BATCH_SIZE", 500)
        self.min_disk_free_gb = self.config.get("RECORDER_MIN_DISK_FREE_GB", 2.0)
        
        self._queue: Optional[asyncio.Queue] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._is_running = False
        
        # Session State & Metrics
        self.session_date = datetime.now().strftime("%Y-%m-%d")
        self.session_dir = os.path.join(self.output_root, self.session_date)
        self.stream_file_path = os.path.join(self.session_dir, "session_stream.jsonl.gz")
        self.metadata_file_path = os.path.join(self.session_dir, "session_metadata.json")
        
        self.start_time_iso = None
        self.end_time_iso = None
        self.total_events_recorded = 0
        self.dropped_events_count = 0
        self.seq_counter = 0
        
        self._file_handle = None

    def start(self, loop: asyncio.AbstractEventLoop):
        """Initialize worker queue and start async flusher task on main event loop."""
        if not self.is_enabled:
            self.logger.info("Market Data Recorder is DISABLED via config.")
            return

        try:
            os.makedirs(self.session_dir, exist_ok=True)
            self._queue = asyncio.Queue(maxsize=self.buffer_size)
            self._is_running = True
            self.start_time_iso = datetime.now().isoformat()
            
            # Setup Gzip Streaming Writer
            self._file_handle = gzip.open(self.stream_file_path, "ab", compresslevel=3)
            
            # Start Background Writer Task
            self._worker_task = loop.create_task(self._flusher_loop())
            self.logger.mandatory(f"🟢 [RECORDER] Started recording for session {self.session_date} -> {self.stream_file_path}")
        except Exception as e:
            self.logger.exception("Failed to start Market Data Recorder")
            self.is_enabled = False

    def enqueue(self, raw_payload: Dict[str, Any]):
        """
        Non-blocking enqueue called from WebSocket on_message callback thread/loop.
        Guarantees ZERO latency delay on the critical trading path.
        """
        if not self.is_enabled or not self._is_running or not self._queue:
            return
            
        try:
            now_ns = time.time_ns()
            now_dt = datetime.fromtimestamp(now_ns / 1e9, tz=timezone.utc)
            
            self.seq_counter += 1
            record = {
                "recv_ts": now_ns,
                "recv_iso": to_ist(now_dt).isoformat(),
                "seq_id": self.seq_counter,
                "event_type": "MARKET_DATA",
                "raw_payload": raw_payload
            }
            
            # Non-blocking enqueue
            self._queue.put_nowait(record)
        except asyncio.QueueFull:
            self.dropped_events_count += 1
            if self.dropped_events_count % 100 == 1:
                self.logger.warning(f"⚠️ [RECORDER] Queue full! Dropped {self.dropped_events_count} records so far (Trading path unaffected).")
        except Exception as e:
            pass # Isolated: failures NEVER crash live trading

    async def _flusher_loop(self):
        """Background worker loop draining memory queue and writing compressed batches to disk."""
        batch = []
        last_flush_time = time.time()
        
        while self._is_running:
            try:
                # Disk Space Check
                if not self._check_disk_space():
                    self.logger.error("🚫 [RECORDER] Disk space low (< 2 GB)! Auto-pausing recorder.")
                    self.is_enabled = False
                    break
                    
                # Collect batch items up to timeout
                try:
                    record = await asyncio.wait_for(self._queue.get(), timeout=0.5)
                    batch.append(record)
                    self._queue.task_done()
                except asyncio.TimeoutError:
                    pass

                now = time.time()
                time_since_flush = now - last_flush_time
                
                if len(batch) >= self.flush_batch_size or (batch and time_since_flush >= self.flush_interval_sec):
                    self._write_batch(batch)
                    self.total_events_recorded += len(batch)
                    batch.clear()
                    last_flush_time = now
                    
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.exception("Error in recorder flusher loop")
                await asyncio.sleep(1.0)
                
        # Final flush on stop
        if batch:
            self._write_batch(batch)
            self.total_events_recorded += len(batch)
            batch.clear()

    def _write_batch(self, batch: list):
        """Write compressed JSON lines batch to disk as a self-contained gzip block."""
        if not batch:
            return
        try:
            lines = [json.dumps(r) + "\n" for r in batch]
            raw_bytes = "".join(lines).encode("utf-8")
            
            with open(self.stream_file_path, "ab") as f_out:
                with gzip.GzipFile(fileobj=f_out, mode="wb", compresslevel=3) as gz:
                    gz.write(raw_bytes)
        except Exception as e:
            self.logger.exception("Error writing batch to stream file")

    def _check_disk_space(self) -> bool:
        """Check available disk space."""
        try:
            stat = shutil.disk_usage(self.output_root)
            free_gb = stat.free / (1024 ** 3)
            return free_gb >= self.min_disk_free_gb
        except Exception:
            return True

    def stop(self):
        """Gracefully stop recorder, close file streams, and write session audit metadata."""
        if not self._is_running:
            return
            
        self.logger.info("Stopping Market Data Recorder...")
        self._is_running = False
        self.end_time_iso = datetime.now().isoformat()
        
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            # Suppress cancelled exception if task has not completed
            try:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    loop.create_task(self._worker_task)
            except Exception:
                pass

        try:
            if self._file_handle and not self._file_handle.closed:
                self._file_handle.close()
        except Exception as e:
            self.logger.exception("Error closing recorder stream writer")

        # Write Session Metadata Audit File
        self._write_metadata_file()
        self.logger.mandatory(f"✅ [RECORDER] Recording session finalized. Total Events: {self.total_events_recorded:,} | Dropped: {self.dropped_events_count}")

    def _write_metadata_file(self):
        """Generate session audit metadata file with checksums and counts."""
        try:
            file_size = os.path.getsize(self.stream_file_path) if os.path.exists(self.stream_file_path) else 0
            
            # Calculate SHA256 checksum if file is present
            checksum = "N/A"
            if os.path.exists(self.stream_file_path):
                hasher = hashlib.sha256()
                with open(self.stream_file_path, "rb") as f:
                    while chunk := f.read(65536):
                        hasher.update(chunk)
                checksum = hasher.hexdigest()

            metadata = {
                "session_date": self.session_date,
                "start_time": self.start_time_iso,
                "end_time": self.end_time_iso,
                "total_events_recorded": self.total_events_recorded,
                "dropped_events_count": self.dropped_events_count,
                "stream_file": os.path.basename(self.stream_file_path),
                "file_size_bytes": file_size,
                "checksum_sha256": checksum,
                "status": "COMPLETED_CLEAN" if self.dropped_events_count == 0 else "COMPLETED_WITH_DROPS"
            }
            
            with open(self.metadata_file_path, "w", encoding="utf-8") as f:
                json.dump(metadata, f, indent=2)
        except Exception as e:
            self.logger.exception("Failed to write session metadata file")
