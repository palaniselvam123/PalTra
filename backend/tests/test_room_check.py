"""Room and reward check (room_check.py): no entry straight into a nearby floor / ceiling. Entries only."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pandas as pd

import room_check
from strategy_engine import _CHECK_NAMES, STOCK_FIELDS, _entry_block, _short_block_label

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _cfg(**kw):
    base = dict(use_room=True, room_min_atr=1.0, room_min_rr=1.5, room_levels="TODAY,SWING,PREV,PIVOT",
                room_swing_candles=6, room_wait_min=30, use_stop=True, stop_type="ATR", atr_multiplier=1.5)
    base.update(kw)
    return SimpleNamespace(**base)


def _ts(day: str, hhmm: str) -> int:
    return int(dt.datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=IST).timestamp())


def _frame(signal_close: float, atr: float = 108.0) -> pd.DataFrame:
    """Yesterday (H 35,200 L 34,000 C 34,900: P 34,700, S1 34,200), then a PAGEIND-like 22 Oct morning: a big red
    09:15 candle with a wick to 34,250, a bounce, lows near 34,430, the signal candle at 09:55, one forming candle."""
    rows = [
        ("2026-10-21", "14:00", 34900, 35200, 34500, 34800),
        ("2026-10-21", "15:25", 34800, 34950, 34000, 34900),
        ("2026-10-22", "09:15", 34840, 34845, 34250, 34440),
        ("2026-10-22", "09:20", 34440, 34650, 34425, 34465),
        ("2026-10-22", "09:25", 34465, 34560, 34440, 34540),
        ("2026-10-22", "09:30", 34540, 34600, 34430, 34580),
        ("2026-10-22", "09:35", 34580, 34650, 34540, 34620),
        ("2026-10-22", "09:40", 34620, 34700, 34560, 34600),
        ("2026-10-22", "09:45", 34600, 34620, 34520, 34560),
        ("2026-10-22", "09:50", 34560, 34640, 34500, 34530),
        ("2026-10-22", "09:55", 34530, 34540, min(34440, signal_close), signal_close),
        ("2026-10-22", "10:00", signal_close, signal_close, signal_close - 300, signal_close - 300),  # forming: never read
    ]
    return pd.DataFrame(
        [{"ts": _ts(d, t), "open": o, "high": h, "low": low, "close": c, "atr_14": atr} for d, t, o, h, low, c in rows]
    )


def test_a_sell_right_above_the_recent_low_is_refused():
    why = room_check.entry_reason(_frame(34460), "SHORT", _cfg())
    assert why.startswith("Room to support:")
    assert "only 30.00 (0.28 ATR) to the last 6 candles' low 34430.00, needs 1 ATR" in why
    assert "reward 0.19× the 162.00 stop" in why
    assert _short_block_label(_entry_block(_frame(34460), "SHORT", _cfg())) == "Room"


def test_after_the_low_breaks_the_next_level_is_the_floor():
    # Closed under the 34,430 swing low: the floor is now today's 34,250 wick (150 = 1.39 ATR, 0.93x the stop).
    got = room_check.read(_frame(34400), "SHORT", _cfg())
    assert got["name"] == "today" and got["level"] == 34250 and round(got["room_atr"], 2) == 1.39
    why = room_check.entry_reason(_frame(34400), "SHORT", _cfg())
    assert "needs 1 ATR" not in why and "reward 0.93×" in why
    assert room_check.entry_reason(_frame(34400), "SHORT", _cfg(room_min_rr=0)) is None
    assert "1.39 ATR to today's low 34250.00" in room_check.passed_text(_frame(34400), "SHORT", _cfg(room_min_rr=0))


def test_only_the_ticked_levels_count_and_nothing_in_the_way_passes():
    got = room_check.read(_frame(34460), "SHORT", _cfg(room_levels="PIVOT"))
    assert got["name"] == "s1" and got["level"] == 34200
    # A buy at 34,460 looks up: the swing high 34,700 / pivot P 34,700 / CPR / yesterday's close are above.
    up = room_check.read(_frame(34460), "LONG", _cfg())
    assert up["level"] == 34600 and up["name"] == "cpr_low"
    # Already under every level read (yesterday's low 34,000, S2 33,500): nothing in the way, so it passes.
    assert room_check.read(_frame(33400), "SHORT", _cfg(room_levels="PREV,PIVOT"))["level"] is None
    assert room_check.entry_reason(_frame(33400), "SHORT", _cfg(room_levels="PREV,PIVOT")) is None


def test_reward_follows_the_bots_stop_and_is_not_read_with_the_stop_off():
    assert room_check.risk(_cfg(atr_multiplier=2.0), 34460, 108.0) == 216.0
    tsl = _cfg(stop_type="TSL", tsl_mode="POINTS", tsl_sl_points=50, tsl_trail_points=10, tsl_target_points=0)
    assert room_check.risk(tsl, 34460, 108.0) == 50
    assert room_check.risk(_cfg(use_stop=False), 34460, 108.0) is None
    why = room_check.entry_reason(_frame(34460), "SHORT", _cfg(use_stop=False))
    assert "needs 1 ATR" in why and "reward" not in why


def test_not_ready_without_atr_and_settings_are_kept_in_bounds():
    assert "not ready" in room_check.entry_reason(_frame(34460, atr=float("nan")), "SHORT", _cfg())
    assert "not ready" in room_check.entry_reason(None, "SHORT", _cfg())
    wild = SimpleNamespace(use_room=True, room_min_atr=99, room_min_rr=-1, room_swing_candles=1, room_wait_min=999,
                           room_levels="pivot, junk ,today")
    assert room_check.min_atr(wild) == 10 and room_check.min_rr(wild) == 0 and room_check.swing_candles(wild) == 2
    assert room_check.wait_min(wild) == 180 and room_check.levels_of(wild) == ("TODAY", "PIVOT")
    assert room_check.clean_levels("") == room_check.DEFAULT_LEVELS
    assert room_check.wait_min(SimpleNamespace(use_room=False, room_wait_min=30)) == 0
    assert not room_check.on(SimpleNamespace())


def test_entry_block_reads_it_only_when_ticked():
    assert _entry_block(_frame(34460), "SHORT", SimpleNamespace(use_room=False)) is None
    assert ("room", "Room") in _CHECK_NAMES
    assert {"use_room", "room_min_atr", "room_min_rr", "room_levels", "room_swing_candles", "room_wait_min"} <= set(STOCK_FIELDS)


def test_api_saves_the_room_check(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    from main import app

    with TestClient(app) as client:
        got = client.get("/api/config").json()
        assert got["use_room"] is False and got["room_min_atr"] == 1.0 and got["room_levels"] == room_check.DEFAULT_LEVELS
        saved = client.put("/api/config", json={"use_room": True, "room_min_rr": 2, "room_levels": "swing,today", "room_wait_min": 15})
        assert saved.status_code == 200, saved.text
        got = client.get("/api/config").json()
        assert got["use_room"] is True and got["room_min_rr"] == 2 and got["room_levels"] == "TODAY,SWING"
        assert got["room_wait_min"] == 15
        assert client.put("/api/config", json={"room_swing_candles": 99}).status_code == 422
        own = client.put("/api/config/stock/SBIN", json={"use_room": True, "room_min_atr": 0.5})
        assert own.status_code == 200 and own.json()["room_min_atr"] == 0.5
        assert client.get("/api/config/defaults").json()["use_room"] is False
    database.reset_engine()


# ---- The wait: a cross refused by the room check stays armed for room_wait_min (late_entry.py's path) ----

import pytest  # noqa: E402

from tests.test_gap_mode import db  # noqa: E402,F401  (db is a fixture)
from tests.test_late_entry import DAY, _frame as _v_day  # noqa: E402


async def _longs_with_room(database, monkeypatch, **over):
    """The late-entry test day (one bullish cross near 10:20); the room check refuses until 11:00, then agrees."""
    from sma_research.replayer import replay_symbol
    from tests.test_gap_mode import _settings

    cutoff = int(dt.datetime(2026, 9, 22, 11, 0, tzinfo=IST).timestamp())

    def fake(frame, direction, cfg):
        last = int(frame.iloc[-2]["ts"])
        return None if last >= cutoff else "Room to resistance: only 0.10 (0.20 ATR) to yesterday's high, needs 1 ATR"

    monkeypatch.setattr(room_check, "entry_reason", fake)
    trades = await replay_symbol(_v_day(), "SIMV", [DAY], _settings(database, use_room=True, **over))
    return [t for t in trades if t["direction"] == "LONG"]


@pytest.mark.asyncio
async def test_a_refused_cross_waits_and_enters_once_there_is_room(db, monkeypatch):  # noqa: F811
    assert await _longs_with_room(db, monkeypatch, room_wait_min=0) == []
    late = await _longs_with_room(db, monkeypatch, room_wait_min=120)
    assert len(late) == 1 and late[0]["entry_time"] >= dt.datetime(2026, 9, 22, 11, 0)
    assert await _longs_with_room(db, monkeypatch, room_wait_min=10) == []  # gave up before 11:00
