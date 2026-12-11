"""Whipsaw and give-back guards (whipsaw_guard.py): don't chase, setup failed exit, peak guard."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace as NS

import pandas as pd
import pytest

import whipsaw_guard as wg
from groww_client import IST
from tests.test_setups import DAY, OPENING, _bars, _flat, _put, _raw, _set, eng  # noqa: F401

SPAN = 300  # 5-minute candles


def _closed(ohlc, start=dt.time(9, 15)):
    rows = _bars(DAY, start, ohlc)
    return pd.DataFrame(rows)


def _with_forming(ohlc):
    return _closed([*ohlc, ohlc[-1]])


def test_settings_are_bounded_and_off_by_default():
    blank = NS()
    assert not wg.stretch_on(blank) and not wg.fail_on(blank) and not wg.peak_on(blank)
    assert wg.stretch_line(NS(stretch_line="nope")) == "FAST" and wg.stretch_max(NS(stretch_max_atr=99)) == 10.0
    assert wg.fail_level(NS(fail_level="medium")) == "MEDIUM" and wg.fail_candles(NS(fail_candles=500)) == 30
    assert wg.fail_buffer(NS(fail_buffer_atr=-1)) == 0.0 and wg.peak_keep(NS(peak_keep=5)) == 10.0
    assert wg.peak_min(NS()) == 1.5 and wg.peak_climax(NS()) == 2.0 and wg.peak_stretch(NS()) == 2.5


def test_dont_chase_refuses_a_close_far_beyond_the_fast_sma():
    cfg = NS(use_stretch=True, stretch_line="FAST", stretch_max_atr=1.5, sma_fast=3, sma_slow=6)
    calm = _flat(20)
    # A close just above the line passes.
    ok = _with_forming(calm + [(100.0, 100.4, 99.9, 100.3)])
    assert wg.stretch_reason(ok, "LONG", cfg) is None
    assert "ATR from SMA 3" in wg.stretch_passed(ok, "LONG", cfg)
    # A big run far above SMA 3 is a chase for a buy, but not a reason to refuse a sell.
    run = _with_forming(calm + [(100, 101.5, 99.9, 101.4), (101.4, 103.2, 101.3, 103.0), (103, 105.1, 102.9, 105.0)])
    why = wg.stretch_reason(run, "LONG", cfg)
    assert why and why.startswith("Stretch:") and "don't chase" in why
    assert wg.stretch_reason(run, "SHORT", cfg) is None
    # Too few candles refuses like the other checks.
    assert "not enough candles" in wg.stretch_reason(_with_forming(calm[:5]), "LONG", cfg)


def test_setup_failed_closes_on_a_close_back_under_the_signal_candle():
    cfg = NS(fail_exit=True, fail_level="SIGNAL", fail_candles=3, fail_buffer_atr=0.0, sma_fast=3, sma_slow=6)
    bars = _flat(20) + [(100.0, 101.0, 99.8, 100.9)]  # the signal candle, low 99.8
    entry_ts = int(dt.datetime.combine(DAY, dt.time(9, 15), tzinfo=IST).timestamp()) + SPAN * len(bars) + 5
    held = _closed(bars + [(100.9, 101.2, 100.2, 100.4)])
    assert wg.fail_verdict(held, "LONG", cfg, SPAN, entry_ts) == (False, "")
    failed = _closed(bars + [(100.9, 101.0, 99.5, 99.6)])
    hit, why = wg.fail_verdict(failed, "LONG", cfg, SPAN, entry_ts)
    assert hit and "signal candle's low 99.80" in why
    # A sell is judged against the signal candle's high.
    assert wg.fail_verdict(_closed(bars + [(100.9, 101.3, 100.8, 101.2)]), "SHORT", cfg, SPAN, entry_ts)[0]
    # After the first N candles the rule no longer looks.
    late = _closed(bars + [(100.9, 101, 100.5, 100.6)] * 3 + [(100.6, 100.7, 99.0, 99.1)])
    assert wg.fail_verdict(late, "LONG", cfg, SPAN, entry_ts) == (False, "")
    assert wg.fail_verdict(late, "LONG", NS(**{**vars(cfg), "fail_candles": 0}), SPAN, entry_ts)[0]
    # A buffer lets a close just under the low through.
    loose = NS(**{**vars(cfg), "fail_buffer_atr": 2.0})
    assert wg.fail_verdict(failed, "LONG", loose, SPAN, entry_ts) == (False, "")


def test_setup_failed_on_the_middle_sma():
    cfg = NS(fail_exit=True, fail_level="MEDIUM", fail_candles=0, fail_buffer_atr=0.0, sma_fast=3, sma_slow=6,
             sma_medium=4)
    bars = [(100 + i * 0.5, 100.6 + i * 0.5, 99.8 + i * 0.5, 100.5 + i * 0.5) for i in range(12)]
    entry_ts = int(dt.datetime.combine(DAY, dt.time(9, 15), tzinfo=IST).timestamp()) + SPAN * len(bars) + 5
    hit, why = wg.fail_verdict(_closed(bars + [(106, 106.1, 103.0, 103.2)]), "LONG", cfg, SPAN, entry_ts)
    assert hit and "SMA 4" in why


def test_peak_sign_and_floor():
    cfg = NS(peak_guard=True, peak_min_atr=1.5, peak_climax_atr=2.0, peak_stretch_atr=0.0, peak_keep=80, sma_fast=3)
    calm = _closed(_flat(20, wiggle=0.25))
    assert wg.peak_sign(calm, "LONG", cfg) is None
    climax = _closed(_flat(20, wiggle=0.25) + [(100, 102.5, 99.9, 102.4)])
    assert "climax candle" in wg.peak_sign(climax, "LONG", cfg)
    assert wg.peak_sign(climax, "SHORT", cfg) is None  # a green climax is not a peak for a short
    stretched = NS(**{**vars(cfg), "peak_climax_atr": 0.0, "peak_stretch_atr": 2.0})
    assert "beyond SMA 3" in wg.peak_sign(climax, "LONG", stretched)
    assert wg.peak_floor("LONG", 100.0, 110.0, cfg) == pytest.approx(108.0)
    assert wg.peak_floor("SHORT", 100.0, 90.0, cfg) == pytest.approx(92.0)
    assert wg.hit("LONG", 107.9, 108.0) and not wg.hit("SHORT", 91.9, 92.0)


# ------------------------------------------------------------------ the engine
UP = OPENING + [(100.8, 101.2, 100.4, 101.0), (101.0, 102.2, 100.9, 102.0)]  # the last one is the signal candle


async def _enter(eng):
    from strategy_engine import _cfg_for

    cfg = eng.load_config()
    eng.status = "RUNNING"
    frame = _put(eng, _raw(UP))
    eng.clock = dt.datetime.combine(DAY, dt.time(9, 40, 5), tzinfo=IST)
    await eng._setup_entry_pass("ACME", frame, cfg, eng.clock)
    pos = eng.positions["ACME"]
    eng._focus, eng.ltp = "ACME", float(pos.entry_price)
    return pos, _cfg_for(cfg, "ACME")


@pytest.mark.asyncio
async def test_engine_closes_a_failed_setup(eng):
    import database
    from models import TradeLog
    from strategy_engine import SNAPSHOT_FIELDS, STOCK_FIELDS

    assert {"use_stretch", "fail_exit", "fail_level", "peak_guard", "peak_keep"} <= set(STOCK_FIELDS)
    assert "peak_climax_atr" in SNAPSHOT_FIELDS
    _set(setup_entry="ORB", setup_trend=False, setup_vol_mult=0.0, fail_exit=True, fail_level="SIGNAL", fail_candles=3)
    pos, symbol_cfg = await _enter(eng)
    # A candle that holds above the signal candle's low (100.9) keeps the trade.
    _put(eng, _raw(UP + [(102.0, 102.3, 101.2, 101.4)]))
    await eng._watch_setup_failed(symbol_cfg)
    assert "ACME" in eng.positions
    # The next one closes back under it: the setup failed.
    _put(eng, _raw(UP + [(102.0, 102.3, 101.2, 101.4), (101.4, 101.5, 100.3, 100.5)]))
    eng.ltp = 100.5
    await eng._watch_setup_failed(symbol_cfg)
    assert "ACME" not in eng.positions
    with database.session_factory()() as db:
        assert db.query(TradeLog).order_by(TradeLog.id.desc()).first().exit_reason == "SETUP_FAILED"


@pytest.mark.asyncio
async def test_engine_peak_guard_keeps_most_of_the_profit(eng):
    import database
    from models import TradeLog

    _set(setup_entry="ORB", setup_trend=False, setup_vol_mult=0.0, peak_guard=True, peak_min_atr=1.0,
         peak_climax_atr=2.0, peak_stretch_atr=0.0, peak_keep=80)
    pos, symbol_cfg = await _enter(eng)
    pos.atr_at_entry = 0.5
    entry = float(pos.entry_price)
    # A tall green candle well in profit: a sign of a peak arms the guard.
    climax = UP + [(102.0, 104.6, 101.9, 104.5)]
    _put(eng, _raw(climax))
    pos.high, eng.ltp = 104.6, 104.5
    await eng._watch_peak_guard(symbol_cfg)
    assert "ACME" in eng.positions and pos.pk_note.startswith("climax candle")
    floor = entry + 0.8 * (104.6 - entry)
    assert "peak guard on" in eng._signals["ACME"]
    # The price falls back to the floor: closed with most of the profit.
    eng.ltp = floor - 0.05
    await eng._watch_peak_guard(symbol_cfg)
    assert "ACME" not in eng.positions
    with database.session_factory()() as db:
        assert db.query(TradeLog).order_by(TradeLog.id.desc()).first().exit_reason == "PEAK_GUARD"


@pytest.mark.asyncio
async def test_engine_peak_guard_waits_for_profit_and_a_sign(eng):
    _set(setup_entry="ORB", setup_trend=False, setup_vol_mult=0.0, peak_guard=True, peak_min_atr=6.0,
         peak_climax_atr=2.0, peak_stretch_atr=0.0, peak_keep=80)
    pos, symbol_cfg = await _enter(eng)
    pos.atr_at_entry = 0.5
    _put(eng, _raw(UP + [(102.0, 104.6, 101.9, 104.5)]))
    pos.high, eng.ltp = 104.6, 104.5
    await eng._watch_peak_guard(symbol_cfg)  # about 2.6 profit is under 6 ATR (3.0): not armed
    assert pos.pk_note == ""
    eng.ltp = 102.1
    await eng._watch_peak_guard(symbol_cfg)
    assert "ACME" in eng.positions


def test_entry_block_reads_dont_chase():
    from strategy_engine import _entry_block

    cfg = NS(use_stretch=True, stretch_line="FAST", stretch_max_atr=1.0, sma_fast=3, sma_slow=6)
    run = _with_forming(_flat(20) + [(100, 101.5, 99.9, 101.4), (101.4, 103.2, 101.3, 103.0), (103, 105.1, 102.9, 105.0)])
    assert "Stretch" in (_entry_block(run, "LONG", cfg) or "")
    assert _entry_block(run, "LONG", NS(**{**vars(cfg), "use_stretch": False})) in (None, "")


def test_api_saves_the_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app

    with TestClient(app) as client:
        first = client.get("/api/config").json()
        assert first["use_stretch"] is False and first["stretch_line"] == "FAST" and first["stretch_max_atr"] == 1.5
        assert first["fail_exit"] is False and first["fail_level"] == "SIGNAL" and first["fail_candles"] == 3
        assert first["peak_guard"] is False and first["peak_keep"] == 85.0
        body = client.put("/api/config", json={"use_stretch": True, "stretch_line": "SLOW", "stretch_max_atr": 2,
                                               "fail_exit": True, "fail_level": "MEDIUM", "fail_candles": 0,
                                               "peak_guard": True, "peak_keep": 90}).json()
        assert body["use_stretch"] and body["stretch_line"] == "SLOW" and body["stretch_max_atr"] == 2
        assert body["fail_level"] == "MEDIUM" and body["fail_candles"] == 0 and body["peak_keep"] == 90
        assert client.put("/api/config", json={"fail_level": "NOPE"}).status_code == 422
        assert client.put("/api/config", json={"peak_keep": 100}).status_code == 422
    database.reset_engine()
