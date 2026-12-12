"""Per-stock day net and day loss (stock_day_net.py): the stock-wise safety net card's rule played by the bot. A stock's
day P&L (closed today + open, before charges) at or under its net, or its day loss, closes it and stops it for the
day. PAPER only: exits are recorded, nothing is ordered."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import stock_day_net
from tests.test_day_target import _engine

def _at(eng, hour: int, minute: int) -> None:
    import datetime as dt

    eng._now = lambda: dt.datetime(2026, 11, 12, hour, minute, 5)


CFG = SimpleNamespace(symbol="SHREECEM", stock_day_net=True, stock_day_net_start=20_000, stock_day_net_keep=70,
                      stock_day_net_start2=0, stock_day_net_keep2=75, stock_day_loss=10_000)


def test_the_rule_is_the_cards():
    # Net from ₹20,000, keep 70 %: a day whose best was ₹50,000 closes at ₹35,000.
    assert stock_day_net.verdict(40_000, 50_000, CFG) is None
    assert stock_day_net.verdict(35_000, 50_000, CFG) == (stock_day_net.NET_REASON, 35_000)
    assert stock_day_net.verdict(5_000, 15_000, CFG) is None, "the net has not started below ₹20,000"
    assert stock_day_net.verdict(-10_000, 0, CFG) == (stock_day_net.LOSS_REASON, -10_000)
    two = SimpleNamespace(**{**vars(CFG), "stock_day_net_start2": 60_000, "stock_day_net_keep2": 90})
    # Past the second step (₹60,000) it keeps 90 %: the net sits at ₹90,000 of a ₹1,00,000 best.
    assert stock_day_net.verdict(95_000, 100_000, two) is None and stock_day_net.verdict(90_000, 100_000, two)
    assert not stock_day_net.on(SimpleNamespace())


@pytest.mark.asyncio
async def test_closed_trades_count_and_the_stock_stops_for_the_day():
    eng, calls = _engine("LONG", 1000.0)
    eng.status = "RUNNING"
    eng.positions["SHREECEM"].qty = 1000
    eng._stock_day_gross["SHREECEM"] = 30_000.0  # an earlier trade today made ₹30,000
    _at(eng, 10, 0)
    eng.ltp = 1020.0  # +₹20,000 open: the day is at ₹50,000
    await eng._watch_stock_day(CFG)
    assert calls == [] and eng._stock_day_best["SHREECEM"] == 50_000
    _at(eng, 10, 1)
    eng.ltp = 1005.0  # the day falls to ₹35,000 = 70 % of its best
    await eng._watch_stock_day(CFG)
    assert calls == [(1005.0, stock_day_net.NET_REASON)]
    # No new entry on it for the rest of the day.
    assert "done for today" in eng._stock_day_hit(CFG)


@pytest.mark.asyncio
async def test_a_day_loss_closes_and_blocks_and_a_new_day_starts_fresh():
    eng, calls = _engine("SHORT", 1000.0)
    eng.status = "RUNNING"
    eng.positions["SHREECEM"].qty = 1000
    eng._stock_day_gross["SHREECEM"] = -6_000.0
    _at(eng, 10, 0)
    eng.ltp = 1003.0  # −₹3,000 open: day −₹9,000, under the ₹10,000 day loss
    await eng._watch_stock_day(CFG)
    assert calls == []
    _at(eng, 10, 1)
    eng.ltp = 1004.0  # day −₹10,000
    await eng._watch_stock_day(CFG)
    assert calls == [(1004.0, stock_day_net.LOSS_REASON)]
    assert eng._stock_day_hit(CFG) is not None
    import datetime as dt
    eng._session_date = "2000-01-01"
    eng._roll_session(dt.datetime(2026, 12, 14, 9, 20))
    assert eng._stock_day_hit(CFG) is None


@pytest.mark.asyncio
async def test_judged_once_a_minute_like_the_cards_points():
    """A spike inside a minute (a backtest walks each minute's low and high) neither raises the best nor closes."""
    eng, calls = _engine("SHORT", 1000.0)
    eng.positions["SHREECEM"].qty = 1000
    _at(eng, 14, 30)
    eng.ltp = 990.0  # +₹10,000 at the minute's first price: the point the card sees
    await eng._watch_stock_day(CFG)
    eng.ltp = 900.0  # +₹1,00,000 for a moment inside the same minute
    await eng._watch_stock_day(CFG)
    eng.ltp = 960.0
    await eng._watch_stock_day(CFG)
    assert calls == [] and eng._stock_day_best["SHREECEM"] == 10_000
    _at(eng, 14, 31)
    eng.ltp = 960.0  # +₹40,000 at the next minute: a new best, still held
    await eng._watch_stock_day(CFG)
    assert calls == [] and eng._stock_day_best["SHREECEM"] == 40_000


def test_a_flat_stock_whose_closed_trades_reach_the_loss_is_refused():
    eng, _calls = _engine("LONG", 1000.0)
    eng._stock_day_gross["SHREECEM"] = -12_000.0
    assert "day loss" in eng._stock_day_hit(CFG)
    assert eng._stock_day_hit(SimpleNamespace(symbol="SBIN")) is None  # off on a stock without it


def test_api_saves_the_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    import main

    with TestClient(main.app) as client:
        got = client.get("/api/bots/2/config").json()
        assert got["stock_day_net"] is False and got["stock_day_loss"] == 0
        body = {"stock_day_net": True, "stock_day_net_start": 20000, "stock_day_net_keep": 70, "stock_day_loss": 5000}
        assert client.put("/api/bots/2/config/stock/SBIN", json=body).status_code == 200
        assert client.put("/api/bots/2/config", json={"stock_day_net_keep": 150}).status_code == 422
    database.reset_engine()
