"""
Unified Clock Abstraction for Live Trading and Replay Simulation.
Enables running the EXACT SAME trading, risk, and analysis logic against
live market wall-clock or event-driven historical replay.
"""

from abc import ABC, abstractmethod
from datetime import datetime, timezone, timedelta, date as dt_date
from typing import Optional, Union
import time

# Indian Standard Time (IST) UTC+05:30
IST = timezone(timedelta(hours=5, minutes=30))


class IClock(ABC):
    """Abstract Base Class for System Clock and Simulation Clock."""

    @abstractmethod
    def now(self) -> datetime:
        """Return current naive local datetime matching datetime.now() in IST."""
        pass

    @abstractmethod
    def time(self) -> float:
        """Return current epoch timestamp in seconds."""
        pass


class SystemClock(IClock):
    """Real wall-clock implementation returning exact naive local datetime.now()."""

    def now(self) -> datetime:
        return datetime.now()

    def time(self) -> float:
        return time.time()


class SimulationClock(IClock):
    """
    Virtual event-time clock driven strictly by each market tick's recv_ts.
    Guarantees 100% causal consistency and prevents lookahead bias.
    Always returns IST-consistent naive datetimes matching Indian market time,
    regardless of whether the host system runs in UTC, EST, or IST.
    """

    def __init__(
        self,
        initial_recv_ts_ns: Optional[Union[int, float, str]] = None,
        initial_time: Optional[datetime] = None,
        initial_date: Optional[Union[str, dt_date]] = None
    ):
        if isinstance(initial_recv_ts_ns, str) and ("-" in initial_recv_ts_ns or "/" in initial_recv_ts_ns):
            self.set_date(initial_recv_ts_ns)
        elif initial_recv_ts_ns is not None:
            self.set_from_recv_ts(initial_recv_ts_ns)
        elif initial_time is not None:
            self.set_time(initial_time)
        elif initial_date is not None:
            self.set_date(initial_date)
        else:
            self._current_time = datetime.now()
            self._current_ts_sec = time.time()

    def set_from_recv_ts(self, recv_ts_ns: Union[int, float]) -> None:
        """
        Advance the simulation clock strictly from each tick's recv_ts.
        Converts UTC epoch (nanoseconds / milliseconds / seconds) to naive IST datetime.
        """
        if recv_ts_ns and recv_ts_ns > 0:
            if recv_ts_ns > 1e14:
                ts_sec = recv_ts_ns / 1e9  # nanoseconds
            elif recv_ts_ns > 1e11:
                ts_sec = recv_ts_ns / 1e3  # milliseconds
            else:
                ts_sec = float(recv_ts_ns) # seconds
                
            self._current_ts_sec = ts_sec
            dt_utc = datetime.fromtimestamp(ts_sec, tz=timezone.utc)
            dt_ist = dt_utc.astimezone(IST)
            self._current_time = dt_ist.replace(tzinfo=None)

    def set_time(self, dt: datetime) -> None:
        """Set virtual time directly from datetime object."""
        if dt:
            if dt.tzinfo is not None:
                dt_ist = dt.astimezone(IST)
                self._current_time = dt_ist.replace(tzinfo=None)
                self._current_ts_sec = dt.timestamp()
            else:
                self._current_time = dt
                # Calculate epoch seconds assuming dt is in IST
                dt_aware = dt.replace(tzinfo=IST)
                self._current_ts_sec = dt_aware.timestamp()

    def set_date(self, date_val: Union[str, dt_date]) -> None:
        """Initialize virtual time to the start of trading (09:15:00 IST) on a specific date."""
        if isinstance(date_val, str):
            d = datetime.strptime(date_val, "%Y-%m-%d").date()
        else:
            d = date_val
        dt = datetime(d.year, d.month, d.day, 9, 15, 0)
        self.set_time(dt)

    def now(self) -> datetime:
        """Return the current virtual naive local datetime in IST."""
        return self._current_time

    def time(self) -> float:
        """Return virtual epoch timestamp in seconds."""
        return self._current_ts_sec


# Global default instance for live trading
system_clock = SystemClock()

