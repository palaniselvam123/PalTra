"""The Bot-ready scan on past days (auto_arm.READY): the bot's own readiness arms each stock in a backtest."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pandas as pd
import pytest

import auto_arm
from tests.test_gap_mode import _day

IST = auto_arm.IST
DAYS = (dt.date(2026, 9, 25), dt.date(2026, 9, 28))


def _frames():
    wave = lambda i, p: 1000.0 + 3.0 * ((i // 12) % 2)  # noqa: E731
    flat = lambda i, p: 1000.0 + (0.02 if i % 2 else -0.02)  # noqa: E731
    return pd.DataFrame(_day(DAYS[0], flat) + _day(DAYS[1], wave))


def test_every_stock_with_candles_is_a_candidate_and_the_gate_leaves_the_side_to_the_bot():
    frame = _frames()
    old = frame[frame["ts"] < int(dt.datetime.combine(DAYS[1], dt.time(0, 0), tzinfo=IST).timestamp())]
    rule = auto_arm.AutoArmRule(source=auto_arm.READY, first=dt.time(9, 45), last=dt.time(14, 0), max_day=2)
    picks = auto_arm.picks_for_day({"BBB": frame, "AAA": frame, "OLD": old}, DAYS[1], rule)
    assert [p["symbol"] for p in picks] == ["AAA", "BBB"], "no candles that day = not asked"
    assert all(p["at"] == "09:45" and p["ready_check"] and p["side"] is None for p in picks)
    gate = auto_arm.ready_gate(DAYS[1], picks, rule)
    assert set(gate) == {"AAA", "BBB"} and gate["AAA"]["side"] is None and gate["AAA"]["check"]
    one = auto_arm.AutoArmRule(source=auto_arm.READY, side="DOWN")
    assert auto_arm.picks_for_day({"AAA": frame}, DAYS[1], one)[0]["side"] == "SHORT"
    assert rule.as_dict()["source"] == "READY"
    import run_source

    assert run_source.describe({"scalp_pick": rule.as_dict()})["label"] == "Bot-ready scan"


@pytest.mark.asyncio
async def test_a_backtest_arms_each_stock_when_the_bot_would_trade_it_up_to_the_days_limit(monkeypatch, tmp_path):
    import replay as replay_mod
    from database import session_factory
    from models import ReplayRun, TradeLog
    from replay import ReplaySession

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    import database

    database.reset_engine()
    database.init_db()

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        return _frames()

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(12, 0))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)

    rule = auto_arm.AutoArmRule(source=auto_arm.READY, first=dt.time(9, 30), last=dt.time(11, 0), every_min=5,
                                max_day=2)
    names = ["CCC", "AAA", "BBB"]
    session = ReplaySession()
    await session.begin(object(), names, DAYS[1], dt.time(9, 30), 1_000_000, end_day=DAYS[1],
                        settings={"qty": 10}, rule=rule)
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    picks = session.info()["picks"][DAYS[1].isoformat()]
    # A default bot (no entry checks) would trade each as soon as its SMAs point a way: the first two fill the day.
    assert [p["symbol"] for p in picks] == ["AAA", "BBB"]
    assert all(p["source"] == "Bot-ready scan" and p["side"] in ("LONG", "SHORT") and "would trade it" in p["why"]
               for p in picks)
    with session_factory()() as s:
        run = s.get(ReplayRun, session.run_id)
        saved = json.loads(run.settings)["scalp_pick"]
        trades = s.query(TradeLog).filter(TradeLog.run_id == run.id).all()
    assert saved["source"] == "READY"
    left = saved["not_ready"][DAYS[1].isoformat()]
    assert [d["symbol"] for d in left] == ["CCC"] and "limit" in left[0]["why"]
    assert trades and {t.symbol for t in trades} <= {"AAA", "BBB"}
    database.reset_engine()


def test_api_takes_the_ready_source_and_needs_stocks(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("SCALP_ALERTS_FILE", str(tmp_path / "alerts.json"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app

    with TestClient(app) as client:
        bad = client.post("/api/replay/auto-arm", json={"date": "2026-11-02", "source": "READY"})
        assert bad.status_code == 400 and "stocks" in bad.json()["detail"]
    database.reset_engine()


@pytest.mark.asyncio
async def test_enter_when_armed_orders_each_stock_the_minute_the_gate_arms_it(monkeypatch, tmp_path):
    import replay as replay_mod
    from database import session_factory
    from models import ReplayRun, TradeLog
    from replay import ReplaySession

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/e.db")
    import database

    database.reset_engine()
    database.init_db()

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        return _frames()

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(12, 0))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)

    rule = auto_arm.AutoArmRule(source=auto_arm.READY, first=dt.time(9, 30), last=dt.time(11, 0), every_min=5,
                                max_day=2, ready_enter=True)
    session = ReplaySession()
    await session.begin(object(), ["AAA", "BBB"], DAYS[1], dt.time(9, 30), 1_000_000, end_day=DAYS[1],
                        settings={"qty": 10}, rule=rule)
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    picks = {p["symbol"]: p for p in session.info()["picks"][DAYS[1].isoformat()]}
    with session_factory()() as s:
        run = s.get(ReplayRun, session.run_id)
        saved = json.loads(run.settings)["scalp_pick"]
        trades = s.query(TradeLog).filter(TradeLog.run_id == run.id).order_by(TradeLog.id).all()
    assert saved["ready_enter"] is True and saved["ready_cross"] == 0
    first = {}
    for t in trades:
        first.setdefault(t.symbol, t)
    assert set(first) == {"AAA", "BBB"}
    for symbol, t in first.items():
        # Entered on the armed minute, on the side the bot's own reading gave.
        assert t.entry_reason == "BOT_READY", (symbol, t.entry_reason)
        at = dt.datetime.combine(DAYS[1], dt.time.fromisoformat(picks[symbol]["at"]), tzinfo=IST)
        assert 0 <= (t.entry_time.replace(tzinfo=t.entry_time.tzinfo or IST) - at).total_seconds() <= 60
        assert t.direction == picks[symbol]["side"]
    database.reset_engine()
