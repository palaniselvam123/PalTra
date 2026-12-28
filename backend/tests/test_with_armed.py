"""Scalp-page backtests can trade the bot's own armed stocks next to the picked ones (owner's request)."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
from types import SimpleNamespace

import pandas as pd
import pytest

import auto_arm
import replay
from groww_client import IST
from one_sided_picks import OneSidedRule

DAYS = (dt.date(2026, 9, 25), dt.date(2026, 9, 28), dt.date(2026, 9, 29))


def _tape() -> pd.DataFrame:
    rows = []
    for day in DAYS:
        start = int(dt.datetime.combine(day, dt.time(9, 15), tzinfo=IST).timestamp())
        for i in range(166):
            p = 1000.0 + 3.0 * ((i // 12) % 2)  # crosses all day
            rows.append({"ts": start + i * 60, "open": p, "high": p + 0.5, "low": p - 0.5, "close": p, "volume": 1000 * (i + 1)})
    return pd.DataFrame(rows)


async def _play(monkeypatch, tmp_path, rule, names, armed, end=DAYS[1]):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    import database

    database.reset_engine()
    database.init_db()

    from models import BotConfig

    with database.session_factory()() as s:
        row = s.get(BotConfig, 1) or BotConfig(id=1)
        row.qty = 1  # small, so the day's loss limit never halts the replay
        s.add(row)
        s.commit()

    async def fetch(broker, symbol, start, end):  # noqa: ARG001
        return _tape()

    for name, value in (("fetch_frame", fetch), ("SESSION_END", dt.time(12, 0)), ("STEP_SECONDS", 60),
                        ("CPU_SHARE", 1000.0), ("LOOP_SECONDS", 0.01), ("FETCH_GAP_SEC", 0.0)):
        monkeypatch.setattr(replay, name, value)
    session = replay.ReplaySession()
    await session.begin(object(), names, DAYS[1], rule.pick_time, 1_000_000, end_day=end,
                        settings={"qty": 1, **({"armed_too": armed} if armed else {})}, rule=rule)
    for _ in range(1200):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    with database.session_factory()() as s:
        from models import ReplayRun, TradeLog

        run = s.get(ReplayRun, session.run_id)
        trades = [(t.symbol, t.entry_time, t.qty, t.entry_reason, t.direction)
                  for t in s.query(TradeLog).filter(TradeLog.run_id == run.id).order_by(TradeLog.entry_time)]
        return session, json.loads(run.settings), (run.symbols or "").split(","), trades


def _hits(*rows):
    return {DAYS[1].isoformat(): list(rows)}


@pytest.mark.asyncio
async def test_armed_stocks_trade_from_the_open_and_picks_from_their_minute(monkeypatch, tmp_path):
    rule = auto_arm.AutoArmRule(
        source="ACTIVE", first=dt.time(9, 30), last=dt.time(11, 0), minutes=1, max_day=1,
        # MINE is armed already: it takes no place, so AAA gets the day's only one. DDD is never picked.
        active_hits=_hits(("10:30", "MINE", "BUY", 95.0), ("10:30", "AAA", "BUY", 80.0), ("10:31", "DDD", "BUY", 80.0)))
    session, settings, symbols, trades = await _play(
        monkeypatch, tmp_path, rule, ["AAA", "DDD", "MINE"], {"MINE": "Manual", "OWN": ""}, end=DAYS[2])
    first, second = DAYS[1], DAYS[2]
    assert {t[0] for t in trades} == {"MINE", "OWN", "AAA"}
    at = {n: min(t[1] for t in trades if t[0] == n and t[1].date() == first).time() for n in ("MINE", "OWN", "AAA")}
    assert at["MINE"] < dt.time(10, 0) and at["OWN"] < dt.time(10, 0) and at["AAA"] >= dt.time(10, 30)
    # A day without picks still trades the bot's own stocks.
    assert {t[0] for t in trades if t[1].date() == second} == {"MINE", "OWN"}
    assert symbols == ["MINE", "OWN", "AAA"]
    # The rule never picks from the armed stocks that are not on its own list.
    assert settings["scalp_pick"]["universe_symbols"] == ["AAA", "DDD", "MINE"] and settings["scalp_pick"]["universe"] == 3
    assert [p["symbol"] for p in session.picks[first.isoformat()]] == ["AAA"]


@pytest.mark.asyncio
async def test_without_it_only_the_picks_trade(monkeypatch, tmp_path):
    rule = auto_arm.AutoArmRule(source="ACTIVE", first=dt.time(9, 30), last=dt.time(11, 0), minutes=1,
                                active_hits=_hits(("10:30", "AAA", "BUY", 80.0)))
    _, settings, symbols, trades = await _play(monkeypatch, tmp_path, rule, ["AAA", "OWN"], None)
    assert {t[0] for t in trades} == {"AAA"} and symbols == ["AAA"] and "armed_too" not in settings


@pytest.mark.asyncio
async def test_a_typed_quantity_and_enter_at_once_stay_with_the_picks(monkeypatch, tmp_path):
    picks = [{"symbol": "MINE", "at": "10:00", "side": "LONG"}, {"symbol": "AAA", "at": "11:00", "side": "SHORT"}]
    rule = OneSidedRule(pick_time=dt.time(9, 30), last=dt.time(11, 30), qty=7, enter="WITH",
                        chosen={DAYS[1].isoformat(): picks})
    _, _, _, trades = await _play(monkeypatch, tmp_path, rule, ["AAA", "MINE"], {"MINE": "", "OWN": ""})
    assert {t[2] for t in trades if t[0] == "OWN"} == {1}
    assert {t[2] for t in trades if t[0] in ("MINE", "AAA")} == {7}
    # A pick that was armed already is not entered on its one-sided read before that read was made.
    once = [t for t in trades if (t[3] or "").startswith("ONE_SIDED")]
    assert all(t[1].time() >= dt.time(10, 0) for t in once if t[0] == "MINE")
    assert [t for t in once if t[0] == "AAA" and dt.time(11, 0) <= t[1].time() <= dt.time(11, 2)]
    assert min(t[1] for t in trades if t[0] == "MINE").time() < dt.time(10, 0)


def test_the_list_is_the_bots_own_at_the_start():
    cfg = SimpleNamespace(trade_symbols="BOSCHLTD,TCS", trade_sources='{"TCS": "Auto-arm: Most active", "GONE": "x"}')
    assert replay.armed_part(cfg, True) == {"armed_too": {"BOSCHLTD": "", "TCS": "Auto-arm: Most active"}}
    assert replay.armed_part(cfg, False) == {}
    assert replay.armed_part(SimpleNamespace(trade_symbols="", trade_sources=""), True) == {}


def test_every_scalp_start_has_the_choice_and_it_is_off_unless_sent():
    import main

    for name in ("TrendPickStart", "AutoArmStart", "SavedScanStart", "CrossPickStart", "OneSidedPickStart",
                 "ActivePickStart", "TrendCompareStart", "ScalpPickStart"):
        assert getattr(main, name).model_fields["with_armed"].default is False, name


@pytest.mark.asyncio
async def test_carry_on_plays_the_same_armed_stocks(monkeypatch, tmp_path):
    rule = auto_arm.AutoArmRule(source="ACTIVE", first=dt.time(9, 30), last=dt.time(11, 0), minutes=1,
                                active_hits=_hits(("10:30", "AAA", "BUY", 80.0)))
    session, settings, _, _ = await _play(monkeypatch, tmp_path, rule, ["AAA"], {"OWN": "Manual"})
    assert settings["scalp_pick"]["universe_symbols"] == ["AAA"]  # what a resume picks from: not the armed one
    await session.resume(object(), session.run_id, 1_000_000, extend_to=DAYS[2])
    for _ in range(1200):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    import database
    from models import TradeLog

    with database.session_factory()() as s:
        rows = s.query(TradeLog).filter(TradeLog.run_id == session.run_id).all()
        assert {t.symbol for t in rows if t.entry_time.date() == DAYS[2]} == {"OWN"}
