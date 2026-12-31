"""Turning scan (turn_scan.py): candles against the SMA trend before the SMAs cross. Read-only."""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

import turn_scan
from tests.test_gap_mode import _day

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAY = dt.date(2026, 11, 2)


def _frame(up_from: int = 300) -> pd.DataFrame:
    """A falling day (SMA 9 under SMA 21) that turns up at minute `up_from` (14:15 at 300)."""
    flat = lambda i, p: 1000.0 + (0.02 if i % 2 else -0.02)  # noqa: E731

    def path(i, p):
        if i < up_from:
            return p - 0.10
        return p + 0.15

    return pd.DataFrame(_day(DAY - dt.timedelta(days=3), flat) + _day(DAY, path))


def _at(h: int, m: int) -> dt.datetime:
    return dt.datetime.combine(DAY, dt.time(h, m), tzinfo=IST)


def test_a_falling_stock_turning_up_before_the_cross_is_listed():
    row = turn_scan.read(_frame(), 9, 21, 5, _at(14, 35), symbol="ICICIBANK", count=3)
    assert row is not None
    assert row.trend == "BEARISH" and row.turn == "LONG"
    assert row.counter_candles >= 3 and row.counter_since == "14:15"
    assert row.gap_pct < 0 and row.gap_closed_pct is not None and row.gap_closed_pct > 0
    assert row.candles_to_cross is not None and row.candles_to_cross > 0
    assert row.move_since_turn_pct > 0 and row.day_move_pct > 0  # down since the open, signed the trend's way
    assert row.close > row.sma_fast  # back above SMA 9


def test_not_listed_before_enough_counter_candles_or_while_the_trend_runs():
    assert turn_scan.read(_frame(), 9, 21, 5, _at(14, 25), count=3) is None  # only 2 green candles closed
    assert turn_scan.read(_frame(), 9, 21, 5, _at(13, 0), count=3) is None  # still falling
    assert turn_scan.read(_frame(), 9, 21, 5, _at(14, 25), count=2) is not None


def test_the_rule_and_fast_sma_choices_apply():
    # A 1-candle bounce that has not reached SMA 9 yet: listed only without the fast-SMA check.
    early = _at(14, 20)
    assert turn_scan.read(_frame(), 9, 21, 5, early, count=1, need_fast=True) is None
    assert turn_scan.read(_frame(), 9, 21, 5, early, count=1, need_fast=False) is not None
    assert turn_scan.read(_frame(), 9, 21, 5, _at(14, 35), count=3, rule="BOTH") is not None


def test_alert_memory_sends_each_stock_once_a_day():
    mem = turn_scan.AlertMemory()
    rows = [{"symbol": "A", "turn": "LONG"}, {"symbol": "B", "turn": "SHORT"}]
    now = _at(14, 40)
    assert len(mem.fresh(rows, now)) == 2 and mem.fresh(rows, now) == []
    assert len(mem.fresh(rows, now + dt.timedelta(days=1))) == 2
    assert "A was falling, now turning up" in turn_scan.alert_text(
        [{"symbol": "A", "turn": "LONG", "counter_candles": 3, "counter_since": "14:15", "minutes_to_cross": 10.0}], 5
    )


@pytest.mark.asyncio
async def test_scanner_runs_one_pass_and_sorts_soonest_first():
    frames = {"FAST": _frame(up_from=290), "SLOW": _frame(up_from=300), "NONE": _frame(up_from=400)}

    async def fetch(symbol, start, end):
        return frames[symbol]

    scanner = turn_scan.TurnScanner()
    got = []
    scanner.on_done = lambda snap, meta: got.append([r["symbol"] for r in snap["rows"]])
    scanner.start(list(frames), fetch, minutes=5, count=3, now=_at(14, 40))
    await scanner._task
    snap = scanner.snapshot()
    assert not snap["running"] and snap["error"] is None
    assert [r["symbol"] for r in snap["rows"]] == got[0]
    assert set(got[0]) == {"FAST", "SLOW"}
    assert snap["rows"][0]["candles_to_cross"] <= snap["rows"][-1]["candles_to_cross"]
    with pytest.raises(ValueError):
        scanner.start(["X"], fetch, minutes=2)


def test_api_starts_and_reads_the_turning_scan(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    import main

    with TestClient(main.app) as client:
        got = client.get("/api/turn-scan").json()
        assert got["running"] is False and got["count"] == 3 and got["alert"] is False
        assert client.post("/api/turn-scan/start", json={"symbols": ["SBIN"], "count": 11}).status_code == 422
        assert client.post("/api/turn-scan/start", json={"symbols": ["SBIN"], "rule": "X"}).status_code == 422
    database.reset_engine()


def _v_frame(slow_turn: bool = False) -> pd.DataFrame:
    """The owner's picture (31 Dec): a steep rise from 09:45 to 10:15, then a quick turn down (or a slow rounding)."""
    flat = lambda i, p: 1000.0 + (0.4 if i % 2 else -0.4)  # noqa: E731

    def path(i, p):
        wiggle = 0.3 if i % 2 else -0.3
        if i < 30:
            return p + wiggle
        if i < 60:
            return p + 0.25 + wiggle
        return p + (0.0 if slow_turn else -0.3) + wiggle

    return pd.DataFrame(_day(DAY - dt.timedelta(days=3), flat) + _day(DAY, path))


def test_a_sharp_v_on_the_fast_average_is_listed_without_counting_candles():
    row = turn_scan.read(_v_frame(), 5, 9, 5, _at(10, 31), symbol="X", look="V", v_min=0.1)
    assert row is not None and row.trend == "BULLISH" and row.turn == "SHORT"
    assert row.v_run > 0.1 and row.v_back > 0.1 and row.v_sharp == min(row.v_run, row.v_back)
    assert "10:10" <= row.v_since <= "10:25"
    assert row.gap_pct > 0  # the averages have not crossed yet
    # Before the top the average only rises: nothing to list. A flat rounding is not a V either.
    assert turn_scan.read(_v_frame(), 5, 9, 5, _at(10, 14), look="V") is None
    assert turn_scan.read(_v_frame(slow_turn=True), 5, 9, 5, _at(10, 31), look="V") is None
    # A sharper V than this one can be asked for.
    assert turn_scan.read(_v_frame(), 5, 9, 5, _at(10, 31), look="V", v_min=row.v_sharp + 0.01) is None


def test_both_asks_for_the_candles_and_the_v():
    at = _at(10, 31)
    candles = turn_scan.read(_v_frame(), 5, 9, 5, at, count=2)
    assert candles is not None and candles.v_sharp > 0.1  # the V is shown on every row that has one
    assert turn_scan.read(_v_frame(), 5, 9, 5, at, count=2, look="BOTH") is not None
    assert turn_scan.read(_v_frame(), 5, 9, 5, at, count=8, look="BOTH") is None
    assert turn_scan.read(_v_frame(), 5, 9, 5, at, count=8, look="V") is not None


def test_the_opening_gap_is_not_a_v():
    """Down 3 % at the open, then up: the average's fall across the night must not count as the first leg."""
    def path(i, p):
        return (970.0 if i == 0 else p + 0.1) + (0.3 if i % 2 else -0.3)

    today = _day(DAY, path)
    today[0].update(open=970.0, high=970.05)  # the drop happened overnight, not inside the first candle
    frame = pd.DataFrame(_day(DAY - dt.timedelta(days=3), lambda i, p: 1000.0 + (0.4 if i % 2 else -0.4)) + today)
    for minute in (31, 36, 41, 46, 51):
        assert turn_scan.read(frame, 5, 9, 5, _at(9, minute), look="V", v_min=0.02) is None


def test_every_v_reads_only_closed_candles():
    """What a scan at 10:31 says must not depend on anything after it."""
    frame, at = _v_frame(), _at(10, 31)
    cut = frame[frame["ts"] < int(_at(10, 30).timestamp())]
    assert turn_scan.read(frame, 5, 9, 5, at, look="V").as_dict()["v_sharp"] == turn_scan.read(cut, 5, 9, 5, at, look="V").as_dict()["v_sharp"]


def test_the_alert_says_it_in_plain_words():
    text = turn_scan.alert_text([
        {"symbol": "A", "turn": "SHORT", "counter_candles": 0, "counter_since": None, "v_sharp": 0.2, "v_since": "10:15", "minutes_to_cross": 5.0},
    ], 5)
    assert "A was rising, now turning down: V on the average since 10:15, cross in ~5 min" in text
