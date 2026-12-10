"""Bot-ready scan (bot_scan.py): stocks the bot would trade now, from the bot's own settings; auto-arm."""
from __future__ import annotations

import asyncio
import datetime as dt
from types import SimpleNamespace as NS

import pytest

import bot_scan
from groww_client import IST
from tests.test_arm_entry import FLAT_THEN_RISE
from tests.test_stack_entry import RISE, _frame

DAY = dt.date(2026, 9, 29)
NOW = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_SCAN_FILE", str(tmp_path / "bot_scan.json"))
    bot_scan._ARMED.clear()
    bot_scan.recent.clear()


def test_settings_are_cleaned_and_kept():
    s = bot_scan.load()
    assert (s.bot, s.lists, s.auto, s.arm, s.every_min) == (1, ["fno"], False, False, 5)
    s = bot_scan.save({"bot": 9, "lists": ["nifty50", "junk"], "every_min": 7, "arm": True, "arm_max_day": 999})
    assert (s.bot, s.lists, s.every_min, s.arm, s.arm_max_day) == (1, ["nifty50"], 5, True, 50)
    assert bot_scan.load().arm is True
    assert bot_scan.due(bot_scan.Settings(auto=True, every_min=5), 0, 100)
    assert not bot_scan.due(bot_scan.Settings(auto=True, every_min=5), 100, 200)
    assert not bot_scan.due(bot_scan.Settings(auto=False), 0, 10_000)


def test_rules_say_what_the_bot_asks_for():
    cfg = NS(sma_fast=9, sma_slow=50, sma_medium=21, stack_entry=True, stack_widen=2, stack_min_gap=0.15, stack_third=50,
             use_vwap=True, use_rsi=True, use_cvd=True, candle_minutes=5)
    r = bot_scan.rules(cfg)
    assert "9 / 21 / 50" in r["signal"] and "widening 2" in r["signal"] and "0.15%" in r["signal"]
    assert r["checks"] == ["price on the trade's side of VWAP", "RSI in range", "cumulative delta"] and r["candle"] == 5
    plain = bot_scan.rules(NS(sma_fast=9, sma_slow=21, candle_minutes=1))
    assert plain["signal"] == "SMA 9 on the trade's side of SMA 21" and plain["checks"] == []


@pytest.mark.asyncio
async def test_a_pass_lists_ready_first_and_survives_a_bad_stock():
    sc = bot_scan.BotScanner()
    seen = []

    async def read(symbol):
        if symbol == "BAD":
            raise RuntimeError("no candles")
        return {"side": "LONG", "ready": symbol == "ZED", "why": None if symbol == "ZED" else "VWAP", "signal": "x",
                "price": 10.0}

    async def done(rows, bot):
        seen.append((bot, [r["symbol"] for r in rows]))

    sc.on_done = done
    sc.start(["abc", "BAD", "ZED", "abc"], read, bot=2, bot_name="Bot 2", mode="PAPER", rules={})
    await sc._task
    snap = sc.snapshot()
    assert [r["symbol"] for r in snap["rows"]] == ["ZED", "ABC", "BAD"] and snap["ready"] == 1
    assert snap["failed"] == 1 and "could not be read" in snap["rows"][2]["why"] and not snap["running"]
    assert seen == [(2, ["ZED", "ABC", "BAD"])]
    with pytest.raises(ValueError):
        sc.start([], read, bot=1, bot_name="Bot 1", mode="PAPER", rules={})


@pytest.mark.asyncio
async def test_auto_arm_arms_ready_stocks_once_within_the_limit_and_never_a_live_bot():
    rows = [{"symbol": "AAA", "ready": True, "side": "LONG"}, {"symbol": "BBB", "ready": True, "side": "SHORT"},
            {"symbol": "CCC", "ready": False, "side": "LONG"}, {"symbol": "DDD", "ready": True, "side": "LONG"},
            {"symbol": "HAVE", "ready": True, "side": "LONG"}]
    calls = []
    mode = {"m": "PAPER"}

    async def bots():
        return {1: {"bot": 1, "name": "Bot 1", "mode": mode["m"], "armed": ["HAVE"]}}

    async def arm(bot, symbol, source):
        calls.append((bot, symbol, source))
        return None

    # Off: nothing.
    assert await bot_scan.after_scan(rows, 1, bots=bots, arm=arm, now=NOW, check_market=False) is None
    bot_scan.save({"arm": True, "arm_max_day": 2, "side": "LONG"})
    rec = await bot_scan.after_scan(rows, 1, bots=bots, arm=arm, now=NOW, check_market=False)
    assert rec["armed"] == ["AAA", "DDD"] and rec["already"] == ["HAVE"]
    assert calls == [(1, "AAA", bot_scan.SOURCE_CHIP), (1, "DDD", bot_scan.SOURCE_CHIP)]
    # The same stocks are not armed twice a day; another bot's pass is not this scan's bot.
    assert await bot_scan.after_scan(rows, 1, bots=bots, arm=arm, now=NOW, check_market=False) is None
    assert await bot_scan.after_scan(rows, 3, bots=bots, arm=arm, now=NOW, check_market=False) is None
    # A LIVE bot is never auto-armed.
    bot_scan._ARMED.clear()
    mode["m"] = "LIVE"
    rec = await bot_scan.after_scan(rows, 1, bots=bots, arm=arm, now=NOW, check_market=False)
    assert rec["armed"] == [] and "LIVE" in rec["error"] and len(calls) == 2


@pytest.mark.asyncio
async def test_the_bots_own_reading_picks_the_side_and_says_why_not(monkeypatch, tmp_path):
    from tests.test_arm_ready import _engine

    eng, database = await _engine(monkeypatch, tmp_path)
    got = eng.ready_read("ACME", _frame(RISE))
    assert got["ready"] is True and got["side"] == "LONG" and got["why"] is None and got["price"]
    got = eng.ready_read("ACME", _frame(FLAT_THEN_RISE))
    assert got["ready"] is False and "three-SMA entry not ready" in got["why"]
    monkeypatch.setattr("strategy_engine.market_is_open", lambda now=None: False)
    assert eng.ready_read("ACME", _frame(RISE))["why"] == "the market is closed"
    assert eng.ready_read("ACME", _frame(RISE), hours=False)["ready"] is True
    database.reset_engine()


def test_api_scans_with_the_bots_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    import main
    import strategy_lab

    async def tape(symbol, first, last, fetch, today=None):
        return _frame(RISE)

    monkeypatch.setattr(strategy_lab, "load_tape", tape)
    # Read as after hours whatever the clock says: in market hours before 09:20 the scan stops at "before 09:20"
    # without a side (CI ran at 09:19 IST once and this failed).
    monkeypatch.setattr(main, "market_is_open", lambda *a, **k: False)
    with TestClient(main.app) as client:
        view = client.get("/api/bot-scan").json()
        assert view["settings"]["bot"] == 1 and view["rows"] == [] and view["bot_rules"]["signal"]
        saved = client.put("/api/bot-scan/settings", json={"bot": 1, "arm": True, "every_min": 3}).json()
        assert saved["settings"]["arm"] is True and saved["settings"]["every_min"] == 3
        assert client.put("/api/bot-scan/settings", json={"every_min": 7}).status_code == 422
        assert client.post("/api/bot-scan/start", json={"symbols": ["ACME", "ZED"]}).status_code == 200
        for _ in range(100):
            view = client.get("/api/bot-scan").json()
            if not view["running"] and view["rows"]:
                break
            import time

            time.sleep(0.05)
        assert [r["symbol"] for r in view["rows"]] == ["ACME", "ZED"] and view["rows"][0]["side"] in ("LONG", "SHORT")
    database.reset_engine()
