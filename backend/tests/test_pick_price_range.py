"""Last price (LTP) range on every pick backtest: trend, Most active, scalp and Bot-ready picks, the API and Resume."""
from __future__ import annotations

import datetime as dt

import pandas as pd

import active_picks as ap
import auto_arm
import scalp_picks
import trend_picks as tp
from tests import test_active_picks as tap
from tests import test_trend_picks as ttp


def test_price_range_cleaning():
    assert tp.price_range(0, 0) == (0.0, 0.0)
    assert tp.price_range(5000, 1000) == (1000.0, 5000.0)  # typed the wrong way round
    assert tp.price_range(-3, "x") == (0.0, 0.0)
    assert tp.price_range(0, 9e9) == (0.0, tp.PRICE_LIMIT)


def test_trend_picks_keep_only_stocks_inside_the_range():
    frames = {"UP": ttp._frame(0.15), "DOWN": ttp._frame(-0.15)}  # both near ₹1,000 at 11:00
    assert {p["symbol"] for p in tp.picks_for_day(frames, ttp.DAY, ttp._rule())} == {"UP", "DOWN"}
    assert tp.picks_for_day(frames, ttp.DAY, ttp._rule(price_min=2000)) == []
    assert {p["symbol"] for p in tp.picks_for_day(frames, ttp.DAY, ttp._rule(price_max=1010))} == {"DOWN"}
    # Filtered before the top N: the stock left out never takes a place.
    assert [p["symbol"] for p in tp.picks_for_day(frames, ttp.DAY, ttp._rule(top_n=1, price_max=1010))] == ["DOWN"]


def test_most_active_picks_keep_only_stocks_inside_the_range():
    frames = {"CHEAP": tap._frame(0.01, 4000, start=100.0), "DEAR": tap._frame(0.01, 3000, start=5000.0)}
    rule = lambda **o: ap.ActivePickRule(pick_time=dt.time(10, 30), top_n=1, min_value_cr=0.0, **o)  # noqa: E731
    assert ap.picks_for_day(frames, tap.DAY, rule())[0]["symbol"] == "CHEAP"
    assert ap.picks_for_day(frames, tap.DAY, rule(price_min=1000))[0]["symbol"] == "DEAR"
    assert ap.picks_for_day(frames, tap.DAY, rule(price_min=1000, price_max=2000)) == []


def test_bot_ready_candidates_keep_only_stocks_inside_the_range():
    frames = {"CHEAP": tap._frame(0.01, 4000, start=100.0), "DEAR": tap._frame(0.01, 3000, start=5000.0)}
    rule = auto_arm.AutoArmRule(source=auto_arm.READY, first=dt.time(9, 30), price_min=1000)
    assert [c["symbol"] for c in auto_arm.ready_candidates(frames, tap.DAY, rule)] == ["DEAR"]
    rule.price_min = 0
    assert [c["symbol"] for c in auto_arm.ready_candidates(frames, tap.DAY, rule)] == ["CHEAP", "DEAR"]


def test_scalp_picks_skip_stocks_outside_the_range(monkeypatch):
    seen = []

    def fake_score(symbol, bars, quote, **kw):
        seen.append(symbol)
        return type("R", (), {"ready": False})()

    monkeypatch.setattr(scalp_picks, "score_row", fake_score)
    frames = {"CHEAP": tap._frame(0.01, 4000, start=100.0), "DEAR": tap._frame(0.01, 3000, start=5000.0)}
    scalp_picks.picks_for_day(frames, tap.DAY, scalp_picks.PickRule(pick_time=dt.time(10, 30), price_max=1000))
    assert seen == ["CHEAP"]


def test_resume_keeps_the_range():
    for kind in ("TREND", "ACTIVE", ""):
        rule = scalp_picks.rule_from_dict({"kind": kind, "price_min": 500, "price_max": 4000})
        assert (rule.price_min, rule.price_max) == (500.0, 4000.0)
    assert tp.TrendPickRule(price_min=1).as_dict()["price_min"] == 1
    assert ap.ActivePickRule(price_max=2).as_dict()["price_max"] == 2
    assert scalp_picks.PickRule(price_max=3).as_dict()["price_max"] == 3


def test_the_api_passes_the_range_to_every_pick_backtest(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/a.db")
    monkeypatch.setenv("TREND_PICKS_AUTO_FILE", str(tmp_path / "auto.json"))
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    import main

    seen = []

    async def fake_begin(broker, names, day, start, speed, end_day=None, settings=None, rule=None, bot=1, bot_name=None):
        seen.append(rule)

    monkeypatch.setattr(main.engine.broker, "token", "test-token", raising=False)
    monkeypatch.setattr(main.replays[1], "begin", fake_begin)
    monkeypatch.setattr(main.replay, "begin", fake_begin)
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda *a, **k: None)
    base = {"date": "2026-10-01", "end_date": "2026-10-02", "universe": ["SBIN"], "price_min": 4000, "price_max": 500}
    with TestClient(main.app) as client:
        assert client.post("/api/replay/trend-picks", json={**base, "pick_time": "11:00"}).status_code == 200
        assert client.post("/api/replay/active-picks", json={**base, "pick_time": "11:00"}).status_code == 200
        assert client.post("/api/replay/scalp-picks", json={**base, "pick_time": "10:00"}).status_code == 200
        assert client.post("/api/replay/trend-picks", json={**base, "price_min": -1}).status_code == 422
        got = client.put("/api/trend-picks/auto", json={"price_min": 2000, "price_max": 100}).json()
        assert (got["price_min"], got["price_max"]) == (100.0, 2000.0)
    assert [(r.kind if hasattr(r, "kind") else "SCALP", r.price_min, r.price_max) for r in seen] == [
        ("TREND", 500.0, 4000.0), ("ACTIVE", 500.0, 4000.0), ("SCALP", 500.0, 4000.0)]
    database.reset_engine()


def test_stock_ranking_tests_only_stocks_priced_inside_the_range(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    monkeypatch.setenv("STOCK_RANK_FILE", str(tmp_path / "rank.json"))
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    import main
    import stock_rank

    played = []
    monkeypatch.setattr(main, "_play_rank", lambda item: played.append(item))
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda *a, **k: None)
    monkeypatch.setattr(main.engine.broker, "token", "test-token", raising=False)

    async def prices(names):
        return {k: v for k, v in {"SBIN": 800.0, "BOSCHLTD": 51000.0, "TCS": 3200.0}.items() if k in names}

    monkeypatch.setattr(main, "_rank_prices", prices)
    body = {"date": "2026-11-02", "end_date": "2026-11-06", "universe": ["SBIN", "BOSCHLTD", "TCS", "NOPRICE"]}
    with TestClient(main.app) as client:
        got = client.post("/api/stock-rank", json={**body, "price_min": 1000, "price_max": 5000}).json()
        assert [s for r in got["runs"] for s in r["symbols"]] == ["TCS"]
        assert got["price_min"] == 1000 and "1 of 4 stocks" in got["price_note"] and "1 without a price" in got["price_note"]
        r = client.post("/api/stock-rank", json={**body, "price_min": 90000})
        assert r.status_code == 400 and "No stock is priced inside the range" in r.json()["detail"]
        all_ = client.post("/api/stock-rank", json=body).json()
        assert len([s for r in all_["runs"] for s in r["symbols"]]) == 4 and "price_note" not in all_
    database.reset_engine()
