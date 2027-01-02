"""Replay a past NSE session on real Groww 1-minute candles, practice only.

A replay runs a second, separate StrategyEngine:

* its clock is the replayed day (``ReplayFeed.clock``), moved forward by
  ``ReplaySession`` at 1×, 10×, 60× or 300×;
* its quotes come from candles downloaded once from Groww's history API.
  Inside each minute the price walks open → low → high → close (or
  open → high → low → close for a red candle), so stops and targets are hit
  the way they would be intraday;
* its broker is ``ReplayBroker``: it fills locally and has no code path to
  the Groww order API at all, whatever mode the desk is in;
* its trades are tagged ``REPLAY`` with the replayed date, so they never
  touch today's PAPER or LIVE books, caps or P&L;
* it sends no Telegram/WhatsApp alerts.

The live engine keeps running untouched while a replay plays.
"""
from __future__ import annotations

import backtest_settings
import asyncio
import datetime as dt
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace

import numpy as np
import pandas as pd
from sqlalchemy import case, func

import high52
import index_check
from candle_history import HistoryError, fetch_frame
from database import session_factory
from groww_client import IST, OrderAck, market_is_open
from models import BotConfig, ReplayRun, ReviewLog, TradeLog
import arm_log
from strategy_engine import (
    MAX_TRADE_SYMBOLS,
    ForceRefused,
    StrategyEngine,
    config_from,
    config_row,
    settings_for,
    settings_snapshot,
    stock_settings,
    trade_names,
    trade_sources,
)
from tick_sizes import round_price
import all_bots_guard
import fast_bot
import fill_model
import split_adjust
import split_qty
import groww_pressure
import handoff_chain
import paper_wallet
import handoff_log
import live_book
import open_pnl_log
import skip_log
import trend_log
import trend_trade
import candle_why
import recovery
import server_role
import memory_guard
import replay_worker
import strategy_lab
import auto_arm
import cross_picks
import news_picks
import one_sided_picks
import one_way_picks
import saved_picks
import turn_picks
import run_source
from scalp_picks import PickRule, picks_for_day, resumable as pick_resumable, rule_from_dict

logger = logging.getLogger(__name__)

SPEEDS = (1, 10, 60, 300)
# Longest range one run may cover, in calendar days (about 22 trading days).
# 90 calendar days: room for about 60 trading days (owner's request; it was 45, about 30). Each stock's candles of the
# whole range are held at once, so a 24-stock run of 90 days holds about 800k one-minute bars.
MAX_RANGE_DAYS = 90
# Settings saved with each run, so runs with different strategies compare.
# Trade cap: the run's own `day_trade_cap`; none (REPLAY_TRADE_CAP) when it is off.
SESSION_OPEN = dt.time(9, 15)
SESSION_END = dt.time(15, 30)
# Days of candles before the replayed day so SMA 21, ATR 14 and the day
# change are already formed at 09:15.
WARMUP_DAYS = 4
# Bars handed to the engine per quote: one full session plus 125 bars of the
# previous one, enough for SMA 21, ATR 14, RSI, the volume average and the
# previous close. More only slows every tick.
FRAME_BARS = 500
# Longer candles need more 1-minute bars: the slow SMA plus about a session of
# candles that already have it, so the chart is not blank at its left edge.
FRAME_EXTRA_CANDLES = 40


def warmup_days(settings: dict | None) -> int:
    """Calendar days of candles loaded before a run's first day: WARMUP_DAYS, or more when the bot (or one of its
    stocks) trades 30-minute / 1-hour candles, whose slow SMA needs more sessions (candles.history_need)."""
    from candles import candle_minutes, history_need

    snap = settings or {}
    stocks = snap.get("stock_settings")
    if isinstance(stocks, str):
        try:
            stocks = json.loads(stocks or "{}")
        except ValueError:
            stocks = {}
    days = WARMUP_DAYS
    for own in [{}, *(v for v in (stocks or {}).values() if isinstance(v, dict))]:
        merged = SimpleNamespace(**{**snap, **own})
        import setups
        import stack_entry

        import opening_range
        from candles import sessions_need

        need, _ = history_need(candle_minutes(merged), max(int(getattr(merged, "sma_slow", None) or 21), stack_entry.longest(merged), setups.longest(merged)))
        # The opening volume check compares with 5 earlier sessions (opening_range.LOOKBACK): load them before the first day too.
        need = max(need, sessions_need(opening_range.sessions_needed(merged))[0])
        if need > 5:  # the usual five days are what WARMUP_DAYS already covers
            days = max(days, need)
    return days


def frame_bars(cfg) -> int:
    """1-minute bars handed to the engine per quote for a stock with these settings."""
    from candles import candle_minutes

    try:
        slow = max(1, int(getattr(cfg, "sma_slow", None) or 21))
    except (TypeError, ValueError):
        slow = 21
    import opening_range
    from candles import sessions_need

    # The opening volume check compares with 5 earlier sessions (opening_range.LOOKBACK), so the frame keeps them (only while it is on:
    # a longer frame makes every tick slower).
    sessions = opening_range.sessions_needed(cfg)
    extra = sessions_need(sessions)[1] if sessions else 0
    return max(FRAME_BARS, candle_minutes(cfg) * (slow + FRAME_EXTRA_CANDLES), extra)
# Share of each real second the replays together may spend ticking, so the
# live engine and the API stay responsive (one Python process, one event loop).
# Several bots replaying at once split it. Past this a replay plays slower.
# Only the replays' own ticks count against it: the page's requests and the
# bots run in the gaps between ticks.
CPU_SHARE = 0.4
#: Memory a backtest asks for before it loads (memory_guard.py), and how long it waits for other heavy jobs (s).
BACKTEST_MB, BACKTEST_STOCK_MB, MEMORY_WAIT_SEC = 250, 2, 600.0
# The backtest server is a machine for replays, so there they may take most of
# each second; while its practice bots run (same event loop) they get the
# desk's share back.
BACKTEST_CPU_SHARE = 0.8
# A burst of ticks earns its share from at most this much real time, so a busy
# page cannot make each burst longer than the last; the speed shown on the
# replay bar is worked out again about once a second.
BURST_SECONDS = 1.0

#: Replays playing right now (one per bot can play at once); they split cpu_share().
_PLAYING: set[int] = set()
LOOP_SECONDS = 0.2
# Replay seconds per engine tick. Six ticks a minute land on the candle's
# open, both extremes and its close.
STEP_SECONDS = 10
# "Max trades / day" in a replay: the run keeps the bot's number as it was at the start (settings `day_trade_cap`,
# `day_cap_part`), and each replayed day stops at it like a live day. 0 (the tick box off) or a run saved before
# the setting = no cap, this number. The daily loss limit always applies.
REPLAY_TRADE_CAP = 1_000_000
#: Picks the ready gate never armed that a run keeps per day (with the count of the rest).
NOT_READY_KEEP = 40
COLUMNS = ("ts", "open", "high", "low", "close", "volume")


def day_cap_part(cfg, on: bool) -> dict:
    """The run's own "Max trades / day": the bot's number at the start, 0 = not used (the tick box off)."""
    return {"day_trade_cap": max(0, int(getattr(cfg, "max_trades_per_day", 0) or 0)) if on else 0}


def armed_part(cfg, on: bool) -> dict:
    """A pick backtest's "also trade the bot's armed stocks" (owner's request): the stocks on the bot's Trade list when
    the run starts, each with its source chip, kept on the run so Resume and Carry on play the same ones. {} = off."""
    names = trade_names(cfg) if on else []
    chips = trade_sources(cfg) if names else {}
    return {"armed_too": {n: chips.get(n, "") for n in names}} if names else {}


def cpu_share() -> float:
    """The replays' share of each real second here: CPU_SHARE on the desk (live bots share the event loop),
    BACKTEST_CPU_SHARE on the backtest server unless its practice bots are running."""
    if replay_worker.is_worker():
        return replay_worker.CPU_SHARE  # its own process: no live bot shares this event loop
    if server_role.is_backtest() and not _practice_bots_running():
        return max(CPU_SHARE, BACKTEST_CPU_SHARE)
    return CPU_SHARE


def _practice_bots_running() -> bool:
    """Backtest server: a practice bot is running or paused, or holds a trade (as main._bot_running_here)."""
    import bots  # here, not at the top: bots loads the engine modules this one does

    return any(e.status in ("RUNNING", "PAUSED") or e.positions for e in bots.engines().values())


def _path_price(o: float, h: float, low: float, c: float, f: float) -> tuple[float, float, float]:
    """(price, high so far, low so far) at fraction f ∈ [0, 1] of the minute."""
    first, second = (low, h) if c >= o else (h, low)
    points = (o, first, second, c)
    f = min(max(f, 0.0), 1.0)
    pos = f * 3.0
    seg = min(int(pos), 2)
    frac = pos - seg
    price = points[seg] + (points[seg + 1] - points[seg]) * frac
    visited = list(points[: seg + 1]) + [price]
    return price, max(visited), min(visited)


def _to_next_grid(clock: dt.datetime) -> float:
    """Replay seconds from `clock` to the next STEP_SECONDS grid point.

    The grid is anchored on whole minutes (:00, :10, … for a 10 s step), so
    every replay of a day samples each candle at the same instants.
    """
    into = (clock.second + clock.microsecond / 1_000_000) % STEP_SECONDS
    return float(STEP_SECONDS) - into


class ReplayFeed:
    """Candles for each replayed stock, cut at the replay clock."""

    def __init__(self, frames: dict[str, pd.DataFrame], clock: dt.datetime, bars: dict[str, int] | None = None):
        self.clock = clock
        # 1-minute bars per quote, per stock (frame_bars); FRAME_BARS when not given.
        self._bars = {k.upper(): int(v) for k, v in (bars or {}).items()}
        self._arrays: dict[str, dict[str, np.ndarray]] = {}
        for symbol, frame in frames.items():
            frame = frame.sort_values("ts").drop_duplicates("ts")
            self._arrays[symbol.upper()] = {
                col: frame[col].to_numpy(dtype="float64") for col in COLUMNS
            }

    @property
    def symbols(self) -> list[str]:
        return list(self._arrays)

    def keep_only(self, symbols) -> None:
        """Let go of the candles of every other stock: a finished pick run keeps the stocks it traded, not the
        hundreds it picked from."""
        wanted = {str(s).upper() for s in symbols}
        self._arrays = {s: a for s, a in self._arrays.items() if s in wanted}

    def quote(self, symbol: str) -> tuple[float, pd.DataFrame]:
        data = self._arrays.get((symbol or "").upper())
        if data is None:
            raise RuntimeError(f"{symbol} is not part of this replay")
        now = self.clock.astimezone(IST)
        minute = now.replace(second=0, microsecond=0)
        minute_ts = float(minute.timestamp())
        f = (now - minute).total_seconds() / 60.0
        ts = data["ts"]
        closed_end = int(np.searchsorted(ts, minute_ts, side="left"))
        start = max(0, closed_end - self._bars.get((symbol or "").upper(), FRAME_BARS))
        cols = {col: data[col][start:closed_end] for col in COLUMNS}
        has_bar = closed_end < len(ts) and ts[closed_end] == minute_ts
        # Groww's volume is the session's running total, so the forming bar's
        # volume climbs from the last closed print toward this bar's print.
        same_day = closed_end and int(ts[closed_end - 1] + 19_800) // 86_400 == int(minute_ts + 19_800) // 86_400
        prev_cum = float(data["volume"][closed_end - 1]) if same_day else 0.0
        if has_bar:
            o, h, low, c = (data[k][closed_end] for k in ("open", "high", "low", "close"))
            price, hi, lo = _path_price(o, h, low, c, f)
            cum = prev_cum + max(0.0, float(data["volume"][closed_end]) - prev_cum) * f
            forming = (minute_ts, o, hi, lo, price, cum)
        else:
            # No trade in this minute (or outside the session): a flat bar at
            # the last price keeps "the last row is the forming bar" true.
            price = float(cols["close"][-1]) if closed_end else 0.0
            forming = (minute_ts, price, price, price, price, prev_cum)
        # Each column a fresh array already in its final dtype, wrapped without another copy: building the
        # frame and then converting two columns was a third of a replay tick. Same values, dtypes and index.
        arrays = {col: np.append(cols[col], value) for col, value in zip(COLUMNS, forming)}
        arrays["ts"] = _as_int64(arrays["ts"])
        arrays["volume"] = _as_int64(arrays["volume"])
        return float(price), pd.DataFrame(arrays, copy=False)


    def fill_context(self, symbol: str, trigger: float | None = None, back: int = 20) -> dict:
        """What the fill model reads at the replay clock (fill_model.Model.fill): the usual high-low range of the
        last `back` closed minutes in bps, the shares traded a minute over them, and, for a stop with its
        `trigger`, whether the price traded through the trigger in the last step (`through`; False = the stock
        gapped: the minute opened beyond it, or no step before this one is known)."""
        data = self._arrays.get((symbol or "").upper())
        if data is None:
            return {}
        now = self.clock.astimezone(IST)
        minute = now.replace(second=0, microsecond=0)
        minute_ts = float(minute.timestamp())
        ts = data["ts"]
        end = int(np.searchsorted(ts, minute_ts, side="left"))
        start = max(0, end - back - 1)
        out: dict = {}
        if end - start >= 2:
            high, low, close = (data[k][start + 1:end] for k in ("high", "low", "close"))
            ok = close > 0
            if ok.any():
                out["range_bps"] = float(np.median((high[ok] - low[ok]) / close[ok]) * 1e4)
            # Groww's volume is the session's running total: a minute's own volume is the step from the minute
            # before on the same day, and the day's first minute its own print.
            cum = data["volume"][start:end]
            day = ((ts[start:end] + 19_800) // 86_400).astype("int64")
            own = np.where(day[1:] == day[:-1], cum[1:] - cum[:-1], cum[1:])
            own = own[own > 0]
            if len(own):
                out["vol"] = float(own.mean())
        if trigger is not None:
            out["through"] = self._traded_through(data, now, float(trigger))
        return out

    def _traded_through(self, data: dict, now: dt.datetime, trigger: float) -> bool:
        """Whether the walked price was on one side of `trigger` a step ago and is at or past it now, inside minutes
        that follow one another without the later one opening beyond it (that is a gap, not a touch)."""

        def at(when: dt.datetime) -> tuple[float, float, float] | None:
            minute = when.replace(second=0, microsecond=0)
            idx = int(np.searchsorted(data["ts"], float(minute.timestamp()), side="left"))
            if idx >= len(data["ts"]) or data["ts"][idx] != float(minute.timestamp()):
                return None
            o, h, low, c = (float(data[k][idx]) for k in ("open", "high", "low", "close"))
            price, _, _ = _path_price(o, h, low, c, (when - minute).total_seconds() / 60.0)
            return price, o, float(minute.timestamp())

        here, before = at(now), at(now - dt.timedelta(seconds=STEP_SECONDS))
        if here is None or before is None:
            return False
        price, opened, minute_now = here
        prev, _, minute_prev = before
        if (prev > trigger) == (price > trigger) and price != trigger:
            return False  # it did not cross in this step
        if minute_now != minute_prev and (prev > trigger) != (opened > trigger) and opened != trigger:
            return False  # the new minute opened beyond the trigger
        return True


def _as_int64(values: np.ndarray) -> np.ndarray:
    """float64 → int64 the way pandas' astype("int64") does it: refused on NaN / inf, else truncated."""
    if not np.isfinite(values).all():
        raise pd.errors.IntCastingNaNError("Cannot convert non-finite values (NA or inf) to integer")
    return values.astype("int64")


class LocalFills:
    """Fills at the quoted price, locally. There is deliberately no Groww SDK in here.

    Shared by the replay and the research desk: neither can reach the Groww
    order API, whatever mode the live desk is in.
    """

    mode = "PAPER"
    token = ""
    ORDER_PREFIX = "LOCAL"

    def __init__(self):
        self.last_error = ""
        self._seq = 0
        self._orders: dict[str, tuple[str, float | None]] = {}

    def set_mode(self, mode: str, token: str | None = None) -> None:  # noqa: ARG002
        self.mode = "PAPER"

    def adopt_saved_session(self, *, force: bool = False) -> None:  # noqa: ARG002
        return None

    def _id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq:06d}"

    async def place_entry(self, symbol: str, side: str, qty: int, ltp: float) -> OrderAck:  # noqa: ARG002
        px = round_price(symbol, ltp)
        oid = self._id(self.ORDER_PREFIX)
        self._orders[oid] = ("FILLED", px)
        return OrderAck(oid, "FILLED", px)

    async def place_exit(self, symbol: str, side: str, qty: int, ltp: float) -> OrderAck:  # noqa: ARG002
        return await self.place_entry(symbol, side, qty, ltp)

    async def place_sl(self, symbol: str, side: str, qty: int, trigger: float) -> OrderAck:  # noqa: ARG002
        oid = self._id(f"{self.ORDER_PREFIX}SL")
        self._orders[oid] = ("TRIGGER_PENDING", None)
        return OrderAck(oid, "TRIGGER_PENDING", None)

    async def cancel_order(self, order_id: str) -> None:
        if order_id in self._orders and self._orders[order_id][0] != "FILLED":
            self._orders[order_id] = ("CANCELLED", None)

    async def get_order_status(self, order_id: str) -> str:
        return self._orders.get(order_id, ("", None))[0]

    async def read_order(self, order_id: str) -> tuple[str, float | None]:
        return self._orders.get(order_id, ("", None))

    async def net_quantity(self, symbol: str) -> int | None:  # noqa: ARG002
        return None


class ReplayBroker(LocalFills):
    """Replayed quotes, local fills."""

    ORDER_PREFIX = "REPLAY"

    def __init__(self, feed: ReplayFeed):
        super().__init__()
        self.feed = feed
        self.data_source = "REPLAY"
        # Realistic fills (fill_model.py): set by ReplaySession for a run that keeps a model; None = the plain fill
        # at the walked price, as always.
        self.fills: fill_model.Model | None = None
        self.fill_tally = fill_model.Tally()
        self._exit_hint: tuple[str, str, float | None] | None = None

    def note_exit(self, symbol: str, reason: str, trigger: float | None) -> None:
        """Told by the engine just before an exit order: why it closes and where its stop stood, so a stop fills
        as a stop (fill_model)."""
        self._exit_hint = ((symbol or "").upper(), reason or "", trigger)

    def _model_fill(self, symbol: str, side: str, qty: int, ltp: float, kind: str, trigger: float | None) -> OrderAck:
        model = self.fills
        plain = round_price(symbol, ltp)
        px = plain
        if model is not None:
            try:
                ctx = self.feed.fill_context(symbol, trigger if kind == "stop" else None)
                px, _ = model.fill(symbol, side, qty, float(ltp), kind, ctx, trigger)
                px = round_price(symbol, px)
                self.fill_tally.add(kind, side, qty, plain, px)
            except Exception:  # noqa: BLE001 - a fill must never fail on the model
                logger.exception("fill model failed for %s; plain fill used", symbol)
                px = plain
        oid = self._id(self.ORDER_PREFIX)
        self._orders[oid] = ("FILLED", px)
        return OrderAck(oid, "FILLED", px)

    async def place_entry(self, symbol: str, side: str, qty: int, ltp: float) -> OrderAck:
        if self.fills is None:
            return await super().place_entry(symbol, side, qty, ltp)
        return self._model_fill(symbol, side, qty, ltp, "entry", None)

    async def place_exit(self, symbol: str, side: str, qty: int, ltp: float) -> OrderAck:
        hint, self._exit_hint = self._exit_hint, None
        if self.fills is None:
            return await super().place_exit(symbol, side, qty, ltp)
        stop = hint is not None and hint[0] == (symbol or "").upper() and hint[1] in fill_model.STOP_REASONS
        return self._model_fill(symbol, side, qty, ltp, "stop" if stop else "exit", hint[2] if stop else None)

    async def refresh(self, symbol: str) -> tuple[float, pd.DataFrame, str]:
        ltp, frame = self.feed.quote(symbol)
        return ltp, frame, "REPLAY"


class ReplayEngine(StrategyEngine):
    """The SMA bot on a replayed day: its own clock, books and broker."""

    records_ticks = False  # its prices are walked from minute candles
    is_backtest = True  # backtest-only settings (order_gate.wait_missing_pass) apply here
    asks_history = False  # its candles are loaded for the run (warmup_days)
    # The all-bots day target / stop loss / square-off time, profit safety net and trailing stop (all_bots_guard.py),
    # judged on this replayed day's own P&L and clock, so a backtest shows what the rule would have done.
    day_guard = True
    _guard_minute: dt.datetime | None = None
    # The automatic profit safety net's usual good day for this replayed day (all_bots_guard.usual_day of the run's
    # own earlier days), set by ReplaySession; None = not known yet (the automatic net waits).
    guard_usual: float | None = None
    uses_wallet = True  # a replay takes margin from the bots' practice wallet (owner's choice)

    def __init__(
        self,
        feed: ReplayFeed,
        symbols: list[str],
        run_id: int | None = None,
        bot: int = 1,
        settings: dict | None = None,
        arm_windows: dict[str, list[tuple[int, int]]] | None = None,
        force_on_arm: set[str] | None = None,
        fast: dict | None = None,
        chain: dict | None = None,
        on_bot: dict[str, int] | None = None,
        sources: dict[str, str] | None = None,
        pick_qty: int = 0,
        ready_gate: dict[str, dict] | None = None,
        ready_max: int = 0,
        ready_every: int = 5,
        ready_enter: bool = False,
        ready_cross: int = 0,
        day_trade_cap: int = 0,
        side_on_arm: dict[str, tuple[str, str]] | None = None,
        side_from: dict[str, int] | None = None,
        own_qty: set[str] | None = None,
        side_word: str = "one-sided",
        side_only: set[str] | None = None,
        side_hold_min: int = 0,
    ):
        self.feed = feed
        # One-sided backtest's "enter at once" (one_sided_picks.py): {symbol: (LONG/SHORT, entry reason)} entered at
        # their arm minute through direct_order (no signal read, no flip), once each.
        self.side_on_arm = dict(side_on_arm or {})
        # Not before this epoch second: a pick the bot already had armed (armed_part) is armed from the open.
        self.side_from = dict(side_from or {})
        # Stocks that keep the bot's own quantity under `pick_qty`: the bot's armed ones no scan picked (armed_part).
        self.own_qty = set(own_qty or ())
        self._sided: set[str] = set()
        # The news backtest (news_picks.py) enters the same way: what its order is called, the stocks on which nothing
        # else may open a trade (`_trend_only_hit`), and the minutes after which its trade is closed (0 = the bot's
        # own exits only). `on_sided(symbol, result)` hears what became of each order.
        self.side_word = side_word
        self.side_only = set(side_only or ())
        self.side_hold_min = max(0, int(side_hold_min or 0))
        self.on_sided = None
        # Auto-arm replay's "only when the bot would trade it now" (auto_arm.ready_gate): each pick is armed only once
        # this bot would trade it at once (ready_refusal), asked every `ready_every` minutes from its pick minute, at
        # most `ready_max` a day in the order they became ready. None = armed at the pick minute (the old way).
        self.ready_gate = ready_gate
        self.ready_max = int(ready_max or 0)
        self.ready_every = max(1, int(ready_every or 5))
        # The Bot-ready backtest's "enter when armed" (a stock admitted by the gate is ordered at once on the verdict's
        # side, BOT_READY) and "only a fresh cross" (ready_read's cross_within).
        self.ready_enter = bool(ready_enter)
        self.ready_cross = max(0, int(ready_cross or 0))
        self._ready_orders: list[tuple[str, str, str]] = []
        self._ready_in: dict[str, int] = {}
        self._ready_slot: dict[str, int] = {}
        self.ready_why: dict[str, str] = {}
        self.ready_info: dict[str, dict] = {}
        self.on_ready = None
        # A saved-scan backtest's own quantity for every picked stock (saved_picks.py), 0 = the bot's own.
        self.pick_qty = max(0, int(pick_qty or 0))
        # Trade list source chips of a pick run's stocks ({symbol: "Auto-arm: Most active"}), merged over the live
        # bot's own in load_config, so the Most active rules (pressure_exit.py) see a replayed pick as Most active.
        self.pick_sources = dict(sources or {})
        # Play the hand-offs (handoff_chain.py): a stock handed to Bot 2 / Bot 3 stays in the run and trades
        # with that bot's settings from the run's snapshot. None = the old way (dropped from the run).
        self.chain = chain
        self._on_bot: dict[str, int] = {}
        self._chain_fields: dict[str, dict] = {}
        self._chain_orders: list[tuple[str, str]] = []
        self.chain_log: list[dict] = []
        # Fast-mover hand-off to Bot 5 (fast_bot.replay_snapshot): None = off for this run.
        self.fast = fast
        self._fast_watch = None
        self._fast_moved: dict[str, dict] = {}
        # Bot 5 entries on each moved stock (`bot5_trades`), and the stocks already sent back to this bot.
        self._fast_opened: dict[str, int] = {}
        self._fast_back: set[str] = set()
        # Each fast move this day (time, stock, side, why, what happened), for the Bot 5 tab's view of the replay.
        self.fast_log: list[dict] = []
        if fast:
            self.entry_gate = self._fast_gate
        # "Replay as armed" (arm_log.py): each stock trades only while it was armed live that
        # day, {symbol: [(start, end) epoch seconds]}. None = every replayed stock all day.
        self.arm_windows = arm_windows
        # Auto-arm replay's "Force order when armed": these stocks are entered at once at their arm minute
        # (force_order(auto=True), the entry rule picks the side), once each (_forced).
        self.force_on_arm = set(force_on_arm or ())
        self._forced: set[str] = set()
        self._armed_before: set[str] | None = None
        self.run_id = run_id
        # The run's "Max trades / day" (day_cap_part); 0 = no cap.
        self.day_trade_cap = max(0, int(day_trade_cap or 0))
        # A resumed run plays the settings it was started with, not today's.
        self.saved_settings = dict(settings) if settings else None
        # Whose settings it plays: bot 1 (the main desk) or bots 2-4 (settings rows 3-5).
        # Only read here; a replay never writes to a bot's settings row.
        self.bot_id = int(bot)
        self.config_id = 1 if self.bot_id == 1 else self.bot_id + 1
        # With the ready gate a pick joins the replayed stocks only once it is armed (the gate may hold a whole scan
        # list, far more than a bot's Trade list takes).
        gated = {g.upper() for g in (ready_gate or {})}
        self.replay_symbols = [s.upper() for s in symbols if s.upper() not in gated][:MAX_TRADE_SYMBOLS]
        # Set by ReplaySession: a "Recovered" exit moves the stock to Bot 2 (recovery.py).
        self.on_handoff = None
        super().__init__(broker=ReplayBroker(feed))
        if chain is not None:
            self.breakout_arrival = self._chain_arrival
            self.handoff_order = self._chain_order
            for name, to_bot in (on_bot or {}).items():
                self._play_as(name, int(to_bot))
        self._session_date = feed.clock.date().isoformat()
        with session_factory()() as db:
            top = db.query(TradeLog.id).order_by(TradeLog.id.desc()).first()
        self._min_trade_id = int(top[0]) if top else 0

    def _now(self) -> dt.datetime:
        return self.feed.clock

    def _armed_now(self) -> list[str]:
        if self.arm_windows is None:
            return self.replay_symbols
        when = int(self._now().timestamp())
        return [s for s in self.replay_symbols if arm_log.armed_at(self.arm_windows.get(s, []), when)
                and (self.ready_gate is None or s not in self.ready_gate or s in self._ready_in)]

    async def _ready_pass(self, now: dt.datetime) -> None:
        """The ready gate (auto_arm.ready_gate): admit each pick once this bot would trade it at once."""
        if not self.ready_gate:
            return
        when = int(now.timestamp())
        asked = 0
        for name, info in sorted(self.ready_gate.items(), key=lambda kv: kv[1]["start"]):  # stable: the picks' own order
            if name in self._ready_in or info["start"] > when or (info.get("end") and when > info["end"]):
                continue
            if (self.ready_max and len(self._ready_in) >= self.ready_max) or len(self.replay_symbols) >= MAX_TRADE_SYMBOLS:
                break
            verdict = None
            if info.get("check"):
                slot = (when - info["start"]) // (self.ready_every * 60)
                if self._ready_slot.get(name) == slot:
                    continue
                self._ready_slot[name] = slot
                asked += 1
                if asked % 10 == 0:
                    await asyncio.sleep(0)  # a whole scan list is asked: let the page requests through
                try:
                    if info.get("side") is None:
                        # The Bot-ready backtest: the bot's own signal picks the side.
                        verdict = await self.ready_verdict(name, None, cfg=self._cfg_cache, cross_within=self.ready_cross)
                        why = verdict.get("why")
                    else:
                        why = await self.ready_refusal(name, info["side"])
                except Exception as exc:  # noqa: BLE001 - a failed check never arms
                    why = f"the check failed ({str(exc).strip() or type(exc).__name__})"
                if why:
                    self.ready_why[name] = why
                    if info.get("side") is not None:
                        self._signals[name] = f"{name} not armed yet — Bot {self.bot_id} would not trade it now: {why}"
                    continue
            self._ready_in[name] = when
            if name not in self.replay_symbols:
                self.replay_symbols.append(name)
            self.ready_why.pop(name, None)
            if verdict:
                self.ready_info[name] = {"side": verdict.get("side"), "signal": verdict.get("signal")}
                if self.ready_enter and verdict.get("side") in ("LONG", "SHORT"):
                    self._ready_orders.append((name, verdict["side"], str(verdict.get("signal") or "")))
            if callable(self.on_ready):
                try:
                    self.on_ready(name, now.strftime("%H:%M"))
                except Exception:  # noqa: BLE001 - bookkeeping only
                    pass

    async def tick(self, now: dt.datetime) -> None:
        await self._ready_pass(now)
        if self.arm_windows is not None:
            armed = set(self._armed_now())
            if self._armed_before is not None:
                # Armed now, as it was live: a cross already on the tape is not traded (main.py's arm route).
                for name in armed - self._armed_before:
                    self._skip_cross_until[name] = None
            self._armed_before = armed
        await super().tick(now)
        if self.force_on_arm and self.arm_windows is not None:
            for name in sorted(set(self._armed_now()) & self.force_on_arm - self._forced):
                self._forced.add(name)
                try:
                    result = await self.force_order(name, auto=True)
                except ForceRefused as exc:
                    result = f"not ordered: {exc}"
                self._signals[name] = f"{name} auto-arm force order — {result}"
        if self.side_on_arm and self.arm_windows is not None and self.status == "RUNNING":
            when = int(now.timestamp())
            for name in sorted(set(self._armed_now()) & set(self.side_on_arm) - self._sided):
                if when < self.side_from.get(name, 0):
                    continue
                self._sided.add(name)
                if name in self.positions:
                    self._sided_result(name, "not ordered: the bot already held it")
                    continue
                direction, why = self.side_on_arm[name]
                try:
                    opened = await self.direct_order(
                        name, "BULLISH" if direction == "LONG" else "BEARISH", why=why,
                        note="one-sided order book" if self.side_word == "one-sided" else self.side_word, flip=False,
                    )
                except ForceRefused as exc:
                    opened = f"not ordered: {exc}"
                self._signals[name] = f"{name} {self.side_word}, entered at once — {opened}"
                self._sided_result(name, opened)
        if self.side_hold_min and self.positions:
            await self._close_held_long(now)
        if self.status != "RUNNING" and self.status != "STOPPED":
            self._ready_orders.clear()  # paused or halted: the stock stays armed for the bot's own signal
        while self._ready_orders and self.status == "RUNNING":
            # The Bot-ready backtest's "enter when armed": the checks passed on this tick, so the order goes now
            # (a stock armed on the day's first, priming tick is ordered on the next one, seconds later).
            name, direction, note = self._ready_orders.pop(0)
            if name in self.positions:
                continue
            try:
                opened = await self.direct_order(
                    name, "BULLISH" if direction == "LONG" else "BEARISH", why="BOT_READY",
                    note=f"every entry check passed ({note})", flip=True,
                )
            except ForceRefused as exc:
                opened = f"not ordered: {exc}"
            self._signals[name] = f"{name} armed by the Bot-ready scan, entered at once — {opened}"
        while self._chain_orders:
            # Bot 2 orders at once after a hand-off (handoff_now), played here after the tick that moved it.
            name, direction = self._chain_orders.pop(0)
            signal = "BULLISH" if direction == "LONG" else "BEARISH"
            try:
                opened = await self.direct_order(name, signal, why="HANDOFF", note=f"hand-off to Bot {self._on_bot.get(name, self.bot_id)}")
            except ForceRefused as exc:
                opened = f"not ordered: {exc}"
            self._signals[name] = f"{name}: Bot {self._on_bot.get(name, self.bot_id)} at once — {opened}"
        if self.fast and self.status == "RUNNING":
            await self._fast_replay(now)
        if self.day_guard and self.status != "HALTED":
            await self._check_day_guard(now)

    def _sided_result(self, name: str, text: str) -> None:
        if callable(self.on_sided):
            try:
                self.on_sided(name, text)
            except Exception:  # noqa: BLE001 - bookkeeping only
                logger.exception("noting the order of %s failed", name)

    async def _close_held_long(self, now: dt.datetime) -> None:
        """The news backtest's "close after N minutes": a trade the news opened and the bot's own exits left open."""
        for name, pos in list(self.positions.items()):
            if not news_picks.is_news_trade(getattr(pos, "entry_why", None)):
                continue
            entered = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
            if (now - entered).total_seconds() < self.side_hold_min * 60:
                continue
            try:
                await self.close_symbol(name, reason=news_picks.HOLD_EXIT, trade_id=pos.trade_id)
            except ForceRefused as exc:
                self._signals[name] = f"{name} not closed after {self.side_hold_min} min: {exc}"

    def _trend_only_hit(self, cfg, why: str | None) -> str | None:
        # The news backtest's "only the news opens trades": the bot's own signals still close, they never open.
        if self.side_only and (cfg.symbol or "").upper() in self.side_only:
            reason = str(why or "SMA_CROSS").split(":", 1)[0].split("@", 1)[0]
            if not reason.startswith(trend_trade.PASS_REASONS):
                return "only the news opens trades on this stock in this backtest"
        return super()._trend_only_hit(cfg, why)

    async def _check_day_guard(self, now: dt.datetime) -> None:
        """Once per replayed minute: this day's P&L (closed + open, before charges) against the
        all-bots target / stop loss, and the replay clock against the all-bots square-off time.
        A hit squares off and stops this replayed day, as the live guard does to every bot."""
        minute = now.replace(second=0, microsecond=0)
        if minute == self._guard_minute:
            return
        self._guard_minute = minute
        with session_factory()() as db:
            row = db.get(BotConfig, 1)
            if row is None:
                return
            usual = self.guard_usual
            target, stop = all_bots_guard.limits(row, usual=usual)
            at = all_bots_guard.squareoff_at(row)
            rule = all_bots_guard.trail_rule(row, usual=usual)
            extra = all_bots_guard.net_extra(row) if rule else None
            trailing = all_bots_guard.tsl_rule(row)
            notes = {kind: all_bots_guard.auto_note(row, kind, stop, usual) for kind in ("trail", "stop")}
        if not (target or stop or at or rule or trailing):
            return
        # The closed part is a DB read: off the event loop (it froze the backtest server's pages on every replayed
        # minute). The replay awaits it before going on, so the same day still gives the same trades.
        closed = await asyncio.to_thread(all_bots_guard.closed_total, [self])
        amount = round(closed + all_bots_guard.open_total([self]), 2)
        # The profit safety net follows this replayed day's own best P&L (a fresh engine each day).
        prev = getattr(self, "_day_peak", None)
        self._day_peak = amount if prev is None else max(prev, amount)
        # Strong-start days: this replayed day's best before the strong-start time.
        if extra and extra["strong_at"] and now.time() < extra["strong_at"]:
            self._day_early = max(getattr(self, "_day_early", 0.0) or 0.0, amount)
        floor = all_bots_guard.net_floor(self._day_peak, rule, extra, now.time(), getattr(self, "_day_early", 0.0) or 0.0)
        tsl = all_bots_guard.tsl_level(self._day_peak, trailing)
        kind = all_bots_guard.verdict(amount, target, stop, now, at, floor, tsl)
        if kind:
            await all_bots_guard.trip([self], kind, amount, target, stop, at, floor, self._day_peak, notes.get(kind, ""),
                                      tsl)

    async def _fast_replay(self, now: dt.datetime) -> None:
        """The fast-mover hand-off on a replayed day (fast_bot.py): a held stock moving fast its way is cut
        (FAST_MOVE_HANDOFF) and opened again the same side at once with Bot 5's settings, which it keeps for
        the rest of this day (FAST_MOVE). Each stock once a day, at most `max_day` a day."""
        raw = dict(self.fast.get("settings") or {})
        # A run started before the profit check plays as it did then (Resume keeps the result).
        raw.setdefault("min_profit_pct", 0.0)
        raw.setdefault("bot5_trades", 0)
        raw.setdefault("entry_checks", False)  # a run saved before the check plays without it
        settings = fast_bot.clean(raw)
        if not settings.on or self.bot_id not in settings.sources:
            return
        if self._fast_watch is None:
            self._fast_watch = fast_bot.FastBot()
        limit = settings.bot5_trades
        for name in list(self._fast_moved):
            if limit and self._fast_opened.get(name, 0) >= limit and self.positions.get(name) is None:
                # Bot 5's trades are done: back to this bot's own settings for the rest of the day.
                self._fast_moved.pop(name)
                self._fast_back.add(name)
                self._signals[name] = f"{name}: back to Bot {self.bot_id} after {limit} Bot {fast_bot.TARGET_BOT} trade(s)"
        stamp = now.timestamp()
        for name, pos in list(self.positions.items()):
            price = self._ltps.get(name)
            if pos is None or not price or name in self._fast_moved or name in self._fast_back:
                continue
            hist = self._fast_watch.note(name, price, stamp, settings)
            if len(self._fast_moved) >= settings.max_day or not fast_bot.in_profit(pos, price, settings):
                continue
            why = fast_bot.fast(hist, pos.direction, stamp, settings)
            if why:
                await self._fast_move(name, pos.direction, why)

    def _fast_gate(self, engine, symbol: str) -> str | None:  # noqa: ARG002
        """A moved stock takes at most `bot5_trades` entries on Bot 5's settings (StrategyEngine.entry_gate)."""
        name = (symbol or "").upper()
        if name not in self._fast_moved:
            return None
        raw = dict(self.fast.get("settings") or {})
        raw.setdefault("bot5_trades", 0)
        limit = fast_bot.clean(raw).bot5_trades
        if limit and self._fast_opened.get(name, 0) >= limit:
            return f"Bot {fast_bot.TARGET_BOT} has made its {limit} trade(s) on {name}: back to Bot {self.bot_id}"
        self._fast_opened[name] = self._fast_opened.get(name, 0) + 1
        return None

    def _note_fast(self, name: str, direction: str, why: str, result: str, moved: bool) -> None:
        self.fast_log.append(
            {
                "at": self._now().strftime("%H:%M"),
                "symbol": name,
                "side": direction,
                "why": why,
                "result": result,
                "moved": moved,
                "from_bot": self.bot_id,
            }
        )
        del self.fast_log[:-100]

    async def _fast_move(self, name: str, direction: str, why: str) -> None:
        await self._fast_move_inner(name, direction, why)
        note = self._signals.get(name, "")
        result = note.split("): ", 1)[-1] if note else ""
        moved = name in self._fast_moved
        self._note_fast(name, direction, why, result, moved)
        # The hand-off trail (handoff_log.py): in a replay the stock stays in this bot's book on Bot 5's settings.
        self._log_handoff(
            name,
            fast_bot.TARGET_BOT,
            "FAST_MOVE",
            why,
            (f"moved to Bot {fast_bot.TARGET_BOT}'s settings (replay) — {result}" if moved else result or "not moved"),
            self._cfg_cache,
            None,
            False,
        )

    async def _fast_move_inner(self, name: str, direction: str, why: str) -> None:
        raw = dict(self.fast.get("settings") or {})
        raw.setdefault("entry_checks", False)
        side = fast_bot.bot5_side(direction, fast_bot.clean(raw))  # flip = Bot 5 takes the other side
        if fast_bot.clean(raw).entry_checks:
            # Bot 5's own entry checks, with its settings for this stock, before the trade is cut.
            from strategy_engine import _cfg_for

            cfg = _cfg_for(self.load_config(), name)
            for key, value in fast_bot.bot5_overrides(self.fast, name).items():
                setattr(cfg, key, value)
            refused = fast_bot.entry_refusal(self._frames.get(name), cfg, side, self._ltps.get(name))
            if refused:
                self._signals[name] = f"{name} fast move ({why}): not moved, Bot {fast_bot.TARGET_BOT}'s entry check says no: {refused}"
                return
        if fast_bot.clean(raw).keep_trade:
            # Keep mode: the trade stays; a replay plays one bot, so Bot 5's order next to it cannot be
            # played here (the run shows the move in the signal line only).
            self._fast_back.add(name)
            self._signals[name] = (
                f"{name} fast move ({why}): trade kept (keep mode); Bot {fast_bot.TARGET_BOT}'s own order is not played in a replay"
            )
            return
        try:
            await self.close_symbol(name, reason=fast_bot.EXIT_REASON)
        except ForceRefused as exc:
            self._signals[name] = f"{name} fast move ({why}): not moved, the trade could not be closed ({exc})"
            return
        self._fast_moved[name] = fast_bot.bot5_overrides(self.fast, name)
        signal = "BULLISH" if side == "LONG" else "BEARISH"
        flip = " (flip)" if side != direction else ""
        try:
            opened = await self.direct_order(
                name, signal, why=fast_bot.ENTRY_REASON, note=f"fast mover to Bot {fast_bot.TARGET_BOT}: {why}{flip}"
            )
        except ForceRefused as exc:
            opened = f"not ordered: {exc}"
        self._signals[name] = f"{name} fast move ({why}): cut; Bot {fast_bot.TARGET_BOT}'s settings {opened}"

    def _play_as(self, symbol: str, to_bot: int) -> None:
        name = (symbol or "").upper()
        fields = handoff_chain.overrides(self.chain, to_bot, name, self.bot_id)
        if to_bot == self.bot_id and not fields:
            self._on_bot.pop(name, None)
            self._chain_fields.pop(name, None)
            return
        self._on_bot[name] = to_bot
        self._chain_fields[name] = fields

    def _origin_bot(self, symbol: str) -> int | None:
        """In a backtest that plays the hand-offs, "back" is the replayed bot (stop_handoff.py)."""
        if getattr(self, "chain", None) is not None:
            name = (symbol or "").upper()
            return self.bot_id if self._on_bot.get(name, self.bot_id) != self.bot_id else None
        return super()._origin_bot(symbol)

    def _acting_bot(self, symbol: str) -> int:
        """With hand-offs played, a handed-off stock trades as the bot it was moved to."""
        if getattr(self, "chain", None) is None:
            return int(self.bot_id)
        return int(self._on_bot.get((symbol or "").upper(), self.bot_id))

    def _handoff_origin(self, symbol: str) -> int | None:
        """In a backtest every stock starts on the replayed bot; a stock played on another bot came from it."""
        if getattr(self, "chain", None) is None:
            return None
        return int(self.bot_id) if self._acting_bot(symbol) != int(self.bot_id) else None

    def _keeps_both(self) -> bool:
        """One trade per stock here: a trend hand-off (breakout_when IN_PROFIT) hands the trade over."""
        return False

    def _chain_hand_off(self, from_bot: int, symbol: str, to_bot: int) -> str:
        """Play a hand-off inside this backtest (handoff_chain.py): the stock stays and trades with the target bot's
        settings from now on. The live Trade lists are not touched."""
        name = (symbol or "").upper()
        to_bot = int(to_bot)
        current = self._on_bot.get(name, self.bot_id)
        if current == to_bot:
            return f"already on Bot {to_bot}: no handoff"
        self._play_as(name, to_bot)
        self.hold_for_next_cross([name])
        self.chain_log.append(
            {"at": self._now().strftime("%H:%M"), "day": self._session_date, "symbol": name, "from_bot": current, "to_bot": to_bot}
        )
        del self.chain_log[:-200]
        return f"moved to Bot {to_bot} (played in this backtest) — waits for its next cross"

    def _chain_arrival(self, to_bot: int, symbol: str, arrival) -> str:
        """Bot 3 enters on the breakout's side at once (breakout.arrive on the live bots), here on this engine."""
        self.queue_breakout_entry(symbol, arrival)
        side = "buy" if arrival.direction == "LONG" else "sell"
        return f"Bot {to_bot} will {side} on a pullback to {arrival.limit:.2f}"

    def _chain_order(self, to_bot: int, symbol: str, direction: str) -> str:
        """Bot 2 orders at once (handoff_now, recovery.order_now on the live bots), after this tick."""
        self._chain_orders.append(((symbol or "").upper(), direction))
        return f"Bot {to_bot} {'buys' if direction == 'LONG' else 'sells'} at once"

    async def _open(self, direction, cross_price, atr, cfg, now, why: str = "SMA_CROSS") -> None:
        played = self._on_bot.get((cfg.symbol or "").upper())
        if played is not None and played != self.bot_id:
            why = handoff_chain.tag(why, played)  # this trade is the other bot's, played in the backtest
        before = self.trades_today
        await super()._open(direction, cross_price, atr, cfg, now, why=why)
        if self._as_other_bot(cfg.symbol) and self.trades_today > before:
            self.trades_today -= 1  # live, that bot counts it on its own max trades a day

    def _as_other_bot(self, symbol: str) -> bool:
        """This stock plays as another bot now (a hand-off or a fast mover), so this bot's day limit is not its."""
        name = (symbol or "").upper()
        return name in self._fast_moved or self._on_bot.get(name, self.bot_id) != self.bot_id

    def _day_cap(self, cfg) -> int:
        return REPLAY_TRADE_CAP if self._as_other_bot(getattr(cfg, "symbol", "")) else super()._day_cap(cfg)

    def _hand_off(self, from_bot: int, symbol: str, source_live: bool, to_bot: int = recovery.HANDOFF_BOT, chop: bool | None = None, keep_source: bool = False) -> str:  # noqa: ARG002
        """Hand-off in a replay. With "Play hand-offs" on (`chain`), it is played inside the run (`_chain_hand_off`).
        Off, the stock really moves (to Bot 2 by recovery.py, back to Bot 3 by breakout.py).

        The owner checks the hand-off after hours on replays. Practice money only, so a
        LIVE target bot is never armed. The stock is then dropped from the rest of this replay,
        as the bot it left would stop trading it.
        """
        if getattr(self, "chain", None) is not None:
            return self._chain_hand_off(from_bot, symbol, to_bot)
        text = recovery.handoff(from_bot, symbol, source_live=False, to_bot=to_bot)
        if text.startswith("moved"):
            name = (symbol or "").upper()
            self.replay_symbols = [s for s in self.replay_symbols if s != name]
            if self.on_handoff is not None:
                self.on_handoff(name)
        return text

    def _alert(self, message: str, critical: bool = False, call: bool = False, kind: str = "trade") -> None:  # noqa: ARG002
        return None

    def _fade_unarm(self, symbol: str) -> str:
        """Trend faded in a replay (fade_unarm.py): the stock leaves this run only; the live Trade list is untouched."""
        name = (symbol or "").upper()
        self.replay_symbols = [s for s in self.replay_symbols if s != name]
        return "dropped from the rest of this replay day"

    def load_config(self) -> BotConfig:
        # The bot's row as saved now, read on every call as before, so a Save applies from the next tick.
        # Plain column values (config_row), not an ORM object loaded and detached first: this runs every tick.
        # It stands for StrategyEngine.load_config's read, so keep the two in step.
        # A bot with a Backtest copy of its settings plays that (backtest_settings.py); the Trade list stays live.
        data = backtest_settings.overlay(self.bot_id, config_row(self.config_id))
        if self.saved_settings:
            for name, value in self.saved_settings.items():
                if name == "stock_settings":
                    data[name] = value if isinstance(value, str) else json.dumps(value or {})
                elif name in data and name not in ("id", "symbol", "trade_symbols", "trading_mode"):
                    data[name] = value
        if self.pick_qty:
            # Saved-scan backtest: every picked stock at the run's quantity (saved_picks.py).
            own = stock_settings(SimpleNamespace(stock_settings=data.get("stock_settings")))
            for name in self.replay_symbols:
                if name not in self.own_qty:
                    own[name] = {**own.get(name, {}), "qty": self.pick_qty}
            data["stock_settings"] = json.dumps(own)
        if self._chain_fields:
            # A stock handed to Bot 2 / Bot 3 in this backtest plays with that bot's settings (handoff_chain.py).
            own = stock_settings(SimpleNamespace(stock_settings=data.get("stock_settings")))
            for name, fields in self._chain_fields.items():
                own[name] = {**own.get(name, {}), **fields}
            data["stock_settings"] = json.dumps(own)
        if self._fast_moved:
            # A stock the fast-mover hand-off moved plays the rest of the day on Bot 5's settings.
            own = stock_settings(SimpleNamespace(stock_settings=data.get("stock_settings")))
            for name, fields in self._fast_moved.items():
                own[name] = {**own.get(name, {}), **fields}
            data["stock_settings"] = json.dumps(own)
        if self.pick_sources:
            try:
                own_sources = json.loads(data.get("trade_sources") or "{}")
            except (TypeError, ValueError):
                own_sources = {}
            data["trade_sources"] = json.dumps({**(own_sources if isinstance(own_sources, dict) else {}),
                                                **self.pick_sources})
        data["trading_mode"] = "REPLAY"
        data["max_trades_per_day"] = self.day_trade_cap or REPLAY_TRADE_CAP
        data["trade_symbols"] = ",".join(self._armed_now())
        view = (data.get("symbol") or "").upper()
        data["symbol"] = view if view in self.replay_symbols else (self.replay_symbols[0] if self.replay_symbols else "")
        cfg = config_from(data)  # read every tick: the cheap BotConfig (strategy_engine.config_from)
        self._cfg_cache = cfg
        return cfg

    def _refresh_tick_sizes(self) -> None:
        return None

    def _marker_book(self, cfg: BotConfig | None):  # noqa: ARG002
        """Only this run's trades. Replaying the same day again must not stack markers."""
        if self.run_id is not None:
            return TradeLog.run_id == self.run_id
        return (TradeLog.mode == "REPLAY") & (TradeLog.id > self._min_trade_id)

    def snapshot(self) -> dict:
        snap = super().snapshot()
        snap["max_trades"] = self.day_trade_cap or None  # None = no cap on this replay
        return snap

    def release_trade_cap(self, new_max: int | None = None) -> bool:  # noqa: ARG002
        # The run keeps the cap it started with: raising the bot's own number does not change a run being played.
        return super().release_trade_cap(self.day_trade_cap or REPLAY_TRADE_CAP)


def pick_sources(rule, picked: list[dict]) -> dict[str, str]:
    """The Trade list source chip each picked stock would have had live: a Most active pick backtest's stocks and
    an auto-arm replay's Most active arms read as Most active (pressure_exit.from_most_active), the rest as their
    source. Without it a replayed pick never counted as Most active and the buyers / sellers rules never applied."""
    kind = getattr(rule, "kind", None)
    out: dict[str, str] = {}
    for p in picked:
        name = str(p.get("symbol") or "").upper()
        if not name:
            continue
        if kind == "ACTIVE":
            out[name] = "Most active pick"
        elif kind == saved_picks.KIND:
            out[name] = "Most active pick"
        elif kind == cross_picks.KIND:
            out[name] = cross_picks.SOURCE_LABEL
        elif kind == one_sided_picks.KIND:
            out[name] = one_sided_picks.SOURCE_LABEL
        elif kind == turn_picks.KIND:
            out[name] = turn_picks.SOURCE_LABEL
        elif kind == one_way_picks.KIND:
            out[name] = one_way_picks.SOURCE_LABEL
        elif kind == news_picks.KIND:
            out[name] = news_picks.SOURCE_LABEL
        elif kind == auto_arm.KIND and p.get("source") == auto_arm.READY_SOURCE:
            out[name] = auto_arm.READY_SOURCE
        elif kind == auto_arm.KIND and p.get("source"):
            out[name] = f"Auto-arm: {p['source']}"
    return out


def _is_fast(reason: str | None) -> bool:
    return (reason or "").startswith(fast_bot.ENTRY_REASON)


def bot5_view(eng: "ReplayEngine", snap: dict) -> dict:
    """The Bot 5 tab's view of a source bot's replay (owner's choice): only the stocks the fast-mover hand-off
    sent to Bot 5, their Bot 5 trades (entry reason FAST_MOVE) and P&L, plus the day's hand-off list. Display
    only: the trades stay in the replayed bot's book and run, played by that one engine."""
    rows: list[TradeLog] = []
    if eng.run_id is not None:
        with session_factory()() as db:
            rows = (
                db.query(TradeLog)
                .filter(TradeLog.run_id == eng.run_id, TradeLog.date == eng._session_date)  # noqa: SLF001
                .all()
            )
    rows = [r for r in rows if _is_fast(r.entry_reason)]
    closed = [r for r in rows if r.exit_price is not None]
    by_symbol: dict[str, dict] = {}
    gross = net = charges = 0.0
    wins = gross_wins = 0
    for r in closed:
        per = by_symbol.setdefault((r.symbol or "").upper(), {"net": 0.0, "gross": 0.0, "trades": 0})
        per["net"] += float(r.net_pnl or 0)
        per["gross"] += float(r.gross_pnl or 0)
        per["trades"] += 1
        gross += float(r.gross_pnl or 0)
        net += float(r.net_pnl or 0)
        charges += float(r.brokerage_and_taxes or 0)
        wins += 1 if (r.net_pnl or 0) > 0 else 0
        gross_wins += 1 if (r.gross_pnl or 0) > 0 else 0
    held = {name for name, pos in eng.positions.items() if pos is not None and _is_fast(pos.entry_why)}
    names = set(eng._fast_moved) | held | {(r.symbol or "").upper() for r in rows}  # noqa: SLF001
    books = []
    open_net = open_gross = 0.0
    for book in snap.get("books") or []:
        name = book.get("symbol")
        if name not in names:
            continue
        mine = name in held
        done = by_symbol.get(name, {"net": 0.0, "gross": 0.0, "trades": 0})
        on = book.get("open_net") if mine else None
        og = book.get("open_gross") if mine else None
        open_net += on or 0.0
        open_gross += og or 0.0
        flat = {"direction": "FLAT", "qty": 0, "entry_price": None, "sl_trigger": None, "stop_active": None,
                "target": None, "trailing": None, "tsl_step": None}
        books.append(
            {
                **book,
                **({} if mine else flat),
                "open_net": on,
                "open_gross": og,
                "closed_net": done["net"],
                "closed_gross": done["gross"],
                "closed_trades": done["trades"],
                "day_net": done["net"] + (on or 0.0),
                "day_gross": done["gross"] + (og or 0.0),
            }
        )
    n = len(closed)
    kpis = {
        **(snap.get("kpis") or {}),
        "actual_gross": gross,
        "theoretical_gross": gross,
        "total_charges": charges,
        "net": net,
        "trades": n,
        "wins": wins,
        "gross_wins": gross_wins,
        "win_rate": (wins / n * 100) if n else 0.0,
        "by_symbol": by_symbol,
    }
    focus_mine = (snap.get("symbol") or "").upper() in held
    out = {
        **snap,
        "bot": fast_bot.TARGET_BOT,
        "bot_name": f"Bot {fast_bot.TARGET_BOT}",
        "books": books,
        "trade_symbols": sorted(eng._fast_moved),  # noqa: SLF001
        "kpis": kpis,
        "realized_net_pnl": net,
        "open_net_total": open_net,
        "open_gross_total": open_gross,
        "trades_today": len(rows),
        "follows_bot": eng.bot_id,
        "fast_log": list(eng.fast_log),
    }
    if not focus_mine:
        out.update(
            {
                "position": None,
                "active_sl_trigger": None,
                "unrealized_gross_pnl": 0.0,
                "unrealized_net_pnl": 0.0,
                "estimated_charges": 0.0,
                "sl_room": None,
                "sl_room_pct": None,
                "charge_estimate": None,
            }
        )
    return out


# Runs this process found playing when it booted (a deploy, a crash, an idle stop) and marked INTERRUPTED: the
# backtest server resumes them by itself (main._auto_resume_replays).
cut_short_at_boot: list[int] = []


def close_orphan_replay_rows(run_id: int | None = None, interrupted: bool = False) -> int:
    """A restart mid-replay leaves REPLAY rows open. Close them flat.

    With `run_id`, only that run's rows: each bot has its own replay, and
    stopping one must not touch another bot's replay still playing.
    `interrupted` (at boot): a run that was playing is marked INTERRUPTED, so
    it can be resumed from the first day it had not finished.
    """
    now = dt.datetime.now(IST).replace(tzinfo=None)
    with session_factory()() as db:
        query = db.query(TradeLog).filter(TradeLog.exit_time.is_(None), TradeLog.mode == "REPLAY")
        if run_id is not None:
            query = query.filter(TradeLog.run_id == run_id)
        rows = query.all()
        for row in rows:
            row.exit_time = now
            row.exit_price = row.entry_price
            row.exit_reason = "REPLAY_STOPPED"
            row.gross_pnl = 0.0
            row.brokerage_and_taxes = 0.0
            row.net_pnl = 0.0
        # A run that was playing when the server stopped did not finish.
        runs = db.query(ReplayRun).filter(ReplayRun.status == "RUNNING")
        if run_id is not None:
            runs = runs.filter(ReplayRun.id == run_id)
        for run in runs.all():
            run.status = "INTERRUPTED" if interrupted else "STOPPED"
            if interrupted:
                cut_short_at_boot.append(int(run.id))
        db.commit()
        return len(rows)


def _run_settings(run: ReplayRun) -> dict:
    try:
        data = json.loads(run.settings or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _settings_for_page(raw: str | None) -> dict:
    """A run's saved settings as the pages get them: a Scalp-page backtest's resume data (the stock list it picks
    from, the auto-arm hits) is replaced by `resumable` and a count, so the runs list stays small."""
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    pick = data.get("scalp_pick")
    if isinstance(pick, dict) and ("universe_symbols" in pick or "active_hits" in pick):
        # A news run's headlines and what it left out are on the run detail (`news`), not on every row of the list.
        pick = {k: v for k, v in pick.items() if k not in ("universe_symbols", "active_hits", "events", "left_out", "scan_list")
                or (k == "scan_list" and pick.get("kind") != news_picks.KIND)}
        pick["resumable"] = True
        data = {**data, "scalp_pick": pick}
    if isinstance(data.get("fill_model"), dict):
        data = {**data, "fill_model": fill_model.for_page(data["fill_model"])}
    return data


def resumable_runs(bot: int | None = None) -> list[dict]:
    """Runs cut short (a server restart, or Stop) with days still to play, newest first.

    Scalp-pick runs count only when they saved the stocks they pick from (`universe_symbols`, kept since resume
    was added for them); older ones cannot rebuild their picks for the days left.
    """
    out: list[dict] = []
    with session_factory()() as db:
        rows = (
            db.query(ReplayRun)
            .filter(ReplayRun.status.in_(("INTERRUPTED", "STOPPED")), ReplayRun.days_done < ReplayRun.days_total)
            .order_by(ReplayRun.id.desc())
            .limit(20)
            .all()
        )
        for run in rows:
            settings = _run_settings(run)
            pick = settings.get("scalp_pick")
            if pick and not pick_resumable(pick):
                continue
            run_bot = int(settings.get("bot") or 1)
            if bot is not None and run_bot != int(bot):
                continue
            out.append(
                {
                    "id": run.id,
                    "bot": run_bot,
                    "status": run.status,
                    "start_date": run.start_date,
                    "end_date": run.end_date,
                    "days_total": run.days_total,
                    "days_done": run.days_done,
                    "next_day": (run.days or "").split(",")[run.days_done] if run.days else None,
                    "symbols": [s for s in (run.symbols or "").split(",") if s],
                    # Which Scalp-page backtest it is (TREND / ACTIVE / AUTOARM / SCALP), None for a plain replay.
                    "kind": (str(pick.get("kind") or "SCALP").upper() if pick else None),
                }
            )
    return out


def extend_days(days: list[dt.date], until: dt.date) -> list[dt.date]:
    """The weekdays after a run's last day up to `until` (holidays are dropped later, once the candles are read)."""
    if not days:
        return []
    out, day = [], days[-1] + dt.timedelta(days=1)
    while day <= until:
        if day.weekday() < 5:
            out.append(day)
        day += dt.timedelta(days=1)
    return out


def extendable(run_id: int) -> dict | None:
    """A run that has played every one of its days and is not playing: its bot, last day and kind; else None."""
    with session_factory()() as db:
        run = db.get(ReplayRun, int(run_id))
        if run is None or run.status not in ("FINISHED", "INTERRUPTED", "STOPPED"):
            return None
        days = [d for d in (run.days or "").split(",") if d]
        if not days or int(run.days_done or 0) < len(days):
            return None
        settings = _run_settings(run)
        pick = settings.get("scalp_pick") if isinstance(settings.get("scalp_pick"), dict) else None
        if pick is not None and not pick_resumable(pick):
            return None
        return {
            "id": run.id,
            "bot": int(settings.get("bot") or 1),
            "last_day": days[-1],
            "kind": (str(pick.get("kind") or "SCALP").upper() if pick else None),
            "as_armed": bool(settings.get("as_armed")),
            "symbols": [s for s in (run.symbols or "").split(",") if s],
        }


def add_to_run(run_id: int, *, pick: dict | None = None, symbols: list[str] | None = None) -> None:
    """Before an extension plays: a pick run's rule with the added days' saved data, or an as-armed run's stocks."""
    with session_factory()() as db:
        run = db.get(ReplayRun, int(run_id))
        if run is None:
            return
        if pick is not None:
            settings = _run_settings(run)
            run.settings = json.dumps({**settings, "scalp_pick": pick}, default=str)
        if symbols is not None:
            run.symbols = ",".join(symbols)
        db.commit()


def _drop_unfinished_days(run_id: int, days: list[str]) -> int:
    """Delete a run's trades on days it had not finished, so a resume plays them afresh."""
    if not days:
        return 0
    with session_factory()() as db:
        n = db.query(TradeLog).filter(TradeLog.run_id == run_id, TradeLog.date.in_(days)).delete(synchronize_session=False)
        # Its 1-minute reviews on those days go too; the replay raises them again.
        for day in days:
            start = dt.datetime.fromisoformat(day)
            db.query(ReviewLog).filter(
                ReviewLog.run_id == run_id,
                ReviewLog.created_at >= start,
                ReviewLog.created_at < start + dt.timedelta(days=1),
            ).delete(synchronize_session=False)
        db.commit()
    handoff_log.delete_run(run_id, days)
    trend_log.delete_run(run_id, days)
    candle_why.delete_run(run_id, days)
    skip_log.delete_run(run_id, days)
    return int(n)


def finished_day_bests(run_id: int, days: list[str]) -> list[tuple[str, float]]:
    """A resumed run's finished days' best P&L, from its P&L log, [(day, ₹)] in day order, days with any P&L only
    (the automatic profit safety net's history; ReplaySession.day_bests)."""
    swings = open_pnl_log.replay_swings(run_id)
    out = []
    for day in days:
        row = swings.get(day)
        if row and (abs(row["high"]) > 1e-9 or abs(row["low"]) > 1e-9):
            out.append((day, round(max(0.0, float(row["high"])), 2)))
    return out


def _day_rows(trades: list[TradeLog]) -> list[dict]:
    days: dict[str, dict] = {}
    for row in trades:
        if row.exit_price is None:
            continue
        d = days.setdefault(
            row.date,
            {"date": row.date, "trades": 0, "wins": 0, "losses": 0, "profit": 0.0, "loss": 0.0, "charges": 0.0, "net": 0.0},
        )
        gross = float(row.gross_pnl or 0.0)
        d["trades"] += 1
        if gross > 0:
            d["wins"] += 1
            d["profit"] += gross
        elif gross < 0:
            d["losses"] += 1
            d["loss"] += gross
        d["charges"] += float(row.brokerage_and_taxes or 0.0)
        d["net"] += float(row.net_pnl if row.net_pnl is not None else gross)
    out = []
    running = 0.0
    for key in sorted(days):
        d = days[key]
        d["gross"] = d["profit"] + d["loss"]
        running += d["net"]
        d["cumulative"] = running
        out.append({k: round(v, 2) if isinstance(v, float) else v for k, v in d.items()})
    return out


def _totals(day_rows: list[dict]) -> dict:
    keys = ("trades", "wins", "losses", "profit", "loss", "charges", "net")
    total = {k: sum(d[k] for d in day_rows) for k in keys}
    total["gross"] = total["profit"] + total["loss"]
    total["win_rate"] = round(100.0 * total["wins"] / total["trades"], 1) if total["trades"] else 0.0
    peak = 0.0
    worst = 0.0
    for d in day_rows:
        peak = max(peak, d["cumulative"])
        worst = min(worst, d["cumulative"] - peak)
    total["max_drawdown"] = round(worst, 2)
    total["green_days"] = sum(1 for d in day_rows if d["net"] > 0)
    total["red_days"] = sum(1 for d in day_rows if d["net"] < 0)
    # The days that ended in profit and the days that ended in a loss, each added up on its own (owner's request),
    # after charges and, with "_gross", before them (the runs list has no day rows to work it out from).
    for tail, key in (("", "net"), ("_gross", "gross")):
        total[f"day_profit{tail}"] = float(sum(d[key] for d in day_rows if d[key] > 0))
        total[f"day_loss{tail}"] = float(sum(d[key] for d in day_rows if d[key] < 0))
    total["green_days_gross"] = sum(1 for d in day_rows if d["gross"] > 0)
    total["red_days_gross"] = sum(1 for d in day_rows if d["gross"] < 0)
    return {k: round(v, 2) if isinstance(v, float) else v for k, v in total.items()}


def _stock_rows(trades: list[TradeLog], symbols: list[str]) -> list[dict]:
    """The run split by stock: each stock's totals and its own day-wise P&L.

    Every stock the run replayed is listed, a stock that never traded with
    zero rows, so a quiet stock is visible rather than missing. The strategy
    is the snapshot on the stock's first trade (a stock can have its own
    settings), or None when it did not trade.
    """
    by_symbol: dict[str, list[TradeLog]] = {s.upper(): [] for s in symbols}
    for row in trades:
        by_symbol.setdefault((row.symbol or "").upper(), []).append(row)
    out = []
    for symbol, rows in by_symbol.items():
        days = _day_rows(rows)
        first = min((r for r in rows if r.strategy), key=lambda r: r.id, default=None)
        try:
            strategy = json.loads(first.strategy) if first is not None else None
        except (TypeError, ValueError):
            strategy = None
        out.append({"symbol": symbol, "totals": _totals(days), "days": days, "strategy": strategy})
    out.sort(key=lambda r: (r["totals"]["trades"] > 0, r["totals"]["net"]), reverse=True)
    return out


def _capital(trades: list[TradeLog]) -> dict:
    """The most money the run had in open trades at one moment (entry price x qty).

    Trades overlap when several stocks are held together; their entry values
    add up. A trade still open (stopped run) counts until the end of its day.
    Returned per run and per day, with when the peak happened and how many
    positions were open then. Margin and the trader's own capital are applied
    on screen; this is the full value of the shares.
    """
    events: dict[str, list[tuple[dt.datetime, int, float]]] = {}
    for row in trades:
        if row.entry_time is None or not row.entry_price or not row.qty:
            continue
        value = float(row.entry_price) * abs(int(row.qty))
        start = row.entry_time
        end = row.exit_time or dt.datetime.combine(start.date(), dt.time(23, 59))
        day = events.setdefault(row.date or start.date().isoformat(), [])
        # A close at the same moment as another entry frees its money first (order 0 before 1).
        day.append((start, 1, value))
        day.append((end, 0, -value))
    by_day = []
    best = {"peak_value": 0.0, "peak_at": None, "peak_positions": 0}
    for date in sorted(events):
        open_value, open_count = 0.0, 0
        top = {"date": date, "peak_value": 0.0, "peak_at": None, "peak_positions": 0}
        for when, kind, change in sorted(events[date], key=lambda e: (e[0], e[1])):
            open_value += change
            open_count += 1 if kind == 1 else -1
            if kind == 1 and open_value > top["peak_value"] + 1e-9:
                top.update(peak_value=open_value, peak_at=when.isoformat(), peak_positions=open_count)
        top["peak_value"] = round(top["peak_value"], 2)
        by_day.append(top)
        if top["peak_value"] > best["peak_value"]:
            best = {k: top[k] for k in ("peak_value", "peak_at", "peak_positions")}
    return {**best, "days": by_day}


def _quantities(trades: list[TradeLog]) -> list[dict]:
    """The different quantities the run's trades were sized at, smallest first, with how many trades used each."""
    count: dict[int, int] = {}
    for t in trades:
        q = abs(int(t.qty or 0))
        if q:
            count[q] = count.get(q, 0) + 1
    return [{"qty": q, "trades": n} for q, n in sorted(count.items())]


def _fast_move_part(trades: list[TradeLog]) -> dict | None:
    """The fast-mover hand-off's part of a run (fast_bot.py): the trades cut on the source bot and the
    trades opened at once with Bot 5's settings, closed trades only. None when the run had none."""
    cut = [t for t in trades if t.exit_reason == fast_bot.EXIT_REASON]
    opened = [t for t in trades if (t.entry_reason or "").startswith(fast_bot.ENTRY_REASON) and t.exit_time is not None]
    if not cut and not opened:
        return None

    def total(rows, key):
        return round(sum(float(getattr(t, key) or 0) for t in rows), 2)

    return {
        "cut": len(cut),
        "cut_gross": total(cut, "gross_pnl"),
        "trades": len(opened),
        "gross": total(opened, "gross_pnl"),
        "net": total(opened, "net_pnl"),
        "wins": sum(1 for t in opened if (t.gross_pnl or 0) > 0),
    }


def _fills_part(run: ReplayRun) -> dict | None:
    """Realistic fills on this run (fill_model.py): when the model was learned and what it cost against the plain
    fills, in ₹ (entries, exits and stops; a stop can come out better than the plain fill). None = plain fills."""
    data = _run_settings(run)
    snap = data.get("fill_model")
    if not isinstance(snap, dict):
        return None
    cost = fill_model.run_cost(data.get("fill_cost")) or {"fills": 0, "cost": 0.0, "by": {}}
    return {"learned_at": snap.get("learned_at"), "stocks": len(snap.get("stocks") or {}), **cost}


def _handoff_part(trades: list[TradeLog]) -> list[dict] | None:
    """Played hand-offs (handoff_chain.py): closed trades per bot they were played as (Bot 2, Bot 3). None when none."""
    groups: dict[int, list[TradeLog]] = {}
    for t in trades:
        bot = handoff_chain.played_as(t.entry_reason)
        if bot is not None and t.exit_time is not None:
            groups.setdefault(bot, []).append(t)
    if not groups:
        return None
    return [
        {
            "bot": bot,
            "trades": len(rows),
            "stocks": len({(t.symbol or "").upper() for t in rows}),
            "gross": round(sum(float(t.gross_pnl or 0) for t in rows), 2),
            "net": round(sum(float(t.net_pnl or 0) for t in rows), 2),
            "wins": sum(1 for t in rows if (t.gross_pnl or 0) > 0),
        }
        for bot, rows in sorted(groups.items())
    ]


def run_parts(run: ReplayRun, day_rows: list[dict]) -> list[dict]:
    """A carried-on run in its stretches (owner's request: see the carried-on days apart from the first ones and the
    running total going on from them): the first stretch as started, then each Carry on, with its days, trades and P&L
    (before / after charges) and the run's total so far at its end. None for a run never carried on."""
    settings = _run_settings(run)
    extended = [e for e in settings.get("extended") or [] if isinstance(e, dict)]
    days = [d for d in (run.days or "").split(",") if d]
    if not extended or not days:
        return []
    starts = [0]
    played = [run.created_at.strftime("%Y-%m-%d %H:%M") if run.created_at else None]
    for e in extended:
        try:
            first = int(e.get("from_day") or 0) - 1
        except (TypeError, ValueError):
            continue
        if starts[-1] < first < len(days):
            starts.append(first)
            played.append(e.get("at"))
    done = int(run.days_done or 0)
    by_day = {d["date"]: d for d in day_rows}
    parts, run_gross, run_net = [], 0.0, 0.0
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(days)
        span = days[start:end]
        rows = [by_day[d] for d in span if d in by_day]
        gross = sum(r["gross"] for r in rows)
        net = sum(r["net"] for r in rows)
        run_gross += gross
        run_net += net
        parts.append({
            "part": i + 1,
            "kind": "START" if i == 0 else "CARRIED_ON",
            "played_at": played[i],
            "first_day": span[0],
            "last_day": span[-1],
            "days": len(span),
            "days_done": max(0, min(end, done) - start),
            "trades": sum(r["trades"] for r in rows),
            "wins": sum(r["wins"] for r in rows),
            "green_days": sum(1 for r in rows if r["net"] > 0),
            "green_days_gross": sum(1 for r in rows if r["gross"] > 0),
            "gross": round(gross, 2),
            "net": round(net, 2),
            "run_gross": round(run_gross, 2),
            "run_net": round(run_net, 2),
        })
    return parts


def not_loaded(settings: dict) -> dict | None:
    """The stocks a run was meant to read but Groww sent no candles for: {count, of, stocks, why}, or None. A run saved
    before kept no list; an auto-arm run on Most active scans shows it by the scans' stocks missing from its own."""
    saved = settings.get("not_loaded")
    pick = settings.get("scalp_pick") if isinstance(settings.get("scalp_pick"), dict) else {}
    have = set(pick.get("universe_symbols") or [])
    if isinstance(saved, dict) and saved.get("stocks"):
        stocks, why = [str(s) for s in saved["stocks"]], saved.get("why")
        total = len(have) + len(stocks) if have else None
    else:
        hits = pick.get("active_hits") if isinstance(pick.get("active_hits"), dict) else {}
        listed = {str(h[1]) for v in hits.values() if isinstance(v, list) for h in v if isinstance(h, (list, tuple)) and len(h) > 1}
        # One or two may simply be left out by the stock limit or have no candles.
        if not have or len(listed - have) <= MAX_UNREAD_SHARE * len(listed):
            return None
        stocks, why, total = sorted(listed - have), None, len(listed)
    return {"count": len(stocks), "of": total, "stocks": stocks[:200], "why": why}


def _run_dict(run: ReplayRun, trades: list[TradeLog], with_days: bool) -> dict:
    day_rows = _day_rows(trades)
    out = {
        "id": run.id,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "start_date": run.start_date,
        "end_date": run.end_date,
        "start_time": run.start_time,
        "symbols": [s for s in (run.symbols or "").split(",") if s],
        "settings": _settings_for_page(run.settings),
        # Where the run came from (run_source.py: Auto-arm · Most active, Strategy lab, ...; display only).
        "source": run_source.describe(_run_settings(run)),
        # The completed run this one was started from (Run again / Queue again) and the person's own notes; display only.
        "from_run": _from_run(run),
        "note": _run_note(run),
        # Starred by the person (Backtests list and P&L dashboard filters; display only).
        "favorite": is_favorite(run),
        "status": run.status,
        "days_total": run.days_total,
        "days_done": run.days_done,
        "totals": _totals(day_rows),
        "capital": _capital(trades),
        "quantities": _quantities(trades),
        "fast_move": _fast_move_part(trades),
        "handoffs": _handoff_part(trades),
        "fills": _fills_part(run),
        "not_loaded": not_loaded(_run_settings(run)),
        # Splits and bonuses inside the run, and whether it played today's price or the price then (split_adjust.py).
        "prices": split_adjust.for_page(_run_settings(run), [s for s in (run.symbols or "").split(",") if s]),
    }
    parts = run_parts(run, day_rows)
    if parts:
        out["parts"] = parts
    if with_days:
        out["days"] = day_rows
        out["stocks"] = _stock_rows(trades, out["symbols"])
        # Choppy / trending at each trade's entry, and where each stock was handed (handoff_log.py; display only).
        out["by_regime"] = handoff_log.by_regime(trades)
        out["by_gap"] = handoff_log.by_gap(trades)
        news = news_picks.result(_run_settings(run).get("scalp_pick"), trades)
        if news:
            out["news"] = news
        out["handoff_trail"] = handoff_log.with_pnl(
            live_book.handoffs(run.id) if live_book.is_live(run.id) else handoff_log.rows(run_id=run.id), trades)
        # Each day's highest / lowest P&L on the run's own P&L log, with when and which came first (display only).
        out["day_swings"] = live_book.swings(run.id) if live_book.is_live(run.id) else open_pnl_log.replay_swings(run.id)
    return out


# Run summaries for the Backtests list, kept until the run or its trades change
# (status, days done, trade count, open trades, newest trade id). The tab polls
# every few seconds; re-reading every trade of every listed run each time
# blocked the shared event loop for seconds once there were many runs.
_RUN_CACHE: dict[int, tuple[tuple, dict]] = {}
_RUN_CACHE_MAX = 600


#: Longest note kept on a run (characters).
RUN_NOTE_MAX = 2000


def _from_run(run: ReplayRun) -> int | None:
    value = _run_settings(run).get("from_run")
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _run_note(run: ReplayRun) -> str:
    value = _run_settings(run).get("run_note")
    return value if isinstance(value, str) else ""


def set_run_note(run_id: int, note: str) -> dict | None:
    """Save (or, blank, clear) the person's notes on a run. Display only: nothing replays differently. Blocking."""
    text = (note or "").strip()[:RUN_NOTE_MAX]
    if live_book.is_live(run_id):
        with session_factory()() as db:
            if live_book.find(db, run_id) is None:
                return None
        live_book.set_note(run_id, note=text)
        return {"id": run_id, "note": text}
    with session_factory()() as db:
        run = db.get(ReplayRun, run_id)
        if run is None:
            return None
        data = _run_settings(run)
        if text:
            data["run_note"] = text
        else:
            data.pop("run_note", None)
        run.settings = json.dumps(data, default=str)
        db.commit()
    _RUN_CACHE.pop(run_id, None)
    return {"id": run_id, "note": text}


def is_favorite(run: ReplayRun) -> bool:
    return bool(_run_settings(run).get("favorite"))


def set_run_favorite(run_id: int, on: bool) -> dict | None:
    """Star (or un-star) a run. Display only: nothing replays differently. Blocking."""
    if live_book.is_live(run_id):
        with session_factory()() as db:
            if live_book.find(db, run_id) is None:
                return None
        live_book.set_note(run_id, favorite=bool(on))
        return {"id": run_id, "favorite": bool(on)}
    with session_factory()() as db:
        run = db.get(ReplayRun, run_id)
        if run is None:
            return None
        data = _run_settings(run)
        if on:
            data["favorite"] = True
        else:
            data.pop("favorite", None)
        run.settings = json.dumps(data, default=str)
        db.commit()
    _RUN_CACHE.pop(run_id, None)
    return {"id": run_id, "favorite": bool(on)}


def favorite_ids() -> set[int]:
    """Every starred run's id (the P&L dashboard's run picker). Blocking."""
    with session_factory()() as db:
        rows = db.query(ReplayRun.id, ReplayRun.settings).filter(ReplayRun.settings.like('%"favorite"%')).all()
    out: set[int] = set()
    for rid, raw in rows:
        try:
            if json.loads(raw or "{}").get("favorite"):
                out.add(rid)
        except (TypeError, ValueError):
            continue
    return out


def list_runs(limit: int = 50) -> list[dict]:
    """The newest runs with their totals. Blocking: call it off the event loop."""
    with session_factory()() as db:
        runs = db.query(ReplayRun).order_by(ReplayRun.id.desc()).limit(limit).all()
        ids = [r.id for r in runs]
        stamps: dict[int, tuple] = {}
        if ids:
            rows = (
                db.query(
                    TradeLog.run_id,
                    func.count(TradeLog.id),
                    func.sum(case((TradeLog.exit_price.is_(None), 1), else_=0)),
                    func.max(TradeLog.id),
                )
                .filter(TradeLog.run_id.in_(ids))
                .group_by(TradeLog.run_id)
                .all()
            )
            stamps = {int(r[0]): (int(r[1] or 0), int(r[2] or 0), int(r[3] or 0)) for r in rows}
        keys = {r.id: (r.status, r.days_done, r.days_total, stamps.get(r.id, (0, 0, 0))) for r in runs}
        stale = [r.id for r in runs if _RUN_CACHE.get(r.id, (None,))[0] != keys[r.id]]
        by_run: dict[int, list[TradeLog]] = {}
        if stale:
            for t in db.query(TradeLog).filter(TradeLog.run_id.in_(stale)).all():
                by_run.setdefault(int(t.run_id), []).append(t)
        out = []
        for r in runs:
            if r.id in stale:
                _RUN_CACHE[r.id] = (keys[r.id], _run_dict(r, by_run.get(r.id, []), with_days=False))
            out.append(_RUN_CACHE[r.id][1])
    if len(_RUN_CACHE) > _RUN_CACHE_MAX:
        for run_id in sorted(_RUN_CACHE)[: len(_RUN_CACHE) - _RUN_CACHE_MAX]:
            _RUN_CACHE.pop(run_id, None)
    return out


def run_trades(run_id: int, symbol: str | None = None) -> list[dict] | None:
    """One run's closed trades with how far each went for and against it.

    `best_points` / `worst_points` are the most favourable and adverse moves from
    the entry price while the trade was open (from the recorded high / low), in
    rupees per share, for the real position's side.
    """
    with session_factory()() as db:
        if live_book.find(db, run_id) is None:
            return None
        query = db.query(TradeLog).filter(*live_book.trade_filter(run_id))
        if symbol:
            query = query.filter(TradeLog.symbol == symbol.upper())
        rows = query.order_by(TradeLog.id).all()
    out = []
    for r in rows:
        long = (r.direction or "").upper() in ("LONG", "BUY")
        entry = float(r.entry_price or 0)
        high, low = r.max_high, r.max_low
        best = worst = None
        if entry and high is not None and low is not None:
            best = round((high - entry) if long else (entry - low), 2)
            worst = round((entry - low) if long else (high - entry), 2)
        out.append(
            {
                "date": r.date,
                "symbol": r.symbol,
                "direction": r.direction,
                "qty": r.qty,
                "entry_time": r.entry_time,
                "entry_price": r.entry_price,
                "exit_time": r.exit_time,
                "exit_price": r.exit_price,
                "exit_reason": r.exit_reason,
                "entry_reason": getattr(r, "entry_reason", None),
                "entry_regime": handoff_log.parse(getattr(r, "entry_regime", None)),
                "gross_pnl": r.gross_pnl,
                "charges": r.brokerage_and_taxes,
                "net_pnl": r.net_pnl,
                "best_points": best,
                "worst_points": worst,
            }
        )
    return out


def run_market_reads(run_id: int) -> dict[str, dict] | None:
    """Each trade of a run with the stock's latest saved Most active read before its entry (pressure_exit.read_before):
    {trade id: {"time", "buy_pct", "rvol", "value_cr"}}; trades without a read are left out. Display only (the
    backtest PDF's "Vol vs usual · money traded at entry")."""
    import pressure_exit

    with session_factory()() as db:
        if live_book.find(db, run_id) is None:
            return None
        # Oldest first, so each day's saved scans are unpacked once (the cache holds only a few days).
        rows = (
            db.query(TradeLog.id, TradeLog.symbol, TradeLog.entry_time)
            .filter(*live_book.trade_filter(run_id))
            .order_by(TradeLog.entry_time, TradeLog.id)
            .all()
        )
    out: dict[str, dict] = {}
    for trade_id, symbol, entry_time in rows:
        if not symbol or entry_time is None:
            continue
        when = entry_time if entry_time.tzinfo else entry_time.replace(tzinfo=IST)
        read = pressure_exit.read_before(symbol, when.timestamp())
        if read:
            out[str(trade_id)] = read
    return out


def get_run(run_id: int) -> dict | None:
    """One run with its days and stocks; a negative id is a bot's real days (live_book.py), in the same shape."""
    with session_factory()() as db:
        run = live_book.find(db, run_id)
        if run is None:
            return None
        trades = db.query(TradeLog).filter(*live_book.trade_filter(run_id)).all()
        return _run_dict(run, trades, with_days=True)


def delete_run(run_id: int) -> bool:
    with session_factory()() as db:
        run = db.get(ReplayRun, run_id)
        if run is None:
            return False
        db.query(TradeLog).filter(TradeLog.run_id == run_id).delete()
        db.query(ReviewLog).filter(ReviewLog.run_id == run_id).delete()
        db.delete(run)
        db.commit()
    handoff_log.delete_run(run_id)
    _RUN_CACHE.pop(run_id, None)
    open_pnl_log.delete_replay(run_id)
    trend_log.delete_run(run_id)
    candle_why.delete_run(run_id)
    skip_log.delete_run(run_id)
    return True


def day_symbols(symbols: list[str], handed_off: list[str], eod: str | None, pick_run: bool) -> list[str]:
    """The stocks a replayed day starts with: a stock handed off earlier in the run is no longer this bot's
    (recovery.py), except in a pick run with the end-of-day rule (`handoff_eod`), where each day is picked afresh."""
    if eod and pick_run:
        return list(symbols)
    return [s for s in symbols if s not in handed_off]


def unarm_at_day_end(on_bot: dict[str, int], bot: int, eod: str | None, handed_off: list[str]) -> list[str]:
    """With `handoff_eod` UNARM, a stock that ended the day on another bot (Bot 2 / Bot 3) is unarmed: it joins
    `handed_off`, so a plain replay never trades it again (a pick run can pick it again)."""
    out = list(handed_off)
    if eod == "UNARM":
        for name, on in on_bot.items():
            if int(on) != int(bot) and name not in out:
                out.append(name)
    return out


def _wants_high52(settings: dict, symbol: str) -> bool:
    """Does the replayed bot (or this stock's own settings) read the 52-week check?"""
    own = (settings.get("stock_settings") or {}).get(symbol) if isinstance(settings.get("stock_settings"), dict) else None
    if isinstance(own, dict) and "use_high52" in own:
        return bool(own.get("use_high52"))
    return bool(settings.get("use_high52"))


#: Reading a backtest's candles: seconds between two Groww requests, and the waits before asking again after a "too many
#: requests" answer (any other failure is asked once more after the first wait).
FETCH_GAP_SEC = 0.35
FETCH_RETRY_SEC = (2.0, 5.0, 10.0, 20.0)
#: A pick backtest does not play when more than this share of its stocks could not be read: the ones left would take the
#: day's places instead (owner's run 2204: 116 of 140 stocks missing, and it looked like a normal result).
MAX_UNREAD_SHARE = 0.1
#: Stocks in a row Groww refused through every retry before the read is given up.
MAX_REFUSED_IN_A_ROW = 3


def _unread_text(got: int, total: int, last_day: dt.date, why: str) -> str:
    today = last_day >= dt.datetime.now(IST).date()
    return (
        f"The backtest was not run: Groww sent candles for only {got} of {total} stocks, and picking from those alone "
        f"would give a wrong result. Try again in a few minutes{', or end the dates on the day before today' if today else ''}. "
        f"Groww's answer: {why}"
    )


class PatientFetch:
    """fetch_frame for a backtest: spaced out, and asked again when Groww refuses."""

    def __init__(self, broker, stopped) -> None:
        self.broker, self.stopped, self.last = broker, stopped, 0.0

    async def _wait(self, seconds: float) -> None:
        until = time.monotonic() + seconds
        while not self.stopped() and (left := until - time.monotonic()) > 0:
            await asyncio.sleep(min(left, 0.5))

    async def __call__(self, symbol, start, end):
        waits = list(FETCH_RETRY_SEC)
        while True:
            await self._wait(FETCH_GAP_SEC - (time.monotonic() - self.last))
            self.last = time.monotonic()
            try:
                return await fetch_frame(self.broker, symbol, start, end)
            except HistoryError as exc:
                if not waits or self.stopped() or "Log in to Groww" in str(exc):
                    raise
                wait = waits.pop(0)
                if not groww_pressure.is_rate_limited(exc):
                    waits = []
                await self._wait(wait)


@dataclass
class ReplaySession:
    """One bot's replay: download the range, then play each day in turn (one per bot can run together)."""

    status: str = "IDLE"  # IDLE | LOADING | PLAYING | PAUSED | FINISHED | ERROR
    day: dt.date | None = None
    end_day: dt.date | None = None
    start: dt.time = SESSION_OPEN
    speed: int = 60
    symbols: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    # Nifty's candles when the run's settings read the market check (index_check.py); quoted, never traded.
    index_frame: pd.DataFrame | None = None
    days: list[dt.date] = field(default_factory=list)
    day_index: int = 0
    run_id: int | None = None
    #: The SMA bot whose settings the replay plays (1 = main desk, 2-4).
    bot: int = 1
    bot_name: str = "Bot 1"
    #: Another market's replay (mcx_replay.Market: its close, engine and candles); None = NSE stocks.
    market: object | None = None
    loaded: int = 0
    error: str = ""
    effective_speed: float = 0.0
    #: Scalp-pick mode: each day trades only that day's picks, from the pick time.
    rule: PickRule | None = None
    picks: dict[str, list[dict]] = field(default_factory=dict)
    universe: list[str] = field(default_factory=list)
    #: Auto-arm replay: how far the reads that find each stock's arm minute have got (None when not reading).
    finding: str | None = None
    waiting: str | None = None  # what a backtest waits for before it loads (memory_guard.py)
    #: Stocks a "Recovered" exit moved to Bot 2 during this run (recovery.py); not traded after it.
    handed_off: list[str] = field(default_factory=list)
    #: "Play hand-offs" (handoff_chain.py): which bot each handed-off stock plays as, carried from day to day
    #: (unless stocks go back at the end of the day), and each hand-off of the run.
    chain_on: dict[str, int] = field(default_factory=dict)
    chain_log: list[dict] = field(default_factory=list)
    #: Each finished day's best P&L [(day, ₹)], days with any P&L: the automatic profit safety net sizes the next
    #: day from them (all_bots_guard.usual_day), as the live guard does from the market days before today.
    day_bests: list[tuple[str, float]] = field(default_factory=list)
    _settings: dict = field(default_factory=dict)
    engine: ReplayEngine | None = None
    _task: asyncio.Task | None = None
    _stop: bool = False
    _want: int = 0
    #: Fast-forward target on the current day (the loop ticks the grid as fast as it can up to it).
    _seek: dt.datetime | None = None
    #: Rewind target: the day restarts from its first candle and fast-forwards to it (its trades so far are dropped).
    _rewind: dt.datetime | None = None

    @property
    def active(self) -> bool:
        return self.status in ("LOADING", "PLAYING", "PAUSED", "FINISHED")

    @property
    def config_id(self) -> int:
        return 1 if self.bot == 1 else self.bot + 1

    def info(self) -> dict:
        eng = self.engine
        clock = eng.feed.clock if eng else None
        return {
            "status": self.status,
            "date": self.day.isoformat() if self.day else None,
            "end_date": self.end_day.isoformat() if self.end_day else None,
            "start": self.start.strftime("%H:%M"),
            "clock": clock.isoformat() if clock else None,
            "speed": self.speed,
            "effective_speed": round(self.effective_speed, 1),
            "speeds": list(SPEEDS),
            "symbols": self.symbols,
            "skipped": self.skipped,
            "days": [d.isoformat() for d in self.days],
            "day_index": self.day_index,
            "days_total": len(self.days),
            "run_id": self.run_id,
            "bot": self.bot,
            "bot_name": self.bot_name,
            # Another market's replay (MCX): its name, where its candles came from, and when the replayed day ends.
            "market": getattr(self.market, "name", None),
            "feed": getattr(self.market, "feed", None),
            "session_end": (
                self.market.close(self.day or dt.datetime.now(IST).date()) if self.market is not None else SESSION_END
            ).strftime("%H:%M"),
            "loaded": self.loaded,
            "total": len(self.universe or self.symbols) + len(self.skipped) if self.status != "LOADING" else self._want,
            "error": self.error,
            "handed_off": self.handed_off,
            "chain": self._chain_info(),
            # The pages ask for this every second or so: a news run's headlines stay on the run, not in here.
            "pick_rule": {k: v for k, v in self.rule.as_dict().items() if k != "events"} if self.rule is not None else None,
            "picks": self.picks,
            # Auto-arm replay: where the reads that find each stock's arm minute have got ("day 1 of 5 (…): reading 10:35").
            "finding": self.finding,
            "waiting": self.waiting,
            # Where a seek is heading (fast-forward or, after a rewind, the restarted day catching up), else None.
            "seeking": (self._rewind or self._seek).isoformat() if (self._rewind or self._seek) else None,
        }

    def _chain_info(self) -> dict | None:
        if not isinstance(self._settings.get("chain"), dict):
            return None
        eng = self.engine
        live = list(eng.chain_log) if eng is not None else []
        return {
            "on_bot": dict(eng._on_bot) if eng is not None else dict(self.chain_on),  # noqa: SLF001
            "log": (self.chain_log + live)[-200:],
            "return_eod": bool(self._settings["chain"].get("return_eod")),
        }

    async def begin(
        self,
        broker,
        symbols: list[str],
        day: dt.date,
        start: dt.time,
        speed: int,
        end_day: dt.date | None = None,
        settings: dict | None = None,
        rule: PickRule | None = None,
        bot: int = 1,
        bot_name: str | None = None,
    ) -> None:
        await self.stop("REPLAY_STOPPED")
        self.bot, self.bot_name = int(bot), bot_name or f"Bot {int(bot)}"
        self.rule, self.picks, self.universe = rule, {}, []
        self.finding = None
        self.handed_off = []
        self.chain_on, self.chain_log = {}, []
        self.status = "LOADING"
        self.day, self.end_day, self.start, self.speed = day, end_day or day, start, speed
        self.symbols, self.skipped, self.loaded, self.error = [], [], 0, ""
        self.days, self.day_index, self.run_id = [], 0, None
        self.day_bests = []
        self._want = len(symbols)
        self.engine = None
        self._stop = False
        self._task = asyncio.create_task(self._load_and_play(broker, symbols, settings or {}))
        self._task.add_done_callback(memory_guard.give_back_soon)

    async def resume(self, broker, run_id: int, speed: int, extend_to: dt.date | None = None) -> None:
        """Carry on a run that was cut short, from the first day it had not finished.

        The finished days keep their trades; the unfinished day's partial
        trades are dropped and that day plays again from 09:15, with the
        settings the run was started with.

        With `extend_to` (owner's request: a run played to 30 Nov carried on from 1 Dec, so one run covers 1 Nov to
        today): a run that has played all its days gets the weekdays after its last day up to `extend_to` added and
        plays them with the same saved settings; the days already played keep their trades. Days without candles
        (holidays) are dropped once the candles are read (`_load_and_play`).
        """
        with session_factory()() as db:
            run = db.get(ReplayRun, int(run_id))
            if run is None:
                raise ValueError("No such replay run.")
            settings = _run_settings(run)
            pick = settings.get("scalp_pick") if isinstance(settings.get("scalp_pick"), dict) else None
            if pick is not None and not pick_resumable(pick):
                raise ValueError(
                    f"Run #{run.id} was started before Scalp-page backtests could be resumed (it did not save the "
                    "stocks it picks from). Start it again from the Scalp page."
                )
            all_days = [dt.date.fromisoformat(d) for d in (run.days or "").split(",") if d]
            done = int(run.days_done or 0)
            if extend_to is not None:
                if run.status not in ("FINISHED", "INTERRUPTED", "STOPPED"):
                    raise ValueError(f"Run #{run.id} is still playing.")
                if done < len(all_days):
                    raise ValueError(f"Run #{run.id} has days it never finished: Resume it first, then extend it.")
                added = extend_days(all_days, extend_to)
                if not added:
                    raise ValueError(f"Run #{run.id} already plays up to {all_days[-1]:%d %b %Y}. Pick a later day to carry it on to.")
                all_days = all_days + added
            elif run.status not in ("INTERRUPTED", "STOPPED") or run.days_done >= run.days_total:
                raise ValueError(f"Run #{run.id} has nothing left to play.")
            symbols = [x for x in (run.symbols or "").split(",") if x]
            rule = None
            if pick is not None:
                # A Scalp-page backtest: the whole list it picks from, and its rule as it was started.
                symbols = [x for x in pick.get("universe_symbols") or [] if isinstance(x, str) and x]
                rule = rule_from_dict(pick, int(settings.get("sma_fast") or 9), int(settings.get("sma_slow") or 21))
            start = dt.datetime.strptime(run.start_time or "09:15", "%H:%M").time()
            bot = int(settings.get("bot") or 1)
            bot_name = str(settings.get("bot_name") or f"Bot {bot}")
        if not symbols or done >= len(all_days):
            raise ValueError(f"Run #{run_id} has nothing left to play.")
        await self.stop("REPLAY_STOPPED")
        _drop_unfinished_days(int(run_id), [d.isoformat() for d in all_days[done:]])
        self.bot, self.bot_name = bot, bot_name
        self.rule, self.universe = rule, []
        # The finished days keep the stocks they picked; the days left pick again as they play.
        kept = (pick or {}).get("picks") if isinstance((pick or {}).get("picks"), dict) else {}
        finished = {d.isoformat() for d in all_days[:done]}
        self.picks = {d: v for d, v in kept.items() if d in finished}
        self.finding = None
        self.handed_off = []
        self.chain_on, self.chain_log = {}, []
        self.status = "LOADING"
        self.day, self.end_day, self.start, self.speed = all_days[done], all_days[-1], start, speed
        self.symbols, self.skipped, self.loaded, self.error = [], [], 0, ""
        self.days, self.day_index, self.run_id = [], done, None
        self._want = len(symbols)
        self.engine = None
        self._stop = False
        self._extending = extend_to is not None
        self._task = asyncio.create_task(
            self._load_and_play(broker, symbols, settings, resume=(int(run_id), all_days, done))
        )
        self._task.add_done_callback(memory_guard.give_back_soon)

    async def _load_and_play(
        self, broker, symbols: list[str], settings: dict, resume: tuple[int, list[dt.date], int] | None = None
    ) -> None:
        assert self.day is not None and self.end_day is not None
        first_day, last_day = self.day, self.end_day
        # A pick backtest's "also trade the bot's armed stocks" (armed_part): read next to the stocks it picks from.
        pick_from = set(symbols)
        armed_too: dict[str, str] = {}
        if self.rule is not None and isinstance(settings.get("armed_too"), dict):
            armed_too = {str(k): str(v or "") for k, v in settings["armed_too"].items()}
            symbols = [*symbols, *(s for s in armed_too if s not in pick_from)]
            self._want = len(symbols)
        # Today, replayed during the session, ends at the last minute closed now (session_cut).
        self._loaded_at = dt.datetime.now(IST)
        self.index_frame = None
        frames: dict[str, pd.DataFrame] = {}
        warm = warmup_days(settings)
        if getattr(self.rule, "kind", None) in (cross_picks.KIND, turn_picks.KIND):
            # The scan's own slow SMA needs its days too when a day is worked out from the candles (cross_picks.py).
            scan = cross_picks if self.rule.kind == cross_picks.KIND else turn_picks
            warm = max(warm, scan.warmup_days(self.rule))
        first = dt.datetime.combine(first_day - dt.timedelta(days=warm), dt.time(9, 0))
        last = dt.datetime.combine(last_day, SESSION_END)
        range_start = int(dt.datetime.combine(first_day, dt.time(0, 0), tzinfo=IST).timestamp())
        range_end = int(dt.datetime.combine(last_day, dt.time(0, 0), tzinfo=IST).timestamp()) + 86_400
        traded_days: set[dt.date] = set()
        try:
            # A walk-forward search makes way for a backtest (memory_guard.py); the bots never wait for either.
            try:
                await memory_guard.wait_for_room(
                    BACKTEST_MB + BACKTEST_STOCK_MB * len(symbols), "this backtest", MEMORY_WAIT_SEC,
                    on_wait=lambda text: setattr(self, "waiting", text), stopped=lambda: self._stop,
                )
            except memory_guard.NoRoom as exc:
                raise HistoryError(str(exc)) from None
            finally:
                self.waiting = None
            if self.market is not None:
                # Groww's candles or simulated ones for the whole run; a resumed run keeps the kind it started on.
                self.market.begin(settings.get("feed") if resume is not None else None)
            # Splits and bonuses (split_adjust.py): today's price or the price then. A run saved before has no basis.
            basis = settings.get("price_basis")
            if self.market is None and basis is None and resume is None and not settings.get("tuned"):
                basis = split_adjust.CURRENT
            basis = split_adjust.clean(basis) if self.market is None and basis else None
            splits: dict[str, list[dict]] = {}
            split_notes: list[str] = []
            if basis:
                if split_qty.mode(SimpleNamespace(**settings)) != split_qty.OFF:
                    # The special quantity reads splits from before the run's days too (split_qty.py).
                    await split_adjust.actions(first.date() - dt.timedelta(days=split_qty.DAYS_MAX))
                listed, split_note = await split_adjust.actions(first.date())
                splits = {s: a for s, a in split_adjust.by_symbol(listed).items() if s in symbols}
                if split_note:
                    split_notes.append(split_note)
                    splits = {**(settings.get("splits") or {}), **splits}
            patient = PatientFetch(broker, lambda: self._stop)
            unread: list[str] = []  # Groww did not send their candles
            refused = 0
            for symbol in symbols:
                if self._stop:
                    return
                try:
                    # Past days come from the shared day cache next to the SMA DB (strategy_lab.load_tape, the
                    # Strategy lab's and Second candle test's files); only days not cached yet, and today, are
                    # downloaded, so a re-run of the same days or stocks no longer downloads them again.
                    if self.market is not None:
                        frame = await self.market.load(symbol, first.date(), last_day)
                    else:
                        fetch = patient
                        frame = None
                        if splits.get(symbol):
                            # In today's price, unrounded; `day_frames` puts it on the run's basis for each day.
                            frame = await split_adjust.load_current(symbol, first.date(), last_day, splits[symbol], fetch)
                            if frame is None:
                                splits.pop(symbol)
                                split_notes.append(f"{symbol}'s split could not be matched to its candles: prices as saved.")
                        if frame is None:
                            frame = await strategy_lab.load_tape(symbol, first.date(), last_day, fetch)
                except HistoryError as exc:
                    if "Log in to Groww" in str(exc):
                        raise
                    if self._stop:
                        return
                    self.skipped.append(symbol)
                    unread.append(symbol)
                    self.error = str(exc)
                    refused += 1
                    if self.rule is not None and refused >= MAX_REFUSED_IN_A_ROW:
                        raise HistoryError(_unread_text(len(frames), len(symbols), last_day, self.error)) from None
                    continue
                refused = 0
                inside = frame[(frame["ts"] >= range_start) & (frame["ts"] < range_end)] if not frame.empty else frame
                if inside.empty:
                    self.skipped.append(symbol)
                    continue
                for ts in inside["ts"].astype("int64").unique():
                    traded_days.add(dt.datetime.fromtimestamp(int(ts), IST).date())
                frames[symbol] = frame[frame["ts"] < range_end].reset_index(drop=True)
                self.loaded += 1
            if self.rule is not None and frames and len(unread) > MAX_UNREAD_SHARE * len(symbols):
                raise HistoryError(_unread_text(len(frames), len(symbols), last_day, self.error))
            days = sorted(d for d in traded_days if d.weekday() < 5)
            if not frames or not days:
                span = f"{first_day:%d %b %Y}" + ("" if first_day == last_day else f" to {last_day:%d %b %Y}")
                if self.error:
                    # Every stock failed to download: say why, not "no candles" (the reason used to be hidden).
                    raise HistoryError(
                        f"Could not read Groww's candles for {span} ({len(self.skipped)} stock(s)): {self.error}"
                    )
                raise HistoryError(
                    f"{'MCX' if self.market is not None else 'Groww'} has no 1-minute candles for {span}. Pick trading days "
                    "(not weekends or holidays) within the last few months."
                )
        except HistoryError as exc:
            self.status = "ERROR"
            self.error = str(exc)
            return
        self.symbols = list(frames)
        self.universe = list(frames)
        # Nifty's candles for the market check (index_check.py): quoted next to the stocks, never traded. A failed
        # download leaves the check refusing ("Nifty is not loaded yet"), as live.
        if self.market is None and index_check.wanted(settings) and not self._stop:
            try:
                index_frame = await strategy_lab.load_tape(
                    index_check.INDEX, first.date(), last_day, lambda s, a, b: fetch_frame(broker, s, a, b)
                )
                if not index_frame.empty:
                    self.index_frame = index_frame[index_frame["ts"] < range_end].reset_index(drop=True)
            except HistoryError:
                pass
        # The 52-week levels for the stocks whose entry check reads them: one daily download per stock.
        for symbol in list(frames):
            if self._stop:
                return
            if self.market is None and _wants_high52(settings, symbol):
                await high52.preload(broker, symbol, days)
        done = 0
        if resume is not None:
            # The run's own day list: finished days count, the rest play now.
            _, all_days, done = resume
            if getattr(self, "_extending", False):
                # Added days without candles (holidays) are dropped; the days already played stay as they were.
                kept = [d for d in all_days[done:] if d in traded_days]
                all_days = all_days[:done] + kept
            days = all_days
        self.days = days
        if self.rule is not None and resume is None:
            pick_from &= set(frames)
            pick = {**self.rule.as_dict(), "universe": len(pick_from), "picks": {}}
            # Kept so a run cut short (a deploy, Stop) can be resumed: the stocks it picks from, and for the auto-arm
            # replay the Most active hits it read before the run (they may not be readable again later).
            pick["universe_symbols"] = [s for s in frames if s in pick_from]
            if getattr(self.rule, "kind", None) == auto_arm.KIND:
                pick["active_hits"] = {k: [list(h) for h in v] for k, v in getattr(self.rule, "active_hits", {}).items()}
            settings = {**settings, "scalp_pick": pick}
        elif self.rule is not None:
            # Resume: the saved rule, stock list and hits stay; the finished days' picks are carried on.
            pick = dict(settings.get("scalp_pick") or {})
            pick["picks"] = dict(self.picks)
            settings = {**settings, "scalp_pick": pick}
        if self.market is not None:
            # Another market (MCX): none of the stock bots' hand-offs or wallet; the run says whose candles it played.
            settings = {**settings, "market": self.market.name, "feed": self.market.feed}
        elif resume is None:
            if unread:
                settings = {**settings, "not_loaded": {"stocks": unread, "why": self.error[:240]}}
            # The fast-mover hand-off to Bot 5 as set now, kept on the run so Resume plays the same.
            fast = fast_bot.replay_snapshot(self.bot)
            if settings.get("tuned"):
                fast = None  # a "best settings" test keeps the run's own hand-off snapshots, so only the changes differ
            if fast:
                settings = {**settings, "fast_bot": fast}
            if settings.get("play_handoffs") and not (settings.get("tuned") and isinstance(settings.get("chain"), dict)):
                # Bot 2's and Bot 3's settings as they are now, so the hand-offs play the same on Resume.
                settings = {**settings, "chain": handoff_chain.replay_snapshot(self.bot)}
            # What a stock that ends a day handed off does the next day (UNARM / BACK); runs saved before: carried on.
            settings = {**settings, "handoff_eod": settings.get("handoff_eod") if settings.get("tuned") and settings.get(
                "handoff_eod") else handoff_chain.backtest_eod()}
            # Realistic fills (fill_model.py): the model as learned now, kept on the run so Resume fills the same.
            # A "best settings" test keeps the source run's own (or none), so only the changes differ.
            if not settings.get("tuned"):
                settings = {k: v for k, v in settings.items() if k not in ("fill_model", "fill_cost")}
                try:
                    model = fill_model.snapshot(None if self.rule is not None else list(self.symbols))
                except Exception:  # noqa: BLE001 - never stops a replay
                    logger.exception("fill model snapshot failed; plain fills")
                    model = None
                if model:
                    settings = {**settings, "fill_model": model}
            else:
                settings = {k: v for k, v in settings.items() if k != "fill_cost"}
            # Shown on the run: a locked practice wallet refuses entries it cannot pay for, so the trades depend on
            # the balance the run started with.
            try:
                w = paper_wallet.summary()
                if w["active"] and w.get("locked"):
                    settings = {**settings, "wallet_locked": True, "wallet_free": w["available"]}
            except Exception:  # noqa: BLE001 - a note only
                pass
        if basis:
            splits = {s: a for s, a in splits.items() if s in frames}
            if basis == split_adjust.OLD:
                far = [s for s in splits if _wants_high52(settings, s) and split_adjust.factor_on(splits[s], days[0]) != 1]
                if far:
                    split_notes.append(f"The 52-week high check reads today's price, so it is wrong for {', '.join(far)} at the old price.")
            settings = {k: v for k, v in settings.items() if k not in ("splits", "splits_note")}
            settings = {**settings, "price_basis": basis, **({"splits": splits} if splits else {}),
                        **({"splits_note": " ".join(split_notes)} if split_notes else {})}
        self._settings = settings
        if resume is not None:
            self.run_id = resume[0]
            if getattr(self, "_extending", False):
                # The added days go on the run before they play, so a Stop or a restart can Resume them.
                self._extend_run(days, settings)
                self._extending = False
            self._mark_run(status="RUNNING")
            # The automatic safety net sizes each day from the run's earlier days: the finished ones, from its log.
            self.day_bests = finished_day_bests(self.run_id, [d.isoformat() for d in days[: resume[2]]])
        else:
            with session_factory()() as db:
                run = ReplayRun(
                    created_at=dt.datetime.now(IST).replace(tzinfo=None),
                    start_date=days[0].isoformat(),
                    end_date=days[-1].isoformat(),
                    start_time=self.start.strftime("%H:%M"),
                    symbols=",".join(self.symbols),
                    settings=json.dumps(settings, default=str),
                    status="RUNNING",
                    days_total=len(days),
                    days_done=0,
                    days=",".join(d.isoformat() for d in days),
                )
                db.add(run)
                db.commit()
                self.run_id = int(run.id)
        notes = []
        if self.skipped:
            notes.append(f"No candles for {', '.join(self.skipped)}.")
        self.error = " ".join(notes)
        snap = SimpleNamespace(**settings)
        bars = {name: frame_bars(settings_for(snap, name)) for name in frames}
        fast_snap = settings.get("fast_bot") if isinstance(settings.get("fast_bot"), dict) else None
        chain_snap = settings.get("chain") if isinstance(settings.get("chain"), dict) else None
        # End-of-day rule for handed-off stocks (handoff_chain.backtest_eod); None on runs saved before it.
        eod = settings.get("handoff_eod") if settings.get("handoff_eod") in ("UNARM", "BACK") else None
        if chain_snap:
            # A handed-off stock may switch to Bot 2's / Bot 3's candle size: hand enough bars for any of them.
            for name in frames:
                for n in handoff_chain.PLAYED_BOTS:
                    played = handoff_chain.overrides(chain_snap, n, name, self.bot)
                    if played:
                        bars[name] = max(bars[name], frame_bars(SimpleNamespace(**{**vars(settings_for(snap, name)), **played})))
        if fast_snap:
            # A moved stock may switch to Bot 5's candle size: hand enough bars for either.
            for name in frames:
                moved = SimpleNamespace(**{**vars(settings_for(snap, name)), **fast_bot.bot5_overrides(fast_snap, name)})
                bars[name] = max(bars[name], frame_bars(moved))
        # Each day's candles on the run's price basis; read again only when a split changes a stock's scale.
        day_scale: tuple | None = None
        day_frames = frames
        feed: ReplayFeed | None = None
        bot_paused = False
        # A resumed run, or a "best settings" test (miss_tune.py), plays its saved settings instead of the bot's row.
        saved = settings if resume is not None or settings.get("tuned") else None
        for index, day in enumerate(days):
            if index < done:
                continue  # finished before the run was cut short
            if self._stop:
                return
            self.day_index, self.day = index, day
            start = self.start if index == 0 else SESSION_OPEN
            scale = tuple(split_adjust.factor_on(a, day) if basis == split_adjust.OLD else 1.0 for a in splits.values())
            if feed is None or scale != day_scale:
                day_scale = scale
                day_frames = {s: split_adjust.priced(f, splits.get(s), basis or split_adjust.CURRENT, day) for s, f in frames.items()}
                quoted = day_frames if self.index_frame is None else {**day_frames, index_check.INDEX: self.index_frame}
                feed = ReplayFeed(quoted, dt.datetime.combine(day, start, tzinfo=IST), bars)
            symbols = self.universe
            auto_windows = None
            auto_force: set[str] = set()
            side_now: dict[str, tuple[str, str]] = {}
            side_from: dict[str, int] = {}
            ready_gate = None
            day_sources: dict[str, str] = {}
            # The bot's own armed stocks of a pick run; one handed off earlier in the run is no longer on its list.
            mine = [s for s in armed_too if s in frames and s not in self.handed_off]
            if self.rule is not None:
                # Pick as the live Scalp page would have at the pick time, then
                # trade only those stocks from that minute on.
                # In a worker thread: a strong-trend pick reads every stock of the universe.
                if getattr(self.rule, "kind", None) in (auto_arm.KIND, cross_picks.KIND, turn_picks.KIND, one_way_picks.KIND):
                    # The replay bar shows how far the arm-minute reads have got (auto_arm.picks_for_day).
                    label = f"day {index + 1} of {len(days)} ({day.isoformat()})"
                    # Stocks found so far (Trend quality as the reads reach them; Most active from the saved scans):
                    # the day plays only once every arm minute is known, so the bar names them while it reads.
                    got: list[str] = []
                    if self.rule.kind == auto_arm.KIND and getattr(self.rule, "source", "") in ("ACTIVE", "BOTH"):
                        hits = sorted(self.rule.active_hits.get(day.isoformat(), []), key=lambda h: h[0])
                        got = [f"{sym} {at_} {'↑' if s_ == 'BUY' else '↓'} (Most active)" for at_, sym, s_, _p in hits
                               if sym in frames and sym not in mine]

                    def step(at, label=label, got=got):
                        seen = [g for g in got if g.split(" ")[1] <= at]
                        tail = f" · found so far ({len(seen)}): {', '.join(seen[:6])}{' …' if len(seen) > 6 else ''}" if seen else " · none found yet"
                        self.finding = f"{label}: reading {at}{tail}"

                    def found(at, symbol, side, got=got):
                        got.append(f"{symbol} {at} {'↑' if side == 'LONG' else '↓'}")
                        got.sort(key=lambda g: g.split(" ")[1])

                    self.rule.on_step = step
                    self.rule.on_found = found
                    self.finding = f"{label}: starting"
                # Cancelling the wait does not end the thread: without this every Stop / "Stop it and run this one"
                # left the old run's reads going for minutes, and each new start got slower.
                over = threading.Event()
                if hasattr(self.rule, "should_stop"):
                    self.rule.should_stop = over.is_set
                try:
                    # The auto-arm leaves a stock already armed alone: it takes none of the day's places (as live).
                    taken = set(mine) if getattr(self.rule, "kind", None) == auto_arm.KIND else set()
                    read = {s: f for s, f in day_frames.items() if s in pick_from and s not in taken}
                    picked = await asyncio.to_thread(picks_for_day, read, day, self.rule)
                    if mine and not any(p.get("ready_check") for p in picked):
                        # The Trade list holds so many: with the bot's own on it, the first picks that still fit.
                        room = max(0, MAX_TRADE_SYMBOLS - len(mine))
                        new = [p["symbol"] for p in picked if p["symbol"] not in mine][:room]
                        picked = [p for p in picked if p["symbol"] in mine or p["symbol"] in new]
                finally:
                    over.set()
                    self.finding = None
                self.picks[day.isoformat()] = picked
                self._save_picks()
                symbols = [p["symbol"] for p in picked]
                day_sources = pick_sources(self.rule, picked)
                start = self.rule.pick_time
                if getattr(self.rule, "kind", None) == auto_arm.KIND and picked:
                    # Auto-arm replay: each stock armed from the minute the rule picked it (auto_arm.py), as live.
                    auto_windows = auto_arm.arm_windows(day, picked)
                    auto_force = auto_arm.force_symbols(self.rule, picked)
                    ready_gate = auto_arm.ready_gate(day, picked, self.rule)
                    first = min(p["at"] for p in picked)
                    start = dt.time(int(first[:2]), int(first[3:5]))
                elif getattr(self.rule, "kind", None) == cross_picks.KIND and picked:
                    # Cross scan backtest: each stock from the minute its scan listed it (cross_picks.py).
                    auto_windows = auto_arm.arm_windows(day, picked)
                    first = min(p["at"] for p in picked)
                    start = dt.time(int(first[:2]), int(first[3:5]))
                elif getattr(self.rule, "kind", None) == one_sided_picks.KIND and picked:
                    # One-sided backtest: each stock from the minute after its one-sided read (one_sided_picks.py),
                    # entered at once with "enter" WITH / AGAINST.
                    auto_windows = auto_arm.arm_windows(day, picked)
                    side_now = one_sided_picks.orders_on_arm(self.rule, picked)
                    first = min(p["at"] for p in picked)
                    start = dt.time(int(first[:2]), int(first[3:5]))
                elif getattr(self.rule, "kind", None) in (turn_picks.KIND, one_way_picks.KIND) and picked:
                    # Turning / one-way backtest: each stock from the minute it was found (day_picks.py), entered at
                    # once with "enter" WITH / AGAINST.
                    auto_windows = auto_arm.arm_windows(day, picked)
                    found_by = turn_picks if self.rule.kind == turn_picks.KIND else one_way_picks
                    side_now = found_by.orders_on_arm(self.rule, picked)
                    first = min(p["at"] for p in picked)
                    start = dt.time(int(first[:2]), int(first[3:5]))
                elif getattr(self.rule, "kind", None) == news_picks.KIND and picked:
                    # News backtest: each stock from the minute its headline could be traded (news_picks.py).
                    auto_windows = auto_arm.arm_windows(day, picked)
                    side_now = news_picks.orders_on_arm(self.rule, picked)
                    first = min(p["at"] for p in picked)
                    start = dt.time(int(first[:2]), int(first[3:5]))
                elif getattr(self.rule, "kind", None) == saved_picks.KIND and picked:
                    # Saved-scan backtest: from the minute after the scan read the picked stocks (saved_picks.py).
                    first = min(p["at"] for p in picked)
                    start = dt.time(int(first[:2]), int(first[3:5]))
                if mine:
                    # The bot's armed stocks from the open, each pick from its own minute, as on a live day.
                    timed = [{**p, "at": p.get("at") or self.rule.pick_time.strftime("%H:%M")} for p in picked]
                    auto_windows = auto_arm.arm_windows(day, timed)
                    midnight = int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=IST).timestamp())
                    for name in mine:
                        if name in side_now:
                            side_from[name] = auto_windows[name][0][0]
                        auto_windows[name] = [(midnight, midnight + 86_400)]
                    day_sources = {**day_sources, **{s: armed_too[s] for s in mine}}
                    symbols = [*mine, *(s for s in symbols if s not in mine)]
                    start = SESSION_OPEN
                if not symbols:
                    self._mark_run(days_done=index + 1)
                    continue
            # A stock handed off to Bot 2 earlier in the run is no longer this bot's (recovery.py). In a pick run with
            # the end-of-day rule (`handoff_eod`) each day is picked afresh, so a stock picked again trades again.
            symbols = day_symbols(symbols, self.handed_off, eod, pick_run=self.rule is not None)
            windows = None
            if settings.get("as_armed"):
                # Each stock only while it was armed live on this bot that day (arm_log.py).
                # A backtest of another bot's real days (live_book.py) follows that bot's Trade list.
                armed_of = settings.get("armed_of")
                windows = arm_log.windows(arm_log.config_id_of(armed_of) if armed_of else self.config_id, day)
                symbols = [s for s in symbols if s in windows]
            if auto_windows is not None:
                windows = auto_windows
            if not symbols:
                self._mark_run(days_done=index + 1)
                continue
            self.symbols = [s for s in symbols if s not in ready_gate] if ready_gate else symbols
            # Played hand-offs: each day starts where the last ended, or back on this bot with "send back".
            if chain_snap and (eod or chain_snap.get("return_eod")):
                # UNARM / BACK: no stock starts a day on Bot 2 / Bot 3 (the ones unarmed were dropped above).
                self.chain_on = {}
            day_on = {k: v for k, v in self.chain_on.items() if k in symbols}
            while True:
                clock = dt.datetime.combine(day, start, tzinfo=IST)
                feed.clock = clock
                # A fresh engine per day: its own trade count, loss limit and P&L.
                engine = (self.market.engine if self.market is not None else ReplayEngine)(
                    feed, symbols, run_id=self.run_id, bot=self.bot, settings=saved, arm_windows=windows, fast=fast_snap,
                    force_on_arm=auto_force if auto_windows is not None else None,
                    chain=chain_snap, on_bot=day_on, sources=day_sources,
                    pick_qty=int(getattr(self.rule, "qty", 0) or 0),
                    day_trade_cap=int(settings.get("day_trade_cap") or 0),
                    ready_gate=ready_gate if auto_windows is not None else None,
                    ready_max=int(getattr(self.rule, "max_day", 0) or 0),
                    ready_every=int(getattr(self.rule, "every_min", 5) or 5),
                    ready_enter=bool(getattr(self.rule, "ready_enter", False)),
                    ready_cross=int(getattr(self.rule, "ready_cross", 0) or 0),
                    side_on_arm=side_now if auto_windows is not None else None,
                    side_from=side_from,
                    own_qty=set(mine) - {p["symbol"] for p in self.picks.get(day.isoformat(), [])},
                    **self._news_part(day, set(mine)),
                )
                engine.on_sided = lambda name, text, day=day: self._note_sided(day, name, text)
                if engine.ready_gate is not None:
                    engine.on_ready = lambda name, at, day=day, engine=engine: self._note_ready(
                        day, name, at, engine.ready_info.get(name))
                engine.plays_todays_price = basis == split_adjust.CURRENT
                engine.handoff = engine._hand_off
                engine.on_handoff = lambda name: self.handed_off.append(name)
                fills = self._settings.get("fill_model") if self.market is None else None
                if isinstance(fills, dict) and hasattr(engine.broker, "fill_tally"):
                    # Realistic fills: every entry, exit and stop of the day is priced by the run's saved model.
                    engine.broker.fills = fill_model.Model(fills)
                engine.guard_usual = all_bots_guard.usual_day(b for _, b in self.day_bests)
                # A 1-minute review pauses the replay so it can be answered as it
                # would have been live. Play again without answering = no answer.
                engine.on_review = lambda _item: self.control("pause")
                engine.load_config()
                # The trend reading at each candle close of Trend quality stocks, saved with the run (trend_log.py).
                engine.trend_rows = [] if self.run_id is not None else None
                # The bot's note on each closed candle (candle_why.py), saved with the run for the chart.
                engine.why_rows = [] if self.run_id is not None else None
                await engine.tick(clock)
                engine.hold_for_next_cross(symbols)
                engine.status = "PAUSED" if bot_paused else "RUNNING"
                self.engine = engine
                # The Open P&L log of this run, one point per replayed minute (read-only).
                self._pnl_log = open_pnl_log.ReplayRecorder(self.run_id, self.bot)
                if self.status not in ("PLAYING", "PAUSED"):
                    self.status = "PLAYING"
                await self._play()
                if self._stop:
                    return
                bot_paused = engine.status == "PAUSED"
                if self._rewind is not None:
                    # Rewind: the day plays again from its first candle up to the target (same grid, same
                    # settings, so the same trades up to there); what it had booked after the day's start goes.
                    target, self._rewind = self._rewind, None
                    if self.run_id is not None:
                        _drop_unfinished_days(self.run_id, [day.isoformat()])
                        open_pnl_log.delete_replay_day(self.run_id, day)
                    self._pnl_log = None
                    self._seek = target
                    continue
                break
            if ready_gate is not None:
                self._ready_day_end(day, engine)
            if getattr(self.rule, "kind", None) == news_picks.KIND:
                self._news_day_end(day, engine)
            self._save_fill_cost(day, engine)
            recorder = getattr(self, "_pnl_log", None)
            if recorder is not None and recorder.active:
                self.day_bests = [*self.day_bests, (day.isoformat(), round(max(0.0, recorder.best), 2))][-60:]
            if chain_snap:
                self.chain_on = dict(engine._on_bot)  # noqa: SLF001
                self.handed_off = unarm_at_day_end(self.chain_on, self.bot, eod, self.handed_off)
                self.chain_log = (self.chain_log + engine.chain_log)[-200:]
                engine.chain_log = []
            self._mark_run(days_done=index + 1)
        self._mark_run(status="FINISHED")
        self.status = "FINISHED"
        if self.engine is not None:
            # The finished run stays on screen: keep the last day's stocks, not every stock the run read.
            self.engine.feed.keep_only({*self.symbols, *self.engine.replay_symbols, *self.engine.positions, index_check.INDEX})

    def _note_ready(self, day: dt.date, symbol: str, at: str, info: dict | None = None) -> None:
        """A pick the ready gate admitted: it was armed at `at`, when the bot would trade it (auto_arm.ready_gate)."""
        if symbol not in self.symbols:
            self.symbols = [*self.symbols, symbol]
        for p in self.picks.get(day.isoformat(), []):
            if p["symbol"] == symbol and p.get("ready_check"):
                if p.get("source") == auto_arm.READY_SOURCE:
                    # The Bot-ready backtest: armed the first time the bot's own entry and checks all agreed.
                    p["at"] = at
                    if info and info.get("side"):
                        p["side"] = info["side"]
                    p["why"] = f"Bot {self.bot} would trade it at {at}: {(info or {}).get('signal') or 'its entry and every ticked check agreed'}"[:240]
                    break
                if "found_at" not in p:
                    p["found_at"] = p["at"]
                p["at"] = at
                if at != p["found_at"]:
                    p["why"] = f"{p.get('why') or ''} · strong at {p['found_at']}, Bot {self.bot} ready at {at}".strip(" ·")
                break

    def _news_part(self, day: dt.date, mine: set[str]) -> dict:
        """The news backtest's own engine settings (nothing for any other run)."""
        if getattr(self.rule, "kind", None) != news_picks.KIND:
            return {}
        picked = self.picks.get(day.isoformat(), [])
        return {"side_word": "news", "side_only": news_picks.only_news(self.rule, picked) - mine,
                "side_hold_min": self.rule.hold_min if self.rule.enter != "WAIT" else 0}

    def _note_sided(self, day: dt.date, symbol: str, text: str) -> None:
        """What became of a pick entered at once, kept with the pick (the run page says why one was not traded)."""
        for p in self.picks.get(day.isoformat(), []):
            if p["symbol"] == symbol:
                p["result"] = str(text)[:200]

    def _news_day_end(self, day: dt.date, engine: "ReplayEngine") -> None:
        if self.rule.enter != "WAIT":
            for p in self.picks.get(day.isoformat(), []):
                if not p.get("result"):
                    why = str(engine.halt_reason or "").rstrip(".")
                    p["result"] = f"not ordered: the bot had stopped for the day ({why})" if why else "not ordered: the bot was not running"
        self._save_picks()

    def _ready_day_end(self, day: dt.date, engine: "ReplayEngine") -> None:
        """End of a day with the ready gate: only the picks really armed stay in the run's picks; the rest are kept
        apart with the bot's last reason (`scalp_pick.not_ready`)."""
        key = day.isoformat()
        armed = set(engine._ready_in)  # noqa: SLF001
        kept, dropped = [], []
        for p in self.picks.get(key, []):
            if p["symbol"] in armed:
                kept.append(p)
            else:
                dropped.append({"symbol": p["symbol"], "found_at": p.get("found_at") or p["at"],
                                "side": p.get("side"),
                                "why": engine.ready_why.get(p["symbol"]) or "the day's limit was reached first"})
        self.picks[key] = kept
        total = len(dropped)
        dropped = dropped[:NOT_READY_KEEP]  # a whole scan list can wait: the run keeps the first few, and the count
        if self.run_id is not None and self._settings.get("scalp_pick") is not None:
            self._settings["scalp_pick"].setdefault("not_ready", {})[key] = dropped
            if total > len(dropped):
                self._settings["scalp_pick"].setdefault("not_ready_more", {})[key] = total - len(dropped)
        self._save_picks()

    def _save_fill_cost(self, day: dt.date, engine) -> None:
        """What the fill model cost this replayed day (against the plain fills), kept on the run per day, so a day
        played again after a rewind or a resume replaces its own figure."""
        tally = getattr(engine.broker, "fill_tally", None)
        if self.run_id is None or getattr(engine.broker, "fills", None) is None or tally is None:
            return
        costs = dict(self._settings.get("fill_cost") or {})
        costs[day.isoformat()] = tally.as_dict()
        self._settings["fill_cost"] = costs
        try:
            with session_factory()() as db:
                run = db.get(ReplayRun, self.run_id)
                if run is None:
                    return
                data = _run_settings(run)
                data["fill_cost"] = costs
                run.settings = json.dumps(data, default=str)
                db.commit()
            _RUN_CACHE.pop(self.run_id, None)
        except Exception:  # noqa: BLE001 - a display figure only
            logger.exception("saving the fill cost of run %s failed", self.run_id)

    def _save_picks(self) -> None:
        """Keep the picks on the run: its settings name them per day, and its
        stock list is the stocks actually picked (not the whole universe)."""
        if self.run_id is None or self.rule is None:
            return
        # The bot's own armed stocks (armed_part) trade every day, so they are the run's stocks too.
        picked: list[str] = [s for s in self._settings.get("armed_too") or {} if s in self.universe]
        for day_picks in self.picks.values():
            for p in day_picks:
                if p["symbol"] not in picked:
                    picked.append(p["symbol"])
        self._settings["scalp_pick"]["picks"] = self.picks
        if getattr(self.rule, "left_out", None):
            self._settings["scalp_pick"]["left_out"] = self.rule.left_out
        with session_factory()() as db:
            run = db.get(ReplayRun, self.run_id)
            if run is None:
                return
            # Keep a note typed on the run while it played (set_run_note writes the row, not self._settings).
            saved = _run_settings(run)
            if "run_note" in saved:
                self._settings["run_note"] = saved["run_note"]
            else:
                self._settings.pop("run_note", None)
            if saved.get("favorite"):
                self._settings["favorite"] = True
            else:
                self._settings.pop("favorite", None)
            run.settings = json.dumps(self._settings, default=str)
            run.symbols = ",".join(picked)
            db.commit()

    def _extend_run(self, days: list[dt.date], settings: dict) -> None:
        """An extended run's new day list, last day and settings (a pick run's rule with the added days' data)."""
        with session_factory()() as db:
            run = db.get(ReplayRun, self.run_id)
            if run is None:
                return
            run.days = ",".join(d.isoformat() for d in days)
            run.days_total = len(days)
            run.end_date = days[-1].isoformat()
            extended = list(settings.get("extended") or [])
            extended.append({"at": dt.datetime.now(IST).strftime("%Y-%m-%d %H:%M"), "to": days[-1].isoformat(),
                             "from_day": int(run.days_done or 0) + 1})
            self._settings = {**settings, "extended": extended}
            run.settings = json.dumps(self._settings, default=str)
            db.commit()

    def _mark_run(self, *, days_done: int | None = None, status: str | None = None) -> None:
        if self.run_id is None:
            return
        with session_factory()() as db:
            run = db.get(ReplayRun, self.run_id)
            if run is None:
                return
            if days_done is not None:
                run.days_done = days_done
            if status is not None:
                run.status = status
            db.commit()

    async def _play(self) -> None:
        """Play the current day until 15:30, then square it off.

        The engine ticks only on a fixed grid of replay time (every
        STEP_SECONDS, on :00/:10/…/:50 of each minute), whatever the speed or
        the server's load. Speed only sets how fast real time walks that grid,
        so the same day with the same settings always sees the same prices and
        gives the same trades. When the server falls behind, owed time is
        dropped: the replay plays slower, never on a different grid.
        """
        eng = self.engine
        assert eng is not None and self.day is not None
        end = self._day_end()
        last = time.monotonic()
        owed = 0.0  # replay seconds earned but not yet played
        try:
            await self._play_loop(eng, end, last, owed)
        finally:
            _PLAYING.discard(id(self))

    async def _fast_forward(self, eng, end: dt.datetime) -> bool:
        """Tick the grid as fast as the CPU share allows up to `_seek`. True when the day finished on the way.

        The same 10-second grid as normal play, so the trades are the ones the day would give at any speed;
        only real time is skipped. Works while PAUSED too (the replay stays paused at the target)."""
        _PLAYING.add(id(self))
        share = cpu_share()
        used = 0.0  # this burst's own tick time; the page's requests in between do not count
        try:
            while not self._stop and self._seek is not None and eng.feed.clock < self._seek:
                gap = _to_next_grid(eng.feed.clock)
                eng.feed.clock = min(end, eng.feed.clock + dt.timedelta(seconds=gap))
                began = time.perf_counter()
                try:
                    await eng.tick(eng.feed.clock)
                except Exception as exc:  # noqa: BLE001
                    eng.last_error = str(exc)
                self._note_pnl(eng)
                used += time.perf_counter() - began
                if eng.feed.clock >= end or self._halted_flat(eng):
                    self._seek = None
                    await self._finish_day()
                    return True
                if used > share / max(1, len(_PLAYING)):
                    # Give the live engine and the API their share between bursts.
                    await asyncio.sleep(LOOP_SECONDS)
                    share, used = cpu_share(), 0.0
                else:
                    await asyncio.sleep(0)
        finally:
            self._seek = None
        return False

    async def _play_loop(self, eng, end: dt.datetime, last: float, owed: float) -> None:
        while not self._stop:
            if self._rewind is not None:
                return  # the day loop restarts this day and fast-forwards to the target
            if self._seek is not None:
                if await self._fast_forward(eng, end):
                    return
                last, owed = time.monotonic(), 0.0
                continue
            await asyncio.sleep(LOOP_SECONDS)
            now_m = time.monotonic()
            real = now_m - last
            last = now_m
            if self.status != "PLAYING":
                _PLAYING.discard(id(self))
                self.effective_speed = 0.0
                continue
            _PLAYING.add(id(self))
            owed += real * self.speed
            if self.speed >= max(SPEEDS) and replay_worker.is_worker():
                # Top speed in the backtest process is "as fast as its CPU plays": nothing else shares its loop,
                # so the clock is not held to 300x. The same 10-second grid, so the same trades.
                owed = max(owed, 86_400.0)
            played = 0.0
            # This burst may tick for its share of the real time that passed (at most BURST_SECONDS of it).
            # Only its own ticks are timed: the page's polls and the bots run in the gaps between ticks and must
            # not slow the replay down.
            budget = cpu_share() * min(max(real, LOOP_SECONDS), BURST_SECONDS)
            used = 0.0
            while not self._stop and self.status == "PLAYING":
                gap = _to_next_grid(eng.feed.clock)
                if owed < gap:
                    break
                owed -= gap
                played += gap
                eng.feed.clock = min(end, eng.feed.clock + dt.timedelta(seconds=gap))
                began = time.perf_counter()
                try:
                    await eng.tick(eng.feed.clock)
                except Exception as exc:  # noqa: BLE001
                    eng.last_error = str(exc)
                self._note_pnl(eng)
                used += time.perf_counter() - began
                if eng.feed.clock >= end or self._halted_flat(eng):
                    await self._finish_day()
                    return
                # Let the live engine and the API run between ticks.
                await asyncio.sleep(0)
                if used > budget / max(1, len(_PLAYING)):
                    owed = 0.0  # behind: drop the rest, play slower instead of piling up
                    break
            spent = time.monotonic() - now_m + LOOP_SECONDS
            sample = played / spent if spent > 0 else 0.0
            self.effective_speed = sample if self.effective_speed == 0 else 0.7 * self.effective_speed + 0.3 * sample

    TREND_BATCH = 300  # trend readings saved together

    def _note_pnl(self, eng) -> None:
        log_ = getattr(self, "_pnl_log", None)
        if log_ is not None:
            log_.note(eng, eng.feed.clock)
        rows = getattr(eng, "trend_rows", None)
        if rows is not None and len(rows) >= self.TREND_BATCH:
            self._flush_trend(eng)
        why = getattr(eng, "why_rows", None)
        if why is not None and len(why) >= self.TREND_BATCH:
            self._flush_why(eng)

    def _flush_pnl(self) -> None:
        log_ = getattr(self, "_pnl_log", None)
        if log_ is not None:
            log_.flush()
        if self.engine is not None:
            self._flush_trend(self.engine)
            self._flush_why(self.engine)
            self._flush_skips(self.engine)

    def _flush_skips(self, eng) -> None:
        """Save the engine's missed entries so far (skip_log.py), each with what the price did afterwards. Called at
        the day's end and on Stop; a save replaces the day's earlier one, so it is safe to repeat."""
        book = getattr(eng, "skips", None)
        if book is None or not book.rows or self.run_id is None:
            return
        rows = []
        for r in book.rows:
            row = dict(r)
            row["after"] = skip_log.outcome(r, eng._tapes.get(r["symbol"]))  # noqa: SLF001
            rows.append(row)
        run_id, bot = self.run_id, self.bot
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            skip_log.save(run_id, bot, rows)
            return
        tasks = getattr(self, "_trend_tasks", None)
        if tasks is None:
            tasks = self._trend_tasks = set()
        task = loop.create_task(asyncio.to_thread(skip_log.save, run_id, bot, rows))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def _flush_why(self, eng) -> None:
        """Save the engine's candle notes (candle_why.py) off the event loop."""
        rows = getattr(eng, "why_rows", None)
        if not rows or self.run_id is None:
            return
        eng.why_rows = []
        run_id = self.run_id
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            candle_why.save(run_id, rows)
            return
        tasks = getattr(self, "_trend_tasks", None)
        if tasks is None:
            tasks = self._trend_tasks = set()
        task = loop.create_task(asyncio.to_thread(candle_why.save, run_id, rows))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def _flush_trend(self, eng) -> None:
        """Save the engine's trend readings (trend_log.py) off the event loop."""
        rows = getattr(eng, "trend_rows", None)
        if not rows or self.run_id is None:
            return
        eng.trend_rows = []
        run_id, bot = self.run_id, self.bot
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            trend_log.save(run_id, bot, rows)
            return
        tasks = getattr(self, "_trend_tasks", None)
        if tasks is None:
            tasks = self._trend_tasks = set()
        task = loop.create_task(asyncio.to_thread(trend_log.save, run_id, bot, rows))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    @staticmethod
    def _halted_flat(eng) -> bool:
        """The day is over for this bot: halted (its max trades / day, all-bots day target / stop loss / square-off time, the daily loss
        limit, a panic) with nothing held, so it cannot trade again that day. The rest of the day is not played
        (owner's request: it used to tick empty minutes to 15:30); the day finishes and the next one starts. A halted
        bot still holding a stock plays on, so its square-off is retried as live."""
        if getattr(eng, "status", None) != "HALTED" or getattr(eng, "positions", None):
            return False
        reason = getattr(eng, "halt_reason", "") or ""
        if "rest of the replayed day skipped" not in reason:
            eng.halt_reason = f"{reason} — rest of the replayed day skipped at {eng.feed.clock:%H:%M}".lstrip(" —")
        return True

    def _day_end(self) -> dt.datetime:
        assert self.day is not None
        close = self.market.close(self.day) if self.market is not None else SESSION_END
        cut = session_cut(self.day, getattr(self, "_loaded_at", None), close)
        until = getattr(self.rule, "until", None) if self.rule is not None else None
        if until is not None:
            # A pick backtest run inside a time window (trend_picks.parse_window): the day ends, squared off, there.
            cut = min(cut, dt.datetime.combine(self.day, until, tzinfo=IST))
        return cut

    async def _finish_day(self) -> None:
        self._flush_pnl()
        eng = self.engine
        if eng is not None and eng.positions:
            await eng._square_off("EOD_SQUARE_OFF")
        if eng is not None and eng.status in ("RUNNING", "PAUSED"):
            keep = eng.status
            eng.status = "DAY_COMPLETED" if keep == "RUNNING" else keep
            end = self._day_end() if self.day is not None else None
            eng.halt_reason = f"Replay day finished at {end:%H:%M}" if end is not None else "Replay day finished at 15:30"

    def control(self, action: str, speed: int | None = None, at: str | None = None) -> None:
        if speed is not None:
            if speed not in SPEEDS:
                raise ValueError(f"Speed must be one of {', '.join(f'{s}×' for s in SPEEDS)}")
            self.speed = speed
        if action == "pause" and self.status == "PLAYING":
            self.status = "PAUSED"
        elif action == "play" and self.status == "PAUSED":
            self.status = "PLAYING"
        elif action == "seek":
            self.seek(at or "")

    def seek(self, at: str) -> dt.datetime:
        """Move the replayed day's clock to `at` (IST HH:MM): forward = fast-forward on the same grid; back =
        the day restarts from its first candle and fast-forwards to there (its trades after that go). Returns
        the target. Only while playing or paused; the pause state is kept."""
        eng = self.engine
        if eng is None or self.day is None or self.status not in ("PLAYING", "PAUSED"):
            raise ValueError("Nothing is playing to move.")
        try:
            hh, mm = str(at).strip().split(":")
            when = dt.time(int(hh), int(mm))
        except (TypeError, ValueError) as exc:
            raise ValueError("Give the time as HH:MM (IST).") from exc
        first = self.start if self.day_index == 0 else SESSION_OPEN
        if self.rule is not None:
            first = max(first, self.rule.pick_time)
        lo = dt.datetime.combine(self.day, first, tzinfo=IST)
        hi = self._day_end() - dt.timedelta(seconds=STEP_SECONDS)
        target = min(hi, max(lo, dt.datetime.combine(self.day, when, tzinfo=IST)))
        clock = eng.feed.clock
        if target > clock:
            self._rewind = None
            self._seek = target
        elif target < clock:
            self._seek = None
            self._rewind = target
        return target

    async def stop(self, reason: str = "REPLAY_STOPPED") -> None:
        """End the replay. Its open practice positions close at the replay price."""
        self._stop = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._task = None
        self._flush_pnl()
        eng = self.engine
        if eng is not None and eng.positions:
            try:
                await eng._square_off(reason)
            except Exception:  # noqa: BLE001
                pass
        # Only a run still playing is cut short; a finished one keeps FINISHED.
        if self.status in ("LOADING", "PLAYING", "PAUSED"):
            self._mark_run(status="STOPPED")
        # Only this replay's own leftovers: other bots' replays may be playing.
        if self.run_id is not None:
            close_orphan_replay_rows(self.run_id)
        self.engine = None
        self.run_id = None
        self.status = "IDLE"


def parse_replay_day(
    text: str, now: dt.datetime | None = None, allow_today: bool = False, close: dt.time | None = None
) -> dt.date:
    """A finished weekday: before today, or today after 15:30 IST. With `allow_today` (the backtest server, and the
    desk unless DESK_REPLAY_HOURS=after) today may be replayed during the session too, up to the last closed minute
    (`session_cut`)."""
    try:
        day = dt.date.fromisoformat((text or "").strip())
    except ValueError as exc:
        raise ValueError("Pick a date as YYYY-MM-DD.") from exc
    now = (now or dt.datetime.now(IST)).astimezone(IST)
    if day.weekday() >= 5:
        raise ValueError("That is a weekend. Pick a trading day.")
    if day > now.date():
        raise ValueError(f"Pick a day that has already closed. Today replays after {close or SESSION_END:%H:%M} IST.")
    # `close`: another market's close that day (MCX); None = NSE's 15:30.
    still_on = now.time() < close if close is not None else (market_is_open(now) or now.time() < SESSION_END)
    if day == now.date() and still_on:
        if not allow_today:
            raise ValueError(f"Pick a day that has already closed. Today replays after {close or SESSION_END:%H:%M} IST.")
        if now.time() < TODAY_FROM:
            raise ValueError(f"Today's session has only just begun: replay today from {TODAY_FROM:%H:%M} IST.")
    return day


# Today replayed during the session: from this time on, so a few closed candles exist.
TODAY_FROM = dt.time(9, 20)


def _is_date(text: str | None) -> bool:
    try:
        dt.date.fromisoformat((text or "").strip())
    except ValueError:
        return False
    return True


def session_cut(day: dt.date, now: dt.datetime | None = None, close_at: dt.time | None = None) -> dt.datetime:
    """Where a replayed day ends: 15:30 IST, or for today while the session is on, the start of the last closed
    minute when the candles were loaded (a forming candle is never played)."""
    close = dt.datetime.combine(day, close_at or SESSION_END, tzinfo=IST)
    now = (now or dt.datetime.now(IST)).astimezone(IST)
    if day != now.date():
        return close
    return min(close, now.replace(second=0, microsecond=0) - dt.timedelta(minutes=1))


def parse_replay_range(
    start_text: str, end_text: str | None, now: dt.datetime | None = None, allow_today: bool = False, close=None
) -> tuple[dt.date, dt.date]:
    """From/To for a run: both finished days (today too with `allow_today`), To on or after From, at most
    MAX_RANGE_DAYS (90) calendar days."""
    if not end_text or end_text.strip() == (start_text or "").strip():
        first = parse_replay_day(start_text, now, allow_today, close(dt.date.fromisoformat(start_text.strip())) if close and _is_date(start_text) else None)
        return first, first
    try:
        first = dt.date.fromisoformat((start_text or "").strip())
        last = dt.date.fromisoformat(end_text.strip())
    except ValueError as exc:
        raise ValueError("Pick the dates as YYYY-MM-DD.") from exc
    if last < first:
        raise ValueError("To must be on or after From.")
    # A range may start on a weekend: it begins on the next trading day.
    while first.weekday() >= 5 and first < last:
        first += dt.timedelta(days=1)
    first = parse_replay_day(first.isoformat(), now, allow_today, close(first) if close else None)
    if last < first:
        raise ValueError("To must be on or after From.")
    if (last - first).days > MAX_RANGE_DAYS:
        raise ValueError(f"Pick a range of {MAX_RANGE_DAYS} days or less (about 60 trading days).")
    # The last day must have closed too; weekends inside the range are skipped.
    while last.weekday() >= 5 and last > first:
        last -= dt.timedelta(days=1)
    parse_replay_day(last.isoformat(), now, allow_today, close(last) if close else None)
    return first, last


def parse_start(text: str) -> dt.time:
    try:
        hh, mm = (text or "09:15").split(":")
        start = dt.time(int(hh), int(mm))
    except (ValueError, TypeError) as exc:
        raise ValueError("Start time must be HH:MM.") from exc
    if not (SESSION_OPEN <= start < dt.time(15, 15)):
        raise ValueError("Start between 09:15 and 15:15 IST.")
    return start


def armed_symbols(cfg: BotConfig) -> list[str]:
    return trade_names(cfg)
