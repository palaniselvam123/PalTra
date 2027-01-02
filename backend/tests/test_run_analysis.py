"""One backtest run looked at closely (run_analysis.py): day / stock P&L, day high / low, every-day losers / winners,
and the auto square-off calculator. Read-only."""
from __future__ import annotations

import datetime as dt
import json

import pytest


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/an.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database
    import run_analysis

    run_analysis._CACHE.clear()
    run_analysis._NO_LOG.clear()
    database.reset_engine()
    database.init_db()
    yield database
    run_analysis._CACHE.clear()
    run_analysis._NO_LOG.clear()
    database.reset_engine()


def _trade(day, sym, at, pnl, reason="MA_CROSS"):
    from models import TradeLog

    h, m = map(int, at.split(":"))
    t = dt.datetime.fromisoformat(day).replace(hour=h, minute=m)
    return TradeLog(date=day, symbol=sym, direction="LONG", qty=10, entry_time=t, entry_price=100, ma_cross_price=100,
                    atr_at_entry=1, sl_trigger_price=99, exit_time=t + dt.timedelta(minutes=20), exit_price=101,
                    exit_reason=reason, gross_pnl=pnl, brokerage_and_taxes=10, net_pnl=pnl - 10, mode="REPLAY", bot=1)


CURVES = {
    # day 1: up to +900 at 10:30, then down to +200
    "2026-11-17": [("09:30", 100.0), ("10:00", 500.0), ("10:30", 900.0), ("11:00", -100.0), ("15:20", 200.0)],
    # day 2: down to -800 at 10:00, close -300
    "2026-11-18": [("09:30", -200.0), ("10:00", -800.0), ("12:00", -300.0)],
}


def _run(database, monkeypatch):
    from models import ReplayRun
    import open_pnl_log

    with database.session_factory()() as s:
        r = ReplayRun(created_at=dt.datetime(2026, 11, 20), start_date="2026-11-17", end_date="2026-11-18", start_time="09:15",
                      symbols="TCS,SBIN,INFY", settings=json.dumps({"bot": 1}), status="FINISHED", days_total=2, days_done=2,
                      days="2026-11-17,2026-11-18")
        s.add(r)
        s.flush()
        for t in [
            _trade("2026-11-17", "TCS", "09:20", 600), _trade("2026-11-17", "SBIN", "10:10", -150),
            _trade("2026-11-17", "INFY", "11:30", -250),
            _trade("2026-11-18", "TCS", "09:25", 100), _trade("2026-11-18", "SBIN", "09:50", -300),
            _trade("2026-11-18", "INFY", "11:00", -100), _trade("2026-11-18", "INFY", "12:30", 0, reason="REPLAY_STOPPED"),
        ]:
            t.run_id = r.id
            s.add(t)
        s.commit()
        rid = r.id
    days = {d: [(m, v, v - 20) for m, v in pts] for d, pts in CURVES.items()}
    monkeypatch.setattr(open_pnl_log, "replay_totals", lambda run_id: days if run_id == rid else {})
    return rid


def test_days_stocks_and_the_day_high_low(db, monkeypatch):
    import run_analysis

    rid = _run(db, monkeypatch)
    out = run_analysis.analyze(rid)
    d1, d2 = out["days"]
    assert (d1["pnl"], d1["trades"], d1["high"], d1["high_at"], d1["low"], d1["low_at"], d1["first"]) == (200, 3, 900, "10:30", -100, "11:00", "HIGH")
    assert (d2["pnl"], d2["trades"], d2["low"], d2["low_at"], d2["first"]) == (-300, 3, -800, "10:00", "HIGH")  # high -200 at 09:30 came first; the stopped row is left out
    s = out["summary"]
    assert s["total"] == -100 and s["green"] == 1 and s["red"] == 1 and s["high_first"] == 2
    assert s["avg_high"] == (900 + -200) / 2 and s["avg_give_back"] == ((900 - 200) + (-200 - -300)) / 2
    stocks = {x["symbol"]: x for x in out["stocks"]}
    assert stocks["TCS"]["always"] == "PROFIT" and stocks["TCS"]["days"] == 2 and stocks["TCS"]["pnl"] == 700
    assert stocks["SBIN"]["always"] == "LOSS" and stocks["INFY"]["always"] == "LOSS"
    assert out["stocks"][0]["symbol"] == "TCS"  # best first
    assert run_analysis.analyze(rid, "net")["days"][0]["pnl"] == 200 - 30
    assert run_analysis.analyze(999_999) is None


def test_winning_and_losing_trades_per_stock_and_price_range(db, monkeypatch):
    import run_analysis
    from models import TradeLog

    rid = _run(db, monkeypatch)
    with db.session_factory()() as s:  # SBIN at 250 (the edge belongs to the range above), TCS at 3,000
        s.query(TradeLog).filter_by(symbol="SBIN").update({"entry_price": 250})
        s.query(TradeLog).filter_by(symbol="TCS", date="2026-11-17").update({"entry_price": 3000})
        s.query(TradeLog).filter_by(symbol="TCS", date="2026-11-18").update({"entry_price": 3100})
        s.commit()
    out = run_analysis.analyze(rid)
    t = out["totals"]  # the row closed by a Stop is left out
    assert (t["trades"], t["wins"], t["losses"], t["flat"], t["profit"], t["loss"], t["pnl"]) == (6, 2, 4, 0, 700, -800, -100)
    st = {x["symbol"]: x for x in out["stocks"]}
    assert (st["TCS"]["wins"], st["TCS"]["losses"], st["TCS"]["profit"], st["TCS"]["loss"]) == (2, 0, 700, 0)
    assert (st["TCS"]["price"], st["TCS"]["price_low"], st["TCS"]["price_high"], st["TCS"]["worst"]) == (3050, 3000, 3100, None)
    assert (st["INFY"]["wins"], st["INFY"]["losses"], st["INFY"]["loss"], st["INFY"]["worst"]) == (0, 2, -350, -250)
    bands = [(b["from"], b["to"], b["stocks"], b["stocks_up"], b["stocks_down"], b["trades"], b["pnl"]) for b in out["price_bands"]]
    assert bands == [(0, 250, 1, 0, 1, 2, -350), (250, 500, 1, 0, 1, 2, -450), (2500, 5000, 1, 1, 0, 2, 700)]
    # Every way of grouping adds up to the same totals, before and after charges.
    for basis in ("gross", "net"):
        o = run_analysis.analyze(rid, basis)
        for key in ("trades", "wins", "losses", "flat", "profit", "loss", "pnl"):
            assert sum(x[key] for x in o["stocks"]) == sum(x[key] for x in o["price_bands"]) == o["totals"][key]
    assert run_analysis.analyze(rid, "net")["totals"]["profit"] == 680


def test_square_off_on_a_target_a_loss_or_a_time(db, monkeypatch):
    import run_analysis

    rid = _run(db, monkeypatch)
    out = run_analysis.square_off(rid, target=800, loss=700)
    d1, d2 = out["days"]
    assert (d1["hit"], d1["at"], d1["pnl"], d1["trades"]) == ("TARGET", "10:30", 900, 2)   # INFY at 11:30 never entered
    assert (d2["hit"], d2["at"], d2["pnl"], d2["trades"]) == ("LOSS", "10:00", -800, 2)
    assert out["total"] == 100 and out["actual"] == -100 and out["change"] == 200 and out["trades"] == 4
    timed = run_analysis.square_off(rid, at="10:00")
    assert [r["pnl"] for r in timed["days"]] == [500, -800] and timed["hits"]["TIME"] == 2
    none = run_analysis.square_off(rid)
    assert none["total"] == none["actual"] and none["hits"]["END"] == 2
    assert run_analysis.square_off(rid, basis="net", target=800)["days"][0]["pnl"] == 880


def test_api_answers_both(db, monkeypatch):
    from fastapi.testclient import TestClient

    from main import app

    rid = _run(db, monkeypatch)
    with TestClient(app) as client:
        got = client.get(f"/api/replay/runs/{rid}/analysis")
        assert got.status_code == 200 and len(got.json()["days"]) == 2
        calc = client.get(f"/api/replay/runs/{rid}/square-off", params={"target": 800, "loss": 700})
        assert calc.status_code == 200 and calc.json()["total"] == 100
        assert client.get(f"/api/replay/runs/{rid}/square-off", params={"at": "late"}).status_code == 422
        assert client.get("/api/replay/runs/999999/analysis").status_code == 404


def test_the_profit_safety_net_keeps_part_of_the_days_best(db, monkeypatch):
    import run_analysis

    rid = _run(db, monkeypatch)
    # Day 1 reaches 500 at 10:00 (start 400): net 70 % of the best; best 900 at 10:30 -> floor 630; 11:00 (-100) hits it.
    out = run_analysis.square_off(rid, net_start=400, net_keep=70)
    d1, d2 = out["days"]
    assert (d1["hit"], d1["at"], d1["pnl"], d1["best"]) == ("NET", "11:00", -100, 900)
    assert d2["hit"] == "END" and out["hits"]["NET"] == 1  # day 2 never reached the start
    # A second level (best >= 800 keeps 90 %): floor 810, same minute.
    two = run_analysis.square_off(rid, net_start=400, net_keep=50, net_start2=800, net_keep2=90)
    assert two["days"][0]["hit"] == "NET" and two["net"]["start2"] == 800
    # The target goes first when both are reached.
    assert run_analysis.square_off(rid, target=800, net_start=400)["days"][0]["hit"] == "TARGET"
    assert run_analysis.square_off(rid)["net"] is None


def test_auto_calculate_finds_rules_from_the_runs_own_highs_and_lows(db, monkeypatch):
    import run_analysis

    rid = _run(db, monkeypatch)
    out = run_analysis.best_rules(rid)
    assert out["days"] == 2 and out["logged_days"] == 2 and out["tried"] > 50
    assert out["baseline"]["total"] == -100
    assert out["levels"]["targets"] and out["levels"]["losses"]  # drawn from the day highs (900, -200) and lows
    top = out["best"][0]
    # Whatever it picks must be what the calculator gives for the same numbers.
    calc = run_analysis.square_off(rid, target=top["target"], loss=top["loss"], at=top["at"],
                                   net_start=top["net_start"], net_keep=top["net_keep"] or 70)
    assert calc["total"] == top["total"] and calc["trades"] == top["trades"]
    assert top["total"] >= out["baseline"]["total"]
    assert any("As run" in line for line in out["answer"])
    assert run_analysis.best_rules(999_999) is None


def test_nice_levels_are_round_amounts():
    import run_analysis

    assert run_analysis._nice(68_955) == 69_000 and run_analysis._nice(12_340) == 12_500 and run_analysis._nice(730) == 700
    assert run_analysis._nice(0.2) == 0.0


def test_stop_and_target_grid(db, monkeypatch):
    import run_analysis

    rid = _run(db, monkeypatch)
    out = run_analysis.grid(rid, targets=[800], losses=[500])
    assert out["targets"] == [800] and out["losses"] == [500] and out["typed"]
    assert out["baseline"]["total"] == -100
    cell = next(c for c in out["cells"] if c["target"] == 800 and c["loss"] == 500)
    # day 1 reaches +900 at 10:30 (target), day 2 falls to −800 at 10:00 (stop)
    assert (cell["total"], cell["target_days"], cell["stop_days"], cell["trades"]) == (100, 1, 1, 4)
    assert cell["gain"] == 200
    assert len(out["cells"]) == 4      # (none, 800) × (none, 500)
    reach = out["reach"]
    assert reach["targets"][0] == {"level": 800, "days": 1, "pct": 50.0}
    assert reach["losses"][0] == {"level": 500, "days": 1, "pct": 50.0}
    # Levels from the day highs / lows when none are typed
    auto = run_analysis.grid(rid)
    assert auto["targets"] and auto["losses"] and not auto["typed"]
    assert out["best"]["total"] >= out["baseline"]["total"]


def test_grid_route(db, monkeypatch):
    from fastapi.testclient import TestClient
    import main

    rid = _run(db, monkeypatch)
    client = TestClient(main.app)
    r = client.get(f"/api/replay/runs/{rid}/square-off/grid?targets=800&losses=500")
    assert r.status_code == 200 and r.json()["baseline"]["total"] == -100
    assert client.get(f"/api/replay/runs/{rid}/square-off/grid?targets=abc").status_code == 400
    assert client.get("/api/replay/runs/99999/square-off/grid").status_code == 404


def test_best_pairs_match_the_analysis_page_and_are_kept(db, monkeypatch):
    import run_analysis
    from models import ReplayRun

    rid = _run(db, monkeypatch)
    page = run_analysis.grid(rid)["best"]
    out = run_analysis.best_pairs([rid, 999_999])
    assert out["pending"] == [] and list(out["pairs"]) == [rid]   # an unknown run is left out
    best = out["pairs"][rid]["best"]
    assert best and {k: page[k] for k in best} == best

    # Kept: a second ask works nothing out again; after charges is its own answer.
    calls = []
    real = run_analysis.grid
    monkeypatch.setattr(run_analysis, "grid", lambda *a, **k: calls.append(a) or real(*a, **k))
    assert run_analysis.best_pairs([rid])["pairs"][rid]["best"] == best and not calls
    net = run_analysis.best_pairs([rid], "net")["pairs"][rid]
    assert len(calls) == 1 and net["best"]["total"] != best["total"]

    # A run that changed (carried on) is worked out again; a playing one is left out.
    with db.session_factory()() as s:
        s.get(ReplayRun, rid).days_done = 3
        s.commit()
    run_analysis.best_pairs([rid])
    assert len(calls) == 2
    with db.session_factory()() as s:
        s.get(ReplayRun, rid).status = "RUNNING"
        s.commit()
    assert run_analysis.best_pairs([rid]) == {"basis": "gross", "pairs": {}, "pending": []}


def test_best_pairs_stop_at_the_time_budget_and_say_what_is_left(db, monkeypatch):
    import open_pnl_log
    import run_analysis

    first = _run(db, monkeypatch)
    second = _run(db, monkeypatch)   # the log now belongs to the second run only
    out = run_analysis.best_pairs([first, second], budget=0)
    assert out["pairs"][first]["best"] is None and out["pending"] == [second]   # no minute log = no pair
    assert run_analysis.best_pairs([first, second])["pending"] == []
    open_pnl_log.delete_replay(second)
    assert open_pnl_log.saved_best([second], "gross") == {}


def test_best_pairs_route_and_the_quantities(db, monkeypatch):
    from fastapi.testclient import TestClient

    import main
    import replay
    from models import TradeLog

    rid = _run(db, monkeypatch)
    with db.session_factory()() as s:
        t = s.query(TradeLog).filter(TradeLog.run_id == rid).first()
        t.qty = 250
        s.commit()
    client = TestClient(main.app)
    assert client.get(f"/api/replay/best-pairs?ids={rid}").json()["pairs"][str(rid)]["best"]
    assert client.get("/api/replay/best-pairs?ids=abc").status_code == 400
    replay._RUN_CACHE.clear()
    row = next(r for r in replay.list_runs() if r["id"] == rid)
    assert row["quantities"] == [{"qty": 10, "trades": 6}, {"qty": 250, "trades": 1}]


def test_the_light_reader_gives_the_logs_own_figures(db):
    import open_pnl_log

    ist = open_pnl_log.IST
    rows = [(dt.datetime(2026, 11, 17, 9, 15 + i, tzinfo=ist),
             {"gross": 10.0 * i, "net": 10.0 * i - 3, "held": 1, "stocks": [], "closed_gross": 5.0, "closed_net": 1.0}) for i in range(5)]
    open_pnl_log.save_replay(7, 1, rows)
    light = open_pnl_log.replay_totals(7)
    full = open_pnl_log.replay_points(7, "2026-11-17")
    assert light["2026-11-17"] == [(p["t"][11:16], p["total_gross"], p["total_net"]) for p in full]
