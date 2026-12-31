"""Turning and one-way price backtests and their past days (turn_picks.py, one_way_picks.py, day_picks.py,
pick_history.py): a past day is read exactly as the live list would have been, never with later candles, and a replay
trades each stock only from the minute it was found. Practice money, no network, no order."""
from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import cross_scan
import day_picks
import main
import one_way
import one_way_picks
import pick_history
import run_source
import scalp_picks
import turn_picks
import turn_scan

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAYS = [d for d in (dt.date(2026, 11, 2) + dt.timedelta(days=i) for i in range(12)) if d.weekday() < 5]
DAY = DAYS[-1]
Turn, OneWay = turn_picks.TurnPickRule, one_way_picks.OneWayPickRule
LOOSE = {"count": 2, "v_min": 0.05}


def _tape(seed: int, days=DAYS) -> pd.DataFrame:
    """Made-up 1-minute candles, a random walk."""
    rng, rows, price = np.random.default_rng(seed), [], 1000.0
    for day in days:
        start, volume = int(dt.datetime.combine(day, dt.time(9, 15), tzinfo=IST).timestamp()), 0
        for i in range(375):
            close = price * (1 + rng.normal(0, 0.0006))
            volume += 1000
            rows.append((start + i * 60, price, max(price, close) * 1.0002, min(price, close) * 0.9998, close, volume))
            price = close
    return pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])


def _path_day(day, price) -> pd.DataFrame:
    """One day whose minute i closes at price(i + 1) and opens at price(i)."""
    start = int(dt.datetime.combine(day, dt.time(9, 15), tzinfo=IST).timestamp())
    return pd.DataFrame([
        {"ts": start + i * 60, "open": price(i), "high": max(price(i), price(i + 1)), "low": min(price(i), price(i + 1)),
         "close": price(i + 1), "volume": 1000 * (i + 1)} for i in range(375)])


def _at(minute: int, day=DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(minute // 60, minute % 60), tzinfo=IST)


@pytest.mark.parametrize("look", turn_scan.LOOKS)
def test_a_past_day_reads_as_the_live_turning_scan_did(look):
    found = 0
    for seed in range(3):
        frame = _tape(seed)
        reader = turn_picks.reader("TCS", frame, DAY, Turn(look=look, **LOOSE))
        for minute in range(585, 871, 15):
            now = _at(minute)
            known = cross_scan.cut_window(frame[frame["ts"] + 60 <= now.timestamp()], now, cross_scan.window_days(5, 21))
            live = turn_scan.read(known, 9, 21, 5, now, symbol="TCS", look=look, **LOOSE)
            got = reader.at(minute)
            assert (got is None) == (live is None)
            if got:
                found += 1
                skip = ("volume", "volume_window", "move_pct", "speed_pct_per_min")  # not read on a past day
                assert {k: v for k, v in got.items() if k not in skip} == {k: v for k, v in live.as_dict().items() if k not in skip}
    assert found


@pytest.mark.parametrize("mod, rule", [
    (turn_picks, Turn(count=1)), (turn_picks, Turn(look="V", v_min=0.02)), (one_way_picks, OneWay(min_move=0.4, max_back=60)),
])
def test_later_candles_never_change_a_read(mod, rule):
    frame, hits = _tape(1), 0
    for minute in range(600, 871, 15):
        want = mod.reader("TCS", frame, DAY, rule).at(minute)
        changed = frame.copy()
        later = changed["ts"] >= _at(minute).timestamp()
        changed.loc[later, ["open", "high", "low", "close"]] = 1.0
        assert mod.reader("TCS", changed, DAY, rule).at(minute) == want
        hits += want is not None
    assert hits


def test_one_way_is_found_by_the_pages_own_rule_and_only_once_it_was_true():
    # Up 2 % by 11:15, then flat: the page needs 1.5 % with at most a third given back.
    frame = _path_day(DAY, lambda i: 1000.0 * (1 + 0.02 * min(i, 120) / 120))
    rule = OneWay(every_min=15)
    got = one_way_picks.picks_for_day({"TCS": frame}, DAY, rule)
    assert [(p["symbol"], p["at"], p["side"], p["way"]) for p in got] == [("TCS", "10:45", "LONG", "LONG")]  # 1.5 % at 10:45
    t, p = one_way_picks.candle_prices(frame, DAY)
    upto = [i for i, m in enumerate(t) if m <= 645]
    assert got[0]["move_pct"] == one_way.read([t[i] for i in upto], [p[i] for i in upto])["move_pct"]
    assert one_way_picks.picks_for_day({"TCS": frame}, DAY, OneWay(side="DOWN")) == []
    assert one_way_picks.picks_for_day({"TCS": frame}, DAY, OneWay(max_turn=1)) == []
    assert one_way_picks.picks_for_day({"TCS": frame}, DAY, OneWay(price_max=900)) == []


@pytest.mark.parametrize("enter, side, order", [
    ("WAIT", "LONG", {}), ("WITH", "LONG", {"TCS": ("LONG", "ONE_WAY")}), ("AGAINST", "SHORT", {"TCS": ("SHORT", "ONE_WAY_FADE")}),
])
def test_how_a_stock_is_entered(enter, side, order):
    frame = _path_day(DAY, lambda i: 1000.0 + i * 0.1)
    rule = OneWay(enter=enter)
    got = one_way_picks.picks_for_day({"TCS": frame}, DAY, rule)
    assert got[0]["side"] == side and got[0]["way"] == "LONG" and one_way_picks.orders_on_arm(rule, got) == order


def test_a_day_stops_at_top_n_biggest_move_first_and_only_on_the_lists():
    frames = {n: _path_day(DAY, lambda i, k=k: 1000.0 + i * k) for n, k in (("A", 0.40), ("B", 0.45), ("C", 0.50), ("D", 0.9))}
    rule = OneWay(top_n=2, scan_list=["A", "B", "C"])
    assert [p["symbol"] for p in one_way_picks.picks_for_day(frames, DAY, rule)] == ["C", "B"]


def _turn_row(symbol, turn="LONG", count=4, v=0.2, away=10.0, trend=20, close=500.0):
    return {"symbol": symbol, "turn": turn, "trend": "BEARISH", "counter_candles": count, "counter_since": "10:00",
            "v_sharp": v, "minutes_to_cross": away, "trend_candles": trend, "close": close}


def _turn_scan_run(start, end, rows, **meta):
    m = {"sma_fast": 9, "sma_slow": 21, "count": 3, "rule": "COLOUR", "need_fast": True, "look": "CANDLES", "v_min": 0.1, **meta}
    return {"as_of": f"{DAY}T{start}+05:30", "finished_at": f"{DAY}T{end}+05:30", "minutes": 5, "rows": rows, **m, "meta": m}


def test_a_saved_turning_scan_counts_from_the_minute_after_it_finished():
    scan = _turn_scan_run("10:15:00", "10:18:40", [_turn_row("LATE", away=30), _turn_row("SOON", away=4), _turn_row("FEW", count=3)])
    picks, note = turn_picks.from_scans([scan], Turn(count=4))
    assert [(p["symbol"], p["at"]) for p in picks] == [("SOON", "10:19"), ("LATE", "10:19")] and "1 saved" in note
    assert [p["symbol"] for p in turn_picks.from_scans([scan], Turn(within_min=5))[0]] == ["SOON"]
    assert turn_picks.from_scans([scan], Turn(side="SHORT"))[0] == []


@pytest.mark.parametrize("rule, usable", [
    (Turn(), True), (Turn(count=5), True), (Turn(count=2), False), (Turn(minutes=15), False), (Turn(sma_fast=5), False),
    (Turn(look="V"), False), (Turn(rule="CLOSES"), False), (Turn(need_fast=False), False), (Turn(pick_time=dt.time(11, 0)), False),
])
def test_a_saved_scan_made_with_other_choices_is_not_used(rule, usable):
    scan = _turn_scan_run("10:15:00", "10:18:40", [_turn_row("A")])
    assert (turn_picks.from_scans([scan], rule)[0] is not None) == usable


def test_saved_most_active_scans_give_the_one_way_stocks(tmp_path, monkeypatch):
    monkeypatch.setenv("SCAN_HISTORY_FILE", str(tmp_path / "h.db"))
    import scan_history

    def save(day, first):
        for m in range(first, 900, 5):
            rows = [{"symbol": "UP", "ltp": 1000 + (m - 555) * 0.3}, {"symbol": "FLAT", "ltp": 500 + (m // 5) % 2},
                    *({"symbol": f"S{i}", "ltp": 100 + (m % 7) * 0.01} for i in range(5))]
            at = _at(m, day).isoformat()
            assert scan_history.save("active", {"as_of": at, "finished_at": at, "rows": rows})

    save(DAY, 555)
    save(DAYS[-2], 660)
    picks, note = one_way_picks.from_scans(DAY.isoformat(), OneWay())
    # 1.5 % = 15 points = 50 minutes after 09:15; read at 10:05, tradable from the next minute.
    assert [(p["symbol"], p["at"], p["way"]) for p in picks] == [("UP", "10:06", "LONG")] and "09:15" in note
    late, why = one_way_picks.from_scans(DAYS[-2].isoformat(), OneWay())
    assert late is None and "began at 11:00" in why


def test_the_rules_survive_the_run_row_and_the_source_is_named():
    shared = dict(pick_time=dt.time(10, 0), last=dt.time(13, 0), every_min=30, source="BOTH", enter="AGAINST", top_n=4, qty=50,
                  price_min=100.0, price_max=900.0, scan_list=["TCS"], chosen={"2026-10-08": []}, notes={"2026-10-08": "x"})
    turn = Turn(**shared, side="SHORT", minutes=15, sma_fast=5, sma_slow=13, look="V", count=2, rule="CLOSES", need_fast=False,
                v_min=0.25, min_trend=8, within_min=20)
    way = OneWay(**shared, side="DOWN", min_move=2.0, max_back=20.0, max_turn=30)
    for rule, label in ((turn, "Turning picks"), (way, "One-way price picks")):
        back = scalp_picks.rule_from_dict(json.loads(json.dumps(rule.as_dict())))
        assert type(back) is type(rule) and back.as_dict() == rule.as_dict()
        assert run_source.describe({"scalp_pick": rule.as_dict()})["label"] == label


# ---- past days ------------------------------------------------------------------------------------------------------


def test_what_happened_after_is_signed_the_way_it_went():
    frame = _path_day(DAY, lambda i: 1000.0 + i * 0.1)  # up a point every 10 minutes, all day
    up = pick_history.follow(frame, 600, "LONG")
    down = pick_history.follow(frame, 600, "SHORT")
    assert up["price"] == 1004.5 and up["after_30"] == pytest.approx(3 / 1004.5 * 100, abs=1e-3)
    assert up["close_pct"] == pytest.approx(31.5 / 1004.5 * 100, abs=1e-3) and up["worst_pct"] == 0.0 and up["best_at"] == "15:15"
    assert down["close_pct"] == -up["close_pct"] and down["best_pct"] == 0.0
    assert pick_history.follow(frame, 870, "LONG")["after_60"] is None  # 14:30 + 60 minutes is past 15:15


def test_a_stocks_past_days_are_the_backtests_own_picks():
    frame, days = _tape(3), [d.isoformat() for d in DAYS[3:]]
    for kind, rule in (("turn", Turn(**LOOSE)), ("oneway", OneWay(min_move=0.4, max_back=60))):
        rows, traded = pick_history.read_stock(kind, "TCS", frame, rule, days, {})
        assert traded == days and rows
        mod = pick_history.module(kind)
        for row in rows:
            pick = mod.picks_for_day({"TCS": frame}, dt.date.fromisoformat(row["day"]), rule)[0]
            assert (pick["at"], pick["way"]) == (row["at"], row["way"])
        out = pick_history.summarize(kind, rows, len(traded))
        assert out["groups"]["ALL"]["count"] == len(rows) and out["answer"]


def test_one_way_says_when_half_of_the_move_was_lost_and_turning_when_the_averages_crossed():
    # Up 2 % by 11:15, back to 0.5 % by 13:15.
    price = lambda i: 1000.0 * (1 + 0.02 * min(i, 120) / 120 - 0.015 * max(0, min(i - 120, 120)) / 120)  # noqa: E731
    rows, _ = pick_history.read_stock("oneway", "TCS", _path_day(DAY, price), OneWay(), [DAY.isoformat()], {})
    assert rows[0]["at"] == "10:45" and "11:15" < rows[0]["reversed_at"] < "13:15" and rows[0]["close_pct"] < 0
    flat = _path_day(DAYS[-2], lambda i: 1000.0 + 0.02 * (i % 2))
    vee = _path_day(DAY, lambda i: 1000.0 - 0.1 * i if i <= 200 else 980.0 + 0.15 * (i - 200))
    rows, _ = pick_history.read_stock("turn", "TCS", pd.concat([flat, vee], ignore_index=True), Turn(every_min=5), [DAY.isoformat()], {})
    row = rows[-1]
    assert row["way"] == "LONG" and row["crossed_at"] > row["at"] and row["close_pct"] > 0


@pytest.mark.asyncio
async def test_the_list_runs_through_the_day_cache_and_is_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("LAB_WORKER", "off")
    monkeypatch.setenv("PICK_HISTORY_DIR", str(tmp_path))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    asked = []

    async def fetch(symbol, start, end):
        asked.append((symbol, start.date(), end.date()))
        return _tape(3) if symbol == "TCS" else pd.DataFrame()

    found = pick_history.PickHistory("turn")
    rule = pick_history.for_history(Turn(scan_list=["TCS", "GONE"], enter="WITH", top_n=1, **LOOSE))
    assert found.start(rule, ["TCS", "GONE"], DAYS[4:], fetch)["status"] == "RUNNING"
    with pytest.raises(RuntimeError):
        found.start(rule, ["TCS"], DAYS[4:], fetch)
    await found._task
    view = found.view()
    assert view["status"] == "DONE", view
    assert view["failed"] == 1 and view["report"]["days"] == [d.isoformat() for d in DAYS[4:]] and view["report"]["rows"]
    assert asked[0][1] < DAYS[4]  # the averages' own days are loaded too
    assert "rows" not in json.loads(found.view_json(rows=False))["report"]
    assert pick_history.PickHistory("turn").view()["report"]["rows"] == view["report"]["rows"]


# ---- the backtest ---------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("rule, reason", [
    (Turn(enter="WITH"), "TURN_SCAN"), (OneWay(enter="AGAINST"), "ONE_WAY_FADE"),
])
async def test_a_replay_enters_each_stock_at_its_own_minute(rule, reason, monkeypatch, tmp_path):
    import database
    import replay as replay_mod
    from database import session_factory
    from models import TradeLog
    from replay import ReplaySession

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    database.reset_engine()
    database.init_db()
    before, day = dt.date(2026, 9, 25), dt.date(2026, 9, 28)

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        # A steady rise: no SMA cross all day, so only the at-once orders open a trade.
        return pd.concat([_path_day(d, lambda i, k=k: 1000.0 + k + 0.05 * i) for d, k in ((before, 0), (day, 20))], ignore_index=True)

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(11, 30))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)
    picks = [{"symbol": "AAA", "at": "10:00", "side": "LONG"}, {"symbol": "BBB", "at": "11:00", "side": "SHORT"}]
    rule = dataclasses.replace(rule, source="SAVED", qty=7, chosen={day.isoformat(): picks})
    session = ReplaySession()
    await session.begin(object(), ["AAA", "BBB"], day, dt.time(9, 30), 1_000_000, end_day=day,
                        settings={"qty": 10, "max_trades_per_stock": 1}, rule=rule)
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    with session_factory()() as s:
        all_ = s.query(TradeLog).filter(TradeLog.run_id == session.run_id).all()
        trades = {t.symbol: t for t in all_}
    assert len(all_) == 2 and set(trades) == {"AAA", "BBB"} and all(t.entry_reason == reason and t.qty == 7 for t in trades.values())
    assert trades["AAA"].direction == "LONG" and "10:00" <= trades["AAA"].entry_time.strftime("%H:%M") <= "10:02"
    assert trades["BBB"].direction == "SHORT" and "11:00" <= trades["BBB"].entry_time.strftime("%H:%M") <= "11:02"
    database.reset_engine()


def test_a_finished_turning_scan_is_kept(monkeypatch):
    kept = []
    monkeypatch.setattr(main, "_keep_turn", lambda snap, meta: kept.append((snap, meta)))
    main._turn_done({"rows": [], "minutes": 5}, {"source": "auto"})
    assert kept == [({"rows": [], "minutes": 5}, {"source": "auto"})]


def test_api_refusals_and_what_it_starts(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("SCAN_HISTORY_FILE", str(tmp_path / "h.db"))
    import database
    import scan_history

    database.reset_engine()
    database.init_db()
    started, listed = [], []

    async def fake_start(bot, names, day, end_day, *a, **k):
        started.append((names, k["rule"]))
        return {"status": "LOADING"}

    monkeypatch.setattr(main, "_start_trend_picks", fake_start)
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda: None)
    monkeypatch.setattr(main, "desk_market_hours_free", lambda: True)
    monkeypatch.setattr(pick_history.PickHistory, "start", lambda self, rule, names, days, *a, **k: listed.append((self.kind, rule, names, days)) or {"status": "RUNNING"})
    dates = {"date": DAYS[-2].isoformat(), "end_date": DAY.isoformat()}
    with TestClient(main.app) as client:
        for path in ("/api/replay/turn-scans", "/api/replay/one-way"):
            post = lambda **k: client.post(path, json={**dates, **k})  # noqa: B023, E731
            assert post().status_code == 400  # no stock lists
            assert post(first="11:00", last="10:00", universe=["TCS"]).status_code == 400
            assert post(last="15:10", universe=["TCS"]).status_code == 400
            assert post(source="SAVED").status_code == 400  # nothing saved
            got = post(universe=["TCS"], enter="WITH")
            assert got.status_code == 200, got.text
            assert (got.json()["saved_days"], got.json()["candle_days"]) == (0, 2) and started[-1][0] == ["TCS"]
        assert client.post("/api/replay/turn-scans", json={**dates, "universe": ["TCS"], "sma_fast": 21, "sma_slow": 9}).status_code == 400
        scan = _turn_scan_run("10:15:00", "10:18:40", [_turn_row("SBIN")])
        assert scan_history.save("turn", scan, scan["meta"])
        got = client.post("/api/replay/turn-scans", json={**dates, "universe": ["TCS"], "source": "BOTH"}).json()
        assert (got["saved_days"], got["candle_days"]) == (1, 1), got["notes"]
        assert started[-1][0] == ["SBIN", "TCS"]
        assert started[-1][1].chosen[DAY.isoformat()][0]["at"] == "10:19"
        got = client.post("/api/pick-history/turn/start", json={**dates, "universe": ["TCS"], "enter": "AGAINST"})
        assert got.status_code == 200 and listed[-1][0] == "turn" and listed[-1][1].enter == "WAIT" and listed[-1][3] == DAYS[-2:]
        assert client.get("/api/pick-history/oneway?rows=false").json()["kind"] == "oneway"
        assert client.get("/api/pick-history/other").status_code == 422
    assert main._queue_route_model("/api/replay/turn-scans") is main.TurnPickStart
    assert main._queue_route_model("/api/replay/one-way") is main.OneWayPickStart
    # The everyday history list keeps showing the Cross and Trend quality scans only.
    assert scan_history.days() == [] and scan_history.days("turn")
    database.reset_engine()
