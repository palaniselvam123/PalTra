"""Strategy lab search process (lab_worker.py): "Find the best" and "Try every indicator" run outside the bots' process.

`strategy_lab.recommend` tries hundreds of rule sets on a run's base trades. It is pure Python arithmetic, so even in a
thread it held the interpreter the desk, the bots and every page share: the server stopped answering for minutes
(owner's case of 13 Dec). Here it runs in one separate process at a lower CPU priority. The process reads the run's
saved trades from its own file (nothing large goes over the pipe) and ends once no search waits, which gives its memory
back.

One search runs at a time. The same search asked again (a second press, a page that reloaded or gave up waiting) joins
the one already running, and the last `KEEP` answers are kept, so it never starts twice.

Read-only: arithmetic on saved trades, no Groww call, no order path. `LAB_WORKER=off` searches in a thread as before.
"""
from __future__ import annotations

import asyncio
import json
import logging
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import lab_rows
import memory_guard

log = logging.getLogger("sma.labworker")

NICE = 10  # the search yields the CPU to the bots and the pages
KEEP = 6  # finished answers kept in memory
PROCESS_MB = 250  # the search process itself, before it reads the trades
ROOM_WAIT_SEC = 120.0  # how long a search waits for other heavy jobs to make way (memory_guard.py)


class SearchStopped(Exception):
    """The search process ended before it answered (out of memory, or the app is stopping)."""


def enabled() -> bool:
    return os.environ.get("LAB_WORKER", "on").strip().lower() not in ("off", "0", "false", "no")


# ---- search process ----------------------------------------------------------------------------------------------


def _init() -> None:
    try:
        os.nice(NICE)
    except (AttributeError, OSError):
        pass


def _search(path: str, choice: dict, settings: dict | None, judge: str) -> dict:
    import strategy_lab

    rows = lab_rows.load(path)
    if rows is None:
        raise ValueError("That run has no trades.")
    return strategy_lab.recommend(rows, choice, settings, judge)


# ---- main process ------------------------------------------------------------------------------------------------

_pool: ProcessPoolExecutor | None = None
_tasks: dict[str, asyncio.Task] = {}  # searches waiting or running, by key
_done: dict[str, dict] = {}  # the last answers, oldest first


def _key(path: Path, choice: dict, settings: dict | None, judge: str) -> str:
    stat = path.stat()  # a run read again (resumed) is another search
    return json.dumps([str(path), stat.st_mtime_ns, stat.st_size, choice, settings, judge], sort_keys=True, default=str)


async def _run(key: str, path: Path, choice: dict, settings: dict | None, judge: str) -> dict:
    global _pool
    try:
        await memory_guard.wait_for_room(PROCESS_MB + lab_rows.need_mb(path), "this search", ROOM_WAIT_SEC)
    except memory_guard.NoRoom as exc:
        _tasks.pop(key, None)
        raise SearchStopped(str(exc)) from None
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"), initializer=_init)
    pool = _pool
    try:
        got = await asyncio.get_running_loop().run_in_executor(pool, _search, str(path), choice, settings, judge)
    except (BrokenProcessPool, asyncio.CancelledError) as exc:
        log.warning("strategy lab search process stopped: %s", exc)
        if _pool is pool:
            _pool = None
        raise SearchStopped("The search stopped before it finished. Press it again.") from None
    finally:
        _tasks.pop(key, None)
        if not _tasks:
            shutdown()
    _done[key] = got
    for old in list(_done)[:-KEEP]:
        _done.pop(old, None)
    return got


async def recommend(path: Path, choice: dict, settings: dict | None, judge: str) -> dict:
    """`strategy_lab.recommend` on the run saved at `path`, in the search process."""
    key = _key(path, choice, settings, judge)
    if key in _done:
        return _done[key]
    task = _tasks.get(key)
    if task is None:
        task = _tasks[key] = asyncio.create_task(_run(key, path, choice, settings, judge))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # nobody left waiting: not an unread error
    return await asyncio.shield(task)  # a page that went away never ends the search


def shutdown() -> None:
    """End the search process (no search left, or the app is stopping). Safe when it never started."""
    global _pool
    pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
