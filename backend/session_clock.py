"""Which market's trading day the candle and scan code reads: NSE (default) or US.

The candle grouping, the Trend quality scan and the indicators were written for the NSE day: 09:15-15:30 IST, and
IST is a fixed UTC + 5:30. US stocks trade 09:30-16:00 New York time, which moves an hour with daylight saving
and crosses IST midnight. This module holds the session those readers use, so the same code reads either market:

    with session_clock.use(session_clock.US):
        row = chop_scan.analyze(frame, ...)

`current()` is NSE unless a caller set another session for its own task or thread (a context variable, so a US
scan never changes what the bots read; `asyncio.to_thread` carries it into the worker thread). With NSE every
helper does the exact arithmetic the code did before (a fixed 19,800 s offset), so NSE results are unchanged.

Display and research only: nothing here places, changes or holds back an order.
"""
from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import numpy as np

DAY = 86_400


@dataclass(frozen=True)
class Session:
    name: str  # NSE | US
    tz: ZoneInfo
    open: dt.time  # the regular session's first minute
    close: dt.time  # its end (the last candle ends here)
    morning_end: dt.time  # Trend quality's morning rules apply before this (45 minutes after the open)
    fixed_offset: int | None  # seconds east of UTC when the zone has no daylight saving, else None
    currency: str

    @property
    def open_sec(self) -> int:
        return self.open.hour * 3600 + self.open.minute * 60

    @property
    def close_sec(self) -> int:
        return self.close.hour * 3600 + self.close.minute * 60

    @property
    def minutes(self) -> int:
        return (self.close_sec - self.open_sec) // 60


NSE = Session("NSE", ZoneInfo("Asia/Kolkata"), dt.time(9, 15), dt.time(15, 30), dt.time(10, 0), 19_800, "INR")
US = Session("US", ZoneInfo("America/New_York"), dt.time(9, 30), dt.time(16, 0), dt.time(10, 15), None, "USD")
SESSIONS = {"NSE": NSE, "US": US}

_current: contextvars.ContextVar[Session] = contextvars.ContextVar("session_clock", default=NSE)


def current() -> Session:
    return _current.get()


def is_nse() -> bool:
    return _current.get() is NSE


@contextlib.contextmanager
def use(session: Session):
    """Read with `session` inside the block (this task / thread only)."""
    token = _current.set(session)
    try:
        yield session
    finally:
        _current.reset(token)


def of(name: str | None) -> Session:
    return SESSIONS.get(str(name or "NSE").upper(), NSE)


# --- UTC offsets of a zone with daylight saving, worked out once per year range -------------------------------
_TABLES: dict[str, tuple[np.ndarray, np.ndarray]] = {}


def _table(tz: ZoneInfo) -> tuple[np.ndarray, np.ndarray]:
    """(start epoch of each stretch, its offset in seconds) from 2015 to 2040, one row per hour that changes."""
    key = str(tz.key)
    if key in _TABLES:
        return _TABLES[key]
    starts, offsets = [], []
    t = int(dt.datetime(2015, 1, 1, tzinfo=dt.timezone.utc).timestamp())
    end = int(dt.datetime(2040, 1, 1, tzinfo=dt.timezone.utc).timestamp())
    last = None
    step = 3600
    while t < end:
        off = int(dt.datetime.fromtimestamp(t, tz).utcoffset().total_seconds())
        if off != last:
            starts.append(t)
            offsets.append(off)
            last = off
        t += step
    _TABLES[key] = (np.asarray(starts, dtype="int64"), np.asarray(offsets, dtype="int64"))
    return _TABLES[key]


def offset(ts):
    """Seconds to add to an epoch second (int, numpy array or pandas Series) for the session's wall clock.

    NSE: the plain int 19,800, so `ts + offset(ts)` is the same arithmetic as before."""
    s = _current.get()
    if s.fixed_offset is not None:
        return s.fixed_offset
    starts, offs = _table(s.tz)
    if np.isscalar(ts):
        i = int(np.searchsorted(starts, int(ts), side="right")) - 1
        return int(offs[max(i, 0)])
    values = np.asarray(ts, dtype="int64")
    idx = np.searchsorted(starts, values, side="right") - 1
    out = offs[np.clip(idx, 0, len(offs) - 1)]
    if hasattr(ts, "index") and hasattr(ts, "to_numpy"):
        import pandas as pd

        return pd.Series(out, index=ts.index)
    return out


def day_of(ts):
    """The session's calendar day number (local midnight to midnight) of an epoch second (or array / Series)."""
    return (ts + offset(ts)) // DAY


def day_start(day):
    """Epoch second of local midnight of day number `day` (int or array)."""
    s = _current.get()
    if s.fixed_offset is not None:
        return day * DAY - s.fixed_offset
    # The offset at local noon of that day: clocks change at 02:00 on a Sunday, never in a session.
    noon = np.asarray(day, dtype="int64") * DAY + 12 * 3600
    off = offset(int(noon) if np.ndim(noon) == 0 else noon)
    return day * DAY - off


def local_date(ts: int) -> dt.date:
    return dt.datetime.fromtimestamp(int(ts), _current.get().tz).date()


def local_time(ts: int) -> dt.time:
    return dt.datetime.fromtimestamp(int(ts), _current.get().tz).time()


def tz() -> ZoneInfo:
    return _current.get().tz


def is_open(now: dt.datetime | None = None) -> bool:
    """Whether the session's regular market is open at `now` (NSE: groww_client.market_is_open; US: us_market)."""
    s = _current.get()
    if s is US:
        from app.services import us_market

        return us_market.is_open(now)
    from groww_client import market_is_open

    return market_is_open(now) if now is not None else market_is_open()


def now() -> dt.datetime:
    """The wall clock in the session's own zone."""
    return dt.datetime.now(_current.get().tz)
