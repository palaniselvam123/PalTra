"""Day loss for a group of stocks, per bot (group_loss.py). Nothing is ordered: the square-off is a stub."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import group_loss
from strategy_engine import STOCK_FIELDS, SNAPSHOT_FIELDS, StrategyEngine

ON = SimpleNamespace(group_loss=True, group_loss_symbols="boschltd, MRF;MRF pageind", group_loss_rs=5000)


def test_list_limit_and_switch():
    assert group_loss.clean(" boschltd, MRF;MRF\npageind ,na$me!, ") == "BOSCHLTD,MRF,PAGEIND"
    assert group_loss.symbols(ON) == ["BOSCHLTD", "MRF", "PAGEIND"]
    assert group_loss.on(ON)
    assert not group_loss.on(SimpleNamespace(group_loss=True, group_loss_symbols="MRF", group_loss_rs=0))
    assert not group_loss.on(SimpleNamespace(group_loss=True, group_loss_symbols="", group_loss_rs=5000))
    assert not group_loss.on(SimpleNamespace(group_loss=False, group_loss_symbols="MRF", group_loss_rs=5000))
    assert group_loss.hit(-5000, ON) and not group_loss.hit(-4999, ON)
    assert len(group_loss.clean(",".join(f"S{i}" for i in range(80))).split(",")) == group_loss.MAX_SYMBOLS


def test_the_bot_owns_it_not_a_stock_and_backtests_keep_it():
    assert {"group_loss", "group_loss_symbols", "group_loss_rs"} <= set(SNAPSHOT_FIELDS)
    assert not any(n.startswith("group_loss") for n in STOCK_FIELDS)


class _Bot:
    """Just what _watch_group_loss / _group_hit read."""

    def __init__(self, held: dict[str, float], closed: dict[str, float] | None = None):
        self.positions = {s: SimpleNamespace(trade_id=i) for i, s in enumerate(held, 1)}
        self._ltps = {s: 100.0 for s in held}
        self.pnl = held
        self._stock_day_gross = dict(closed or {})
        self._signals: dict[str, str] = {}
        self._group_done = ""
        self._group_minute = ""
        self.minute = 0
        self.closed: list[tuple[str, list[str]]] = []
        self.alerts: list[str] = []
        self.bot_id = 3

    def _now(self):
        import datetime as dt

        return dt.datetime(2026, 12, 30, 10, 0) + dt.timedelta(minutes=self.minute)

    def _open_pnl(self, name):
        return {"gross": self.pnl[name], "net": self.pnl[name] - 40}

    _group_day_pnl = StrategyEngine._group_day_pnl
    _group_hit = StrategyEngine._group_hit

    async def _square_off(self, reason, symbols=None):
        self.closed.append((reason, list(symbols or [])))
        for s in symbols or []:
            self.positions.pop(s, None)

    def _alert(self, text):
        self.alerts.append(text)


async def _pass(bot, cfg=ON):
    await StrategyEngine._watch_group_loss(bot, cfg)
    bot.minute += 1


@pytest.mark.asyncio
async def test_closes_only_the_group_and_blocks_it_for_the_day():
    # MRF closed -3,000 earlier; BOSCHLTD open -1,500; TCS (not listed) open -9,000 does not count.
    bot = _Bot({"BOSCHLTD": -1500.0, "TCS": -9000.0}, closed={"MRF": -3000.0, "TCS": -500.0})
    await _pass(bot)
    assert bot.closed == [] and not bot._group_done
    bot.pnl["BOSCHLTD"] = -2100.0  # -5,100 in all
    await _pass(bot)
    assert bot.closed == [(group_loss.REASON, ["BOSCHLTD"])]
    assert "TCS" in bot.positions and bot._group_done and bot.alerts[0].startswith("Bot 3 group day loss")
    blocked = bot._group_hit(SimpleNamespace(symbol="PAGEIND", **vars(ON)))
    assert blocked and "no more trades" in blocked
    assert bot._group_hit(SimpleNamespace(symbol="TCS", **vars(ON))) is None


@pytest.mark.asyncio
async def test_judged_once_a_minute_and_no_price_waits():
    bot = _Bot({"MRF": -6000.0})
    bot._ltps["MRF"] = 0.0
    await _pass(bot)
    assert bot.closed == []
    bot._ltps["MRF"] = 100.0
    bot.minute -= 1  # the same minute again: not judged twice
    await _pass(bot)
    assert bot.closed == []
    await _pass(bot)
    assert bot.closed == [(group_loss.REASON, ["MRF"])]


def test_a_restart_keeps_the_group_stopped_from_the_closed_trades():
    bot = _Bot({}, closed={"MRF": -2500.0, "BOSCHLTD": -2600.0})
    assert bot._group_hit(SimpleNamespace(symbol="BOSCHLTD", **vars(ON)))
    off = SimpleNamespace(symbol="BOSCHLTD", group_loss=False, group_loss_symbols="BOSCHLTD", group_loss_rs=1)
    assert _Bot({}, closed={"BOSCHLTD": -9e9})._group_hit(off) is None


def test_api_saves_it(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/gl.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app

    client = TestClient(app)
    got = client.put("/api/config", json={"group_loss": True, "group_loss_symbols": "mrf, boschltd", "group_loss_rs": 8000})
    assert got.status_code == 200, got.text
    cfg = client.get("/api/config").json()
    assert cfg["group_loss"] is True and cfg["group_loss_symbols"] == "MRF,BOSCHLTD" and cfg["group_loss_rs"] == 8000
    assert client.put("/api/config", json={"group_loss_rs": -1}).status_code == 422
    database.reset_engine()
