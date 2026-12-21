"""Carry a finished backtest on past its last day (owner's request: a run to 30 Nov carried on from 1 Dec)."""
from __future__ import annotations

import datetime as dt

import pytest

from test_replay import db  # noqa: F401  (db is a fixture)
from test_replay_resume import MON, SETTINGS, TUE, WED, _by_day, _fast, _until

THU = WED + dt.timedelta(days=1)  # no candles that day (a holiday): dropped from the run


@pytest.mark.asyncio
async def test_a_finished_run_carries_on_like_one_played_to_the_end(db, monkeypatch):  # noqa: F811
    from database import session_factory
    from models import BotConfig, ReplayRun
    from replay import ReplaySession, extend_days, extendable

    _fast(monkeypatch)
    whole = ReplaySession()
    await whole.begin(object(), ["TCS"], MON, dt.time(9, 15), 1_000_000, end_day=WED, settings=SETTINGS)
    await _until(whole, lambda: whole.status == "FINISHED")
    expected = _by_day(whole.info()["run_id"])
    await whole.stop()

    first = ReplaySession()
    await first.begin(object(), ["TCS"], MON, dt.time(9, 15), 1_000_000, end_day=MON, settings=SETTINGS)
    await _until(first, lambda: first.status == "FINISHED")
    run_id = first.info()["run_id"]
    monday = _by_day(run_id)
    await first.stop()

    offer = extendable(run_id)
    assert offer and offer["last_day"] == MON.isoformat() and offer["bot"] == 1
    assert extend_days([MON], THU) == [TUE, WED, THU]

    # The bot's settings changed since: the carried-on days still play the run's own saved ones.
    with session_factory()() as s:
        s.get(BotConfig, 1).qty = 99
        s.commit()

    more = ReplaySession()
    await more.resume(object(), run_id, 1_000_000, extend_to=THU)
    await _until(more, lambda: more.status == "FINISHED")
    await more.stop()
    with session_factory()() as s:
        run = s.get(ReplayRun, run_id)
        # Thursday had no candles, so it was dropped; the run now covers Monday to Wednesday.
        assert run.days == ",".join(d.isoformat() for d in (MON, TUE, WED))
        assert (run.status, run.days_done, run.days_total, run.end_date) == ("FINISHED", 3, 3, WED.isoformat())
        assert run.start_date == MON.isoformat()
        assert '"extended"' in (run.settings or "")
    got = _by_day(run_id)
    assert got[MON.isoformat()] == monday[MON.isoformat()]  # the day already played is untouched
    assert [(d, [t[0] for t in v], [t[3] for t in v]) for d, v in sorted(got.items())] == [
        (d, [t[0] for t in v], [t[3] for t in v]) for d, v in sorted(expected.items())
    ]

    # The run shows its stretches: Monday as started, then Tuesday-Wednesday carried on, the total going on.
    from replay import get_run

    parts = get_run(run_id)["parts"]
    assert [(p["part"], p["kind"], p["first_day"], p["last_day"], p["days"]) for p in parts] == [
        (1, "START", MON.isoformat(), MON.isoformat(), 1),
        (2, "CARRIED_ON", TUE.isoformat(), WED.isoformat(), 2),
    ]
    assert parts[0]["run_gross"] == parts[0]["gross"]
    assert parts[1]["run_gross"] == pytest.approx(parts[0]["gross"] + parts[1]["gross"])
    assert parts[1]["trades"] == len(got.get(TUE.isoformat(), [])) + len(got.get(WED.isoformat(), []))

    # Already up to date: nothing to add.
    with pytest.raises(ValueError, match="already plays up to"):
        await ReplaySession().resume(object(), run_id, 60, extend_to=WED)


@pytest.mark.asyncio
async def test_a_run_with_days_left_is_resumed_first(db, monkeypatch):  # noqa: F811
    from database import session_factory
    from models import ReplayRun
    from replay import ReplaySession, extendable

    _fast(monkeypatch)
    s = ReplaySession()
    await s.begin(object(), ["TCS"], MON, dt.time(9, 15), 1_000_000, end_day=TUE, settings=SETTINGS)
    await _until(s, lambda: s.status == "FINISHED")
    run_id = s.info()["run_id"]
    await s.stop()
    with session_factory()() as db_:
        run = db_.get(ReplayRun, run_id)
        run.status, run.days_done = "STOPPED", 1
        db_.commit()
    assert extendable(run_id) is None
    with pytest.raises(ValueError, match="Resume it first"):
        await ReplaySession().resume(object(), run_id, 60, extend_to=WED)


def test_routes_refuse_a_run_that_cannot_be_carried_on(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/x.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    import main

    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda *a, **k: None)
    client = TestClient(main.app)
    res = client.get("/api/replay/runs/987/extendable")
    assert res.status_code == 200 and res.json()["ok"] is False
    res = client.post("/api/replay/extend", json={"run_id": 987})
    assert res.status_code == 409 and "Resume it first" in res.json()["detail"]


def test_the_wait_note_says_when_the_next_day_can_be_added():
    import datetime as _dt

    import main

    note = main._carry_wait_note("2026-12-18", _dt.date(2026, 12, 18))
    assert "Fri 18 Dec" in note and "Mon 21 Dec" in note and "15:30" in note
