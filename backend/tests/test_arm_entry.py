"""Enter when the Trend quality auto-arm arms a stock (arm_entry.py)."""
from __future__ import annotations

import datetime as dt
import json

import pandas as pd
import pytest

import arm_entry
import trend_trade
from groww_client import IST
from tests.test_stack_entry import FALL, RISE, _frame

DAY = dt.date(2026, 9, 29)
FLAT_THEN_RISE = [100.0] * 12 + [100.0 + 0.05 * i for i in range(1, 20)]  # stacked up, gaps not widening


def _enriched(closes):
    from indicators import enrich

    return enrich(_frame(closes), 3, 6, 14, None)


def test_side_and_window():
    assert arm_entry.side(_enriched(RISE))[0] == "LONG"
    assert arm_entry.side(_enriched(FALL))[0] == "SHORT"
    assert arm_entry.side(pd.DataFrame())[0] is None

    class C:
        arm_entry_wait_min = 30

    assert arm_entry.in_window(C, 0, 30 * 60) and not arm_entry.in_window(C, 0, 31 * 60)
    C.arm_entry_wait_min = 0
    assert arm_entry.in_window(C, 0, 10**6)
    # Its entries pass "only the three-SMA stack / setups / trend reading opens trades".
    assert arm_entry.ENTRY_REASON.startswith(trend_trade.PASS_REASONS)


async def _engine(monkeypatch, tmp_path, now, source="Auto-arm: Trend quality", **row_set):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/s.db")
    monkeypatch.setenv("TRADING_MODE", "PAPER")
    import database
    from models import BotConfig
    from strategy_engine import StrategyEngine
    from tests.test_sma_atr_terminal import _FakeBroker, _instant

    database.reset_engine()
    database.init_db()
    eng = StrategyEngine(broker=_FakeBroker())
    eng._sleep = _instant
    monkeypatch.setattr("strategy_engine.market_is_open", lambda now=None: True)
    monkeypatch.setattr("strategy_engine._ist_now", lambda: now)
    with database.session_factory()() as db:
        row = db.get(BotConfig, 1)
        row.trade_symbols = "ACME"
        row.trade_sources = json.dumps({"ACME": source})
        row.sma_fast, row.sma_slow = 3, 6
        # The owner's set-up: only the three-SMA stack opens trades, so the stock never traded on its own.
        row.stack_entry, row.stack_third, row.stack_min_gap, row.stack_only = True, 12, 0.0, True
        row.arm_entry = True
        for k, v in row_set.items():
            setattr(row, k, v)
        db.commit()
    eng.status = "RUNNING"
    return eng, database


def _put(eng, closes):
    frame = _frame(closes)
    eng._frames["ACME"] = frame
    eng._tapes["ACME"] = frame
    eng._ltps["ACME"] = float(frame["close"].iloc[-1])
    return frame


@pytest.mark.asyncio
async def test_a_trend_quality_arm_enters_at_once_past_the_stack_wait(monkeypatch, tmp_path):
    now = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)
    eng, database = await _engine(monkeypatch, tmp_path, now)
    cfg = eng.load_config()
    frame = _put(eng, FLAT_THEN_RISE)
    await eng._stack_entry_pass("ACME", frame, cfg, now)
    assert "ACME" not in eng.positions  # the stack's own rule still waits
    await eng._arm_entry_pass("ACME", frame, cfg, now)
    assert eng.positions["ACME"].direction == "LONG", eng._signals["ACME"]
    from models import TradeLog

    with database.session_factory()() as db:
        assert db.query(TradeLog).one().entry_reason == arm_entry.ENTRY_REASON
    # Once a day: after that trade closes, the arm does not enter again.
    eng.positions.pop("ACME")
    frame = _put(eng, FLAT_THEN_RISE + [FLAT_THEN_RISE[-1] + 0.05])
    await eng._arm_entry_pass("ACME", frame, cfg, now + dt.timedelta(minutes=1))
    assert "ACME" not in eng.positions
    database.reset_engine()


@pytest.mark.asyncio
async def test_entry_checks_still_apply_and_are_asked_again(monkeypatch, tmp_path):
    now = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)
    eng, database = await _engine(monkeypatch, tmp_path, now)
    cfg = eng.load_config()
    frame = _put(eng, FLAT_THEN_RISE)
    calls = []

    async def refuse(sig, enriched, cfg, now, alert=True, why=None, **kw):
        calls.append((sig, why))
        return "ACME BULLISH ignored — VWAP: close under VWAP"

    monkeypatch.setattr(eng, "apply_signal", refuse)
    await eng._arm_entry_pass("ACME", frame, cfg, now)
    assert calls == [("BULLISH", arm_entry.ENTRY_REASON)] and "asked again" in eng._signals["ACME"]
    await eng._arm_entry_pass("ACME", frame, cfg, now)  # same closed candle: not asked twice
    assert len(calls) == 1
    frame = _put(eng, FLAT_THEN_RISE + [FLAT_THEN_RISE[-1] + 0.05])
    await eng._arm_entry_pass("ACME", frame, cfg, now + dt.timedelta(minutes=5))
    assert len(calls) == 2
    # Past the wait: not asked any more.
    frame = _put(eng, FLAT_THEN_RISE + [FLAT_THEN_RISE[-1] + 0.1] * 2)
    await eng._arm_entry_pass("ACME", frame, cfg, now + dt.timedelta(minutes=31))
    assert len(calls) == 2
    database.reset_engine()


@pytest.mark.asyncio
async def test_only_trend_quality_arms_and_only_when_on(monkeypatch, tmp_path):
    now = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)
    eng, database = await _engine(monkeypatch, tmp_path, now, source="Manual")
    frame = _put(eng, FLAT_THEN_RISE)
    await eng._arm_entry_pass("ACME", frame, eng.load_config(), now)
    assert "ACME" not in eng.positions
    database.reset_engine()
    (tmp_path / "off").mkdir()
    eng, database = await _engine(monkeypatch, tmp_path / "off", now, arm_entry=False)
    frame = _put(eng, FLAT_THEN_RISE)
    await eng._arm_entry_pass("ACME", frame, eng.load_config(), now)
    assert "ACME" not in eng.positions
    database.reset_engine()


def test_api_saves_the_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app
    from strategy_engine import STOCK_FIELDS

    assert {"arm_entry", "arm_entry_wait_min"} <= set(STOCK_FIELDS)
    with TestClient(app) as client:
        first = client.get("/api/config").json()
        assert first["arm_entry"] is False and first["arm_entry_wait_min"] == 30
        body = client.put("/api/config", json={"arm_entry": True, "arm_entry_wait_min": 0}).json()
        assert body["arm_entry"] is True and body["arm_entry_wait_min"] == 0
        assert client.put("/api/config", json={"arm_entry_wait_min": 999}).status_code == 422
    database.reset_engine()
