"""Realistic fills for backtests (fill_model.py): learned costs, and every replay fill priced by them."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

import fill_model
from groww_client import IST
from replay import ReplayBroker, ReplayEngine, ReplayFeed, ReplaySession
from tests.test_replay import DAY, _frames, _run_day, _wave_day, db  # noqa: F401 - db is a fixture


@pytest.fixture(autouse=True)
def model_file(tmp_path, monkeypatch):
    monkeypatch.setenv("FILL_MODEL_FILE", str(tmp_path / "fill_model.json"))


def _snap(**stock) -> dict:
    return {
        "v": 1, "learned_at": "2026-12-12T10:00:00+05:30", "y": 0.5, "band": 100.0,
        "defaults": {"spread": 4.0, "entry": None, "exit": None, "stop": None},
        "stocks": {"TCS": [stock.get(k) for k in ("spread", "entry", "exit", "stop", "wait_buy", "wait_sell")]},
    }


# ------------------------------------------------------------------ learning


def test_the_spread_is_read_from_the_bounce_in_the_recorded_seconds():
    rng = np.random.default_rng(7)
    n = 4000
    mid = 1000.0 + np.cumsum(rng.normal(0, 0.02, n))
    px = mid + np.where(rng.random(n) < 0.5, -0.5, 0.5)  # trades at the bid or the ask, ₹1 apart
    bps, changes = fill_model.spread_from_ticks(np.arange(n), px, 0.05)
    assert changes > 1000
    assert bps == pytest.approx(10.0, rel=0.25)  # ₹1 on ₹1,000


def test_too_few_seconds_give_no_spread_and_a_flat_price_at_least_one_tick():
    assert fill_model.spread_from_ticks([0, 1, 2], [100.0, 100.05, 100.0], 0.05) is None
    n = 2000
    px = 100.0 + 0.05 * (np.arange(n) % 2)  # one tick up, one tick down
    bps, _ = fill_model.spread_from_ticks(np.arange(n), px, 0.05)
    assert bps >= 0.05 / 100.0 * 1e4 - 0.01


def test_a_live_gap_counts_against_the_trade_on_either_side():
    assert fill_model.gap_bps("BUY", 100.10, 100.0) == pytest.approx(10.0)
    assert fill_model.gap_bps("SELL", 99.90, 100.0) == pytest.approx(10.0)
    assert fill_model.gap_bps("SELL", 100.10, 100.0) == pytest.approx(-10.0)  # sold better than the price seen
    assert fill_model.gap_bps("BUY", 110.0, 100.0) is None  # a bad record


def test_a_stocks_own_fills_are_pulled_toward_all_stocks():
    assert fill_model.shrunk([], 4.0) == 4.0
    assert fill_model.shrunk([10.0] * 10, 4.0) == pytest.approx(7.0)  # 10 own fills count half
    assert fill_model.shrunk([10.0], None) is None  # one fill and nothing to lean on
    model = fill_model.build(
        {"TCS": (3.0, 900)}, {"TCS": [4.0] * 6, "INFY": [8.0] * 6}, {}, {"TCS": [12.0] * 5}, {"TCS": (50_000, 40_000)},
    )
    assert model["defaults"] == {"spread": 3.0, "entry": 6.0, "exit": None, "stop": 12.0}
    assert 4.0 < model["stocks"]["TCS"]["entry"] < 6.0
    assert model["stocks"]["TCS"]["wait_sell"] == 40_000 and model["stocks"]["INFY"]["spread"] is None
    assert model["summary"]["entry_fills"] == 12 and model["answer"]


def test_learning_on_an_empty_server_saves_plain_defaults_and_the_switch_needs_it(db):  # noqa: F811
    with pytest.raises(ValueError):
        fill_model.set_on(True)
    assert fill_model.snapshot() is None
    model = fill_model.learn()
    assert model["stocks"] == {} and model["defaults"]["spread"] == fill_model.DEFAULT_SPREAD_BPS
    assert fill_model.snapshot() is None  # learned, still off
    assert fill_model.set_on(True)["on"] is True
    assert fill_model.snapshot()["defaults"]["spread"] == fill_model.DEFAULT_SPREAD_BPS


def test_learning_reads_the_recorded_seconds_and_the_live_book(db):  # noqa: F811
    from database import session_factory
    from models import PriceTick, TradeLog

    now = dt.datetime(2026, 12, 11, 15, 0, tzinfo=IST)
    t0 = int(now.timestamp()) - 3600
    with session_factory()() as s:
        side = np.random.default_rng(3).random(1200) < 0.5  # each second's trade at the bid or the ask
        side[600] = True  # the second before the entry: the bid, 999.5
        s.add_all(PriceTick(symbol="TCS", ts=t0 + i, price=1000.0 + (-0.5 if side[i] else 0.5)) for i in range(1200))
        at = dt.datetime.fromtimestamp(t0 + 601, IST).replace(tzinfo=None)  # the second before: 999.5
        out = dt.datetime.fromtimestamp(t0 + 900, IST).replace(tzinfo=None)
        s.add_all(
            TradeLog(
                date="2026-12-11", symbol="TCS", direction="LONG", qty=10, entry_time=at, entry_price=1000.5,
                ma_cross_price=1000.0, atr_at_entry=2.0, sl_trigger_price=998.0, exit_time=out, exit_price=997.0,
                exit_reason="ATR_SL_HIT", mode="LIVE", gross_pnl=-35.0, net_pnl=-40.0,
            )
            for _ in range(6)
        )
        s.commit()
    model = fill_model.learn(now)
    row = model["stocks"]["TCS"]
    assert row["spread"] == pytest.approx(10.0, rel=0.3)
    assert row["entry_n"] == 6 and row["entry"] == pytest.approx(10.0, rel=0.05)  # 1000.5 paid, 999.5 seen
    assert row["stop_n"] == 6 and row["stop"] == pytest.approx(10.0, rel=0.05)  # sold ₹1 under the 998 trigger
    assert model["summary"]["from_seconds"] == 6


# ------------------------------------------------------------------ the price of a fill


def test_a_buy_pays_more_and_a_sell_gets_less_by_half_the_spread():
    model = fill_model.Model(_snap(spread=10.0))
    buy, bps = model.fill("TCS", "BUY", 1, 1000.0, "entry")
    sell, _ = model.fill("TCS", "SELL", 1, 1000.0, "exit")
    assert bps == pytest.approx(5.0)
    assert buy == pytest.approx(1000.5) and sell == pytest.approx(999.5)
    # a stock the model never saw: the usual spread
    other, bps = model.fill("INFY", "BUY", 1, 1000.0, "entry")
    assert bps == pytest.approx(2.0) and other > 1000.0


def test_the_learned_live_gap_replaces_the_half_spread_when_it_is_larger():
    model = fill_model.Model(_snap(spread=4.0, entry=9.0, exit=1.0))
    assert model.cost_bps("TCS", "BUY", 1, "entry") == pytest.approx(9.0)
    assert model.cost_bps("TCS", "SELL", 1, "exit") == pytest.approx(2.0)  # never under half the spread


def test_a_bigger_order_costs_more_by_volume_and_by_the_waiting_quantity():
    model = fill_model.Model(_snap(spread=4.0, wait_buy=10_000, wait_sell=2_000))
    ctx = {"range_bps": 10.0, "vol": 5_000.0}
    small = model.cost_bps("TCS", "BUY", 50, "entry", ctx)
    big = model.cost_bps("TCS", "BUY", 5_000, "entry", ctx)
    # volume: 0.5 x 10 x sqrt(50 / 5000) = 0.5; waiting: 50 of the 2,000 to sell = 1.25; the larger counts
    assert small == pytest.approx(2.0 + 1.25)
    assert big == pytest.approx(2.0 + 50.0)  # more than all the sell orders waiting: the whole band's half
    # a sell meets the buy orders, which are deeper here
    assert model.cost_bps("TCS", "SELL", 5_000, "exit", ctx) == pytest.approx(2.0 + 25.0)
    assert model.cost_bps("TCS", "BUY", 10**9, "entry", ctx) <= fill_model.MAX_COST_BPS


def test_a_stop_fills_from_its_trigger_but_from_the_price_after_a_gap():
    model = fill_model.Model(_snap(spread=10.0))
    # a long's stop at 998: the replay saw 996.5 on its step; the price traded through 998 on the way
    px, bps = model.fill("TCS", "SELL", 10, 996.5, "stop", {"through": True}, trigger=998.0)
    assert bps == pytest.approx(10.0)  # a stop pays the whole spread
    assert px == pytest.approx(997.0)
    # the stock opened below the stop: it fills where it opened, less the same slip
    px, _ = model.fill("TCS", "SELL", 10, 990.0, "stop", {"through": False}, trigger=998.0)
    assert px == pytest.approx(989.0)
    # a trigger on the wrong side of the price is never used to give a better fill than the stop
    px, _ = model.fill("TCS", "SELL", 10, 999.0, "stop", {"through": True}, trigger=998.0)
    assert px < 999.0 and px > 997.5


def _minute(day, hh, mm, o, h, low, c, cum):
    t = dt.datetime.combine(day, dt.time(hh, mm), tzinfo=IST)
    return {"ts": int(t.timestamp()), "open": o, "high": h, "low": low, "close": c, "volume": cum}


def test_the_feed_tells_a_touch_from_a_gap_and_reads_range_and_volume():
    rows = [_minute(DAY, 9, 15 + i, 100.0, 100.2, 99.8, 100.0, 1000 * (i + 1)) for i in range(10)]
    rows.append(_minute(DAY, 9, 25, 100.0, 100.1, 97.0, 97.5, 12_000))  # falls through 99 inside the minute
    rows.append(_minute(DAY, 9, 26, 95.0, 95.5, 94.5, 95.0, 13_000))  # opens far below 96.5: a gap
    feed = ReplayFeed({"TCS": pd.DataFrame(rows)}, dt.datetime.combine(DAY, dt.time(9, 25, 30), tzinfo=IST))
    ctx = feed.fill_context("TCS", trigger=99.0)
    assert ctx["vol"] == pytest.approx(1000.0) and ctx["range_bps"] == pytest.approx(40.0)
    assert ctx["through"] is True
    feed.clock = dt.datetime.combine(DAY, dt.time(9, 26, 0), tzinfo=IST)
    assert feed.fill_context("TCS", trigger=96.5)["through"] is False
    assert feed.fill_context("NOPE") == {}


# ------------------------------------------------------------------ in the replay


async def _play(model: dict | None) -> tuple[list, ReplayEngine]:
    from database import session_factory
    from models import TradeLog

    clock = dt.datetime.combine(DAY, dt.time(9, 15), tzinfo=IST)
    engine = ReplayEngine(ReplayFeed(_frames(), clock), ["TCS"])
    if model is not None:
        engine.broker.fills = fill_model.Model(model)
    engine.load_config()
    await engine.tick(clock)
    engine.hold_for_next_cross(["TCS"])
    engine.status = "RUNNING"
    await _run_day(engine, dt.time(15, 20))
    with session_factory()() as s:
        rows = s.query(TradeLog).filter(TradeLog.id > engine._min_trade_id).order_by(TradeLog.id).all()  # noqa: SLF001
    return rows, engine


@pytest.mark.asyncio
async def test_every_fill_of_a_replayed_day_is_priced_by_the_model(db):  # noqa: F811
    plain, engine = await _play(None)
    assert plain and engine.broker.fill_tally.fills == 0
    priced, engine = await _play(_snap(spread=20.0))
    assert priced
    tally = engine.broker.fill_tally.as_dict()
    # every entry and every exit went through the model
    assert tally["fills"] == 2 * len(priced)
    assert tally["by"]["entry"]["fills"] == len(priced) and tally["by"]["entry"]["cost"] > 0
    first, same = priced[0], plain[0]
    assert (first.direction, first.entry_time) == (same.direction, same.entry_time)
    worse = first.entry_price - same.entry_price if first.direction == "LONG" else same.entry_price - first.entry_price
    assert worse == pytest.approx(same.entry_price * 10 / 1e4, abs=0.2)  # half of 20 bps + its size, onto a tick


@pytest.mark.asyncio
async def test_a_replayed_stop_fills_as_a_stop_and_other_brokers_are_untouched(db):  # noqa: F811
    feed = ReplayFeed(_frames(), dt.datetime.combine(DAY, dt.time(10), tzinfo=IST))
    broker = ReplayBroker(feed)
    ltp, _ = feed.quote("TCS")
    assert (await broker.place_exit("TCS", "SELL", 10, ltp)).fill_price == pytest.approx(round(ltp, 2), abs=0.05)
    broker.fills = fill_model.Model(_snap(spread=20.0))
    broker.note_exit("TCS", "ATR_SL_HIT", ltp + 5.0)
    stop = (await broker.place_exit("TCS", "SELL", 10, ltp)).fill_price
    assert stop < ltp  # a stop: the whole spread under the price (the trigger was not traded through)
    assert ltp - stop == pytest.approx(ltp * 20 / 1e4, abs=0.25)
    plain_exit = (await broker.place_exit("TCS", "SELL", 10, ltp)).fill_price  # the hint is used once
    assert ltp - plain_exit == pytest.approx(ltp * 10 / 1e4, abs=0.25)
    assert broker.fill_tally.as_dict()["by"]["stop"]["fills"] == 1


@pytest.mark.asyncio
async def test_a_run_keeps_the_model_it_played_with_and_what_it_cost(db, monkeypatch):  # noqa: F811
    import replay as replay_mod
    from database import session_factory
    from models import ReplayRun

    mon, tue = dt.date(2026, 9, 28), dt.date(2026, 9, 29)

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        return pd.concat([_wave_day(d) for d in (dt.date(2026, 9, 25), mon, tue)]).reset_index(drop=True)

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(10, 30))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)

    async def play() -> dict:
        session = ReplaySession()
        await session.begin(object(), ["TCS"], mon, dt.time(9, 15), 1_000_000, end_day=tue,
                            settings={"qty": 10, "stop_type": "ATR"})
        for _ in range(600):
            await asyncio.sleep(0.05)
            if session.status in ("FINISHED", "ERROR"):
                break
        assert session.status == "FINISHED", session.error
        with session_factory()() as s:
            run = s.get(ReplayRun, session.info()["run_id"])
            return {"settings": json.loads(run.settings), "view": replay_mod.get_run(run.id)}

    off = await play()
    assert "fill_model" not in off["settings"] and off["view"]["fills"] is None

    fill_model.learn()
    fill_model.set_on(True)
    on = await play()
    assert on["settings"]["fill_model"]["defaults"]["spread"] == fill_model.DEFAULT_SPREAD_BPS
    assert set(on["settings"]["fill_cost"]) <= {mon.isoformat(), tue.isoformat()} and on["settings"]["fill_cost"]
    fills = on["view"]["fills"]
    assert fills["fills"] > 0 and fills["cost"] > 0
    assert "stocks" not in on["view"]["settings"]["fill_model"]  # the page gets the summary, not the table
    assert on["view"]["totals"]["gross"] < off["view"]["totals"]["gross"]
