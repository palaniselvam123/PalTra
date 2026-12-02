"""Auto-arm only stocks the bot would trade at once (arm_strong_ready; StrategyEngine.ready_refusal)."""
from __future__ import annotations

import datetime as dt

import pytest

import auto_arm
import scalp_alerts
from groww_client import IST
from tests.test_arm_entry import FLAT_THEN_RISE
from tests.test_auto_arm import _hooks, _strong
from tests.test_stack_entry import RISE, _frame

DAY = dt.date(2026, 9, 29)
NOW = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    monkeypatch.setenv("SCALP_ALERTS_FILE", str(tmp_path / "alerts.json"))
    for book in (*auto_arm._DONE.values(), *auto_arm._DONE_LIVE.values(), *auto_arm._SEEN.values()):
        book.clear()
    auto_arm.recent.clear()
    auto_arm.waiting.clear()


def test_off_by_default_and_the_short_lived_default_on_is_undone_once():
    assert scalp_alerts.clean({}).arm_strong_ready is False
    assert scalp_alerts.clean({"defaults_v": 3, "arm_strong_ready": True}).arm_strong_ready is False
    # A choice saved after the change is kept.
    assert scalp_alerts.clean({"defaults_v": 4, "arm_strong_ready": True}).arm_strong_ready is True


@pytest.mark.asyncio
async def test_a_strong_stock_is_armed_only_once_the_bot_would_trade_it():
    scalp_alerts.save({"arm_strong_on": True, "arm_strong_bot": 1, "strong_min_checks": 6, "arm_strong_stack": False,
                       "arm_strong_ready": True})
    bots, arm, calls = _hooks()
    answers = {"UP": "three-SMA entry not ready: widening 0 of 2", "OK": None}
    asked: list[tuple] = []

    async def ready(bot, symbol, side):
        asked.append((bot, symbol, side))
        return answers[symbol]

    rows = [_strong("UP"), _strong("OK")]
    rec = await auto_arm.after_scan("strong", {"rows": rows}, bots=bots, arm=arm, now=NOW, check_market=False,
                                    ready=ready)
    assert rec["armed"] == ["OK"] and [c[1] for c in calls] == ["OK"]
    assert ("UP" in auto_arm.waiting) and "widening" in auto_arm.waiting["UP"]["why"]
    # Next pass: UP is asked again (it was not used up for the day) and armed once the bot would trade it.
    answers["UP"] = None
    rec = await auto_arm.after_scan("strong", {"rows": rows}, bots=bots, arm=arm, now=NOW, check_market=False,
                                    ready=ready)
    assert rec["armed"] == ["UP"] and "UP" not in auto_arm.waiting
    assert [a[1] for a in asked] == ["UP", "OK", "UP"]
    # Switched off: armed without asking.
    scalp_alerts.save({"arm_strong_ready": False})
    rows2 = [_strong("NEW")]
    rec = await auto_arm.after_scan("strong", {"rows": rows2}, bots=bots, arm=arm, now=NOW, check_market=False,
                                    ready=ready)
    assert rec["armed"] == ["NEW"] and asked[-1][1] == "UP"
    auto_arm.waiting["LATER"] = {"at": "x", "side": "UP", "why": "VWAP"}
    assert auto_arm.view()["waiting"] == [{"symbol": "LATER", "at": "x", "side": "UP", "why": "VWAP"}]


async def _engine(monkeypatch, tmp_path, **row_set):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/s.db")
    monkeypatch.setenv("TRADING_MODE", "PAPER")
    import database
    from models import BotConfig
    from strategy_engine import StrategyEngine
    from tests.test_sma_atr_terminal import _FakeBroker

    database.reset_engine()
    database.init_db()
    eng = StrategyEngine(broker=_FakeBroker())
    monkeypatch.setattr("strategy_engine.market_is_open", lambda now=None: True)
    monkeypatch.setattr(eng, "_now", lambda: NOW)
    with database.session_factory()() as db:
        row = db.get(BotConfig, 1)
        row.sma_fast, row.sma_slow = 3, 6
        row.stack_entry, row.stack_third, row.stack_min_gap, row.stack_only = True, 12, 0.0, True
        for k, v in row_set.items():
            setattr(row, k, v)
        db.commit()
    return eng, database


def _quote(eng, monkeypatch, closes):
    frame = _frame(closes)

    async def refresh(symbol):
        return float(frame["close"].iloc[-1]), frame, "TEST"

    eng.broker.refresh = refresh


@pytest.mark.asyncio
async def test_the_bot_says_why_not_and_yes_once_its_signal_and_checks_agree(monkeypatch, tmp_path):
    eng, database = await _engine(monkeypatch, tmp_path)
    _quote(eng, monkeypatch, FLAT_THEN_RISE)  # stacked up, gaps not widening
    assert "three-SMA entry not ready" in await eng.ready_refusal("ACME", "UP")
    _quote(eng, monkeypatch, RISE)  # stacked up and widening
    assert await eng.ready_refusal("ACME", "UP") is None
    assert "point up" in await eng.ready_refusal("ACME", "DOWN")
    # An entry check the bot has ticked still decides.
    calls = []

    def refuse(*a, **k):
        calls.append(a)
        return "VWAP: close under VWAP"

    monkeypatch.setattr("strategy_engine._entry_block", refuse)
    assert await eng.ready_refusal("ACME", "UP") == "VWAP: close under VWAP" and calls
    database.reset_engine()


@pytest.mark.asyncio
async def test_without_the_stack_entry_the_smas_must_point_the_trends_way(monkeypatch, tmp_path):
    eng, database = await _engine(monkeypatch, tmp_path, stack_entry=False, stack_only=False)
    _quote(eng, monkeypatch, FLAT_THEN_RISE)
    assert await eng.ready_refusal("ACME", "UP") is None
    assert "against the trend" in await eng.ready_refusal("ACME", "DOWN")
    monkeypatch.setattr(eng, "_now", lambda: dt.datetime.combine(DAY, dt.time(15, 10), tzinfo=IST))
    assert "cut-off" in await eng.ready_refusal("ACME", "UP")
    database.reset_engine()


@pytest.mark.asyncio
async def test_replay_gate_arms_in_the_order_they_become_ready_up_to_the_days_limit(monkeypatch, tmp_path):
    import replay as replay_mod

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/g.db")
    import database

    database.reset_engine()
    database.init_db()
    t0 = int(NOW.timestamp())
    gate = {"AAA": {"start": t0, "side": "LONG", "check": True},
            "BBB": {"start": t0, "side": "LONG", "check": True},
            "CCC": {"start": t0, "side": "LONG", "check": True}}
    eng = replay_mod.ReplayEngine.__new__(replay_mod.ReplayEngine)
    eng.ready_gate, eng.ready_max, eng.ready_every = gate, 2, 5
    eng._ready_in, eng._ready_slot, eng.ready_why, eng._signals, eng.bot_id = {}, {}, {}, {}, 1
    eng.ready_info, eng.replay_symbols, eng._cfg_cache = {}, [], None
    noted = []
    eng.on_ready = lambda name, at: noted.append((name, at))
    ready_now = {"AAA": "not yet", "BBB": None, "CCC": "not yet"}
    asked = []

    async def ready_refusal(name, side):
        asked.append(name)
        return ready_now[name]

    eng.ready_refusal = ready_refusal
    await eng._ready_pass(NOW)
    assert set(eng._ready_in) == {"BBB"} and eng.ready_why["AAA"] == "not yet"
    await eng._ready_pass(NOW + dt.timedelta(minutes=1))  # same 5-minute slot: not asked again
    assert asked.count("AAA") == 1
    ready_now.update(AAA=None, CCC=None)
    await eng._ready_pass(NOW + dt.timedelta(minutes=5))
    assert set(eng._ready_in) == {"BBB", "AAA"}, "the day's limit of 2 stops CCC"
    assert [n for n, _ in noted] == ["BBB", "AAA"] and noted[1][1] == "11:05"
    database.reset_engine()


def test_rule_round_trips_and_picks_are_not_capped_with_the_gate():
    import scalp_picks

    rule = auto_arm.AutoArmRule(source="TREND", ready_strong=True, max_day=1)
    back = scalp_picks.rule_from_dict(rule.as_dict(), 9, 21)
    assert back.ready_strong is True
    picks = [{"symbol": "A", "at": "10:00", "side": "LONG", "ready_check": True},
             {"symbol": "B", "at": "10:05", "side": "SHORT"}]
    gate = auto_arm.ready_gate(DAY, picks, rule)
    assert gate["A"]["check"] is True and gate["B"]["check"] is False and gate["B"]["side"] == "SHORT"
    assert auto_arm.ready_gate(DAY, picks, auto_arm.AutoArmRule()) is None
