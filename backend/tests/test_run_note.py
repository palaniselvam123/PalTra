"""A backtest run's "from run #N" and the person's notes (replay.set_run_note, PUT /api/replay/runs/{id}/note).
Display only: nothing replays differently."""
from __future__ import annotations

import datetime as dt
import json

import pytest


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/note.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    import replay

    replay._RUN_CACHE.clear()
    database.reset_engine()
    database.init_db()
    yield database
    replay._RUN_CACHE.clear()
    database.reset_engine()


def _run(database, settings):
    from models import ReplayRun

    with database.session_factory()() as s:
        r = ReplayRun(created_at=dt.datetime(2026, 11, 20, 16, 0), start_date="2026-11-19", end_date="2026-11-19",
                      start_time="09:15", symbols="TCS", settings=json.dumps(settings), status="FINISHED",
                      days_total=1, days_done=1, days="2026-11-19")
        s.add(r)
        s.commit()
        return r.id


def test_a_run_started_from_another_shows_it_and_its_note(db):
    import replay

    rid = _run(db, {"bot": 1, "from_run": 12, "run_note": "tighter stop"})
    listed = next(r for r in replay.list_runs() if r["id"] == rid)
    assert listed["from_run"] == 12 and listed["note"] == "tighter stop"


def test_notes_can_be_changed_and_cleared_and_the_list_follows(db):
    import replay

    rid = _run(db, {"bot": 1})
    assert next(r for r in replay.list_runs() if r["id"] == rid)["note"] == ""
    assert replay.set_run_note(rid, "  try 5-minute candles  ")["note"] == "try 5-minute candles"
    row = next(r for r in replay.list_runs() if r["id"] == rid)
    assert row["note"] == "try 5-minute candles" and row["from_run"] is None
    assert row["settings"]["bot"] == 1  # the rest of the saved settings stay
    replay.set_run_note(rid, "")
    assert next(r for r in replay.list_runs() if r["id"] == rid)["note"] == ""
    assert replay.set_run_note(999_999, "x") is None


def test_start_body_takes_the_source_run_and_a_note():
    import main

    body = main.ReplayStart(date="2026-11-19", from_run=12, run_note="again with VWAP")
    assert body.from_run == 12 and body.run_note == "again with VWAP"
    queued = main.QueueReplay(date="2026-11-19", symbols=["TCS"], from_run=7, note="again from run #7")
    assert {k for k in queued.model_dump() if k in main.ReplayStart.model_fields} >= {"from_run", "run_note"}
    with pytest.raises(Exception):
        main.ReplayStart(date="2026-11-19", from_run=0)
