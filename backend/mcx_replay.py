"""Backtests and replays of MCX days, on the MCX desk's settings (mcx_engine.py).

The same replay player as the stock bots (replay.ReplaySession / ReplayEngine: its own clock, a fixed 10-second
grid, a fresh engine per day, a ReplayRun row with the settings it used), told three things about the market:

* the day ends at MCX's close (23:30 IST in US summer time, 23:55 in winter), not 15:30;
* the engine is the MCX one: MCX's session, MCX's charges, and the saved quantity in lots;
* the candles are the commodity's own: Groww's 1-minute candles of today's contract on the desk's Groww session
  (read-only, kept in the shared day cache under "MCX-<name>"), else simulated sessions (the run says so).

**Practice money only, no order path**: fills are local (replay.ReplayBroker). MCX replays are "bot 6" on the replay
routes (`?bot=6`): ReplayEngine's settings row for it is 7, the MCX desk's row. They never touch the stock bots'
practice wallet, the all-bots guard, the hand-offs or the fast-mover hand-off.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import os

import pandas as pd

import strategy_lab
from app.services import mcx_market
from app.services.mcx_contracts import SPECS, pick
from candle_history import HistoryError
from groww_client import IST
from mcx_engine import ROLL_DAYS, mcx_charges, session_bars
from replay import ReplayEngine

#: The MCX desk's number on the replay routes (ReplayEngine reads settings row bot + 1 = 7, the MCX row).
BOT = 6
NAME = "MCX"
SESSION_OPEN = dt.time(9, 15)  # the candle grid's start, as on the stock bots (entries from 09:20)
CACHE_PREFIX = "MCX-"
SIM_SEED = 7


def close_time(day: dt.date) -> dt.time:
    return mcx_market.close_time(day)


def last_start(day: dt.date | None = None) -> dt.time:
    """The latest start time of a run: 15 minutes before the earliest close."""
    return mcx_market.minus(mcx_market.CLOSE_US_SUMMER if day is None else close_time(day), 15)


def parse_start(text: str | None) -> dt.time:
    try:
        hh, mm = (text or "09:15").split(":")
        start = dt.time(int(hh), int(mm))
    except (ValueError, TypeError) as exc:
        raise ValueError("Start time must be HH:MM.") from exc
    if not (SESSION_OPEN <= start <= last_start()):
        raise ValueError(f"Start between 09:15 and {last_start():%H:%M} IST.")
    return start


def clean_symbols(names: list[str]) -> list[str]:
    out: list[str] = []
    for raw in names:
        name = (raw or "").strip().upper()
        if name not in SPECS:
            raise ValueError(f"{raw!r} is not an MCX commodity this desk knows.")
        if name not in out:
            out.append(name)
    return out


#: Lot size of a commodity; main.py points it at the live MCX feed's contract (Groww's lot size once read).
multiplier = lambda symbol: int(SPECS[symbol.upper()].multiplier)  # noqa: E731


class McxReplayEngine(ReplayEngine):
    """The SMA bot on a replayed MCX day."""

    day_guard = False  # the all-bots day target / stop / square-off time belong to the stock bots
    uses_wallet = False  # futures margins, not the equity practice wallet

    def _market_open(self, now: dt.datetime | None = None) -> bool:
        return mcx_market.is_open(now)

    def _charges(self, buy_price: float, sell_price: float, qty: int) -> dict:
        return mcx_charges(buy_price, sell_price, qty)

    def _order_qty(self, cfg) -> int:
        symbol = (cfg.symbol or "").upper()
        return max(1, int(cfg.qty)) * (multiplier(symbol) if symbol in SPECS else 1)


# ---- candles ---------------------------------------------------------------------------------------------------


def _sdk():
    if os.environ.get("MCX_FEED", "").lower() in ("sim", "simulator"):
        return None
    try:
        from app.services.mcx_desk import _groww_sdk

        return _groww_sdk()
    except Exception:  # noqa: BLE001 - the terminal on its own, or no Groww session
        return None


class Loader:
    """One run's candles: Groww's for every commodity, or the simulator's for every commodity (never mixed)."""

    def __init__(self, sdk="auto"):
        self.sdk = _sdk() if sdk == "auto" else sdk
        self.kind = "GROWW" if self.sdk is not None else "SIMULATOR"
        self.why = ""

    async def load(self, symbol: str, first: dt.date, last: dt.date) -> pd.DataFrame:
        symbol = symbol.upper()
        if self.sdk is not None:
            try:
                return await self._groww(symbol, first, last)
            except HistoryError:
                raise
            except Exception as exc:  # noqa: BLE001
                from app.services.mcx_desk import _why

                raise HistoryError(_why(exc)) from exc
        return await asyncio.to_thread(self._simulated, symbol, first, last)

    async def _groww(self, symbol: str, first: dt.date, last: dt.date) -> pd.DataFrame:
        from app.services.mcx_desk import _mcx_rows, groww_candles

        today = dt.datetime.now(IST).date()
        rows = (await asyncio.to_thread(_mcx_rows, [symbol])).get(symbol)
        contract = pick(symbol, today, ROLL_DAYS, rows or None)
        if not contract.trading_symbol:
            raise HistoryError(contract.note or f"Groww's instrument list has no live {symbol} future.")

        async def fetch(_name, start: dt.datetime, end: dt.datetime) -> pd.DataFrame:
            return await asyncio.to_thread(groww_candles, self.sdk, contract.trading_symbol, start.timestamp(), end.timestamp())

        # strategy_lab.load_tape's own steps, with MCX's close as the day's end (its download stops at 15:30).
        key = f"{CACHE_PREFIX}{symbol}"
        wanted = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
        parts, missing = await asyncio.to_thread(strategy_lab._read_cached_days, key, wanted, today)  # noqa: SLF001
        if missing:
            start = dt.datetime.combine(missing[0], dt.time(9, 0), tzinfo=IST)
            end = dt.datetime.combine(missing[-1], dt.time(23, 59), tzinfo=IST)
            end = min(end, dt.datetime.now(IST).replace(second=0, microsecond=0))
            if end > start:
                got = await fetch(key, start, end)
                await asyncio.to_thread(strategy_lab._store_missing_days, key, got, missing, today, parts)  # noqa: SLF001
        return await asyncio.to_thread(strategy_lab._join_days, parts, wanted)  # noqa: SLF001

    def _simulated(self, symbol: str, first: dt.date, last: dt.date) -> pd.DataFrame:
        from app.services.mcx_desk import sim_sessions

        days = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
        days = [d for d in days if mcx_market.is_trading_day(d)]
        frame = session_bars(sim_sessions(symbol, days, seed=SIM_SEED))
        # Today's session may still be on: never a minute that has not happened yet.
        now = int(dt.datetime.now(IST).replace(second=0, microsecond=0).timestamp())
        return frame[frame["ts"] < now].reset_index(drop=True)


class Market:
    """What replay.ReplaySession asks about the market it plays (None there = NSE stocks)."""

    name = NAME
    engine = McxReplayEngine
    session_open = SESSION_OPEN

    def __init__(self):
        self.loader: Loader | None = None

    def close(self, day: dt.date) -> dt.time:
        return close_time(day)

    def begin(self, want: str | None = None) -> Loader:
        """A run's candle source. `want`: the kind a resumed run started on (its finished days must not be mixed
        with another kind of prices)."""
        self.loader = Loader(None) if want == "SIMULATOR" else Loader()
        if want == "GROWW" and self.loader.kind != "GROWW":
            raise HistoryError("This run played Groww's MCX candles: log in to Groww on the desk Settings page to carry it on.")
        return self.loader

    async def load(self, symbol: str, first: dt.date, last: dt.date) -> pd.DataFrame:
        if self.loader is None:
            self.begin()
        return await self.loader.load(symbol, first, last)

    @property
    def feed(self) -> str:
        return self.loader.kind if self.loader is not None else ""
