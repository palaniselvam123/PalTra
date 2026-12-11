"""Each stock's own exit (own_exit.py): learned per stock from its candles, judged by the engine, replay-safe."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

import own_exit
from groww_client import IST
from tests.test_stack_entry import _frame

DAY = dt.date(2026, 9, 29)
ASOF = dt.date(2026, 12, 11)


def weekdays(n: int, end: dt.date = dt.date(2026, 12, 10)) -> list[dt.date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= dt.timedelta(days=1)
    return sorted(out)


def tape(days: list[dt.date], pull: int, seed: int = 1) -> pd.DataFrame:
    """Trending 1-minute days: 4 candles with the trend, then `pull` smaller candles against it, again and again,
    and every 70-100 candles a real turn the other way."""
    rng = np.random.default_rng(seed)
    rows, price = [], 1000.0
    for d in days:
        t0 = int(dt.datetime.combine(d, dt.time(9, 15), tzinfo=IST).timestamp())
        s, since, phase = (1 if rng.random() < 0.5 else -1), 0, 0
        for i in range(375):
            cycle = 4 + pull
            if since >= 70 + int(rng.integers(0, 30)) and phase % cycle == 0:
                s, since, phase = -s, 0, 0
            step = (1.0 if phase % cycle < 4 else -0.3) * s * 0.6 + rng.normal(0, 0.02)
            o, price = price, price + step
            rows.append({"ts": t0 + i * 60, "open": o, "high": max(o, price) + 0.05, "low": min(o, price) - 0.05,
                         "close": price, "volume": 1000 * (i + 1)})
            since, phase = since + 1, phase + 1
    return pd.DataFrame(rows)


def spec(**over) -> own_exit.Spec:
    base = dict(minutes=1, fast=3, slow=21, counter_n=2, counter_need_fast=False, use_stop=True, atr_mult=4.0)
    return own_exit.Spec(**{**base, **over})


def profile(**over) -> str:
    base = {"v": 1, "sym": "ACME", "m": 1, "fast": 3, "k": 2, "q": 90, "need": 1, "asof": "2026-09-01",
            "test_from": "2026-08-20", "days": 40, "all": {"n": 3, "d": 6.0, "t": 2.0, "u": 12},
            "train": {"n": 3, "d": 6.0, "t": 2.0, "u": 12}}
    return own_exit.clean_profile({**base, **over})


# ------------------------------------------------------------------ pure pieces
def test_measures_count_candles_since_the_best_close_and_read_no_later_row():
    close = np.array([100, 101, 102, 101.5, 101, 103, 102.5], dtype=float)
    atr = np.full(7, 0.5)
    slope = np.array([np.nan, 0.2, 0.2, 0.1, -0.1, -0.2, 0.1])
    m = own_exit.measures(close, slope, atr, 1, 1, 6, 100.0)
    assert m["L"].tolist() == [0, 0, 1, 2, 0, 1]
    assert m["depth"].tolist() == pytest.approx([0, 0, 1.0, 2.0, 0, 1.0])
    assert m["roll"].tolist() == [0, 0, 0, 1, 2, 0] and m["adv"][4] == pytest.approx(0.2)
    # A short is the mirror, and a row's values never depend on later rows.
    short = own_exit.measures(-close, -slope, atr, -1, 1, 6, -100.0)
    assert short["L"].tolist() == m["L"].tolist()
    for j in range(1, 7):
        part = own_exit.measures(close[: j + 1], slope[: j + 1], atr[: j + 1], 1, 1, j, 100.0)
        assert part["L"][-1] == m["L"][j - 1] and part["depth"][-1] == pytest.approx(m["depth"][j - 1])


def test_clean_profile_is_canonical_and_refuses_anything_else():
    text = profile()
    assert own_exit.clean_profile(text) == text and own_exit.clean_profile(json.loads(text)) == text
    assert own_exit.clean_profile("") == "" and own_exit.clean_profile(None) == ""
    for bad in ("{not json", {"n": 3}, {**json.loads(text), "extra": 1}, {**json.loads(text), "m": 7},
                {**json.loads(text), "test_from": "2026-12-31"}, {**json.loads(text), "all": {"n": 99, "d": 1, "t": 1, "u": 3}},
                {**json.loads(text), "sym": "bad name"}):
        with pytest.raises(ValueError):
            own_exit.clean_profile(bad)
    assert own_exit.parse("{bad") is None and own_exit.parse(text)["all"]["n"] == 3
    assert "3+ candles" in own_exit.words(json.loads(text)["all"], 1)


def test_active_is_idle_unless_the_profile_fits_the_stock_candle_and_day():
    from types import SimpleNamespace as NS

    text = profile(asof="2026-12-11", test_from="2026-11-24", train={"n": 5, "d": 6.0, "t": 2.0, "u": 12})
    cfg = NS(own_exit=True, own_exit_profile=text, sma_fast=3)
    got, which = own_exit.active(cfg, "ACME", 1, dt.date(2026, 12, 12))
    assert which == "all" and got["levels"]["n"] == 3 and got["need"] == 1
    # A backtest of the unseen days uses only what was learned before them; of the learning days, nothing.
    assert own_exit.active(cfg, "ACME", 1, dt.date(2026, 11, 30))[0]["levels"]["n"] == 5
    none, why = own_exit.active(cfg, "ACME", 1, dt.date(2026, 11, 20))
    assert none is None and "backtest" in why
    assert own_exit.active(cfg, "OTHER", 1, ASOF)[0] is None and own_exit.active(cfg, "ACME", 5, ASOF)[0] is None
    assert own_exit.active(NS(own_exit=True, own_exit_profile=text, sma_fast=9), "ACME", 1, ASOF)[0] is None
    assert own_exit.active(NS(own_exit=False, own_exit_profile=text, sma_fast=3), "ACME", 1, ASOF) == (None, "off")
    assert own_exit.active(NS(own_exit=True, own_exit_profile="", sma_fast=3), "ACME", 1, ASOF)[0] is None
    assert own_exit.replaces(cfg) and not own_exit.replaces(NS(own_exit=True, own_exit_replace=False))


# ------------------------------------------------------------------ learning
def test_each_stock_learns_its_own_usual_pullback_and_is_checked_on_unseen_days():
    days = weekdays(30)
    quick = own_exit.fit_stock("QUICK", own_exit.prepare(tape(days, 2, seed=2), spec(), days), asof=ASOF)
    slow = own_exit.fit_stock("SLOW", own_exit.prepare(tape(days, 5, seed=5), spec(), days), asof=ASOF)
    assert quick["usual"]["n"] < slow["usual"]["n"], (quick["usual"], slow["usual"])
    assert quick["usual"]["n"] in (3, 4) and slow["usual"]["n"] >= 6
    # Pullbacks of the usual length nearly always came back; longer ones did not.
    table = {r["n"]: r for r in quick["survival"]}
    assert table[2]["pct"] > 80 and (table[4]["pct"] or 0) < 20
    for row in (quick, slow):
        assert row["sessions"] == 30 and row["test_from"] == days[20].isoformat()
        assert row["test"]["trades"] >= own_exit.MIN_TEST_TRADES
        # The common 2-candle counter exit closes these stocks on their normal pullbacks; the learned one does not.
        assert row["test"]["common_false"] > row["test"]["own_false"]
        assert row["test"]["own_avg"] > row["test"]["common_avg"]
        assert (row["verdict"] == "USE") == bool(row["profile"])
    assert quick["verdict"] == "USE", quick["why"]
    saved = json.loads(quick["profile"])
    assert saved["sym"] == "QUICK" and saved["asof"] == ASOF.isoformat() and saved["test_from"] == quick["test_from"]
    assert own_exit.clean_profile(quick["profile"]) == quick["profile"]


def test_the_levels_used_on_unseen_days_do_not_depend_on_those_days():
    days = weekdays(30)
    base = tape(days, 2, seed=2)
    first = own_exit.fit_stock("QUICK", own_exit.prepare(base, spec(), days), asof=ASOF)
    cut = int(dt.datetime.combine(days[20], dt.time(0, 0), tzinfo=IST).timestamp())
    other = tape(days, 5, seed=9)
    mixed = pd.concat([base[base["ts"] < cut], other[other["ts"] >= cut]], ignore_index=True)
    second = own_exit.fit_stock("QUICK", own_exit.prepare(mixed, spec(), days), asof=ASOF)
    assert first["q"] == second["q"] and first["need"] == second["need"]
    assert first["train_usual"] is not None and first["train_usual"] == second["train_usual"]
    assert json.loads(first["profile"])["train"] == first["train_usual"]


def test_the_pool_never_carries_another_stocks_later_days_into_the_unseen_check():
    days = weekdays(30)
    preps = {"AAA": own_exit.prepare(tape(days, 2, seed=2), spec(), days),
             "BBB": own_exit.prepare(tape(days, 3, seed=3), spec(), days),
             # A newer stock: only the last 15 sessions, all inside AAA's unseen window or just before it.
             "CCC": own_exit.prepare(tape(days[-15:], 2, seed=4), spec(), days)}
    specs = {n: spec() for n in preps}
    before = {r["symbol"]: r for r in own_exit.fit_all(list(preps), preps, specs, 30, ASOF)}
    cut = int(dt.datetime.combine(days[20], dt.time(0, 0), tzinfo=IST).timestamp())
    base, wild = tape(days[-15:], 2, seed=4), tape(days[-15:], 5, seed=8)
    preps["CCC"] = own_exit.prepare(pd.concat([base[base["ts"] < cut], wild[wild["ts"] >= cut]], ignore_index=True), spec(), days)
    after = {r["symbol"]: r for r in own_exit.fit_all(list(preps), preps, specs, 30, ASOF)}
    assert before["AAA"]["test_from"] == days[20].isoformat() and before["AAA"]["weight"] < 1  # it does lean on the pool
    for name in ("AAA", "BBB"):
        assert before[name]["train_usual"] == after[name]["train_usual"], name
        assert (before[name]["q"], before[name]["need"]) == (after[name]["q"], after[name]["need"])


def test_random_prices_are_almost_never_offered_a_learned_exit():
    """A stock with no pullback habit at all (a random walk) must not pass the unseen-days check by luck."""
    days = weekdays(40)
    used = 0
    for seed in range(12):
        rng = np.random.default_rng(100 + seed)
        rows, price = [], 500.0
        for d in days:
            t0 = int(dt.datetime.combine(d, dt.time(9, 15), tzinfo=IST).timestamp())
            for i in range(0, 375, 5):
                o, price = price, price + rng.normal(0, 0.6)
                rows.append({"ts": t0 + i * 60, "open": o, "high": max(o, price) + 0.1, "low": min(o, price) - 0.1,
                             "close": price, "volume": 1000 * (i + 1)})
        walk = pd.DataFrame(rows)
        row = own_exit.fit_stock("RANDOM", own_exit.prepare(walk, spec(minutes=5, fast=9, counter_n=3, atr_mult=1.5), days), asof=ASOF)
        used += row["verdict"] == "USE"
        if row["verdict"] == "USE":
            assert row["test"]["own_avg"] > 0 and row["test"]["own_fired"] >= own_exit.MIN_TEST_FIRED
    assert used <= 1, used


def test_too_little_history_gives_no_profile_and_few_pullbacks_lean_on_the_pool():
    days = weekdays(30)
    few = own_exit.fit_stock("NEW", own_exit.prepare(tape(days[-8:], 2), spec(), days), asof=ASOF)
    assert few["verdict"] == "FEW" and few["profile"] == "" and "session" in few["why"]
    assert own_exit.fit_stock("NONE", None)["verdict"] == "FEW"
    own = [{"len": 2, "dep": 0.5, "turn": 0.0, "roll": 0, "end": "RECOVERED"}] * 5
    pool = [{"len": 6, "dep": 2.0, "turn": 0.3, "roll": 5, "end": "RECOVERED"}] * 50
    alone, w1 = own_exit.thresholds(own, 90)
    leaning, w2 = own_exit.thresholds(own, 90, pool)
    assert w1 == 1.0 and alone["n"] == 3
    assert w2 == pytest.approx(5 / 25) and alone["n"] < leaning["n"] <= 7 and leaning["d"] > alone["d"]


def test_the_engines_judge_fires_on_the_row_the_learners_walk_exits_on():
    days = weekdays(20)
    prep = own_exit.prepare(tape(days, 2, seed=4), spec(use_stop=False), days)
    levels = {"n": 3, "d": 6.0, "t": 2.0, "u": 12}
    checked = 0
    for leg in own_exit.legs(prep)[:40]:
        out = own_exit.walk(prep, leg, own_exit.own_rule(levels, 1))
        if out["kind"] != "rule":
            continue
        data = prep["data"]
        entry_ts = int(data["ts"][leg["a"] + 1]) + 1
        for j, want in ((out["at"] - 1, False), (out["at"], True)):
            closed = prep["bars"].iloc[: j + 1]
            verdict = own_exit.judge(closed, "LONG" if leg["s"] > 0 else "SHORT", leg["entry"], entry_ts, 1, levels, 1, 3)
            assert verdict is not None and verdict.fire is want, (leg, j, verdict)
        checked += 1
    assert checked >= 5


@pytest.mark.asyncio
async def test_the_job_reads_fits_and_saves_and_a_failed_download_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("OWN_EXIT_FILE", str(tmp_path / "own_exit.json"))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    today = dt.date(2026, 12, 11)
    days = weekdays(30)
    frames = {"QUICK": tape(days, 2, seed=2), "SLOW": tape(days, 5, seed=5)}

    async def fetch(symbol, start, end):
        if symbol == "BROKEN":
            raise RuntimeError("Past candles come from Groww. Log in first.")
        frame = frames[symbol]
        lo = int(dt.datetime.combine(start, dt.time(0, 0), tzinfo=IST).timestamp())
        hi = int(dt.datetime.combine(end + dt.timedelta(days=1), dt.time(0, 0), tzinfo=IST).timestamp())
        return frame[(frame["ts"] >= lo) & (frame["ts"] < hi)].reset_index(drop=True)

    job = own_exit.OwnExitLearner()
    assert job.status == "IDLE"
    one = vars(spec())
    with pytest.raises(ValueError):
        job.start({}, fetch, 30, 1)
    job.rows, job.answer = [{"symbol": "OLD"}], ["old"]
    started = job.start({"quick": one, "SLOW": one, "BROKEN": one}, fetch, 30, 1, "Bot 1", today=today)
    assert job.rows == [] and job.answer == [] and started["rows"] == []  # the last job's rows never show under this one
    with pytest.raises(RuntimeError):
        job.start({"QUICK": one}, fetch, 30, 1)
    for _ in range(400):
        await asyncio.sleep(0.05)
        if not job.running:
            break
    view = job.view()
    assert view["status"] == "DONE" and view["done"] == 3 and view["params"]["asof"] == today.isoformat()
    rows = {r["symbol"]: r for r in view["rows"]}
    assert set(rows) == {"QUICK", "SLOW", "BROKEN"}
    assert rows["BROKEN"]["verdict"] == "FEW" and "Log in" in rows["BROKEN"]["error"] and rows["BROKEN"]["profile"] == ""
    assert "Could not be read" in rows["BROKEN"]["why"]
    assert rows["QUICK"]["usual"]["n"] < rows["SLOW"]["usual"]["n"] and view["answer"]
    # The last job is read back after a restart.
    again = own_exit.OwnExitLearner()
    assert again.status == "DONE" and {r["symbol"] for r in again.rows} == set(rows)


def test_no_order_path_in_the_module():
    import inspect

    source = inspect.getsource(own_exit)
    for word in ("place_entry", "place_exit", "place_sl", "modify_sl", "_live_order", "place_order"):
        assert word not in source


# ------------------------------------------------------------------ the engine
RISE = [100.0 + 0.4 * i for i in range(30)]  # 10:30-10:59, then the entry at 11:00


async def _trade(monkeypatch, tmp_path, **row_set):
    """A RUNNING PAPER bot holding ACME long, entered at 11:00:05 after a steady rise on 1-minute candles."""
    from tests.test_arm_entry import _engine

    now = dt.datetime.combine(DAY, dt.time(11, 0, 5), tzinfo=IST)
    settings = dict(stack_entry=False, stack_only=False, arm_entry=False, counter_exit_count=2,
                    counter_need_fast=False, own_exit=True, own_exit_profile=profile())
    eng, database = await _engine(monkeypatch, tmp_path, now, **{**settings, **row_set})
    frame = _frame(RISE, start=dt.time(10, 30))

    async def refresh(symbol):
        return float(frame["close"].iloc[-1]), frame, "TEST"

    eng.broker.refresh = refresh
    result = await eng.direct_order("ACME", "BULLISH", why="FORCE_ORDER")
    assert result.startswith("opened"), result
    return eng, database


async def _candles(eng, monkeypatch, extra: list[float]):
    """Put the tape with `extra` closes after the rise on the engine, move the clock past them and run both exits."""
    from strategy_engine import _cfg_for

    frame = _frame(RISE + extra, start=dt.time(10, 30))
    eng._frames["ACME"], eng._tapes["ACME"] = frame, frame
    clock = dt.datetime.combine(DAY, dt.time(11, 0, 5), tzinfo=IST) + dt.timedelta(minutes=len(extra))
    monkeypatch.setattr("strategy_engine._ist_now", lambda: clock)
    eng._focus, eng.ltp = "ACME", float(frame["close"].iloc[-1])
    cfg = _cfg_for(eng.load_config(), "ACME")
    await eng._watch_own_exit(cfg)
    if "ACME" in eng.positions:
        await eng._watch_counter_candles(cfg)


def _reason(database) -> str | None:
    from models import TradeLog

    with database.session_factory()() as db:
        return db.query(TradeLog).order_by(TradeLog.id.desc()).first().exit_reason


@pytest.mark.asyncio
async def test_a_usual_pullback_is_held_and_one_beyond_it_closes_as_own_exit(monkeypatch, tmp_path):
    from strategy_engine import SNAPSHOT_FIELDS, STOCK_FIELDS, _STOP_FILLS
    import exit_join
    import flow_exit

    assert {"own_exit", "own_exit_replace", "own_exit_profile"} <= set(STOCK_FIELDS) <= set(SNAPSHOT_FIELDS) | set(STOCK_FIELDS)
    # It always closes on its own: never a vote in a "How exits combine" group.
    assert exit_join.key_for("OWN_EXIT") is None and "OWN_EXIT" in flow_exit.CONFIRM_REASONS
    assert "OWN_EXIT" not in _STOP_FILLS
    eng, database = await _trade(monkeypatch, tmp_path)
    top = RISE[-1]
    # Two candles against the trade: the common counter exit (2 candles) would close it, this stock's usual is 3.
    await _candles(eng, monkeypatch, [top - 0.2])
    await _candles(eng, monkeypatch, [top - 0.2, top - 0.4])
    assert "ACME" in eng.positions and "own exit holding" in eng._signals["ACME"]
    # The third candle is beyond its usual.
    await _candles(eng, monkeypatch, [top - 0.2, top - 0.4, top - 0.6])
    assert "ACME" not in eng.positions and _reason(database) == "OWN_EXIT"
    database.reset_engine()


@pytest.mark.asyncio
async def test_a_new_best_starts_the_count_again(monkeypatch, tmp_path):
    eng, database = await _trade(monkeypatch, tmp_path)
    top = RISE[-1]
    path = [top - 0.2, top - 0.4, top + 0.5, top + 0.3, top + 0.1]
    for i in range(1, len(path) + 1):
        await _candles(eng, monkeypatch, path[:i])
    assert "ACME" in eng.positions
    await _candles(eng, monkeypatch, path + [top - 0.1])
    assert "ACME" not in eng.positions and _reason(database) == "OWN_EXIT"
    database.reset_engine()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"own_exit_replace": False},  # both run: the common exit is first
    {"own_exit_profile": profile(m=5)},  # learned on another candle size: idle
    {"own_exit_profile": profile(sym="OTHER")},  # another stock's
    {"own_exit_profile": profile(test_from="2026-12-01", asof="2026-12-11")},  # learned from this day: idle
    {"own_exit": False},
])
async def test_the_fixed_counter_exit_runs_as_before_when_the_own_exit_is_idle_or_not_replacing(monkeypatch, tmp_path, change):
    eng, database = await _trade(monkeypatch, tmp_path, **change)
    top = RISE[-1]
    await _candles(eng, monkeypatch, [top - 0.2])
    await _candles(eng, monkeypatch, [top - 0.2, top - 0.4])
    assert "ACME" not in eng.positions and _reason(database) == "COUNTER_CANDLES"
    database.reset_engine()


@pytest.mark.asyncio
async def test_the_fixed_exits_keep_running_while_the_own_exit_cannot_judge_or_an_and_group_needs_them(monkeypatch, tmp_path):
    from strategy_engine import _cfg_for

    eng, database = await _trade(monkeypatch, tmp_path)
    cfg = _cfg_for(eng.load_config(), "ACME")
    eng._focus = "ACME"
    assert eng._own_exit_replaces(cfg, "ACME") is True
    # Too few closed candles for the learned exit to read: the fixed exits are not skipped.
    short = _frame(RISE[-10:], start=dt.time(10, 50))
    eng._frames["ACME"], eng._tapes["ACME"] = short, short
    assert eng._own_exit_replaces(cfg, "ACME") is False
    full = _frame(RISE, start=dt.time(10, 30))
    eng._frames["ACME"], eng._tapes["ACME"] = full, full
    # An AND group that counts on the counter-candle exit keeps it voting.
    cfg.exit_join, cfg.exit_group = "AND", "CROSS,COUNTER"
    assert eng._own_exit_replaces(cfg, "ACME") is False
    cfg.exit_group = "CROSS,EMA"
    assert eng._own_exit_replaces(cfg, "ACME") is True
    # A profile saved as an object (a settings import) is read, not a crash.
    cfg.own_exit_profile = json.loads(profile())
    assert eng._own_exit_rules(cfg, "ACME")["levels"]["n"] == 3
    database.reset_engine()


@pytest.mark.asyncio
async def test_the_sma_turn_exits_are_replaced_too_and_come_back_when_the_own_exit_is_idle(monkeypatch, tmp_path):
    seen = []

    async def run(change):
        patient = profile(need=4, all={"n": 12, "d": 6.0, "t": 2.0, "u": 12}, train={"n": 12, "d": 6.0, "t": 2.0, "u": 12})
        settings = dict(slope_exit=True, slope_turn=True, slope_turn_pct=0.001, counter_exit_count=0,
                        own_exit_profile=patient)
        eng, database = await _trade(monkeypatch, tmp_path, **{**settings, **change})
        top = RISE[-1]
        fall = [top - 0.6 * (i + 1) for i in range(6)]
        for i in range(1, len(fall) + 1):
            if "ACME" not in eng.positions:
                break
            from strategy_engine import _cfg_for

            frame = _frame(RISE + fall[:i], start=dt.time(10, 30))
            eng._frames["ACME"], eng._tapes["ACME"] = frame, frame
            clock = dt.datetime.combine(DAY, dt.time(11, 0, 5), tzinfo=IST) + dt.timedelta(minutes=i)
            monkeypatch.setattr("strategy_engine._ist_now", lambda clock=clock: clock)
            eng._focus, eng.ltp = "ACME", float(frame["close"].iloc[-1])
            cfg = _cfg_for(eng.load_config(), "ACME")
            await eng._watch_own_exit(cfg)
            if "ACME" in eng.positions:
                await eng._watch_slope_exit(cfg)
        seen.append(None if "ACME" in eng.positions else _reason(database))
        database.reset_engine()

    await run({})  # a usable, very patient profile: the SMA 9 turn exit is skipped, the trade is held
    await run({"own_exit_replace": False})
    await run({"own_exit_profile": profile(m=5)})
    assert seen[0] is None and seen[1] == seen[2] and str(seen[1]).startswith("SMA9_"), seen


@pytest.mark.asyncio
async def test_a_restart_judges_the_same_candle_the_same_way(monkeypatch, tmp_path):
    eng, database = await _trade(monkeypatch, tmp_path)
    top = RISE[-1]
    await _candles(eng, monkeypatch, [top - 0.2, top - 0.4])
    pos = eng.positions["ACME"]
    pos.ox_bar = None  # what a restart loses: the rule keeps nothing else
    await _candles(eng, monkeypatch, [top - 0.2, top - 0.4])
    assert "ACME" in eng.positions
    pos.ox_bar = None
    await _candles(eng, monkeypatch, [top - 0.2, top - 0.4, top - 0.6])
    assert "ACME" not in eng.positions and _reason(database) == "OWN_EXIT"
    database.reset_engine()


@pytest.mark.asyncio
async def test_a_live_position_restored_without_its_stop_id_is_left_to_that_stop(monkeypatch, tmp_path):
    eng, database = await _trade(monkeypatch, tmp_path)
    pos = eng.positions["ACME"]
    pos.mode, pos.stop_active, pos.sl_order_id = "LIVE", True, ""  # a marker only: the fake broker places nothing
    top = RISE[-1]
    from strategy_engine import _cfg_for

    frame = _frame(RISE + [top - 0.2, top - 0.4, top - 0.6], start=dt.time(10, 30))
    eng._frames["ACME"], eng._tapes["ACME"] = frame, frame
    monkeypatch.setattr("strategy_engine._ist_now", lambda: dt.datetime.combine(DAY, dt.time(11, 3, 5), tzinfo=IST))
    eng._focus, eng.ltp = "ACME", top - 0.6
    await eng._watch_own_exit(_cfg_for(eng.load_config(), "ACME"))
    assert "ACME" in eng.positions
    database.reset_engine()


# ------------------------------------------------------------------ the API
def test_api_settings_round_trip_and_the_learning_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("OWN_EXIT_FILE", str(tmp_path / "own_exit.json"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    own_exit._LEARNER = None
    from fastapi.testclient import TestClient
    import main

    with TestClient(main.app) as client:
        cfg = client.get("/api/config").json()
        assert cfg["own_exit"] is False and cfg["own_exit_replace"] is True and cfg["own_exit_profile"] == ""
        text = profile(sym="SBIN")
        saved = client.put("/api/config/stock/SBIN", json={"own_exit": True, "own_exit_profile": text})
        assert saved.status_code == 200, saved.text
        own = client.get("/api/config/stock/SBIN").json()
        flat = json.dumps(own)
        assert "own_exit_profile" in flat and '\\"sym\\":\\"SBIN\\"' in flat
        assert client.put("/api/config/stock/SBIN", json={"own_exit_profile": "{bad"}).status_code == 422
        cleared = client.put("/api/config/stock/SBIN", json={"own_exit_profile": ""})
        assert cleared.status_code == 200 and '\\"sym\\"' not in json.dumps(client.get("/api/config/stock/SBIN").json())
        # "In use" follows the merged settings: with the shared switch on, only the profile is stored on the stock.
        client.put("/api/config", json={"own_exit": True})
        client.put("/api/config/stock/SBIN", json={"own_exit": True, "own_exit_profile": text})
        own_exit.learner().rows = [{"symbol": "SBIN"}, {"symbol": "TCS"}]
        in_use = {r["symbol"]: r["in_use_asof"] for r in client.get("/api/own-exit").json()["rows"]}
        assert in_use == {"SBIN": "2026-09-01", "TCS": None}
        own_exit.learner().rows = []
        client.put("/api/config/stock/SBIN", json={"own_exit_profile": ""})
        idle = client.get("/api/own-exit").json()
        assert idle["status"] == "IDLE" and idle["rows"] == [] and idle["mode"] == "PAPER"
        monkeypatch.setattr(main, "market_is_open", lambda *a, **k: False)
        assert client.post("/api/own-exit/start", json={"bot": 1, "symbols": [], "days": 5}).status_code == 422
        started = client.post("/api/own-exit/start", json={"bot": 1, "symbols": ["SBIN"], "days": 20})
        assert started.status_code == 200, started.text
        assert started.json()["params"]["bot"] == 1
        assert client.post("/api/own-exit/stop").status_code == 200
    own_exit._LEARNER = None
    database.reset_engine()


# ------------------------------------------------------------------ replays
from tests.test_counter_candles import TURN, _first, _trades  # noqa: E402
from tests.test_gap_mode import db  # noqa: E402,F401  (a fixture)


@pytest.mark.asyncio
async def test_a_replay_plays_the_own_exit_and_never_on_the_days_it_was_learned_from(db):  # noqa: F811
    # The fall has one green candle every 10 minutes: a 1-candle counter exit closes the short on the first of them.
    common = dict(counter_exit_count=1, counter_need_fast=False)
    plain = _first(await _trades(db, **common), "SHORT")
    assert plain["exit_reason"] == "COUNTER_CANDLES" and plain["exit_time"] < TURN
    # Off by default: the same trades whatever profile is saved.
    learned = profile(sym="SIMC", fast=9, asof="2026-09-01", test_from="2026-08-20")
    same = _first(await _trades(db, **common, own_exit=False, own_exit_profile=learned), "SHORT")
    assert (same["exit_time"], same["exit_reason"]) == (plain["exit_time"], plain["exit_reason"])
    # On: this stock's usual is under 3 candles, so the single green candles are held and the turn closes it.
    own = _first(await _trades(db, **common, own_exit=True, own_exit_profile=learned), "SHORT")
    assert own["exit_reason"] == "OWN_EXIT" and own["exit_time"] > TURN
    assert own["entry_time"] == plain["entry_time"]
    # A profile learned from days that include the replayed one is not used on it: the fixed exit plays.
    leaky = profile(sym="SIMC", fast=9, asof="2026-12-11", test_from="2026-11-24")
    idle = _first(await _trades(db, **common, own_exit=True, own_exit_profile=leaky), "SHORT")
    assert (idle["exit_time"], idle["exit_reason"]) == (plain["exit_time"], "COUNTER_CANDLES")
