"""Stock-to-strategy router (strategy_router.py): read-only, no order path."""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

import strategy_router as sr


def _run(rid, strat, days, symbols, pick=False):
    return {"id": rid, "strategy": strat, "strategy_label": f"label {strat}", "days": days, "days_done": len(days),
            "symbols": symbols, "pick": pick}


def test_observations_cut_at_the_decision_time_and_count_quiet_days_as_zero():
    runs = [_run(1, "A", ["2026-11-02", "2026-11-03"], ["X", "Y"]), _run(2, "A", ["2026-11-03"], ["X"]),
            _run(3, "B", ["2026-11-02"], ["Z"], pick=True)]
    trades = [
        {"run_id": 1, "symbol": "X", "date": "2026-11-02", "entry_at": "09:30:00", "gross": 500.0, "net": 450.0},
        {"run_id": 1, "symbol": "X", "date": "2026-11-02", "entry_at": "10:00:00", "gross": 100.0, "net": 90.0},
        {"run_id": 2, "symbol": "X", "date": "2026-11-03", "entry_at": "11:00:00", "gross": -40.0, "net": -50.0},
        {"run_id": 1, "symbol": "X", "date": "2026-11-03", "entry_at": "11:00:00", "gross": 999.0, "net": 999.0},
        {"run_id": 3, "symbol": "Z", "date": "2026-11-02", "entry_at": "09:20:00", "gross": 70.0, "net": 60.0},
    ]
    d = sr.observations(runs, trades, dt.time(9, 45))
    assert d.pnl[("A", "X", "2026-11-02")] == 100.0  # the 09:30 trade was before the decision
    assert d.pnl[("A", "Y", "2026-11-02")] == 0.0  # played, no trade = ₹0
    assert d.pnl[("A", "X", "2026-11-03")] == -40.0  # the newest run of the same strategy wins
    assert d.pnl[("B", "Z", "2026-11-02")] == 0.0  # a pick run's stock counts on the days it traded
    assert ("B", "X", "2026-11-02") not in d.pnl
    assert sr.observations(runs, trades, dt.time(9, 45), basis="net").pnl[("A", "X", "2026-11-02")] == 90.0


def _bars(day, opens_at, closes):
    start = int(dt.datetime.combine(day, dt.time(9, 15), tzinfo=sr_ist()).timestamp())
    return pd.DataFrame({"ts": start + 60 * np.arange(len(closes)), "open": [opens_at] + list(closes[:-1]), "close": closes})


def sr_ist():
    from strategy_lab import IST

    return IST


def test_kind_of_day_reads_only_the_morning():
    day = dt.date(2026, 11, 2)
    up = _bars(day, 100.0, list(np.linspace(100.1, 101.0, 30)) + [90.0] * 60)  # the fall after 09:45 is never read
    assert sr.day_kind(up, 100.0, dt.time(9, 45))[0] == "TREND"
    chop = _bars(day, 100.0, [100.2, 99.8] * 15)
    assert sr.day_kind(chop, 100.0, dt.time(9, 45))[0] == "CHOP"
    assert sr.day_kind(chop, 98.0, dt.time(9, 45))[0] == "GAP"
    assert sr.day_kind(chop.iloc[:0], 100.0, dt.time(9, 45))[0] == "UNKNOWN"


def _world(rng, days=60, edge=True):
    """Stocks X and Y; strategy A wins on trending mornings, B on choppy ones (or both pure noise)."""
    pnl, kinds = {}, {}
    start = dt.date(2026, 8, 3)
    for i in range(days):
        day = (start + dt.timedelta(days=i)).isoformat()
        for sym in ("X", "Y"):
            kind = "TREND" if rng.random() < 0.5 else "CHOP"
            kinds[(sym, day)] = kind
            noise = rng.normal(0, 300, 2)
            if edge:
                a = (800 if kind == "TREND" else -600) + noise[0]
                b = (-500 if kind == "TREND" else 700) + noise[1]
            else:
                a, b = noise
            pnl[("A", sym, day)] = float(a)
            pnl[("B", sym, day)] = float(b)
    return sr.Data(pnl=pnl, labels={"A": "Trend bot", "B": "Chop bot"}), kinds


def test_walk_forward_finds_a_real_kind_of_day_edge():
    data, kinds = _world(np.random.default_rng(1))
    check = sr.walk(data, kinds)
    assert check["verdict"] == "USE", check["why"]
    assert check["router"] > check["base"] and check["halves"][0] > 0 and check["halves"][1] > 0
    # each pick was made before its day was seen: the first scored day comes after some history
    assert check["rows"][0]["day"] > "2026-08-03"


def test_walk_forward_says_not_yet_on_noise():
    data, kinds = _world(np.random.default_rng(2), edge=False)
    assert sr.walk(data, kinds)["verdict"] == "NOT_YET"
    few, fk = _world(np.random.default_rng(3), days=5)
    out = sr.walk(few, fk)
    assert out["verdict"] == "NOT_YET" and "needs" in out["why"]


def test_proposals_point_each_armed_stock_at_a_bot_that_plays_the_strategy():
    data, kinds = _world(np.random.default_rng(4))
    model = sr.Model([(s, sym, kinds[(sym, d)], p) for (s, sym, d), p in data.pnl.items()])
    out = sr.propose(model, data.labels, {"X": [2], "Y": [1]}, {1: "A", 2: "A", 3: "B"}, {1: "PAPER", 2: "PAPER", 3: "LIVE"},
                     {"X": "CHOP", "Y": "TREND"})
    by = {r["symbol"]: r for r in out}
    assert by["X"]["pick"] == "B" and by["X"]["action"] == "MOVE" and by["X"]["targets"] == [3]
    assert by["X"]["target_modes"] == {3: "LIVE"} and by["X"]["gain"] > 0
    assert by["Y"]["pick"] == "A" and by["Y"]["action"] == "KEEP"
    # a stock every strategy loses on goes to no bot
    losers = sr.Model([("A", "Q", "CHOP", -100.0)] * 5 + [("B", "Q", "CHOP", -50.0)] * 5)
    q = sr.propose(losers, {}, {"Q": [1]}, {1: "A"}, {}, {"Q": "CHOP"})[0]
    assert q["pick"] == sr.FLAT and q["action"] == "UNARM"
    # a stock with no backtest: nothing to propose but keep
    none = sr.propose(losers, {}, {"NEW": [1]}, {1: "A"}, {}, {})[0]
    assert none["pick"] == sr.FLAT and none["action"] == "KEEP"


@pytest.mark.asyncio
async def test_the_routes_work_it_out_in_the_background(monkeypatch):
    import asyncio

    import httpx

    import main

    seen = {}

    def fake(decide_at, basis, start, end, configs, modes, armed, today):
        seen.update(decide_at=decide_at, basis=basis, configs=configs)
        return {"check": {"verdict": "NOT_YET"}, "proposals": [], "can_move": False}

    monkeypatch.setattr(sr, "run", fake)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as client:
        r = await client.post("/api/router/run", json={"decide_at": "10:15", "basis": "net"})
        assert r.status_code == 200
        for _ in range(100):
            got = (await client.get("/api/router")).json()
            if got["status"] != "RUNNING":
                break
            await asyncio.sleep(0.02)
        assert got["status"] == "DONE" and got["result"]["can_move"] is False
        assert seen["decide_at"] == "10:15" and seen["basis"] == "net"
        assert (await client.post("/api/router/run", json={"decide_at": "16:00"})).status_code == 422
