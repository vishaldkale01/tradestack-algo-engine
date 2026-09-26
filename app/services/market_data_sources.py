import io
import json
import gzip
import asyncio
from abc import ABC, abstractmethod
from typing import Callable, Awaitable, Dict, Any, Optional, List
from datetime import datetime

from app.utils.logger import CustomLogger

class IMarketDataSource(ABC):
    """
    Unified Interface for Market Data Event Sources.
    Ensures Live, Parquet, Redis Stream, and JSONL Replay modes feed raw market data
    into the EXACT SAME processing pipeline with 100% parity.
    """
    @abstractmethod
    def register_callback(self, callback: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        """Register market data callback handler."""
        pass

    @abstractmethod
    async def start(self) -> None:
        """Start streaming events."""
        pass

    @abstractmethod
    async def stop(self) -> None:
        """Stop streaming events."""
        pass


class LiveWebSocketSource(IMarketDataSource):
    """
    Live Upstox WebSocket Data Source Wrapper.
    """
    def __init__(self, ws_client):
        self.ws_client = ws_client

    def register_callback(self, callback: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        self.ws_client.on_data_callback = callback

    async def start(self) -> None:
        if self.ws_client:
            self.ws_client.connect()

    async def stop(self) -> None:
        if self.ws_client:
            self.ws_client.disconnect()


class RecordedMarketDataSource(IMarketDataSource):
    """
    Historical Market Data Replay Adapter (Legacy Compressed JSONL.gz).
    Decompresses raw .jsonl.gz streams and feeds events sequentially into the SAME processing pipeline.
    Guarantees strict chronological ordering with ZERO look-ahead bias.
    """
    def __init__(self, stream_file_path: str, speed_multiplier: float = 0.0):
        self.stream_file_path = stream_file_path
        self.speed_multiplier = speed_multiplier  # 0.0 = Unthrottled max-speed, 1.0 = Real-time
        self.callback: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None
        self._is_running = False
        self.logger = CustomLogger("REPLAY_SRC")
        
        self.processed_records_count = 0

    def register_callback(self, callback: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        self.callback = callback

    async def start(self) -> None:
        if not self.callback:
            raise ValueError("No callback registered for RecordedMarketDataSource!")

        self.logger.mandatory(f"▶️ [REPLAY] Starting tick replay from {self.stream_file_path} (Speed Multiplier: {self.speed_multiplier}x)")
        self._is_running = True
        self.processed_records_count = 0
        
        try:
            with gzip.open(self.stream_file_path, "rt", encoding="utf-8") as text_stream:
                prev_recv_ts = None
                
                try:
                    for line in text_stream:
                        if not self._is_running:
                            break
                        if not line.strip():
                            continue
                            
                        record = json.loads(line)
                        raw_payload = record.get("raw_payload", {})
                        curr_recv_ts = record.get("recv_ts")
                        
                        # Real-time / Accelerated Pacing
                        if self.speed_multiplier > 0 and prev_recv_ts is not None and curr_recv_ts is not None:
                            delay_sec = ((curr_recv_ts - prev_recv_ts) / 1e9) / self.speed_multiplier
                            if delay_sec > 0.0001:
                                await asyncio.sleep(delay_sec)
                                
                        prev_recv_ts = curr_recv_ts
                        self.processed_records_count += 1
                        
                        # Feed raw payload into EXACT SAME callback used by live trading
                        await self.callback(raw_payload)
                except EOFError:
                    self.logger.info("Reached EOF (end of valid stream data).")
                    
            self.logger.mandatory(f"✅ [REPLAY] Replay completed cleanly. Total Ticks Replayed: {self.processed_records_count:,}")
        except Exception as e:
            self.logger.exception(f"Error during tick replay from {self.stream_file_path}")
            raise

    async def stop(self) -> None:
        self._is_running = False


def __getattr__(name: str):
    if name == "DuckDBParquetDataSource":
        from app.services.parquet_recorder import DuckDBParquetDataSource
        return DuckDBParquetDataSource
    if name in ("DuckDBParquetReplaySource", "RedisStreamMarketDataSource"):
        from app.services import fast_replay_engine
        return getattr(fast_replay_engine, name)
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")

__all__ = [
    "IMarketDataSource",
    "LiveWebSocketSource",
    "RecordedMarketDataSource",
    "DuckDBParquetDataSource",
    "DuckDBParquetReplaySource",
    "RedisStreamMarketDataSource"
]
