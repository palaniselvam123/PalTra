"""Strategy lab searches run in their own process (lab_worker.py): the server's loop keeps answering meanwhile, the same
search is never started twice, and the answer is the one `strategy_lab.recommend` gives. Arithmetic only, no orders."""
from __future__ import annotations

import asyncio
import gzip
import json
import time

import pytest

import lab_worker
import strategy_lab as lab
from tests.test_strategy_lab import _synthetic_trades

CHOICE = {"entries": [], "exits": ["cross"], "stop": "NONE"}


@pytest.fixture(autouse=True)
def _clean():
    lab_worker._done.clear()
    yield
    lab_worker.shutdown()


def _save(tmp_path, rows):
    path = tmp_path / "run.json.gz"
    with gzip.open(path, "wt") as fh:
        json.dump(rows, fh)
    return path


@pytest.mark.asyncio
async def test_same_answer_and_the_loop_keeps_answering(tmp_path):
    rows = json.loads(json.dumps([{**t, "symbol": f"S{n}"} for n in range(60) for t in _synthetic_trades()]))
    path = _save(tmp_path, rows)
    late = []

    async def beat():
        while True:
            t0 = time.monotonic()
            await asyncio.sleep(0.02)
            late.append(time.monotonic() - t0 - 0.02)

    heart = asyncio.create_task(beat())
    got = await lab_worker.recommend(path, CHOICE, None, "NET")
    heart.cancel()
    assert json.loads(json.dumps(got)) == json.loads(json.dumps(lab.recommend(rows, CHOICE, None, "NET")))
    assert late and max(late) < 1.0
    assert lab_worker._pool is None, "the process ends with its last search and gives its memory back"


@pytest.mark.asyncio
async def test_a_repeat_press_joins_and_a_closed_page_does_not_end_it(tmp_path, monkeypatch):
    path = _save(tmp_path, [])
    runs = []
    gate = asyncio.Event()

    async def fake(key, *_args):
        runs.append(key)
        await gate.wait()
        lab_worker._tasks.pop(key, None)
        lab_worker._done[key] = {"n": len(runs)}
        return lab_worker._done[key]

    monkeypatch.setattr(lab_worker, "_run", fake)
    first = asyncio.create_task(lab_worker.recommend(path, CHOICE, None, "NET"))
    second = asyncio.create_task(lab_worker.recommend(path, CHOICE, None, "NET"))
    await asyncio.sleep(0.01)
    first.cancel()  # the page was closed
    gate.set()
    assert await second == {"n": 1}
    assert await lab_worker.recommend(path, CHOICE, None, "NET") == {"n": 1}  # kept: not searched again
    assert len(runs) == 1
    assert await lab_worker.recommend(path, CHOICE, None, "ROC") == {"n": 2}


@pytest.mark.asyncio
async def test_a_dead_process_says_so_and_the_next_search_works(tmp_path, monkeypatch):
    from concurrent.futures.process import BrokenProcessPool

    path = _save(tmp_path, [])

    class Dead:
        def submit(self, *_a, **_k):
            raise BrokenProcessPool("killed")

        def shutdown(self, **_k):
            pass

    monkeypatch.setattr(lab_worker, "_pool", Dead())
    with pytest.raises(lab_worker.SearchStopped):
        await lab_worker.recommend(path, CHOICE, None, "NET")
    assert lab_worker._pool is None and not lab_worker._tasks
