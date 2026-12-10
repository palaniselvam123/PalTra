"""Waiting vs executed test (wait_agree.py): read-only arithmetic on saved scans and candles."""
import asyncio
import datetime as dt

import pandas as pd

import wait_agree
from wait_agree import IST, Rule, executed_buy_pct, pick_reads, summarize

DAY = dt.date(2026, 11, 20)


def _ts(h, m):
    return dt.datetime.combine(DAY, dt.time(h, m), tzinfo=IST).timestamp()


def _tape(rising=True, start=(9, 15), minutes=60):
    rows, vol, price = [], 0, 100.0
    t0 = _ts(*start)
    for i in range(minutes):
        o = price
        c = price + (0.5 if rising else -0.5)
        vol += 1000
        rows.append({"ts": int(t0 + 60 * i), "open": o, "high": max(o, c) + 0.1, "low": min(o, c) - 0.1, "close": c, "volume": vol})
        price = c
    return pd.DataFrame(rows)


def test_executed_split_follows_the_candle_shape():
    up = executed_buy_pct(_tape(True), _ts(9, 30), _ts(9, 45))
    down = executed_buy_pct(_tape(False), _ts(9, 30), _ts(9, 45))
    assert up is not None and up > 70
    assert down is not None and down < 30
    # No candles in the window: no reading.
    assert executed_buy_pct(_tape(True), _ts(11, 0), _ts(11, 15)) is None


def test_reads_are_spaced_and_kept_in_hours():
    reads = [(_ts(9, 20), 0.7), (_ts(9, 31), 0.7), (_ts(9, 35), 0.6), (_ts(9, 47), 0.4, None, 5.0),
             (_ts(10, 0), None), (_ts(10, 5), 1.0), (_ts(15, 28), 0.5)]
    got = pick_reads(reads, DAY, 15)
    assert [round(w) for _, w in got] == [70, 40]


def test_summary_counts_agreement():
    pairs = [{"symbol": "A", "day": "2026-11-20", "at": "10:00", "wait": 70, "exec": 65}] * 20 + \
            [{"symbol": "B", "day": "2026-11-20", "at": "10:00", "wait": 30, "exec": 35}] * 15 + \
            [{"symbol": "C", "day": "2026-11-21", "at": "10:00", "wait": 70, "exec": 40}] * 5
    rep = summarize(pairs, Rule(level=60))
    assert rep["sided"] == 40 and rep["agree"] == 35
    assert rep["agree_pct"] == 87.5 and rep["verdict"] == "strong"
    buyers = next(s for s in rep["strong"] if s["side"] == "buyers")
    assert buyers["reads"] == 25 and buyers["agree"] == 20 and buyers["also_level"] == 20
    assert summarize([], Rule())["verdict"] == "few"


def test_run_with_stubs(tmp_path, monkeypatch):
    monkeypatch.setenv("WAIT_AGREE_FILE", str(tmp_path / "wa.json"))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))

    async def fetch(name, start, end):
        return _tape(name == "UP", minutes=375)

    def reads_of(day):
        return {"UP": [(_ts(10, 0), 0.72, 2.0, 50.0)], "DOWN": [(_ts(10, 0), 0.25, 2.0, 40.0)]}

    async def go():
        t = wait_agree.WaitAgree()
        t.start(Rule(days=1, top=10), fetch, saved_days=lambda: [DAY.isoformat()], reads_of=reads_of)
        await t._task
        return t

    t = asyncio.run(go())
    assert t.status == "DONE", t.errors
    assert t.report["pairs"] == 2 and t.report["agree"] == 2
    assert (tmp_path / "wa.json").exists()
