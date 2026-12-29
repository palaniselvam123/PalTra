"""Memory guard: heavy jobs wait for each other before the server runs out of memory.

A walk-forward search, a long backtest and a big Strategy lab run together took all 4 GB of pritra, so Linux killed the
whole app (owner's case of 13 Dec). Before a heavy step a job asks here for room (`wait_for_room`). What is asked is
also what the walk-forward search, the one job that can be put aside and carried on at any moment, reads to make way:
it finishes the replays it is on, ends its worker processes (which gives their memory back) and goes on by itself once
there is room again.

Reads Linux's own `MemAvailable` (the whole machine, worker processes included). Where that cannot be read (a Mac) or
with `MEMORY_GUARD=off`, nothing ever waits. Bookkeeping only: the bots, their orders and their stops never ask here.
"""
from __future__ import annotations

import asyncio
import ctypes
import itertools
import os
import sys
import threading
import time

#: Always left free for the bots, the pages and the candles they load (MB); on a small machine 15 % of it.
FLOOR_MB = 600
POLL_SEC = 2.0
#: While a job waits, freed memory is handed back to Linux this often (s) (`give_back`).
GIVE_BACK_SEC = 20.0

_ids = itertools.count(1)
_asked: dict[int, float] = {}  # MB wanted by jobs waiting for room now


class NoRoom(Exception):
    """The memory a job needs did not come free in time. The text is for the person."""


def _meminfo() -> dict[str, float]:
    if os.environ.get("MEMORY_GUARD", "on").strip().lower() in ("off", "0", "false", "no"):
        return {}
    try:
        with open("/proc/meminfo") as fh:
            rows = [line.split() for line in fh]
        return {r[0].rstrip(":"): float(r[1]) / 1024 for r in rows if len(r) >= 2}
    except (OSError, ValueError):
        return {}


def available_mb() -> float | None:
    """Memory a new job could take now; None = not known (nothing waits then)."""
    return _meminfo().get("MemAvailable")


def floor_mb() -> float:
    total = _meminfo().get("MemTotal")
    return min(FLOOR_MB, total * 0.15) if total else FLOOR_MB


def has_room(need_mb: float) -> bool:
    free = available_mb()
    return free is None or free - need_mb >= floor_mb()


def asked_mb() -> float:
    """What other jobs are waiting for now."""
    return sum(_asked.values())


_trimming = threading.Lock()


def give_back() -> bool:
    """Hand memory the app has freed back to Linux. The C library keeps it for itself after a big job (owner's case of
    29 Dec: pritra held 2.4 GB with nothing running, so the next backtest waited for room that never came). Blocking
    (well under a second); changes nothing the app still uses. False where it cannot be done (a Mac, another libc)."""
    if not sys.platform.startswith("linux") or not _trimming.acquire(blocking=False):
        return False
    try:
        return bool(ctypes.CDLL("libc.so.6").malloc_trim(0))
    except (OSError, AttributeError):
        return False
    finally:
        _trimming.release()


def give_back_soon(*_args) -> None:
    """`give_back` in a thread of its own; fits a finished task's done callback (its candles are let go by then)."""
    threading.Thread(target=give_back, name="memory-give-back", daemon=True).start()


def words(free: float | None) -> str:
    return "unknown" if free is None else f"{free / 1024:.1f} GB free" if free >= 1024 else f"{free:.0f} MB free"


async def wait_for_room(need_mb: float, what: str, timeout: float, on_wait=None, stopped=None) -> bool:
    """Wait until `need_mb` fits above the floor. `on_wait(text)` is told what to show while it waits; `stopped()` ends
    the wait (returns False). Raises NoRoom after `timeout` seconds."""
    if has_room(need_mb):
        return True
    key, until = next(_ids), time.monotonic() + timeout
    _asked[key] = need_mb
    trim_at = 0.0
    try:
        while True:
            if stopped is not None and stopped():
                return False
            if time.monotonic() >= trim_at:
                # Often enough by itself: an earlier job's memory is free but not back with Linux yet.
                await asyncio.to_thread(give_back)
                trim_at = time.monotonic() + GIVE_BACK_SEC
            if has_room(need_mb):
                return True
            free = available_mb()
            if time.monotonic() >= until:
                raise NoRoom(
                    f"The server is low on memory ({words(free)}; {what} needs about {need_mb / 1024:.1f} GB "
                    f"and {floor_mb() / 1024:.1f} GB always stays free for the bots). If another heavy job is running, let "
                    "it finish or stop it, then try again; if none is, pick fewer stocks."
                )
            if on_wait is not None:
                on_wait(f"waiting for memory: {words(free)}, {what} needs about {need_mb / 1024:.1f} GB "
                        f"and {floor_mb() / 1024:.1f} GB always stays free for the bots")
            await asyncio.sleep(POLL_SEC)
    finally:
        _asked.pop(key, None)


def view() -> dict:
    info = _meminfo()
    return {"available_mb": round(info["MemAvailable"]) if "MemAvailable" in info else None,
            "total_mb": round(info["MemTotal"]) if "MemTotal" in info else None, "waiting_mb": round(asked_mb())}
