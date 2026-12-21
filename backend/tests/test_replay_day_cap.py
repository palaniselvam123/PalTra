"""Backtests follow the bot's "Max trades / day" (replay.day_cap_part): each replayed day stops at it; 0 = not used."""
import asyncio
import datetime as dt
from collections import Counter
from types import SimpleNamespace

import pandas as pd
import pytest

import replay as replay_mod
from replay import REPLAY_TRADE_CAP, ReplayEngine, ReplayFeed, ReplaySession, day_cap_part
from tests.test_replay import DAY, IST, _frames, _wave_day, db  # noqa: F401 - db is a fixture

MON, TUE, WARM = dt.date(2026, 9, 28), dt.date(2026, 9, 29), dt.date(2026, 9, 25)


def test_the_run_keeps_the_bots_number_or_zero():
    cfg = SimpleNamespace(max_trades_per_day=4)
    assert day_cap_part(cfg, True) == {"day_trade_cap": 4}
    assert day_cap_part(cfg, False) == {"day_trade_cap": 0}


async def _trades(monkeypatch, cap, rows_too=False):
    from database import session_factory
    from models import TradeLog

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        return pd.concat([_wave_day(d) for d in (WARM, MON, TUE)]).reset_index(drop=True)

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(11, 30))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)
    settings = {"qty": 10, "stop_type": "ATR", **({} if cap is None else {"day_trade_cap": cap})}
    session = ReplaySession()
    await session.begin(object(), ["TCS", "INFY"], MON, dt.time(9, 15), 1_000_000, end_day=TUE, settings=settings)
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    assert session.info()["days_total"] == 2
    with session_factory()() as s:
        rows = s.query(TradeLog).filter(TradeLog.run_id == session.run_id).all()
        assert all(t.exit_time is not None for t in rows)  # nothing left open once the day stopped at the cap
        if rows_too:
            return [(t.date, t.symbol, t.direction, str(t.entry_time), str(t.exit_time), t.exit_reason, t.gross_pnl) for t in rows]
        return Counter(t.date for t in rows)


@pytest.mark.asyncio
async def test_each_replayed_day_stops_at_the_cap(db, monkeypatch):  # noqa: F811
    free = await _trades(monkeypatch, None)  # a run saved before the setting: no cap
    off = await _trades(monkeypatch, 0)
    assert off == free and all(n > 2 for n in free.values()) and len(free) == 2
    capped = await _trades(monkeypatch, 2)
    assert dict(capped) == {MON.isoformat(): 2, TUE.isoformat(): 2}  # counted again from 0 on the second day


@pytest.mark.asyncio
async def test_raising_the_bots_number_does_not_change_a_running_replay(db):  # noqa: F811
    clock = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)
    eng = ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"], day_trade_cap=2)
    assert eng.load_config().max_trades_per_day == 2 and eng.snapshot()["max_trades"] == 2
    eng.trades_today, eng.status, eng.halt_reason = 2, "HALTED", "max_trades_per_day (2) reached"
    assert eng.release_trade_cap(50) is False and eng.status == "HALTED"
    assert ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"]).load_config().max_trades_per_day == REPLAY_TRADE_CAP


def test_compare_shows_the_cap_but_not_against_a_live_book():
    from backtest_compare import setting_differences

    runs = [{"id": 1, "settings": {}}, {"id": 2, "settings": {"day_trade_cap": 4}}]
    diff = {d["key"]: d["values"] for d in setting_differences(runs)[0]}
    assert diff["day_trade_cap"] == {1: 0, 2: 4}
    runs[0]["id"] = -202612210111
    assert "day_trade_cap" not in {d["key"] for d in setting_differences(runs)[0]}


def test_every_start_carries_the_choice():
    import main

    for model in ("ReplayStart", "TrendPickStart", "AutoArmStart", "SavedScanStart", "ActivePickStart", "TrendCompareStart"):
        assert getattr(main, model).model_fields["day_cap"].default is True, model


def test_starting_a_replay_saves_the_number_on_the_run(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/cap.db")
    monkeypatch.setenv("TRADING_MODE", "PAPER")
    from config import get_settings

    get_settings.cache_clear()
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main
    from models import BotConfig

    with database.session_factory()() as s:
        s.get(BotConfig, 1).trade_symbols, s.get(BotConfig, 1).max_trades_per_day = "TCS", 4
        s.commit()
    seen = []

    async def fake_begin(*_a, settings=None, **_k):
        seen.append(settings["day_trade_cap"])

    monkeypatch.setattr(main.engine.broker, "token", "test-token")
    monkeypatch.setattr(main.replay, "begin", fake_begin)
    with TestClient(main.app) as client:
        day = {"date": "2026-09-29"}
        picks = {**day, "universe": ["TCS"], "bot": 1}
        for path, body in (("start", day), ("trend-picks", picks), ("active-picks", picks),
                           ("auto-arm", {**picks, "source": "TREND"})):
            for extra in ({}, {"day_cap": False}):
                res = client.post(f"/api/replay/{path}", json={**body, **extra})
                assert res.status_code == 200, (path, res.text)
    assert seen == [4, 0] * 4
    database.reset_engine()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_trades_open_at_the_cap_close_exactly_as_without_it(db, monkeypatch):  # noqa: F811
    """The limit refuses new trades only: the day's first N trades exit at the same minute, for the same reason."""
    free = await _trades(monkeypatch, 0, rows_too=True)
    for cap in (1, 2, 3):
        capped = await _trades(monkeypatch, cap, rows_too=True)
        for day in {r[0] for r in free}:
            first = [r for r in free if r[0] == day][:cap]
            assert [r for r in capped if r[0] == day] == first, (cap, day)
    assert any(r[5] == "MA_CROSS" for r in free)  # a signal exit, not only stops


def _open(engine, name, entry=100.0):
    from strategy_engine import OpenPosition

    engine._focus = name
    engine._ltps[name] = entry
    engine.position = OpenPosition(
        direction="LONG", qty=1, entry_price=entry, ma_cross_price=entry, atr_at_entry=1.0, sl_trigger=entry - 2,
        sl_order_id="", entry_order_id="E1", entry_time=dt.datetime(2026, 9, 29, 10, 0, tzinfo=IST), trade_id=0, mode="REPLAY",
    )


def _engine(cap):
    clock = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)
    eng = ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"], day_trade_cap=cap)
    eng.load_config()
    eng.status = "RUNNING"
    return eng


def test_the_bot_halts_only_once_flat(db):  # noqa: F811
    eng = _engine(2)
    sent = []
    eng._alert = lambda text, **_k: sent.append(text)
    eng.trades_today = 2
    _open(eng, "TCS")
    for _ in range(3):  # asked again on every candle, told once
        eng._cap_the_day("max_trades_per_day (2) reached")
    cfg = eng.load_config()
    assert eng.status == "RUNNING" and len(sent) == 1 and "TCS" in sent[0]
    assert eng._cap_still_waits(cfg) is True and eng.status == "RUNNING"
    assert eng.snapshot()["cap_wait"] is True
    eng.positions.clear()
    assert eng._cap_still_waits(cfg) is False
    assert (eng.status, eng.halt_reason) == ("HALTED", "max_trades_per_day (2) reached")
    assert eng.snapshot()["cap_wait"] is False


def test_a_reset_count_lets_it_trade_on(db):  # noqa: F811
    eng = _engine(2)
    eng.trades_today = 2
    _open(eng, "TCS")
    eng._cap_the_day("max_trades_per_day (2) reached")
    eng.trades_today = 0
    eng.positions.clear()
    assert eng._cap_still_waits(eng.load_config()) is True and eng.status == "RUNNING" and not eng._cap_wait


def test_a_stock_played_as_another_bot_is_past_this_bots_cap(db):  # noqa: F811
    eng = _engine(2)
    cfg = eng.load_config()
    for held, cap in ((False, 2), (True, REPLAY_TRADE_CAP)):
        if held:
            eng._on_bot["TCS"] = 2
        assert eng._day_cap(SimpleNamespace(symbol="TCS", max_trades_per_day=cfg.max_trades_per_day)) == cap
    assert eng._day_cap(SimpleNamespace(symbol="INFY", max_trades_per_day=2)) == 2
