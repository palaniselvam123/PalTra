"""The bot's own note on each closed candle (candle_why.py): written while replaying, entered / held / refused say why."""
from __future__ import annotations

import datetime as dt

import pytest

import candle_why
from models import BotConfig
from tests.test_gap_mode import IST


async def _replay(tmp_path, monkeypatch, **cfg):
    from replay import ReplayEngine, ReplayFeed
    from tests.test_replay import DAY, _frames, _run_day

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/replay.db")
    monkeypatch.setenv("CANDLE_WHY_FILE", str(tmp_path / "why.db"))
    monkeypatch.setattr("strategy_engine._schedule_whatsapp", lambda msg: None)
    import database

    database.reset_engine()
    database.init_db()
    with database.session_factory()() as s:
        row = s.get(BotConfig, 1)
        row.symbol = "TCS"
        row.trade_symbols = "TCS"
        row.qty = 10
        for k, v in cfg.items():
            setattr(row, k, v)
        s.commit()
    clock = dt.datetime.combine(DAY, dt.time(9, 15), tzinfo=IST)
    engine = ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"])
    engine.why_rows = []
    await engine.tick(clock)
    engine.hold_for_next_cross(["TCS"])
    engine.status = "RUNNING"
    await _run_day(engine, dt.time(15, 20))
    database.reset_engine()
    return engine


@pytest.mark.asyncio
async def test_every_closed_candle_gets_one_note_saying_why(tmp_path, monkeypatch):
    engine = await _replay(tmp_path, monkeypatch)
    notes = engine._why_log["TCS"]
    starts = [n["start"] for n in notes]
    assert len(starts) == len(set(starts)) and len(notes) > 100, "one note per closed candle"
    states = {n["state"] for n in notes}
    assert {"ENTERED", "HELD"} <= states, states
    entered = next(n for n in notes if n["state"] == "ENTERED")
    assert "crossed" in entered["head"] and ("bought" in entered["head"] or "sold short" in entered["head"])
    held = next(n for n in notes if n["state"] == "HELD")
    texts = " ".join(x["text"] for x in held["lines"])
    assert held["head"].startswith("In a ") and "Nothing closed the trade" in held["head"]
    assert "Stop at" in texts and "SMA cross exit" in texts, texts
    flat = [n for n in notes if n["state"] == "FLAT"]
    assert flat and all(n["head"].startswith("No order") for n in flat)
    # every trade's entry and exit shows up as an event of some note
    assert any(e["kind"] == "exit" for n in notes for e in n["events"])
    # the replay keeps them for the run's chart
    assert len(engine.why_rows) == len(notes)
    assert engine.why_live == []  # a replay never fills the live desk's save list
    candle_why.save(7, engine.why_rows)
    back = candle_why.for_run(7, "TCS", notes[0]["start"], notes[-1]["start"])
    assert [b["start"] for b in back] == starts
    assert candle_why.delete_run(7) == len(notes)


@pytest.mark.asyncio
async def test_a_refused_signal_quotes_the_checks(tmp_path, monkeypatch):
    # Density 100 % can never pass: every cross is refused, and the note says by what.
    engine = await _replay(tmp_path, monkeypatch, use_density=True, density_min_pct=100.0)
    notes = engine._why_log["TCS"]
    refused = [n for n in notes if n.get("refused")]
    assert refused, [n["head"] for n in notes][:20]
    # each refusal on one note only: the last candle closed when it happened (owner's HEROMOTOCO 12:35 / 12:40 case)
    ats = [n["refused_at"] for n in refused]
    assert len(ats) == len(set(ats))
    assert all(n["end"] <= n["refused_at"] < n["end"] + n["minutes"] * 60 for n in refused)
    n = refused[0]
    assert "density" in n["head"].lower() and n["head"].startswith("No order: the ")
    assert any(c["ok"] is False and "density" in c["text"].lower() for c in n["checks"])
    assert not any(n["state"] in ("ENTERED", "HELD") for n in notes)


def test_signal_lines_remember_when_they_changed():
    now = dt.datetime(2026, 11, 3, 10, 0, tzinfo=IST)
    lines = candle_why.SignalLines(lambda: now)
    lines["TCS"] = "TCS waits"
    assert lines["TCS"] == "TCS waits" and lines.at["TCS"] == now.timestamp()



@pytest.mark.asyncio
async def test_held_notes_go_into_strict_json(tmp_path, monkeypatch):
    """Owner's BOSCH case: a reading built from pandas numbers held a numpy bool, and the chart of every stock traded that
    day answered 500. Notes must be plain JSON whatever exits are on."""
    import json

    import numpy as np

    engine = await _replay(tmp_path, monkeypatch, st_exit=True, slope_exit=True,
                           vturn_exit=True, counter_exit_count=3)
    notes = engine._why_log["TCS"]
    assert any(n["state"] == "HELD" for n in notes)
    json.dumps(notes, allow_nan=False)
    assert all(isinstance(x["ok"], (bool, type(None))) for n in notes for x in n["lines"] + n["checks"])
    # notes kept in memory before the fix are cleaned on the way out
    engine._why_log["TCS"].append({"start": 10**10, "end": 10**10, "lines": [{"ok": np.bool_(True), "text": "x"}],
                                   "close": np.float64("nan")})
    out = engine._candle_notes("TCS", [{"time": 0}])
    json.dumps(out, allow_nan=False)
    assert out[-1]["lines"][0]["ok"] is True and out[-1]["close"] is None


def test_a_signal_that_cannot_open_a_trade_says_so():
    """Owner's HEROMOTOCO case: with only the three-SMA stack opening trades, the SMA cross was refused by the checks;
    the note must not read as if the stack had a signal."""
    cfg = BotConfig(stack_entry=True, stack_only=True)
    assert candle_why._asked_words("SMA_CROSS") == "the SMA cross"
    assert candle_why._asked_words("SETUP_ORB") == "the orb setup"
    assert "three-SMA" in candle_why._opens_nothing(cfg, "SMA_CROSS")
    assert candle_why._opens_nothing(cfg, "STACK_WIDEN") == ""
    assert candle_why._opens_nothing(BotConfig(stack_entry=False), "SMA_CROSS") == ""


def test_live_desks_notes_are_saved_and_merged_with_memory(monkeypatch, tmp_path):
    """A past live day's chart reads the bot's saved notes (owner's case: 'the bot kept no notes' on an NSE live day)."""
    import datetime as dt

    import candle_why as cw

    monkeypatch.setenv("CANDLE_WHY_FILE", str(tmp_path / "why.db"))
    assert cw.live_key(1) == -10 and cw.live_key(4) == -40 and cw.live_key(1, research=True) == -13
    t0 = int(dt.datetime(2026, 12, 9, 4, 5, tzinfo=dt.timezone.utc).timestamp())  # 09:35 IST
    notes = [{"start": t0 + 300 * i, "end": t0 + 300 * (i + 1), "text": f"saved {i}"} for i in range(3)]
    assert cw.save_live(cw.live_key(1), [("POWERINDIA", n) for n in notes]) == 3
    saved = cw.for_run(cw.live_key(1), "POWERINDIA", t0, t0 + 3600)
    assert [n["text"] for n in saved] == ["saved 0", "saved 1", "saved 2"]
    assert cw.for_run(cw.live_key(2), "POWERINDIA", t0, t0 + 3600) == []  # each bot its own
    memory = [{"start": t0 + 600, "end": t0 + 900, "text": "memory 2"}, {"start": t0 + 900, "end": t0 + 1200, "text": "memory 3"}]
    got = cw.merged(saved, memory, t0, t0 + 3600)
    assert [n["text"] for n in got] == ["saved 0", "saved 1", "memory 2", "memory 3"]
    assert cw.merged(saved, memory, t0 + 300, t0 + 600) == got[1:3]


def test_the_live_chart_reads_the_saved_notes_after_a_restart(monkeypatch, tmp_path):
    """Owner's case: after a deploy the live chart's earlier candles had no checklist (memory starts empty)."""
    import datetime as dt
    import types

    import candle_why as cw
    import main

    monkeypatch.setenv("CANDLE_WHY_FILE", str(tmp_path / "why.db"))
    t0 = int(dt.datetime(2026, 12, 9, 3, 45, tzinfo=dt.timezone.utc).timestamp())  # 09:15 IST
    cw.save_live(cw.live_key(3), [("SBIN", {"start": t0 + 300 * i, "end": t0 + 300 * (i + 1), "text": f"saved {i}"})
                                  for i in range(4)])
    candles = [{"time": t0 + 300 * i} for i in range(6)]
    live = types.SimpleNamespace(is_backtest=False, bot_id=3)

    def chart(notes):
        return {"symbol": "SBIN", "candles": candles, "candle_notes": list(notes)}

    after_restart = chart([{"start": t0 + 900, "end": t0 + 1200, "text": "memory 3"},
                           {"start": t0 + 1200, "end": t0 + 1500, "text": "memory 4"}])
    main._with_saved_notes(live, after_restart)
    assert [n["text"] for n in after_restart["candle_notes"]] == ["saved 0", "saved 1", "saved 2", "memory 3", "memory 4"]
    covered = chart([{"start": t0, "end": t0 + 300, "text": "memory 0"}])  # no restart: memory is left as it is
    main._with_saved_notes(live, covered)
    assert [n["text"] for n in covered["candle_notes"]] == ["memory 0"]
    replay = chart([])
    main._with_saved_notes(types.SimpleNamespace(is_backtest=True, bot_id=3), replay)
    assert replay["candle_notes"] == []  # a replay never reads a live desk's notes
    other_bot = chart([])
    main._with_saved_notes(types.SimpleNamespace(is_backtest=False, bot_id=2), other_bot)
    assert other_bot["candle_notes"] == []


@pytest.mark.asyncio
async def test_candle_colour_mode_lists_the_entry_checks(tmp_path, monkeypatch):
    # Owner's FORCEMOT case: after switching from the SMA cross to candle-colour (Heikin Ashi) entries the note said
    # only "refused — …" and the ✓ / ✗ entry checks were gone. Density 100 % refuses every colour signal.
    engine = await _replay(tmp_path, monkeypatch, entry_mode="COLOUR", pattern_tf=5, ha_colours=True,
                           use_density=True, density_min_pct=100.0)
    notes = engine._why_log["TCS"]
    closes = [n for n in notes if n.get("side") and "colour candle" in (n.get("read") or "")]
    assert closes, [n.get("read") for n in notes][:10]
    for n in closes:
        assert "Heikin Ashi colour candle" in n["read"] and "asks for a" in n["read"]
        assert any(c["ok"] is False and "ensity" in c["text"] for c in n["checks"]), n["checks"]
    refused = [n for n in notes if n.get("refused")]
    assert refused and all(n["checks"] for n in refused if n["state"] == "FLAT")
    between = [n for n in notes if n["state"] == "FLAT" and "closes at" in (n.get("read") or "")]
    missing = [n["head"] for n in between if n.get("checks_side") not in ("LONG", "SHORT") and " Also, " not in n["head"]]
    assert between and not missing, missing[:5]


def test_old_backtests_lose_their_notes_and_plain_ones_are_compressed(monkeypatch, tmp_path):
    """The notes file filled the disk (2.6 GB in 17 days): only the newest, starred and playing runs keep theirs."""
    import json

    import database
    from models import ReplayRun

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/runs.db")
    monkeypatch.setenv("CANDLE_WHY_FILE", str(tmp_path / "why.db"))
    monkeypatch.setattr(candle_why, "KEEP_RUNS", 2)
    monkeypatch.setattr(candle_why, "TIDY_ROWS", 3)
    monkeypatch.setattr(candle_why, "TIDY_PAUSE_SEC", 0)
    database.reset_engine()
    database.init_db()
    with database.session_factory()() as s:
        for i in range(1, 7):
            s.add(ReplayRun(
                id=i, created_at=dt.datetime(2026, 12, 1), start_date="2026-12-01", end_date="2026-12-01",
                settings=json.dumps({"favorite": True} if i == 2 else {}), status="RUNNING" if i == 3 else "FINISHED",
            ))
        s.commit()

    start = int(dt.datetime(2026, 12, 1, 9, 15, tzinfo=IST).timestamp())
    notes = [{"start": start + 60 * k, "end": start + 60 * (k + 1), "head": f"No order ₹{k}", "lines": []} for k in range(4)]
    for run in (1, 2, 3, 4, 5, 6, -10):
        candle_why.save(run, [("TCS", n) for n in notes])
    # the notes of run 6 and the live desk were saved before compression
    with candle_why._connect() as con:
        for run in (6, -10):
            for n in notes:
                con.execute("UPDATE candle_why SET data = ? WHERE run_id = ? AND ts = ?", (json.dumps(n), run, n["start"]))

    def read(run):
        return candle_why.for_run(run, "TCS", start, start + 3600)

    assert read(6) == notes, "plain notes still read"
    assert candle_why.tidy(lambda: False) == {"runs": 2, "dropped": 0, "packed": 0}, "nothing while the market is open"
    assert candle_why.tidy() == {"runs": 2, "dropped": 8, "packed": 8}
    assert read(1) == [] and read(4) == []
    assert all(read(run) == notes for run in (2, 3, 5, 6, -10))
    with candle_why._connect() as con:
        assert {r[0] for r in con.execute("SELECT typeof(data) FROM candle_why")} == {"blob"}
    assert candle_why.tidy() == {"runs": 0, "dropped": 0, "packed": 0}
    database.reset_engine()


def test_a_failed_read_of_the_runs_deletes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("CANDLE_WHY_FILE", str(tmp_path / "why.db"))
    start = int(dt.datetime(2026, 12, 1, 9, 15, tzinfo=IST).timestamp())
    candle_why.save(1, [("TCS", {"start": start, "end": start + 60})])

    def broken():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(candle_why, "_runs_to_keep", broken)
    assert candle_why.tidy()["dropped"] == 0
    assert len(candle_why.for_run(1, "TCS", start, start)) == 1


def test_the_shared_words_never_change():
    """Saved notes are compressed with candle_why_words.txt: another file could not read them back."""
    import zlib

    assert zlib.adler32(candle_why.WORDS) == 854089090


@pytest.mark.asyncio
async def test_the_tidy_loop_runs_while_the_market_is_closed(monkeypatch):
    import asyncio

    import main

    calls = []
    monkeypatch.setattr(main, "WHY_TIDY_FIRST_SEC", 0)
    monkeypatch.setattr(main, "WHY_TIDY_EVERY_SEC", 0.01)
    monkeypatch.setattr(main, "market_is_open", lambda: len(calls) >= 2)
    monkeypatch.setattr(main.candle_why, "tidy", lambda may: calls.append(may) or {"runs": 0, "dropped": 0, "packed": 0})
    task = asyncio.create_task(main._why_tidy_loop())
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(calls) == 2 and calls[0]() is False, "stops when the market opens or the app stops"
