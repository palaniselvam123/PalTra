"""Stock-wise safety net (stock_net.py): each stock's best net / exit time from its own past P&L curves."""
from __future__ import annotations

import pnl_dashboard
import stock_net

GRID = pnl_dashboard.GRID


def _curve(points: dict[str, float]) -> list[float]:
    """A whole-session curve that steps to each value at its time."""
    out, value = [], 0.0
    marks = sorted(points.items())
    for t in GRID:
        while marks and marks[0][0] <= t:
            value = marks.pop(0)[1]
        out.append(value)
    return out


def _built(key: str, stocks: dict[str, list[float]]) -> dict:
    return {"key": key, "first": GRID[0], "last": GRID[-1], "stocks": stocks}


def test_days_are_split_per_stock_and_the_newest_run_wins():
    peak = _curve({"10:00": 5000, "14:00": -1000})
    flat = [0.0] * len(GRID)
    built = [
        _built("3:2026-11-02", {"AAA": peak, "BBB": flat}),
        _built("7:2026-11-02", {"AAA": _curve({"10:00": 100})}),  # the same day played again later: this one counts
        _built("3:2026-11-03", {"aaa": peak}),
    ]
    got = stock_net.stock_days(built, GRID)
    assert set(got) == {"AAA"}, "a stock with no P&L that day is left out"
    assert [d["day"] for d in got["AAA"]] == ["2026-11-02", "2026-11-03"]
    assert got["AAA"][0]["curve"][-1] == 100 and got["AAA"][1]["curve"][-1] == -1000
    assert got["AAA"][0]["times"][0] == "09:15"


def test_a_stock_that_gives_its_profit_back_gets_a_net_and_a_steady_one_is_held():
    days = [f"2026-11-{d:02d}" for d in range(2, 12)]
    gives_back = _curve({"10:00": 6000, "11:00": 8000, "13:00": 2000, "15:00": -3000})
    steady = _curve({"10:00": 1000, "12:00": 3000, "15:00": 6000})
    built = [_built(day, {"GIVER": gives_back, "STEADY": steady, "NEWONE": steady if i < 2 else [0.0] * len(GRID)})
             for i, day in enumerate(days)]
    out = stock_net.analyze(stock_net.stock_days(built, GRID), "MOST", ["GIVER", "STEADY", "NEWONE", "NOPE"])
    rows = {r["symbol"]: r for r in out["rows"]}
    giver = rows["GIVER"]
    assert giver["verdict"] in ("NET", "TIME") and giver["hold"]["total"] == -30000
    assert giver["pick"]["total"] > 0 and giver["pick"]["diff"] > 30000 and giver["pick"]["closed_early"] == 10
    assert giver["pick"]["rule"]["start"] > 0 and 0 < giver["pick"]["rule"]["keep"] <= 100
    # Its best fixed exit time is while it was at its top.
    assert "11:00" <= giver["time"]["at"] < "13:00" and giver["time"]["total"] == 80000
    assert rows["STEADY"]["verdict"] == "HOLD" and rows["STEADY"]["hold"]["total"] == 60000
    assert rows["NEWONE"]["verdict"] == "FEW" and rows["NEWONE"]["days"] == 2
    assert out["missing"] == ["NOPE"]
    assert out["totals"]["judged"] == 2 and out["totals"]["hold"] == 30000 and out["totals"]["diff"] > 30000
    assert [r["symbol"] for r in out["rows"]][0] == "GIVER" and out["answer"]


def test_each_stock_carries_its_days_and_they_add_up_to_its_totals():
    days = [f"2026-11-{d:02d}" for d in range(2, 12)]
    gives_back = _curve({"10:00": 6000, "11:00": 8000, "13:00": 2000, "15:00": -3000})
    built = [_built(day, {"GIVER": gives_back, "NEWONE": gives_back if i < 2 else [0.0] * len(GRID)})
             for i, day in enumerate(days)]
    out = stock_net.analyze(stock_net.stock_days(built, GRID), "MOST")
    rows = {r["symbol"]: r for r in out["rows"]}
    giver = rows["GIVER"]
    dr = giver["day_rows"]
    assert [r["day"] for r in dr] == days
    first = dr[0]
    assert first["close"] == -3000 and first["best"] == 8000 and first["best_at"] == "11:00"
    assert first["low"] == -3000 and first["low_at"] == "15:00"
    # The net's days and the best exit time's days add up to the card's totals for that stock.
    assert sum(r["close"] for r in dr) == giver["hold"]["total"]
    assert round(sum(r["net"] for r in dr), 2) == giver["pick"]["total"]
    assert sum(1 for r in dr if r["net_kind"]) == giver["pick"]["closed_early"]
    assert all(r["net_at"] for r in dr if r["net_kind"])
    assert sum(r["at_time"] for r in dr) == giver["time"]["total"]
    # Too few days: no net picked, the days are still listed.
    few = rows["NEWONE"]
    assert few["verdict"] == "FEW" and len(few["day_rows"]) == 2 and few["day_rows"][0]["net"] is None


def test_api_needs_records_and_reads_them(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "open_pnl.db"))
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main

    with TestClient(main.app) as client:
        none = client.get("/api/stock-net/best", params={"scope": "ALL"})
        assert none.status_code == 400 and "backtest" in none.json()["detail"]
        assert client.get("/api/stock-net/best", params={"runs": "x"}).status_code == 400
        days = [f"2026-11-{d:02d}" for d in range(2, 9)]
        curve = _curve({"10:00": 6000, "13:00": -2000})
        monkeypatch.setattr(main, "_dash_replay_days", lambda runs, basis, weekdays, qty=0: [
            _built(f"{runs[0]}:{day}", {"GIVER": curve}) for day in days])
        ok = client.get("/api/stock-net/best", params={"runs": "4", "scope": "ALL", "judge": "MOST"})
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["runs"] == [4] and body["rows"][0]["symbol"] == "GIVER" and body["rows"][0]["armed"] is False
        assert body["rows"][0]["verdict"] in ("NET", "TIME")
    database.reset_engine()
