"""Strategy lab (strategy_lab.py): base trades with every rule's answer, the combiner, the cache and the API."""
from __future__ import annotations

import asyncio
import datetime as dt
import time
from types import SimpleNamespace

import pandas as pd
import pytest

import strategy_lab as lab
from models import BotConfig
from tests.test_gap_mode import IST, _day

D0, D1, D2 = dt.date(2026, 11, 2), dt.date(2026, 11, 3), dt.date(2026, 11, 4)


def _trend(i, p):
    if i < 60:
        return 1000.0 + (0.02 if i % 2 else -0.02)
    if i < 90:
        return p + 0.12
    if i < 150:
        return p + (0.02 if i % 2 else -0.02)
    if i < 250:
        return p - 0.12
    return p + 0.08


def _tape() -> pd.DataFrame:
    flat = lambda i, p: 1000.0 + (0.02 if i % 2 else -0.02)  # noqa: E731
    return pd.DataFrame(_day(D0, flat) + _day(D1, _trend) + _day(D2, _trend))


def _cfg(**over) -> BotConfig:
    return BotConfig(**{"id": 1, "sma_fast": 9, "sma_slow": 21, "qty": 100, "candle_minutes": 5, **over})


def _hhmm(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, IST).strftime("%H:%M")


def test_crosses_become_base_trades_with_every_rule_answered():
    trades, settings = lab.analyze_stock("TEST", _tape(), _cfg(), [D1, D2])
    assert trades and settings["candle_minutes"] == 5 and settings["qty"] == 100
    assert {t["day"] for t in trades} == {D1.isoformat(), D2.isoformat()}  # the warm-up day is never traded
    first = trades[0]
    assert first["side"] == "LONG" and _hhmm(first["entry_ts"]) == "10:05"  # the rise from 10:15 crosses at 10:00
    assert set(first["checks"]) == set(lab.ENTRY_CHECKS)
    assert set(first["exits"]) == set(lab.EXIT_RULES)
    assert set(first["stops"]) == set(lab.STOPS) - {"NONE"} and set(first["targets"]) == set(lab.TARGETS)
    # the opposite cross one candle later is the cross exit, at the open of the candle after it
    assert _hhmm(first["exits"]["cross"][0]) == "10:10"
    assert _hhmm(first["square"][0]) == "15:15"
    # every candidate lies inside the trade's day and before the square-off
    for t in trades:
        for hit in list(t["exits"].values()) + list(t["stops"].values()) + list(t["targets"].values()):
            if hit:
                assert t["entry_ts"] <= hit[0] < t["square"][0]
    # the entry window: nothing before 09:20 or at / after the cut-off
    for t in trades:
        assert "09:20" <= _hhmm(t["entry_ts"]) < settings["entry_cutoff"]


def test_the_bots_own_switches_become_the_starting_choice():
    cfg = _cfg(use_vwap=True, use_rsi=True, use_gap_long=True, st_exit=True, bb_exit="BOTH", counter_exit_count=3, use_stop=True, stop_type="TSL", tsl_target_points=5.0, pivot_target="R1")
    choice = lab.choice_from_cfg(cfg)
    assert choice["entries"] == ["vwap", "rsi", "gap"]
    assert set(choice["exits"]) == {"cross", "bb_band", "bb_middle", "supertrend", "counter"}
    assert choice["stop"] == "TSL" and set(choice["targets"]) == {"tsl", "pivot_r1"}
    assert lab.choice_from_cfg(_cfg(cross_exit=False, use_stop=False)) == {
        "entries": [], "exits": [], "stop": "NONE", "targets": [], "source": "CROSS", "stack_gap": 0.05, "stack_fresh": 0,
        "stack_widen": 2, "fib_pull": False, "trade_loss_rs": 0.0}
    fields = lab.settings_for_choice(choice, {"counter_count": 3, "slope_bend_pct": 60.0})
    assert fields["use_vwap"] and fields["use_rsi"] and fields["use_gap_long"] and fields["use_gap_short"] and not fields["use_macd"]
    assert fields["bb_exit"] == "BOTH" and fields["st_exit"] and fields["counter_exit_count"] == 3 and fields["use_stop"] and fields["stop_type"] == "TSL"
    assert fields["pivot_target"] == "R1" and fields["slope_exit"] is False


def _synthetic_trades() -> list[dict]:
    """Two trades on one stock: A at 10:00, its cross exit at 11:00 opening B; B runs to a cross at 12:00."""
    t = lambda hh, mm: int(dt.datetime.combine(D1, dt.time(hh, mm), tzinfo=IST).timestamp())  # noqa: E731
    checks_ok = {name: True for name in lab.ENTRY_CHECKS}
    none = {name: None for name in lab.EXIT_RULES}
    a = {
        "symbol": "X", "day": D1.isoformat(), "side": "LONG", "cross_ts": t(9, 55), "entry_ts": t(10, 0), "entry_price": 100.0,
        "atr": 1.0, "qty": 10, "checks": {**checks_ok, "rsi": False},
        "exits": {**none, "cross": [t(11, 0), 104.0], "supertrend": [t(10, 30), 102.0]},
        "stops": {"ATR": [t(10, 10), 99.0], "TSL": None, "SUPERTREND": None, "VWAP": None},
        "targets": {"tsl": [t(10, 10), 101.5], "pivot_r1": None, "pivot_r2": None},
        "square": [t(15, 15), 110.0], "best": 10.0, "worst": -1.0,
    }
    b = {
        **a, "side": "SHORT", "cross_ts": t(10, 55), "entry_ts": t(11, 0), "entry_price": 104.0, "checks": checks_ok,
        "exits": {**none, "cross": [t(12, 0), 103.0]}, "stops": {"ATR": None, "TSL": None, "SUPERTREND": None, "VWAP": None},
        "targets": {"tsl": None, "pivot_r1": None, "pivot_r2": None}, "square": [t(15, 15), 90.0],
    }
    return [a, b]


def test_the_combiner_applies_checks_exits_stops_and_the_in_position_rule():
    trades = _synthetic_trades()
    base = lab.evaluate(trades, {"entries": [], "exits": ["cross"], "stop": "NONE"})
    assert base["totals"]["trades"] == 2 and [k["reason"] for k in base["trades"]] == ["MA_CROSS", "MA_CROSS"]
    assert base["trades"][0]["gross"] == 40.0 and base["trades"][1]["gross"] == 10.0
    assert base["trades"][0]["net"] < 40.0  # charges taken off
    # each stock on each day adds up to the day rows and the stock rows
    pairs = base["per_stock_day"]
    assert sum(p["trades"] for p in pairs) == 2
    for d in base["per_day"]:
        assert round(sum(p["gross"] for p in pairs if p["day"] == d["day"]), 2) == d["gross"]
    for st in base["per_stock"]:
        assert round(sum(p["gross"] for p in pairs if p["symbol"] == st["symbol"]), 2) == st["gross"]
    # the RSI check refuses A; B is kept
    got = lab.evaluate(trades, {"entries": ["rsi"], "exits": ["cross"], "stop": "NONE"})
    assert got["totals"]["trades"] == 1 and got["skipped"]["refused"] == 1 and got["trades"][0]["side"] == "SHORT"
    # cross exit off: A runs to the square-off and B starts while A is held, so B is skipped
    held = lab.evaluate(trades, {"entries": [], "exits": [], "stop": "NONE"})
    assert held["totals"]["trades"] == 1 and held["trades"][0]["reason"] == "EOD_SQUARE_OFF" and held["skipped"]["in_position"] == 1
    assert held["trades"][0]["gross"] == 100.0
    # the earliest of the chosen exits wins; a stop beats a target at the same minute
    st = lab.evaluate(trades, {"entries": [], "exits": ["cross", "supertrend"], "stop": "NONE"})
    assert st["trades"][0]["reason"] == "SUPERTREND" and st["trades"][0]["gross"] == 20.0
    stop = lab.evaluate(trades, {"entries": [], "exits": ["cross"], "stop": "ATR", "targets": ["tsl"]})
    assert stop["trades"][0]["reason"] == "ATR_SL_HIT" and stop["trades"][0]["gross"] == -10.0
    target = lab.evaluate(trades, {"entries": [], "exits": ["cross"], "stop": "NONE", "targets": ["tsl"]})
    assert target["trades"][0]["reason"] == "TARGET_HIT"
    # the time window and a quantity override
    late = lab.evaluate(trades, {"entries": [], "exits": ["cross"], "stop": "NONE", "entry_from": "10:30"})
    assert late["totals"]["trades"] == 1 and late["skipped"]["outside_window"] == 1
    big = lab.evaluate(trades, {"entries": [], "exits": ["cross"], "stop": "NONE", "qty": 100})
    assert big["trades"][0]["gross"] == 400.0
    # per-stock daily cap from the bot's settings
    capped = lab.evaluate(trades, {"entries": [], "exits": ["cross"], "stop": "NONE"}, {"max_trades_per_stock": 1})
    assert capped["totals"]["trades"] == 1 and capped["skipped"]["stock_cap"] == 1
    # unknown names are dropped, not an error
    assert lab.clean_choice({"entries": ["nope", "rsi"], "exits": ["x"], "stop": "weird"}) == {
        "entries": ["rsi"], "exits": [], "stop": "NONE", "targets": [], "entry_from": "09:20", "entry_to": "15:30", "qty": 0,
        "symbols": [], "margin_pct": 20.0, "source": "CROSS", "stack_gap": 0.05,
        "stack_widen": None, "stack_fresh": 0, "trade_loss_rs": 0.0, "fib_pull": False, "hold_days": 0,
    }
    # the settings the replay needs for this choice ride along
    assert stop["settings"]["use_stop"] and stop["settings"]["stop_type"] == "ATR" and stop["settings"]["cross_exit"]


def test_ticked_stocks_and_the_capital_the_trades_needed():
    trades = _synthetic_trades()
    other = {**trades[0], "symbol": "Y", "entry_price": 50.0, "exits": {**trades[0]["exits"], "cross": [trades[1]["entry_ts"], 51.0]}}
    rows = trades + [other]
    every = lab.evaluate(rows, {"entries": [], "exits": ["cross"], "stop": "NONE"})
    assert every["totals"]["trades"] == 3 and [u["symbol"] for u in every["universe"]] == ["X", "Y"]
    assert every["universe"][0]["signals"] == 2
    cap = every["capital"]
    # X's A (10 x 100) and Y (10 x 50) are open together 10:00-11:00; both free their money at 11:00 before B
    # (10 x 104) opens then, so the most in use at once is 1,500, not 1,000 + 500 + 1,040
    assert cap["peak_value"] == 1500.0 and cap["peak_open"] == 2 and cap["max_trade_value"] == 1040.0
    assert cap["peak_margin"] == 300.0 and cap["margin_pct"] == 20.0
    assert cap["return_pct"] == round(every["totals"]["gross"] / 1500.0 * 100, 2)
    only_y = lab.evaluate(rows, {"entries": [], "exits": ["cross"], "stop": "NONE", "symbols": ["y"], "margin_pct": 50})
    assert only_y["totals"]["trades"] == 1 and only_y["trades"][0]["symbol"] == "Y" and only_y["skipped"]["unticked"] == 2
    assert only_y["capital"]["peak_value"] == 500.0 and only_y["capital"]["peak_margin"] == 250.0
    assert len(only_y["universe"]) == 2  # the tab still lists every stock of the run
    assert lab.evaluate([], {"stop": "NONE"})["capital"]["peak_value"] == 0.0


def test_recommend_lists_every_rule_and_climbs_to_a_better_choice(monkeypatch):
    monkeypatch.setattr(lab, "SEARCH_MIN_TRADES", 1)
    trades = _synthetic_trades()
    rec = lab.recommend(trades, {"entries": [], "exits": ["cross"], "stop": "NONE"})
    names = {(r["kind"], r["name"]) for r in rec["rows"]}
    assert ("entry", "rsi") in names and ("exit", "supertrend") in names and ("stop", "ATR") in names and ("target", "tsl") in names
    row = next(r for r in rec["rows"] if r["kind"] == "entry" and r["name"] == "rsi")
    assert row["on"] is False and row["trades_changed"] == 1 and row["label"] == lab.ENTRY_CHECKS["rsi"]
    assert next(r for r in rec["rows"] if r["kind"] == "exit" and r["name"] == "macd")["label"] == lab.EXIT_RULES["macd"]
    assert rec["rows"][0]["delta_net"] >= rec["rows"][-1]["delta_net"]
    # turning the cross exit off makes 100 on A: the greedy search finds it
    assert rec["best"]["totals"]["net"] > rec["now"]["net"] and rec["best"]["steps"]
    # judged by return on capital: every row carries the capital it needs and the return on it, best first
    roc = lab.recommend(trades, {"entries": [], "exits": ["cross"], "stop": "NONE"}, judge="ROC")
    assert roc["judge"] == "ROC" and roc["now"]["peak_margin"] > 0 and roc["now"]["roc"] is not None
    got = [r["roc_changed"] for r in roc["rows"] if r["roc_changed"] is not None]
    assert got == sorted(got, reverse=True)
    assert roc["best"]["totals"]["roc"] >= roc["now"]["roc"]
    # a set that makes less money with far less capital wins on return, not on rupees
    big = {"net": 1000.0, "roc": 1.0}
    small = {"net": 600.0, "roc": 6.0}
    assert lab._score(small, "ROC") > lab._score(big, "ROC") and lab._score(big, "NET") > lab._score(small, "NET")
    assert lab._score({"net": 0.0, "roc": None}, "ROC") == float("-inf")


@pytest.mark.asyncio
async def test_the_candle_cache_downloads_each_day_once(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    calls: list[tuple] = []
    tape = _tape()

    async def fetch(symbol, start, end):
        calls.append((symbol, start.date(), end.date()))
        return tape

    today = D2 + dt.timedelta(days=1)
    got = await lab.load_tape("TEST", D0, D2, fetch, today=today)
    assert len(got) == 3 * 375 and len(calls) == 1
    again = await lab.load_tape("TEST", D0, D2, fetch, today=today)
    assert len(again) == 3 * 375 and len(calls) == 1  # all three days came from the cache
    # a wider range downloads only the days it lacks
    await lab.load_tape("TEST", D0 - dt.timedelta(days=2), D2, fetch, today=today)
    assert calls[-1][1] == D0 - dt.timedelta(days=2) and calls[-1][2] == D0 - dt.timedelta(days=1)
    # today is never cached
    await lab.load_tape("TEST", D0, today, fetch, today=today)
    assert calls[-1][1] == today and not lab._cache_file("TEST", today).exists()


@pytest.mark.asyncio
async def test_a_run_reads_each_stock_and_keeps_its_trades(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    tape = _tape()

    async def fetch(symbol, start, end):
        if symbol == "BAD":
            raise RuntimeError("no candles")
        return tape

    room = lab.StrategyLab()
    job = room.start(["TEST", "BAD"], D1, D2, 1, lambda symbol: _cfg(), fetch)
    assert job["status"] == "RUNNING" and job["total"] == 2
    for _ in range(200):
        if not room.running:
            break
        await asyncio.sleep(0.05)
    assert job["status"] == "DONE" and job["done"] == 2 and job["errors"][0]["symbol"] == "BAD"
    rows = room.trades_of(job["id"])
    assert rows and rows[0]["symbol"] == "TEST" and job["trades"] == len(rows)
    assert job["choice"] == lab.choice_from_cfg(_cfg()) and job["settings"]["qty"] == 100
    # a fresh object reads the saved jobs and trades back from disk
    again = lab.StrategyLab()
    assert again.job(job["id"])["status"] == "DONE" and len(again.trades_of(job["id"])) == len(rows)
    assert again.delete(job["id"]) and again.job(job["id"]) is None
    # The lab's own candle pick: the stock is read on 15-minute candles whatever the bot's setting says.
    fifteen = room.start(["TEST"], D1, D2, 1, lambda symbol: _cfg(), fetch, minutes=15)
    for _ in range(200):
        if not room.running:
            break
        await asyncio.sleep(0.05)
    assert fifteen["minutes"] == 15 and fifteen["settings"]["candle_minutes"] == 15
    assert lab.settings_for_choice(fifteen["choice"], fifteen["settings"])["candle_minutes"] == 15
    assert job["settings"]["candle_minutes"] == 5
    with pytest.raises(ValueError):
        room.start(["TEST"], D1, D2, 1, lambda s: _cfg(), fetch, minutes=7)
    with pytest.raises(ValueError):
        room.start([], D1, D2, 1, lambda s: _cfg(), fetch)
    with pytest.raises(ValueError):
        room.start(["TEST"], D2, D1, 1, lambda s: _cfg(), fetch)


def test_api_starts_evaluates_recommends_and_deletes(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main

    monkeypatch.setattr(lab, "_LAB", None)
    monkeypatch.setattr(main, "market_is_open", lambda *a, **k: False)
    tape = _tape()

    async def fake_fetch(broker, name, start, end):
        return tape

    monkeypatch.setattr(main, "fetch_frame", fake_fetch)
    with TestClient(main.app) as client:
        view = client.get("/api/strategy-lab").json()
        assert view["running"] is False and [r["name"] for r in view["rules"]["stops"]] == list(lab.STOPS)
        assert client.post("/api/strategy-lab/start", json={"symbols": ["TCS"], "date": "2026/11/03"}).status_code == 400
        assert client.post("/api/strategy-lab/start", json={"symbols": ["TCS"], "date": "2999-01-01"}).status_code == 400
        assert client.post("/api/strategy-lab/start", json={"symbols": [], "date": D1.isoformat()}).status_code == 400
        ok = client.post("/api/strategy-lab/start", json={"symbols": ["TCS", "INFY"], "date": D1.isoformat(), "end_date": D2.isoformat(), "bot": 1})
        assert ok.status_code == 200
        job_id = ok.json()["job"]["id"]
        for _ in range(600):  # up to 30 s: CI runners are slower than a laptop
            view = client.get("/api/strategy-lab").json()
            if not view["running"]:
                break
            time.sleep(0.05)
        assert view["jobs"][0]["status"] == "DONE" and view["jobs"][0]["trades"] > 0
        detail = client.get(f"/api/strategy-lab/{job_id}").json()
        assert detail["result"]["totals"]["trades"] > 0 and detail["result"]["choice"]["exits"] == ["cross"]
        ev = client.post(f"/api/strategy-lab/{job_id}/evaluate", json={"entries": ["rsi"], "exits": ["cross", "supertrend"], "stop": "TSL"})
        assert ev.status_code == 200 and ev.json()["choice"]["stop"] == "TSL" and "per_stock" in ev.json()
        # the widening count reaches evaluate (owner's case: the page's picker changed nothing, the API dropped it)
        three = client.post(f"/api/strategy-lab/{job_id}/evaluate", json={"source": "STACK", "stack_widen": 3, "stack_gap": 0})
        assert three.status_code == 200 and three.json()["choice"]["stack_widen"] == 3
        assert three.json()["settings"]["stack_widen"] == 3
        rec = client.post(f"/api/strategy-lab/{job_id}/recommend", json={"entries": [], "exits": ["cross"], "stop": "ATR"})
        assert rec.status_code == 200 and rec.json()["rows"] and "best" in rec.json()
        assert client.get("/api/strategy-lab/nope").status_code == 404
        # "Backtest this in the replay": the lab's switches go on the bot; with reset the rest goes back to its default
        from models import BotConfig as Cfg

        with database.session_factory()() as db:
            row = db.get(Cfg, 1)
            row.use_vwap, row.always_in, row.sma_fast, row.flip_orders = True, True, 7, True
            db.commit()
        keep = client.post(f"/api/strategy-lab/{job_id}/apply", json={"entries": [], "exits": ["cross"], "stop": "ATR"})
        assert keep.status_code == 200, keep.text
        with database.session_factory()() as db:
            row = db.get(Cfg, 1)
            assert row.use_vwap is False and row.always_in is True and row.sma_fast == 7 and row.flip_orders is True
            row.sma_fast = 9  # the number the run read
            row.max_daily_loss, row.max_trades_per_day = 5_000_000, 40
            db.commit()
        reset = client.post(f"/api/strategy-lab/{job_id}/apply", json={"entries": ["rsi"], "exits": ["cross"], "stop": "TSL", "qty": 250, "reset": True})
        assert reset.status_code == 200, reset.text
        with database.session_factory()() as db:
            row = db.get(Cfg, 1)
            assert row.use_rsi is True and row.use_stop is True and row.stop_type == "TSL" and row.cross_exit is True
            assert row.always_in is False and row.flip_orders is False and row.entry_mode == "SMA"  # back to defaults
            assert row.sma_fast == 9 and row.sma_slow == 21 and row.qty == 250  # the lab's numbers put back
            assert row.max_daily_loss == 5_000_000 and row.max_trades_per_day == 40  # the bot's own daily limits stay
        # "Will a backtest match this?" is the bot's settings now, not the list saved when the days were read.
        assert all(r["field"] != "always_in" for r in client.get(f"/api/strategy-lab/{job_id}/not-played").json()["not_played"])
        with database.session_factory()() as db:
            db.get(Cfg, 1).always_in = True
            db.commit()
        assert any(r["field"] == "always_in" for r in client.get(f"/api/strategy-lab/{job_id}/not-played").json()["not_played"])
        assert any(r["field"] == "always_in" for r in client.get(f"/api/strategy-lab/{job_id}").json()["job"]["not_played"])
        with database.session_factory()() as db:
            db.get(Cfg, 1).always_in = False
            db.commit()
        # "Apply to bot": another bot, no replay
        import bots

        other = client.post(f"/api/strategy-lab/{job_id}/apply", json={"entries": ["vwap"], "exits": ["cross"], "stop": "ATR", "to_bot": 3})
        assert other.status_code == 200 and other.json()["bot"] == 3, other.text
        with database.session_factory()() as db:
            assert db.get(Cfg, bots.config_id_for(3)).use_vwap is True and db.get(Cfg, 1).use_vwap is False
        assert client.post(f"/api/strategy-lab/{job_id}/apply", json={"to_bot": 9}).status_code == 422
        assert client.post("/api/strategy-lab/nope/apply", json={}).status_code == 404
        assert client.delete(f"/api/strategy-lab/{job_id}").status_code == 200
        assert client.get(f"/api/strategy-lab/{job_id}").status_code == 404
    database.reset_engine()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"use_fib": True, "fib_zone_from": 0, "fib_zone_to": 100, "fib_lookback": 5, "fib_min_swing_pct": 0},
        # Groww's chart indicators as entry checks and exits (indicator_lib.py): the bot and the lab read the same
        {"ind_entry": "roc,dmi", "ind_exit": "stoch"},
        {"ind_entry": "mfi,obv", "ind_exit": "psar,hma", "cross_exit": False},
    ],
)
async def test_the_lab_matches_the_replay_engine_on_the_base_strategy(tmp_path, monkeypatch, extra):
    """The lab's base trades (SMA cross in and out, ATR stop) land on the same minutes and sides as the bot
    replaying the same day; the fills differ only by the price walk inside the entry minute."""
    from tests.test_replay import DAY, _frames, _run_day
    from replay import ReplayEngine, ReplayFeed

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/replay.db")
    monkeypatch.setattr("strategy_engine._schedule_whatsapp", lambda msg: None)
    import database

    database.reset_engine()
    database.init_db()
    with database.session_factory()() as s:
        row = s.get(BotConfig, 1)
        row.symbol = "TCS"
        row.trade_symbols = "TCS"
        row.qty = 10
        for key, value in extra.items():  # the Fibonacci zone check too (its answer is read like the other checks)
            setattr(row, key, value)
        s.commit()
    clock = dt.datetime.combine(DAY, dt.time(9, 15), tzinfo=IST)
    engine = ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"])
    cfg = engine.load_config()
    await engine.tick(clock)
    engine.hold_for_next_cross(["TCS"])
    engine.status = "RUNNING"
    await _run_day(engine, dt.time(15, 20))
    from models import TradeLog

    with database.session_factory()() as s:
        rows = s.query(TradeLog).order_by(TradeLog.entry_time).all()
        bot = [(r.direction, r.entry_time.strftime("%H:%M"), r.exit_time.strftime("%H:%M"), r.exit_reason, float(r.gross_pnl or 0)) for r in rows]
    database.reset_engine()
    assert bot, "the sine wave gives the bot trades"

    trades, settings = lab.analyze_stock("TCS", _frames()["TCS"], cfg, [DAY])
    got = lab.evaluate(trades, lab.choice_from_cfg(cfg), settings)
    mine = [(k["side"], _hhmm(k["entry_ts"]), _hhmm(k["exit_ts"]), k["reason"], k["gross"]) for k in got["trades"]]
    assert [m[:4] for m in mine] == [b[:4] for b in bot], f"lab {mine}\nbot {bot}"
    # the same minutes, so the P&L differs only by the walk inside the fill minutes (under a rupee a share here)
    for m, b in zip(mine, bot):
        assert abs(m[4] - b[4]) <= 10 * 1.0, (m, b)


def test_the_newer_settings_rules_are_answered_and_round_trip():
    """Fresh trend, opening range, executed volume, smaller candles, the exit candle, the executed volume exit, the smart
    stop, the staged plan and the ATR / day level / safety-net targets are in the lab and in "what each rule adds"."""
    trades, settings = lab.analyze_stock("TEST", _tape(), _cfg(), [D1, D2])
    first = trades[0]
    for name in ("fresh", "or_volume", "or_vwap", "or_spread", "or_break", "flow", "small_colour"):
        assert isinstance(first["checks"][name], bool)
    assert settings["exit_candle_minutes"] == 15 and settings["sc_minutes"] == "1,3"
    long_trend = next(t for t in trades if t["side"] == "LONG")
    # The 10:15-10:45 rise then flat: a long's safety net and ATR target are reachable, the stops are real prices.
    for kind in ("SMART", "PLAN"):
        hit = long_trend["stops"][kind]
        assert hit is None or (hit[0] >= long_trend["entry_ts"] and hit[1] > 0)
    assert long_trend["targets"]["net"] is None or long_trend["targets"]["net"][1] > long_trend["entry_price"]
    assert long_trend["exits"]["exit_candle"] is None or long_trend["exits"]["exit_candle"][0] > long_trend["entry_ts"]

    cfg = _cfg(use_fresh=True, use_or_break=True, flow_entry=True, sc_entry=True, sc_minutes="1",
               exit_candle_minutes=15, flow_exit=True, use_stop=True, stop_type="ATR", stop_plan=True,
               atr_target_mult=2.0, day_target=True, target_net=True)
    choice = lab.choice_from_cfg(cfg)
    assert {"fresh", "or_break", "flow", "small_colour"} <= set(choice["entries"])
    assert {"exit_candle", "flow_exit"} <= set(choice["exits"])
    assert choice["stop"] == "PLAN" and {"atr", "day_level", "net"} <= set(choice["targets"])
    back = lab.settings_for_choice(choice, lab.lab_settings(cfg))
    assert back["use_fresh"] and back["use_or_break"] and back["flow_entry"] and back["sc_entry"]
    assert back["exit_candle_minutes"] == 15 and back["flow_exit"] and back["flow_exit_mode"] == "EXIT"
    assert back["stop_type"] == "ATR" and back["stop_plan"] is True
    assert back["atr_target_mult"] == 2.0 and back["day_target"] and back["target_net"]
    smart = lab.settings_for_choice({**choice, "stop": "SMART", "targets": []}, lab.lab_settings(cfg))
    assert smart["stop_type"] == "SMART" and smart["stop_plan"] is False and smart["atr_target_mult"] == 0.0

    names = {(kind, name) for kind, name, _ in lab._toggles(lab.clean_choice(choice))}
    assert ("entry", "fresh") in names and ("exit", "flow_exit") in names
    assert ("stop", "SMART") in names and ("target", "net") in names
    out = lab.evaluate(trades, lab.clean_choice({"stop": "SMART", "targets": ["net", "atr"], "exits": ["exit_candle"]}))
    assert out["totals"]["trades"] >= 1


def test_a_run_read_before_the_newer_rules_leaves_them_out_of_what_each_rule_adds():
    trades, settings = lab.analyze_stock("TEST", _tape(), _cfg(), [D1, D2])
    for t in trades:
        t["checks"].pop("fresh")
        t["stops"].pop("SMART")
        t["targets"].pop("net")
    assert lab.missing_rules(trades) == ["entry:fresh", "stop:SMART", "target:net"]
    rec = lab.recommend(trades, {}, settings)
    names = {(r["kind"], r["name"]) for r in rec["rows"]}
    assert ("entry", "fresh") not in names and ("stop", "SMART") not in names and ("target", "net") not in names
    assert rec["missing"] == ["entry:fresh", "stop:SMART", "target:net"]
    assert lab.evaluate(trades, lab.clean_choice({}), settings)["missing"] == ["entry:fresh", "stop:SMART", "target:net"]


def _bot_stack_entries(rich: pd.DataFrame, cfg) -> list[tuple[int, str]]:
    """The candles the bot's own three-SMA entry (stack_entry.call, once per widening run) would enter on."""
    import stack_entry

    out, done = [], None
    for i in range(1, len(rich) - 1):
        side, start, _ = stack_entry.call(rich.iloc[: i + 2], cfg)
        if side is None:
            continue
        if done and done[0] == side and start <= done[1]:
            continue
        out.append((i, side))
        done = (side, int(rich["ts"].iloc[i]))
    return out


@pytest.mark.parametrize("gap,fresh,widen", [(0.0, 0, 2), (0.05, 0, 2), (0.1, 0, 2), (0.0, 3, 2), (0.05, 6, 2),
                                              (0.0, 0, 1), (0.05, 0, 3), (0.0, 0, 4), (0.0, 0, 7)])
def test_three_sma_entries_match_the_bots_own_stack_entry(gap, fresh, widen):
    """The lab's STACK source enters on the same candles as the bot's "Enter on three SMAs with widening gaps", with
    and without the fresh line-up check."""
    from candles import resample
    import indicators

    cfg = _cfg(stack_entry=True, stack_widen=widen, stack_third=50, stack_min_gap=gap, stack_fresh=bool(fresh),
               stack_fresh_candles=fresh or 6)
    # The run is read at the bot's 2 candles; every widening choice is in it (7 only when the bot uses 7).
    s = lab.lab_settings(_cfg(stack_entry=True, stack_widen=7 if widen == 7 else 2, stack_third=50))
    rich = indicators.enrich(resample(_tape(), 5).reset_index(drop=True), 9, 21, 14)
    got = [(i, side) for i, side, steps, age in lab._stack_signals(rich, s)
           if [widen, gap] in steps and (not fresh or age <= fresh)]
    assert got == _bot_stack_entries(rich, cfg)
    if not fresh:
        assert got  # the test tape trends enough to stack


def test_the_stack_source_is_its_own_set_of_trades():
    cfg = _cfg(stack_entry=True, stack_widen=2, stack_third=50)
    trades, settings = lab.analyze_stock("TEST", _tape(), cfg, [D1, D2])
    sources = {t["source"] for t in trades}
    assert sources == {"cross", "stack"}
    stack = [t for t in trades if t["source"] == "stack"]
    assert all(t["stack_steps"] for t in stack) and set(stack[0]["exits"]) == set(lab.EXIT_RULES)
    base = {"exits": ["cross"], "stop": "ATR"}
    cross_out = lab.evaluate(trades, {**base, "source": "CROSS"}, settings)
    stack_out = lab.evaluate(trades, {**base, "source": "STACK", "stack_gap": 0.0}, settings)
    assert cross_out["totals"]["trades"] and stack_out["totals"]["trades"]
    assert stack_out["totals"]["trades"] <= sum(1 for t in stack if 0.0 in t["gap_steps"])
    assert lab.evaluate(trades, {**base, "source": "STACK", "stack_gap": 0.5}, settings)["totals"]["trades"] <= stack_out["totals"]["trades"]
    every = lab.evaluate(trades, {**base, "source": "STACK", "stack_gap": 0.0}, settings)["totals"]["trades"]
    fresh = lab.evaluate(trades, {**base, "source": "STACK", "stack_gap": 0.0, "stack_fresh": 2}, settings)["totals"]["trades"]
    assert fresh <= every and all("stack_age" in t for t in stack)
    assert lab.settings_for_choice({**base, "source": "STACK", "stack_fresh": 4}, settings)["stack_fresh_candles"] == 4
    fields = lab.settings_for_choice({**base, "source": "STACK", "stack_gap": 0.1}, settings)
    assert fields["stack_entry"] and fields["stack_only"] and fields["stack_min_gap"] == 0.1 and fields["stack_widen"] == 2
    assert lab.settings_for_choice({**base, "source": "CROSS"}, settings)["stack_entry"] is False
    # the widening count is a choice too (owner's request): 1 candle lets in at least as many runs as 3
    one = lab.evaluate(trades, {**base, "source": "STACK", "stack_gap": 0.0, "stack_widen": 1}, settings)["totals"]["trades"]
    three = lab.evaluate(trades, {**base, "source": "STACK", "stack_gap": 0.0, "stack_widen": 3}, settings)["totals"]["trades"]
    assert one >= every >= three and one
    # 1 candle enters a run earlier than 3: different candles
    at = lambda w: {t["entry_ts"] for t in stack if any(int(x) == w and float(g) == 0.0 for x, g in t["stack_steps"])}  # noqa: E731
    assert at(1) and at(3) and at(1) != at(3)
    assert lab.settings_for_choice({**base, "source": "STACK", "stack_widen": 3}, settings)["stack_widen"] == 3
    assert lab.clean_choice({"source": "STACK", "stack_widen": 9})["stack_widen"] is None
    # a run read before the choice (gap_steps only) still plays at the bot's own count, and nothing else
    old = [{k: v for k, v in t.items() if k != "stack_steps"} for t in trades]
    assert lab.evaluate(old, {**base, "source": "STACK", "stack_gap": 0.0, "stack_widen": 2}, settings)["totals"]["trades"] == every
    assert lab.evaluate(old, {**base, "source": "STACK", "stack_gap": 0.0, "stack_widen": 3}, settings)["totals"]["trades"] == 0
    assert lab.choice_from_cfg(_cfg(stack_entry=True, stack_only=True, stack_min_gap=0.12))["source"] == "STACK"
    assert lab.choice_from_cfg(_cfg(stack_entry=True, stack_only=True, stack_min_gap=0.12))["stack_gap"] == 0.1
    # a run read before the source existed says so
    old = [{k: v for k, v in t.items() if k not in ("source", "gap_steps")} for t in trades if t["source"] == "cross"]
    assert lab.evaluate(old, base, settings)["stack_missing"] is True


def test_the_three_line_exit_matches_the_bots_own_triple_exit():
    """The lab's "Three lines" exit closes on the candle the bot's triple_exit.crossed_against fires, next open."""
    import triple_exit

    cfg = _cfg(sma_slow=50, sma_medium=21, triple_exit=True, stack_entry=True, stack_widen=2)
    trades, settings = lab.analyze_stock("TEST", _tape(), cfg, [D1, D2])
    assert settings["sma_medium"] == 21 and lab._triple_pair(settings) == (9, 21)
    from candles import resample
    import indicators

    rich = indicators.enrich(resample(_tape(), 5).reset_index(drop=True), 9, 50, 14)
    ts = rich["ts"].tolist()
    checked = 0
    for t in trades:
        hit = t["exits"]["triple"]
        e = ts.index(t["entry_ts"])
        want = None
        j = e
        while j < len(rich) - 1 and dt.datetime.fromtimestamp(ts[j + 1], IST).date().isoformat() == t["day"]:
            if triple_exit.crossed_against(rich.iloc[: j + 1], t["side"], cfg)[0]:
                want = ts[j + 1] if ts[j + 1] < t["square"][0] else None
                break
            j += 1
        assert (hit[0] if hit else None) == want
        checked += bool(hit)
    assert checked  # the test tape turns enough to cross
    assert "triple" in lab.choice_from_cfg(cfg)["exits"]
    fields = lab.settings_for_choice({"exits": ["triple"], "stop": "ATR"}, settings)
    assert fields["triple_exit"] is True and fields["cross_exit"] is False
    # two lines only: the pair is fast / slow, so the replay gets the SMA cross exit
    two = lab.lab_settings(_cfg())
    assert lab._triple_pair(two) == (9, 21)
    assert lab.settings_for_choice({"exits": ["triple"], "stop": "ATR"}, two)["cross_exit"] is True


def test_auto_arm_picks_keep_only_trades_after_the_arm_minute():
    """With auto-arm picks only a stock's trades on the day it was armed, entered after its arm minute, count."""
    def at(day, hhmm):
        hh, mm = map(int, hhmm.split(":"))
        return int(dt.datetime.combine(day, dt.time(hh, mm), tzinfo=IST).timestamp())

    trades = [
        {"symbol": "TEST", "day": D1.isoformat(), "entry_ts": at(D1, "10:00")},   # before the arm: dropped
        {"symbol": "TEST", "day": D1.isoformat(), "entry_ts": at(D1, "10:30")},   # the arm minute itself: dropped
        {"symbol": "TEST", "day": D1.isoformat(), "entry_ts": at(D1, "10:35")},   # after: kept
        {"symbol": "TEST", "day": D2.isoformat(), "entry_ts": at(D2, "11:00")},   # not armed that day: dropped
        {"symbol": "OTHER", "day": D1.isoformat(), "entry_ts": at(D1, "11:00")},  # never armed: dropped
    ]
    picks = {D1.isoformat(): [{"symbol": "TEST", "at": "10:30", "side": "LONG", "why": "strong"}], D2.isoformat(): []}
    kept = lab.armed_trades(trades, picks)
    assert [(_hhmm(t["entry_ts"]), t["armed_at"]) for t in kept] == [("10:35", "10:30")]


@pytest.mark.asyncio
async def test_a_run_with_auto_arm_picks_reads_only_the_picked_stocks(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    import auto_arm

    tape = _tape()

    async def fetch(symbol, start, end):
        return tape

    seen: list[tuple[dt.date, set]] = []

    def fake_picks(frames, day, rule):
        seen.append((day, set(frames)))
        return [{"symbol": "TEST", "at": "09:30", "side": "LONG", "why": "strong"}] if day == D1 else []

    monkeypatch.setattr(auto_arm, "picks_for_day", fake_picks)
    room = lab.StrategyLab()
    rule = auto_arm.AutoArmRule(source="TREND")
    job = room.start(["TEST", "SKIP"], D1, D2, 1, lambda symbol: _cfg(), fetch, pick_rule=rule)
    for _ in range(200):
        if not room.running:
            break
        await asyncio.sleep(0.05)
    assert job["status"] == "DONE" and job["pick"]["kind"] == auto_arm.KIND
    # every stock of the universe is read for the picks; only the picked one is analysed, on its own day
    assert [d for d, _ in seen] == [D1, D2] and seen[0][1] == {"TEST", "SKIP"}
    assert job["picks"] == {D1.isoformat(): [{"symbol": "TEST", "at": "09:30", "side": "LONG", "why": "strong"}], D2.isoformat(): []}
    rows = room.trades_of(job["id"])
    assert rows and {r["symbol"] for r in rows} == {"TEST"} and {r["day"] for r in rows} == {D1.isoformat()}
    assert all(r["armed_at"] == "09:30" for r in rows)
    assert job["settings"]["qty"] == 100 and job["choice"] == lab.choice_from_cfg(_cfg())


def test_api_starts_a_run_on_auto_arm_picks(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    monkeypatch.setenv("SCALP_ALERTS_FILE", str(tmp_path / "alerts.json"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import auto_arm
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main

    monkeypatch.setattr(lab, "_LAB", None)
    monkeypatch.setattr(main, "market_is_open", lambda *a, **k: False)
    tape = _tape()

    async def fake_fetch(broker, name, start, end):
        return tape

    monkeypatch.setattr(main, "fetch_frame", fake_fetch)
    rules: list = []

    def fake_picks(frames, day, rule):
        rules.append(rule)
        return [{"symbol": "TCS", "at": "09:30", "side": "LONG", "why": "strong"}]

    monkeypatch.setattr(auto_arm, "picks_for_day", fake_picks)
    body = {"symbols": ["TCS", "INFY"], "date": D1.isoformat(), "end_date": D2.isoformat(), "bot": 1,
            "auto_arm": {"first": "09:30", "last": "11:00", "every_min": 5, "minutes": 5, "min_checks": 7, "max_day": 3}}
    with TestClient(main.app) as client:
        bad = {**body, "auto_arm": {**body["auto_arm"], "first": "12:00"}}
        assert client.post("/api/strategy-lab/start", json=bad).status_code == 400
        ok = client.post("/api/strategy-lab/start", json=body)
        assert ok.status_code == 200
        for _ in range(600):
            view = client.get("/api/strategy-lab").json()
            if not view["running"]:
                break
            time.sleep(0.05)
        job = view["jobs"][0]
        assert job["status"] == "DONE" and job["pick"]["min_checks"] == 7 and job["pick"]["max_day"] == 3
        assert job["pick"]["source"] == "TREND" and set(job["picks"]) == {D1.isoformat(), D2.isoformat()}
        assert rules and rules[0].first == dt.time(9, 30) and rules[0].last == dt.time(11, 0)


def test_the_lab_names_the_settings_it_does_not_play():
    """A bot's settings in use that the lab cannot play are listed (why a backtest of the same bot differs)."""
    import backtest_compare
    import main

    defaults = main.strategy_defaults()
    assert lab.not_played(defaults, defaults, backtest_compare.in_use) == []
    fields = {**defaults, "entry_mode": "COLOUR", "colour_exit_on": True, "join_trend": True, "use_vwap": True,
              "flow_trigger_pct": 70, "tsl_sl_points": 3, "turn_alert": True, "counter_exit_count": 2}
    rows = lab.not_played_all(fields, {"SBIN": {"always_in": True}, "TCS": {}}, defaults, backtest_compare.in_use)
    names = [r["field"] for r in rows]
    assert names[0] == "entry_mode"
    assert {"colour_exit_on", "join_trend", "always_in"} <= set(names)
    # Played rules, numbers whose switch is off and alert-only settings are not listed.
    assert not {"use_vwap", "flow_trigger_pct", "tsl_sl_points", "turn_alert", "counter_exit_count"} & set(names)
    assert next(r for r in rows if r["field"] == "always_in")["stocks"] == ["SBIN"]
    assert next(r for r in rows if r["field"] == "join_trend")["stocks"] == []


def test_the_loss_limit_per_trade_closes_a_losing_trade_at_any_amount_and_quantity():
    """trade_loss.py in the lab: the same ₹ amount closes a trade that far against it, a winner is left alone."""
    t = lambda hh, mm: int(dt.datetime.combine(D1, dt.time(hh, mm), tzinfo=IST).timestamp())  # noqa: E731
    a, b = _synthetic_trades()
    # A (long 100): down 0.5 by 10:05, 2.0 at 10:20 where the 10:20 minute opened already 1.5 down
    a = {**a, "loss_steps": [[t(10, 5), 0.1, 0.5], [t(10, 20), 1.5, 2.0]]}
    b = {**b, "loss_steps": []}
    off = lab.evaluate([a, b], {"entries": [], "exits": ["cross"], "stop": "NONE"})
    assert off["trades"][0]["reason"] == "MA_CROSS"
    # ₹5 at qty 10 = 0.5 points: closed at 10:05 at 99.5
    hit = lab.evaluate([a, b], {"entries": [], "exits": ["cross"], "stop": "NONE", "trade_loss_rs": 5})
    first = hit["trades"][0]
    assert first["reason"] == "TRADE_LOSS_LIMIT" and first["exit_price"] == 99.5 and first["gross"] == -5.0
    # ₹10 = 1 point: reached in the 10:20 minute, which opened 1.5 down, so it fills at that open (98.5)
    gap = lab.evaluate([a, b], {"entries": [], "exits": ["cross"], "stop": "NONE", "trade_loss_rs": 10})
    assert gap["trades"][0]["exit_price"] == 98.5
    # a bigger quantity: ₹10 at qty 100 = 0.1 point, closed at 10:05
    big = lab.evaluate([a, b], {"entries": [], "exits": ["cross"], "stop": "NONE", "trade_loss_rs": 10, "qty": 100})
    assert big["trades"][0]["exit_price"] == 99.9
    # never reached: the trade keeps its own exit; B, never against it, keeps its cross exit
    far = lab.evaluate([a, b], {"entries": [], "exits": ["cross"], "stop": "NONE", "trade_loss_rs": 1000})
    assert [k["reason"] for k in far["trades"]] == ["MA_CROSS", "MA_CROSS"]
    # the bot gets the same setting from the lab
    assert hit["settings"]["trade_loss_rs"] == 5.0
    # a run read before the rule names it as missing
    old = {k: v for k, v in a.items() if k != "loss_steps"}
    assert "loss_limit" in lab.missing_rules([old]) and "loss_limit" not in lab.missing_rules([a])


def test_base_trades_carry_the_loss_steps():
    trades, _settings = lab.analyze_stock("TCS", _tape(), _cfg(), [D1, D2])
    assert trades and all("loss_steps" in t for t in trades)
    worst = [t for t in trades if t["loss_steps"]]
    assert worst and all(s[2] > 0 for t in worst for s in t["loss_steps"])
    for t in worst:  # each step is a new worst
        seq = [s[2] for s in t["loss_steps"]]
        assert seq == sorted(seq)


def test_numbers_panel_changes_a_copy_and_the_answers():
    cfg = _cfg(counter_exit_count=4, target_net_keep=70.0, day_target_min_pct=0.3)
    out = lab.apply_numbers(cfg, {"counter_exit_count": 1, "target_net_keep": 55.0, "not_a_number": 3})
    assert out is not cfg and cfg.counter_exit_count == 4 and out.counter_exit_count == 1 and not hasattr(out, "not_a_number")
    assert lab.apply_numbers(cfg, {}) is cfg
    fields = lab.lab_settings(out)["fields"]
    assert fields["counter_exit_count"] == 1 and fields["target_net_keep"] == 55.0 and set(fields) == set(lab.NUMBER_NAMES)
    # The counter-candle exit fires sooner with 1 candle than with 4
    slow, _ = lab.analyze_stock("TEST", _tape(), cfg, [D1, D2])
    fast, _ = lab.analyze_stock("TEST", _tape(), out, [D1, D2])
    first = lambda trades: [t["exits"].get("counter") for t in trades]  # noqa: E731
    assert first(slow) != first(fast)
    # Carried onto the bot on reset, the net and day target included
    numbers = lab.numbers_for_bot(lab.lab_settings(out), lab.clean_choice({}))
    assert numbers["target_net_keep"] == 55.0 and numbers["day_target_min_pct"] == 0.3


def test_api_reads_the_days_with_lab_numbers_and_carries_them(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main

    monkeypatch.setattr(lab, "_LAB", None)
    monkeypatch.setattr(main, "market_is_open", lambda *a, **k: False)
    tape = _tape()

    async def fake_fetch(broker, name, start, end):
        return tape

    monkeypatch.setattr(main, "fetch_frame", fake_fetch)
    with TestClient(main.app) as client:
        meta = client.get("/api/strategy-lab").json()["rules"]["numbers"]
        assert any(n["field"] == "target_net_keep" and n["rule"] == "target:net" for n in meta)
        base = {"symbols": ["TCS"], "date": D1.isoformat(), "end_date": D2.isoformat(), "bot": 1}
        assert client.post("/api/strategy-lab/start", json={**base, "numbers": {"use_vwap": True}}).status_code == 400
        assert client.post("/api/strategy-lab/start", json={**base, "numbers": {"target_net_keep": 500}}).status_code == 400
        ok = client.post("/api/strategy-lab/start", json={**base, "numbers": {"counter_exit_count": 2, "target_net_keep": 60}})
        assert ok.status_code == 200, ok.text
        job = ok.json()["job"]
        assert job["numbers"] == {"counter_exit_count": 2, "target_net_keep": 60.0} and job["fields"]["target_net_keep"] == 60.0
        for _ in range(600):
            if not client.get("/api/strategy-lab").json()["running"]:
                break
            time.sleep(0.05)
        from models import BotConfig as Cfg

        with database.session_factory()() as db:
            assert db.get(Cfg, 1).target_net_keep != 60.0  # the bot's Settings untouched by the read
        applied = client.post(f"/api/strategy-lab/{job['id']}/apply", json={"entries": [], "exits": ["cross", "counter"], "stop": "ATR"})
        assert applied.status_code == 200, applied.text
        with database.session_factory()() as db:
            row = db.get(Cfg, 1)
            assert row.target_net_keep == 60.0 and row.counter_exit_count == 2  # carried without reset
    database.reset_engine()


def test_smart_stop_from_the_lab_sizes_its_room_once():
    """The lab sizes the smart stop's room at the entry only, so "Backtest this" turns live re-sizing off."""
    out = lab.settings_for_choice({"stop": "SMART", "entries": [], "exits": [], "targets": []}, {})
    assert out["stop_type"] == "SMART" and out["smart_live"] is False
    assert "smart_live" not in lab.settings_for_choice({"stop": "ATR", "entries": [], "exits": [], "targets": []}, {})


@pytest.mark.asyncio
async def test_an_empty_download_is_not_saved_as_a_day_without_candles(tmp_path, monkeypatch):
    """Owner's case: a replay of recent trading days said Groww had no candles. A download that came back empty
    must not be cached as 'no candles', and a recent empty weekday file is read again."""
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    tape = _tape()
    answers = [tape.iloc[0:0], tape]
    calls: list[tuple] = []

    async def fetch(symbol, start, end):
        calls.append((start.date(), end.date()))
        return answers.pop(0)

    today = D2 + dt.timedelta(days=1)
    first = await lab.load_tape("TEST", D0, D2, fetch, today=today)
    assert first.empty and not lab._cache_file("TEST", D0).exists()
    again = await lab.load_tape("TEST", D0, D2, fetch, today=today)
    assert len(again) == 3 * 375 and len(calls) == 2
    # an empty weekday file saved by an older version is downloaded again while it is recent
    weekday = next(D0 - dt.timedelta(days=i) for i in range(1, 8) if (D0 - dt.timedelta(days=i)).weekday() < 5)
    lab._write_day(lab._cache_file("TEST", weekday), tape.iloc[0:0])
    parts, missing = lab._read_cached_days("TEST", [weekday], today)
    assert missing == [weekday]
    old = weekday - dt.timedelta(days=lab.RECHECK_EMPTY_DAYS + 7)
    lab._write_day(lab._cache_file("TEST", old), tape.iloc[0:0])
    assert lab._read_cached_days("TEST", [old], today)[1] == []  # an old empty day (a holiday) stays cached


def _fib_tape() -> pd.DataFrame:
    """1-minute candles: two quiet days, then a day that rises 1000 → 1010 over 09:15-09:45, dips to 1006 by 09:55,
    rises to 1020 by 10:15 and stays."""
    def path(i: int, p: float) -> float:
        if i < 30:
            return 1000.0 + i / 3
        if i < 40:
            return 1010.0 - (i - 30) * 0.4
        if i < 60:
            return 1006.0 + (i - 40) * 0.7
        return 1020.0

    flat = lambda i, p: 1000.0 + (0.02 if i % 2 else -0.02)  # noqa: E731
    return pd.DataFrame(_day(D0, flat) + _day(D1, flat) + _day(D2, path))


def test_fibonacci_zone_target_and_pullback_are_answered():
    import fibonacci

    cfg = _cfg(candle_minutes=1, fib_lookback=15, fib_min_swing_pct=0.2, fib_pull_level=23.6, fib_pull_candles=10,
               fib_target_ext=127.2)
    trades, settings = lab.analyze_stock("TEST", _fib_tape(), cfg, [D2])
    assert trades and all("fib" in t["checks"] and "fib" in t["targets"] and "fib_role" in t for t in trades)
    # every pullback entry sits next to its at-once entry, at the level (or the open of a minute already past it)
    pulls = [t for t in trades if t["fib_role"] == "pull"]
    assert pulls, "the dip gives a pullback entry"
    for p in pulls:
        plain = next(t for t in trades if t["fib_role"] == "plain" and t["cross_ts"] == p["cross_ts"] and t["side"] == p["side"])
        assert p["entry_ts"] >= plain["entry_ts"]
        better = p["entry_price"] <= plain["entry_price"] if p["side"] == "LONG" else p["entry_price"] >= plain["entry_price"]
        assert better
    # the target is the extension of the swing before the entry, never at a loss
    for t in trades:
        hit = t["targets"]["fib"]
        if hit:
            assert (hit[1] > t["entry_price"]) if t["side"] == "LONG" else (hit[1] < t["entry_price"])
    # evaluate: with the pullback on, a signal with a swing trades only at its level (or not at all)
    off = lab.evaluate(trades, {"exits": ["cross"], "stop": "NONE"}, settings)
    on = lab.evaluate(trades, {"exits": ["cross"], "stop": "NONE", "fib_pull": True}, settings)
    roles_off = {(k["entry_ts"], k["side"]) for k in off["trades"]}
    assert all((p["entry_ts"], p["side"]) not in roles_off or p["entry_ts"] in {t["entry_ts"] for t in trades if t["fib_role"] != "pull"} for p in pulls)
    assert on["totals"]["trades"] <= off["totals"]["trades"] + len(pulls)
    # the zone check is not read for a pullback entry (the bot does not read it while that order waits)
    zoned = lab.evaluate(trades, {"entries": ["fib"], "exits": ["cross"], "stop": "NONE", "fib_pull": True}, settings)
    assert zoned["totals"]["trades"] >= len([k for k in on["trades"] if k.get("entry_ts") in {p["entry_ts"] for p in pulls}])
    # the bot's switches round-trip
    bot = _cfg(use_fib=True, fib_target=True, fib_pull=True)
    choice = lab.choice_from_cfg(bot)
    assert "fib" in choice["entries"] and "fib" in choice["targets"] and choice["fib_pull"] is True
    fields = lab.settings_for_choice(choice)
    assert fields["use_fib"] and fields["fib_target"] and fields["fib_pull"]
    assert lab.EXIT_REASONS["target:fib"] == fibonacci.EXIT_REASON
    assert {"use_fib", "fib_target", "fib_pull"} <= lab.played_fields() and "fib_pull_level".startswith(lab._READ_PREFIXES)
    # what each rule adds lists the three
    rows = lab.recommend(trades, {"exits": ["cross"], "stop": "NONE"}, settings)["rows"]
    names = {(r["kind"], r["name"]) for r in rows}
    assert {("entry", "fib"), ("target", "fib"), ("pull", "fib")} <= names


def test_fib_fill_waits_for_the_level_and_drops_a_broken_swing():
    import numpy as np

    # bot candles of 1 minute: the signal candle 0, the order waits from candle 1
    x = SimpleNamespace(ts=np.array([0, 60, 120, 180, 240, 300], dtype="int64"))
    diff = np.array([1.0, 1.0, 1.0, 1.0, 1.0, 1.0])
    ts = x.ts
    cfg = SimpleNamespace(fib_pull_candles=3)
    # a buy waiting at 100, cancelled under 95: minute 2 dips to 99.5 → filled at 100
    o = np.array([0, 102, 101, 100.5, 101, 101.0])
    h = np.array([0, 103, 102, 101, 102, 102.0])
    lo = np.array([0, 101, 101, 99.5, 100, 100.0])
    got = lab._fib_fill((100.0, 95.0), x, diff, 1, "LONG", "TEST", ts, o, h, lo, 1, 6, 60, 15 * 60, cfg)
    assert got == (180, 100.0, 3)
    # the same minute breaking the swing's start first: dropped
    lo2 = lo.copy()
    lo2[3] = 94.0
    assert lab._fib_fill((100.0, 95.0), x, diff, 1, "LONG", "TEST", ts, o, h, lo2, 1, 6, 60, 15 * 60, cfg) is None
    # never back while the order waits (the signal candle plus 3 more): dropped
    lo3 = np.array([0, 101, 101, 101, 101, 99.0])
    assert lab._fib_fill((100.0, 95.0), x, diff, 1, "LONG", "TEST", ts, o, h, lo3, 1, 6, 60, 15 * 60, cfg) is None
    # the SMAs crossed against the buy on a candle closed after the signal: dropped
    diff2 = diff.copy()
    diff2[1] = -0.5
    assert lab._fib_fill((100.0, 95.0), x, diff2, 1, "LONG", "TEST", ts, o, h, lo, 1, 6, 60, 15 * 60, cfg) is None


@pytest.mark.asyncio
async def test_a_run_cut_short_by_a_restart_resumes_where_it_stopped(tmp_path, monkeypatch):
    """A deploy restarts the server under a read: the next start marks it INTERRUPTED with why, and Resume reads only
    the stocks not read yet, keeping the trades of the ones read (the same table as one whole read)."""
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    monkeypatch.setattr(lab, "PART_EVERY_SEC", 0)
    monkeypatch.setattr(lab, "_version", lambda: "v1")
    tape = _tape()
    hang = asyncio.Event()
    asked: list[str] = []

    async def fetch(symbol, start, end):
        asked.append(symbol)
        if symbol == "C":
            await hang.wait()  # the server goes down while this one is read
        return tape

    room = lab.StrategyLab()
    job = room.start(["A", "B", "C"], D1, D2, 1, lambda symbol: _cfg(), fetch)
    for _ in range(200):
        if job.get("read") == ["A", "B"] and "C" in asked:
            break
        await asyncio.sleep(0.05)
    assert job["read"] == ["A", "B"] and job["progress_at"]
    room._task.cancel()  # the process ends; nothing finishes the run
    per_stock = len([r for r in room._part_rows(job["id"]) if r["symbol"] == "A"])
    assert per_stock > 0

    monkeypatch.setattr(lab, "_version", lambda: "v2")  # the next start runs a new version: a deploy
    after = lab.StrategyLab()
    cut = after.job(job["id"])
    assert cut["status"] == "INTERRUPTED" and "deployed" in cut["why"]
    assert lab.can_resume(cut) and lab.remaining(cut) == ["C"]
    shown = next(j for j in after.view()["jobs"] if j["id"] == job["id"])
    assert shown["resumable"] and shown["left"] == 1

    asked.clear()
    hang.set()
    again = after.resume(job["id"], lambda symbol: _cfg(), fetch)
    assert again["status"] == "RUNNING" and again["resumed"] == 1
    for _ in range(200):
        if not after.running:
            break
        await asyncio.sleep(0.05)
    assert again["status"] == "DONE" and set(asked) == {"C"}  # only the stock left was read (its days and the days after, for holding)
    rows = after.trades_of(job["id"])
    assert {r["symbol"] for r in rows} == {"A", "B", "C"} and len(rows) == 3 * per_stock == again["trades"]
    assert again["done"] == again["total"] == 3 and not lab._part_path(job["id"]).exists()
    assert not lab.can_resume(again)
    with pytest.raises(ValueError):
        after.resume(job["id"], lambda symbol: _cfg(), fetch)


@pytest.mark.asyncio
async def test_a_stopped_run_resumes_and_a_restart_without_a_deploy_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    monkeypatch.setattr(lab, "_version", lambda: "v1")
    job = {"id": "x", "status": "RUNNING", "app_version": "v1", "progress_at": "2026-12-12T10:05:00+05:30",
           "symbols": ["A"], "days": [D1.isoformat()], "read": []}
    assert "restarted" in lab.interrupted_why(job, "v1") and "10:05" in lab.interrupted_why(job, "v1")
    assert "deployed" in lab.interrupted_why(job, "v2")

    tape = _tape()

    async def fetch(symbol, start, end):
        return tape

    room = lab.StrategyLab()
    run = room.start(["A", "B"], D1, D2, 1, lambda symbol: _cfg(), fetch)
    room.stop()
    for _ in range(200):
        if not room.running:
            break
        await asyncio.sleep(0.05)
    assert run["status"] == "STOPPED" and run["why"].startswith("Stopped")
    assert lab.can_resume(run)
    room.resume(run["id"], lambda symbol: _cfg(), fetch)
    for _ in range(200):
        if not room.running:
            break
        await asyncio.sleep(0.05)
    assert run["status"] == "DONE" and {r["symbol"] for r in room.trades_of(run["id"])} == {"A", "B"}


def test_api_resumes_a_cut_short_run_and_asks_when_the_settings_changed(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main

    monkeypatch.setattr(lab, "_LAB", None)
    monkeypatch.setattr(main, "market_is_open", lambda *a, **k: False)
    tape = _tape()

    async def fake_fetch(broker, name, start, end):
        return tape

    monkeypatch.setattr(main, "fetch_frame", fake_fetch)

    def wait_done(client):
        for _ in range(600):
            view = client.get("/api/strategy-lab").json()
            if not view["running"]:
                return view
            time.sleep(0.05)
        return view

    with TestClient(main.app) as client:
        ok = client.post("/api/strategy-lab/start", json={"symbols": ["TCS", "INFY"], "date": D1.isoformat(), "end_date": D2.isoformat()})
        job_id = ok.json()["job"]["id"]
        wait_done(client)
        assert client.post(f"/api/strategy-lab/{job_id}/resume", json={}).status_code == 400  # finished: nothing left
        assert client.post("/api/strategy-lab/nope/resume", json={}).status_code == 404
        # pretend a deploy cut it after TCS
        job = lab.lab().job(job_id)
        job.update(status="INTERRUPTED", read=["TCS"], why="deployed")
        lab.lab()._save_part(job, [r for r in lab.lab().trades_of(job_id) if r["symbol"] == "TCS"])
        assert client.get("/api/strategy-lab").json()["jobs"][0]["left"] == 1
        # the bot's settings changed since: asked first
        cfg = main.engine.load_config()
        job["cfg_sig"] = "something-else"
        refused = client.post(f"/api/strategy-lab/{job_id}/resume", json={})
        assert refused.status_code == 409 and "settings changed" in refused.json()["detail"]
        go = client.post(f"/api/strategy-lab/{job_id}/resume", json={"force": True})
        assert go.status_code == 200 and go.json()["job"]["status"] == "RUNNING"
        view = wait_done(client)
        row = next(j for j in view["jobs"] if j["id"] == job_id)
        assert row["status"] == "DONE" and not row["resumable"] and row["resumed"] == 1
        assert {r["symbol"] for r in lab.lab().trades_of(job_id)} == {"TCS", "INFY"}
        assert job["cfg_sig"] != "something-else" and cfg is not None
