"""Idempotent trade writes and read-only duplicate-aware recovery."""
from pymongo.errors import DuplicateKeyError
from copy import deepcopy
from datetime import datetime
from app.utils.mongo_time import parse_mongo_datetime, to_mongo_datetime


async def write_trade(collection, trade_id, payload):
    payload = deepcopy(payload)
    payload.pop('_id', None)
    payload.pop('exit.pricing_pending', None)
    if isinstance(payload.get('exit'), dict):
        payload['exit'].pop('pricing_pending', None)
    # JSON journals contain ISO strings; Mongo must still receive BSON dates.
    for key in ('created_at', 'updated_at', 'entry.time', 'exit.time'):
        if isinstance(payload.get(key), str):
            payload[key] = parse_mongo_datetime(payload[key])
        elif isinstance(payload.get(key), datetime):
            payload[key] = to_mongo_datetime(payload[key])
    for key in ('entry', 'exit'):
        if isinstance(payload.get(key), dict) and isinstance(payload[key].get('time'), str):
            payload[key]['time'] = parse_mongo_datetime(payload[key]['time'])
        elif isinstance(payload.get(key), dict) and isinstance(payload[key].get('time'), datetime):
            payload[key]['time'] = to_mongo_datetime(payload[key]['time'])
    # Let MongoDB allocate its standard ObjectId on a complete initial insert.
    # Lifecycle patches must never upsert a sparse document containing only a
    # logical id and updated_at when the original trade is missing.
    insert_fields = {'user_id', 'symbol', 'trade_type', 'status', 'created_at', 'entry'}
    allow_insert = insert_fields.issubset(payload)
    update = {'$set': payload}
    try:
        result = await collection.update_one({'id': trade_id}, update, upsert=allow_insert)
        if not allow_insert and result is not None and getattr(result, 'matched_count', 1) == 0:
            raise LookupError(f"Cannot apply partial update: trade {trade_id} does not exist")
    except DuplicateKeyError:
        await collection.update_one({'id': trade_id}, {'$set': payload}, upsert=False)


async def recoverable_trade(collection, user_id, today_start):
    today_start = to_mongo_datetime(today_start)
    excluded = []
    while True:
        query = {'user_id': user_id, 'created_at': {'$gte': today_start},
                 'status': {'$nin': ['CLOSED', 'REJECTED', 'CANCELLED', 'ERROR']}}
        if excluded:
            query['id'] = {'$nin': excluded}
        candidate = await collection.find_one(query, sort=[('created_at', -1)])
        if not candidate:
            return None
        closed = await collection.find_one({'user_id': user_id, 'id': candidate['id'], 'status': 'CLOSED'})
        if not closed:
            return candidate
        # Never resurrect a stale OPEN sibling. Do not modify historical rows.
        excluded.append(candidate['id'])


async def unclosed_logical_trades(collection, user_id, session_date):
    """Read-only audit: report each nonterminal logical trade once."""
    from datetime import datetime, timedelta
    from app.utils.mongo_time import IST
    start = to_mongo_datetime(datetime.combine(session_date, datetime.min.time(), tzinfo=IST))
    candidates = await collection.find({
        'user_id': user_id,
        'created_at': {'$gte': start, '$lt': start + timedelta(days=1)},
        'status': {'$nin': ['CLOSED', 'REJECTED', 'CANCELLED', 'ERROR']},
    }).to_list(length=None)
    result, seen = [], set()
    for candidate in candidates:
        trade_id = candidate.get('id')
        if trade_id and trade_id in seen:
            continue
        if trade_id:
            seen.add(trade_id)
            if await collection.find_one({'user_id': user_id, 'id': trade_id, 'status': 'CLOSED'}):
                continue
        result.append(candidate)
    return result
