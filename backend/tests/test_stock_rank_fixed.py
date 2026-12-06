"""Stock ranking with your fixed stocks as batch 1 (owner's request, 6 Dec 2026): find other stocks that do well with the
same strategy, with the fixed stocks' trades reproduced exactly (same entry time, exit and P&L). Nothing is ordered."""
from __future__ import annotations

import datetime as dt
import json

import pytest

import stock_rank as sr


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCK_RANK_FILE", str(tmp_path / "rank.json"))
    return tmp_path


def test_batch_one_is_exactly_the_fixed_stocks_and_they_are_not_tested_twice(store):
    item = sr.new("2026-09-07", "2026-10-30", ["sbin", "TCS", "INFY", "HDFC", "ITC"], 1, 2, True,
                  fixed=["sbin", "TCS"], ref_run=1909, start_time="09:15")
    assert item["runs"][0] == {"time": "your fixed stocks", "symbols": ["SBIN", "TCS"], "run_id": None,
                               "status": "WAITING", "note": "", "fixed": True}
    assert [r["symbols"] for r in item["runs"][1:]] == [["INFY", "HDFC"], ["ITC"]]
    assert [r["time"] for r in item["runs"][1:]] == ["3-4", "5-5"]
    assert item["ref_run"] == 1909 and item["fixed"] == ["SBIN", "TCS"] and item["universe"] == 5
    plain = sr.new("2026-09-07", "2026-10-30", ["A", "B"], 1, 24, True)
    assert "ref_run" not in plain and plain["runs"][0]["fixed"] is False


def _trade(entry="2026-10-07 12:15:00", exit_="2026-10-07 13:05:00", net=10000.0, **over):
    return {"side": "LONG", "qty": 100, "entry": entry, "exit": exit_, "entry_price": 500.0, "exit_price": 601.0,
            "net": net, "gross": net + 50, "reason": "MA_CROSS", **over}


def test_match_is_trade_by_trade():
    ref = {"SBIN": [_trade()], "TCS": [_trade(), _trade(entry="2026-10-08 10:00:00")]}
    same = sr.match(ref, {"SBIN": [_trade()], "TCS": [_trade(), _trade(entry="2026-10-08 10:00:00")]})
    assert same["matched"] == 2 and same["answer"].startswith("Exact match")
    late = sr.match(ref, {"SBIN": [_trade(exit_="2026-10-07 13:10:00", net=9000.0)], "TCS": [_trade()]})
    rows = {r["symbol"]: r for r in late["rows"]}
    assert not rows["SBIN"]["same"] and "exit 2026-10-07 13:05:00 in your run, 2026-10-07 13:10:00 here" in rows["SBIN"]["diff"]
    assert "1 more trade(s) your run, first at 2026-10-08 10:00:00" == rows["TCS"]["diff"]
    assert late["matched"] == 0 and "0 of 2" in late["answer"]


def _db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    import database

    database.reset_engine()
    database.init_db()
    return database


def _log(s, run_id, symbol, entry_hm, net, exit_reason="MA_CROSS"):
    from models import TradeLog

    s.add(TradeLog(date="2026-10-07", symbol=symbol, direction="LONG", qty=100, ma_cross_price=500.0, atr_at_entry=1.0,
                   sl_trigger_price=495.0, entry_time=dt.datetime(2026, 10, 7, *entry_hm), entry_price=500.0,
                   exit_time=dt.datetime(2026, 10, 7, 14, 0), exit_price=505.0, gross_pnl=net + 50, net_pnl=net,
                   mode="REPLAY", run_id=run_id, exit_reason=exit_reason))


def test_view_shows_the_match_once_batch_one_is_done(store, tmp_path, monkeypatch):
    database = _db(tmp_path, monkeypatch)
    from models import ReplayRun

    with database.session_factory()() as s:
        for rid in (1909, 2001):
            s.add(ReplayRun(id=rid, created_at=dt.datetime(2026, 12, 6), start_date="2026-10-07", end_date="2026-10-07",
                            symbols="SBIN,TCS", settings=json.dumps({"bot": 1}), status="FINISHED"))
        _log(s, 1909, "SBIN", (12, 15), 10000.0)
        _log(s, 2001, "SBIN", (12, 15), 10000.0)
        _log(s, 1909, "TCS", (11, 0), 500.0)
        _log(s, 2001, "TCS", (11, 5), 400.0)
        _log(s, 2001, "TCS", (14, 0), -1.0, exit_reason="REPLAY_STOPPED")  # a stopped replay's cut trade: not counted
        s.commit()
    item = sr.new("2026-10-07", "2026-10-07", ["SBIN", "TCS", "INFY"], 1, 24, True, fixed=["SBIN", "TCS"], ref_run=1909)
    assert "match" not in sr.view(item)  # batch 1 not played yet
    item["runs"][0].update(run_id=2001, status="DONE")
    got = sr.view(item)
    rows = {r["symbol"]: r for r in got["match"]["rows"]}
    assert rows["SBIN"]["same"] and rows["SBIN"]["net"] == 10000.0
    assert not rows["TCS"]["same"] and "entry 2026-10-07 11:00:00" in rows["TCS"]["diff"]
    assert {r["symbol"]: r["fixed"] for r in got["rows"]} == {"SBIN": True, "TCS": True}
    database.reset_engine()


def test_the_api_takes_its_days_bot_and_stocks_from_the_fixed_run_and_refuses_runs_it_cannot_reproduce(store, tmp_path, monkeypatch):
    database = _db(tmp_path, monkeypatch)
    from fastapi.testclient import TestClient

    import main
    from models import ReplayRun

    with database.session_factory()() as s:
        s.add(ReplayRun(id=1, created_at=dt.datetime(2026, 12, 6), start_date="2026-09-07", end_date="2026-10-30",
                        start_time="09:15", symbols="SBIN,TCS", settings=json.dumps({"bot": 2, "play_handoffs": False}),
                        status="FINISHED"))
        s.add(ReplayRun(id=2, created_at=dt.datetime(2026, 12, 6), start_date="2026-10-01", end_date="2026-10-01",
                        symbols="SBIN", settings=json.dumps({"bot": 1, "scalp_pick": {"kind": "AUTOARM"}}), status="FINISHED"))
        s.add(ReplayRun(id=3, created_at=dt.datetime(2026, 12, 6), start_date="2026-10-01", end_date="2026-10-01",
                        symbols=",".join(f"S{i}" for i in range(30)), settings=json.dumps({"bot": 1}), status="FINISHED"))
        s.add(ReplayRun(id=4, created_at=dt.datetime(2026, 12, 6), start_date="2026-10-01", end_date="2026-10-01",
                        symbols="SBIN", settings=json.dumps({"bot": 1}), status="STOPPED"))
        s.commit()
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda *a, **k: None)
    played = []
    monkeypatch.setattr(main, "_play_rank", lambda item: played.append(item))
    monkeypatch.setattr(main, "parse_replay_range", lambda a, b, allow_today=False: (dt.date.fromisoformat(a), dt.date.fromisoformat(b)))
    monkeypatch.setattr(main.engine.broker, "token", "x", raising=False)
    base = {"date": "2026-11-01", "end_date": "2026-11-05", "universe": ["INFY", "TCS"], "bot": 1}
    with TestClient(main.app) as client:
        assert client.post("/api/stock-rank", json={**base, "fixed_run": 2}).status_code == 400  # a pick run
        assert client.post("/api/stock-rank", json={**base, "fixed_run": 3}).status_code == 400  # over 24 stocks
        assert client.post("/api/stock-rank", json={**base, "fixed_run": 4}).status_code == 400  # did not finish
        assert client.post("/api/stock-rank", json={**base, "fixed_run": 99}).status_code == 404
        got = client.post("/api/stock-rank", json={**base, "fixed_run": 1}).json()
    assert (got["start_date"], got["end_date"], got["bot"], got["play_handoffs"]) == ("2026-09-07", "2026-10-30", 2, False)
    assert [r["symbols"] for r in got["runs"]] == [["SBIN", "TCS"], ["INFY"]]
    assert got["ref_run"] == 1 and played and played[0]["id"] == got["id"]
    database.reset_engine()


def test_every_batch_plays_the_fixed_runs_saved_settings():
    import main

    saved = {"bot": 1, "sma_fast": 9, "sma_slow": 50, "use_density": True, "density_min_pct": 30, "run_note": "old"}
    item = {"id": 7, "fixed": ["SBIN", "TCS"]}
    ref = {"id": 1909, "settings": saved}
    one = main._rank_batch_settings(item, ["SBIN", "TCS"], ref)
    assert one["tuned"] == {"from_run": 1909, "changes": {}}  # replayed as saved, never the bot's current row
    assert one["density_min_pct"] == 30 and one["sma_slow"] == 50 and one["origin"] == "stock_rank"
    assert one["run_note"] == "Stock ranking #7: your fixed stocks again with run #1909's settings"
    other = main._rank_batch_settings(item, ["INFY"], ref)
    assert other["run_note"] == "Stock ranking #7: 1 other stocks with run #1909's settings"
