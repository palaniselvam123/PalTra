"""Bot-ready scan: the bot's own entry mode is read (candle colour, fresh SMA cross) and "enter as soon as armed"."""
from __future__ import annotations

import datetime as dt

import pytest

import bot_scan
from groww_client import IST
from tests.test_arm_entry import FLAT_THEN_RISE, _engine
from tests.test_stack_entry import FALL, RISE, _frame

DAY = dt.date(2026, 9, 29)
NOW = dt.datetime.combine(DAY, dt.time(11, 0), tzinfo=IST)
PLAIN = dict(stack_entry=False, stack_only=False, arm_entry=False)


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_SCAN_FILE", str(tmp_path / "bot_scan.json"))
    bot_scan._ARMED.clear()
    bot_scan.recent.clear()


def _quote(eng, closes):
    frame = _frame(closes)

    async def refresh(symbol):
        return float(frame["close"].iloc[-1]), frame, "TEST"

    eng.broker.refresh = refresh
    return frame


@pytest.mark.asyncio
async def test_a_candle_colour_bot_is_read_on_its_last_closed_colour_candle_and_its_checks(monkeypatch, tmp_path):
    eng, database = await _engine(monkeypatch, tmp_path, NOW, entry_mode="COLOUR", pattern_tf=5, **PLAIN)
    up = eng.ready_read("ACME", _frame(RISE))
    assert up["ready"] is True and up["side"] == "LONG" and "candle colour" in up["signal"] and "green" in up["signal"]
    down = eng.ready_read("ACME", _frame(FALL))
    assert down["ready"] is True and down["side"] == "SHORT" and "red" in down["signal"]
    # A side asked for (the Trend quality auto-arm's "would the bot trade it now?") must be the colour's side.
    assert "candle colour points down" in eng.ready_read("ACME", _frame(FALL), side="UP")["why"]
    # No colour (a flat candle) = not ready, with the reason.
    flat = eng.ready_read("ACME", _frame([100.0] * 31))
    assert flat["ready"] is False and "no candle colour" in flat["why"]
    # A ticked entry check still decides (VWAP on the trade's side, as apply_signal reads it).
    monkeypatch.setattr("strategy_engine._entry_block", lambda *a, **k: "VWAP: close under VWAP")
    refused = eng.ready_read("ACME", _frame(RISE))
    assert refused["ready"] is False and refused["side"] == "LONG" and refused["why"] == "VWAP: close under VWAP"
    rules = bot_scan.rules(eng.load_config())
    assert rules["mode"] == "COLOUR" and rules["candle"] == 5 and rules["read"] and "5-minute candle green" in rules["signal"]
    database.reset_engine()


@pytest.mark.asyncio
async def test_gap_mode_is_still_not_read(monkeypatch, tmp_path):
    eng, database = await _engine(monkeypatch, tmp_path, NOW, use_gap_mode=True, **PLAIN)
    got = eng.ready_read("ACME", _frame(RISE))
    assert got["ready"] is False and "not read" in got["why"]
    assert bot_scan.rules(eng.load_config())["read"] is False
    database.reset_engine()


@pytest.mark.asyncio
async def test_only_a_fresh_cross_counts_when_asked(monkeypatch, tmp_path):
    import arm_entry
    from indicators import enrich

    eng, database = await _engine(monkeypatch, tmp_path, NOW, **PLAIN)
    frame = _frame(FLAT_THEN_RISE)
    age = arm_entry.side_age(enrich(frame, 3, 6, 14, None))
    assert age and age > 3  # the SMAs went up when the rise began
    assert eng.ready_read("ACME", frame)["ready"] is True  # the SMAs' side is enough by default
    got = eng.ready_read("ACME", frame, cross_within=age)
    assert got["ready"] is True and got["cross_age"] == age and f"crossed {age} candle(s) ago" in got["signal"]
    late = eng.ready_read("ACME", frame, cross_within=age - 1)
    assert late["ready"] is False and f"crossed {age} candles ago" in late["why"]
    assert f"within the last {age} closed" in bot_scan.rules(eng.load_config(), age)["signal"]
    assert bot_scan.clean({"cross_within": 99, "enter": 1}).cross_within == bot_scan.CROSS_MAX
    assert bot_scan.clean({}).enter is False and bot_scan.clean({}).cross_within == 0
    database.reset_engine()


@pytest.mark.asyncio
async def test_ready_order_enters_at_once_only_while_still_ready(monkeypatch, tmp_path):
    from models import TradeLog
    from strategy_engine import ForceRefused

    eng, database = await _engine(monkeypatch, tmp_path, NOW, entry_mode="COLOUR", pattern_tf=5, **PLAIN)
    _quote(eng, [100.0] * 31)
    with pytest.raises(ForceRefused, match="no longer ready"):
        await eng.ready_order("ACME")
    assert "ACME" not in eng.positions
    eng.status = "STOPPED"
    _quote(eng, RISE)
    with pytest.raises(ForceRefused, match="stopped"):
        await eng.ready_order("ACME")
    eng.status = "RUNNING"
    result = await eng.ready_order("ACME")
    assert result.startswith("opened") and eng.positions["ACME"].direction == "LONG", result
    with database.session_factory()() as db:
        assert db.query(TradeLog).one().entry_reason == "BOT_READY"
    with pytest.raises(ForceRefused, match="already held"):
        await eng.ready_order("ACME")
    database.reset_engine()


@pytest.mark.asyncio
async def test_ready_order_follows_the_bots_flip(monkeypatch, tmp_path):
    eng, database = await _engine(monkeypatch, tmp_path, NOW, flip_orders=True, **PLAIN)
    _quote(eng, RISE)
    await eng.ready_order("ACME")
    assert eng.positions["ACME"].direction == "SHORT"  # a buy signal on a flipped bot sells, as its own signal would
    database.reset_engine()


@pytest.mark.asyncio
async def test_auto_arm_enters_each_newly_armed_stock_when_the_switch_is_on():
    rows = [{"symbol": "AAA", "ready": True, "side": "LONG"}, {"symbol": "BBB", "ready": True, "side": "SHORT"},
            {"symbol": "HAVE", "ready": True, "side": "LONG"}]
    asked, said = [], []

    async def bots():
        return {1: {"bot": 1, "name": "Bot 1", "mode": "PAPER", "armed": ["HAVE"]}}

    async def arm(bot, symbol, source):
        return None

    async def enter(bot, symbol, cross_within):
        asked.append((bot, symbol, cross_within))
        return (symbol == "AAA"), ("opened LONG" if symbol == "AAA" else "no longer ready — VWAP")

    async def notify(text):
        said.append(text)

    bot_scan.save({"arm": True})
    rec = await bot_scan.after_scan(rows, 1, bots=bots, arm=arm, now=NOW, check_market=False, enter=enter)
    assert rec["armed"] == ["AAA", "BBB"] and rec["entered"] == [] and asked == []  # off by default: arming only
    bot_scan._ARMED.clear()
    bot_scan.save({"enter": True, "cross_within": 3})
    rec = await bot_scan.after_scan(rows, 1, bots=bots, arm=arm, now=NOW, check_market=False, enter=enter,
                                    notify=notify)
    # Only stocks this run armed are entered; one already on the list is left to the bot.
    assert asked == [(1, "AAA", 3), (1, "BBB", 3)]
    assert [(e["symbol"], e["placed"]) for e in rec["entered"]] == [("AAA", True), ("BBB", False)]
    assert "Entered at once: AAA" in said[0] and "Not entered" in said[0] and "BBB" in said[0]
