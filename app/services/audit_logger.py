"""Structured audit events with an idempotent local retry journal."""
from datetime import datetime
from pathlib import Path
import json
import asyncio
from bson import ObjectId
from app.database import get_database
from app.utils.mongo_time import parse_mongo_datetime


class AuditLogger:
    def __init__(self, user_id, database_provider=None, clock=None):
        self.user_id = user_id
        self.database_provider = database_provider or get_database
        self.clock = clock
        self.path = Path('scratch') / f'audit_outbox_{user_id}.json'
        self.lock = asyncio.Lock()

    async def log(self, event, level='INFO', details=None):
        try:
            async with self.lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                pending = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
                oid = str(ObjectId())
                pending[oid] = {'user_id': self.user_id,
                                'timestamp': (self.clock.now() if self.clock else datetime.now()).isoformat(),
                                'level': level, 'event': event, 'details': details or {}}
                self._save(pending)
            # Never hold the tick/order path on a Mongo request. The atomic local
            # journal is durable; the worker retries Mongo delivery separately.
            asyncio.create_task(self.flush())
        except Exception as exc:
            print(f'[AUDIT] Could not journal event: {type(exc).__name__}')

    def _save(self, pending):
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(pending, default=str), encoding='utf-8')
        temporary.replace(self.path)

    async def flush(self):
        async with self.lock:
            if self.path.exists():
                await self._flush(json.loads(self.path.read_text(encoding='utf-8')))

    async def _flush(self, pending):
        try:
            db = await self.database_provider()
            for oid, saved in list(pending.items()):
                doc = dict(saved, timestamp=parse_mongo_datetime(saved['timestamp']))
                await asyncio.wait_for(db.audit_logs.update_one(
                    {'_id': ObjectId(oid)}, {'$setOnInsert': doc}, upsert=True), .5)
                del pending[oid]
                self._save(pending)
        except Exception as exc:
            print(f'[AUDIT] Events retained for retry: {type(exc).__name__}')
