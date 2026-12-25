"""Cross scan backtest (cross_picks.py): saved Cross scans traded from the minute they finished, days without one
worked out from the candles with no look-ahead, and a replay that trades each stock only from its own minute.
Practice money, no network, no order."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import cross_picks
import cross_scan
import main
import run_source
import scalp_picks
from tests.test_cross_scan import DAY, FALL_THEN_RISE, _at, _minutes, _path

IST = cross_picks.IST
Rule = cross_picks.CrossPickRule


def _row(symbol, state="APPROACHING", side="BULLISH", away=10.0, ltp=500.0, ago=None):
    return {"symbol": symbol, "state": state, "side": side, "minutes_to_cross": away if state == "APPROACHING" else None,
            "crossed_candles_ago": ago, "ltp": ltp}


def _scan(start, end, rows, minutes=5):
    return {"as_of": f"2026-10-08T{start}+05:30", "finished_at": f"2026-10-08T{end}+05:30", "minutes": minutes,
            "rows": rows, "meta": {"sma_fast": 9, "sma_slow": 21}}


def test_a_saved_scan_is_traded_from_the_minute_after_it_finished_soonest_cross_first():
    scan = _scan("10:15:00", "10:18:40", [_row("LATE", away=30), _row("SOON", away=4), _row("DONE", state="CROSSED", ago=0)])
    picks, note = cross_picks.from_scans([scan], Rule())
    assert [(p["symbol"], p["at"]) for p in picks] == [("SOON", "10:19"), ("LATE", "10:19")]
    assert "10:15" in note and picks[0]["side"] == "LONG" and picks[0]["source"] == "Cross scan"


def test_a_stock_counts_from_the_first_scan_that_listed_it_and_the_day_stops_at_top_n():
    scans = [_scan("11:00:00", "11:02:00", [_row("A", away=1), _row("B", away=2), _row("C", away=3)]),
             _scan("10:00:00", "10:02:00", [_row("A", away=9)])]
    picks, _ = cross_picks.from_scans(scans, Rule(top_n=2))
    assert [(p["symbol"], p["at"]) for p in picks] == [("A", "10:03"), ("B", "11:03")]


@pytest.mark.parametrize("change, left", [
    ({"side": "BEARISH"}, ["BEAR"]), ({"within_min": 5}, ["BULL"]), ({"state": "CROSSED"}, ["X"]),
    ({"price_min": 600}, ["BEAR"]), ({"state": "ANY"}, ["BULL", "BEAR", "X"]),
])
def test_filters(change, left):
    rows = [_row("BULL", away=3), _row("BEAR", side="BEARISH", away=20, ltp=700), _row("X", state="CROSSED", ago=1)]
    picks, _ = cross_picks.from_scans([_scan("10:00:00", "10:01:00", rows)], Rule(**change))
    assert [p["symbol"] for p in picks] == left


def test_scans_outside_the_times_or_on_another_candle_are_not_used():
    early, evening = _scan("09:20:00", "09:22:00", [_row("A")]), _scan("20:00:00", "20:02:00", [_row("A")])
    assert cross_picks.from_scans([early, evening], Rule())[0] is None
    picks, note = cross_picks.from_scans([_scan("10:00:00", "10:02:00", [_row("A")], minutes=15)], Rule())
    assert picks is None and "15-minute" in note
    # A usable scan with nothing that passes is an empty day, not a day to work out again.
    assert cross_picks.from_scans([_scan("10:00:00", "10:02:00", [])], Rule())[0] == []


def test_worked_out_from_the_candles_matches_the_scan_and_never_reads_later_candles():
    frame = _minutes(_path(FALL_THEN_RISE))
    now = _at(12, 0)
    known = frame[frame["ts"] + 60 <= now.timestamp()]
    want = cross_scan.scan_one("TCS", known, 9, 21, 5, now).as_dict()
    assert cross_picks.scan_at(frame, "TCS", now, Rule()) == want
    changed = frame.copy()
    later = changed["ts"] >= now.timestamp()
    assert later.any()
    changed.loc[later, ["open", "high", "low", "close"]] = 1.0
    assert cross_picks.scan_at(changed, "TCS", now, Rule()) == want
    rule = Rule(pick_time=dt.time(12, 0), last=dt.time(12, 0))
    picks = cross_picks.picks_for_day({"TCS": frame}, DAY, rule)
    assert [(p["symbol"], p["at"], p["side"]) for p in picks] == [("TCS", "12:00", "LONG")]


def test_a_stock_with_no_fresh_candle_is_not_read():
    frame = _minutes(_path(FALL_THEN_RISE))
    assert cross_picks.scan_at(frame, "TCS", _at(15, 0), Rule()) is None  # the tape ends about 12:25
    assert cross_picks.scan_at(frame, "TCS", _at(12, 0, DAY + dt.timedelta(days=1)), Rule()) is None


def test_which_days_are_worked_out_and_on_which_stocks():
    frame = _minutes(_path(FALL_THEN_RISE))
    times = {"pick_time": dt.time(12, 0), "last": dt.time(12, 0)}
    saved = {DAY.isoformat(): [{"symbol": "SBIN", "at": "10:00", "side": "LONG"}]}
    frames = {"TCS": frame, "SBIN": frame}
    names = lambda rule: [p["symbol"] for p in scalp_picks.picks_for_day(frames, DAY, rule)]  # noqa: E731
    assert names(Rule(chosen=saved, **times)) == ["SBIN"]
    assert names(Rule(chosen={DAY.isoformat(): []}, **times)) == []
    assert names(Rule(source="SAVED", **times)) == []
    # SBIN is in the run only for another day's saved scan: it is not on the lists, so it is not scanned.
    assert names(Rule(scan_list=["TCS"], **times)) == ["TCS"]
    assert names(Rule(source="CANDLES", chosen=saved, scan_list=["TCS"], **times)) == ["TCS"]


def test_the_rule_survives_the_run_row_and_the_source_is_named():
    rule = Rule(pick_time=dt.time(10, 0), last=dt.time(13, 0), every_min=15, source="CANDLES", state="ANY", side="BEARISH",
                within_min=20, minutes=15, sma_fast=5, sma_slow=13, top_n=4, qty=50, price_min=100, price_max=900,
                scan_list=["TCS"], chosen={"2026-10-08": []}, notes={"2026-10-08": "x"})
    back = scalp_picks.rule_from_dict(json.loads(json.dumps(rule.as_dict())))
    assert back.as_dict() == rule.as_dict()
    assert run_source.describe({"scalp_pick": rule.as_dict()})["label"] == "Cross scan picks"


def _day_rows(day, price):
    start = int(dt.datetime.combine(day, dt.time(9, 15), tzinfo=IST).timestamp())
    out = []
    for i in range(375):
        p = price(i)
        out.append({"ts": start + i * 60, "open": p, "high": p + 0.5, "low": p - 0.5, "close": p, "volume": 1000 * (i + 1)})
    return out


@pytest.mark.asyncio
async def test_a_replay_trades_each_stock_only_from_its_own_minute(monkeypatch, tmp_path):
    import database
    import replay as replay_mod
    from database import session_factory
    from models import ReplayRun, TradeLog
    from replay import ReplaySession

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    database.reset_engine()
    database.init_db()
    before, day = dt.date(2026, 9, 25), dt.date(2026, 9, 28)

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        wave = lambda i: 1000.0 + 3.0 * ((i // 12) % 2)  # noqa: E731 - crosses all day
        return pd.DataFrame(_day_rows(before, lambda i: 1000.0 + (0.02 if i % 2 else -0.02)) + _day_rows(day, wave))

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(12, 0))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)
    picks = [{"symbol": "AAA", "at": "10:00", "side": "LONG"}, {"symbol": "BBB", "at": "11:00", "side": "SHORT"}]
    session = ReplaySession()
    await session.begin(object(), ["AAA", "BBB", "CCC"], day, dt.time(9, 30), 1_000_000, end_day=day,
                        settings={"qty": 10}, rule=Rule(qty=7, chosen={day.isoformat(): picks}))
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    with session_factory()() as s:
        run = s.get(ReplayRun, session.run_id)
        assert json.loads(run.settings)["scalp_pick"]["kind"] == "CROSS"
        trades = s.query(TradeLog).filter(TradeLog.run_id == run.id).all()
    first = {n: min(t.entry_time.time() for t in trades if t.symbol == n) for n in ("AAA", "BBB")}
    assert first["AAA"] >= dt.time(10, 0) and first["BBB"] >= dt.time(11, 0) and first["AAA"] < dt.time(11, 0)
    assert {t.symbol for t in trades} == {"AAA", "BBB"} and all(t.qty == 7 for t in trades)
    database.reset_engine()


def test_api_refusals_and_what_it_starts(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("SCAN_HISTORY_FILE", str(tmp_path / "h.db"))
    import database
    import scan_history

    database.reset_engine()
    database.init_db()
    started = []

    async def fake_start(bot, names, day, end_day, *a, **k):
        started.append((bot, names, k["rule"]))
        return {"status": "LOADING"}

    monkeypatch.setattr(main, "_start_trend_picks", fake_start)
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda: None)
    body = {"date": "2026-10-08", "end_date": "2026-10-09"}
    with TestClient(main.app) as client:
        post = lambda **k: client.post("/api/replay/cross-scans", json={**body, **k})  # noqa: E731
        assert post(source="SAVED").status_code == 400
        assert post().status_code == 400  # no scan lists for the days to work out
        assert post(first="11:00", last="10:00").status_code == 400
        assert post(last="15:20", universe=["TCS"]).status_code == 400
        scan = _scan("10:15:00", "10:18:40", [_row("SBIN", away=4)])
        assert scan_history.save("cross", scan)
        got = post(universe=["TCS"])
        assert got.status_code == 200, got.text
        assert (got.json()["saved_days"], got.json()["candle_days"]) == (1, 1)
        assert started[-1][1] == ["SBIN", "TCS"]
        assert started[-1][2].chosen["2026-10-08"][0]["at"] == "10:19"
        got = post(source="SAVED").json()
        assert started[-1][1] == ["SBIN"] and got["candle_days"] == 0
    assert main._queue_route_model("/api/replay/cross-scans") is main.CrossPickStart
    database.reset_engine()
