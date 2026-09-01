import os
import json
import asyncio
from typing import Dict, Any, List, Optional, Tuple, Callable, Awaitable
import redis.asyncio as redis
from app.utils.logger import CustomLogger

class RedisStreamManager:
    """
    High-Throughput Redis Stream Manager.
    Provides sub-millisecond market data ingestion, stream trimming, pipelined batch publishing,
    and consumer group-based fanout.
    """
    def __init__(self, redis_url: Optional[str] = None):
        self.redis_url = redis_url or os.getenv("REDIS_URL", "redis://localhost:6379")
        self.redis: Optional[redis.Redis] = None
        self.logger = CustomLogger("REDIS_STREAM")
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        """Establish async connection pool to Redis."""
        if not self.redis:
            async with self._lock:
                if not self.redis:
                    self.redis = redis.from_url(
                        self.redis_url,
                        decode_responses=True,
                        max_connections=20
                    )
                    self.logger.info(f"Connected to Redis Stream backend at {self.redis_url}")

    async def disconnect(self) -> None:
        """Close connection to Redis."""
        if self.redis:
            async with self._lock:
                if self.redis:
                    await self.redis.close()
                    self.redis = None
                    self.logger.info("Redis Stream connection closed.")

    async def publish_event(
        self,
        stream_key: str,
        payload: Dict[str, Any],
        maxlen: Optional[int] = 200000,
        approximate: bool = True
    ) -> Optional[str]:
        """
        Publish a single event dictionary into a Redis Stream via XADD.
        Uses approximate MAXLEN (~maxlen) to ensure O(1) bounded memory overhead.
        """
        try:
            if not self.redis:
                await self.connect()

            fields = {
                "data": json.dumps(payload),
                "ts": str(payload.get("recv_ts", "")),
                "seq_id": str(payload.get("seq_id", ""))
            }

            if maxlen:
                msg_id = await self.redis.xadd(
                    name=stream_key,
                    fields=fields,
                    maxlen=maxlen,
                    approximate=approximate
                )
            else:
                msg_id = await self.redis.xadd(name=stream_key, fields=fields)

            return msg_id
        except Exception as e:
            self.logger.error(f"Failed to publish to stream {stream_key}: {e}")
            return None

    async def publish_batch(
        self,
        stream_key: str,
        records: List[Dict[str, Any]],
        maxlen: Optional[int] = 200000,
        approximate: bool = True
    ) -> int:
        """
        High-speed pipelined XADD batch publishing.
        """
        if not records:
            return 0
        try:
            if not self.redis:
                await self.connect()

            pipe = self.redis.pipeline(transaction=False)
            for record in records:
                fields = {
                    "data": json.dumps(record),
                    "ts": str(record.get("recv_ts", "")),
                    "seq_id": str(record.get("seq_id", ""))
                }
                if maxlen:
                    pipe.xadd(
                        name=stream_key,
                        fields=fields,
                        maxlen=maxlen,
                        approximate=approximate
                    )
                else:
                    pipe.xadd(name=stream_key, fields=fields)

            results = await pipe.execute()
            return len(results)
        except Exception as e:
            self.logger.error(f"Failed to publish batch to stream {stream_key}: {e}")
            return 0

    async def create_consumer_group(
        self,
        stream_key: str,
        group_name: str,
        start_id: str = "$"
    ) -> bool:
        """
        Create a consumer group on a stream. If stream doesn't exist, create it (MKSTREAM).
        """
        try:
            if not self.redis:
                await self.connect()
            await self.redis.xgroup_create(
                name=stream_key,
                groupname=group_name,
                id=start_id,
                mkstream=True
            )
            self.logger.info(f"Created consumer group '{group_name}' on stream '{stream_key}'")
            return True
        except redis.ResponseError as e:
            if "BUSYGROUP" in str(e):
                return True
            self.logger.error(f"Error creating consumer group '{group_name}': {e}")
            return False
        except Exception as e:
            self.logger.error(f"Error creating consumer group: {e}")
            return False

    async def read_stream(
        self,
        stream_key: str,
        last_id: str = "0-0",
        count: int = 500,
        block_ms: Optional[int] = None
    ) -> List[Tuple[str, Dict[str, Any]]]:
        """
        Read raw entries from stream using XREAD.
        Returns list of (entry_id, payload_dict).
        """
        try:
            if not self.redis:
                await self.connect()

            streams = {stream_key: last_id}
            raw_response = await self.redis.xread(
                streams=streams,
                count=count,
                block=block_ms
            )

            entries = []
            if raw_response:
                for stream_name, stream_entries in raw_response:
                    for entry_id, field_dict in stream_entries:
                        try:
                            if "data" in field_dict:
                                payload = json.loads(field_dict["data"])
                            else:
                                payload = field_dict
                            entries.append((entry_id, payload))
                        except Exception:
                            entries.append((entry_id, field_dict))
            return entries
        except Exception as e:
            self.logger.error(f"Error reading stream {stream_key}: {e}")
            return []

    async def read_group(
        self,
        stream_key: str,
        group_name: str,
        consumer_name: str,
        count: int = 500,
        block_ms: Optional[int] = 1000,
        auto_ack: bool = True
    ) -> List[Tuple[str, Dict[str, Any]]]:
        """
        Read entries as part of a consumer group using XREADGROUP.
        """
        try:
            if not self.redis:
                await self.connect()

            raw_response = await self.redis.xreadgroup(
                groupname=group_name,
                consumername=consumer_name,
                streams={stream_key: ">"},
                count=count,
                block=block_ms
            )

            entries = []
            ack_ids = []
            if raw_response:
                for stream_name, stream_entries in raw_response:
                    for entry_id, field_dict in stream_entries:
                        try:
                            if "data" in field_dict:
                                payload = json.loads(field_dict["data"])
                            else:
                                payload = field_dict
                            entries.append((entry_id, payload))
                        except Exception:
                            entries.append((entry_id, field_dict))
                        ack_ids.append(entry_id)

            if auto_ack and ack_ids:
                await self.redis.xack(stream_key, group_name, *ack_ids)

            return entries
        except Exception as e:
            self.logger.error(f"Error reading group from stream {stream_key}: {e}")
            return []

    async def get_stream_len(self, stream_key: str) -> int:
        """Get total number of elements in a stream."""
        try:
            if not self.redis:
                await self.connect()
            return await self.redis.xlen(stream_key)
        except Exception:
            return 0

# Global singleton
redis_stream_manager = RedisStreamManager()
