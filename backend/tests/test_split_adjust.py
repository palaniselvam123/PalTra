"""Splits and bonuses in a backtest: today's price or the price then, never a false crash (split_adjust.py)."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

import split_adjust as sa
from tests.test_replay import _wave_day, db  # noqa: F401 - db is a fixture

FRI, MON, TUE, WED = (dt.date(2026, 9, d) for d in (25, 28, 29, 30))
SPLIT = [{"ex": TUE.isoformat(), "factor": 20.0, "text": "split"}]


def _tape(raw_days, factor=20.0, days=(FRI, MON, TUE, WED)) -> pd.DataFrame:
    """The wave days, with `raw_days` as they traded before a 1 -> `factor` split."""
    parts = []
    for d in days:
        p = _wave_day(d)
        if d in raw_days:
            p = p.assign(**{c: p[c] * factor for c in ("open", "high", "low", "close")}, volume=p["volume"] / factor)
        parts.append(p)
    return pd.concat(parts).reset_index(drop=True)


@pytest.mark.parametrize("text,factor", [
    ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", 5),
    ("Face Value Split (Sub-Division) - From Rs 5 /- Per Share To Re 1/- Per Share", 5),
    ("Bonus 3:1", 4), ("Bonus 3:2", 2.5), ("Bonus 1:1", 2),
    ("Consolidation Of Shares From Re 1/- Per Share To Rs 10/- Per Share", 0.1),
    ("Bonus 1:1/ Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 5/- Per Share", 4),
    ("Scheme Of Arrangement - Bonus Ncrps 46:1", None), ("Dividend - Rs 50 Per Share", None),
])
def test_reads_nses_words(text, factor):
    assert sa.factor_of(text) == (None if factor is None else pytest.approx(factor))


def test_parse_joins_a_split_and_a_bonus_on_one_day():
    row = {"symbol": "BOSCHLTD", "series": "EQ", "exDate": "23-Dec-2026"}
    rows = sa.parse([
        {**row, "subject": "Bonus 3:1"},
        {**row, "subject": "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share"},
        {**row, "subject": "Bonus 3:1"}, {**row, "series": "N1", "subject": "Bonus 1:1"}, {**row, "exDate": "-", "subject": "Bonus 1:1"},
    ])
    acts = sa.by_symbol(rows)["BOSCHLTD"]
    assert len(acts) == 2
    assert sa.factor_on(acts, dt.date(2026, 12, 22)) == 20 and sa.factor_on(acts, dt.date(2026, 12, 23)) == 1


@pytest.mark.parametrize("raw", [(FRI, MON), (MON,), (FRI,), ()])
def test_a_mix_of_adjusted_and_unadjusted_days_is_put_right(raw):
    """Groww adjusts its history from the ex date, so days saved before and after it are on different scales."""
    want = _tape(())
    got = sa.to_current(_tape(raw), SPLIT)
    assert np.allclose(got["close"], want["close"]) and np.allclose(got["volume"], want["volume"])
    old = sa.priced(got, SPLIT, sa.OLD, MON)
    assert np.allclose(old["close"], (want["close"] * 20).round(2), atol=0.11)
    assert np.allclose(sa.priced(got, SPLIT, sa.OLD, TUE)["close"], want["close"].round(2))


def test_a_day_between_two_splits_and_no_day_to_compare_with():
    acts = [{"ex": MON.isoformat(), "factor": 2.0, "text": ""}, {"ex": WED.isoformat(), "factor": 5.0, "text": ""}]
    want = _tape(())
    scale = {FRI: 10.0, MON: 5.0, TUE: 1.0, WED: 1.0}
    parts = [_tape((d,), scale[d], (d,)) for d in (FRI, MON, TUE, WED)]
    assert np.allclose(sa.to_current(pd.concat(parts).reset_index(drop=True), acts)["close"], want["close"])
    assert sa.to_current(_tape((FRI, MON), days=(FRI, MON)), SPLIT) is None


def test_the_list_is_kept_and_a_failed_read_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("SPLIT_LIST", "on")
    monkeypatch.setenv("SPLITS_FILE", str(tmp_path / "s.json"))
    asked = []

    async def nse(first, last):
        asked.append(first)
        return [{"symbol": "TCS", **SPLIT[0]}]

    monkeypatch.setattr(sa, "_ask_nse", nse)
    first = lambda d, today=WED: asyncio.run(sa.actions(d, today))  # noqa: E731
    assert first(MON) == ([{"symbol": "TCS", **SPLIT[0]}], None)
    assert first(TUE) == ([], None) and len(asked) == 1  # already in today's price; not asked again
    first(FRI)
    assert len(asked) == 2  # an earlier day than the list covers

    async def down(first, last):
        raise RuntimeError("blocked")

    monkeypatch.setattr(sa, "_ask_nse", down)
    rows, note = first(FRI, WED + dt.timedelta(days=1))
    assert len(rows) == 1 and "could not be read" in note


async def _run(monkeypatch, tape, settings, acts=SPLIT, end=WED):
    import replay as replay_mod
    from database import session_factory
    from models import ReplayRun, TradeLog

    async def fetch(broker, symbol, start, stop):  # noqa: ARG001
        return tape

    async def listed(first, today=None):  # noqa: ARG001
        return [{"symbol": "TCS", **a} for a in acts], None

    monkeypatch.setattr(sa, "actions", listed)
    for name, value in (("fetch_frame", fetch), ("SESSION_END", dt.time(11, 30)), ("STEP_SECONDS", 60),
                        ("CPU_SHARE", 1000.0), ("LOOP_SECONDS", 0.01)):
        monkeypatch.setattr(replay_mod, name, value)
    session = replay_mod.ReplaySession()
    await session.begin(object(), ["TCS"], MON, dt.time(9, 15), 1_000_000, end_day=end,
                        settings={"qty": 10, "stop_type": "ATR", **settings})
    for _ in range(900):
        await asyncio.sleep(0.03)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    with session_factory()() as s:
        rows = s.query(TradeLog).filter(TradeLog.run_id == session.run_id).order_by(TradeLog.id).all()
        trades = [(t.date, t.direction, str(t.entry_time), str(t.exit_time), t.exit_reason, float(t.entry_price), float(t.gross_pnl)) for t in rows]
        run = s.get(ReplayRun, session.run_id)
        return trades, json.loads(run.settings), replay_mod._run_dict(run, rows, False)


@pytest.mark.asyncio
async def test_a_backtest_across_a_split_trades_as_if_there_was_none(db, monkeypatch):  # noqa: F811
    plain, saved, page = await _run(monkeypatch, _tape(()), {}, acts=[])
    assert plain and saved["price_basis"] == "CURRENT" and "splits" not in saved and page["prices"] is None
    current, saved, page = await _run(monkeypatch, _tape((FRI, MON)), {})
    assert current == plain
    assert saved["splits"] == {"TCS": SPLIT}
    assert page["prices"]["basis"] == "CURRENT" and page["prices"]["splits"][0]["factor"] == 20

    old, _, page = await _run(monkeypatch, _tape((FRI, MON)), {"price_basis": "OLD"})
    assert page["prices"]["basis"] == "OLD"
    # The split day and after: exactly the same trades, on averages that carry no false crash.
    assert [t for t in old if t[0] >= TUE.isoformat()] == [t for t in plain if t[0] >= TUE.isoformat()]
    before = [t for t in old if t[0] == MON.isoformat()]
    same = [t for t in plain if t[0] == MON.isoformat()]
    assert before and all(t[5] > 15 * p[5] for t in before for p in same)


@pytest.mark.asyncio
async def test_a_runs_chart_shows_the_price_it_played(db, monkeypatch):  # noqa: F811
    import strategy_lab

    async def fetch(symbol, start, stop):  # noqa: ARG001
        return None

    async def tape(symbol, first, last, get, today=None):  # noqa: ARG001
        return _tape((FRI, MON))

    monkeypatch.setattr(strategy_lab, "load_tape", tape)
    groww = _tape(())  # Groww sends its own adjusted history today
    chart = lambda settings, a, b: sa.for_chart(settings, "TCS", groww, a, b, fetch)  # noqa: E731
    assert await chart({}, MON, MON) is groww  # a run saved before, or a chart that is not a run's
    now = await chart({"price_basis": "CURRENT", "splits": {"TCS": SPLIT}}, MON, MON)
    shown = groww[: len(now)]  # up to the last day asked for
    assert len(now) == len(_tape((), days=(FRI, MON))) and np.allclose(now["close"], shown["close"].round(2))
    then = await chart({"price_basis": "OLD", "splits": {"TCS": SPLIT}}, MON, MON)
    assert np.allclose(then["close"], shown["close"] * 20, atol=0.11)
    both = await chart({"price_basis": "OLD", "splits": {"TCS": SPLIT}}, MON, WED)
    assert np.allclose(both["close"], _tape((FRI, MON))["close"], atol=0.11)


def test_every_backtest_start_takes_the_choice():
    import main

    models = [m for m in vars(main).values() if isinstance(m, type) and "day_cap" in getattr(m, "model_fields", {})]
    assert len(models) >= 8
    assert all(m.model_fields["price_basis"].default == "CURRENT" for m in models)
