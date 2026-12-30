"""Tool score (tool_score.py): saved picks against what the stocks really did. No network, no order."""
from __future__ import annotations

import asyncio
import datetime as dt

import numpy as np
import pandas as pd
import pytest

import tool_score as ts

IST = ts.IST
DAY = dt.date(2026, 12, 8)  # a Tuesday
KEY = DAY.isoformat()


def tape(path, day=DAY, minutes=375) -> pd.DataFrame:
    """1-minute candles whose close at minute i is path(i / 375)."""
    start = int(dt.datetime.combine(day, dt.time(9, 15), tzinfo=IST).timestamp())
    close = np.array([path((i + 1) / 375) for i in range(minutes)], dtype=float)
    opened = np.r_[path(0), close[:-1]]
    return pd.DataFrame({"ts": start + 60 * np.arange(minutes), "open": opened, "high": np.maximum(opened, close),
                         "low": np.minimum(opened, close), "close": close, "volume": np.arange(1, minutes + 1) * 1000})


def up(x):
    return 100 + 4 * x


def down(x):
    return 200 - 8 * x


def turns(x):
    return 100 + (4 * x if x < 0.5 else 4 - 4 * x)


class History:
    """scan_history's reading side, from a list of saved scans."""

    def __init__(self, scans):
        self.scans = [{"id": i, "day": s["as_of"][:10], **s} for i, s in enumerate(scans)]

    def runs(self, day=None, kind=None, limit=500):
        return [{k: v for k, v in s.items() if k != "rows"} for s in self.scans if s["day"] == day and s["kind"] == kind]

    def get(self, i):
        return self.scans[i]

    @staticmethod
    def usable_share(v):
        return None if v in (None, 0, 1) else v


def scan(kind, start, end, rows):
    return {"kind": kind, "as_of": f"{KEY}T{start}+05:30", "finished_at": f"{KEY}T{end}+05:30", "rows": rows}


def strong(symbol, side="BULLISH", passed=6):
    return {"symbol": symbol, "trend": f"STRONG_{side}", "trend_checks": {str(i): i < passed for i in range(7)}}


def test_a_pick_counts_from_the_minute_after_its_scan_finished_and_only_the_first_one():
    picks = ts.Picks({"AAA", "BBB"})
    history = History([
        scan("chop", "11:00:00", "11:02:10", [strong("AAA", passed=7)]),
        scan("chop", "10:00:00", "10:04:50", [strong("AAA"), strong("BBB", "BEARISH", passed=5), strong("ZZZ")]),
        scan("chop", "20:00:00", "20:01:00", [strong("BBB", "BEARISH")]),  # an evening scan is no pick
        scan("cross", "10:30:00", "10:31:00", [{"symbol": "BBB", "state": "CROSSED", "side": "BEARISH"},
                                               {"symbol": "AAA", "state": "APPROACHING", "side": "BULLISH"}]),
    ])
    counts = ts.scan_picks(KEY, picks, history)
    got = {(t, s): (p["at"], p["side"]) for (t, s), p in picks.rows.items()}
    assert got == {("trend", "AAA"): (605, "UP"), ("trend7", "AAA"): (663, "UP"), ("cross", "BBB"): (632, "DOWN")}
    assert picks.outside == {"ZZZ"} and counts == {"chop": 2, "active": 0, "cross": 1}


def test_most_active_and_one_way_so_far_from_the_same_scans():
    rows = lambda i: [  # noqa: E731
        {"symbol": "AAA", "ltp": 100 + i * 0.25, "buy_share": 0.75 if i >= 3 else 0.5, "rvol": 3.0, "bias": "LONG"},
        {"symbol": "BBB", "ltp": 50 + (i % 2), "buy_share": 0.0, "rvol": 1.0, "bias": "NONE"}]
    history = History([scan("active", f"{9 + (20 + 10 * i) // 60:02d}:{(20 + 10 * i) % 60:02d}:00",
                            f"{9 + (20 + 10 * i) // 60:02d}:{(20 + 10 * i) % 60:02d}:30", rows(i)) for i in range(12)])
    picks = ts.Picks({"AAA", "BBB"})
    ts.scan_picks(KEY, picks, history)
    got = {(t, s): (ts.hhmm(p["at"]), p["side"]) for (t, s), p in picks.rows.items()}
    # Buyers from the 4th scan; one way once it has 6 scans, 45 minutes and 1.5 % (the 7th scan, 10:20).
    assert got == {("busy", "AAA"): ("09:21", "UP"), ("pressure", "AAA"): ("09:51", "UP"), ("oneway", "AAA"): ("10:21", "UP")}


def test_news_and_arms_count_from_the_first_minute_they_could_be_traded(monkeypatch, tmp_path):
    import database
    from models import ArmLog

    picks = ts.Picks({"AAA", "BBB", "CCC"})
    item = lambda s, at, tag: {"symbol": s, "at": f"{at}+05:30", "tag": tag, "title": "x"}  # noqa: E731
    ts.news_picks_of(DAY, dt.date(2026, 12, 7), [
        item("AAA", "2026-12-07T19:00:00", "HIGH_POSITIVE"), item("BBB", f"{KEY}T11:00:30", "MEDIUM_NEGATIVE"),
        item("CCC", "2026-12-07T12:00:00", "HIGH_POSITIVE"),   # out while yesterday's market was open
        item("CCC", f"{KEY}T16:00:00", "HIGH_POSITIVE")], picks)
    assert {s: (ts.hhmm(p["at"]), p["side"]) for (_t, s), p in picks.rows.items()} == {"AAA": ("09:20", "UP"), "BBB": ("11:02", "DOWN")}

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/a.db")
    database.reset_engine()
    database.init_db()
    with database.session_factory()() as db:
        for at, name, config_id, action in ((dt.time(9, 1), "AAA", 1, "ARM"), (dt.time(10, 30), "BBB", 4, "ARM"),
                                            (dt.time(11, 0), "CCC", 2, "ARM"), (dt.time(11, 0), "CCC", 1, "UNARM")):
            db.add(ArmLog(at=dt.datetime.combine(DAY, at), config_id=config_id, symbol=name, action=action, source="Manual"))
        db.commit()
    armed = ts.Picks({"AAA", "BBB", "CCC"})
    ts.armed_picks(DAY, armed)
    database.reset_engine()
    assert {s: (ts.hhmm(p["at"]), p["why"], p["side"]) for (_t, s), p in armed.rows.items()} == {
        "AAA": ("09:30", "Bot 1", None), "BBB": ("10:31", "Bot 3", None)}


def test_what_followed_a_pick_and_its_stop():
    d = ts.split_days(tape(up))[DAY]
    truth = ts.day_truth(d, 5)
    assert truth["side"] == "UP" and truth["move"] == pytest.approx(4) and truth["back"] == 0
    assert truth["candles"] == 75 and truth["with"] == 75
    got = ts.outcome(d, 600, "UP", 5)
    assert got["entry"] == pytest.approx(up(45 / 375), abs=0.01) and got["exit"] == pytest.approx(up(360 / 375), abs=0.01)
    assert got["left"] == 63 and got["with"] == 63 and got["worst"] == 0 and got["stops"] == [None] * 5
    wrong = ts.outcome(d, 600, "DOWN", 5)
    assert wrong["pct"] < 0 and wrong["with"] == 0 and wrong["stops"][0] == -0.5 and wrong["stops"][-1] == -3.0
    assert ts.outcome(d, 600, None, 5)["side"] == "UP"  # no side of its own: the way it has moved
    # A minute that opens beyond the stop fills there, not at the stop.
    jump = tape(up)
    jump.loc[jump.index >= 60, ["open", "high", "low", "close"]] += 5
    assert ts.outcome(ts.split_days(jump)[DAY], 600, "DOWN", 5)["stops"][0] < -4
    assert not ts.split_days(tape(up, minutes=200))[DAY].whole


def test_the_side_a_stock_had_moved_never_reads_later_candles():
    whole, cut = tape(turns), tape(turns)
    cut.loc[cut.index >= 45, ["open", "high", "low", "close"]] = 1.0
    a, b = (ts.outcome(ts.split_days(t)[DAY], 600, None, 5) for t in (whole, cut))
    assert a["side"] == b["side"] == "UP" and a["gone"] > 0


def _result():
    history = History([scan("chop", "10:00:00", "10:00:30", [strong("AAA"), strong("BBB", "BEARISH"), strong("CCC")])])
    picks = {KEY: ts.Picks({"AAA", "BBB", "CCC", "DDD"})}
    counts = ts.scan_picks(KEY, picks[KEY], history)
    truth, rows, bench = [], [], []
    for name, path in (("AAA", up), ("BBB", down), ("CCC", turns), ("DDD", up)):
        got = ts.read_stock(name, tape(path), [DAY], picks, 5)
        truth += got[0]
        rows += got[1]
        bench += got[2]
    return {"truth": truth, "picks": rows, "bench": bench, "days": {KEY: counts}, "minutes": 5, "notes": []}


def test_the_score_counts_right_picks_misses_and_the_same_time_comparison():
    out = ts.evaluate(_result())
    assert out["stock_days"] == 4 and out["one_way"] == 3 and out["nobody"] == 1
    t = next(t for t in out["tools"] if t["id"] == "trend")
    assert (t["picks"], t["hits"], t["found"], t["one_way"]) == (3, 2, 2, 3)
    # At 10:00 every stock moves its way so far; 3 of the 4 end one way that way.
    assert t["hit_pct"] == 66.7 and t["fair_pct"] == 75 and t["verdict"] == "FEW"
    assert t["net"] < t["pnl"] and t["net"] == pytest.approx(sum(r["net"] for r in out["rows"]), abs=0.05)
    assert next(r for r in out["one_way_rows"] if r["symbol"] == "DDD")["found"] == []
    row = next(r for r in out["rows"] if r["symbol"] == "BBB")
    assert row["qty"] == int(100_000 // row["entry"]) and row["pnl"] > 0 and row["hit"]
    # The choices change the answer without reading the days again.
    assert ts.evaluate(_result(), min_move=10)["one_way"] == 0
    assert next(t for t in ts.evaluate(_result(), side="DOWN")["tools"] if t["id"] == "trend")["picks"] == 1
    assert next(t for t in ts.evaluate(_result(), latest=590)["tools"] if t["id"] == "trend")["picks"] == 0
    assert next(t for t in ts.evaluate(_result(), top_n=1)["tools"] if t["id"] == "trend")["picks"] == 1
    # The list filters narrow only the list.
    only = ts.evaluate(_result(), show={"tool": "trend", "result": "HIT", "symbol": "bb"})
    assert [r["symbol"] for r in only["rows"]] == ["BBB"] and only["row_count"] == 1 and only["tools"] == out["tools"]
    # A tool that never ran is not blamed for the stocks it could not have seen.
    assert next(t for t in out["tools"] if t["id"] == "pressure")["one_way"] == 0


def test_verdicts():
    base = {"picks": 100, "days": 10, "hit_pct": 30.0, "fair_pct": 20.0, "net": 5.0}
    assert ts.verdict(base)[0] == "GOOD" and ts.verdict({**base, "net": -5.0})[0] == "FINDS"
    assert ts.verdict({**base, "fair_pct": 28.0})[0] == "LUCK" and ts.verdict({**base, "days": 2})[0] == "FEW"


@pytest.mark.asyncio
async def test_a_whole_run_is_kept_and_read_back(monkeypatch, tmp_path):
    import database
    import news_events

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    monkeypatch.setenv("TOOL_SCORE_FILE", str(tmp_path / "score.json.gz"))
    database.reset_engine()
    database.init_db()

    async def news(*_a, **_k):
        return news_events.Found(items=[{"symbol": "DDD", "at": "2026-12-07T18:00:00+05:30", "tag": "HIGH_POSITIVE", "title": "Order won"}])

    monkeypatch.setattr(news_events, "read", news)

    async def fetch(symbol, start, end):  # noqa: ARG001
        if symbol == "BAD":
            raise RuntimeError("no such stock")
        path = {"AAA": up, "BBB": down, "DDD": up}[symbol]
        return pd.concat([tape(path, dt.date(2026, 12, 7)), tape(path)], ignore_index=True)

    job = ts.ToolScore()
    assert not job.view()["ready"]
    history = History([scan("chop", "10:00:00", "10:00:30", [strong("AAA"), strong("BBB", "BEARISH")])])
    job.start(["AAA", "BBB", "DDD", "BAD"], DAY, DAY, 5, fetch, history=history)
    with pytest.raises(RuntimeError):
        job.start(["AAA"], DAY, DAY, 5, fetch, history=history)
    await asyncio.wait_for(job._task, 20)
    assert job.status == "DONE", job.error
    out = ts.evaluate(job.result)
    assert {t["id"]: t["hits"] for t in out["tools"] if t["picks"]} == {"trend": 2, "news": 1}
    assert any("BAD" in n for n in out["notes"])
    again = ts.ToolScore()
    assert again.view()["ready"] and ts.evaluate(again.result) == out
    for bad in ({"symbols": []}, {"symbols": ["AAA"], "day": dt.date(2026, 12, 6)}):
        with pytest.raises(ValueError):
            job.start(bad["symbols"], bad.get("day", DAY), bad.get("day", DAY), 5, fetch)
    database.reset_engine()


def test_routes(monkeypatch, tmp_path):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("TOOL_SCORE_FILE", str(tmp_path / "score.json.gz"))
    import database
    from fastapi.testclient import TestClient

    import main

    database.reset_engine()
    database.init_db()
    monkeypatch.setattr(ts, "_TEST", None)
    client = TestClient(main.app)
    assert client.get("/api/tool-score").json()["ready"] is False
    assert client.get("/api/tool-score/result").status_code == 404
    ts.test().result = _result()
    out = client.get("/api/tool-score/result?min_move=1.5&latest=12:00&amount=50000&stop=1").json()
    assert out["one_way"] == 3 and len(out["tools"]) == len(ts.TOOLS)
    assert client.get("/api/tool-score/result?stop=0.7").status_code == 400
    assert client.post("/api/tool-score/start", json={"symbols": [], "date": KEY, "end_date": KEY}).status_code == 400
    assert client.post("/api/tool-score/start", json={"symbols": ["A"], "date": KEY, "end_date": "2026-12-01"}).status_code == 400
    monkeypatch.setattr(ts, "_TEST", None)
    database.reset_engine()
