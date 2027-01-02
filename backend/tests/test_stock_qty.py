"""Each stock's own quantity as one list (stock_qty.py). Practice only; no order reaches Groww."""
from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace as NS

import pytest

import stock_qty
from groww_client import IST
from indicators import enrich
from strategy_engine import _cfg_for
from tests.test_sma_atr_terminal import _tape, api  # noqa: F401
from tests.test_stock_settings import engine  # noqa: F401

URL = "/api/config/stock-qty"


def test_many_quantities_in_one_save_keep_the_stocks_other_settings(api):  # noqa: F811
    api.put("/api/config", json={"qty": 100})
    api.put("/api/config/stock/TCS", json={"use_rsi": True})
    out = api.put(URL, json={"changes": {"boschltd": 500, "MRF": 2, "TCS": 100}})
    assert out.status_code == 200, out.text
    body = out.json()
    # 100 is the bot's own number too: kept, so it stays when the bot's quantity changes.
    assert body["stock_settings"] == {"TCS": {"use_rsi": True, "qty": 100}, "BOSCHLTD": {"qty": 500}, "MRF": {"qty": 2}}
    assert body["qty"] == 100 and body["qty_list"] == ["BOSCHLTD", "MRF", "TCS"]
    api.put("/api/config/stock/TCS", json={"qty": 100, "use_vwap": True})   # the stock's own form sends it back unchanged
    api.put("/api/config", json={"qty": 40})
    assert api.get("/api/config/stock/TCS").json()["qty"] == 100 and api.get("/api/config/stock/INFY").json()["qty"] == 40
    gone = api.put(URL, json={"changes": {"TCS": None, "MRF": None}}).json()
    assert "qty" not in gone["stock_settings"]["TCS"] and "MRF" not in gone["stock_settings"]
    assert gone["qty_list"] == ["BOSCHLTD"] and api.get("/api/config/stock/TCS").json()["qty"] == 40


def test_one_bad_line_saves_nothing(api, monkeypatch):  # noqa: F811
    for changes in ({"TCS": 5, "no name": 5}, {"TCS": 5, "MRF": 0}, {"TCS": 5, "MRF": 100_001}):
        assert api.put(URL, json={"changes": changes}).status_code == 400
    monkeypatch.setattr(stock_qty, "_known", lambda: {"TCS", "BOSCHLTD"})
    bad = api.put(URL, json={"changes": {"TCS": 5, "BOSCH": 5}})
    assert bad.status_code == 400 and "BOSCH" in bad.json()["detail"]
    assert api.get("/api/config").json()["stock_settings"] == {}


def test_each_bot_and_the_backtest_copy_have_their_own_list(api):  # noqa: F811
    assert api.put("/api/bots/4/config/stock-qty", json={"changes": {"BOSCHLTD": 500}}).status_code == 200
    assert api.put("/api/backtest-settings/4/config/stock-qty", json={"changes": {"BOSCHLTD": 50}}).status_code == 200
    assert api.get("/api/config").json()["stock_settings"] == {}
    assert api.get("/api/bots/4/config").json()["stock_settings"] == {"BOSCHLTD": {"qty": 500}}
    assert api.get("/api/backtest-settings/4/config").json()["stock_settings"] == {"BOSCHLTD": {"qty": 50}}


def test_a_live_bot_asks_first(api):  # noqa: F811
    import database
    from models import BotConfig

    with database.session_factory()() as s:
        s.get(BotConfig, 1).trading_mode = "LIVE"
        s.commit()
    assert api.put(URL, json={"changes": {"MRF": 2}}).status_code == 409
    assert api.put(URL, json={"changes": {"MRF": 2}, "confirm_live": True}).json()["stock_settings"] == {"MRF": {"qty": 2}}


def test_an_open_trade_keeps_its_quantity():
    row = NS(qty=100, qty_list="", stock_settings=json.dumps({"TCS": {"qty": 20}}))
    with pytest.raises(stock_qty.HeldError, match="TCS"):
        stock_qty.apply(row, {"TCS": 30, "MRF": 2}, {"TCS": 20}, check_list=False)
    assert json.loads(row.stock_settings) == {"TCS": {"qty": 20}} and row.qty_list == ""
    stock_qty.apply(row, {"TCS": 20, "MRF": 2}, {"TCS": 20}, check_list=False)   # unchanged for the open trade
    assert row.qty_list == "MRF,TCS"


def test_the_wallets_auto_quantity_leaves_a_typed_stock_alone(api, monkeypatch):  # noqa: F811
    import main
    import paper_wallet

    monkeypatch.setattr(paper_wallet, "auto_plan", lambda: {"free": 100_000.0, "pct": 10.0, "margin_pct": 20.0})
    monkeypatch.setattr(main, "news_prices", lambda names: {n: 100.0 for n in names})
    api.put(URL, json={"changes": {"MRF": 2}})
    sized = api.post("/api/trade-symbols", json={"symbol": "MRF", "armed": True}).json()["auto_qty"]
    assert sized["qty"] is None and "keeps its own" in sized["note"]
    assert api.post("/api/trade-symbols", json={"symbol": "INFY", "armed": True}).json()["auto_qty"]["qty"] == 500
    own = api.get("/api/config").json()
    assert own["stock_settings"]["MRF"]["qty"] == 2 and own["qty_list"] == ["MRF"]


@pytest.mark.asyncio
async def test_the_order_uses_it_even_after_a_split(engine, monkeypatch):  # noqa: F811
    """A typed quantity wins over the special quantity after a split; other stocks are unchanged."""
    import split_qty

    monkeypatch.setattr(split_qty, "factor", lambda *a, **k: 20.0)
    cfg = engine.load_config()
    cfg.use_adx_filter = cfg.use_vwap = False
    cfg.qty, cfg.split_qty = 25, "TIMES"
    stock_qty.apply(cfg, {"BOSCHLTD": 300}, {}, check_list=False)
    frame = enrich(_tape([200.0] * 24 + [100.0, 100.0]))
    now = dt.datetime(2026, 9, 30, 11, 0, tzinfo=IST)
    for name in ("BOSCHLTD", "OTHER"):
        await engine.apply_signal("BULLISH", frame, _cfg_for(cfg, name), now)
    assert engine.positions["BOSCHLTD"].qty == 300 and engine.positions["OTHER"].qty == 500
