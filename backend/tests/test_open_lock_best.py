"""Open-profit lock: find the best numbers (open_lock_best.py). Read-only arithmetic on logged days; no order."""
from __future__ import annotations

import open_lock
import open_lock_best as olb


def _point(t: str, stocks: dict, closed: float = 0.0) -> dict:
    rows = [{"symbol": s, "side": "LONG", "entry": 100.0, "gross": g} for s, g in stocks.items()]
    return {"t": f"2026-12-01T{t}", "stocks": rows, "gross": sum(stocks.values()), "total_gross": closed + sum(stocks.values())}


def _day(day: str, path: list[float]) -> dict:
    """One trade whose open P&L walks `path`, closed at its last value."""
    points = [_point(f"10:{i:02d}", {"AAA": v}) for i, v in enumerate(path)]
    points.append(_point(f"10:{len(path):02d}", {}, closed=path[-1]))
    return olb.day_from_points(day, points)


def test_the_lock_closes_at_the_kept_share_of_the_best_and_counts_the_difference():
    d = _day("2026-12-01", [0, 3000, 6000, 4000, 1000])
    out = olb.try_lock([d], (5000, 70, 0, 75))
    row = out["rows"][0]
    # best 6,000 → lock 4,200; 4,000 at 10:03 is under it: closed there instead of at 1,000
    assert row["fires"][0]["at"] == "10:03" and row["close"] == 1000 and row["result"] == 4000
    assert out["totals"]["diff"] == 3000


def test_a_trade_closing_by_itself_takes_its_part_out_of_the_best_as_the_engine_does():
    points = [
        _point("10:00", {"AAA": 4000, "BBB": 2000}),
        _point("10:01", {"BBB": 2100}, closed=4000),  # AAA booked its 4,000: the best drops to 2,000, not a lock
        _point("10:02", {}, closed=6100),
    ]
    d = olb.day_from_points("2026-12-02", points)
    out = olb.try_lock([d], (5000, 70, 0, 75))
    assert not out["rows"][0]["fires"] and out["rows"][0]["result"] == 6100
    # the same arithmetic as the live tracker
    t = open_lock.Tracker()
    t.update({("AAA", 1): 4000, ("BBB", 2): 2000})
    assert t.update({("BBB", 2): 2100}) == (2100, 2100)


def test_find_the_best_numbers_picks_a_set_that_saves_the_give_backs():
    days = [_day(f"2026-11-{10 + i:02d}", [0, 4000 + 500 * i, 7000 + 500 * i, 2000, -500]) for i in range(6)]
    out = olb.best(days, "MOST")
    assert out["days"] == 6 and out["tried"] > 0 and out["beats_hold"]
    top = out["picks"]["MOST"]
    assert top["with_net"] > out["hold"]["total"] and top["closed_early"] >= 5
    assert set(top["rule"]) == {"start", "keep", "start2", "keep2"}


def test_too_few_days_says_so():
    out = olb.best([_day("2026-12-01", [0, 6000, 1000])], "MOST")
    assert out["note"] and out["rows"] == []


def test_api_finds_the_best_lock_numbers_from_a_backtest_run_and_market_days(tmp_path, monkeypatch):
    import datetime as dt

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/lock.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    import open_pnl_log
    from fastapi.testclient import TestClient
    from main import app

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    rows = []
    for n in range(6):
        day = dt.date(2026, 11, 2) + dt.timedelta(days=n)
        for i, v in enumerate([0, 3000, 6000 + 400 * n, 2500, -800]):
            stocks = [{"symbol": "AAA", "side": "LONG", "qty": 10, "entry": 100.0, "ltp": None, "gross": v, "net": v}]
            rows.append((dt.datetime.combine(day, dt.time(10, i), ist),
                         {"gross": v, "net": v, "held": 1, "stocks": stocks, "closed_gross": 0.0, "closed_net": 0.0}))
    open_pnl_log.save_replay(91, 2, rows)
    with TestClient(app) as client:
        assert client.get("/api/open-lock/best?source=replay").status_code == 400
        got = client.get("/api/open-lock/best?desk=2&source=replay&run=91&judge=MOST").json()
        assert got["days"] == 6 and got["rows"] and got["beats_hold"]
        assert got["picks"]["MOST"]["with_net"] > got["hold"]["total"]
        market = client.get("/api/open-lock/best?desk=2&source=market").json()
        assert market["days"] == 0 and market["note"]
    database.reset_engine()
