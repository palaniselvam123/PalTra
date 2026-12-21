"""SMA(9, 21) crossover + 1.5× ATR(14) stop, with stop-and-reverse.

Safety invariants
-----------------
1. Signals read `df.iloc[-3]` vs `df.iloc[-2]` only. The forming bar (`iloc[-1]`)
   is never a signal bar.
2. An `asyncio.Lock` serialises every order. A PENDING/TRANSIT order blocks
   a new one.
3. Before Long↔Short, the resting exchange SL is cancelled and the cancel is
   verified. If the SL already filled, the reverse is aborted.
4. The engine boots in PAPER. LIVE is a confirmed mode on the client.
5. `max_daily_loss` squares off, cancels SL orders, and locks the day.
   `max_trades_per_day` blocks the next entry (a reverse closes flat and locks).
6. A live order is a position only after Groww reports the fill. A pending
   order is cancelled. It must not sit on the book and fill hours later.
   An exit is not sent when Groww does not hold that position.
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import datetime as dt
import functools
import json
import logging
import operator
import os
import re
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import and_, bindparam, func, or_, select, true
from sqlalchemy.orm.base import NO_VALUE

from charges import calculate_charges, legs_for
from config import get_settings
from database import session_factory
from groww_client import IN_FLIGHT, TERMINAL_CANCELLED, TERMINAL_FILLED, GrowwClient, market_is_open
from indicators import (
    _session_vwap,
    bollinger,
    bollinger_exit,
    closed_candle_cross,
    closed_candle_cross_triple,
    closed_technical_snapshot,
    derive_minute_volume,
    enrich,
    entry_filter_reason,
    format_signal_report,
    minute_volume_stats,
    rsi_wilder,
    session_vwap_series,
    sma_gap_pct,
    sma_gap_signed,
)
from candle_patterns import colour_count as _colour_count, colour_min_body as _colour_min_body
from candle_patterns import closes_bucket, colour_call, last_closed_cut, pattern_call, per_candle, setting as pattern_setting, uses_colour, uses_nth, uses_patterns
import nth_candle
import candles as candles_mod
from candles import bucket_start, candle_minutes, last_prices, resample
from gap_mode import Pending, fade_confirmed, judge_exit, judge_pending, uses_gap_mode
from gap_trail import gap_levels, tighten, uses_gap_stop
from tsl import tsl_entry_levels, tsl_settings, tsl_stop, uses_tsl
from models import BotConfig, ReviewLog, TradeLog, trade_ref
import counter_candles
import always_in
import ema_filter
import heikin_ashi
import macd
import index_check
import indicator_lib
import pattern_check
import loss_guard
import setups
import skip_log
import stack_entry
import candle_why
import arm_entry
import triple_exit
import cum_delta
import reverse_exit
import exit_join
import exit_candle
import small_candles
import small_colour
import vwap_stop
import smart_stop
import reentry_wait
import atr_target
import candle_patterns
import colour_exit
import colour_force
import own_exit
import supertrend
import opening_range
import join_trend
import late_entry
import tall_pullback
import extreme_entry
import entry_candle
import handoff_candle
import decel_guard
import slope_exit
import stop_plan
import handoff_chain
import handoff_log
import stop_handoff
import stock_regime
import target_net
import trade_loss
import stock_day_net
import day_target
import live_sma
import turn_entry
import high52
import fresh_entry
import sideways_check
import whipsaw_guard
import room_check
import fibonacci
import level_check
import day_extreme
import colour_pull
import open_lock
import recovery
import fade_unarm
import pivots
import pressure_exit
import trend_log
import trend_trade
import trade_flow
import flow_exit
import order_gate
import breakout
import review
import paper_wallet
import tick_sizes
import tick_store
from tick_sizes import round_price

logger = logging.getLogger("sma.strategy")

IST = ZoneInfo("Asia/Kolkata")


class OrderBusy(Exception):
    pass


class SlCancelFailed(Exception):
    pass


class SlAlreadyFilled(SlCancelFailed):
    """The exchange stop filled while the bot was cancelling it: the stop closed the trade (book Groww's price)."""


class ExitUnknown(SlCancelFailed):
    """Sending a LIVE exit raised: Groww may or may not have taken it, so a new stop is not placed at once."""


class OrderStillWorking(Exception):
    """A cancelled order Groww did not show finished (cancelled, rejected or filled) in time: it may still fill."""


class ExitUnfilled(SlCancelFailed):
    """A LIVE exit that Groww never filled and that was then cancelled: nothing is working on Groww, so the exit
    may be sent again (a square-off does, a step further through the touch)."""


# Exits that must get out whatever it takes: a square-off / panic retries an unfilled limit a step further through
# the touch (SQUARE_OFF_RETRY_PCT) before giving up, instead of leaving the position open.
SQUARE_OFF_REASONS = frozenset({"KILL_SWITCH", "EOD_SQUARE_OFF", "SQUARE_OFF_CUTOFF"})


def _close_label(reason: str) -> str:
    """A close's reason in plain words for the screens (`close_waits`)."""
    reason = (reason or "").upper()
    return {
        "": "",
        "KILL_SWITCH": "Panic",
        "EOD_SQUARE_OFF": "End-of-day square-off",
        "SQUARE_OFF_CUTOFF": "Square-off at the cut-off",
        "OPEN_PROFIT_LOCK": "Open-profit lock",
    }.get(reason, reason.replace("_", " ").capitalize())
SQUARE_OFF_RETRY_PCT = 0.8
# How many stocks a square-off closes at once (each close is a few Groww calls).
SQUARE_OFF_PARALLEL = 4


class ForceRefused(Exception):
    """A manual force-order was refused before a broker request."""


def _intraday_is_shut(message: str) -> bool:
    """Groww has stopped taking intraday orders for the session."""
    text = (message or "").lower()
    return "intraday" in text and (
        "not available" in text or "about to close" in text or "stopped" in text
    )


def _opposite(direction: str) -> str:
    return "SHORT" if direction == "LONG" else "LONG"


def flips_orders(cfg) -> bool:
    """Flip strategy (flip_orders): a buy signal places a sell and a sell signal a buy."""
    return bool(getattr(cfg, "flip_orders", False))


def cross_exits(cfg) -> bool:
    """SMA cross exit (cross_exit, on unless set off): an opposite cross closes the trade.

    Off for the bot's own candle while a different exit candle is set (exit_candle.py):
    that candle's cross closes the trade instead (`_watch_exit_candle`).
    """
    if getattr(cfg, "cross_exit", None) is False:
        return False
    return not exit_candle.active(cfg, candle_minutes(cfg))


# Why a trade opened, saved on TradeLog.entry_reason. A fill from a waiting limit adds
# ":PULLBACK" (tall candle / breakout level) or ":EXTREME_LIMIT" (extreme_entry.py).
# Candle boundaries from 09:15 IST (03:45 UTC on any day): the epoch second of 1970-01-01 09:15 IST.
_TQ_ORIGIN = 9 * 3600 + 15 * 60 - 19_800

ENTRY_REASONS = (
    "SMA_CROSS",
    "MOST_ACTIVE",
    "EXECUTED_VOLUME",
    "GAP_MODE",
    "JOIN_TREND",
    "ALWAYS_IN",
    "ALWAYS_IN_REVERSE",
    "LATE_ENTRY",
    "EARLY_REVERSAL",
    "COUNTER_REENTRY",
    "CANDLE_PATTERN",
    "CANDLE_COLOUR",
    "PRESSURE_FLIP",
    "NTH_CANDLE",
    "BREAKOUT_ARRIVAL",
    "FORCE_ORDER",
    "AUTO_ARM_FORCE",
    "BOT_READY",
    "NEWS",
    "HANDOFF",
    "SMA9_TURN",
    "FAST_MOVE",
    "EXIT_REVERSE",
    "MANUAL_REVERSE",
    "AUTO_REVIEW_REVERSE",
    "TREND_QUALITY",
    "STACK_WIDEN",
    *setups.ENTRY_REASONS,
)


@dataclass
class PullbackOrder:
    """A tall signal candle's entry waiting for the price to pull back (tall_pullback.py)."""

    direction: str  # the signal's side: LONG | SHORT
    limit: float
    cross_price: float  # the signal candle's close
    atr: float
    signal_ts: int  # start of the signal candle
    span_sec: int  # candle length
    candles: int  # closed candles to wait after the signal candle
    # Candle-extreme limit entry (extreme_entry.py); a tall-candle pullback leaves these unset.
    side: str | None = None  # the real order's side when it differs (a flipped stock)
    invalid_at: float | None = None  # dropped once the price breaks beyond this
    sma_side: int = 0  # SMA fast vs slow on the signal candle (+1 above, -1 below)
    cancel_on_cross: bool = False  # dropped once the SMAs turn against the signal
    # Entry-candle colour check (entry_candle.py): the level follows each forming candle's open.
    confirm: bool = False
    confirm_pct: float = 0.0
    note: str = "tall candle"
    why: str = "SMA_CROSS"  # entry reason of the signal that armed it (ENTRY_REASONS)
    # Colour pullback (colour_pull.py): once the wait is over without the price coming back, buy at the market.
    market_after: bool = False


@dataclass
class OpenPosition:
    direction: str  # LONG | SHORT
    qty: int
    entry_price: float
    ma_cross_price: float
    atr_at_entry: float
    sl_trigger: float
    sl_order_id: str
    entry_order_id: str
    entry_time: dt.datetime
    trade_id: int
    mode: str
    # False when entered with use_stop off. sl_trigger is then only the
    # level a stop would have used, and nothing watches it.
    stop_active: bool = True
    # SMA-gap moving stop (PAPER only): sl_trigger trails each closed candle
    # and the position also exits at `target`.
    trailing: bool = False
    target: float | None = None
    # Groww-style trailing stop (tsl.py), PAPER and LIVE: the stop sits
    # tsl_points from entry and moves tsl_step for each tsl_step the price
    # gains past tsl_best, its most favourable LTP since entry.
    tsl_step: float | None = None
    tsl_points: float | None = None
    tsl_best: float | None = None
    # LIVE: monotonic time of the last stop modify sent to Groww.
    tsl_modified_at: float = 0.0
    # Supertrend stop (supertrend.py, stop_type SUPERTREND): the stop follows the line, tighter only;
    # st_stop_bar is the last closed candle read.
    st_stop: bool = False
    # The stop was last moved by the profit safety net (target_net): its fill is booked as target_net.STOP_REASON.
    net_stop: bool = False
    st_stop_bar: int | None = None
    # VWAP + ATR buffer stop (vwap_stop.py, stop_type VWAP): the stop follows VWAP ∓ k × ATR, tighter only;
    # vwap_stop_bar is the last closed candle read.
    vwap_stop: bool = False
    vwap_stop_bar: int | None = None
    # Smart stop (smart_stop.py, stop_type SMART): the stock's own room in ₹ a share (None = not worked out yet,
    # e.g. restored before its candles loaded) and how it was found; the stop follows the best price, tighter only.
    smart: bool = False
    smart_room: float | None = None
    smart_info: dict = field(default_factory=dict)
    # Live re-size (smart_live): the last closed candle the room was worked out on, and when (HH:MM).
    smart_bar: int | None = None
    smart_resized_at: str = ""
    # Bollinger exit: the last closed candle read, and whether a close has
    # been on the trade's side of the middle band (arms the MIDDLE exit).
    bb_bar: int | None = None
    bb_armed: bool = False
    # Counter-candle exit (counter_candles.py): the last closed candle read.
    cc_bar: int | None = None
    # EMA cross exit (ema_filter.py): the last closed candle read.
    ema_bar: int | None = None
    # MACD exit (macd.py): the last closed candle read.
    macd_bar: int | None = None
    # MACD histogram shrinking exit (macd.py): the last closed candle read.
    macd_shrink_bar: int | None = None
    # Cumulative delta divergence exit (cum_delta.py): the last closed candle read.
    cvd_bar: int | None = None
    # Candle-pattern exit (pattern_check.py): the last closed pattern candle read.
    pc_bar: int | None = None
    # Chart-indicator exit (indicator_lib.py): the last closed candle read.
    ind_bar: int | None = None
    # Three-line fast / medium cross exit (triple_exit.py): the last closed candle read.
    tx_bar: int | None = None
    # Time stop (loss_guard.py): the last closed candle read.
    ts_bar: int | None = None
    # The last closed candle each stock's own learned exit was judged on (own_exit.py); memory only.
    ox_bar: int | None = None
    # Setup failed exit / peak guard (whipsaw_guard.py): the last closed candle read, and whether a peak sign armed it.
    fx_bar: int | None = None
    pk_bar: int | None = None
    pk_note: str = ""
    # Last exit candle read by the mixed-candle exit (exit_candle.py), memory only.
    xc_bar: int | None = None
    # Watch smaller candles (small_candles.py): the last closed candle read per size, and what each size says.
    small_bars: dict = field(default_factory=dict)
    small_state: dict = field(default_factory=dict)
    # Smaller-candle colours (small_colour.py): a colour-turn exit waiting for the smaller candles to agree.
    sc_wait: bool = False
    # Supertrend exit (supertrend.py): the last closed candle read.
    st_bar: int | None = None
    # SMA 9 slope exit (slope_exit.py): the last closed candle read and the steepest slope.
    slope_bar: int | None = None
    slope_state: dict = field(default_factory=dict)
    # SMA gap mode exit: last closed candle read, its gap, and armed / peak.
    gap_bar: int | None = None
    gap_prev: float | None = None
    gap_state: dict = field(default_factory=dict)
    # Highest and lowest price seen while the trade is open (every tick's
    # LTP, the entry and the exit). Saved as TradeLog.max_high / max_low.
    high: float | None = None
    low: float | None = None
    # Flip strategy: the order went the other way from the signal (a buy
    # signal sold, a sell signal bought). Signal exits follow the signal.
    flipped: bool = False
    # Recovery hold (recovery.py): the loss per share at the adverse cross, the closed candle
    # it came on (None = not in recovery), and the last candle the recovery rules read.
    recovery_loss: float | None = None
    recovery_bar: int | None = None
    rec_bar: int | None = None
    # Slow SMA exit (recovery.py): the last closed candle read.
    slow_bar: int | None = None
    # Why the trade opened (TradeLog.entry_reason), and the last closed candle the turn-trade colour exit read.
    entry_why: str = ""
    tc_bar: int | None = None
    # LIVE: when the exchange stop was first seen cancelled / rejected while Groww still held the shares.
    stop_dead_at: dt.datetime | None = None
    # LIVE: the bot cancelled the exchange stop to send its own exit (`pending_exit`, the exit's reason). When Groww
    # then reports that stop cancelled, it is the bot's own cancel, not a dead stop: the exit is sent again.
    pending_exit: str = ""
    # LIVE: when the shares were left with no exchange stop (an exit failed after its stop was cancelled and the
    # stop could not be placed again). While set, the watcher keeps trying to protect or close the position.
    naked_since: dt.datetime | None = None
    # True once the bot itself took this position's exchange stop away (a verified cancel for an exit, or Groww
    # reported it dead): only then may `_reprotect` place a new one. A position restored without its stop id may
    # still have a stop working on Groww, and a second one could sell twice.
    stop_cancelled: bool = False
    naked_alerted: bool = False
    outside_alerted: bool = False  # LIVE: told once that the shares were traded outside the bot (`_outside_trade`)
    doubled_alerted: bool = False  # LIVE: told that its stop filled too and opened the other side (`_stop_doubled`)
    # LIVE: shares of this trade a part-filled exit already closed, and what they sold / bought back for (qty × price).
    # `qty` is what Groww still holds; the trade is booked on all of them when the rest closes.
    part_qty: int = 0
    part_value: float = 0.0
    protect_at: float = 0.0  # time.monotonic() of the last try
    flat_check_at: float = 0.0  # time.monotonic() of the last "is Groww flat?" read for an unanswered stop status
    # LIVE: since when the price has been past the stop's limit with the stop not filled (`_stop_slipped`).
    slip_since: dt.datetime | None = None
    slip_alerted: bool = False
    # Staged stop plan (stop_plan.py): R per share (None = no plan for this trade), the stage reached,
    # and the Supertrend line of the last closed candle read in stage 2.
    plan_r: float | None = None
    plan_stage: int = 0
    plan_bar: int | None = None
    plan_line: float | None = None
    # Exits set to AND (exit_join.py): which grouped exits have fired and when (memory only).
    exit_votes: dict = field(default_factory=dict)

    @property
    def signal_direction(self) -> str:
        """The side the signal asked for. Crosses, gap fade and Bollinger exits judge this."""
        return _opposite(self.direction) if self.flipped else self.direction

    def note_price(self, price: float) -> None:
        if price <= 0:
            return
        self.high = price if self.high is None else max(self.high, price)
        self.low = price if self.low is None else min(self.low, price)


def _plan_r_restored(own, at_entry: dict, stop_active: bool, trailing: bool, tsl_step, entry: float, atr, direction: str) -> float | None:
    """R of a restored trade on the staged stop plan: the ATR stop it was opened with (ATR x multiplier)."""
    if own is None or not stop_active or trailing or tsl_step or not stop_plan.on(own) or supertrend.stop_on(own) or vwap_stop.stop_on(own) or smart_stop.stop_on(own):
        return None
    try:
        mult = float(at_entry.get("atr_multiplier") or getattr(own, "atr_multiplier", 0) or 0)
        return stop_plan.risk(entry, entry - mult * float(atr or 0)) if mult > 0 else None
    except (TypeError, ValueError):
        return None


def _ist_now() -> dt.datetime:
    return dt.datetime.now(IST)


def _parse_hhmm(value: str) -> dt.time:
    hh, mm = (value or "15:15").split(":")
    return dt.time(int(hh), int(mm))


# Stocks on one bot's Trade list (and in one backtest). 50 since the owner asked (Dec 2026); the shared Groww
# account carries it because the per-second price call now covers every bot's stocks (groww_client._LTP_CALLS_MAX)
# and each stock's minute download has its own spread (groww_client._refresh_every).
MAX_TRADE_SYMBOLS = 50

# The settings that decide a trade. Each trade keeps a copy of them from its
# entry (TradeLog.strategy), and each replay run keeps one for the whole run.
SNAPSHOT_FIELDS = (
    "max_trades_per_stock", "reentry_wait_candles",
    "qty", "sma_fast", "sma_medium", "sma_slow", "atr_period", "atr_multiplier", "use_stop",
    "stop_type", "gap_sl_mult", "gap_tp_mult", "gap_min_pct",
    "tsl_sl_points", "tsl_trail_points", "tsl_target_points",
    "tsl_mode", "tsl_sl_pct", "tsl_trail_pct", "tsl_target_pct",
    "tsl_sl_atr", "tsl_trail_atr", "tsl_target_atr", "vwap_stop_atr", "atr_target_mult",
    "smart_pct", "smart_days", "smart_min_pct", "smart_max_pct", "smart_follow", "smart_live",
    "use_adx_filter", "adx_threshold", "use_vwap", "use_volume", "volume_min_ratio",
    "use_density", "density_min_pct", "use_rsi", "rsi_long_min", "rsi_long_max",
    "rsi_short_min", "rsi_short_max", "use_bollinger", "bb_period", "bb_std", "bb_min_width_pct",
    "bb_exit", "use_gap_long", "gap_long_min", "gap_long_max", "use_gap_short", "gap_short_min",
    "gap_short_max", "use_gap_mode", "gap_entry_long", "gap_exit_long", "gap_entry_short",
    "gap_exit_short", "gap_giveback_pct", "gap_entry_delay_min", "gap_entry_window_min",
    "gap_fade_confirm_sma", "gap_fade_min_candles", "gap_fade_intrabar", "gap_fade_minute",
    "use_candle_dir", "candle_dir_count", "candle_dir_rule", "flip_orders", "cross_exit", "late_entry_min", "join_trend", "join_after_min", "always_in", "always_in_reverse",
    "counter_exit_count", "counter_entry", "counter_rule", "counter_need_fast", "counter_min_body",
    "counter_reenter", "counter_reenter_max",
    "use_ema", "ema_exit", "ema_fast", "ema_slow",
    "use_macd", "macd_exit", "macd_fast", "macd_slow", "macd_signal", "use_macd_grow", "macd_grow_candles", "macd_shrink_exit", "macd_shrink_candles", "ha_colours", "ha_scope",
    "pc_entry", "pc_exit", "pc_minutes", "pc_set", "pc_within", "triple_exit", "use_index", "index_rule", "ind_entry", "ind_exit",
    "use_cvd", "cvd_lookback", "cvd_div_exit", "cvd_div_lookback",
    "reverse_on_exit", "reverse_colour_exit", "reverse_settings",
    "exit_join", "exit_group", "exit_need", "exit_within",
    "use_supertrend", "st_exit", "st_period", "st_mult", "use_level", "level_line", "use_fresh", "fresh_rvol", "use_sideways", "sideways_candles", "sideways_eff", "sideways_atr", "use_room", "room_min_atr", "room_min_rr", "room_levels", "room_swing_candles", "room_wait_min",
    "use_fib", "fib_zone_from", "fib_zone_to", "fib_lookback", "fib_min_swing_pct", "fib_pull", "fib_pull_level", "fib_pull_candles",
    "fib_target", "fib_target_ext",
    "use_high52", "high52_side", "high52_pct",
    "use_or_volume", "use_or_vwap", "use_or_spread", "use_or_break", "or_volume_ratio", "or_spread_pct",
    "tall_pullback", "tall_atr_mult", "tall_expiry_candles",
    "extreme_entry", "extreme_anchor", "extreme_invalid_pct", "extreme_expiry_candles", "extreme_cancel_on_cross",
    "entry_candle_confirm", "entry_candle_pct", "entry_candle_max", "handoff_candle",
    "slope_exit", "slope_lookback", "slope_bend_pct", "slope_turn", "slope_turn_pct",
    "vturn_exit", "vturn_move_pct", "vturn_turn_pct", "vturn_within", "vturn_handoff", "handoff_now", "pivot_target",
    "pressure_exit", "pressure_exit_pct", "pressure_exit_any", "pressure_exit_all", "pressure_over_counter", "pressure_exit_flow", "pressure_exit_flow_window",
    "pressure_entry", "pressure_entry_pct",
    "pressure_flip", "pressure_flip_pct", "pressure_flip_flow",
    "flow_exit", "flow_exit_pct", "flow_exit_window", "flow_exit_loss", "flow_exit_streak", "flow_exit_book", "flow_exit_mode",
    "og_entry_exec", "og_entry_exec_pct", "og_entry_wait", "og_entry_wait_pct", "og_entry_wait_missing_pass",
    "og_exit_exec", "og_exit_exec_pct", "og_exit_wait", "og_exit_wait_pct",
    "flow_entry", "flow_entry_pct", "flow_entry_window",
    "flow_trigger", "flow_trigger_pct", "flow_trigger_window", "flow_trigger_book",
    "stop_handoff", "stop_handoff_loss",
    "stop_plan", "plan_be_r", "plan_trail_r",
    "decel_exit", "decel_lookback", "decel_arm_atr", "decel_drop_pct", "decel_min_atr", "decel_candles",
    "decel_confirm", "decel_pierce_atr", "decel_peak_from",
    "turn_alert", "turn_entry", "uturn_on", "uturn_run", "uturn_min_pct", "turn_toward_cross", "turn_exit_candle", "turn_colour_exit",
    "turn_gap_on", "turn_gap_long_min", "turn_gap_long_max", "turn_gap_short_min", "turn_gap_short_max",
    "day_target", "day_target_min_pct", "day_target_early_pct", "day_target_skip_min",
    "target_net", "target_net_keep", "target_net_keep2", "target_net_at2",
    "target_net_start", "target_net_start_pct", "target_net_start_rs", "target_net_start_atr",
    "trade_loss_rs",
    "stock_day_net", "stock_day_net_start", "stock_day_net_keep", "stock_day_net_start2", "stock_day_net_keep2",
    "stock_day_loss",
    "live_sma_check", "live_sma_min_gap",
    "day_extreme_guard", "day_extreme_pct", "day_extreme_pull_pct", "day_extreme_candles",
    "slow_sma_exit", "recovery_hold", "recovery_tolerance_pct", "recovery_emergency_mult",
    "recovery_atr_mult", "recovery_max_candles", "recovery_handoff", "recovery_sma_target",
    "open_lock", "open_lock_start", "open_lock_keep", "open_lock_start2", "open_lock_keep2",
    "breakout_handoff", "breakout_atr_mult", "breakout_gap_pct", "breakout_volume_mult", "breakout_rule", "breakout_cut",
    "breakout_trend_checks", "breakout_trend_need", "breakout_when", "breakout_min_profit_pct",
    "breakout_min_profit_rs", "chop_losses", "fade_unarm", "fade_unarm_rule", "fade_unarm_min",
    "tq_entry", "tq_entry_score", "tq_entry_phase", "tq_only", "tq_exit", "tq_exit_score", "tq_exit_phase", "tq_all", "tq_skip_doji", "tq_doji_pct", "stack_entry", "stack_widen", "stack_third", "stack_min_gap", "stack_only", "stack_fresh", "stack_fresh_candles", "stack_pairs", "arm_entry", "arm_entry_wait_min",
    "setup_entry", "setup_only", "setup_side", "setup_trend", "setup_vol_mult", "setup_orb_minutes", "setup_break_candles", "setup_squeeze_candles",
    "time_stop_candles", "time_stop_atr", "loss_streak_max", "loss_streak_pause_min",
    "own_exit", "own_exit_replace", "own_exit_profile",
    "use_stretch", "stretch_line", "stretch_max_atr", "fail_exit", "fail_level", "fail_candles", "fail_buffer_atr",
    "peak_guard", "peak_min_atr", "peak_climax_atr", "peak_stretch_atr", "peak_keep",
    "entry_mode", "pattern_tf", "pattern_trend", "pattern_set", "pattern_min_edge", "colour_count", "colour_min_body", "colour_body_unit", "colour_body_by_tf", "colour_body_atr", "colour_body_seq", "colour_inside_minutes", "colour_inside_body", "colour_exit_on", "colour_exit_count", "colour_exit_body", "colour_exit_inside", "colour_force", "colour_pull", "colour_pull_candles", "colour_pull_market", "candle_minutes",
    "nth_candle_no", "nth_candle_minutes", "nth_min_body_pct", "nth_min_rvol", "nth_side_rule", "nth_majority_by", "nth_skip_checks", "nth_dir_rule",
    "exit_candle_minutes",
    "small_exit_minutes", "small_exit_cross", "small_exit_slope", "small_exit_counter", "small_exit_loss_pct", "small_exit_agree",
    "small_exit_when", "small_exit_giveback", "small_exit_upper", "small_exit_upper_must",
    "sc_minutes", "sc_count", "sc_join", "sc_need", "sc_entry", "sc_confirm",
    "slope_minutes",
    "review_on", "review_gap_pct", "review_cooldown_min",
    "review_check_minutes", "review_check_mode", "review_default_answer",
    "review_conditions", "review_join", "review_slope_candles", "review_slope_flat", "review_steep_pct",
    "max_daily_loss", "entry_cutoff_time", "square_off_time",
)


# The settings one stock may set for itself. The rest of SNAPSHOT_FIELDS
# (daily loss, entry cut-off, square-off) and the mode, trade cap and Trade
# list are for the whole account and always come from the shared row.
STOCK_FIELDS = tuple(
    name for name in SNAPSHOT_FIELDS
    if name not in ("max_daily_loss", "entry_cutoff_time", "square_off_time", "loss_streak_max", "loss_streak_pause_min")
    and not name.startswith("open_lock")  # the open-profit lock is for the whole bot
)


def stock_settings(cfg) -> dict[str, dict]:
    """Every stock's own overrides, {SYMBOL: {field: value}}. Never raises."""
    raw = getattr(cfg, "stock_settings", None)
    if isinstance(raw, str):
        # Saved JSON text: read once per text (a pass asks for it for every stock, many times). Copies go out.
        return {symbol: _fields_copy(fields) for symbol, fields in _stock_settings_of(raw).items()}
    return _read_stock_settings(raw)


def _fields_copy(fields: dict) -> dict:
    """A copy of one stock's parsed fields that shares nothing with the cache: a list or dict value (an imported
    setting can be one) is copied too, so a caller changing it in place never changes what the next call reads."""
    return {k: (copy.deepcopy(v) if isinstance(v, (list, dict)) else v) for k, v in fields.items()}


@functools.lru_cache(maxsize=64)
def _stock_settings_of(raw: str) -> dict[str, dict]:
    """stock_settings of one saved JSON text. Shared between callers, so never changed: they get copies."""
    return _read_stock_settings(raw)


def _read_stock_settings(raw) -> dict[str, dict]:
    if isinstance(raw, dict):
        data = raw
    else:
        try:
            data = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict] = {}
    for symbol, fields in data.items():
        if not isinstance(fields, dict):
            continue
        kept = {k: v for k, v in fields.items() if k in STOCK_FIELDS and v is not None}
        if kept:
            out[str(symbol).upper()] = kept
    return out


def stock_overrides(cfg, symbol: str) -> dict:
    raw = getattr(cfg, "stock_settings", None)
    name = (symbol or "").upper()
    if isinstance(raw, str):
        return _fields_copy(_stock_settings_of(raw).get(name, {}))  # a copy: the parsed text is shared
    return _read_stock_settings(raw).get(name, {})


def settings_for(cfg, symbol: str):
    """`cfg` with this stock's own settings on top, for any config-like object
    (a BotConfig or a replay run's snapshot). The input is not changed.
    """
    if cfg is None:
        return None
    if isinstance(cfg, BotConfig):
        return _cfg_for(cfg, symbol)
    own = stock_overrides(cfg, symbol)
    if not own:
        return cfg
    base = {name: getattr(cfg, name) for name in dir(cfg) if not name.startswith("_") and not callable(getattr(cfg, name, None))}
    return SimpleNamespace(**{**base, **own})


def settings_snapshot(cfg: BotConfig) -> dict:
    return {name: getattr(cfg, name, None) for name in SNAPSHOT_FIELDS}


# Most trades the blotter loads for one book. /api/trades stays at the newest
# 200 across all books, because the page polls it every few seconds.
BOOK_LIMIT = 20000
BOOKS = ("PAPER", "LIVE", "REPLAY", "RESEARCH", "MCX")


def bot_rows(bot: int):
    """Rows of one SMA bot. Rows from before the bots existed (NULL) are bot 1's."""
    if int(bot) == 1:
        return or_(TradeLog.bot == 1, TradeLog.bot.is_(None))
    return TradeLog.bot == int(bot)


def _mode_filter(mode: str):
    """Rows of one book. Old rows with no mode belong to the practice book."""
    if mode == "PAPER":
        return or_(TradeLog.mode == "PAPER", TradeLog.mode.is_(None))
    return TradeLog.mode == mode


def pack_strategies(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Send each distinct strategy once and point rows at it.

    Thousands of trades usually share a handful of settings; repeating the
    full snapshot on every row would make the response many times larger.
    """
    strategies: list[dict] = []
    # book() hands rows with the same stored settings the same dict, so the
    # object identity is enough to spot a repeat.
    seen: dict[int, int] = {}
    packed: list[dict] = []
    for row in rows:
        item = dict(row)
        settings = item.pop("strategy", None)
        ref = None
        if settings:
            ref = seen.get(id(settings))
            if ref is None:
                ref = seen[id(settings)] = len(strategies)
                strategies.append(settings)
        item["strategy_ref"] = ref
        packed.append(item)
    return packed, strategies


def _strategy_of(row: TradeLog, parsed: dict[str, dict | None] | None = None) -> dict | None:
    raw = getattr(row, "strategy", None)
    if not raw:
        return None
    if parsed is not None and raw in parsed:
        return parsed[raw]
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        value = None
    value = value if isinstance(value, dict) else None
    if parsed is not None:
        parsed[raw] = value
    return value


# NSE trading symbols are letters and digits plus "&", "-" and "_" (M&M,
# GVT&D, BAJAJ-AUTO). A plain isalnum() check refused every name with "&".
_NSE_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&_-]{0,19}")


def is_nse_symbol(name: str | None) -> bool:
    """True for an upper-case NSE trading symbol such as TCS, M&M or BAJAJ-AUTO."""
    return bool(name) and _NSE_SYMBOL.fullmatch(name) is not None


def trade_names(cfg: BotConfig) -> list[str]:
    """Stocks the bot may order. The chart symbol is not implied."""
    raw = getattr(cfg, "trade_symbols", None) or ""
    names: list[str] = []
    for part in str(raw).upper().replace(" ", "").split(","):
        if is_nse_symbol(part) and part not in names:
            names.append(part)
    return names[:MAX_TRADE_SYMBOLS]


def trade_sources(cfg: BotConfig) -> dict[str, str]:
    """Where each armed stock came from: {SYMBOL: source string}. Safe on bad JSON."""
    raw = getattr(cfg, "trade_sources", None) or "{}"
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in data.items():
        name = str(key).upper().strip()
        text = str(value).strip()[:40]
        if is_nse_symbol(name) and text:
            out[name] = text
    return out


def apply_trade_sources(cfg: BotConfig, updates: dict[str, str | None], current_names: list[str]) -> str:
    """Return the new `trade_sources` JSON after applying the updates and dropping
    symbols that are not on `current_names`. `updates[symbol]` set to None removes it."""
    sources = trade_sources(cfg)
    for symbol, source in updates.items():
        sym = (symbol or "").upper().strip()
        if source is None:
            sources.pop(sym, None)
            continue
        text = str(source).strip()[:40]
        if sym and text:
            sources[sym] = text
    kept = {s: sources[s] for s in sources if s in current_names}
    return json.dumps(kept, separators=(",", ":"), sort_keys=True)


def _or_default(value, default: float) -> float:
    """A saved number, or `default` only when none is saved (0 is a real value: `x or default` lost it)."""
    return float(default if value is None else value)


# Every BotConfig column, in table order. A stock's own copy of the settings is made many times a pass.
_CFG_COLUMNS: tuple[str, ...] = tuple(col.name for col in BotConfig.__table__.columns)
_CFG_COLUMN_SET = frozenset(_CFG_COLUMNS)
_cfg_column_values = operator.itemgetter(*_CFG_COLUMNS)


def config_values(cfg) -> dict:
    """Every BotConfig column of `cfg`, {name: value}, as getattr reads it."""
    if type(cfg) is BotConfig:
        try:
            # A loaded or built row holds every column in its instance dict, which is what getattr reads.
            return dict(zip(_CFG_COLUMNS, _cfg_column_values(cfg.__dict__)))
        except KeyError:
            pass  # a column not held there (expired, never set): getattr loads it or answers as before
    # Anything else (a subclass, a proxy, a view): getattr, exactly as before.
    return {name: getattr(cfg, name) for name in _CFG_COLUMNS}


def config_from(data: dict) -> BotConfig:
    """BotConfig(**data) without the constructor's ~275 instrumented sets: they cost about 0.3 ms a copy, and a
    replay pass made dozens of copies (each stock's own settings), which slowed replays down.

    The values go straight into the new object's dict, and its state is left as the constructor leaves it (each
    field set from nothing, the object modified), so it is the same transient BotConfig: reading or setting a
    field, isinstance, attribute history and a later session.add behave as before.
    """
    if not _CFG_COLUMN_SET.issuperset(data):
        return BotConfig(**data)  # a name that is not a column: the constructor's own check and error
    mapper = BotConfig.__mapper__
    mapper._check_configure()  # what the constructor's init event does first
    out = mapper.class_manager.new_instance()
    out.__dict__.update(data)
    state = out._sa_instance_state
    state.committed_state.update(dict.fromkeys(data, NO_VALUE))
    state.modified = True
    return out


# One whole settings row by id. Built once: building this ~275-column SELECT costs about as much as running it.
_CONFIG_ROW = select(BotConfig.__table__).where(BotConfig.__table__.c.id == bindparam("config_id"))


def config_row(config_id: int) -> dict:
    """A settings row as saved right now, {column: value} (the values the ORM would load), read with one plain
    SELECT: no ORM object is loaded and detached, which took over half the time of a replay's per-tick read."""
    with session_factory()() as db:
        row = db.execute(_CONFIG_ROW, {"config_id": config_id}).mappings().first()
    if row is None:
        raise RuntimeError("BotConfig missing — init_db() was not called")
    return dict(row)


def _cfg_for(cfg: BotConfig, symbol: str) -> BotConfig:
    """This stock's settings: the shared row with the stock's own overrides on top."""
    data = config_values(cfg)
    data["symbol"] = symbol
    data.update(stock_overrides(cfg, symbol))
    return config_from(data)


def _entry_block(
    frame: pd.DataFrame,
    direction: str,
    cfg: BotConfig,
    price: float | None = None,
    only: str | None = None,
    skip: tuple[str, ...] = (),
) -> str | None:
    """Checked entry filters only. An unchecked box is not read. `skip` names checks not read this time (the
    Fibonacci zone while a Fibonacci pullback order waits: that order enters on a level of its own).

    `only` ("vwap", "volume", "density", "rsi", "bollinger", "gap" or "candle_dir") reads that one filter, so a
    message can say which of several checked filters agrees and which does not.
    """

    def on(name: str) -> bool:
        return bool(getattr(cfg, f"use_{name}", False)) and (only is None or only == name) and name not in skip

    reason = _base_entry_reason(frame, direction, cfg, on, only, price)
    if on("ema"):
        ema = ema_filter.entry_reason(frame, direction, cfg)
        if ema:
            reason = f"{reason}; {ema}" if reason else ema
    if on("macd"):
        m = macd.entry_reason(frame, direction, cfg)
        if m:
            reason = f"{reason}; {m}" if reason else m
    if on("macd_grow"):
        mg = macd.grow_reason(frame, direction, cfg)
        if mg:
            reason = f"{reason}; {mg}" if reason else mg
    if on("cvd"):
        cv = cum_delta.entry_reason(frame, direction, cfg)
        if cv:
            reason = f"{reason}; {cv}" if reason else cv
    if on("supertrend"):
        st = supertrend.entry_reason(frame, direction, cfg)
        if st:
            reason = f"{reason}; {st}" if reason else st
    if on("level"):
        lvl = level_check.entry_reason(frame, direction, cfg)
        if lvl:
            reason = f"{reason}; {lvl}" if reason else lvl
    if on("fresh"):
        fr = fresh_entry.entry_reason(frame, direction, cfg)
        if fr:
            reason = f"{reason}; {fr}" if reason else fr
    if on("sideways"):
        sw = sideways_check.entry_reason(frame, direction, cfg)
        if sw:
            reason = f"{reason}; {sw}" if reason else sw
    if on("stretch"):
        sr = whipsaw_guard.stretch_reason(frame, direction, cfg)
        if sr:
            reason = f"{reason}; {sr}" if reason else sr
    if on("room"):
        rm = room_check.entry_reason(frame, direction, cfg)
        if rm:
            reason = f"{reason}; {rm}" if reason else rm
    if on("fib"):
        fb = fibonacci.entry_reason(frame, direction, cfg)
        if fb:
            reason = f"{reason}; {fb}" if reason else fb
    if on("high52"):
        h52 = high52.entry_reason(frame, direction, cfg)
        if h52:
            reason = f"{reason}; {h52}" if reason else h52
    if any(on(name) for name in opening_range.CHECKS):
        opening = opening_range.entry_reason(frame, direction, cfg, only=only)
        if opening:
            reason = f"{reason}; {opening}" if reason else opening
    return reason


def _base_entry_reason(frame, direction, cfg, on, only, price):
    if on("candle_dir"):
        # Heikin Ashi colours (heikin_ashi.py): the candle direction check reads the smoothed colours.
        frame = heikin_ashi.view(frame, cfg, "entry")
    return entry_filter_reason(
        frame,
        direction,
        use_vwap=on("vwap"),
        use_volume=on("volume"),
        use_density=on("density"),
        use_rsi=on("rsi"),
        volume_min_ratio=float(getattr(cfg, "volume_min_ratio", 1.0) or 1.0),
        density_min_pct=float(getattr(cfg, "density_min_pct", 50.0) or 50.0),
        rsi_long_min=float(_or_default(getattr(cfg, "rsi_long_min", None), 40.0)),
        rsi_long_max=float(_or_default(getattr(cfg, "rsi_long_max", None), 70.0)),
        rsi_short_min=float(_or_default(getattr(cfg, "rsi_short_min", None), 30.0)),
        rsi_short_max=float(_or_default(getattr(cfg, "rsi_short_max", None), 60.0)),
        use_bollinger=on("bollinger"),
        bb_period=int(getattr(cfg, "bb_period", 20) or 20),
        bb_std=float(getattr(cfg, "bb_std", 2.0) or 2.0),
        bb_min_width_pct=_bb_min_width(cfg),
        use_gap_long=bool(getattr(cfg, "use_gap_long", False)) and only in (None, "gap"),
        use_gap_short=bool(getattr(cfg, "use_gap_short", False)) and only in (None, "gap"),
        gap_long_min=_gap_setting(cfg, "gap_long_min"),
        gap_long_max=_gap_setting(cfg, "gap_long_max"),
        gap_short_min=_gap_setting(cfg, "gap_short_min"),
        gap_short_max=_gap_setting(cfg, "gap_short_max"),
        use_candle_dir=on("candle_dir"),
        candle_dir_count=_candle_dir_count(cfg),
        candle_dir_rule=_candle_dir_rule(cfg),
        price=price,
    )


def _candle_dir_count(cfg) -> int:
    value = getattr(cfg, "candle_dir_count", None)
    return 2 if value is None else max(1, int(value))


def _candle_dir_rule(cfg) -> str:
    rule = (getattr(cfg, "candle_dir_rule", None) or "CLOSES").upper()
    return rule if rule in ("CLOSES", "COLOUR", "BOTH") else "CLOSES"


_GAP_DEFAULTS = {"gap_long_min": 0.02, "gap_long_max": 0.5, "gap_short_min": -0.5, "gap_short_max": -0.02}


def _gap_setting(cfg, key: str) -> float:
    """A gap range end; 0 and negative numbers are real settings."""
    value = getattr(cfg, key, None)
    return _GAP_DEFAULTS[key] if value is None else float(value)


def _uses_check(cfg, name: str, direction: str) -> bool:
    """Whether a named entry check is ticked for this side."""
    if name == "gap":
        key = "use_gap_long" if direction == "LONG" else "use_gap_short"
        return bool(getattr(cfg, key, False))
    return bool(getattr(cfg, f"use_{name}", False))


def _bb_min_width(cfg) -> float:
    """The squeeze threshold; 0 is a real setting (squeeze check off)."""
    value = getattr(cfg, "bb_min_width_pct", None)
    return 0.15 if value is None else float(value)


def _short_block_label(reason: str) -> str:
    """A few words for the chart marker, e.g. "RSI 72.3" or "VWAP"."""
    parts = []
    for part in (reason or "").split("; "):
        low = part.lower()
        if low.startswith("vwap"):
            parts.append("VWAP")
        elif low.startswith("rsi"):
            words = part.split()
            parts.append(f"RSI {words[1]}" if len(words) > 1 and words[1][0].isdigit() else "RSI")
        elif low.startswith("volume"):
            parts.append("Vol")
        elif low.startswith("density"):
            parts.append("Density")
        elif low.startswith("bollinger squeeze"):
            parts.append("BB squeeze")
        elif low.startswith("bollinger"):
            parts.append("BB")
        elif low.startswith("sma gap"):
            words = part.split()
            parts.append(f"Gap {words[2]}" if len(words) > 2 and words[2][:1] in "+-" else "Gap")
        elif low.startswith("smaller candles"):
            parts.append("Small candles")
        elif low.startswith("candle direction"):
            parts.append("Candles")
        elif low.startswith("ema"):
            parts.append("EMA")
        elif low.startswith("macd"):
            parts.append("MACD")
        elif low.startswith("cumulative delta"):
            parts.append("CVD")
        elif low.startswith("supertrend"):
            parts.append("ST")
        elif low.startswith("opening"):
            parts.append("Open range")
        elif low.startswith("price level"):
            parts.append("Level")
        elif low.startswith("fresh trend"):
            parts.append("Fresh")
        elif low.startswith("sideways"):
            parts.append("Sideways")
        elif low.startswith("room"):
            parts.append("Room")
        elif low.startswith("stretch"):
            parts.append("Stretch")
        elif low.startswith("fibonacci"):
            parts.append("Fib")
        elif low.startswith("adx"):
            parts.append(part.split(" is")[0])
        elif part:
            parts.append(part[:16])
    return " · ".join(parts)


def filter_blocks(frame: pd.DataFrame, cfg) -> list[dict]:
    """SMA crosses on closed candles that the entry filters would refuse.

    Each cross is judged exactly as the bot judges one: the frame up to the
    candle after the cross (which plays the forming bar), through
    `_entry_block`, plus the ADX gate. Only refused crosses are returned,
    oldest first, with the full reason and a short label for the chart.
    """
    if cfg is None or frame is None or len(frame) < 3 or not {"sma_9", "sma_21", "ts"}.issubset(frame.columns):
        return []
    use_adx = bool(getattr(cfg, "use_adx_filter", False))
    if not (use_adx or any(bool(getattr(cfg, k, False)) for k in (
        "use_vwap", "use_volume", "use_density", "use_rsi", "use_bollinger", "use_gap_long", "use_gap_short",
        "use_candle_dir", "use_room", "use_fib",
    ))):
        return []
    fast = frame["sma_9"].to_numpy(dtype=float)
    slow = frame["sma_21"].to_numpy(dtype=float)
    out: list[dict] = []
    for i in range(1, len(frame) - 1):
        a0, b0, a1, b1 = fast[i - 1], slow[i - 1], fast[i], slow[i]
        if any(pd.isna(v) for v in (a0, b0, a1, b1)):
            continue
        if a0 <= b0 and a1 > b1:
            direction = "LONG"
        elif a0 >= b0 and a1 < b1:
            direction = "SHORT"
        else:
            continue
        window = frame.iloc[: i + 2]
        reasons = []
        block = _entry_block(window, direction, cfg)
        if block:
            reasons.append(block)
        if use_adx:
            adx = _finite(frame.iloc[i].get("adx_14"))
            need = float(getattr(cfg, "adx_threshold", 20) or 20)
            if adx is None or adx < need:
                reasons.append(f"ADX {adx:.1f} is below {need:g}" if adx is not None else "ADX is not ready")
        if reasons:
            reason = "; ".join(reasons)
            out.append(
                {
                    "time": int(frame.iloc[i]["ts"]),
                    "direction": direction,
                    "reason": reason,
                    "label": _short_block_label(reason),
                }
            )
    return out


_CHECK_NAMES = (
    ("vwap", "VWAP"), ("volume", "Volume"), ("density", "Density"), ("rsi", "RSI"), ("bollinger", "Bollinger"),
    ("gap", "SMA gap"), ("candle_dir", "Candle direction"), ("ema", "EMA"), ("macd", "MACD"), ("macd_grow", "MACD histogram"), ("cvd", "Cumulative delta"), ("supertrend", "Supertrend"), ("level", "Price level"), ("fresh", "Fresh trend"), ("sideways", "Sideways"), ("room", "Room"), ("fib", "Fibonacci"),
    ("high52", "52w high"), ("stretch", "Don't chase"),
    ("or_volume", "Opening volume"), ("or_vwap", "Opening VWAP"), ("or_spread", "Opening SMA spread"), ("or_break", "Opening break"),
)


def _check_passed(name: str, frame: pd.DataFrame, direction: str, cfg) -> str:
    """The reading behind a filter that agrees, e.g. "RSI 55.2 (40–70)"."""
    try:
        closed = frame.iloc[:-1]
        bar = closed.iloc[-1]
        if name == "vwap":
            vwap = _session_vwap(closed)
            side = "above" if direction == "LONG" else "below"
            return f"VWAP: {float(bar['close']):.2f} {side} {vwap:.2f}"
        if name == "rsi":
            rsi = float(rsi_wilder(closed["close"], 14).iloc[-1])
            if direction == "LONG":
                lo, hi = _or_default(getattr(cfg, "rsi_long_min", None), 40.0), _or_default(getattr(cfg, "rsi_long_max", None), 70.0)
            else:
                lo, hi = _or_default(getattr(cfg, "rsi_short_min", None), 30.0), _or_default(getattr(cfg, "rsi_short_max", None), 60.0)
            return f"RSI {rsi:.1f} (inside {float(lo):.0f}–{float(hi):.0f})"
        if name == "volume":
            current, average, _got = minute_volume_stats(closed, 20)
            ratio = float(getattr(cfg, "volume_min_ratio", 1.0) or 1.0)
            return f"Volume {current:.0f} ≥ {ratio:g}× avg {average:.0f}"
        if name == "bollinger":
            period = int(getattr(cfg, "bb_period", 20) or 20)
            _mid, upper, lower = bollinger(closed["close"], period, float(getattr(cfg, "bb_std", 2.0) or 2.0))
            u, lo = float(upper.iloc[-1]), float(lower.iloc[-1])
            mid = (u + lo) / 2
            width = (u - lo) / mid * 100 if mid else 0.0
            return f"Bollinger: {float(bar['close']):.2f} inside {lo:.2f}–{u:.2f} (bands {width:.2f}% wide)"
        if name == "gap":
            gap = sma_gap_signed(bar.get("sma_9"), bar.get("sma_21"))
            side = "buy" if direction == "LONG" else "sell"
            lo = _gap_setting(cfg, f"gap_{'long' if direction == 'LONG' else 'short'}_min")
            hi = _gap_setting(cfg, f"gap_{'long' if direction == 'LONG' else 'short'}_max")
            return f"SMA gap {gap:+.3f}% (inside the {side} range {lo:g}% to {hi:g}%)"
        if name == "candle_dir":
            n = _candle_dir_count(cfg)
            rule = _candle_dir_rule(cfg)
            word = "rising" if direction == "LONG" else "falling"
            what = {"CLOSES": f"closes {word}", "COLOUR": "green" if direction == "LONG" else "red",
                    "BOTH": f"closes {word}, {'green' if direction == 'LONG' else 'red'}"}[rule]
            closes = " → ".join(f"{float(c):.2f}" for c in closed["close"].iloc[-(n + 1):])
            return f"Candle direction: last {n} {what} ({closes})"
        if name == "ema":
            return ema_filter.passed_text(frame, direction, cfg)
        if name == "macd":
            return macd.passed_text(frame, direction, cfg)
        if name == "macd_grow":
            return macd.grow_passed_text(frame, direction, cfg)
        if name == "cvd":
            return cum_delta.passed_text(frame, direction, cfg)
        if name == "supertrend":
            return supertrend.passed_text(frame, direction, cfg)
        if name == "level":
            return level_check.passed_text(frame, direction, cfg)
        if name == "fresh":
            return fresh_entry.passed_text(frame, direction, cfg)
        if name == "sideways":
            return sideways_check.passed_text(frame, direction, cfg)
        if name == "room":
            return room_check.passed_text(frame, direction, cfg)
        if name == "stretch":
            return whipsaw_guard.stretch_passed(frame, direction, cfg)
        if name == "fib":
            return fibonacci.passed_text(frame, direction, cfg)
        if name == "high52":
            return high52.passed_text(frame, direction, cfg)
        if name in opening_range.CHECKS:
            return opening_range.passed_text(frame, direction, cfg, name)
        if name == "density":
            span = float(bar["high"]) - float(bar["low"])
            body = abs(float(bar["close"]) - float(bar["open"]))
            density = 0.0 if span <= 0 else body / span * 100
            return f"Density {density:.0f}%"
    except Exception:  # noqa: BLE001
        pass
    return dict(_CHECK_NAMES).get(name, name)


def entry_checks(frame: pd.DataFrame, direction: str, cfg) -> list[str]:
    """Each checked entry filter on the last closed candle, read as the bot reads it.

    One line per checked filter: "✅ …" when it lets an entry through, "❌ …"
    with the reason when it would refuse. Unchecked filters are left out.
    Only text for alerts; the order decision stays in `apply_signal`.
    """
    if cfg is None or frame is None or getattr(frame, "empty", True):
        return []
    lines: list[str] = []
    for name, _label in _CHECK_NAMES:
        if not _uses_check(cfg, name, direction):
            continue
        reason = _entry_block(frame, direction, cfg, only=name)
        lines.append(f"❌ {reason}" if reason else f"✅ {_check_passed(name, frame, direction, cfg)}")
    if bool(getattr(cfg, "use_adx_filter", False)):
        need = float(getattr(cfg, "adx_threshold", 20) or 20)
        adx = _finite(frame.iloc[-2].get("adx_14")) if len(frame) >= 2 else None
        if adx is None:
            lines.append("❌ ADX is not ready")
        else:
            lines.append(f"{'✅' if adx >= need else '❌'} ADX {adx:.1f} (needs {need:g})")
    if not lines:
        lines.append("No filters on — the cross alone places the order")
    return lines


def chart_filters(cfg) -> dict:
    """Which filter lines the chart should draw, and the RSI bands."""
    if cfg is None:
        return {}
    return {
        "use_vwap": bool(getattr(cfg, "use_vwap", False)),
        "use_rsi": bool(getattr(cfg, "use_rsi", False)),
        "rsi_long_min": float(_or_default(getattr(cfg, "rsi_long_min", None), 40.0)),
        "rsi_long_max": float(_or_default(getattr(cfg, "rsi_long_max", None), 70.0)),
        "rsi_short_min": float(_or_default(getattr(cfg, "rsi_short_min", None), 30.0)),
        "rsi_short_max": float(_or_default(getattr(cfg, "rsi_short_max", None), 60.0)),
        "use_bollinger": bool(getattr(cfg, "use_bollinger", False)),
        "bb_period": int(getattr(cfg, "bb_period", 20) or 20),
        "bb_std": float(getattr(cfg, "bb_std", 2.0) or 2.0),
        "bb_exit": (getattr(cfg, "bb_exit", None) or "OFF").upper(),
        "atr_stop": getattr(cfg, "use_stop", True) is not False and (getattr(cfg, "stop_type", "ATR") or "ATR") == "ATR",
        # Breakout hand-off (breakout.py): the chart's reading line says how tall a candle is in ATRs against this.
        "breakout_handoff": breakout.on(cfg),
        "breakout_atr_mult": breakout.atr_mult(cfg),
        # EMA lines (ema_filter.py): drawn while the EMA entry check or the EMA exit is on.
        "ema_lines": ema_filter.entry_on(cfg) or ema_filter.exit_on(cfg),
        "ema_fast": ema_filter.lengths(cfg)[0],
        "ema_slow": ema_filter.lengths(cfg)[1],
        # ADX strip: drawn on Auto while the ADX check is on, with its level.
        "use_adx": bool(getattr(cfg, "use_adx_filter", False)),
        "adx_threshold": float(getattr(cfg, "adx_threshold", 20) or 20),
        # MACD strip (macd.py): drawn on Auto while the MACD check or exit is on; the chart works the lines out from
        # the closes with these lengths, the same ewm arithmetic as macd.series.
        "use_macd": macd.entry_on(cfg),
        "macd_exit": macd.exit_on(cfg),
        "macd_fast": macd.lengths(cfg)[0],
        "macd_slow": macd.lengths(cfg)[1],
        "macd_signal": macd.lengths(cfg)[2],
        # MACD histogram growing check / shrinking exit (macd.py): the strip shows on Auto while either is on.
        "use_macd_grow": macd.grow_on(cfg),
        "macd_grow_candles": macd.grow_candles(cfg),
        "macd_shrink_exit": macd.shrink_on(cfg),
        "macd_shrink_candles": macd.shrink_candles(cfg),
        # Cumulative delta strip (cum_delta.py): drawn while its entry check or divergence exit is on.
        "use_cvd": cum_delta.entry_on(cfg),
        "cvd_div_exit": cum_delta.exit_on(cfg),
        "cvd_lookback": cum_delta.lookback(cfg),
        # Buyers / sellers strip: the fade exit's level line while it is on (pressure_exit.py).
        "pressure_exit": pressure_exit.on(cfg),
        "pressure_exit_pct": pressure_exit.pct(cfg),
        # Supertrend line (supertrend.py): drawn while its entry check or exit is on.
        "st_line": supertrend.entry_on(cfg) or supertrend.exit_on(cfg),
        "st_period": supertrend.settings(cfg)[0],
        "st_mult": supertrend.settings(cfg)[1],
        # SMA 9 slope strip (slope_exit.py): always drawn while the slope exit is on.
        "slope_exit": slope_exit.watched(cfg),
        "slope_lookback": slope_exit.lookback(cfg),
        "slope_bend_pct": slope_exit.bend_pct(cfg),
        "slope_turn_pct": slope_exit.turn_pct(cfg),
        # The V-turn's steep / turn-back levels and the slope candle, so the chart can label the strip
        # and explain a reading with the bot's own numbers (display only).
        "vturn_exit": slope_exit.vturn_on(cfg),
        "vturn_move_pct": slope_exit.vturn_move_pct(cfg),
        "vturn_turn_pct": slope_exit.vturn_turn_pct(cfg),
        "vturn_within": slope_exit.vturn_within(cfg),
        "slope_minutes": slope_exit.minutes(cfg),
        # Which SMA 9 slope rules are on, and the fast SMA length, so the chart can shade where the next
        # candle's close would fire an exit (or a turn entry) and say so on hover (display only).
        "sma_fast": int(getattr(cfg, "sma_fast", 9) or 9),
        # The third line's length (three-line mode) and the slow one's, so the chart can name its lines.
        "sma_medium": triple_exit.medium(cfg),
        "sma_slow": int(getattr(cfg, "sma_slow", 21) or 21),
        "triple_exit": triple_exit.on(cfg),
        "slope_rules": slope_exit.on(cfg),
        "slope_turn": slope_exit.on(cfg) and slope_exit.turn_on(cfg),
        "decel_exit": decel_guard.on(cfg),
        "turn_entry": turn_entry.entry_on(cfg),
        "turn_toward_cross": turn_entry.entry_on(cfg) and turn_entry.toward_on(cfg),
        "turn_gap": turn_entry.gap_range(cfg) if turn_entry.entry_on(cfg) and turn_entry.gap_on(cfg) else None,
        # What the chart's "why no trade here" line needs: when entries stop, and whether a cross orders at once.
        "entry_cutoff_time": getattr(cfg, "entry_cutoff_time", None) or "15:00",
        "square_off_time": getattr(cfg, "square_off_time", None) or "15:15",
        "entry_mode": (getattr(cfg, "entry_mode", None) or "SMA").upper(),
        # Candle colour / pattern mode: the candle size read and the run / body rules (the "why" line says them).
        "pattern_tf": int(pattern_setting(cfg, "pattern_tf") or 1),
        "colour_count": _colour_count(cfg),
        "colour_min_body": _colour_min_body(cfg),
        # The colour rules' body floors, so the chart's reading line can set a candle's body against them in ₹, % and
        # ATRs (display only; the same helpers colour_call reads). The entry floor: per candle size in %, or × ATR,
        # or each candle of the run its own size. The exit rule (colour_exit.py), when on, closes trades instead.
        "ha_colours": heikin_ashi.on(cfg),
        "ha_scope": heikin_ashi.scope(cfg),
        "colour_body_unit": candle_patterns.colour_body_unit(cfg),
        "colour_body_pct": candle_patterns.colour_min_body_pct(cfg, int(pattern_setting(cfg, "pattern_tf") or 1)),
        "colour_body_atr": candle_patterns.colour_body_atr(cfg),
        "colour_body_seq": candle_patterns.parse_body_seq(getattr(cfg, "colour_body_seq", "")),
        "colour_exit_on": colour_exit.on(cfg),
        "colour_exit_count": colour_exit.count(cfg),
        "colour_exit_body": colour_exit.body(cfg),
        "use_gap_mode": bool(getattr(cfg, "use_gap_mode", False)),
        # Always in a trade (always_in.py): the chart's "why" line says how a flat stock is entered.
        "always_in": always_in.enabled(cfg),
        "always_in_reverse": always_in.reverse_on(cfg),
        # Executed volume entry (flow_exit.py): the "why" line of "Enter on: Executed volume only" reads the same
        # windows and levels as the bot (display only).
        "flow_trigger": flow_exit.trigger_on(cfg),
        "flow_trigger_pct": flow_exit.trigger_pct(cfg),
        "flow_trigger_window": flow_exit.trigger_window(cfg),
        "flow_trigger_book": flow_exit.trigger_book(cfg),
        "flow_entry": flow_exit.entry_on(cfg) and not flow_exit.only_mode(cfg),  # not read in executed-only mode
        "flow_entry_pct": flow_exit.entry_pct(cfg),
        # Simple order-flow check (order_gate.py): the chart's why line says what it needs.
        "og_entry_exec": order_gate.entry_exec(cfg),
        "og_entry_exec_pct": order_gate.entry_exec_pct(cfg),
        "og_entry_wait": order_gate.entry_wait(cfg),
        "og_entry_wait_pct": order_gate.entry_wait_pct(cfg),
        "og_entry_wait_missing_pass": order_gate.wait_missing_pass(cfg),
        "og_exit_exec": order_gate.exit_exec(cfg),
        "og_exit_exec_pct": order_gate.exit_exec_pct(cfg),
        "og_exit_wait": order_gate.exit_wait(cfg),
        "og_exit_wait_pct": order_gate.exit_wait_pct(cfg),
        "flow_entry_window": flow_exit.entry_window(cfg),
        "candle_minutes": int(getattr(cfg, "candle_minutes", 1) or 1),
        "reentry_wait_candles": int(getattr(cfg, "reentry_wait_candles", 0) or 0),
        "max_trades_per_stock": int(getattr(cfg, "max_trades_per_stock", 0) or 0),
    }


# The settings filter_blocks reads. The chart cache is keyed on them.
_FILTER_KEYS = (
    "use_adx_filter", "adx_threshold", "use_vwap", "use_volume", "volume_min_ratio",
    "use_density", "density_min_pct", "use_rsi", "rsi_long_min", "rsi_long_max",
    "rsi_short_min", "rsi_short_max", "use_bollinger", "bb_period", "bb_std", "bb_min_width_pct",
    "use_gap_long", "gap_long_min", "gap_long_max", "use_gap_short", "gap_short_min", "gap_short_max",
    "use_candle_dir", "candle_dir_count", "candle_dir_rule",
    "use_ema", "ema_exit", "ema_fast", "ema_slow",
    "use_macd", "macd_exit", "macd_fast", "macd_slow", "macd_signal", "use_macd_grow", "macd_grow_candles", "macd_shrink_exit", "macd_shrink_candles", "ha_colours", "ha_scope",
    "pc_entry", "pc_exit", "pc_minutes", "pc_set", "pc_within", "triple_exit", "use_index", "index_rule", "ind_entry", "ind_exit",
    "use_cvd", "cvd_lookback", "cvd_div_exit", "cvd_div_lookback",
    "use_supertrend", "st_exit", "st_period", "st_mult", "use_level", "level_line", "use_fresh", "fresh_rvol", "use_sideways", "sideways_candles", "sideways_eff", "sideways_atr", "use_room", "room_min_atr", "room_min_rr", "room_levels", "room_swing_candles", "room_wait_min",
    "use_fib", "fib_zone_from", "fib_zone_to", "fib_lookback", "fib_min_swing_pct",
    "use_or_volume", "use_or_vwap", "use_or_spread", "use_or_break", "or_volume_ratio", "or_spread_pct",
    "use_stretch", "stretch_line", "stretch_max_atr", "sma_medium",
)


def _enrich_args(cfg) -> tuple:
    """The averages `enrich` is given for a stock with these settings: (fast, slow, ATR period, medium)."""
    return cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None)


def _forming_row(bar) -> dict:
    """The forming candle for the chart. Its indicators are left blank so the
    lines stop on the last closed candle and do not repaint."""
    return {
        "time": int(bar["ts"]),
        "open": float(bar["open"]),
        "high": float(bar["high"]),
        "low": float(bar["low"]),
        "close": float(bar["close"]),
        "sma9": None,
        "sma21": None,
        "smaMid": None,
        "atr14": None,
        "adx14": None,
        "vwap": None,
        "rsi14": None,
        "volume": None,
    }


def candle_rows(
    frame: pd.DataFrame, ema: tuple[int, int] | None = None, st: tuple[int, float] | None = None
) -> list[dict]:
    """Chart candles with SMA, ATR, session VWAP and RSI 14 per candle.

    `ema` (fast, slow lengths) adds the EMA cross lines (ema_filter.py), from the
    same closes the bot's EMA check reads. A value is left out until that EMA has
    as many candles as its length, as the bot does not trust it before then.
    """
    if frame is None or frame.empty:
        return []
    ema_fast = ema_slow = None
    if ema:
        ema_fast, ema_slow = ema_filter.emas(frame, ema[0], ema[1])
    st_line, st_trend = supertrend.compute(frame, st[0], st[1]) if st else ([], [])
    vwap = session_vwap_series(frame)
    rsi = rsi_wilder(frame["close"], 14)
    # Shares traded in each minute (Groww's own volume is a running session
    # total). Feeds the chart's volume profile; missing stays None, not 0.
    if "minute_volume" in frame.columns:
        minute_vol = pd.to_numeric(frame["minute_volume"], errors="coerce")
    else:
        minute_vol = derive_minute_volume(frame)
    rows = []
    for i, (_, row) in enumerate(frame.iterrows()):
        rows.append(
            {
                "time": int(row["ts"]),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "sma9": _finite(row.get("sma_9")),
                "sma21": _finite(row.get("sma_21")),
                # The third (medium) SMA in three-line mode, drawn as its own line.
                "smaMid": _finite(row.get("sma_medium")),
                "atr14": _finite(row.get("atr_14")),
                # The ADX the bot's ADX check reads (indicators.adx_wilder), for the chart's ADX strip.
                "adx14": _finite(row.get("adx_14")),
                "vwap": _finite(vwap.iloc[i]),
                "rsi14": _finite(rsi.iloc[i]),
                "volume": _finite(minute_vol.iloc[i]),
            }
        )
        if ema:
            rows[-1]["emaFast"] = _finite(ema_fast.iloc[i]) if i + 1 >= ema[0] else None
            rows[-1]["emaSlow"] = _finite(ema_slow.iloc[i]) if i + 1 >= ema[1] else None
        if st:
            # Two keys so the chart draws the up (green) and down (red) runs apart.
            up = st_trend[i] == 1
            rows[-1]["stUp"] = _finite(st_line[i]) if up else None
            rows[-1]["stDown"] = _finite(st_line[i]) if st_trend[i] == -1 else None
    return rows


#: Each task's own "which stock am I on" for each engine (see `StrategyEngine._focus`). One engine field used to hold it
#: for every task, so a news / hand-off / Force order running next to the bot's pass moved the pass onto its stock in
#: the middle of a Groww call: the pass then read the other stock's price as this one's and closed the wrong position.
_TASK_VIEWS: contextvars.ContextVar[dict | None] = contextvars.ContextVar("sma_engine_views", default=None)


def _current_task():
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _own_view(mirror: bool = False):
    """Run an engine coroutine with its own focus stock and last price, apart from any other task on the same engine.

    `mirror` (the bot's own pass) also keeps the shared copy up to date, which is what the screens read. A call that
    is already inside a view of its own task (the pass calling `reverse_position`) carries on in that one."""

    def wrap(fn):
        @functools.wraps(fn)
        async def inner(self, *args, **kwargs):
            task = _current_task()
            if task is None or self._task_view() is not None:
                return await fn(self, *args, **kwargs)
            views = dict(_TASK_VIEWS.get() or {})
            view = [self._shared_focus, self._shared_ltp, task, mirror]
            views[id(self)] = view
            token = _TASK_VIEWS.set(views)
            self._views_open += 1
            try:
                return await fn(self, *args, **kwargs)
            finally:
                self._views_open -= 1
                _TASK_VIEWS.reset(token)
                if self._views_open <= 0:
                    # Nobody else is on this engine: leave the focus where this call put it, as before.
                    self._views_open = 0
                    self._shared_focus, self._shared_ltp = view[0], view[1]

        return inner

    return wrap


class StrategyEngine:
    #: The BotConfig row this engine trades with. The research desk has its own.
    config_id = 1
    #: True only on a replay of past days (ReplayEngine): backtest-only settings such as
    #: og_entry_wait_missing_pass apply there and never on a live bot.
    is_backtest = False
    #: Which SMA bot this is (TradeLog.bot): 1 the main desk, 2-4 the extra bots.
    #: Research and replay engines stay 1; their mode tag keeps their books apart.
    bot_id = 1
    #: bots.live_conflict once the bots are registered: refuses a LIVE entry on
    #: a stock another LIVE bot owns. None (no check) for a lone engine in tests.
    live_guard = None
    #: The day a LIVE bot that was halted went back to PAPER (main._set_mode): its halt stays a LIVE halt,
    #: so confirming LIVE again that day does not release it (release_paper_halt).
    live_halt_day: dt.date | None = None
    #: Last check before any entry, gate(engine, symbol) -> why not, or None to go ahead (counts the
    #: entry). The fast-mover hand-off sets it on Bot 5 and on replays (fast_bot.py `bot5_trades`).
    entry_gate = None
    #: Portfolio risk (portfolio_risk.py), set on the live bots at boot: risk_gate(engine, symbol, side, qty, price,
    #: cfg=) gives a refusal (str), a quantity to order instead (int) or None. Limits on what all the bots hold
    #: together; entries only, never an exit. None = no check (replays, research, the MCX desk, a lone engine in tests).
    risk_gate = None
    # Recovery handoff (recovery.handoff), set by bots.register for the live bots only:
    # replays and the research desk never move a stock between bots.
    handoff = None
    # Set by bots.register: queue Bot 3's entry after a breakout handoff (breakout.py).
    breakout_arrival = None
    # Set by bots.register: Bot 2 orders at once after a hand-off (recovery.order_now, `handoff_now`).
    handoff_order = None
    #: Whether this engine's live prices go to the second-by-second record
    #: (tick_store). A replay's prices are made up from minute candles: never.
    records_ticks = True
    #: Whether this engine asks the shared quote client for the longer history a 30-minute / 1-hour candle needs
    #: (candles.note_need). A replay has its own candles: never.
    asks_history = True
    #: Whether PAPER (and REPLAY) entries take margin from the practice wallet
    #: (paper_wallet). Bots 1-4 and their replays do; the research engines don't.
    uses_wallet = True

    # ---- what another market overrides (mcx_engine.McxEngine) -------------------------------
    def _market_open(self, now: dt.datetime | None = None) -> bool:
        """Whether this engine's market is in session (NSE cash: 09:15-15:30 IST, Mon-Fri)."""
        return market_is_open(now)

    def _charges(self, buy_price: float, sell_price: float, qty: int) -> dict:
        """One round trip's charges and P&L (NSE intraday rates)."""
        return calculate_charges(buy_price, sell_price, qty)

    def _order_qty(self, cfg: BotConfig) -> int:
        """Units a new entry orders: the saved quantity (shares). The MCX desk turns lots into units."""
        return int(cfg.qty)

    def __init__(self, broker: GrowwClient | None = None):
        self.broker = broker or GrowwClient(mode="PAPER")
        self.lock = asyncio.Lock()
        self.inflight: str | None = None  # PENDING | TRANSIT | None
        self.status = "STOPPED"  # STOPPED | RUNNING | PAUSED | DAY_COMPLETED | HALTED
        self.halt_reason = ""
        self.positions: dict[str, OpenPosition] = {}
        self._shared_focus = ""
        self._shared_ltp = 0.0
        self._views_open = 0
        # True while `tick` minds the stops of a bot that is not RUNNING (paused, halted by a cap, or after a
        # square-off that left a position): stops, targets and trailing stops still work then.
        self._guarding = False
        # A square-off (panic, loss limit, end of day) that left a position open: tried again every few seconds.
        self._squareoff_due = ""
        self._squareoff_try_at = 0.0
        # LIVE orders whose state on Groww is unknown, per stock (`LostOrder`, `_resolve_lost`).
        self._lost: dict[str, list[LostOrder]] = {}
        # LIVE orders being sent or followed right now, by reference id: kept in the same file, so after a crash in the
        # middle of an order the new process looks each one up instead of forgetting it (`_lost_load`).
        self._sending: dict[str, LostOrder] = {}
        # Why a held LIVE stock's close (panic, square-off, an exit) is waiting, per stock: shown on the screen by
        # `close_waits` while the position still has `pending_exit` set.
        self._close_wait: dict[str, str] = {}
        # LIVE stop fills just booked, per stock: (trade id, its side, qty, when): `_check_after_stops` reads Groww until
        # it shows the stock flat, so a stop that filled after a trade in the Groww app and opened the other side is
        # always told, even when Groww's book could not be read at the moment the stop was booked.
        self._after_stop: dict[str, tuple[int, str, int, float]] = {}
        self._focus = ""
        self._unbound_position: OpenPosition | None = None
        self._frames: dict[str, pd.DataFrame] = {}
        self._ltps: dict[str, float] = {}
        # Closed-bar timestamp already judged for an entry. A bar is not
        # marked here until its candle is actually on the tape.
        self._judged_bar: dict[str, int] = {}
        # Last closed candle each moving stop/target was recalculated on.
        self._trail_bar: dict[str, int] = {}
        # The signal line per stock, noting when each changed (candle_why.SignalLines; the candle notes quote it).
        self._signals: dict[str, str] = candle_why.SignalLines(self._now)
        # What the bot read on each closed candle per stock (candle_why.py; display only): the notes, the last candle
        # noted, the trades opened / closed (the notes' events) and the last refused signal (apply_signal's words).
        self._why_log: dict[str, list[dict]] = {}
        self._why_seen: dict[str, int] = {}
        self._why_events: dict[str, list[dict]] = {}
        self._why_refused: dict[str, tuple[float, str, str]] = {}
        self._why_rich: dict[str, pd.DataFrame] = {}
        # A replay sets a list here and saves it with the run (ReplaySession._flush_why); None = memory only.
        self.why_rows: list | None = None
        # A live desk's notes since the last save (main._save_live_why → candle_why.save_live); replays use why_rows.
        self.why_live: list[tuple[str, dict]] = []
        # _confirmed_close: the candle boundary each stock's close was confirmed with Groww for.
        self._close_confirmed: dict[str, int] = {}
        # symbol -> timestamp of the closed bar already on the tape when the
        # bot was started or the stock was armed. None means the first bar
        # we see is that bar. A cross on it must not trade.
        self._skip_cross_until: dict[str, int | None] = {}
        # SMA gap mode: a cross waiting for its gap before the order goes.
        self._gap_pending: dict[str, Pending] = {}
        # Late entry (late_entry.py): a filter-refused cross waiting for its filters.
        self._late_pending: dict[str, Pending] = {}
        # The wait each armed late entry was given (late_entry_min, or the room check's room_wait_min if longer).
        self._late_window: dict[str, int] = {}
        # Tall-candle pullback (tall_pullback.py): an entry waiting for the price to come back.
        self._pullback: dict[str, PullbackOrder] = {}
        # Hand-off orders waiting for the forming candle's colour (handoff_candle.py).
        self._handoff_wait: dict[str, handoff_candle.Wait] = {}
        # Stocks handed here by a breakout, waiting for this bot's entry on its side (breakout.py).
        self._arrivals: dict[str, breakout.Arrival] = {}
        # A breakout while a trade against it was open (breakout_cut off): the stock moves to this bot once flat.
        self._breakout_pending: dict[str, tuple[int, str]] = {}
        # Trade first, then sort (breakout_when IN_PROFIT): stocks armed on the trend bot too while this bot's trade runs;
        # they leave this bot once that trade closes (symbol → target bot). Memory only.
        self._trend_kept: dict[str, int] = {}
        # Stocks handed on that way today (once a day each).
        self._trend_sent: set[str] = set()
        # Losing trades per stock today on this bot (chop_losses), and the trade each held stock had at the last pass.
        self._stock_losses: dict[str, int] = {}
        self._chop_watch: dict[str, tuple[int, str]] = {}
        # Un-arm when the trend fades (fade_unarm.py): when each armed stock first read choppy in a row (epoch s).
        self._fade_since: dict[str, int] = {}
        # Stocks not traded again today after an emergency recovery exit (recovery.py).
        self._recovery_blocked: set[str] = set()
        # Join the morning trend (join_trend.py): the SMA run each stock was entered on
        # today (never joined), and the stocks already joined or given up on today.
        self._side_entered: dict[str, tuple[str, int]] = {}
        self._joined_today: set[str] = set()
        # Always in a trade (always_in.py): the closed candle each flat stock was last asked on, and the stocks
        # held at the last pass (a stock that was held and is flat now just exited: it is asked again at once).
        self._always_tried: dict[str, int] = {}
        # Held at the last pass: {symbol: (signal side, trade id)}; reverse after a loss: {symbol: side to enter}.
        self._always_held: dict[str, tuple[str, int]] = {}
        self._always_reverse: dict[str, str] = {}
        # Early reversal entry (counter_candles.py): the SMA run each stock was entered against.
        self._counter_done: dict[str, tuple[str, int]] = {}
        # SMA 9 turn (turn_entry.py): the last closed candle read, the turn on it, and the turn already acted on.
        self._turn_seen: dict[str, int] = {}
        self._turn_hit: dict[str, tuple[int, str, str]] = {}
        self._turn_done: dict[str, int] = {}
        # Second candle entries (nth_candle.py): the day each stock's Nth candle was read, so it orders once a day.
        self._nth_done: dict[str, dt.date] = {}
        # The last turn alerted per stock (direction, candle ts): a V right after a U the same way is the same turn.
        self._turn_last: dict[str, tuple[str, int]] = {}
        # A turn against the open trade waiting for a candle of the other colour (turn_exit_candle):
        # (turn direction, last candle read, note).
        self._turn_wait: dict[str, tuple[str, int, str]] = {}
        # Re-entry after a counter-candle exit (counter_candles.py): the exit waiting to be undone
        # (signal side, SMA run start, exit candle's level, exit candle ts), and re-entries used per SMA run.
        self._reentry: dict[str, tuple[str, int, float, int]] = {}
        self._reentry_used: dict[str, tuple[int, int]] = {}
        # Heads-up keys already sent, so a near cross does not message every minute.
        self._warned: set[tuple] = set()
        # Latest order refusal per stock (Groww's own words), kept for the
        # screen after the next tick's note replaces it, and when it was sent
        # to Telegram so a refusal repeated every minute alerts once.
        self._rejects: dict[str, tuple[str, dt.datetime]] = {}
        self._reject_sent: dict[tuple[str, str], dt.datetime] = {}
        self.ltp = 0.0
        self.sma9 = None
        self.sma21 = None
        self.atr14 = None
        self.adx14 = None
        self.sma_gap = None
        self.sma_gap_pct = None
        self.vwap = None
        self.minute_volume = None
        self.avg_minute_volume = None
        self.volume_ratio = None
        self.rsi14 = None
        self.data_source = "SIMULATOR"
        self.last_error = ""
        self.last_signal = ""
        self.candles = pd.DataFrame()
        self._stop = False
        self.last_tick_at: float | None = None  # monotonic time the 1-second loop last finished a pass (deep health)
        self._sleep = asyncio.sleep
        self.realized_net = 0.0
        self.realized_gross = 0.0  # today's closed P&L before charges (the P&L log reads it)
        self.trades_today = 0
        # Per-stock day net / day loss (stock_day_net.py): each stock's closed P&L today before charges, its best day
        # P&L so far, and the stocks done for the day (symbol → why). Memory; restored from today's rows.
        self._stock_day_gross: dict[str, float] = {}
        self._stock_day_best: dict[str, float] = {}
        self._stock_day_done: dict[str, str] = {}
        # The last minute each stock's day net was judged (judged once a minute, like the card's P&L points).
        self._stock_day_minute: dict[str, str] = {}
        # Entries per stock today (per-stock cap, max_trades_per_stock); counted with trades_today.
        self._stock_trades: dict[str, int] = {}
        # When each stock's last trade closed today (reentry_wait.py: wait N candles before the next entry).
        self._last_exit: dict[str, dt.datetime] = {}
        self._session_date = self._now().date().isoformat()
        self._quote_symbol = ""
        self._cfg_cache = None
        self._ticks_retry_at = 0.0
        self._ticks_job = None
        self._realized_mode: str | None = None
        # 1-minute human review (review.py). The raw 1-minute tape of each
        # watched stock (the strategy reads its own candle from _frames), the
        # closed candle each held stock was last reviewed on, the uncertain
        # stretch per stock ({trade_id, open, last_at}), and recent reviews.
        self._tapes: dict[str, pd.DataFrame] = {}
        # Three-SMA stack entry (stack_entry.py): the last closed candle asked per stock, and the widening run
        # (side, the closed candle at the entry) already traded. Memory only.
        self._stack_tried: dict[str, int] = {}
        self._stack_done: dict[str, tuple[str, int]] = {}
        # Enter when the Trend quality auto-arm arms a stock (arm_entry.py): when each stock was first seen armed, the
        # last closed candle asked, and the stocks already entered that way today. Memory only.
        self._ae_since: dict[str, float] = {}
        self._ae_tried: dict[str, int] = {}
        self._ae_done: set[str] = set()
        # Technical setups (setups.py): the last closed candle asked per stock, and the events already traded today.
        self._setup_tried: dict[str, int] = {}
        self._setup_done: dict[str, set[str]] = {}
        # Pause after losses in a row (loss_guard.py): today's losing run on this bot and when its last loss closed.
        self._loss_run: int = 0
        self._loss_run_at: dt.datetime | None = None
        # Nifty's 1-minute tape while a stock's entry check reads the market (index_check.py); None until read.
        self._index_tape: pd.DataFrame | None = None
        # Daily pivot levels per (stock, trading day) (pivots.py); the earlier session never changes.
        self._pivot_cache: dict[tuple[str, dt.date], dict] = {}
        # Day high / low target per open trade (day_target.py): (symbol, trade id) -> (name, level, trigger) or None.
        self._day_goal: dict[tuple[str, int], tuple[str, float, float] | None] = {}
        # Fibonacci extension target per trade (fibonacci.py): (symbol, trade id) → (target, swing) or None.
        self._fib_goal: dict[tuple[str, int], tuple[float, object] | None] = {}
        # Last note of the buyers / sellers fade exit per stock (pressure_exit.py), so the signal line is written once.
        self._pressure_note: dict[str, str] = {}
        # Executed volume exit (flow_exit.py): the last window judged per stock (entry time, window end) and its reading.
        self._flow_seen: dict[str, tuple] = {}
        # Readings in a row with the other side at the executed volume exit's % (flow_exit.streak): symbol → (entry ts, count).
        self._flow_run: dict[str, tuple[float, int]] = {}
        self._ft_seen: dict[str, int] = {}  # executed volume entry: the last window end judged per stock
        # Executed volume entry: what the bot decided at each window end, per stock (display only; the chart's why line).
        self._ft_log: dict[str, list[dict]] = {}
        self._flow_note: dict[str, str] = {}
        # Simple order-flow check (order_gate.py): the last exit candle judged per stock (entry ts, candle end) and
        # what it read at each candle, per stock (display only; the chart's why line).
        self._og_seen: dict[str, tuple] = {}
        self._og_log: dict[str, list[dict]] = {}
        # Most active entry at once (pressure_exit.entry_mode AT_ARM): symbol -> the IST day it was entered / refused.
        self._pe_done: dict[str, dt.date] = {}
        self._pe_note: dict[str, str] = {}
        # Trade on the trend reading (trend_trade.py): the candle last asked per stock, the latest note, and per trade
        # the exit candle last judged (memory only).
        self._tq_tried: dict[str, int] = {}
        self._tq_note: dict[str, str] = {}
        self._tq_judged: dict[tuple, int] = {}
        # Trend readings (trend_log.py; display only): what the bot read on each Trend quality stock at every candle
        # close and what it did, per stock (the chart's why line), the candle last kept, and the exit it made per candle.
        # `trend_rows` collects them for saving (a replay sets it to a list; None = not saved).
        self._tq_log: dict[str, list[dict]] = {}
        self._tq_logged: dict[str, int] = {}
        self._tq_exit_at: dict[str, tuple[int, str]] = {}
        self.trend_rows: list[tuple[str, dict]] | None = None
        # Missed entries (skip_log.py; display only): every signal apply_signal refused, with its reasons.
        self.skips = skip_log.Book()
        self._review_bar: dict[str, int] = {}
        self._review_episode: dict[str, dict] = {}
        self.reviews: list[dict] = []
        self._reviews_loaded = False
        self._review_lock = asyncio.Lock()
        #: Called with each new review (a replay pauses so it can be answered).
        self.on_review = None

    def _now(self) -> dt.datetime:
        """The engine's clock. A replay engine runs on the replayed day instead."""
        return _ist_now()

    def _alert(self, message: str, critical: bool = False, call: bool = False, kind: str = "trade") -> None:
        """Telegram/WhatsApp alert, and a phone call with `call`. A replay engine sends none.

        `kind` picks the channel: "trade" (fills, closes, refusals, hand-offs) or "signal" (a cross
        coming, an SMA 9 turn, a 1-minute review); each falls back to the trade channel when unset.
        The scanner and the backtest server never send one: their practice bots must not message or ring the owner.
        """
        import server_role

        if server_role.no_orders():
            return
        if critical:
            _schedule_critical_whatsapp(message, call=call)
        elif kind == "trade":
            _schedule_whatsapp(message)
        else:
            _schedule_kind_whatsapp(message, kind)

    def _view_frame(self, view: str, frame: pd.DataFrame, cfg: BotConfig) -> tuple[pd.DataFrame, bool]:
        """The chart stock's enriched candles, and whether they were recomputed.

        The display readings (SMA, ATR, ADX, VWAP, RSI) come from the last
        closed candle, so they only change when a candle closes. Recomputing
        every indicator over ~2,500 candles on every tick was most of a
        replay tick's cost. Between closes only the forming candle's prices
        move, so the cached frame is reused with that row updated. Its own
        indicators are never read (the chart blanks them). Orders do not use
        this frame: each armed stock is enriched afresh when its candle closes.
        """
        if frame is None or frame.empty:
            return frame, True
        if len(frame) < 2:
            return enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None)), True
        closed = frame.iloc[-2]
        key = (
            view,
            len(frame),
            int(frame["ts"].iloc[0]),
            int(closed["ts"]),
            float(closed["close"]),
            float(closed.get("volume", 0) or 0),
            int(frame["ts"].iloc[-1]),
            int(cfg.sma_fast),
            int(cfg.sma_slow),
            int(cfg.atr_period),
        )
        cached = getattr(self, "_view_cache", None)
        if cached is not None and cached[0] == key:
            base = cached[1]
            cols = [c for c in ("open", "high", "low", "close", "volume") if c in frame.columns and c in base.columns]
            # The last row read straight from its columns: taking `frame[cols]` and `base[cols]` copied both
            # frames on every pass to read five numbers. Any other column mix keeps the pandas reading.
            now_vals, base_vals = last_prices(frame, cols), last_prices(base, cols)
            plain = now_vals is not None and base_vals is not None
            if not plain:
                now_vals = frame[cols].iloc[-1].to_numpy()
                base_vals = base[cols].iloc[-1].to_numpy()
            if (base_vals == now_vals).all():
                return base, False
            # A new frame, never an edit in place: the chart may be reading
            # the previous one from another thread.
            out = base.copy()
            locs = [out.columns.get_loc(c) for c in cols]
            if plain:
                # One cell at a time: the same values and dtypes as the row assignment below, without its
                # per-column dtype lookups.
                for loc, value in zip(locs, now_vals):
                    out.iat[-1, loc] = value
            else:
                out.iloc[-1, locs] = now_vals
            return out, False
        args = _enrich_args(cfg)
        enriched = enrich(frame, *args)
        self._view_cache = (key, enriched)
        # Kept for this pass's own read of the same stock (tick): the same tape and averages give the same frame.
        self._view_fresh = (frame, args, enriched)
        return enriched, True

    def _managing(self) -> bool:
        """Whether the stop watchers act now: a RUNNING bot, or the stop-only pass of a bot that is not."""
        return self.status == "RUNNING" or self._guarding

    def _task_view(self) -> list | None:
        """This task's own [focus, last price, task, mirror] on this engine, or None when it has none."""
        views = _TASK_VIEWS.get()
        if not views:
            return None
        view = views.get(id(self))
        if view is None or view[2] is not _current_task():
            return None
        return view

    @property
    def _focus(self) -> str:
        view = self._task_view()
        return view[0] if view is not None else self._shared_focus

    @_focus.setter
    def _focus(self, value: str) -> None:
        view = self._task_view()
        if view is None:
            self._shared_focus = value
            return
        view[0] = value
        if view[3]:
            self._shared_focus = value

    @property
    def ltp(self) -> float:
        view = self._task_view()
        return view[1] if view is not None else self._shared_ltp

    @ltp.setter
    def ltp(self, value: float) -> None:
        view = self._task_view()
        if view is None:
            self._shared_ltp = value
            return
        view[1] = value
        if view[3]:
            self._shared_ltp = value

    def _position_key(self) -> str:
        if self._focus:
            return self._focus
        cached = self._cfg_cache
        if cached is not None and cached.symbol:
            return str(cached.symbol).upper()
        return ""

    @property
    def position(self) -> OpenPosition | None:
        key = self._position_key()
        if self._unbound_position is not None and key:
            self.positions[key] = self._unbound_position
            self._unbound_position = None
        if self._unbound_position is not None and not key:
            return self._unbound_position
        return self.positions.get(key)

    @position.setter
    def position(self, value: OpenPosition | None) -> None:
        key = self._position_key()
        if not key:
            self._unbound_position = value
            return
        self._unbound_position = None
        if value is None:
            self.positions.pop(key, None)
        else:
            self.positions[key] = value

    def restore_open_books(self) -> None:
        """A restart must remember a live position or the next cross orders again."""
        if not self.is_backtest and not self._lost:
            self._lost_load()  # LIVE orders left in an unknown state: still blocked, settled by `_resolve_lost`
        with session_factory()() as db:
            rows = db.query(TradeLog).filter(TradeLog.exit_time.is_(None), self._bot_rows()).all()
            # Replay and research rows belong to their own engines, never to this book.
            rows = [row for row in rows if self._restores((row.mode or "PAPER").upper())]
            pending = [
                (
                    str(row.symbol or "").upper(),
                    row.direction,
                    int(row.qty),
                    float(row.entry_price),
                    float(row.ma_cross_price),
                    float(row.atr_at_entry),
                    float(row.sl_trigger_price),
                    row.entry_time,
                    int(row.id),
                    row.mode or "PAPER",
                    row.stop_active is not False,
                    bool(getattr(row, "flipped", False)),
                    _strategy_of(row) or {},
                    getattr(row, "recovery_loss", None),
                    getattr(row, "recovery_bar", None),
                    getattr(row, "entry_reason", None) or "",
                    (getattr(row, "sl_order_id", None) or "") if (row.mode or "").upper() == "LIVE" else "",
                    int(getattr(row, "exit_part_qty", None) or 0),
                    float(getattr(row, "exit_part_value", None) or 0.0),
                )
                for row in rows
            ]
        try:
            cfg = self.load_config()
        except Exception:  # noqa: BLE001
            cfg = None
        for symbol, direction, qty, entry, cross, atr, sl, when, trade_id, mode, stop_active, flipped, at_entry, rec_loss, rec_bar, why, sl_id, part_qty, part_value in pending:
            if not symbol or symbol in self.positions:
                continue
            if 0 < part_qty < qty:
                qty -= part_qty  # a part-filled exit already closed these
            else:
                part_qty, part_value = 0, 0.0
            # The stop the trade was opened with: this stock's own settings,
            # then the copy saved with the trade at entry (never the shared ones).
            own = None if cfg is None else _cfg_for(cfg, symbol)
            if own is not None:
                for key in ("use_stop", "stop_type", "tsl_sl_points", "tsl_trail_points", "tsl_target_points", "atr_target_mult"):
                    if at_entry.get(key) is not None:
                        setattr(own, key, at_entry[key])
            # A practice book on the moving stop keeps trailing from the saved
            # stop; its target comes back on the next closed candle.
            trailing = bool(
                stop_active
                and own is not None
                and uses_gap_stop(own, live=(mode or "PAPER").upper() == "LIVE")
            )
            tsl_points = tsl_step = None
            target = None
            if stop_active and own is not None and not trailing and uses_tsl(own):
                # The trailed stop was saved on each move. It never loosens,
                # so trailing resumes from it with the best price reset to entry.
                tsl_points, tsl_step, tgt_points = tsl_settings(own, entry_price=entry, atr=atr)
                _sl, target = tsl_entry_levels(direction, entry, tsl_points, tgt_points)
            if stop_active and own is not None and not trailing and target is None:
                # ATR target: the same level as at the entry (entry price and ATR are saved with the trade).
                tp_atr = atr_target.level(own, direction, entry, atr)
                target = round_price(symbol, tp_atr) if tp_atr is not None else None
            if when is not None and when.tzinfo is None:
                when = when.replace(tzinfo=IST)
            plan_r = _plan_r_restored(own, at_entry, stop_active, trailing, tsl_step, entry, atr, direction)
            self.positions[symbol] = OpenPosition(
                direction=direction,
                qty=qty,
                entry_price=entry,
                ma_cross_price=cross,
                atr_at_entry=atr,
                sl_trigger=sl,
                # LIVE: the exchange stop saved with the trade, so it is cancelled before any bot exit. STOP_GONE: the
                # bot knew no stop was working when it stopped; the no-stop watch protects the shares again.
                sl_order_id=sl_id if (stop_active and sl_id != STOP_GONE) else "",
                stop_cancelled=bool(stop_active and sl_id == STOP_GONE),
                naked_since=self._now() if (stop_active and sl_id == STOP_GONE) else None,
                entry_order_id="",
                entry_time=when or self._now(),
                trade_id=trade_id,
                mode=mode,
                stop_active=stop_active,
                trailing=trailing,
                target=target,
                part_qty=part_qty,
                part_value=part_value,
                tsl_step=tsl_step,
                tsl_points=tsl_points,
                tsl_best=entry if tsl_step else None,
                # Supertrend stop: resumes from the saved stop, tighter only.
                st_stop=bool(stop_active and own is not None and not trailing and not tsl_step and supertrend.stop_on(own)),
                # VWAP stop: resumes from the saved stop, tighter only.
                vwap_stop=bool(stop_active and own is not None and not trailing and not tsl_step and vwap_stop.stop_on(own)),
                # Smart stop: its room is worked out again from the candles up to the entry (_trail_smart), and the
                # stop resumes from the saved level, tighter only.
                smart=bool(stop_active and own is not None and not trailing and not tsl_step and smart_stop.stop_on(own)),
                # Ticks before a restart are not kept; the range restarts at entry.
                high=entry,
                low=entry,
                flipped=flipped,
                recovery_loss=float(rec_loss) if rec_loss is not None else None,
                recovery_bar=int(rec_bar) if rec_bar is not None else None,
                rec_bar=int(rec_bar) if rec_bar is not None else None,
                entry_why=why,
                # Staged stop plan: R from the ATR stop it was opened with; stages re-read from the price.
                plan_r=plan_r,
                # A stop already at or past breakeven was moved by the plan before the restart.
                plan_stage=1 if (plan_r is not None and sl is not None and ((direction == "LONG" and sl >= entry) or (direction == "SHORT" and sl <= entry))) else 0,
            )
            if stop_active and sl_id == STOP_GONE:
                self._alert(
                    f"PalTra ALERT\n{symbol} has NO STOP after the restart: its exchange stop was already gone before "
                    "the app stopped. The bot places it again (or closes the position) now.",
                    critical=True,
                    call=True,
                )
                self.positions[symbol].naked_alerted = True

    def _bot_rows(self):
        """This bot's rows of the trade table (see bot_rows)."""
        return bot_rows(self.bot_id)

    def _restores(self, mode: str) -> bool:
        """Whether an open row of this book is this engine's to pick up after a restart."""
        return mode in ("PAPER", "LIVE")

    def stop(self) -> None:
        self._stop = True

    def load_config(self) -> BotConfig:
        # ReplayEngine.load_config reads the same row with config_row (cheaper, every tick): a change here
        # (a check, a clean-up of the row) belongs there too.
        with session_factory()() as db:
            row = db.get(BotConfig, self.config_id)
            if row is None:
                raise RuntimeError("BotConfig missing — init_db() was not called")
            db.expunge(row)
            self._cfg_cache = row
            return row

    def _roll_session(self, now: dt.datetime) -> None:
        day = now.date().isoformat()
        if day != self._session_date:
            self._session_date = day
            self.realized_net = 0.0
            self.realized_gross = 0.0
            self._realized_mode = None
            self.trades_today = 0
            self._stock_trades.clear()
            self._stock_day_gross.clear()
            self._stock_day_best.clear()
            self._stock_day_done.clear()
            self._stock_day_minute.clear()
            self._last_exit.clear()
            self._trend_sent.clear()
            self._stock_losses.clear()
            self._fade_since.clear()
            self._tq_tried.clear()
            self._tq_judged.clear()
            self._warned.clear()
            self._rejects.clear()
            self._reject_sent.clear()
            self._gap_pending.clear()
            self._late_pending.clear()
            self._pullback.clear()
            self._recovery_blocked.clear()
            self._side_entered.clear()
            self._joined_today.clear()
            self._reentry.clear()
            self._reentry_used.clear()
            # Always-in memory is per day: yesterday's last trade must not set today's first side.
            self._always_held.clear()
            self._always_reverse.clear()
            self._always_tried.clear()
            self._stack_tried.clear()
            self._stack_done.clear()
            self._ae_since.clear()
            self._ae_tried.clear()
            self._ae_done.clear()
            self._setup_tried.clear()
            self._setup_done.clear()
            self._loss_run, self._loss_run_at = 0, None
            if self.status in ("DAY_COMPLETED", "HALTED"):
                self.status = "STOPPED"
                self.halt_reason = ""

    async def run(self) -> None:
        """1-second loop. Candle logic fires once at second == 1 of each minute."""
        while not self._stop:
            self._refresh_tick_sizes()
            try:
                await self.tick(self._now())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
            self.last_tick_at = time.monotonic()
            # A stopped book after the close does not need two quotes a second.
            # That loop was keeping the only CPU busy while the desk waited.
            pause = 5.0 if (not self._market_open(self._now()) and self.status != "RUNNING") else 0.5
            await self._sleep(pause)

    def _refresh_tick_sizes(self) -> None:
        """Load Groww's per-stock tick sizes in a worker thread, once a day.

        The download is large, so the 1-second loop never waits on it. Until
        it lands, prices round to the safe NSE price-band step.
        """
        if os.environ.get("SMA_TICK_SIZES", "").lower() == "off":
            return
        if self._ticks_job is not None and not self._ticks_job.done():
            return
        now_m = time.monotonic()
        if not tick_sizes.is_stale() or now_m < self._ticks_retry_at:
            return
        self._ticks_retry_at = now_m + 600
        self._ticks_job = asyncio.get_running_loop().run_in_executor(None, tick_sizes.load_from_groww)

    @_own_view(mirror=True)
    async def tick(self, now: dt.datetime) -> None:
        await self._tick_pass(now)
        if self.notes_candles:
            try:
                self._note_candles(now)
            except Exception:  # noqa: BLE001 - the notes are display only and must never hurt a pass
                logger.exception("candle notes failed")

    # Write a note per closed candle of each armed / held stock (candle_why.py). Off for the offline stock research.
    notes_candles = True

    def _why_event(self, symbol: str, kind: str, now: dt.datetime, side: str, price, reason: str, gross=None) -> None:
        """A trade opened / closed, for the candle notes (candle_why.py; display only)."""
        if not symbol:
            return
        try:
            item = {"t": int(now.timestamp()), "kind": kind, "side": side, "price": _finite(price), "reason": reason}
            if gross is not None:
                item["gross"] = _finite(gross)
            # The exit watcher's own words (still on the signal line until the close below replaces it).
            detail = str(self._signals.get(symbol) or "")
            if kind == "exit" and detail and not detail.endswith(" holding") and "flat —" not in detail:
                item["detail"] = detail[:300]
            events = self._why_events.setdefault(symbol, [])
            events.append(item)
            del events[:-40]
        except Exception:  # noqa: BLE001
            pass

    def _note_candles(self, now: dt.datetime) -> None:
        """After the pass: one note per newly closed candle of each armed or held stock, saying what the bot read and
        why it did / did not trade (candle_why.build). Display only."""
        cfg = getattr(self, "_pass_cfg", None)
        if cfg is None:
            return
        for symbol in list(dict.fromkeys([*self.positions.keys(), *trade_names(cfg)])):
            frame = self._frames.get(symbol)
            closed_ts = _closed_bar_ts(frame)
            if closed_ts is None or self._why_seen.get(symbol) == closed_ts:
                continue
            symbol_cfg = self._trade_cfg(cfg, symbol) if symbol in self.positions else _cfg_for(cfg, symbol)
            if _candle_is_behind(closed_ts, now, candle_minutes(symbol_cfg, stock_overrides(symbol_cfg, symbol))):
                continue
            self._why_seen[symbol] = closed_ts
            raw = frame.iloc[-candle_why.TAIL_BARS:].reset_index(drop=True) if len(frame) > candle_why.TAIL_BARS else frame
            note = candle_why.build(self, symbol, symbol_cfg, raw, now.timestamp())
            if note is None:
                continue
            log_ = self._why_log.setdefault(symbol, [])
            log_.append(note)
            del log_[:-candle_why.KEEP]
            if self.why_rows is not None:
                self.why_rows.append((symbol, note))
            elif not self.is_backtest:
                self.why_live.append((symbol, note))
                del self.why_live[:-candle_why.LIVE_KEEP_ROWS]

    async def _tick_pass(self, now: dt.datetime) -> None:
        cfg = self.load_config()
        self._pass_cfg = cfg
        self._roll_session(now)
        if getattr(self, "_realized_mode", None) != (cfg.trading_mode or "PAPER").upper():
            self._refresh_realized((cfg.trading_mode or "PAPER").upper())
        self.broker.set_mode(cfg.trading_mode)
        view = (cfg.symbol or "").upper()
        armed = trade_names(cfg)
        # The 52-week levels of the stocks whose entry check reads them, loaded in the background once a day.
        high52.ensure(self.broker, [s for s in armed if high52.on(_cfg_for(cfg, s))], now.date())
        # Armed names come first so a chart symbol cannot crowd one of them
        # out of the quote loop. Open books stay watched after they are disarmed.
        watch = [name for name in dict.fromkeys([*armed, *self.positions.keys(), view]) if name]
        self._forget_unwatched(set(watch))
        self._focus = view
        self._anchor_held_prices()
        await self._resolve_lost(cfg)
        await self._check_after_stops(cfg)
        await self._drop_positions_groww_does_not_hold(cfg)
        await self._settle_exchange_flat(cfg, armed)
        if self.config_id == 1:
            # The second-by-second switch lives on the live desk's row and covers both desks.
            tick_store.set_enabled(getattr(cfg, "second_ticks", None) is not False)
        seconds = self.records_ticks and tick_store.enabled()
        if seconds:
            # One batched Groww call a second for every watched stock (market
            # hours, Groww session only); refresh() below then serves it.
            prefetch = getattr(self.broker, "refresh_ltps", None)
            if prefetch is not None:
                try:
                    await prefetch(watch)
                except Exception:  # noqa: BLE001
                    pass
        if view != self._quote_symbol:
            self._quote_symbol = view
            cached = self._frames.get(view)
            self.candles = cached if cached is not None else pd.DataFrame()
            self.ltp = self._ltps.get(view, 0.0)
        # The chart stock's candles when `_view_frame` works them out afresh on this pass: (tape, averages, frame).
        self._view_fresh = None
        # Nifty's 1-minute candles for the stocks whose entry check reads the market (index_check.py). Quotes only:
        # the index is never armed, held or ordered. A failed read keeps the last one.
        if any(index_check.on(_cfg_for(cfg, s)) for s in watch):
            try:
                self._index_tape = (await self.broker.refresh(index_check.INDEX))[1]
            except Exception:  # noqa: BLE001
                pass
        for symbol in watch:
            if not symbol:
                continue
            # A stock traded on 30-minute or 1-hour candles needs more days of 1-minute candles for its slow SMA:
            # say so to the quote client, which every bot shares (candles.note_need; read-only, no order).
            own = stock_overrides(cfg, symbol)
            # The three-SMA entry's third line is longer than the slow SMA: enough candles for it too.
            ask = (candle_minutes(cfg, own), max(int(own.get("sma_slow", cfg.sma_slow) or 21), stack_entry.longest(_cfg_for(cfg, symbol)), setups.longest(_cfg_for(cfg, symbol))))
            # The opening volume check compares with 5 earlier sessions (opening_range.sessions_needed).
            sessions = opening_range.sessions_needed(_cfg_for(cfg, symbol))
            _, keep_bars = candles_mod.note_need(id(self), symbol, *ask, sessions) if self.asks_history else candles_mod.need_for(*ask, sessions)
            try:
                ltp, frame, source = await self.broker.refresh(symbol)
            except Exception as exc:  # noqa: BLE001
                if symbol == view:
                    self.last_error = str(exc)
                    self.data_source = "ERROR"
                continue
            held = await self._confirmed_close(symbol, cfg, now, frame)
            if held is True:
                # The candle just closed: wait a moment for Groww to record its last minute (see _confirmed_close).
                self._ltps[symbol] = float(ltp)
                continue
            if held is not None:
                frame = held
            if frame is not None and not frame.empty and len(frame) > keep_bars:
                frame = frame.iloc[-keep_bars:].reset_index(drop=True)
            # The 1-minute tape is kept only for the human review's read-out.
            self._tapes[symbol] = frame
            # Candles of the chosen interval (candles.py); the bot never sees the 1-minute tape then.
            frame = resample(frame, candle_minutes(cfg, stock_overrides(cfg, symbol)))
            self._frames[symbol] = frame
            self._ltps[symbol] = float(ltp)
            if seconds and tick_store.records(source) and self._market_open(now):
                tick_store.add(symbol, now, float(ltp))
            if symbol != view:
                continue
            self.last_error = ""
            self.ltp = float(ltp)
            self.data_source = source
            view_cfg = _cfg_for(cfg, view)
            enriched, fresh = self._view_frame(view, frame, view_cfg)
            self.candles = enriched
            if fresh and not enriched.empty and len(enriched) >= 2:
                # Display values from the last CLOSED bar so the UI does not
                # repaint SMA/ATR with the forming tick. These are the same
                # readings the order path uses.
                closed = enriched.iloc[-2]
                self.sma9 = _finite(closed.get("sma_9"))
                self.sma21 = _finite(closed.get("sma_21"))
                self.atr14 = _finite(closed.get("atr_14"))
                self.adx14 = _finite(closed.get("adx_14"))
                snap = closed_technical_snapshot(enriched)
                self.sma_gap = snap.sma_gap if snap else None
                self.sma_gap_pct = snap.sma_gap_pct if snap else None
                self.vwap = snap.vwap if snap else None
                self.minute_volume = snap.minute_volume if snap else None
                self.avg_minute_volume = snap.average_previous_20_volume if snap else None
                self.volume_ratio = snap.volume_ratio if snap else None
                self.rsi14 = snap.rsi14 if snap else None

        self._focus = view
        if view in self._ltps:
            self.ltp = self._ltps[view]

        if self.records_ticks:
            await tick_store.flush()

        # Every open trade remembers its highest and lowest price, paused or not.
        for symbol, pos in self.positions.items():
            pos.note_price(float(self._ltps.get(symbol, 0.0) or 0.0))

        # Practice books close at square-off whether or not the bot is
        # running, and never carry into the next session.
        await self._close_finished_paper_books(now, cfg)
        self._load_reviews(cfg)
        self._expire_reviews()

        if self.status != "RUNNING":
            if self.positions:
                await self._guard_held(cfg, now)
                await self._watch_open_lock(cfg)
            return

        if self._loss_breached(cfg):
            await self._stop_for_loss(cfg)
            return

        if await self._live_eod_square_off(now, cfg):
            return

        for symbol in list(self.positions):
            self._focus = symbol
            self.ltp = self._ltps.get(symbol, 0.0)
            symbol_cfg = self._trade_cfg(cfg, symbol)
            try:
                await self._mind_held(symbol_cfg, now)
            except Exception as exc:  # noqa: BLE001
                # One stock's failure (a Groww error, an unfilled exit) must not leave the other held stocks
                # without their stop watch, trailing and exits for this pass.
                self._held_error(symbol, exc)

        await self._watch_open_lock(cfg)
        await self._watch_pullbacks(cfg, now)
        await self._watch_handoff_waits(cfg, now)

        self._focus = view
        if view in self._ltps:
            self.ltp = self._ltps[view]
        if self.status != "RUNNING":
            return

        for symbol in armed:
            frame = self._frames.get(symbol)
            if frame is None or getattr(frame, "empty", True) or len(frame) < 3:
                continue
            closed_ts = _closed_bar_ts(frame)
            if closed_ts is None:
                continue
            if _candle_is_behind(closed_ts, now, candle_minutes(cfg, stock_overrides(cfg, symbol))):
                # The bar that just closed is not in this frame yet. Judging
                # now would burn the cross, and the next minute would no
                # longer see it.
                self._signals[symbol] = f"{symbol} waiting for the closed candle"
                self.last_signal = self._signals[symbol]
                continue
            arrival = self._arrivals.pop(symbol, None)
            if arrival is not None and self._still_armed(symbol):
                await self._enter_on_arrival(symbol, arrival, frame, _cfg_for(cfg, symbol), now)
                if self.status != "RUNNING":
                    break
            if self._judged_bar.get(symbol) == closed_ts:
                # Most active stocks: entered at once while the buyers / sellers still hold (pressure_exit.py).
                await self._pressure_entry_pass(symbol, cfg, now)
                if self.status != "RUNNING":
                    break
                await self._trend_entry_pass(symbol, frame, cfg, now)
                self._record_trend(symbol, cfg)
                if self.status != "RUNNING":
                    break
                await self._arm_entry_pass(symbol, frame, cfg, now)
                if self.status != "RUNNING":
                    break
                await self._flow_trigger_pass(symbol, frame, cfg, now)
                if self.status != "RUNNING":
                    break
                await self._stack_entry_pass(symbol, frame, cfg, now)
                if self.status != "RUNNING":
                    break
                await self._setup_entry_pass(symbol, frame, cfg, now)
                if self.status != "RUNNING":
                    break
                # Always in a trade: between candles, a stock that just went flat is entered again at once.
                await self._always_in_pass(symbol, frame, cfg, now)
                if self.status != "RUNNING":
                    break
                continue
            # The candle on the tape when the stock was armed is not read for a breakout.
            seen_before = symbol in self._judged_bar
            if not self._still_armed(symbol):
                # Taken off the Trade list while this pass fetched quotes.
                continue
            # While a reversed trade is open its own SMA cross exit applies; a new entry keeps the bot's checks.
            symbol_cfg = self._trade_cfg(cfg, symbol, groups=("exits",))
            args = _enrich_args(symbol_cfg)
            view_fresh = self._view_fresh
            if view_fresh is not None and symbol == view and view_fresh[0] is frame and view_fresh[1] == args:
                # The chart stock's same tape was just enriched with the same averages above: a copy of that, not
                # a second pass over every candle (frames are never edited in place, so it is the same reading).
                enriched = view_fresh[2].copy()
            else:
                enriched = enrich(frame, *args)
            # The candle note (candle_why.py) reads this same reading instead of working the averages out again.
            self._why_rich[symbol] = enriched
            self._focus = symbol
            self.ltp = self._ltps.get(symbol, self.ltp)
            if seen_before and await self._watch_fade(symbol, symbol_cfg):
                self._judged_bar[symbol] = closed_ts
                if self.status != "RUNNING":
                    break
                continue
            if seen_before and await self._watch_chop_losses(symbol, symbol_cfg):
                self._judged_bar[symbol] = closed_ts
                if self.status != "RUNNING":
                    break
                continue
            if seen_before and await self._watch_breakout(symbol, symbol_cfg, enriched):
                self._judged_bar[symbol] = closed_ts
                if self.status != "RUNNING":
                    break
                continue
            result = await self.on_minute(now, symbol_cfg, enriched)
            if (result or "").startswith("blocked — order PENDING"):
                continue
            judged = _closed_bar_ts(enriched) or closed_ts
            if judged is not None:
                self._judged_bar[symbol] = judged
            if self.status != "RUNNING":
                break
            # After the candle's own signals (a fresh cross goes first): a Most active stock is entered at once while
            # its buyers / sellers hold, then still flat = always in enters now.
            await self._pressure_entry_pass(symbol, cfg, now)
            if self.status != "RUNNING":
                break
            await self._trend_entry_pass(symbol, frame, cfg, now)
            self._record_trend(symbol, cfg)
            if self.status != "RUNNING":
                break
            await self._arm_entry_pass(symbol, frame, cfg, now)
            if self.status != "RUNNING":
                break
            await self._flow_trigger_pass(symbol, frame, cfg, now)
            if self.status != "RUNNING":
                break
            await self._stack_entry_pass(symbol, frame, cfg, now)
            if self.status != "RUNNING":
                break
            await self._setup_entry_pass(symbol, frame, cfg, now)
            if self.status != "RUNNING":
                break
            await self._always_in_pass(symbol, frame, cfg, now)
            if self.status != "RUNNING":
                break
        # After every exit and cross of this pass: a trade the strategy just
        # closed is not reviewed.
        if self.status == "RUNNING":
            self._expire_reviews()
            await self._review_positions(cfg, now)
        self._focus = view
        if view in self._ltps:
            self.ltp = self._ltps[view]

    def _market_price(self, symbol: str | None, fallback: float) -> float:
        """Latest quote for this stock, else the given price."""
        ltp = self._ltps.get((symbol or "").upper())
        if ltp is not None and ltp > 0:
            return float(ltp)
        return float(fallback)

    def _still_armed(self, symbol: str) -> bool:
        """Read the Trade list now, not the copy taken at the top of the pass."""
        try:
            return (symbol or "").upper() in trade_names(self.load_config())
        except Exception:  # noqa: BLE001
            return False

    def _forget_unwatched(self, watch: set[str]) -> None:
        """Drop the loop state of stocks that are no longer armed, held, or shown.

        A removed stock is no longer quoted or judged. If it is armed again,
        hold_for_next_cross makes it wait for a fresh cross.
        """
        for table in (
            self._frames, self._ltps, self._judged_bar, self._signals, self._skip_cross_until, self._gap_pending, self._late_pending,
            self._pullback, self._side_entered, self._counter_done, self._reentry, self._reentry_used,
            self._tapes, self._review_bar, self._review_episode, self._turn_seen, self._turn_hit, self._turn_done,
            self._turn_last, self._turn_wait, self._always_tried, self._always_reverse, self._nth_done, self._fade_since,
        ):
            for symbol in [key for key in table if key not in watch]:
                table.pop(symbol, None)

    def _anchor_held_prices(self) -> None:
        """Give each held stock its own price when Groww has not quoted it."""
        anchor = getattr(self.broker, "anchor_price", None)
        if anchor is None:
            return
        for symbol, pos in list(self.positions.items()):
            if pos is not None:
                anchor(symbol, self._ltps.get(symbol) or pos.entry_price)

    def _exit_price(self, symbol: str, pos: OpenPosition) -> float:
        """That stock's own last price. Never another stock's."""
        ltp = self._ltps.get(symbol)
        if ltp is not None and ltp > 0:
            return float(ltp)
        return float(pos.entry_price)

    async def _mind_held(self, symbol_cfg: BotConfig, now: dt.datetime) -> None:
        """Every pass, for the focused held stock: move its stops, then its stop / target and the ticked exits."""
        self._trail_gap_levels(symbol_cfg)
        await self._trail_tsl(symbol_cfg)
        await self._trail_supertrend(symbol_cfg)
        await self._trail_vwap_stop(symbol_cfg)
        await self._trail_smart(symbol_cfg)
        await self._trail_stop_plan(symbol_cfg)
        await self._watch_stop(symbol_cfg)
        await self._watch_trade_loss(symbol_cfg)
        await self._watch_stock_day(symbol_cfg)
        await self._watch_bollinger(symbol_cfg)
        await self._watch_own_exit(symbol_cfg)
        await self._watch_counter_candles(symbol_cfg)
        await self._watch_ema_exit(symbol_cfg)
        await self._watch_macd_exit(symbol_cfg)
        await self._watch_macd_shrink(symbol_cfg)
        await self._watch_pattern_exit(symbol_cfg)
        await self._watch_indicator_exit(symbol_cfg)
        await self._watch_triple_exit(symbol_cfg)
        await self._watch_time_stop(symbol_cfg)
        await self._watch_setup_failed(symbol_cfg)
        await self._watch_cvd_exit(symbol_cfg)
        await self._watch_exit_candle(symbol_cfg)
        await self._watch_small_candles(symbol_cfg)
        await self._watch_supertrend_exit(symbol_cfg)
        await self._watch_slope_exit(symbol_cfg)
        await self._watch_turn_colour(symbol_cfg)
        await self._watch_slow_sma(symbol_cfg)
        await self._watch_recovery(symbol_cfg, now)
        await self._watch_gap_fade(symbol_cfg)
        await self._watch_pivot_target(symbol_cfg)
        await self._watch_day_target(symbol_cfg)
        await self._watch_fib_target(symbol_cfg)
        await self._watch_profit_net(symbol_cfg)
        await self._watch_peak_guard(symbol_cfg)
        await self._watch_pressure_fade(symbol_cfg)
        await self._watch_trend_exit(symbol_cfg)
        self._record_trend((symbol_cfg.symbol or self._focus or "").upper(), symbol_cfg, symbol_cfg)
        await self._watch_flow_exit(symbol_cfg)
        await self._watch_order_gate(symbol_cfg)

    def _held_error(self, symbol: str, exc: Exception) -> None:
        text = f"{symbol}: {exc}"
        logger.exception("held-stock watch failed for %s", symbol)
        self.last_error = text
        self._signals[symbol] = f"{symbol} watch error — {exc}"

    async def _watch_open_lock(self, cfg: BotConfig) -> None:
        """Open-profit lock (open_lock.py): the bot's open trades added up; once their best open profit reached the
        start, close every open trade when the open profit falls to the kept %. The bot keeps trading."""
        tracker = self.__dict__.setdefault("_open_lock", open_lock.Tracker())
        rule = open_lock.rule(cfg)
        if not rule or not self.positions:
            tracker.reset()
            tracker.note = ""
            return
        values: dict[tuple, float] = {}
        for name, pos in list(self.positions.items()):
            if pos is None or not float(self._ltps.get(name) or 0.0):
                return  # a stock without a price yet: not judged this pass
            value = self._open_pnl(name)
            if value is None:
                return
            values[(name, getattr(pos, "trade_id", None))] = float(value["gross"])
        total, peak = tracker.update(values)
        lock = open_lock.floor(peak, rule)
        if lock is None:
            tracker.note = f"open profit ₹{total:,.0f} (best ₹{peak:,.0f}); the lock starts at ₹{rule[0]:,.0f}"
            return
        tracker.note = f"open profit ₹{total:,.0f}, best ₹{peak:,.0f}, locked ₹{lock:,.0f}"
        if total > lock:
            return
        names = list(self.positions)
        text = (f"open-profit lock: open P&L ₹{total:,.2f} fell to the locked ₹{lock:,.2f} (best ₹{peak:,.2f}) — "
                f"closing {len(names)} open trade(s): {', '.join(names)}; the bot keeps trading")
        self.last_signal = text
        for name in names:
            self._signals[name] = text
        await self._square_off(open_lock.REASON, symbols=names)
        if not self.positions:
            tracker.reset()
        self._alert(f"Bot {getattr(self, 'bot_id', 1)} {text}")

    async def _guard_held(self, cfg: BotConfig, now: dt.datetime) -> None:
        """A bot that is not RUNNING (paused, halted by a trade cap or a refused panic exit, day completed) still
        holds positions: keep their stops, targets and trailing stops working, retry a square-off that left one
        open, and square off LIVE positions at the square-off time. No new entry and no candle exit is read."""
        if self._squareoff_due and time.monotonic() - self._squareoff_try_at >= NAKED_RETRY_SEC:
            self._squareoff_try_at = time.monotonic()
            await self._square_off(self._squareoff_due)
        elif (cfg.trading_mode or "").upper() == "LIVE" and self._past_square_off(now, cfg) and (
            time.monotonic() - self._squareoff_try_at >= NAKED_RETRY_SEC
        ):
            self._squareoff_try_at = time.monotonic()
            await self._square_off("EOD_SQUARE_OFF")
        if not self.positions:
            return
        self._guarding = True
        try:
            for symbol in list(self.positions):
                self._focus = symbol
                self.ltp = self._ltps.get(symbol, 0.0)
                symbol_cfg = self._trade_cfg(cfg, symbol)
                try:
                    self._trail_gap_levels(symbol_cfg)
                    await self._trail_tsl(symbol_cfg)
                    await self._trail_supertrend(symbol_cfg)
                    await self._trail_vwap_stop(symbol_cfg)
                    await self._trail_smart(symbol_cfg)
                    await self._trail_stop_plan(symbol_cfg)
                    await self._watch_stop(symbol_cfg)
                except Exception as exc:  # noqa: BLE001
                    self._held_error(symbol, exc)
        finally:
            self._guarding = False

    async def _live_eod_square_off(self, now: dt.datetime, cfg: BotConfig) -> bool:
        """LIVE positions close at the square-off time on every pass. It used to run only from a newly closed
        candle of an armed stock, so a held stock that was no longer armed (or a long candle) missed it and Groww's
        own auto square-off closed it instead. True when the day is over for this bot."""
        if not self.positions or (cfg.trading_mode or "").upper() != "LIVE" or not self._past_square_off(now, cfg):
            return False
        if now.time() < _parse_hhmm(cfg.square_off_time):
            return False
        await self._square_off("EOD_SQUARE_OFF")
        if not self.positions and self.status == "RUNNING":
            self.status = "DAY_COMPLETED"
            self.halt_reason = f"Auto square-off at {cfg.square_off_time} IST"
            self._announce_down("DAY_COMPLETED", self.halt_reason)
        return self.status != "RUNNING"

    async def on_minute(self, now: dt.datetime, cfg: BotConfig, frame: pd.DataFrame) -> str:
        if self.status != "RUNNING":
            return ""
        if self._past_square_off(now, cfg):
            await self._square_off("EOD_SQUARE_OFF")
            if now.time() < _parse_hhmm(cfg.square_off_time):
                # Before the open: yesterday's books are closed, today has
                # not started. Wait for the session instead of ending it.
                self.last_signal = "market closed — no new orders until 09:20 IST"
                return self.last_signal
            if self.status != "DAY_COMPLETED" and not self.positions:
                self.status = "DAY_COMPLETED"
                self.halt_reason = f"Auto square-off at {cfg.square_off_time} IST"
                self._announce_down("DAY_COMPLETED", self.halt_reason)
            return self.halt_reason or "square-off"

        # No new position outside the cash session, in PAPER or LIVE. The
        # practice tape keeps moving on screen, but it does not trade.
        if not self._market_open(now):
            self.last_signal = "market closed — no new orders until 09:20 IST"
            symbol = (cfg.symbol or "").upper()
            if symbol:
                self._signals[symbol] = f"{symbol} {self.last_signal}"
            return self.last_signal

        # Opening-auction buffer.
        if now.time() < dt.time(9, 20):
            self.last_signal = "skipped — opening auction buffer (09:15–09:20)"
            return self.last_signal

        if frame is None or frame.empty:
            return ""
        symbol = (cfg.symbol or "").upper()
        self._focus = symbol
        turn = self._turn_now(symbol, frame, cfg)
        if uses_patterns(cfg):
            return await self._pattern_minute(symbol, frame, cfg, now)
        if uses_colour(cfg):
            return await self._colour_minute(symbol, frame, cfg, now)
        if uses_nth(cfg):
            return await self._nth_minute(symbol, frame, cfg, now)
        if flow_exit.only_mode(cfg):
            # Executed volume only (flow_exit.py): no cross, turn, join or re-entry opens a trade here (and an opposite
            # cross does not close one); `_flow_trigger_pass` enters, the stop / ticked exits / square-off close.
            if symbol in self.positions:
                text = f"{symbol} holding — executed volume only: the stop, the ticked exits or the square-off close it"
            else:
                text = f"{symbol} no order on the candle — executed volume only (entries come from the executed volume)"
            self._signals.setdefault(symbol, text)
            return text
        self._warn_upcoming(symbol, frame, cfg, now)
        # A cross that was already printed when the bot started, or when this
        # stock was armed, is skipped. The next cross on a newer closed bar
        # is the one that may trade. Being flat does not enter early.
        stale = self._cross_is_stale(symbol, frame)
        if stale and not join_trend.enabled(cfg) and not (turn is not None and turn_entry.entry_on(cfg)):
            text = f"{symbol} no order — that cross already printed, waiting for a new cross. {_filter_note(cfg)}"
            self._signals[symbol] = text
            self.last_signal = text
            return text
        # With join_trend on, an old cross is not traded as a cross; the running side may be joined below.
        signal, signal_frame = (None, None) if stale else _signal_on_unjudged_bars(frame, self._judged_bar.get(symbol))
        if uses_gap_mode(cfg):
            return await self._gap_minute(symbol, signal, signal_frame, frame, cfg, now)
        if (signal is None or signal_frame is None) and turn is not None and turn_entry.entry_on(cfg):
            text = await self._turn_minute(symbol, turn, frame, cfg, now)
            if text is not None:
                return text
        elif (signal is None or signal_frame is None) and symbol in self._turn_wait and turn_entry.entry_on(cfg):
            text = await self._turn_wait_minute(symbol, frame, cfg, now)
            if text is not None:
                return text
        if (signal is None or signal_frame is None) and symbol in self._late_pending:
            return await self._late_minute(symbol, frame, cfg, now)
        if signal is None or signal_frame is None:
            run = self._joinable(symbol, frame, cfg, now)
            if run is not None:
                return await self._join_minute(symbol, run, frame, cfg, now)
        if (signal is None or signal_frame is None) and symbol in self._reentry:
            text = await self._reentry_minute(symbol, frame, cfg, now)
            if text is not None:
                return text
        if (signal is None or signal_frame is None) and counter_candles.entry_on(cfg) and symbol not in self.positions:
            text = await self._counter_minute(symbol, frame, cfg, now)
            if text is not None:
                return text
        if signal is None or signal_frame is None:
            relation = _sma_side_text(frame)
            if symbol in self.positions:
                text = f"{symbol} holding"
            elif relation:
                text = (
                    f"{symbol} no order — {relation} already, waiting for a new cross. {_filter_note(cfg)}"
                )
            else:
                text = f"{symbol} no order — waiting for an SMA cross. {_filter_note(cfg)}"
            self._signals[symbol] = text
            self.last_signal = text
            return text
        self._late_pending.pop(symbol, None)
        self._reentry.pop(symbol, None)  # a fresh cross takes over from a waiting re-entry
        result = await self.apply_signal(signal, signal_frame, cfg, now)
        window = late_entry.window_min(cfg)
        if room_check.wait_min(cfg) > 0 and "Room to " in result:
            # Room and reward check: wait for the level to break or a retest from higher up (room_check.py).
            window = max(window, room_check.wait_min(cfg))
        self._late_window[symbol] = window
        if window > 0 and symbol not in self.positions and late_entry.refused_by_filter(signal, result):
            cross_ts = _closed_bar_ts(signal_frame) or _closed_bar_ts(frame) or 0
            want = "LONG" if signal == "BULLISH" else "SHORT"
            # Already alerted as refused; a later fill sends its own fill alert.
            self._late_pending[symbol] = Pending(want, int(cross_ts), alerted=True)
            result = f"{result} · late entry armed for {window} min"
            self._signals[symbol] = result
            self.last_signal = result
        return result

    async def _pressure_entry_pass(self, symbol: str, cfg: BotConfig, now: dt.datetime) -> None:
        """Most active stocks with `pressure_entry` AT_ARM: entered at once (no cross, colour or entry check, like a
        news entry) on the side whose buyers / sellers hold at least `pressure_entry_pct` % in a fresh read, once a day
        per stock. Market hours, the cut-off, the Trade list, caps, the loss lock and one LIVE bot per stock still
        apply (`direct_order`)."""
        symbol_cfg = _cfg_for(cfg, symbol)
        if pressure_exit.entry_mode(symbol_cfg) != "AT_ARM" or self.status != "RUNNING" or flow_exit.only_mode(symbol_cfg):
            return
        if not pressure_exit.from_most_active(trade_sources(symbol_cfg).get(symbol)):
            return
        day = now.date()
        if self._pe_done.get(symbol) == day or symbol in self.positions or symbol in self._pullback:
            return
        if not self._market_open(now) or now.time() < OPENING_BUFFER_END or now.time() >= _entry_cutoff(symbol_cfg):
            return
        if not self._still_armed(symbol):
            return
        level = pressure_exit.entry_pct(symbol_cfg)
        pick = pressure_exit.entry_side(symbol, now.timestamp(), level)
        if pick is None:
            note = f"{symbol} Most active entry waits for buyers or sellers at {level:g}% or more (a fresh scan read)"
            if self._pe_note.get(symbol) != note:
                self._pe_note[symbol] = note
                self._signals[symbol] = note
            return
        side, share, at = pick
        who = "buyers" if side == "LONG" else "sellers"
        why = f"{who} {share:g}% at {at}"
        if flow_exit.entry_on(symbol_cfg):
            # The executed volume check, when ticked, holds this entry too (it waits; asked again on the next pass).
            real = side if not getattr(symbol_cfg, "flip_orders", False) else ("SHORT" if side == "LONG" else "LONG")
            start, end = flow_exit.entry_span(
                now.timestamp(), flow_exit.entry_window(symbol_cfg), self._exit_minutes(symbol, symbol_cfg)
            )
            flow = flow_exit.entry_refusal(
                trade_flow.minutes(symbol, self._tapes.get(symbol), start, end), real,
                flow_exit.entry_pct(symbol_cfg), (end - start) // 60,
            )
            if flow:
                note = f"{symbol} Most active entry ({why}) waits — {flow}"
                if self._pe_note.get(symbol) != note:
                    self._pe_note[symbol] = note
                    self._signals[symbol] = note
                return
        try:
            result = await self.direct_order(
                symbol, "BULLISH" if side == "LONG" else "BEARISH", why=pressure_exit.ENTRY_REASON, note=why
            )
        except ForceRefused as exc:
            if "PENDING" in str(exc):
                return  # another order is in flight: asked again on the next pass
            result = f"{symbol} Most active entry refused — {exc}"
        self._pe_done[symbol] = day
        self._pe_note.pop(symbol, None)
        text = f"{result} — Most active entry ({why})"
        self._signals[symbol] = text
        self.last_signal = text

    async def _flow_trigger_pass(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> None:
        """Executed volume starts the trade (flow_exit.trigger_*): a flat armed stock is bought once buyers did the set %
        of the shares traded over the window (sold once sellers did), with the waiting orders as the check. Judged once
        per closed window end; everything else goes through apply_signal (every entry check, stop, flip, caps)."""
        symbol_cfg = _cfg_for(cfg, symbol)
        if not flow_exit.trigger_on(symbol_cfg) or self.status != "RUNNING":
            return
        start, end = flow_exit.entry_span(
            now.timestamp(), flow_exit.trigger_window(symbol_cfg), self._exit_minutes(symbol, symbol_cfg)
        )
        if symbol in self.positions or symbol in self._pullback:
            self._ft_note(symbol, end, "holding a trade (or a waiting entry) on this stock — no new entry")
            return
        if not self._market_open(now) or now.time() < OPENING_BUFFER_END or now.time() >= _entry_cutoff(symbol_cfg):
            self._ft_note(symbol, end, f"outside entry hours (09:20 to the cut-off {_entry_cutoff(symbol_cfg):%H:%M})")
            return
        if not self._still_armed(symbol):
            return
        tape = self._tapes.get(symbol)
        if self._ft_seen.get(symbol) == end:
            return
        if tape is None or len(tape) == 0 or int(pd.to_numeric(tape["ts"], errors="coerce").max()) < end - 60:
            return  # the last closed minute is not on the tape yet
        self._ft_seen[symbol] = end
        minutes = (end - start) // 60
        got = flow_exit.split(trade_flow.minutes(symbol, tape, start, end), minutes)
        level = flow_exit.trigger_pct(symbol_cfg)
        span_text = f"{dt.datetime.fromtimestamp(start, IST):%H:%M}–{dt.datetime.fromtimestamp(end, IST):%H:%M}"
        if got is None:
            self._signals[symbol] = f"{symbol} executed volume entry: too little volume to read {span_text}"
            self._ft_note(symbol, end, f"too little volume to read {span_text}")
            return
        buy, src = got
        side = flow_exit.trigger_side(buy, level)
        read = f"buyers {buy:g}% · sellers {round(100 - buy, 1):g}% executed {span_text} ({src})"
        if side is None:
            self._signals[symbol] = f"{symbol} executed volume entry waits for {level:g}% one way — {read}"
            self._ft_note(symbol, end, f"no order: needs {level:g}% one way", buy=buy, level=level, src=src)
            return
        refusal = flow_exit.book_refusal(symbol, side, now.timestamp(), flow_exit.trigger_book(symbol_cfg))
        if refusal:
            self._signals[symbol] = f"{symbol} executed volume {side} not taken — {refusal} ({read})"
            self._ft_note(symbol, end, f"{side} not taken — {refusal}", buy=buy, level=level, src=src, side=side)
            return
        enriched = enrich(frame, symbol_cfg.sma_fast, symbol_cfg.sma_slow, symbol_cfg.atr_period, getattr(symbol_cfg, "sma_medium", None))
        self._focus = symbol
        self.ltp = self._ltps.get(symbol, self.ltp)
        result = await self.apply_signal(
            "BULLISH" if side == "LONG" else "BEARISH", enriched, symbol_cfg, now, alert=False, why=flow_exit.TRIGGER_REASON
        )
        if result.startswith("blocked — order PENDING"):
            self._ft_seen.pop(symbol, None)
            return
        text = f"{result} — executed volume entry ({read})"
        self._signals[symbol] = text
        self.last_signal = text
        self._ft_note(symbol, end, result, buy=buy, level=level, src=src, side=side)

    FT_LOG_KEEP = 400  # decisions kept per stock (a day of 1-minute windows)

    def _ft_note(self, symbol: str, end: int, text: str, **read) -> None:
        """Keep what the executed volume entry decided for the window ending at `end` (display only): the chart quotes it."""
        log = self._ft_log.setdefault(symbol, [])
        if log and log[-1].get("end") == end and log[-1].get("text") == text:
            return
        entry = {"end": int(end), "text": text}
        entry.update({k: v for k, v in read.items() if v is not None})
        log.append(entry)
        if len(log) > self.FT_LOG_KEEP:
            del log[: len(log) - self.FT_LOG_KEEP]

    OG_LOG_KEEP = 400  # order-flow check readings kept per stock

    def _og_note(self, symbol: str, end: int, kind: str, text: str, **read) -> None:
        """Keep what the simple order-flow check read for the candle ending at `end` (display only): the chart quotes it."""
        log = self._og_log.setdefault(symbol, [])
        if log and log[-1].get("end") == end and log[-1].get("kind") == kind:
            log.pop()  # the same candle judged again (a later signal): the newest reading wins
        entry = {"end": int(end), "kind": kind, "text": text}
        entry.update({k: v for k, v in read.items() if v is not None})
        log.append(entry)
        if len(log) > self.OG_LOG_KEEP:
            del log[: len(log) - self.OG_LOG_KEEP]

    async def _always_in_pass(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> None:
        """Always in a trade (always_in.py): a flat armed stock is entered on the side the SMAs point to now.

        Asked once per closed candle while the entry checks say no, and again at once after any exit.
        """
        symbol_cfg = _cfg_for(cfg, symbol)
        if not always_in.enabled(symbol_cfg) or self.status != "RUNNING" or flow_exit.only_mode(symbol_cfg):
            return
        pos = self.positions.get(symbol)
        if pos is not None:
            self._always_held[symbol] = (pos.signal_direction, int(pos.trade_id))
            self._always_reverse.pop(symbol, None)
            return
        held = self._always_held.pop(symbol, None)
        if held is not None:
            # It was held at the last pass and is flat now: it just exited, so it is asked again at once.
            self._always_tried.pop(symbol, None)
            if always_in.reverse_on(symbol_cfg) and always_in.lost(self._closed_gross(held[1])):
                self._always_reverse[symbol] = always_in.opposite(held[0])
        if uses_gap_mode(symbol_cfg) or per_candle(symbol_cfg) or symbol in self._pullback:
            return
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or self._always_tried.get(symbol) == closed_ts:
            return
        if not self._market_open(now) or now.time() < dt.time(9, 20) or self._past_square_off(now, symbol_cfg):
            return
        if not self._still_armed(symbol):
            return
        enriched = enrich(frame, symbol_cfg.sma_fast, symbol_cfg.sma_slow, symbol_cfg.atr_period, getattr(symbol_cfg, "sma_medium", None))
        reverse = self._always_reverse.get(symbol) if always_in.reverse_on(symbol_cfg) else None
        want = reverse or always_in.side(enriched)
        if want is None:
            return
        self._always_tried[symbol] = int(closed_ts)
        self._focus = symbol
        self.ltp = self._ltps.get(symbol, self.ltp)
        sig = "BULLISH" if want == "LONG" else "BEARISH"
        why = always_in.REVERSE_REASON if reverse else always_in.ENTRY_REASON
        result = await self.apply_signal(sig, enriched, symbol_cfg, now, alert=False, why=why)
        if result.startswith("blocked — order PENDING"):
            self._always_tried.pop(symbol, None)
            return
        pos = self.positions.get(symbol)
        if pos is not None:
            self._always_held[symbol] = (pos.signal_direction, int(pos.trade_id))
            self._always_reverse.pop(symbol, None)
            why = (
                "reversed after a losing trade"
                if reverse
                else f"SMA {symbol_cfg.sma_fast} {'above' if want == 'LONG' else 'below'} SMA {symbol_cfg.sma_slow}"
            )
            text = f"{result} — always in ({want}: {why})"
        else:
            text = f"{symbol} always in: no {want} order yet — {result.split(' — ', 1)[-1]}"
        self._signals[symbol] = text
        self.last_signal = text

    async def _stack_entry_pass(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> None:
        """Three SMAs stacked with widening gaps (stack_entry.py): a flat armed stock is entered on the stack's side.

        Asked once per closed candle; each widening run enters at most once, and one the checks refuse is asked again
        on its next candle. Everything else goes through apply_signal (checks, stop, flip, caps, cut-off)."""
        symbol_cfg = _cfg_for(cfg, symbol)
        if not stack_entry.enabled(symbol_cfg) or self.status != "RUNNING" or flow_exit.only_mode(symbol_cfg):
            return
        if symbol in self.positions or uses_gap_mode(symbol_cfg) or per_candle(symbol_cfg) or symbol in self._pullback:
            return
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or self._stack_tried.get(symbol) == closed_ts:
            return
        if not self._market_open(now) or now.time() < dt.time(9, 20) or self._past_square_off(now, symbol_cfg):
            return
        if not self._still_armed(symbol):
            return
        self._stack_tried[symbol] = int(closed_ts)
        want, run, note = stack_entry.call(frame, symbol_cfg)
        if want is None:
            if stack_entry.only(symbol_cfg):
                self._signals[symbol] = f"{symbol} waits — {note}"
            return
        done = self._stack_done.get(symbol)
        if done is not None and done[0] == want and run is not None and run <= done[1]:
            return  # this widening run was already traded (it began at or before the candle of that entry)
        enriched = enrich(frame, symbol_cfg.sma_fast, symbol_cfg.sma_slow, symbol_cfg.atr_period, getattr(symbol_cfg, "sma_medium", None))
        self._focus = symbol
        self.ltp = self._ltps.get(symbol, self.ltp)
        sig = "BULLISH" if want == "LONG" else "BEARISH"
        result = await self.apply_signal(sig, enriched, symbol_cfg, now, alert=False, why=stack_entry.ENTRY_REASON)
        if result.startswith("blocked — order PENDING"):
            self._stack_tried.pop(symbol, None)
            return
        if symbol in self.positions or symbol in self._pullback:
            self._stack_done[symbol] = (want, int(closed_ts))
            text = f"{result} — {note}"
        else:
            text = f"{symbol} three-SMA entry: no {want} order yet — {result.split(' — ', 1)[-1]} ({note})"
        self._signals[symbol] = text
        self.last_signal = text

    async def _arm_entry_pass(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> None:
        """Enter when the Trend quality auto-arm arms a stock (arm_entry.py): the arm is the signal, so a flat stock is
        asked for an entry on the SMAs' side once per closed candle for `arm_entry_wait_min` minutes after it was first
        seen armed, once a day. Everything else goes through apply_signal (every entry check, stop, flip, caps, cut-off,
        one LIVE bot per stock); a check that says no is asked again on the next closed candle."""
        symbol_cfg = _cfg_for(cfg, symbol)
        if not arm_entry.enabled(symbol_cfg) or self.status != "RUNNING" or symbol in self._ae_done:
            return
        if not trend_trade.from_trend_quality(trade_sources(symbol_cfg).get(symbol)):
            return
        if not self._still_armed(symbol):
            return
        now_ts = now.timestamp()
        since = self._ae_since.setdefault(symbol, now_ts)
        if not arm_entry.in_window(symbol_cfg, since, now_ts):
            return
        if symbol in self.positions or symbol in self._pullback:
            return
        if not self._market_open(now) or now.time() < OPENING_BUFFER_END or now.time() >= _entry_cutoff(symbol_cfg):
            return
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or self._ae_tried.get(symbol) == closed_ts:
            return
        self._ae_tried[symbol] = int(closed_ts)
        enriched = enrich(frame, symbol_cfg.sma_fast, symbol_cfg.sma_slow, symbol_cfg.atr_period, getattr(symbol_cfg, "sma_medium", None))
        want, note = arm_entry.side(enriched)
        if want is None:
            text = f"{symbol} entry on arm: waiting — {note}"
            self._signals[symbol] = text
            return
        self._focus = symbol
        self.ltp = self._ltps.get(symbol, self.ltp)
        result = await self.apply_signal(
            "BULLISH" if want == "LONG" else "BEARISH", enriched, symbol_cfg, now, alert=False, why=arm_entry.ENTRY_REASON
        )
        if result.startswith("blocked — order PENDING"):
            self._ae_tried.pop(symbol, None)
            return
        if symbol in self.positions or symbol in self._pullback:
            self._ae_done.add(symbol)
            text = f"{result} — entered on the Trend quality arm ({note})"
        else:
            text = f"{symbol} entry on arm: no {want} order yet — {result.split(' — ', 1)[-1]} (asked again next candle)"
        self._signals[symbol] = text
        self.last_signal = text

    async def _setup_entry_pass(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> None:
        """Technical setups (setups.py): a flat armed stock is entered when a ticked setup fires on the closed candle.

        Asked once per closed candle; each setup event is traded at most once. Everything else goes through
        apply_signal (checks, stop, flip, caps, cut-off)."""
        symbol_cfg = _cfg_for(cfg, symbol)
        if not setups.enabled(symbol_cfg) or self.status != "RUNNING" or flow_exit.only_mode(symbol_cfg):
            return
        if symbol in self.positions or uses_gap_mode(symbol_cfg) or per_candle(symbol_cfg) or symbol in self._pullback:
            return
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or self._setup_tried.get(symbol) == closed_ts:
            return
        if not self._market_open(now) or now.time() < dt.time(9, 20) or self._past_square_off(now, symbol_cfg):
            return
        if not self._still_armed(symbol):
            return
        self._setup_tried[symbol] = int(closed_ts)
        enriched = enrich(frame, symbol_cfg.sma_fast, symbol_cfg.sma_slow, symbol_cfg.atr_period, getattr(symbol_cfg, "sma_medium", None))
        want, key, event, note = setups.call(enriched, symbol_cfg)
        if want is None:
            if setups.only(symbol_cfg):
                self._signals[symbol] = f"{symbol} waits — {note}"
            return
        done = self._setup_done.setdefault(symbol, set())
        if event in done:
            return  # this event was already traded today (the opening range gives each side once a day)
        self._focus = symbol
        self.ltp = self._ltps.get(symbol, self.ltp)
        sig = "BULLISH" if want == "LONG" else "BEARISH"
        result = await self.apply_signal(sig, enriched, symbol_cfg, now, alert=False, why=setups.REASON_PREFIX + key)
        if result.startswith("blocked — order PENDING"):
            self._setup_tried.pop(symbol, None)
            return
        if symbol in self.positions or symbol in self._pullback:
            done.add(event)
            text = f"{result} — {note}"
        else:
            text = f"{symbol} setup: no {want} order — {result.split(' — ', 1)[-1]} ({note})"
        self._signals[symbol] = text
        self.last_signal = text

    def _closed_gross(self, trade_id: int) -> float | None:
        """The P&L before charges of a closed trade row, or None while it is not closed / not found."""
        try:
            with session_factory()() as db:
                row = db.get(TradeLog, int(trade_id))
                if row is None or row.exit_time is None:
                    return None
                if row.gross_pnl is not None:
                    return float(row.gross_pnl)
                if row.exit_price is None or row.entry_price is None:
                    return None
                move = float(row.exit_price) - float(row.entry_price)
                return move * int(row.qty or 0) * (1 if (row.direction or "LONG") == "LONG" else -1)
        except Exception:  # noqa: BLE001 - bookkeeping only: no reverse when it cannot be read
            logger.exception("always in: could not read trade %s", trade_id)
            return None

    def _joinable(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> tuple[str, int] | None:
        """Today's morning trend to join (join_trend.py), or None."""
        if not join_trend.enabled(cfg) or symbol in self.positions or symbol in self._joined_today:
            return None
        start = join_trend.join_from(cfg, now)
        if now < start:
            return None
        run = join_trend.side_start(frame)
        # Only the run already going at the join time; a later cross is a normal cross.
        if run is None or run[1] >= int(start.timestamp()) or self._side_entered.get(symbol) == run:
            return None
        return run

    async def _join_minute(self, symbol: str, run: tuple[str, int], frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str:
        """Join a running trend: ask the usual entry path for the side the SMAs are already on."""
        direction = run[0]
        sig = "BULLISH" if direction == "LONG" else "BEARISH"
        result = await self.apply_signal(sig, frame, cfg, now, alert=False, why="JOIN_TREND")
        if result.startswith("blocked — order PENDING"):
            return result
        if result.startswith("opened"):
            self._joined_today.add(symbol)
            text = f"{result} — joined the morning {direction} trend"
        elif late_entry.refused_by_filter(sig, result):
            text = f"{symbol} waiting to join the morning {direction} trend — {result.split(' — ', 1)[-1]}"
        elif "no new entries after" in result or "trade cap" in result:
            # No later candle of today will do better.
            self._joined_today.add(symbol)
            text = f"{symbol} no order — gave up joining the {direction} trend today: {result}"
        else:
            text = f"{symbol} no order — {result}"
        self._signals[symbol] = text
        self.last_signal = text
        return text

    def _turn_now(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig) -> tuple[int, str, str] | None:
        """The SMA 9 turn printed on the newest closed candle (turn_entry.py), read once per candle; alerts once.

        The first candle read for a stock only sets the mark: a turn from before it was armed is old news."""
        if not turn_entry.watched(cfg):
            return None
        ts = _closed_bar_ts(frame)
        if ts is None:
            return None
        last = self._turn_seen.get(symbol)
        self._turn_seen[symbol] = ts
        if last is None:
            return None
        if last != ts:
            found = turn_entry.detect(frame.iloc[:-1], int(cfg.sma_fast), cfg)
            before = self._turn_last.get(symbol)
            span = ts - last if last and ts > last else 60
            if (
                found is not None
                and before is not None
                and before[0] == found[0]
                and ts - before[1] <= turn_entry.SAME_TURN_CANDLES * span
            ):
                found = None  # the same turn, read again a candle or two later (a U, then its V)
            if found is None:
                self._turn_hit.pop(symbol, None)
            else:
                self._turn_last[symbol] = (found[0], ts)
                self._turn_hit[symbol] = (ts, found[0], found[1])
                if turn_entry.alert_on(cfg):
                    bot = getattr(cfg, "bot_name", None) or f"Bot {self.bot_id}"
                    price = _finite(frame.iloc[-2].get("close"))
                    pos = self.positions.get(symbol)
                    held = pos.signal_direction if pos is not None else None
                    closed = frame.iloc[:-1]
                    away = turn_entry.toward_on(cfg) and not turn_entry.toward_cross(closed, found[0])
                    waits = (
                        held not in (None, found[0])
                        and turn_entry.exit_candle_on(cfg)
                        and not turn_entry.candle_against(heikin_ashi.view(frame, cfg, "exit").iloc[-2], held)
                    )
                    self._alert(
                        turn_entry.alert_text(
                            bot, symbol, found[0], found[1], price, turn_entry.entry_on(cfg), held=held, away=away, waits=waits
                        ),
                        kind="signal",
                    )
        hit = self._turn_hit.get(symbol)
        return hit if hit is not None and hit[0] == ts else None

    async def _turn_minute(
        self, symbol: str, turn: tuple[int, str, str], frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime
    ) -> str | None:
        """SMA 9 turn entry (turn_entry.py): order on the turn's side through the usual entry path, once per turn."""
        ts, want, note = turn
        if self._turn_done.get(symbol) == ts:
            return None
        held = self.positions.get(symbol)
        if held is not None and held.signal_direction == want:
            self._turn_done[symbol] = ts
            return None
        toward = not turn_entry.toward_on(cfg) or turn_entry.toward_cross(frame.iloc[:-1], want)
        if held is None and not toward:
            self._turn_done[symbol] = ts
            return self._say(symbol, f"{symbol} no order on the SMA {want} turn — it points away from the 9/21 cross ({note})")
        gap_no = turn_entry.gap_refusal(frame.iloc[:-1], want, cfg)
        if held is None and gap_no:
            self._turn_done[symbol] = ts
            return self._say(symbol, f"{symbol} no order on the SMA {want} turn — {gap_no} ({note})")
        if gap_no:
            toward = False  # against an open trade: close it, no reverse
        if held is not None and turn_entry.exit_candle_on(cfg) and not turn_entry.candle_against(
            heikin_ashi.view(frame, cfg, "exit").iloc[-2], held.signal_direction
        ):
            # The turn came on a candle of the trade's own colour: wait for one of the other colour to close.
            self._turn_done[symbol] = ts
            self._turn_wait[symbol] = (want, ts, note)
            colour = "red" if held.signal_direction == "LONG" else "green"
            return self._say(symbol, f"{symbol} holding {held.direction} — SMA 9 turned {want}, closes on the next {colour} candle ({note})")
        result = await self._turn_act(symbol, want, note, toward, frame, cfg, now)
        if result is not None and not result.startswith("blocked — order PENDING"):
            self._turn_done[symbol] = ts
        return result

    def _say(self, symbol: str, text: str) -> str:
        self._signals[symbol] = text
        self.last_signal = text
        return text

    async def _turn_act(
        self, symbol: str, want: str, note: str, toward: bool, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime
    ) -> str | None:
        """Act on a turn: open / close-and-reverse through apply_signal, or, for a turn away from the cross against
        an open trade, close it without a reverse (turn_entry.py)."""
        self._turn_wait.pop(symbol, None)
        held = self.positions.get(symbol)
        if held is not None and not toward:
            if not cross_exits(cfg):
                return self._say(symbol, f"{symbol} holding {held.direction} — SMA cross exit is off; the turn does not close it")
            await self._exit_now(cfg, self._exit_price(symbol, held), turn_entry.EXIT_REASON)
            why = turn_entry.gap_refusal(frame.iloc[:-1], want, cfg) or "it points away from the 9/21 cross"
            return self._say(symbol, f"{symbol} closed {held.direction} — SMA 9 turned {want}; no reverse, {why} ({note})")
        sig = "BULLISH" if want == "LONG" else "BEARISH"
        result = await self.apply_signal(sig, frame, cfg, now, alert=False, why=turn_entry.ENTRY_REASON)
        if result.startswith("blocked — order PENDING"):
            return result
        if result.startswith("opened") or result.startswith("reversed"):
            return self._say(symbol, f"{result} — {note}")
        return self._say(symbol, f"{symbol} no order on the SMA {want} turn ({note}): {result}")

    async def _turn_wait_minute(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str | None:
        """A turn against the open trade waiting for a candle of the other colour (turn_exit_candle). None = nothing
        to say."""
        want, since, note = self._turn_wait[symbol]
        held = self.positions.get(symbol)
        closed = frame.iloc[:-1]
        if held is None or held.signal_direction == want or closed.empty:
            self._turn_wait.pop(symbol, None)
            return None
        bar = closed.iloc[-1]
        if int(bar["ts"]) <= since:
            return None
        side = 1.0 if held.signal_direction == "LONG" else -1.0
        slope = turn_entry.slopes(closed, int(cfg.sma_fast), slope_exit.lookback(cfg)).iloc[-1]
        if not pd.isna(slope) and float(slope) * side >= slope_exit.vturn_turn_pct(cfg):
            self._turn_wait.pop(symbol, None)
            return self._say(symbol, f"{symbol} keeps its {held.direction} — SMA 9 swung back with the trade")
        if not turn_entry.candle_against(heikin_ashi.view(frame, cfg, "exit").iloc[-2], held.signal_direction):
            self._turn_wait[symbol] = (want, int(bar["ts"]), note)
            colour = "red" if held.signal_direction == "LONG" else "green"
            return self._say(symbol, f"{symbol} holding {held.direction} — still waiting for a {colour} candle to close (SMA 9 turned {want})")
        toward = not turn_entry.toward_on(cfg) or turn_entry.toward_cross(closed, want)
        if turn_entry.gap_refusal(closed, want, cfg):
            toward = False
        return await self._turn_act(symbol, want, note, toward, frame, cfg, now)

    async def _counter_minute(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str | None:
        """Early reversal entry (counter_candles.py): N candles against the SMAs' side, before the cross.

        None when there is no such run, so the usual "waiting" note is shown.
        """
        closed = frame.iloc[:-1]
        side_now = counter_candles.sma_side(closed)
        run = join_trend.side_start(frame)
        if side_now is None or run is None:
            return None
        want = counter_candles.against(side_now)
        key = (want, int(run[1]))
        if self._counter_done.get(symbol) == key:
            return None
        hit, note = counter_candles.run_towards(
            heikin_ashi.view(frame, cfg, "entry").iloc[:-1],
            want,
            counter_candles.entry_count(cfg),
            counter_candles.rule(cfg),
            counter_candles.need_fast(cfg),
        )
        if not hit:
            return None
        sig = "BULLISH" if want == "LONG" else "BEARISH"
        result = await self.apply_signal(sig, frame, cfg, now, alert=False, why="EARLY_REVERSAL")
        if result.startswith("blocked — order PENDING"):
            return result
        if result.startswith("opened"):
            self._counter_done[symbol] = key
            text = f"{result} — early reversal: {note}"
        else:
            text = f"{symbol} no order — early {want} reversal ({note}): {result}"
        self._signals[symbol] = text
        self.last_signal = text
        return text

    async def _reentry_minute(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str | None:
        """After a counter-candle exit: put the trade back on once a closed candle breaks the exit candle the
        trade's way, while the SMAs stay on its side (counter_candles.resumes). None = nothing to say."""
        side, run_ts, level, exit_ts = self._reentry[symbol]
        closed = frame.iloc[:-1]
        run = join_trend.side_start(frame)
        if symbol in self.positions or not counter_candles.reenter_on(cfg) or closed.empty:
            self._reentry.pop(symbol, None)
            return None
        if run is None or run[0] != side or int(run[1]) != run_ts:
            self._reentry.pop(symbol, None)  # the SMAs crossed back: no re-entry on this run
            return None
        used = self._reentry_used.get(symbol)
        done = used[1] if used and used[0] == run_ts else 0
        limit = counter_candles.reenter_max(cfg)
        if done >= limit:
            self._reentry.pop(symbol, None)
            return None
        bar = closed.iloc[-1]
        word = "below the exit candle's low" if side == "SHORT" else "above the exit candle's high"
        waiting = f"{symbol} out after counter candles — re-enters {side} on a candle closing {word} {level:.2f} ({done}/{limit} used)"
        if int(bar["ts"]) <= exit_ts:
            text = waiting
        else:
            hit, note = counter_candles.resumes(heikin_ashi.view(frame, cfg, "entry").iloc[-2], side, level)
            if not hit:
                text = waiting
            else:
                sig = "BULLISH" if side == "LONG" else "BEARISH"
                result = await self.apply_signal(sig, frame, cfg, now, alert=False, why="COUNTER_REENTRY")
                if result.startswith("blocked — order PENDING"):
                    return result
                if result.startswith("opened") or symbol in self._pullback:
                    # Opened, or waiting as a limit / pullback / entry-candle order: the re-entry is used.
                    self._reentry.pop(symbol, None)
                    self._reentry_used[symbol] = (run_ts, done + 1)
                    text = f"{result} — re-entry ({done + 1}/{limit}): {note}"
                else:
                    if "no new entries after" in result or "trade cap" in result:
                        self._reentry.pop(symbol, None)  # no later candle of today will do better
                    text = f"{symbol} no order — re-entry ({note}): {result}"
        self._signals[symbol] = text
        self.last_signal = text
        return text

    async def _late_minute(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str:
        """Late entry, once per closed candle: try a filter-refused cross again (late_entry.py)."""
        pending = self._late_pending[symbol]
        window = max(late_entry.window_min(cfg), self._late_window.get(symbol, 0))
        bar = frame.iloc[-2]
        gap = sma_gap_signed(bar.get("sma_9"), bar.get("sma_21"))
        action, note = late_entry.judge(
            pending.direction, pending.cross_ts, int(bar["ts"]), gap, window, candles_mod.candle_minutes(cfg)
        )
        if symbol in self.positions or window <= 0:
            action = "drop"
        if action == "drop":
            self._late_pending.pop(symbol, None)
            text = f"{symbol} holding" if symbol in self.positions else f"{symbol} no order — late entry dropped: {note}"
            self._signals[symbol] = text
            self.last_signal = text
            return text
        sig = "BULLISH" if pending.direction == "LONG" else "BEARISH"
        result = await self.apply_signal(sig, frame, cfg, now, alert=False, why="LATE_ENTRY")
        if result.startswith("blocked — order PENDING"):
            return result
        if late_entry.refused_by_filter(sig, result):
            text = f"{symbol} {pending.direction} late entry waiting ({note}) — {result.split(' — ', 1)[-1]}"
        else:
            self._late_pending.pop(symbol, None)
            text = f"{result} — late entry, {note}" if result.startswith("opened") else result
        self._signals[symbol] = text
        self.last_signal = text
        return text

    async def _pattern_minute(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str:
        """Candle-pattern entries (candle_patterns.py), once per closed candle of pattern_tf minutes.

        At the end of each pattern candle the open trade closes (CANDLE_END);
        then a bullish pattern buys and a bearish one sells short at the start
        of the next candle. Market hours, the cut-off, the Trade list, the caps,
        the entry filters, the stop and the flip all apply as for a cross.
        """
        tf = int(pattern_setting(cfg, "pattern_tf"))
        closed_ts = _closed_bar_ts(frame)
        at_end = closed_ts is not None and (tf == 1 or closes_bucket(closed_ts, tf))
        if at_end and symbol in self.positions:
            pos = self.positions[symbol]
            self._focus = symbol
            await self._exit_now(cfg, self._exit_price(symbol, pos), "CANDLE_END")
            if symbol in self.positions:
                text = f"{symbol} could not close at the candle end — {self.last_signal}"
                self._signals[symbol] = text
                return text
        call = pattern_call(frame, cfg)
        if call.side is None:
            text = f"{symbol} no order — {call.note}"
            self._signals[symbol] = text
            self.last_signal = text
            return text
        signal = "BULLISH" if call.side == "LONG" else "BEARISH"
        # No Telegram for a refused pattern: one can print on every candle.
        result = await self.apply_signal(signal, frame, cfg, now, alert=False, why="CANDLE_PATTERN")
        if result.startswith(("opened", "reversed")):
            result = f"{result} — {call.note}"
            self._signals[symbol] = result
            self.last_signal = result
        return result

    async def _colour_minute(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str:
        """Ride the candle colour (candle_patterns.colour_call), once per closed candle of pattern_tf minutes.

        A green candle buys and a red one sells at the start of the next candle. The trade is
        held while the candles keep its colour (a doji holds too); the first candle of the other
        colour closes it (COLOUR_TURN) and the other side opens at once. Market hours, the
        cut-off, the Trade list, the caps, the entry filters, the stop and the flip all apply as
        for a cross; after a stop-out the next candle's colour enters again.
        """
        # Heikin Ashi for entries only / exits only (heikin_ashi.py, ha_scope): each call reads its own candles.
        call = colour_call(frame, heikin_ashi.for_role(cfg, "entry"))
        pos = self.positions.get(symbol)
        entry_call = call
        if pos is not None and colour_exit.on(cfg):
            # The trade is judged by its own exit rule (colour_exit.py); entries keep the usual one.
            call = colour_call(frame, heikin_ashi.for_role(colour_exit.exit_cfg(cfg), "exit"))
        elif pos is not None and heikin_ashi.split(cfg):
            call = colour_call(frame, heikin_ashi.for_role(cfg, "exit"))
        why = "CANDLE_COLOUR"
        if pressure_exit.flip_on(cfg) and pressure_exit.from_most_active(trade_sources(cfg).get(symbol)):
            # Most active stocks (pressure_exit.py): buyers / sellers holding the set % overrule the colour, for the
            # exit rule's call and the entry's alike, so a flipped trade is held while they keep holding.
            level, now_ts = pressure_exit.flip_pct(cfg), self._now().timestamp()
            # The price must agree: the last closed candle's close on that side of today's VWAP.
            closed = frame.iloc[:-1] if frame is not None and len(frame) > 1 else None
            last_close = float(closed["close"].iloc[-1]) if closed is not None and len(closed) else None
            vwap = _session_vwap(closed) if closed is not None else None
            flow_level, flow = pressure_exit.flip_flow_pct(cfg), None
            if flow_level > 0 and closed is not None and len(closed):
                # Executed volume of the colour candle just closed (trade_flow.py): buyers' share of it.
                end = int(closed["ts"].iloc[-1]) + 60
                tf = max(1, int(pattern_setting(cfg, "pattern_tf") or 1))
                points = trade_flow.minutes(symbol, closed, end - tf * 60, end)
                if points:
                    flow = (trade_flow.share(points, "LONG"), trade_flow.source_word(points))

            def overruled(c):
                found = (pressure_exit.flip_side(symbol, c.side, now_ts, level, last_close, vwap, flow, flow_level)
                         if c.side is not None else None)
                return (replace(c, side=found[0], note=f"{c.note}; {found[1]}"), True) if found else (c, False)

            same = entry_call is call
            call, turned = overruled(call)
            entry_call = call if same else overruled(entry_call)[0]
            if turned:
                why = pressure_exit.FLIP_REASON
        waiting = self._pullback.get(symbol)
        if pos is None and waiting is not None and waiting.note == colour_pull.NOTE and call.side in (None, waiting.direction):
            # A colour entry already waits for its pullback (colour_pull.py): keep its level and its wait.
            side = "BUY" if (waiting.side or waiting.direction) == "LONG" else "SELL"
            text = f"{symbol} waiting to {side} at {waiting.limit:.2f} — colour pullback ({call.note})"
            self._signals[symbol] = text
            return text
        if call.side is None or (pos is not None and pos.signal_direction == call.side):
            text = f"{symbol} {'holding' if pos is not None else 'no order'} — {call.note}"
            self._signals[symbol] = text
            self.last_signal = text
            return text
        if pos is not None and recovery.on(cfg):
            # Recovery hold in candle-colour mode (recovery.py): a turn against a losing (or flat) trade holds it for its
            # recovery, judged on the colour candles; a winner turns as usual.
            if pos.recovery_loss is not None:
                text = f"{symbol} holding {pos.direction} — recovery hold since the earlier colour turn ({call.note})"
                self._signals[symbol] = text
                return text
            loss = recovery.loss_per_share(pos.direction, pos.entry_price, self._exit_price(symbol, pos))
            if loss >= 0:
                self._focus = symbol
                text = f"{symbol} {self._enter_recovery(pos, cfg, max(loss, 0.0), bar=_closed_bar_ts(self._exit_frame(symbol, cfg)))} ({call.note})"
                self._signals[symbol] = text
                self.last_signal = text
                return text
        if pos is not None:
            held = self._flow_hold(cfg, symbol, pos, "COLOUR_TURN")
            if held:
                # Executed volume set to confirm the exits (flow_exit.py): no close and no reverse on this candle.
                text = f"{symbol} holding {pos.direction} — {call.note}, but executed volume does not confirm it: {held}"
                self._signals[symbol] = text
                self.last_signal = text
                return text
            self._focus = symbol
            await self._exit_now(cfg, self._exit_price(symbol, pos), "COLOUR_TURN", gate=False)
            if symbol in self.positions:
                text = f"{symbol} could not close on the {call.note} — {self.last_signal}"
                self._signals[symbol] = text
                return text
            if (colour_exit.on(cfg) or heikin_ashi.split(cfg)) and entry_call.side != call.side:
                # Closed by the exit rule (or the exit's own candles, heikin_ashi.ha_scope); the other side opens only
                # when the entry rule asks for it too.
                text = f"{symbol} closed — exit rule: {call.note}; no new entry ({entry_call.note})"
                self._signals[symbol] = text
                self.last_signal = text
                return text
        signal = "BULLISH" if call.side == "LONG" else "BEARISH"
        # No Telegram for a refused candle: one closes every few minutes.
        result = await self.apply_signal(signal, frame, cfg, now, alert=False, why=why)
        if result.startswith(("opened", "reversed")):
            result = f"{result} — {call.note}"
            self._signals[symbol] = result
            self.last_signal = result
        return result

    async def _nth_minute(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str:
        """Second candle entries (nth_candle.py): the day's Nth candle colour, once per stock per day.

        When the Nth candle of the session closes (the bot's own candle is that size in this
        mode), green buys and red sells at the start of the next candle through apply_signal, so
        market hours, the cut-off, the Trade list, the caps, the entry filters, the stop and the
        flip all apply as for a cross. Nothing else opens a trade; the stop, trailing stop,
        target, the ticked exits and the square-off close it. A doji, a body under the floor or
        too little volume vs usual means no order that day.
        """
        call = nth_candle.call(frame, cfg, self._nth_done.get(symbol))
        if call.side is None:
            pos = self.positions.get(symbol)
            text = f"{symbol} {'holding' if pos is not None else 'no order'} — {call.note}"
            self._signals[symbol] = text
            self.last_signal = text
            return text
        self._nth_done[symbol] = call.day
        signal = "BULLISH" if call.side == "LONG" else "BEARISH"
        if nth_candle.skip_checks(cfg):
            # "Enter at once": no entry check, ADX or flip is read (direct_order); the safety rules still apply.
            try:
                result = await self.direct_order(symbol, signal, why=nth_candle.ENTRY_REASON, note=call.note)
            except ForceRefused as exc:
                result = f"{symbol} no order on the {call.note} — {exc}"
                self._signals[symbol] = result
                self.last_signal = result
                return result
            if result.startswith(("opened", "reversed")):
                result = f"{result} — {call.note}"
            self._signals[symbol] = result
            self.last_signal = result
            return result
        # No Telegram for a refused candle: the fill / refusal line says what happened.
        result = await self.apply_signal(signal, frame, cfg, now, alert=False, why=nth_candle.ENTRY_REASON)
        if result.startswith("blocked — order PENDING"):
            self._nth_done.pop(symbol, None)
            return result
        if result.startswith(("opened", "reversed")):
            result = f"{result} — {call.note}"
        else:
            result = f"{symbol} no order on the {call.note} — {result.split(' — ', 1)[-1]}"
        self._signals[symbol] = result
        self.last_signal = result
        return result

    async def _gap_minute(
        self,
        symbol: str,
        signal: str | None,
        signal_frame: pd.DataFrame | None,
        frame: pd.DataFrame,
        cfg: BotConfig,
        now: dt.datetime,
    ) -> str:
        """SMA gap mode, once per closed candle: a cross arms, the gap fires.

        An opposite cross still closes the open trade at once; the reverse
        waits for its own gap like any other entry (see gap_mode.py).
        """
        if signal is not None and signal_frame is not None:
            want = "LONG" if signal == "BULLISH" else "SHORT"
            pos = self.positions.get(symbol)
            # With the SMA cross exit off the trade is held (no close, no armed reverse).
            if pos is not None and pos.signal_direction != want and cross_exits(cfg):
                closed = await self._close_on_cross(signal, signal_frame, cfg, now)
                if symbol in self.positions:
                    return closed  # the close did not go through; do not arm the reverse
            if symbol not in self.positions:
                cross_ts = _closed_bar_ts(signal_frame) or _closed_bar_ts(frame) or 0
                self._gap_pending[symbol] = Pending(want, int(cross_ts))
        if signal is None and symbol not in self._gap_pending:
            run = self._joinable(symbol, frame, cfg, now)
            if run is not None:
                # Join the morning trend: its side arms the gap entry, once a day.
                self._joined_today.add(symbol)
                self._gap_pending[symbol] = Pending(run[0], _closed_bar_ts(frame) or run[1])
        pending = self._gap_pending.get(symbol)
        if pending is None or symbol in self.positions:
            self._gap_pending.pop(symbol, None)
            text = (
                f"{symbol} holding"
                if symbol in self.positions
                else f"{symbol} no order — gap mode waits for an SMA cross. {_filter_note(cfg)}"
            )
            self._signals[symbol] = text
            self.last_signal = text
            return text
        bar = frame.iloc[-2]
        gap = sma_gap_signed(bar.get("sma_9"), bar.get("sma_21"))
        action, note = judge_pending(cfg, pending, gap, int(bar["ts"]))
        if action == "enter":
            sig = "BULLISH" if pending.direction == "LONG" else "BEARISH"
            result = await self.apply_signal(sig, frame, cfg, now, alert=not pending.alerted, why="GAP_MODE")
            refused = result.startswith(f"{sig} ignored — ") and "no new entries after" not in result
            if refused or result.startswith(("blocked", "skipped")):
                # A ticked filter or ADX said no on this candle: keep waiting,
                # it may agree on a later one. Alert once per armed cross.
                pending.alerted = True
            else:
                self._gap_pending.pop(symbol, None)
            if result.startswith(("opened", "reversed")):
                result = f"{result} — {note}"
                self._signals[symbol] = result
                self.last_signal = result
            return result
        if action == "drop":
            self._gap_pending.pop(symbol, None)
            text = f"{symbol} no order — {note}"
        else:
            text = f"{symbol} {pending.direction} armed — {note}"
        self._signals[symbol] = text
        self.last_signal = text
        return text

    async def _close_on_cross(self, signal: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> str:
        """Gap mode: an opposite cross closes the trade but does not reverse yet."""
        pos = self.position
        if pos is None:
            return ""
        price = round_price(cfg.symbol, float(frame.iloc[-2]["close"]))
        async with self.lock:
            if self.inflight in IN_FLIGHT or self.inflight in ("PENDING", "TRANSIT"):
                self.last_signal = "blocked — order PENDING/TRANSIT"
                return self.last_signal
            self.inflight = "TRANSIT"
            try:
                await self._cancel_sl_verified(pos)
                await self._close_position(pos, self._market_price(cfg.symbol, price), "MA_CROSS", now, cfg)
                self.position = None
                text = f"closed on {signal} — gap mode waits for the gap before the reverse"
            except SlCancelFailed as exc:
                self._note_broker_block(exc)
                text = self.last_signal
            finally:
                self.inflight = None
        self.last_signal = text
        self._signals[(cfg.symbol or "").upper()] = text
        self._log_decision(signal, frame, cfg, now, text)
        if self._loss_breached(cfg):
            await self._stop_for_loss(cfg)
        return text

    async def _watch_gap_fade(self, cfg: BotConfig) -> None:
        """Once per closed candle: close a trade whose SMA gap has faded (gap mode)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not uses_gap_mode(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._frames.get(symbol)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart: the exchange stop id is unknown and
            # cannot be cancelled first. The stop and crosses still close it.
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        if closed_ts + 60 <= opened.timestamp():
            return  # that candle closed before the entry
        if pos.gap_bar == closed_ts:
            if bool(getattr(cfg, "gap_fade_intrabar", False)):
                await self._gap_fade_live(cfg, pos, symbol, frame)
            if self.position is pos and bool(getattr(cfg, "gap_fade_minute", False)):
                await self._gap_fade_minute(cfg, pos, symbol, frame, opened)
            return
        pos.gap_bar = closed_ts
        closes = frame["close"].iloc[:-1].astype(float)
        fast = closes.rolling(int(cfg.sma_fast)).mean()
        slow = closes.rolling(int(cfg.sma_slow)).mean()
        gap = sma_gap_signed(fast.iloc[-1], slow.iloc[-1])
        if gap is None:
            return
        note = judge_exit(cfg, pos.signal_direction, gap, pos.gap_prev, pos.gap_state)
        pos.gap_prev = gap
        if note is None:
            return
        ok, why = fade_confirmed(cfg, pos.signal_direction, float(closes.iloc[-1]), _finite(slow.iloc[-1]), pos.gap_state)
        if not ok:
            # A pullback, not a reversal yet: hold and judge the next closed candle.
            self._signals[symbol] = f"{symbol} holding — {note}, but {why}"
            return
        self._signals[symbol] = f"{symbol} gap exit — {note}"
        await self._exit_now(cfg, self.ltp, "GAP_FADE")

    async def _gap_fade_live(self, cfg: BotConfig, pos: OpenPosition, symbol: str, frame: pd.DataFrame) -> None:
        """gap_fade_intrabar: judge the fade on the live price, about once a second.

        The live price stands in for the forming candle's close, so the gap is
        read "as if this second closed the candle". The closed-candle state
        (armed, widest gap, narrowing run) is only probed on a copy, never
        changed; the next closed candle updates it as usual.
        """
        if pos.gap_prev is None or self.ltp <= 0 or frame is None or len(frame) < 2:
            return
        now_s = self._now().timestamp()
        seen = getattr(self, "_live_fade_at", None)
        if seen is None:
            seen = self._live_fade_at = {}
        if now_s - seen.get(symbol, 0.0) < 1.0:
            return
        seen[symbol] = now_s
        await self._gap_fade_probe(cfg, pos, symbol, frame, float(self.ltp), "the live price")

    async def _gap_fade_minute(
        self, cfg: BotConfig, pos: OpenPosition, symbol: str, frame: pd.DataFrame, opened: dt.datetime
    ) -> None:
        """gap_fade_minute: judge the fade on each closed 1-minute candle inside a longer bot candle.

        The 1-minute close stands in for the forming candle's close, as the live
        price does for gap_fade_intrabar, but it comes from the Groww 1-minute
        history, so it also works after hours and in replays. Once per minute.
        """
        tape = self._tapes.get(symbol)
        if pos.gap_prev is None or tape is None or len(tape) < 2 or frame is None or len(frame) < 2:
            return
        minute = tape.iloc[-2]  # the last closed 1-minute candle (the tape's last row is forming)
        minute_ts = int(minute["ts"])
        if minute_ts < int(frame.iloc[-1]["ts"]) or minute_ts + 60 <= opened.timestamp():
            return  # not inside the forming bot candle (a 1-minute bot), or before the entry
        seen = getattr(self, "_minute_fade_at", None)
        if seen is None:
            seen = self._minute_fade_at = {}
        if seen.get(symbol) == minute_ts:
            return
        seen[symbol] = minute_ts
        price = _finite(minute.get("close"))
        if price is None or price <= 0:
            return
        when = dt.datetime.fromtimestamp(minute_ts + 60, IST).strftime("%H:%M")
        await self._gap_fade_probe(cfg, pos, symbol, frame, price, f"the {when} 1-minute close")

    async def _gap_fade_probe(
        self, cfg: BotConfig, pos: OpenPosition, symbol: str, frame: pd.DataFrame, price: float, source: str
    ) -> None:
        """Read the gap as if `price` closed the forming candle; exit on a fade.

        The closed-candle state (armed, widest gap, narrowing run) is only probed
        on a copy, never changed; the next closed candle updates it as usual.
        """
        need = int(cfg.sma_slow) + 2
        closes = pd.Series([*frame["close"].iloc[:-1].astype(float).tail(need).tolist(), price])
        fast = closes.rolling(int(cfg.sma_fast)).mean().iloc[-1]
        slow = closes.rolling(int(cfg.sma_slow)).mean().iloc[-1]
        gap = sma_gap_signed(fast, slow)
        if gap is None:
            return
        probe = dict(pos.gap_state)
        note = judge_exit(cfg, pos.signal_direction, gap, pos.gap_prev, probe)
        if note is None:
            return
        ok, why = fade_confirmed(cfg, pos.signal_direction, price, _finite(slow), probe)
        if not ok:
            self._signals[symbol] = f"{symbol} holding — {note} on {source}, but {why}"
            return
        self._signals[symbol] = f"{symbol} gap exit on {source} — {note}"
        await self._exit_now(cfg, self.ltp, "GAP_FADE")

    def _log_decision(self, signal: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime, decision: str, note: str = "") -> None:
        """Write the closed-candle readings once per entry evaluation.

        A failure here must not change the order. The report is diagnostic.
        """
        try:
            side = "LONG" if signal == "BULLISH" else "SHORT"
            action = "BUY" if side == "LONG" else "SELL"
            snap = closed_technical_snapshot(frame)
            if side == "LONG":
                rsi_min = float(_or_default(getattr(cfg, "rsi_long_min", None), 40.0))
                rsi_max = float(_or_default(getattr(cfg, "rsi_long_max", None), 70.0))
            else:
                rsi_min = float(_or_default(getattr(cfg, "rsi_short_min", None), 30.0))
                rsi_max = float(_or_default(getattr(cfg, "rsi_short_max", None), 60.0))
            logger.info(
                "\n%s",
                format_signal_report(
                    symbol=(cfg.symbol or "").upper(),
                    evaluated_at=now.strftime("%Y-%m-%d %H:%M:%S IST"),
                    action=action,
                    snap=snap,
                    use_vwap=bool(getattr(cfg, "use_vwap", False)),
                    use_volume=bool(getattr(cfg, "use_volume", False)),
                    volume_multiple=float(getattr(cfg, "volume_min_ratio", 1.0) or 1.0),
                    use_rsi=bool(getattr(cfg, "use_rsi", False)),
                    rsi_min=rsi_min,
                    rsi_max=rsi_max,
                    decision=decision,
                    note=note,
                ),
            )
        except Exception:  # noqa: BLE001
            logger.exception("signal report failed")

    def _entry_checks(
        self, signal: str, frame: pd.DataFrame, cfg, *, focus: str, tape, waits: bool, price: float | None,
        record: bool = True, fib_waits: bool = False,
    ) -> tuple[bool, str | None]:
        """The ADX gate and every ticked entry check for `signal` on this stock: (ADX blocks, why the checks refuse or
        None). Shared by apply_signal and the auto-arm's "would the bot trade it now?" (ready_refusal). `waits` =
        the entry waits as a pullback / candle order (the live SMA re-check is then judged on each price instead);
        `record` keeps the order-flow reading for the chart (off for a dry check); `fib_waits` = a Fibonacci pullback
        order waits, so the Fibonacci zone check is not read (fibonacci.py)."""
        want = "LONG" if signal == "BULLISH" else "SHORT"
        curr = frame.iloc[-2]
        adx = _finite(curr.get("adx_14"))
        adx_blocks_entry = bool(cfg.use_adx_filter) and (adx is None or adx < float(cfg.adx_threshold))
        entry_block = _entry_block(
            frame, "LONG" if signal == "BULLISH" else "SHORT", cfg, skip=("fib",) if fib_waits else ()
        )
        if small_colour.entry_on(cfg):
            # Smaller-candle colours (small_colour.py): the last N smaller candles must be the trade's colour.
            small = small_colour.entry_reason(
                tape, "LONG" if signal == "BULLISH" else "SHORT", cfg,
                self._exit_minutes(focus, cfg),
            )
            if small:
                entry_block = f"{entry_block}; {small}" if entry_block else small
        if pattern_check.entry_on(cfg):
            # Candle patterns as an entry check (pattern_check.py): a pattern of the signal's side on one of the last
            # closed pattern candles.
            pattern = pattern_check.entry_reason(
                tape, "LONG" if signal == "BULLISH" else "SHORT", cfg,
                self._exit_minutes(focus, cfg),
            )
            if pattern:
                entry_block = f"{entry_block}; {pattern}" if entry_block else pattern
        if indicator_lib.entry_on(cfg):
            # Groww's chart indicators (indicator_lib.py): every ticked one must agree with the signal's side on the
            # closed signal candle.
            chart = indicator_lib.entry_reason(frame.iloc[:-1], "LONG" if signal == "BULLISH" else "SHORT", cfg)
            if chart:
                entry_block = f"{entry_block}; {chart}" if entry_block else chart
        if index_check.on(cfg):
            # Nifty direction (index_check.py): the market must go the signal's way.
            market = index_check.entry_reason(
                self._index_tape, "LONG" if signal == "BULLISH" else "SHORT", cfg, self._exit_minutes(focus, cfg),
            )
            if market:
                entry_block = f"{entry_block}; {market}" if entry_block else market
        only_flow = flow_exit.only_mode(cfg)
        if flow_exit.entry_on(cfg) and not only_flow:
            # Executed volume (flow_exit.py): the real order's own side must have done the set % of the shares traded.
            # Not read in "Executed volume only" mode: its own % and window already decide (one rule, no duplicate).
            side = "LONG" if signal == "BULLISH" else "SHORT"
            if getattr(cfg, "flip_orders", False):
                side = "SHORT" if side == "LONG" else "LONG"
            start, end = flow_exit.entry_span(
                self._now().timestamp(), flow_exit.entry_window(cfg), self._exit_minutes(focus, cfg)
            )
            points = trade_flow.minutes(focus or "", tape, start, end)
            flow = flow_exit.entry_refusal(points, side, flow_exit.entry_pct(cfg), (end - start) // 60)
            if flow:
                entry_block = f"{entry_block}; {flow}" if entry_block else flow
        if order_gate.entry_on(cfg):
            # Simple order-flow check (order_gate.py): the real order's side, executed in the last closed exit candle
            # and / or waiting in a fresh Most active read, each at least its typed %.
            side = "LONG" if signal == "BULLISH" else "SHORT"
            if getattr(cfg, "flip_orders", False):
                side = "SHORT" if side == "LONG" else "LONG"
            symbol = (focus or "").upper()
            reading = order_gate.read(
                symbol, side, tape, self._now().timestamp(), self._exit_minutes(focus, cfg)
            )
            allowed, note = order_gate.entry_verdict(cfg, reading, backtest=self.is_backtest)
            if record:
                self._og_note(
                    symbol, reading.end, "entry",
                    f"{'BUY' if side == 'LONG' else 'SELL'} {'allowed' if allowed else 'refused, waits'} — {note}",
                    exec=reading.exec_pct, wait=reading.wait_pct, side=side, ok=allowed,
                )
            if not allowed:
                gate = f"order-flow check: {note}"
                entry_block = f"{entry_block}; {gate}" if entry_block else gate
        if not waits and live_sma.on(cfg):
            # Live SMA re-check (live_sma.py): the order goes now, so the SMAs must agree on the live price too.
            # A waiting order is judged on every price instead (_watch_pullbacks).
            live = live_sma.refusal(frame, price, want, cfg)
            if live:
                entry_block = f"{entry_block}; {live}" if entry_block else live
        # Waiting orders are never read in "Executed volume only" mode (as its label says).
        if not only_flow and pressure_exit.entry_mode(cfg) != "OFF" and pressure_exit.from_most_active(
            trade_sources(cfg).get((focus or "").upper())
        ):
            # Most active stocks (pressure_exit.py): the order's own side must still hold at least the set %.
            real = "LONG" if signal == "BULLISH" else "SHORT"
            if getattr(cfg, "flip_orders", False):
                real = "SHORT" if real == "LONG" else "LONG"
            held = pressure_exit.entry_refusal(
                focus or "", real, self._now().timestamp(), pressure_exit.entry_pct(cfg)
            )
            if held:
                entry_block = f"{entry_block}; {held}" if entry_block else held

        return adx_blocks_entry, entry_block

    async def ready_verdict(self, symbol: str, side: str | None = None, cfg=None, cross_within: int = 0) -> dict:
        """`ready_read` on the stock's candles from the bot's quote client (`side` None = the bot's own signal's)."""
        symbol = (symbol or "").upper()
        try:
            ltp, tape, _ = await self.broker.refresh(symbol)
        except Exception as exc:  # noqa: BLE001
            return {"side": None, "ready": False, "signal": None, "price": None,
                    "why": f"could not read {symbol}'s candles ({str(exc).strip() or type(exc).__name__})"[:200]}
        return self.ready_read(symbol, tape, ltp, side=side, cfg=cfg, cross_within=cross_within)

    async def ready_order(self, symbol: str, cross_within: int = 0, why: str = "BOT_READY") -> str:
        """The Bot-ready scan's "Enter as soon as it is armed" (bot_scan.py): read the stock once more on the bot's own
        quotes (`ready_verdict`: its entry signal and every ticked entry check, market hours, cut-off, trade cap) and,
        only when it is still ready, enter at once on the signal's side through `direct_order` (the flip setting
        applies, as on the bot's own signal). Refused (ForceRefused, the stock stays armed for the bot's own signal)
        when the bot is not RUNNING, already holds the stock, or a check no longer agrees."""
        name = (symbol or "").upper().strip()
        if self.status != "RUNNING":
            raise ForceRefused(f"the bot is {self.status.lower()}, so no order (the stock stays armed)")
        if name in self.positions:
            raise ForceRefused(f"{name} is already held")
        verdict = await self.ready_verdict(name, None, cross_within=cross_within)
        if not verdict.get("ready") or verdict.get("side") not in ("LONG", "SHORT"):
            raise ForceRefused(f"no longer ready — {verdict.get('why') or 'no signal'}")
        signal = "BULLISH" if verdict["side"] == "LONG" else "BEARISH"
        return await self.direct_order(
            name, signal, why=why, note=f"every entry check passed ({verdict.get('signal') or 'signal'})", flip=True,
        )

    async def ready_refusal(self, symbol: str, side: str) -> str | None:
        """Would this bot trade `symbol` on `side` (LONG / SHORT) right now? None = yes, else why not. A dry check, no
        order: its own entry signal (the three-SMA stack when that entry is on, else the SMAs pointing that way) and
        every ticked entry check (ADX and the rest, as apply_signal reads them) on the stock's own candles from the
        bot's quote client (live: Groww; a replay: its own feed). The Trend quality auto-arm asks it before arming
        (arm_strong_ready, auto_arm.py), so a stock armed is one the bot trades at once."""
        symbol = (symbol or "").upper()
        try:
            ltp, tape, _ = await self.broker.refresh(symbol)
        except Exception as exc:  # noqa: BLE001
            return f"could not read {symbol}'s candles ({str(exc).strip() or type(exc).__name__})"[:200]
        return self.ready_read(symbol, tape, ltp, side=side)["why"]

    def ready_read(self, symbol: str, tape, ltp: float | None = None, side: str | None = None, cfg=None,
                   hours: bool = True, cross_within: int = 0) -> dict:
        """The bot's own verdict on `symbol` from its 1-minute candles `tape` (no Groww call, no order): {"side",
        "ready", "why", "signal", "price"}. `side` None = the side the bot's entry signal points to; given, the signal
        must point that way. `cfg` = the bot's settings row already loaded (the Bot-ready scan loads it once per pass).
        `hours` False leaves the market-hours / cut-off / trade-cap lines out (a scan after hours still reads the
        candles). The signal follows the bot's entry mode: candle colour = the last closed colour candle
        (colour_force.side: candles in a row, body, Heikin Ashi), candle pattern = a trading pattern on the last closed
        pattern candle, second candle = the day's Nth candle just closed, three-SMA entry = the stack widening, else
        the SMAs' side; `cross_within` N > 0 (plain SMA signal only) also asks that the SMAs crossed to that side within
        the last N closed candles (`cross_age` in the answer). Gap mode and executed-volume-only bots are not read.
        Read-only: nothing is kept, changed or ordered."""
        symbol = (symbol or "").upper()
        out = {"side": None, "ready": False, "why": None, "signal": None, "price": None}

        def no(why: str) -> dict:
            out["why"] = str(why)[:240]
            return out

        want = None
        if side is not None:
            want = "LONG" if str(side).upper() in ("LONG", "UP", "BUY") else "SHORT"
            out["side"] = want
        cfg = _cfg_for(cfg if cfg is not None else self.load_config(), symbol)
        now = self._now()
        if hours:
            if not self._market_open(now):
                return no("the market is closed")
            if now.time() < OPENING_BUFFER_END:
                return no("before 09:20")
            if now.time() >= _entry_cutoff(cfg):
                return no("past the bot's entry cut-off")
            if self.trades_today >= int(cfg.max_trades_per_day or 0) > 0:
                return no("the bot's trade cap for the day is reached")
        if uses_gap_mode(cfg) or flow_exit.only_mode(cfg):
            if want is not None:
                out["ready"] = True  # these modes open trades on their own trigger, not read here: the arm goes ahead
                return out
            return no("this bot's entry mode (gap mode / executed volume only) is not read by this check")
        if tape is None or getattr(tape, "empty", True):
            return no(f"no candles for {symbol} yet")
        frame = resample(tape, candle_minutes(cfg, stock_overrides(cfg, symbol)))
        if len(frame) < 3:
            return no("not enough candles yet")
        enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        curr = enriched.iloc[-2]
        out["price"] = _finite(float(ltp)) if ltp else _finite(curr.get("close"))
        if _finite(curr.get("atr_14")) is None:
            return no("ATR not ready")

        def against(got: str, what: str) -> dict:
            return no(f"{what} points {'up' if got == 'LONG' else 'down'}, the trend {'up' if want == 'LONG' else 'down'}")

        if uses_colour(cfg):
            # Candle colour entries: the last closed colour candle (candles in a row, body, Heikin Ashi all apply).
            called, note = colour_force.side(enriched, cfg)
            got = {"BULLISH": "LONG", "BEARISH": "SHORT"}.get(called)
            out["signal"] = f"candle colour: {note}"
            if got is None:
                return no(f"no candle colour to enter on: {note}")
            if want is not None and got != want:
                return against(got, "the candle colour")
        elif uses_patterns(cfg):
            # Candle pattern entries: a trading pattern on the last closed pattern candle.
            call = pattern_call(last_closed_cut(enriched, int(pattern_setting(cfg, "pattern_tf"))), cfg)
            got = call.side
            out["signal"] = f"candle pattern: {call.note}"
            if got is None:
                return no(f"no candle pattern to enter on: {call.note}")
            if want is not None and got != want:
                return against(got, "the candle pattern")
        elif uses_nth(cfg):
            # Second candle entries: only while the day's Nth candle is the last closed one.
            call = nth_candle.call(enriched, cfg, self._nth_done.get(symbol))
            got = call.side
            out["signal"] = f"second candle: {call.note}"
            if got is None:
                return no(call.note)
            if want is not None and got != want:
                return against(got, "the day's candle")
        elif stack_entry.enabled(cfg):
            got, _run, note = stack_entry.call(frame, cfg)
            out["signal"] = f"three-SMA entry: {note}"
            if got is None:
                return no(f"three-SMA entry not ready: {note}")
            if want is not None and got != want:
                return no(f"the three SMAs point {'up' if got == 'LONG' else 'down'}, the trend {'up' if want == 'LONG' else 'down'}")
        else:
            got, note = arm_entry.side(enriched)
            out["signal"] = note
            if got is None:
                return no(note)
            if want is not None and got != want:
                return no(f"SMA fast is {'above' if got == 'LONG' else 'below'} slow, against the trend")
            if int(cross_within or 0) > 0:
                # "Only a fresh cross": the SMAs went to this side within the last N closed candles.
                age = arm_entry.side_age(enriched)
                out["cross_age"] = age
                if age is None:
                    return no(f"{note}, but no cross is on the candles read")
                out["signal"] = f"{note}, crossed {age} candle(s) ago"
                if age > int(cross_within):
                    return no(f"the SMAs crossed {age} candles ago (asked: within {int(cross_within)})")
        want = got
        out["side"] = want
        signal = "BULLISH" if want == "LONG" else "BEARISH"
        price = float(ltp) if ltp else float(curr["close"])
        adx_blocks, block = self._entry_checks(
            signal, enriched, cfg, focus=symbol, tape=tape, waits=False, price=price, record=False,
        )
        if adx_blocks:
            adx = _finite(curr.get("adx_14"))
            return no(f"ADX {adx:.1f} below {float(cfg.adx_threshold):g}" if adx is not None else "ADX not formed")
        if block:
            return no(block)
        out["ready"] = True
        return out

    async def apply_signal(
        self,
        signal: str,
        frame: pd.DataFrame,
        cfg: BotConfig,
        now: dt.datetime,
        alert: bool = True,
        pullback_at: PullbackOrder | None = None,
        why: str = "SMA_CROSS",
    ) -> str:
        """Stop-and-reverse on a closed-candle cross. Returns a short status.

        `why` is the entry reason saved on the trade (ENTRY_REASONS).

        `pullback_at` makes the entry wait at that level whatever the candle's height
        (a breakout arrival, breakout.py); a flipped stock still orders at once.
        """
        self._focus = (cfg.symbol or "").upper()
        curr = frame.iloc[-2]
        atr = _finite(curr.get("atr_14"))
        if atr is None or atr <= 0:
            text = "skipped — ATR not ready"
            self.last_signal = text
            if self._focus:
                self._signals[self._focus] = text
            self._log_decision(signal, frame, cfg, now, text)
            self._note_skip(signal, frame, now, text, why, cfg)
            return text
        cross_price = round_price(cfg.symbol, float(curr["close"]))
        want = "LONG" if signal == "BULLISH" else "SHORT"
        # A new signal replaces any entry still waiting for its pullback.
        self._pullback.pop(self._focus, None)
        pullback = None
        if pullback_at is not None and not flips_orders(cfg):
            pullback = pullback_at
        elif per_candle(cfg):
            # Candle patterns / colour order at the start of the next candle: no waiting entry, unless the colour entry
            # waits for a pullback inside the colour candle that confirmed it (colour_pull.py).
            if uses_colour(cfg) and colour_pull.on(cfg):
                real = _opposite(want) if flips_orders(cfg) else want
                tf = int(pattern_setting(cfg, "pattern_tf") or 1)
                found = colour_pull.level(self._exit_frame(self._focus, cfg), real, cfg, int(cfg.sma_fast))
                if found is not None:
                    span = tf * 60
                    pullback = PullbackOrder(
                        direction=want,
                        limit=round_price(cfg.symbol, found[0]),
                        cross_price=cross_price,
                        atr=atr,
                        # Expiry is judged on the 1-minute frame: anchored on the signal candle's last minute, so
                        # `candles` more colour candles must close before the wait is over.
                        signal_ts=found[1] + span - 60,
                        span_sec=span,
                        candles=colour_pull.candles(cfg),
                        side=real,
                        note=colour_pull.NOTE,
                        why=why,
                        market_after=colour_pull.market_after(cfg),
                    )
        elif extreme_entry.applies(cfg):
            # Candle-extreme limit (extreme_entry.py), judged on the side the real order goes.
            real = _opposite(want) if flips_orders(cfg) else want
            found = extreme_entry.levels(curr, real, cfg)
            if found is not None:
                span = int(frame.iloc[-1]["ts"]) - int(curr["ts"]) if len(frame) >= 2 else 0
                pullback = PullbackOrder(
                    direction=want,
                    limit=round_price(cfg.symbol, found[0]),
                    cross_price=cross_price,
                    atr=atr,
                    signal_ts=int(curr["ts"]),
                    span_sec=span if span > 0 else 60,
                    candles=extreme_entry.expiry(cfg),
                    side=real,
                    invalid_at=found[1],
                    sma_side=extreme_entry.sma_side(curr),
                    cancel_on_cross=extreme_entry.cancel_on_cross(cfg),
                    note="candle extreme",
                    why=why,
                )
        elif tall_pullback.on(cfg) and not flips_orders(cfg):
            plan = tall_pullback.plan(curr, want, atr, cfg)
            if plan is not None:
                span = int(frame.iloc[-1]["ts"]) - int(curr["ts"]) if len(frame) >= 2 else 0
                pullback = PullbackOrder(
                    direction=want,
                    limit=round_price(cfg.symbol, plan.limit),
                    cross_price=cross_price,
                    atr=atr,
                    signal_ts=int(curr["ts"]),
                    span_sec=span if span > 0 else 60,
                    candles=tall_pullback.expiry(cfg),
                    why=why,
                )
        if pullback is None and fibonacci.pull_on(cfg) and not per_candle(cfg):
            # Wait for a Fibonacci pullback (fibonacci.py): the entry waits at a retracement of the last swing on the
            # real order's side; dropped once the price breaks the swing's start. No swing = it goes as usual.
            real = _opposite(want) if flips_orders(cfg) else want
            plan = fibonacci.pull_plan(frame, real, cfg)
            if plan is not None:
                span = int(frame.iloc[-1]["ts"]) - int(curr["ts"]) if len(frame) >= 2 else 0
                pullback = PullbackOrder(
                    direction=want,
                    limit=round_price(cfg.symbol, plan[0]),
                    cross_price=cross_price,
                    atr=atr,
                    signal_ts=int(curr["ts"]),
                    span_sec=span if span > 0 else 60,
                    candles=fibonacci.pull_candles(cfg),
                    side=real,
                    invalid_at=plan[1],
                    sma_side=extreme_entry.sma_side(curr),
                    cancel_on_cross=True,
                    note=fibonacci.NOTE,
                    why=why,
                )
        if pullback is None and day_extreme.on(cfg) and not per_candle(cfg):
            # Day-extreme guard (day_extreme.py): a buy at today's high / a sell at today's low waits for a pullback.
            real = _opposite(want) if flips_orders(cfg) else want
            found = day_extreme.plan(frame.iloc[:-1], real, cfg)
            if found is not None:
                span = int(frame.iloc[-1]["ts"]) - int(curr["ts"]) if len(frame) >= 2 else 0
                pullback = PullbackOrder(
                    direction=want,
                    limit=round_price(cfg.symbol, found[0]),
                    cross_price=cross_price,
                    atr=atr,
                    signal_ts=int(curr["ts"]),
                    span_sec=span if span > 0 else 60,
                    candles=day_extreme.candles(cfg),
                    side=real,
                    sma_side=extreme_entry.sma_side(curr),
                    cancel_on_cross=True,
                    note=day_extreme.NOTE,
                    why=why,
                )
        if pullback is None and entry_candle.on(cfg) and not per_candle(cfg):
            # Entry-candle colour check (entry_candle.py): wait inside the forming candle for the trade's colour.
            real = _opposite(want) if flips_orders(cfg) else want
            span = int(frame.iloc[-1]["ts"]) - int(curr["ts"]) if len(frame) >= 2 else 0
            pct = entry_candle.margin_pct(cfg)
            opened_at = _finite(frame.iloc[-1].get("open")) or float(curr["close"])
            pullback = PullbackOrder(
                direction=want,
                limit=round_price(cfg.symbol, entry_candle.level(opened_at, real, pct)),
                cross_price=cross_price,
                atr=atr,
                signal_ts=int(curr["ts"]),
                span_sec=span if span > 0 else 60,
                candles=entry_candle.max_candles(cfg),
                side=real,
                sma_side=extreme_entry.sma_side(curr),
                cancel_on_cross=True,
                confirm=True,
                confirm_pct=pct,
                note="entry candle",
                why=why,
            )
        adx_blocks_entry, entry_block = self._entry_checks(
            signal, frame, cfg, focus=self._focus, tape=self._tapes.get(self._focus), waits=pullback is not None,
            price=self._market_price(self._focus, cross_price),
            fib_waits=pullback is not None and pullback.note == fibonacci.NOTE,
        )
        async with self.lock:
            if self.inflight in IN_FLIGHT or self.inflight in ("PENDING", "TRANSIT"):
                self.last_signal = "blocked — order PENDING/TRANSIT"
                if self._focus:
                    self._signals[self._focus] = self.last_signal
                self._log_decision(signal, frame, cfg, now, self.last_signal)
                return self.last_signal
            self.inflight = "PENDING"
            try:
                self.inflight = "TRANSIT"
                result = await self._apply_locked(
                    signal=signal,
                    cross_price=cross_price,
                    atr=atr,
                    adx_blocks_entry=adx_blocks_entry,
                    entry_block=entry_block,
                    cfg=cfg,
                    now=now,
                    pullback=pullback,
                    why=why,
                )
                entered = result.startswith(("opened", "reversed")) and self._focus in self.positions
                if entered or self._focus in self._pullback:
                    # Remember the SMA run this entry belongs to (join_trend.py: never joined twice).
                    # A pullback entry waiting for its level counts, so a join does not order it at once.
                    run = join_trend.side_start(frame)
                    side = self.positions[self._focus].signal_direction if entered else want
                    if run is not None:
                        self._side_entered[self._focus] = (side, run[1])
                self.last_signal = result
                self._signals[self._focus] = result
                self._log_decision(signal, frame, cfg, now, result)
                self._note_skip(signal, frame, now, result, why, cfg)
                if alert:
                    self._alert_refused(signal, frame, cfg, now, result)
                return result
            except SlCancelFailed as exc:
                self._note_broker_block(exc)
                self._log_decision(signal, frame, cfg, now, self.last_signal)
                self._note_skip(signal, frame, now, self.last_signal, why, cfg)
                return self.last_signal
            finally:
                self.inflight = None

    def _note_skip(self, signal: str, frame: pd.DataFrame, now: dt.datetime, result: str, why: str, cfg=None) -> None:
        """Keep an entry that was not taken, with its reasons (skip_log.py; display only, never changes a decision)."""
        try:
            if self._focus:
                self._why_refused[self._focus.upper()] = (
                    now.timestamp(), "LONG" if signal == "BULLISH" else "SHORT", str(result)[:400], str(why or ""))
            got = skip_log.refusal(signal, result)
            if got is None or not self._focus:
                return
            self.skips.note(
                self._focus, "LONG" if signal == "BULLISH" else "SHORT", why,
                _finite(frame.iloc[-2].get("close")), now.timestamp(), got[0], got[1],
                mode=(getattr(cfg, "trading_mode", None) or "PAPER").upper(),
            )
        except Exception:  # noqa: BLE001
            logger.exception("missed-entry note failed")

    def _alert_refused(self, signal: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime, result: str) -> None:
        """Telegram when a fresh cross is not ordered because a check refused it.

        Each closed-candle cross is judged once, so this sends once per cross.
        It never changes the decision; a failure here is only logged.
        """
        try:
            ignored = result.startswith(f"{signal} ignored — ")
            no_reverse = result.startswith(f"closed on {signal} — ")
            if not (ignored or no_reverse):
                return
            want = "LONG" if signal == "BULLISH" else "SHORT"
            self._alert(
                refused_alert(
                    mode=(cfg.trading_mode or "PAPER").upper(),
                    symbol=(cfg.symbol or "").upper(),
                    signal=signal,
                    reason=result.split(" — ", 1)[1],
                    closed=no_reverse,
                    checks=entry_checks(frame, want, cfg),
                    price=_finite(frame.iloc[-2].get("close")),
                    when=now,
                )
            )
        except Exception:  # noqa: BLE001
            logger.exception("refused-cross alert failed")

    async def _apply_locked(
        self,
        *,
        signal: str,
        cross_price: float,
        atr: float,
        adx_blocks_entry: bool,
        cfg: BotConfig,
        now: dt.datetime,
        entry_block: str | None = None,
        pullback: PullbackOrder | None = None,
        why: str = "SMA_CROSS",
    ) -> str:
        want = "LONG" if signal == "BULLISH" else "SHORT"
        pos = self.position
        cutoff = _entry_cutoff(cfg)
        past_cutoff = now.time() >= cutoff
        cutoff_text = f"no new entries after {cutoff.strftime('%H:%M')} IST"

        if pos is not None and pos.signal_direction == want:
            return f"already {pos.direction}" + (" (flipped)" if pos.flipped else "")

        if pos is not None and pos.signal_direction != want and not cross_exits(cfg):
            # SMA cross exit is off: the cross neither closes nor reverses the trade.
            return (
                f"holding {pos.direction} — SMA cross exit is off; the stop, target, gap fade, "
                "Bollinger exit or square-off closes it"
            )
        if pos is not None and pos.signal_direction != want and why == "SMA_CROSS" and exit_join.in_group(cfg, "MA_CROSS"):
            # Exits set to AND (exit_join.py): the cross votes; it closes (and reverses) only once enough agree.
            done, text = exit_join.vote(pos.exit_votes, cfg, "MA_CROSS", now.timestamp(), candle_minutes(cfg))
            if not done:
                return f"holding {pos.direction} — SMA cross noted; {text}"
        if pos is not None and pos.signal_direction != want:
            held = self._flow_hold(
                cfg, (cfg.symbol or self._focus or "").upper(), pos,
                turn_entry.EXIT_REASON if why == turn_entry.ENTRY_REASON else "MA_CROSS",
            )
            if held:
                # Executed volume set to confirm the exits (flow_exit.py): the cross neither closes nor reverses.
                return f"holding {pos.direction} — executed volume does not confirm the exit: {held}"

        exit_reason = turn_entry.EXIT_REASON if why == turn_entry.ENTRY_REASON else "MA_CROSS"
        if pos is not None and pos.signal_direction != want and recovery.on(cfg):
            # Recovery hold (recovery.py): close a winner at once, hold a loser for its recovery.
            if pos.recovery_loss is not None:
                return f"holding {pos.direction} — recovery hold since the earlier cross"
            price = self._market_price(cfg.symbol, cross_price)
            loss = recovery.loss_per_share(pos.direction, pos.entry_price, price)
            if loss >= 0:
                return self._enter_recovery(pos, cfg, max(loss, 0.0))
            exit_reason = turn_entry.EXIT_REASON if why == turn_entry.ENTRY_REASON else recovery.PROFIT_EXIT

        if pos is not None and pos.signal_direction != want:
            # Opposite cross: cancel SL, verify, flatten, then maybe reverse.
            await self._cancel_sl_verified(pos)
            await self._close_position(pos, self._market_price(cfg.symbol, cross_price), exit_reason, now, cfg)
            self.position = None
            if past_cutoff:
                return f"closed on {signal} — {cutoff_text}"
            if adx_blocks_entry:
                return f"closed on {signal} — ADX filter blocked the reverse"
            if entry_block:
                return f"closed on {signal} — {entry_block}"
            if self.trades_today >= int(cfg.max_trades_per_day):
                self._cap_the_day(f"max_trades_per_day ({cfg.max_trades_per_day}) reached")
                return "closed on cross — trade cap locks the day"
            if (stock_cap := self._stock_cap_hit(cfg)) is not None:
                return f"closed on {signal} — {stock_cap}"
            if (day_done := self._stock_day_hit(cfg)) is not None:
                return f"closed on {signal} — {day_done}"
            if (losing := self._loss_pause_hit(cfg)) is not None:
                return f"closed on {signal} — {losing}"
            if (trend_only := self._trend_only_hit(cfg, why) or stack_entry.blocks(cfg, why) or setups.blocks(cfg, why)) is not None:
                return f"closed on {signal} — {trend_only}"
            if (resting := self._reentry_wait_hit(cfg)) is not None:
                return f"closed on {signal} — {resting}"
            if (cfg.symbol or "").upper() in self._recovery_blocked:
                return "closed on cross — no new trade in this stock today (emergency recovery exit)"
            if pullback is not None:
                return "reversed — " + self._arm_pullback(pullback, cfg)
            await self._open(want, cross_price, atr, cfg, now, why=why)
            return f"reversed to {want}"

        # FLAT
        if past_cutoff:
            return f"{signal} ignored — {cutoff_text}"
        if adx_blocks_entry:
            return f"{signal} ignored — ADX below {cfg.adx_threshold}"
        if entry_block:
            return f"{signal} ignored — {entry_block}"
        if self.trades_today >= int(cfg.max_trades_per_day):
            self._cap_the_day(f"max_trades_per_day ({cfg.max_trades_per_day}) reached")
            return "entry blocked — trade cap"
        if (stock_cap := self._stock_cap_hit(cfg)) is not None:
            return f"{signal} ignored — {stock_cap}"
        if (day_done := self._stock_day_hit(cfg)) is not None:
            return f"{signal} ignored — {day_done}"
        if (losing := self._loss_pause_hit(cfg)) is not None:
            return f"{signal} ignored — {losing}"
        if (trend_only := self._trend_only_hit(cfg, why) or stack_entry.blocks(cfg, why) or setups.blocks(cfg, why)) is not None:
            return f"{signal} ignored — {trend_only}"
        if (resting := self._reentry_wait_hit(cfg)) is not None:
            return f"{signal} ignored — {resting}"
        if (cfg.symbol or "").upper() in self._recovery_blocked:
            return "entry blocked — no new trade in this stock today (emergency recovery exit)"
        if pullback is not None:
            return self._arm_pullback(pullback, cfg)
        await self._open(want, cross_price, atr, cfg, now, why=why)
        return f"opened {want}"

    def _arm_pullback(self, order: PullbackOrder, cfg: BotConfig) -> str:
        """Wait for the price to come back to the limit level instead of ordering at the tall candle's close."""
        symbol = (cfg.symbol or "").upper()
        self._pullback[symbol] = order
        side = "BUY" if (order.side or order.direction) == "LONG" else "SELL"
        if order.confirm:
            colour, beyond = ("green", "above") if side == "BUY" else ("red", "below")
            return (
                f"waiting to {side} — the entry candle must be {colour}: {beyond} its open by {order.confirm_pct:g}% "
                f"({order.limit:.2f} now); up to {order.candles} candle{'s' if order.candles != 1 else ''}"
            )
        if order.invalid_at is not None:
            beyond = "under" if side == "BUY" else "over"
            return (
                f"limit {side} at {order.limit:.2f} — {order.note}; waiting up to {order.candles} "
                f"candle{'s' if order.candles != 1 else ''}, cancelled {beyond} {order.invalid_at:.2f}"
            )
        then = ", then at the market" if order.market_after else ""
        return (
            f"pullback {side} at {order.limit:.2f} — {order.note}; "
            f"waiting up to {order.candles} candle{'s' if order.candles != 1 else ''} for the price to come back{then}"
        )

    def _enter_recovery(self, pos: OpenPosition, cfg: BotConfig, loss: float, bar: int | None = None) -> str:
        """The adverse cross (or colour turn) came while the trade was losing: hold it for its recovery (recovery.py)."""
        symbol = (cfg.symbol or "").upper()
        pos.recovery_loss = round(loss, 4)
        pos.recovery_bar = bar if bar is not None else _closed_bar_ts(self._frames.get(symbol))
        pos.rec_bar = pos.recovery_bar
        # Saved so a restart keeps the hold and its emergency floor.
        with session_factory()() as db:
            row = db.get(TradeLog, pos.trade_id)
            if row is not None and row.exit_time is None:
                row.recovery_loss = pos.recovery_loss
                row.recovery_bar = pos.recovery_bar
                db.commit()
        where = "the colour turn" if bar is not None else "the cross"
        return (
            f"holding {pos.direction} — recovery hold: loss {loss:.2f} a share at {where}; waits up to "
            f"{recovery.max_candles(cfg)} candles for the price to come back"
        )

    def _exit_frame(self, symbol: str, cfg: BotConfig) -> pd.DataFrame | None:
        """The candles a trade's exits, trailing stops and recovery hold read: the bot's own, or in candle-colour /
        candle-pattern mode (whose own candle is 1 minute) the colour / pattern candles of `pattern_tf` minutes from
        09:15, the forming one last, so "3 candles against" means three of the candles on the chart."""
        frame = self._frames.get(symbol)
        if frame is None or not (uses_colour(cfg) or uses_patterns(cfg)):
            return frame
        tf = int(pattern_setting(cfg, "pattern_tf") or 1)
        if tf <= 1:
            return frame
        # Every stop and exit of a held stock asks for these candles on each pass (six times with several exits
        # on): grouped once per tape. New prices always come as a new tape object and no tape is edited in place,
        # so the same object means the same prices. As a guard for a broker that ever edits its tape, the length
        # and the forming row's prices must match too, else the candles are grouped again. The callers only read
        # it, as they read `_frames` itself on the bot's own candle.
        memo = getattr(self, "_exit_memo", None)
        if memo is None:
            memo = self._exit_memo = {}
        cols = [c for c in ("open", "high", "low", "close", "volume") if c in frame.columns]
        last = last_prices(frame, cols)
        if last is None:
            return resample(frame, tf)
        stamp = (len(frame), tuple(last.tolist()))
        hit = memo.get(symbol)
        if hit is not None and hit[0] is frame and hit[1] == tf and hit[2] == stamp:
            return hit[3]
        grouped = resample(frame, tf)
        if symbol not in memo and len(memo) >= 2 * MAX_TRADE_SYMBOLS:
            memo.pop(next(iter(memo)))
        memo[symbol] = (frame, tf, stamp, grouped)
        return grouped

    async def _confirmed_close(self, symbol: str, cfg: BotConfig, now: dt.datetime, frame):
        """Judge a closing candle on Groww's recorded close, not on the last price fetched (owner's request, TATAELXSI
        case: judged green at 4,093.00, Groww closed it red at 4,090.00).

        Between the 55-second history downloads the forming minute follows the once-a-second price, so when the bot's
        candle (or the colour / pattern candle its exits read) closes, its last minute ends on the last price the bot
        fetched. For `CONFIRM_DELAY_SEC` after the boundary the pass keeps the candles it had (returns True: only the
        price is updated, so no candle is judged yet); then the quote client asks Groww once for the last minutes
        (`confirm_close`, shared by every bot) and the tape with Groww's minutes is returned. None = use the tape as it
        is (replays, research, market closed, Groww slow or without that minute, or after `CONFIRM_WINDOW_SEC`), so a
        candle is never skipped. Candles only: no order is placed or changed here."""
        confirm = getattr(self.broker, "confirm_close", None)
        if confirm is None or frame is None or getattr(frame, "empty", True) or not self._market_open(now):
            return None
        try:
            own = _cfg_for(cfg, symbol)
            minutes = max(candle_minutes(own, stock_overrides(cfg, symbol)), self._exit_minutes(symbol, own))
        except Exception:  # noqa: BLE001
            return None
        now_ts = int(now.timestamp())
        boundary = bucket_start(now_ts, max(1, int(minutes)))
        if self._close_confirmed.get(symbol) == boundary:
            return None
        if int(frame["ts"].iloc[-1]) < boundary or now_ts - boundary > CONFIRM_WINDOW_SEC:
            return None
        if now_ts - boundary < CONFIRM_DELAY_SEC and symbol in self._frames:
            return True
        self._close_confirmed[symbol] = boundary
        try:
            return await confirm(symbol, boundary)
        except Exception:  # noqa: BLE001
            return None

    def _exit_minutes(self, symbol: str, cfg: BotConfig) -> int:
        """The length of `_exit_frame`'s candles in minutes."""
        if uses_colour(cfg) or uses_patterns(cfg):
            return int(pattern_setting(cfg, "pattern_tf") or 1)
        return candle_minutes(cfg, stock_overrides(cfg, symbol))

    async def _watch_slow_sma(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit on a close beyond the slow SMA against the trade (recovery.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not recovery.slow_exit_on(cfg) or self.ltp <= 0:
            return
        if pos.recovery_loss is not None:
            return  # the recovery rules judge a held trade
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.slow_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            return
        pos.slow_bar = closed_ts
        enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        bar = enriched.iloc[-2]
        close, slow = _finite(bar.get("close")), _finite(bar.get("sma_21"))
        if not recovery.slow_breach(pos.signal_direction, close, slow):
            return
        word = "below" if pos.signal_direction == "LONG" else "above"
        self._signals[symbol] = f"{symbol} slow SMA exit — close {close:.2f} {word} the slow SMA {slow:.2f}"
        await self._exit_now(cfg, self.ltp, recovery.SLOW_SMA_EXIT)

    async def _watch_recovery(self, cfg: BotConfig, now: dt.datetime) -> None:
        """A trade in recovery hold: recovery target, emergency exit or the cut-off (recovery.py)."""
        pos = self.position
        if pos is None or pos.recovery_loss is None or self.status != "RUNNING" or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop and the square-off.
            return
        if now.time() >= _entry_cutoff(cfg):
            self._signals[symbol] = f"{symbol} recovery hold closed at the {_entry_cutoff(cfg).strftime('%H:%M')} cut-off"
            await self._exit_now(cfg, self.ltp, recovery.CUTOFF_EXIT)
            return
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.rec_bar == closed_ts:
            return
        if pos.recovery_bar is not None and closed_ts <= pos.recovery_bar:
            return  # the cross candle itself
        pos.rec_bar = closed_ts
        enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        bar = enriched.iloc[-2]
        span = self._exit_minutes(symbol, cfg) * 60
        held = int((closed_ts - pos.recovery_bar) // span) if pos.recovery_bar is not None else 1
        verdict, note = recovery.judge(
            pos.direction,
            pos.entry_price,
            {
                "close": _finite(bar.get("close")),
                "high": _finite(bar.get("high")),
                "low": _finite(bar.get("low")),
                "sma_21": _finite(bar.get("sma_21")),
                "atr_14": _finite(bar.get("atr_14")),
            },
            float(pos.recovery_loss),
            held,
            cfg,
        )
        if verdict == "hold":
            self._signals[symbol] = f"{symbol} recovery hold — {note}"
            return
        live = (pos.mode or "PAPER").upper() == "LIVE"
        if verdict == "abort":
            self._recovery_blocked.add(symbol)
            await self._exit_now(cfg, self.ltp, recovery.ABORT_EXIT)
            self._signals[symbol] = f"{symbol} emergency recovery exit — {note}; not traded again today"
            self._alert(f"{symbol} emergency recovery exit — {note}. Not traded again on this bot today.")
            return
        await self._exit_now(cfg, self.ltp, recovery.TARGET_EXIT)
        if self.position is not None:
            return  # the exit did not go through
        text = f"{symbol} recovery target hit — {note}"
        if recovery.handoff_on(cfg) and self.handoff is not None:
            text += f"; {await self._hand_to_chop_bot(symbol, live, cfg, pos.direction, kind='RECOVERY', why=note, trade_id=pos.trade_id)}"
            self._alert(text)
        self._signals[symbol] = text

    def _regime_at(self, cfg: BotConfig | None, symbol: str) -> dict | None:
        """The stock's choppy / trending read now on this stock's own candle (stock_regime.py; display only)."""
        if cfg is None:
            return None
        try:
            return stock_regime.cached(
                id(self), symbol, self._tapes.get(symbol), int(cfg.sma_fast), int(cfg.sma_slow), candle_minutes(cfg), self._now()
            )
        except Exception:  # noqa: BLE001
            return None

    def _log_handoff(
        self,
        symbol: str,
        to_bot: int,
        kind: str,
        why: str | None,
        result: str,
        cfg: BotConfig | None,
        trade_id: int | None,
        live: bool,
    ) -> None:
        """Keep the hand-off for the blotter and backtests (handoff_log.py); bookkeeping only."""
        run_id = getattr(self, "run_id", None)
        mode = "REPLAY" if run_id is not None else ("LIVE" if live else "PAPER")
        try:
            own = _cfg_for(cfg, symbol) if cfg is not None else None
        except Exception:  # noqa: BLE001 - bookkeeping: a partial settings object reads as is
            own = cfg
        handoff_log.record(
            at=self._now(),
            mode=mode,
            run_id=run_id,
            # In a backtest that plays the hand-offs, the stock may already be playing as another bot.
            from_bot=int((getattr(self, "_on_bot", None) or {}).get((symbol or "").upper(), self.bot_id)),
            to_bot=to_bot,
            symbol=symbol,
            kind=kind,
            why=why,
            result=result,
            trade_id=trade_id,
            regime=self._regime_at(own, symbol),
        )

    async def _hand_to_chop_bot(
        self,
        symbol: str,
        live: bool,
        cfg: BotConfig | None = None,
        closed: str | None = None,
        kind: str = "RECOVERY",
        why: str | None = None,
        trade_id: int | None = None,
    ) -> str:
        """Move a stock that just closed to Bot 2 (recovery.handoff); in LIVE only once Groww shows no shares.

        With `handoff_now` Bot 2 then orders at once the opposite way of the trade that closed (`closed`,
        its real side): no filters, its own stop and exits (recovery.order_now)."""
        if live and await self._groww_net(symbol) != 0:
            text = "no handoff: Groww still shows shares"
            self._log_handoff(symbol, recovery.HANDOFF_BOT, kind, why, text, cfg, trade_id, live)
            return text
        moved = self.handoff(self.bot_id, symbol, live)
        self._log_handoff(symbol, recovery.HANDOFF_BOT, kind, why, moved, cfg, trade_id, live)
        if (
            moved.startswith("moved")
            and closed in ("LONG", "SHORT")
            and cfg is not None
            and recovery.handoff_now_on(cfg)
            and self.handoff_order is not None
        ):
            moved += "; " + self.handoff_order(recovery.HANDOFF_BOT, symbol, _opposite(closed))
        return moved

    def _acting_bot(self, symbol: str) -> int:
        """The bot whose settings this stock trades on (a replay may play a handed-off stock as Bot 2 / Bot 3)."""
        return int(self.bot_id)

    def _handoff_origin(self, symbol: str) -> int | None:
        """The bot this stock first came from through a hand-off (handoff_chain.py), None when it was armed here."""
        import handoff_chain

        row = handoff_chain.moved().get((symbol or "").upper())
        if not row or int(row.get("on") or 0) != int(self.bot_id):
            return None
        return int(row.get("origin") or 0) or None

    def _breakout_target(self, symbol: str) -> int:
        """Where a breakout sends the stock: back to the bot it came from, else Bot 3 (owner's choice)."""
        origin = self._handoff_origin(symbol)
        acting = self._acting_bot(symbol)
        if origin is not None and origin != acting:
            return origin
        return breakout.TREND_BOT

    async def _watch_breakout(self, symbol: str, cfg: BotConfig, enriched: pd.DataFrame) -> bool:
        """A breakout on this bot (breakout.py): hand the stock on, back where it came from or to Bot 3.

        What counts is the bot's rule (`breakout_rule`: one tall candle, or the 7-check strong trend). A trade already on
        the breakout's side (its real side, so a flipped trade counts by where it really stands) is kept and the stock
        stays on this bot. A trade against it is cut at once only with `breakout_cut`; otherwise it runs to its own exits
        and the stock moves once flat (`_breakout_pending`). A flat stock moves at once.
        True when the stock was moved here, so the cross is not judged.
        """
        if symbol in self._trend_kept and await self._leave_after_trend(symbol, cfg):
            return True
        if not breakout.on(cfg) or self.handoff is None or self._acting_bot(symbol) == breakout.TREND_BOT:
            self._breakout_pending.pop(symbol, None)
            return False
        if breakout.when(cfg) == "IN_PROFIT":
            return await self._trend_on_trade(symbol, cfg, enriched)
        pos = self.positions.get(symbol)
        waiting = self._breakout_pending.get(symbol)
        if waiting is not None:
            if pos is not None:
                return False  # still in the trade: its own exits run it
            # The trade closed by its own exits: move the stock now.
            target, note = self._breakout_pending.pop(symbol)
            return await self._move_on_breakout(symbol, cfg, enriched, None, target, note + " (moved once the trade closed)", None)
        hit, note, want = breakout.judge(enriched, cfg)
        if not hit:
            return False
        if pos is not None and want == pos.direction:
            # The trade already rides the breakout (a buy on a green breakout, a sell on a red one): it is kept and
            # the stock stays here; cutting it would only book a small loss on the right side of the move.
            text = f"{symbol} trend breakout — {note}; the {pos.direction.lower()} trade is already on its side, kept"
            self._signals[symbol] = text
            return False
        target = self._breakout_target(symbol)
        if pos is not None and not breakout.cut(cfg):
            # Owner's choice: never cut the trade at a loss on one candle; it waits for its own stop, target or exit.
            self._breakout_pending[symbol] = (target, f"{symbol} trend breakout — {note}")
            text = (
                f"{symbol} trend breakout — {note}; the {pos.direction.lower()} trade runs to its own exit, "
                f"then the stock moves to Bot {target}"
            )
            self._signals[symbol] = text
            self.last_signal = text
            return False
        return await self._move_on_breakout(symbol, cfg, enriched, pos, target, f"{symbol} trend breakout — {note}", want)

    async def _move_on_breakout(
        self,
        symbol: str,
        cfg: BotConfig,
        enriched: pd.DataFrame,
        pos,
        target: int,
        text: str,
        want: str | None,
    ) -> bool:
        """Cut an open trade (when given) and hand the stock to `target`; Bot 3 enters on the breakout's side."""
        live = False
        if pos is not None:
            live = (pos.mode or "PAPER").upper() == "LIVE"
            if live and pos.stop_active and not pos.sl_order_id:
                # Restored after a restart without its stop id: left to that stop and the square-off.
                return False
            await self._exit_now(cfg, self.ltp, breakout.BREAKOUT_EXIT)  # the focus is this stock
            if self.positions.get(symbol) is not None:
                self._signals[symbol] = f"{text} — the exit did not go through"
                return True
        else:
            live = (getattr(cfg, "trading_mode", None) or "PAPER").upper() == "LIVE"
        flat = True
        if live:
            flat = await self._groww_net(symbol) == 0
        # chop=False: a stock moved on a breakout goes on the target bot's own settings, also when that is Bot 2
        # (back where it came from); the choppy recipe (flipped orders, gap mode) is only for a stock that chopped.
        moved = self.handoff(self.bot_id, symbol, live, to_bot=target, chop=False) if flat else "no handoff: Groww still shows shares"
        self._log_handoff(symbol, target, "BREAKOUT", text, moved, cfg, pos.trade_id if pos is not None else None, live)
        if moved.startswith("moved") and target == breakout.TREND_BOT and want is not None and self.breakout_arrival is not None:
            bar = enriched.iloc[-2]
            limit = tall_pullback.level(bar, want)
            if limit is not None:
                arrival = breakout.Arrival(direction=want, limit=float(limit), made_at=self._now().timestamp())
                moved += "; " + self.breakout_arrival(breakout.TREND_BOT, symbol, arrival)
        text = text + ("; trade cut" if pos is not None else "") + f"; {moved}"
        self._signals[symbol] = text
        self.last_signal = text
        self._alert(text)
        return True

    def _keeps_both(self) -> bool:
        """Whether a trend hand-off can leave this bot's trade open next to the target bot's (live bots: yes).
        A backtest holds one trade per stock, so it hands the trade over instead (ReplayEngine)."""
        return True

    async def _trend_on_trade(self, symbol: str, cfg: BotConfig, enriched: pd.DataFrame) -> bool:
        """Trade first, then sort (`breakout_when` IN_PROFIT, owner's choice): a breakout / strong trend moves the stock
        on only while this bot holds a trade on its side that is in profit. The trade is kept; the stock is armed on the
        target bot too, which opens the same side at once (`handoff_order`); the stock leaves this bot once its trade
        closes (`_leave_after_trend`). A stock this bot is not holding, or holds against the trend or at a loss, stays."""
        pos = self.positions.get(symbol)
        if pos is None or symbol in self._trend_sent or symbol in self._trend_kept:
            return False
        hit, note, want = breakout.judge(enriched, cfg)
        if not hit:
            return False
        if want != pos.direction:
            self._signals[symbol] = f"{symbol} trend — {note}; the {pos.direction.lower()} trade is against it, stays here"
            return False
        price = self._ltps.get(symbol) or self.ltp
        short = breakout.profit_short(pos.direction, pos.entry_price, price, cfg)
        if short:
            self._signals[symbol] = f"{symbol} trend — {note}; {short}, stays here"
            return False
        target = self._breakout_target(symbol)
        live = (pos.mode or "PAPER").upper() == "LIVE"
        text = f"{symbol} trend while in profit — {note}"
        self._trend_sent.add(symbol)
        if not self._keeps_both():
            # One trade per stock in a backtest: this bot's trade closes here and the target bot takes the same side.
            await self._exit_now(cfg, price, breakout.TREND_HANDOFF_EXIT, gate=False)
            if self.positions.get(symbol) is not None:
                self._signals[symbol] = f"{text} — the exit did not go through"
                return True
            moved = self.handoff(self.bot_id, symbol, live, to_bot=target, chop=False)
            self._log_handoff(symbol, target, "TREND_PROFIT", text, moved, cfg, pos.trade_id, live)
            if moved.startswith("moved") and self.handoff_order is not None:
                moved += "; " + self.handoff_order(target, symbol, pos.direction)
            text += f"; trade handed over; {moved}"
            self._signals[symbol] = text
            self.last_signal = text
            return True
        moved = self.handoff(self.bot_id, symbol, live, to_bot=target, keep_source=True, chop=False)
        self._log_handoff(symbol, target, "TREND_PROFIT", text, moved, cfg, pos.trade_id, live)
        if moved.startswith("armed"):
            self._trend_kept[symbol] = target
            if self.handoff_order is not None:
                moved += "; " + self.handoff_order(target, symbol, pos.direction)
            moved += f"; this bot keeps its trade, the stock leaves it once the trade closes"
        text += f"; {moved}"
        self._signals[symbol] = text
        self.last_signal = text
        self._alert(text)
        return False

    async def _leave_after_trend(self, symbol: str, cfg: BotConfig) -> bool:
        """The kept trade closed: the stock now belongs to the trend bot only (off this bot's Trade list)."""
        if self.positions.get(symbol) is not None:
            return False
        target = self._trend_kept.pop(symbol)
        import handoff_chain

        left = recovery.unarm(self.bot_id, symbol)
        handoff_chain.note(int(self.bot_id), int(target), symbol)
        text = f"{symbol}: this bot's trade closed — now traded by Bot {target} only ({left})"
        self._signals[symbol] = text
        self.last_signal = text
        return True

    async def _watch_fade(self, symbol: str, cfg: BotConfig) -> bool:
        """Un-arm a stock whose trend has faded (fade_unarm.py): its choppy / trending read on the candles the bot
        trades says choppy for `fade_unarm_min` minutes in a row, and this bot holds nothing on it. True when un-armed."""
        if not fade_unarm.on(cfg):
            self._fade_since.pop(symbol, None)
            return False
        own = stock_overrides(cfg, symbol)
        fast = int(own.get("sma_fast") or cfg.sma_fast or 9)
        slow = int(own.get("sma_slow") or cfg.sma_slow or 21)
        now = self._now()
        read = stock_regime.cached(id(self), symbol, self._tapes.get(symbol), fast, slow, self._exit_minutes(symbol, cfg), now)
        why = fade_unarm.faded(read, fade_unarm.rule(cfg))
        if why is None:
            self._fade_since.pop(symbol, None)
            return False
        now_ts = int(now.timestamp())
        since = self._fade_since.setdefault(symbol, now_ts)
        need = fade_unarm.after_min(cfg)
        since_txt = dt.datetime.fromtimestamp(since, IST).strftime("%H:%M")
        if now_ts - since < need * 60:
            return False
        if self.positions.get(symbol) is not None:
            self._signals[symbol] = f"{symbol}: trend faded ({why} since {since_txt}) — un-armed once this trade closes"
            return False
        done = self._fade_unarm(symbol)
        self._fade_since.pop(symbol, None)
        text = f"{symbol}: un-armed — trend faded ({why} since {since_txt}, {need} min) — {done}"
        self._signals[symbol] = text
        self.last_signal = text
        self._alert(text)
        return True

    def _fade_unarm(self, symbol: str) -> str:
        """Take a faded stock off this bot's Trade list (a replay overrides this: off the run only)."""
        return fade_unarm.unarm_row(self.config_id, symbol)

    async def _watch_chop_losses(self, symbol: str, cfg: BotConfig) -> bool:
        """Move a stock to Bot 2 after `chop_losses` losing trades on it today on this bot (recovery.chop_losses).
        Each trade is read once it has closed (also one a cross closed and reversed); the stock moves once flat.
        True when it was moved here."""
        pos = self.positions.get(symbol)
        seen = self._chop_watch.get(symbol)
        if seen is not None and (pos is None or int(pos.trade_id) != seen[0]):
            gross = self._closed_gross(seen[0])
            if gross is not None and gross < 0:
                self._stock_losses[symbol] = self._stock_losses.get(symbol, 0) + 1
            if gross is not None or pos is not None:
                self._chop_watch.pop(symbol, None)
        if pos is not None:
            self._chop_watch[symbol] = (int(pos.trade_id), pos.direction)
            return False
        need = recovery.chop_losses(cfg)
        losses = self._stock_losses.get(symbol, 0)
        if need <= 0 or losses < need or self.handoff is None or self._acting_bot(symbol) == recovery.HANDOFF_BOT:
            return False
        if symbol in self._trend_kept:
            return False  # already given to the trend bot; it leaves this bot by that path
        live = (getattr(cfg, "trading_mode", None) or "PAPER").upper() == "LIVE"
        last = seen[1] if seen is not None else None
        note = f"{losses} losing trades today"
        self._stock_losses.pop(symbol, None)
        moved = await self._hand_to_chop_bot(
            symbol, live, cfg, last, kind="CHOP_LOSSES", why=note, trade_id=seen[0] if seen is not None else None
        )
        text = f"{symbol} choppy — {note}; {moved}"
        self._signals[symbol] = text
        self.last_signal = text
        self._alert(text)
        return moved.startswith("moved")

    def queue_breakout_entry(self, symbol: str, arrival: breakout.Arrival) -> None:
        """A breakout moved this stock here: enter on its side on the next pass (breakout.py)."""
        self._arrivals[(symbol or "").upper()] = arrival

    async def _enter_on_arrival(
        self, symbol: str, arrival: breakout.Arrival, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime
    ) -> str:
        """Bot 3's entry on a breakout's side: every check applies; it waits at the pullback level."""
        side = "BUY" if arrival.direction == "LONG" else "SELL"
        if now.timestamp() - arrival.made_at > breakout.ARRIVAL_TTL_SEC:
            text = f"breakout {side} {symbol} dropped — it waited too long for this bot"
        else:
            enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
            closed = enriched.iloc[-2]
            closed_ts = _closed_bar_ts(enriched)
            atr = _finite(closed.get("atr_14"))
            if closed_ts is None or atr is None or atr <= 0:
                text = f"breakout {side} {symbol} dropped — ATR not ready"
            else:
                order = PullbackOrder(
                    direction=arrival.direction,
                    limit=round_price(symbol, arrival.limit),
                    cross_price=round_price(symbol, float(closed["close"])),
                    atr=atr,
                    signal_ts=int(closed_ts),
                    span_sec=candle_minutes(cfg, stock_overrides(cfg, symbol)) * 60,
                    candles=tall_pullback.expiry(cfg),
                    why="BREAKOUT_ARRIVAL",
                )
                self._focus = symbol
                self.ltp = self._ltps.get(symbol, self.ltp)
                signal = "BULLISH" if arrival.direction == "LONG" else "BEARISH"
                result = await self.apply_signal(
                    signal, enriched, cfg, now, alert=False, pullback_at=order, why="BREAKOUT_ARRIVAL"
                )
                text = f"breakout arrival — {result}"
        self._signals[symbol] = text
        self.last_signal = text
        return text

    async def _watch_pullbacks(self, cfg: BotConfig, now: dt.datetime) -> None:
        """Every pass: send a waiting pullback entry once the price reaches its level (tall_pullback.py)."""
        for symbol, order in list(self._pullback.items()):
            symbol_cfg = _cfg_for(cfg, symbol)
            if reverse_exit.is_reversed(order.why):
                symbol_cfg = reverse_exit.overlay(symbol_cfg)
            real = order.side or order.direction
            side = "BUY" if real == "LONG" else "SELL"
            frame = self._frames.get(symbol)
            price = self._ltps.get(symbol)
            closed_ts = _closed_bar_ts(frame)
            why = None
            expired = False
            if symbol in self.positions:
                why = "already in a trade"
            elif not self._still_armed(symbol):
                why = "taken off the Trade list"
            elif now.time() >= _entry_cutoff(symbol_cfg):
                why = f"no new entries after {_entry_cutoff(symbol_cfg).strftime('%H:%M')} IST"
            elif order.invalid_at is not None and extreme_entry.broken(real, price, order.invalid_at):
                if order.note == fibonacci.NOTE:
                    beyond = "under the swing's low" if real == "LONG" else "over the swing's high"
                else:
                    beyond = "under the signal candle's low" if real == "LONG" else "over the signal candle's high"
                why = f"{extreme_entry.OPPOSITE_BREAK}: {float(price):.2f} broke {beyond} ({order.invalid_at:.2f})"
            elif (
                order.cancel_on_cross
                and closed_ts is not None
                and closed_ts > order.signal_ts
                and extreme_entry.crossed_against(
                    order.direction,
                    order.sma_side,
                    extreme_entry.side_on_closed(frame, int(symbol_cfg.sma_fast), int(symbol_cfg.sma_slow)),
                )
            ):
                why = f"{extreme_entry.SMA_CROSS}: the SMAs crossed against the {order.direction.lower()} signal"
            elif (live := live_sma.refusal(frame, price, order.direction, symbol_cfg)) and price is not None:
                why = live
            elif (expired := tall_pullback.expired(order.signal_ts, closed_ts, order.span_sec, order.candles)) and not (
                order.market_after and price is not None and price > 0
            ):
                why = (
                    f"no candle went the trade's way within {order.candles} candle(s)"
                    if order.confirm
                    else f"the price did not come back to {order.limit:.2f} within {order.candles} candle(s)"
                )
            elif self.trades_today >= int(symbol_cfg.max_trades_per_day):
                why = "trade cap reached"
            elif (stock_cap := self._stock_cap_hit(symbol_cfg)) is not None:
                why = stock_cap
            elif (day_done := self._stock_day_hit(symbol_cfg)) is not None:
                why = day_done
            elif (losing := self._loss_pause_hit(symbol_cfg)) is not None:
                why = losing
            elif (resting := self._reentry_wait_hit(symbol_cfg)) is not None:
                why = resting
            if why:
                self._pullback.pop(symbol, None)
                label = (
                    "entry-candle" if order.confirm
                    else "Fibonacci pullback" if order.note == fibonacci.NOTE
                    else "limit" if order.invalid_at is not None
                    else "pullback"
                )
                self._signals[symbol] = f"{label} {side} {symbol} cancelled — {why}"
                continue
            at_market = bool(expired and order.market_after)
            if at_market:
                pass  # the wait is over without a pullback: buy / sell at the market now (colour_pull_market)
            elif order.confirm:
                # The level follows the forming candle: its open ± the margin, the trade's way.
                forming_open = _finite(frame.iloc[-1].get("open")) if frame is not None and len(frame) else None
                if forming_open is not None:
                    order.limit = round_price(symbol, entry_candle.level(forming_open, real, order.confirm_pct))
                if not entry_candle.confirmed(real, price, order.limit):
                    continue
            elif not tall_pullback.touched(real, price, order.limit):
                continue
            async with self.lock:
                if self.inflight in IN_FLIGHT or self.inflight in ("PENDING", "TRANSIT"):
                    continue
                self._pullback.pop(symbol, None)
                self._focus = symbol
                self.ltp = float(price)
                self.inflight = "TRANSIT"
                try:
                    how = (
                        colour_pull.MARKET_TAG if at_market
                        else "CANDLE_CONFIRM" if order.confirm
                        else "FIB_PULLBACK" if order.note == fibonacci.NOTE
                        else "EXTREME_LIMIT" if order.invalid_at is not None
                        else "PULLBACK"
                    )
                    await self._open(
                        order.direction, order.cross_price, order.atr, symbol_cfg, now, why=f"{order.why}:{how}"
                    )
                    if at_market:
                        result = (
                            f"opened {real} at the market {float(price):.2f} — the price did not come back to "
                            f"{order.limit:.2f} within {order.candles} candle(s)"
                        )
                    elif order.confirm:
                        colour = "green" if real == "LONG" else "red"
                        result = f"opened {real} — the entry candle turned {colour} ({float(price):.2f} past {order.limit:.2f})"
                    else:
                        level = "the candle-extreme limit" if order.invalid_at is not None else "the pullback level"
                        result = f"opened {real} — price came back to {level} {order.limit:.2f}"
                except SlCancelFailed as exc:
                    self._note_broker_block(exc)
                    result = f"pullback {side} not filled — {exc}"
                finally:
                    self.inflight = None
            self._signals[symbol] = result
            self.last_signal = result

    async def _watch_handoff_waits(self, cfg: BotConfig, now: dt.datetime) -> None:
        """Every pass: send a waiting hand-off order once the forming candle goes its way (handoff_candle.py)."""
        for symbol, wait in list(self._handoff_wait.items()):
            symbol_cfg = _cfg_for(cfg, symbol)
            frame = self._frames.get(symbol)
            closed_ts = _closed_bar_ts(frame)
            why = None
            if symbol in self.positions and self.positions[symbol].direction == wait.want and wait.mode == "WAIT":
                why = f"already {wait.want}"
            elif not self._still_armed(symbol):
                why = "taken off the Trade list"
            elif now.time() >= _entry_cutoff(symbol_cfg):
                why = f"no new entries after {_entry_cutoff(symbol_cfg).strftime('%H:%M')} IST"
            elif tall_pullback.expired(wait.signal_ts, closed_ts, wait.span_sec, wait.candles):
                why = f"no candle went {'its' if wait.mode == 'WAIT' else 'either'} way within {wait.candles} candle(s)"
            if why:
                self._handoff_wait.pop(symbol, None)
                self._signals[symbol] = f"{symbol} hand-off order dropped — {why}"
                continue
            forming_open = _finite(frame.iloc[-1].get("open")) if frame is not None and len(frame) else None
            side = handoff_candle.decide(wait.mode, wait.want, self._ltps.get(symbol), forming_open, wait.pct)
            if side is None:
                continue
            self._handoff_wait.pop(symbol, None)
            signal = "BULLISH" if side == "LONG" else "BEARISH"
            colour = "green" if side == "LONG" else "red"
            turned = "" if side == wait.want else f" (the hand-off asked for {wait.want.lower()})"
            try:
                result = await self.direct_order(
                    symbol, signal, why="HANDOFF" + handoff_candle.CONFIRM_TAG, note=f"{wait.note}; forming candle {colour}{turned}"
                )
            except ForceRefused as exc:
                result = f"not ordered: {exc}"
            self._signals[symbol] = f"{symbol} hand-off: forming candle {colour}{turned} — {result}"
            self.last_signal = self._signals[symbol]

    def hold_for_next_cross(self, symbols: list[str]) -> None:
        """Remember the closed bar already on the tape. Do not trade that cross."""
        for symbol in symbols:
            name = (symbol or "").upper()
            if not name:
                continue
            closed = _closed_bar_ts(self._frames.get(name))
            self._skip_cross_until[name] = closed
            if closed is not None:
                self._judged_bar[name] = closed

    def _cross_is_stale(self, symbol: str, frame: pd.DataFrame) -> bool:
        if symbol not in self._skip_cross_until:
            return False
        closed_ts = _closed_bar_ts(frame)
        anchor = self._skip_cross_until[symbol]
        if anchor is None:
            self._skip_cross_until[symbol] = closed_ts
            return True
        if closed_ts is None or closed_ts <= anchor:
            return True
        self._skip_cross_until.pop(symbol, None)
        return False

    async def _manual_ready(self, name: str, cfg: BotConfig) -> tuple[pd.DataFrame, float, float, float]:
        """Candles, price, reference close and ATR for an order that does not wait for a cross (Force / news)."""
        frame = self._frames.get(name)
        if frame is None or getattr(frame, "empty", True):
            try:
                ltp, frame, source = await self.broker.refresh(name)
            except Exception as exc:  # noqa: BLE001
                raise ForceRefused(str(exc)) from exc
            if frame is None or getattr(frame, "empty", True):
                raise ForceRefused(f"{name} has no candles yet")
            frame = resample(frame, candle_minutes(cfg, stock_overrides(cfg, name)))
            self._frames[name] = frame
            self._ltps[name] = float(ltp)
            if name == (cfg.symbol or "").upper():
                self.ltp = float(ltp)
                self.last_error = ""
                self.data_source = source
        own = _cfg_for(cfg, name)
        enriched = enrich(frame, own.sma_fast, own.sma_slow, own.atr_period, getattr(own, "sma_medium", None))
        price = float(self._ltps.get(name) or enriched.iloc[-1]["close"] or 0)
        if price <= 0:
            raise ForceRefused(f"{name} has no price")
        self._ltps[name] = price
        # No cross here. The reference is the last closed candle, so the
        # report still shows how far the fill was from it.
        reference = _finite(enriched.iloc[-2]["close"]) if len(enriched) >= 2 else None
        reference = round_price(name, reference) if reference else price
        atr = _latest_atr(enriched)
        if atr is None:
            raise ForceRefused(f"{name} ATR is not ready")
        return enriched, price, reference, atr

    async def news_order(self, symbol: str, signal: str, note: str = "") -> str:
        """Enter at once on a news headline (news_entry.py): `signal` BULLISH buys, BEARISH shorts."""
        return await self.direct_order(symbol, signal, why="NEWS", note=note)

    @_own_view()
    async def direct_order(self, symbol: str, signal: str, why: str, note: str = "", flip: bool = False) -> str:
        """Enter at once, `signal` BULLISH buys and BEARISH shorts (a news entry, or a hand-off arrival).

        No SMA cross, candle pattern or entry filter is read, and no pullback / candle wait:
        the order goes now. Only a RUNNING bot takes it. Market hours, the entry cut-off, the
        Trade list, the halt / loss lock, the trade cap and (in `_open`) one LIVE bot per stock
        still apply. The news side is the order side (the flip setting is not applied). An
        opposite position is closed and reversed like an opposite cross (held if the SMA cross
        exit is off). After that the bot's own exits manage the trade: stop / trailing stop /
        target, the SMA cross, candle colour or pattern, the other exits and the square-off.
        """
        if signal not in ("BULLISH", "BEARISH"):
            raise ForceRefused("no direction")
        if self.status != "RUNNING":
            raise ForceRefused(f"bot is {self.status}, not RUNNING")
        name = (symbol or "").upper().strip()
        if not is_nse_symbol(name):
            raise ForceRefused(f"{name or 'stock'} is not an NSE symbol")
        want = "LONG" if signal == "BULLISH" else "SHORT"
        held = self.positions.get(name)
        if held is not None and held.direction == want:
            raise ForceRefused(f"{name} is already {want}")
        cfg = self.load_config()
        clock = self._now()
        if not self._market_open(clock):
            raise ForceRefused("market is closed")
        if clock.time() < OPENING_BUFFER_END:
            raise ForceRefused("opening auction buffer (09:15–09:20): no new order until 09:20 IST")
        if clock.time() >= _parse_hhmm(cfg.square_off_time):
            raise ForceRefused(f"past the {cfg.square_off_time} IST square-off")
        if clock.time() >= _entry_cutoff(cfg):
            raise ForceRefused(f"no new entries after {_entry_cutoff(cfg).strftime('%H:%M')} IST")
        if name not in trade_names(cfg):
            raise ForceRefused(f"{name} is not on the Trade list")
        hc = handoff_candle.mode(_cfg_for(cfg, name))
        if why.startswith("HANDOFF") and handoff_candle.CONFIRM_TAG not in why and hc != "OFF":
            # Hand-off entries wait for the forming candle's colour (handoff_candle.py).
            frame = self._frames.get(name)
            own_cfg = _cfg_for(cfg, name)
            self._handoff_wait[name] = handoff_candle.Wait(
                want=want,
                signal_ts=_closed_bar_ts(frame) or int(clock.timestamp()),
                span_sec=candle_minutes(own_cfg) * 60,
                candles=entry_candle.max_candles(own_cfg),
                pct=entry_candle.margin_pct(own_cfg),
                mode=hc,
                note=note,
            )
            how = "for a candle going its way" if hc == "WAIT" else "for the forming candle's colour (green buys, red sells)"
            text = f"{name} hand-off {want.lower()} waits {how}, up to {entry_candle.max_candles(own_cfg)} candle(s)"
            self._signals[name] = text
            return text
        enriched, price, reference, atr = await self._manual_ready(name, cfg)
        own = _cfg_for(cfg, name)
        if not flip:
            # `flip` (the Bot-ready scan's entry, ready_order): `signal` is the bot's own signal, so its flip applies.
            own.flip_orders = False
        # A cross already on the tape must not turn the news trade straight round.
        self.hold_for_next_cross([name])
        self.ltp = price
        now = self._now()
        async with self.lock:
            if self.inflight in IN_FLIGHT or self.inflight in ("PENDING", "TRANSIT"):
                raise ForceRefused("blocked — order PENDING/TRANSIT")
            self.inflight = "TRANSIT"
            self._focus = name
            try:
                result = await self._apply_locked(
                    signal=signal,
                    cross_price=price,
                    atr=atr,
                    adx_blocks_entry=False,
                    cfg=own,
                    now=now,
                    why=why,
                )
            except SlCancelFailed as exc:
                self.last_error = str(exc)
                self._order_refused(name, str(exc))
                raise ForceRefused(str(exc)) from exc
            finally:
                self.inflight = None
        self._signals[name] = result
        self._log_decision(
            signal, enriched, own, now, result,
            note=f"{why} entry: no SMA cross, pattern or entry filter is read" + (f". {note}" if note else "."),
        )
        return result

    @_own_view()
    async def force_order(self, symbol: str, auto: bool = False) -> str:
        """Buy or sell from the live SMA side, then leave the bot running.

        `auto` (an auto-armed stock with "Force order when armed", auto_arm.py): the side follows the bot's entry rule
        for the stock: candle-colour mode reads the last closed colour candle (colour_force.side, whatever the
        colour_force switch says), any other mode the SMA side. A bot that is not RUNNING is never started by it
        (refused: the stock stays armed for the bot's own signal); the entry reason is AUTO_ARM_FORCE.

        This does not wait for a cross and does not require the candle, or
        the session, to be closed. A cross already on the tape still cannot
        fire an extra order on this same bar.

        The entry filters (VWAP, volume, density, RSI, ADX) are not applied:
        the person pressing Force has decided. What a filter would have said
        is still logged with the decision. Market hours, the entry cut-off,
        the Trade list, the halt / loss lock and the trade cap still apply.
        """
        if auto and self.status != "RUNNING":
            raise ForceRefused(f"the bot is {self.status.lower()}, so no order (the stock stays armed)")
        if not auto:
            self.release_manual_panic()
        if self.status == "HALTED":
            raise ForceRefused(self.halt_reason or "Halted for the day")
        if self.status == "DAY_COMPLETED":
            raise ForceRefused(self.halt_reason or "Session already squared off")
        name = (symbol or "").upper().strip()
        if not is_nse_symbol(name):
            raise ForceRefused("Choose a stock on the chart first")
        if name in self.positions:
            direction = self.positions[name].direction
            raise ForceRefused(f"{name} is already {direction}. Force does not add a second order.")
        cfg = self.load_config()
        clock = self._now()
        if not self._market_open(clock) or clock.time() < OPENING_BUFFER_END:
            raise ForceRefused("Market is closed. No new order until 09:20 IST.")
        if clock.time() >= _parse_hhmm(cfg.square_off_time):
            raise ForceRefused(f"Past {cfg.square_off_time} IST square-off. No new order.")
        if clock.time() >= _entry_cutoff(cfg):
            raise ForceRefused(f"No new entries after {_entry_cutoff(cfg).strftime('%H:%M')} IST.")
        if name not in trade_names(cfg):
            raise ForceRefused(f"{name} is not on the Trade list. Press Trade on {name} first.")
        enriched, price, reference, atr = await self._manual_ready(name, cfg)
        own = _cfg_for(cfg, name)
        colour_note = ""
        if colour_force.on(own) or (auto and uses_colour(own)):
            # Candle-colour mode with "Force follows the colour" (colour_force.py): the last closed colour candle decides.
            side, colour_note = colour_force.side(enriched, own)
            if side is None:
                raise ForceRefused(f"{name}: no colour to follow — {colour_note}. No order.")
        else:
            side = _live_ma_side(enriched)
            if side is None:
                raise ForceRefused(f"{name} has no SMA yet")
        # Filters do not stop a Force order. Keep what they would have said
        # for the decision log, so a forced entry can be reviewed later.
        overridden = _entry_block(enriched, "LONG" if side == "BULLISH" else "SHORT", own, price=price)
        if self.status != "RUNNING":
            self.status = "RUNNING"
            self.halt_reason = ""
            # Other armed stocks keep waiting for a cross that prints after this start.
            self.hold_for_next_cross([item for item in trade_names(cfg) if item != name])
        # The bar we just looked at stays ignored, so this manual fill is not
        # reversed by a cross that was already printed.
        self.hold_for_next_cross([name])
        self._focus = name
        self.ltp = price
        now = self._now()
        async with self.lock:
            if self.inflight in IN_FLIGHT or self.inflight in ("PENDING", "TRANSIT"):
                raise ForceRefused("blocked — order PENDING/TRANSIT")
            self.inflight = "TRANSIT"
            try:
                result = await self._apply_locked(
                    signal=side,
                    cross_price=reference,
                    atr=atr,
                    adx_blocks_entry=False,
                    cfg=_cfg_for(cfg, name),
                    now=now,
                    why="AUTO_ARM_FORCE" if auto else "FORCE_ORDER",
                )
            except SlCancelFailed as exc:
                self.last_error = str(exc)
                self._order_refused(name, str(exc))
                raise ForceRefused(str(exc)) from exc
            finally:
                self.inflight = None
        self.last_signal = result
        self._signals[name] = result
        self._log_decision(
            side,
            enriched,
            _cfg_for(cfg, name),
            now,
            result,
            note=("Auto-arm force order. " if auto else "")
            + (f"Force order. Side from the last closed colour candle ({colour_note})." if colour_note else "Force order. SMA side is read from the forming bar, then the last closed bar.")
            + " Entry filters are not applied"
            + (f" (they would have refused: {overridden})." if overridden else "."),
        )
        return result

    @_own_view()
    async def close_symbol(self, symbol: str, reason: str = "MANUAL_CLOSE", trade_id: int | None = None) -> str:
        """Close one open book. Does not stop the bot or touch the other stocks.

        `trade_id` (the review's EXIT): close only that trade; if the stock now
        holds another trade, or none, nothing is sent.
        """
        name = (symbol or "").upper().strip()
        if not name or name not in self.positions:
            raise ForceRefused(f"{name or 'That stock'} has no open position")
        cfg = self.load_config()
        async with self.lock:
            if self.inflight in IN_FLIGHT or self.inflight in ("PENDING", "TRANSIT"):
                raise ForceRefused("An order is already in progress")
            self.inflight = "TRANSIT"
            saved_focus, saved_ltp = self._focus, self.ltp
            self._focus = name
            try:
                pos = self.position
                if pos is None:
                    raise ForceRefused(f"{name} has no open position")
                if trade_id is not None and pos.trade_id != trade_id:
                    raise ForceRefused(f"{name}: that trade has already closed")
                try:
                    await self._cancel_sl_verified(pos)
                except SlCancelFailed as exc:
                    self.last_error = str(exc)
                    self._order_refused(name, str(exc))
                    raise ForceRefused(str(exc)) from exc
                if self.position is None:
                    return f"{name} was already flat"
                px = self._exit_price(name, self.position)
                try:
                    await self._close_position(
                        self.position, px, reason, self._now(), _cfg_for(cfg, name)
                    )
                except SlCancelFailed as exc:
                    self.last_error = str(exc)
                    self._order_refused(name, str(exc))
                    raise ForceRefused(str(exc)) from exc
                self.position = None
                text = f"{name} closed"
                self.last_signal = text
                self._signals[name] = text
                return text
            finally:
                self.inflight = None
                self._focus = saved_focus
                self.ltp = saved_ltp

    @_own_view()
    async def reverse_position(
        self, symbol: str, close_reason: str | None = None, why: str | None = None, trade_id: int | None = None
    ) -> str:
        """Close the open trade on `symbol` and open it the other way at once (the Reverse button, reverse_exit.py).

        Market hours, the square-off, the cut-off and the Trade list are checked before the close, so those refusals
        leave the trade untouched. No cross or entry filter is read (the person decided); the caps, the loss lock and
        (in `_open`) one LIVE bot per stock still apply to the new side, and if one of them refuses it the stock is
        left flat and the result says so.
        """
        if self.status == "HALTED":
            raise ForceRefused(self.halt_reason or "Halted for the day")
        if self.status == "DAY_COMPLETED":
            raise ForceRefused(self.halt_reason or "Session already squared off")
        name = (symbol or "").upper().strip()
        held = self.positions.get(name)
        if held is None:
            raise ForceRefused(f"{name or 'That stock'} has no open position")
        if trade_id is not None and held.trade_id != trade_id:
            raise ForceRefused(f"{name}: that trade has already closed")
        cfg = self.load_config()
        clock = self._now()
        if not self._market_open(clock):
            raise ForceRefused("Market is closed. Use Close instead.")
        if clock.time() < OPENING_BUFFER_END:
            raise ForceRefused("Opening auction buffer: no new order until 09:20 IST. Use Close instead.")
        if clock.time() >= _parse_hhmm(cfg.square_off_time):
            raise ForceRefused(f"Past {cfg.square_off_time} IST square-off. Use Close instead.")
        if clock.time() >= _entry_cutoff(cfg):
            raise ForceRefused(f"No new entries after {_entry_cutoff(cfg).strftime('%H:%M')} IST. Use Close instead.")
        if name not in trade_names(cfg):
            raise ForceRefused(f"{name} is not on the Trade list, so the other side cannot open. Use Close instead.")
        enriched, price, reference, atr = await self._manual_ready(name, cfg)
        old = held.direction
        signal = "BEARISH" if old == "LONG" else "BULLISH"
        await self.close_symbol(name, reason=close_reason or reverse_exit.MANUAL_REASON)
        own = _cfg_for(cfg, name)
        # The button reverses the real position: the new order is the real opposite side, never flipped again.
        own.flip_orders = False
        # A cross already on the tape must not turn the new trade straight round.
        self.hold_for_next_cross([name])
        self.ltp = price
        now = self._now()
        async with self.lock:
            if self.inflight in IN_FLIGHT or self.inflight in ("PENDING", "TRANSIT"):
                raise ForceRefused(f"{name} closed, but the reverse was blocked: an order is in progress")
            self.inflight = "TRANSIT"
            self._focus = name
            try:
                result = await self._apply_locked(
                    signal=signal,
                    cross_price=price,
                    atr=atr,
                    adx_blocks_entry=False,
                    cfg=own,
                    now=now,
                    why=why or reverse_exit.MANUAL_REASON,
                )
            except SlCancelFailed as exc:
                self.last_error = str(exc)
                self._order_refused(name, str(exc))
                raise ForceRefused(f"{name} closed, but the reverse order was refused: {exc}") from exc
            finally:
                self.inflight = None
        text = f"{name} {old} closed and reversed: {result}"
        self.last_signal = text
        self._signals[name] = text
        self._log_decision(signal, enriched, own, now, result, note="Manual reverse: no SMA cross or entry filter is read.")
        return text

    async def _read_order(self, order_id: str) -> tuple[str, float | None]:
        fn = getattr(self.broker, "read_order", None)
        try:
            if fn is not None:
                status, price = await fn(order_id)
                return (status or "").upper(), price
            status = await self.broker.get_order_status(order_id)
            return (status or "").upper(), None
        except Exception:  # noqa: BLE001
            return "UNKNOWN", None

    async def _rejection(self, order_id: str, status: str, said: str = "") -> SlCancelFailed:
        """The refusal with Groww's reason when Groww gave one.

        A bare "Groww REJECTED the order" left no way to tell margin from a
        blocked stock or a price band. The reason is read, never acted on.
        """
        reason = (said or "").strip()
        if not reason and order_id:
            fn = getattr(self.broker, "order_remark", None)
            if fn is not None:
                try:
                    reason = (await fn(order_id) or "").strip()
                except Exception:  # noqa: BLE001
                    reason = ""
        text = f"Groww {status} the order" + (f": {reason}" if reason else "") + ". Nothing was booked."
        logger.warning("order %s %s: %s", order_id or "-", status, reason or "no reason given")
        return SlCancelFailed(text)

    # ---- LIVE orders whose state is unknown -------------------------------------------------------------------------

    def _lost_block(self, symbol: str) -> str:
        """Why this stock may not get a new order now (an earlier order's state on Groww is unknown), else ''."""
        lost = self._lost.get((symbol or "").upper())
        if not lost:
            return ""
        outside = next((lo for lo in lost if lo.kind == "OUTSIDE"), None)
        if outside is not None:
            return (f"{(symbol or '').upper()}: Groww holds {outside.side} {outside.qty} that the bot does not manage (its "
                    "stop filled after the position was closed in the Groww app). Check it on Groww. No new order on "
                    "this stock until Groww shows it flat.")
        what = ", ".join(f"{lo.kind.lower()} {lo.order_id or lo.ref}" for lo in lost)
        return (f"{(symbol or '').upper()}: the state of an earlier Groww order ({what}) is not known yet. "
                "No new order on this stock until Groww shows it.")

    def close_waits(self) -> list[dict]:
        """Stocks this bot could not close or order on because a LIVE order's state on Groww is unknown, or a close
        (panic, square-off, an exit) that waits for Groww to confirm the stop cancel. The screens show each one with the
        stock's name and "check it on Groww" (a panic that leaves a stock open must never look done)."""
        out: list[dict] = []
        # A full square-off (panic, end of day) that left stocks open is retried (`_squareoff_due`): each stock it has
        # not closed counts, whatever held it back.
        due = self._squareoff_due
        names = (
            set(self._lost)
            | {s for s, p in self.positions.items() if p is not None and p.pending_exit}
            | ({s for s, p in self.positions.items() if p is not None and (p.mode or "").upper() == "LIVE"} if due else set())
        )
        for sym in sorted(n for n in names if n):
            pos = self.positions.get(sym)
            pending = ((pos.pending_exit or due) if pos is not None else "") or ""
            lost_why = self._lost_block(sym)
            if not lost_why and not pending:
                continue
            why = lost_why or self._close_wait.get(sym) or self._signals.get(sym) or (
                f"{sym}: Groww has not confirmed that the bot's stop was cancelled, so no exit was sent (it could sell "
                "twice). The stop stays in charge; the close is tried again every few seconds."
            )
            out.append(
                {
                    "symbol": sym,
                    "held": pos is not None,
                    "side": ("LONG" if pos.direction == "LONG" else "SHORT") if pos is not None else "",
                    "qty": int(pos.qty) if pos is not None else 0,
                    # What could not go: "Panic", "Square-off", an exit's reason; "" = only new orders are blocked.
                    "close": _close_label(pending),
                    "unknown": bool(lost_why),
                    "why": why,
                    "check": f"Check {sym} on Groww (its orders and its position) before you do anything else on it.",
                }
            )
        for gone in [k for k in self._close_wait if k not in names]:
            self._close_wait.pop(gone, None)
        return out

    def _lost_load(self) -> None:
        """After a restart: the unknown orders this bot left (lost_orders.json), and the orders it was sending or
        following when it stopped: those are unknown now too. Records from an earlier session are dropped (MIS DAY
        orders end with their day); an unreadable file is a critical alert (orders may be working on Groww)."""
        try:
            path = lost_orders_path()
            if not path.exists():
                return
            data = json.loads(path.read_text() or "{}")
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
        except Exception as exc:  # noqa: BLE001
            logger.exception("could not read the unknown-orders file")
            self._alert(
                f"PalTra ALERT\nThe bot's list of LIVE orders in an unknown state ({lost_orders_path().name}) could not "
                f"be read after a restart ({exc}). An order may be working on Groww that the bot does not know: check "
                "Groww's orders and positions.",
                critical=True,
                call=True,
            )
            return
        today = self._now().date().isoformat()
        for raw in data.get(str(self.config_id), []) or []:
            try:
                lo = LostOrder(**{k: raw[k] for k in raw if k in LostOrder.__dataclass_fields__})
            except Exception:  # noqa: BLE001
                continue
            if lo.day and lo.day != today:
                logger.warning("dropping the unknown %s order %s of %s: an earlier session", lo.kind, lo.order_id or lo.ref, lo.day)
                continue
            lo.sent_at = time.monotonic() - LOST_ALERT_SEC  # its age is not known: alert soon if still unknown
            lo.absent_since, lo.alerted = None, False
            self._lost.setdefault(lo.symbol, []).append(lo)
        self._lost_save()  # drops the earlier sessions' records from the file

    def _lost_save(self) -> None:
        try:
            path = lost_orders_path()
            try:
                data = json.loads(path.read_text() or "{}") if path.exists() else {}
                if not isinstance(data, dict):
                    data = {}
            except Exception:  # noqa: BLE001 - an unreadable file must not stop the journal: write it afresh
                logger.exception("the unknown-orders file was unreadable; writing it afresh")
                data = {}
            rows = [asdict(lo) for items in self._lost.values() for lo in items]
            known = {lo.ref for items in self._lost.values() for lo in items if lo.ref}
            rows += [asdict(lo) for ref, lo in self._sending.items() if ref not in known]
            if rows:
                data[str(self.config_id)] = rows
            else:
                data.pop(str(self.config_id), None)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, path)  # a crash mid-write leaves the old file whole
        except Exception:  # noqa: BLE001 - the list in memory still guards this process
            logger.exception("could not save the unknown-orders file")

    def _sent_done(self, *acks) -> None:
        """These orders are settled (booked, or known not working): no longer followed after a restart."""
        gone = False
        for ack in acks:
            ref = getattr(ack, "ref", "") or (ack if isinstance(ack, str) else "")
            if ref and self._sending.pop(ref, None) is not None:
                gone = True
        if gone:
            self._lost_save()

    def _lost_add(self, lo: LostOrder, alert: bool = False) -> None:
        lo.symbol = (lo.symbol or "").upper()
        if not lo.sent_at:
            lo.sent_at = time.monotonic()
        self._lost.setdefault(lo.symbol, []).append(lo)
        self._lost_save()
        text = self._lost_block(lo.symbol)
        self._signals[lo.symbol] = text
        self.last_error = text
        logger.warning(text)
        if alert:
            self._lost_alert(lo)

    def _lost_alert(self, lo: LostOrder) -> None:
        if lo.alerted:
            return
        lo.alerted = True
        what = {"ENTRY": "entry", "EXIT": "exit", "SL": "stop-loss"}.get(lo.kind, lo.kind.lower())
        self._alert(
            f"PalTra ALERT\n{lo.symbol}: Groww's answer for a {what} order ({lo.side} {lo.qty}, "
            f"{lo.order_id or 'ref ' + lo.ref}) was lost or the order was not confirmed cancelled, and its state is "
            "still not known. The bot sends no new order on this stock until Groww shows it. Check the stock on Groww.",
            critical=True,
            call=True,
        )

    def _lost_drop(self, lo: LostOrder) -> None:
        items = self._lost.get(lo.symbol) or []
        if lo in items:
            items.remove(lo)
        if not items:
            self._lost.pop(lo.symbol, None)
        self._lost_save()

    async def _place_live(self, kind: str, symbol: str, side: str, qty: int, call, **lost_kw):
        """Send one order through `call()`. Its reference id is written down first (`_sending`, saved), so a crash
        while it is out can still find it. A lost answer (`OrderUnknown`) is never "not placed": the order is looked
        up by its reference id; found = its ack. Still unknown = recorded (`_lost_add`, the stock is blocked) and
        `SlCancelFailed` (ENTRY / SL) or `ExitUnknown` (EXIT) is raised. The ack carries `ref`; the caller calls
        `_sent_done(ack)` once the order is booked or known not working."""
        from groww_client import ORDER_REF, OrderAck, OrderUnknown, new_order_ref

        ref = new_order_ref()
        journal = LostOrder(kind=kind, symbol=(symbol or "").upper(), side=side, qty=int(qty), ref=ref,
                            sent_at=time.monotonic(), day=self._now().date().isoformat(), **lost_kw)
        self._sending[ref] = journal
        self._lost_save()
        token = ORDER_REF.set(ref)
        try:
            ack = await call()
        except OrderUnknown as exc:
            error = str(exc)
        except Exception:
            self._sent_done(ref)  # Groww answered "no": nothing is working
            raise
        else:
            journal.order_id = str(getattr(ack, "order_id", "") or "")
            try:
                ack.ref = ref
            except Exception:  # noqa: BLE001 - a broker's own ack type; the journal entry then stays until a restart
                pass
            return ack
        finally:
            ORDER_REF.reset(token)
        find = getattr(self.broker, "find_order", None)
        for attempt in range(LOST_LOOKUPS if find is not None else 0):
            if attempt:
                await self._sleep(0.5)
            try:
                got = await find(ref)
            except Exception:  # noqa: BLE001 - the read failed: try again
                continue
            if got is None:
                continue  # not there (yet): it may still arrive
            logger.warning("%s %s order %s: the answer was lost, found by its reference %s", symbol, kind, got["order_id"], ref)
            journal.order_id = got["order_id"]
            ack = OrderAck(got["order_id"], got["status"] or "PENDING", got.get("price"))
            ack.ref = ref
            return ack
        self._sending.pop(ref, None)
        self._lost_add(journal, alert=kind == "SL")
        text = f"Groww's answer to the {kind.lower()} order was lost ({error}) and the order is not found yet."
        if kind == "EXIT":
            raise ExitUnknown(text)
        raise SlCancelFailed(text)

    async def _cancel_confirmed(self, order_id: str, reads: int | None = None) -> tuple[str, float | None]:
        """Cancel an order and wait until Groww shows it finished: (status, average price), the status being a
        filled, cancelled / rejected or failed word. CANCELLATION_REQUESTED is not finished (it can still fill).
        Raises `OrderStillWorking` when it is not shown finished in time."""
        from groww_client import TERMINAL_CANCELLED, TERMINAL_FILLED

        sent = False
        for i in range(reads or CANCEL_CONFIRM_READS):
            if not sent or i % 4 == 3:
                try:
                    await self.broker.cancel_order(order_id)
                    sent = True
                except Exception as exc:  # noqa: BLE001 - it may be filled or gone: the status decides
                    logger.warning("cancel of %s failed: %s", order_id, exc)
            status, seen = await self._read_order(order_id)
            if status in TERMINAL_FILLED or status in TERMINAL_CANCELLED or status in _DONE_STATUSES:
                return status, seen
            await self._sleep(0.5)
        raise OrderStillWorking(f"Groww order {order_id} was not confirmed cancelled")

    async def _resolve_lost(self, cfg: BotConfig) -> None:
        """Every pass: read Groww for each order whose state is unknown and settle it (see `_settle_lost`)."""
        if not self._lost:
            return
        async with self.lock:
            if self.inflight:
                return
            self.inflight = "TRANSIT"
            saved_focus, saved_ltp = self._focus, self.ltp
            try:
                for symbol in list(self._lost):
                    for lo in list(self._lost.get(symbol) or []):
                        self._focus = symbol
                        self.ltp = self._ltps.get(symbol, 0.0)
                        try:
                            done = await self._settle_lost(_cfg_for(cfg, symbol), lo)
                        except OrderStillWorking:
                            done = False  # its cancel has not landed yet: read again next pass
                        except Exception:  # noqa: BLE001 - still unknown: tried again next pass
                            logger.exception("could not settle the unknown order %s", lo.order_id or lo.ref)
                            done = False
                        if done:
                            self._lost_drop(lo)
                        elif time.monotonic() - lo.sent_at >= LOST_ALERT_SEC:
                            self._lost_alert(lo)
            finally:
                self.inflight = None
                self._focus, self.ltp = saved_focus, saved_ltp

    async def _settle_lost(self, cfg: BotConfig, lo: LostOrder) -> bool:
        """One unknown order. True once its state is known and acted on: a found ENTRY / EXIT still working is
        cancelled (confirmed) first; a filled ENTRY is booked with its stop; a filled EXIT closes (part of) its trade;
        a found SL becomes the trade's stop. A reference Groww keeps saying it does not know is taken as never placed
        after LOST_ABSENT_SEC. False while still unknown."""
        from groww_client import TERMINAL_CANCELLED, TERMINAL_FILLED

        symbol = lo.symbol
        if lo.kind == "OUTSIDE":
            # Shares the bot's stop bought / sold after a close in the Groww app: blocked until Groww shows it flat.
            return await self._groww_net(symbol) == 0
        status, price = "", None
        if not lo.order_id:
            find = getattr(self.broker, "find_order", None)
            if find is None:
                return False
            try:
                got = await find(lo.ref)
            except Exception:  # noqa: BLE001
                return False
            if got is None:
                now_m = time.monotonic()
                if lo.absent_since is None:
                    lo.absent_since = now_m
                if now_m - lo.absent_since < LOST_ABSENT_SEC:
                    return False
                status = "NOT_PLACED"
            else:
                lo.order_id = got["order_id"]
                self._lost_save()
                status, price = got["status"], got.get("price")
        else:
            status, price = await self._read_order(lo.order_id)
            if status in ("UNKNOWN", ""):
                return False
        finished = status == "NOT_PLACED" or status in TERMINAL_FILLED or status in TERMINAL_CANCELLED or status in _DONE_STATUSES
        pos = self.positions.get(symbol)
        mine = pos is not None and (lo.kind == "ENTRY" or pos.trade_id == lo.trade_id or (
            # A stop sent while its trade was being booked (journalled before the trade id existed): the stop of the
            # position held on this stock when it closes that position's side.
            lo.kind == "SL" and not lo.trade_id and lo.side == ("SELL" if pos.direction == "LONG" else "BUY")))
        if lo.kind == "SL" and not finished:
            if mine and not pos.sl_order_id:
                # The stop is working on Groww: it is this trade's stop.
                pos.sl_order_id = lo.order_id
                pos.stop_cancelled, pos.naked_since, pos.naked_alerted, pos.stop_dead_at = False, None, False, None
                self._save_stop_id(pos)
                self._signals[symbol] = f"{symbol}: the stop {lo.order_id} whose answer was lost is working on Groww."
                return True
            finished = True  # no trade wants it: take it away below
            status, price = await self._cancel_confirmed(lo.order_id, reads=SETTLE_CANCEL_READS)
        elif not finished:
            # An entry / exit left working: take it away. A few reads a pass, so the other stocks' stops are not held up.
            status, price = await self._cancel_confirmed(lo.order_id, reads=SETTLE_CANCEL_READS)
        filled = status in TERMINAL_FILLED
        if lo.kind == "SL":
            if mine and not pos.sl_order_id:
                if filled:
                    pos.sl_order_id = lo.order_id  # the stop watch books it at the stop's own price
                    self._save_stop_id(pos)
                else:
                    pos.stop_cancelled = True  # nothing of ours works on Groww: the stop may be placed again
                    self._save_stop_id(pos)
                    if pos.naked_since is None:
                        self._mark_naked(pos, symbol, "lost stop", f"Groww shows the stop {status.lower()}")
            return True
        net = await self._groww_net(symbol)
        if net is None:
            return False  # the shares held are not known: try again
        if lo.kind == "ENTRY":
            direction = lo.ctx.get("direction") or ("LONG" if lo.side == "BUY" else "SHORT")
            if any(other is not lo for other in self._lost.get(symbol, [])):
                # Another order on this stock (its stop, say) is still unknown: booking now would place a second stop.
                return False
            held = 0
            if (direction == "LONG" and net > 0) or (direction == "SHORT" and net < 0):
                held = min(abs(int(net)), int(lo.qty)) if int(lo.qty) > 0 else abs(int(net))
            if held and pos is None:
                ack = SimpleNamespace(order_id=lo.order_id, status=status, fill_price=price)
                self.position = None
                self._alert(f"{symbol}: an entry whose answer was lost filled {held} share(s) on Groww; booked now with its stop.")
                await self._book_entry(
                    cfg, direction, bool(lo.ctx.get("flipped")), held, ack, float(lo.ctx.get("order_price") or 0.0),
                    float(lo.ctx.get("cross_price") or 0.0), float(lo.ctx.get("atr") or 0.0), self._now(),
                    lo.ctx.get("why") or "SMA_CROSS", True,
                )
            elif held and not (pos.direction == direction and abs(int(net)) == int(pos.qty)):
                # (Shares matching the trade the bot holds are that trade: an entry followed when the process stopped
                # and already booked before it did.)
                self._alert(f"PalTra ALERT\n{symbol}: an entry whose answer was lost filled while the bot holds another "
                            "trade on it. Check the stock on Groww.", critical=True, call=True)
            return True
        # EXIT
        if not mine:
            return True
        left = 0
        if (pos.direction == "LONG" and net > 0) or (pos.direction == "SHORT" and net < 0):
            left = abs(int(net))
        if left == 0:
            px = float(price or await self._real_exit_price(pos, symbol))
            px, costs = self._exit_costs(pos, round_price(symbol, px))
            self._finalize_trade(pos.trade_id, px, lo.reason or STOP_SOLD_OUTSIDE, self._now(), costs, extremes=(pos.high, pos.low))
            self.positions.pop(symbol, None)
            self._signals[symbol] = f"{symbol}: the exit whose answer was lost filled at {px:.2f} — flat"
            return True
        if left < int(pos.qty):
            ack = SimpleNamespace(order_id=lo.order_id, fill_price=price)
            await self._note_part_exit(pos, cfg, ack, int(pos.qty), net, float(price or self.ltp or pos.entry_price))
        if pos.stop_active and not pos.sl_order_id:
            # A LIVE exit goes out only once its stop is confirmed cancelled (or there was none): nothing of ours is
            # working on Groww now, so the stop may be placed again (also after a restart, which forgets that flag).
            pos.stop_cancelled = True
            self._save_stop_id(pos)
        if pos.stop_active and not pos.sl_order_id and pos.stop_cancelled and pos.naked_since is None:
            self._mark_naked(pos, symbol, lo.reason or "exit", "the exit did not fill")
        return True

    async def _require_live_fill(self, ack, cfg: BotConfig, kind: str = "ENTRY", **lost_kw):
        """Return only when Groww has filled this order.

        A DAY limit that is still pending is cancelled, and the cancel is confirmed (`_cancel_confirmed`): leaving it
        working is how a batch of orders filled hours later, after this screen already showed them as done. One not
        shown finished is recorded as unknown (`_lost_add`, the stock is blocked) and `ExitUnknown` (EXIT) or
        `SlCancelFailed` is raised; `ExitUnfilled` only once Groww shows it cancelled.
        """
        from groww_client import TERMINAL_CANCELLED, TERMINAL_FILLED

        status = (getattr(ack, "status", "") or "").upper()
        order_id = str(getattr(ack, "order_id", "") or "")
        if not order_id or order_id.startswith(("LIVE", "PAPER")):
            raise SlCancelFailed(getattr(ack, "message", "") or "Groww did not accept the order. Nothing was booked.")
        if status in TERMINAL_CANCELLED or status in {"REJECTED", "FAILED", "FAILURE"}:
            raise await self._rejection(order_id, status, getattr(ack, "message", "") or "")
        price = getattr(ack, "fill_price", None)
        if status not in TERMINAL_FILLED:
            for _ in range(6):
                await self._sleep(0.5)
                status, seen = await self._read_order(order_id)
                if seen:
                    price = seen
                if status in TERMINAL_FILLED:
                    break
                if status in TERMINAL_CANCELLED or status in {"REJECTED", "FAILED", "FAILURE"}:
                    raise await self._rejection(order_id, status)
        if status in TERMINAL_FILLED:
            for _ in range(2 if not price else 0):
                # Filled, but the read of its average price failed: the order's own price is not the fill.
                await self._sleep(0.5)
                _again, price = await self._read_order(order_id)
                if price:
                    break
            ack.status = status
            if price:
                ack.fill_price = price
            return ack
        try:
            status, seen = await self._cancel_confirmed(order_id)
        except OrderStillWorking as exc:
            ref = getattr(ack, "ref", "") or ""
            lo = self._sending.pop(ref, None)
            if lo is None:
                # Not journalled (a broker without references): side and quantity from the order client's own record.
                side = getattr(self.broker, "_orders", {}).get(order_id)
                lo = LostOrder(
                    kind=kind, symbol=(cfg.symbol or "").upper(), side=getattr(side, "side", "") or "",
                    qty=int(getattr(side, "qty", 0) or 0), ref=ref, **lost_kw,
                )
            lo.order_id = order_id  # its send time stays the journal's: the alert clock started when it went out
            self._lost_add(lo)
            if kind == "EXIT":
                raise ExitUnknown(f"{exc}; it may still fill.") from exc
            raise SlCancelFailed(f"{exc}; it may still fill.") from exc
        if status in TERMINAL_FILLED:
            ack.status = status
            if seen:
                ack.fill_price = seen
            return ack
        raise ExitUnfilled(
            "That order was still pending at Groww, so it was cancelled. It will not fill later."
        )

    def _book_not_on_groww(self, pos: OpenPosition, now: dt.datetime) -> None:
        """The screen had a position Groww does not. Remove it without an order.

        It was never a fill, so it gives its slot back to the daily cap.
        """
        if pos.part_qty:
            # A part-filled exit closed some of it for real: those shares are booked, the rest at no P&L.
            px, costs = self._exit_costs(pos, pos.entry_price)
            self._finalize_trade(pos.trade_id, px, "NOT_ON_GROWW", now, costs)
            return
        costs = {"gross_pnl": 0.0, "total_charges": 0.0, "net_pnl": 0.0}
        self._finalize_trade(pos.trade_id, pos.entry_price, "NOT_ON_GROWW", now, costs)
        self._uncount_trade(pos.trade_id)

    def _exit_costs(self, pos: OpenPosition, px: float) -> tuple[float, dict]:
        """The exit price and costs to book when a trade closes at `px`. Shares an earlier part-filled exit closed
        (`pos.part_qty`) are counted at their own price: the booked price is the average over all the trade's shares."""
        qty = int(pos.qty)
        if pos.part_qty > 0:
            qty += int(pos.part_qty)
            px = (float(pos.part_value) + float(px) * int(pos.qty)) / qty
        buy, sell = legs_for(pos.direction, pos.entry_price, px)
        return round(px, 2), self._charges(buy, sell, qty)

    async def _note_part_exit(self, pos: OpenPosition, cfg: BotConfig, ack, sent: int, net_after: int | None, ask: float) -> int:
        """LIVE: an exit for `sent` shares did not fill whole and is no longer working. Groww's book says how many
        shares are left; the ones that did fill leave the position now (quantity, trade row), so the stop placed
        again, the next exit and every stop move are for the shares Groww really holds. Returns the shares left."""
        for _ in range(3 if net_after is None else 0):
            # A failed read must not leave the old quantity on the position (the next stop would be for too many).
            await self._sleep(0.5)
            net_after = await self._groww_net((cfg.symbol or "").upper())
            if net_after is not None:
                break
        if net_after is None:
            return sent
        left = abs(int(net_after))
        same_side = (pos.direction == "LONG" and net_after > 0) or (pos.direction == "SHORT" and net_after < 0)
        if not same_side or left >= int(pos.qty):
            return min(sent, left) if same_side else sent
        done = int(pos.qty) - left
        _status, seen = await self._read_order(str(getattr(ack, "order_id", "") or ""))
        price = float(seen or getattr(ack, "fill_price", None) or ask)
        pos.part_qty += done
        pos.part_value += done * price
        pos.qty = left
        try:
            with session_factory()() as db:
                row = db.get(TradeLog, pos.trade_id)
                if row is not None and row.exit_time is None:
                    row.exit_part_qty = int(pos.part_qty)
                    row.exit_part_value = float(pos.part_value)
                    db.commit()
        except Exception:  # noqa: BLE001 - the position in memory is already right
            logger.exception("could not save the part exit of trade %s", pos.trade_id)
        symbol = (cfg.symbol or "").upper()
        text = (
            f"{symbol}: the exit filled only {done} of {done + left} share(s) at {price:.2f}; "
            f"the rest of the order was cancelled. {left} share(s) still held."
        )
        self._signals[symbol] = text
        self.last_signal = text
        self._alert(text)
        return left

    def _uncount_trade(self, trade_id: int) -> None:
        with session_factory()() as db:
            row = db.get(TradeLog, trade_id)
            day = row.date if row is not None else None
            sym = (row.symbol or "").upper() if row is not None else ""
        if trade_id <= self._count_floor():
            return  # already left out of the count by a reset
        if day == self._session_date and self.trades_today > 0:
            self.trades_today -= 1
            if self._stock_trades.get(sym, 0) > 0:
                self._stock_trades[sym] -= 1

    async def _drop_positions_groww_does_not_hold(self, cfg: BotConfig) -> None:
        """A local open row whose Groww book is flat is not a live position.

        Sending an exit for it would open the other side. That is the order
        that showed up on Groww hours after this screen still looked fine.
        """
        if (cfg.trading_mode or "").upper() != "LIVE" or self.inflight:
            return
        now_m = time.monotonic()
        if now_m - getattr(self, "_phantom_check_at", 0.0) < 15:
            return
        self._phantom_check_at = now_m
        for symbol in list(self.positions):
            pos = self.positions.get(symbol)
            if pos is None or (pos.mode or "").upper() != "LIVE":
                continue
            if pos.sl_order_id or pos.naked_since is not None or self._lost_block(symbol):
                # Its own stop order (or the no-stop watch) says how it closed: `_watch_stop` books a filled stop at
                # Groww's price. Booking it here as "not on Groww" wrote a real stop-loss as ₹0 and gave back its slot.
                continue
            opened = pos.entry_time
            if opened is not None and opened.tzinfo is None:
                opened = opened.replace(tzinfo=IST)
            if opened is not None and (self._now() - opened).total_seconds() < 20:
                continue
            net = await self._groww_net(symbol)
            if net != 0:
                continue
            self._focus = symbol
            # Closed outside the bot (the Groww app) when Groww's book shows this trade's own closing leg: booked at
            # that price. Else it never was on Groww: booked at ₹0 as before.
            price = await self._own_close_price(pos, symbol)
            if price:
                px, costs = self._exit_costs(pos, round_price(symbol, price))
                self._finalize_trade(pos.trade_id, px, STOP_SOLD_OUTSIDE, self._now(), costs, extremes=(pos.high, pos.low))
                self.position = None
                text = f"{symbol} was closed outside the bot (the Groww app) at {px:.2f}. Booked here. No order was sent."
                self.last_signal = text
                self._signals[symbol] = text
                self._alert(f"{symbol}: closed outside the bot (the Groww app) at {px:.2f}. The bot booked the trade.")
                continue
            self._book_not_on_groww(pos, self._now())
            self.position = None
            text = f"{symbol} is not on Groww. Removed it here. No order was sent."
            self.last_signal = text
            self._signals[symbol] = text

    async def _open(
        self,
        direction: str,
        cross_price: float,
        atr: float,
        cfg: BotConfig,
        now: dt.datetime,
        why: str = "SMA_CROSS",
    ) -> None:
        """Book a position only once the broker confirms the fill.

        A refused, failed, or cancelled entry raises before anything is
        booked or counted, so the stock stays FLAT and the daily trade cap
        is not used up. Shares Groww did fill are always booked, even when
        the stop that follows is refused, so a real position is never lost.

        `direction` is the signal's side. With the flip strategy on, the order
        goes the other way; the stop and target guard that real position.
        """
        flipped = flips_orders(cfg)
        if flipped:
            direction = _opposite(direction)
        side = "BUY" if direction == "LONG" else "SELL"
        live = (cfg.trading_mode or "").upper() == "LIVE"
        broker_mode = getattr(self.broker, "mode", None)
        if isinstance(broker_mode, str) and broker_mode.upper() == "LIVE" and not live:
            # The PAPER/LIVE switch moved while this pass was running: the order client already follows LIVE while
            # this pass still holds the PAPER settings, so a trade booked as practice would send a real order.
            # (The other way is already safe: a LIVE pass refuses the practice order id it gets back.)
            raise SlCancelFailed("the PAPER/LIVE switch changed during this pass; no order was sent")
        guard = self.live_guard
        if live and guard is not None:
            # Last check before real money: another LIVE bot may own this stock.
            refused = guard(self.bot_id, [cfg.symbol])
            if refused:
                raise SlCancelFailed(refused)
        gate = self.entry_gate
        if gate is not None:
            refused = gate(self, cfg.symbol)
            if refused:
                raise SlCancelFailed(refused)
        qty = self._order_qty(cfg)
        # The order goes out at the market price now. cross_price stays the
        # signal candle's close, so entry minus cross is the real fill lag.
        order_price = self._market_price(cfg.symbol, cross_price)
        risk = self.risk_gate
        if risk is not None:
            # All the bots as one account: too much money, too many trades or too many alike already open (a
            # refusal, str), or the quantity that risks the same ₹ and fits the book's volatility budget (int).
            got = risk(self, cfg.symbol, direction, qty, order_price, cfg=cfg)
            if isinstance(got, str) and got:
                raise SlCancelFailed(f"{got}. No order was placed.")
            if isinstance(got, int) and not isinstance(got, bool) and got >= 1 and got != qty:
                sym = (cfg.symbol or "").upper()
                note = f"{sym} {qty} → {got} share(s) — portfolio risk"
                self._signals[sym] = note
                self.last_signal = note
                qty = got
        practice = (cfg.trading_mode or "PAPER").upper()
        if self.uses_wallet and practice in ("PAPER", "REPLAY"):
            # A locked wallet short of the margin buys as many shares as the free balance covers (fit_qty).
            try:
                fitted, cut = paper_wallet.fits(qty, order_price)
            except Exception:  # noqa: BLE001
                logger.exception("paper wallet size check failed for %s", cfg.symbol)
                fitted, cut = qty, None
            if cut:
                if fitted < 1:
                    raise SlCancelFailed(f"{cut}. No order was placed.")
                sym = (cfg.symbol or "").upper()
                note = f"{sym} {qty} → {fitted} share(s) — {cut}"
                self._signals[sym] = note
                self.last_signal = note
                qty = fitted
            # Practice wallet: block the margin, borrowing any shortfall. A locked wallet refuses instead.
            try:
                loan = paper_wallet.cover(cfg.symbol, qty, order_price, bot=self.bot_id, replay=practice == "REPLAY")
            except paper_wallet.WalletLocked as exc:
                raise SlCancelFailed(str(exc)) from exc
            except Exception:  # noqa: BLE001
                logger.exception("paper wallet margin check failed for %s", cfg.symbol)
                loan = None
            if loan is not None:
                self.wallet_loan = loan
        symbol_now = (cfg.symbol or "").upper()
        blocked = self._lost_block(symbol_now)
        if blocked:
            # An earlier order on this stock is in an unknown state: a new entry could double the position.
            raise SlCancelFailed(blocked)
        # What a lost entry needs to be booked later, if Groww filled it (`_settle_lost`).
        ctx = {"direction": direction, "flipped": flipped, "order_price": order_price, "cross_price": cross_price,
               "atr": atr, "why": why}
        if live:
            try:
                ack = await self._place_live(
                    "ENTRY", symbol_now, side, qty, lambda: self.broker.place_entry(cfg.symbol, side, qty, order_price), ctx=ctx,
                )
            except SlCancelFailed:
                raise
            except Exception as exc:  # noqa: BLE001 - Groww answered "no": nothing was placed
                raise SlCancelFailed(str(exc) or "Groww did not accept the entry") from exc
        else:
            try:
                ack = await self.broker.place_entry(cfg.symbol, side, qty, order_price)
            except Exception as exc:  # noqa: BLE001
                raise SlCancelFailed(str(exc) or "Groww did not accept the entry") from exc
        if live:
            try:
                ack = await self._require_live_fill(ack, cfg, "ENTRY", ctx=ctx)
            except SlCancelFailed:
                if self._lost_block(symbol_now):
                    raise  # still working on Groww: booked once its state is known (`_settle_lost`)
                # A cancelled order can still have part-filled. Groww's book
                # is the truth: book what it holds, otherwise stay FLAT.
                held = await self._held_after_failed_entry(cfg.symbol, direction, qty)
                if held is None:
                    # Groww's book could not be read: shares may be held with no stop. Followed as an unknown order
                    # (`_settle_lost` reads the book again and books what Groww holds, with its stop).
                    ref = getattr(ack, "ref", "") or ""
                    lo = self._sending.pop(ref, None) or LostOrder(
                        kind="ENTRY", symbol=symbol_now, side=side, qty=int(qty), ref=ref, ctx=ctx)
                    lo.order_id = str(getattr(ack, "order_id", "") or "")
                    self._lost_add(lo)
                    raise
                if not held:
                    self._sent_done(ack)  # Groww shows it finished with nothing held
                    raise
                qty = held
                # The shares part-filled before the cancel: booked at their own average, not the order's limit (the stop
                # was placed from the limit and could land on the wrong side of the price).
                fill_fn = getattr(self.broker, "order_fill", None)
                avg = None
                if fill_fn is not None and getattr(ack, "order_id", ""):
                    try:
                        avg = await fill_fn(ack.order_id)
                    except Exception:  # noqa: BLE001
                        avg = None
                if avg:
                    try:
                        ack = replace(ack, fill_price=float(avg))
                    except TypeError:  # not a dataclass (a test broker's answer)
                        ack.fill_price = float(avg)
        elif (ack.status or "").upper() in ("REJECTED", "FAILED", "FAILURE", "CANCELLED", "CANCELED"):
            raise SlCancelFailed(f"Entry rejected: {ack.message or ack.status}")
        await self._book_entry(cfg, direction, flipped, qty, ack, order_price, cross_price, atr, now, why, live)

    async def _book_entry(
        self,
        cfg: BotConfig,
        direction: str,
        flipped: bool,
        qty: int,
        ack,
        order_price: float,
        cross_price: float,
        atr: float,
        now: dt.datetime,
        why: str,
        live: bool,
    ) -> None:
        """Book a filled entry (`direction` is the real position's side) and place its stop. Also books an entry whose
        answer was lost once Groww shows it filled (`_settle_lost`)."""
        fill = round_price(cfg.symbol, ack.fill_price or order_price)
        sl = self._sl_price(direction, fill, atr, float(cfg.atr_multiplier), cfg.symbol)
        atr_distance = abs(fill - sl)
        trailing = uses_gap_stop(cfg, live)
        target = None
        if trailing:
            gap_now = self._closed_gap_pct(cfg.symbol, cfg)
            sl_gap, tp_gap = gap_levels(
                direction,
                fill,
                gap_now,
                float(getattr(cfg, "gap_sl_mult", 1.0) or 1.0),
                float(getattr(cfg, "gap_tp_mult", 2.0) or 2.0),
                float(getattr(cfg, "gap_min_pct", 0.2) or 0.0),
            )
            sl = round_price(cfg.symbol, sl_gap)
            target = round_price(cfg.symbol, tp_gap)
        tsl_points = tsl_step = None
        if uses_tsl(cfg):
            tsl_points, tsl_step, tgt_points = tsl_settings(cfg, entry_price=fill, atr=atr)
            sl_tsl, tp_tsl = tsl_entry_levels(direction, fill, tsl_points, tgt_points)
            sl = round_price(cfg.symbol, sl_tsl)
            target = round_price(cfg.symbol, tp_tsl) if tp_tsl is not None else None
        if target is None and not trailing:
            # ATR target: a multiple of the same ATR the stop was sized from (ATR / Supertrend / VWAP stops).
            tp_atr = atr_target.level(cfg, direction, fill, atr)
            target = round_price(cfg.symbol, tp_atr) if tp_atr is not None else None
        st_stop = supertrend.stop_on(cfg)
        vw_stop = vwap_stop.stop_on(cfg)
        st_bar = vw_bar = None
        if st_stop or vw_stop:
            # The Supertrend and VWAP stops are placed on the same candles they trail on (`_exit_frame`): in candle
            # colour / pattern mode the colour candles, not the bot's own 1-minute ones (owner's R2122-392 case: a
            # 15-minute colour buy got a 1-minute Supertrend / ATR stop 105 points away and was stopped in 40 s).
            sym = (cfg.symbol or "").upper()
            own = self._frames.get(sym)
            frame = self._exit_frame(sym, cfg)
            closed = frame.iloc[:-1] if frame is not None and len(frame) > 1 else None
            line_atr = atr
            if frame is not own and closed is not None:
                line_atr = vwap_stop._atr(closed) or atr
            if line_atr != atr:
                # The fallback until the line guards the trade: the ATR stop on those candles.
                sl = round_price(cfg.symbol, self._sl_price(direction, fill, line_atr, float(cfg.atr_multiplier), cfg.symbol))
            if st_stop:
                line = supertrend.stop_level(closed, direction, cfg)
                # The line only when it is on the safe side of the fill; else the ATR stop until it is.
                if line is not None and ((direction == "LONG" and line < fill) or (direction == "SHORT" and line > fill)):
                    sl = round_price(cfg.symbol, line)
                st_bar = _closed_bar_ts(frame)
            if vw_stop:
                # VWAP ∓ buffer × ATR, only when it is on the safe side of the fill; else the ATR stop until it is.
                line = vwap_stop.stop_level(closed, direction, cfg, price=fill, atr=line_atr)
                if line is not None:
                    sl = round_price(cfg.symbol, line)
                vw_bar = _closed_bar_ts(frame)
        sm_stop = smart_stop.stop_on(cfg) and not trailing and not tsl_step
        sm_info: dict = {}
        sm_room = None
        if sm_stop:
            sym = (cfg.symbol or "").upper()
            sm_info = smart_stop.room(
                self._tapes.get(sym), direction, fill, cfg, before_ts=int(now.timestamp()), fallback=atr_distance,
                minutes=self._exit_minutes(sym, cfg),
            )
            sm_room = float(sm_info["rs"])
            sl = round_price(cfg.symbol, fill - sm_room if direction == "LONG" else fill + sm_room)
            self._signals[sym] = f"{sym} smart stop {sl:.2f} — {smart_stop.describe(sm_info)}"
        sl_side = "SELL" if direction == "LONG" else "BUY"
        sl_id = ""
        sl_error = ""
        stop_active = bool(getattr(cfg, "use_stop", True))
        sl_lost = False
        sl_ack = None
        if stop_active:
            try:
                if live:
                    sl_ack = await self._place_live(
                        "SL", (cfg.symbol or "").upper(), sl_side, qty, lambda: self.broker.place_sl(cfg.symbol, sl_side, qty, sl),
                    )
                else:
                    sl_ack = await self.broker.place_sl(cfg.symbol, sl_side, qty, sl)
                sl_id = sl_ack.order_id
            except Exception as exc:  # noqa: BLE001
                sl_error = str(exc) or "Groww refused the stop"
                # The stop's answer was lost: it may be working. Never send an exit next to it (`_settle_lost` finds it).
                sl_lost = bool(self._lost_block(cfg.symbol))
        trade_id = self._insert_open_trade(
            cfg=cfg,
            direction=direction,
            fill=fill,
            cross_price=cross_price,
            atr=atr,
            sl=sl,
            now=now,
            qty=qty,
            stop_active=stop_active,
            flipped=flipped,
            entry_reason=why,
            entry_regime=handoff_log.regime_json(self._regime_at(cfg, (cfg.symbol or "").upper())),
            entry_flow=self._entry_flow(cfg, now),
        )
        self.trades_today += 1
        self._stock_trades[(cfg.symbol or "").upper()] = self._stock_trades.get((cfg.symbol or "").upper(), 0) + 1
        self.skips.entered((cfg.symbol or "").upper(), _opposite(direction) if flipped else direction, now.timestamp())
        self._rejects.pop((cfg.symbol or "").upper(), None)
        if live and sl_id:
            self._save_stop_id(SimpleNamespace(mode="LIVE", trade_id=trade_id, sl_order_id=sl_id))
        if live:
            # Booked (and its stop id saved): a restart restores them from the trade book from here on.
            self._sent_done(ack, sl_ack if sl_id else None)
        self._alert(
            fill_alert(
                mode=(cfg.trading_mode or "PAPER").upper(),
                direction=direction,
                symbol=cfg.symbol,
                qty=qty,
                fill=fill,
                stop=sl if stop_active else None,
                when=now,
                day=self._day_totals(cfg.symbol),
            )
        )
        self.position = OpenPosition(
            direction=direction,
            qty=qty,
            entry_price=fill,
            ma_cross_price=cross_price,
            atr_at_entry=atr,
            sl_trigger=sl,
            sl_order_id=sl_id,
            entry_order_id=ack.order_id,
            entry_time=now,
            trade_id=trade_id,
            mode=cfg.trading_mode,
            stop_active=stop_active,
            trailing=trailing,
            target=target,
            tsl_step=tsl_step,
            tsl_points=tsl_points,
            tsl_best=fill if tsl_step else None,
            st_stop=st_stop,
            st_stop_bar=st_bar,
            vwap_stop=vw_stop,
            vwap_stop_bar=vw_bar,
            smart=sm_stop,
            smart_room=sm_room,
            smart_info=sm_info,
            high=fill,
            low=fill,
            flipped=flipped,
            entry_why=why or "",
            # The plan needs the plain ATR stop at entry; R is the distance to it.
            plan_r=stop_plan.risk(fill, sl) if (stop_active and stop_plan.on(cfg) and not trailing and not tsl_step and not st_stop and not vw_stop and not sm_stop) else None,
        )
        self._why_event((cfg.symbol or "").upper(), "entry", now, direction, fill, why or "")
        if trailing:
            closed_ts = _closed_bar_ts(self._frames.get((cfg.symbol or "").upper()))
            if closed_ts is not None:
                self._trail_bar[(cfg.symbol or "").upper()] = closed_ts
        if sl_lost:
            for lo in self._lost.get((cfg.symbol or "").upper(), []):
                if lo.kind == "SL" and not lo.trade_id:
                    lo.trade_id = trade_id
            self._lost_save()
            self.position.naked_since = self._now()  # its stop is not known: the stop watch waits on `_settle_lost`
            self.position.protect_at = time.monotonic()
        elif sl_error:
            await self._exit_unprotected(cfg, now, sl_error)

    async def _held_after_failed_entry(self, symbol: str, direction: str, qty: int) -> int | None:
        """Shares Groww holds after an entry this bot treated as failed. None when Groww's book could not be read."""
        net = await self._groww_net(symbol)
        for _ in range(2):
            if net is not None:
                break
            await self._sleep(0.5)
            net = await self._groww_net(symbol)
        if net is None:
            # Groww's book could not be read: the entry may have filled. Say so loudly rather than treat it as flat.
            self._alert(
                f"PalTra ALERT\n{symbol}: an entry failed and Groww's position could not be read afterwards. "
                "Check Groww: if it holds shares, they have no stop from the bot.",
                critical=True,
                call=True,
            )
            return None
        if not net:
            return 0
        if (direction == "LONG" and net > 0) or (direction == "SHORT" and net < 0):
            return min(abs(int(net)), int(qty))
        return 0

    async def _exit_unprotected(self, cfg: BotConfig, now: dt.datetime, why: str) -> None:
        """The entry filled but its stop was refused. Do not hold it naked."""
        pos = self.position
        symbol = (cfg.symbol or "").upper()
        if pos is None:
            return
        try:
            await self._close_position(pos, self._ltps.get(symbol) or pos.entry_price, "SL_REJECTED", now, cfg)
        except SlCancelFailed as exc:
            # No stop and no exit: mark it, so the stop watch keeps trying to protect or close it (`_mind_naked`:
            # booked when Groww is flat, closed once the price is through the stop level, else the stop is tried
            # again). It used to alert once and then leave the position alone.
            if (pos.mode or "").upper() == "LIVE" and pos.stop_active and self.positions.get(symbol) is pos:
                self._mark_naked(pos, symbol, "SL_REJECTED", f"stop refused: {why}; exit: {exc}")
                return
            self.last_error = f"Stop refused ({why}) and the exit failed: {exc}. Close {symbol} by hand."
            self._signals[symbol] = self.last_error
            self._alert(f"PalTra ALERT\n{symbol} has no stop. {self.last_error}", critical=True, call=True)
            return
        self.position = None
        self.last_error = f"Stop refused ({why}). {symbol} was closed at once."
        self._signals[symbol] = f"{symbol} closed — stop was refused"

    def _closed_gap_pct(self, symbol: str, cfg: BotConfig) -> float | None:
        """SMA 9 vs SMA 21 gap % on this stock's last closed candle."""
        frame = self._frames.get((symbol or "").upper())
        if frame is None or getattr(frame, "empty", True) or len(frame) < 2:
            return None
        enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        closed = enriched.iloc[-2]
        return sma_gap_pct(closed.get("sma_9"), closed.get("sma_21"))

    def _trail_gap_levels(self, cfg: BotConfig) -> None:
        """Once per closed candle: move a practice stop (tighter only) and target."""
        pos = self.position
        if pos is None or not pos.trailing or not pos.stop_active:
            return
        if (pos.mode or "PAPER").upper() == "LIVE":
            return
        symbol = (cfg.symbol or "").upper()
        frame = self._frames.get(symbol)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or self._trail_bar.get(symbol) == closed_ts:
            return
        enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        closed = enriched.iloc[-2]
        gap = sma_gap_pct(closed.get("sma_9"), closed.get("sma_21"))
        price = _finite(closed.get("close"))
        self._trail_bar[symbol] = closed_ts
        if price is None or price <= 0:
            return
        sl_new, tp_new = gap_levels(
            pos.direction,
            price,
            gap,
            float(getattr(cfg, "gap_sl_mult", 1.0) or 1.0),
            float(getattr(cfg, "gap_tp_mult", 2.0) or 2.0),
            float(getattr(cfg, "gap_min_pct", 0.2) or 0.0),
        )
        moved = round_price(symbol, tighten(pos.direction, pos.sl_trigger, sl_new))
        pos.target = round_price(symbol, tp_new)
        if moved != pos.sl_trigger:
            pos.sl_trigger = moved
            # Saved so a restart keeps the trailed stop, not the entry one.
            with session_factory()() as db:
                row = db.get(TradeLog, pos.trade_id)
                if row is not None and row.exit_time is None:
                    row.sl_trigger_price = moved
                    db.commit()

    async def _trail_tsl(self, cfg: BotConfig) -> None:
        """Every tick: move a TSL stop toward profit in whole ₹ steps.

        LIVE moves the exchange stop with Groww's modify, which keeps the
        position protected throughout. A refused modify leaves the old stop
        in place (still live) and is tried again on a later tick.
        """
        pos = self.position
        if pos is None or not pos.tsl_step or not pos.stop_active or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        best = pos.tsl_best if pos.tsl_best is not None else pos.entry_price
        best = max(best, self.ltp) if pos.direction == "LONG" else min(best, self.ltp)
        pos.tsl_best = best
        proposed = tsl_stop(pos.direction, pos.entry_price, float(pos.tsl_points or 0.0), pos.tsl_step, best)
        moved = round_price(symbol, tighten(pos.direction, pos.sl_trigger, proposed))
        if moved == pos.sl_trigger:
            return
        await self._move_stop(pos, symbol, moved, "Trailing stop")

    async def _trail_supertrend(self, cfg: BotConfig) -> None:
        """Once per newly closed candle: move a Supertrend stop to the line (tighter only).

        The line is read on the bot's own closed candles; it only counts while it guards the real
        position (under a long, above a short). LIVE moves the exchange stop like the trailing stop.
        """
        pos = self.position
        if pos is None or not pos.st_stop or not pos.stop_active:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or closed_ts == pos.st_stop_bar:
            return
        line = supertrend.stop_level(frame.iloc[:-1], pos.direction, cfg)
        if line is None:
            pos.st_stop_bar = closed_ts
            return
        moved = round_price(symbol, tighten(pos.direction, pos.sl_trigger, line))
        if moved == pos.sl_trigger:
            pos.st_stop_bar = closed_ts
            return
        if await self._move_stop(pos, symbol, moved, "Supertrend stop"):
            pos.st_stop_bar = closed_ts

    async def _trail_vwap_stop(self, cfg: BotConfig) -> None:
        """Once per newly closed candle: move a VWAP stop to VWAP ∓ buffer × ATR (tighter only).

        Read on the bot's own closed candles (vwap_stop.py); it only counts while it guards the real
        position. LIVE moves the exchange stop like the trailing stop.
        """
        pos = self.position
        if pos is None or not pos.vwap_stop or not pos.stop_active:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or closed_ts == pos.vwap_stop_bar:
            return
        # Only a level that still guards the position counts (as at the entry); without the price a long bought
        # under VWAP − k × ATR got a stop above the market and was closed at once.
        line = vwap_stop.stop_level(frame.iloc[:-1], pos.direction, cfg, price=self.ltp if self.ltp > 0 else None)
        if line is None:
            pos.vwap_stop_bar = closed_ts
            return
        moved = round_price(symbol, tighten(pos.direction, pos.sl_trigger, line))
        if moved == pos.sl_trigger:
            pos.vwap_stop_bar = closed_ts
            return
        if await self._move_stop(pos, symbol, moved, "VWAP stop"):
            pos.vwap_stop_bar = closed_ts

    async def _trail_smart(self, cfg: BotConfig) -> None:
        """Smart stop (smart_stop.py): the stop follows the best price since the entry at the stock's own room
        behind it, no loss left once it has run one room, closer as the profit grows. Tighter only; LIVE moves
        the Groww stop like the trailing stop."""
        pos = self.position
        if pos is None or not pos.smart or not pos.stop_active or not self._managing() or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if pos.smart_room is None:
            # Restored after a restart: the room again from the candles up to the entry minute.
            tape = self._tapes.get(symbol)
            if tape is None or len(tape) == 0:
                return
            saved = abs(pos.entry_price - pos.sl_trigger) if pos.sl_trigger else 0.0
            info = smart_stop.room(
                tape, pos.direction, pos.entry_price, cfg,
                before_ts=int(pos.entry_time.timestamp()), fallback=saved or None,
                minutes=self._exit_minutes(symbol, cfg),
            )
            pos.smart_info = info
            pos.smart_room = float(info["rs"])
        if smart_stop.settings(cfg)["live"]:
            self._resize_smart(pos, symbol, cfg)
        room_rs = float(pos.smart_room or 0.0)
        if room_rs <= 0:
            return
        best = pos.high if pos.direction == "LONG" else pos.low
        if best is None:
            return
        target = smart_stop.want(
            pos.direction, pos.entry_price, float(best), room_rs,
            stop_plan.breakeven(pos.direction, pos.entry_price, pos.qty),
            smart_stop.settings(cfg)["follow"],
        )
        moved = round_price(symbol, tighten(pos.direction, pos.sl_trigger, target))
        if moved == pos.sl_trigger or not smart_stop.worth_moving(pos.sl_trigger, moved, room_rs):
            return
        if not stop_plan.guards(pos.direction, moved, self.ltp):
            return  # the price is already at or through it: the stop watch closes the trade at the old stop
        if await self._move_stop(pos, symbol, moved, "Smart stop"):
            self._signals[symbol] = f"{symbol} smart stop → {moved:.2f} (best {float(best):.2f}, room {room_rs:.2f})"

    def _resize_smart(self, pos: OpenPosition, symbol: str, cfg: BotConfig) -> None:
        """Live re-size (smart_live): once per newly closed candle of the trade, the stock's room is worked out again
        from its own candles up to now (the trade's own swings included), at the price now. A wider room only stops
        the stop from moving up for a while (it never moves back); a narrower one lets it follow closer."""
        tape = self._tapes.get(symbol)
        if tape is None or len(tape) == 0:
            return
        minutes = self._exit_minutes(symbol, cfg)
        closed_ts = _closed_bar_ts(self._exit_frame(symbol, cfg))
        if closed_ts is None or closed_ts == pos.smart_bar:
            return
        if pos.smart_bar is None and closed_ts + minutes * 60 <= int(pos.entry_time.timestamp()):
            pos.smart_bar = closed_ts  # no candle of the trade has closed yet: the entry's room stands
            return
        pos.smart_bar = closed_ts
        info = smart_stop.room(
            tape, pos.direction, float(self.ltp), cfg,
            before_ts=closed_ts + minutes * 60, fallback=pos.smart_room, minutes=minutes,
        )
        new = float(info["rs"])
        if new <= 0:
            return
        old = pos.smart_room
        pos.smart_info = info
        pos.smart_room = new
        pos.smart_resized_at = self._now().strftime("%H:%M")
        if smart_stop.resized(old, new):
            text = f"{pos.smart_resized_at} smart room → {new:.2f} ({info['pct']:.2f}%)"
            with session_factory()() as db:
                row = db.get(TradeLog, pos.trade_id)
                if row is not None and row.exit_time is None:
                    row.stop_log = f"{row.stop_log}; {text}" if row.stop_log else text
                    db.commit()

    async def _trail_stop_plan(self, cfg: BotConfig) -> None:
        """Staged stop plan (stop_plan.py): breakeven at +plan_be_r R, then the Supertrend line from
        +plan_trail_r R. Tighter only; LIVE moves the Groww stop like the trailing stop."""
        pos = self.position
        if pos is None or pos.plan_r is None or not pos.stop_active or not self._managing() or self.ltp <= 0:
            return
        if not stop_plan.on(cfg):
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        best = pos.high if pos.direction == "LONG" else pos.low
        stage = max(pos.plan_stage, stop_plan.stage(pos.direction, pos.entry_price, best, pos.plan_r, cfg))
        if stage == 0:
            return
        want = stop_plan.breakeven(pos.direction, pos.entry_price, pos.qty)
        if stage >= 2:
            frame = self._exit_frame(symbol, cfg)
            closed_ts = _closed_bar_ts(frame)
            if closed_ts is not None and closed_ts != pos.plan_bar:
                pos.plan_bar = closed_ts
                pos.plan_line = supertrend.stop_level(frame.iloc[:-1], pos.direction, cfg)
            if pos.plan_line is not None:
                want = tighten(pos.direction, want, pos.plan_line)
        moved = round_price(symbol, tighten(pos.direction, pos.sl_trigger, want))
        if moved != pos.sl_trigger and not stop_plan.guards(pos.direction, moved, self.ltp):
            # The price is already back through the new stop: close now instead of placing it there.
            self._plan_note(pos, stage, cfg, moved)
            self._signals[symbol] = f"{symbol} stop plan — price back through {moved:.2f}, closed"
            await self._exit_now(cfg, self.ltp, stop_plan.EXIT_REASON)
            return
        if moved != pos.sl_trigger and not await self._move_stop(pos, symbol, moved, "Stop plan"):
            return  # LIVE refused or too soon after the last move: the old stop stays; tried again next pass
        if stage > pos.plan_stage:
            self._plan_note(pos, stage, cfg, moved)

    def _plan_note(self, pos: OpenPosition, stage: int, cfg: BotConfig, stop: float) -> None:
        """Record a stop plan stage change on the trade (blotter's Stop moves) and the signal line."""
        if stage <= pos.plan_stage:
            return
        pos.plan_stage = stage
        text = f"{self._now().strftime('%H:%M')} {stop_plan.note(stage, cfg, stop)}"
        with session_factory()() as db:
            row = db.get(TradeLog, pos.trade_id)
            if row is not None:
                row.stop_log = f"{row.stop_log}; {text}" if row.stop_log else text
                db.commit()
        self.last_signal = text

    async def _move_stop(self, pos: OpenPosition, symbol: str, moved: float, label: str) -> bool:
        """Move an open trade's stop to `moved` (already tighter). LIVE modifies the exchange stop first;
        a refused modify leaves the old stop in place (still live). Saved so a restart keeps it."""
        if (pos.mode or "PAPER").upper() == "LIVE":
            if not pos.sl_order_id:
                # Restored after a restart: the exchange stop id is unknown,
                # so it stays where it is.
                return False
            if time.monotonic() - pos.tsl_modified_at < 2.0:
                return False
            pos.tsl_modified_at = time.monotonic()
            modify = getattr(self.broker, "modify_sl", None)
            if modify is None:
                return False
            side = "SELL" if pos.direction == "LONG" else "BUY"
            try:
                await modify(pos.sl_order_id, symbol, side, pos.qty, moved)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{label} not moved ({exc}). The stop at {pos.sl_trigger} is still live."
                return False
        pos.sl_trigger = moved
        # Who moved it last names the exit when it fills: the net's floor, or the stop's own rule.
        pos.net_stop = label == target_net.MOVE_LABEL
        # Saved so a restart keeps the trailed stop, not the entry one.
        with session_factory()() as db:
            row = db.get(TradeLog, pos.trade_id)
            if row is not None and row.exit_time is None:
                row.sl_trigger_price = moved
                db.commit()
        return True

    def _sl_price(self, direction: str, entry: float, atr: float, mult: float, symbol: str = "") -> float:
        symbol = symbol or self._focus
        if direction == "LONG":
            return round_price(symbol, entry - mult * atr)
        return round_price(symbol, entry + mult * atr)

    async def _cancel_sl_verified(self, pos: OpenPosition) -> None:
        """Orphan-SL prevention: cancel, then confirm it is not still working."""
        if not pos.sl_order_id:
            return
        said = ""
        try:
            await self.broker.cancel_order(pos.sl_order_id)
        except Exception as exc:  # noqa: BLE001
            # Groww's answer to the cancel failed or was lost. The stop's own status decides below: it may be
            # cancelled or filled all the same. Not confirmed = the stop stays in charge (SlCancelFailed), never
            # Groww's raw error to the caller.
            said = str(exc) or type(exc).__name__
            logger.warning("cancel of stop %s failed: %s", pos.sl_order_id, said)
        for _ in range(8):
            try:
                status = (await self.broker.get_order_status(pos.sl_order_id)).upper()
            except Exception:  # noqa: BLE001
                status = "UNKNOWN"
            if status in TERMINAL_CANCELLED or status == "":
                pos.sl_order_id = ""
                pos.stop_cancelled = True
                self._save_stop_id(pos)
                return
            if status in TERMINAL_FILLED:
                raise SlAlreadyFilled(
                    f"SL {pos.sl_order_id} already filled ({status}) — reverse blocked"
                )
            await self._sleep(0.05)
        raise SlCancelFailed(
            f"SL {pos.sl_order_id} cancel was not confirmed — reverse blocked" + (f" (Groww: {said})" if said else "")
        )

    def _save_stop_id(self, pos: OpenPosition) -> None:
        """Keep a LIVE trade's working exchange-stop id on its row, so a restart can still cancel that stop before
        the bot sends its own exit (it used to come back with no id and sell while the old stop kept working)."""
        if (pos.mode or "").upper() != "LIVE" or not pos.trade_id:
            return
        try:
            with session_factory()() as db:
                row = db.get(TradeLog, pos.trade_id)
                # No stop id but the bot itself took the stop away (or Groww dropped it): STOP_GONE, so a restart
                # knows no stop is working and protects the shares again, instead of "a stop may still be working".
                want = pos.sl_order_id or (STOP_GONE if getattr(pos, "stop_cancelled", False) else None)
                if row is not None and row.exit_time is None and (row.sl_order_id or None) != want:
                    row.sl_order_id = want
                    db.commit()
        except Exception:  # noqa: BLE001 - bookkeeping only; the order state on Groww is unchanged
            logger.exception("could not save the stop id of trade %s", pos.trade_id)

    async def _reprotect(self, pos: OpenPosition, cfg: BotConfig, why: str) -> None:
        """LIVE: an exit failed after this position's exchange stop was cancelled (or found dead). Place the stop
        again at its level for the shares Groww still holds. When that cannot be done (the price is already through
        it, Groww refuses it, or Groww's book cannot be read) the position is marked as having no stop: a critical
        alert with a call, and the watcher keeps trying to protect or close it every few seconds."""
        symbol = (cfg.symbol or self._focus or "").upper()
        if (pos.mode or "").upper() != "LIVE" or not pos.stop_active or pos.sl_order_id:
            return
        if not pos.stop_cancelled and pos.naked_since is None:
            return  # restored without its stop id: that stop may still be working, a second one could sell twice
        if self.positions.get(symbol) is not pos:
            return
        pos.protect_at = time.monotonic()
        if self._lost_block(symbol):
            # An earlier order on this stock is in an unknown state (an exit or a stop that may be working): a new
            # stop next to it could sell twice. Marked, so the watcher tries again once `_settle_lost` knows.
            self._mark_naked(pos, symbol, why, self._lost_block(symbol))
            return
        net = await self._groww_net(symbol)
        held = 0
        if net is not None and ((pos.direction == "LONG" and net > 0) or (pos.direction == "SHORT" and net < 0)):
            held = min(int(pos.qty), abs(int(net)))
        if net is not None and held == 0:
            return  # Groww holds none of it: the watcher books how it closed, nothing to protect
        error = "Groww's position could not be read"
        if held:
            trigger = round_price(symbol, float(pos.sl_trigger))
            ltp = float(self._ltps.get(symbol) or 0.0)
            through = ltp > 0 and ((pos.direction == "LONG" and ltp <= trigger) or (pos.direction == "SHORT" and ltp >= trigger))
            if through:
                error = f"the price {ltp:.2f} is already through the stop {trigger:.2f}"
            else:
                side = "SELL" if pos.direction == "LONG" else "BUY"
                try:
                    ack = await self._place_live(
                        "SL", symbol, side, held, lambda: self.broker.place_sl(symbol, side, held, trigger),
                        trade_id=int(pos.trade_id),
                    )
                except Exception as exc:  # noqa: BLE001
                    error = str(exc) or "Groww refused the stop"
                else:
                    if ack.order_id:
                        pos.sl_order_id = ack.order_id
                        pos.stop_cancelled = False
                        pos.naked_since = None
                        pos.naked_alerted = False
                        pos.stop_dead_at = None
                        self._save_stop_id(pos)
                        self._sent_done(ack)
                        text = f"{symbol}: the exit ({why}) did not go through, so the stop was placed again at {trigger:.2f}."
                        self._signals[symbol] = text
                        self._alert(text)
                        return
                    error = "Groww gave no order id for the stop"
        self._mark_naked(pos, symbol, why, error)

    def _mark_naked(self, pos: OpenPosition, symbol: str, why: str, error: str) -> None:
        if pos.naked_since is None:
            pos.naked_since = self._now()
            pos.protect_at = time.monotonic()
        text = (
            f"{symbol} has NO STOP: the exit ({why}) failed and the stop could not be placed again ({error}). "
            "The bot keeps trying to protect or close it."
        )
        self._signals[symbol] = text
        self.last_error = text
        if not pos.naked_alerted:
            pos.naked_alerted = True
            self._alert(f"PalTra ALERT\n{text}", critical=True, call=True)

    async def _mind_naked(self, cfg: BotConfig, pos: OpenPosition, symbol: str) -> None:
        """LIVE position left with no exchange stop (`_reprotect`): every few seconds, book it if Groww is flat,
        close it at the market once the price is through its stop, else try to place the stop again."""
        if time.monotonic() - pos.protect_at < NAKED_RETRY_SEC:
            return
        pos.protect_at = time.monotonic()
        if self._lost_block(symbol):
            return  # an order on this stock is in an unknown state: `_settle_lost` first, then this watch
        net = await self._groww_net(symbol)
        if net is None:
            return
        if net == 0:
            price = await self._real_exit_price(pos, symbol)
            pos.naked_since = None
            await self._exit_now(cfg, price, STOP_SOLD_OUTSIDE, gate=False, only=pos)
            return
        ltp = float(self.ltp or 0.0)
        through = ltp > 0 and (
            (pos.direction == "LONG" and ltp <= pos.sl_trigger) or (pos.direction == "SHORT" and ltp >= pos.sl_trigger)
        )
        if through:
            await self._exit_now(cfg, ltp, STOP_LOST, gate=False, only=pos)
            return
        # Under the order lock: a Close / Reverse / square-off may be sending its exit right now, and a stop placed
        # next to that exit could sell twice.
        async with self.lock:
            if self.inflight or self.positions.get(symbol) is not pos:
                return
            self.inflight = "TRANSIT"
            try:
                await self._reprotect(pos, cfg, "retry")
            finally:
                self.inflight = None

    async def _groww_net(self, symbol: str) -> int | None:
        fn = getattr(self.broker, "net_quantity", None)
        if fn is None:
            return None
        try:
            return await fn(symbol)
        except Exception:  # noqa: BLE001
            return None

    async def _check_after_stops(self, cfg: BotConfig) -> None:
        """LIVE: after a stop fill was booked, Groww must show the stock flat. Holding the other side means the trade had
        been closed outside the bot (the Groww app) before the stop filled: a critical alert with a call, and no new
        order on the stock until Groww shows it flat (no order is sent for those shares). Not readable for
        AFTER_STOP_ALERT_SEC: told once that it could not be checked."""
        if not self._after_stop or (cfg.trading_mode or "").upper() != "LIVE" or self.inflight:
            return
        for symbol, (trade_id, direction, qty, since) in list(self._after_stop.items()):
            if symbol in self.positions or self._lost.get(symbol):
                # A new trade on it (its own watch reads Groww), or an order whose state is unknown (settled first).
                if symbol in self.positions:
                    self._after_stop.pop(symbol, None)
                continue
            net = await self._groww_net(symbol)
            if net is None:
                if time.monotonic() - since >= AFTER_STOP_ALERT_SEC and trade_id > 0:
                    self._after_stop[symbol] = (-trade_id, direction, qty, since)  # told once
                    self._alert(
                        f"PalTra ALERT\n{symbol}: the bot's stop filled, but Groww's positions could not be read since, "
                        "so the bot cannot confirm the stock is flat. Check it on Groww.",
                        critical=True,
                        call=True,
                    )
                continue
            self._after_stop.pop(symbol, None)
            if net == 0:
                continue
            side = "SHORT" if net < 0 else "LONG"
            opposite = side != direction
            self._alert(
                f"PalTra ALERT\n{symbol}: after the bot's stop filled, Groww holds {side} {abs(int(net))} {symbol} that "
                + ("the bot does NOT manage (the trade had been closed outside the bot, in the Groww app, and the stop then "
                   "opened the other side). " if opposite else "the bot does NOT manage. ")
                + "No stop is working on it. Check it on Groww. The bot sends no new order on this stock until Groww "
                "shows it flat.",
                critical=True,
                call=True,
            )
            lo = LostOrder(kind="OUTSIDE", symbol=symbol, side=side, qty=abs(int(net)),
                           trade_id=abs(int(trade_id)), day=self._now().date().isoformat())
            lo.alerted = True
            self._lost_add(lo)

    async def _settle_exchange_flat(self, cfg: BotConfig, symbols: list[str]) -> None:
        """Book an open terminal trade once Groww's MIS book for it is flat.

        A restart forgets the in-memory position. The exchange stop can already
        have sold the shares. Leaving the row open is what kept the screen on
        LONG after Groww showed the stop filled.
        """
        if (cfg.trading_mode or "").upper() != "LIVE":
            return
        now_m = time.monotonic()
        if now_m - getattr(self, "_flat_check_at", 0.0) < 15:
            return
        self._flat_check_at = now_m
        for symbol in symbols:
            if symbol in self.positions:
                continue
            if await self._groww_net(symbol) != 0:
                continue
            with session_factory()() as db:
                # Only this bot's LIVE rows: Groww's net position says nothing
                # about a practice or research trade on the same stock.
                rows = (
                    db.query(TradeLog)
                    .filter(
                        TradeLog.exit_time.is_(None),
                        TradeLog.symbol == symbol,
                        TradeLog.mode == "LIVE",
                        self._bot_rows(),
                    )
                    .all()
                )
                pending = [
                    (
                        int(row.id),
                        float(row.sl_trigger_price or row.entry_price),
                        row.direction,
                        float(row.entry_price),
                        int(row.qty),
                    )
                    for row in rows
                ]
            for trade_id, _px, _direction, entry, _qty in pending:
                # Groww is flat and this process is not holding the book.
                # Close the row here. Do not send an order: that order would
                # open the other side.
                costs = {"gross_pnl": 0.0, "total_charges": 0.0, "net_pnl": 0.0}
                self._finalize_trade(trade_id, entry, "NOT_ON_GROWW", self._now(), costs)
                self._uncount_trade(trade_id)
                self.last_signal = "Not on Groww — removed here, no order sent"

    async def _watch_stop(self, cfg: BotConfig) -> None:
        pos = self.position
        if pos is None or not self._managing():
            return
        # Entered with no stop: nothing to watch. Square-off and an opposite
        # cross still close the position. The position's own flag decides,
        # not today's checkbox, so toggling it does not invent a stop.
        if not pos.stop_active and not pos.sl_order_id:
            return
        hit = False
        fill_price = self.ltp
        symbol = (cfg.symbol or self._focus or "").upper()
        if (cfg.trading_mode or "").upper() == "LIVE" and not pos.sl_order_id and pos.naked_since is not None:
            await self._mind_naked(cfg, pos, symbol)
            return
        if (cfg.trading_mode or "").upper() == "LIVE" and not pos.sl_order_id:
            # Restored after a restart: the exchange still holds the stop id.
            # A flat book means that stop filled. Any other read must not exit.
            net = await self._groww_net(symbol)
            if net != 0:
                return
            hit = True
            fill_price = await self._real_exit_price(pos, symbol)
        elif (cfg.trading_mode or "").upper() == "LIVE" and pos.sl_order_id:
            status = (await self.broker.get_order_status(pos.sl_order_id)).upper()
            if status in TERMINAL_FILLED:
                if await self._stop_doubled(cfg, pos, symbol):
                    return  # the shares were closed in the Groww app first: the stop opened the other side
                hit = True
                # Groww's own fill price; the trigger only when Groww gives none.
                fill_price = await self._real_exit_price(pos, symbol)
            elif status in STOP_DEAD and pos.pending_exit:
                # The bot's own cancel for an exit whose cancel was not confirmed at the time: send that exit now.
                pos.sl_order_id = ""
                pos.stop_cancelled = True
                self._save_stop_id(pos)
                await self._exit_now(cfg, self.ltp, pos.pending_exit, gate=False, only=pos)
                return
            elif status in STOP_DEAD:
                # Groww cancelled or rejected the stop: it will never sell these shares.
                await self._stop_dead(cfg, pos, symbol, status)
                return
            elif await self._stop_slipped(cfg, pos, symbol):
                return
            elif status not in IN_FLIGHT and time.monotonic() - pos.flat_check_at >= FLAT_CHECK_SEC:
                # Throttled: this branch runs for every LIVE stop whose status word is not in IN_FLIGHT (a resting
                # stop reads TRIGGER_PENDING), and two Groww reads a pass for each one ran into the rate limit.
                pos.flat_check_at = time.monotonic()
                # Groww reports a filled stop as EXECUTED. If that word was
                # missed, a flat MIS book is the same fact: the shares are gone.
                opened = pos.entry_time
                if opened.tzinfo is None:
                    opened = opened.replace(tzinfo=IST)
                age = (self._now() - opened).total_seconds()
                net = await self._groww_net(cfg.symbol) if age >= 20 else None
                held = abs(int(net)) if net is not None and ((pos.direction == "LONG" and net > 0) or (pos.direction == "SHORT" and net < 0)) else 0
                if net is not None and held < int(pos.qty):
                    # Groww holds fewer shares than the bot while its stop still works: they were sold / bought back
                    # outside the bot (the Groww app). The stop must go (confirmed), or it could open the other side.
                    await self._outside_trade(cfg, pos, symbol, int(net))
                    return
        elif pos.stop_active:
            if pos.direction == "LONG" and self.ltp <= pos.sl_trigger:
                hit = True
                fill_price = self.ltp
            elif pos.direction == "SHORT" and self.ltp >= pos.sl_trigger:
                hit = True
                fill_price = self.ltp
        reason = _stop_reason(pos)
        if not hit and pos.target is not None and self.ltp > 0:
            if (pos.direction == "LONG" and self.ltp >= pos.target) or (
                pos.direction == "SHORT" and self.ltp <= pos.target
            ):
                hit = True
                fill_price = self.ltp
                reason = "TARGET_HIT"
        if not hit:
            return
        closed = await self._exit_now(cfg, fill_price, reason, only=pos)
        # Only a stop this call booked moves the stock: a trade a Close or Reverse took meanwhile was not a stop-out.
        if closed and reason in stop_handoff.STOP_REASONS and self.positions.get(symbol) is None:
            await self._stop_handoff(cfg, symbol, pos, float(fill_price))

    def _origin_bot(self, symbol: str) -> int | None:
        """The bot a handed-off stock first came from (handoff_chain.py); None when it never moved."""
        try:
            row = handoff_chain.moved().get((symbol or "").upper())
        except Exception:  # noqa: BLE001
            return None
        return int(row["origin"]) if row and row.get("origin") else None

    async def _stop_handoff(self, cfg: BotConfig, symbol: str, pos: OpenPosition, price: float) -> None:
        """After a stop-loss exit, move the stock to the bot set for it (stop_handoff.py): back, Bot 2 or Bot 3."""
        if not stop_handoff.on(cfg) or self.handoff is None:
            return
        name = (symbol or "").upper()
        if stop_handoff.loss_only(cfg) and not slope_exit.lost(pos.direction, float(pos.entry_price), price):
            return  # a trailing stop that locked in a profit: the stock stays
        current = int((getattr(self, "_on_bot", None) or {}).get(name, self.bot_id))
        to_bot, why_not = stop_handoff.target(cfg, current, self._origin_bot(name))
        live = (pos.mode or "PAPER").upper() == "LIVE"
        if to_bot is None:
            text = f"{name} stop-loss exit; {why_not}"
        else:
            if live and await self._groww_net(name) != 0:
                moved = "no handoff: Groww still shows shares"
            else:
                # The choppy recipe only when the setting picks Bot 2 itself; "back" to an origin of Bot 2 returns
                # the stock to Bot 2's own settings (it used to arrive flipped, with gap mode, for good).
                moved = self.handoff(self.bot_id, name, live, to_bot=to_bot, chop=stop_handoff.choice(cfg) == "BOT2")
            self._log_handoff(name, to_bot, stop_handoff.KIND, f"stop-loss exit at {price:.2f}", moved, cfg, pos.trade_id, live)
            text = f"{name} stop-loss exit; {moved}"
            self._alert(text)
        self._signals[name] = text

    async def _outside_trade(self, cfg: BotConfig, pos: OpenPosition, symbol: str, net: int) -> None:
        """LIVE: the stop is working but Groww holds fewer of the trade's shares than the bot (some or all closed in the
        Groww app). Cancel the stop and confirm it; then book what was closed at its own price and, with shares left,
        place the stop again for them. The stop filled meanwhile = `_stop_doubled`. Not confirmed = the stop stays, the
        owner is told, and the next check tries again (booking now would forget a stop that may still sell)."""
        same_side = (pos.direction == "LONG" and net > 0) or (pos.direction == "SHORT" and net < 0)
        if net and not same_side:
            # Groww is on the other side while the bot's stop still works: not ours to fix by sending more orders.
            if not pos.outside_alerted:
                pos.outside_alerted = True
                self._alert(f"PalTra ALERT\n{symbol}: the bot holds {pos.direction} {pos.qty} but Groww shows {net:+d}. "
                            "Check the stock on Groww.", critical=True, call=True)
            return
        try:
            await self._cancel_sl_verified(pos)
        except SlAlreadyFilled:
            if not await self._stop_doubled(cfg, pos, symbol):
                await self._exit_now(cfg, await self._real_exit_price(pos, symbol), _stop_reason(pos), gate=False, only=pos)
            return
        except SlCancelFailed as exc:
            if not pos.outside_alerted:
                pos.outside_alerted = True
                self._alert(f"PalTra ALERT\n{symbol} was closed outside the bot (Groww now holds {net:+d}), but its stop "
                            f"could not be cancelled yet ({exc}). It may open the other side: check the stock on Groww. "
                            "The bot keeps trying to cancel it.", critical=True, call=True)
            return
        if net == 0:
            price = await self._real_exit_price(pos, symbol)
            self._signals[symbol] = f"{symbol} closed in the Groww app at {price:.2f}; the bot's stop was cancelled"
            self._alert(f"{symbol}: closed outside the bot (the Groww app) at {price:.2f}. The bot cancelled its stop "
                        "and booked the trade.")
            await self._exit_now(cfg, price, STOP_SOLD_OUTSIDE, gate=False, only=pos)
            return
        # Part closed outside: book that part, then the stop goes back for the shares left.
        price = float(self._ltps.get(symbol) or self.ltp or pos.entry_price)
        await self._note_part_exit(pos, cfg, SimpleNamespace(order_id="", fill_price=price), int(pos.qty), net, price)
        self._alert(f"{symbol}: {abs(net)} share(s) left after a trade outside the bot (the Groww app); the bot's stop "
                    "was cancelled and is placed again for them.")
        await self._reprotect(pos, cfg, "a trade in the Groww app")

    async def _stop_doubled(self, cfg: BotConfig, pos: OpenPosition, symbol: str) -> bool:
        """LIVE: the stop filled. When Groww now holds the other side, the trade's shares had already been closed
        outside the bot (the Groww app) and the stop opened a new position: book the trade at its own outside price,
        alert with a call and block the stock until Groww shows it flat (no order is sent for those shares). True when
        that is what happened."""
        net = await self._groww_net(symbol)
        if net is None or not ((pos.direction == "LONG" and net < 0) or (pos.direction == "SHORT" and net > 0)):
            return False
        stop_id = pos.sl_order_id
        read = getattr(self.broker, "read_order", None)
        stop_px = None
        if stop_id and read is not None:
            try:
                _status, stop_px = await read(stop_id)
            except Exception:  # noqa: BLE001
                stop_px = None
        stop_px = float(stop_px or pos.sl_trigger)
        price = await self._own_close_price(pos, symbol, minus=(int(pos.qty), stop_px))
        side = "SHORT" if net < 0 else "LONG"
        lo = LostOrder(kind="OUTSIDE", symbol=symbol, side=side, qty=abs(int(net)), order_id=stop_id,
                       trade_id=int(pos.trade_id), day=self._now().date().isoformat())
        lo.alerted = True
        if not pos.doubled_alerted:
            # Its own flag: an earlier "the stop could not be cancelled" alert must not silence this one.
            pos.doubled_alerted = True
            self._alert(
                f"PalTra ALERT\n{symbol}: the position was closed outside the bot (the Groww app) and then the bot's "
                f"stop filled too, at {stop_px:.2f}. Groww now holds {side} {abs(int(net))} {symbol} that the bot does NOT "
                "manage (no stop). Check it on Groww. The bot sends no new order on this stock until Groww shows it flat.",
                critical=True,
                call=True,
            )
        sl_id = pos.sl_order_id
        pos.sl_order_id = ""
        if await self._exit_now(cfg, float(price or self.ltp or stop_px), STOP_SOLD_OUTSIDE, gate=False, only=pos):
            self._lost_add(lo)
        else:
            pos.sl_order_id = sl_id  # another order is in flight: judged again on the next pass
        return True

    async def _real_exit_price(self, pos: OpenPosition, symbol: str) -> float:
        """The price Groww really closed a LIVE position at: the stop's own fill, else Groww's average
        closing price for the stock today, else the stop trigger (the last resort it used to be)."""
        read = getattr(self.broker, "read_order", None)
        if pos.sl_order_id and read is not None:
            try:
                status, price = await read(pos.sl_order_id)
            except Exception:  # noqa: BLE001
                status, price = "", None
            if price and (status or "").upper() in TERMINAL_FILLED:
                return float(price)
        price = await self._own_close_price(pos, symbol)
        if price:
            return float(price)
        return float(pos.sl_trigger or self.ltp)

    async def _own_close_price(self, pos: OpenPosition, symbol: str, minus: tuple[int, float] | None = None) -> float | None:
        """This trade's own closing price from Groww's positions book. The book gives the day's closing side for the
        stock as one average over every trade of the day, so the closing legs of today's earlier LIVE trades on the
        stock (all bots: one LIVE bot per stock at a time) and this trade's part-filled exit are taken out first; what
        is left must be exactly this trade's shares, else None (not this trade's price)."""
        leg_fn = getattr(self.broker, "closed_leg", None)
        if leg_fn is None:
            # A broker that only gives the day's average (not Groww's client): that, as before.
            closed = getattr(self.broker, "closed_price", None)
            try:
                return await closed(symbol, pos.direction) if closed is not None else None
            except Exception:  # noqa: BLE001
                return None
        leg = None
        for attempt in range(3):
            # A failed read of Groww's book is tried again: giving up at once booked an app-closed trade at ₹0.
            try:
                leg = await leg_fn(symbol, pos.direction)
            except Exception:  # noqa: BLE001
                leg = None
            if leg:
                break
            if attempt < 2:
                await self._sleep(0.2)
        if not leg:
            return None
        day_qty, day_avg = int(leg[0]), float(leg[1])
        if day_qty <= 0:
            return None
        side_sells = pos.direction == "LONG"  # the side that closes this trade: sells for a long, buys for a short
        qty, value = day_qty, day_qty * day_avg
        try:
            with session_factory()() as db:
                rows = (
                    db.query(TradeLog)
                    .filter(TradeLog.symbol == symbol, TradeLog.mode == "LIVE", TradeLog.date == self._now().date().isoformat(),
                            TradeLog.id != pos.trade_id)
                    .all()
                )
                for row in rows:
                    n = int(row.qty or 0)
                    # Shares of an earlier trade on the same side as this trade's close: its entry when it went the
                    # other way, its exit when it went this way.
                    if (row.direction == "SHORT") == side_sells:
                        qty, value = qty - n, value - n * float(row.entry_price or 0.0)
                    elif row.exit_time is not None:
                        if row.exit_reason == "NOT_ON_GROWW":
                            return None  # booked without a real exit price: the arithmetic cannot be trusted
                        qty, value = qty - n, value - n * float(row.exit_price or 0.0)
                    else:
                        return None  # another open trade on this stock: not one trade's leg
        except Exception:  # noqa: BLE001
            return None
        qty, value = qty - int(pos.part_qty or 0), value - float(pos.part_value or 0.0)
        if minus:
            # Another fill on the same side that is not this trade's close (the stop filling after a Groww app close).
            qty, value = qty - int(minus[0]), value - int(minus[0]) * float(minus[1])
        if qty != int(pos.qty) or qty <= 0:
            return None
        return round(value / qty, 2)

    async def _stop_slipped(self, cfg: BotConfig, pos: OpenPosition, symbol: str) -> bool:
        """LIVE: the exchange stop is a stop-limit only a small buffer through its trigger. In a fast move the price
        can jump past that limit: the stop triggers but never fills, and the position runs with no exit while the
        status stays open. Once the price has been past the stop's limit for STOP_SLIP_SEC, cancel the stop (checked)
        and close at the market as STOP_LOST. True when it acted (or is waiting on Groww); False otherwise."""
        ltp = float(self.ltp or 0.0)
        buffer = float(get_settings().market_protection_pct) / 100.0
        if pos.direction == "LONG":
            limit = float(pos.sl_trigger) * (1 - buffer)
            past = 0 < ltp < limit
        else:
            limit = float(pos.sl_trigger) * (1 + buffer)
            past = ltp > limit > 0
        if not past:
            pos.slip_since = None
            return False
        now = self._now()
        if pos.slip_since is None:
            pos.slip_since = now
            return False
        if (now - pos.slip_since).total_seconds() < STOP_SLIP_SEC:
            return False
        text = (
            f"{symbol}: the price {ltp:.2f} has been past the stop's limit {limit:.2f} for {STOP_SLIP_SEC} s and the "
            "stop has not filled. Cancelling it and closing at the market."
        )
        self._signals[symbol] = text
        self.last_error = text
        if not pos.slip_alerted:
            pos.slip_alerted = True
            self._alert(f"PalTra ALERT\n{text}", critical=True)
        try:
            await self._cancel_sl_verified(pos)
        except SlAlreadyFilled:
            await self._exit_now(cfg, await self._real_exit_price(pos, symbol), _stop_reason(pos), gate=False, only=pos)
            return True
        except SlCancelFailed:
            return True  # not confirmed yet: the next pass reads the stop again
        await self._exit_now(cfg, ltp, STOP_LOST, gate=False, only=pos)
        return True

    async def _stop_dead(self, cfg: BotConfig, pos: OpenPosition, symbol: str, status: str) -> None:
        """LIVE: Groww cancelled or rejected the exchange stop (STOP_DEAD).

        * Groww holds no shares: something other than this stop closed them (Groww's own intraday
          square-off, or a sell in the Groww app). Book the trade at Groww's real price as
          SOLD_ON_GROWW. No order is sent: one would open the other side.
        * Groww still holds them: the position has no stop. Alert with a call at once, wait
          STOP_DEAD_GRACE_SEC (Groww's square-off cancels the stop just before it sells), then close
          it at the market as STOP_LOST if Groww still holds it.
        A failed read of Groww's book does nothing.
        """
        net = await self._groww_net(symbol)
        if net is None:
            return
        if net == 0:
            price = await self._real_exit_price(pos, symbol)
            pos.sl_order_id = ""
            self._signals[symbol] = f"{symbol} closed on Groww outside the bot at {price:.2f}; stop was {status}"
            self._alert(
                f"{symbol}: Groww shows the position closed, but not by the bot's stop (stop {status}). "
                f"Booked at Groww's price {price:.2f}."
            )
            await self._exit_now(cfg, price, STOP_SOLD_OUTSIDE, only=pos)
            return
        now = self._now()
        if pos.stop_dead_at is None:
            pos.stop_dead_at = now
            remark = ""
            note = getattr(self.broker, "order_remark", None)
            if note is not None:
                try:
                    remark = await note(pos.sl_order_id)
                except Exception:  # noqa: BLE001
                    remark = ""
            text = (
                f"{symbol} has NO STOP: Groww {status.lower()} the stop-loss order"
                f"{f' ({remark})' if remark else ''}. The bot will close the position in "
                f"{STOP_DEAD_GRACE_SEC} seconds if Groww still holds it."
            )
            self._signals[symbol] = text
            self.last_error = text
            self._alert(text, critical=True, call=True)
            return
        if (now - pos.stop_dead_at).total_seconds() < STOP_DEAD_GRACE_SEC:
            return
        pos.sl_order_id = ""
        pos.stop_cancelled = True
        self._save_stop_id(pos)
        self._signals[symbol] = f"{symbol} closed at the market: its Groww stop was {status.lower()}"
        await self._exit_now(cfg, self.ltp, STOP_LOST, only=pos)

    async def _watch_bollinger(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit on the Bollinger band (bb_exit)."""
        pos = self.position
        mode = (getattr(cfg, "bb_exit", None) or "OFF").upper()
        if pos is None or self.status != "RUNNING" or mode == "OFF" or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.bb_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart: the exchange stop id is unknown, so it
            # cannot be cancelled first. An exit now could leave that stop to
            # fill later and open a reverse. The stop and crosses still close it.
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        if closed_ts + self._exit_minutes(symbol, cfg) * 60 <= opened.timestamp():
            # That candle closed before the entry (it is the cross candle).
            return
        pos.bb_bar = closed_ts
        closes = frame["close"].iloc[:-1]
        reason, note, pos.bb_armed = bollinger_exit(
            closes,
            pos.signal_direction,
            mode,
            int(getattr(cfg, "bb_period", 20) or 20),
            float(getattr(cfg, "bb_std", 2.0) or 2.0),
            pos.bb_armed,
        )
        if reason is None:
            return
        self._signals[symbol] = f"{symbol} Bollinger exit — {note}"
        await self._exit_now(cfg, self.ltp, reason)

    async def _watch_counter_candles(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit after N candles against the trade (counter_candles.py)."""
        pos = self.position
        count = counter_candles.exit_count(cfg)
        if pos is None or self.status != "RUNNING" or count <= 0 or self.ltp <= 0:
            return
        if recovery.slow_exit_on(cfg):
            return  # the slow SMA exit replaces it: minor candles against the trade are ignored
        symbol = (cfg.symbol or self._focus or "").upper()
        if self._own_exit_replaces(cfg, symbol):
            return  # this stock's own learned exit decides instead (own_exit.py)
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.cc_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            return
        pos.cc_bar = closed_ts
        enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        closed = enriched.iloc[:-1]
        # Only candles that closed after the entry count against it.
        after = closed[closed["ts"].astype("int64") + minutes * 60 > int(opened.timestamp())]
        if len(after) < count:
            return
        towards = counter_candles.against(pos.signal_direction)
        hit, note = counter_candles.run_towards(
            heikin_ashi.view(enriched, cfg, "exit").iloc[:-1],
            towards,
            count,
            counter_candles.rule(cfg),
            counter_candles.need_fast(cfg),
            counter_candles.min_body(cfg),
        )
        if not hit:
            return
        if pressure_exit.over_counter(cfg) and pressure_exit.from_most_active(trade_sources(cfg).get(symbol)):
            # The buyers / sellers reading overrules it while the trade's side still holds (pressure_exit.holds).
            held, why = pressure_exit.holds(
                symbol, pos.direction, opened.timestamp(), self._now().timestamp(), pressure_exit.pct(cfg)
            )
            if held:
                self._signals[symbol] = f"{symbol} counter-candle exit held — {why}; the buyers / sellers fade exit decides"
                return
        self._signals[symbol] = f"{symbol} counter-candle exit — {note}"
        side = pos.signal_direction
        await self._exit_now(cfg, self.ltp, "COUNTER_CANDLES")
        if symbol not in self.positions and reverse_exit.on(cfg, "COUNTER_CANDLES"):
            # Reverse instead of only closing (reverse_exit.py); no re-entry wait after a reverse.
            await self._reverse_after_exit(cfg, symbol, side, "COUNTER_CANDLES")
            return
        if counter_candles.reenter_on(cfg) and symbol not in self.positions:
            run = join_trend.side_start(enriched)
            level = counter_candles.exit_level(closed.iloc[-1], side)
            # Only while the SMAs are still on the trade's side; an exit on the cross itself waits for that cross.
            if run is not None and run[0] == side and level is not None:
                self._reentry[symbol] = (side, int(run[1]), level, int(closed_ts))

    async def _watch_ema_exit(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit when the EMAs cross against the trade (ema_filter.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not ema_filter.exit_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.ema_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            # That candle had closed before the entry: a cross on it is not "after the entry".
            return
        pos.ema_bar = closed_ts
        hit, note = ema_filter.crossed_against(frame.iloc[:-1], pos.signal_direction, cfg)
        if not hit:
            return
        self._signals[symbol] = f"{symbol} EMA cross exit — {note}"
        await self._exit_now(cfg, self.ltp, "EMA_CROSS")

    async def _watch_macd_exit(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit when MACD crosses its signal line against the trade (macd.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not macd.exit_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.macd_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            # That candle had closed before the entry: a cross on it is not "after the entry".
            return
        pos.macd_bar = closed_ts
        hit, note = macd.crossed_against(frame.iloc[:-1], pos.signal_direction, cfg)
        if not hit:
            return
        self._signals[symbol] = f"{symbol} MACD cross exit — {note}"
        await self._exit_now(cfg, self.ltp, macd.EXIT_REASON)

    async def _watch_macd_shrink(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit once the MACD histogram has moved against the trade N candles in a row, every
        one of them closed after the entry (macd.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not macd.shrink_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.macd_shrink_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        closed = frame.iloc[:-1]
        # How many closed candles (counted from the end) closed after the entry.
        ends = pd.to_numeric(closed["ts"], errors="coerce") + minutes * 60
        after = int((ends > opened.timestamp()).sum())
        if after <= 0:
            return
        pos.macd_shrink_bar = closed_ts
        hit, note = macd.shrunk_against(closed, pos.signal_direction, cfg, after)
        if not hit:
            return
        self._signals[symbol] = f"{symbol} MACD histogram exit — {note}"
        await self._exit_now(cfg, self.ltp, macd.SHRINK_REASON)

    async def _watch_triple_exit(self, cfg: BotConfig) -> None:
        """Once per closed candle: in three-line mode, exit when the fast SMA crosses the medium SMA against the trade
        (triple_exit.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not triple_exit.on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.tx_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            # That candle had closed before the entry: a cross on it is not "after the entry".
            return
        pos.tx_bar = closed_ts
        hit, note = triple_exit.crossed_against(frame.iloc[:-1], pos.signal_direction, cfg)
        if not hit:
            return
        self._signals[symbol] = f"{symbol} fast / medium SMA exit — {note}"
        await self._exit_now(cfg, self.ltp, triple_exit.REASON)

    def _own_exit_rules(self, cfg, symbol: str) -> dict | None:
        """The levels this stock's own learned exit judges on today ({"levels", "need"}), or None while it is off or
        idle (no profile, another candle size or SMA, or a backtest of the days it was learned from): the fixed
        counter-candle and SMA 9 turn exits then run as before (own_exit.active)."""
        if not own_exit.on(cfg):
            return None
        return own_exit.active(cfg, symbol, self._exit_minutes(symbol, cfg), self._now().date())[0]

    def _own_exit_replaces(self, cfg, symbol: str) -> bool:
        """Whether this stock's fixed counter-candle and SMA 9 turn exits are skipped for its learned exit right now.
        Only while the learned exit can really judge the trade: a usable profile, enough closed exit candles to read
        (own_exit.enough), and no "How exits combine" AND group that counts on one of the replaced exits (their votes
        would never come, so that group could never close the trade)."""
        if not own_exit.replaces(cfg) or self._own_exit_rules(cfg, symbol) is None:
            return False
        if exit_join.active(cfg) and set(exit_join.group(cfg)) & set(own_exit.REPLACED_KEYS):
            return False
        frame = self._exit_frame(symbol, cfg)
        return frame is not None and own_exit.enough(len(frame) - 1, int(cfg.sma_fast))

    async def _watch_own_exit(self, cfg: BotConfig) -> None:
        """Once per closed candle: close the trade when its pullback goes beyond what this stock usually recovers from
        (own_exit.py: longer, deeper, or a sharper / longer turn of the fast SMA than its learned usual)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not own_exit.on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        rules = self._own_exit_rules(cfg, symbol)
        if rules is None:
            return
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.ox_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            return
        pos.ox_bar = closed_ts
        verdict = own_exit.judge(
            frame.iloc[:-1], pos.signal_direction, float(pos.entry_price), opened.timestamp(), minutes,
            rules["levels"], rules["need"], int(cfg.sma_fast), symbol,
        )
        if verdict is None:
            return
        if not verdict.fire:
            if verdict.length >= 1:
                self._signals[symbol] = f"{symbol} own exit holding — {verdict.note}"
            return
        self._signals[symbol] = f"{symbol} own exit — {verdict.note}"
        await self._exit_now(cfg, self.ltp, own_exit.REASON)

    async def _watch_time_stop(self, cfg: BotConfig) -> None:
        """Once per closed candle: close a trade that has gone nowhere since its entry (loss_guard.py, time stop)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not loss_guard.time_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.ts_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        pos.ts_bar = closed_ts
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        span = self._exit_minutes(symbol, cfg) * 60
        closed = frame.iloc[:-1]
        # Candles that closed after the entry (the one the trade opened in counts once it has closed).
        since = int((pd.to_numeric(closed["ts"], errors="coerce") + span > opened.timestamp()).sum())
        best = loss_guard.best_move(pos.direction, float(pos.entry_price), pos.high, pos.low)
        hit, note = loss_guard.time_verdict(cfg, since, best, _finite(pos.atr_at_entry))
        if not hit:
            return
        self._signals[symbol] = f"{symbol} time stop — {note}"
        await self._exit_now(cfg, self.ltp, loss_guard.TIME_REASON)

    async def _watch_setup_failed(self, cfg: BotConfig) -> None:
        """Once per closed exit candle in the first candles after the entry: close a trade whose setup failed (a close
        back beyond the signal candle / the middle SMA; whipsaw_guard.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not whipsaw_guard.fail_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.fx_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        pos.fx_bar = closed_ts
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        span = self._exit_minutes(symbol, cfg) * 60
        hit, note = whipsaw_guard.fail_verdict(frame.iloc[:-1], pos.signal_direction, cfg, span, opened.timestamp())
        if not hit:
            return
        self._signals[symbol] = f"{symbol} setup failed — {note}"
        await self._exit_now(cfg, self.ltp, whipsaw_guard.FAIL_REASON)

    async def _watch_peak_guard(self, cfg: BotConfig) -> None:
        """Peak guard (whipsaw_guard.py): once well in profit, a sign of a peak on a closed candle arms it; from then
        keep the set % of the best profit (close at that floor, move the stop up to it)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not whipsaw_guard.peak_on(cfg) or self.ltp <= 0:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        entry = float(pos.entry_price)
        if pos.direction == "LONG":
            best = max(x for x in (pos.high, self.ltp) if x is not None)
        else:
            best = min(x for x in (pos.low, self.ltp) if x is not None)
        atr = _finite(pos.atr_at_entry)
        if not pos.pk_note:
            frame = self._exit_frame(symbol, cfg)
            closed_ts = _closed_bar_ts(frame)
            if closed_ts is None or pos.pk_bar == closed_ts:
                return
            pos.pk_bar = closed_ts
            opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
            if closed_ts + self._exit_minutes(symbol, cfg) * 60 <= opened.timestamp():
                return
            if atr is None or atr <= 0:
                return
            if whipsaw_guard.best_profit(pos.direction, entry, best) < whipsaw_guard.peak_min(cfg) * atr:
                return
            sign = whipsaw_guard.peak_sign(frame.iloc[:-1], pos.direction, cfg)
            if not sign:
                return
            pos.pk_note = sign
        level = round_price(symbol, whipsaw_guard.peak_floor(pos.direction, entry, best, cfg))
        keep = whipsaw_guard.peak_keep(cfg)
        if whipsaw_guard.hit(pos.direction, self.ltp, level):
            self._signals[symbol] = (
                f"{symbol} peak guard ({pos.pk_note}) — kept {keep:g}% of the best {best:.2f}, "
                f"closed at {self.ltp:.2f} (floor {level:.2f})"
            )
            await self._exit_now(cfg, self.ltp, whipsaw_guard.PEAK_REASON)
            return
        self._signals[symbol] = f"{symbol} peak guard on ({pos.pk_note}) — floor {level:.2f}, {keep:g}% of the best {best:.2f}"
        if pos.stop_active and pos.sl_trigger is not None:
            tighter = level > float(pos.sl_trigger) if pos.direction == "LONG" else level < float(pos.sl_trigger)
            if tighter:
                await self._move_stop(pos, symbol, level, "peak-guard stop")

    async def _watch_pattern_exit(self, cfg: BotConfig) -> None:
        """Once per closed pattern candle that closed after the entry: exit on a candle pattern against the trade
        (pattern_check.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not pattern_check.exit_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        size = pattern_check.minutes(cfg, self._exit_minutes(symbol, cfg))
        tape = self._tapes.get(symbol)
        if tape is None or getattr(tape, "empty", True) or len(tape) < 2:
            return
        # A new pattern candle can only have closed when the newest closed minute ends one; skip the grouping else.
        last_closed = int(tape["ts"].iloc[-2])
        if size > 1 and not closes_bucket(last_closed, size) and pos.pc_bar is not None:
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        start, note = pattern_check.exit_read(
            tape, pos.signal_direction, cfg, self._exit_minutes(symbol, cfg), opened.timestamp()
        )
        if start is None or pos.pc_bar == start:
            return
        pos.pc_bar = start
        if not note:
            return
        self._signals[symbol] = f"{symbol} candle-pattern exit — {note}"
        await self._exit_now(cfg, self.ltp, pattern_check.REASON)

    async def _watch_indicator_exit(self, cfg: BotConfig) -> None:
        """Once per candle closed after the entry: exit when a ticked chart indicator turns against the trade
        (indicator_lib.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not indicator_lib.exit_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.ind_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            # That candle had closed before the entry: a turn on it is not "after the entry".
            return
        pos.ind_bar = closed_ts
        note = indicator_lib.exit_note(frame.iloc[:-1], pos.signal_direction, cfg)
        if not note:
            return
        self._signals[symbol] = f"{symbol} indicator exit — {note}"
        await self._exit_now(cfg, self.ltp, indicator_lib.REASON)

    async def _watch_cvd_exit(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit on a price / cumulative delta divergence against the trade (cum_delta.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not cum_delta.exit_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.cvd_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            # That candle had closed before the entry: a divergence on it is not "after the entry".
            return
        pos.cvd_bar = closed_ts
        hit, note = cum_delta.divergence(frame.iloc[:-1], pos.signal_direction, cfg)
        if not hit:
            return
        self._signals[symbol] = f"{symbol} cumulative delta divergence exit — {note}"
        await self._exit_now(cfg, self.ltp, cum_delta.EXIT_REASON)

    async def _watch_exit_candle(self, cfg: BotConfig) -> None:
        """Once per closed exit candle: the SMA cross exit read on another candle size (exit_candle.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if not exit_candle.active(cfg, self._exit_minutes(symbol, cfg)):
            return
        size = exit_candle.minutes(cfg)
        frame = exit_candle.closed_frame(self._tapes.get(symbol), size, int(cfg.sma_fast), int(cfg.sma_slow))
        if frame is None or frame.empty:
            return
        closed_ts = int(frame.iloc[-1]["ts"])
        if pos.xc_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        if closed_ts + size * 60 <= opened.timestamp():
            # That exit candle had closed before the entry: a cross on it is not "after the entry".
            return
        pos.xc_bar = closed_ts
        own = self._exit_frame(symbol, cfg)
        own_closed = own.iloc[:-1] if own is not None and len(own) > 1 else None
        hit, note = exit_candle.judge(frame, own_closed, pos.signal_direction, int(cfg.sma_fast), int(cfg.sma_slow))
        if not hit:
            return
        self._signals[symbol] = f"{symbol} {size}-minute exit candle — {note}"
        await self._exit_now(cfg, self.ltp, exit_candle.REASON)

    async def _watch_small_candles(self, cfg: BotConfig) -> None:
        """Watch smaller candles while in a trade (small_candles.py): once per newly closed candle of each ticked
        size, read the cross / slope / counter candles on it; exit once enough sizes say so (and the loss gate allows)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        own_minutes = self._exit_minutes(symbol, cfg)
        upper = small_candles.watched_upper(cfg, own_minutes)
        watched = small_candles.watched(cfg, own_minutes) + upper
        if not watched:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other candle exits).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        tape = self._tapes.get(symbol)
        changed = False
        for size in watched:
            frame = exit_candle.closed_frame(tape, size, int(cfg.sma_fast), int(cfg.sma_slow))
            if frame is None or frame.empty:
                continue
            closed_ts = int(frame.iloc[-1]["ts"])
            if pos.small_bars.get(size) == closed_ts:
                continue
            if closed_ts + size * 60 <= opened.timestamp():
                continue  # that candle had closed before the entry
            first = size not in pos.small_bars
            pos.small_bars[size] = closed_ts
            pos.small_state[size] = small_candles.verdict(frame, pos.signal_direction, cfg, first)
            changed = True
        trouble = small_candles.when(cfg) == "TROUBLE"
        if not changed and not trouble:
            return  # with "only in trouble" the latest readings are judged again on every price
        if pos.direction == "LONG":
            best = max(x for x in (pos.high, self.ltp) if x is not None)
        else:
            best = min(x for x in (pos.low, self.ltp) if x is not None)
        hit, note = small_candles.decide(
            {k: v for k, v in pos.small_state.items() if k in watched},
            cfg, pos.direction, pos.entry_price, self.ltp, best, upper,
        )
        if not hit:
            return
        self._signals[symbol] = f"{symbol} smaller candles say exit — {note}"
        await self._exit_now(cfg, self.ltp, small_candles.REASON)
        if self.position is None and reverse_exit.on(cfg, small_candles.REASON):
            # Reverse instead of only closing (reverse_exit.py `SMALL`): the other side at once, every check applying.
            await self._reverse_after_exit(cfg, symbol, pos.signal_direction, small_candles.REASON)

    def _trade_cfg(self, cfg: BotConfig, symbol: str, groups: tuple[str, ...] | None = None) -> BotConfig:
        """The stock's settings, with the reversed trades' own settings on top while a reversed trade is open
        (reverse_settings, reverse_exit.py); `groups` limits which."""
        symbol_cfg = _cfg_for(cfg, symbol)
        pos = self.positions.get(symbol)
        if pos is not None and reverse_exit.is_reversed(pos.entry_why):
            return reverse_exit.overlay(symbol_cfg, groups)
        return symbol_cfg

    async def _reverse_after_exit(self, cfg: BotConfig, symbol: str, signal_side: str, exit_reason: str) -> None:
        """After an exit set to reverse (reverse_on_exit): ask for the other side at once, every check applying."""
        if symbol in self.positions or self.status != "RUNNING":
            return
        frame = self._frames.get(symbol)
        if frame is None or len(frame) < 3:
            return
        cfg = reverse_exit.overlay(cfg)  # the reversed trades' own entry checks and stop (reverse_settings)
        enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        signal = reverse_exit.opposite_signal(signal_side)
        result = await self.apply_signal(signal, enriched, cfg, self._now(), alert=False, why=reverse_exit.ENTRY_REASON)
        side = "short" if signal == "BEARISH" else "long"
        self._signals[symbol] = f"{symbol} {exit_reason} exit, reverse {side}: {result}"

    async def _watch_slope_exit(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit when the SMA 9 bends or turns against the trade (slope_exit.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not slope_exit.watched(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if self._own_exit_replaces(cfg, symbol):
            return  # this stock's own learned exit decides instead (own_exit.py)
        minutes = self._exit_minutes(symbol, cfg)
        size = slope_exit.own_size(cfg, minutes)
        if size:
            # Slope candle (slope_minutes): closed candles of that size from the 1-minute tape.
            closed = exit_candle.closed_frame(self._tapes.get(symbol), size, int(cfg.sma_fast), int(cfg.sma_slow))
            minutes = size
        else:
            own = self._exit_frame(symbol, cfg)
            closed = own.iloc[:-1] if own is not None and len(own) > 1 else None
        if closed is None or closed.empty:
            return
        closed_ts = int(closed.iloc[-1]["ts"])
        if pos.slope_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        if closed_ts + minutes * 60 <= opened.timestamp():
            # That candle had closed before the entry: its slope is not "since the entry".
            return
        pos.slope_bar = closed_ts
        value = slope_exit.slope(closed, int(cfg.sma_fast), slope_exit.lookback(cfg))
        hit = None
        if value is not None:
            hit = slope_exit.judge(pos.signal_direction, value, pos.slope_state, cfg) if slope_exit.on(cfg) else None
            if slope_exit.vturn_on(cfg):
                # Read every candle so its history is whole, even when the bend / turn already hit.
                vturn = slope_exit.judge_vturn(pos.signal_direction, value, pos.slope_state, cfg)
                hit = hit or vturn
        if hit is None and decel_guard.on(cfg):
            # Deceleration guard: the first candle that closed after the entry starts the peak.
            after = closed["ts"].astype("int64") + minutes * 60 > opened.timestamp()
            hit = decel_guard.judge(closed, pos.signal_direction, int(after.values.argmax()), cfg, int(cfg.sma_fast))
        if hit is None:
            return
        reason, note = hit
        if turn_entry.exit_candle_on(cfg) and not turn_entry.candle_against(
            heikin_ashi.view(closed, cfg, "exit").iloc[-1], pos.signal_direction
        ):
            # Wait for a candle of the other colour (turn_exit_candle); the next candle is judged again.
            colour = "red" if pos.signal_direction == "LONG" else "green"
            self._signals[symbol] = f"{symbol} {note} — held until a {colour} candle closes"
            return
        self._signals[symbol] = f"{symbol} SMA 9 slope exit — {note}"
        price, live = self.ltp, (pos.mode or "PAPER").upper() == "LIVE"
        await self._exit_now(cfg, price, reason)
        if self.position is None and reverse_exit.on(cfg, reason):
            # Reverse instead of only closing (reverse_exit.py); a hand-off never follows a reverse.
            await self._reverse_after_exit(cfg, symbol, pos.signal_direction, reason)
            return
        if (
            reason == slope_exit.VTURN_EXIT
            and slope_exit.vturn_handoff_on(cfg)
            and self.handoff is not None
            and self.position is None
            and slope_exit.lost(pos.direction, pos.entry_price, price)
        ):
            # A losing V-turn: the stock goes to the chop bot, like a recovery (vturn_handoff).
            moved = await self._hand_to_chop_bot(symbol, live, cfg, pos.direction, kind="VTURN_LOSS", why=note, trade_id=pos.trade_id)
            text = f"{symbol} SMA 9 V-turn exit at a loss; {moved}"
            self._signals[symbol] = text
            self._alert(text)

    async def _watch_turn_colour(self, cfg: BotConfig) -> None:
        """A trade opened by an SMA 9 turn (turn_colour_exit, turn_entry.py) or by reverse on exit
        (reverse_colour_exit, reverse_exit.py) closes on the first candle of the other colour closed after its entry:
        red for a long, green for a short. No reverse."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or self.ltp <= 0:
            return
        turn_trade = turn_entry.colour_exit_on(cfg) and pos.entry_why.startswith(turn_entry.ENTRY_REASON)
        reversed_trade = reverse_exit.colour_exit_applies(cfg, pos.entry_why)
        if not (turn_trade or reversed_trade):
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if pos.sc_wait:
            if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
                return  # restored after a restart without its stop id: left to that stop
            await self._confirm_colour_turn(cfg, symbol)
            return
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.tc_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            return  # restored after a restart without its stop id: left to that stop
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        if opened.timestamp() - closed_ts > TURN_COLOUR_GRACE_SEC:
            # The candle had opened before the entry (or the trade bought partway into it): its colour is
            # mostly the price before the trade, so only candles that open with or after the entry count.
            return
        pos.tc_bar = closed_ts
        if not turn_entry.candle_against(heikin_ashi.view(frame, cfg, "exit").iloc[-2], pos.signal_direction):
            return
        colour = "red" if pos.signal_direction == "LONG" else "green"
        what = "SMA 9 turn" if turn_trade else "reversed"
        if small_colour.confirm_on(cfg) and small_colour.watched(cfg, self._exit_minutes(symbol, cfg)):
            pos.sc_wait = True
            await self._confirm_colour_turn(cfg, symbol, f"{what} trade: {colour} candle")
            return
        self._signals[symbol] = f"{symbol} {what} trade closed on a {colour} candle"
        await self._exit_now(cfg, self.ltp, turn_entry.COLOUR_EXIT)

    async def _confirm_colour_turn(self, cfg: BotConfig, symbol: str, what: str = "colour turn") -> None:
        """A colour-turn exit waiting on the smaller candles (sc_confirm, small_colour.py): close once they agree with
        the turn, drop the wait once they show the trade's own colour, else keep waiting (read every pass)."""
        pos = self.position
        if pos is None or not pos.sc_wait:
            return
        verdict, note = small_colour.confirms_turn(
            self._tapes.get(symbol), pos.signal_direction, cfg, self._exit_minutes(symbol, cfg)
        )
        if verdict == "wait":
            self._signals[symbol] = f"{symbol} {what} — waiting for the smaller candles: {note}"
            return
        pos.sc_wait = False
        if verdict == "back":
            self._signals[symbol] = f"{symbol} {what} — not closed, the smaller candles turned back: {note}"
            return
        self._signals[symbol] = f"{symbol} {what} — closed, the smaller candles agree: {note}"
        await self._exit_now(cfg, self.ltp, turn_entry.COLOUR_EXIT)

    def _pivots(self, symbol: str, day: dt.date) -> dict | None:
        """Classic pivots for `day` from the stock's previous session (pivots.py); None until that day is loaded."""
        key = ((symbol or "").upper(), day)
        hit = self._pivot_cache.get(key)
        if hit is not None:
            return hit
        frame = self._tapes.get(key[0])
        if frame is None or getattr(frame, "empty", True):
            frame = self._frames.get(key[0])
        found = pivots.levels(frame, day)
        if found is not None:
            self._pivot_cache[key] = found
        return found

    async def _watch_pivot_target(self, cfg: BotConfig) -> None:
        """Every price: book the trade's profit at its pivot level (pivot_target, pivots.py)."""
        pos = self.position
        mode = pivots.target_mode(cfg)
        if pos is None or mode == "OFF" or self.status != "RUNNING" or self.ltp <= 0:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        goal = pivots.target_for(pos.direction, pos.entry_price, self._pivots(symbol, opened.astimezone(IST).date()), mode)
        if goal is None:
            return
        if not pivots.reached(pos.direction, self.ltp, goal[1]):
            return
        self._signals[symbol] = f"{symbol} pivot target {goal[0]} {goal[1]:.2f} reached"
        await self._exit_now(cfg, self.ltp, pivots.PIVOT_EXIT)

    async def _watch_day_target(self, cfg: BotConfig) -> None:
        """Every price: book the profit at today's or yesterday's high / low, whichever comes first (day_target.py)."""
        pos = self.position
        if pos is None or not day_target.on(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        key = (symbol, int(pos.trade_id))
        if key not in self._day_goal:
            opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
            tape = self._tapes.get(symbol)
            if tape is None or getattr(tape, "empty", True):
                tape = self._frames.get(symbol)
            lv = day_target.levels(tape, opened.timestamp(), day_target.skip_min(cfg))
            if lv is None:
                return  # candles not loaded yet: try again on the next price
            if len(self._day_goal) > 500:
                self._day_goal.clear()
            self._day_goal[key] = day_target.target_for(pos.direction, float(pos.entry_price), lv, cfg)
        goal = self._day_goal.get(key)
        if goal is None:
            return
        if not day_target.reached(pos.direction, self.ltp, goal[2]):
            return
        self._signals[symbol] = f"{symbol} day target — {goal[0]} {goal[1]:.2f} reached"
        await self._exit_now(cfg, self.ltp, day_target.EXIT_REASON)

    async def _watch_fib_target(self, cfg: BotConfig) -> None:
        """Every price: close in profit at the Fibonacci extension of the swing before the entry (fibonacci.py)."""
        pos = self.position
        if pos is None or not fibonacci.target_on(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        key = (symbol, int(pos.trade_id))
        if key not in self._fib_goal:
            frame = self._exit_frame(symbol, cfg)
            if frame is None or getattr(frame, "empty", True):
                return  # candles not loaded yet: try again on the next price
            opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
            closed = fibonacci.closed_before(frame, opened.timestamp(), self._exit_minutes(symbol, cfg) * 60)
            if len(self._fib_goal) > 500:
                self._fib_goal.clear()
            self._fib_goal[key] = fibonacci.target_for(closed, pos.direction, float(pos.entry_price), cfg)
        goal = self._fib_goal.get(key)
        if goal is None or not fibonacci.reached(pos.direction, self.ltp, goal[0]):
            return
        self._signals[symbol] = (
            f"{symbol} Fibonacci target — {fibonacci.target_ext(cfg):g}% extension {goal[0]:.2f} reached"
        )
        await self._exit_now(cfg, self.ltp, fibonacci.EXIT_REASON)

    async def _watch_trade_loss(self, cfg: BotConfig) -> None:
        """Every price: the loss limit per trade in ₹ (trade_loss.py). Closes only this trade once its open loss before
        charges reaches the limit; a trade in profit is never touched."""
        pos = self.position
        if pos is None or not trade_loss.on(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        qty = int(pos.qty or 0)
        entry = float(pos.entry_price)
        if not trade_loss.hit(pos.direction, entry, self.ltp, qty, cfg):
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        lost = trade_loss.open_loss(pos.direction, entry, self.ltp, qty)
        self._signals[symbol] = (
            f"{symbol} loss limit per trade — down ₹{lost:,.0f} at {self.ltp:.2f} "
            f"(limit ₹{trade_loss.limit(cfg):,.0f}), closed"
        )
        await self._exit_now(cfg, self.ltp, trade_loss.EXIT_REASON)

    def _stock_day_pnl(self, name: str, pos: OpenPosition | None, price: float) -> float:
        """The stock's day P&L before charges: its trades closed today plus the open one at `price`."""
        day = float(self._stock_day_gross.get(name, 0.0))
        if pos is not None and price > 0:
            move = (price - float(pos.entry_price)) if pos.direction == "LONG" else (float(pos.entry_price) - price)
            day += move * int(pos.qty or 0)
        return day

    async def _watch_stock_day(self, cfg: BotConfig) -> None:
        """Once a minute (the first price of each minute): the per-stock day net / day loss (stock_day_net.py). The
        stock's day P&L at or under its net (or its day loss) closes it, and it takes no new entry for the rest of the
        day. Judged on the same one-point-a-minute P&L the Stock-wise safety net card measured (the P&L log keeps the
        first tick of each minute), so a spike inside a minute, which a backtest walks through, neither raises the best
        nor closes the stock."""
        pos = self.position
        if pos is None or not stock_day_net.on(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        name = (cfg.symbol or self._focus or "").upper()
        minute = self._now().strftime("%Y-%m-%d %H:%M")
        if self._stock_day_minute.get(name) == minute:
            return
        self._stock_day_minute[name] = minute
        day = self._stock_day_pnl(name, pos, self.ltp)
        best = max(self._stock_day_best.get(name, 0.0), day)
        self._stock_day_best[name] = best
        hit = stock_day_net.verdict(day, best, cfg)
        if hit is None:
            return
        reason, level = hit
        text = stock_day_net.words(name, reason, day, best, level)
        self._stock_day_done[name] = text
        self._signals[name] = text
        await self._exit_now(cfg, self.ltp, reason)

    def _stock_day_hit(self, cfg) -> str | None:
        """Why this stock takes no more entries today under its day net / day loss (stock_day_net.py), else None."""
        name = (getattr(cfg, "symbol", "") or "").upper()
        if name in self._stock_day_done:
            return self._stock_day_done[name]
        if not stock_day_net.on(cfg):
            return None
        day = self._stock_day_pnl(name, None, 0.0)
        best = max(self._stock_day_best.get(name, 0.0), day)
        self._stock_day_best[name] = best
        hit = stock_day_net.verdict(day, best, cfg)
        if hit is None:
            return None
        self._stock_day_done[name] = stock_day_net.words(name, hit[0], day, best, hit[1])
        return self._stock_day_done[name]

    async def _watch_profit_net(self, cfg: BotConfig) -> None:
        """Every price: the profit safety net on any trade, started at a profit (target_net_start PCT / RS / ATR)."""
        pos = self.position
        if pos is None or not target_net.on(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        found = target_net.start_level(
            pos.direction, float(pos.entry_price), int(pos.qty or 0), _finite(pos.atr_at_entry), cfg
        )
        if found is None:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        await self._target_net(cfg, pos, symbol, found[0], found[1])

    async def _target_net(self, cfg: BotConfig, pos: OpenPosition, symbol: str, name: str, target: float) -> None:
        """Profit safety net (target_net.py): once the best price reached the start `target`, keep the set % of the best
        profit; close at that floor and move the stop up to it."""
        if pos.direction == "LONG":
            best = max(x for x in (pos.high, self.ltp) if x is not None)
        else:
            best = min(x for x in (pos.low, self.ltp) if x is not None)
        found = target_net.floor(pos.direction, float(pos.entry_price), float(target), best, cfg)
        if found is None:
            return
        level, share = found
        level = round_price(symbol, level)
        if target_net.hit(pos.direction, self.ltp, level):
            self._signals[symbol] = (
                f"{symbol} profit safety net (from {name} at {target:.2f}) — kept {share:g}% of the best "
                f"{best:.2f}, closed at {self.ltp:.2f} (net {level:.2f})"
            )
            await self._exit_now(cfg, self.ltp, target_net.EXIT_REASON)
            return
        self._signals[symbol] = (
            f"{symbol} past {name} ({target:.2f}) — running with a safety net at {level:.2f} "
            f"({share:g}% of the best {best:.2f})"
        )
        if pos.stop_active and pos.sl_trigger is not None:
            tighter = level > float(pos.sl_trigger) if pos.direction == "LONG" else level < float(pos.sl_trigger)
            if tighter:
                await self._move_stop(pos, symbol, level, target_net.MOVE_LABEL)

    async def _watch_pressure_fade(self, cfg: BotConfig) -> None:
        """Most active stocks: close once the buyers (a buy) or sellers (a sell) fade to the set % (pressure_exit.py)."""
        pos = self.position
        if pos is None or not pressure_exit.on(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if not pressure_exit.every_stock(cfg) and not pressure_exit.from_most_active(trade_sources(cfg).get(symbol)):
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        hit, note = pressure_exit.judge(
            symbol, pos.direction, opened.timestamp(), self._now().timestamp(), pressure_exit.pct(cfg),
            from_entry=pressure_exit.from_entry(cfg),
        )
        if not hit:
            if self._pressure_note.get(symbol) != note:
                self._pressure_note[symbol] = note
            return
        held = self._fade_flow_hold(cfg, symbol, pos)
        if held:
            note = f"{note}; held — {held}"
            self._pressure_note[symbol] = note
            self._signals[symbol] = f"{symbol} buyers / sellers exit held — executed volume does not agree ({held})"
            return
        self._pressure_note.pop(symbol, None)
        self._signals[symbol] = f"{symbol} buyers / sellers exit — {note}"
        await self._exit_now(cfg, self.ltp, pressure_exit.EXIT_REASON)

    def _fade_flow_hold(self, cfg: BotConfig, symbol: str, pos: OpenPosition) -> str | None:
        """The fade exit's executed volume check (`pressure_exit_flow`): why the exit is held (the other side did too
        little of the shares traded over the window), or None to let it close. Too little volume to read lets it close."""
        level = pressure_exit.exit_flow_pct(cfg)
        if level <= 0:
            return None
        tape = self._tapes.get(symbol)
        if tape is None or len(tape) == 0 or "ts" not in tape.columns:
            return None
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        found = flow_exit.confirm_span(
            self._now().timestamp(), opened.timestamp(), pressure_exit.exit_flow_window(cfg), self._exit_minutes(symbol, cfg)
        )
        if found is None:
            return None
        start, end = found
        minutes = (end - start) // 60
        hit, note = flow_exit.judge(trade_flow.minutes(symbol, tape, start, end), pos.direction, level, minutes)
        if hit is None or hit:
            return None
        return note.replace("; exit at ", "; needs ")

    def _flow_hold(self, cfg: BotConfig, symbol: str, pos: OpenPosition | None, reason: str) -> str | None:
        """Executed volume set to confirm the other exits (flow_exit.py, `flow_exit_mode` CONFIRM): why this exit is
        held (the other side did too little of the shares traded), or None to let it close the trade."""
        if pos is None or reason not in flow_exit.CONFIRM_REASONS or not flow_exit.confirms(cfg):
            return None
        tape = self._tapes.get(symbol)
        if tape is None or len(tape) == 0 or "ts" not in tape.columns:
            return None
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        found = flow_exit.confirm_span(
            self._now().timestamp(), opened.timestamp(), flow_exit.window(cfg), self._exit_minutes(symbol, cfg)
        )
        if found is None:
            return None
        start, end = found
        minutes = (end - start) // 60
        hit, note = flow_exit.judge(trade_flow.minutes(symbol, tape, start, end), pos.direction, flow_exit.pct(cfg), minutes)
        note = note.replace("; exit at ", "; need ")
        if hit is None:
            self._flow_note[symbol] = f"{note}; {reason} exit not held"
            return None
        self._flow_note[symbol] = f"{note}; {reason} exit {'confirmed' if hit else 'held'}"
        return None if hit else note

    async def _watch_flow_exit(self, cfg: BotConfig) -> None:
        """Close once the other side did the set % of the shares traded at market over the window (flow_exit.py)."""
        pos = self.position
        if pos is None or not flow_exit.closes(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        tape = self._tapes.get(symbol)
        if tape is None or len(tape) == 0 or "ts" not in tape.columns:
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        now_ts = self._now().timestamp()
        win = flow_exit.window(cfg)
        found = flow_exit.span(now_ts, opened.timestamp(), win, self._exit_minutes(symbol, cfg))
        if found is None:
            return
        start, end = found
        if float(tape["ts"].iloc[-1]) < end - 60:
            return  # the last closed minute is not in the tape yet: judged once it is
        key = (opened.timestamp(), end)
        if self._flow_seen.get(symbol) == key:
            return
        self._flow_seen[symbol] = key
        minutes = (end - start) // 60
        hit, note = flow_exit.judge(trade_flow.minutes(symbol, tape, start, end), pos.direction, flow_exit.pct(cfg), minutes)
        need = flow_exit.streak(cfg)
        if need > 1:
            # N readings in a row: a reading with too little volume (hit None) neither counts nor breaks the run.
            run_entry, count = self._flow_run.get(symbol, (opened.timestamp(), 0))
            if run_entry != opened.timestamp():
                count = 0
            if hit:
                count += 1
            elif hit is not None:
                count = 0
            self._flow_run[symbol] = (opened.timestamp(), count)
            if hit and count < need:
                hit, note = False, f"{note}; {count} of {need} readings in a row"
            elif hit:
                note = f"{note}; {count} readings in a row"
        if hit and flow_exit.loss_only(cfg):
            sign = 1.0 if pos.direction == "LONG" else -1.0
            if (self.ltp - pos.entry_price) * sign >= 0:
                hit, note = False, f"{note}; not losing, so held"
        if hit and flow_exit.book_agree(cfg):
            agree, why = flow_exit.book_note(symbol, pos.direction, now_ts)
            hit, note = agree, f"{note}; {why}"
        self._flow_note[symbol] = note
        if not hit:
            return
        self._signals[symbol] = f"{symbol} executed volume exit — {note}"
        await self._exit_now(cfg, self.ltp, flow_exit.EXIT_REASON)

    async def _watch_order_gate(self, cfg: BotConfig) -> None:
        """Simple order-flow check, exit side (order_gate.py): once per closed exit candle after the entry, close when
        every ticked number (executed / waiting, the trade's own side) is at or below its typed %."""
        pos = self.position
        if pos is None or not order_gate.exit_on(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        tape = self._tapes.get(symbol)
        if tape is None or len(tape) == 0 or "ts" not in tape.columns:
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        now_ts = self._now().timestamp()
        start, end = order_gate.candle_span(now_ts, self._exit_minutes(symbol, cfg))
        if start < flow_exit.first_minute(opened.timestamp()):
            return  # that candle began before the trade: the first one judged is the next whole candle
        if float(tape["ts"].iloc[-1]) < end - 60:
            return  # the candle's last minute is not in the tape yet: judged once it is
        key = (opened.timestamp(), end)
        if self._og_seen.get(symbol) == key:
            return
        self._og_seen[symbol] = key
        reading = order_gate.read(symbol, pos.direction, tape, now_ts, 0, span=(start, end))
        close, note = order_gate.exit_verdict(cfg, reading)
        self._og_note(
            symbol, end, "exit", f"{'closed' if close else 'held'} {pos.direction} — {note}",
            exec=reading.exec_pct, wait=reading.wait_pct, side=pos.direction, ok=not close,
        )
        if not close:
            return
        self._signals[symbol] = f"{symbol} order-flow exit — {note}"
        await self._exit_now(cfg, self.ltp, order_gate.EXIT_REASON)

    async def _watch_supertrend_exit(self, cfg: BotConfig) -> None:
        """Once per closed candle: exit when the Supertrend flips against the trade (supertrend.py)."""
        pos = self.position
        if pos is None or self.status != "RUNNING" or not supertrend.exit_on(cfg) or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        frame = self._exit_frame(symbol, cfg)
        closed_ts = _closed_bar_ts(frame)
        if closed_ts is None or pos.st_bar == closed_ts:
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the Bollinger exit).
            return
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        minutes = self._exit_minutes(symbol, cfg)
        if closed_ts + minutes * 60 <= opened.timestamp():
            # That candle had closed before the entry: a flip on it is not "after the entry".
            return
        pos.st_bar = closed_ts
        hit, note = supertrend.flipped_against(frame.iloc[:-1], pos.signal_direction, cfg)
        if not hit:
            return
        self._signals[symbol] = f"{symbol} Supertrend exit — {note}"
        await self._exit_now(cfg, self.ltp, "SUPERTREND")

    async def _exit_now(
        self, cfg: BotConfig, fill_price: float, reason: str, gate: bool = True, only: "OpenPosition | None" = None
    ) -> bool:
        """Close the focused position for a stop, target or Bollinger exit. True when this call closed it.

        With exits set to AND (exit_join.py) a grouped exit only votes until enough of the group agree.

        `only`: the trade the caller judged. The stop watch reads Groww between judging a trade and closing it, and
        a Close / Reverse / hand-off order can close that trade and open another on the stock meanwhile; the new
        one must not be booked closed for the old one's stop. Without it the trade held when this is called is the
        one judged: the wait for the order lock is such a gap too."""
        if only is not None and self.position is not only:
            return False
        if only is None:
            only = self.position
        closed = False
        if gate and self.position is not None and exit_join.in_group(cfg, reason):
            symbol = (cfg.symbol or self._focus or "").upper()
            done, text = exit_join.vote(
                self.position.exit_votes, cfg, reason, self._now().timestamp(), candle_minutes(cfg)
            )
            if not done:
                self._signals[symbol] = f"{symbol} {reason} exit noted, holding {self.position.direction} — {text}"
                return False
            self._signals[symbol] = f"{symbol} {text}: closed on {reason}"
        if gate and self.position is not None:
            symbol = (cfg.symbol or self._focus or "").upper()
            held = self._flow_hold(cfg, symbol, self.position, reason)
            if held:
                self._signals[symbol] = (
                    f"{symbol} {reason} exit held, holding {self.position.direction} — executed volume does not "
                    f"confirm it: {held}"
                )
                return False
        async with self.lock:
            if self.position is None or self.inflight:
                return False
            if only is not None and self.position is not only:
                return False
            self.inflight = "TRANSIT"
            try:
                blocked = self._lost_block(cfg.symbol or self._focus) if (self.position.mode or "").upper() == "LIVE" else ""
                if blocked and reason not in _STOP_FILLS:
                    # An order on this stock is in an unknown state: no stop cancel and no exit until it is known.
                    self._signals[(cfg.symbol or self._focus or "").upper()] = f"{reason} waits — {blocked}"
                    return False
                if (reason not in _STOP_FILLS or reason == STOP_LOST) and self.position.sl_order_id:
                    # The stop is still working on Groww. Cancel it first so
                    # it cannot fill after the exit and open a reverse. (STOP_LOST is sent because the stop was gone;
                    # a stop placed again while this exit waited for the lock is cancelled first too.)
                    try:
                        await self._cancel_sl_verified(self.position)
                    except SlAlreadyFilled:
                        # It filled as we cancelled: the stop closed the trade.
                        reason = _stop_reason(self.position)
                        fill_price = await self._real_exit_price(self.position, (cfg.symbol or "").upper())
                    except SlCancelFailed as exc:
                        # Not confirmed either way: the stop may still be working, so no exit is sent (it could
                        # sell twice). The position and its stop stay; when Groww reports the stop cancelled the
                        # watcher sends this exit again, and if the stop fills it is booked as the stop.
                        self.position.pending_exit = reason
                        symbol = (cfg.symbol or self._focus or "").upper()
                        text = f"{symbol} {reason}: the stop cancel was not confirmed ({exc}). No exit sent yet; the stop stays in charge."
                        logger.warning(text)
                        self.last_error = text
                        self._signals[symbol] = text
                        self._close_wait[symbol] = text
                        return False
                # SL already fired (or paper touch). Do not place a reverse.
                self.position.sl_order_id = ""
                await self._close_position(self.position, fill_price, reason, self._now(), cfg)
                self.position = None
                closed = True
                self.last_signal = {
                    "TARGET_HIT": "target hit — flat",
                    "GAP_SL_HIT": "moving stop hit — flat",
                    "TSL_HIT": "trailing stop hit — flat",
                    "ST_SL_HIT": "Supertrend stop hit — flat",
                    target_net.STOP_REASON: "profit safety net (its stop) — flat",
                    "BB_TARGET": "Bollinger band target — flat",
                    "BB_MIDDLE": "Bollinger middle band exit — flat",
                    "GAP_FADE": "SMA gap faded — flat",
                    "CANDLE_END": "candle closed — flat",
                    "COLOUR_TURN": "candle turned the other colour — flat",
                    "PIVOT_TARGET": "pivot target reached — flat",
                    day_target.EXIT_REASON: "day high / low target reached — flat",
                    fibonacci.EXIT_REASON: "Fibonacci extension target reached — flat",
                    target_net.EXIT_REASON: "profit safety net — flat",
                    trade_loss.EXIT_REASON: "loss limit per trade — flat",
                    stock_day_net.NET_REASON: "stock's day net — flat, done for today",
                    stock_day_net.LOSS_REASON: "stock's day loss — flat, done for today",
                    pressure_exit.EXIT_REASON: "buyers / sellers faded — flat",
                    "COUNTER_CANDLES": "candles turned against the trade — flat",
                    "EMA_CROSS": "EMAs crossed against the trade — flat",
                    "MACD_CROSS": "MACD crossed its signal line against the trade — flat",
                    "MACD_SHRINK": "MACD histogram moved against the trade — flat",
                    pattern_check.REASON: "candle pattern against the trade — flat",
                    indicator_lib.REASON: "a chart indicator turned against the trade — flat",
                    triple_exit.REASON: "fast SMA crossed the medium SMA against the trade — flat",
                    own_exit.REASON: "pullback beyond this stock's usual — flat",
                    "CVD_DIVERGENCE": "price made a new extreme without the cumulative delta — flat",
                    "SUPERTREND": "Supertrend turned against the trade — flat",
                    "SMA9_BEND": "SMA 9 bent — flat",
                    "SMA9_TURN": "SMA 9 turned against the trade — flat",
                    "SMA9_VTURN": "SMA 9 V-turn — flat",
                    decel_guard.EXIT_REASON: "SMA 9 decelerating — flat",
                    "SMA9_TURN_AGAINST": "SMA 9 turned against the trade — flat",
                    "SLOW_SMA_BREACH": "closed beyond the slow SMA — flat",
                    "RECOVERY_TARGET_HIT": "recovery target hit — flat",
                    "EMERGENCY_RECOVERY_ABORT": "emergency recovery exit — flat",
                    "SQUARE_OFF_CUTOFF": "recovery hold closed at the cut-off — flat",
                    "BREAKOUT_STOP": "trend breakout — flat",
                    small_candles.REASON: "smaller candles turned against the trade — flat",
                    STOP_LOST: "Groww dropped the stop — closed at the market",
                    stop_plan.EXIT_REASON: "stop plan level reached — flat",
                    stop_plan.HIT_REASON: "stop plan stop hit — flat",
                    STOP_SOLD_OUTSIDE: "closed on Groww outside the bot — booked at Groww's price",
                }.get(reason, "ATR stop hit — flat")
            finally:
                self.inflight = None
        if self._loss_breached(cfg):
            await self._stop_for_loss(cfg)
        return closed

    async def _square_off(self, reason: str, symbols: list[str] | None = None) -> None:
        """Close every held stock (or `symbols`), SQUARE_OFF_PARALLEL at a time, so a panic on five stocks takes as
        long as one: each close is its own chain of Groww calls (stop cancel, position read, exit, fill wait)."""
        async with self.lock:
            if self.inflight:
                return
            self.inflight = "TRANSIT"
            saved_focus, saved_ltp = self._focus, self.ltp
            try:
                cfg = self.load_config()
                names = [s for s in list(self.positions) if symbols is None or s in symbols]
                gate = asyncio.Semaphore(SQUARE_OFF_PARALLEL)

                async def one(symbol: str) -> str | None:
                    async with gate:
                        return await self._square_off_one(symbol, reason, cfg)

                shut = [r for r in await asyncio.gather(*(one(s) for s in names), return_exceptions=False) if r]
                if symbols is None:
                    # A full square-off that left a position open is tried again by the stop-only pass (`_guard_held`).
                    self._squareoff_due = reason if self.positions else ""
                if shut:
                    self.status = "DAY_COMPLETED"
                    self.halt_reason = shut[0]
                    self._announce_down("DAY_COMPLETED", self.halt_reason)
            finally:
                self.inflight = None
                self._focus, self.ltp = saved_focus, saved_ltp

    async def _square_off_one(self, symbol: str, reason: str, cfg: BotConfig) -> str | None:
        """Close one held stock. Returns the "market shut" text when Groww says the session is over, else None."""
        try:
            return await self._square_off_one_inner(symbol, reason, cfg)
        except Exception as exc:  # noqa: BLE001
            # One stock's error must not stop the others' square-off (the gather would end at the first one).
            logger.exception("square-off of %s failed", symbol)
            self.last_error = f"{symbol}: square-off failed ({exc})"
            self._signals[symbol] = self.last_error
            self._order_refused(symbol, str(exc) or "square-off failed")
            return None

    async def _square_off_one_inner(self, symbol: str, reason: str, cfg: BotConfig) -> str | None:
        pos = self.positions.get(symbol)
        if pos is None:
            return None
        own = _cfg_for(cfg, symbol)
        blocked = self._lost_block(symbol) if (pos.mode or "").upper() == "LIVE" else ""
        if blocked:
            # An order on this stock is in an unknown state: no stop cancel and no exit until it is known. The
            # square-off is tried again on the next pass.
            pos.pending_exit = reason
            self.last_error = f"{symbol}: square-off waits — {blocked}"
            self._signals[symbol] = self.last_error
            self._close_wait[symbol] = blocked
            return None
        try:
            await self._cancel_sl_verified(pos)
        except SlAlreadyFilled:
            # The stop filled as it was being cancelled: the stop closed it. Book Groww's price, send nothing.
            price = await self._real_exit_price(pos, symbol)
            await self._close_position(pos, price, _stop_reason(pos), self._now(), own)
            self.positions.pop(symbol, None)
            return None
        except SlCancelFailed as exc:
            # Not confirmed: the stop may still be working, so no exit now (it could sell twice). The stop keeps
            # guarding the position; the square-off is tried again on the next pass.
            text = f"{symbol}: square-off waits — the stop cancel was not confirmed ({exc})"
            pos.pending_exit = reason
            self.last_error = text
            self._signals[symbol] = text
            self._close_wait[symbol] = (
                f"{symbol}: Groww has not confirmed that the bot's stop was cancelled ({exc}), so no exit was sent (it "
                "could sell twice). The stop stays in charge; the close is tried again every few seconds."
            )
            return None
        pos = self.positions.get(symbol)
        if pos is None:
            return None
        px = self._exit_price(symbol, pos)
        try:
            await self._close_position(pos, px, reason, self._now(), own)
        except SlCancelFailed as exc:
            self.last_error = str(exc)
            self.last_signal = f"blocked — {exc}"
            self._signals[symbol] = self.last_signal
            self._order_refused(symbol, str(exc))
            return str(exc) if _intraday_is_shut(str(exc)) else None
        self.positions.pop(symbol, None)
        return None

    @_own_view()
    async def kill(self, reason: str) -> None:
        self._pullback.clear()
        self.halt_reason = reason
        self.status = "HALTED"
        await self._square_off("KILL_SWITCH")
        self._announce_down("HALTED", reason)

    async def _close_position(
        self,
        pos: OpenPosition,
        exit_price: float,
        reason: str,
        now: dt.datetime,
        cfg: BotConfig,
    ) -> None:
        """Close one position (see `_close_position_inner`). A LIVE exit that fails after its exchange stop was
        cancelled must not leave the shares unprotected: the stop is placed again (or the watcher keeps trying)."""
        try:
            await self._close_position_inner(pos, exit_price, reason, now, cfg)
        except ExitUnknown as exc:
            # The exit may be working on Groww: no new stop yet. The no-stop watch reads Groww's book in a few
            # seconds and books it, or places the stop then.
            if (pos.mode or "").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id and pos.stop_cancelled:
                self._mark_naked(pos, (cfg.symbol or "").upper(), reason, str(exc) or "the exit's answer was lost")
            raise
        except SlCancelFailed:
            await self._reprotect(pos, cfg, reason)
            raise
        pos.pending_exit = ""

    async def _close_position_inner(
        self,
        pos: OpenPosition,
        exit_price: float,
        reason: str,
        now: dt.datetime,
        cfg: BotConfig,
    ) -> None:
        exit_side = "SELL" if pos.direction == "LONG" else "BUY"
        px = round_price(cfg.symbol, float(exit_price))
        live = (cfg.trading_mode or "").upper() == "LIVE"
        # LIVE ATR hits are filled by the exchange SL; don't send a second exit.
        send_exit = not (live and reason in _STOP_FILLS and reason not in ("GAP_SL_HIT", STOP_LOST))
        if live and not send_exit:
            # Groww's book is read again after it (`_check_after_stops`): the stop may have opened the other side.
            self._after_stop[(cfg.symbol or "").upper()] = (int(pos.trade_id), pos.direction, int(pos.qty), time.monotonic())
        if send_exit and live:
            net = await self._groww_net(cfg.symbol)
            if net is None:
                raise SlCancelFailed(
                    f"Could not read {cfg.symbol} on Groww, so no exit was sent"
                )
            if (pos.direction == "LONG" and net <= 0) or (pos.direction == "SHORT" and net >= 0):
                if net == 0 and reason == STOP_LOST:
                    # Groww closed it in the moment between the dead stop and this exit
                    # (its own square-off): book Groww's real price, send nothing.
                    px = round_price(cfg.symbol, await self._real_exit_price(pos, cfg.symbol))
                    px, costs = self._exit_costs(pos, px)
                    self._finalize_trade(pos.trade_id, px, STOP_SOLD_OUTSIDE, now, costs, extremes=(pos.high, pos.low))
                    return
                if net == 0:
                    # Closed outside the bot (the Groww app): book this trade's own price when Groww's book proves it.
                    price = await self._own_close_price(pos, cfg.symbol)
                    if price:
                        px, costs = self._exit_costs(pos, round_price(cfg.symbol, price))
                        self._finalize_trade(pos.trade_id, px, STOP_SOLD_OUTSIDE, now, costs, extremes=(pos.high, pos.low))
                        return
                    self._book_not_on_groww(pos, now)
                    return
                raise SlCancelFailed(
                    f"Groww's {cfg.symbol} position does not match this {pos.direction}. No order was sent."
                )
            blocked = self._lost_block(cfg.symbol)
            if blocked:
                # An earlier order on this stock is in an unknown state (it may be an exit still working): a second
                # closing order could sell twice. `_settle_lost` settles it first.
                raise ExitUnknown(blocked)
            qty = min(pos.qty, abs(int(net)))
            # A square-off that Groww did not fill at the usual limit is sent once more, a step further through the
            # touch (SQUARE_OFF_RETRY_PCT): a panic must get out, not leave the position open for the owner to find.
            tries = [px]
            if reason in SQUARE_OFF_REASONS:
                wider = px * (1 - SQUARE_OFF_RETRY_PCT / 100) if exit_side == "SELL" else px * (1 + SQUARE_OFF_RETRY_PCT / 100)
                tries.append(round_price(cfg.symbol, wider))
            ack = None
            sent_acks: list = []
            try:
                ack = await self._send_exit_tries(pos, cfg, reason, exit_side, qty, tries, sent_acks)
            except Exception:
                self._sent_done(*sent_acks)  # known not working (or already moved to the unknown orders)
                raise
            if ack is not None and ack.fill_price:
                px = round_price(cfg.symbol, ack.fill_price)
            px, costs = self._exit_costs(pos, px)
            self._finalize_trade(pos.trade_id, px, reason, now, costs, extremes=(pos.high, pos.low))
            self._sent_done(*sent_acks)
            return
        if send_exit:
            # A replay with realistic fills prices a stop as a stop (fill_model.py); no other broker listens.
            note = getattr(self.broker, "note_exit", None)
            if note is not None:
                note(cfg.symbol, reason, pos.sl_trigger if pos.stop_active else None)
            ack = await self.broker.place_exit(cfg.symbol, exit_side, pos.qty, px)
            if ack.fill_price:
                px = round_price(cfg.symbol, ack.fill_price)
        px, costs = self._exit_costs(pos, px)
        self._finalize_trade(pos.trade_id, px, reason, now, costs, extremes=(pos.high, pos.low))

    async def _send_exit_tries(self, pos: OpenPosition, cfg: BotConfig, reason: str, exit_side: str, qty: int,
                               tries: list, sent_acks: list):
        """LIVE: send the exit (a square-off once more, wider, when the first went unfilled). The filled ack, or None
        when Groww's book went flat meanwhile. Each order sent is added to `sent_acks`."""
        ack = None
        for attempt, ask in enumerate(tries):
            lost_kw = {"trade_id": int(pos.trade_id), "reason": reason}
            try:
                ack = await self._place_live(
                    "EXIT", (cfg.symbol or "").upper(), exit_side, qty,
                    lambda: self.broker.place_exit(cfg.symbol, exit_side, qty, ask), **lost_kw,
                )
            except ExitUnknown:
                raise
            except Exception as exc:  # noqa: BLE001 - Groww refused it (answered): nothing is working
                raise SlCancelFailed(str(exc) or "Groww did not accept the exit") from exc
            sent_acks.append(ack)
            try:
                ack = await self._require_live_fill(ack, cfg, "EXIT", **lost_kw)
                break
            except ExitUnknown:
                raise  # still working on Groww (not confirmed cancelled): `_settle_lost` settles it
            except ExitUnfilled:
                # Cancelled unfilled: nothing is working on Groww. A square-off tries once more, wider.
                net_after = await self._groww_net(cfg.symbol)
                if net_after == 0:
                    ack = None
                    break
                # Part-filled before the cancel: those shares are out of the position from here on.
                qty = await self._note_part_exit(pos, cfg, ack, qty, net_after, ask)
                if attempt + 1 < len(tries):
                    logger.warning("%s square-off exit unfilled at %s; sending again %.1f%% further through", cfg.symbol, ask, SQUARE_OFF_RETRY_PCT)
                    continue
                raise
            except SlCancelFailed:
                # The exit may have filled while it was being cancelled.
                net_after = await self._groww_net(cfg.symbol)
                if net_after != 0:
                    await self._note_part_exit(pos, cfg, ack, qty, net_after, ask)
                    raise
                ack = None
                break
        return ack

    def _insert_open_trade(
        self,
        *,
        cfg: BotConfig,
        direction: str,
        fill: float,
        cross_price: float,
        atr: float,
        sl: float,
        now: dt.datetime,
        qty: int | None = None,
        stop_active: bool = True,
        flipped: bool = False,
        entry_reason: str | None = None,
        entry_regime: str | None = None,
        entry_flow: str | None = None,
    ) -> int:
        mode = (cfg.trading_mode or "PAPER").upper()
        run_id = getattr(self, "run_id", None)
        with session_factory()() as db:
            # Next number in this trade's own book (PAPER, LIVE, or this replay run).
            book = db.query(func.max(TradeLog.book_seq)).filter(TradeLog.mode == mode, self._bot_rows())
            book = book.filter(TradeLog.run_id == run_id) if run_id is not None else book.filter(TradeLog.run_id.is_(None))
            seq = int(book.scalar() or 0) + 1
            row = TradeLog(
                date=now.date().isoformat(),
                symbol=cfg.symbol,
                direction=direction,
                qty=int(qty if qty is not None else cfg.qty),
                entry_time=now.replace(tzinfo=None),
                entry_price=fill,
                ma_cross_price=cross_price,
                atr_at_entry=atr,
                sl_trigger_price=sl,
                mode=mode,
                stop_active=bool(stop_active),
                flipped=bool(flipped),
                entry_reason=entry_reason,
                entry_regime=entry_regime,
                entry_flow=entry_flow,
                bot=self.bot_id,
                run_id=run_id,
                book_seq=seq,
                strategy=json.dumps({**settings_snapshot(cfg), "qty": int(qty if qty is not None else cfg.qty)}),
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            return int(row.id)

    def _entry_flow(self, cfg: BotConfig, now: dt.datetime, exit_side: bool = False) -> str | None:
        """The executed buy / sell split and the waiting orders the stock showed when this trade opened (or, with
        `exit_side`, closed); display only. Read over the window the bot judges: at the entry the executed volume entry
        check's (else the executed volume entry's), at the exit the executed volume exit's; else the last 3 minutes."""
        try:
            sym = (cfg.symbol or "").upper()
            if exit_side:
                win = flow_exit.window(cfg) if flow_exit.on(cfg) else flow_exit.DEFAULT_WINDOW
            elif flow_exit.entry_on(cfg):
                win = flow_exit.entry_window(cfg)
            elif flow_exit.trigger_on(cfg):
                win = flow_exit.trigger_window(cfg)
            else:
                win = flow_exit.DEFAULT_WINDOW
            reads = flow_exit.entry_reads(sym, self._tapes.get(sym), now.timestamp(), win, self._exit_minutes(sym, cfg))
            return json.dumps(reads) if reads else None
        except Exception:  # noqa: BLE001 - bookkeeping only
            return None

    def _finalize_trade(
        self,
        trade_id: int,
        exit_price: float,
        reason: str,
        now: dt.datetime,
        costs: dict,
        extremes: tuple[float | None, float | None] = (None, None),
    ) -> None:
        with session_factory()() as db:
            row = db.get(TradeLog, trade_id)
            if row is None:
                return
            row.exit_time = now.replace(tzinfo=None)
            row.exit_price = exit_price
            # The entry and exit fills bound the range even when no tick was seen.
            seen = [p for p in (*extremes, row.entry_price, exit_price) if p is not None and p > 0]
            if seen:
                row.max_high = max(seen)
                row.max_low = min(seen)
            row.exit_reason = reason
            try:
                row.exit_flow = self._entry_flow(
                    _cfg_for(getattr(self, "_cfg_cache", None) or self.load_config(), row.symbol), now, exit_side=True
                )
            except Exception:  # noqa: BLE001 - bookkeeping only
                pass
            row.gross_pnl = costs["gross_pnl"]
            row.brokerage_and_taxes = costs["total_charges"]
            row.net_pnl = costs["net_pnl"]
            symbol = row.symbol
            direction = row.direction
            db.commit()
        self._trades_cache = None
        self._refresh_realized()
        # The note must not keep saying "holding" once the book is flat.
        name = (symbol or "").upper()
        if name:
            self._last_exit[name] = now  # every exit starts the re-entry wait (reentry_wait.py)
            # The stock's closed P&L today (stock_day_net.py).
            self._stock_day_gross[name] = self._stock_day_gross.get(name, 0.0) + float(costs.get("gross_pnl") or 0.0)
            self._why_event(name, "exit", now, direction, exit_price, reason or "", gross=costs.get("gross_pnl"))
        if loss_guard.counts(reason):
            # Pause after losses in a row (loss_guard.py): a loss before charges adds one, a win starts again.
            run = loss_guard.next_run(self._loss_run, costs.get("gross_pnl"))
            if run > self._loss_run:
                self._loss_run_at = now
            elif run == 0:
                self._loss_run_at = None
            self._loss_run = run

            self._signals[name] = f"{name} flat — {_ALERT_REASON.get(reason, reason or 'closed')}"
        self._alert(
            close_alert(
                direction=direction,
                symbol=symbol,
                exit_price=exit_price,
                reason=reason,
                gross=float(costs.get("gross_pnl") or 0),
                net=float(costs.get("net_pnl") or 0),
                when=now,
                day=self._day_totals(symbol),
            )
        )

    def _refresh_realized(self, mode: str | None = None) -> float:
        """Realized net = the KPI net: today's closed rows of the current book.

        A running sum drifted from the KPI: it restarted at zero after a
        reboot, mixed PAPER and LIVE closes, and counted by exit day.
        """
        if mode is None:
            cfg = self._cfg_cache
            mode = (cfg.trading_mode if cfg is not None else None) or "PAPER"
        self._realized_mode = mode.upper()
        kpis = self._kpis(self._realized_mode)
        self.realized_net = float(kpis["net"])
        self.realized_gross = float(kpis["actual_gross"])
        return self.realized_net

    def _day_open_and_change(self) -> tuple[float | None, float | None]:
        """Percent versus the previous session's last close.

        A one-bar stub whose open equals the last trade is not a flat day.
        That happens when candle history has not arrived yet.
        """
        frame = self.candles
        if frame is None or getattr(frame, "empty", True) or self.ltp <= 0:
            return None, None
        today = self._now().date()
        today_start = int(dt.datetime(today.year, today.month, today.day, tzinfo=IST).timestamp())
        ts = frame["ts"]
        if not ts.is_monotonic_increasing:
            frame = frame.sort_values("ts")
            ts = frame["ts"]
        # Binary search. Walking every bar here runs on the websocket thread
        # and was leaving the desk unable to answer for the whole scan.
        idx = int(ts.searchsorted(today_start, side="left"))
        n = len(frame)
        prev_close = float(frame["close"].iloc[idx - 1]) if idx > 0 else None
        if idx < n:
            day_open = float(frame["open"].iloc[idx])
        else:
            day_open = float(frame["open"].iloc[0]) if n else None
        baseline = prev_close if prev_close and prev_close > 0 else day_open
        if baseline is None or baseline <= 0:
            return day_open, None
        # The stub bar published before candles arrive uses the last trade as
        # its open. That is not a 0% day.
        if prev_close is None and len(frame) <= 2 and abs(baseline - self.ltp) < 0.02:
            return day_open, None
        return day_open, (self.ltp - baseline) / baseline * 100

    def _loss_breached(self, cfg: BotConfig) -> bool:
        net = self.realized_net
        view = self._focus
        ltp = self.ltp
        for symbol in list(self.positions):
            self._focus = symbol
            price = self._ltps.get(symbol) or (ltp if symbol == (view or self._position_key()) else 0.0)
            if not price:
                continue  # no price for this stock yet (right after a restart): another stock's price is not its
            self.ltp = price
            unreal = self._unrealized()
            if unreal:
                net += unreal["net"]
        self._focus = view
        self.ltp = ltp
        return net <= -abs(float(cfg.max_daily_loss))

    def _warn_upcoming(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> None:
        """Telegram before an entry or a close. The order itself waits for the cross."""
        pos = self.positions.get(symbol)
        mode = (cfg.trading_mode or "PAPER").upper()
        side, minutes, gap_pct = minutes_until_cross(frame)
        if side is None:
            self._gate_warning((symbol, "cross", "BULLISH"), None, "")
            self._gate_warning((symbol, "cross", "BEARISH"), None, "")
        else:
            other = "BEARISH" if side == "BULLISH" else "BULLISH"
            self._gate_warning((symbol, "cross", other), None, "")
            # With the SMA cross exit off a cross never closes the trade, so no heads-up.
            closes = pos is not None and cross_exits(cfg) and (
                (pos.signal_direction == "LONG" and side == "BEARISH")
                or (pos.signal_direction == "SHORT" and side == "BULLISH")
            )
            if pos is None and now.time() >= _entry_cutoff(cfg):
                # No entry can follow, so no heads-up.
                text = ""
                minutes = None
            elif pos is None:
                text = upcoming_entry_alert(
                    mode=mode,
                    symbol=symbol,
                    side=side,
                    minutes=minutes or 0,
                    gap_pct=gap_pct or 0,
                    checks=entry_checks(frame, "LONG" if side == "BULLISH" else "SHORT", cfg),
                    trades=(self.trades_today, int(cfg.max_trades_per_day)),
                )
            elif closes:
                text = upcoming_close_alert(
                    mode=mode,
                    symbol=symbol,
                    position=pos.direction,
                    side=side,
                    minutes=minutes or 0,
                    gap_pct=gap_pct or 0,
                    checks=entry_checks(frame, "LONG" if side == "BULLISH" else "SHORT", cfg),
                )
            else:
                text = ""
                minutes = None
            self._gate_warning((symbol, "cross", side), minutes, text)

        if pos is None:
            self._gate_warning((symbol, "stop"), None, "")
            self._gate_warning((symbol, "squareoff"), None, "")
            return
        atr = _latest_atr(frame) or float(pos.atr_at_entry or 0)
        ltp = float(self._ltps.get(symbol) or self.ltp or 0)
        stop_in = minutes_until_stop(pos.direction, ltp, float(pos.sl_trigger), atr) if pos.stop_active else None
        self._gate_warning(
            (symbol, "stop"),
            stop_in,
            upcoming_stop_alert(
                symbol=symbol,
                direction=pos.direction,
                minutes=stop_in or 0,
                ltp=ltp,
                stop=float(pos.sl_trigger),
            ),
        )
        if not self._market_open(now) and self.data_source != "GROWW":
            self._gate_warning((symbol, "squareoff"), None, "")
            return
        ahead = minutes_until_clock(now, cfg.square_off_time)
        self._gate_warning(
            (symbol, "squareoff"),
            ahead,
            upcoming_square_off_alert(
                symbol=symbol,
                direction=pos.direction,
                minutes=ahead or 0,
                clock=cfg.square_off_time,
            ),
        )

    def _gate_warning(self, key: tuple, minutes: float | None, message: str) -> None:
        """Send once while the event is inside 3 minutes. Arm again after it moves past 5."""
        if minutes is not None and 0 < minutes <= _WARN_MINUTES and message:
            if key in self._warned:
                return
            self._warned.add(key)
            self._alert(message, kind="signal")
            return
        if minutes is None or minutes > _WARN_CLEAR_MINUTES:
            self._warned.discard(key)

    async def _stop_for_loss(self, cfg: BotConfig) -> None:
        reason = f"max_daily_loss ₹{cfg.max_daily_loss:.0f} breached"
        if self._practice_off_session(cfg):
            await self._square_off("MAX_DAILY_LOSS")
            self.status = "STOPPED"
            self.halt_reason = ""
            self.last_signal = reason
            self._announce_down("STOPPED", reason)
            return
        await self.kill(reason)

    def _practice_off_session(self, cfg: BotConfig | None = None) -> bool:
        """Paper tape outside the cash session. It must not lock the live morning."""
        if cfg is None:
            cfg = self._cfg_cache
        mode = (cfg.trading_mode if cfg is not None else "PAPER") or "PAPER"
        return mode.upper() != "LIVE" and not self._market_open(self._now())

    def _cap_the_day(self, reason: str) -> None:
        if self._practice_off_session():
            self.status = "STOPPED"
            self.halt_reason = ""
            self.last_signal = reason
            return
        self.status = "HALTED"
        self.halt_reason = reason
        self._announce_down("HALTED", reason)

    def _order_refused(self, symbol: str, text: str) -> None:
        """Keep Groww's refusal for the screen and send it to Telegram.

        The same refusal for the same stock alerts at most once in 15
        minutes, so an exit retried every tick does not flood the chat.
        Text only: nothing here sends or changes an order.
        """
        name = (symbol or "").upper()
        text = (text or "").strip()
        if not name or not text:
            return
        now = self._now()
        self._rejects[name] = (text, now)
        last = self._reject_sent.get((name, text))
        if last is not None and (now - last) < dt.timedelta(minutes=15):
            return
        self._reject_sent[(name, text)] = now
        cfg = self._cfg_cache
        mode = ((cfg.trading_mode if cfg is not None else None) or "PAPER").upper()
        self._alert(order_refused_alert(mode=mode, symbol=name, text=text, when=now))

    def _note_broker_block(self, exc: SlCancelFailed, symbol: str = "") -> None:
        self.last_error = str(exc)
        self.last_signal = f"blocked — {exc}"
        key = symbol or self._focus
        if key:
            self._signals[key] = self.last_signal
            self._order_refused(key, str(exc))
        if _intraday_is_shut(str(exc)) and self.status != "DAY_COMPLETED":
            self.status = "DAY_COMPLETED"
            self.halt_reason = str(exc)
            self._announce_down("DAY_COMPLETED", self.halt_reason)

    def _announce_down(self, status: str, reason: str) -> None:
        # The day's normal end and a panic the person pressed are not worth a phone call.
        ring = status != "DAY_COMPLETED" and not (reason or "").startswith("Manual")
        self._alert(bot_down_alert(status, reason, self._now()), critical=True, call=ring)

    def release_manual_panic(self) -> bool:
        """A panic flattens the book. Pressing Start again may trade the same day.

        A loss-limit halt stays locked. A trade-cap halt is released only when
        the saved cap is now above the trades already taken.
        """
        if self.status != "HALTED":
            return False
        if (self.halt_reason or "") not in ("Manual PANIC SQUARE-OFF", "Manual PANIC SQUARE-OFF (all bots)"):
            return False
        self.status = "STOPPED"
        self.halt_reason = ""
        return True

    def release_trade_cap(self, new_max: int | None = None) -> bool:
        """Resume after a raised daily cap. Open positions are left alone.

        A loss-limit halt is not this reason, so it stays locked.
        """
        if self.status != "HALTED":
            return False
        if not (self.halt_reason or "").startswith("max_trades_per_day"):
            return False
        cfg = self._cfg_cache
        try:
            cfg = self.load_config()
        except Exception:  # noqa: BLE001
            pass
        cap = int(new_max if new_max is not None else (cfg.max_trades_per_day if cfg else 0))
        if self.trades_today >= cap:
            self.halt_reason = f"max_trades_per_day ({cap}) reached"
            return False
        self.status = "STOPPED"
        self.halt_reason = ""
        self.last_signal = f"Trade cap raised to {cap}. Press Start. Open positions stay open."
        return True

    def _trend_only_hit(self, cfg, why: str | None) -> str | None:
        """Only the trend reading opens trades on this stock (trend_trade.py, `tq_only`): why this signal may not."""
        name = (getattr(cfg, "symbol", "") or "").upper()
        return trend_trade.blocks(cfg, trade_sources(cfg).get(name), why)

    def _trend_read(self, symbol: str, cfg) -> dict | None:
        """The Trend quality reading (phase, trend score) of one stock on the candles the bot trades (cached per
        closed candle, from the 1-minute tape it already holds)."""
        own = stock_overrides(cfg, symbol)
        fast = int(own.get("sma_fast") or cfg.sma_fast or 9)
        slow = int(own.get("sma_slow") or cfg.sma_slow or 21)
        return stock_regime.cached(id(self), symbol, self._tapes.get(symbol), fast, slow, self._exit_minutes(symbol, cfg), self._now())

    async def _trend_entry_pass(self, symbol: str, frame: pd.DataFrame, cfg: BotConfig, now: dt.datetime) -> None:
        """Trade on the trend reading (trend_trade.py): a flat armed stock is entered on the trend's side once its trend
        score (and, ticked, its phase) agrees. Asked once per closed candle of the candles the bot trades; everything else
        goes through apply_signal (every entry check, the stop, flip, caps, cut-off, one LIVE bot per stock)."""
        symbol_cfg = _cfg_for(cfg, symbol)
        if not trend_trade.entry_on(symbol_cfg) or self.status != "RUNNING":
            return
        if not trend_trade.applies(symbol_cfg, trade_sources(symbol_cfg).get(symbol)):
            return
        if symbol in self.positions or symbol in self._pullback:
            return
        if not self._market_open(now) or now.time() < OPENING_BUFFER_END or now.time() >= _entry_cutoff(symbol_cfg):
            return
        if not self._still_armed(symbol):
            return
        slot = (int(now.timestamp()) - _TQ_ORIGIN) // (max(1, int(self._exit_minutes(symbol, symbol_cfg))) * 60)
        if self._tq_tried.get(symbol) == slot:
            return
        self._tq_tried[symbol] = slot
        side, note = trend_trade.entry_call(self._trend_read(symbol, symbol_cfg), symbol_cfg)
        if side is None:
            text = f"{symbol} Trend quality entry: {note}"
            if self._tq_note.get(symbol) != text:
                self._tq_note[symbol] = text
                self._signals[symbol] = text
            return
        enriched = enrich(frame, symbol_cfg.sma_fast, symbol_cfg.sma_slow, symbol_cfg.atr_period, getattr(symbol_cfg, "sma_medium", None))
        self._focus = symbol
        self.ltp = self._ltps.get(symbol, self.ltp)
        result = await self.apply_signal(
            "BULLISH" if side == "LONG" else "BEARISH", enriched, symbol_cfg, now, alert=False, why=trend_trade.ENTRY_REASON
        )
        if result.startswith("blocked — order PENDING"):
            self._tq_tried.pop(symbol, None)
            return
        text = f"{result} — Trend quality entry ({note})"
        self._tq_note[symbol] = text
        self._signals[symbol] = text
        self.last_signal = text

    async def _watch_trend_exit(self, cfg: BotConfig) -> None:
        """Close a trade once its trend fades (trend_trade.py): the phase turns choppy or the other way, or the trend
        score for its side falls under the level. Judged once per candle closed after the entry."""
        pos = self.position
        if pos is None or not trend_trade.exit_on(cfg) or self.status != "RUNNING" or self.ltp <= 0:
            return
        symbol = (cfg.symbol or self._focus or "").upper()
        if not trend_trade.applies(cfg, trade_sources(cfg).get(symbol)):
            return
        if (pos.mode or "PAPER").upper() == "LIVE" and pos.stop_active and not pos.sl_order_id:
            # Restored after a restart without its stop id: left to that stop (as the other exits).
            return
        now = self._now()
        span = max(1, int(self._exit_minutes(symbol, cfg))) * 60
        opened = pos.entry_time if pos.entry_time.tzinfo else pos.entry_time.replace(tzinfo=IST)
        # The newest candle boundary, counted from 09:15 IST like the bot's candles (candles.resample).
        last_closed = _TQ_ORIGIN + ((int(now.timestamp()) - _TQ_ORIGIN) // span) * span
        if last_closed <= int(opened.timestamp()):
            return  # no candle has closed since the entry yet
        key = (symbol, int(pos.trade_id))
        if self._tq_judged.get(key) == last_closed:
            return
        self._tq_judged[key] = last_closed
        hit, note = trend_trade.exit_call(self._trend_read(symbol, cfg), pos.signal_direction, cfg)
        if not hit:
            self._tq_note[symbol] = f"{symbol} in a trade: {note}"
            return
        self._signals[symbol] = f"{symbol} Trend quality exit — {note}"
        self._tq_exit_at[symbol] = (last_closed, f"closed the trade: {note}")
        await self._exit_now(cfg, self.ltp, trend_trade.EXIT_REASON)

    TQ_LOG_KEEP = 400  # trend readings kept per stock in memory (a day of 1-minute candles)

    def _record_trend(self, symbol: str, cfg: BotConfig, symbol_cfg: BotConfig | None = None) -> None:
        """Keep the trend reading of a Trend quality stock once per closed candle (trend_log.py; display only).

        Called after the trend entry / exit passes, so the decision is the one the bot just made at that candle."""
        if not symbol:
            return
        try:
            span = max(1, int(self._exit_minutes(symbol, cfg))) * 60
            now = self._now()
            closed = _TQ_ORIGIN + ((int(now.timestamp()) - _TQ_ORIGIN) // span) * span
            if self._tq_logged.get(symbol) == closed:
                return
            self._tq_logged[symbol] = closed
            scfg = symbol_cfg if symbol_cfg is not None else _cfg_for(cfg, symbol)
            if not trend_trade.applies(scfg, trade_sources(scfg).get(symbol)):
                return
            read = self._trend_read(symbol, scfg)
            slot = (int(now.timestamp()) - _TQ_ORIGIN) // span
            pos = self.positions.get(symbol)
            exit_at = self._tq_exit_at.get(symbol)
            if exit_at is not None and exit_at[0] == closed:
                decision = exit_at[1]
            elif pos is not None:
                judged = self._tq_judged.get((symbol, int(pos.trade_id))) == closed
                if judged:
                    decision = (self._tq_note.get(symbol) or "").split(": ", 1)[-1] or "held"
                    decision = f"in a {pos.direction.lower()} trade: {decision}"
                else:
                    decision = f"in a {pos.direction.lower()} trade" + (
                        "" if trend_trade.exit_on(scfg) else " (trend exit off: its own exits close it)"
                    )
            elif self._tq_tried.get(symbol) == slot:
                note = self._tq_note.get(symbol) or ""
                decision = note.replace(f"{symbol} Trend quality entry: ", "", 1)
            elif not trend_trade.entry_on(scfg):
                decision = "trend entry off"
            elif self.status != "RUNNING":
                decision = f"bot {self.status.lower()}"
            elif now.time() < OPENING_BUFFER_END or now.time() >= _entry_cutoff(scfg):
                decision = "outside entry hours"
            elif symbol in self._pullback:
                decision = "an entry order is waiting"
            else:
                decision = "not asked"
            row = trend_log.row_from(
                read, ts=closed, price=self._ltps.get(symbol), minutes=span // 60, decision=decision,
                held=pos.direction if pos is not None else None,
            )
        except Exception:  # noqa: BLE001 - display only; never break the pass
            logger.exception("trend reading for %s not kept", symbol)
            return
        rows = self._tq_log.setdefault(symbol, [])
        rows.append(row)
        if len(rows) > self.TQ_LOG_KEEP:
            del rows[: len(rows) - self.TQ_LOG_KEEP]
        if self.trend_rows is not None:
            self.trend_rows.append((symbol, row))

    def _stock_cap_hit(self, cfg) -> str | None:
        """The per-stock daily cap (max_trades_per_stock, 0 = off): why this stock takes no more entries today."""
        try:
            cap = int(getattr(cfg, "max_trades_per_stock", 0) or 0)
        except (TypeError, ValueError):
            cap = 0
        if cap <= 0:
            return None
        name = (getattr(cfg, "symbol", "") or "").upper()
        done = self._stock_trades.get(name, 0)
        if done >= cap:
            return f"{name} has had its {cap} trade(s) today (per-stock cap)"
        return None

    def _loss_pause_hit(self, cfg) -> str | None:
        """Pause after losses in a row (loss_guard.py, 0 = off): why the bot takes no new entry now."""
        if loss_guard.streak_max(cfg) <= 0:
            return None
        now = self._now()
        if loss_guard.pause_over(cfg, self._loss_run, self._loss_run_at, now):
            self._loss_run, self._loss_run_at = 0, None  # the pause has ended: the count starts again
            return None
        return loss_guard.refusal(cfg, self._loss_run, self._loss_run_at, now)

    def _reentry_wait_hit(self, cfg) -> str | None:
        """Wait N candles after an exit (reentry_wait.py, 0 = off): why this stock takes no entry yet."""
        n = reentry_wait.candles(cfg)
        if n <= 0:
            return None
        name = (getattr(cfg, "symbol", "") or "").upper()
        exit_at = self._last_exit.get(name)
        if exit_at is None:
            return None
        return reentry_wait.refusal(name, exit_at, self._now(), self._exit_minutes(name, cfg), n)

    def _count_floor(self) -> int:
        """Trades up to this id do not count today: the user reset the count."""
        cfg = self._cfg_cache
        if cfg is None or getattr(cfg, "trade_count_reset_date", None) != self._session_date:
            return 0
        return int(getattr(cfg, "trade_count_reset_id", 0) or 0)

    def reset_trade_count(self) -> int:
        """Set today's trade count back to 0. Today's trades, P&L and the loss limit stay.

        Kept on this engine's settings row, so a restart does not count the
        earlier trades again. A trade-cap halt is lifted (press Start); a
        loss-limit or panic halt stays locked.
        """
        self._roll_session(self._now())
        self.load_config()  # the research desk creates its settings row here if it is new
        with session_factory()() as db:
            top = db.query(func.max(TradeLog.id)).scalar() or 0
            row = db.get(BotConfig, self.config_id)
            if row is None:
                raise RuntimeError("BotConfig missing")
            row.trade_count_reset_id = int(top)
            row.trade_count_reset_date = self._session_date
            db.commit()
        self.load_config()
        before = self.trades_today
        self.trades_today = 0
        self._stock_trades.clear()
        if self.status == "HALTED" and (self.halt_reason or "").startswith("max_trades_per_day"):
            self.status = "STOPPED"
            self.halt_reason = ""
        self.last_signal = f"Trade count reset ({before} → 0). Press Start if the bot is stopped."
        return before

    def restore_trades_today(self) -> int:
        """A restart must not forget how many entries this session already took."""
        cfg = self._cfg_cache
        try:
            cfg = self.load_config()
        except Exception:  # noqa: BLE001
            pass
        mode = ((cfg.trading_mode if cfg is not None else None) or "PAPER").upper()
        day = self._session_date
        floor = self._count_floor()
        with session_factory()() as db:
            rows = (
                db.query(TradeLog.mode, TradeLog.exit_reason, TradeLog.symbol)
                .filter(TradeLog.date == day, TradeLog.id > floor, self._bot_rows())
                .all()
            )
            exits = (
                db.query(TradeLog.symbol, TradeLog.exit_time, TradeLog.mode, TradeLog.gross_pnl, TradeLog.exit_reason, TradeLog.id)
                .filter(TradeLog.date == day, TradeLog.exit_time.isnot(None), self._bot_rows())
                .all()
            )
        # A row Groww never held was not a trade, so it does not use the cap.
        counted = [sym for row_mode, reason, sym in rows if (row_mode or "PAPER").upper() == mode and reason != "NOT_ON_GROWW"]
        self.trades_today = len(counted)
        self._stock_trades = {}
        for sym in counted:
            key = (sym or "").upper()
            self._stock_trades[key] = self._stock_trades.get(key, 0) + 1
        # The re-entry wait (reentry_wait.py) carries on after a restart from each stock's last exit today.
        self._last_exit = {}
        # The losing run (loss_guard.py) carries on too, from today's closed trades since the count was reset.
        closed_rows = [
            (when.replace(tzinfo=IST) if when.tzinfo is None else when, gross)
            for _sym, when, row_mode, gross, why, row_id in exits
            if when is not None and (row_mode or "PAPER").upper() == mode and loss_guard.counts(why) and row_id > floor
        ]
        self._loss_run, self._loss_run_at = loss_guard.run_from_rows(cfg, closed_rows) if cfg is not None else (0, None)
        # Each stock's closed P&L today, and the stocks its day net / day loss already closed (stock_day_net.py).
        self._stock_day_gross, self._stock_day_best, self._stock_day_done = {}, {}, {}
        for sym, when, row_mode, gross, why, _row_id in exits:
            key = (sym or "").upper()
            if not key or (row_mode or "PAPER").upper() != mode:
                continue
            self._stock_day_gross[key] = self._stock_day_gross.get(key, 0.0) + float(gross or 0.0)
            if why in (stock_day_net.NET_REASON, stock_day_net.LOSS_REASON):
                self._stock_day_done[key] = f"{key} is done for today (its day {'loss' if why == stock_day_net.LOSS_REASON else 'net'} closed it)"
        for key, gross in self._stock_day_gross.items():
            self._stock_day_best[key] = max(0.0, gross)
        for sym, when, row_mode, *_rest in exits:
            key = (sym or "").upper()
            if key and when is not None and (row_mode or "PAPER").upper() == mode:
                at = when.replace(tzinfo=IST) if when.tzinfo is None else when
                if key not in self._last_exit or at > self._last_exit[key]:
                    self._last_exit[key] = at
        # A restart must not forget today's realized P&L either.
        self._refresh_realized(mode)
        return self.trades_today

    def release_paper_halt(self) -> bool:
        """Drop a practice halt so confirming live is not blocked by the simulator."""
        if self.status not in ("HALTED", "DAY_COMPLETED"):
            return False
        cfg = self._cfg_cache
        try:
            cfg = self.load_config()
        except Exception:  # noqa: BLE001
            pass
        mode = (cfg.trading_mode if cfg is not None else "PAPER") or "PAPER"
        if mode.upper() == "LIVE":
            return False
        if self.live_halt_day is not None and self.live_halt_day == self._now().date():
            # Halted while LIVE today, then switched back to PAPER: that halt is not a practice halt.
            return False
        self.status = "STOPPED"
        self.halt_reason = ""
        self.trades_today = 0
        self._stock_trades.clear()
        return True

    def _past_square_off(self, now: dt.datetime, cfg: BotConfig) -> bool:
        """True once the day's session is over for an open position.

        LIVE: from square-off time while Groww still takes orders (MIS is
        flattened by the broker after that). PAPER: from square-off time
        until the next open, weekends included, so a practice book is
        never carried overnight.
        """
        if (cfg.trading_mode or "").upper() == "LIVE":
            if not self._market_open(now) and self.data_source != "GROWW":
                return False
            return now.time() >= _parse_hhmm(cfg.square_off_time)
        if now.weekday() >= 5:
            return True
        t = now.time()
        return t >= _parse_hhmm(cfg.square_off_time) or t < dt.time(9, 15)

    async def _close_finished_paper_books(self, now: dt.datetime, cfg: BotConfig) -> None:
        """Square off practice positions at the end of their session.

        Runs even when the bot is paused or stopped. A position opened on
        an earlier day (for example, held across a restart) closes at once.
        """
        if (cfg.trading_mode or "").upper() == "LIVE" or not self.positions:
            return
        today = now.astimezone(IST).date() if now.tzinfo else now.date()
        if self._past_square_off(now, cfg):
            due = [s for s, p in self.positions.items() if p is not None and (p.mode or "PAPER").upper() != "LIVE"]
        else:
            due = [
                s
                for s, p in self.positions.items()
                if p is not None and (p.mode or "PAPER").upper() != "LIVE" and _entry_day(p) < today
            ]
        if due:
            await self._square_off("EOD_SQUARE_OFF", symbols=due)

    def _open_net(self, symbol: str) -> float | None:
        """Unrealized net of one held stock at its last price. None when flat."""
        unreal = self._open_pnl(symbol)
        return float(unreal["net"]) if unreal else None

    def _open_pnl(self, symbol: str) -> dict | None:
        """Unrealized gross, charges and net of one held stock at its last price. None when flat."""
        name = (symbol or "").upper()
        if name not in self.positions:
            return None
        view, ltp = self._focus, self.ltp
        try:
            self._focus = name
            self.ltp = float(self._ltps.get(name) or 0)
            return self._unrealized()
        finally:
            self._focus, self.ltp = view, ltp

    def _day_totals(self, exclude: str = "") -> dict:
        """Today's closed net and trade count of this book, plus the open P&L of
        every other held stock. For alert text only.
        """
        try:
            kpis = self._kpis(self._realized_mode or "PAPER")
            skip = (exclude or "").upper()
            open_net = 0.0
            held = 0
            for name in list(self.positions):
                if name == skip:
                    continue
                value = self._open_net(name)
                if value is not None:
                    open_net += value
                    held += 1
            return {"net": float(kpis["net"]), "trades": int(kpis["trades"]), "open_net": open_net, "held": held}
        except Exception:  # noqa: BLE001
            logger.exception("day totals for alert failed")
            return {}

    def _unrealized(self) -> dict | None:
        pos = self.position
        if pos is None or self.ltp <= 0:
            return None
        if pos.direction == "LONG":
            buy, sell = pos.entry_price, self.ltp
        else:
            buy, sell = self.ltp, pos.entry_price
        costs = self._charges(buy, sell, pos.qty)
        # Distance to the stop, signed so a positive number means "room left".
        # No stop, no distance.
        room = None
        room_pct = None
        if pos.stop_active:
            if pos.direction == "LONG":
                room = self.ltp - pos.sl_trigger
            else:
                room = pos.sl_trigger - self.ltp
            room_pct = (room / self.ltp * 100) if self.ltp else 0.0
        return {
            "gross": costs["gross_pnl"],
            "charges": costs["total_charges"],
            "net": costs["net_pnl"],
            "breakdown": costs,
            "room": room,
            "room_pct": room_pct,
        }

    def _regime_of(self, cfg: BotConfig, symbol: str) -> dict | None:
        """Choppy / trending read of one stock for the Stocks bar (display only, cached per closed candle)."""
        own = stock_overrides(cfg, symbol)
        fast = int(own.get("sma_fast") or cfg.sma_fast or 9)
        slow = int(own.get("sma_slow") or cfg.sma_slow or 21)
        return stock_regime.cached(id(self), symbol, self._tapes.get(symbol), fast, slow, candle_minutes(cfg, own), self._now())

    def snapshot(self) -> dict:
        # Serve the config the loop already loaded. A sqlite read on this
        # request path blocks every other page while the file is busy.
        cfg = self._cfg_cache
        if cfg is None:
            try:
                cfg = self.load_config()
            except Exception:  # noqa: BLE001
                cfg = None
        view = (cfg.symbol if cfg else self._focus or "").upper()
        view_cfg = _cfg_for(cfg, view) if cfg is not None else None
        saved_focus, saved_ltp = self._focus, self.ltp
        self._focus = view
        if view in self._ltps:
            self.ltp = self._ltps[view]
        try:
            unreal = self._unrealized()
            pos = self.position
            day_open, day_change = self._day_open_and_change()
            armed_names = trade_names(cfg) if cfg else []
            shown = list(dict.fromkeys([*armed_names, *self.positions.keys()]))
            kpis = self._kpis((cfg.trading_mode if cfg else "PAPER") or "PAPER")
            closed_by = kpis.get("by_symbol", {})
            books = []
            open_total = 0.0
            open_gross_total = 0.0
            for symbol in shown:
                book = self.positions.get(symbol)
                unreal_one = self._open_pnl(symbol)
                open_net = float(unreal_one["net"]) if unreal_one else None
                open_gross = float(unreal_one["gross"]) if unreal_one else None
                open_total += open_net or 0.0
                open_gross_total += open_gross or 0.0
                closed = closed_by.get(symbol, {"net": 0.0, "gross": 0.0, "trades": 0})
                regime = self._regime_of(cfg, symbol) if cfg is not None else None
                books.append(
                    {
                        "symbol": symbol,
                        "direction": book.direction if book else "FLAT",
                        "qty": book.qty if book else 0,
                        "entry_price": book.entry_price if book else None,
                        "sl_trigger": book.sl_trigger if book and book.stop_active else None,
                        "stop_active": book.stop_active if book else None,
                        "target": book.target if book else None,
                        "trailing": book.trailing if book else None,
                        "tsl_step": book.tsl_step if book else None,
                        # Smart stop: this stock's own room (₹ a share) and how it was found (display only).
                        "smart_room": book.smart_room if book and book.smart else None,
                        "smart_note": smart_stop.describe(book.smart_info) if book and book.smart else None,
                        "pressure_note": self._pressure_note.get(symbol) if book else None,
                        "flow_note": self._flow_note.get(symbol) if book else None,
                        "smart_resized_at": (book.smart_resized_at or None) if book and book.smart else None,
                        "smart_atr_pct": (book.smart_info or {}).get("atr_pct") if book and book.smart else None,
                        # Best price since the entry (the trail tracker; display only).
                        "best": _best_since_entry(book),
                        "flipped": bool(getattr(book, "flipped", False)) if book else None,
                        "ltp": self._ltps.get(symbol),
                        "note": _book_note(symbol, book, self._signals.get(symbol, "")),
                        # Today's P&L of this stock, whichever stock the chart shows.
                        "open_net": open_net,
                        "closed_net": closed["net"],
                        "closed_trades": closed["trades"],
                        "day_net": closed["net"] + (open_net or 0.0),
                        # The same before charges (display only; limits use the net).
                        "open_gross": open_gross,
                        "closed_gross": closed.get("gross", 0.0),
                        "day_gross": closed.get("gross", 0.0) + (open_gross or 0.0),
                        # Choppy or trending on the bot's own candle (stock_regime.py; display only).
                        "regime": regime,
                        # Groww's last refusal on this stock today, until an order fills.
                        "last_reject": self._rejects[symbol][0] if symbol in self._rejects else None,
                        "last_reject_at": self._rejects[symbol][1].strftime("%H:%M")
                        if symbol in self._rejects
                        else None,
                    }
                )
        finally:
            self._focus, self.ltp = saved_focus, saved_ltp
        return {
            "bot": self.bot_id,
            "bot_name": (getattr(cfg, "bot_name", None) if cfg else None) or f"Bot {self.bot_id}",
            "bot_status": self.status,
            "halt_reason": self.halt_reason,
            # Stocks a panic / square-off / exit could not close, or that no new order may touch, because a LIVE order's
            # state on Groww is unknown or a stop cancel is not confirmed (`close_waits`).
            "close_waits": self.close_waits(),
            "mode": (cfg.trading_mode if cfg else "PAPER"),
            "data_source": self.data_source,
            "second_ticks": tick_store.enabled(),
            "last_error": self.last_error,
            "last_signal": self.last_signal,
            "symbol": cfg.symbol if cfg else "",
            "trade_symbols": trade_names(cfg) if cfg else [],
            "books": books,
            "stop_enabled": True if view_cfg is None or view_cfg.use_stop is None else bool(view_cfg.use_stop),
            "atr_multiplier": float(view_cfg.atr_multiplier) if view_cfg else 1.5,
            "stop_type": (getattr(view_cfg, "stop_type", None) or "ATR") if view_cfg else "ATR",
            # The chart stock's own stop numbers (its overrides over the shared row).
            "stop_points": _stop_points(view_cfg),
            "flip_orders": flips_orders(view_cfg) if view_cfg is not None else False,
            "cross_exit": cross_exits(view_cfg) if view_cfg is not None else True,
            # Candle interval in minutes the chart stock trades on (candles.py).
            "candle_minutes": candle_minutes(view_cfg) if view_cfg is not None else 1,
            # The last loan the practice wallet took for this bot's entry (the screens pop it up once).
            "wallet_loan": getattr(self, "wallet_loan", None),
            # Stocks with their own strategy settings, and which fields they set.
            "stock_settings": stock_settings(cfg) if cfg else {},
            "exchange": cfg.exchange if cfg else "NSE",
            "ltp": self.ltp,
            "day_open": day_open,
            "day_change_pct": day_change,
            "sma9": self.sma9,
            "sma21": self.sma21,
            "sma_gap": self.sma_gap,
            "sma_gap_pct": self.sma_gap_pct,
            "vwap": self.vwap,
            "minute_volume": self.minute_volume,
            "avg_minute_volume": self.avg_minute_volume,
            "volume_ratio": self.volume_ratio,
            "rsi14": self.rsi14,
            "atr14": self.atr14,
            "adx14": self.adx14,
            "position": None
            if pos is None
            else {
                "direction": pos.direction,
                "flipped": pos.flipped,
                "qty": pos.qty,
                "entry_price": pos.entry_price,
                "ma_cross_price": pos.ma_cross_price,
                "atr_at_entry": pos.atr_at_entry,
                "sl_trigger": pos.sl_trigger if pos.stop_active else None,
                "sl_order_id": pos.sl_order_id,
                "entry_time": pos.entry_time.isoformat(),
                "mode": pos.mode,
                "stop_active": pos.stop_active,
                "trailing": pos.trailing,
                "target": pos.target,
                "tsl_step": pos.tsl_step,
                "tsl_points": pos.tsl_points,
                # The best price since entry the trail is measured from, so a screen can show the next step.
                "tsl_best": pos.tsl_best,
            },
            "active_sl_trigger": pos.sl_trigger if pos and pos.stop_active else None,
            "unrealized_gross_pnl": unreal["gross"] if unreal else 0.0,
            "estimated_charges": unreal["charges"] if unreal else 0.0,
            "unrealized_net_pnl": unreal["net"] if unreal else 0.0,
            # Every held stock, not only the one on the chart.
            "open_net_total": open_total,
            "open_gross_total": open_gross_total,
            # Open-profit lock (open_lock.py): where the bot's open profit stands against its lock; "" = off / flat.
            "open_lock_note": getattr(self.__dict__.get("_open_lock"), "note", ""),
            "sl_room": unreal["room"] if unreal else None,
            "sl_room_pct": unreal["room_pct"] if unreal else None,
            "charge_estimate": unreal["breakdown"] if unreal else None,
            # Same number as kpis.net, by construction.
            "realized_net_pnl": kpis["net"],
            "trades_today": self.trades_today,
            "max_trades": cfg.max_trades_per_day if cfg else 40,
            "max_daily_loss": cfg.max_daily_loss if cfg else 5000,
            "kpis": kpis,
            "connected": self.data_source != "ERROR",
            "reviews": [dict(item) for item in self.reviews],
        }

    # --- 1-minute human review (review.py) ---------------------------------

    def _load_reviews(self, cfg: BotConfig) -> None:
        """Once per engine: the recent reviews of this book, so a restart keeps them."""
        if self._reviews_loaded:
            return
        self._reviews_loaded = True
        run_id = getattr(self, "run_id", None)
        try:
            with session_factory()() as db:
                query = db.query(ReviewLog).filter(
                    ReviewLog.bot == self.bot_id, ReviewLog.mode == (cfg.trading_mode or "PAPER").upper()
                )
                query = query.filter(ReviewLog.run_id == run_id) if run_id is not None else query.filter(ReviewLog.run_id.is_(None))
                rows = query.order_by(ReviewLog.id.desc()).limit(REVIEWS_KEPT).all()
                self.reviews = [_review_dict(row) for row in reversed(rows)]
        except Exception:  # noqa: BLE001
            self.reviews = []

    def _set_review(self, item: dict, status: str, note: str) -> None:
        """Record an answer (or that none came). Saved before any order is sent."""
        at = self._now()
        item.update(status=status, note=note, action_at=at.replace(tzinfo=None).isoformat(timespec="seconds"))
        try:
            with session_factory()() as db:
                row = db.get(ReviewLog, int(item["id"]))
                if row is not None:
                    row.status, row.note, row.action_at = status, note, at.replace(tzinfo=None)
                    db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("could not save review %s", item.get("id"))

    def _expire_reviews(self, symbol: str | None = None, note: str = "trade closed before an answer") -> None:
        """A pending review whose trade has closed (or, for `symbol`, any pending one) ends unanswered."""
        for item in self.reviews:
            if item["status"] != review.PENDING:
                continue
            if symbol is not None:
                if item["symbol"] == symbol:
                    self._set_review(item, review.NO_RESPONSE, note)
                continue
            pos = self.positions.get(item["symbol"])
            if pos is None or pos.trade_id != item["trade_id"]:
                self._set_review(item, review.NO_RESPONSE, note)

    async def _review_positions(self, cfg: BotConfig, now: dt.datetime) -> None:
        """Once per newly closed candle of each held stock: raise a review if its SMAs are uncertain.

        Never closes, delays or changes anything; the strategy has already run.
        """
        for symbol, pos in list(self.positions.items()):
            episode = self._review_episode.get(symbol)
            if episode is not None and episode.get("trade_id") != pos.trade_id:
                episode = None
                self._review_episode.pop(symbol, None)
            scfg = _cfg_for(cfg, symbol)
            if not review.review_on(scfg) or per_candle(scfg):
                continue
            minutes = candle_minutes(cfg, stock_overrides(cfg, symbol))
            if minutes < 2:
                continue  # a 1-minute strategy has nothing finer to show
            frame = self._frames.get(symbol)
            if frame is None or getattr(frame, "empty", True) or len(frame) < 3:
                continue
            closed_ts = _closed_bar_ts(frame)
            if closed_ts is None or _candle_is_behind(closed_ts, now, minutes):
                continue
            if self._review_bar.get(symbol) == closed_ts:
                continue
            self._review_bar[symbol] = closed_ts
            enriched = enrich(frame, scfg.sma_fast, scfg.sma_slow, scfg.atr_period, getattr(scfg, "sma_medium", None))
            band = review.gap_band(scfg)
            hit = review.uncertain(enriched, pos.signal_direction, scfg, cross_exits(scfg))
            if episode is not None and episode.get("open"):
                # The stretch ends when the gap moves clear (gap rule alone) or the ticked conditions no longer hold.
                over = review.episode_over(review.last_gap(enriched), band) if review.gap_only(scfg) else hit is None
                if over:
                    episode["open"] = False
                    self._expire_reviews(symbol, "the SMAs cleared before an answer")
            if episode is not None and episode.get("open"):
                continue  # one review per uncertain stretch
            if hit is None:
                continue
            last = episode.get("last_at") if episode else None
            if last is not None and now - last < review.cooldown(scfg):
                continue
            # Smart check: read one or more shorter candles (1/2/3/5/10/15 min, built from
            # the 1-minute tape) and decide whether the main candle's "narrowing" really
            # looks like trouble. The combined verdict is reused in `_raise_review`, so
            # this does the work only once.
            minutes_list = review.check_minutes_list(scfg)
            evidence_by_minutes = review.check_candles_evidence(
                self._tapes.get(symbol),
                minutes_list,
                int(scfg.sma_fast),
                int(scfg.sma_slow),
                int(scfg.atr_period),
            )
            one = evidence_by_minutes.get(minutes_list[0])
            verdict = review.combined_verdict(evidence_by_minutes, pos.direction)
            mode = review.check_mode(scfg)
            if verdict is not None:
                if mode == "ONLY_IF_AGAINST" and verdict.get("label") != review.AGAINST:
                    continue  # The check candles disagree with the main one: don't fire.
                if mode == "ONLY_IF_NOT_WITH" and verdict.get("label") == review.WITH:
                    continue
            # Otherwise: not enough 1-minute tape to judge, so err on the safe side
            # and fire the review as today.
            self._review_episode[symbol] = {"trade_id": pos.trade_id, "open": True, "last_at": now}
            await self._raise_review(symbol, pos, scfg, minutes, hit, now, one=one, verdict=verdict)

    async def _raise_review(
        self,
        symbol: str,
        pos: OpenPosition,
        cfg: BotConfig,
        minutes: int,
        hit,
        now: dt.datetime,
        one: dict | None = None,
        verdict: dict | None = None,
    ) -> None:
        mode = (cfg.trading_mode or "PAPER").upper()
        band = review.gap_band(cfg)
        five = hit.as_dict()
        if one is None:
            # Caller did not read the check candle (older code paths, tests).
            minutes_list = review.check_minutes_list(cfg)
            evidence_by_minutes = review.check_candles_evidence(
                self._tapes.get(symbol), minutes_list, int(cfg.sma_fast), int(cfg.sma_slow), int(cfg.atr_period)
            )
            one = evidence_by_minutes.get(minutes_list[0])
            verdict = review.combined_verdict(evidence_by_minutes, pos.direction)
        if one is not None:
            # Saved with the evidence and shown on the card. Never read by the strategy.
            one["verdict"] = verdict
        text = review.review_text(
            symbol=symbol,
            mode=mode,
            direction=pos.direction,
            qty=int(pos.qty),
            entry=float(pos.entry_price),
            minutes=minutes,
            five=five,
            one=one,
            sma_fast=int(cfg.sma_fast),
            sma_slow=int(cfg.sma_slow),
            band=band,
        )
        default = review.default_answer(cfg)
        self._expire_reviews(symbol, "replaced by a newer review")
        if default == "EXIT":
            status, note_tail = review.AUTO_EXIT, "closed at once (default answer: Exit)"
        elif default == "REVERSE":
            status, note_tail = review.AUTO_REVERSE, "closed and reversed at once (default answer: Exit and reverse)"
        elif default == "CONTINUE":
            status, note_tail = review.AUTO_CONTINUE, "held (default answer: Continue)"
        else:
            status, note_tail = review.PENDING, "EXIT or WAIT (no answer keeps it open)"
        try:
            with session_factory()() as db:
                row = ReviewLog(
                    created_at=now.replace(tzinfo=None),
                    bot=self.bot_id,
                    mode=mode,
                    run_id=getattr(self, "run_id", None),
                    trade_id=int(pos.trade_id),
                    symbol=symbol,
                    direction=pos.direction,
                    candle_minutes=minutes,
                    five_min=json.dumps({**five, "band_pct": band, "sma_fast_len": int(cfg.sma_fast), "sma_slow_len": int(cfg.sma_slow)}),
                    one_min=json.dumps(one or {}),
                    message=text,
                    status=status,
                )
                db.add(row)
                db.commit()
                db.refresh(row)
                item = _review_dict(row)
        except Exception:  # noqa: BLE001
            logger.exception("could not save the review for %s", symbol)
            return
        item["entry_price"] = float(pos.entry_price)
        item["qty"] = int(pos.qty)
        self.reviews.append(item)
        # Keep every pending one; drop the oldest answered ones.
        while len(self.reviews) > REVIEWS_KEPT:
            old = next((i for i, r in enumerate(self.reviews) if r["status"] != review.PENDING), 0)
            self.reviews.pop(old)
        why = "; ".join(getattr(hit, "reasons", ()) or ()) or f"SMA gap {hit.gap_pct:+.3f}%"
        note = f"{symbol} review — uncertain ({why}); {note_tail}"
        self._signals[symbol] = note
        self.last_signal = note
        if default == "PROMPT":
            self._alert(text, kind="signal")
            callback = self.on_review
            if callback is not None:
                try:
                    callback(item)
                except Exception:  # noqa: BLE001
                    pass
        elif default == "EXIT":
            # Close only this trade; the stop and the other exits never change.
            try:
                await self.close_symbol(symbol, reason=review.AUTO_EXIT, trade_id=int(pos.trade_id))
            except Exception:  # noqa: BLE001
                logger.exception("auto-exit from the 1-minute review failed for %s", symbol)
        elif default == "REVERSE":
            await self._review_reverse(symbol, pos)

    async def _review_reverse(self, symbol: str, pos: OpenPosition) -> None:
        """Default answer "Exit and reverse": the Reverse button's path for this trade (every check of the new side
        applies). Refused before the close (cut-off, square-off, Trade list, market closed): closed like Exit."""
        try:
            text = await self.reverse_position(
                symbol, close_reason=review.AUTO_REVERSE, why=review.AUTO_REVERSE, trade_id=int(pos.trade_id)
            )
            self._signals[symbol] = f"{symbol} review — {text}"
            return
        except ForceRefused as exc:
            still = self.positions.get(symbol)
            if still is None or still.trade_id != pos.trade_id:
                self._signals[symbol] = f"{symbol} review — closed; the reverse was refused: {exc}"
                return
            reason = str(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("auto-reverse from the 1-minute review failed for %s", symbol)
            reason = str(exc)
            still = self.positions.get(symbol)
            if still is None or still.trade_id != pos.trade_id:
                return
        try:
            await self.close_symbol(symbol, reason=review.AUTO_EXIT, trade_id=int(pos.trade_id))
            self._signals[symbol] = f"{symbol} review — closed (no reverse: {reason})"
        except Exception:  # noqa: BLE001
            logger.exception("auto-exit after a refused reverse failed for %s", symbol)

    @_own_view()
    async def answer_review(self, review_id: int, action: str) -> dict:
        """EXIT or WAIT on a review. Only EXIT ever sends an order, and only for the reviewed trade."""
        action = (action or "").upper()
        if action not in ("EXIT", "WAIT"):
            raise ForceRefused("Answer EXIT or WAIT")
        async with self._review_lock:
            item = next((r for r in self.reviews if r["id"] == int(review_id)), None)
            if item is None:
                raise ForceRefused("That review is not on this desk")
            if item["status"] != review.PENDING:
                return {**item, "result": "Already answered — nothing sent"}
            symbol, trade_id = item["symbol"], item["trade_id"]
            pos = self.positions.get(symbol)
            if pos is None or pos.trade_id != trade_id:
                self._set_review(item, review.ALREADY_CLOSED, f"{action} after the trade had closed")
                return {**item, "result": f"{symbol}: that trade had already closed — nothing sent"}
            if action == "WAIT":
                self._set_review(item, review.WAIT, "kept open")
                text = f"{symbol} kept open — the strategy carries on"
                self._signals[symbol] = text
                return {**item, "result": text}
            # Marked first, so a second tap or another screen cannot send a second exit.
            self._set_review(item, review.EXIT, "exit sent")
            try:
                result = await self.close_symbol(symbol, reason=review.EXIT, trade_id=trade_id)
            except ForceRefused as exc:
                if "already closed" in str(exc) or "no open position" in str(exc):
                    self._set_review(item, review.ALREADY_CLOSED, "EXIT after the trade had closed")
                    return {**item, "result": f"{symbol}: that trade had already closed — nothing sent"}
                # Nothing closed: the review can be answered again.
                self._set_review(item, review.PENDING, f"exit refused: {exc}")
                raise
            if result.endswith("already flat"):
                self._set_review(item, review.ALREADY_CLOSED, "the stop closed it first")
            return {**item, "result": result}

    def _marker_book(self, cfg: BotConfig | None):
        """Chart markers come from this engine's own book only.

        Practice, real and replay trades share one table. Without this, every
        replay of the same day drew its entries again on the chart.
        """
        mode = ((cfg.trading_mode if cfg else None) or "PAPER").upper()
        if mode == "PAPER":
            return or_(TradeLog.mode == "PAPER", TradeLog.mode.is_(None))
        return TradeLog.mode == mode

    def _chart_parts(self, frame: pd.DataFrame, cfg, symbol: str = "", with_blocks: bool = True) -> tuple[list[dict], list[dict]]:
        """Closed candle rows and refused crosses, reused until a candle closes.

        Both depend only on closed candles (and the filter settings), so the
        page's polls between two closes reuse one computation. Re-scanning
        every cross on every poll held the server for seconds during a
        replay, and /api/state timed out behind it.
        """
        closed = frame.iloc[-2]
        key = (
            len(frame),
            int(frame["ts"].iloc[0]),
            int(closed["ts"]),
            float(closed["close"]),
            float(closed.get("volume", 0) or 0),
            tuple(getattr(cfg, name, None) for name in _FILTER_KEYS) if cfg is not None else None,
        )
        # One entry per stock: a second tab on another stock keeps its own.
        caches = getattr(self, "_chart_cache", None)
        if not isinstance(caches, dict):
            caches = self._chart_cache = {}
        cached = caches.get(symbol)
        if cached is not None and cached[0] == key:
            return cached[1], cached[2]
        ema = ema_filter.lengths(cfg) if cfg is not None and (ema_filter.entry_on(cfg) or ema_filter.exit_on(cfg)) else None
        st = supertrend.settings(cfg) if cfg is not None and (supertrend.entry_on(cfg) or supertrend.exit_on(cfg)) else None
        rows = candle_rows(frame, ema, st)[:-1]
        # Refused crosses belong to the bot's own candle; another chart size shows none.
        blocks = filter_blocks(frame, cfg) if with_blocks else []
        if symbol not in caches and len(caches) >= 12:
            caches.pop(next(iter(caches)))
        caches[symbol] = (key, rows, blocks)
        return rows, blocks

    def _other_frame(self, symbol: str, frame: pd.DataFrame, cfg) -> pd.DataFrame:
        """Another stock's enriched candles for its own chart tab, redone only when its tape moves."""
        key = (len(frame), int(frame["ts"].iloc[-1]), float(frame["close"].iloc[-1]), int(cfg.sma_fast), int(cfg.sma_slow), int(cfg.atr_period))
        caches = getattr(self, "_other_frames", None)
        if caches is None:
            caches = self._other_frames = {}
        hit = caches.get(symbol)
        if hit is not None and hit[0] == key:
            return hit[1]
        enriched = enrich(frame, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        if symbol not in caches and len(caches) >= 12:
            caches.pop(next(iter(caches)))
        caches[symbol] = (key, enriched)
        return enriched

    def _interval_frame(self, symbol: str, tape: pd.DataFrame, minutes: int, cfg) -> pd.DataFrame:
        """The stock's 1-minute tape grouped into `minutes` candles and enriched, for the chart only.

        Redone only when a candle closes (the forming row is refreshed from the tape in between),
        like `_view_frame`. The bot never reads it.
        """
        bars = resample(tape, minutes)
        if bars is None or len(bars) < 2:
            return bars
        closed = bars.iloc[-2]
        key = (len(bars), int(bars["ts"].iloc[0]), int(closed["ts"]), float(closed["close"]), int(cfg.sma_fast), int(cfg.sma_slow), int(cfg.atr_period))
        caches = getattr(self, "_interval_frames", None)
        if caches is None:
            caches = self._interval_frames = {}
        hit = caches.get((symbol, minutes))
        if hit is not None and hit[0] == key:
            out = hit[1].copy()
            cols = [c for c in ("open", "high", "low", "close", "volume") if c in bars.columns and c in out.columns]
            out.iloc[-1, [out.columns.get_loc(c) for c in cols]] = bars[cols].iloc[-1].to_numpy()
            return out
        enriched = enrich(bars, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
        if (symbol, minutes) not in caches and len(caches) >= 12:
            caches.pop(next(iter(caches)))
        caches[(symbol, minutes)] = (key, enriched)
        return enriched

    def chart_payload(self, limit: int = 240, symbol: str | None = None, interval: int | None = None) -> dict:
        """The chart's candles, markers and levels.

        `symbol` draws another watched stock without moving the chart focus
        (a second browser tab on one stock of a replay). An unknown stock gives
        an empty chart.

        `interval` (minutes, one of CHART_INTERVALS) draws the stock's 1-minute
        tape in candles of that size instead of the bot's own candle: finer
        than the bot trades on (1 or 3 minutes for a 5-minute bot), or a size
        the bot's candle does not divide into. Display only: the bot's signals,
        stops and refused crosses stay on its own candle, so none are drawn.
        """
        frame = self.candles
        markers = []
        cfg = self._cfg_cache
        if cfg is None:
            try:
                cfg = self.load_config()
            except Exception:  # noqa: BLE001
                cfg = None
        focus = ((cfg.symbol if cfg else None) or self._focus or "").upper()
        other = (symbol or "").upper().strip()
        if other == focus:
            other = ""
        if other:
            raw = self._frames.get(other)
            frame = pd.DataFrame() if raw is None else raw
        if cfg is not None:
            # The chart's stock is judged with its own settings.
            cfg = settings_for(cfg, other or (cfg.symbol or "").upper())
            if other and frame is not None and not frame.empty:
                frame = self._other_frame(other, frame, cfg)
        candles: list[dict] = []
        all_blocks: list[dict] = []
        shown_symbol = other or focus
        native = candle_minutes(cfg, stock_overrides(cfg, shown_symbol)) if cfg else 1
        alt = 0
        if cfg is not None and interval in CHART_INTERVALS and interval != native:
            tape = self._tapes.get(shown_symbol)
            if tape is not None and not getattr(tape, "empty", True):
                frame = self._interval_frame(shown_symbol, tape, int(interval), cfg)
                alt = int(interval)
        if frame is not None and not frame.empty:
            if len(frame) >= 2:
                # VWAP and RSI need the whole session, so compute before trimming.
                closed_rows, all_blocks = self._chart_parts(
                    frame, cfg, f"{shown_symbol}@{alt}" if alt else shown_symbol, with_blocks=not alt
                )
                candles = [*closed_rows, _forming_row(frame.iloc[-1])][-limit:]
                candles = _from_formed_sma(candles)
            else:
                candles = [_forming_row(frame.iloc[-1])]
        first_shown = candles[0]["time"] if candles else None
        blocked = [mark for mark in all_blocks if first_shown is not None and mark["time"] >= first_shown]
        view = other or (cfg.symbol if cfg else self._focus or "").upper()
        with session_factory()() as db:
            query = db.query(TradeLog).filter(self._marker_book(cfg), self._bot_rows())
            if view:
                query = query.filter(func.upper(TradeLog.symbol) == view)
            rows = (
                query
                .order_by(TradeLog.id.desc())
                .limit(40)
                .all()
            )
        for row in reversed(rows):
            if view and (row.symbol or "").upper() != view:
                continue
            net = row.net_pnl if row.net_pnl is not None else row.gross_pnl
            ref = trade_ref(row.mode, row.run_id, row.book_seq, row.id, getattr(row, "bot", None))
            if row.entry_time is not None:
                markers.append(
                    {
                        "time": _epoch_ist(row.entry_time),
                        "direction": row.direction,
                        "price": row.entry_price,
                        "kind": "ENTRY",
                        "net_pnl": net,
                        "gross_pnl": row.gross_pnl,
                        "qty": row.qty,
                        "charges": getattr(row, "brokerage_and_taxes", None),
                        "entry_reason": getattr(row, "entry_reason", None),
                        "flipped": bool(getattr(row, "flipped", False)),
                        "trade_ref": ref,
                        "open": row.exit_time is None,
                    }
                )
            if row.exit_time is not None and row.exit_price is not None:
                markers.append(
                    {
                        "time": _epoch_ist(row.exit_time),
                        "direction": row.direction,
                        "price": row.exit_price,
                        "kind": "EXIT",
                        "net_pnl": net,
                        "gross_pnl": row.gross_pnl,
                        "qty": row.qty,
                        "charges": getattr(row, "brokerage_and_taxes", None),
                        "entry_reason": getattr(row, "entry_reason", None),
                        "flipped": bool(getattr(row, "flipped", False)),
                        "reason": row.exit_reason,
                        "trade_ref": ref,
                        "open": False,
                    }
                )
        pos = self.positions.get(other) if other else self.position
        return {
            "symbol": view,
            "candles": candles,
            "markers": markers,
            "entry_price": pos.entry_price if pos else None,
            "sl_trigger": pos.sl_trigger if pos and pos.stop_active else None,
            "target": pos.target if pos else None,
            "trailing": bool(pos.trailing) if pos else False,
            "tsl_step": pos.tsl_step if pos else None,
            "atr_multiplier": float(cfg.atr_multiplier) if cfg else 1.5,
            "blocked": blocked,
            "filters": chart_filters(cfg),
            # Minutes per candle sent (candles.py); the chart only merges up from it.
            "candle_minutes": alt or (candle_minutes(cfg, stock_overrides(cfg, view)) if cfg else 1),
            # Classic daily pivots from the previous session (pivots.py), drawn as lines; display only.
            "pivots": self._pivots(view, self._now().date()) if view else None,
            "pivot_target": pivots.target_mode(cfg) if cfg is not None else "OFF",
            # Buyers' share of the waiting orders from the Most active scans (pressure_exit.series); display only.
            "pressure": self._pressure_points(view, candles),
            # Executed buy / sell volume per 1-minute candle, estimated (trade_flow.py); display only.
            "flow": self._flow_points(view, candles),
            # What the executed volume entry decided at each window end (display only; the chart's why line).
            "flow_decisions": self._flow_decisions(view, candles),
            # What the simple order-flow check read at each candle (order_gate.py; display only, the chart's why line).
            "gate_notes": self._gate_notes(view, candles),
            # The trend reading at each candle close and what the bot did (trend_log.py; display only, the why line).
            "trend_reads": self._trend_reads(view, candles),
            # The bot's own note on each closed candle (candle_why.py): the chart's hover line reads these first.
            "candle_notes": self._candle_notes(view, candles),
        }

    def _candle_notes(self, symbol: str, candles: list[dict]) -> list[dict]:
        if not symbol or not candles:
            return []
        start = float(candles[0]["time"])
        # plain(): notes kept before the fix may still hold numpy values (a 500 for the whole chart).
        return candle_why.plain([d for d in self._why_log.get(symbol, []) if d.get("end", 0) > start])

    def _trend_reads(self, symbol: str, candles: list[dict]) -> list[dict]:
        if not symbol or not candles:
            return []
        start = float(candles[0]["time"])
        return [d for d in self._tq_log.get(symbol, []) if d.get("ts", 0) > start]

    def _gate_notes(self, symbol: str, candles: list[dict]) -> list[dict]:
        if not symbol or not candles:
            return []
        start = float(candles[0]["time"])
        return [d for d in self._og_log.get(symbol, []) if d.get("end", 0) > start]

    def _flow_decisions(self, symbol: str, candles: list[dict]) -> list[dict]:
        if not symbol or not candles:
            return []
        start = float(candles[0]["time"])
        return [d for d in self._ft_log.get(symbol, []) if d.get("end", 0) > start]

    def _flow_points(self, symbol: str, candles: list[dict]) -> list[dict]:
        """Estimated shares bought / sold at market per minute over the candles on screen, up to the engine's clock."""
        if not symbol or not candles:
            return []
        try:
            return trade_flow.minutes(symbol, self._tapes.get(symbol), float(candles[0]["time"]), self._now().timestamp())
        except Exception:  # noqa: BLE001
            return []

    def _pressure_points(self, symbol: str, candles: list[dict]) -> list[dict]:
        """The stock's buyers % over the candles on screen, up to the engine's clock (a replay sees no later read)."""
        if not symbol or not candles:
            return []
        try:
            return pressure_exit.series(symbol, float(candles[0]["time"]), self._now().timestamp())
        except Exception:  # noqa: BLE001
            return []

    def _kpis(self, mode: str = "PAPER") -> dict:
        day = self._session_date
        book = (mode or "PAPER").upper()
        # A replay counts only its own run, not earlier replays of that date. Both filters go into the query: on a
        # backtest server with tens of thousands of replayed trades, loading every row of the date (earlier runs of
        # the same day included) and dropping them afterwards froze the event loop ~6 s on every replayed minute.
        floor_id = int(getattr(self, "_min_trade_id", 0) or 0)
        wanted = [TradeLog.date == day, TradeLog.exit_price.isnot(None), self._bot_rows()]
        if floor_id:
            wanted.append(TradeLog.id > floor_id)
        if book == "PAPER":
            wanted.append(or_(TradeLog.mode.is_(None), func.upper(TradeLog.mode) == "PAPER"))
        else:
            wanted.append(func.upper(TradeLog.mode) == book)
        with session_factory()() as db:
            rows = db.query(TradeLog).filter(*wanted).all()
        rows = [row for row in rows if (row.mode or "PAPER").upper() == book]
        if floor_id:
            rows = [row for row in rows if int(row.id) > floor_id]
        theoretical = 0.0
        actual = 0.0
        charges = 0.0
        net = 0.0
        wins = 0
        gross_wins = 0
        gross_profit = 0.0  # winning trades added up, before charges
        gross_loss = 0.0    # losing trades added up, before charges (negative)
        by_symbol: dict[str, dict] = {}
        breakdown = {
            "brokerage": 0.0,
            "stt": 0.0,
            "exchange_charge": 0.0,
            "sebi_fee": 0.0,
            "stamp_duty": 0.0,
            "gst": 0.0,
        }
        for row in rows:
            sign_exit = float(row.exit_price or 0)
            if row.direction == "LONG":
                theoretical += (sign_exit - float(row.ma_cross_price)) * row.qty
            else:
                theoretical += (float(row.ma_cross_price) - sign_exit) * row.qty
            actual += float(row.gross_pnl or 0)
            charges += float(row.brokerage_and_taxes or 0)
            net += float(row.net_pnl or 0)
            if (row.net_pnl or 0) > 0:
                wins += 1
            if (row.gross_pnl or 0) > 0:
                gross_wins += 1
                gross_profit += float(row.gross_pnl)
            elif (row.gross_pnl or 0) < 0:
                gross_loss += float(row.gross_pnl)
            per = by_symbol.setdefault((row.symbol or "").upper(), {"net": 0.0, "gross": 0.0, "trades": 0})
            per["net"] += float(row.net_pnl or 0)
            per["gross"] += float(row.gross_pnl or 0)
            per["trades"] += 1
            buy, sell = legs_for(row.direction, row.entry_price, sign_exit)
            part = self._charges(buy, sell, row.qty)
            for key in breakdown:
                breakdown[key] += part[key]
        n = len(rows)
        return {
            "theoretical_gross": theoretical,
            "actual_gross": actual,
            "total_charges": charges,
            "charge_breakdown": breakdown,
            "net": net,
            "win_rate": (wins / n * 100) if n else 0.0,
            "trades": n,
            "wins": wins,
            # Wins counted before charges, for screens that show P&L before charges.
            "gross_wins": gross_wins,
            # The day's winning and losing trades added up, before charges (display only).
            "gross_profit": gross_profit,
            "gross_loss": gross_loss,
            "by_symbol": by_symbol,
        }

    def book(self, mode: str | None, limit: int = BOOK_LIMIT, bot: int | None = None, run_id: int | None = None) -> dict:
        """One book's newest trades (all books when mode is None), up to `limit`.

        `total` is how many the book holds, so the page can say when it shows
        only the newest part of it. `run_id` keeps one backtest run's trades.
        """
        limit = max(1, min(int(limit), BOOK_LIMIT))
        table = TradeLog.__table__
        where = _mode_filter(mode) if mode is not None else true()
        if bot is not None:
            where = and_(where, bot_rows(bot))
        if run_id is not None:
            where = and_(where, table.c.run_id == int(run_id))
        with session_factory()() as db:
            total = db.execute(select(func.count()).select_from(table).where(where)).scalar_one()
            # Plain rows, not ORM objects: about 3x faster for thousands of trades.
            rows = db.execute(select(table).where(where).order_by(table.c.id.desc()).limit(limit)).all()
        parsed: dict[str, dict | None] = {}
        return {"total": total, "rows": [_trade_dict(r, parsed) for r in rows]}

    def book_counts(self, bot: int | None = None) -> dict[str, int]:
        """How many trades each book holds; with `bot`, that bot's PAPER and LIVE books."""
        with session_factory()() as db:
            out = {}
            for mode in BOOKS:
                query = db.query(TradeLog).filter(_mode_filter(mode))
                if bot is not None and mode in ("PAPER", "LIVE"):
                    query = query.filter(bot_rows(bot))
                out[mode] = query.count()
            return out

    def trades(self) -> list[dict]:
        now = time.monotonic()
        cached = getattr(self, "_trades_cache", None)
        if cached is not None and now - cached[0] < 8:
            return self.with_open_extremes(cached[1])
        with session_factory()() as db:
            rows = db.query(TradeLog).order_by(TradeLog.id.desc()).limit(200).all()
        payload = [_trade_dict(r) for r in rows]
        self._trades_cache = (now, payload)
        return self.with_open_extremes(payload)

    def with_open_extremes(self, rows: list[dict]) -> list[dict]:
        """Open trades show the high and low so far; they are saved at the close."""
        live = {pos.trade_id: pos for pos in self.positions.values()}
        if not live:
            return rows
        out = []
        for row in rows:
            pos = live.get(row.get("id")) if row.get("exit_price") is None else None
            if pos is not None and pos.high is not None:
                row = {**row, "max_high": pos.high, "max_low": pos.low}
            out.append(row)
        return out


_WARN_MINUTES = 3
_WARN_CLEAR_MINUTES = 5

_ALERT_REASON = {
    "TIME_STOP": "time stop (the trade went nowhere)",
    "SETUP_FAILED": "setup failed (closed back beyond the signal candle / middle SMA)",
    "PEAK_GUARD": "peak guard (kept most of the profit after a sign of a peak)",
    "MA_CROSS": "MA cross",
    "MA_APPROACH": "sold before the MA cross",
    "ATR_SL_HIT": "ATR stop",
    "GAP_SL_HIT": "moving stop (SMA gap)",
    "TSL_HIT": "trailing stop",
    "ST_SL_HIT": "Supertrend stop",
    target_net.STOP_REASON: "profit safety net (the stop it moved to the kept profit)",
    "PLAN_SL_HIT": "stop plan stop (breakeven / Supertrend)",
    "PLAN_STOP": "stop plan level reached",
    "STOP_LOST": "Groww dropped the stop, closed at the market",
    "SOLD_ON_GROWW": "closed on Groww outside the bot",
    "TARGET_HIT": "target hit",
    "BB_TARGET": "Bollinger band target",
    "BB_MIDDLE": "Bollinger middle band",
    "COUNTER_CANDLES": "candles turned against the trade",
    "EMA_CROSS": "EMA cross against the trade",
    "MACD_CROSS": "MACD cross against the trade",
    "MACD_SHRINK": "MACD histogram against the trade",
    pattern_check.REASON: "candle pattern against the trade",
    indicator_lib.REASON: "a chart indicator turned against the trade",
    triple_exit.REASON: "fast SMA crossed the medium SMA against the trade",
    own_exit.REASON: "pullback beyond this stock's usual",
    "MANUAL_REVERSE": "reversed by hand",
    "CVD_DIVERGENCE": "price / cumulative delta divergence",
    "SUPERTREND": "Supertrend turned against the trade",
    "VWAP_SL_HIT": "VWAP stop hit",
    "SMA9_BEND": "SMA 9 bent",
    "SMA9_TURN": "SMA 9 turned against the trade",
    "SMA9_VTURN": "SMA 9 V-turn",
    "SMA9_DECEL": "SMA 9 decelerating",
    "GAP_FADE": "SMA gap faded",
    "CANDLE_END": "end of the pattern candle",
    "COLOUR_TURN": "candle turned the other colour",
    "PIVOT_TARGET": "pivot target (R1 / S1)",
    day_target.EXIT_REASON: "day high / low target",
    fibonacci.EXIT_REASON: "Fibonacci extension target",
    target_net.EXIT_REASON: "profit safety net",
    trade_loss.EXIT_REASON: "loss limit per trade",
    stock_day_net.NET_REASON: "the stock's day net (profit kept, done for today)",
    stock_day_net.LOSS_REASON: "the stock's day loss (done for today)",
    "REPLAY_STOPPED": "replay stopped",
    "EOD_SQUARE_OFF": "square-off",
    "KILL_SWITCH": "panic square-off",
    "NOT_ON_GROWW": "not on Groww — no order sent",
    "SL_REJECTED": "stop refused — closed at once",
    "MANUAL_CLOSE": "closed from the screen",
    "USER_REVIEW_EXIT": "EXIT on the 1-minute review",
    "AUTO_REVIEW_EXIT": "the 1-minute review's default answer was Exit",
}


REVIEWS_KEPT = 10

#: Candle sizes (minutes) the chart can draw from the 1-minute tape (`chart_payload(interval=)`).
CHART_INTERVALS = (1, 2, 3, 5, 10, 15, 30, 60, 240)


def _stop_points(cfg) -> dict | None:
    """Stop, trail and target of one stock's settings, for the screens.

    Reports both the ₹ (points) numbers and the % numbers, so the frontend
    can show whichever matches `tsl_mode`.
    """
    if cfg is None:
        return None
    import tsl as _tsl

    sl_pct, step_pct, target_pct = _tsl.tsl_pcts(cfg)
    sl_atr, step_atr, target_atr = _tsl.tsl_atrs(cfg)
    return {
        "tsl_mode": _tsl.tsl_mode(cfg),
        "tsl_sl_points": float(getattr(cfg, "tsl_sl_points", 20.0) or 20.0),
        "tsl_trail_points": float(getattr(cfg, "tsl_trail_points", 10.0) or 10.0),
        "tsl_target_points": float(getattr(cfg, "tsl_target_points", 0.0) or 0.0),
        "tsl_sl_pct": sl_pct,
        "tsl_trail_pct": step_pct,
        "tsl_target_pct": target_pct,
        "tsl_sl_atr": sl_atr,
        "tsl_trail_atr": step_atr,
        "tsl_target_atr": target_atr,
        "gap_sl_mult": float(getattr(cfg, "gap_sl_mult", 1.0) or 1.0),
        "gap_tp_mult": float(getattr(cfg, "gap_tp_mult", 2.0) or 2.0),
        "vwap_stop_atr": vwap_stop.buffer(cfg),
        "atr_target_mult": atr_target.mult(cfg),
        "smart": smart_stop.settings(cfg),
    }


def _review_dict(row: ReviewLog) -> dict:
    def load(text: str | None) -> dict:
        try:
            data = json.loads(text) if text else {}
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    return {
        "id": int(row.id),
        "created_at": row.created_at.isoformat(timespec="seconds") if row.created_at else None,
        "bot": row.bot,
        "mode": row.mode,
        "run_id": row.run_id,
        "trade_id": int(row.trade_id),
        "symbol": row.symbol,
        "direction": row.direction,
        "candle_minutes": row.candle_minutes,
        "five_min": load(row.five_min),
        "one_min": load(row.one_min),
        "message": row.message,
        "status": row.status,
        "action_at": row.action_at.isoformat(timespec="seconds") if row.action_at else None,
        "note": row.note or "",
    }


def shutdown_alert(engines: list, when: dt.datetime) -> str:
    """One message for the whole app stopping: every bot's status, and which need a restart."""
    lines = ["PalTra app is stopping (deploy or restart)."]
    restart = []
    for eng in engines:
        cfg = getattr(eng, "_cfg_cache", None)
        name = (getattr(cfg, "bot_name", None) if cfg is not None else None) or f"Bot {getattr(eng, 'bot_id', 1)}"
        held = len(getattr(eng, "positions", {}) or {})
        lines.append(f"{name}: {eng.status}" + (f", {held} open position(s)" if held else ""))
        if eng.status in ("RUNNING", "PAUSED") or held:
            restart.append(name)
    if restart:
        lines.append(f"Press Start bot on {', '.join(restart)} after the app comes back.")
    lines.append(f"{when.strftime('%d %b %H:%M:%S')} IST")
    return "\n".join(lines)


async def announce_process_stop(engines: list) -> None:
    """Tell the owner before the process exits, at any hour. A deploy must not stop a bot silently."""
    if not engines:
        return
    message = shutdown_alert(engines, _ist_now())
    try:
        from app.services.alert_notifier import alert_notifier

        # In market hours it always messages and rings; after hours each follows its switch.
        await asyncio.wait_for(alert_notifier.announce_shutdown(message), timeout=8)
    except Exception:  # noqa: BLE001
        return


def bot_down_alert(status: str, reason: str, when: dt.datetime) -> str:
    clock = when.strftime("%d %b %H:%M:%S")
    why = (reason or "no reason recorded").strip()
    return f"PalTra bot {status}\n{why}\n{clock} IST"


def fill_alert(
    *,
    mode: str,
    direction: str,
    symbol: str,
    qty: int,
    fill: float,
    stop: float | None,
    when: dt.datetime,
    day: dict | None = None,
) -> str:
    """WhatsApp text for a fill. No account numbers or order ids."""
    clock = when.strftime("%d %b %H:%M:%S")
    stop_text = f"Stop {stop:,.2f}" if stop is not None else "Stop OFF — no stop order"
    return (
        f"PalTra Order placed\n"
        f"{mode} {direction} {symbol}\n"
        f"Filled {qty} @ {fill:,.2f}\n"
        f"{stop_text}\n"
        f"{_day_text(day)}"
        f"{clock} IST"
    )


def _day_text(day: dict | None) -> str:
    """Today's running total for an alert, or nothing when it is unknown."""
    if not day:
        return ""
    trades = int(day.get("trades") or 0)
    text = f"Today net {float(day.get('net') or 0):+,.2f} ({trades} closed trade{'' if trades == 1 else 's'})"
    held = int(day.get("held") or 0)
    if held:
        open_net = float(day.get("open_net") or 0)
        total = float(day.get("net") or 0) + open_net
        text += f"\nOpen {held} other stock{'' if held == 1 else 's'} {open_net:+,.2f} · total {total:+,.2f}"
    return text + "\n"


def close_alert(
    *,
    direction: str,
    symbol: str,
    exit_price: float,
    reason: str,
    gross: float,
    net: float,
    when: dt.datetime,
    day: dict | None = None,
) -> str:
    clock = when.strftime("%d %b %H:%M:%S")
    why = _ALERT_REASON.get(reason, reason or "closed")
    return (
        f"PalTra closed {direction} {symbol}\n"
        f"Exit {exit_price:,.2f} · {why}\n"
        f"This trade P&L {gross:+,.2f}  net {net:+,.2f}\n"
        f"{_day_text(day)}"
        f"{clock} IST"
    )


def order_refused_alert(*, mode: str, symbol: str, text: str, when: dt.datetime) -> str:
    """An order Groww (or the pre-checks before Groww) refused, in its own words."""
    clock = when.strftime("%d %b %H:%M:%S")
    return f"PalTra order refused\n{mode} {symbol}\n{text}\n{clock} IST"


def refused_alert(
    *,
    mode: str,
    symbol: str,
    signal: str,
    reason: str,
    closed: bool,
    checks: list[str],
    price: float | None,
    when: dt.datetime,
) -> str:
    """A cross the bot saw but did not order on, and why."""
    clock = when.strftime("%d %b %H:%M:%S")
    order = "BUY" if signal == "BULLISH" else "SELL"
    head = f"{symbol} closed on the {signal} cross, no reverse {order}" if closed else f"{symbol} {signal} cross — no {order} placed"
    at = f" at {price:,.2f}" if price else ""
    lines = [f"PalTra no order", head + at, f"Why: {reason}"]
    if checks:
        lines.append("Checks on the cross candle:")
        lines.extend(checks)
    lines.append(f"{mode} · {clock} IST")
    return "\n".join(lines)


def minutes_until_cross(frame: pd.DataFrame, lookback: int = 3) -> tuple[str | None, float | None, float | None]:
    """How soon SMA 9 will cross SMA 21 if the last closed bars keep their pace.

    The gap on each candle is a percent of that candle's SMA 21, so a ₹120
    stock and a ₹1,160 stock share one scale. The forming bar is ignored.
    Returns ("BULLISH" or "BEARISH", minutes, gap percent), or (None, None, None)
    when the averages are moving apart or are not ready.
    """
    if frame is None or len(frame) < lookback + 1:
        return None, None, None
    closed = frame.iloc[-(lookback + 1) : -1]
    gaps: list[float] = []
    for _, row in closed.iterrows():
        gap = sma_gap_pct(row.get("sma_9"), row.get("sma_21"))
        if gap is None:
            return None, None, None
        gaps.append(gap)
    if len(gaps) < 2:
        return None, None, None
    gap = gaps[-1]
    slope = (gaps[-1] - gaps[0]) / (len(gaps) - 1)
    if gap < 0 and slope > 0:
        return "BULLISH", abs(gap) / slope, gap
    if gap > 0 and slope < 0:
        return "BEARISH", gap / abs(slope), gap
    return None, None, None


def minutes_until_stop(direction: str, ltp: float, stop: float, atr: float) -> float | None:
    """Minutes to the stop if price walks toward it at about one ATR per minute."""
    if atr is None or atr <= 0 or ltp <= 0:
        return None
    if direction == "LONG":
        room = ltp - stop
    elif direction == "SHORT":
        room = stop - ltp
    else:
        return None
    if room <= 0:
        return None
    return room / atr


def minutes_until_clock(now: dt.datetime, hhmm: str) -> float | None:
    target = _parse_hhmm(hhmm)
    due = now.replace(hour=target.hour, minute=target.minute, second=0, microsecond=0)
    minutes = (due - now).total_seconds() / 60
    if minutes <= 0:
        return None
    return minutes


def _about(minutes: float) -> int:
    return max(1, int(round(minutes)))


def _gap_text(gap_pct: float) -> str:
    return f"{abs(gap_pct):.2f}% from SMA 21"


def _checks_text(checks: list[str] | None) -> str:
    if not checks:
        return ""
    return "Checks now (re-checked on the cross candle):\n" + "\n".join(checks) + "\n"


def upcoming_entry_alert(
    *,
    mode: str,
    symbol: str,
    side: str,
    minutes: float,
    gap_pct: float,
    checks: list[str] | None = None,
    trades: tuple[int, int] | None = None,
) -> str:
    order = "BUY" if side == "BULLISH" else "SELL"
    refused = any(line.startswith("❌") for line in checks or [])
    verdict = ""
    if checks:
        verdict = (
            f"If the cross printed now: no {order} — a check refuses it.\n"
            if refused
            else f"If the cross printed now: {order} would be placed.\n"
        )
    cap = f"Trades today {trades[0]}/{trades[1]}\n" if trades else ""
    return (
        f"PalTra heads-up\n"
        f"{symbol} may be ordered in about {_about(minutes)} min\n"
        f"SMA 9 is {_gap_text(gap_pct)}. A {order} would be placed.\n"
        f"{_checks_text(checks)}"
        f"{verdict}"
        f"{cap}"
        f"{mode} · no order yet"
    )


def upcoming_close_alert(
    *,
    mode: str,
    symbol: str,
    position: str,
    side: str,
    minutes: float,
    gap_pct: float,
    checks: list[str] | None = None,
) -> str:
    order = "BUY" if side == "BULLISH" else "SELL"
    reverse = ("Reverse entry — " + _checks_text(checks)) if checks else ""
    return (
        f"PalTra heads-up\n"
        f"{position} {symbol} may close in about {_about(minutes)} min\n"
        f"SMA 9 is {_gap_text(gap_pct)}. A {order} would follow.\n"
        f"{reverse}"
        f"{mode} · no close yet"
    )


def upcoming_stop_alert(*, symbol: str, direction: str, minutes: float, ltp: float, stop: float) -> str:
    return (
        f"PalTra heads-up\n"
        f"{direction} {symbol} may hit its stop in about {_about(minutes)} min\n"
        f"Price {ltp:,.2f} · stop {stop:,.2f}\n"
        f"No close yet"
    )


def upcoming_square_off_alert(*, symbol: str, direction: str, minutes: float, clock: str) -> str:
    return (
        f"PalTra heads-up\n"
        f"{direction} {symbol} square-off in about {_about(minutes)} min\n"
        f"Closes at {clock} IST\n"
        f"No close yet"
    )


def _schedule_kind_whatsapp(message: str, kind: str) -> None:
    """A heads-up that is not an order ("signal", …): that kind's own channel, else the trade one."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            from app.services.alert_notifier import alert_notifier

            await alert_notifier.send_to(kind, message)
        except Exception:  # noqa: BLE001
            return

    loop.create_task(_send())


def _schedule_whatsapp(message: str) -> None:
    """Send after the order is booked. A failed alert must not change the fill."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            from app.services.alert_notifier import alert_notifier

            await alert_notifier.send(message)
        except Exception:  # noqa: BLE001
            return

    loop.create_task(_send())


def _schedule_critical_whatsapp(message: str, call: bool = False) -> None:
    """Schedule a critical alert (bot down, app hung). Routes to the critical channel."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            from app.services.alert_notifier import alert_notifier

            await alert_notifier.send_critical(message, call=call)
        except Exception:  # noqa: BLE001
            return

    loop.create_task(_send())


def _best_since_entry(pos) -> float | None:
    """The most favourable price since the entry: the trailing stop's own mark, else the high (long) / low (short)."""
    if pos is None:
        return None
    if getattr(pos, "tsl_best", None) is not None:
        return float(pos.tsl_best)
    mark = pos.high if pos.direction == "LONG" else pos.low
    return float(mark) if mark is not None else None


def _book_note(symbol: str, book: OpenPosition | None, note: str) -> str:
    """Drop a note that contradicts the book, such as "holding" while FLAT."""
    if book is None and "holding" in (note or ""):
        return f"{symbol} flat"
    if book is not None and " flat" in (note or ""):
        return f"{symbol} holding {book.direction}"
    return note


def _entry_cutoff(cfg: BotConfig) -> dt.time:
    """Last minute a new position may open. Never after the square-off."""
    try:
        cutoff = _parse_hhmm(getattr(cfg, "entry_cutoff_time", None) or "15:00")
    except (TypeError, ValueError):
        cutoff = dt.time(15, 0)
    try:
        square = _parse_hhmm(getattr(cfg, "square_off_time", None) or "15:15")
    except (TypeError, ValueError):
        square = dt.time(15, 15)
    return min(cutoff, square)


def _entry_day(pos: OpenPosition) -> dt.date:
    when = pos.entry_time
    if when.tzinfo is None:
        when = when.replace(tzinfo=IST)
    return when.astimezone(IST).date()


def _candle_is_behind(closed_ts: int, now: dt.datetime, minutes: int = 1) -> bool:
    """True when the frame is missing the candle that should already be closed.

    `minutes` is the candle interval: the candle before the one `now` is in
    must be the last closed one.
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)
    else:
        now = now.astimezone(IST)
    current = bucket_start(int(now.timestamp()), max(1, int(minutes)))
    return closed_ts < current - max(1, int(minutes)) * 60


# Exits the bot sends itself while an exchange stop may still be working.
# The turn-trade colour exit counts a candle only when the trade opened within this many seconds of its start
# (an entry at the candle's open, judged a pass or two after the candle before it closed).
TURN_COLOUR_GRACE_SEC = 60

# LIVE stop health (_stop_dead): Groww's words for a stop that will never fill.
STOP_DEAD = frozenset({"CANCELLED", "CANCELED", "REJECTED", "EXPIRED", "FAILED", "FAILURE"})
STOP_DEAD_GRACE_SEC = 5
#: No new entry before this time, by any path (cross, Force, news / hand-off orders, Reverse).
OPENING_BUFFER_END = dt.time(9, 20)
#: Confirmed close (_confirmed_close): seconds after a candle's close to wait for Groww's last minute, and the latest
#: second after it a confirmation is still asked for.
CONFIRM_DELAY_SEC = 2
CONFIRM_WINDOW_SEC = 30
STOP_SLIP_SEC = 5  # price past a LIVE stop's limit this long, stop not filled: cancel it and close at the market
NAKED_RETRY_SEC = 5  # how often a LIVE position with no exchange stop is re-checked (`_mind_naked`)
FLAT_CHECK_SEC = 10  # how often an unanswered stop status falls back to reading Groww's book
STOP_LOST = "STOP_LOST"
STOP_SOLD_OUTSIDE = "SOLD_ON_GROWW"
#: Kept as a LIVE trade's `sl_order_id` when no exchange stop is working and the bot knows it (it cancelled the stop
#: for an exit that then failed, or Groww dropped it): a restart protects the shares again (`restore_open_books`).
STOP_GONE = "-"

# LIVE orders whose state is unknown (`LostOrder`, `StrategyEngine._lost`): place_order's answer was lost and the order
# could not be found yet by its reference id, or an unfilled order was not confirmed cancelled. Until each is known, the
# stock takes no new entry, no second closing order and no new stop (`_lost_block`); `_resolve_lost` reads Groww every
# pass until it is. A reference Groww has said "no such order" about for LOST_ABSENT_SEC is taken as never placed.
LOST_LOOKUPS = 3  # reads by reference straight after a lost answer
LOST_ABSENT_SEC = 60.0
LOST_ALERT_SEC = 10.0  # still unknown this long: critical alert with a call
# A stop fill whose Groww book could not be read since: told after this many seconds (`_check_after_stops`).
AFTER_STOP_ALERT_SEC = 30.0
CANCEL_CONFIRM_READS = 12  # status reads (0.5 s apart) waiting for a cancel to land
SETTLE_CANCEL_READS = 2  # the same from `_settle_lost`, per pass (OrderStillWorking = tried again next pass)
_DONE_STATUSES = frozenset({"FAILED", "FAILURE"})


@dataclass
class LostOrder:
    """A LIVE order whose state on Groww is not known yet. `kind` ENTRY | EXIT | SL; `ref` our order_reference_id,
    `order_id` Groww's id once known. `trade_id` is the trade an EXIT / SL belongs to; `ctx` what an ENTRY needs to be
    booked if it filled (direction, cross_price, atr, why, order_price, flipped); `reason` an EXIT's exit reason."""

    kind: str
    symbol: str
    side: str
    qty: int
    ref: str = ""
    order_id: str = ""
    trade_id: int = 0
    reason: str = ""
    ctx: dict = field(default_factory=dict)
    sent_at: float = 0.0  # time.monotonic() when it was sent
    absent_since: float | None = None  # first time Groww answered "no such order"
    alerted: bool = False
    day: str = ""  # IST date it was sent: Groww's DAY orders are gone by the next session


def lost_orders_path() -> Path:
    """`lost_orders.json` next to the SMA database: the unknown orders survive a restart."""
    explicit = os.environ.get("LOST_ORDERS_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("lost_orders.json")
    return Path("lost_orders.json")

#: Exits the exchange stop itself made (or that find it already gone): the bot sends no exit and cancels nothing.
#: Every other exit reason is the bot's own decision, so the working exchange stop is cancelled (and checked) first;
#: an exit that skipped the cancel left the stop working on Groww, where it could later open the other side.
_STOP_FILLS = frozenset({
    "ATR_SL_HIT", "TSL_HIT", "ST_SL_HIT", "GAP_SL_HIT", "VWAP_SL_HIT", "PLAN_SL_HIT", smart_stop.HIT_REASON,
    target_net.STOP_REASON, "SOLD_ON_GROWW", "STOP_LOST",
})


def _stop_reason(pos: "OpenPosition") -> str:
    """The exit reason for a stop of this position that filled."""
    if pos.net_stop:
        return target_net.STOP_REASON
    if pos.plan_stage:
        return stop_plan.HIT_REASON
    if pos.trailing:
        return "GAP_SL_HIT"
    if pos.smart:
        return smart_stop.HIT_REASON
    return "TSL_HIT" if pos.tsl_step else ("ST_SL_HIT" if pos.st_stop else (vwap_stop.HIT_REASON if pos.vwap_stop else "ATR_SL_HIT"))


_TAKEN_EXITS = (
    "TARGET_HIT", "BB_TARGET", "BB_MIDDLE", "GAP_FADE", "CANDLE_END", "COLOUR_TURN", "COUNTER_CANDLES", "EMA_CROSS", "MACD_CROSS", "MACD_SHRINK", pattern_check.REASON, indicator_lib.REASON, triple_exit.REASON, own_exit.REASON, cum_delta.EXIT_REASON, "SUPERTREND",
    "SMA9_BEND", "SMA9_TURN", "SMA9_VTURN", "SMA9_TURN_AGAINST", "SMA9_DECEL",
    "SLOW_SMA_BREACH", "RECOVERY_TARGET_HIT", "EMERGENCY_RECOVERY_ABORT", "SQUARE_OFF_CUTOFF",
    "BREAKOUT_STOP", "PIVOT_TARGET", day_target.EXIT_REASON, fibonacci.EXIT_REASON, target_net.EXIT_REASON, stop_plan.EXIT_REASON, small_candles.REASON,
)


def _filter_note(cfg: BotConfig) -> str:
    """Say which entry checks are on. Unchecked checks are not read."""
    checked: list[str] = []
    if bool(getattr(cfg, "use_vwap", False)):
        checked.append("VWAP")
    if bool(getattr(cfg, "use_volume", False)):
        checked.append("volume")
    if bool(getattr(cfg, "use_density", False)):
        checked.append("density")
    if bool(getattr(cfg, "use_rsi", False)):
        checked.append("RSI")
    if bool(getattr(cfg, "use_bollinger", False)):
        checked.append("Bollinger")
    if bool(getattr(cfg, "use_gap_long", False)) or bool(getattr(cfg, "use_gap_short", False)):
        checked.append("SMA gap")
    if bool(getattr(cfg, "use_candle_dir", False)):
        checked.append("candle direction")
    if bool(getattr(cfg, "use_ema", False)):
        checked.append("EMA")
    if bool(getattr(cfg, "use_macd", False)):
        checked.append("MACD")
    if macd.grow_on(cfg):
        checked.append("MACD histogram")
    if cum_delta.entry_on(cfg):
        checked.append("cumulative delta")
    if bool(getattr(cfg, "use_supertrend", False)):
        checked.append("Supertrend")
    if bool(getattr(cfg, "use_level", False)):
        checked.append("price level")
    if fresh_entry.on(cfg):
        checked.append("fresh trend")
    if sideways_check.on(cfg):
        checked.append("sideways candles")
    if room_check.on(cfg):
        checked.append("room and reward")
    if whipsaw_guard.stretch_on(cfg):
        checked.append("don't chase")
    if fibonacci.check_on(cfg):
        checked.append("Fibonacci zone")
    if high52.on(cfg):
        checked.append("52-week high")
    if opening_range.any_on(cfg):
        checked.append("opening range")
    if bool(getattr(cfg, "use_adx_filter", False)):
        checked.append("ADX")
    if not checked:
        return "VWAP, volume, density, RSI, Bollinger, SMA gap and candle direction are off."
    return "Checked: " + ", ".join(checked) + "."


def _sma_side_text(frame: pd.DataFrame) -> str:
    if frame is None or getattr(frame, "empty", True) or len(frame) < 2:
        return ""
    row = frame.iloc[-2]
    fast, slow = row.get("sma_9"), row.get("sma_21")
    if pd.isna(fast) or pd.isna(slow):
        return ""
    if float(fast) > float(slow):
        return "SMA 9 is above SMA 21"
    if float(slow) > float(fast):
        return "SMA 9 is below SMA 21"
    return "SMA 9 is equal to SMA 21"


def _pick_cross(frame: pd.DataFrame) -> str | None:
    """Return the cross signal for `frame`.

    Uses the triple MA cross when the frame has a `sma_medium` column (i.e.
    when the strategy is configured with a third SMA), and falls back to the
    standard two-SMA cross otherwise.
    """
    if "sma_medium" in frame.columns:
        return closed_candle_cross_triple(frame)
    return closed_candle_cross(frame)


def _signal_on_unjudged_bars(frame: pd.DataFrame, judged_ts: int | None) -> tuple[str | None, pd.DataFrame | None]:
    """Newest unjudged cross on the last two closed bars.

    The newest closed bar is the normal signal. The bar before it is included
    only after this symbol has already been judged once, so a candle that
    arrives a minute late can still order, and a cross from before the bot
    was running cannot.
    """
    if frame is None or len(frame) < 3:
        return None, None
    newest_ts = _closed_bar_ts(frame)
    choices: list[tuple[str, int, pd.DataFrame]] = []
    if judged_ts is not None and len(frame) >= 4:
        older = frame.iloc[:-1].reset_index(drop=True)
        older_signal = _pick_cross(older)
        older_ts = _closed_bar_ts(older)
        if older_signal and older_ts is not None and older_ts > judged_ts:
            choices.append((older_signal, older_ts, older))
    newest_signal = _pick_cross(frame)
    if newest_signal and newest_ts is not None and (judged_ts is None or newest_ts > judged_ts):
        choices.append((newest_signal, newest_ts, frame))
    if not choices:
        return None, None
    signal, _ts, signal_frame = choices[-1]
    return signal, signal_frame


def _from_formed_sma(candles: list[dict]) -> list[dict]:
    """Drop the leading candles that have no slow SMA yet (the frame's warm-up),
    so the chart does not start with a stretch of candles and no SMA 21 line.
    Kept whole when no candle has it (too little history to draw it at all)."""
    for i, row in enumerate(candles):
        if row.get("sma21") is not None:
            return candles[i:] if i else candles
    return candles


def _closed_bar_ts(frame: pd.DataFrame | None) -> int | None:
    if frame is None or getattr(frame, "empty", True) or len(frame) < 2 or "ts" not in frame.columns:
        return None
    try:
        return int(frame.iloc[-2]["ts"])
    except (TypeError, ValueError, KeyError):
        return None


def _live_ma_side(frame: pd.DataFrame) -> str | None:
    """SMA 9 versus SMA 21 on the forming bar, then the last closed bar."""
    if frame is None or getattr(frame, "empty", True):
        return None
    for idx in (-1, -2):
        if len(frame) < abs(idx):
            continue
        row = frame.iloc[idx]
        fast, slow = row.get("sma_9"), row.get("sma_21")
        if pd.isna(fast) or pd.isna(slow) or fast == slow:
            continue
        return "BULLISH" if fast > slow else "BEARISH"
    return None


def _latest_atr(frame: pd.DataFrame) -> float | None:
    for idx in (-1, -2):
        if len(frame) < abs(idx):
            continue
        atr = _finite(frame.iloc[idx].get("atr_14"))
        if atr is not None and atr > 0:
            return atr
    return None


def mark_to_market(direction: str, entry: float, market: float | None, qty: int) -> tuple[float, float] | None:
    """Signed points and rupee P&L of a fill against a market (or exit) price."""
    if market is None:
        return None
    try:
        entry_f = float(entry)
        market_f = float(market)
        qty_i = int(qty)
    except (TypeError, ValueError):
        return None
    if not (entry_f == entry_f and market_f == market_f):
        return None
    side = (direction or "").upper()
    if side == "LONG":
        points = market_f - entry_f
    elif side == "SHORT":
        points = entry_f - market_f
    else:
        return None
    return points, points * qty_i


def attach_market_prices(rows: list[dict], ltps: dict[str, float]) -> list[dict]:
    """Copy trade rows and add the price used to mark them.

    A closed row is marked at its exit fill. An open row uses the latest
    quote for that symbol. Stored gross and net stay untouched.
    """
    stamped: list[dict] = []
    for row in rows:
        item = dict(row)
        exit_px = item.get("exit_price")
        market: float | None
        try:
            if exit_px is not None and float(exit_px) > 0:
                market = float(exit_px)
            else:
                raw = ltps.get(str(item.get("symbol") or "").upper())
                market = float(raw) if raw else None
        except (TypeError, ValueError):
            market = None
        item["market_price"] = market
        marked = mark_to_market(str(item.get("direction") or ""), item.get("entry_price"), market, item.get("qty") or 0)
        item["mark_pnl"] = None if marked is None else round(marked[1], 2)
        if item.get("points") is None and marked is not None:
            item["points"] = round(marked[0], 4)
        stamped.append(item)
    return stamped


def _json_or_none(text: str | None) -> dict | None:
    try:
        return json.loads(text) if text else None
    except (TypeError, ValueError):
        return None


def _trade_dict(row: TradeLog, parsed: dict[str, dict | None] | None = None) -> dict:
    points = None
    if row.exit_price is not None:
        raw = float(row.exit_price) - float(row.entry_price)
        points = raw if row.direction == "LONG" else -raw
    return {
        "id": row.id,
        "date": row.date,
        "symbol": row.symbol,
        "direction": row.direction,
        "flipped": bool(getattr(row, "flipped", False)),
        "qty": row.qty,
        "entry_time": row.entry_time.isoformat() if row.entry_time else None,
        "entry_price": row.entry_price,
        "ma_cross_price": row.ma_cross_price,
        "fill_lag_points": _fill_lag(row.direction, row.entry_price, row.ma_cross_price),
        "atr_at_entry": row.atr_at_entry,
        "sl_trigger_price": row.sl_trigger_price if row.stop_active is not False else None,
        "stop_active": row.stop_active is not False,
        "exit_time": row.exit_time.isoformat() if row.exit_time else None,
        "exit_price": row.exit_price,
        "entry_reason": getattr(row, "entry_reason", None),
        "entry_regime": handoff_log.parse(getattr(row, "entry_regime", None)),
        "entry_flow": _json_or_none(getattr(row, "entry_flow", None)),
        "exit_flow": _json_or_none(getattr(row, "exit_flow", None)),
        "stop_log": getattr(row, "stop_log", None),
        "exit_reason": row.exit_reason,
        "gross_pnl": row.gross_pnl,
        "brokerage_and_taxes": row.brokerage_and_taxes,
        "net_pnl": row.net_pnl,
        "points": points,
        "mode": row.mode,
        "run_id": getattr(row, "run_id", None),
        "book_seq": getattr(row, "book_seq", None),
        "trade_ref": trade_ref(
            row.mode, getattr(row, "run_id", None), getattr(row, "book_seq", None), row.id, getattr(row, "bot", None)
        ),
        "bot": int(getattr(row, "bot", None) or 1),
        "strategy": _strategy_of(row, parsed),
        "max_high": getattr(row, "max_high", None),
        "max_low": getattr(row, "max_low", None),
    }


def _fill_lag(direction: str, entry: float | None, cross: float | None) -> float | None:
    """Points paid versus the cross price. Positive means a worse fill."""
    if entry is None or cross is None:
        return None
    lag = float(entry) - float(cross)
    return round(lag if (direction or "").upper() == "LONG" else -lag, 4)


def _epoch_ist(when: dt.datetime) -> int:
    """A saved trade time (naive = IST) as epoch seconds."""
    return int(when.replace(tzinfo=IST).timestamp()) if when.tzinfo is None else int(when.timestamp())


def _finite(value) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None
