"""Heavy jobs make way for each other before the server runs out of memory (memory_guard.py), and a big Strategy lab run
takes a quarter of the memory (lab_rows.py). Owner's case of 13 Dec: pritra was killed at 4 GB. No orders anywhere."""
from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import json

import pytest

import lab_rows
import lab_worker
import memory_guard as guard
import strategy_lab as lab
import walk_forward as wf
from groww_client import IST
from tests.test_strategy_lab import _synthetic_trades
from tests.test_walk_forward import _base, _tape, book  # noqa: F401 - the fixture


@pytest.fixture()
def memory(monkeypatch):
    """A 4 GB machine whose free memory the test sets."""
    now = {"MemTotal": 4000.0, "MemAvailable": 3000.0}
    monkeypatch.setattr(guard, "_meminfo", lambda: dict(now))
    monkeypatch.setattr(guard, "POLL_SEC", 0.01)
    guard._asked.clear()
    return now


# ---- the guard ----------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_job_waits_until_its_memory_fits_and_says_so(memory):
    assert await guard.wait_for_room(1000, "x", 1)
    memory["MemAvailable"] = 900.0
    said = []
    task = asyncio.create_task(guard.wait_for_room(1000, "this backtest", 5, on_wait=said.append))
    await asyncio.sleep(0.05)
    assert not task.done() and guard.asked_mb() == 1000
    assert "900 MB free" in said[0] and "this backtest" in said[0]
    memory["MemAvailable"] = 1700.0  # 1000 for the job and the 600 that always stay free
    assert await asyncio.wait_for(task, 2)
    assert guard.asked_mb() == 0


@pytest.mark.asyncio
async def test_no_room_in_time_and_stop_end_the_wait(memory):
    memory["MemAvailable"] = 300.0
    with pytest.raises(guard.NoRoom, match="low on memory"):
        await guard.wait_for_room(1000, "x", 0.03)
    assert await guard.wait_for_room(1000, "x", 5, stopped=lambda: True) is False
    assert guard.asked_mb() == 0


@pytest.mark.asyncio
async def test_nothing_waits_where_memory_is_not_known_or_the_guard_is_off(monkeypatch):
    monkeypatch.setenv("MEMORY_GUARD", "off")
    assert guard.available_mb() is None and guard.has_room(10**9)
    assert await guard.wait_for_room(10**9, "x", 0)


@pytest.mark.asyncio
async def test_a_waiting_job_first_asks_for_freed_memory_back(memory, monkeypatch):
    memory["MemAvailable"] = 1200.0
    asked = []

    def give_back():
        asked.append(1)
        memory["MemAvailable"] = 3000.0
        return True

    monkeypatch.setattr(guard, "give_back", give_back)
    said = []
    assert await guard.wait_for_room(700, "this backtest", 5, on_wait=said.append)
    assert asked == [1] and not said  # it starts at once, nothing to wait for
    assert await guard.wait_for_room(700, "x", 5) and asked == [1]  # with room, Linux is not asked


@pytest.mark.asyncio
async def test_the_wait_says_what_stays_free_for_the_bots(memory):
    memory["MemAvailable"] = 1200.0
    said = []
    with pytest.raises(guard.NoRoom, match="pick fewer stocks"):
        await guard.wait_for_room(700, "this backtest", 0.05, on_wait=said.append)
    assert "1.2 GB free" in said[0] and "0.7 GB" in said[0] and "0.6 GB always stays free for the bots" in said[0]


def test_giving_memory_back_never_fails():
    assert guard.give_back() in (True, False)


def test_a_finished_feed_keeps_only_the_stocks_asked_for():
    from replay import ReplayFeed

    tape = _tape(2)
    feed = ReplayFeed({"AAA": tape, "BBB": tape}, dt.datetime(2026, 12, 10, 10, 0, tzinfo=IST))
    before = feed.quote("AAA")[0]
    feed.keep_only(["aaa", "NOT_THERE"])
    assert feed.symbols == ["AAA"] and feed.quote("AAA")[0] == before


# ---- the Strategy lab's rows ----------------------------------------------------------------------------------------


def _file(path, text):
    with gzip.open(path, "wt") as fh:
        fh.write(text)
    return path


def test_the_shared_rows_are_the_same_rows(tmp_path, monkeypatch):
    rows = [{**t, "symbol": f"S{n}", "odd": [1, 1.0, True, None, "1", [1, 2.5], {"a": [1, 1.0]}]}
            for n in range(5) for t in _synthetic_trades()]
    text = json.dumps(rows)
    path = _file(tmp_path / "a.json.gz", text)
    for chunk in (7, 1000, 1 << 20):  # wherever the file is cut
        monkeypatch.setattr(lab_rows, "CHUNK", chunk)
        assert json.dumps(lab_rows.load(path)) == text
    assert json.dumps(lab_rows.Sharer().rows(json.loads(text))) == text
    assert lab_rows.load(_file(tmp_path / "b.json.gz", "[]")) == []
    assert lab_rows.load(_file(tmp_path / "c.json.gz", '{"a": 1}')) is None
    for broken in (text[: len(text) // 2], "", "[{}", "[1]"):
        with pytest.raises(ValueError):
            lab_rows.load(_file(tmp_path / "d.json.gz", broken))


def test_opened_runs_do_not_stay_in_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    room = lab.StrategyLab()
    for name in "abcde":
        _file(lab.trades_path(name), json.dumps([{"symbol": name, "n": i} for i in range(10)]))
        assert len(room.trades_of(name)) == 10
    assert list(room._trades) == ["c", "d", "e"]
    room.trades_of("c")
    assert list(room._trades) == ["d", "e", "c"]  # the last used is last
    monkeypatch.setattr(lab, "KEEP_LOADED_ROWS", 15)
    room.drop_trades(keep="c", budget=15)
    assert list(room._trades) == ["c"]
    _file(lab.trades_path("big"), json.dumps([{"symbol": "big"}] * 40))
    assert len(room.trades_of("big")) == 40  # over the limit by itself: the one open still stays
    room.drop_trades(keep="big", budget=15)
    assert list(room._trades) == ["big"]
    room.drop_trades(budget=0)
    assert not room._trades and len(room.trades_of("big")) == 40
    assert room.trades_of("gone") is None


@pytest.mark.asyncio
async def test_a_search_without_room_says_so_instead_of_starting(tmp_path, memory, monkeypatch):
    monkeypatch.setattr(lab_worker, "ROOM_WAIT_SEC", 0.03)
    memory["MemAvailable"] = 500.0
    path = _file(tmp_path / "run.json.gz", "[]")
    with pytest.raises(lab_worker.SearchStopped, match="low on memory"):
        await lab_worker.recommend(path, {}, None, "NET")
    assert lab_worker._pool is None and not lab_worker._tasks


# ---- the walk-forward search ------------------------------------------------------------------------------------------


def test_a_search_leaves_one_cpu_free(monkeypatch):
    for cpus, most in ((1, 1), (2, 1), (4, 3), (8, 7)):
        monkeypatch.setattr(wf.os, "cpu_count", lambda cpus=cpus: cpus)
        assert wf.max_workers() == most and 1 <= wf.default_workers() <= most


@pytest.mark.asyncio
async def test_the_search_makes_way_and_carries_on(book, memory, monkeypatch):  # noqa: F811
    monkeypatch.setattr(wf, "MIN_DAYS", 4)
    monkeypatch.setattr(wf, "PAUSE_SEC", 0.2)
    tape = _tape(8)
    days = sorted({dt.datetime.fromtimestamp(t, IST).date() for t in tape["ts"]})[-4:]

    async def fetch(symbol, start, end):
        return tape[(tape["ts"] >= start.timestamp()) & (tape["ts"] <= end.timestamp())].reset_index(drop=True)

    job = wf.new_job(bot=1, base=_base(), symbols=["TCS"], first=days[0], last=days[-1],
                     params=[{"field": "candle_minutes", "values": [1, 5]}], sets=[], train=3, test=1, mode="ROLLING",
                     judge="NET", max_candidates=10, workers=1, label="", step="FAST")
    memory["MemAvailable"] = 500.0  # nothing fits at first
    runner = wf.WalkForward()
    runner.start(job, fetch)

    async def until(check, why):
        for _ in range(6000):
            if check():
                return
            await asyncio.sleep(0.02)
        raise AssertionError(f"{why}: {job['status']} {job['note']}")

    await until(lambda: "waiting for memory" in job["note"], "waits before it starts")
    assert runner._pool is None
    memory["MemAvailable"] = 3000.0
    await until(lambda: job["done"] >= 1, "starts by itself")

    # Another job asks for more than is left: the search finishes what it is on and ends its processes.
    other = asyncio.create_task(guard.wait_for_room(2600, "this backtest", 120))
    await until(lambda: runner._pool is None, "makes way")
    assert job["status"] == "RUNNING" and job["note"].startswith("Paused") and job["done"] < 8
    memory["MemAvailable"] = 3300.0  # its processes are gone
    await asyncio.wait_for(other, 5)
    await asyncio.wait_for(runner._task, 240)
    assert job["status"] == "DONE", job["note"]
    assert job["done"] == job["total"] == 8 and all(v is not None for row in job["net"] for v in row)

    # Stop works while it is set aside.
    job["status"], job["net"][1][0] = "STOPPED", None
    memory["MemAvailable"] = 500.0
    runner.resume(job["id"], fetch)
    await until(lambda: "waiting for memory" in job["note"], "waits again")
    runner.stop()
    await asyncio.wait_for(runner._task, 10)
    assert job["status"] == "STOPPED" and not runner.running


# ---- a backtest ------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_backtest_says_it_waits_and_gives_up_in_plain_words(book, memory, monkeypatch):  # noqa: F811
    import replay

    monkeypatch.setattr(replay, "MEMORY_WAIT_SEC", 0.3)
    memory["MemAvailable"] = 400.0
    session = replay.ReplaySession()
    day = dt.date(2026, 12, 10)
    await session.begin(None, ["TCS"], day, dt.time(9, 15), 300)
    await asyncio.sleep(0.1)
    assert session.info()["status"] == "LOADING" and "waiting for memory" in session.info()["waiting"]
    await asyncio.wait_for(session._task, 5)
    assert session.info()["status"] == "ERROR" and "low on memory" in session.info()["error"]
    assert session.info()["waiting"] is None
