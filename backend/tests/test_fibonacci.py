"""Fibonacci on the last swing (fibonacci.py): the pullback-zone entry check, the wait-for-pullback order and the
extension target. PAPER only: the replay engine and the target test fill locally, nothing is ordered."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pandas as pd
import pytest

import fibonacci
from strategy_engine import IST, STOCK_FIELDS, _CHECK_NAMES, _entry_block, _short_block_label
from tests.test_extreme_entry import DAY, JUMP, _frame as _jump_day, _runs_away
from tests.test_gap_mode import _settings, db  # noqa: F401  (db is a fixture)


def _cfg(**kw):
    base = dict(use_fib=True, fib_zone_from=38.2, fib_zone_to=61.8, fib_lookback=20, fib_min_swing_pct=0.3)
    base.update(kw)
    return SimpleNamespace(**base)


def _bars(points: list[tuple[float, float, float]]) -> pd.DataFrame:
    """(high, low, close) per 5-minute candle from 09:15; the last row is the forming candle (never read)."""
    start = int(dt.datetime(2026, 11, 23, 9, 15, tzinfo=IST).timestamp())
    return pd.DataFrame(
        [{"ts": start + i * 300, "open": c, "high": h, "low": lo, "close": c} for i, (h, lo, c) in enumerate(points)]
    )


# An up leg 100 → 110, then a pullback that closes at 105 (50 %), plus a forming candle.
UP = [(101, 100, 100.5), (104, 100.5, 103.5), (108, 103, 107.5), (110, 107, 109), (109, 104.5, 105), (106, 104, 105.5)]


def test_swing_levels_and_extensions():
    swing, why = fibonacci.read_swing(_bars(UP).iloc[:-1], "LONG", _cfg())
    assert why is None and (swing.low, swing.high) == (100.0, 110.0)
    assert fibonacci.level(swing, 61.8) == pytest.approx(103.82)
    assert fibonacci.extension(swing, 161.8) == pytest.approx(116.18)
    assert fibonacci.retracement(swing, 105) == pytest.approx(50.0)
    # A sell needs a down leg: here the high came after the low.
    none, why = fibonacci.read_swing(_bars(UP).iloc[:-1], "SHORT", _cfg())
    assert none is None and "no down swing" in why
    # Too small a move is no swing.
    flat = [(100.1, 100, 100.05)] * 6
    assert "swing under" in fibonacci.read_swing(_bars(flat), "LONG", _cfg())[1]
    down = fibonacci.Swing("SHORT", 90.0, 100.0, 1, 0)
    assert fibonacci.level(down, 50) == 95.0 and fibonacci.extension(down, 161.8) == pytest.approx(83.82)


def test_entry_check_wants_the_close_inside_the_zone():
    assert fibonacci.entry_reason(_bars(UP), "LONG", _cfg()) is None
    at_top = UP[:-2] + [(110.5, 108, 110.2), UP[-1]]  # the signal closes at a fresh high: 0 % pullback
    why = fibonacci.entry_reason(_bars(at_top), "LONG", _cfg())
    assert why.startswith("Fibonacci:") and "outside 38.2%-61.8%" in why
    assert _short_block_label(why) == "Fib"
    assert "no down swing" in fibonacci.entry_reason(_bars(UP), "SHORT", _cfg())
    # Wired through _entry_block only when ticked, and skipped while a Fibonacci pullback order waits.
    assert _entry_block(_bars(at_top), "LONG", SimpleNamespace(use_fib=False)) is None
    assert _entry_block(_bars(at_top), "LONG", _cfg()) == why
    assert _entry_block(_bars(at_top), "LONG", _cfg(), skip=("fib",)) is None
    assert ("fib", "Fibonacci") in _CHECK_NAMES
    assert "50.0% pullback" in fibonacci.passed_text(_bars(UP), "LONG", _cfg())


def test_settings_defaults_and_bounds():
    blank = SimpleNamespace()
    assert not fibonacci.check_on(blank) and not fibonacci.pull_on(blank) and not fibonacci.target_on(blank)
    assert fibonacci.zone(SimpleNamespace(fib_zone_from=70, fib_zone_to=20)) == (20.0, 70.0)
    assert fibonacci.lookback(SimpleNamespace(fib_lookback=9999)) == fibonacci.MAX_LOOKBACK
    assert fibonacci.target_ext(SimpleNamespace(fib_target_ext=50)) == fibonacci.MIN_TARGET_EXT
    assert fibonacci.pull_candles(blank) == 3 and fibonacci.pull_level(blank) == 50.0
    assert {"use_fib", "fib_pull", "fib_pull_level", "fib_target", "fib_target_ext", "fib_lookback"} <= set(STOCK_FIELDS)


def test_target_is_beyond_the_entry_or_none():
    closed = _bars(UP).iloc[:-1]
    cfg = _cfg(fib_target=True)
    goal, _ = fibonacci.target_for(closed, "LONG", 105.0, cfg)
    assert goal == pytest.approx(116.18)
    assert fibonacci.target_for(closed, "LONG", 117.0, cfg) is None  # already past it
    assert fibonacci.target_for(closed, "SHORT", 105.0, cfg) is None  # no down swing
    assert fibonacci.reached("LONG", 116.2, goal) and not fibonacci.reached("LONG", 116.1, goal)


def _engine(direction: str, entry: float):
    from strategy_engine import OpenPosition, StrategyEngine

    eng = StrategyEngine()
    eng._focus = "SBIN"
    eng.status = "RUNNING"
    frame = _bars(UP + [(107, 105, 106)])
    eng._frames["SBIN"] = frame
    opened = dt.datetime.fromtimestamp(int(frame["ts"].iloc[-2]) + 300 + 20, tz=IST)  # after the 50 % candle
    eng.positions["SBIN"] = OpenPosition(
        direction=direction, qty=1, entry_price=entry, ma_cross_price=entry, atr_at_entry=1.0, sl_trigger=entry - 5,
        sl_order_id="PAPER1", entry_order_id="PAPER0", entry_time=opened, trade_id=7, mode="PAPER",
    )
    calls = []

    async def exit_now(cfg, price, reason):
        calls.append((price, reason))
        eng.positions.pop("SBIN", None)

    eng._exit_now = exit_now
    return eng, calls


@pytest.mark.asyncio
async def test_the_engine_closes_a_long_at_the_extension():
    cfg = SimpleNamespace(symbol="SBIN", fib_target=True, fib_target_ext=161.8, candle_minutes=5)
    eng, calls = _engine("LONG", 105.5)
    eng.ltp = 116.0
    await eng._watch_fib_target(cfg)
    assert calls == []
    eng.ltp = 116.3
    await eng._watch_fib_target(cfg)
    assert calls == [(116.3, fibonacci.EXIT_REASON)]
    assert "161.8% extension 116.18" in eng._signals["SBIN"]


@pytest.mark.asyncio
async def test_off_by_default_never_closes():
    eng, calls = _engine("LONG", 105.5)
    eng.ltp = 200.0
    await eng._watch_fib_target(SimpleNamespace(symbol="SBIN", candle_minutes=5))
    assert calls == []


# ---- The replay: a tall 10:15 cross candle (extreme_entry's test day) ----


def _half_back(i, p):
    return p - 2.6 if i == 61 else p + 0.05  # one minute back about half the swing, then up


async def _longs(database, frame, **over):
    from sma_research.replayer import replay_symbol

    trades = await replay_symbol(frame, "SIMF", [DAY], _settings(database, **over))
    return [t for t in trades if t["direction"] == "LONG" and t["entry_time"] >= JUMP]


@pytest.mark.asyncio
async def test_the_zone_check_refuses_a_cross_at_the_top(db):  # noqa: F811
    frame = _jump_day(_runs_away)
    assert await _longs(db, frame)  # plain mode buys right after the tall candle
    assert await _longs(db, frame, use_fib=True) == []  # its close is a 0 % pullback


@pytest.mark.asyncio
async def test_the_buy_waits_for_the_half_way_pullback(db):  # noqa: F811
    frame = _jump_day(_half_back)
    plain = await _longs(db, frame)
    waited = await _longs(db, frame, fib_pull=True, use_fib=True)
    assert plain and waited
    assert waited[0]["entry_reason"] == "SMA_CROSS:FIB_PULLBACK"
    assert waited[0]["entry_price"] < plain[0]["entry_price"] - 1
    # No pullback within the wait: no order.
    assert await _longs(db, _jump_day(_runs_away), fib_pull=True) == []


def test_api_saves_the_fibonacci_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    from main import app

    with TestClient(app) as client:
        got = client.get("/api/config").json()
        assert got["use_fib"] is False and got["fib_pull"] is False and got["fib_target"] is False
        assert got["fib_zone_from"] == 38.2 and got["fib_target_ext"] == 161.8 and got["fib_lookback"] == 20
        saved = client.put(
            "/api/config", json={"use_fib": True, "fib_pull": True, "fib_pull_level": 61.8, "fib_target": True,
                                 "fib_target_ext": 261.8},
        )
        assert saved.status_code == 200, saved.text
        got = client.get("/api/config").json()
        assert got["use_fib"] and got["fib_pull_level"] == 61.8 and got["fib_target_ext"] == 261.8
        assert client.put("/api/config", json={"fib_target_ext": 50}).status_code == 422
        own = client.put("/api/config/stock/SBIN", json={"fib_target": True, "fib_target_ext": 127.2})
        assert own.status_code == 200 and own.json()["fib_target_ext"] == 127.2
        assert client.get("/api/config/defaults").json()["use_fib"] is False
    database.reset_engine()
