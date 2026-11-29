"""Open-profit lock, per bot (open_lock.py). Nothing is ordered: the square-off is a stub."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import open_lock
from strategy_engine import StrategyEngine

ON = SimpleNamespace(open_lock=True, open_lock_start=5000, open_lock_keep=70, open_lock_start2=10000, open_lock_keep2=75)


def test_rule_and_floor():
    assert open_lock.rule(SimpleNamespace()) is None and open_lock.rule(SimpleNamespace(open_lock=True, open_lock_start=0)) is None
    r = open_lock.rule(ON)
    assert r == (5000.0, 70.0, 10000.0, 75.0)
    assert open_lock.floor(4999, r) is None
    assert open_lock.floor(6000, r) == 4200.0
    assert open_lock.floor(12000, r) == 9000.0  # second step keeps 75 %
    one_step = open_lock.rule(SimpleNamespace(open_lock=True, open_lock_start=5000, open_lock_start2=3000))
    assert one_step[2] == 0.0 and open_lock.floor(20000, one_step) == 14000.0
    assert open_lock.settings(SimpleNamespace())["open_lock"] is False


def test_a_trade_closing_on_its_own_takes_its_part_out_of_the_best():
    t = open_lock.Tracker()
    assert t.update({("A", 1): 3000, ("B", 2): 3000}) == (6000, 6000)
    # A books its 3,000 on its own exit: B alone is judged against the 3,000 it had, not the 6,000 of both.
    assert t.update({("B", 2): 2900}) == (2900, 3000)
    assert t.update({("B", 2): 2900, ("C", 3): 100}) == (3000, 3000)


class _Bot:
    """Just what _watch_open_lock reads."""

    def __init__(self, pnl: dict[str, float]):
        self.positions = {s: SimpleNamespace(trade_id=i) for i, s in enumerate(pnl, 1)}
        self._ltps = {s: 100.0 for s in pnl}
        self.pnl = pnl
        self._signals: dict[str, str] = {}
        self.last_signal = ""
        self.closed: list[tuple[str, list[str]]] = []
        self.alerts: list[str] = []
        self.bot_id = 2

    def _open_pnl(self, name):
        return {"gross": self.pnl[name], "net": self.pnl[name] - 40}

    async def _square_off(self, reason, symbols=None):
        self.closed.append((reason, list(symbols or [])))
        for s in symbols or []:
            self.positions.pop(s, None)

    def _alert(self, text):
        self.alerts.append(text)


async def _pass(bot, cfg=ON):
    await StrategyEngine._watch_open_lock(bot, cfg)


@pytest.mark.asyncio
async def test_closes_every_open_trade_at_the_lock_and_keeps_trading():
    bot = _Bot({"TCS": 2000.0, "INFY": 2000.0})
    await _pass(bot)
    assert bot.closed == [] and "starts at ₹5,000" in bot.__dict__["_open_lock"].note
    bot.pnl.update(TCS=4000.0, INFY=4000.0)  # best 8,000 → locked 5,600
    await _pass(bot)
    assert bot.closed == [] and "locked ₹5,600" in bot.__dict__["_open_lock"].note
    bot.pnl.update(TCS=3000.0, INFY=2800.0)  # 5,800: still above
    await _pass(bot)
    assert bot.closed == []
    bot.pnl.update(TCS=2900.0, INFY=2700.0)  # 5,600: at the lock
    await _pass(bot)
    assert bot.closed == [(open_lock.REASON, ["TCS", "INFY"])] and not bot.positions
    assert bot.alerts and bot.alerts[0].startswith("Bot 2 open-profit lock") and "keeps trading" in bot.alerts[0]
    assert bot.__dict__["_open_lock"].peak is None  # starts again on the next trades


@pytest.mark.asyncio
async def test_no_price_means_no_judgement_and_off_does_nothing():
    bot = _Bot({"TCS": 9000.0})
    bot._ltps["TCS"] = 0.0
    await _pass(bot)
    assert bot.closed == [] and bot.__dict__["_open_lock"].peak is None
    bot._ltps["TCS"] = 100.0
    await _pass(bot, SimpleNamespace(open_lock=False))
    bot.pnl["TCS"] = 100.0
    await _pass(bot, SimpleNamespace(open_lock=False))
    assert bot.closed == []


def test_api_saves_the_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/ol.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app

    client = TestClient(app)
    got = client.put("/api/config", json={"open_lock": True, "open_lock_start": 3000, "open_lock_keep": 60})
    assert got.status_code == 200, got.text
    cfg = client.get("/api/config").json()
    assert cfg["open_lock"] is True and cfg["open_lock_start"] == 3000 and cfg["open_lock_keep"] == 60
    assert client.put("/api/config", json={"open_lock_keep": 150}).status_code == 422
    database.reset_engine()
