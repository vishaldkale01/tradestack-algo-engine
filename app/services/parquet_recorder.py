import os
import sys
import json
import time
import gzip
import hashlib
import asyncio
import shutil
import uuid
from enum import Enum
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Callable, Awaitable
import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.utils.logger import CustomLogger
from app.utils.timezone import to_ist
from app.services.market_data_sources import IMarketDataSource
from app.services.redis_stream_manager import redis_stream_manager
from app.services.parquet_market_data_writer import ParquetMarketDataWriter, TICK_SCHEMA

class RecordingState(Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    RECOVERY_ATTEMPT = "RECOVERY_ATTEMPT"
    FAILED = "FAILED"
    RECORDING_INVALID = "RECORDING_INVALID"

class DuckDBParquetRecorder:
    """
    High-Performance Decoupled Async Market Data Recorder powered by DuckDB / PyArrow
    Columnar Storage and State Machine Health Monitoring.
    
    Architecture & Isolation:
      1. Operates strictly as a non-blocking asynchronous sidecar tap (<1ms).
      2. Live trading pipeline NEVER waits for recorder I/O, DuckDB operations, or flusher recovery.
      3. State machine tracks HEALTHY -> DEGRADED -> RECOVERY_ATTEMPT -> RECORDING_INVALID.
      4. Session data loss triggers terminal RECORDING_INVALID state and CRITICAL system log alert.
      5. Strictly maintains accounting invariant: events_received == events_written + events_dropped + events_pending.
    """
    def __init__(self, config: Optional[Dict[str, Any]] = None, user_id: str = "DEV0"):
        self.config = config or {}
        self.user_id = user_id
        self.logger = CustomLogger("DUCKDB_RECORDER", debug_enabled=self.config.get("DEBUG_MODE", False))
        
        self.is_enabled = self.config.get("ENABLE_MARKET_DATA_RECORDER", True)
        self.output_root = self.config.get("RECORDER_OUTPUT_PATH", "data/market_data")
        self.buffer_size = int(self.config.get("RECORDER_BUFFER_SIZE", 50000))
        self.flush_interval_sec = float(self.config.get("RECORDER_FLUSH_INTERVAL_SEC", 0.5))
        self.flush_batch_size = int(self.config.get("RECORDER_FLUSH_BATCH_SIZE", 1000))
        self.min_disk_free_gb = float(self.config.get("RECORDER_MIN_DISK_FREE_GB", 2.0))
        self.max_recovery_attempts = int(self.config.get("RECORDER_MAX_RECOVERY_ATTEMPTS", 3))
        
        # Redis Stream Settings
        self.sink_redis = self.config.get("RECORDER_SINK_REDIS_STREAM", False)
        base_stream_key = self.config.get("REDIS_STREAM_KEY", "stream:market_data")
        self._redis_error_count = 0
        self._redis_circuit_open = False
        
        self._queue: Optional[asyncio.Queue] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._supervisor_task: Optional[asyncio.Task] = None
        self._is_running = False
        self._in_flight_count = 0
        self._close_lock = asyncio.Lock()
        self._finalize_at = self.config.get("RECORDER_FINALIZE_AT")
        
        # Session State & Paths
        self.session_date = datetime.now().strftime("%Y-%m-%d")
        self.redis_stream_key = f"{base_stream_key}:{self.session_date}" if ":" not in base_stream_key.split("/")[-1] else base_stream_key
        
        self.session_dir = os.path.join(self.output_root, self.session_date)
        self.parquet_file_path = os.path.join(self.session_dir, "session_data.parquet")
        self.metadata_file_path = os.path.join(self.session_dir, "session_metadata.json")
        
        self.start_time_iso = None
        self.end_time_iso = None
        
        # Explicit Accounting Metrics (Events vs Ticks)
        self.events_received = 0
        self.events_written = 0
        self.events_dropped = 0
        self.ticks_written = 0
        
        self.write_failures = 0
        self.restart_count = 0
        self.seq_counter = 0
        
        self.last_received_tick_timestamp: Optional[str] = None
        self.last_successful_write_timestamp: Optional[str] = None
        
        # State Machine Tracking
        self.recording_status = RecordingState.HEALTHY.value
        self.is_valid_session = True
        
        # In-Memory DuckDB & Incremental Parquet Writer
        self.duck_conn = duckdb.connect(":memory:")
        self._parquet_writer: Optional[pq.ParquetWriter] = None
        self._init_duckdb_schema()

    # Backward Compatibility Aliases
    @property
    def records_received(self) -> int:
        return self.events_received

    @property
    def records_written(self) -> int:
        return self.events_written

    @property
    def records_dropped(self) -> int:
        return self.events_dropped

    @property
    def total_events_recorded(self) -> int:
        return self.events_received

    @property
    def dropped_events_count(self) -> int:
        return self.events_dropped

    @property
    def total_ticks_recorded(self) -> int:
        return self.ticks_written

    @property
    def total_parquet_rows(self) -> int:
        return self.ticks_written

    def _init_duckdb_schema(self) -> None:
        """Create in-memory DuckDB table schema for normalized tick buffering."""
        self.duck_conn.execute("""
            CREATE TABLE IF NOT EXISTS ticks (
                seq_id BIGINT,
                recv_ts BIGINT,
                recv_iso VARCHAR,
                session_date VARCHAR,
                instrument_key VARCHAR,
                symbol VARCHAR,
                segment VARCHAR,
                ltp DOUBLE,
                ltt BIGINT,
                ltq BIGINT,
                volume BIGINT,
                oi BIGINT,
                close DOUBLE,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                best_bid_price DOUBLE,
                best_bid_qty BIGINT,
                best_ask_price DOUBLE,
                best_ask_qty BIGINT,
                total_buy_qty BIGINT,
                total_sell_qty BIGINT,
                depth_json VARCHAR,
                raw_payload_json VARCHAR
            );
        """)

    def get_health_status(self) -> Dict[str, Any]:
        """
        Exposes real-time recorder health metrics and explicit accounting state.
        Event Accounting Invariant: events_received == events_written + events_dropped + events_pending
        """
        events_pending = (self._queue.qsize() if self._queue else 0) + self._in_flight_count
        worker_alive = self._worker_task is not None and not self._worker_task.done()
        
        # Verify event accounting invariant
        invariant_diff = self.events_received - (self.events_written + self.events_dropped + events_pending)
        
        return {
            "recording_status": self.recording_status,
            "is_valid_session": self.is_valid_session,
            "worker_alive": worker_alive,
            "queue_size": events_pending,
            "events_received": self.events_received,
            "events_written": self.events_written,
            "events_dropped": self.events_dropped,
            "events_pending": events_pending,
            "ticks_written": self.ticks_written,
            "write_failures": self.write_failures,
            "restart_count": self.restart_count,
            "last_received_tick_timestamp": self.last_received_tick_timestamp,
            "last_successful_write_timestamp": self.last_successful_write_timestamp,
            "accounting_invariant_valid": (invariant_diff == 0),
            "invariant_diff": invariant_diff,
            # Backward-compatibility key mappings
            "records_received": self.events_received,
            "records_written": self.events_written,
            "records_dropped": self.events_dropped,
            "records_pending": events_pending
        }

    def _set_state(self, new_state: RecordingState, reason: str = "") -> None:
        """
        Transitions state machine cleanly and logs alerts if state degrades or fails.
        TERMINAL INVARIANT: Once entered, RECORDING_INVALID can NEVER revert to valid.
        """
        if self.recording_status == RecordingState.RECORDING_INVALID.value:
            return
            
        old_state = self.recording_status
        self.recording_status = new_state.value
        
        if new_state in (RecordingState.FAILED, RecordingState.RECORDING_INVALID):
            self.is_valid_session = False
            self.logger.error(
                f"🚨 [RECORDER_CRITICAL_ALERT] Transitioned from {old_state} to {new_state.value}! "
                f"Reason: {reason} | Events Dropped: {self.events_dropped} | Session marked INVALID."
            )
        elif new_state == RecordingState.DEGRADED:
            self.logger.warning(
                f"⚠️ [RECORDER_DEGRADED] Transitioned from {old_state} to DEGRADED. Reason: {reason}"
            )
        elif new_state == RecordingState.RECOVERY_ATTEMPT:
            self.logger.warning(
                f"🔄 [RECORDER_RECOVERY] Attempting worker recovery ({self.restart_count}/{self.max_recovery_attempts}). Reason: {reason}"
            )
        elif new_state == RecordingState.HEALTHY and old_state != RecordingState.HEALTHY.value:
            # Revert to HEALTHY allowed ONLY if session is still valid (zero events dropped)
            if self.is_valid_session and self.events_dropped == 0:
                self.logger.mandatory(f"🟢 [RECORDER_HEALTHY] Recovered back to HEALTHY state.")
            else:
                self.recording_status = RecordingState.RECORDING_INVALID.value

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        """Initialize worker queue, incremental Parquet writer, and flusher supervisor."""
        if not self.is_enabled:
            self.logger.info("DuckDB Parquet Recorder is DISABLED via config.")
            return

        if self._is_running:
            return
        try:
            os.makedirs(self.session_dir, exist_ok=True)
            # Exclusive reservation also protects simultaneous recorder starts.
            while True:
                try:
                    descriptor = os.open(self.parquet_file_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.close(descriptor)
                    break
                except FileExistsError:
                    segment = uuid.uuid4().hex
                    self.parquet_file_path = os.path.join(self.session_dir, f"session_data_{segment}.parquet")
                    self.metadata_file_path = os.path.join(self.session_dir, f"session_metadata_{segment}.json")
            self._queue = asyncio.Queue(maxsize=self.buffer_size)
            self._is_running = True
            self.start_time_iso = datetime.now().isoformat()
            
            # Initialize Parquet file writer immediately on start
            if self._parquet_writer is None:
                self._parquet_writer = pq.ParquetWriter(
                    self.parquet_file_path,
                    schema=TICK_SCHEMA,
                    compression="SNAPPY"
                )

            # Start Redis connection if enabled
            if self.sink_redis:
                try:
                    loop.create_task(redis_stream_manager.connect())
                except Exception as e:
                    self.logger.warning(f"Redis Stream connection deferred: {e}")

            # Launch background worker and supervisor
            self._worker_task = loop.create_task(self._flusher_loop())
            self._supervisor_task = loop.create_task(self._supervisor_loop())
            
            self._set_state(RecordingState.HEALTHY)
            self.logger.mandatory(
                f"🟢 [DUCKDB_RECORDER] Started decoupled recording for session {self.session_date} -> {self.parquet_file_path}"
            )
        except Exception as e:
            self._is_running = False
            if self._parquet_writer is not None:
                self._parquet_writer.close()
                self._parquet_writer = None
            self.logger.exception("Failed to start DuckDB Parquet Recorder")
            self._set_state(RecordingState.RECORDING_INVALID, f"Startup failure: {e}")

    def enqueue(self, raw_payload: Dict[str, Any]) -> None:
        """
        Ultra-low latency non-blocking enqueue (<1ms) called on WebSocket callback.
        Guarantees zero blocking on the critical live trading execution path.
        """
        if not self.is_enabled or not self._is_running:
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
            
            self.events_received += 1
            self.last_received_tick_timestamp = record["recv_iso"]
            
            # If session is invalid / failed, discard record directly without queuing
            if self.recording_status == RecordingState.RECORDING_INVALID.value:
                self.events_dropped += 1
                return

            if not self._queue:
                self.events_dropped += 1
                return

            try:
                self._queue.put_nowait(record)
                
                # Check queue size threshold for degradation warning (50%+ capacity)
                if self._queue.qsize() >= self.buffer_size * 0.5 and self.recording_status == RecordingState.HEALTHY.value:
                    self._set_state(RecordingState.DEGRADED, f"Queue capacity reached 50%+ ({self._queue.qsize()}/{self.buffer_size})")
            except asyncio.QueueFull:
                self.events_dropped += 1
                self.write_failures += 1
                self._set_state(RecordingState.RECORDING_INVALID, f"Queue Full (Capacity={self.buffer_size}) - Data Loss Occurred")
        except Exception:
            pass  # Failures MUST NEVER crash or delay live execution

    async def _flusher_loop(self) -> None:
        """Background worker loop consuming from queue and appending incrementally to Parquet & Redis."""
        if not hasattr(self, "_in_flight_batch"):
            self._in_flight_batch: List[Dict[str, Any]] = []
        last_flush_time = time.time()

        try:
            while self._is_running:
                try:
                    if not self._check_disk_space():
                        self.logger.error("🚫 [RECORDER] Disk space low (< 2 GB)! Auto-pausing recorder.")
                        self._set_state(RecordingState.RECORDING_INVALID, "Low disk space (<2GB)")
                        break

                    try:
                        record = await asyncio.wait_for(self._queue.get(), timeout=0.1)
                        self._in_flight_batch.append(record)
                        self._in_flight_count = len(self._in_flight_batch)
                        self._queue.task_done()
                    except asyncio.TimeoutError:
                        pass

                    now = time.time()
                    time_since_flush = now - last_flush_time

                    if len(self._in_flight_batch) >= self.flush_batch_size or (self._in_flight_batch and time_since_flush >= self.flush_interval_sec):
                        batch_to_write = list(self._in_flight_batch)
                        self._in_flight_batch.clear()
                        self._in_flight_count = 0
                        
                        success = await self._process_batch(batch_to_write)
                        if success:
                            self.events_written += len(batch_to_write)
                            self.last_successful_write_timestamp = datetime.now().isoformat()
                            if self.recording_status == RecordingState.DEGRADED.value and self._queue.qsize() < self.buffer_size * 0.2:
                                self._set_state(RecordingState.HEALTHY, "Queue drained cleanly")
                        else:
                            self.events_dropped += len(batch_to_write)
                            self.write_failures += 1
                            self._set_state(RecordingState.RECORDING_INVALID, "Batch write failed; data loss")
                            
                        last_flush_time = now

                except asyncio.CancelledError:
                    break
                except Exception as e:
                    self.write_failures += 1
                    if self._is_running:
                        self.logger.exception(f"Error in DuckDB Parquet Recorder flusher loop: {e}")
                        self._set_state(RecordingState.DEGRADED, f"Worker loop exception: {e}")
                    await asyncio.sleep(0.1)
        finally:
            pass

    async def _supervisor_loop(self) -> None:
        """Watchdog task monitoring worker thread health and executing bounded recovery attempts."""
        while self._is_running:
            try:
                await asyncio.sleep(1.0)
                if not self._is_running:
                    break

                if self.should_finalize(to_ist(datetime.now(timezone.utc))):
                    await self.aclose()
                    return

                worker_dead = self._worker_task is None or self._worker_task.done()
                has_active_ticks = (self.last_received_tick_timestamp is not None)
                
                # Check for "WebSocket receiving ticks AND recorder worker dead"
                if worker_dead and has_active_ticks and self.recording_status != RecordingState.RECORDING_INVALID.value:
                    self.logger.error(
                        f"🚨 [SUPERVISOR_ALERT] WebSocket receiving ticks BUT recorder worker is DEAD! "
                        f"Attempting recovery ({self.restart_count + 1}/{self.max_recovery_attempts})..."
                    )
                    
                    if self.restart_count < self.max_recovery_attempts:
                        self.restart_count += 1
                        self._set_state(RecordingState.RECOVERY_ATTEMPT, f"Worker dead - restart attempt {self.restart_count}")
                        
                        # Re-launch flusher task
                        loop = asyncio.get_running_loop()
                        self._worker_task = loop.create_task(self._flusher_loop())
                    else:
                        self._set_state(
                            RecordingState.RECORDING_INVALID,
                            f"Max recovery attempts ({self.max_recovery_attempts}) exhausted! Recording terminated."
                        )

            except asyncio.CancelledError:
                break
            except Exception as e:
                if self._is_running:
                    self.logger.error(f"Error in recorder supervisor loop: {e}")

    async def _process_batch(self, batch: List[Dict[str, Any]]) -> bool:
        """Extract normalized tick rows, append incrementally to Parquet file, and publish to Redis Stream."""
        if not batch:
            return True

        try:
            # 1. Extract normalized tick rows and append to local Parquet file FIRST (Primary Storage)
            rows = []
            for record in batch:
                rows.extend(ParquetMarketDataWriter.extract_normalized_ticks(record, self.session_date))
                
            if rows:
                df_batch = pd.DataFrame(rows)
                
                # Convert DataFrame to PyArrow Table with fixed TICK_SCHEMA
                arrow_table = pa.Table.from_pandas(df_batch, schema=TICK_SCHEMA, preserve_index=False)
                
                if self._parquet_writer is None:
                    self._parquet_writer = pq.ParquetWriter(
                        self.parquet_file_path,
                        schema=TICK_SCHEMA,
                        compression="SNAPPY"
                    )
                self._parquet_writer.write_table(arrow_table)
                self.ticks_written += len(rows)

            # 2. Publish to Redis Stream in background (Secondary Streaming Sink)
            if self.sink_redis and not self._redis_circuit_open:
                try:
                    await asyncio.wait_for(
                        redis_stream_manager.publish_batch(
                            stream_key=self.redis_stream_key,
                            records=batch,
                            maxlen=200000
                        ),
                        timeout=0.05
                    )
                    self._redis_error_count = 0
                except Exception as e:
                    self._redis_error_count += 1
                    if self._redis_error_count >= 3:
                        self._redis_circuit_open = True
                        self.logger.warning(f"Redis stream publishing disabled (circuit breaker open): {e}. Parquet recording unaffected.")
                    else:
                        self.logger.debug(f"Redis stream publish warning: {e}")

            return True
        except Exception as e:
            if self._is_running:
                self.logger.error(f"Failed incremental batch write to Parquet: {e}")
            return False

    def _check_disk_space(self) -> bool:
        """Check available disk space."""
        try:
            stat = shutil.disk_usage(self.output_root)
            free_gb = stat.free / (1024 ** 3)
            return free_gb >= self.min_disk_free_gb
        except Exception:
            return True

    def should_finalize(self, now) -> bool:
        if not self._finalize_at:
            return False
        return (now.date().isoformat() > self.session_date or
                (now.date().isoformat() == self.session_date and
                 now.strftime('%H:%M') >= self._finalize_at))

    async def aclose(self) -> None:
        """Wait for the writer before draining and emitting the Parquet footer."""
        async with self._close_lock:
            if not self._is_running:
                return
            self._is_running = False
            current = asyncio.current_task()
            supervisor = self._supervisor_task
            if supervisor and supervisor is not current and not supervisor.done():
                supervisor.cancel()
                await asyncio.gather(supervisor, return_exceptions=True)
            # Worker finishes its current batch (Redis publication is bounded),
            # then exits. Do not cancel between local write and accounting.
            if self._worker_task and self._worker_task is not current:
                await asyncio.gather(self._worker_task, return_exceptions=True)
            self._finalize()

    def stop(self):
        """Compatibility: synchronous loops finish closing; async callers await aclose."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = self._worker_task.get_loop() if self._worker_task else None
            if loop and not loop.is_closed():
                return loop.run_until_complete(self.aclose())
            if self._is_running:
                self._is_running = False
                self._finalize()
            return None
        return loop.create_task(self.aclose())

    def _finalize(self) -> None:
        """Gracefully stop recorder sidecar, close file writers, and write audit metadata."""
        self.logger.info("Stopping DuckDB Parquet Recorder...")
        self._is_running = False
        self.end_time_iso = datetime.now().isoformat()

        # Cancel supervisor task
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if self._supervisor_task and not self._supervisor_task.done() and self._supervisor_task is not current:
            self._supervisor_task.cancel()

        # Drain and flush all remaining buffered queue items AND in-flight worker items cleanly before stopping
        batch = list(getattr(self, "_in_flight_batch", []))
        self._in_flight_batch = []
        self._in_flight_count = 0
        while self._queue and not self._queue.empty():
            try:
                record = self._queue.get_nowait()
                batch.append(record)
                self._queue.task_done()
            except Exception:
                break

        if batch:
            try:
                rows = []
                for record in batch:
                    rows.extend(ParquetMarketDataWriter.extract_normalized_ticks(record, self.session_date))
                if rows:
                    df_batch = pd.DataFrame(rows)
                    arrow_table = pa.Table.from_pandas(df_batch, schema=TICK_SCHEMA, preserve_index=False)
                    if self._parquet_writer is None:
                        self._parquet_writer = pq.ParquetWriter(
                            self.parquet_file_path,
                            schema=TICK_SCHEMA,
                            compression="SNAPPY"
                        )
                    self._parquet_writer.write_table(arrow_table)
                    self.ticks_written += len(rows)
                self.events_written += len(batch)
            except Exception as e:
                self.events_dropped += len(batch)
                self._set_state(RecordingState.RECORDING_INVALID, "Shutdown drain failed")
                self.logger.error(f"Error flushing remaining batch on stop: {e}")

        # Cancel worker task after drain
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()

        # Close PyArrow ParquetWriter cleanly
        if self._parquet_writer:
            try:
                self._parquet_writer.close()
                self._parquet_writer = None
            except Exception as e:
                self._set_state(RecordingState.RECORDING_INVALID, "Parquet footer close failed")
                self.logger.error(f"Error closing ParquetWriter: {e}")

        # Write Session Metadata Audit File
        self._write_metadata_file()
        
        status_label = "COMPLETED_CLEAN" if self.is_valid_session and self.events_dropped == 0 else "RECORDING_INVALID"
        self.logger.mandatory(
            f"✅ [DUCKDB_RECORDER] Finalized session {self.session_date} | Status={status_label} | "
            f"Events Received={self.events_received:,} | Events Written={self.events_written:,} | Events Dropped={self.events_dropped:,} | Ticks Written={self.ticks_written:,}"
        )

    def _write_metadata_file(self) -> None:
        """Generate audit metadata file with file size and SHA256 checksum."""
        try:
            file_size = os.path.getsize(self.parquet_file_path) if os.path.exists(self.parquet_file_path) else 0
            checksum = "N/A"
            if os.path.exists(self.parquet_file_path) and file_size > 0:
                hasher = hashlib.sha256()
                with open(self.parquet_file_path, "rb") as f:
                    while chunk := f.read(65536):
                        hasher.update(chunk)
                checksum = hasher.hexdigest()

            status_str = "COMPLETED_CLEAN" if self.is_valid_session and self.events_dropped == 0 else "RECORDING_INVALID"

            metadata = {
                "session_date": self.session_date,
                "start_time": self.start_time_iso,
                "end_time": self.end_time_iso,
                "events_received": self.events_received,
                "events_written": self.events_written,
                "events_dropped": self.events_dropped,
                "ticks_written": self.ticks_written,
                "write_failures": self.write_failures,
                "restart_count": self.restart_count,
                "parquet_file": os.path.basename(self.parquet_file_path),
                "file_size_bytes": file_size,
                "checksum_sha256": checksum,
                "compression": "SNAPPY",
                "is_valid_session": self.is_valid_session and self.events_dropped == 0,
                "status": status_str,
                # Backward compatibility keys
                "records_received": self.events_received,
                "records_written": self.events_written,
                "records_dropped": self.events_dropped,
                "total_ticks_recorded": self.ticks_written
            }

            with open(self.metadata_file_path, "w", encoding="utf-8") as f:
                json.dump(metadata, f, indent=2)
        except Exception as e:
            self.logger.exception("Failed to write session metadata file")


class DuckDBParquetDataSource(IMarketDataSource):
    """
    Ultra-Fast Parquet Market Data Source powered by DuckDB / PyArrow.
    Executes backtests 50x+ faster than JSON decompression, feeding raw tick payloads
    into UserTrader.on_market_data maintaining 100% live-replay parity with zero lookahead bias.
    """
    def __init__(
        self,
        parquet_file_path: Optional[str] = None,
        date: Optional[str] = None,
        parquet_root: str = "data/market_data",
        speed_multiplier: float = 0.0,
        symbols: Optional[List[str]] = None,
        start_time_iso: Optional[str] = None,
        end_time_iso: Optional[str] = None,
        batch_size: int = 10000,
        show_query_progress: bool = False,
    ):
        self.parquet_file_path = parquet_file_path
        self.date = date
        self.parquet_root = parquet_root
        self.speed_multiplier = speed_multiplier  # 0.0 = Unthrottled max speed, 1.0 = Realtime
        self.symbols = symbols
        self.start_time_iso = start_time_iso
        self.end_time_iso = end_time_iso
        self.batch_size = batch_size
        self.show_query_progress = show_query_progress
        
        self.callback: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None
        self._is_running = False
        self.logger = CustomLogger("DUCKDB_PARQUET_SRC")
        self.processed_records_count = 0

    def register_callback(self, callback: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        self.callback = callback

    def _resolve_parquet_paths(self) -> List[str]:
        """Resolve parquet file paths from explicit file or date directory."""
        if self.parquet_file_path and os.path.exists(self.parquet_file_path):
            if os.path.isdir(self.parquet_file_path):
                files = [os.path.join(self.parquet_file_path, f) for f in os.listdir(self.parquet_file_path) if f.endswith(".parquet")]
                return sorted(files)
            return [self.parquet_file_path]

        if self.date:
            # Check 1: data/market_data/YYYY-MM-DD/session_data.parquet
            p1 = os.path.join(self.parquet_root, self.date, "session_data.parquet")
            if os.path.exists(p1):
                return sorted(os.path.join(self.parquet_root, self.date, f)
                              for f in os.listdir(os.path.join(self.parquet_root, self.date))
                              if f.endswith('.parquet'))
            
            # Check 2: data/market_data/parquet/date=YYYY-MM-DD/*.parquet
            p2 = os.path.join(self.parquet_root, "parquet", f"date={self.date}")
            if os.path.exists(p2):
                files = [os.path.join(p2, f) for f in os.listdir(p2) if f.endswith(".parquet")]
                if files:
                    return sorted(files)

            # Check 3: data/market_data/YYYY-MM-DD/*.parquet
            p3 = os.path.join(self.parquet_root, self.date)
            if os.path.exists(p3):
                files = [os.path.join(p3, f) for f in os.listdir(p3) if f.endswith(".parquet")]
                if files:
                    return sorted(files)

        raise FileNotFoundError(f"Cannot resolve Parquet market data files for date={self.date}, path={self.parquet_file_path}")

    async def start(self) -> None:
        if not self.callback:
            raise ValueError("No callback registered for DuckDBParquetDataSource!")

        files = self._resolve_parquet_paths()
        self.logger.mandatory(
            f"▶️ [DUCKDB_REPLAY] Starting ultra-fast replay from {len(files)} Parquet files (Speed: {self.speed_multiplier}x)"
        )
        self._is_running = True
        self.processed_records_count = 0
        start_time = time.time()

        conn = duckdb.connect(":memory:")
        if self.show_query_progress:
            # The global replay query sorts and deduplicates before it can yield
            # its first batch. Let DuckDB show native query progress during that phase.
            conn.execute("PRAGMA enable_print_progress_bar")
        file_list_str = "[" + ", ".join(f"'{f.replace(chr(92), '/')}'" for f in files) + "]"

        where_clauses = []
        if self.symbols:
            symbols_str = ", ".join(f"'{s}'" for s in self.symbols)
            where_clauses.append(f"(instrument_key IN ({symbols_str}) OR symbol IN ({symbols_str}))")
        if self.start_time_iso:
            where_clauses.append(f"recv_iso >= '{self.start_time_iso}'")
        if self.end_time_iso:
            where_clauses.append(f"recv_iso <= '{self.end_time_iso}'")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        query_sql = f"""
            SELECT seq_id, recv_ts, recv_iso, raw_payload_json
            FROM read_parquet({file_list_str}, union_by_name=true, filename=true)
            {where_sql}
            -- A recorder frame can be written once per instrument while the
            -- payloads differ. Prefer the index row when deduplicating so the
            -- public replay callback receives the candle-bearing index feed.
            QUALIFY row_number() OVER (
                PARTITION BY filename, seq_id, recv_ts
                ORDER BY CASE WHEN instrument_key LIKE 'NSE_INDEX|%' THEN 0 ELSE 1 END,
                         instrument_key
            ) = 1
            ORDER BY recv_ts, seq_id;
        """

        cursor = conn.cursor()
        reader = cursor.execute(query_sql).fetch_record_batch(self.batch_size)
        prev_recv_ts: Optional[int] = None

        try:
            for batch in reader:
                if not self._is_running:
                    break
                pydict = batch.to_pydict()
                recv_ts_list = pydict["recv_ts"]
                raw_json_list = pydict["raw_payload_json"]

                num_rows = len(recv_ts_list)
                for i in range(num_rows):
                    if not self._is_running:
                        break

                    curr_recv_ts = recv_ts_list[i]
                    raw_json = raw_json_list[i]

                    if self.speed_multiplier > 0 and prev_recv_ts is not None and curr_recv_ts is not None:
                        delta_ns = curr_recv_ts - prev_recv_ts
                        if delta_ns > 0:
                            delay_sec = (delta_ns / 1e9) / self.speed_multiplier
                            if delay_sec > 0.0001:
                                await asyncio.sleep(delay_sec)

                    prev_recv_ts = curr_recv_ts
                    self.processed_records_count += 1

                    try:
                        raw_payload = json.loads(raw_json) if raw_json else None
                    except (TypeError, json.JSONDecodeError) as exc:
                        raise ValueError(
                            f"Invalid raw market event JSON at replay record {self.processed_records_count}"
                        ) from exc

                    if not isinstance(raw_payload, dict):
                        raise ValueError(
                            f"Recorded event payload must be a non-empty object at replay record "
                            f"{self.processed_records_count}"
                        )
                    raw_payload["recv_ts"] = curr_recv_ts
                    await self.callback(raw_payload)

            elapsed = time.time() - start_time
            rate = self.processed_records_count / elapsed if elapsed > 0 else 0
            self.logger.mandatory(
                f"✅ [DUCKDB_REPLAY] Finished. Replayed {self.processed_records_count:,} ticks in {elapsed:.2f}s "
                f"({rate:,.0f} ticks/sec)."
            )
        except Exception as e:
            self.logger.exception("Error during DuckDB Parquet Replay")
            raise
        finally:
            self._is_running = False
            conn.close()

    async def stop(self) -> None:
        self._is_running = False
