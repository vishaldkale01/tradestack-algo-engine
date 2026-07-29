from datetime import datetime, timezone
from zoneinfo import ZoneInfo

def to_ist(dt: datetime) -> datetime:
    """
    Convert any timezone-aware or naive datetime object to IST (Asia/Kolkata).
    If the datetime is naive, it is assumed to be in IST.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
    return dt.astimezone(ZoneInfo("Asia/Kolkata"))
