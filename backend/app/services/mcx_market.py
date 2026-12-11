"""MCX session clock for the MCX practice desk (non-agri commodities: bullion, energy, base metals). India time.

MCX's non-agri session runs Monday to Friday from 09:00 IST to 23:30 IST while the US is on daylight time (about
mid-March to early November), and to 23:55 IST while the US is on standard time. These contracts follow the
international markets, which keep US hours. India has no daylight saving, so only the close moves.

MCX holidays are not listed here. On a holiday Groww sends no new prices, so the desk sees no new candle and takes no
trade, and the page says the feed has gone quiet. (The simulated feed has no session and trades at any hour.)
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
ET = ZoneInfo("America/New_York")

OPEN = dt.time(9, 0)
CLOSE_US_SUMMER = dt.time(23, 30)  # US on daylight time
CLOSE_US_WINTER = dt.time(23, 55)  # US on standard time


def ist_now() -> dt.datetime:
    return dt.datetime.now(IST)


def to_ist(when: dt.datetime) -> dt.datetime:
    return when.astimezone(IST) if when.tzinfo else when.replace(tzinfo=dt.timezone.utc).astimezone(IST)


def us_daylight(day: dt.date) -> bool:
    """True while New York is on daylight time on that date (MCX then closes at 23:30 IST)."""
    return bool(dt.datetime.combine(day, dt.time(12), tzinfo=ET).dst())


def close_time(day: dt.date) -> dt.time:
    return CLOSE_US_SUMMER if us_daylight(day) else CLOSE_US_WINTER


def is_trading_day(day: dt.date) -> bool:
    return day.weekday() < 5


def session(day: dt.date) -> tuple[dt.datetime, dt.datetime]:
    """That day's session open and close, IST."""
    return dt.datetime.combine(day, OPEN, tzinfo=IST), dt.datetime.combine(day, close_time(day), tzinfo=IST)


def is_open(now: dt.datetime | None = None) -> bool:
    now = to_ist(now or ist_now())
    start, end = session(now.date())
    return is_trading_day(now.date()) and start <= now < end


def next_open(now: dt.datetime | None = None) -> dt.datetime:
    """The next session open (IST); today's if it is still ahead."""
    now = to_ist(now or ist_now())
    day = now.date()
    for _ in range(10):
        start = dt.datetime.combine(day, OPEN, tzinfo=IST)
        if is_trading_day(day) and start > now:
            return start
        day += dt.timedelta(days=1)
    return dt.datetime.combine(day, OPEN, tzinfo=IST)


def parse_hhmm(text: str | None, default: dt.time) -> dt.time:
    try:
        hh, mm = str(text).split(":")
        return dt.time(int(hh), int(mm))
    except (ValueError, AttributeError):
        return default


def minus(t: dt.time, minutes: int) -> dt.time:
    """`t` less `minutes` on the same day (never before midnight)."""
    total = max(0, t.hour * 60 + t.minute - int(minutes))
    return dt.time(total // 60, total % 60)


def ny_to_ist(day: dt.date, t: dt.time) -> dt.datetime:
    """A New York wall-clock time on a US date, in IST (08:30 New York is 18:00 IST in US summer, 19:00 in winter)."""
    return dt.datetime.combine(day, t, tzinfo=ET).astimezone(IST)


def status(now: dt.datetime | None = None, *, entry_stop_min: int = 30, square_off_min: int = 10,
           entry_start: str = "09:15") -> dict:
    """What the page shows: India time, open or closed, today's close, when entries stop and trades square off."""
    now = to_ist(now or ist_now())
    day = now.date()
    close = close_time(day)
    nxt = next_open(now)
    open_now = is_open(now)
    left = None
    if open_now:
        left = round((dt.datetime.combine(day, close, tzinfo=IST) - now).total_seconds() / 60, 1)
    return {
        "open": open_now,
        "ist": now.strftime("%Y-%m-%d %H:%M"),
        "ny": now.astimezone(ET).strftime("%Y-%m-%d %H:%M"),
        "trading_day": is_trading_day(day),
        "open_ist": OPEN.strftime("%H:%M"),
        "close_ist": close.strftime("%H:%M"),
        "entries_from_ist": parse_hhmm(entry_start, dt.time(9, 15)).strftime("%H:%M"),
        "entries_until_ist": minus(close, entry_stop_min).strftime("%H:%M"),
        "square_off_ist": minus(close, square_off_min).strftime("%H:%M"),
        "us_daylight": us_daylight(day),
        "next_open_ist": nxt.strftime("%Y-%m-%d %H:%M"),
        "minutes_to_close": left,
    }
