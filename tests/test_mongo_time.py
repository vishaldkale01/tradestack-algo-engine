from datetime import datetime, timezone
from app.utils.mongo_time import to_mongo_datetime, parse_mongo_datetime

def test_naive_application_time_is_interpreted_as_ist_then_stored_utc():
    assert to_mongo_datetime(datetime(2026, 10, 26, 9, 33)) == datetime(2026, 10, 26, 4, 3, tzinfo=timezone.utc)

def test_explicit_offset_is_normalized_to_utc():
    assert parse_mongo_datetime("2026-10-26T09:33:00+05:30") == datetime(2026, 10, 26, 4, 3, tzinfo=timezone.utc)
