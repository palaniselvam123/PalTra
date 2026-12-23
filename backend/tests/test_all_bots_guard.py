"""All-bots day target / stop loss (all_bots_guard.py). PAPER only: fake engines and the API."""
from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from tests.test_gap_mode import db  # noqa: F401  (db is a fixture)

import all_bots_guard as guard


class FakeEngine:
    def __init__(self, bot_id: int, closed: float, opened: float = 0.0):
        self.bot_id = bot_id
        self.closed = closed
        self.positions = {"SBIN": object()} if opened else {}
        self.opened = opened
        self.status = "RUNNING"
        self.halt_reason = ""
        self.killed: list[str] = []

    def load_config(self):
        return type("C", (), {"trading_mode": "PAPER"})()

    def _kpis(self, mode):  # noqa: ARG002
        return {"actual_gross": self.closed}

    def _open_pnl(self, name):  # noqa: ARG002
        return {"gross": self.opened, "net": self.opened}

    async def kill(self, reason: str) -> None:
        self.killed.append(reason)
        self.status, self.halt_reason, self.positions = "HALTED", reason, {}


def test_limits_and_verdict():
    cfg = type("C", (), {"all_bots_target": 5000, "all_bots_stop": "2000"})()
    assert guard.limits(cfg) == (5000.0, 2000.0)
    assert guard.limits(type("C", (), {"all_bots_target": -1, "all_bots_stop": None})()) == (0.0, 0.0)
    assert guard.verdict(5000, 5000, 2000) == "target"
    assert guard.verdict(-2000, 5000, 2000) == "stop"
    assert guard.verdict(4999, 5000, 2000) is None and guard.verdict(-1999, 5000, 2000) is None
    assert guard.verdict(1e6, 0, 0) is None  # both off


def test_total_adds_closed_and_open_of_every_bot():
    bots = [FakeEngine(1, 1200), FakeEngine(2, -300, opened=450.5), FakeEngine(3, 0), FakeEngine(4, 100)]
    assert guard.total(bots) == 1450.5


@pytest.mark.asyncio
async def test_hitting_the_target_panics_every_bot_once():
    bots = [FakeEngine(1, 3000), FakeEngine(2, 1500, opened=600), FakeEngine(3, 0), FakeEngine(4, -50)]
    cfg = type("C", (), {"all_bots_target": 5000, "all_bots_stop": 2000})()
    task = asyncio.create_task(guard.run(lambda: bots, lambda: cfg, lambda: True, poll=0.01))
    await asyncio.sleep(0.1)
    task.cancel()
    assert all(len(b.killed) == 1 for b in bots)  # every bot, flat or not, and only once
    assert bots[0].halt_reason.startswith(guard.HALT_PREFIX) and "target" in bots[0].halt_reason
    assert all(guard.is_guard_halt(b) for b in bots)


@pytest.mark.asyncio
async def test_stop_loss_and_closed_market_and_off():
    cfg = type("C", (), {"all_bots_target": 0, "all_bots_stop": 1000})()
    losing = [FakeEngine(1, -700), FakeEngine(2, -400)]
    closed_market = [FakeEngine(1, -5000)]
    off = [FakeEngine(1, 99999)]
    tasks = [
        asyncio.create_task(guard.run(lambda: losing, lambda: cfg, lambda: True, poll=0.01)),
        asyncio.create_task(guard.run(lambda: closed_market, lambda: cfg, lambda: False, poll=0.01)),
        asyncio.create_task(
            guard.run(lambda: off, lambda: type("C", (), {"all_bots_target": 0, "all_bots_stop": 0})(), lambda: True, poll=0.01)
        ),
    ]
    await asyncio.sleep(0.1)
    for t in tasks:
        t.cancel()
    assert all(b.killed and "stop loss" in b.halt_reason for b in losing)
    assert not closed_market[0].killed  # only while NSE is open
    assert not off[0].killed  # 0 / 0 = off


def test_api_saves_limits_and_start_is_refused_until_they_change(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app, engine
    from models import TradeLog

    with TestClient(app) as client:
        got = client.get("/api/bots/guard").json()
        assert got["target"] == 0 and got["stop"] == 0 and got["hit"] is None
        assert client.put("/api/bots/guard", json={"target": -1, "stop": 0}).status_code == 422
        today = engine._now().date()
        # The engine is shared with earlier test files: read today's book, whatever day one left it on.
        monkeypatch.setattr(engine, "_session_date", today.isoformat())
        with database.session_factory()() as s:
            s.add(TradeLog(date=today.isoformat(), symbol="SBIN", direction="LONG", qty=10, mode="PAPER", bot=1,
                           entry_time=dt.datetime.combine(today, dt.time(10)), entry_price=100.0, ma_cross_price=100.0,
                           atr_at_entry=1.0, sl_trigger_price=98.0, exit_time=dt.datetime.combine(today, dt.time(11)),
                           exit_price=110.0, gross_pnl=100.0, net_pnl=80.0, exit_reason="MA_CROSS"))
            s.commit()
        saved = client.put("/api/bots/guard", json={"target": 50, "stop": 500}).json()
        assert saved["target"] == 50 and saved["total"] == 100.0 and saved["hit"] == "target"
        # As the watcher would: the target is hit, the bot is halted by the guard.
        engine.status, engine.halt_reason = "HALTED", f"{guard.HALT_PREFIX} target hit: test"
        assert client.post("/api/bot/start").status_code == 423  # still hit: stays stopped today
        client.put("/api/bots/guard", json={"target": 1000, "stop": 500})
        assert client.post("/api/bot/start").status_code == 200  # limits raised: may start again
        engine.status = "STOPPED"
    database.reset_engine()


def test_squareoff_time_rules():
    assert guard.parse_time("15:10") == dt.time(15, 10)
    assert guard.parse_time("") is None and guard.parse_time("25:00") is None and guard.parse_time("9:30") is None
    assert guard.parse_time("08:00") is None and guard.parse_time("15:45") is None  # outside the session
    at = dt.time(15, 10)
    day = dt.date(2026, 10, 20)
    assert guard.verdict(0, 0, 0, dt.datetime.combine(day, dt.time(15, 9)), at) is None
    assert guard.verdict(0, 0, 0, dt.datetime.combine(day, dt.time(15, 10)), at) == "time"
    assert guard.verdict(9999, 5000, 0, dt.datetime.combine(day, dt.time(10)), None) == "target"


@pytest.mark.asyncio
async def test_squareoff_time_panics_every_bot_whatever_the_pnl():
    bots = [FakeEngine(1, 50, opened=20), FakeEngine(2, -10)]
    cfg = type("C", (), {"all_bots_target": 0, "all_bots_stop": 0, "all_bots_squareoff": "15:10"})()
    late = lambda: dt.datetime(2026, 10, 20, 15, 10, 30)  # noqa: E731
    early = lambda: dt.datetime(2026, 10, 20, 15, 9, 50)  # noqa: E731
    before = [FakeEngine(1, 50, opened=20)]
    tasks = [
        asyncio.create_task(guard.run(lambda: bots, lambda: cfg, lambda: True, poll=0.01, now_fn=late)),
        asyncio.create_task(guard.run(lambda: before, lambda: cfg, lambda: True, poll=0.01, now_fn=early)),
    ]
    await asyncio.sleep(0.1)
    for t in tasks:
        t.cancel()
    assert all(len(b.killed) == 1 and "square-off time 15:10" in b.halt_reason for b in bots)
    assert not before[0].killed


def test_api_saves_and_checks_the_squareoff_time(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app

    with TestClient(app) as client:
        assert client.get("/api/bots/guard").json()["squareoff"] == ""
        assert client.put("/api/bots/guard", json={"target": 0, "stop": 0, "squareoff": "16:00"}).status_code == 422
        saved = client.put("/api/bots/guard", json={"target": 0, "stop": 0, "squareoff": "15:05"}).json()
        assert saved["squareoff"] == "15:05"
        kept = client.put("/api/bots/guard", json={"target": 100, "stop": 0}).json()  # left out = unchanged
        assert kept["squareoff"] == "15:05" and kept["target"] == 100
        off = client.put("/api/bots/guard", json={"target": 0, "stop": 0, "squareoff": ""}).json()
        assert off["squareoff"] == ""
    database.reset_engine()


async def _replay_day(database, guard_usual=None, **row1):
    """Play a test day the way a backtest does, with the all-bots settings on bot 1's row (`guard_usual`: the automatic
    safety net's usual good day the session would hand this day)."""
    import math

    import pandas as pd

    from models import BotConfig
    from replay import IST, SESSION_END, SESSION_OPEN, ReplayFeed, _to_next_grid
    from sma_research.replayer import ResearchEngine, _trade_rows
    from tests.test_gap_mode import _day, _settings

    with database.session_factory()() as s:
        row = s.get(BotConfig, 1)
        for key, value in row1.items():
            setattr(row, key, value)
        s.commit()
    day = dt.date(2026, 9, 22)
    flat = lambda i, p: 1000.0  # noqa: E731
    wave = lambda i, p: 1000.0 + 3 * math.sin(i * 2 * math.pi / 40)  # noqa: E731
    frame = pd.DataFrame(_day(dt.date(2026, 9, 21), flat) + _day(day, wave))
    feed = ReplayFeed({"SIMG": frame}, dt.datetime.combine(day, SESSION_OPEN, tzinfo=IST))
    eng = ResearchEngine(feed, "SIMG", _settings(database))
    eng.day_guard = True  # the research baseline turns it off; a desk backtest has it on
    eng.guard_usual = guard_usual
    first = eng._min_trade_id
    eng.load_config()
    await eng.tick(feed.clock)
    eng.hold_for_next_cross(["SIMG"])
    eng.status = "RUNNING"
    end = dt.datetime.combine(day, SESSION_END, tzinfo=IST)
    while feed.clock < end:
        feed.clock = min(end, feed.clock + dt.timedelta(seconds=_to_next_grid(feed.clock)))
        await eng.tick(feed.clock)
    return eng, _trade_rows(first)


@pytest.mark.asyncio
async def test_a_backtest_squares_off_at_the_all_bots_time(db):  # noqa: F811
    _, plain = await _replay_day(db)
    assert any(t["entry_time"] >= dt.datetime(2026, 9, 22, 12) for t in plain)  # trades all day without it
    eng, rows = await _replay_day(db, all_bots_squareoff="11:00")
    assert eng.status == "HALTED" and "square-off time 11:00" in eng.halt_reason
    assert rows and all(t["entry_time"] < dt.datetime(2026, 9, 22, 11, 1) for t in rows)
    assert all(t["exit_time"] is not None and t["exit_time"] <= dt.datetime(2026, 9, 22, 11, 1) for t in rows)


@pytest.mark.asyncio
async def test_a_backtest_stops_at_the_all_bots_target(db):  # noqa: F811
    _, plain = await _replay_day(db)
    eng, rows = await _replay_day(db, all_bots_target=1.0)  # the first ₹1 of profit trips it
    assert any(t["gross"] > 1 for t in plain)  # the wave day has winning trades
    assert eng.status == "HALTED" and "target" in eng.halt_reason
    assert len(rows) < len(plain)


@pytest.mark.asyncio
async def test_a_backtest_day_ends_once_the_bot_is_halted_and_flat(monkeypatch, tmp_path):
    """Owner's request: after the day target / stop loss / square-off time, the replay no longer plays empty minutes
    to 15:30; that day finishes and the next one starts."""
    import pandas as pd

    import database
    import replay as replay_mod
    from models import BotConfig
    from replay import ReplaySession
    from tests.test_gap_mode import _day

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    database.reset_engine()
    database.init_db()
    with database.session_factory()() as s:
        row = s.get(BotConfig, 1) or BotConfig(id=1)
        row.all_bots_squareoff = "10:30"
        s.add(row)
        s.commit()
    days = (dt.date(2026, 9, 24), dt.date(2026, 9, 25), dt.date(2026, 9, 28))
    wave = lambda i, p: 1000.0 + 3.0 * ((i // 12) % 2)  # noqa: E731

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        return pd.DataFrame([bar for d in days for bar in _day(d, wave)])

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)
    ends: list[dt.datetime] = []
    finish = ReplaySession._finish_day

    async def note_end(self):
        ends.append(self.engine.feed.clock)
        await finish(self)

    monkeypatch.setattr(ReplaySession, "_finish_day", note_end)
    session = ReplaySession()
    await session.begin(object(), ["AAA"], days[1], dt.time(9, 15), 1_000_000, end_day=days[2], settings={"qty": 10})
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    assert len(ends) == 2 and all(e.time() <= dt.time(10, 31) for e in ends), ends
    assert "rest of the replayed day skipped" in session.engine.halt_reason
    database.reset_engine()


def test_profit_safety_net_floor_moves_up_with_the_best():
    off = type("C", (), {"all_bots_trail": False})()
    assert guard.trail_rule(off) is None
    cfg = type("C", (), {"all_bots_trail": True, "all_bots_trail_start": 5000, "all_bots_trail_keep": 70,
                         "all_bots_trail_start2": 10000, "all_bots_trail_keep2": 75})()
    rule = guard.trail_rule(cfg)
    assert guard.trail_floor(4999, rule) is None
    assert guard.trail_floor(5000, rule) == 3500
    assert guard.trail_floor(8000, rule) == 5600
    assert guard.trail_floor(20000, rule) == 15000
    assert guard.verdict(3600, 0, 4000, floor=3500) is None
    assert guard.verdict(3500, 0, 4000, floor=3500) == "trail"
    assert guard.verdict(-4000, 0, 4000, floor=None) == "stop"


@pytest.mark.asyncio
async def test_profit_safety_net_panics_once_the_pnl_falls_back(monkeypatch):
    monkeypatch.setattr(guard, "_PEAK", {"day": None, "peak": None})
    monkeypatch.setattr(guard, "seed_peak", lambda day: None)
    bot = FakeEngine(1, 0.0, opened=6000)
    cfg = type("C", (), {"all_bots_target": 0, "all_bots_stop": 4000, "all_bots_trail": True,
                         "all_bots_trail_start": 5000, "all_bots_trail_keep": 70,
                         "all_bots_trail_start2": 10000, "all_bots_trail_keep2": 75})()
    task = asyncio.create_task(guard.run(lambda: [bot], lambda: cfg, lambda: True, poll=0.01))
    await asyncio.sleep(0.05)
    assert not bot.killed, "best ₹6,000, net ₹4,200: still running"
    bot.opened = 4300
    await asyncio.sleep(0.05)
    assert not bot.killed
    bot.opened = 4200
    await asyncio.sleep(0.05)
    task.cancel()
    assert len(bot.killed) == 1 and "safety net" in bot.halt_reason and "4,200" in bot.halt_reason


@pytest.mark.asyncio
async def test_a_backtest_stops_at_the_profit_safety_net(db):  # noqa: F811
    _, plain = await _replay_day(db)
    eng, rows = await _replay_day(db, all_bots_trail=True, all_bots_trail_start=1.0, all_bots_trail_keep=99.0,
                                  all_bots_trail_start2=0.0)
    assert eng.status == "HALTED" and "safety net" in eng.halt_reason
    assert len(rows) < len(plain)



@pytest.mark.asyncio
async def test_a_backtest_waits_for_the_net_time(db):  # noqa: F811
    # the same tight net, but it may close nothing before 15:20: the day runs on until then
    tight = dict(all_bots_trail=True, all_bots_trail_start=1.0, all_bots_trail_keep=99.0, all_bots_trail_start2=0.0)
    eng, rows = await _replay_day(db, **tight)
    late, late_rows = await _replay_day(db, **tight, all_bots_trail_from="15:20")
    assert "safety net" in eng.halt_reason
    assert len(late_rows) >= len(rows)


def test_api_saves_the_net_options(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/opts.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app

    with TestClient(app) as client:
        bad = client.put("/api/bots/guard", json={"target": 0, "stop": 0, "trail_only": True, "trail_from": "16:00"})
        assert bad.status_code == 422
        got = client.put("/api/bots/guard", json={"target": 0, "stop": 0, "trail_only": True, "trail_from": "11:30",
                                                  "trail_strong_at": "10:30", "trail_strong_rs": 40000,
                                                  "trail_strong_keep": 85}).json()
        assert (got["trail_from"], got["trail_strong_at"], got["trail_strong_rs"], got["trail_strong_keep"]) == \
            ("11:30", "10:30", 40000, 85)
        off = client.put("/api/bots/guard", json={"target": 0, "stop": 0, "trail_only": True, "trail_from": "",
                                                  "trail_strong_at": ""}).json()
        assert off["trail_from"] == "" and off["trail_strong_at"] == ""
    database.reset_engine()


def test_levels_in_percent_of_capital():
    cfg = type("C", (), {"all_bots_unit": "PCT", "all_bots_target": 9999, "all_bots_stop": 9999,
                         "all_bots_target_pct": 2.0, "all_bots_stop_pct": 0.8, "all_bots_trail": True,
                         "all_bots_trail_start_pct": 1.0, "all_bots_trail_keep": 70,
                         "all_bots_trail_start2_pct": 2.0, "all_bots_trail_keep2": 75})()
    assert guard.limits(cfg, 500_000) == (10_000, 4_000)
    assert guard.trail_rule(cfg, 500_000) == (5_000, 70, 10_000, 75)
    assert guard.limits(cfg, 0) == (0, 0) and guard.trail_rule(cfg, 0) is None  # no money loaded: off
    cfg.all_bots_unit = "RS"
    assert guard.limits(cfg, 500_000) == (9999, 9999)


def test_api_saves_percent_levels(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/pct.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    import database

    database.reset_engine()
    database.init_db()
    import paper_wallet
    from fastapi.testclient import TestClient
    from main import app

    paper_wallet.add(500_000)
    with TestClient(app) as client:
        got = client.put("/api/bots/guard", json={"target": 0, "stop": 0, "unit": "PCT", "target_pct": 2,
                                                  "stop_pct": 0.8}).json()
        assert got["unit"] == "PCT" and got["capital"] == 500_000
        assert (got["effective"]["target"], got["effective"]["stop"]) == (10_000, 4_000)
        assert got["effective"]["stop"] == 4_000 and got["stop_pct"] == 0.8
    database.reset_engine()


# ---- automatic numbers (all_bots_trail_mode "AUTO")

def _auto_cfg(**extra):
    base = {"all_bots_target": 0, "all_bots_stop": 0, "all_bots_trail": True, "all_bots_trail_mode": "AUTO",
            "all_bots_auto_loss": None, "all_bots_trail_start": 5000, "all_bots_trail_keep": 70,
            "all_bots_trail_start2": 10000, "all_bots_trail_keep2": 75}
    return type("C", (), {**base, **extra})()


def test_usual_day_is_the_median_of_the_up_days_among_the_last_ten():
    assert guard.usual_day([1000, 0, 2000]) is None  # two up days: not known yet
    assert guard.usual_day([1000, 0, 3000, 2000]) == 2000
    assert guard.usual_day([0, 0, 900, 1000, 1100]) == 1000  # days that never went up are left out
    assert guard.usual_day([99_999] * 5 + [100] * 10) == 100  # only the last ten days
    assert guard.auto_rule(None) is None
    assert guard.auto_rule(1000) == (2000, 0.0, 8000, 50.0)
    rule = guard.auto_rule(1000)
    assert guard.trail_floor(1999, rule) is None  # up to 2 x a usual good day: nothing
    assert guard.trail_floor(2000, rule) == 0 and guard.trail_floor(7000, rule) == 0  # may not end in a loss
    assert guard.trail_floor(10_000, rule) == 5000  # from 8 x: half the best kept


def test_auto_mode_rule_and_loss_quit():
    cfg = _auto_cfg()
    assert guard.trail_rule(cfg) is None  # no usual day yet: the net waits
    assert guard.trail_rule(cfg, usual=1000) == (2000, 0.0, 8000, 50.0)
    assert guard.limits(cfg, usual=1000) == (0, 4000)  # the automatic loss quit, on by default
    assert guard.limits(cfg, usual=None) == (0, 0)
    assert guard.limits(_auto_cfg(all_bots_stop=3000), usual=1000) == (0, 3000)  # the tighter ₹ stop wins
    assert guard.limits(_auto_cfg(all_bots_stop=6000), usual=1000) == (0, 4000)
    assert guard.limits(_auto_cfg(all_bots_auto_loss=False), usual=1000) == (0, 0)
    assert guard.limits(_auto_cfg(all_bots_trail=False), usual=1000) == (0, 0)  # net off: no automatic loss quit
    steps = _auto_cfg(all_bots_trail_mode="STEPS")
    assert guard.trail_rule(steps, usual=1000) == (5000, 70, 10000, 75)  # typed numbers, as before
    assert guard.limits(steps, usual=1000) == (0, 0)


@pytest.mark.asyncio
async def test_the_automatic_net_closes_a_good_day_that_falls_back_to_zero(monkeypatch):
    now = dt.datetime(2026, 12, 9, 11, 0, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    monkeypatch.setattr(guard, "_PEAK", {"day": None, "peak": None})
    monkeypatch.setattr(guard, "seed_peak", lambda day: None)
    monkeypatch.setattr(guard, "_USUAL", {"day": now.date(), "info": {"usual": 1000.0, "days": []}})
    bot = FakeEngine(1, 0.0, opened=1500)
    cfg = _auto_cfg()
    task = asyncio.create_task(guard.run(lambda: [bot], lambda: cfg, lambda: True, poll=0.01, now_fn=lambda: now))
    await asyncio.sleep(0.05)
    bot.opened = -1500  # up 1,500 then down: under 2 x a usual day, a dip is left alone
    await asyncio.sleep(0.05)
    assert not bot.killed
    bot.opened = 2600
    await asyncio.sleep(0.05)
    bot.opened = 50  # up 2,600 (over 2 x 1,000), back near 0: still above the net
    await asyncio.sleep(0.05)
    assert not bot.killed
    bot.opened = 0
    await asyncio.sleep(0.05)
    task.cancel()
    assert len(bot.killed) == 1 and "safety net" in bot.halt_reason and "automatic net" in bot.halt_reason


@pytest.mark.asyncio
async def test_the_automatic_loss_quit_trips_at_four_usual_days(monkeypatch):
    now = dt.datetime(2026, 12, 9, 11, 0, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    monkeypatch.setattr(guard, "_PEAK", {"day": None, "peak": None})
    monkeypatch.setattr(guard, "seed_peak", lambda day: None)
    monkeypatch.setattr(guard, "_USUAL", {"day": now.date(), "info": {"usual": 1000.0, "days": []}})
    bot = FakeEngine(1, -3999.0)
    task = asyncio.create_task(guard.run(lambda: [bot], lambda: _auto_cfg(), lambda: True, poll=0.01, now_fn=lambda: now))
    await asyncio.sleep(0.05)
    assert not bot.killed
    bot.closed = -4000.0
    await asyncio.sleep(0.05)
    task.cancel()
    assert len(bot.killed) == 1 and "stop loss" in bot.halt_reason and "automatic loss quit" in bot.halt_reason


def test_try_days_sizes_each_day_from_the_days_before():
    good = [0, 400, 1000, 800, 1000]  # three ordinary days, best ₹1,000
    bad = [0, 1200, 2500, 900, 0, -1200, -3000]  # up 2.5 x, then a loss
    days = [{"day": f"2026-12-0{i + 1}", "curve": c, "times": [f"09:{15 + j}" for j in range(len(c))]}
            for i, c in enumerate([good, [0, 0, 0], good, good, bad])]
    out = guard.try_days(days, auto=True)
    assert [r["day"] for r in out["rows"]] == ["2026-12-01", "2026-12-03", "2026-12-04", "2026-12-05"]  # no-trade day skipped
    last = out["rows"][-1]
    assert last["usual"] == 1000 and last["kind"] == "net" and last["result"] == 0 and last["closed_at"] == "09:19"
    t = out["totals"]
    assert (t["judged"], t["waiting"], t["closed_early"], t["better"], t["worse"]) == (1, 3, 1, 1, 0)
    assert t["hold"] == -3000 and t["with_net"] == 0 and t["diff"] == 3000
    typed = guard.try_days(days, auto=False, steps=(5000, 70, 0, 75), stop=2000)
    assert typed["rows"][-1]["kind"] == "loss" and typed["rows"][-1]["result"] == -3000  # the loss quit at -2,000
    assert typed["totals"]["judged"] == 4


def test_live_usual_reads_bots_1_to_4_and_only_days_with_closed_pnl(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    monkeypatch.setattr(guard, "_USUAL", {"day": None, "info": None})
    import open_pnl_log

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))

    def point(gross, closed):
        return {"gross": gross, "net": gross, "held": 1, "stocks": [], "closed_gross": closed, "closed_net": closed}

    for day, best in (("2026-12-01", 600.0), ("2026-12-02", 1000.0), ("2026-12-03", 1400.0)):
        d = dt.date.fromisoformat(day)
        open_pnl_log.save(dt.datetime.combine(d, dt.time(9, 30), ist), [("1", "PAPER", point(best / 2, 0.0)),
                                                                        ("2", "PAPER", point(best / 2, 0.0))])
        open_pnl_log.save(dt.datetime.combine(d, dt.time(15, 0), ist), [("1", "PAPER", point(0.0, 100.0))])
    info = guard.live_usual(dt.date(2026, 12, 4))
    assert info["usual"] == 1000.0  # the two desks added up minute by minute
    assert [d["day"] for d in info["days"]] == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert guard.usual_today(dt.date(2026, 12, 4)) == 1000.0
    assert guard.live_usual(dt.date(2026, 12, 3))["usual"] is None  # another day is worked out again: two earlier days
    assert guard.usual_today(dt.date(2026, 12, 4)) is None and guard.usual_today(dt.date(2026, 12, 3)) is None


def test_a_resumed_run_reads_its_finished_days_bests(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    import open_pnl_log
    from replay import finished_day_bests

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))

    def point(gross):
        return {"gross": gross, "net": gross, "held": 1, "stocks": [], "closed_gross": 0.0, "closed_net": 0.0}

    rows = []
    for day, values in (("2026-12-01", [300.0, -50.0]), ("2026-12-02", [0.0, 0.0]), ("2026-12-03", [-80.0, -20.0])):
        d = dt.date.fromisoformat(day)
        rows += [(dt.datetime.combine(d, dt.time(10, i), ist), point(v)) for i, v in enumerate(values)]
    open_pnl_log.save_replay(7, 1, rows)
    assert finished_day_bests(7, ["2026-12-01", "2026-12-02", "2026-12-03"]) == [("2026-12-01", 300.0), ("2026-12-03", 0.0)]


@pytest.mark.asyncio
async def test_a_backtest_reads_the_automatic_net_from_its_usual_day(db):  # noqa: F811
    _, plain = await _replay_day(db)
    waiting, rows = await _replay_day(db, guard_usual=None, all_bots_trail=True, all_bots_trail_mode="AUTO")
    assert waiting.status != "HALTED" and len(rows) == len(plain)  # no usual day yet: the net waits
    eng, rows = await _replay_day(db, guard_usual=0.5, all_bots_trail=True, all_bots_trail_mode="AUTO",
                                  all_bots_auto_loss=False)
    assert eng.status == "HALTED" and "safety net" in eng.halt_reason and "automatic net" in eng.halt_reason
    assert len(rows) < len(plain)


@pytest.mark.asyncio
async def test_each_replayed_day_is_sized_from_the_days_before_it(monkeypatch, tmp_path):
    import pandas as pd

    import database
    import replay as replay_mod
    from models import BotConfig
    from replay import ReplaySession
    from tests.test_gap_mode import _day

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    database.reset_engine()
    database.init_db()
    with database.session_factory()() as s:
        row = s.get(BotConfig, 1) or BotConfig(id=1)
        row.all_bots_squareoff = "10:30"  # short days keep the test quick
        row.all_bots_trail, row.all_bots_trail_mode = True, "AUTO"
        s.add(row)
        s.commit()
    days = (dt.date(2026, 9, 23), dt.date(2026, 9, 24), dt.date(2026, 9, 25), dt.date(2026, 9, 28), dt.date(2026, 9, 29))
    wave = lambda i, p: 1000.0 + 3.0 * ((i // 12) % 2)  # noqa: E731

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        return pd.DataFrame([bar for d in days for bar in _day(d, wave)])

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)
    seen: list[tuple[float | None, list]] = []
    finish = ReplaySession._finish_day

    async def note_day(self):
        seen.append((self.engine.guard_usual, list(self.day_bests)))
        await finish(self)

    monkeypatch.setattr(ReplaySession, "_finish_day", note_day)
    session = ReplaySession()
    await session.begin(object(), ["AAA"], days[1], dt.time(9, 15), 1_000_000, end_day=days[4], settings={"qty": 10})
    for _ in range(800):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    assert len(seen) == 4
    for usual, before in seen:  # each day gets the usual good day of the days finished before it, never its own
        assert usual == guard.usual_day(b for _, b in before)
    assert len(session.day_bests) == 4 and seen[-1][1] == session.day_bests[:3]  # every played day kept, in order
    assert [d for d, _ in session.day_bests] == sorted(d for d, _ in session.day_bests)
    database.reset_engine()


def test_api_saves_the_automatic_mode_and_tries_it_on_a_backtest(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/auto.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    monkeypatch.setattr(guard, "_USUAL", {"day": None, "info": None})
    import database

    database.reset_engine()
    database.init_db()
    import open_pnl_log
    from fastapi.testclient import TestClient
    from main import app

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))

    def point(gross):
        return {"gross": gross, "net": gross, "held": 1, "stocks": [], "closed_gross": 0.0, "closed_net": 0.0}

    rows = []
    for n, curve in enumerate(([0, 500, 1000, 900], [0, 800, 1000], [0, 1000, 700], [0, 1500, 2600, 400, -100, -900])):
        d = dt.date(2026, 11, 2 + n)
        rows += [(dt.datetime.combine(d, dt.time(10, i), ist), point(v)) for i, v in enumerate(curve)]
    open_pnl_log.save_replay(42, 1, rows)
    with TestClient(app) as client:
        got = client.put("/api/bots/guard", json={"target": 0, "stop": 0, "trail": True, "trail_mode": "AUTO",
                                                  "auto_loss": False, "trail_only": True}).json()
        assert got["trail"] and got["trail_mode"] == "AUTO" and got["auto_loss"] is False
        assert got["auto"]["ready"] is False and got["auto"]["need_days"] == 3  # no market days logged here
        assert got["effective"]["auto_loss"] == 0
        tried = client.get("/api/bots/guard/try", params={"source": "replay", "run": 42, "mode": "AUTO"}).json()
        last = tried["rows"][-1]
        # Up 2,600 (over 2 x a usual day of 1,000), then the first minute at or under ₹0 closes the day.
        assert last["usual"] == 1000 and last["kind"] == "net" and last["result"] == -100 and last["closed_at"] == "10:04"
        assert tried["totals"]["diff"] == 800 and tried["totals"]["better"] == 1
        typed = client.get("/api/bots/guard/try", params={"source": "replay", "run": 42, "mode": "STEPS", "start": 2000,
                                                          "keep": 50}).json()
        assert typed["rows"][-1]["kind"] == "net" and typed["rows"][-1]["result"] == 400  # 50 % of 2,600 = 1,300
        assert client.get("/api/bots/guard/try", params={"source": "replay"}).status_code == 400
        assert client.get("/api/bots/guard/try", params={"source": "market"}).json()["rows"] == []
    database.reset_engine()


# ---- trailing stop on the day's P&L (all_bots_tsl): like the per-trade trailing stop, on Bots 1-4's day P&L


def _tsl_cfg(**extra):
    base = {"all_bots_target": 0, "all_bots_stop": 0, "all_bots_trail": False, "all_bots_tsl": True,
            "all_bots_tsl_unit": "RS", "all_bots_tsl_sl": 1000, "all_bots_tsl_step": 500, "all_bots_tsl_move": 500}
    return type("C", (), {**base, **extra})()


def test_day_trailing_stop_follows_the_best_and_never_moves_down():
    assert guard.tsl_rule(_tsl_cfg(all_bots_tsl=False)) is None
    assert guard.tsl_rule(type("C", (), {"all_bots_tsl": True})()) == (5000.0, 1000.0, 1000.0)  # defaults
    rule = guard.tsl_rule(_tsl_cfg())
    assert rule == (1000.0, 500.0, 500.0)
    # ₹1,000 under ₹0 at the start; ₹500 higher for each full ₹500 of the day's best.
    assert [guard.tsl_level(b, rule) for b in (None, -800, 0, 499, 500, 1999, 2600)] == [-1000, -1000, -1000, -1000, -500, 500, 1500]
    assert guard.tsl_level(2600, None) is None
    # A move bigger than the step is cut to the step (the stop never sits above the best); 0 = the step.
    assert guard.tsl_rule(_tsl_cfg(all_bots_tsl_move=900)) == (1000.0, 500.0, 500.0)
    assert guard.tsl_rule(_tsl_cfg(all_bots_tsl_move=0)) == (1000.0, 500.0, 500.0)
    assert guard.tsl_rule(_tsl_cfg(all_bots_tsl_move=250)) == (1000.0, 500.0, 250.0)
    # A stop at ₹0 would trip before the first trade: off.
    assert guard.tsl_rule(_tsl_cfg(all_bots_tsl_sl=0)) is None and guard.tsl_rule(_tsl_cfg(all_bots_tsl_step=0)) is None
    # % of capital: none loaded = off.
    pct = _tsl_cfg(all_bots_tsl_unit="PCT", all_bots_tsl_sl=1, all_bots_tsl_step=0.5, all_bots_tsl_move=0.25)
    assert guard.tsl_rule(pct, cap=200000) == (2000.0, 1000.0, 500.0)
    assert guard.tsl_rule(pct, cap=0) is None
    assert guard.verdict(1600, 0, 0, tsl=1500) is None
    assert guard.verdict(1500, 0, 0, tsl=1500) == "tsl"
    assert guard.verdict(-2000, 0, 2000, tsl=-1000) == "stop"  # the day stop loss keeps its own name


@pytest.mark.asyncio
async def test_day_trailing_stop_panics_every_bot_once_the_pnl_falls_to_it(monkeypatch):
    monkeypatch.setattr(guard, "_PEAK", {"day": None, "peak": None})
    monkeypatch.setattr(guard, "seed_peak", lambda day: None)
    bots = [FakeEngine(1, 1000.0, opened=2000), FakeEngine(2, 0.0)]
    cfg = _tsl_cfg()
    task = asyncio.create_task(guard.run(lambda: bots, lambda: cfg, lambda: True, poll=0.01))
    await asyncio.sleep(0.05)
    assert not bots[0].killed, "best ₹3,000, stop ₹2,000: still running"
    bots[0].opened = 1100
    await asyncio.sleep(0.05)
    assert not bots[0].killed, "₹2,100 is above the stop"
    bots[0].opened = 1000
    await asyncio.sleep(0.05)
    task.cancel()
    assert all(len(b.killed) == 1 for b in bots)
    assert "trailing stop" in bots[0].halt_reason and "2,000" in bots[0].halt_reason and guard.is_guard_halt(bots[1])


def test_try_tsl_plays_each_day_and_charts_one():
    rule = guard.make_tsl(1000, 500)
    days = [
        {"day": "2026-11-02", "curve": [0, 500, 1000, 900], "times": ["10:00", "10:01", "10:02", "10:03"]},
        {"day": "2026-11-03", "curve": [0, 0], "times": ["10:00", "10:01"]},  # no P&L: not a day of the bots'
        {"day": "2026-11-04", "curve": [0, 1500, 2600, 400, -100, -900], "times": [f"10:0{i}" for i in range(6)]},
    ]
    out = guard.try_tsl(days, rule)
    assert [r["day"] for r in out["rows"]] == ["2026-11-02", "2026-11-04"]
    held, hit = out["rows"]
    assert held["kind"] is None and held["result"] == 900 and held["stop_at_close"] == 0
    assert hit["kind"] == "tsl" and hit["closed_at"] == "10:03" and hit["result"] == 400 and hit["stop"] == 1500
    assert out["totals"] == {"days": 2, "hold": 0.0, "with_tsl": 1300.0, "diff": 1300.0, "closed_early": 1, "better": 1,
                             "worse": 0}
    chart = out["chart"]  # the last day by default
    assert chart["day"] == "2026-11-04" and chart["hit"] == 3 and chart["stop"] == [-1000, 500, 1500, 1500, None, None]
    assert guard.try_tsl(days, rule, "2026-11-02")["chart"]["hit"] is None


@pytest.mark.asyncio
async def test_a_backtest_stops_at_the_day_trailing_stop(db):  # noqa: F811
    _, plain = await _replay_day(db)
    # ₹1 under the best: the first ₹1 the day gives back trips it.
    eng, rows = await _replay_day(db, all_bots_tsl=True, all_bots_tsl_unit="RS", all_bots_tsl_sl=1.0,
                                  all_bots_tsl_step=1.0, all_bots_tsl_move=1.0)
    assert eng.status == "HALTED" and "trailing stop" in eng.halt_reason
    assert len(rows) < len(plain)


def test_api_saves_the_day_trailing_stop_checks_start_and_tries_it(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/tsl.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    import open_pnl_log
    from fastapi.testclient import TestClient
    from main import app, engine
    from models import TradeLog

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))

    def point(gross):
        return {"gross": gross, "net": gross, "held": 1, "stocks": [], "closed_gross": 0.0, "closed_net": 0.0}

    rows = []
    for n, curve in enumerate(([0, 500, 1000, 900], [0, 1500, 2600, 400, -100, -900])):
        d = dt.date(2026, 11, 2 + n)
        rows += [(dt.datetime.combine(d, dt.time(10, i), ist), point(v)) for i, v in enumerate(curve)]
    open_pnl_log.save_replay(42, 1, rows)
    with TestClient(app) as client:
        got = client.get("/api/bots/guard").json()
        assert got["tsl"] is False and got["tsl_sl"] == 5000 and got["tsl_step"] == 1000 and got["tsl_stop"] is None
        assert client.put("/api/bots/guard/tsl", json={"on": True, "sl": 0, "step": 500}).status_code == 422
        assert client.put("/api/bots/guard/tsl", json={"on": True, "sl": 1000, "step": 500, "move": 600}).status_code == 422
        saved = client.put("/api/bots/guard/tsl", json={"on": True, "unit": "RS", "sl": 1000, "step": 500, "move": 0}).json()
        assert saved["tsl"] is True and saved["tsl_sl"] == 1000 and saved["tsl_step"] == 500
        assert saved["effective"]["tsl"] == {"sl": 1000, "step": 500, "move": 500}
        assert saved["effective"]["target"] == 0 and saved["trail"] is False  # the other limits are left alone

        # Start: a bot the trailing stop halted stays stopped while the P&L is still at or under the stop.
        today = engine._now().date()
        monkeypatch.setattr(engine, "_session_date", today.isoformat())
        monkeypatch.setattr(guard, "_PEAK", {"day": today, "peak": 5000.0})  # best today ₹5,000: stop ₹4,000
        with database.session_factory()() as s:
            s.add(TradeLog(date=today.isoformat(), symbol="SBIN", direction="LONG", qty=10, mode="PAPER", bot=1,
                           entry_time=dt.datetime.combine(today, dt.time(10)), entry_price=100.0, ma_cross_price=100.0,
                           atr_at_entry=1.0, sl_trigger_price=98.0, exit_time=dt.datetime.combine(today, dt.time(11)),
                           exit_price=110.0, gross_pnl=100.0, net_pnl=80.0, exit_reason="MA_CROSS"))
            s.commit()
        view = client.get("/api/bots/guard").json()
        assert view["tsl_stop"] == 4000 and view["hit"] == "tsl"
        engine.status, engine.halt_reason = "HALTED", f"{guard.HALT_PREFIX} trailing stop hit: test"
        assert client.post("/api/bot/start").status_code == 423
        client.put("/api/bots/guard/tsl", json={"on": False, "sl": 1000, "step": 500})
        assert client.post("/api/bot/start").status_code == 200
        engine.status = "STOPPED"

        # Played on a backtest run's days: the stop follows each day's best; the last day is charted.
        tried = client.get("/api/bots/guard/tsl-try", params={"source": "replay", "run": 42, "sl": 1000, "step": 500}).json()
        assert tried["rule"] == {"sl": 1000, "step": 500, "move": 500}
        first, last = tried["rows"]
        assert first["kind"] is None and first["result"] == 900
        assert last["kind"] == "tsl" and last["closed_at"] == "10:03" and last["result"] == 400
        assert tried["totals"]["diff"] == 1300
        assert tried["chart"]["day"] == "2026-11-03" and tried["chart"]["hit"] == 3
        assert tried["chart"]["times"][:2] == ["10:00", "10:01"] and tried["chart"]["pnl"][2] == 2600
        picked = client.get("/api/bots/guard/tsl-try", params={"source": "replay", "run": 42, "sl": 1000, "step": 500,
                                                               "day": "2026-11-02"}).json()
        assert picked["chart"]["day"] == "2026-11-02" and picked["chart"]["hit"] is None
        assert client.get("/api/bots/guard/tsl-try", params={"source": "replay"}).status_code == 400
        assert client.get("/api/bots/guard/tsl-try", params={"sl": 1000, "step": 500, "move": 900}).status_code == 422
        assert client.get("/api/bots/guard/tsl-try", params={"unit": "PCT", "sl": 1, "step": 0.5}).status_code == 400
        assert client.get("/api/bots/guard/tsl-try", params={"source": "market"}).json()["rows"] == []
    database.reset_engine()


# ---- "Find the best numbers" for the profit safety net


def _search_days(n=8, minutes=60, seed=7):
    import random

    rnd = random.Random(seed)
    out = []
    for d in range(n):
        v, curve = 0.0, []
        drift = rnd.uniform(-60, 90)
        for _ in range(minutes):
            v += drift + rnd.gauss(0, 700)
            curve.append(round(v, 2))
        out.append({"day": f"2026-11-{d + 2:02d}", "curve": curve, "times": [f"10:{i:02d}" for i in range(minutes)]})
    return out


def test_best_numbers_finds_the_same_best_as_playing_every_set(monkeypatch):
    # the plain sets only here (the options are tested below)
    monkeypatch.setattr(guard, "BEST_FROM", ())
    monkeypatch.setattr(guard, "BEST_STRONG_AT", ())
    days = _search_days()
    out = guard.best_numbers(days, "MOST")
    assert out["tried"] > 100 and len(out["rows"]) == guard.BEST_TOP
    grid = out["grid"]
    # every set of the grid played the slow way (try_days): the fast search's MOST pick is the true best
    best = float("-inf")
    for stop in grid["stops"]:
        for start in grid["starts"]:
            for keep in grid["keeps"]:
                seconds = [(0.0, keep)] + [(guard._nice(start * x), k2) for x in grid["step2_x"] for k2 in grid["keep2s"] if k2 > keep]
                for start2, keep2 in seconds:
                    t = guard.try_days(days, False, (start, keep, start2, keep2), stop)["totals"]
                    if t["closed_early"]:  # a set that never switches on is holding, the baseline
                        best = max(best, t["with_net"])
    assert out["picks"]["MOST"]["with_net"] == round(best, 2)
    assert out["rows"][0]["with_net"] == round(best, 2)
    assert [r["with_net"] for r in out["rows"]] == sorted((r["with_net"] for r in out["rows"]), reverse=True)
    # the safest pick loses the least on its worst day of every listed set
    safest = guard.best_numbers(days, "SAFEST")
    assert safest["picks"]["SAFEST"]["worst"] >= max(r["worst"] for r in out["rows"])
    assert [r["worst"] for r in safest["rows"]] == sorted((r["worst"] for r in safest["rows"]), reverse=True)
    # a balanced pick beats holding in both halves, or there is none
    bal = out["picks"]["BALANCED"]
    assert bal is None or (bal["holds"] and bal["worst"] >= out["hold"]["worst"] - 0.5 and bal["diff"] > 0)
    assert all(r["closed_early"] for r in out["rows"])  # no do-nothing set listed
    assert len({(round(r["with_net"]), round(r["worst"]), r["closed_early"]) for r in out["rows"]}) == len(out["rows"])
    assert out["beats_hold"] == (out["picks"]["MOST"]["diff"] > 0)


def test_best_numbers_needs_enough_days():
    out = guard.best_numbers(_search_days(n=3), "MOST")
    assert out["rows"] == [] and out["picks"] == {} and "at least" in out["note"]


def test_api_finds_the_best_safety_net_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/best.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    import open_pnl_log
    from fastapi.testclient import TestClient
    from main import app

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    rows = []
    for n, d in enumerate(_search_days(n=6, minutes=30)):
        day = dt.date(2026, 11, 2) + dt.timedelta(days=n)
        rows += [(dt.datetime.combine(day, dt.time(10, i), ist),
                  {"gross": v, "net": v, "held": 1, "stocks": [], "closed_gross": 0.0, "closed_net": 0.0})
                 for i, v in enumerate(d["curve"])]
    open_pnl_log.save_replay(77, 1, rows)
    with TestClient(app) as client:
        assert client.get("/api/bots/guard/try-best?source=replay").status_code == 400
        got = client.get("/api/bots/guard/try-best?source=replay&run=77&judge=SAFEST").json()
        assert got["judge"] == "SAFEST" and got["days"] == 6 and got["rows"] and set(got["picks"]) == {"MOST", "SAFEST", "BALANCED"}
        rule = got["picks"]["MOST"]["rule"]
        # the pick's numbers give the same result through "Try it"
        tried = client.get("/api/bots/guard/try", params={"source": "replay", "run": 77, "mode": "STEPS", "start": rule["start"],
                                                           "keep": rule["keep"], "start2": rule["start2"], "keep2": rule["keep2"],
                                                           "stop": rule["stop"]}).json()
        assert tried["totals"]["with_net"] == got["picks"]["MOST"]["with_net"]
    database.reset_engine()


def test_best_tsl_finds_the_same_best_as_playing_every_set():
    days = _search_days()
    out = guard.best_tsl(days, "MOST")
    assert out["tried"] > 20 and out["rows"] and set(out["picks"]) == {"MOST", "SAFEST", "BALANCED"}
    best = float("-inf")
    for sl in out["grid"]["sls"]:
        for step in out["grid"]["steps"]:
            for mx in out["grid"]["move_x"]:
                rule = guard.make_tsl(sl, step, guard._nice(step * mx) if mx < 1 else step)
                t = guard.try_tsl(days, rule)["totals"]
                if t["closed_early"]:
                    best = max(best, t["with_tsl"])
    assert out["picks"]["MOST"]["with_net"] == round(best, 2)
    r = out["picks"]["MOST"]["rule"]
    assert r["move"] <= r["step"] and r["sl"] > 0
    assert all(row["closed_early"] for row in out["rows"])
    safest = guard.best_tsl(days, "SAFEST")
    assert [x["worst"] for x in safest["rows"]] == sorted((x["worst"] for x in safest["rows"]), reverse=True)
    assert guard.best_tsl(_search_days(n=3), "MOST")["note"]


def test_api_finds_the_best_day_trailing_stop(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/tslbest.db")
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "pnl.db"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    import open_pnl_log
    from fastapi.testclient import TestClient
    from main import app

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    rows = []
    for n, d in enumerate(_search_days(n=6, minutes=30)):
        day = dt.date(2026, 11, 2) + dt.timedelta(days=n)
        rows += [(dt.datetime.combine(day, dt.time(10, i), ist),
                  {"gross": v, "net": v, "held": 1, "stocks": [], "closed_gross": 0.0, "closed_net": 0.0})
                 for i, v in enumerate(d["curve"])]
    open_pnl_log.save_replay(78, 1, rows)
    with TestClient(app) as client:
        assert client.get("/api/bots/guard/tsl-best?source=replay").status_code == 400
        got = client.get("/api/bots/guard/tsl-best?source=replay&run=78&judge=BALANCED").json()
        assert got["judge"] == "BALANCED" and got["days"] == 6 and got["rows"]
        rule = got["picks"]["MOST"]["rule"]
        tried = client.get("/api/bots/guard/tsl-try", params={"source": "replay", "run": 78, "unit": "RS", **rule}).json()
        assert tried["totals"]["with_tsl"] == got["picks"]["MOST"]["with_net"]
    database.reset_engine()


def _session_days(n=10, seed=3):
    """Days over the whole session (09:15 on, one point a minute), some strong in the morning."""
    import random

    rnd = random.Random(seed)
    out = []
    for d in range(n):
        v, curve, times = 0.0, [], []
        morning = rnd.uniform(-200, 400)
        for i in range(360):
            m = 9 * 60 + 15 + i
            v += (morning if i < 60 else rnd.uniform(-150, 120)) + rnd.gauss(0, 900)
            curve.append(round(v, 2))
            times.append(f"{m // 60:02d}:{m % 60:02d}")
        out.append({"day": f"2026-11-{d + 2:02d}", "curve": curve, "times": times})
    return out


def test_net_options_wait_for_the_time_and_keep_more_on_strong_days():
    rule = (1000.0, 50.0, 0.0, 75.0)
    late = guard.extra_from("11:00", "", 0, 50)
    assert guard.net_floor(4000, rule, late, dt.time(10, 59), 0) is None
    assert guard.net_floor(4000, rule, late, dt.time(11, 0), 0) == 2000.0
    strong = guard.extra_from("", "10:00", 3000, 90)
    assert guard.net_floor(4000, rule, strong, dt.time(9, 59), 3500) == 2000.0  # not decided before 10:00
    assert guard.net_floor(4000, rule, strong, dt.time(10, 0), 3500) == 3600.0  # strong: 90 %
    assert guard.net_floor(4000, rule, strong, dt.time(10, 0), 2500) == 2000.0  # not strong
    assert guard.extra_from("", "10:00", 0, 90) is None and guard.extra_from("9:00", "", 0, 50) is None
    # played on a day: up to 4,000 by 09:30, back to 2,500 at 09:40, 1,000 by 11:30
    times = [f"{9 + (15 + i) // 60:02d}:{(15 + i) % 60:02d}" for i in range(140)]
    curve = [min(4000.0, i * 300.0) if i <= 15 else max(1000.0, 4000.0 - (i - 15) * 30.0) for i in range(140)]
    day = [{"day": "2026-11-02", "curve": curve, "times": times}]
    plain = guard.try_days(day, False, rule)["rows"][0]
    assert plain["kind"] == "net" and plain["result"] <= 2000.0
    waited = guard.try_days(day, False, rule, extra=late)["rows"][0]
    assert waited["closed_at"] == "11:00"
    tight = guard.try_days(day, False, rule, extra=strong)["rows"][0]
    # strong by 10:00 (4,000 ≥ 3,000): from 10:00 the net keeps 90 %, already under it, so it closes then
    assert tight["closed_at"] == "10:00" and tight["result"] == 3100.0 > plain["result"]


def test_best_numbers_tries_the_options_and_plays_them_exactly(monkeypatch):
    days = _session_days()
    out = guard.best_numbers(days, "MOST")
    monkeypatch.setattr(guard, "BEST_FROM", ())
    monkeypatch.setattr(guard, "BEST_STRONG_AT", ())
    plain = guard.best_numbers(days, "MOST")
    assert out["tried"] > plain["tried"]
    assert out["picks"]["MOST"]["with_net"] >= plain["picks"]["MOST"]["with_net"]
    # the fast search ranks what the exact replay gives: the listed sets come out in order
    assert [r["with_net"] for r in out["rows"]] == sorted((r["with_net"] for r in out["rows"]), reverse=True)
    for r in out["rows"]:
        rule = r["rule"]
        extra = guard.extra_from(rule["from"], rule["strong_at"], rule["strong_rs"], rule["strong_keep"])
        t = guard.try_days(days, False, (rule["start"], rule["keep"], rule["start2"], rule["keep2"]), rule["stop"],
                           extra=extra)["totals"]
        assert t["with_net"] == r["with_net"]
    assert any(r["rule"]["from"] or r["rule"]["strong_at"] for r in out["rows"])
    # the options table: the best plain set, then its option combinations, best first, each played exactly
    table = out["options"]
    assert table and table["tried"] > 10 and table["rows"]
    base = table["base"]["rule"]
    assert not base["from"] and not base["strong_at"]
    assert all((r["rule"]["from"] or r["rule"]["strong_at"]) and r["rule"]["start"] == base["start"]
               and r["rule"]["stop"] == base["stop"] for r in table["rows"])
    assert [r["with_net"] for r in table["rows"]] == sorted((r["with_net"] for r in table["rows"]), reverse=True)


def test_emergency_loss_quit_sits_beyond_every_day_seen():
    """Owner's case (run 2089): every best set had no loss quit, since good days dipped first."""
    def day(i, *curve):
        return {"day": f"2026-11-{i:02d}", "curve": list(curve)}

    days = [day(2, -15000, 110730), day(3, -14220, 120620), day(4, -21845, -21845), day(5, 500, 900), day(6, 0, 0)]
    out = guard.emergency_quit(days)
    assert out["stop"] == 25000 and out["deepest"] == -21845 and out["day"] == "2026-11-04"
    assert out["days"] == 4  # the day without a trade is not one
    # it closes none of the days: the same result as holding
    played = guard.try_days(days, False, None, out["stop"])["totals"]
    assert played["closed_early"] == 0 and played["diff"] == 0
    # each tighter one is what try_days makes of it
    assert out["tighter"]
    for t in out["tighter"]:
        same = guard.try_days(days, False, None, t["stop"])["totals"]
        assert (t["closed"], t["diff"]) == (same["closed_early"], same["diff"])
    assert guard.emergency_quit([day(2, 100, 900)]) is None
    for low in (1, 90, 640, 1990, 19900, 99900, 250000, 1234567):
        assert guard.emergency_quit([day(2, -low, 5)])["stop"] > low
    assert guard.best_numbers(_search_days(), "MOST")["emergency"]["stop"] > 0
