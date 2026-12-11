"""MCX practice desk: session clock, contracts, the rules, the backtest and the desk on a fake Groww feed.

Practice only: the desk fills locally and has no order path; the fake SDK stands in for Groww's read-only data calls
and fails the test if anything asks it to order.
"""
from __future__ import annotations

import datetime as dt
import inspect
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import routes_mcx
from app.models.database import McxDeskConfig, McxPaperTrade
from app.services import mcx_backtest as mb
from app.services import mcx_contracts as mc
from app.services import mcx_desk as md
from app.services import mcx_market
from app.services import mcx_strategy as ms
from app.services.mcx_market import IST

THU = dt.date(2026, 12, 10)  # a Thursday; New York on standard time, so MCX closes 23:55 IST


def ist(hh: int, mm: int, ss: int = 0, day: dt.date = THU) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, hh, mm, ss, tzinfo=IST)


def cfg(**over) -> SimpleNamespace:
    """The desk's default settings as a plain object, with `over` changed."""
    cols = McxDeskConfig.__table__.columns
    base = {k: cols[k].default.arg for k in md.CONFIG_FIELDS}
    base.update(over)
    return SimpleNamespace(**base)


# ---- clock and contracts -------------------------------------------------------------


def test_session_closes_later_in_us_winter():
    assert mcx_market.close_time(THU) == dt.time(23, 55)
    assert mcx_market.close_time(dt.date(2026, 7, 15)) == dt.time(23, 30)
    assert mcx_market.is_open(ist(9, 0)) and mcx_market.is_open(ist(23, 54))
    assert not mcx_market.is_open(ist(8, 59)) and not mcx_market.is_open(ist(23, 55))
    assert not mcx_market.is_open(dt.datetime(2026, 7, 15, 23, 40, tzinfo=IST))
    assert not mcx_market.is_open(ist(12, 0, day=dt.date(2026, 12, 12)))  # Saturday
    s = mcx_market.status(ist(23, 56))
    assert not s["open"] and s["next_open_ist"] == "2026-12-11 09:00" and s["square_off_ist"] == "23:45"
    assert s["entries_until_ist"] == "23:25"
    assert mcx_market.next_open(ist(23, 0, day=dt.date(2026, 12, 11))).date() == dt.date(2026, 12, 14)
    assert mcx_market.ny_to_ist(THU, dt.time(8, 30)).strftime("%H:%M") == "19:00"
    assert mcx_market.ny_to_ist(dt.date(2026, 7, 15), dt.time(8, 30)).strftime("%H:%M") == "18:00"


ROWS = [("2027-01-19", "CRUDEOIL19JAN27FUT", 100), ("2026-12-18", "CRUDEOIL18DEC26FUT", 100),
        ("2026-11-19", "CRUDEOIL19NOV26FUT", 100)]


def test_contract_pick_rolls_before_expiry():
    c = mc.pick("CRUDEOIL", THU, 5, ROWS)
    assert c.trading_symbol == "CRUDEOIL18DEC26FUT" and c.days_left == 8 and c.multiplier == 100
    assert c.next_symbol == "CRUDEOIL19JAN27FUT" and c.roll_on == "2026-12-13"
    later = mc.pick("CRUDEOIL", dt.date(2026, 12, 14), 5, ROWS)
    assert later.trading_symbol == "CRUDEOIL19JAN27FUT"
    none = mc.pick("CRUDEOIL", THU, 5, None)
    assert none.trading_symbol is None and none.multiplier == 100 and not none.from_list
    odd = mc.pick("GOLDM", THU, 5, [("2027-01-05", "GOLDM05JAN27FUT", 20)])
    assert odd.multiplier == 20 and "differs" in odd.note
    assert mc.parse_symbols("goldm, crudeoil;XYZ goldm") == ["GOLDM", "CRUDEOIL"]
    assert mc.round_tick(330.43, 0.10) == 330.4 and mc.round_tick(5512.4, 1.0, "up") == 5513.0


def test_instrument_list_keeps_mcx_futures(monkeypatch):
    from app.services import instruments

    csv_text = (
        "exchange,exchange_token,trading_symbol,groww_symbol,name,instrument_type,segment,series,isin,"
        "underlying_symbol,underlying_exchange_token,expiry_date,strike_price,lot_size,tick_size,freeze_quantity,"
        "is_reserved,buy_allowed,sell_allowed,internal_trading_symbol,is_intraday\n"
        "MCX,1,CRUDEOIL18DEC26FUT,MCX-CRUDEOIL-18Dec26-FUT,CRUDEOIL,FUT,COMMODITY,,,CRUDEOIL,,2026-12-18,,100,100.0,,,1,1,,1\n"
        "MCX,2,GOLDM05JAN27FUT,MCX-GOLDM-05Jan27-FUT,GOLDM,FUT,COMMODITY,,,GOLDM,,2027-01-05,,10,100.0,,,1,1,,1\n"
        "NSE,3,RELIANCE,NSE-RELIANCE,RELIANCE,EQ,CASH,EQ,INE002A01018,,,,,1,0.1,,,1,1,,1\n"
    )

    class Resp:
        def read(self):
            return csv_text.encode()

    monkeypatch.setattr(instruments.urllib.request, "urlopen", lambda *a, **k: Resp())
    master = instruments.InstrumentMaster()
    assert master.mcx_futures("crudeoil") == [("2026-12-18", "CRUDEOIL18DEC26FUT", 100)]
    assert master.mcx_futures("GOLDM")[0][1] == "GOLDM05JAN27FUT"
    assert master.get("RELIANCE") is not None  # NSE stocks still load


# ---- candles and indicators ------------------------------------------------------------


def bars(closes: list[float], start: dt.datetime, spread: float = 2.0, volume=None) -> pd.DataFrame:
    t0 = int(start.timestamp())
    rows = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i else c
        v = volume[i] if volume is not None else 100.0
        rows.append((t0 + i * 60, prev, max(prev, c) + spread, min(prev, c) - spread, c, v))
    return ms.to_frame(rows)


def test_candles_start_at_nine_and_running_volume_is_differenced():
    frame = bars([100 + i for i in range(12)], ist(9, 0), volume=[10 * (i + 1) for i in range(12)])
    five = ms.resample(frame, 5)
    assert [ms.hhmm(t) for t in five["ts"]] == ["09:00", "09:05", "09:10"]
    assert list(five["volume"]) == [50, 50, 20]  # Groww's running total read as 10 a minute
    assert len(ms.closed_candles(frame, 5, ist(9, 11).timestamp())) == 2
    plain = bars([100.0] * 6, ist(9, 0), volume=[5, 9, 3, 7, 2, 8])
    assert list(ms.bar_volume(plain)) == [5, 9, 3, 7, 2, 8]


def test_triggers_ma_supertrend_and_breakout():
    c0 = cfg(ma_type="SMA", ma_fast=2, ma_slow=4, breakout_candles=5, st_period=3, st_mult=1.0)
    up = ms.Cols(ms.enrich(bars([10.0] * 5 + [9, 8, 7, 12], ist(10, 0), 0.05), c0))
    assert ms.trigger(up, up.n - 1, c0) == "BUY" and ms.bias(up, up.n - 1, c0) == "LONG"
    down = ms.Cols(ms.enrich(bars([10.0] * 5 + [11, 12, 13, 8], ist(10, 0), 0.05), c0))
    assert ms.trigger(down, down.n - 1, c0) == "SELL"
    b = cfg(entry_rule="BREAKOUT", breakout_candles=5)
    brk = ms.Cols(ms.enrich(bars([10.0, 10.2, 9.9, 10.1, 10.0, 10.1, 11.5], ist(10, 0), 0.05), b))
    assert ms.trigger(brk, brk.n - 1, b) == "BUY"
    again = ms.Cols(ms.enrich(bars([10.0, 10.2, 9.9, 10.1, 10.0, 10.1, 11.5, 12.5], ist(10, 0), 0.05), b))
    assert ms.trigger(again, again.n - 1, b) is None  # the second close beyond is not a new breakout
    st = cfg(entry_rule="SUPERTREND", st_period=3, st_mult=1.0)
    flip = ms.Cols(ms.enrich(bars([20 - i for i in range(10)] + [11 + 3 * i for i in range(6)], ist(10, 0), 0.2), st))
    sigs = [ms.trigger(flip, i, st) for i in range(flip.n)]
    assert "BUY" in sigs and sigs.index("BUY") > 9


def test_checks_read_trend_adx_vwap_and_higher_timeframe():
    rising = bars([5000 + i * 3 for i in range(330)], ist(9, 0))
    c0 = cfg(candle_minutes=5, use_htf=True, htf_minutes=60, htf_ma=2)
    candles = ms.resample(rising, 5)
    col = ms.Cols(ms.enrich(candles, c0, base=rising))
    got = {x["key"]: x for x in ms.checks(col, col.n - 1, "LONG", c0)}
    assert set(got) == {"trend", "adx", "vwap", "htf"}
    assert all(x["ok"] for x in got.values()), got
    short = {x["key"]: x["ok"] for x in ms.checks(col, col.n - 1, "SHORT", c0)}
    assert not any(short.values())
    young = ms.Cols(ms.enrich(candles.head(10), c0, base=rising))
    t = {x["key"]: x for x in ms.checks(young, young.n - 1, "LONG", c0)}
    assert not t["trend"]["ok"] and "not formed" in t["trend"]["text"]


# ---- money, stops, decisions --------------------------------------------------------------


def test_charges_size_and_margin():
    # Crude 1 lot 5,500 → 5,550: brokerage 40, CTT 55.5, exchange 23.21, SEBI 1.11, stamp 11, GST 18 % of 64.32.
    assert ms.charges("LONG", 5500, 5550, 100) == pytest.approx(40 + 55.5 + 23.205 + 1.105 + 11 + 0.18 * 64.31, abs=0.02)
    c0 = cfg(risk_per_trade=10_000, max_lots=5)
    assert ms.lots_for(c0, 5500, 20, 100, 35, 1_000_000) == (5, None)  # 2,000 a lot at risk, capped at 5
    lots, note = ms.lots_for(c0, 5500, 20, 100, 35, 400_000)
    assert lots == 2 and "margin" in note  # 1,92,500 a lot of margin
    assert ms.lots_for(c0, 5500, 150, 100, 35, 1_000_000)[0] == 0  # 15,000 a lot is more than 10,000
    assert ms.lots_for(cfg(size_mode="FIXED", fixed_lots=2), 5500, 150, 100, 35, 1_000_000) == (2, None)
    assert ms.margin_for(130_000, 10, 1, 9) == 117_000


def test_stop_target_breakeven_and_trail():
    c0 = cfg(atr_mult=1.5, target_r=2, breakeven_r=1, trail_start_r=1.5, trail_atr=1.5)
    stop, target, risk = ms.initial_levels("LONG", 5500, 10, c0, 1.0)
    assert (stop, target, risk) == (5485, 5530, 15)
    assert ms.initial_levels("SHORT", 5500, 10, c0, 1.0)[:2] == (5515, 5470)
    assert ms.initial_levels("LONG", 5500, None, c0, 1.0) is None
    pos = {"direction": "LONG", "entry_price": 5500, "stop_price": stop, "target_price": target, "stop_stage": "INITIAL",
           "risk": risk, "atr": 10, "best_price": 5500, "cost_unit": 1.4}
    assert ms.advance(pos, 5510, 5505, c0, 1.0) == []  # +10 is under 1R
    notes = ms.advance(pos, 5516, 5510, c0, 1.0)
    assert pos["stop_price"] == 5502 and pos["stop_stage"] == "BREAKEVEN" and "breakeven" in notes[0]
    ms.advance(pos, 5525, 5520, c0, 1.0)  # +25 ≥ 1.5R: trail 15 behind the best
    assert pos["stop_price"] == 5510 and pos["stop_stage"] == "TRAIL"
    ms.advance(pos, 5521, 5515, c0, 1.0)  # a lower high never loosens it
    assert pos["stop_price"] == 5510
    assert ms.hit(pos, 5512, 5531, 5509) == ("TRAIL_STOP", 5510)  # both in one bar: the stop counts first
    assert ms.hit(pos, 5505, 5506, 5500) == ("TRAIL_STOP", 5505)  # opened below the stop: filled at the open
    assert ms.hit(pos, 5528, 5532, 5520) == ("TARGET", 5530)
    assert ms.r_multiple("SHORT", 5500, 5470, 15) == 2.0


def _cross_cols(c0) -> ms.Cols:
    return ms.Cols(ms.enrich(bars([10.0] * 5 + [9, 8, 7, 12], ist(10, 0), 0.05), c0))


def test_decide_refuses_waits_and_reverses():
    base = dict(ma_type="SMA", ma_fast=2, ma_slow=4, use_trend=False, use_adx=False, use_vwap=False)
    col = _cross_cols(cfg(**base))
    i = col.n - 1
    out = ms.decide(col, i, cfg(**base), None, None)
    assert out["signal"] == "BUY" and out["side"] == "LONG" and out["if_blocked"]["left"] == 2
    held_short = ms.decide(col, i, cfg(**base), "SHORT", None)
    assert held_short["close"] and held_short["side"] == "LONG"
    keep = ms.decide(col, i, cfg(**base, exit_on_opposite=False), "SHORT", None)
    assert not keep["close"] and keep["side"] is None
    no_rev = ms.decide(col, i, cfg(**base, reverse_on_signal=False), "SHORT", None)
    assert no_rev["close"] and no_rev["side"] is None
    strict = cfg(**{**base, "use_trend": True, "trend_ma": 8})  # the close 12 is still under EMA 8 (13.2)
    high = ms.Cols(ms.enrich(bars([20.0] * 5 + [9, 8, 7, 12], ist(10, 0), 0.05), strict))
    refused = ms.decide(high, high.n - 1, strict, None, None)
    assert refused["side"] is None and refused["pending"]["side"] == "LONG" and "refused" in refused["why"]
    # A later candle: the refused buy enters once the check agrees, while the averages still point up.
    pend = {"side": "LONG", "left": 2, "ts": 0}
    fresh = ms.decide(col, i, cfg(**base), None, pend)
    assert fresh["side"] == "LONG" and not fresh["late"]  # a fresh signal on the candle takes over
    flat = ms.Cols(ms.enrich(bars([10.0] * 5 + [9, 8, 7, 12, 12.5], ist(10, 0), 0.05), cfg(**base)))
    late = ms.decide(flat, flat.n - 1, cfg(**base), None, pend)
    assert late["side"] == "LONG" and late["late"] and late["if_blocked"]["left"] == 1


def test_news_guard_pause_and_caps():
    c0 = cfg(use_news_guard=True, news_times="08:30", news_guard_min=15)
    wed = dt.date(2026, 12, 9)
    crude = ms.news_windows(wed, "CRUDEOIL", c0)
    assert [w["at"] for w in crude] == ["19:00", "21:00"] and "EIA crude" in crude[1]["label"]
    assert [w["at"] for w in ms.news_windows(wed, "GOLDM", c0)] == ["19:00"]
    assert [w["at"] for w in ms.news_windows(THU, "NATURALGAS", c0)] == ["19:00", "21:00"]
    assert ms.news_windows(dt.date(2026, 12, 12), "GOLDM", c0) == []
    kw = dict(session=True, trades_today=0, symbol_trades=0, open_count=0, halted=None, paused_until=None)
    assert "news guard" in ms.guard(c0, "CRUDEOIL", ist(20, 50, day=wed), **kw)
    assert ms.guard(c0, "CRUDEOIL", ist(21, 16, day=wed), **kw) is None
    assert "entries start" in ms.guard(c0, "GOLDM", ist(9, 10), **kw)
    assert "no new trades after" in ms.guard(c0, "GOLDM", ist(23, 30), **kw)
    assert ms.guard(c0, "GOLDM", ist(23, 30), **{**kw, "session": False}) is None  # simulator at any hour
    assert "limit 10" in ms.guard(c0, "GOLDM", ist(12, 0), **{**kw, "trades_today": 10})
    assert "on GOLDM" in ms.guard(c0, "GOLDM", ist(12, 0), **{**kw, "symbol_trades": 3})
    assert "open" in ms.guard(c0, "GOLDM", ist(12, 0), **{**kw, "open_count": 3})
    losses = [(ist(11, 0), -100.0), (ist(11, 30), -50.0), (ist(12, 0), -10.0)]
    until = ms.pause_until(c0, losses)
    assert until == ist(13, 0) and "paused until 13:00" in ms.guard(c0, "GOLDM", ist(12, 30), **{**kw, "paused_until": until})
    assert ms.pause_until(c0, losses[:2] + [(ist(12, 0), 20.0)]) is None


# ---- backtest -----------------------------------------------------------------------------


def test_backtest_on_simulated_sessions():
    days = mb.weekdays_back(dt.date(2026, 12, 9), 6)
    assert days[0] == dt.date(2026, 12, 2) and len(days) == 6
    tapes = {s: md.sim_sessions(s, days, 7) for s in ("GOLDM", "CRUDEOIL")}
    specs = {s: (mc.SPECS[s].multiplier, mc.SPECS[s].tick, mc.SPECS[s].margin_pct) for s in tapes}
    start = dt.datetime.combine(days[3], dt.time(0), IST).timestamp()
    res = mb.run(cfg(), tapes, specs, start_ts=start)
    tot = res["totals"]
    assert tot["trades"] == len(res["trades"]) and tot["net"] == pytest.approx(sum(t["net"] for t in res["trades"]))
    for t in res["trades"]:
        opened = dt.datetime.fromtimestamp(t["entry_at"] - ms.IST_OFFSET, IST)
        closed = dt.datetime.fromtimestamp(t["exit_at"] - ms.IST_OFFSET, IST)
        assert opened.date() >= days[3] and dt.time(9, 15) <= opened.time() < dt.time(23, 25)
        assert closed.time() <= dt.time(23, 46) and t["reason"] in {
            "TARGET", "STOP_LOSS", "BREAKEVEN_STOP", "TRAIL_STOP", "OPPOSITE_SIGNAL", "SQUARE_OFF", "DAY_LOSS_LIMIT"}
    same = mb.run(cfg(), tapes, specs, start_ts=start)
    assert same["totals"] == tot  # the same candles give the same trades
    capped = mb.run(cfg(max_trades_per_day=1, max_positions=1), tapes, specs, start_ts=start)
    per_day: dict = {}
    for t in capped["trades"]:
        per_day[t["day"]] = per_day.get(t["day"], 0) + 1
    assert all(n <= 1 for n in per_day.values())


# ---- the desk on a fake Groww feed ---------------------------------------------------------


@pytest_asyncio.fixture
async def db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        for model in (McxDeskConfig, McxPaperTrade):
            await conn.run_sync(model.__table__.create)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(md, "async_session", maker)
    monkeypatch.setattr(routes_mcx, "async_session", maker)
    yield maker
    await engine.dispose()


class FakeSdk:
    """Groww's read-only data calls on a fixed tape (bars that have ended by `now`)."""

    tape: list[tuple] = []
    now: float = 0.0
    refuse: str | None = None

    def get_historical_candle_data(self, **kw):
        if self.refuse:
            raise RuntimeError(self.refuse)
        assert kw["exchange"] == "MCX" and kw["segment"] == "COMMODITY" and kw["interval_in_minutes"] == 1
        lo = dt.datetime.strptime(kw["start_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST).timestamp()
        return {"candles": [list(b) for b in self.tape if b[0] >= lo and b[0] + 60 <= self.now]}

    def get_ltp(self, **kw):
        if self.refuse:
            raise RuntimeError(self.refuse)
        past = [b for b in self.tape if b[0] <= self.now]
        return {k: past[-1][4] for k in kw["exchange_trading_symbols"]} if past else {}

    def place_order(self, **kw):  # pragma: no cover - must never be called
        raise AssertionError("the MCX desk must never order")


def crude_tape(closes: list[float], start: dt.datetime) -> list[tuple]:
    t0 = int(start.timestamp())
    out = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i else c
        out.append((t0 + i * 60, prev, max(prev, c) + 2, min(prev, c) - 2, c, 1000 + i))
    return out


SETTINGS = dict(running=True, symbols="CRUDEOIL", candle_minutes=1, ma_type="SMA", ma_fast=3, ma_slow=6,
                use_trend=False, use_adx=False, use_vwap=False, use_news_guard=False, atr_period=3,
                late_entry_candles=0, risk_per_trade=50_000, max_lots=2)


async def make_desk(db, monkeypatch, tape, sdk: FakeSdk | None = None, **over):
    FakeSdk.tape = tape
    FakeSdk.refuse = None
    fake = sdk or FakeSdk()
    monkeypatch.setattr(md, "_groww_sdk", lambda: fake)
    monkeypatch.setattr(md, "_mcx_rows", lambda symbols: {s: ROWS if s == "CRUDEOIL" else [] for s in symbols})
    real_now = md._now_ts
    # The desk's screen reads "today" off the clock: keep it on the test's time, not the wall clock.
    monkeypatch.setattr(md, "_now_ts", lambda: FakeSdk.now or real_now())
    desk = md.McxDesk()
    async with db() as session:
        await session.merge(McxDeskConfig(id=1, **{**SETTINGS, **over}))
        await session.commit()
    return desk


async def at(desk, when: dt.datetime):
    FakeSdk.now = when.timestamp()
    await desk.step(when.timestamp())


async def trades(db) -> list[McxPaperTrade]:
    async with db() as session:
        return list((await session.scalars(select(McxPaperTrade).order_by(McxPaperTrade.id))).all())


DOWN_UP = [5600 - i * 4 for i in range(30)] + [5484 + i * 9 for i in range(60)]


@pytest.mark.asyncio
async def test_groww_feed_buys_the_cross_then_takes_the_target(db, monkeypatch):
    desk = await make_desk(db, monkeypatch, crude_tape(DOWN_UP, ist(9, 0)))
    await at(desk, ist(9, 25, 5))  # first look: nothing traded
    assert desk.feed == "groww" and await trades(db) == []
    assert desk.contracts["CRUDEOIL"].trading_symbol == "CRUDEOIL18DEC26FUT"
    for m in range(26, 60):
        await at(desk, ist(9, m, 5))
    rows = await trades(db)
    assert rows, desk.reads["CRUDEOIL"]
    first = rows[0]
    assert first.direction == "LONG" and first.feed == "groww" and first.contract == "CRUDEOIL18DEC26FUT"
    assert first.entry_reason == "MA_CROSS" and first.trade_day == "2026-12-10" and 1 <= first.lots <= 2
    assert first.initial_stop < first.entry_price < first.target_price and first.margin > 0
    assert first.status == "CLOSED" and first.exit_reason in {"TARGET", "TRAIL_STOP"} and first.pnl > 0
    assert first.charges > 0 and first.r_multiple > 0
    snap = await desk.snapshot()
    assert snap["feed"] == "groww" and snap["commodities"][0]["contract"]["trading_symbol"] == "CRUDEOIL18DEC26FUT"
    assert snap["kpis"]["trades"] == len(rows) and snap["commodities"][0]["read"]["checks"] == []


@pytest.mark.asyncio
async def test_square_off_before_the_close(db, monkeypatch):
    late = ist(22, 30)
    desk = await make_desk(db, monkeypatch, crude_tape(DOWN_UP + [6015] * 40, late), target_r=0, breakeven_r=0,
                           trail_start_r=0, entry_stop_before_min=10)
    await at(desk, ist(22, 55, 5))
    for m in range(56, 60):
        await at(desk, ist(22, m, 5))
    for m in range(0, 46):
        await at(desk, ist(23, m, 5))
    rows = await trades(db)
    assert rows and rows[-1].exit_reason == "SQUARE_OFF" and rows[-1].status == "CLOSED"


@pytest.mark.asyncio
async def test_day_loss_limit_closes_all_and_stops_for_the_day(db, monkeypatch):
    loss = await make_desk(db, monkeypatch, crude_tape(DOWN_UP, ist(9, 0)))
    async with db() as session:
        (await session.get(McxDeskConfig, 1)).daily_loss_limit = 1.0
        session.add(McxPaperTrade(symbol="CRUDEOIL", multiplier=100, lots=1, direction="LONG", entry_price=5600,
                                  stop_price=5000, risk=600, feed="groww", trade_day="2026-12-10",
                                  opened_at=dt.datetime(2026, 12, 10, 3, 40)))
        await session.commit()
    await at(loss, ist(9, 25, 5))
    rows = await trades(db)
    hit = [r for r in rows if r.exit_reason == "DAY_LOSS_LIMIT"]
    assert hit and loss.halted and "loss" in loss.halted["reason"]
    blocked = await loss._entry_block(await loss.config(), "CRUDEOIL", ist(10, 0), ist(10, 0).timestamp())
    assert blocked.startswith("Stopped for the day")


@pytest.mark.asyncio
async def test_refused_groww_runs_on_the_simulator_and_manual_close(db, monkeypatch):
    sdk = FakeSdk()
    desk = await make_desk(db, monkeypatch, crude_tape(DOWN_UP, ist(9, 0)), sdk=sdk)
    FakeSdk.refuse = "403 Forbidden"
    await at(desk, ist(10, 0))
    assert desk._groww_refused_at is not None and "commodity" in desk.feed_note
    await at(desk, ist(10, 0, 10))
    assert desk.feed == "simulated" and desk.prices["CRUDEOIL"] > 0
    snap = await desk.snapshot()
    assert snap["feed"] == "simulated" and "Groww refused" in snap["feed_note"]
    c0 = await desk.config()
    col = desk._cache["CRUDEOIL"][1]
    row, why = await desk.open_trade(c0, "CRUDEOIL", "SHORT", desk.prices["CRUDEOIL"], col, col.n - 1,
                                     {"why": "test", "signal": "SELL", "checks": []}, ist(10, 0, 10))
    assert row is not None, why
    closed = await desk.close_trade(row.id)
    assert closed.status == "CLOSED" and closed.exit_reason == "MANUAL_EXIT" and closed.charges > 0


@pytest.mark.asyncio
async def test_api_config_checks_run_and_backtest(db, monkeypatch):
    monkeypatch.setattr(md, "_groww_sdk", lambda: None)
    app = FastAPI()
    app.include_router(routes_mcx.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        ok = await client.put("/api/mcx/config", json={"symbols": "goldm, silverm", "candle_minutes": 5})
        assert ok.status_code == 200 and ok.json()["symbols"] == ["GOLDM", "SILVERM"] and not ok.json()["running"]
        assert (await client.put("/api/mcx/config", json={"candle_minutes": 7})).status_code == 422
        assert (await client.put("/api/mcx/config", json={"ma_fast": 30, "ma_slow": 21})).status_code == 422
        assert (await client.put("/api/mcx/config", json={"symbols": "BTC"})).status_code == 422
        assert (await client.put("/api/mcx/config", json={"news_times": "8:30, 25:00"})).status_code == 422
        good = await client.put("/api/mcx/config", json={"news_times": "10:00 8:30"})
        assert good.json()["news_times"] == "08:30,10:00"
        assert (await client.put("/api/mcx/config", json={"use_htf": True, "htf_minutes": 30, "candle_minutes": 60})).status_code == 422
        assert (await client.put("/api/mcx/config", json={"square_off_before_min": 40})).status_code == 422
        assert (await client.post("/api/mcx/run", json={"running": True})).json() == {"running": True}
        state = (await client.get("/api/mcx/state")).json()
        assert state["running"] and [c["symbol"] for c in state["commodities"]] == ["GOLDM", "SILVERM"]
        assert {s["symbol"] for s in state["supported"]} >= {"GOLD", "SILVER", "CRUDEOIL", "NATURALGAS"}
        assert (await client.get("/api/mcx/chart?symbol=XYZ")).status_code == 400
        bt = await client.post("/api/mcx/backtest", json={"days": 3})
        assert bt.status_code == 200 and bt.json()["feed"] == "simulated" and len(bt.json()["days"]) == 3
        assert (await client.post("/api/mcx/close-all")).json() == {"closed": 0}


def test_routes_mounted_and_no_order_path():
    from app.main import app

    paths = {getattr(r, "path", "") for r in app.routes}
    assert {"/api/mcx/state", "/api/mcx/config", "/api/mcx/backtest", "/api/mcx/close-all"} <= paths
    source = "".join(inspect.getsource(m) for m in (md, ms, mb, mc, mcx_market, routes_mcx))
    for word in ("place_order", "modify_order", "cancel_order", "place_entry", "place_exit", "place_sl"):
        assert word not in source
