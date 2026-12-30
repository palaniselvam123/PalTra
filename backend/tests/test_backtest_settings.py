"""Each bot's Backtest copy of its settings (backtest_settings.py): backtests read it, the live bot never does."""
import datetime as dt

import pytest

import backtest_settings
from replay import ReplayEngine, ReplayFeed
from tests.test_replay import DAY, IST, _frames, db  # noqa: F401 - db is a fixture


def _set(bot, **values):
    from database import session_factory
    from models import BotConfig

    with session_factory()() as s:
        row = s.get(BotConfig, backtest_settings.live_id(bot))
        for k, v in values.items():
            setattr(row, k, v)
        s.commit()


def test_the_copy_keeps_exactly_what_copy_settings_never_copies():
    from main import COPY_SKIP

    assert backtest_settings.KEEP_LIVE == COPY_SKIP - {"stock_settings"}


def test_no_copy_means_the_live_settings(db):  # noqa: F811
    live = {"qty": 25, "trade_symbols": "TCS"}
    assert not backtest_settings.exists(1)
    assert backtest_settings.overlay(1, live) is live
    assert backtest_settings.differences(1, {"qty"}) == {"exists": False, "fields": [], "stocks": []}
    assert backtest_settings.overlay(6, live) is live  # the MCX replay ("bot 6") has no copy


def test_a_backtest_reads_the_copy_and_the_trade_list_stays_live(db):  # noqa: F811
    from database import session_factory
    from models import BotConfig

    _set(1, qty=25, trade_symbols="TCS", trade_sources='{"TCS": "Manual"}')
    clock = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)
    assert ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"]).load_config().qty == 25  # no copy yet: live
    assert backtest_settings.ensure(1) is True and backtest_settings.ensure(1) is False
    with session_factory()() as s:
        row = s.get(BotConfig, backtest_settings.row_id(1))
        assert row.qty == 25 and row.trade_symbols == "" and row.trading_mode == "PAPER"
        row.qty, row.stop_type = 100, "TSL"
        s.commit()
    backtest_settings.touched(1)
    cfg = ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"]).load_config()
    assert cfg.qty == 100 and cfg.stop_type == "TSL"
    from main import engine

    assert engine.load_config().qty == 25  # the live bot never reads the copy
    applied = backtest_settings.apply(engine.load_config(), 1)
    assert applied.qty == 100 and applied.trade_symbols == "TCS" and applied.bot_name == engine.load_config().bot_name
    diff = backtest_settings.differences(1, {"qty", "stop_type", "sma_fast"})
    assert {d["field"]: (d["live"], d["backtest"]) for d in diff["fields"]} == {"qty": (25, 100), "stop_type": ("ATR", "TSL")}
    assert backtest_settings.remove(1) is True and not backtest_settings.exists(1)
    assert ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"]).load_config().qty == 25


def test_api_two_tabs_and_copy_both_ways(db):  # noqa: F811
    from fastapi.testclient import TestClient

    from main import app, engine

    _set(1, qty=25)
    c = TestClient(app)
    assert c.get("/api/backtest-settings/1").json()["exists"] is False
    got = c.get("/api/backtest-settings/1/config").json()  # opening the Backtest tab makes the copy
    assert got["qty"] == 25 and c.get("/api/backtest-settings/1").json() == {"bot": 1, "exists": True, "fields": [], "stocks": []}
    r = c.put("/api/backtest-settings/1/config", json={"qty": 100, "atr_multiplier": 2.0})
    assert r.status_code == 200, r.text
    assert r.json()["qty"] == 100 and c.get("/api/config").json()["qty"] == 25
    r = c.put("/api/backtest-settings/1/config/stock/SBIN", json={"qty": 7})
    assert r.status_code == 200, r.text
    view = c.get("/api/backtest-settings/1").json()
    assert {d["field"] for d in view["fields"]} == {"qty", "atr_multiplier"}
    assert view["stocks"] == [{"symbol": "SBIN", "field": "qty", "live": None, "backtest": 7}]
    # Backtest → Live: the live bot now trades what was tested.
    r = c.post("/api/backtest-settings/1/copy", json={"to": "live"})
    assert r.status_code == 200, r.text
    assert engine.load_config().qty == 100 and c.get("/api/config/stock/SBIN").json()["own"] == {"qty": 7}
    assert c.get("/api/backtest-settings/1").json()["fields"] == []
    # Live → Backtest after a live change.
    assert c.put("/api/config", json={"qty": 40}).status_code == 200
    assert c.post("/api/backtest-settings/1/copy", json={"to": "backtest"}).status_code == 200
    assert c.get("/api/backtest-settings/1/config").json()["qty"] == 40
    assert c.get("/api/backtest-settings/9").status_code == 404
    assert c.delete("/api/backtest-settings/1").json()["removed"] is True


def test_copying_onto_a_live_bot_asks_first(db):  # noqa: F811
    from fastapi.testclient import TestClient

    from main import app

    _set(1, trading_mode="LIVE")
    c = TestClient(app)
    c.get("/api/backtest-settings/1/config")
    assert c.put("/api/backtest-settings/1/config", json={"qty": 5}).status_code == 200  # the copy is practice only
    assert c.post("/api/backtest-settings/1/copy", json={"to": "live"}).status_code == 409
    _set(1, trading_mode="PAPER")
