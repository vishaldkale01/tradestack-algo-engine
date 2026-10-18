"""
app/utils/memory_db.py
----------------------
In-memory MongoDB mock interface for replay and simulation modes.
Ensures zero network calls or state pollution to production MongoDB databases.
"""

from typing import Dict, List, Any, Optional
import uuid


class MemoryDatabaseMock:
    """Fully isolated in-memory collection and document store matching Motor/PyMongo interface."""

    def __init__(self):
        self.recorded_trades: List[Dict[str, Any]] = []
        self.recorded_signals: List[Dict[str, Any]] = []
        self.recorded_snapshots: List[Dict[str, Any]] = []
        self.recorded_audit_logs: List[Dict[str, Any]] = []

        # Collection aliases
        self.trades = _MemoryCollection(self.recorded_trades, id_key="id")
        self.signals = _MemoryCollection(self.recorded_signals, id_key="_id")
        self.snapshots = _MemoryCollection(self.recorded_snapshots, id_key="_id")
        self.audit_logs = _MemoryCollection(self.recorded_audit_logs, id_key="_id")

    def __getattr__(self, name: str):
        return _MemoryCollection([])


class _MemoryInsertResult:
    def __init__(self, inserted_id: str):
        self.inserted_id = inserted_id


class _MemoryCollection:
    def __init__(self, store: List[Dict[str, Any]], id_key: str = "id"):
        self.store = store
        self.id_key = id_key

    async def insert_one(self, doc: Dict[str, Any]) -> _MemoryInsertResult:
        doc_copy = dict(doc)
        if self.id_key not in doc_copy:
            doc_copy[self.id_key] = str(uuid.uuid4())
        self.store.append(doc_copy)
        return _MemoryInsertResult(str(doc_copy[self.id_key]))

    async def update_one(self, filter_doc: Dict[str, Any], update_doc: Dict[str, Any], upsert: bool = False):
        filter_id = filter_doc.get("id") or filter_doc.get("_id") or filter_doc.get("trade_id")
        matched = False
        for item in self.store:
            item_id = item.get("id") or item.get("_id") or item.get("trade_id")
            if (filter_id and item_id == filter_id) or all(item.get(k) == v for k, v in filter_doc.items() if not k.startswith("$")):
                if "$set" in update_doc:
                    item.update(update_doc["$set"])
                elif not any(k.startswith('$') for k in update_doc):
                    item.update(update_doc)
                matched = True
                break

        if not matched and upsert:
            new_doc = dict(filter_doc)
            new_doc.update(update_doc.get('$setOnInsert', {}))
            if "$set" in update_doc:
                new_doc.update(update_doc["$set"])
            elif not any(k.startswith('$') for k in update_doc):
                new_doc.update(update_doc)
            self.store.append(new_doc)

    async def count_documents(self, filter_doc: Dict[str, Any]) -> int:
        count = 0
        for item in self.store:
            match = True
            for k, v in filter_doc.items():
                if k == "created_at" and isinstance(v, dict):
                    # Handle date range queries e.g. {"$gte": start}
                    item_dt = item.get("created_at")
                    if "$gte" in v and (item_dt is None or item_dt < v["$gte"]):
                        match = False
                    if "$lte" in v and (item_dt is None or item_dt > v["$lte"]):
                        match = False
                elif item.get(k) != v:
                    match = False
                    break
            if match:
                count += 1
        return count

    def find(self, filter_doc: Dict[str, Any] = None):
        return _MemoryCursor(self.store, filter_doc or {})


class _MemoryCursor:
    def __init__(self, store: List[Dict[str, Any]], filter_doc: Dict[str, Any]):
        self.results = store
        self.filter_doc = filter_doc
        self._idx = 0

    def sort(self, key: str, direction: int = -1):
        return self

    def limit(self, n: int):
        self.results = self.results[:n]
        return self

    async def to_list(self, length: Optional[int] = None) -> List[Dict[str, Any]]:
        if length is not None:
            return list(self.results[:length])
        return list(self.results)

    def __aiter__(self):
        self._idx = 0
        return self

    async def __anext__(self):
        if self._idx < len(self.results):
            res = self.results[self._idx]
            self._idx += 1
            return res
        raise StopAsyncIteration


MemoryDatabase = MemoryDatabaseMock

