"""A backtest never quietly plays with most of its stocks missing (owner's run 2204: 116 of 140 left out)."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pandas as pd
import pytest

import auto_arm
import replay
from candle_history import HistoryError
from groww_client import IST

DAY = dt.date(2026, 9, 28)
NAMES = [f"S{i}" for i in range(20)]


def _tape() -> pd.DataFrame:
    rows = []
    for day in (DAY - dt.timedelta(days=3), DAY):
        start = int(dt.datetime.combine(day, dt.time(9, 15), tzinfo=IST).timestamp())
        for i in range(166):
            p = 1000.0 + 3.0 * ((i // 12) % 2)
            rows.append({"ts": start + i * 60, "open": p, "high": p + 0.5, "low": p - 0.5, "close": p, "volume": 1000 * (i + 1)})
    return pd.DataFrame(rows)


async def _play(monkeypatch, tmp_path, refuse, times: int = 10**9):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    import database

    database.reset_engine()
    database.init_db()
    asked: dict[str, int] = {}

    async def fetch(broker, symbol, start, end):  # noqa: ARG001
        asked[symbol] = asked.get(symbol, 0) + 1
        if symbol in refuse and asked[symbol] <= times:
            raise HistoryError("Groww did not send candles: Too many requests")
        return _tape()

    for name, value in (("fetch_frame", fetch), ("SESSION_END", dt.time(12, 0)), ("STEP_SECONDS", 60),
                        ("CPU_SHARE", 1000.0), ("LOOP_SECONDS", 0.01), ("FETCH_GAP_SEC", 0.0),
                        ("FETCH_RETRY_SEC", (0.0, 0.0))):
        monkeypatch.setattr(replay, name, value)
    rule = auto_arm.AutoArmRule(source="ACTIVE", minutes=1, active_hits={
        DAY.isoformat(): [("10:00", s, "BUY", 80.0) for s in NAMES]})
    session = replay.ReplaySession()
    await session.begin(object(), NAMES, DAY, dt.time(9, 30), 1_000_000, end_day=DAY, settings={"qty": 1}, rule=rule)
    for _ in range(1200):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    return session, asked


@pytest.mark.asyncio
async def test_a_refused_stock_is_asked_again(monkeypatch, tmp_path):
    session, asked = await _play(monkeypatch, tmp_path, set(NAMES), times=2)
    assert session.status == "FINISHED", session.error
    assert session.skipped == [] and set(asked.values()) == {3}
    assert replay.get_run(session.run_id)["not_loaded"] is None


@pytest.mark.asyncio
async def test_most_stocks_missing_stops_with_a_reason(monkeypatch, tmp_path):
    # Every third stock refused: never three in a row, but far over 1 in 10.
    session, _ = await _play(monkeypatch, tmp_path, set(NAMES[::3]))
    assert session.status == "ERROR" and session.run_id is None
    assert "only 13 of 20 stocks" in session.error and "Too many requests" in session.error
    # Three in a row: the rest is not even asked.
    (tmp_path / "b").mkdir()
    session, asked = await _play(monkeypatch, tmp_path / "b", set(NAMES[2:]))
    assert session.status == "ERROR" and len(asked) == 5


@pytest.mark.asyncio
async def test_a_few_missing_are_named_on_the_run(monkeypatch, tmp_path):
    session, _ = await _play(monkeypatch, tmp_path, {"S4"})
    assert session.status == "FINISHED", session.error
    got = replay.get_run(session.run_id)["not_loaded"]
    assert got["stocks"] == ["S4"] and got["count"] == 1 and got["of"] == 20 and "Too many requests" in got["why"]


def test_an_older_run_shows_what_it_missed():
    hits = {"2026-12-07": [["09:31", s, "BUY", 60.0] for s in NAMES]}
    old = {"scalp_pick": {"universe_symbols": NAMES[:4], "active_hits": hits}}
    assert replay.not_loaded(old)["count"] == 16 and replay.not_loaded(old)["of"] == 20
    assert replay.not_loaded({"scalp_pick": {"universe_symbols": NAMES[:19], "active_hits": hits}}) is None
    assert replay.not_loaded({}) is None and replay.not_loaded(json.loads("{}")) is None
