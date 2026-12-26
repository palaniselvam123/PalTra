"""Past scores (past_scores.py): the scores read only candles closed by the scan, the outcomes only the ones after it."""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest

import past_scores as p
import trend_life
from test_trend_life import DAYS, IST, tape

ROW = {"symbol": "AAA", "trend_checks": {"stack": True, "vwap": False}, "ltp": 1.0}
SCORES = ("hold_pct", "hold_note", "turn_pct", "turn_note", "day_move_pct")


def when(hh, mm):
    return dt.datetime.combine(DAYS[-1], dt.time(hh, mm), IST)


def row(f, at):
    x, side, _ = trend_life.table(trend_life.bars_of(f[f.ts < at.timestamp()]))
    return {**ROW, "trend_side": "BULLISH" if side[-1] > 0 else "BEARISH"}


def bend(f, at, target):
    """The price goes straight to `target` in the 40 minutes after `at` and stays there."""
    g = f.copy()
    late = g.ts >= at.timestamp()
    start = float(g[~late].close.iloc[-1])
    n = late.sum()
    path = [start + (target - start) * min(1.0, (i + 1) / 40) for i in range(n)]
    for c in ("open", "high", "low", "close"):
        g.loc[late, c] = path
    return g


@pytest.mark.parametrize("hh,mm", [(10, 0), (11, 3), (13, 30)])
def test_the_scores_do_not_know_what_happened_next(hh, mm):
    f, at = tape(3), when(hh, mm)
    a = p.score(f, at.isoformat(), row(f, at))
    b = p.score(bend(f, at, 2000.0), at.isoformat(), row(f, at))
    assert {k: a[k] for k in SCORES} == {k: b[k] for k in SCORES}
    assert a["passed"] == 1 and a["of"] == 2


def test_what_happened_next():
    at = when(11, 0)
    f = tape(5, drift=0.02)
    r = row(f, at)
    today = f[f.ts >= when(9, 15).timestamp()]
    first, price = float(today.open.iloc[0]), float(today[today.ts < at.timestamp()].close.iloc[-1])
    way = 1 if r["trend_side"] == "BULLISH" else -1
    on = p.score(bend(f, at, price + way * 60), at.isoformat(), r)
    off = p.score(bend(f, at, price - way * 60), at.isoformat(), r)
    assert on["held"] is True and on["after_pct"] > 0
    assert off["held"] is False and off["crossed_at"] and off["after_pct"] < 0
    if on["turn_pct"] is not None:
        assert on["reversed"] is False and off["reversed"] is True and "11:00" <= off["reversed_at"] <= "11:40"
    assert first > 0


def test_a_day_without_candles_says_so():
    f = tape()
    with pytest.raises(ValueError, match="no candles"):
        p.score(f[f.ts < when(9, 0).timestamp()], when(11, 0).isoformat(), ROW)


def test_the_job_reads_each_stock_and_keeps_going(monkeypatch):
    import strategy_lab

    f, at = tape(3), when(11, 0)

    async def load(symbol, first, last, fetch, today=None):
        assert last == DAYS[-1] and first < last
        if symbol == "BAD":
            return await fetch(symbol, None, None)
        return f

    monkeypatch.setattr(strategy_lab, "load_tape", load)

    async def go():
        s = p.PastScores()
        run = {"id": 7, "kind": "chop", "as_of": at.isoformat(), "rows": [row(f, at), {**ROW, "symbol": "BAD"}]}
        assert s.start(run, None, download=False)["status"] == "RUNNING"
        with pytest.raises(RuntimeError):
            s.start({**run, "id": 8}, None)
        await s._task
        got = s.view(7)
        assert got["status"] == "DONE" and got["done"] == 2 and len(got["rows"]) == 1 and got["errors"][0]["symbol"] == "BAD"
        assert sum(b["stocks"] for b in got["summary"]["hold"]) <= 1 and not s.running
        with pytest.raises(ValueError):
            s.start({**run, "id": 9, "kind": "cross"}, None)
        assert s.view(99)["status"] == "IDLE"

    asyncio.run(go())


def test_the_summary_counts_by_band():
    base = {"hold_note": None, "passed": 7, "of": 7}
    rows = [{**base, "hold_pct": 85, "held": True, "turn_pct": 15, "reversed": False},
            {**base, "hold_pct": 82, "held": False, "turn_pct": 40, "reversed": True},
            {**base, "hold_pct": None, "held": None, "turn_pct": None, "reversed": None, "hold_note": "already turned", "passed": 3}]
    s = p.summarize(rows)
    assert (s["hold"][0]["stocks"], s["hold"][0]["yes"]) == (2, 1)
    assert s["turn"][2]["yes"] == 1 and s["turn"][0]["yes"] == 0 and s["full"] == {"stocks": 2, "yes": 1} and s["turned_already"] == 1
