"""Best stocks across backtests (stock_leaders.py): strategies grouped, re-runs counted once, filters, the API."""
from __future__ import annotations

import datetime as dt
import json

import pytest

import stock_leaders as sl

D = ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15"]


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/leaders.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    yield database
    database.reset_engine()


def _store(database, days, trades: dict[str, list[float]], settings, done=None, stopped_day=None):
    """One run; `trades` = stock → P&L per day (one trade a day, qty 10 at ₹100)."""
    from models import ReplayRun, TradeLog

    with database.session_factory()() as s:
        r = ReplayRun(created_at=dt.datetime(2026, 10, 20, 16, 0), start_date=days[0], end_date=days[-1], start_time="09:15",
                      symbols=",".join(trades), settings=json.dumps(settings), status="FINISHED", days_total=len(days),
                      days_done=len(days) if done is None else done, days=",".join(days))
        s.add(r)
        s.commit()
        for symbol, per_day in trades.items():
            for d, pnl in zip(days, per_day):
                t = dt.datetime.fromisoformat(f"{d}T10:00:00")
                s.add(TradeLog(date=d, symbol=symbol, direction="LONG", qty=10, entry_time=t, entry_price=100.0,
                               ma_cross_price=100.0, atr_at_entry=1.0, sl_trigger_price=99.0,
                               exit_time=t + dt.timedelta(minutes=30), exit_price=100.0 + pnl / 10,
                               exit_reason="REPLAY_STOPPED" if d == stopped_day else "MA_CROSS", gross_pnl=pnl,
                               brokerage_and_taxes=2.0, net_pnl=pnl - 2.0, mode="REPLAY", bot=int(settings.get("bot", 1)),
                               run_id=r.id))
        s.commit()
        return r.id


def test_strategies_group_runs_and_a_rerun_counts_once(db):
    atr = {"bot": 1, "use_stop": True, "stop_type": "ATR", "candle_minutes": 5}
    old = _store(db, D, {"TCS": [-50, -50, -50, -50], "INFY": [10, -5, 10, 10]}, {**atr, "qty": 5})
    new = _store(db, D, {"TCS": [40, 30, 20, 10], "INFY": [10, -5, 10, 10]}, {**atr, "qty": 50})  # same strategy, qty differs
    tsl = _store(db, D[:2], {"TCS": [5, 5], "SBIN": [-10, -10]}, {"bot": 2, "use_stop": True, "stop_type": "TSL", "candle_minutes": 5})
    runs = sl.all_runs()
    by = {r["id"]: r for r in runs}
    assert by[old]["strategy"] == by[new]["strategy"] != by[tsl]["strategy"]
    assert by[old]["strategy_label"] == "SMA 9/21 cross · 5-min · ATR stop"
    opts = sl.options(runs)
    assert {s["runs"] for s in opts["strategies"]} == {2, 1} and opts["bots"] == [1, 2]
    atr_opt = next(s for s in opts["strategies"] if s["id"] == by[old]["strategy"])
    assert atr_opt["base"] == "SMA 9/21 cross · 5-min · ATR stop" and atr_opt["version"] == 1
    assert atr_opt["run_ids"] == [new, old] and atr_opt["first_day"] == D[0] and atr_opt["last_day"] == D[-1] and atr_opt["bots"] == [1]

    out = sl.analyze(runs, sl.load_trades([old, new, tsl]))
    rows = {r["symbol"]: r for r in out["rows"]}
    # The newer ATR run replaces the older one on the same days; the TSL strategy counts apart.
    assert rows["TCS"]["pnl"] == 100 + 10 and rows["TCS"]["days"] == 4 and rows["TCS"]["trades"] == 6
    assert rows["TCS"]["runs"] == 2 and rows["TCS"]["runs_green"] == 2 and rows["TCS"]["strategies_green"] == 2
    assert rows["TCS"]["steady"] and rows["TCS"]["verdict"] in ("STRONG", "GOOD")
    assert rows["INFY"]["green_days"] == 3 and rows["INFY"]["red_streak"] == 1 and not rows["INFY"]["steady"]
    assert rows["SBIN"]["verdict"] == "FEW" and rows["SBIN"]["pnl"] == -20
    assert out["rows"][0]["symbol"] == "TCS" and out["summary"]["steady"] == 1
    assert rows["TCS"]["daily"][0] == ["2026-10-12", 45.0]

    # Filters: one strategy, dates, a bot; net basis.
    only_tsl = sl.pick_runs(runs, strategies=[by[tsl]["strategy"]])
    assert [r["id"] for r in only_tsl] == [tsl]
    assert [r["id"] for r in sl.pick_runs(runs, bots=[1])] == [new, old]
    net = sl.analyze(runs, sl.load_trades([new]), start=D[1], end=D[2], basis="net")
    assert {r["symbol"]: r["pnl"] for r in net["rows"]} == {"TCS": 46.0, "INFY": 1.0}


def test_unfinished_days_and_stopped_trades_are_left_out(db):
    run = _store(db, D, {"TCS": [10, 10, 10, 10]}, {"bot": 1}, done=2, stopped_day=D[1])
    runs = sl.all_runs()
    rows = sl.analyze(runs, sl.load_trades([run]))["rows"]
    assert rows[0]["days"] == 1 and rows[0]["pnl"] == 10


def test_api_serves_options_and_rows(db):
    _store(db, D, {"TCS": [10, 20, 5, 15]}, {"bot": 1, "favorite": True})
    _store(db, D, {"INFY": [-10, -20, 5, -15]}, {"bot": 3})
    from fastapi.testclient import TestClient
    from main import app

    client = TestClient(app)
    opts = client.get("/api/replay/stock-leaders/options").json()
    assert opts["first"] == D[0] and opts["last"] == D[-1] and len(opts["runs"]) == 2
    got = client.get("/api/replay/stock-leaders").json()
    assert [r["symbol"] for r in got["rows"]] == ["TCS", "INFY"] and got["rows"][1]["pnl"] == -40
    assert [r["symbol"] for r in client.get("/api/replay/stock-leaders?starred=true").json()["rows"]] == ["TCS"]
    assert [r["symbol"] for r in client.get("/api/replay/stock-leaders?bots=3").json()["rows"]] == ["INFY"]
    assert client.get(f"/api/replay/stock-leaders?start={D[2]}&end={D[3]}&min_days=2").json()["rows"][0]["days"] == 2
    assert client.get("/api/replay/stock-leaders?start=2026/10/12").status_code == 400
    assert client.get(f"/api/replay/stock-leaders?start={D[3]}&end={D[0]}").status_code == 400
