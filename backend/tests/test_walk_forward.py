"""The walk-forward search (walk_forward.py): real replay days, in worker processes, into one table."""
from __future__ import annotations

import asyncio
import datetime as dt

import pandas as pd
import pytest

import walk_forward as wf
from groww_client import IST
from tests.test_replay import DAY, _day_frame


def _tape(days: int = 12, base: float = 1000.0, wave: float = 12.0) -> pd.DataFrame:
    out, day = [], DAY
    while len(out) < days:
        if day.weekday() < 5:
            out.append(_day_frame(day, base=base, wave=wave))
        day -= dt.timedelta(days=1)
    return pd.concat(out[::-1]).reset_index(drop=True)


@pytest.fixture()
def book(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/wf.db")
    monkeypatch.setenv("WALK_FORWARD_FILE", str(tmp_path / "walk_forward.json"))
    monkeypatch.setattr("strategy_engine._schedule_whatsapp", lambda msg: None)
    import database

    database.reset_engine()
    database.init_db()
    yield
    database.reset_engine()


def _base() -> dict:
    from strategy_engine import config_row

    base = config_row(1)
    base["qty"] = 10
    return base


@pytest.mark.asyncio
async def test_a_day_here_is_the_backtests_own_day(book):
    """The same settings on the same day give the same trades' P&L as a plain ReplayEngine on its 10-second grid."""
    from database import session_factory
    from models import BotConfig, TradeLog
    from replay import ReplayEngine, ReplayFeed, _to_next_grid

    frames = {"TCS": _tape(3)}
    with session_factory()() as s:
        row = s.get(BotConfig, 1)
        row.symbol, row.trade_symbols, row.qty = "TCS", "TCS", 10
        s.commit()
    clock = dt.datetime.combine(DAY, dt.time(9, 15), tzinfo=IST)
    end = dt.datetime.combine(DAY, dt.time(15, 30), tzinfo=IST)
    engine = ReplayEngine(ReplayFeed(frames, clock), ["TCS"])
    engine.uses_wallet = False
    engine.load_config()
    await engine.tick(clock)
    engine.hold_for_next_cross(["TCS"])
    engine.status = "RUNNING"
    while engine.feed.clock < end:
        engine.feed.clock = min(end, engine.feed.clock + dt.timedelta(seconds=_to_next_grid(engine.feed.clock)))
        await engine.tick(engine.feed.clock)
    await engine._square_off("EOD_SQUARE_OFF")
    with session_factory()() as s:
        rows = s.query(TradeLog).all()
        want = (round(sum(float(r.gross_pnl or 0) for r in rows), 2), round(sum(float(r.net_pnl or 0) for r in rows), 2), len(rows))
        for r in rows:
            s.delete(r)
        s.commit()
    assert want[2] >= 3

    got = await wf.play_day(frames, ["TCS"], DAY, wf.settings_of(_base(), {}))
    assert (got["gross"], got["net"], got["trades"]) == want and got["errors"] == 0
    with session_factory()() as s:
        assert s.query(TradeLog).count() == 0  # the day's trades never stay in the book

    fast = await wf.play_day(frames, ["TCS"], DAY, wf.settings_of(_base(), {}), step="FAST")
    assert fast["trades"] == got["trades"] and abs(fast["gross"] - got["gross"]) <= 10 * 1.0 * got["trades"]
    # a candidate's change is really traded
    other = await wf.play_day(frames, ["TCS"], DAY, wf.settings_of(_base(), {"candle_minutes": 5}), step="FAST")
    assert (other["gross"], other["trades"]) != (fast["gross"], fast["trades"])


def test_candidates_start_with_the_settings_as_they_are():
    base = {"candle_minutes": 1, "use_vwap": False, "atr_multiplier": 1.5}
    params = [{"field": "candle_minutes", "values": [1, 5]}, {"field": "use_vwap", "values": [False, True]}]
    cands, info = wf.build_candidates(base, params, [{"label": "From the lab", "changes": {"atr_multiplier": 2.0}}], 40)
    assert cands[0] == {"changes": {}, "label": "As it is now"}
    assert cands[1] == {"changes": {"atr_multiplier": 2.0}, "label": "From the lab"}
    # the grid's own "no change" corner is candidate 0, not a second copy
    assert sorted(str(c["changes"]) for c in cands[2:]) == sorted(
        str(c) for c in ({"candle_minutes": 5}, {"use_vwap": True}, {"candle_minutes": 5, "use_vwap": True})
    )
    assert info == {"grid": 4, "sampled": False}
    # a grid bigger than the limit is sampled, the same way every time
    wide = [{"field": f"f{i}", "values": [0, 1, 2, 3]} for i in range(5)]
    one, info = wf.build_candidates({}, wide, [], 30)
    two, _ = wf.build_candidates({}, wide, [], 30)
    assert len(one) == 30 and one == two and info["sampled"] and info["grid"] == 1024
    assert wf.label_of({"use_vwap": True, "atr_multiplier": 2.0}, {"use_vwap": "VWAP check"}) == "VWAP check on · atr_multiplier 2"


def test_a_changed_setting_is_taken_off_each_stocks_own_settings():
    base = {"candle_minutes": 1, "stock_settings": '{"TCS": {"candle_minutes": 15, "qty": 5}}'}
    out = wf.settings_of(base, {"candle_minutes": 5})
    assert out["candle_minutes"] == 5 and out["stock_settings"] == '{"TCS": {"qty": 5}}'
    assert wf.settings_of(base, {})["stock_settings"] == '{"TCS": {"candle_minutes": 15, "qty": 5}}'


def test_a_start_that_cannot_work_is_refused_in_plain_words():
    ok = dict(bot=1, base={"candle_minutes": 1}, symbols=["TCS"], first=dt.date(2026, 9, 1), last=dt.date(2026, 9, 30),
              params=[{"field": "candle_minutes", "values": [1, 5]}], sets=[], train=10, test=5, mode="ROLLING",
              judge="SHARPE", max_candidates=40, workers=0, label="")
    job = wf.new_job(**ok)
    assert len(job["candidates"]) == 2 and job["total"] == 2 * 22 and job["candidates"][1]["label"] == "candle_minutes 5"
    for change, word in [
        ({"symbols": []}, "at least one stock"),
        ({"symbols": [f"S{i}" for i in range(30)]}, "At most 24"),
        ({"last": dt.date(2026, 9, 3)}, "trading days"),
        ({"train": 30}, "more than"),
        ({"params": [{"field": "candle_minutes", "values": [1]}]}, "Nothing to compare"),
        ({"params": [{"field": "trading_mode", "values": ["LIVE"]}]}, "cannot be searched"),
        ({"mode": "SIDEWAYS"}, "Unknown"),
    ]:
        with pytest.raises(wf.Refused, match=word):
            wf.new_job(**{**ok, **change})


@pytest.mark.asyncio
async def test_a_search_runs_in_worker_processes_and_resumes_only_what_is_missing(book, monkeypatch):
    monkeypatch.setattr(wf, "MIN_DAYS", 4)
    frames = {"TCS": _tape(8)}
    days = sorted({dt.datetime.fromtimestamp(t, IST).date() for t in frames["TCS"]["ts"]})[-4:]

    async def fetch(symbol, start, end):
        frame = frames[symbol]
        return frame[(frame["ts"] >= start.timestamp()) & (frame["ts"] <= end.timestamp())].reset_index(drop=True)

    job = wf.new_job(bot=1, base=_base(), symbols=["TCS"], first=days[0], last=days[-1],
                     params=[{"field": "candle_minutes", "values": [1, 5]}], sets=[], train=3, test=1, mode="ROLLING",
                     judge="NET", max_candidates=10, workers=2, label="test", step="FAST")
    runner = wf.WalkForward()
    runner.start(job, fetch)
    with pytest.raises(wf.Refused, match="already running"):
        runner.start(dict(job), fetch)
    await asyncio.wait_for(runner._task, 240)
    assert job["status"] == "DONE", job["note"]
    assert job["days"] == [d.isoformat() for d in days] and job["done"] == job["total"] == 8
    assert all(v is not None for row in job["net"] for v in row)
    assert job["net"][0] != job["net"][1]  # the two settings really traded differently
    assert job["report"]["verdict"] == "FEW" and job["answer"][0] == "Too few days to say."
    assert job["report"]["walk"]["tested_days"] == 1
    view = runner.detail(job["id"])
    assert "base" not in view and view["candidates"][1]["changes"] == {"candle_minutes": 5} and "total" in view["candidates"][1]
    assert runner.view()["jobs"][0]["verdict"] == "FEW"
    # saved: a new process reads the finished search back
    assert wf.WalkForward().find(job["id"])["status"] == "DONE"

    was = job["net"][1][0]
    job["status"], job["net"][1][0], job["net"][0][0] = "STOPPED", None, 12345.0
    runner.resume(job["id"], fetch)
    await asyncio.wait_for(runner._task, 240)
    assert job["status"] == "DONE"
    assert job["net"][0][0] == 12345.0  # a replay already in the table is not played again
    assert job["net"][1][0] == was  # and the missing one comes out the same
    assert runner.delete(job["id"]) and runner.find(job["id"]) is None


def test_the_routes_check_a_start_like_the_settings_form(book, monkeypatch):
    import main

    monkeypatch.setattr(main, "_refuse_when_paused", lambda: None)
    monkeypatch.setattr(main.server_role, "is_desk", lambda: False)
    started = {}
    monkeypatch.setattr(wf.WalkForward, "_begin", lambda self, job, fetch, check=None: started.update(job=job))
    monkeypatch.setattr(wf, "_RUNNER", None)

    async def go():
        view = await main.walk_forward_get(1)
        assert view["now"]["candle_minutes"] == 1 and view["knobs"] and view["running"] is False
        ok = dict(bot=1, symbols=["TCS"], date="2026-09-01", end_date="2026-09-30", train=10, test=5,
                  params=[{"field": "candle_minutes", "values": [1, 5]}, {"field": "sma_fast", "values": [9, 30]}])
        out = await main.walk_forward_start(main.WalkForwardStart(**ok))
        # candle 5 alone; SMA fast 30 is not under the slow 21, so its two sets are left out
        assert out["candidates"] == 2 and out["grid"] == {"grid": 4, "sampled": False, "dropped": 2}
        assert started["job"]["candidates"][1]["label"] == "Candle size (minutes) 5"
        for change, word in [
            ({"params": [{"field": "trading_mode", "values": ["LIVE"]}]}, "not a strategy setting"),
            ({"params": [{"field": "candle_minutes", "values": [7]}]}, "not a value"),
            ({"end_date": "2099-01-01"}, "before today"),
            ({"symbols": ["not a symbol"]}, "NSE trading symbol"),
        ]:
            with pytest.raises(main.HTTPException, match=word):
                await main.walk_forward_start(main.WalkForwardStart(**{**ok, **change}))
        with pytest.raises(main.HTTPException) as err:
            await main.walk_forward_detail(999)
        assert err.value.status_code == 404
        # in market hours the desk sends it to the backtest server
        monkeypatch.setattr(main.server_role, "is_desk", lambda: True)
        monkeypatch.setattr(main, "market_is_open", lambda: True)
        monkeypatch.setattr(main, "desk_market_hours_free", lambda: False)
        with pytest.raises(main.HTTPException, match="backtest server"):
            await main.walk_forward_start(main.WalkForwardStart(**ok))

    asyncio.run(go())


def test_find_the_best_tries_each_value_alone_then_combines_the_winners():
    base = {"use_vwap": False, "use_rsi": False, "adx_threshold": 20, "use_adx_filter": False, "atr_multiplier": 1.5}
    params = [{"field": "use_vwap", "values": [False, True]}, {"field": "use_rsi", "values": [True]},
              {"field": "adx_threshold", "values": [25]}, {"field": "atr_multiplier", "values": [1.5, 3.0]}]
    cands, info = wf.climb_candidates(base, params, [])
    assert [c["changes"] for c in cands] == [{}, {"use_vwap": True}, {"use_rsi": True}, {"adx_threshold": 25}, {"atr_multiplier": 3.0}]
    assert all(c["kind"] == "single" for c in cands[1:]) and info["climb"]
    # P&L a day: VWAP helps most, RSI helps too, the ADX level does nothing alone, a wide stop hurts.
    rows = {(): [1, 1, 1], ("use_vwap",): [5, 5, 5], ("use_rsi",): [3, 3, 3], ("adx_threshold",): [1, 1, 1],
            ("atr_multiplier",): [-4, -4, -4], ("use_rsi", "use_vwap"): [8, 8, 8], ("adx_threshold", "use_vwap"): [6, 6, 6],
            ("adx_threshold", "use_rsi", "use_vwap"): [7, 7, 7]}
    job = {"candidates": cands, "base": base, "judge": "NET", "days": ["a", "b", "c"], "limit": 20,
           "net": [rows[tuple(sorted(c["changes"]))] for c in cands]}
    path, adds, why = wf.climb(job)
    assert path == [0, 1] and not why  # the best alone first, then its combinations go on the table
    assert sorted(map(str, adds)) == sorted(map(str, [{"use_vwap": True, "use_rsi": True}, {"use_vwap": True, "adx_threshold": 25}]))
    for a in adds:
        job["candidates"].append({"changes": a, "label": "", "kind": "climb"})
        job["net"].append(rows[tuple(sorted(a))])
    path, adds, why = wf.climb(job)
    assert path[-1] == 5 and job["candidates"][5]["changes"] == {"use_vwap": True, "use_rsi": True}
    assert adds == [{"use_vwap": True, "use_rsi": True, "adx_threshold": 25}]
    job["candidates"].append({"changes": adds[0], "label": "", "kind": "climb"})
    job["net"].append(rows[("adx_threshold", "use_rsi", "use_vwap")])
    path, adds, why = wf.climb(job)
    assert path == [0, 1, 5] and adds == [] and "better" in why
    # a budget already used up chooses among what was replayed
    job["limit"] = len(job["candidates"])
    assert wf.climb(job)[0] == [0, 1, 5]


def test_find_the_best_takes_every_setting_but_needs_room_for_each_value():
    ok = dict(bot=1, base={"candle_minutes": 1, "use_vwap": False}, symbols=["TCS"], first=dt.date(2026, 9, 1),
              last=dt.date(2026, 9, 30), sets=[], train=10, test=5, mode="ROLLING", judge="SHARPE", workers=0, label="",
              params=[{"field": f"f{i}", "values": [1, 2]} for i in range(10)], max_candidates=40, search="CLIMB")
    job = wf.new_job(**ok)
    assert job["search"] == "CLIMB" and len(job["candidates"]) == 21 and job["total"] == 40 * 22
    with pytest.raises(wf.Refused, match="Find the best"):
        wf.new_job(**{**ok, "search": "GRID"})
    with pytest.raises(wf.Refused, match="at least 41"):
        wf.new_job(**{**ok, "max_candidates": 20})


@pytest.mark.asyncio
async def test_find_the_best_replays_each_round_before_the_next(book, monkeypatch):
    monkeypatch.setattr(wf, "MIN_DAYS", 4)
    frames = {"TCS": _tape(8)}
    days = sorted({dt.datetime.fromtimestamp(t, IST).date() for t in frames["TCS"]["ts"]})[-4:]

    async def fetch(symbol, start, end):
        frame = frames[symbol]
        return frame[(frame["ts"] >= start.timestamp()) & (frame["ts"] <= end.timestamp())].reset_index(drop=True)

    base = {**_base(), "flip_orders": True}  # flipped loses on this tape, so turning it off helps and is built on
    job = wf.new_job(bot=1, base=base, symbols=["TCS"], first=days[0], last=days[-1],
                     params=[{"field": "candle_minutes", "values": [3, 5]}, {"field": "flip_orders", "values": [False]}],
                     sets=[], train=3, test=1, mode="ROLLING", judge="NET", max_candidates=8, workers=2, label="",
                     step="FAST", search="CLIMB")
    runner = wf.WalkForward()
    runner.start(job, fetch)
    await asyncio.wait_for(runner._task, 300)
    assert job["status"] == "DONE", job["note"]
    assert job["done"] == job["total"] == len(job["candidates"]) * 4
    assert all(v is not None for row in job["net"] for v in row)
    path = job["climb"]["path"]
    assert path[0] == 0 and job["climb"]["stopped"]
    # the climb's answer is worked out from the table alone: the same again
    assert wf.climb(job)[0] == path
    assert len(path) >= 2 and len(job["candidates"]) > 4  # a combining round was replayed
    for c in job["candidates"][4:]:
        assert c["kind"] == "climb" and len(c["changes"]) >= 2
