"""MCX practice desk: auto-trades MCX commodity futures (gold, silver, crude oil, natural gas, base metals) with
practice money, by the rules in `mcx_strategy.py`. India time.

**No order path.** Every fill is a local `McxPaperTrade` row at the desk's last price: nothing here calls Groww's order
API or any other broker. Groww is only read (prices and candles) with the desk's own login.

**Prices**: with a Groww login on the desk (and the feed setting on Auto), each armed commodity's month to trade
(`mcx_contracts.pick`, from Groww's instrument list) is read every pass: its last price, and its 1-minute candles every
`BARS_EVERY_SEC`. Groww's calls wait while the live bots are rate-limited (`groww_pressure`): real money first. When
Groww refuses MCX prices (no commodity access on the account, no login), the desk runs on a built-in simulator and asks
Groww again every `GROWW_RETRY_SEC`; it changes feed only once Groww answers. The simulator trades at any hour when
`sim_any_hour` is on (MCX's session times then do not apply), so the desk can be tried at any time.

**One pass** (every `POLL_SEC`): open trades first (the stop, the target, breakeven and the trailing stop on the last
price; the square-off before the close; a trade left from an earlier day is closed), then the day's loss limit / profit
target over closed (after charges) plus open P&L (all trades closed and no new ones that day), then each armed commodity:
on a newly closed candle the rules (`mcx_strategy.decide`) and the guards (`mcx_strategy.guard`: entry hours, the news
guard, the loss-streak pause, trade caps) decide; a refused signal may still enter within `late_entry_candles`. A signal
already on the tape when the desk first sees a commodity is not traded. A stale Groww price (no new minute for
`STALE_SEC`) opens nothing.

Open trades are managed only on the feed they were opened on: a feed change closes the other feed's trades at that
feed's last price (`FEED_CHANGE`), and after a restart simulated trades close at their entry (`RESTART`), since the
simulator starts again.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import os
import random
import time
import zlib
from collections import deque

import numpy as np
import pandas as pd
from sqlalchemy import select

from app.models.database import McxDeskConfig, McxPaperTrade, async_session
from app.services import mcx_market
from app.services import mcx_strategy as ms
from app.services.mcx_contracts import SPECS, SUPPORTED, Contract, parse_symbols, pick, round_tick
from app.services.mcx_market import IST

POLL_SEC = 5.0
START_DELAY_SEC = 25
BARS_EVERY_SEC = 30.0
IDLE_REFRESH_SEC = 60.0
HISTORY_DAYS = 5  # calendar days of 1-minute candles read at first (Monday morning still sees Thursday and Friday)
STALE_SEC = 180  # Groww feed: no new trade when the newest minute candle is older than this
GROWW_RETRY_SEC = 600  # after Groww refused MCX prices, ask again this often
GROWW_TIMEOUT_SEC = 20
MAX_TAPE = 8000  # 1-minute bars kept per commodity
ENRICH_TAIL = 700  # candles enriched per read


class GrowwFeedError(Exception):
    pass


# ---- simulated feed -------------------------------------------------------------------


class SimFeed:
    """Random-walk 1-minute bars per commodity, with trends that turn every so often (no login needed). Prices start
    near each commodity's usual level and move on its tick."""

    def __init__(self, seed: int | None = None):
        self._seed = seed
        self._bars: dict[str, list[dict]] = {}
        self._cur: dict[str, dict] = {}
        self._rng: dict[str, random.Random] = {}
        self._drift: dict[str, tuple[float, int]] = {}

    def _rand(self, symbol: str) -> random.Random:
        if symbol not in self._rng:
            base = zlib.crc32(symbol.encode()) + (0 if self._seed is None else self._seed)
            self._rng[symbol] = random.Random(base)
        return self._rng[symbol]

    def _step(self, symbol: str, price: float, minute: int) -> float:
        spec = SPECS[symbol]
        rng = self._rand(symbol)
        drift, until = self._drift.get(symbol, (0.0, 0))
        if minute >= until:
            drift = rng.choice([-1, 1]) * rng.uniform(0.05, 0.35) * spec.sim_vol
            until = minute + rng.randint(30, 150)
            self._drift[symbol] = (drift, until)
        return max(spec.tick * 10, price * math.exp(drift + rng.gauss(0, spec.sim_vol)))

    def _bar(self, symbol: str, minute: int, price: float) -> tuple[dict, float]:
        spec = SPECS[symbol]
        rng = self._rand(symbol)
        o = price
        c = self._step(symbol, price, minute)
        hi = max(o, c) * (1 + abs(rng.gauss(0, spec.sim_vol * 0.4)))
        lo = min(o, c) * (1 - abs(rng.gauss(0, spec.sim_vol * 0.4)))
        t = spec.tick
        bar = {"ts": minute * 60, "open": round_tick(o, t), "high": round_tick(hi, t, "up"), "low": round_tick(lo, t, "down"),
               "close": round_tick(c, t), "volume": float(rng.randint(50, 900))}
        bar["high"] = max(bar["high"], bar["open"], bar["close"])
        bar["low"] = min(bar["low"], bar["open"], bar["close"])
        return bar, c

    def _start(self, symbol: str, now_min: int) -> None:
        price = SPECS[symbol].sim_price
        bars = []
        for m in range(now_min - 4 * 1440, now_min):
            bar, price = self._bar(symbol, m, price)
            bars.append(bar)
        self._bars[symbol] = bars
        p = bars[-1]["close"]
        self._cur[symbol] = {"ts": now_min * 60, "open": p, "high": p, "low": p, "close": p, "volume": 0.0, "_raw": price}

    def tick(self, symbols: list[str], now: float) -> None:
        now_min = int(now // 60)
        for symbol in symbols:
            if symbol not in SPECS:
                continue
            if symbol not in self._bars:
                self._start(symbol, now_min)
            spec = SPECS[symbol]
            cur = self._cur[symbol]
            while cur["ts"] // 60 < now_min:  # the minute ended: keep it, start the next
                raw = cur.pop("_raw", cur["close"])
                self._bars[symbol].append(dict(cur))
                minute = cur["ts"] // 60 + 1
                if minute < now_min:  # a minute nobody watched: walk it in one bar
                    bar, raw = self._bar(symbol, minute, raw)
                    cur = {**bar, "_raw": raw}
                else:
                    p = cur["close"]
                    cur = {"ts": minute * 60, "open": p, "high": p, "low": p, "close": p, "volume": 0.0, "_raw": raw}
            rng = self._rand(symbol)
            raw = cur.get("_raw", cur["close"])
            raw = raw * math.exp(rng.gauss(0, spec.sim_vol * 0.35)) if cur["volume"] else self._step(symbol, raw, now_min)
            price = round_tick(raw, spec.tick)
            cur.update(close=price, high=max(cur["high"], price), low=min(cur["low"], price),
                       volume=cur["volume"] + rng.randint(5, 60), _raw=raw)
            self._cur[symbol] = cur
            del self._bars[symbol][:-MAX_TAPE]

    def frame(self, symbol: str) -> pd.DataFrame:
        rows = list(self._bars.get(symbol, []))
        if symbol in self._cur:
            rows.append({k: v for k, v in self._cur[symbol].items() if k != "_raw"})
        return ms.to_frame([(r["ts"], r["open"], r["high"], r["low"], r["close"], r["volume"]) for r in rows])

    def price(self, symbol: str) -> float | None:
        cur = self._cur.get(symbol)
        return cur["close"] if cur else None


def sim_sessions(symbol: str, days: list[dt.date], seed: int = 7) -> pd.DataFrame:
    """Simulated 1-minute bars over MCX's session hours on `days` (for a backtest without Groww)."""
    feed = SimFeed(seed=seed)
    price = SPECS[symbol].sim_price
    rows = []
    for day in days:
        start, end = mcx_market.session(day)
        first = int(start.timestamp() // 60)
        last = int(end.timestamp() // 60)
        for minute in range(first, last):
            bar, price = feed._bar(symbol, minute, price)
            rows.append((bar["ts"], bar["open"], bar["high"], bar["low"], bar["close"], bar["volume"]))
    return ms.to_frame(rows)


# ---- Groww (read-only) -----------------------------------------------------------------


def _groww_sdk():
    from app.services.options import _groww_sdk as sdk

    return sdk()


def _mcx_rows(symbols: list[str]) -> dict[str, list[tuple[str, str, int]]]:
    """Blocking: each underlying's MCX futures from Groww's public instrument list."""
    from app.services.instruments import instrument_master

    return {s: instrument_master.mcx_futures(s) for s in symbols}


def _mcx_rows_cached(symbols: list[str]) -> dict[str, list[tuple[str, str, int]]] | None:
    """The same, only when the list is already in memory (no download)."""
    from app.services.instruments import instrument_master

    if instrument_master._stale():  # noqa: SLF001 - a peek, never a download here
        return None
    return {s: instrument_master.mcx_futures(s) for s in symbols}


def _ist_naive(ts: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(ts, IST).replace(tzinfo=None)


def groww_candles(sdk, trading_symbol: str, start_ts: float, end_ts: float) -> pd.DataFrame:
    """Blocking: Groww's 1-minute candles of an MCX contract, in 7-day pieces. Read-only."""
    from groww_client import _parse_candles

    frames = []
    cursor = start_ts
    while cursor < end_ts:
        stop = min(cursor + 7 * 86400, end_ts)
        raw = sdk.get_historical_candle_data(
            trading_symbol=trading_symbol,
            exchange="MCX",
            segment="COMMODITY",
            start_time=_ist_naive(cursor).strftime("%Y-%m-%d %H:%M:%S"),
            end_time=_ist_naive(stop).strftime("%Y-%m-%d %H:%M:%S"),
            interval_in_minutes=1,
            timeout=15,
        )
        part = _parse_candles(raw, limit=None)
        if not part.empty:
            frames.append(part)
        cursor = stop
    if not frames:
        return ms.to_frame([])
    joined = pd.concat(frames)
    return ms.to_frame(joined[["ts", "open", "high", "low", "close", "volume"]].itertuples(index=False, name=None))


def _price_in(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if value > 0 else None
    if isinstance(value, dict):
        for key in ("ltp", "last_price", "lastPrice"):
            v = value.get(key)
            if isinstance(v, (int, float)) and v > 0:
                return float(v)
    return None


def groww_ltp(sdk, trading_symbols: list[str]) -> dict[str, float]:
    """Blocking: last prices of MCX contracts {trading symbol: price}. Read-only."""
    keys = tuple(f"MCX_{s}" for s in trading_symbols)
    raw = sdk.get_ltp(exchange_trading_symbols=keys, segment="COMMODITY", timeout=6)
    data = raw.get("payload", raw) if isinstance(raw, dict) and "payload" in raw else raw
    out: dict[str, float] = {}
    if isinstance(data, dict):
        for s, key in zip(trading_symbols, keys):
            price = _price_in(data.get(key))
            if price:
                out[s] = price
    return out


def _why(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    if "forbidden" in text.lower() or "403" in text:
        return f"Groww refused MCX data ({text[:150]}). Commodity prices need the commodity segment on the Groww account."
    return f"Groww: {text[:200]}"


# ---- the desk ---------------------------------------------------------------------------


def _now_ts() -> float:
    return time.time()


def _utc(ts: float) -> dt.datetime:
    """Naive UTC (how the trade table stores times)."""
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).replace(tzinfo=None)


def _cfg_sig(cfg) -> tuple:
    return tuple(getattr(cfg, k) for k in (
        "candle_minutes", "entry_rule", "ma_type", "ma_fast", "ma_slow", "breakout_candles", "st_period", "st_mult",
        "trend_ma", "atr_period", "use_htf", "htf_minutes", "htf_ma",
    ))


class McxDesk:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.sim = SimFeed()
        self._sim_born = _utc(_now_ts())
        self.feed: str | None = None
        self.feed_note: str | None = None
        self._groww_ok_at: float | None = None
        self._groww_refused_at: float | None = None
        self._minute: dict[str, pd.DataFrame] = {}
        self._minute_sym: dict[str, str] = {}
        self._bars_at: dict[str, float] = {}
        self._idle_at = 0.0
        self.prices: dict[str, float] = {}
        self._last_price: dict[tuple[str, str], float] = {}
        self.contracts: dict[str, Contract] = {}
        self._contracts_key: tuple | None = None
        self._seen: dict[str, int] = {}
        self._pending: dict[str, dict] = {}
        self.reads: dict[str, dict] = {}
        self._cache: dict[str, tuple] = {}
        self.halted: dict | None = None
        self.error: str | None = None
        self.wait_note: str | None = None
        self.last_pass: str | None = None
        self.events: deque[dict] = deque(maxlen=150)
        self._clock: float | None = None  # the pass's time (a test passes its own)
        self._bt_lock = asyncio.Lock()

    # -- lifecycle --
    def start(self) -> None:
        # MCX_DESK=off (the tests set it) keeps the loop from touching the desk DB on a test's short-lived loop.
        if os.environ.get("MCX_DESK", "on").strip().lower() == "off":
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(START_DELAY_SEC)
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                self.error = f"{type(exc).__name__}: {str(exc)[:200]}"
            await asyncio.sleep(POLL_SEC)

    def now(self) -> float:
        return self._clock if self._clock is not None else _now_ts()

    def note(self, text: str, level: str = "INFO") -> None:
        at = dt.datetime.fromtimestamp(self.now(), IST).strftime("%H:%M:%S")
        self.events.appendleft({"at": at, "level": level, "text": text})

    async def config(self) -> McxDeskConfig:
        async with async_session() as session:
            row = await session.get(McxDeskConfig, 1)
            if row is None:
                row = McxDeskConfig(id=1)
                session.add(row)
                await session.commit()
                await session.refresh(row)
            return row

    # -- feed --
    def _session_rules(self, cfg) -> bool:
        """MCX's session times apply (always on Groww's feed; on the simulator unless it trades at any hour)."""
        return self.feed == "groww" or not cfg.sim_any_hour

    def _open_now(self, cfg, when: dt.datetime) -> bool:
        return mcx_market.is_open(when) if self._session_rules(cfg) else True

    async def _choose_feed(self, cfg, armed: list[str], now: float) -> str:
        if (cfg.feed_pref or "AUTO") == "SIMULATED":
            self.feed_note = "Simulated prices (chosen in Settings)."
            return "simulated"
        if _groww_sdk() is None:
            self.feed_note = ("No Groww login on the desk, so simulated prices. Log in to Groww (Settings → Broker keys) "
                              "for real MCX prices.")
            return "simulated"
        if self._groww_refused_at is None:
            return "groww"
        if now - self._groww_refused_at < GROWW_RETRY_SEC:
            return "simulated"
        # Ask Groww again before changing feed, so a refusal never flips the desk back and forth.
        try:
            await self._probe_groww(armed)
            self._groww_refused_at = None
            return "groww"
        except Exception as exc:  # noqa: BLE001 - still refused
            self._groww_refused_at = now
            self.feed_note = f"{_why(exc)} Simulated prices for now; the desk asks Groww again every {GROWW_RETRY_SEC // 60} minutes."
            return "simulated"

    async def _probe_groww(self, armed: list[str]) -> None:
        sdk = _groww_sdk()
        if sdk is None:
            raise GrowwFeedError("no Groww login")
        rows = await asyncio.wait_for(asyncio.to_thread(_mcx_rows, armed[:1] or ["GOLDM"]), timeout=90)
        today = mcx_market.ist_now().date()
        symbol = next(iter(rows))
        contract = pick(symbol, today, 5, rows[symbol])
        if not contract.trading_symbol:
            raise GrowwFeedError(f"no live {symbol} future in Groww's list")
        got = await asyncio.wait_for(asyncio.to_thread(groww_ltp, sdk, [contract.trading_symbol]), timeout=GROWW_TIMEOUT_SEC)
        if not got:
            raise GrowwFeedError(f"no price for {contract.trading_symbol}")

    async def _set_feed(self, feed: str) -> None:
        if feed == self.feed:
            return
        old = self.feed
        self.feed = feed
        self._seen.clear()
        self._pending.clear()
        self.reads.clear()
        self._cache.clear()
        self.prices.clear()
        self._contracts_key = None
        if old is not None:
            self.note("Feed: Groww MCX prices" if feed == "groww" else "Feed: simulated prices", "WARN")

    async def _ensure_contracts(self, symbols: list[str], today: dt.date, cfg) -> None:
        key = (today, self.feed, int(cfg.roll_days), tuple(symbols))
        if key == self._contracts_key:
            return
        rows: dict[str, list] | None
        if self.feed == "groww":
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(_mcx_rows, symbols), timeout=90)
            except Exception as exc:  # noqa: BLE001
                raise GrowwFeedError(f"Groww's instrument list did not load: {str(exc)[:160]}") from exc
        else:
            rows = _mcx_rows_cached(symbols)
        old = dict(self.contracts)
        self.contracts = {s: pick(s, today, int(cfg.roll_days), None if rows is None else rows.get(s, [])) for s in symbols}
        self._contracts_key = key
        for s, c in self.contracts.items():
            prev = old.get(s)
            if prev and prev.trading_symbol and c.trading_symbol and prev.trading_symbol != c.trading_symbol:
                self.note(f"{s}: rolled from {prev.trading_symbol} to {c.trading_symbol}")

    # -- prices --
    async def _refresh(self, symbols: list[str], now: float) -> None:
        if self.feed == "simulated":
            self.sim.tick(symbols, now)
            for s in symbols:
                p = self.sim.price(s)
                if p:
                    self.prices[s] = p
                    self._last_price[("simulated", s)] = p
            return
        from groww_pressure import bots_under_pressure

        if bots_under_pressure():
            self.wait_note = "Waiting: the live bots were rate-limited by Groww a moment ago (they come first)."
            return
        self.wait_note = None
        sdk = _groww_sdk()
        if sdk is None:
            raise GrowwFeedError("no Groww login on the desk")
        todo = {s: self.contracts[s].trading_symbol for s in symbols if self.contracts.get(s) and self.contracts[s].trading_symbol}
        for s, tsym in todo.items():
            fresh_sym = self._minute_sym.get(s) != tsym
            if not fresh_sym and now - self._bars_at.get(s, 0.0) < BARS_EVERY_SEC:
                continue
            have = self._minute.get(s)
            start = now - HISTORY_DAYS * 86400
            if not fresh_sym and have is not None and len(have):
                start = max(start, float(have["ts"].iloc[-1]) - 180)
            got = await asyncio.wait_for(asyncio.to_thread(groww_candles, sdk, tsym, start, now), timeout=GROWW_TIMEOUT_SEC)
            if fresh_sym or have is None:
                self._minute[s] = got
            elif len(got):
                merged = pd.concat([have, got]).drop_duplicates("ts", keep="last").sort_values("ts")
                self._minute[s] = merged.tail(MAX_TAPE).reset_index(drop=True)
            self._minute_sym[s] = tsym
            self._bars_at[s] = now
        if todo:
            got = await asyncio.wait_for(asyncio.to_thread(groww_ltp, sdk, list(todo.values())), timeout=GROWW_TIMEOUT_SEC)
            for s, tsym in todo.items():
                price = got.get(tsym)
                if price is None:
                    tape = self._minute.get(s)
                    price = float(tape["close"].iloc[-1]) if tape is not None and len(tape) else None
                if price:
                    self.prices[s] = price
                    self._last_price[("groww", s)] = price
        self._groww_ok_at = now

    def frame(self, symbol: str) -> pd.DataFrame:
        if self.feed == "simulated":
            return self.sim.frame(symbol)
        return self._minute.get(symbol, ms.to_frame([]))

    def bar_age(self, symbol: str, now: float) -> float | None:
        """Seconds since the newest 1-minute candle ended (Groww feed); None on the simulator."""
        if self.feed != "groww":
            return None
        tape = self._minute.get(symbol)
        if tape is None or not len(tape):
            return None
        return max(0.0, now - (float(tape["ts"].iloc[-1]) + 60))

    # -- one pass --
    async def step(self, now: float | None = None) -> None:
        async with self._lock:
            self._clock = _now_ts() if now is None else now
            try:
                await self._step(self._clock)
            finally:
                self._clock = None

    async def _open_rows(self) -> list[McxPaperTrade]:
        async with async_session() as session:
            return list((await session.scalars(select(McxPaperTrade).where(McxPaperTrade.status == "OPEN"))).all())

    async def _today_rows(self, day: str) -> list[McxPaperTrade]:
        async with async_session() as session:
            return list((await session.scalars(
                select(McxPaperTrade).where(McxPaperTrade.trade_day == day).order_by(McxPaperTrade.id)
            )).all())

    async def _step(self, now: float) -> None:
        cfg = await self.config()
        when = dt.datetime.fromtimestamp(now, IST)
        today = when.date()
        armed = parse_symbols(cfg.symbols)
        open_rows = await self._open_rows()
        watch = list(dict.fromkeys(armed + [r.symbol for r in open_rows if r.symbol in SPECS]))
        await self._set_feed(await self._choose_feed(cfg, armed, now))
        try:
            await self._ensure_contracts(watch, today, cfg)
        except GrowwFeedError as exc:
            self._refused(str(exc), now)
            return
        open_now = self._open_now(cfg, when)
        idle_due = now - self._idle_at >= IDLE_REFRESH_SEC
        if watch and (open_now or open_rows or idle_due):
            self._idle_at = now
            try:
                await self._refresh(watch, now)
                self.error = None
            except Exception as exc:  # noqa: BLE001 - Groww down or refusing
                if self.feed == "groww" and self._groww_ok_at is None:
                    self._refused(_why(exc), now)
                    return
                self.error = _why(exc) if self.feed == "groww" else f"{type(exc).__name__}: {str(exc)[:200]}"
        self.last_pass = when.strftime("%Y-%m-%d %H:%M:%S")
        open_rows = await self._reconcile(open_rows)
        await self._guard_open(cfg, open_rows, now, when)
        await self._day_limits(cfg, when)
        minutes = cfg.candle_minutes if cfg.candle_minutes in ms.CANDLE_MINUTES else 15
        for symbol in armed:
            await self._judge(cfg, symbol, minutes, now, when, open_now)

    def _refused(self, why: str, now: float) -> None:
        self._groww_refused_at = now
        self.feed_note = f"{why} Simulated prices for now; the desk asks Groww again every {GROWW_RETRY_SEC // 60} minutes."
        self.error = None
        self.note(why, "WARN")

    async def _reconcile(self, rows: list[McxPaperTrade]) -> list[McxPaperTrade]:
        """Close trades this desk cannot manage: another feed's (at that feed's last price) and simulated trades from
        before a restart (at their entry: the simulator starts again)."""
        keep = []
        for r in rows:
            mine = r.feed == self.feed and (r.feed == "groww" or (r.opened_at and r.opened_at >= self._sim_born))
            if mine and r.symbol in SPECS:
                keep.append(r)
                continue
            if r.feed != self.feed:
                price = self._last_price.get((r.feed, r.symbol)) or r.entry_price
                await self._close(r.id, price, "FEED_CHANGE")
            else:
                await self._close(r.id, r.entry_price, "RESTART")
        return keep

    def _tick(self, row: McxPaperTrade) -> float:
        return SPECS[row.symbol].tick if row.symbol in SPECS else 0.05

    async def _guard_open(self, cfg, rows: list[McxPaperTrade], now: float, when: dt.datetime) -> None:
        today = when.date().isoformat()
        session = self._session_rules(cfg)
        square = ms.square_off_at(when.date(), cfg)
        for row in rows:
            price = self.prices.get(row.symbol)
            if price is None:
                continue
            if row.trade_day != today:
                await self._close(row.id, price, "DAY_END")
                continue
            if session and when >= square:
                await self._close(row.id, price, "SQUARE_OFF")
                continue
            pos = _pos(row)
            got = ms.hit(pos, price, price, price)
            if got:
                await self._close(row.id, got[1], got[0])
                continue
            notes = ms.advance(pos, price, price, cfg, self._tick(row))
            moved_best = row.best_price is None or abs((pos["best_price"] or 0) - row.best_price) >= self._tick(row) - 1e-9
            if notes or moved_best:
                await self._save_levels(row.id, pos, notes, when)
                for text in notes:
                    self.note(f"{row.symbol}: {text}")

    async def _save_levels(self, trade_id: int, pos: dict, notes: list[str], when: dt.datetime) -> None:
        async with async_session() as session:
            row = await session.get(McxPaperTrade, trade_id)
            if row is None or row.status != "OPEN":
                return
            row.best_price = pos["best_price"]
            row.stop_price = pos["stop_price"]
            row.stop_stage = pos["stop_stage"]
            if notes:
                row.stop_log = ((row.stop_log + "\n") if row.stop_log else "") + "\n".join(f"{when:%H:%M} {n}" for n in notes)
            await session.commit()

    async def _day_numbers(self, day: str) -> dict:
        rows = await self._today_rows(day)
        closed = [r for r in rows if r.status == "CLOSED"]
        open_pnl = 0.0
        for r in rows:
            if r.status == "OPEN":
                price = self.prices.get(r.symbol)
                if price is not None:
                    open_pnl += _pnl(r, price)
        closed_net = sum((r.pnl or 0.0) - (r.charges or 0.0) for r in closed)
        return {"rows": rows, "closed": closed, "open_pnl": open_pnl, "closed_net": closed_net, "net": closed_net + open_pnl}

    async def _day_limits(self, cfg, when: dt.datetime) -> None:
        day = when.date().isoformat()
        if self.halted and self.halted.get("day") != day:
            self.halted = None
        if self.halted:
            return
        nums = await self._day_numbers(day)
        reason = None
        if cfg.daily_loss_limit and nums["net"] <= -abs(cfg.daily_loss_limit):
            reason = ("DAY_LOSS_LIMIT", f"the day's loss ₹{ms.inr(-nums['net'])} reached the ₹{ms.inr(cfg.daily_loss_limit)} limit")
        elif cfg.daily_profit_target and nums["net"] >= cfg.daily_profit_target:
            reason = ("DAY_TARGET", f"the day's profit ₹{ms.inr(nums['net'])} reached the ₹{ms.inr(cfg.daily_profit_target)} target")
        if reason is None:
            return
        for r in nums["rows"]:
            if r.status == "OPEN" and self.prices.get(r.symbol) is not None:
                await self._close(r.id, self.prices[r.symbol], reason[0])
        self.halted = {"day": day, "reason": f"Stopped for the day: {reason[1]}"}
        self.note(self.halted["reason"], "WARN")

    async def _judge(self, cfg, symbol: str, minutes: int, now: float, when: dt.datetime, open_now: bool) -> None:
        """Read the newest closed candle; on a new one, act on the rules (when the desk is running)."""
        frame = self.frame(symbol)
        candles = ms.closed_candles(frame, minutes, now)
        idle = None if (cfg.running and open_now and not self.halted) else self._why_idle(cfg, open_now)
        read = {"symbol": symbol, "candle_minutes": minutes, "at": None, "bias": None, "signal": None, "state": None,
                "trigger": None, "checks": [], "verdict": "No closed candle yet", "idle": idle,
                "pending": self._pending.get(symbol), "atr": None, "close": None}
        if candles is None or candles.empty:
            self.reads[symbol] = read
            return
        last_ts = int(candles["ts"].iloc[-1])
        key = (last_ts, len(candles), _cfg_sig(cfg))
        cached = self._cache.get(symbol)
        if cached is None or cached[0] != key:
            e = ms.enrich(candles.tail(ENRICH_TAIL).reset_index(drop=True), cfg, base=frame)
            cached = (key, ms.Cols(e))
            self._cache[symbol] = cached
        c = cached[1]
        i = c.n - 1
        seen = self._seen.get(symbol)
        self._seen[symbol] = last_ts
        read.update(at=ms.hhmm(last_ts), bias=ms.bias(c, i, cfg), state=ms.state_text(c, i, cfg),
                    atr=None if math.isnan(c.atr[i]) else round(float(c.atr[i]), 2), close=float(c.close[i]))
        prev = self.reads.get(symbol)
        if seen is None or last_ts <= seen:
            if prev and prev.get("at") == read["at"] and prev.get("candle_minutes") == minutes and seen is not None:
                for k in ("signal", "trigger", "checks", "verdict"):
                    read[k] = prev.get(k)
            else:
                side = read["bias"]
                read["checks"] = ms.checks(c, i, side, cfg) if side else []
                sig = ms.trigger(c, i, cfg) if seen is None else None
                read["signal"] = sig
                if sig:
                    read["trigger"] = ms.trigger_text(cfg, sig, last_ts)
                read["verdict"] = (f"First look: this candle's {'buy' if sig == 'BUY' else 'sell'} signal came before "
                                   "the desk was watching, so it is not traded" if sig else "Waiting for a signal")
            self.reads[symbol] = read
            return
        running = idle is None
        held_row = await self._held(symbol)
        held = held_row.direction if held_row else None
        out = ms.decide(c, i, cfg, held, self._pending.get(symbol) if running else None)
        read["signal"] = out["signal"]
        if out["signal"]:
            read["trigger"] = ms.trigger_text(cfg, out["signal"], last_ts)
        side_for_checks = out["side"] or (out["pending"] or {}).get("side") or read["bias"]
        read["checks"] = out["checks"] or (ms.checks(c, i, side_for_checks, cfg) if side_for_checks else [])
        verdict = out["why"] or "No signal on this candle"
        price = self.prices.get(symbol) or float(c.close[i])
        self._pending[symbol] = out["pending"] if running else None
        if out["close"] and held_row is not None:
            if running:
                await self._close(held_row.id, price, "OPPOSITE_SIGNAL")
                held_row = None
            else:
                verdict = "Opposite signal: not acted on (open trades keep their stop and square-off)"
        if out["side"] and running and held_row is None:
            block = await self._entry_block(cfg, symbol, when, now)
            if block:
                verdict = f"{out['why']}. No entry: {block}"
                self._pending[symbol] = out["if_blocked"]
                self.note(f"{symbol}: {verdict}")
            else:
                opened, why_not = await self.open_trade(cfg, symbol, out["side"], price, c, i, out, when)
                if opened:
                    verdict = f"Entered {'long' if out['side'] == 'LONG' else 'short'}: {out['why']}"
                else:
                    verdict = f"{out['why']}. No entry: {why_not}"
                    self._pending[symbol] = out["if_blocked"]
                    self.note(f"{symbol}: {verdict}")
        elif out["signal"] and out["why"] and running:
            self.note(f"{symbol}: {out['why']}")
        read["verdict"] = verdict
        read["pending"] = self._pending.get(symbol)
        self.reads[symbol] = read

    def _why_idle(self, cfg, open_now: bool) -> str:
        if not cfg.running:
            return "the desk is stopped"
        if self.halted:
            return self.halted["reason"]
        if not open_now:
            return "MCX is closed"
        return "not running"

    async def _held(self, symbol: str) -> McxPaperTrade | None:
        async with async_session() as session:
            return await session.scalar(
                select(McxPaperTrade).where(McxPaperTrade.symbol == symbol, McxPaperTrade.status == "OPEN")
            )

    async def _entry_block(self, cfg, symbol: str, when: dt.datetime, now: float) -> str | None:
        if self.halted:
            return self.halted["reason"]
        age = self.bar_age(symbol, now)
        if age is not None and age > STALE_SEC:
            return f"Groww's newest minute is {age / 60:.0f} minutes old (an MCX holiday or a feed problem)"
        if self.feed == "groww" and not (self.contracts.get(symbol) and self.contracts[symbol].trading_symbol):
            return "no contract to trade"
        nums = await self._day_numbers(when.date().isoformat())
        closed = [(_ist(r.closed_at), (r.pnl or 0.0) - (r.charges or 0.0)) for r in nums["closed"] if r.closed_at]
        return ms.guard(
            cfg, symbol, when,
            session=self._session_rules(cfg),
            trades_today=len(nums["rows"]),
            symbol_trades=sum(1 for r in nums["rows"] if r.symbol == symbol),
            open_count=sum(1 for r in nums["rows"] if r.status == "OPEN"),
            halted=self.halted["reason"] if self.halted else None,
            paused_until=ms.pause_until(cfg, sorted(closed, key=lambda x: x[0])),
        )

    async def margin_used(self) -> float:
        return sum(r.margin or 0.0 for r in await self._open_rows())

    async def open_trade(self, cfg, symbol: str, side: str, price: float, c: ms.Cols, i: int, out: dict,
                         when: dt.datetime) -> tuple[McxPaperTrade | None, str | None]:
        spec = SPECS[symbol]
        contract = self.contracts.get(symbol) or pick(symbol, when.date(), int(cfg.roll_days), None)
        fill = round_tick(price, spec.tick)
        atr = None if math.isnan(c.atr[i]) else float(c.atr[i])
        levels = ms.initial_levels(side, fill, atr, cfg, spec.tick)
        if levels is None:
            return None, "the ATR is not formed yet (no trade without a stop)"
        stop, target, risk = levels
        free = cfg.capital * cfg.max_margin_pct / 100.0 - await self.margin_used()
        lots, lots_note = ms.lots_for(cfg, fill, risk, contract.multiplier, spec.margin_pct, free)
        if lots < 1:
            return None, lots_note
        units = contract.multiplier * lots
        note = {"why": out["why"], "trigger": ms.trigger_text(cfg, out["signal"], int(c.ts[i])) if out["signal"] else None,
                "checks": out["checks"], "lots": lots_note, "late": out.get("late", False)}
        row = McxPaperTrade(
            symbol=symbol, contract=contract.trading_symbol, expiry=contract.expiry, multiplier=contract.multiplier,
            lots=lots, direction=side, entry_price=fill, stop_price=stop, initial_stop=stop, target_price=target,
            risk=round(risk, 4), atr=round(atr, 4) if atr else None, best_price=fill, stop_stage="INITIAL",
            margin=ms.margin_for(fill, contract.multiplier, lots, spec.margin_pct),
            entry_reason=("LATE_" if out.get("late") else "") + cfg.entry_rule,
            entry_note=json.dumps(note)[:4000], feed=self.feed or "simulated", trade_day=when.date().isoformat(),
            opened_at=_utc(self.now()),
        )
        async with async_session() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
        self.note(f"{'Bought' if side == 'LONG' else 'Sold'} {lots} lot(s) {symbol} @ ₹{ms.inr(fill)}, stop ₹{ms.inr(stop)}"
                  + (f", target ₹{ms.inr(target)}" if target else "") + f" (risk ₹{ms.inr(risk * units)})"
                  + (f"; {lots_note}" if lots_note else ""))
        return row, None

    async def _close(self, trade_id: int, price: float, reason: str) -> McxPaperTrade | None:
        async with async_session() as session:
            row = await session.get(McxPaperTrade, trade_id)
            if row is None or row.status != "OPEN":
                return None
            tick = SPECS[row.symbol].tick if row.symbol in SPECS else 0.05
            price = round_tick(price, tick)
            row.exit_price = price
            row.exit_reason = reason
            row.pnl = round(_pnl(row, price), 2)
            row.charges = ms.charges(row.direction, row.entry_price, price, row.multiplier * row.lots)
            row.r_multiple = ms.r_multiple(row.direction, row.entry_price, price, row.risk)
            row.status = "CLOSED"
            row.closed_at = _utc(self.now())
            await session.commit()
            await session.refresh(row)
        net = row.pnl - row.charges
        self.note(f"Closed {row.symbol} {row.direction.lower()} @ ₹{ms.inr(price)}: {'+' if net >= 0 else '−'}₹{ms.inr(abs(net))} "
                  f"after charges ({reason})")
        return row

    # -- actions from the page --
    async def close_trade(self, trade_id: int, reason: str = "MANUAL_EXIT") -> McxPaperTrade | None:
        async with self._lock:
            async with async_session() as session:
                row = await session.get(McxPaperTrade, trade_id)
            if row is None or row.status != "OPEN":
                return None
            price = self.prices.get(row.symbol) if row.feed == self.feed else self._last_price.get((row.feed, row.symbol))
            if price is None:
                raise ValueError(f"No price for {row.symbol} yet")
            return await self._close(trade_id, price, reason)

    async def close_all(self, reason: str = "MANUAL_EXIT") -> int:
        async with async_session() as session:
            ids = list((await session.scalars(select(McxPaperTrade.id).where(McxPaperTrade.status == "OPEN"))).all())
        done = 0
        for trade_id in ids:
            try:
                done += 1 if await self.close_trade(trade_id, reason) else 0
            except ValueError:
                continue
        return done

    # -- backtest --
    async def backtest(self, days: int, symbols: list[str] | None = None) -> dict:
        """The saved settings played over the last `days` weekdays (Groww's past candles on the Groww feed, else
        simulated ones). Read-only; nothing is ordered."""
        from app.services import mcx_backtest

        if self._bt_lock.locked():
            raise RuntimeError("A backtest is already running")
        async with self._bt_lock:
            cfg = await self.config()
            snap = mcx_backtest.snapshot(cfg)
            symbols = parse_symbols(symbols) if symbols else parse_symbols(cfg.symbols)
            if not symbols:
                raise ValueError("Pick at least one commodity")
            days = max(1, min(int(days), mcx_backtest.MAX_DAYS))
            now = _now_ts()
            today = dt.datetime.fromtimestamp(now, IST).date()
            sdk = _groww_sdk() if (cfg.feed_pref or "AUTO") != "SIMULATED" and self.feed == "groww" else None
            tapes: dict[str, pd.DataFrame] = {}
            specs: dict[str, tuple[int, float, float]] = {}
            notes: list[str] = []
            if sdk is not None:
                asked = mcx_backtest.weekdays_back(today, days)
                start_ts = dt.datetime.combine(asked[0], dt.time(0), IST).timestamp()
                from groww_pressure import wait_for_bots

                await wait_for_bots(30)
                rows = await asyncio.wait_for(asyncio.to_thread(_mcx_rows, symbols), timeout=90)
                for s in symbols:
                    contract = pick(s, today, int(cfg.roll_days), rows.get(s, []))
                    if not contract.trading_symbol:
                        notes.append(f"{s}: no live contract in Groww's list, left out.")
                        continue
                    begin = start_ts - mcx_backtest.WARMUP_DAYS * 86400
                    tapes[s] = await asyncio.wait_for(
                        asyncio.to_thread(groww_candles, sdk, contract.trading_symbol, begin, now), timeout=180
                    )
                    specs[s] = (contract.multiplier, SPECS[s].tick, SPECS[s].margin_pct)
                    notes.append(f"{s}: Groww's 1-minute candles of {contract.trading_symbol} ({len(tapes[s]):,} minutes). "
                                 "Before its roll date its prices were the next month's.")
                feed = "groww"
            else:
                asked = mcx_backtest.weekdays_back(today - dt.timedelta(days=1), days)
                start_ts = dt.datetime.combine(asked[0], dt.time(0), IST).timestamp()
                warm = mcx_backtest.weekdays_back(asked[0] - dt.timedelta(days=1), 3)
                for s in symbols:
                    tapes[s] = await asyncio.to_thread(sim_sessions, s, warm + asked, zlib.crc32(s.encode()) % 997)
                    specs[s] = (SPECS[s].multiplier, SPECS[s].tick, SPECS[s].margin_pct)
                notes.append("Simulated prices (the desk is not on Groww's feed): this shows how the rules behave, "
                             "not what gold, silver or crude really did.")
                feed = "simulated"
            result = await asyncio.to_thread(mcx_backtest.run, snap, tapes, specs, start_ts=start_ts)
            result.update(feed=feed, days=[d.isoformat() for d in asked], notes=notes, rule=ms.rule_words(snap),
                          ran_at=dt.datetime.fromtimestamp(now, IST).strftime("%Y-%m-%d %H:%M"))
            return result

    # -- what the page reads --
    async def snapshot(self) -> dict:
        cfg = await self.config()
        now = _now_ts()
        when = dt.datetime.fromtimestamp(now, IST)
        day = when.date().isoformat()
        nums = await self._day_numbers(day)
        open_rows = await self._open_rows()
        armed = parse_symbols(cfg.symbols)
        positions = []
        for r in open_rows:
            price = self.prices.get(r.symbol) if r.feed == self.feed else None
            positions.append(position_out(r, price))
        closed = nums["closed"]
        wins = [r for r in closed if (r.pnl or 0) - (r.charges or 0) > 0]
        rs = [r.r_multiple for r in closed if r.r_multiple is not None]
        commodities = []
        for s in armed + [p["symbol"] for p in positions if p["symbol"] not in armed and p["symbol"] in SPECS]:
            spec = SPECS[s]
            contract = self.contracts.get(s) or pick(s, when.date(), int(cfg.roll_days), None)
            price = self.prices.get(s)
            age = self.bar_age(s, now)
            commodities.append({
                "symbol": s, "name": spec.name, "group": spec.group, "unit": spec.unit, "lot_text": spec.lot_text,
                "armed": s in armed, "contract": contract.out(), "price": price, "tick": spec.tick,
                "multiplier": contract.multiplier, "margin_pct": spec.margin_pct,
                "lot_value": round(price * contract.multiplier, 2) if price else None,
                "margin_lot": ms.margin_for(price, contract.multiplier, 1, spec.margin_pct) if price else None,
                "bar_age_sec": None if age is None else round(age),
                "stale": age is not None and age > STALE_SEC,
                "read": self.reads.get(s),
                "position": next((p for p in positions if p["symbol"] == s), None),
                "trades_today": sum(1 for r in nums["rows"] if r.symbol == s),
                "news": [{"at": w["at"], "from": w["start"].strftime("%H:%M"), "until": w["end"].strftime("%H:%M"),
                          "label": w["label"], "now": w["start"] <= when}
                         for w in ms.news_windows(when.date(), s, cfg) if w["end"] > when],
            })
        margin_used = sum(r.margin or 0.0 for r in open_rows)
        closed_ist = sorted((_ist(r.closed_at), (r.pnl or 0.0) - (r.charges or 0.0)) for r in closed if r.closed_at)
        pause = ms.pause_until(cfg, closed_ist)
        return {
            "config": config_out(cfg),
            "running": cfg.running,
            "feed": self.feed or "simulated",
            "feed_note": self.feed_note if (self.feed or "simulated") == "simulated" else None,
            "session_rules": self._session_rules(cfg),
            "market": mcx_market.status(when, entry_stop_min=cfg.entry_stop_before_min,
                                        square_off_min=cfg.square_off_before_min, entry_start=cfg.entry_start),
            "halted": self.halted,
            "paused_until": pause.strftime("%H:%M") if pause and when < pause else None,
            "error": self.error,
            "wait_note": self.wait_note,
            "last_pass": self.last_pass,
            "commodities": commodities,
            "positions": positions,
            "trades": [trade_out(r) for r in sorted(nums["rows"], key=lambda r: r.id, reverse=True)],
            "kpis": {
                "day": day,
                "closed_gross": round(sum(r.pnl or 0 for r in closed), 2),
                "charges": round(sum(r.charges or 0 for r in closed), 2),
                "closed_net": round(nums["closed_net"], 2),
                "open_pnl": round(nums["open_pnl"], 2),
                "day_net": round(nums["net"], 2),
                "trades": len(nums["rows"]),
                "wins": len(wins),
                "losses": len(closed) - len(wins),
                "win_rate": round(100 * len(wins) / len(closed), 1) if closed else None,
                "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
                "margin_used": round(margin_used, 2),
                "margin_limit": round(cfg.capital * cfg.max_margin_pct / 100.0, 2),
                "capital": cfg.capital,
            },
            "supported": [{"symbol": s.symbol, "name": s.name, "group": s.group, "lot_text": s.lot_text}
                          for s in (SPECS[k] for k in SUPPORTED)],
            "events": list(self.events)[:60],
        }

    async def chart(self, symbol: str) -> dict:
        cfg = await self.config()
        minutes = cfg.candle_minutes if cfg.candle_minutes in ms.CANDLE_MINUTES else 15
        frame = self.frame(symbol)
        candles = ms.resample(frame, minutes)
        contract = self.contracts.get(symbol)
        base = {"symbol": symbol, "contract": contract.trading_symbol if contract else None, "candle_minutes": minutes,
                "feed": self.feed or "simulated", "candles": [], "markers": [], "levels": None}
        if candles.empty:
            return base
        e = ms.enrich(candles.tail(ENRICH_TAIL).reset_index(drop=True), cfg, base=frame).tail(300).reset_index(drop=True)
        lo = int(e["ts"].iloc[0])

        def num(v):
            return None if v is None or (isinstance(v, float) and math.isnan(v)) else round(float(v), 2)

        base["candles"] = [
            {"time": int(r.ts) + ms.IST_OFFSET, "open": r.open, "high": r.high, "low": r.low, "close": r.close,
             "fast": num(r.fast), "slow": num(r.slow), "trend": num(r.trend), "vwap": num(r.vwap),
             "st": num(r.st), "st_dir": num(r.st_dir)}
            for r in e.itertuples()
        ]
        async with async_session() as session:
            trades = list((await session.scalars(
                select(McxPaperTrade).where(McxPaperTrade.symbol == symbol, McxPaperTrade.feed == (self.feed or "simulated"))
                .order_by(McxPaperTrade.id.desc()).limit(100)
            )).all())
        markers = []
        for t in trades:
            opened = int(t.opened_at.replace(tzinfo=dt.timezone.utc).timestamp())
            if opened >= lo:
                markers.append({"time": opened + ms.IST_OFFSET, "kind": "entry", "side": t.direction, "price": t.entry_price,
                                "lots": t.lots})
            if t.closed_at is not None:
                closed = int(t.closed_at.replace(tzinfo=dt.timezone.utc).timestamp())
                if closed >= lo:
                    markers.append({"time": closed + ms.IST_OFFSET, "kind": "exit", "side": t.direction,
                                    "price": t.exit_price, "reason": t.exit_reason,
                                    "pnl": round((t.pnl or 0) - (t.charges or 0), 2)})
            if t.status == "OPEN":
                base["levels"] = {"side": t.direction, "entry": t.entry_price, "stop": t.stop_price, "target": t.target_price}
        base["markers"] = sorted(markers, key=lambda m: m["time"])
        return base


# ---- helpers ------------------------------------------------------------------------------


def _ist(when: dt.datetime | None) -> dt.datetime:
    if when is None:
        return mcx_market.ist_now()
    return when.replace(tzinfo=dt.timezone.utc).astimezone(IST)


def _pnl(row: McxPaperTrade, price: float) -> float:
    sign = 1 if row.direction == "LONG" else -1
    return sign * (price - row.entry_price) * row.multiplier * row.lots


def _pos(row: McxPaperTrade) -> dict:
    units = row.multiplier * row.lots
    return {
        "direction": row.direction, "entry_price": row.entry_price, "stop_price": row.stop_price,
        "target_price": row.target_price, "stop_stage": row.stop_stage or "INITIAL", "risk": row.risk,
        "atr": row.atr, "best_price": row.best_price,
        "cost_unit": ms.charges(row.direction, row.entry_price, row.entry_price, units) / units if units else 0.0,
    }


def trade_out(r: McxPaperTrade) -> dict:
    note = None
    if r.entry_note:
        try:
            note = json.loads(r.entry_note)
        except ValueError:
            note = None
    return {
        "id": r.id, "symbol": r.symbol, "contract": r.contract, "expiry": r.expiry, "multiplier": r.multiplier,
        "lots": r.lots, "direction": r.direction, "entry_price": r.entry_price, "stop_price": r.stop_price,
        "initial_stop": r.initial_stop, "target_price": r.target_price, "risk": r.risk, "atr": r.atr,
        "best_price": r.best_price, "stop_stage": r.stop_stage, "stop_log": r.stop_log, "margin": r.margin,
        "entry_reason": r.entry_reason, "entry_note": note, "feed": r.feed, "status": r.status,
        "exit_price": r.exit_price, "exit_reason": r.exit_reason, "pnl": r.pnl, "charges": r.charges,
        "net": round((r.pnl or 0) - (r.charges or 0), 2) if r.pnl is not None else None,
        "r_multiple": r.r_multiple, "trade_day": r.trade_day,
        "opened_at": r.opened_at.replace(tzinfo=dt.timezone.utc).isoformat() if r.opened_at else None,
        "closed_at": r.closed_at.replace(tzinfo=dt.timezone.utc).isoformat() if r.closed_at else None,
    }


def position_out(r: McxPaperTrade, price: float | None) -> dict:
    out = trade_out(r)
    out["last"] = price
    out["open_pnl"] = round(_pnl(r, price), 2) if price is not None else None
    out["r_now"] = ms.r_multiple(r.direction, r.entry_price, price, r.risk) if price is not None else None
    return out


CONFIG_FIELDS = (
    "symbols", "feed_pref", "sim_any_hour", "candle_minutes", "entry_rule", "ma_type", "ma_fast", "ma_slow",
    "breakout_candles", "st_period", "st_mult", "late_entry_candles", "use_trend", "trend_ma", "use_adx", "adx_min",
    "use_vwap", "use_st", "use_htf", "htf_minutes", "htf_ma", "use_news_guard", "news_guard_min", "news_times",
    "allow_short", "atr_period", "atr_mult", "target_r", "breakeven_r", "trail_start_r", "trail_atr",
    "exit_on_opposite", "reverse_on_signal", "size_mode", "risk_per_trade", "fixed_lots", "max_lots", "capital",
    "max_margin_pct", "max_positions", "max_trades_per_day", "max_trades_per_symbol", "daily_loss_limit",
    "daily_profit_target", "loss_streak_max", "loss_streak_pause_min", "entry_start", "entry_stop_before_min",
    "square_off_before_min", "roll_days",
)


def config_out(cfg: McxDeskConfig) -> dict:
    out = {k: getattr(cfg, k) for k in CONFIG_FIELDS}
    out["symbols"] = parse_symbols(cfg.symbols)
    out["running"] = cfg.running
    return out


mcx_desk = McxDesk()
