"""Room and reward check (room_check.py): no entry straight into a nearby floor or ceiling.

Off by default (`use_room`), per bot and per stock, PAPER and LIVE, replays too, entries only. Wired through
`strategy_engine._entry_block` like the other checks (check name `room`, chart ✕ "Room"). Owner's PAGEIND case of
22 Oct: a sell signal closed 35 points above the 09:20 low with a 108-point ATR, so the room to the first support was
smaller than the stop; a careful trader waits for the low to break or for a bounce to VWAP to fail.

On the bot's closed candles, for the signal's side (a sell looks down, a buy up), from the signal candle's close:

    floor / ceiling   the nearest of the ticked levels beyond the close (`room_levels`, CSV):
                      TODAY  today's low / high before the signal candle
                      SWING  the low / high of the `room_swing_candles` (6) candles before it
                      PREV   yesterday's low / high and close
                      PIVOT  today's pivot P, S1 / S2 (R1 / R2), and the CPR lines
                      A level the close is already through does not count (a broken low is no floor any more).
    room              the distance to it in ATRs (the candles' Wilder ATR 14); at least `room_min_atr` (1.0)
    reward : risk     that distance against the stop the bot would place (`risk`: the ATR stop's
                      atr_multiplier × ATR, the trailing stop's first distance, else the ATR stop); at least
                      `room_min_rr` (1.5), 0 = not checked; not read with the stop off.

No level beyond the close = all the room in the day: the check passes. Either number short = refused.

**Wait for a better entry** (`room_wait_min`, 0 = no wait, default 30): a cross refused by this check stays armed
like a late entry (`late_entry.py`) for that many minutes, and the check is read again on every closed candle. A
candle that closes through the floor has the next level as its floor, and a bounce back toward VWAP / SMA 9 leaves
more room, so the first candle that breaks the level or retests from higher up enters (every other check, the
cut-off, caps, the stop and the flip still apply). Dropped when the SMAs cross back or the time is up.

Nothing here places or changes an order.
"""
from __future__ import annotations

import datetime as dt
import math

import pandas as pd

import pivots
from tsl import tsl_settings, uses_tsl

LEVELS = ("TODAY", "SWING", "PREV", "PIVOT")
DEFAULT_LEVELS = "TODAY,SWING,PREV,PIVOT"
DEFAULT_MIN_ATR = 1.0
MAX_MIN_ATR = 10.0
DEFAULT_MIN_RR = 1.5
MAX_MIN_RR = 10.0
DEFAULT_SWING = 6
MIN_SWING = 2
MAX_SWING = 30
DEFAULT_WAIT = 30
MAX_WAIT = 180

_NAMES = {
    "today": "today's {lo}", "swing": "the last {n} candles' {lo}", "pdl": "yesterday's low", "pdh": "yesterday's high",
    "pdc": "yesterday's close", "p": "pivot P", "s1": "pivot S1", "s2": "pivot S2", "r1": "pivot R1", "r2": "pivot R2",
    "cpr_high": "CPR top", "cpr_low": "CPR bottom",
}
_IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def on(cfg) -> bool:
    return bool(getattr(cfg, "use_room", False))


def _num(value, default: float, lo: float, hi: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(out):
        return default
    return max(lo, min(hi, out))


def min_atr(cfg) -> float:
    return _num(getattr(cfg, "room_min_atr", DEFAULT_MIN_ATR), DEFAULT_MIN_ATR, 0.0, MAX_MIN_ATR)


def min_rr(cfg) -> float:
    return _num(getattr(cfg, "room_min_rr", DEFAULT_MIN_RR), DEFAULT_MIN_RR, 0.0, MAX_MIN_RR)


def swing_candles(cfg) -> int:
    return int(_num(getattr(cfg, "room_swing_candles", DEFAULT_SWING), DEFAULT_SWING, MIN_SWING, MAX_SWING))


def wait_min(cfg) -> int:
    """Minutes a cross refused by this check stays armed (0 = not kept); 0 while the check is off."""
    if not on(cfg):
        return 0
    return int(_num(getattr(cfg, "room_wait_min", DEFAULT_WAIT), DEFAULT_WAIT, 0, MAX_WAIT))


def clean_levels(value) -> str:
    """The ticked levels as a CSV in LEVELS order; unknown names dropped. Empty = every level."""
    got = {str(p).strip().upper() for p in str(value or "").split(",") if str(p).strip()}
    picked = [name for name in LEVELS if name in got]
    return ",".join(picked) if picked else DEFAULT_LEVELS


def levels_of(cfg) -> tuple[str, ...]:
    return tuple(clean_levels(getattr(cfg, "room_levels", DEFAULT_LEVELS)).split(","))


def _day(ts) -> dt.date | None:
    try:
        return dt.datetime.fromtimestamp(int(ts), tz=_IST).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def risk(cfg, price: float, atr: float | None) -> float | None:
    """₹ a share from the entry to the stop the bot would place, or None (stop off, nothing to size it from)."""
    if getattr(cfg, "use_stop", True) is False:
        return None
    if uses_tsl(cfg):
        try:
            points = tsl_settings(cfg, entry_price=price, atr=atr)[0]
        except Exception:
            points = None
        if points and points > 0:
            return float(points)
    if not atr:
        return None
    mult = _num(getattr(cfg, "atr_multiplier", 1.5), 1.5, 0.0, 50.0)
    return mult * atr if mult > 0 else None


def _candidates(closed: pd.DataFrame, direction: str, cfg) -> list[tuple[str, float]]:
    """(name, price) of every ticked level, before judging which side of the close it is on."""
    picked = levels_of(cfg)
    bar = closed.iloc[-1]
    day = _day(bar.get("ts"))
    before = closed.iloc[:-1]
    out: list[tuple[str, float]] = []
    lo_hi = "low" if direction == "SHORT" else "high"
    pick = (lambda s: float(s.min())) if direction == "SHORT" else (lambda s: float(s.max()))
    if "TODAY" in picked and day is not None and len(before):
        days = before["ts"].map(_day)
        today = before[days == day]
        if len(today):
            out.append(("today", pick(pd.to_numeric(today[lo_hi], errors="coerce").dropna())))
    if "SWING" in picked and len(before):
        n = swing_candles(cfg)
        out.append(("swing", pick(pd.to_numeric(before[lo_hi].iloc[-n:], errors="coerce").dropna())))
    lv = pivots.levels(closed, day) if day is not None and ({"PREV", "PIVOT"} & set(picked)) else None
    if lv:
        if "PREV" in picked:
            out += [("pdl" if direction == "SHORT" else "pdh", lv["pdl"] if direction == "SHORT" else lv["pdh"]), ("pdc", lv["pdc"])]
        if "PIVOT" in picked:
            names = ("p", "s1", "s2") if direction == "SHORT" else ("p", "r1", "r2")
            out += [(k, lv[k]) for k in (*names, "cpr_high", "cpr_low")]
    return [(name, float(v)) for name, v in out if v is not None and math.isfinite(float(v)) and float(v) > 0]


def read(frame: pd.DataFrame | None, direction: str, cfg) -> dict | None:
    """{close, atr, level, name, room, room_atr, risk, rr} on the signal candle (the frame's last closed one), or
    None when not ready (too few candles or no ATR). `level` None = nothing in the way."""
    closed = frame.iloc[:-1] if frame is not None and len(frame) >= 3 else None
    if closed is None or not {"ts", "high", "low", "close"} <= set(closed.columns):
        return None
    bar = closed.iloc[-1]
    try:
        close = float(bar["close"])
    except (TypeError, ValueError):
        return None
    atr = None
    if "atr_14" in closed.columns:
        a = pd.to_numeric(pd.Series([bar.get("atr_14")]), errors="coerce").iloc[0]
        atr = float(a) if pd.notna(a) and a > 0 else None
    if not (close > 0) or atr is None:
        return None
    ahead = [
        (name, lvl) for name, lvl in _candidates(closed, direction, cfg)
        if (lvl < close if direction == "SHORT" else lvl > close)
    ]
    stop = risk(cfg, close, atr)
    if not ahead:
        return {"close": close, "atr": atr, "level": None, "name": None, "room": None, "room_atr": None,
                "risk": stop, "rr": None}
    name, level = max(ahead, key=lambda x: x[1]) if direction == "SHORT" else min(ahead, key=lambda x: x[1])
    room = abs(close - level)
    return {
        "close": close, "atr": atr, "level": level, "name": name, "room": room, "room_atr": room / atr,
        "risk": stop, "rr": room / stop if stop else None,
    }


def level_name(name: str | None, direction: str, cfg) -> str:
    if not name:
        return "no level"
    text = _NAMES.get(name, name)
    return text.format(lo="low" if direction == "SHORT" else "high", n=swing_candles(cfg))


def entry_reason(frame: pd.DataFrame | None, direction: str, cfg) -> str | None:
    """Why the room check refuses this entry, or None when there is room enough."""
    got = read(frame, direction, cfg)
    if got is None:
        return "Room check is not ready (needs ATR and a few candles)"
    if got["level"] is None:
        return None
    why = []
    where = f"{level_name(got['name'], direction, cfg)} {got['level']:.2f}"
    need_atr = min_atr(cfg)
    if got["room_atr"] < need_atr:
        why.append(f"only {got['room']:.2f} ({got['room_atr']:.2f} ATR) to {where}, needs {need_atr:g} ATR")
    need_rr = min_rr(cfg)
    if need_rr > 0 and got["rr"] is not None and got["rr"] < need_rr:
        why.append(f"reward {got['rr']:.2f}× the {got['risk']:.2f} stop to {where}, needs {need_rr:g}×")
    # Joined with " and ", not "; ": the engine splits a refusal into checks on "; ".
    return f"Room to {'support' if direction == 'SHORT' else 'resistance'}: {' and '.join(why)}" if why else None


def passed_text(frame: pd.DataFrame | None, direction: str, cfg) -> str:
    got = read(frame, direction, cfg)
    if got is None:
        return "Room check"
    if got["level"] is None:
        return f"Room: nothing {'below' if direction == 'SHORT' else 'above'} in the levels read"
    rr = f", reward {got['rr']:.2f}× risk" if got["rr"] is not None else ""
    return f"Room: {got['room_atr']:.2f} ATR to {level_name(got['name'], direction, cfg)} {got['level']:.2f}{rr}"
