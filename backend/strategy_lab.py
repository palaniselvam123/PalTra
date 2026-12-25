"""Strategy lab (strategy_lab.py): which entry checks and exits make the SMA strategy money, answered in seconds.

The replay plays a day tick by tick through the whole bot, so ten stocks take hours. The lab instead works on
closed candles, once per stock and date range, and keeps a **table of base trades** with every rule's answer
already in it, so any combination of rules is arithmetic on that table (milliseconds), not another replay:

1. the stock's 1-minute Groww candles for the range (plus `WARMUP_DAYS` before it) are downloaded once and kept
   on disk per day (`_cache_dir`), so a second run of the same days downloads nothing;
2. they are grouped into the bot's candle (`candles.resample`) and every indicator is worked out once over the
   whole frame (the same arithmetic the bot uses: `indicators.enrich`, RSI, VWAP, Bollinger, EMA, MACD,
   cumulative delta, Supertrend, SMA 9 slope);
3. the **base trades** are the SMA crosses on closed candles (`sma_fast` vs `sma_slow`, judged like
   `indicators.closed_candle_cross`): the trade opens at the open of the candle after the cross (the price the bot
   sees when the cross candle closes), from 09:20 to the bot's entry cut-off, on the days asked for;
4. for each base trade the lab pre-answers every entry check at its signal candle (`checks`: True = the check
   agrees) and pre-finds, for every exit rule, the first candle after the entry on which that rule would have
   fired (`exits`: when and at what price, None = never before the square-off), each stop type's first hit on the
   1-minute candles (`stops`), the trailing-stop target and the pivot targets (`targets`), and the square-off.

`evaluate(trades, choice)` then applies a choice of checks / exits / stop (`Choice`): a trade one chosen check
refused is skipped, a trade that starts while the previous kept trade on that stock is still open is skipped
(the bot is in a position: crosses only open trades while flat), and the trade ends at the earliest of its chosen
exits, its stop, its target and the square-off. P&L before charges and after (`charges.calculate_charges`), per
stock, per day, by exit reason, and the equity line. `recommend` toggles each rule one at a time against the
current choice ("what each rule adds") and hill-climbs to the best combination it finds.

Rules the bot's own modules answer are read through them: fresh trend (`fresh_entry.read`), the opening-range checks
(`opening_range.entry_reason`), executed volume (`trade_flow.minutes`, `flow_exit.entry_refusal`), colours on smaller
candles (`small_colour.entry_reason`), the exit-candle SMA cross (`exit_candle.judge`, the bot's exit candle or the next
size up), the executed volume exit (`flow_exit.judge`, one reading), the smart stop (`smart_stop.room` at the entry, then
`want`, no live re-size), the ATR stop with the staged plan (`stop_plan`), and the ATR target (the bot's multiple or
3×), day high / low target (`day_target`) and profit safety net (`target_net`). A run read before a rule existed has no
answer for it (`missing_rules`): it is left out of "what each rule adds" until the days are read again.

What it is not: the bot. Candle-close resolution; stops and targets on the 1-minute candles' high / low, the stop
first when both are inside one minute (the cautious reading); fills at candle opens; no pullback / candle-extreme /
entry-candle waits, no gap mode, no hand-offs, no reviews, no fast movers, no news entries, no slope candle other
than the bot's own, real candle colours (no Heikin Ashi). Only the SMA cross opens trades (no turn, join, always-in,
pattern or colour entries). Use it to choose; use the replay to confirm. Practice money, no order path, nothing
armed, nothing in the strategy reads it.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import json
import logging
import math
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

import atr_target
import cum_delta
import day_target
import ema_filter
import exit_candle
import fibonacci
import indicator_lib
import flow_exit
import fresh_entry
import indicators
import lab_rows
import level_check
import macd
import opening_range
import pivots
import slope_exit
import small_colour
import smart_stop
import stack_entry
import stop_plan
import supertrend
import target_net
import trade_loss
import trade_flow
import triple_exit
import tsl as tsl_mod
from candles import CANDLE_MINUTES, candle_minutes, resample, sessions_need
from charges import calculate_charges, delivery_charges, legs_for
from decel_guard import early_warning
from indicators import _direction_reason, _rsi_reason, bollinger, minute_volume_stats, rsi_wilder, session_vwap_series
from tick_sizes import round_price
import session_clock

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

WARMUP_DAYS = 5
#: Calendar days of candles loaded before the first day: the warm-up, or the 5 earlier sessions the opening volume
#: check compares with (opening_range.LOOKBACK), whichever is longer, so the lab answers it as the bot and the replay do.
TAPE_DAYS = max(WARMUP_DAYS, sessions_need(opening_range.LOOKBACK + 1)[0])
MAX_STOCKS = 250
MAX_RANGE_DAYS = 45
KEEP_JOBS = 20
#: Opened runs kept in memory (the last used; StrategyLab.drop_trades). They used to stay until a restart.
KEEP_LOADED_RUNS = 3
KEEP_LOADED_ROWS = 60_000
FIRST_ENTRY = dt.time(9, 20)
SESSION_END = dt.time(15, 30)
#: Trades the evaluate answer carries (the newest first beyond this are left out; the totals count every one).
MAX_TRADES_OUT = 3000
#: The greedy search: at most this many rule changes, each the single change that adds the most net P&L.
SEARCH_STEPS = 8
#: A combination with fewer trades than this is not recommended.
SEARCH_MIN_TRADES = 20

#: Entry checks the lab answers (key → label). "gap" is the SMA gap range on the trade's side.
ENTRY_CHECKS: dict[str, str] = {
    "vwap": "VWAP",
    "volume": "Volume vs average",
    "density": "Candle density",
    "rsi": "RSI range",
    "bollinger": "Bollinger (not stretched, no squeeze)",
    "gap": "SMA gap range",
    "candle_dir": "Candle direction",
    "ema": "EMA cross side",
    "macd": "MACD side",
    "cvd": "Cumulative delta",
    "supertrend": "Supertrend side",
    "level": "Price level",
    "adx": "ADX at least",
    "fresh": "Fresh trend",
    "or_volume": "Opening range: volume",
    "or_vwap": "Opening range: VWAP",
    "or_spread": "Opening range: SMA spread",
    "or_break": "Opening range: breakout",
    "flow": "Executed volume (order's side)",
    "small_colour": "Colours on smaller candles",
    "fib": "Fibonacci zone",
}
#: Exit rules (key → label).
EXIT_RULES: dict[str, str] = {
    "cross": "SMA cross against",
    "bb_band": "Bollinger band (target)",
    "bb_middle": "Bollinger middle band",
    "supertrend": "Supertrend flip",
    "ema": "EMA cross against",
    "macd": "MACD cross against",
    "cvd": "CVD divergence",
    "counter": "Counter candles",
    "slow_sma": "Close beyond the slow SMA",
    "slope_turn": "SMA 9 turn",
    "slope_bend": "SMA 9 bend",
    "vturn": "SMA 9 V-turn",
    "decel": "SMA 9 deceleration guard",
    "exit_candle": "SMA cross on the exit candle",
    "flow_exit": "Executed volume exit",
    "triple": "Three lines: fast SMA crosses the middle SMA",
}
STOPS = ("NONE", "ATR", "TSL", "SUPERTREND", "VWAP", "SMART", "PLAN")
TARGETS: dict[str, str] = {
    "tsl": "Trailing-stop target",
    "pivot_r1": "Pivot R1 / S1",
    "pivot_r2": "Pivot R2 / S2",
    "atr": "ATR target",
    "day_level": "Day high / low target",
    "net": "Profit safety net",
    "fib": "Fibonacci extension",
}
#: Groww's chart indicators (indicator_lib.py): each one is an entry check ("it agrees with the trade's side") and,
#: when it has a direction, an exit ("it turned against the trade"). Their rule names start with IND.
IND = indicator_lib.PREFIX
ENTRY_CHECKS.update({f"{IND}{i.key}": i.label for i in indicator_lib.CATALOG})
EXIT_RULES.update({f"{IND}{i.key}": f"{i.label}: turns against" for i in indicator_lib.CATALOG if i.exits})
#: Entry waits the lab answers (key → label): the order waits for a level instead of going at the next open.
PULLS: dict[str, str] = {
    "fib": "Wait for a Fibonacci pullback",
}
def _n(field: str, label: str, rule: str, kind: str = "num", **extra) -> dict:
    return {"field": field, "label": label, "rule": rule, "kind": kind, **extra}


#: Every number behind the lab's rules (a BotConfig field each), grouped by the rule it belongs to ("entry:rsi",
#: "stop:SMART", "general"). The Numbers panel shows them as the run read them and can change them for a new read.
NUMBER_FIELDS: list[dict] = [
    _n("sma_fast", "SMA fast", "general", "int"), _n("sma_slow", "SMA slow", "general", "int"),
    _n("atr_period", "ATR period", "general", "int"),
    _n("entry_cutoff_time", "No new entries after (HH:MM)", "general", "text"),
    _n("square_off_time", "Square-off (HH:MM)", "general", "text"),
    _n("max_trades_per_stock", "Max trades per stock a day (0 = no cap)", "general", "int"),
    _n("volume_min_ratio", "Volume at least × average", "entry:volume"),
    _n("density_min_pct", "Body at least % of the candle", "entry:density"),
    _n("rsi_long_min", "Buy: RSI from", "entry:rsi"), _n("rsi_long_max", "Buy: RSI to", "entry:rsi"),
    _n("rsi_short_min", "Sell: RSI from", "entry:rsi"), _n("rsi_short_max", "Sell: RSI to", "entry:rsi"),
    _n("bb_period", "Bollinger period", "entry:bollinger", "int"), _n("bb_std", "Bollinger std devs", "entry:bollinger"),
    _n("bb_min_width_pct", "Band width at least %", "entry:bollinger"),
    _n("gap_long_min", "Buy: SMA gap from %", "entry:gap"), _n("gap_long_max", "Buy: SMA gap to %", "entry:gap"),
    _n("gap_short_min", "Sell: SMA gap from %", "entry:gap"), _n("gap_short_max", "Sell: SMA gap to %", "entry:gap"),
    _n("candle_dir_count", "Candles", "entry:candle_dir", "int"),
    _n("candle_dir_rule", "Rule", "entry:candle_dir", "choice", choices=["CLOSES", "COLOUR", "BOTH"]),
    _n("ema_fast", "EMA fast", "entry:ema", "int"), _n("ema_slow", "EMA slow", "entry:ema", "int"),
    _n("macd_fast", "MACD fast", "entry:macd", "int"), _n("macd_slow", "MACD slow", "entry:macd", "int"),
    _n("macd_signal", "MACD signal", "entry:macd", "int"),
    _n("cvd_lookback", "Delta rising over candles", "entry:cvd", "int"),
    _n("st_period", "Supertrend ATR period", "entry:supertrend", "int"), _n("st_mult", "Supertrend factor", "entry:supertrend"),
    _n("level_line", "Line", "entry:level", "choice", choices=["BB_MIDDLE", "BB_UPPER", "PIVOT_P", "PIVOT_R1"]),
    _n("adx_threshold", "ADX at least", "entry:adx"),
    _n("fresh_rvol", "Volume at least × usual (0 = not checked)", "entry:fresh"),
    _n("or_volume_ratio", "Opening volume at least × usual", "entry:or_volume"),
    _n("or_spread_pct", "SMA spread at least %", "entry:or_spread"),
    _n("flow_entry_pct", "Order's side did at least %", "entry:flow"),
    _n("flow_entry_window", "Over the last minutes (0 = one candle)", "entry:flow", "int"),
    _n("sc_minutes", "Smaller sizes (e.g. 1,3)", "entry:small_colour", "text"),
    _n("sc_count", "Candles in a row", "entry:small_colour", "int"),
    _n("sc_join", "Sizes that must agree", "entry:small_colour", "choice", choices=["ALL", "ANY", "AT_LEAST"]),
    _n("counter_exit_count", "Candles against in a row", "exit:counter", "int"),
    _n("counter_rule", "Against by", "exit:counter", "choice", choices=["COLOUR", "CLOSES", "BOTH"]),
    _n("counter_need_fast", "Last close past the fast SMA", "exit:counter", "bool"),
    _n("counter_min_body", "Each body at least × ATR (0 = any)", "exit:counter"),
    _n("cvd_div_lookback", "Divergence over candles", "exit:cvd", "int"),
    _n("slope_lookback", "Slope over candles", "exit:slope_turn", "int"),
    _n("slope_turn_pct", "Turn: % per candle against", "exit:slope_turn"),
    _n("slope_bend_pct", "Bend: drop % from the steepest", "exit:slope_bend"),
    _n("vturn_move_pct", "V-turn: steep run % per candle", "exit:vturn"),
    _n("vturn_turn_pct", "V-turn: turn-back % per candle", "exit:vturn"),
    _n("vturn_within", "V-turn: within candles", "exit:vturn", "int"),
    _n("decel_arm_atr", "Peak slope at least (ATR / candle)", "exit:decel"),
    _n("decel_drop_pct", "Slope fell at least % from the peak", "exit:decel"),
    _n("decel_candles", "Bending candles in a row", "exit:decel", "int"),
    _n("exit_candle_minutes", "Exit candle minutes (0 = next size up)", "exit:exit_candle", "int"),
    _n("flow_exit_pct", "Other side did at least %", "exit:flow_exit"),
    _n("flow_exit_window", "Over the last minutes (0 = one candle)", "exit:flow_exit", "int"),
    _n("atr_multiplier", "ATR stop × ATR", "stop:ATR"),
    _n("tsl_mode", "Units", "stop:TSL", "choice", choices=["POINTS", "PERCENT", "ATR"]),
    _n("tsl_sl_points", "Stop ₹", "stop:TSL"), _n("tsl_trail_points", "Trail step ₹", "stop:TSL"),
    _n("tsl_target_points", "Target ₹ (0 = none)", "stop:TSL"),
    _n("tsl_sl_pct", "Stop %", "stop:TSL"), _n("tsl_trail_pct", "Trail step %", "stop:TSL"),
    _n("tsl_target_pct", "Target % (0 = none)", "stop:TSL"),
    _n("tsl_sl_atr", "Stop × ATR", "stop:TSL"), _n("tsl_trail_atr", "Trail step × ATR", "stop:TSL"),
    _n("tsl_target_atr", "Target × ATR (0 = none)", "stop:TSL"),
    _n("vwap_stop_atr", "Buffer × ATR beyond VWAP", "stop:VWAP"),
    _n("smart_pct", "Room = percentile of the dips", "stop:SMART"), _n("smart_days", "Sessions read", "stop:SMART", "int"),
    _n("smart_min_pct", "Room at least %", "stop:SMART"), _n("smart_max_pct", "Room at most %", "stop:SMART"),
    _n("smart_follow", "Tighten as the profit grows", "stop:SMART", "bool"),
    _n("plan_be_r", "Breakeven at + R", "stop:PLAN"), _n("plan_trail_r", "Supertrend trail from + R", "stop:PLAN"),
    _n("atr_target_mult", "Target × ATR (0 = 3)", "target:atr"),
    _n("day_target_min_pct", "Level at least % beyond the entry", "target:day_level"),
    _n("day_target_early_pct", "Close % before the level", "target:day_level"),
    _n("day_target_skip_min", "Ignore today's highs of the first minutes", "target:day_level", "int"),
    _n("target_net_start", "Start the net at", "target:net", "choice", choices=["PCT", "RS", "ATR"]),
    _n("target_net_start_pct", "Start at % profit", "target:net"),
    _n("target_net_start_rs", "Start at ₹ profit (whole trade)", "target:net"),
    _n("target_net_start_atr", "Start at × ATR profit", "target:net"),
    _n("target_net_keep", "Keep % of the best profit", "target:net"),
    _n("target_net_at2", "Second step at × start distance (0 = none)", "target:net"),
    _n("target_net_keep2", "Then keep %", "target:net"),
    _n("fib_lookback", "Swing over the last candles", "entry:fib", "int"),
    _n("fib_min_swing_pct", "Swing at least %", "entry:fib"),
    _n("fib_zone_from", "Pullback zone from %", "entry:fib"),
    _n("fib_zone_to", "Pullback zone to %", "entry:fib"),
    _n("fib_target_ext", "Extension %", "target:fib"),
    _n("fib_pull_level", "Wait at the % pullback", "pull:fib"),
    _n("fib_pull_candles", "Wait at most candles", "pull:fib", "int"),
]
NUMBER_NAMES = frozenset(n["field"] for n in NUMBER_FIELDS)


def numbers_of(cfg) -> dict:
    """The value of every NUMBER_FIELDS field on `cfg` (None = not set: the rule's own default applies)."""
    out: dict = {}
    for spec in NUMBER_FIELDS:
        value = getattr(cfg, spec["field"], None)
        if isinstance(value, (dt.time,)):
            value = value.strftime("%H:%M")
        out[spec["field"]] = value
    return out


def apply_numbers(cfg, numbers: dict | None):
    """A copy of `cfg` with the Numbers panel's values set (for every stock: they replace a stock's own value too)."""
    numbers = {k: v for k, v in (numbers or {}).items() if k in NUMBER_NAMES}
    if not numbers:
        return cfg
    import copy

    if hasattr(cfg, "__table__"):
        out = type(cfg)(**{col.name: getattr(cfg, col.name) for col in cfg.__table__.columns})
    else:
        out = copy.copy(cfg)
    for key, value in numbers.items():
        setattr(out, key, value)
    return out


#: What opens the base trades (owner's request: the bot's "Enter on three SMAs with widening gaps" in the lab too).
ENTRY_SOURCES: dict[str, str] = {
    "CROSS": "SMA cross",
    "STACK": "3 SMAs stacked, gaps widening",
}
#: The "each gap at least" levels (%) a STACK run is read at: each widening run gives one entry per level, at the first
#: candle both gaps reached it, so the evaluate step can pick any of them without reading the days again.
STACK_GAPS = (0.0, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5)
# "Both gaps have widened for N candles in a row" choices the lab reads (owner's request: the Settings card's number,
# tried in the lab without reading the days again). A run read before these keeps only the bot's own count.
STACK_WIDENS = (1, 2, 3, 4, 5)
#: The exit candle the lab reads when the bot has none set: the next size up from the bot's candle.
EXIT_CANDLE_DEFAULTS = (5, 15, 30, 60)
#: Hold for N trading days instead of squaring off the same day (owner's request: a delivery trade). 0 = intraday.
#: Only buys are held (a cash short cannot be carried overnight); sells still close the same day.
HOLD_DAYS = (0, 1, 2, 3, 5, 10)
HOLD_MAX = max(HOLD_DAYS)
#: Calendar days of candles read after the last day of a run, so a trade on its last days can be held.
HOLD_TAPE_DAYS = 16
HOLD_LABELS = {0: "Same day (intraday)", **{n: f"Hold {n} day{'s' if n > 1 else ''} (delivery)" for n in HOLD_DAYS if n}}
#: The ATR target multiple the lab reads when the bot has none set.
DEFAULT_ATR_TARGET = 3.0
EXIT_REASONS = {
    "cross": "MA_CROSS",
    "loss_limit": trade_loss.EXIT_REASON,
    "triple": "FAST_MEDIUM_CROSS",
    "bb_band": "BB_TARGET",
    "bb_middle": "BB_MIDDLE",
    "supertrend": "SUPERTREND",
    "ema": "EMA_CROSS",
    "macd": "MACD_CROSS",
    "cvd": "CVD_DIVERGENCE",
    "counter": "COUNTER_CANDLES",
    "slow_sma": "SLOW_SMA_BREACH",
    "slope_turn": "SMA9_TURN",
    "slope_bend": "SMA9_BEND",
    "vturn": "SMA9_VTURN",
    "decel": "SMA9_DECEL",
    "exit_candle": "EXIT_CANDLE_CROSS",
    "flow_exit": "FLOW_EXIT",
    "stop:SMART": "SMART_SL_HIT",
    "stop:PLAN": "PLAN_SL_HIT",
    "target:atr": "TARGET_HIT",
    "target:day_level": "DAY_LEVEL_TARGET",
    "target:net": "TARGET_NET",
    "target:fib": fibonacci.EXIT_REASON,
    "stop:ATR": "ATR_SL_HIT",
    "stop:TSL": "TSL_HIT",
    "stop:SUPERTREND": "ST_SL_HIT",
    "stop:VWAP": "VWAP_SL_HIT",
    "target:tsl": "TARGET_HIT",
    "target:pivot_r1": "PIVOT_TARGET",
    "target:pivot_r2": "PIVOT_TARGET",
    "square": "EOD_SQUARE_OFF",
    "hold:close": "HELD_CLOSE",
    "hold:stop": "HELD_STOP",
    "hold:cross": "HELD_MA_CROSS",
    "hold:none": "EOD_SQUARE_OFF",
}
EXIT_REASONS.update({name: indicator_lib.REASON for name in EXIT_RULES if name.startswith(IND)})


# ----------------------------------------------------------------------------------------------------------------
# Settings read from the bot
# ----------------------------------------------------------------------------------------------------------------


def _num(cfg, name: str, default: float) -> float:
    try:
        value = getattr(cfg, name, None)
        return default if value is None else float(value)
    except (TypeError, ValueError):
        return default


def _int(cfg, name: str, default: int) -> int:
    return int(round(_num(cfg, name, default)))


class _Over:
    """`cfg` with some fields set (e.g. a check's own switch on), so the bot's modules read the rule the lab tests."""

    def __init__(self, cfg, **over) -> None:
        self._cfg = cfg
        self._over = over

    def __getattr__(self, name: str):
        if name in self._over:
            return self._over[name]
        return getattr(self._cfg, name, None)


def _exit_size(cfg, own: int) -> int:
    """The exit candle the lab reads: the bot's own setting when set (and not its own candle), else the next size up."""
    size = _int(cfg, "exit_candle_minutes", 0)
    if size in exit_candle.EXIT_MINUTES and size > 0 and size != own:
        return size
    return next((n for n in EXIT_CANDLE_DEFAULTS if n > own), 0)


def _small_sizes(cfg, own: int) -> str:
    """The smaller candles the lab reads: the bot's own ticked sizes, else up to two of 1 / 3 / 5 under its candle."""
    mine = small_colour.watched(cfg, own)
    if mine:
        return ",".join(str(n) for n in mine)
    return ",".join(str(n) for n in [n for n in (1, 3, 5) if n < own][:2])


def _hhmm(value, default: str) -> dt.time:
    try:
        hh, mm = str(value or default).split(":")
        return dt.time(int(hh), int(mm))
    except (TypeError, ValueError):
        hh, mm = default.split(":")
        return dt.time(int(hh), int(mm))


def with_candle(cfg, minutes: int):
    """A copy of `cfg` that trades SMA crosses on `minutes`-minute candles (the lab's own candle pick)."""
    import copy

    if hasattr(cfg, "__table__"):
        out = type(cfg)(**{col.name: getattr(cfg, col.name) for col in cfg.__table__.columns})
    else:
        out = copy.copy(cfg)
    out.candle_minutes = int(minutes)
    out.entry_mode = "SMA"
    return out


def lab_settings(cfg) -> dict:
    """The numbers behind every rule, as the bot has them (so a stock's own settings apply when `cfg` is its own)."""
    return {
        "sma_fast": max(2, _int(cfg, "sma_fast", 9)),
        "sma_slow": max(3, _int(cfg, "sma_slow", 21)),
        "atr_period": max(2, _int(cfg, "atr_period", 14)),
        "atr_multiplier": _num(cfg, "atr_multiplier", 1.5),
        "candle_minutes": candle_minutes(cfg),
        "qty": max(1, _int(cfg, "qty", 1)),
        "entry_cutoff": _hhmm(getattr(cfg, "entry_cutoff_time", None), "15:00").strftime("%H:%M"),
        "square_off": _hhmm(getattr(cfg, "square_off_time", None), "15:15").strftime("%H:%M"),
        "max_trades_per_stock": max(0, _int(cfg, "max_trades_per_stock", 0)),
        "adx_threshold": _num(cfg, "adx_threshold", 20.0),
        "volume_lookback": max(1, _int(cfg, "volume_lookback", 20)),
        "volume_min_ratio": _num(cfg, "volume_min_ratio", 1.0),
        "density_min_pct": _num(cfg, "density_min_pct", 50.0),
        "rsi_period": max(2, _int(cfg, "rsi_period", 14)),
        "rsi_long_min": _num(cfg, "rsi_long_min", 40.0),
        "rsi_long_max": _num(cfg, "rsi_long_max", 70.0),
        "rsi_short_min": _num(cfg, "rsi_short_min", 30.0),
        "rsi_short_max": _num(cfg, "rsi_short_max", 60.0),
        "bb_period": max(2, _int(cfg, "bb_period", 20)),
        "bb_std": _num(cfg, "bb_std", 2.0),
        "bb_min_width_pct": _num(cfg, "bb_min_width_pct", 0.15),
        "gap_long_min": _num(cfg, "gap_long_min", 0.02),
        "gap_long_max": _num(cfg, "gap_long_max", 0.5),
        "gap_short_min": _num(cfg, "gap_short_min", -0.5),
        "gap_short_max": _num(cfg, "gap_short_max", -0.02),
        "candle_dir_count": max(1, _int(cfg, "candle_dir_count", 2)),
        "candle_dir_rule": str(getattr(cfg, "candle_dir_rule", None) or "CLOSES").upper(),
        "ema_fast": ema_filter.lengths(cfg)[0],
        "ema_slow": ema_filter.lengths(cfg)[1],
        "macd": list(macd.lengths(cfg)),
        "cvd_lookback": cum_delta.lookback(cfg),
        "cvd_div_lookback": cum_delta.div_lookback(cfg),
        "st_period": supertrend.settings(cfg)[0],
        "st_mult": supertrend.settings(cfg)[1],
        "level_line": level_check.line_of(cfg),
        "counter_count": max(1, _int(cfg, "counter_exit_count", 0) or 3),
        "counter_rule": str(getattr(cfg, "counter_rule", None) or "COLOUR").upper(),
        "counter_need_fast": bool(getattr(cfg, "counter_need_fast", True) if getattr(cfg, "counter_need_fast", None) is not None else True),
        "counter_min_body": max(0.0, _num(cfg, "counter_min_body", 0.0)),
        "slope_lookback": slope_exit.lookback(cfg),
        "slope_turn_pct": slope_exit.turn_pct(cfg),
        "slope_bend_pct": slope_exit.bend_pct(cfg) or 60.0,
        "vturn_move_pct": slope_exit.vturn_move_pct(cfg),
        "vturn_turn_pct": slope_exit.vturn_turn_pct(cfg),
        "vturn_within": slope_exit.vturn_within(cfg),
        "tsl_mode": tsl_mod.tsl_mode(cfg),
        "tsl_points": list(tsl_mod.tsl_settings(cfg)),
        "tsl_pcts": list(tsl_mod.tsl_pcts(cfg)),
        "tsl_atrs": list(tsl_mod.tsl_atrs(cfg)),
        "vwap_stop_atr": max(0.0, _num(cfg, "vwap_stop_atr", 0.5)),
        "decel": {k: v for k, v in _decel_settings(cfg).items()},
        "fresh_rvol": fresh_entry.min_rvol(cfg),
        "or_volume_ratio": opening_range.ratio(cfg),
        "or_spread_pct": opening_range.spread_pct(cfg),
        "flow_entry_pct": _num(cfg, "flow_entry_pct", 55.0),
        "flow_entry_window": max(0, _int(cfg, "flow_entry_window", 3)),
        "sc_minutes": _small_sizes(cfg, candle_minutes(cfg)),
        "exit_candle_minutes": _exit_size(cfg, candle_minutes(cfg)),
        "flow_exit_pct": flow_exit.pct(cfg),
        "flow_exit_window": flow_exit.window(cfg),
        "atr_target_mult": atr_target.mult(cfg) or DEFAULT_ATR_TARGET,
        "smart": smart_stop.settings(cfg),
        "plan_be_r": stop_plan.be_r(cfg),
        "plan_trail_r": stop_plan.trail_r(cfg),
        # The three lines and widening run of the three-SMA entry (stack_entry.periods / widen_need); None = no third SMA.
        "stack_lines": list(stack_entry.periods(cfg) or []) or None,
        "stack_widen": stack_entry.widen_need(cfg),
        "stack_third": _int(cfg, "stack_third", stack_entry.THIRD_DEFAULT),
        # The bot's medium SMA (three-line mode, triple_exit.medium); None = two lines.
        "sma_medium": triple_exit.medium(cfg),
        # The fields themselves (Numbers panel, and carried onto the bot by numbers_for_bot).
        "fields": numbers_of(cfg),
    }


def _stack_match(t: dict, widen: int, gap: float, read_widen: int) -> bool:
    """Is this three-SMA trade the entry for "widened `widen` candles, each gap at least `gap` %"?"""
    steps = t.get("stack_steps")
    if steps is not None:
        return any(int(w) == widen and abs(float(g) - gap) < 1e-9 for w, g in steps)
    # Read before the widening choice: only the bot's own count is known.
    return widen == read_widen and any(abs(float(g) - gap) < 1e-9 for g in t.get("gap_steps") or [])


def snap_gap(value) -> float:
    """The nearest STACK_GAPS level to `value` (a typed or saved "each gap at least" %)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.05
    return min(STACK_GAPS, key=lambda g: abs(g - v))


def _stack_signals(rich: pd.DataFrame, s: dict) -> list[tuple[int, str, list[list], int]]:
    """The three-SMA entries on the bot's candles, as `stack_entry.call` takes them: (closed candle, side, the
    [widening candles, gap level] pairs it is the entry for). Lines in order shortest to longest; both gaps widening
    N closed candles in a row (chop_scan.three_read's count; N one of STACK_WIDENS); each widening run entered once per
    pair, at the first candle that has widened N candles and whose smaller gap reached that level; a run widening `stack_entry.RUN_CAP` candles or more is too old to join. The last item is how many
    closed candles in a row the lines have been stacked that way (chop_scan.three_read's `stack3_candles`), for the
    "fresh line-up" check (`stack_entry.fresh_need`)."""
    lines = s.get("stack_lines")
    if not lines or "close" not in rich:
        return []
    a, b, c = sorted(int(n) for n in lines)
    close = pd.to_numeric(rich["close"], errors="coerce")
    f, m, t = (close.rolling(n).mean().to_numpy(dtype=float) for n in (a, b, c))
    with np.errstate(divide="ignore", invalid="ignore"):
        g1 = (f - m) / m * 100.0
        g2 = (m - t) / t * 100.0
    # The choices plus the bot's own count, so its trades are always there (a bot set to 7 candles too).
    widens = sorted(set(STACK_WIDENS) | {max(1, int(s.get("stack_widen") or 2))})
    out: list[tuple[int, str, list[list], int]] = []
    widen = 0
    age = 0
    age_sign = 0.0
    used: dict[tuple[str, int], set[tuple[int, float]]] = {}
    for i in range(1, len(close)):
        x1, x2, p1, p2 = g1[i], g2[i], g1[i - 1], g2[i - 1]
        if not (np.isfinite(x1) and np.isfinite(x2)) or not ((x1 > 0 and x2 > 0) or (x1 < 0 and x2 < 0)):
            widen = 0
            age, age_sign = 0, 0.0
            continue
        sign = 1.0 if x1 > 0 else -1.0
        age = age + 1 if age_sign == sign else 1
        age_sign = sign
        grew = np.isfinite(p1) and np.isfinite(p2) and abs(x1) > abs(p1) and abs(x2) > abs(p2)
        same = np.isfinite(p1) and np.isfinite(p2) and p1 * sign > 0 and p2 * sign > 0
        widen = (widen + 1 if same else 1) if grew else 0
        if widen < 1 or widen >= stack_entry.RUN_CAP:
            continue
        side = "LONG" if sign > 0 else "SHORT"
        run = (side, i - widen + 1)
        floor = min(abs(x1), abs(x2))
        taken = used.setdefault(run, set())
        steps = [[w, g] for w in widens if widen >= w for g in STACK_GAPS if (w, g) not in taken and floor >= g]
        if steps:
            taken.update((w, g) for w, g in steps)
            out.append((i, side, steps, age))
    return out


def _decel_settings(cfg) -> dict:
    from decel_guard import settings as decel_settings

    return decel_settings(cfg)


def choice_from_cfg(cfg) -> dict:
    """The bot's own switches as a lab choice: what it would trade with today."""
    entries: list[str] = []
    ind_entries = set(indicator_lib.entry_keys(cfg))
    for name in ENTRY_CHECKS:
        if name.startswith(IND):
            on = name[len(IND):] in ind_entries
        elif name == "gap":
            on = bool(getattr(cfg, "use_gap_long", False)) or bool(getattr(cfg, "use_gap_short", False))
        elif name == "flow":
            on = bool(getattr(cfg, "flow_entry", False))
        elif name == "small_colour":
            on = small_colour.entry_on(cfg) and bool(small_colour.watched(cfg, candle_minutes(cfg)))
        else:
            on = bool(getattr(cfg, "use_adx_filter" if name == "adx" else f"use_{name}", False))
        if on:
            entries.append(name)
    exits: list[str] = []
    cross = getattr(cfg, "cross_exit", True)
    if cross is None or bool(cross):
        exits.append("cross")
    bb = str(getattr(cfg, "bb_exit", None) or "OFF").upper()
    if bb in ("BAND", "BOTH"):
        exits.append("bb_band")
    if bb in ("MIDDLE", "BOTH"):
        exits.append("bb_middle")
    if bool(getattr(cfg, "st_exit", False)):
        exits.append("supertrend")
    if bool(getattr(cfg, "ema_exit", False)):
        exits.append("ema")
    if bool(getattr(cfg, "macd_exit", False)):
        exits.append("macd")
    if bool(getattr(cfg, "cvd_div_exit", False)):
        exits.append("cvd")
    if _int(cfg, "counter_exit_count", 0) > 0:
        exits.append("counter")
    if bool(getattr(cfg, "slow_sma_exit", False)):
        exits.append("slow_sma")
    if slope_exit.on(cfg):
        if slope_exit.turn_on(cfg):
            exits.append("slope_turn")
        if slope_exit.bend_pct(cfg) > 0:
            exits.append("slope_bend")
    if slope_exit.vturn_on(cfg):
        exits.append("vturn")
    if bool(getattr(cfg, "decel_exit", False)):
        exits.append("decel")
    if exit_candle.active(cfg, candle_minutes(cfg)):
        exits.append("exit_candle")
    if flow_exit.on(cfg) and flow_exit.closes(cfg):
        exits.append("flow_exit")
    if triple_exit.on(cfg):
        exits.append("triple")
    exits.extend(f"{IND}{key}" for key in indicator_lib.exit_keys(cfg))
    stop = "NONE"
    use_stop = getattr(cfg, "use_stop", None)
    if use_stop is None or bool(use_stop):
        kind = str(getattr(cfg, "stop_type", None) or "ATR").upper()
        stop = kind if kind in STOPS else "ATR"
        if stop == "ATR" and stop_plan.on(cfg):
            stop = "PLAN"
    targets: list[str] = []
    if atr_target.on(cfg):
        targets.append("atr")
    if day_target.on(cfg):
        targets.append("day_level")
    if target_net.on(cfg):
        targets.append("net")
    if fibonacci.target_on(cfg):
        targets.append("fib")
    if stop == "TSL" and tsl_mod.tsl_settings(cfg)[2] > 0:
        targets.append("tsl")
    mode = pivots.target_mode(cfg)
    if mode == "R1":
        targets.append("pivot_r1")
    elif mode == "R2":
        targets.append("pivot_r2")
    source = "STACK" if stack_entry.enabled(cfg) and stack_entry.only(cfg) else "CROSS"
    return {"entries": entries, "exits": exits, "stop": stop, "targets": targets, "source": source,
            "stack_gap": snap_gap(stack_entry.min_gap(cfg)), "stack_fresh": stack_entry.fresh_need(cfg),
            "stack_widen": _widen(stack_entry.widen_need(cfg)),
            "fib_pull": fibonacci.pull_on(cfg),
            "trade_loss_rs": trade_loss.limit(cfg)}


def settings_for_choice(choice: dict, base: dict | None = None) -> dict:
    """The BotConfig fields that make the bot trade this choice (for "Backtest this in the replay")."""
    entries = set(choice.get("entries") or [])
    exits = set(choice.get("exits") or [])
    out: dict = {}
    # Groww's chart indicators (indicator_lib.py): the ticked ones as the bot's two lists.
    out["ind_entry"] = ",".join(k for k in indicator_lib.KEYS if f"{IND}{k}" in entries)
    out["ind_exit"] = ",".join(k for k in indicator_lib.EXIT_KEYS if f"{IND}{k}" in exits)
    for name in ENTRY_CHECKS:
        if name.startswith(IND):
            continue
        if name == "gap":
            out["use_gap_long"] = out["use_gap_short"] = "gap" in entries
        elif name == "flow":
            out["flow_entry"] = "flow" in entries
        elif name == "small_colour":
            out["sc_entry"] = "small_colour" in entries
            if "small_colour" in entries and (base or {}).get("sc_minutes"):
                out["sc_minutes"] = str(base["sc_minutes"])
        elif name == "adx":
            out["use_adx_filter"] = "adx" in entries
        else:
            out[f"use_{name}"] = name in entries
    # The three-line exit: the bot's triple_exit with a medium SMA; with two lines its fast / slow pair is the SMA cross.
    triple = "triple" in exits
    out["cross_exit"] = "cross" in exits or (triple and not (base or {}).get("sma_medium"))
    out["triple_exit"] = triple and bool((base or {}).get("sma_medium"))
    band, middle = "bb_band" in exits, "bb_middle" in exits
    out["bb_exit"] = "BOTH" if band and middle else "BAND" if band else "MIDDLE" if middle else "OFF"
    out["st_exit"] = "supertrend" in exits
    out["ema_exit"] = "ema" in exits
    out["macd_exit"] = "macd" in exits
    out["cvd_div_exit"] = "cvd" in exits
    count = int((base or {}).get("counter_count") or 3)
    out["counter_exit_count"] = count if "counter" in exits else 0
    out["slow_sma_exit"] = "slow_sma" in exits
    out["slope_exit"] = "slope_turn" in exits or "slope_bend" in exits
    out["slope_turn"] = "slope_turn" in exits
    out["slope_bend_pct"] = float((base or {}).get("slope_bend_pct") or 60.0) if "slope_bend" in exits else 0.0
    out["vturn_exit"] = "vturn" in exits
    out["decel_exit"] = "decel" in exits
    out["exit_candle_minutes"] = int((base or {}).get("exit_candle_minutes") or 0) if "exit_candle" in exits else 0
    out["flow_exit"] = "flow_exit" in exits
    if "flow_exit" in exits:
        out["flow_exit_mode"] = "EXIT"
    stop = str(choice.get("stop") or "NONE").upper()
    out["use_stop"] = stop != "NONE"
    out["stop_plan"] = stop == "PLAN"
    if stop != "NONE":
        out["stop_type"] = "ATR" if stop == "PLAN" else stop
    if stop == "SMART":
        # The lab sizes the smart stop's room once, at the entry (no live re-size): the bot then does the same, so a
        # backtest of the result trades what the lab tested.
        out["smart_live"] = False
    targets = set(choice.get("targets") or [])
    out["pivot_target"] = "R1" if "pivot_r1" in targets else "R2" if "pivot_r2" in targets else "OFF"
    out["atr_target_mult"] = float((base or {}).get("atr_target_mult") or DEFAULT_ATR_TARGET) if "atr" in targets else 0.0
    out["day_target"] = "day_level" in targets
    out["target_net"] = "net" in targets
    out["fib_target"] = "fib" in targets
    out["fib_pull"] = bool(choice.get("fib_pull"))
    if base and base.get("candle_minutes"):
        out["candle_minutes"] = int(base["candle_minutes"])
    # What opens trades: the three-SMA entry alone (STACK) or the SMA cross (the three-SMA entry off).
    stack = str(choice.get("source") or "CROSS").upper() == "STACK"
    out["stack_entry"] = stack
    out["stack_only"] = stack
    if stack:
        out["stack_min_gap"] = snap_gap(choice.get("stack_gap"))
        fresh = _fresh(choice.get("stack_fresh"))
        out["stack_fresh"] = bool(fresh)
        if fresh:
            out["stack_fresh_candles"] = fresh
        widen = _widen(choice.get("stack_widen"))
        if widen:
            out["stack_widen"] = widen
        elif base and base.get("stack_widen"):
            out["stack_widen"] = int(base["stack_widen"])
    # The loss limit per trade in ₹ (trade_loss.py); 0 = off.
    out["trade_loss_rs"] = _loss_rs(choice.get("trade_loss_rs"))
    return out


def numbers_for_bot(settings: dict | None, choice: dict) -> dict:
    """The numbers the lab read (`lab_settings`) as BotConfig fields, so a bot reset to its defaults gets them back and
    the replay trades the same SMAs, stop distance, filter ranges and quantity the lab tested ("Reset the other settings
    first"). The run's quantity unless the choice set one."""
    s = settings or {}
    if not s:
        return {}
    # Every number field as the run read it (net, day target, smart stop, flow… included), then the arithmetic above.
    out: dict = {k: v for k, v in (s.get("fields") or {}).items() if v is not None}

    def put(field: str, key: str) -> None:
        if s.get(key) is not None:
            out[field] = s[key]

    for key in ("sma_fast", "sma_slow", "atr_period", "atr_multiplier", "candle_minutes", "max_trades_per_stock",
                "adx_threshold", "volume_min_ratio", "density_min_pct", "rsi_long_min", "rsi_long_max", "rsi_short_min",
                "rsi_short_max", "bb_period", "bb_std", "bb_min_width_pct", "gap_long_min", "gap_long_max", "gap_short_min",
                "gap_short_max", "candle_dir_count", "candle_dir_rule", "ema_fast", "ema_slow", "cvd_lookback",
                "cvd_div_lookback", "st_period", "st_mult", "level_line", "counter_rule", "counter_need_fast",
                "counter_min_body", "slope_lookback", "slope_turn_pct", "vturn_move_pct", "vturn_turn_pct", "vturn_within",
                "tsl_mode", "vwap_stop_atr", "fresh_rvol", "or_volume_ratio", "or_spread_pct", "flow_entry_pct",
                "flow_entry_window", "flow_exit_pct", "flow_exit_window", "plan_be_r", "plan_trail_r"):
        put(key, key)
    put("entry_cutoff_time", "entry_cutoff")
    put("square_off_time", "square_off")
    out["qty"] = int(choice.get("qty") or s.get("qty") or 1)
    macd_len = s.get("macd") or []
    for field, value in zip(("macd_fast", "macd_slow", "macd_signal"), macd_len):
        out[field] = value
    for prefix, key in (("", "tsl_points"), ("", "tsl_pcts"), ("", "tsl_atrs")):
        vals = s.get(key) or []
        unit = {"tsl_points": "points", "tsl_pcts": "pct", "tsl_atrs": "atr"}[key]
        for field, value in zip((f"tsl_sl_{unit}", f"tsl_trail_{unit}", f"tsl_target_{unit}"), vals):
            out[field] = value
    for k, v in (s.get("decel") or {}).items():
        out[f"decel_{k}"] = v
    smart = s.get("smart") or {}
    for k in ("pct", "days", "min_pct", "max_pct", "follow"):
        if k in smart:
            out[f"smart_{k}"] = smart[k]
    # The lab opens trades on SMA crosses or the three-SMA stack (stack_entry, on top of the SMA entry mode).
    out["entry_mode"] = "SMA"
    put("stack_widen", "stack_widen")
    put("stack_third", "stack_third")
    return out


# ----------------------------------------------------------------------------------------------------------------
# What the lab cannot play (owner's request: a backtest of the same bot gave other trades and nothing said why)
# ----------------------------------------------------------------------------------------------------------------

#: Numbers the lab reads through the bot's own modules (not listed by `numbers_for_bot`).
_READ_PREFIXES = ("day_target_", "target_net_", "fib_")
_READ_KEYS = frozenset({"sc_count", "sc_join", "sc_need", "sma_medium"})
#: Settings that never change a backtest's trades.
_QUIET_KEYS = frozenset({"turn_alert"})
#: A number or choice that only matters while its own switch is on: prefix → the switch field(s), any of them on.
_SWITCH_OF: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("flow_trigger_", ("flow_trigger",)),
    ("stack_pairs", ("stack_entry",)),
    ("pressure_exit_", ("pressure_exit",)),
    ("pressure_over_counter", ("pressure_exit",)),
    ("pressure_entry_", ("pressure_entry",)),
    ("pressure_flip_", ("pressure_flip",)),
    ("og_entry_exec_", ("og_entry_exec",)),
    ("og_entry_wait_", ("og_entry_wait",)),
    ("og_exit_exec_", ("og_exit_exec",)),
    ("og_exit_wait_", ("og_exit_wait",)),
    ("tq_", ("tq_entry", "tq_exit")),
    ("colour_exit_", ("colour_exit_on",)),
    ("turn_gap_", ("turn_gap_on",)),
    ("turn_", ("turn_entry",)),
    ("fade_unarm_", ("fade_unarm",)),
    ("live_sma_", ("live_sma_check",)),
    ("entry_candle_", ("entry_candle_confirm", "handoff_candle")),
    ("index_rule", ("use_index",)),
    ("macd_grow_", ("use_macd_grow",)),
    ("macd_shrink_", ("macd_shrink_exit",)),
    ("flow_exit_", ("flow_exit",)),
    ("ha_scope", ("ha_colours",)),
    ("handoff_now", ("recovery_hold", "vturn_handoff", "chop_losses")),
)
_OFF_WORDS = ("", "OFF", "NONE", "0")


def _is_on(value) -> bool:
    if isinstance(value, str):
        return value.strip().upper() not in _OFF_WORDS
    return bool(value)


def _same_value(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    return str(a if a is not None else "").strip().upper() == str(b if b is not None else "").strip().upper()


_PLAYED: frozenset[str] | None = None


def played_fields() -> frozenset[str]:
    """Every BotConfig field the lab knows: the switches of its rules and the numbers behind them."""
    global _PLAYED
    if _PLAYED is None:
        from types import SimpleNamespace

        base = {**lab_settings(SimpleNamespace()), "sma_medium": 21, "sc_minutes": "1"}
        every = {"entries": list(ENTRY_CHECKS), "exits": list(EXIT_RULES), "stop": "PLAN", "targets": list(TARGETS),
                 "source": "STACK", "stack_gap": 0.1, "stack_fresh": 3, "fib_pull": True}
        _PLAYED = frozenset(set(settings_for_choice(every, base)) | set(numbers_for_bot(base, every)) | _READ_KEYS)
    return _PLAYED


def not_played(fields: dict, defaults: dict, in_use=None) -> list[dict]:
    """The settings in `fields` (a bot's strategy fields) that are on / changed from their default and that the lab
    does not play, so a backtest of the same bot can trade differently: [{field, value}], switches first.

    `in_use(key, fields)` (backtest_compare.in_use) drops numbers whose own switch is off."""
    played = played_fields()
    out: list[dict] = []

    def add(field: str, value) -> None:
        out.append({"field": field, "value": value})

    mode = str(fields.get("entry_mode") or "SMA").upper()
    if mode != "SMA":
        add("entry_mode", mode)  # the lab opens trades on the SMA cross or the three-SMA stack only
    if str(fields.get("flow_exit_mode") or "EXIT").upper() == "CONFIRM" and _is_on(fields.get("flow_exit")):
        add("flow_exit_mode", "CONFIRM")
    if (_is_on(fields.get("use_stop", True)) and str(fields.get("stop_type") or "ATR").upper() == "SMART"
            and _is_on(fields.get("smart_live", True))):
        add("smart_live", True)  # the lab sizes the room at the entry only
    stop = str(fields.get("stop_type") or "ATR").upper()
    if _is_on(fields.get("use_stop", True)) and stop not in STOPS:
        add("stop_type", stop)
    if _is_on(fields.get("stack_entry")) and not _is_on(fields.get("stack_only")):
        add("stack_only", False)  # the lab plays the cross or the stack, never both
    for field in sorted(fields):
        if field in played or field in _QUIET_KEYS or field.startswith(_READ_PREFIXES) or field not in defaults:
            continue
        value = fields[field]
        if value is None or _same_value(value, defaults[field]):
            continue
        switch = next((sw for prefix, sw in _SWITCH_OF if field.startswith(prefix) and field not in sw), None)
        if switch is not None and not any(_is_on(fields.get(name)) for name in switch):
            continue
        if in_use is not None and not in_use(field, fields):
            continue
        add(field, value)
    out.sort(key=lambda r: (r["field"] != "entry_mode", not isinstance(r["value"], bool), r["field"]))
    return out


def not_played_all(fields: dict, stock_fields: dict[str, dict], defaults: dict, in_use=None) -> list[dict]:
    """`not_played` for the bot's shared settings plus each stock's own: a setting only some stocks have on carries
    `stocks` (their names)."""
    rows = [{**r, "stocks": []} for r in not_played(fields, defaults, in_use)]
    seen = {r["field"] for r in rows}
    extra: dict[str, dict] = {}
    for symbol in sorted(stock_fields):
        own = stock_fields[symbol] or {}
        if not own:
            continue
        for r in not_played({**fields, **own}, defaults, in_use):
            if r["field"] in seen:
                continue
            extra.setdefault(r["field"], {**r, "stocks": []})["stocks"].append(symbol)
    return rows + list(extra.values())


# ----------------------------------------------------------------------------------------------------------------
# Candle cache
# ----------------------------------------------------------------------------------------------------------------


def _data_dir() -> Path:
    explicit = os.environ.get("STRATEGY_LAB_DIR", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///") :]).parent / "strategy_lab"
    return Path("strategy_lab")


def _cache_dir() -> Path:
    return _data_dir() / "candles"


def _cache_file(symbol: str, day: dt.date) -> Path:
    # A US stock's days (session_clock.US, New York dates) sit under "US-<ticker>", apart from any NSE name.
    folder = symbol.upper() if session_clock.is_nse() else f"{session_clock.current().name}-{symbol.upper()}"
    return _cache_dir() / folder / f"{day.isoformat()}.json.gz"


_COLUMNS = ("ts", "open", "high", "low", "close", "volume")


def _write_day(path: Path, part: pd.DataFrame) -> None:
    """One day's candles as gzip JSON columns (plain numbers, no pickle)."""
    data = {name: pd.to_numeric(part[name], errors="coerce").tolist() if name in part.columns else [] for name in _COLUMNS}
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as fh:
        json.dump(data, fh)


def _read_day(path: Path) -> pd.DataFrame:
    with gzip.open(path, "rt") as fh:
        data = json.load(fh)
    frame = pd.DataFrame({name: data.get(name) or [] for name in _COLUMNS})
    if len(frame):
        frame["ts"] = frame["ts"].astype("int64")
    return frame


def _split_days(frame: pd.DataFrame) -> dict[dt.date, pd.DataFrame]:
    if frame is None or getattr(frame, "empty", True) or "ts" not in frame.columns:
        return {}
    days = pd.to_datetime(frame["ts"], unit="s", utc=True).dt.tz_convert(session_clock.tz()).dt.date
    return {day: part.reset_index(drop=True) for day, part in frame.groupby(days.values)}


async def load_tape(symbol: str, first: dt.date, last: dt.date, fetch, today: dt.date | None = None) -> pd.DataFrame:
    """The stock's 1-minute candles for [first, last], from the day cache; the missing days downloaded once.

    `fetch(symbol, start, end)` downloads (candle_history.fetch_frame). Only days before `today` are cached."""
    clock = session_clock.current()
    zone = clock.tz
    today = today or dt.datetime.now(zone).date()
    wanted = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
    # Reading, writing and joining the gzip day files runs in a worker thread, so a long test never stalls the
    # event loop the bots and every page share.
    parts, missing = await asyncio.to_thread(_read_cached_days, symbol, wanted, today)
    if missing:
        # NSE: 09:00 to 15:30 IST; a US read (session_clock.US): 09:15 to 16:00 New York time.
        first_at = dt.time(9, 0) if clock is session_clock.NSE else (
            dt.datetime.combine(missing[0], clock.open) - dt.timedelta(minutes=15)).time()
        start = dt.datetime.combine(missing[0], first_at, tzinfo=zone)
        # Never ask Groww for minutes that have not happened yet (today during the session).
        end = dt.datetime.combine(missing[-1], SESSION_END if clock is session_clock.NSE else clock.close, tzinfo=zone)
        now = dt.datetime.now(zone).replace(second=0, microsecond=0)
        if missing[-1] == now.date():
            end = min(end, now)
        if end <= start:
            return await asyncio.to_thread(_join_days, parts, wanted)
        got = await fetch(symbol, start, end)
        await asyncio.to_thread(_store_missing_days, symbol, got, missing, today, parts)
    return await asyncio.to_thread(_join_days, parts, wanted)


#: An empty weekday file this recent is read again from Groww: it may be a failed or cut-short download saved as
#: "no candles" (owner's case: a replay of 30 Nov - 2 Dec said Groww had no candles). A real holiday costs one
#: small extra request while it is this recent.
RECHECK_EMPTY_DAYS = 14


def _read_cached_days(symbol: str, wanted: list[dt.date], today: dt.date) -> tuple[dict[dt.date, pd.DataFrame], list[dt.date]]:
    parts: dict[dt.date, pd.DataFrame] = {}
    missing: list[dt.date] = []
    for day in wanted:
        path = _cache_file(symbol, day)
        if day < today and path.is_file():
            try:
                part = _read_day(path)
            except (OSError, ValueError, KeyError):  # a bad file is downloaded again
                part = None
            recent_blank = (
                part is not None and part.empty and day.weekday() < 5 and (today - day).days <= RECHECK_EMPTY_DAYS
            )
            if part is not None and not recent_blank:
                parts[day] = part
                continue
        missing.append(day)
    return parts, missing


def _store_missing_days(symbol: str, got, missing: list[dt.date], today: dt.date, parts: dict) -> None:
    got_days = _split_days(got)
    for day in missing:
        part = got_days.get(day, pd.DataFrame(columns=list(_COLUMNS)))
        parts[day] = part
        # A download with no candles at all is never saved as "no candles" for its weekdays: it may be a failed
        # answer, and a saved empty day would never be asked for again.
        if not got_days and day.weekday() < 5:
            continue
        if day < today:
            try:
                _write_day(_cache_file(symbol, day), part)
            except (OSError, ValueError) as exc:
                log.warning("strategy lab: could not cache %s %s: %s", symbol, day, exc)


def _join_days(parts: dict, wanted: list[dt.date]) -> pd.DataFrame:
    frames = [parts[d] for d in wanted if d in parts and len(parts[d])]
    if not frames:
        return pd.DataFrame(columns=list(_COLUMNS))
    tape = pd.concat(frames, ignore_index=True)
    return tape.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


# ----------------------------------------------------------------------------------------------------------------
# One stock: indicators, base trades, answers
# ----------------------------------------------------------------------------------------------------------------


def _day_of(ts: np.ndarray) -> np.ndarray:
    return session_clock.day_of(ts)


def _minute_of_day(ts: int) -> int:
    return int(((ts + session_clock.offset(int(ts))) % 86400) // 60)


#: A US read's money per trade when none is given: whole shares of this many dollars (the US desk's own default).
US_DOLLARS = 1000.0


def is_us() -> bool:
    return session_clock.current() is session_clock.US


#: Rules the lab cannot answer for US stocks: they read NSE's own clock (the 09:15-09:30 opening range, the smart stop's
#: and the day level's IST sessions, the fresh trend's opening volume) or Groww's executed volume. Their answers are left
#: out of a US run's trades, so the page greys them and the search skips them.
US_OFF = frozenset({
    "entry:fresh", "entry:or_volume", "entry:or_vwap", "entry:or_spread", "entry:or_break", "entry:flow",
    "exit:flow_exit", "stop:SMART", "stop:PLAN", "target:day_level",
})


def _round(symbol: str, price: float) -> float:
    """The nearest order price: Groww's tick for an NSE stock, a cent for a US stock."""
    if is_us():
        return round(float(price), 2) if price is not None and np.isfinite(price) else float("nan")
    return round_price(symbol, price)


def _session_times(s: dict) -> tuple[int, int, int]:
    """(first entry, entry cut-off, square-off) in minutes of the session's day. NSE: 09:20 and the bot's own times. A
    US read keeps the same distances: five minutes after the open, and the cut-off / square-off as far before the 16:00
    close as the bot's are before 15:30 (15:00 / 15:15 → 15:30 / 15:45 New York time)."""
    first = _time_minutes(FIRST_ENTRY)
    cutoff = _time_minutes(_hhmm(s["entry_cutoff"], "15:00"))
    square = _time_minutes(_hhmm(s["square_off"], "15:15"))
    clock = session_clock.current()
    if clock is session_clock.NSE:
        return first, cutoff, square
    nse = session_clock.NSE
    to_open = (clock.open_sec - nse.open_sec) // 60
    to_close = (clock.close_sec - nse.close_sec) // 60
    return first + to_open, cutoff + to_close, square + to_close


def entry_shift() -> int:
    """Minutes the Strategy lab's "Enter between" times move for the session (they are NSE times; a US read moves them
    by the gap between the two opens, 09:20 → 09:35 New York time)."""
    clock = session_clock.current()
    return (clock.open_sec - session_clock.NSE.open_sec) // 60


def _time_minutes(value: dt.time) -> int:
    return value.hour * 60 + value.minute


def _rows_from_entry(ts: np.ndarray, entry_ts: int) -> int:
    return int(np.searchsorted(ts, entry_ts, side="left"))


def _volume_ok(rich: pd.DataFrame, i: int, lookback: int, ratio: float) -> bool:
    current, average, _ = minute_volume_stats(rich.iloc[: i + 1], lookback)
    if current is None or average is None or average <= 0:
        return False
    return current >= ratio * average


def _candle_dir_ok(rich: pd.DataFrame, i: int, side: str, count: int, rule: str) -> bool:
    return not _direction_reason(rich.iloc[max(0, i - count - 2) : i + 1], side, count, rule)


@dataclass
class _Series:
    ts: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    fast: np.ndarray
    slow: np.ndarray
    atr: np.ndarray
    adx: np.ndarray
    rsi: np.ndarray
    vwap: np.ndarray
    bb_mid: np.ndarray
    bb_up: np.ndarray
    bb_lo: np.ndarray
    ema_hist: np.ndarray
    macd_hist: np.ndarray
    cvd: np.ndarray
    st_trend: np.ndarray
    st_line: np.ndarray
    gap: np.ndarray
    slope: np.ndarray
    day: np.ndarray
    counter_long: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    counter_short: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    cvd_div_long: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    cvd_div_short: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=bool))
    #: Groww's chart indicators (indicator_lib.read): key → (bullish per candle, bearish per candle)
    ind: dict = field(default_factory=dict)
    #: the same, only on the candle a reading turns that way (it was not that way on the candle before)
    ind_turn: dict = field(default_factory=dict)


def _build_series(rich: pd.DataFrame, s: dict) -> _Series:
    close = pd.to_numeric(rich["close"], errors="coerce")
    bb_mid, bb_up, bb_lo = bollinger(close, s["bb_period"], s["bb_std"])
    ef, es = ema_filter.emas(rich, s["ema_fast"], s["ema_slow"])
    _, _, m_hist = macd.series(rich, *s["macd"])
    st_line, st_trend = supertrend.compute(rich, s["st_period"], s["st_mult"])
    sma = close.rolling(s["sma_fast"]).mean()
    back = s["slope_lookback"]
    slope = (sma - sma.shift(back)) / sma.shift(back) * 100.0 / back
    fast = rich["sma_fast"].to_numpy(dtype=float)
    slow = rich["sma_slow"].to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        gap = np.where(slow != 0, (fast - slow) / slow * 100.0, np.nan)
    ts = rich["ts"].to_numpy(dtype="int64")
    out = _Series(
        ts=ts,
        open=rich["open"].to_numpy(dtype=float),
        high=rich["high"].to_numpy(dtype=float),
        low=rich["low"].to_numpy(dtype=float),
        close=close.to_numpy(dtype=float),
        fast=fast,
        slow=slow,
        atr=rich["atr_14"].to_numpy(dtype=float),
        adx=rich["adx_14"].to_numpy(dtype=float),
        rsi=rsi_wilder(close, s["rsi_period"]).to_numpy(dtype=float),
        vwap=session_vwap_series(rich).to_numpy(dtype=float),
        bb_mid=bb_mid.to_numpy(dtype=float),
        bb_up=bb_up.to_numpy(dtype=float),
        bb_lo=bb_lo.to_numpy(dtype=float),
        ema_hist=(ef - es).to_numpy(dtype=float),
        macd_hist=m_hist.to_numpy(dtype=float),
        cvd=cum_delta.series(rich).to_numpy(dtype=float),
        st_trend=np.array([0 if t is None else int(t) for t in st_trend], dtype=int),
        st_line=np.array([np.nan if v is None else float(v) for v in st_line], dtype=float),
        gap=gap,
        slope=slope.to_numpy(dtype=float),
        day=_day_of(ts),
    )
    out.counter_long, out.counter_short = _counter_flags(out, rich, s)
    out.cvd_div_long, out.cvd_div_short = _cvd_divergence_flags(out, s["cvd_div_lookback"])
    out.ind = indicator_lib.read(rich)
    out.ind_turn = {k: tuple(v & ~np.r_[False, v[:-1]] for v in pair) for k, pair in out.ind.items()}
    return out


def _counter_flags(x: _Series, rich: pd.DataFrame, s: dict) -> tuple[np.ndarray, np.ndarray]:
    """Per candle: the last N candles all went against a long (red / falling) or against a short (green / rising)."""
    n, rule, fast, body = s["counter_count"], s["counter_rule"], s["counter_need_fast"], s["counter_min_body"]
    opened = rich["open"].to_numpy(dtype=float)
    colour = np.sign(x.close - opened)
    step = np.r_[np.nan, np.diff(x.close)]

    def run(sign: float) -> np.ndarray:
        ok = np.ones(len(x.close), dtype=bool)
        if rule in ("COLOUR", "BOTH"):
            ok &= colour == sign
        if rule in ("CLOSES", "BOTH"):
            ok &= np.sign(step) == sign
        if body > 0:
            ok &= np.abs(x.close - opened) >= body * x.atr
        out = ok.copy()
        for k in range(1, n):
            shifted = np.r_[np.zeros(k, dtype=bool), ok[:-k]]
            out &= shifted
        if fast:
            out &= (x.close - x.fast) * sign > 0
        return out

    # Against a long = a run downwards (sign −1); against a short = upwards.
    return run(-1.0), run(1.0)


def _cvd_divergence_flags(x: _Series, n: int) -> tuple[np.ndarray, np.ndarray]:
    """Per candle (same session, after at least 2 candles): a new high with the delta below its value at the earlier
    high (a long's divergence), and the mirror on lows."""
    size = len(x.close)
    long_flag = np.zeros(size, dtype=bool)
    short_flag = np.zeros(size, dtype=bool)
    for j in range(1, size):
        start = j - n
        if start < 0:
            start = 0
        # same IST session only
        while start < j and x.day[start] != x.day[j]:
            start += 1
        if start >= j:
            continue
        highs = x.high[start:j]
        lows = x.low[start:j]
        if np.all(np.isnan(highs)):
            continue
        at = int(np.nanargmax(highs))
        if x.high[j] > highs[at] and x.cvd[j] < x.cvd[start + at]:
            long_flag[j] = True
        at = int(np.nanargmin(lows))
        if x.low[j] < lows[at] and x.cvd[j] > x.cvd[start + at]:
            short_flag[j] = True
    return long_flag, short_flag


def _entry_checks(x: _Series, rich: pd.DataFrame, i: int, side: str, s: dict, lv: dict | None) -> dict[str, bool]:
    """Every entry check's answer at signal candle `i` (True = it agrees), the bot's arithmetic on closed candles."""
    long = side == "LONG"
    close = x.close[i]
    out: dict[str, bool] = {}
    v = x.vwap[i]
    out["vwap"] = bool(np.isfinite(v) and (close >= v if long else close <= v))
    out["volume"] = _volume_ok(rich, i, s["volume_lookback"], s["volume_min_ratio"])
    span = x.high[i] - x.low[i]
    density = 0.0 if span <= 0 else abs(close - x.open[i]) / span * 100
    out["density"] = bool(density + 1e-9 >= s["density_min_pct"])
    r = x.rsi[i]
    lo, hi = (s["rsi_long_min"], s["rsi_long_max"]) if long else (s["rsi_short_min"], s["rsi_short_max"])
    out["rsi"] = bool(np.isfinite(r) and lo <= r <= hi)
    m, u, b = x.bb_mid[i], x.bb_up[i], x.bb_lo[i]
    if np.isfinite(m) and np.isfinite(u) and np.isfinite(b) and m > 0:
        width = (u - b) / m * 100
        squeeze = s["bb_min_width_pct"] > 0 and width < s["bb_min_width_pct"]
        stretched = close > u if long else close < b
        out["bollinger"] = not (squeeze or stretched)
    else:
        out["bollinger"] = False
    g = x.gap[i]
    glo, ghi = (s["gap_long_min"], s["gap_long_max"]) if long else (s["gap_short_min"], s["gap_short_max"])
    out["gap"] = bool(np.isfinite(g) and glo <= ghi and glo <= g <= ghi)
    out["candle_dir"] = _candle_dir_ok(rich, i, side, s["candle_dir_count"], s["candle_dir_rule"])
    e = x.ema_hist[i]
    out["ema"] = bool(i + 1 >= max(s["ema_fast"], s["ema_slow"]) and np.isfinite(e) and (e > 0 if long else e < 0))
    mh = x.macd_hist[i]
    out["macd"] = bool(i + 1 >= max(s["macd"][0], s["macd"][1]) + s["macd"][2] and np.isfinite(mh) and (mh > 0 if long else mh < 0))
    # cumulative delta: risen over the last n candles of this session (since the open when fewer)
    n = s["cvd_lookback"]
    first = i
    while first > 0 and x.day[first - 1] == x.day[i]:
        first -= 1
    have = i - first + 1
    before = x.cvd[i - n] if have > n else 0.0
    change = x.cvd[i] - before
    out["cvd"] = bool(change > 0 if long else change < 0)
    t = x.st_trend[i]
    out["supertrend"] = bool(t == (1 if long else -1))
    out["level"] = _level_ok(x, i, side, s, lv)
    a = x.adx[i]
    out["adx"] = bool(np.isfinite(a) and a >= s["adx_threshold"])
    for key, sides in x.ind.items():
        out[f"{IND}{key}"] = bool(sides[0 if long else 1][i])
    return out


def _level_ok(x: _Series, i: int, side: str, s: dict, lv: dict | None) -> bool:
    line = s["level_line"]
    close = x.close[i]
    long = side == "LONG"
    if line == "BB_MIDDLE":
        value = x.bb_mid[i]
    elif line == "BB_UPPER":
        value = x.bb_up[i] if long else x.bb_lo[i]
    elif line == "PIVOT_P":
        value = lv["p"] if lv else np.nan
    else:
        value = (lv["r1"] if long else lv["s1"]) if lv else np.nan
    if not np.isfinite(value):
        return False
    return bool(close > value if long else close < value)


def _fill_after(x: _Series, j: int, square_ts: int) -> tuple[int, float] | None:
    """The bot acts on candle j's close at the next candle's open, on the same day and before the square-off."""
    k = j + 1
    if k >= len(x.ts) or x.day[k] != x.day[j] or x.ts[k] >= square_ts:
        return None
    return int(x.ts[k]), float(x.open[k])


def _exit_candidates(x: _Series, e: int, side: str, s: dict, square_ts: int, rich: pd.DataFrame) -> dict[str, list | None]:
    """For each exit rule, the first candle at or after entry candle `e` on which it fires, as [ts, price] of the fill."""
    long = side == "LONG"
    sign = 1.0 if long else -1.0
    out: dict[str, list | None] = {name: None for name in EXIT_RULES}
    last = e
    while last + 1 < len(x.ts) and x.day[last + 1] == x.day[e]:
        last += 1
    rng = range(e, last + 1)

    def first(flags) -> list | None:
        for j in rng:
            if flags(j):
                fill = _fill_after(x, j, square_ts)
                return list(fill) if fill else None
        return None

    diff = x.fast - x.slow
    out["cross"] = first(lambda j: np.isfinite(diff[j]) and np.isfinite(diff[j - 1]) and ((diff[j - 1] >= 0 > diff[j]) if long else (diff[j - 1] <= 0 < diff[j])))
    out["bb_band"] = first(lambda j: np.isfinite(x.bb_up[j]) and (x.close[j] >= x.bb_up[j] if long else x.close[j] <= x.bb_lo[j]))
    armed = False

    def middle(j: int) -> bool:
        nonlocal armed
        m = x.bb_mid[j]
        if not np.isfinite(m):
            return False
        if armed and ((x.close[j] < m) if long else (x.close[j] > m)):
            return True
        armed = armed or ((x.close[j] > m) if long else (x.close[j] < m))
        return False

    out["bb_middle"] = first(middle)
    out["supertrend"] = first(lambda j: j > 0 and x.st_trend[j] != 0 and x.st_trend[j - 1] != 0 and x.st_trend[j] != x.st_trend[j - 1] and x.st_trend[j] == (-1 if long else 1))
    need_ema = max(s["ema_fast"], s["ema_slow"])
    out["ema"] = first(lambda j: j + 1 >= need_ema and j > 0 and np.isfinite(x.ema_hist[j]) and ((x.ema_hist[j - 1] >= 0 > x.ema_hist[j]) if long else (x.ema_hist[j - 1] <= 0 < x.ema_hist[j])))
    need_macd = max(s["macd"][0], s["macd"][1]) + s["macd"][2]
    out["macd"] = first(lambda j: j + 1 >= need_macd and j > 0 and np.isfinite(x.macd_hist[j]) and ((x.macd_hist[j - 1] >= 0 > x.macd_hist[j]) if long else (x.macd_hist[j - 1] <= 0 < x.macd_hist[j])))
    div = x.cvd_div_long if long else x.cvd_div_short
    out["cvd"] = first(lambda j: bool(div[j]))
    n = s["counter_count"]
    counter = x.counter_long if long else x.counter_short
    out["counter"] = first(lambda j: j - e + 1 >= n and bool(counter[j]))
    out["slow_sma"] = first(lambda j: np.isfinite(x.slow[j]) and ((x.close[j] < x.slow[j]) if long else (x.close[j] > x.slow[j])))
    # SMA 9 slope exits: the same judges the bot runs, one state per rule.
    turn_cfg = SimpleNamespace(slope_turn=True, slope_bend_pct=0.0, slope_turn_pct=s["slope_turn_pct"])
    bend_cfg = SimpleNamespace(slope_turn=False, slope_bend_pct=s["slope_bend_pct"], slope_turn_pct=s["slope_turn_pct"])
    v_cfg = SimpleNamespace(vturn_move_pct=s["vturn_move_pct"], vturn_turn_pct=s["vturn_turn_pct"], vturn_within=s["vturn_within"])
    judges = {
        "slope_turn": lambda v, st: slope_exit.judge(side, v, st, turn_cfg),
        "slope_bend": lambda v, st: slope_exit.judge(side, v, st, bend_cfg),
        "vturn": lambda v, st: slope_exit.judge_vturn(side, v, st, v_cfg),
    }
    states: dict[str, dict] = {name: {} for name in judges}
    pending = set(judges)
    for j in rng:
        value = x.slope[j]
        if not np.isfinite(value) or not pending:
            continue
        for name in list(pending):
            if judges[name](float(value), states[name]):
                fill = _fill_after(x, j, square_ts)
                out[name] = list(fill) if fill else None
                pending.discard(name)
    out["decel"] = _decel_candidate(x, rich, e, last, side, s, square_ts)
    out["triple"] = _triple_candidate(rich, e, last, side, s, square_ts, x)
    # Groww's chart indicators: the first candle on which one turns against the trade (not against it the candle before).
    for key in indicator_lib.EXIT_KEYS:
        sides = x.ind_turn.get(key)
        if sides is None:
            continue
        hits = np.flatnonzero(sides[1 if long else 0][e : last + 1])
        fill = _fill_after(x, e + int(hits[0]), square_ts) if len(hits) else None
        out[f"{IND}{key}"] = list(fill) if fill else None
    return out


def _triple_pair(s: dict) -> tuple[int, int]:
    """The two shorter lines the three-line exit reads: the bot's fast / medium SMA, else the two shortest of the
    three-SMA entry's lines (with no medium SMA that is fast / slow, the same as the SMA cross)."""
    medium = s.get("sma_medium")
    if medium:
        return int(s["sma_fast"]), int(medium)
    lines = sorted(int(n) for n in (s.get("stack_lines") or [s["sma_fast"], s["sma_slow"]]))
    return lines[0], lines[1]


def _triple_candidate(rich: pd.DataFrame, e: int, last: int, side: str, s: dict, square_ts: int, x: _Series) -> list | None:
    """triple_exit.crossed_against on each candle closed from the entry candle on: the first on which the fast SMA
    crossed the middle one against the trade, filled at the next candle's open."""
    a, b = _triple_pair(s)
    close = pd.to_numeric(rich["close"], errors="coerce")
    fast = close.rolling(a).mean().to_numpy(dtype=float)
    mid = close.rolling(b).mean().to_numpy(dtype=float)
    long = side == "LONG"
    for j in range(max(e, 1), last + 1):
        f0, f1, m0, m1 = fast[j - 1], fast[j], mid[j - 1], mid[j]
        if not all(np.isfinite(v) for v in (f0, f1, m0, m1)):
            continue
        if (long and f0 >= m0 and f1 < m1) or (not long and f0 <= m0 and f1 > m1):
            fill = _fill_after(x, j, square_ts)
            return list(fill) if fill else None
    return None


def _decel_candidate(x: _Series, rich: pd.DataFrame, e: int, last: int, side: str, s: dict, square_ts: int) -> list | None:
    start = max(0, e - 400)
    part = rich.iloc[start : last + 1].reset_index(drop=True)
    if len(part) < s["sma_fast"] + 14:
        return None
    cfg = SimpleNamespace(**{f"decel_{k}": v for k, v in s["decel"].items()})
    try:
        flags = early_warning(part, side, e - start, cfg, s["sma_fast"])["early_warning_exit"].to_numpy()
    except Exception:  # noqa: BLE001
        return None
    for j in range(e, last + 1):
        if flags[j - start]:
            fill = _fill_after(x, j, square_ts)
            return list(fill) if fill else None
    return None


def _loss_steps(tape_ts, tape_open, tape_high, tape_low, m0: int, m_end: int, side: str, entry: float) -> list[list]:
    """The loss limit per trade (trade_loss.py) for any ₹ amount and quantity later: each minute from the entry on
    which the trade's worst move against it (points, the minute's low for a buy / high for a sell) grew past every
    minute before, as [minute ts, points against at that minute's open, worst points against in that minute]. The
    limit of ₹L at qty q closes on the first step whose worst reaches L / q, filled at that level, or at the open when
    the minute opened already past it (a gap)."""
    long = side == "LONG"
    out: list[list] = []
    seen = 0.0
    for m in range(m0, m_end):
        worst = (entry - float(tape_low[m])) if long else (float(tape_high[m]) - entry)
        if worst > seen + 1e-9:
            seen = worst
            at_open = (entry - float(tape_open[m])) if long else (float(tape_open[m]) - entry)
            out.append([int(tape_ts[m]), round(at_open, 4), round(worst, 4)])
    return out


def _loss_hit(t: dict, rs: float, qty: int) -> tuple[int, float] | None:
    """The loss limit's exit on a base trade: the first minute its open loss reached ₹`rs` at `qty`, and the fill."""
    steps = t.get("loss_steps")
    if rs <= 0 or qty <= 0 or not steps:
        return None
    pts = rs / qty
    sign = 1.0 if t["side"] == "LONG" else -1.0
    for ts, at_open, worst in steps:
        if worst >= pts - 1e-9:
            return int(ts), float(t["entry_price"]) - sign * max(pts, float(at_open))
    return None


def _loss_rs(value) -> float:
    try:
        return round(max(0.0, min(trade_loss.MAX_RS, float(value or 0))), 2)
    except (TypeError, ValueError):
        return 0.0


def _stop_walk(
    tape_ts: np.ndarray, tape_high: np.ndarray, tape_low: np.ndarray, m0: int, m_end: int, side: str, level_at
) -> tuple[int, float] | None:
    """Walk the 1-minute candles from `m0` (the entry minute) to `m_end` (exclusive): the first minute the stop is
    hit. `level_at(m)` gives the stop level in force at the start of minute m (None = no stop yet). The stop in
    force when a minute starts is judged on that minute's low / high (the cautious order: hit before trailing)."""
    long = side == "LONG"
    for m in range(m0, m_end):
        level = level_at(m)
        if level is None or not np.isfinite(level):
            continue
        if (long and tape_low[m] <= level) or (not long and tape_high[m] >= level):
            return int(tape_ts[m]), float(level)
    return None


def _target_walk(tape_ts, tape_high, tape_low, m0: int, m_end: int, side: str, level: float) -> tuple[int, float] | None:
    long = side == "LONG"
    for m in range(m0, m_end):
        if (long and tape_high[m] >= level) or (not long and tape_low[m] <= level):
            return int(tape_ts[m]), float(level)
    return None


def analyze_stock(symbol: str, tape: pd.DataFrame | None, cfg, days: list[dt.date]) -> tuple[list[dict], dict]:
    """The stock's base trades with every rule's answer, and the settings they were read with."""
    s = lab_settings(cfg)
    empty: tuple[list[dict], dict] = ([], s)
    if tape is None or getattr(tape, "empty", True) or len(tape) < s["sma_slow"] * s["candle_minutes"] + 5:
        return empty
    tape = tape.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    minutes = s["candle_minutes"]
    frame = resample(tape, minutes) if minutes > 1 else tape
    if frame is None or len(frame) < s["sma_slow"] + 3:
        return empty
    rich = indicators.enrich(frame.reset_index(drop=True), s["sma_fast"], s["sma_slow"], s["atr_period"])
    x = _build_series(rich, s)
    t_ts = tape["ts"].to_numpy(dtype="int64")
    t_open = tape["open"].to_numpy(dtype=float)
    t_high = tape["high"].to_numpy(dtype=float)
    t_low = tape["low"].to_numpy(dtype=float)
    t_close = tape["close"].to_numpy(dtype=float)
    t_day = _day_of(t_ts)
    zone = session_clock.tz()
    wanted = {int(_day_of(int(dt.datetime.combine(d, dt.time(12, 0), tzinfo=zone).timestamp()))) for d in days}
    first_entry, cutoff, square = _session_times(s)
    diff = x.fast - x.slow
    trades: list[dict] = []
    pivot_cache: dict[int, dict | None] = {}
    xc_cache: dict[int, pd.DataFrame | None] = {}
    or_cache: dict[tuple, bool] = {}
    day_hl = _day_highs_lows(t_ts, t_high, t_low, t_day)
    day_list = np.unique(t_day)
    signals: list[tuple[int, str, str, list[float] | None]] = []
    for i in range(1, len(x.ts) - 1):
        a, b = diff[i - 1], diff[i]
        if not (np.isfinite(a) and np.isfinite(b)):
            continue
        if a <= 0 < b:
            signals.append((i, "LONG", "cross", None))
        elif a >= 0 > b:
            signals.append((i, "SHORT", "cross", None))
    ages: dict[int, int] = {}
    for i, side, steps, age in _stack_signals(rich, s):
        if i < len(x.ts) - 1:
            signals.append((i, side, "stack", steps))
            ages[i] = age
    signals.sort(key=lambda sig: (sig[0], sig[2]))
    for i, side, source, gap_steps in signals:
        if x.day[i] not in wanted:
            continue
        e = i + 1
        if x.day[e] != x.day[i]:
            continue
        entry_min = _minute_of_day(int(x.ts[e]))
        if entry_min < first_entry or entry_min >= cutoff:
            continue
        atr = x.atr[i]
        if not np.isfinite(atr) or atr <= 0:
            continue
        entry_ts = int(x.ts[e])
        entry = float(x.open[e])
        day_key = int(x.day[i])
        day_date = session_clock.local_date(entry_ts)
        if day_key not in pivot_cache:
            pivot_cache[day_key] = pivots.levels(tape, day_date)
        lv = pivot_cache[day_key]
        # 1-minute walk bounds: the entry minute up to the square-off minute of that day.
        m0 = int(np.searchsorted(t_ts, entry_ts, side="left"))
        m_sq = _square_minute(t_ts, t_day, m0, day_key, square)
        if m0 >= m_sq:
            continue
        checks = _entry_checks(x, rich, i, side, s, lv)
        checks.update(_extra_checks(symbol, cfg, s, tape, rich, e, side, entry_ts, minutes, or_cache, m0))
        checks["fib"] = fibonacci.entry_reason(rich.iloc[: e + 1], side, cfg) is None
        # Wait for a Fibonacci pullback: with a swing the bot waits at the level instead of entering now; the lab keeps
        # both entries ("plain" now, "pull" at the level, when it filled) and evaluate picks one by the choice.
        plan = fibonacci.pull_plan(rich.iloc[: e + 1], side, cfg)
        pulled = _fib_fill(plan, x, diff, e, side, symbol, t_ts, t_open, t_high, t_low, m0, m_sq, minutes * 60, cutoff, cfg) if plan else None
        entries = [(entry_ts, entry, e, "plain" if plan else "both")]
        if pulled is not None:
            entries.append((*pulled, "pull"))
        for entry_ts, entry, e_at, fib_role in entries:
            got = _base_trade(
                symbol, cfg, s, tape, rich, x, i, e_at, side, source, gap_steps, ages, entry_ts, entry, atr, day_key,
                day_date, lv, checks, t_ts, t_open, t_high, t_low, t_close, t_day, day_hl, day_list, xc_cache, square, minutes,
            )
            if got is not None:
                got["fib_role"] = fib_role
                trades.append(got)
    if is_us():
        s["market"] = "US"
        dollars = float(getattr(cfg, "us_dollars", None) or US_DOLLARS)
        s["us_dollars"] = dollars
        for t in trades:
            _drop_us_off(t)
            t["qty"] = max(1, int(dollars // float(t["entry_price"]))) if t["entry_price"] > 0 else 1
    return trades, s


def _drop_us_off(t: dict) -> None:
    """Leave the answers the lab cannot give for a US stock out of its base trade (US_OFF), and size it in dollars."""
    for rule in US_OFF:
        kind, name = rule.split(":", 1)
        box = {"entry": "checks", "exit": "exits", "stop": "stops", "target": "targets"}[kind]
        (t.get(box) or {}).pop(name, None)


def _square_minute(t_ts, t_day, m0: int, day_key: int, square: int) -> int:
    """The index of the day's square-off minute (or one past the day's last minute), walking from `m0`."""
    m_sq = m0
    while m_sq < len(t_ts) and t_day[m_sq] == day_key and _minute_of_day(int(t_ts[m_sq])) < square:
        m_sq += 1
    return m_sq


def _fib_fill(plan, x, diff, e: int, side: str, symbol: str, t_ts, t_open, t_high, t_low, m0: int, m_sq: int,
              span: int, cutoff: int, cfg) -> tuple[int, float, int] | None:
    """The Fibonacci pullback order's fill (fibonacci.py, as `StrategyEngine._watch_pullbacks` plays it on each minute):
    (fill ts, fill price, index of the bot candle it filled in), or None when it was dropped: the price broke the
    swing's start, the SMAs crossed against the signal on a candle closed after it, `fib_pull_candles` more candles
    closed, or the entry cut-off came. A minute that opens past the level fills at its open."""
    limit = _round(symbol, plan[0])
    invalid = float(plan[1])
    long = side == "LONG"
    signal_ts = int(x.ts[e - 1])
    # tall_pullback.expired: dropped once the candle `fib_pull_candles` after the signal candle has closed
    expire_ts = signal_ts + (fibonacci.pull_candles(cfg) + 1) * span
    for m in range(m0, m_sq):
        ts = int(t_ts[m])
        if ts >= expire_ts or _minute_of_day(ts) >= cutoff:
            return None
        k = int(np.searchsorted(x.ts, ts, side="right")) - 1  # the bot candle this minute is in
        # a candle closed after the signal on which the SMAs are against it cancels the order
        for j in range(e, k):
            if np.isfinite(diff[j]) and ((diff[j] < 0) if long else (diff[j] > 0)):
                return None
        o, hi, lo = float(t_open[m]), float(t_high[m]), float(t_low[m])
        if (long and o < invalid) or (not long and o > invalid):
            return None
        if (long and o <= limit) or (not long and o >= limit):
            return ts, o, k
        if (long and lo <= limit) or (not long and hi >= limit):
            # the level, unless the same minute broke the swing's start first (the cautious order: dropped)
            if (long and lo < invalid) or (not long and hi > invalid):
                return None
            return ts, float(limit), k
        if (long and lo < invalid) or (not long and hi > invalid):
            return None
    return None


def _base_trade(symbol, cfg, s, tape, rich, x, i, e, side, source, gap_steps, ages, entry_ts, entry, atr, day_key,
                day_date, lv, checks, t_ts, t_open, t_high, t_low, t_close, t_day, day_hl, day_list, xc_cache, square,
                minutes) -> dict | None:
    """One base trade entered at `entry` / `entry_ts` inside bot candle `e` (the signal on candle `i`), with every exit,
    stop and target answered from there."""
    m0 = int(np.searchsorted(t_ts, entry_ts, side="left"))
    m_sq = _square_minute(t_ts, t_day, m0, day_key, square)
    if m0 >= m_sq:
        return None
    if m_sq < len(t_ts) and t_day[m_sq] == day_key:
        square_ts, square_price = int(t_ts[m_sq]), float(t_open[m_sq])
    else:
        m_last = m_sq - 1
        square_ts, square_price = int(t_ts[m_last]) + 60, float(t_close[m_last])
    sign = 1.0 if side == "LONG" else -1.0
    line_i = e - 1  # the last bot candle closed before the entry
    exits = _exit_candidates(x, e, side, s, square_ts, rich)
    exits["exit_candle"] = _exit_candle_hit(cfg, s, tape, rich, xc_cache, day_key, side, entry_ts, square_ts, t_ts, t_open, minutes)
    flow_pts = trade_flow.minutes(symbol, tape, flow_exit.first_minute(entry_ts), square_ts)
    exits["flow_exit"] = _flow_exit_hit(flow_pts, s, side, entry_ts, square_ts, t_ts, t_open, minutes)
    # Stops on the 1-minute candles.
    atr_stop = _round(symbol, entry - sign * s["atr_multiplier"] * atr)
    stops: dict[str, list | None] = {}
    hit = _stop_walk(t_ts, t_high, t_low, m0, m_sq, side, lambda m: atr_stop)
    stops["ATR"] = list(hit) if hit else None
    sl_pts, step, target_pts = tsl_mod.tsl_settings(cfg, entry_price=entry, atr=float(atr))
    best = [entry]

    def tsl_level(m: int) -> float:
        # the stop in force at the start of minute m: the best price up to the minute before
        level = tsl_mod.tsl_stop(side, entry, sl_pts, step, best[0])
        best[0] = max(best[0], t_high[m]) if side == "LONG" else min(best[0], t_low[m])
        return _round(symbol, level)

    hit = _stop_walk(t_ts, t_high, t_low, m0, m_sq, side, tsl_level)
    stops["TSL"] = list(hit) if hit else None
    span = minutes * 60
    stops["SUPERTREND"] = _line_stop(x, t_ts, t_high, t_low, m0, m_sq, side, entry, atr_stop, line_i, span, symbol, lambda j: _st_guard(x, j, side))
    stops["VWAP"] = _line_stop(x, t_ts, t_high, t_low, m0, m_sq, side, entry, atr_stop, line_i, span, symbol, lambda j: _vwap_guard(x, j, side, s["vwap_stop_atr"]))
    breakeven = stop_plan.breakeven(side, entry, s["qty"])
    # the smart stop reads only its own sessions before the entry (smart_days), not the whole range
    first_day = day_list[max(0, int(np.searchsorted(day_list, day_key)) - int(s["smart"]["days"]))]
    smart_tape = tape.iloc[int(np.searchsorted(t_day, first_day, side="left")) : m0 + 1]
    stops["SMART"] = _smart_stop(cfg, smart_tape, t_ts, t_high, t_low, m0, m_sq, side, entry, entry_ts, atr, s, symbol, minutes, breakeven)
    stops["PLAN"] = _plan_stop(cfg, x, t_ts, t_high, t_low, m0, m_sq, side, entry, atr_stop, line_i, span, symbol, breakeven)
    targets: dict[str, list | None] = {"tsl": None, "pivot_r1": None, "pivot_r2": None}
    if target_pts > 0:
        goal = entry + sign * target_pts
        hit = _target_walk(t_ts, t_high, t_low, m0, m_sq, side, _round(symbol, goal))
        targets["tsl"] = list(hit) if hit else None
    for mode, key in (("R1", "pivot_r1"), ("R2", "pivot_r2")):
        goal = pivots.target_for(side, entry, lv, mode)
        if goal is not None:
            hit = _target_walk(t_ts, t_high, t_low, m0, m_sq, side, float(goal[1]))
            targets[key] = list(hit) if hit else None
    goal = entry + sign * s["atr_target_mult"] * float(atr)
    hit = _target_walk(t_ts, t_high, t_low, m0, m_sq, side, _round(symbol, goal))
    targets["atr"] = list(hit) if hit else None
    day_goal = day_target.target_for(side, entry, _day_levels(day_hl, t_ts, t_high, t_low, t_day, day_key, entry_ts, day_target.skip_min(cfg)), cfg)
    hit = _target_walk(t_ts, t_high, t_low, m0, m_sq, side, _round(symbol, day_goal[2])) if day_goal else None
    targets["day_level"] = list(hit) if hit else None
    goal = fibonacci.target_for(rich.iloc[:e], side, entry, cfg)
    hit = _target_walk(t_ts, t_high, t_low, m0, m_sq, side, _round(symbol, goal[0])) if goal else None
    targets["fib"] = list(hit) if hit else None
    targets["net"] = _net_target(cfg, t_ts, t_high, t_low, m0, m_sq, side, entry, float(atr), s["qty"], symbol)
    carry = _carry(x, t_ts, t_open, t_low, t_close, t_day, day_list, day_key, m_sq, e, atr_stop) if side == "LONG" else None
    held = t_high[m0:m_sq] if side == "LONG" else t_low[m0:m_sq]
    worst = t_low[m0:m_sq] if side == "LONG" else t_high[m0:m_sq]
    return (
        {
            "symbol": symbol,
            "day": day_date.isoformat(),
            "side": side,
            # What opened it: "cross" (SMA cross) or "stack" (three SMAs stacked, gaps widening; gap_steps = the
            # "each gap at least" levels this is the entry for).
            "source": source,
            # stack_steps = the [widened N candles, each gap at least %] choices this is the entry for; gap_steps
            # = the gap levels at the bot's own count (what a run read before the widening choice kept).
            **({"stack_steps": gap_steps, "stack_age": ages.get(i, 0),
                "gap_steps": [g for w, g in gap_steps if w == int(s.get("stack_widen") or 2)]}
               if gap_steps is not None else {}),
            "cross_ts": int(x.ts[i]),
            "entry_ts": entry_ts,
            "entry_price": entry,
            "atr": float(atr),
            "qty": s["qty"],
            "checks": checks,
            "exits": exits,
            "stops": stops,
            "targets": targets,
            "loss_steps": _loss_steps(t_ts, t_open, t_high, t_low, m0, m_sq, side, entry),
            "square": [square_ts, square_price],
            # Held past the day (a buy only; "hold for N days"): each later day's close, the ATR stop and the next
            # opposite SMA cross after the entry day's square-off.
            **({"carry": carry} if carry is not None else {}),
            "best": float(sign * (float(held.max() if side == "LONG" else held.min()) - entry)) if len(held) else 0.0,
            "worst": float(sign * (float(worst.min() if side == "LONG" else worst.max()) - entry)) if len(worst) else 0.0,
        }
    )


def _carry(x, t_ts, t_open, t_low, t_close, t_day, day_list, day_key: int, m_sq: int, e: int, atr_stop: float) -> dict:
    """A buy held past its entry day (the lab's "hold for N days"), from the entry day's square-off minute on:
    `closes` = [close ts, close price] of each of the next HOLD_MAX trading days in the tape (fewer near its end);
    `stop` = the first minute at or under the ATR stop placed at entry ([ts, price]: a minute opening under it fills at
    its open, an overnight gap included); `cross` = the next SMA cross against the trade on the bot's candles, filled at
    the next candle's open. Stop and cross are walked up to the last of those days."""
    pos = int(np.searchsorted(day_list, day_key))
    later = [int(k) for k in day_list[pos + 1 : pos + 1 + HOLD_MAX]]
    closes: list[list] = []
    m_end = m_sq
    for key in later:
        lo = int(np.searchsorted(t_day, key, side="left"))
        hi = int(np.searchsorted(t_day, key, side="right"))
        if hi <= lo:
            continue
        closes.append([int(t_ts[hi - 1]) + 60, float(t_close[hi - 1])])
        m_end = hi
    stop = None
    for m in range(m_sq, m_end):
        if t_open[m] <= atr_stop:
            stop = [int(t_ts[m]), float(t_open[m])]
            break
        if t_low[m] <= atr_stop:
            stop = [int(t_ts[m]), float(atr_stop)]
            break
    cross = None
    if closes:
        diff = x.fast - x.slow
        start_ts = int(t_ts[m_sq]) if m_sq < len(t_ts) else int(t_ts[-1]) + 60
        last_ts = closes[-1][0]
        for j in range(e, len(x.ts) - 1):
            fill_ts = int(x.ts[j + 1])
            if fill_ts > last_ts:
                break
            a, b = diff[j - 1], diff[j]
            if fill_ts >= start_ts and np.isfinite(a) and np.isfinite(b) and a >= 0 > b:
                cross = [fill_ts, float(x.open[j + 1])]
                break
    return {"closes": closes, "stop": stop, "cross": cross}


def _day_highs_lows(t_ts, t_high, t_low, t_day) -> dict[int, tuple[float, float]]:
    """Each day's high and low of the 1-minute tape (for yesterday's level of the day high / low target)."""
    out: dict[int, tuple[float, float]] = {}
    for key in np.unique(t_day):
        sel = t_day == key
        out[int(key)] = (float(np.nanmax(t_high[sel])), float(np.nanmin(t_low[sel])))
    return out


def _day_levels(day_hl: dict, t_ts, t_high, t_low, t_day, day_key: int, entry_ts: int, skip: int) -> dict | None:
    """`day_target.levels` on the arrays: today's high / low from the 1-minute candles that began before the entry minute
    (from 09:15 + `skip` minutes) and the session before's high / low."""
    minute = int(entry_ts) // 60 * 60
    sel = (t_day == day_key) & (t_ts < minute)
    if skip > 0:
        sel &= t_ts >= int(session_clock.day_start(day_key)) + session_clock.current().open_sec + skip * 60
    out = {"today_high": None, "today_low": None, "prev_high": None, "prev_low": None, "prev_day": None}
    if sel.any():
        out["today_high"] = float(np.nanmax(t_high[sel]))
        out["today_low"] = float(np.nanmin(t_low[sel]))
    earlier = [k for k in day_hl if k < day_key]
    if earlier:
        prev = max(earlier)
        out["prev_high"], out["prev_low"] = day_hl[prev]
        out["prev_day"] = dt.date(1970, 1, 1).fromordinal(dt.date(1970, 1, 1).toordinal() + prev).isoformat()
    if all(out[k] is None for k in ("today_high", "prev_high")):
        return None
    return out


#: Sessions of history the fresh-trend and opening-range checks read before the signal's day (their volume compares
#: with earlier sessions); a fixed window keeps the answer the same on the range's first and last day, and quick.
CHECK_SESSIONS = 10

#: The opening-range checks that read only the 09:15-09:30 window (and the first candle after it): once that candle
#: has closed their answer is the same for every signal of the day and side, so the lab reads them once.
_OR_DAY_CHECKS = ("or_volume", "or_vwap", "or_break")


def _extra_checks(symbol: str, cfg, s: dict, tape: pd.DataFrame, rich: pd.DataFrame, e: int, side: str, entry_ts: int,
                  minutes: int, or_cache: dict | None = None, m0: int | None = None) -> dict[str, bool]:
    """The checks the bot's own modules answer (fresh trend, opening range, executed volume, smaller candles), read on
    the candles closed at the signal candle's close; `rich.iloc[: e + 1]` keeps the entry candle as the forming one, as
    the bot sees it."""
    out: dict[str, bool] = {}
    days = np.unique(rich_days := _day_of(rich["ts"].to_numpy(dtype="int64")[: e + 1]))
    since = days[max(0, len(days) - 1 - CHECK_SESSIONS)]
    frame = rich.iloc[int(np.searchsorted(rich_days, since, side="left")) : e + 1]
    got = fresh_entry.read(frame, side, _Over(cfg, fresh_rvol=s["fresh_rvol"]))
    out["fresh"] = bool(got and all(got[0].values()))
    day = int(_day_of(int(entry_ts)))
    # the first candle from 15 minutes after the open (NSE 09:30) has closed
    ready_at = int(session_clock.day_start(day)) + session_clock.current().open_sec + (15 + minutes) * 60
    for name in opening_range.CHECKS:
        key = (day, side, name)
        if or_cache is not None and name in _OR_DAY_CHECKS and entry_ts >= ready_at and key in or_cache:
            out[name] = or_cache[key]
            continue
        try:
            why = opening_range.entry_reason(frame, side, _Over(cfg, **{f"use_{name}": True}), only=name)
        except Exception:  # noqa: BLE001 - a check that cannot be read refuses, like the bot
            why = "not readable"
        out[name] = why is None
        if or_cache is not None and name in _OR_DAY_CHECKS and entry_ts >= ready_at:
            or_cache[key] = out[name]
    win = s["flow_entry_window"]
    start, end = flow_exit.entry_span(entry_ts, win, minutes)
    pts = trade_flow.minutes(symbol, tape, start, end)
    out["flow"] = flow_exit.entry_refusal(pts, side, s["flow_entry_pct"], max(1, (end - start) // 60)) is None
    if s["sc_minutes"]:
        if m0 is not None:
            # enough minutes for the largest smaller candle's run (5 candles of 10 minutes), not the whole warm-up
            cut = tape.iloc[max(0, m0 - 150) : m0 + 1]
        else:
            ts = pd.to_numeric(tape["ts"], errors="coerce")
            cut = tape[ts <= entry_ts]
        over = _Over(cfg, sc_entry=True, sc_minutes=s["sc_minutes"], sma_fast=s["sma_fast"], sma_slow=s["sma_slow"])
        out["small_colour"] = small_colour.entry_reason(cut, side, over, minutes) is None
    else:
        out["small_colour"] = True  # 1-minute candles: nothing smaller to read
    return out


def _fill_at(t_ts: np.ndarray, t_open: np.ndarray, at_ts: int, square_ts: int) -> list | None:
    """The open of the first 1-minute candle at or after `at_ts`, before the square-off."""
    m = int(np.searchsorted(t_ts, at_ts, side="left"))
    if m >= len(t_ts) or t_ts[m] >= square_ts:
        return None
    return [int(t_ts[m]), float(t_open[m])]


def _exit_candle_hit(cfg, s: dict, tape: pd.DataFrame, rich: pd.DataFrame, cache: dict, day_key: int, side: str,
                     entry_ts: int, square_ts: int, t_ts: np.ndarray, t_open: np.ndarray, own: int) -> list | None:
    """The SMA cross exit read on the exit candle (exit_candle.judge), once per exit candle closed after the entry."""
    size = s["exit_candle_minutes"]
    if not size or size == own:
        return None
    if day_key not in cache:
        cut = tape[t_ts < square_ts + size * 60]
        cache[day_key] = exit_candle.closed_frame(cut, size, s["sma_fast"], s["sma_slow"])
    full = cache[day_key]
    if full is None or full.empty:
        return None
    ts = full["ts"].to_numpy(dtype="int64")
    r_ts = rich["ts"].to_numpy(dtype="int64")
    for k in np.nonzero(ts >= entry_ts)[0]:
        closed_at = int(ts[k]) + size * 60
        if closed_at > square_ts:
            break
        own_closed = rich.iloc[: int(np.searchsorted(r_ts + own * 60, closed_at, side="right"))]
        hit, _ = exit_candle.judge(full.iloc[: k + 1], own_closed, side, s["sma_fast"], s["sma_slow"])
        if hit:
            return _fill_at(t_ts, t_open, closed_at, square_ts)
    return None


def _flow_exit_hit(points: list[dict], s: dict, side: str, entry_ts: int, square_ts: int, t_ts: np.ndarray,
                   t_open: np.ndarray, own: int) -> list | None:
    """The executed volume exit (flow_exit.judge): the first closed window after the entry in which the other side did
    the % of the shares traded; filled at the next minute's open."""
    if not points:
        return None
    win = s["flow_exit_window"]
    first = flow_exit.first_minute(entry_ts)
    for end in range(first + 60, square_ts + 1, 60):
        sp = flow_exit.span(end, entry_ts, win, own)
        if sp is None:
            continue
        part = [p for p in points if sp[0] <= p["time"] < sp[1]]
        verdict, _ = flow_exit.judge(part, side, s["flow_exit_pct"], max(1, (sp[1] - sp[0]) // 60))
        if verdict:
            return _fill_at(t_ts, t_open, end, square_ts)
    return None


def _smart_stop(cfg, tape, t_ts, t_high, t_low, m0, m_sq, side, entry, entry_ts, atr, s, symbol, minutes, breakeven) -> list | None:
    """The smart stop (smart_stop.py): the stock's own room from its dips before the entry, following the best price
    since the entry, tighter only, moved only when it gains enough (no live re-size)."""
    try:
        info = smart_stop.room(tape, side, entry, cfg, before_ts=entry_ts, fallback=s["atr_multiplier"] * float(atr), minutes=minutes)
    except Exception:  # noqa: BLE001
        return None
    room_rs = float(info.get("rs") or 0.0)
    if room_rs <= 0:
        return None
    long = side == "LONG"
    follow = bool(s["smart"].get("follow", True))
    current = [_round(symbol, entry - room_rs if long else entry + room_rs)]
    best = [entry]

    def level_at(m: int) -> float:
        want = _round(symbol, smart_stop.want(side, entry, best[0], room_rs, breakeven, follow))
        tighter = want > current[0] if long else want < current[0]
        if tighter and smart_stop.worth_moving(current[0], want, room_rs):
            current[0] = want
        best[0] = max(best[0], t_high[m]) if long else min(best[0], t_low[m])
        return current[0]

    hit = _stop_walk(t_ts, t_high, t_low, m0, m_sq, side, level_at)
    return list(hit) if hit else None


def _plan_stop(cfg, x, t_ts, t_high, t_low, m0, m_sq, side, entry, atr_stop, signal_i, span, symbol, breakeven) -> list | None:
    """The staged stop plan (stop_plan.py) on the ATR stop: breakeven plus charges at +plan_be_r R, then the Supertrend
    line (never under breakeven) from +plan_trail_r R; tighter only, stages only forward."""
    r_ps = stop_plan.risk(entry, atr_stop)
    if not r_ps:
        return None
    long = side == "LONG"
    current = [atr_stop]
    best = [entry]
    stage = [0]
    next_j = [signal_i + 1]
    line = [None]

    def level_at(m: int) -> float:
        while next_j[0] < len(x.ts) and x.ts[next_j[0]] + span <= t_ts[m]:
            line[0] = _st_guard(x, next_j[0], side)
            next_j[0] += 1
        stage[0] = max(stage[0], stop_plan.stage(side, entry, best[0], r_ps, cfg))
        want = current[0]
        if stage[0] >= 1:
            want = breakeven
        if stage[0] >= 2 and line[0] is not None:
            want = max(breakeven, line[0]) if long else min(breakeven, line[0])
        want = _round(symbol, want)
        if (long and want > current[0]) or (not long and want < current[0]):
            current[0] = want
        best[0] = max(best[0], t_high[m]) if long else min(best[0], t_low[m])
        return current[0]

    hit = _stop_walk(t_ts, t_high, t_low, m0, m_sq, side, level_at)
    return list(hit) if hit else None


def _net_target(cfg, t_ts, t_high, t_low, m0, m_sq, side, entry, atr, qty, symbol) -> list | None:
    """The profit safety net (target_net.py): from the start distance on, keep the % of the best profit per share; the
    first minute whose low (high for a short) reaches that floor closes. The floor uses the best price before the
    minute (the cautious order)."""
    begin = target_net.start_level(side, entry, qty, atr, cfg)
    if begin is None:
        return None
    long = side == "LONG"
    best = entry
    for m in range(m0, m_sq):
        got = target_net.floor(side, entry, begin[1], best, cfg)
        if got is not None:
            level = _round(symbol, got[0])
            if (long and t_low[m] <= level) or (not long and t_high[m] >= level):
                return [int(t_ts[m]), float(level)]
        best = max(best, t_high[m]) if long else min(best, t_low[m])
    return None


def _st_guard(x: _Series, j: int, side: str) -> float | None:
    """The Supertrend line on closed candle j when it guards `side`."""
    t, line = x.st_trend[j], x.st_line[j]
    if not np.isfinite(line) or t == 0:
        return None
    if (side == "LONG" and t == 1) or (side == "SHORT" and t == -1):
        return float(line)
    return None


def _vwap_guard(x: _Series, j: int, side: str, k: float) -> float | None:
    v, a = x.vwap[j], x.atr[j]
    if not (np.isfinite(v) and np.isfinite(a)):
        return None
    return float(v - k * a) if side == "LONG" else float(v + k * a)


def _line_stop(x, t_ts, t_high, t_low, m0, m_sq, side, entry, atr_stop, signal_i, span, symbol, guard) -> list | None:
    """A stop that sits on a line read once per closed candle (Supertrend / VWAP ± ATR), tighter only; the ATR stop
    until the line guards the real position (beyond the fill), as the bot does. `span` = the candle in seconds."""
    long = side == "LONG"

    def beyond(level: float) -> bool:
        return level < entry if long else level > entry

    level0 = guard(signal_i)
    current = [_round(symbol, level0) if level0 is not None and beyond(level0) else atr_stop]
    next_j = [signal_i + 1]

    def level_at(m: int) -> float:
        # move the stop once the candle before minute m has closed
        while next_j[0] < len(x.ts) and x.ts[next_j[0]] + span <= t_ts[m]:
            line = guard(next_j[0])
            if line is not None and beyond(line):
                proposed = _round(symbol, line)
                if (long and proposed > current[0]) or (not long and proposed < current[0]):
                    current[0] = proposed
            next_j[0] += 1
        return current[0]

    hit = _stop_walk(t_ts, t_high, t_low, m0, m_sq, side, level_at)
    return list(hit) if hit else None


# ----------------------------------------------------------------------------------------------------------------
# Evaluate a choice
# ----------------------------------------------------------------------------------------------------------------


def clean_choice(raw: dict | None) -> dict:
    raw = raw or {}
    entries = [e for e in (raw.get("entries") or []) if e in ENTRY_CHECKS]
    exits = [e for e in (raw.get("exits") or []) if e in EXIT_RULES]
    stop = str(raw.get("stop") or "NONE").upper()
    if stop not in STOPS:
        stop = "NONE"
    targets = [t for t in (raw.get("targets") or []) if t in TARGETS]
    entry_from = _hhmm(raw.get("entry_from"), "09:20")
    entry_to = _hhmm(raw.get("entry_to"), "15:30")
    try:
        qty = max(0, int(raw.get("qty") or 0))
    except (TypeError, ValueError):
        qty = 0
    # Only these stocks count (the lab's Stocks tab); empty = every stock of the run.
    symbols = sorted({str(x).strip().upper() for x in (raw.get("symbols") or []) if str(x).strip()})
    try:
        margin = float(raw.get("margin_pct") or DEFAULT_MARGIN_PCT)
    except (TypeError, ValueError):
        margin = DEFAULT_MARGIN_PCT
    return {
        "entries": sorted(set(entries)),
        "exits": sorted(set(exits)),
        "stop": stop,
        "targets": sorted(set(targets)),
        "entry_from": entry_from.strftime("%H:%M"),
        "entry_to": entry_to.strftime("%H:%M"),
        "qty": qty,
        "symbols": symbols,
        "margin_pct": round(min(100.0, max(1.0, margin)), 2),
        "source": str(raw.get("source") or "CROSS").upper() if str(raw.get("source") or "CROSS").upper() in ENTRY_SOURCES else "CROSS",
        "stack_gap": snap_gap(raw.get("stack_gap", 0.05)),
        # Both gaps widened this many candles in a row (one of STACK_WIDENS); None = the bot's own count when read.
        "stack_widen": _widen(raw.get("stack_widen")),
        # Only a fresh line-up: the lines stacked no more than this many candles before the entry (0 = not checked).
        "stack_fresh": _fresh(raw.get("stack_fresh")),
        # Loss limit per trade in ₹ (trade_loss.py): the trade closes once its open loss reaches it; 0 = off.
        "trade_loss_rs": _loss_rs(raw.get("trade_loss_rs")),
        # Wait for a Fibonacci pullback (fibonacci.py): trades enter at the level instead of the next open.
        "fib_pull": bool(raw.get("fib_pull")),
        # Hold for N trading days (delivery) instead of squaring off the same day; 0 = intraday (HOLD_DAYS).
        "hold_days": _hold(raw.get("hold_days")),
    }


def _hold(value) -> int:
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return n if n in HOLD_DAYS else 0


def _widen(value) -> int | None:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n in STACK_WIDENS else None


def _fresh(value) -> int:
    try:
        return max(0, min(stack_entry.FRESH_MAX, int(value or 0)))
    except (TypeError, ValueError):
        return 0


#: Intraday margin blocked per trade, % of its value (Groww MIS, 5x); the practice wallet's default too.
DEFAULT_MARGIN_PCT = 20.0


def capital(kept: list[dict], margin_pct: float = DEFAULT_MARGIN_PCT) -> dict:
    """The money the kept trades needed: each trade's full value (qty × entry price), the most in use at one moment
    (trades open at the same time add up; one that closes at a minute frees its money before another opens then),
    the busiest day, and the intraday margin that blocks (`margin_pct` of the value)."""
    if not kept:
        return {"peak_value": 0.0, "peak_margin": 0.0, "peak_at": None, "peak_open": 0, "max_trade_value": 0.0,
                "avg_trade_value": 0.0, "margin_pct": margin_pct, "return_pct": None, "return_on_margin_pct": None,
                "per_day": []}
    events: list[tuple[int, int, float, float]] = []
    for k in kept:
        value = float(k["qty"]) * float(k["entry_price"])
        # a trade held overnight is a delivery buy: its whole value is paid, not the intraday margin
        blocked = value if k.get("held_days") else value * margin_pct / 100.0
        events.append((int(k["entry_ts"]), 1, value, blocked))
        events.append((int(k["exit_ts"]), 0, -value, -blocked))
    events.sort()
    used = peak = 0.0
    blocked_now = peak_blocked = 0.0
    open_now = peak_open = 0
    peak_at = None
    day_peak: dict[str, float] = {}
    for ts, kind, value, block in events:
        blocked_now += block
        peak_blocked = max(peak_blocked, blocked_now)
        used += value
        open_now += 1 if kind else -1
        day = session_clock.local_date(ts).isoformat()
        day_peak[day] = max(day_peak.get(day, 0.0), used)
        if used > peak + 1e-9:
            peak, peak_at, peak_open = used, ts, open_now
    values = [float(k["qty"]) * float(k["entry_price"]) for k in kept]
    gross = sum(k["gross"] for k in kept)
    margin = peak_blocked
    return {
        "peak_value": round(peak, 2),
        "peak_margin": round(margin, 2),
        "peak_at": dt.datetime.fromtimestamp(peak_at, session_clock.tz()).isoformat(timespec="minutes") if peak_at else None,
        "peak_open": peak_open,
        "max_trade_value": round(max(values), 2),
        "avg_trade_value": round(sum(values) / len(values), 2),
        "margin_pct": margin_pct,
        "return_pct": round(gross / peak * 100, 2) if peak else None,
        "return_on_margin_pct": round(gross / margin * 100, 2) if margin else None,
        "per_day": [{"day": d, "peak_value": round(v, 2), "peak_margin": round(v * margin_pct / 100.0, 2)} for d, v in sorted(day_peak.items())],
    }


def _trade_result(t: dict, choice: dict, qty: int = 0) -> dict | None:
    """The kept trade's exit under `choice`, or None when a chosen entry check refused it."""
    checks = t.get("checks") or {}
    waited = t.get("fib_role") == "pull"
    for name in choice["entries"]:
        if name == "fib" and waited:
            continue  # the bot does not read the Fibonacci zone while its Fibonacci pullback order waits
        if not checks.get(name, False):
            return None
    best: tuple[int, float, str] = (int(t["square"][0]), float(t["square"][1]), "square")
    candidates: list[tuple[int, float, str]] = []
    stop = choice["stop"]
    if stop != "NONE":
        hit = (t.get("stops") or {}).get(stop)
        if hit:
            candidates.append((int(hit[0]), float(hit[1]), f"stop:{stop}"))
    hit = _loss_hit(t, float(choice.get("trade_loss_rs") or 0), qty or int(t.get("qty") or 1))
    if hit:
        candidates.append((hit[0], hit[1], "stop:loss_limit"))
    for name in choice["targets"]:
        hit = (t.get("targets") or {}).get(name)
        if hit:
            candidates.append((int(hit[0]), float(hit[1]), f"target:{name}"))
    for name in choice["exits"]:
        hit = (t.get("exits") or {}).get(name)
        if hit:
            candidates.append((int(hit[0]), float(hit[1]), name))
    # Earliest wins; at the same minute a stop beats a target beats a candle exit (the cautious reading).
    order = {"stop": 0, "target": 1}
    for c in candidates:
        if c[0] < best[0] or (c[0] == best[0] and order.get(c[2].split(":")[0], 2) < order.get(best[2].split(":")[0], 2)):
            best = c
    hold = int(choice.get("hold_days") or 0)
    carry = t.get("carry") if t.get("side") == "LONG" else None
    if hold and carry is not None and best[2] == "square":
        # Held past the day: nothing closed it before the square-off, so it carries until the close of the hold's last
        # day, unless the ATR stop (with a stop chosen) or the opposite SMA cross (with the cross exit) comes first.
        closes = carry.get("closes") or []
        if not closes:
            return {"exit_ts": best[0], "exit_price": best[1], "reason": EXIT_REASONS["hold:none"], "rule": "hold:none",
                    "held_days": 0}
        n = min(hold, len(closes))
        end_ts, end_price = closes[n - 1]
        got = (int(end_ts), float(end_price), "hold:close")
        if stop != "NONE" and carry.get("stop") and int(carry["stop"][0]) <= got[0]:
            got = (int(carry["stop"][0]), float(carry["stop"][1]), "hold:stop")
        if "cross" in choice["exits"] and carry.get("cross") and int(carry["cross"][0]) < got[0]:
            got = (int(carry["cross"][0]), float(carry["cross"][1]), "hold:cross")
        # the trading day of the exit, counted from the day after the entry (1 = sold on the next day)
        days = next((i + 1 for i, c in enumerate(closes[:n]) if got[0] <= int(c[0])), n)
        return {"exit_ts": got[0], "exit_price": got[1], "reason": EXIT_REASONS[got[2]], "rule": got[2],
                "held_days": max(1, days)}
    rule = best[2]
    reason = EXIT_REASONS.get("loss_limit") if rule == "stop:loss_limit" else EXIT_REASONS.get(rule, rule)
    return {"exit_ts": best[0], "exit_price": best[1], "reason": reason, "rule": rule}


def evaluate(trades: list[dict], choice: dict, settings: dict | None = None, with_trades: bool = True) -> dict:
    """Apply one choice to the base trades: totals, per stock, per day, by exit reason, equity line, trades.

    A US run (its settings say `market` US) is judged on New York's clock, in dollars, with US charges."""
    session = session_clock.of((settings or {}).get("market"))
    with session_clock.use(session):
        out = _evaluate(trades, choice, settings, with_trades)
    if session is not session_clock.NSE:
        out["market"] = session.name
        out["currency"] = session.currency
        out["us_off"] = sorted(US_OFF)
    return out


def _fees(side: str, entry: float, exit_price: float, qty: int, delivery: bool = False) -> float:
    """Round-trip charges: Groww's intraday charges for an NSE stock; for a US stock the SEC fee and FINRA's TAF on
    the sell (the US desk's arithmetic; no commission)."""
    buy, sell = legs_for(side, entry, exit_price)
    if is_us():
        from app.services import us_desk

        return float(us_desk.charges(qty, sell))
    if delivery:
        return delivery_charges(buy, sell, qty)["total_charges"]
    return calculate_charges(buy, sell, qty)["total_charges"]


def _evaluate(trades: list[dict], choice: dict, settings: dict | None, with_trades: bool) -> dict:
    choice = clean_choice(choice)
    shift = entry_shift()
    from_min = _time_minutes(_hhmm(choice["entry_from"], "09:20")) + shift
    to_min = _time_minutes(_hhmm(choice["entry_to"], "15:30")) + shift
    if shift and choice["entry_to"] == "15:30":  # "to the close": a US day ends at 16:00
        to_min = _time_minutes(session_clock.current().close)
    cap = int((settings or {}).get("max_trades_per_stock") or 0)
    wanted = set(choice["symbols"])
    by_symbol: dict[str, list[dict]] = {}
    universe: dict[str, int] = {}
    excluded = 0
    source = choice["source"].lower()
    gap = choice["stack_gap"]
    read_widen = int((settings or {}).get("stack_widen") or 2)
    widen = choice.get("stack_widen") or read_widen
    for t in trades:
        if t.get("source", "cross") != source:
            continue
        if source == "stack" and not _stack_match(t, widen, gap, read_widen):
            continue
        if source == "stack" and choice["stack_fresh"] and int(t.get("stack_age") or 0) > choice["stack_fresh"]:
            continue
        # Fibonacci pullback: "plain" = the at-once entry of a signal that had a swing (the bot waits instead),
        # "pull" = that signal's entry at the level; a signal with no swing ("both", or a run read before) goes as usual.
        role = t.get("fib_role", "both")
        if (choice["fib_pull"] and role == "plain") or (not choice["fib_pull"] and role == "pull"):
            continue
        universe[t["symbol"]] = universe.get(t["symbol"], 0) + 1
        if wanted and t["symbol"] not in wanted:
            excluded += 1
            continue
        by_symbol.setdefault(t["symbol"], []).append(t)
    kept: list[dict] = []
    refused = held = window = capped = 0
    for symbol, rows in by_symbol.items():
        rows.sort(key=lambda r: r["entry_ts"])
        busy_until = -1
        per_day: dict[str, int] = {}
        for t in rows:
            if t["entry_ts"] < busy_until:
                held += 1
                continue
            minute = _minute_of_day(int(t["entry_ts"]))
            if minute < from_min or minute > to_min:
                window += 1
                continue
            if cap and per_day.get(t["day"], 0) >= cap:
                capped += 1
                continue
            qty = choice["qty"] or int(t.get("qty") or 1)
            res = _trade_result(t, choice, qty)
            if res is None:
                refused += 1
                continue
            sign = 1.0 if t["side"] == "LONG" else -1.0
            gross = sign * (res["exit_price"] - t["entry_price"]) * qty
            held_days = int(res.get("held_days") or 0)
            fees = _fees(t["side"], t["entry_price"], res["exit_price"], qty, delivery=held_days > 0)
            kept.append(
                {
                    "symbol": symbol,
                    "day": t["day"],
                    "side": t["side"],
                    "entry_ts": t["entry_ts"],
                    "entry_price": t["entry_price"],
                    "exit_ts": res["exit_ts"],
                    "exit_price": res["exit_price"],
                    "reason": res["reason"],
                    "qty": qty,
                    "gross": round(gross, 2),
                    "net": round(gross - fees, 2),
                    "charges": round(fees, 2),
                    "best": round(float(t.get("best") or 0.0) * qty, 2),
                    "worst": round(float(t.get("worst") or 0.0) * qty, 2),
                    **({"held_days": held_days} if held_days else {}),
                }
            )
            busy_until = res["exit_ts"]
            per_day[t["day"]] = per_day.get(t["day"], 0) + 1
    kept.sort(key=lambda r: (r["entry_ts"], r["symbol"]))
    out = _summarize(kept)
    out["skipped"] = {"refused": refused, "in_position": held, "outside_window": window, "stock_cap": capped,
                      "unticked": excluded}
    out["base_trades"] = len(trades)
    out["capital"] = capital(kept, choice["margin_pct"])
    # Every stock of the run with its base trades (signals), for the Stocks tab's tick boxes.
    out["universe"] = [{"symbol": sym, "signals": n} for sym, n in sorted(universe.items())]
    out["choice"] = choice
    out["settings"] = settings_for_choice(choice, settings)
    if with_trades:
        out["missing"] = missing_rules(trades)
        # A run read before the three-SMA source existed has only cross trades: read the days again for it.
        out["stack_missing"] = bool(trades) and not any("source" in t for t in trades)
        out["stack_lines"] = (settings or {}).get("stack_lines")
        out["stack_widen"] = (settings or {}).get("stack_widen")
        # Runs read before the widening choice know only the bot's own count (stack_widen).
        out["stack_widens"] = list(STACK_WIDENS) if any("stack_steps" in t for t in trades) else None
        out["trades"] = kept[-MAX_TRADES_OUT:]
        out["trades_cut"] = max(0, len(kept) - MAX_TRADES_OUT)
    return out


def _summarize(kept: list[dict]) -> dict:
    gross = sum(k["gross"] for k in kept)
    net = sum(k["net"] for k in kept)
    wins = [k for k in kept if k["gross"] > 0]
    losses = [k for k in kept if k["gross"] < 0]
    win_sum = sum(k["gross"] for k in wins)
    loss_sum = -sum(k["gross"] for k in losses)
    days: dict[str, dict] = {}
    for k in kept:
        d = days.setdefault(k["day"], {"day": k["day"], "trades": 0, "gross": 0.0, "net": 0.0})
        d["trades"] += 1
        d["gross"] += k["gross"]
        d["net"] += k["net"]
    day_rows = sorted(days.values(), key=lambda d: d["day"])
    cum = 0.0
    peak = 0.0
    drawdown = 0.0
    for d in day_rows:
        cum += d["gross"]
        d["cum_gross"] = round(cum, 2)
        d["gross"] = round(d["gross"], 2)
        d["net"] = round(d["net"], 2)
        peak = max(peak, cum)
        drawdown = min(drawdown, cum - peak)
    stocks: dict[str, dict] = {}
    for k in kept:
        st = stocks.setdefault(k["symbol"], {"symbol": k["symbol"], "trades": 0, "wins": 0, "gross": 0.0, "net": 0.0, "days": set(), "green": set()})
        st["trades"] += 1
        st["wins"] += 1 if k["gross"] > 0 else 0
        st["gross"] += k["gross"]
        st["net"] += k["net"]
        st["days"].add(k["day"])
    day_gross: dict[tuple[str, str], float] = {}
    for k in kept:
        day_gross[(k["symbol"], k["day"])] = day_gross.get((k["symbol"], k["day"]), 0.0) + k["gross"]
    for (sym, day), g in day_gross.items():
        if g > 0:
            stocks[sym]["green"].add(day)
    stock_rows = []
    for st in stocks.values():
        stock_rows.append(
            {
                "symbol": st["symbol"],
                "trades": st["trades"],
                "win_pct": round(st["wins"] / st["trades"] * 100, 1) if st["trades"] else 0.0,
                "gross": round(st["gross"], 2),
                "net": round(st["net"], 2),
                "days": len(st["days"]),
                "green_days": len(st["green"]),
                "per_trade": round(st["gross"] / st["trades"], 2) if st["trades"] else 0.0,
            }
        )
    stock_rows.sort(key=lambda r: -r["gross"])
    # Each stock on each day (the By day rows open into their stocks, the By stock rows into their days).
    pairs: dict[tuple[str, str], dict] = {}
    for k in kept:
        p = pairs.setdefault((k["symbol"], k["day"]), {"symbol": k["symbol"], "day": k["day"], "trades": 0, "wins": 0, "gross": 0.0, "net": 0.0})
        p["trades"] += 1
        p["wins"] += 1 if k["gross"] > 0 else 0
        p["gross"] += k["gross"]
        p["net"] += k["net"]
    pair_rows = [{**p, "gross": round(p["gross"], 2), "net": round(p["net"], 2)} for p in pairs.values()]
    pair_rows.sort(key=lambda r: (r["day"], -r["gross"]))
    reasons: dict[str, dict] = {}
    for k in kept:
        r = reasons.setdefault(k["reason"], {"reason": k["reason"], "trades": 0, "gross": 0.0, "wins": 0})
        r["trades"] += 1
        r["gross"] += k["gross"]
        r["wins"] += 1 if k["gross"] > 0 else 0
    reason_rows = sorted(({**r, "gross": round(r["gross"], 2)} for r in reasons.values()), key=lambda r: -r["trades"])
    green_days = sum(1 for d in day_rows if d["gross"] > 0)
    return {
        "totals": {
            "trades": len(kept),
            "gross": round(gross, 2),
            "net": round(net, 2),
            "charges": round(gross - net, 2),
            "wins": len(wins),
            "win_pct": round(len(wins) / len(kept) * 100, 1) if kept else 0.0,
            "per_trade": round(gross / len(kept), 2) if kept else 0.0,
            "profit_factor": round(win_sum / loss_sum, 2) if loss_sum > 0 else (None if not win_sum else 99.0),
            "days": len(day_rows),
            "green_days": green_days,
            "green_pct": round(green_days / len(day_rows) * 100, 1) if day_rows else 0.0,
            "per_day": round(gross / len(day_rows), 2) if day_rows else 0.0,
            "best_trade": round(max((k["gross"] for k in kept), default=0.0), 2),
            "worst_trade": round(min((k["gross"] for k in kept), default=0.0), 2),
            "best_day": round(max((d["gross"] for d in day_rows), default=0.0), 2),
            "worst_day": round(min((d["gross"] for d in day_rows), default=0.0), 2),
            "drawdown": round(drawdown, 2),
            "stocks": len(stock_rows),
        },
        "per_day": day_rows,
        "per_stock": stock_rows,
        "per_stock_day": pair_rows,
        "by_reason": reason_rows,
    }


STOP_LABELS = {"NONE": "No stop", "ATR": "ATR stop", "TSL": "Trailing stop", "SUPERTREND": "Supertrend stop", "VWAP": "VWAP + ATR stop",
               "SMART": "Smart stop", "PLAN": "ATR stop + staged plan"}


def rule_label(kind: str, name: str) -> str:
    if kind == "entry":
        return ENTRY_CHECKS.get(name, name)
    if kind == "exit":
        return EXIT_RULES.get(name, name)
    if kind == "target":
        return TARGETS.get(name, name)
    if kind == "pull":
        return PULLS.get(name, name)
    if kind == "hold":
        return HOLD_LABELS.get(int(name) if str(name).isdigit() else 0, str(name))
    return STOP_LABELS.get(name, name)


def missing_rules(trades: list[dict]) -> list[str]:
    """Rules ("entry:fresh", "stop:SMART", ...) a run read before they were in the lab: its base trades carry no answer
    for them, so they are left out of "what each rule adds" until the days are read again."""
    if not trades:
        return []
    t = trades[0]
    have = {
        "entry": set(t.get("checks") or {}),
        "exit": set(t.get("exits") or {}),
        "stop": set(t.get("stops") or {}) | {"NONE"},
        "target": set(t.get("targets") or {}),
    }
    out = [f"entry:{n}" for n in ENTRY_CHECKS if n not in have["entry"]]
    out += [f"exit:{n}" for n in EXIT_RULES if n not in have["exit"]]
    out += [f"stop:{n}" for n in STOPS if n not in have["stop"]]
    out += [f"target:{n}" for n in TARGETS if n not in have["target"]]
    if "loss_steps" not in t:
        out.append("loss_limit")
    if not any("fib_role" in r for r in trades[:50]):
        out.append("pull:fib")
    if not any("carry" in r for r in trades[:200]) and any(r.get("side") == "LONG" for r in trades[:200]):
        out.append("hold")  # read before "hold for N days": no later days' answers
    return out


def _toggles(choice: dict, skip: set[str] | frozenset = frozenset()) -> list[tuple[str, str, dict]]:
    """Every single change of `choice`: (kind, name, the changed choice); rules in `skip` (missing_rules) are left out."""
    out: list[tuple[str, str, dict]] = []
    for name in ENTRY_CHECKS:
        if f"entry:{name}" in skip:
            continue
        entries = set(choice["entries"])
        entries.symmetric_difference_update({name})
        out.append(("entry", name, {**choice, "entries": sorted(entries)}))
    for name in EXIT_RULES:
        if f"exit:{name}" in skip:
            continue
        exits = set(choice["exits"])
        exits.symmetric_difference_update({name})
        out.append(("exit", name, {**choice, "exits": sorted(exits)}))
    for stop in STOPS:
        if stop != choice["stop"] and f"stop:{stop}" not in skip:
            out.append(("stop", stop, {**choice, "stop": stop}))
    for name in TARGETS:
        if f"target:{name}" in skip:
            continue
        targets = set(choice["targets"])
        targets.symmetric_difference_update({name})
        out.append(("target", name, {**choice, "targets": sorted(targets)}))
    if "pull:fib" not in skip:
        out.append(("pull", "fib", {**choice, "fib_pull": not choice.get("fib_pull")}))
    if "hold" not in skip:
        for n in HOLD_DAYS:
            if n != int(choice.get("hold_days") or 0):
                out.append(("hold", str(n), {**choice, "hold_days": n}))
    return out


JUDGES = ("NET", "ROC")


def _roc(out: dict) -> float | None:
    """Return on capital: net P&L after charges ÷ the most margin in use at one moment, in %. None without trades."""
    margin = (out.get("capital") or {}).get("peak_margin") or 0.0
    return round(out["totals"]["net"] / margin * 100, 2) if margin > 0 else None


def _brief(out: dict) -> dict:
    """The totals plus the capital they needed and the return on it."""
    cap = out.get("capital") or {}
    return {**out["totals"], "peak_margin": cap.get("peak_margin", 0.0), "peak_value": cap.get("peak_value", 0.0), "roc": _roc(out)}


def _score(brief: dict, judge: str) -> float:
    if judge == "ROC":
        return brief["roc"] if brief["roc"] is not None else float("-inf")
    return brief["net"]


def recommend(trades: list[dict], choice: dict, settings: dict | None = None, judge: str = "NET") -> dict:
    """What each rule adds on top of the current choice, and the best combination a greedy search finds.

    Heavy (hundreds of `evaluate` calls): the API runs it in lab_worker.py's process, never on the bots' one.

    `judge` NET ranks by P&L after charges; ROC by return on capital (net ÷ the most margin in use at once), so a set
    that makes a little less with far less money can win."""
    judge = judge if judge in JUDGES else "NET"
    choice = clean_choice(choice)
    now = _brief(evaluate(trades, choice, settings, with_trades=False))
    skip = set(missing_rules(trades))
    rows = []
    for kind, name, changed in _toggles(choice, skip):
        got = _brief(evaluate(trades, changed, settings, with_trades=False))
        on_now = (
            name in choice["entries"] if kind == "entry" else name in choice["exits"] if kind == "exit" else name in choice["targets"] if kind == "target" else bool(choice.get("fib_pull")) if kind == "pull" else str(int(choice.get("hold_days") or 0)) == name if kind == "hold" else False
        )
        label = rule_label(kind, name)
        rows.append(
            {
                "kind": kind,
                "name": name,
                "label": label,
                "on": on_now,
                "gross_now": now["gross"],
                "gross_changed": got["gross"],
                "net_now": now["net"],
                "net_changed": got["net"],
                "delta_gross": round(got["gross"] - now["gross"], 2),
                "delta_net": round(got["net"] - now["net"], 2),
                "trades_now": now["trades"],
                "trades_changed": got["trades"],
                "win_pct_now": now["win_pct"],
                "win_pct_changed": got["win_pct"],
                "profit_factor_changed": got["profit_factor"],
                "green_pct_changed": got["green_pct"],
                "capital_now": now["peak_margin"],
                "capital_changed": got["peak_margin"],
                "roc_now": now["roc"],
                "roc_changed": got["roc"],
                "delta_roc": round(got["roc"] - now["roc"], 2) if got["roc"] is not None and now["roc"] is not None else None,
            }
        )
    if judge == "ROC":
        rows.sort(key=lambda r: -(r["roc_changed"] if r["roc_changed"] is not None else float("-inf")))
    else:
        rows.sort(key=lambda r: -r["delta_net"])
    # Greedy: from the current choice, take the single change that adds the most (net or return on capital), until
    # nothing adds; a set left with fewer than SEARCH_MIN_TRADES trades is never picked.
    best_choice = dict(choice)
    best = now
    steps: list[dict] = []
    for _ in range(SEARCH_STEPS):
        candidates = []
        for kind, name, changed in _toggles(best_choice, skip):
            got = _brief(evaluate(trades, changed, settings, with_trades=False))
            if got["trades"] >= SEARCH_MIN_TRADES and _score(got, judge) > _score(best, judge) + 1e-9:
                candidates.append((_score(got, judge), kind, name, changed, got))
        if not candidates:
            break
        candidates.sort(key=lambda c: -c[0])
        _, kind, name, changed, got = candidates[0]
        steps.append({"kind": kind, "name": name, "net_before": best["net"], "net_after": got["net"], "trades": got["trades"],
                      "roc_before": best["roc"], "roc_after": got["roc"]})
        best_choice, best = changed, got
    split = _split_day(trades)
    best_halves = _halves(evaluate(trades, best_choice, settings, with_trades=False), split)
    now_halves = _halves(evaluate(trades, choice, settings, with_trades=False), split)
    return {
        "judge": judge,
        "now": now,
        "rows": rows,
        "best": {"choice": best_choice, "totals": best, "steps": steps, "settings": settings_for_choice(best_choice, settings),
                 # better than the choice now in the first half of the days and in the second: less likely luck
                 "holds": bool(steps) and best_halves[0] > now_halves[0] and best_halves[1] > now_halves[1],
                 "halves": [best_halves, now_halves], "split": split},
        "indicators": indicator_combos(trades, choice, settings, judge, skip),
        "missing": sorted(skip),
    }


#: Indicator combinations (owner's request: try Groww's indicators together and show the expected P&L): the best
#: COMBO_TOP single indicators are tried in every pair and every set of three.
COMBO_TOP = 8
COMBO_SIZE = 3
COMBO_ROWS = 15


def _split_day(trades: list[dict]) -> str | None:
    """The day the second half of the run's days starts on (None with fewer than two days)."""
    days = sorted({t["day"] for t in trades})
    return days[len(days) // 2] if len(days) >= 2 else None


def _halves(out: dict, split: str | None) -> list[float]:
    """Net P&L of the days before `split` and from it on."""
    first = second = 0.0
    for d in out.get("per_day") or []:
        if split is not None and d["day"] >= split:
            second += d["net"]
        else:
            first += d["net"]
    return [round(first, 2), round(second, 2)]


def indicator_combos(trades: list[dict], choice: dict, settings: dict | None = None, judge: str = "NET",
                     skip: set[str] | frozenset = frozenset()) -> dict:
    """Groww's chart indicators as entry checks on top of `choice` (its own indicator checks taken off first): each
    one alone, then every pair and set of three of the best COMBO_TOP, with the P&L each would have made.

    `holds` = better than the choice without indicators in both halves of the days (a set that only wins in one
    half is more likely luck). Arithmetic on the base trades, like every lab number: an estimate the replay proves."""
    from itertools import combinations

    judge = judge if judge in JUDGES else "NET"
    choice = clean_choice(choice)
    plain = [e for e in choice["entries"] if not e.startswith(IND)]
    keys = [k for k in indicator_lib.KEYS if f"entry:{IND}{k}" not in skip]
    split = _split_day(trades)

    def run(picked: tuple[str, ...]) -> tuple[dict, list[float]]:
        out = evaluate(trades, {**choice, "entries": sorted(plain + [f"{IND}{k}" for k in picked])}, settings, with_trades=False)
        return _brief(out), _halves(out, split)

    base, base_halves = run(())

    def row(picked: tuple[str, ...]) -> dict:
        got, halves = run(picked)
        return {
            "keys": list(picked),
            "labels": [indicator_lib.BY_KEY[k].label for k in picked],
            "entries": sorted(plain + [f"{IND}{k}" for k in picked]),
            "trades": got["trades"], "net": got["net"], "gross": got["gross"], "win_pct": got["win_pct"],
            "profit_factor": got["profit_factor"], "green_pct": got["green_pct"], "per_trade": got["per_trade"],
            "drawdown": got["drawdown"], "peak_margin": got["peak_margin"], "roc": got["roc"],
            "delta_net": round(got["net"] - base["net"], 2),
            "halves": halves,
            "holds": halves[0] > base_halves[0] and halves[1] > base_halves[1],
            "few": got["trades"] < SEARCH_MIN_TRADES,
            "score": _score(got, judge),
        }

    def rank(rows: list[dict]) -> list[dict]:
        return sorted(rows, key=lambda r: (r["few"], -r["score"]))

    singles = rank([row((k,)) for k in keys])
    top = [r["keys"][0] for r in singles if not r["few"]][:COMBO_TOP]
    combos = rank([row(c) for n in range(2, COMBO_SIZE + 1) for c in combinations(top, n)])[:COMBO_ROWS]
    usable = [r for r in singles + combos if not r["few"] and r["score"] > _score(base, judge) + 1e-9]
    steady = [r for r in usable if r["holds"]]
    best = rank(steady or usable)[0] if usable else None
    for r in singles + combos:
        r.pop("score", None)
    return {
        "judge": judge,
        "base": {**base, "halves": base_halves, "entries": sorted(plain)},
        "singles": singles,
        "combos": combos,
        "best": best,
        "best_holds": bool(steady),
        "split": split,
        "tried": len(singles) + sum(1 for n in range(2, COMBO_SIZE + 1) for _ in combinations(top, n)),
        "catalog": indicator_lib.catalog(),
    }


# ----------------------------------------------------------------------------------------------------------------
# Jobs
# ----------------------------------------------------------------------------------------------------------------


def hold_tape_end(last: dt.date, today: dt.date | None = None) -> dt.date:
    """The last day of candles a run reads: HOLD_TAPE_DAYS past its last day (so its last days can be held), not
    past today."""
    today = today or session_clock.local_date(int(time.time()))
    return max(last, min(today, last + dt.timedelta(days=HOLD_TAPE_DAYS)))


async def with_later_days(tape: pd.DataFrame, name: str, last: dt.date, fetch) -> pd.DataFrame:
    """The run's tape plus the candles of the days after its last day (hold_tape_end), so its last days can be held.
    Those days are read on their own: when Groww cannot send them the run's own days are used as they are."""
    end = hold_tape_end(last)
    if end <= last or tape is None:
        return tape
    first = last + dt.timedelta(days=1)
    try:
        later = await load_tape(name, first, end, fetch)
    except Exception as exc:  # noqa: BLE001 - holding past the run's end is a bonus, never a failure
        # Groww could not send the days not cached yet: the cached ones still count.
        log.info("strategy lab: no candles after %s for %s (%s): the cached days only", last, name, exc)
        wanted = [first + dt.timedelta(days=i) for i in range((end - first).days + 1)]
        today = session_clock.local_date(int(time.time()))
        parts, _ = await asyncio.to_thread(_read_cached_days, name, wanted, today)
        later = await asyncio.to_thread(_join_days, parts, [d for d in wanted if d in parts]) if parts else None
    if later is None or later.empty:
        return tape
    return pd.concat([tape, later], ignore_index=True).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def trading_days_between(first: dt.date, last: dt.date) -> list[dt.date]:
    out = []
    day = first
    while day <= last:
        if day.weekday() < 5:
            out.append(day)
        day += dt.timedelta(days=1)
    return out


def armed_trades(trades: list[dict], picks: dict[str, list[dict]]) -> list[dict]:
    """The trades the auto-arm picks allow: only on a day the stock was armed, and only those entered after its arm
    minute (a cross on a candle that closed before the stock was armed was already on the tape, as live, where an armed
    stock waits for a fresh signal). Each kept trade carries `armed_at` (HH:MM)."""
    armed: dict[tuple[str, str], tuple[int, str]] = {}
    for day, got in (picks or {}).items():
        d = dt.date.fromisoformat(day)
        for p in got or []:
            at = str(p.get("at") or "")
            try:
                hh, mm = (int(v) for v in at.split(":"))
            except ValueError:
                continue
            ts = int(dt.datetime.combine(d, dt.time(hh, mm), tzinfo=IST).timestamp())
            armed.setdefault((day, str(p.get("symbol") or "").upper()), (ts, at))
    out: list[dict] = []
    for t in trades:
        hit = armed.get((str(t.get("day")), str(t.get("symbol") or "").upper()))
        if hit and int(t.get("entry_ts") or 0) > hit[0]:
            out.append({**t, "armed_at": hit[1]})
    return out


def _meta_path() -> Path:
    return _data_dir() / "jobs.json"


def _trades_path(job_id: str) -> Path:
    return _data_dir() / f"{job_id}.json.gz"


def trades_path(job_id: str) -> Path:
    """The file a finished run's base trades are saved in (lab_worker.py reads it in its own process)."""
    return _trades_path(job_id)


def _part_path(job_id: str) -> Path:
    """The trades of the stocks read so far while a run reads (kept every PART_EVERY_SEC), so a run cut short by a
    restart can carry on from there."""
    return _data_dir() / f"{job_id}.part.json.gz"


#: How often a running read saves the stocks read so far (seconds), so a restart loses at most this much work.
PART_EVERY_SEC = 20
#: The states a run can be carried on from.
RESUMABLE = ("INTERRUPTED", "STOPPED", "FAILED")


def _version() -> str:
    try:
        import server_role

        return server_role.app_version()
    except Exception:  # noqa: BLE001 - a note only
        return "dev"


def interrupted_why(job: dict, version_now: str) -> str:
    """Why a run that was reading is no longer reading: the server process ended under it. A different app version at
    the next start means a deploy; the same version a restart (a crash, the machine stopped or restarted)."""
    was = str(job.get("app_version") or "")
    at = str(job.get("progress_at") or job.get("started_at") or "")[11:16]
    when = f" (last progress saved at {at})" if at else ""
    if was and version_now and was != version_now:
        return (f"A new version of the app was deployed while it was reading{when}: the server restarts on every "
                f"deploy and a read in progress stops with it.")
    if was:
        return (f"The server restarted while it was reading{when}: a crash, a restart or the machine being stopped "
                f"ends a read in progress.")
    return "The server restarted while it was reading (a deploy, a crash or the machine being stopped)."


def remaining(job: dict) -> list[str]:
    """The stocks a resumed run still has to read (in the run's order). With auto-arm picks, before every day is
    picked, every stock is still needed for the picking."""
    done = {str(s).upper() for s in job.get("read") or []}
    if job.get("pick") is not None:
        picks = job.get("picks") or {}
        if len(picks) < len(job.get("days") or []):
            return list(job.get("symbols") or [])
        chosen = sorted({str(p.get("symbol")).upper() for got in picks.values() for p in got or []})
        return [s for s in chosen if s not in done]
    return [s for s in job.get("symbols") or [] if str(s).upper() not in done]


def can_resume(job: dict) -> bool:
    return job.get("status") in RESUMABLE and bool(remaining(job))


class StrategyLab:
    """One job at a time: download (cached), read each stock, keep the base trades. Memory plus disk."""

    def __init__(self) -> None:
        self.jobs: list[dict] = []
        self.current: dict | None = None
        self._trades: dict[str, list[dict]] = {}  # last used last
        self._loading = threading.Lock()
        self._task: asyncio.Task | None = None
        self._stop = False
        self._load()

    # -- persistence
    def _load(self) -> None:
        try:
            raw = json.loads(_meta_path().read_text())
        except (OSError, ValueError):
            return
        if isinstance(raw, dict) and isinstance(raw.get("jobs"), list):
            self.jobs = [j for j in raw["jobs"] if isinstance(j, dict)]
            for j in self.jobs:
                if j.get("status") == "RUNNING":
                    j["status"] = "INTERRUPTED"
                    j["why"] = interrupted_why(j, _version())
                    j["finished_at"] = j.get("progress_at") or j.get("finished_at")

    def _save(self) -> None:
        try:
            _data_dir().mkdir(parents=True, exist_ok=True)
            _meta_path().write_text(json.dumps({"jobs": self.jobs[-KEEP_JOBS:]}))
        except OSError as exc:
            log.warning("strategy lab: could not save the jobs: %s", exc)

    def trades_of(self, job_id: str) -> list[dict] | None:
        """The run's trades, from memory or its file (call it in a thread: a big run takes seconds to read)."""
        with self._loading:  # two requests at once read the file once
            rows = self._trades.pop(job_id, None)
            if rows is not None:
                self._trades[job_id] = rows
                return rows
            self.drop_trades()  # make room first, so two big runs are never in memory together
            try:
                rows = lab_rows.load(_trades_path(job_id))
            except (OSError, ValueError):
                return None
            if rows is not None:
                self._trades[job_id] = rows
                self.drop_trades(keep=job_id)
            return rows

    def loaded(self, job_id: str) -> bool:
        return job_id in self._trades

    def drop_trades(self, keep: str | None = None, budget: int = KEEP_LOADED_ROWS) -> None:
        """Runs kept in memory: the few used last, KEEP_LOADED_ROWS trades in all. The one named always stays. They are
        read from their files again when opened."""
        left, count = budget, 0
        for job_id in reversed(list(self._trades)):
            rows = self._trades.get(job_id) or []
            left, count = left - len(rows), count + 1
            if job_id != keep and (left < 0 or count > KEEP_LOADED_RUNS):
                self._trades.pop(job_id, None)

    def _keep_trades(self, job_id: str, rows: list[dict]) -> None:
        self._trades[job_id] = rows
        self.drop_trades(keep=job_id)
        try:
            _data_dir().mkdir(parents=True, exist_ok=True)
            with gzip.open(_trades_path(job_id), "wt") as fh:
                json.dump(rows, fh)
        except OSError as exc:
            log.warning("strategy lab: could not save the trades: %s", exc)

    # -- views
    @property
    def running(self) -> bool:
        return bool(self.current and self.current.get("status") == "RUNNING")

    def job(self, job_id: str) -> dict | None:
        for j in self.jobs:
            if j.get("id") == job_id:
                return j
        return None

    def view(self) -> dict:
        jobs = [{**j, "resumable": can_resume(j), "left": len(remaining(j))} for j in reversed(self.jobs[-KEEP_JOBS:])]
        current = None
        if self.current is not None:
            current = {**self.current, "resumable": can_resume(self.current), "left": len(remaining(self.current))}
        return {"running": self.running, "current": current, "jobs": jobs}

    def _part_rows(self, job_id: str) -> list[dict]:
        """The trades a cut-short run had kept: the part file while it read, else the table a Stop saved."""
        for path in (_part_path(job_id), _trades_path(job_id)):
            try:
                rows = lab_rows.load(path)
            except (OSError, ValueError):
                continue
            if rows is not None:
                return rows
        return []

    def _save_part(self, job: dict, rows: list[dict]) -> None:
        job["progress_at"] = dt.datetime.now(IST).isoformat(timespec="seconds")
        try:
            _data_dir().mkdir(parents=True, exist_ok=True)
            tmp = _part_path(job["id"]).with_suffix(".tmp")
            with gzip.open(tmp, "wt") as fh:
                json.dump(rows, fh)
            tmp.replace(_part_path(job["id"]))
        except OSError as exc:
            log.warning("strategy lab: could not save the progress: %s", exc)
        self._save()

    def resume(self, job_id: str, cfg_for, fetch, wait=None, pick_rule=None, tape_of=None) -> dict:
        """Carry on a run cut short (a deploy, a restart, Stop, a failure): only the stocks not read yet are read
        (stocks that failed are tried again); the trades already kept stay. Same days, bot and numbers."""
        if self.running:
            raise RuntimeError("A Strategy lab run is already going. Stop it or wait for it to finish.")
        job = self.job(job_id)
        if job is None:
            raise LookupError("No such run.")
        if job.get("status") not in RESUMABLE:
            raise ValueError("Only a run that was interrupted, stopped or failed can be resumed.")
        if job.get("pick") is not None and pick_rule is None:
            raise ValueError("This run picked its stocks like the auto-arm; its rule is not saved, so read it again.")
        left = remaining(job)
        if not left:
            raise ValueError("Every stock of this run is read already.")
        days = [dt.date.fromisoformat(d) for d in job.get("days") or []]
        if not days:
            raise ValueError("This run has no days saved.")
        part = bool(job.get("read"))
        if not job.get("read"):
            job["read"] = []  # saved before progress was kept: read every stock again
        job.update(status="RUNNING", finished_at=None, why=None, errors=[], app_version=_version(),
                   resumed=int(job.get("resumed") or 0) + 1)
        job["resumed_at"] = dt.datetime.now(IST).isoformat(timespec="seconds")
        self.current = job
        self._stop = False
        self._save()
        names = list(job.get("symbols") or [])
        with session_clock.use(session_clock.of(job.get("market"))):  # the task keeps the run's market
            self._task = asyncio.create_task(self._run(job, names, days, cfg_for, fetch, wait, pick_rule, part=part, tape_of=tape_of))
        return job

    def delete(self, job_id: str) -> bool:
        before = len(self.jobs)
        self.jobs = [j for j in self.jobs if j.get("id") != job_id]
        self._trades.pop(job_id, None)
        for path in (_trades_path(job_id), _part_path(job_id)):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        self._save()
        return len(self.jobs) < before

    # -- run
    def start(
        self, symbols: list[str], first: dt.date, last: dt.date, bot: int, cfg_for, fetch, wait=None, label: str = "",
        minutes: int | None = None, pick_rule=None, not_played: list[dict] | None = None,
        numbers: dict | None = None, fields: dict | None = None, market: str = "NSE", tape_of=None,
    ) -> dict:
        """`minutes` (1/2/3/5/10/15) reads every stock on that candle instead of the bot's own (None = the bot's).

        `pick_rule` (an auto_arm.AutoArmRule, Trend quality): `symbols` are the stocks the rule reads; each day only the
        stocks it would have armed are traded, from their arm minute on (`armed_trades`)."""
        if self.running:
            raise RuntimeError("A Strategy lab run is already going. Stop it or wait for it to finish.")
        session = session_clock.of(market)
        if session is not session_clock.NSE and pick_rule is not None:
            raise ValueError("Auto-armed picks are for NSE stocks only.")
        if minutes is not None and int(minutes) not in CANDLE_MINUTES:
            raise ValueError(f"The candle must be one of {', '.join(str(m) for m in CANDLE_MINUTES)} minutes.")
        names = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))[:MAX_STOCKS]
        if not names:
            raise ValueError("Pick at least one stock.")
        if last < first:
            raise ValueError("The end date is before the start date.")
        if (last - first).days > MAX_RANGE_DAYS:
            raise ValueError(f"At most {MAX_RANGE_DAYS} calendar days a run.")
        days = trading_days_between(first, last)
        if session is not session_clock.NSE:
            from app.services import us_market

            days = [d for d in days if us_market.is_trading_day(d)]
        if not days:
            raise ValueError("No trading days in that range.")
        job = {
            "id": uuid.uuid4().hex[:12],
            "status": "RUNNING",
            "label": label[:60],
            # NSE stocks (default) or US stocks (New York's clock, dollars, US charges; read-only, never armed or ordered).
            "market": session.name,
            "bot": bot,
            "minutes": int(minutes) if minutes is not None else None,
            # The Numbers panel's changes for this read (every stock) and the bot's numbers with them on.
            "numbers": dict(numbers or {}),
            "fields": dict(fields or {}),
            "symbols": names,
            "first": first.isoformat(),
            "last": last.isoformat(),
            "days": [d.isoformat() for d in days],
            "done": 0,
            "total": len(names),
            "errors": [],
            "trades": 0,
            "started_at": dt.datetime.now(IST).isoformat(timespec="seconds"),
            "finished_at": None,
            "settings": None,
            "choice": None,
            # Auto-arm picks: the rule (as saved on a backtest run) and, per day, each stock armed with its minute.
            "pick": pick_rule.as_dict() if pick_rule is not None else None,
            "picks": {} if pick_rule is not None else None,
            "phase": "pick" if pick_rule is not None else "read",
            # The bot's settings in use that the lab does not play (not_played_all), so the page can say why a backtest differs.
            "not_played": list(not_played or []),
            # Kept for Resume: the app version it started on (a different one at the next start = a deploy), the
            # stocks read so far (successes only; a stock that failed is tried again) and when progress was saved.
            "app_version": _version(),
            "read": [],
            "progress_at": None,
        }
        self.jobs.append(job)
        self.jobs = self.jobs[-KEEP_JOBS:]
        self.current = job
        self._stop = False
        self._save()
        with session_clock.use(session):  # the task (and its worker threads) read the run's market
            self._task = asyncio.create_task(self._run(job, names, days, cfg_for, fetch, wait, pick_rule, tape_of=tape_of))
        return job

    def stop(self) -> dict:
        self._stop = True
        return self.view()

    async def _pick(self, job: dict, names: list[str], days: list[dt.date], fetch, wait, rule) -> tuple[dict, dict]:
        """Every stock's tape, then each day's auto-arm picks (auto_arm.picks_for_day, the auto-arm replay's own
        reading). Returns (tapes, {day ISO: [{symbol, at, side, why}]}). A resumed run keeps the days already picked;
        once every day is, only the picked stocks still to read are loaded (from the day cache)."""
        import auto_arm

        first = days[0] - dt.timedelta(days=TAPE_DAYS)
        tapes: dict[str, pd.DataFrame] = {}
        have = dict(job.get("picks") or {})
        if all(d.isoformat() in have for d in days):
            done = {str(s).upper() for s in job.get("read") or []}
            names = sorted({p["symbol"] for got in have.values() for p in got} - done)
        job["phase"], job["done"], job["total"] = "load", 0, len(names)
        for name in names:
            if self._stop:
                return tapes, have
            try:
                if wait is not None:
                    await wait()
                tape = await with_later_days(await load_tape(name, first, days[-1], fetch), name, days[-1], fetch)
                if tape is not None and not tape.empty:
                    tapes[name] = tape
            except Exception as exc:  # noqa: BLE001 - one stock never stops the run
                job["errors"].append({"symbol": name, "error": str(exc)[:200]})
            job["done"] += 1
            await asyncio.sleep(0)
        picks: dict[str, list[dict]] = have
        job["phase"], job["done"], job["total"] = "pick", 0, len(days)
        for day in days:
            if self._stop:
                break
            if day.isoformat() in picks:
                job["done"] += 1
                continue
            got = await asyncio.to_thread(auto_arm.picks_for_day, tapes, day, rule)
            picks[day.isoformat()] = [{k: p.get(k) for k in ("symbol", "at", "side", "why")} for p in got]
            job["picks"] = picks
            job["done"] += 1
            self._save()  # a restart keeps the days picked
            await asyncio.sleep(0)
        return tapes, picks

    async def _run(
        self, job: dict, names: list[str], days: list[dt.date], cfg_for, fetch, wait, rule=None, part: bool = False,
        tape_of=None,
    ) -> None:
        first = days[0] - dt.timedelta(days=TAPE_DAYS)
        last = days[-1]
        rows: list[dict] = []
        share = lab_rows.Sharer()  # a big run's trades in a quarter of the memory
        if part:  # resumed: the trades of the stocks already read
            rows = await asyncio.to_thread(self._part_rows, job["id"])
        job.setdefault("read", [])
        saved_at = time.monotonic()
        settings: dict | None = None
        choice: dict | None = None
        tapes: dict[str, pd.DataFrame] = {}
        picks: dict[str, list[dict]] | None = None
        try:
            if rule is not None:
                tapes, picks = await self._pick(job, names, days, fetch, wait, rule)
                chosen = sorted({p["symbol"] for got in picks.values() for p in got})
                if settings is None and names:
                    cfg0 = cfg_for(names[0])
                    if job.get("minutes"):
                        cfg0 = with_candle(cfg0, int(job["minutes"]))
                    settings, choice = lab_settings(cfg0), choice_from_cfg(cfg0)
                names = chosen
            done = {str(s).upper() for s in job.get("read") or []}
            if job.get("settings") is not None and settings is None:  # resumed: keep the first read's settings
                settings, choice = job.get("settings"), job.get("choice")
            job["phase"], job["done"], job["total"] = "read", len(done & set(names)), len(names)
            names = [n for n in names if n not in done]
            for name in names:
                if self._stop:
                    break
                try:
                    if wait is not None:
                        await wait()
                    cfg = cfg_for(name)
                    if job.get("minutes"):
                        cfg = with_candle(cfg, int(job["minutes"]))
                    if picks is not None:
                        tape = tapes.get(name)
                        on = [d for d in days if any(p["symbol"] == name for p in picks.get(d.isoformat(), []))]
                        got, s = await asyncio.to_thread(analyze_stock, name, tape, cfg, on)
                        got = armed_trades(got, picks)
                    else:
                        if tape_of is not None:  # a US stock: its own reader (us_tape), cached the same way
                            tape = await tape_of(name, first, last)
                        else:
                            tape = await with_later_days(await load_tape(name, first, last, fetch), name, last, fetch)
                        got, s = await asyncio.to_thread(analyze_stock, name, tape, cfg, days)
                    rows.extend(await asyncio.to_thread(share.rows, got))
                    if settings is None:
                        settings = s
                        choice = choice_from_cfg(cfg)
                        job["settings"], job["choice"] = settings, choice
                    job["read"].append(name)
                except Exception as exc:  # noqa: BLE001 - one stock never stops the run
                    job["errors"].append({"symbol": name, "error": str(exc)[:200]})
                job["done"] += 1
                job["trades"] = len(rows)
                if time.monotonic() - saved_at >= PART_EVERY_SEC:
                    await asyncio.to_thread(self._save_part, job, rows)
                    saved_at = time.monotonic()
                await asyncio.sleep(0)
            job["settings"] = settings
            job["choice"] = choice
            job["status"] = "STOPPED" if self._stop else "DONE"
            if self._stop:
                job["why"] = "Stopped with the Stop button."
            self._keep_trades(job["id"], rows)
            try:
                _part_path(job["id"]).unlink(missing_ok=True)
            except OSError:
                pass
        except Exception as exc:  # noqa: BLE001
            log.exception("strategy lab run failed")
            job["errors"].append({"symbol": "", "error": str(exc)[:200]})
            job["status"] = "FAILED"
            job["why"] = f"The read failed: {str(exc)[:160]}"
            await asyncio.to_thread(self._save_part, job, rows)
        finally:
            job["finished_at"] = dt.datetime.now(IST).isoformat(timespec="seconds")
            job["errors"] = job["errors"][-30:]
            self._save()


_LAB: StrategyLab | None = None


def lab() -> StrategyLab:
    global _LAB
    if _LAB is None:
        _LAB = StrategyLab()
    return _LAB
