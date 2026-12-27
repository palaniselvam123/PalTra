"""Follow a missed entry the way the bot would have traded it (owner's request, 4 Dec 2026: the "Find better settings"
estimate said +₹7.5 lakh, the backtest of those settings made +₹5k).

The old estimate held every let-through miss to the day's last candle. The bot never does that: its stop closes many
trades first (on run #1912 the Supertrend stop closed 183 trades for −₹6.15 lakh), and one trade per stock at a time
means a new trade keeps the stock busy, so trades the run did take never happen. This module answers the first part:
for one miss, the trade entered at the open of the next 1-minute candle and followed minute by minute on that day's
candles with the run's own stop, its target and the square-off:

- stop types: ATR (`atr_multiplier` × Wilder ATR 14 of the bot's candles at entry, fixed), SUPERTREND (the line of the
  last closed bot candle when it guards the trade, else the ATR stop; moved to each newly closed candle's line, tighter
  only) and TSL (`tsl.tsl_settings`, trailed on the best price since the entry). Any other stop type (smart, VWAP,
  SMA gap) is followed with the ATR stop and marked `approx`. `use_stop` off = no stop.
- ATR target (`atr_target_mult`) with the ATR / Supertrend / VWAP stops, the TSL target with the TSL.
- the stop in force when a minute starts is judged on that minute: an open already past it fills at the open, else at
  the stop; stop before target in the same minute (the cautious order, like the Strategy lab).
- square-off at `square_off_time` (the open of that minute), else the day's last close.

The other exits (SMA crosses, counter candles, V-turn …) are not played: the stop and the square-off carry most of the
money. Cached candles only (`strategy_lab`'s day files the replay wrote): nothing is downloaded, saved or ordered.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd

import candles
import split_adjust
import supertrend
import tsl

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
#: A miss noted this many seconds into a minute still enters at that minute's open (replays tick on a 10-second grid).
ENTRY_GRACE_SEC = 15
ATR_PERIOD = 14
#: Calendar days before the run's first day read for the ATR / Supertrend warm-up.
WARMUP_DAYS = 6


def stock_cfg(settings: dict, symbol: str) -> SimpleNamespace:
    """The run's settings with the stock's own settings on top, as attributes (tsl / supertrend read getattr)."""
    own = settings.get("stock_settings")
    if isinstance(own, str):
        try:
            own = json.loads(own or "{}")
        except ValueError:
            own = {}
    merged = {**settings, **((own or {}).get(symbol) or {})}
    return SimpleNamespace(**merged)


def _f(cfg, name: str, default: float) -> float:
    try:
        v = getattr(cfg, name, None)
        return float(v) if v is not None and v != "" else default
    except (TypeError, ValueError):
        return default


def _on(cfg, name: str, default: bool) -> bool:
    v = getattr(cfg, name, default)
    if isinstance(v, str):
        return v.strip().lower() not in ("", "0", "false", "off", "no")
    return bool(v) if v is not None else default


def stop_type(cfg) -> str:
    if not _on(cfg, "use_stop", True):
        return "NONE"
    return str(getattr(cfg, "stop_type", "ATR") or "ATR").upper()


def _square_off_sec(cfg) -> int:
    text = str(getattr(cfg, "square_off_time", "") or "15:15")
    try:
        hh, mm = text.split(":")[:2]
        return int(hh) * 3600 + int(mm) * 60
    except (TypeError, ValueError):
        return 15 * 3600 + 15 * 60


def _wilder_atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = ATR_PERIOD) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan)
    if n == 0:
        return out
    prev = np.concatenate(([close[0]], close[:-1]))
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev), np.abs(low - prev)))
    if n < period:
        return out
    atr = float(np.nanmean(tr[:period]))
    out[period - 1] = atr
    for i in range(period, n):
        atr = (atr * (period - 1) + tr[i]) / period
        out[i] = atr
    return out


class Prepared:
    """One stock's 1-minute tape and its bot candles (ATR, Supertrend), worked out once for all its misses."""

    def __init__(self, tape: pd.DataFrame, cfg) -> None:
        self.cfg = cfg
        self.kind = stop_type(cfg)
        t = tape.sort_values("ts").drop_duplicates("ts").reset_index(drop=True) if tape is not None else pd.DataFrame()
        self.ts = t["ts"].to_numpy(dtype="int64") if len(t) else np.array([], dtype="int64")
        self.open = pd.to_numeric(t.get("open"), errors="coerce").to_numpy(dtype=float) if len(t) else np.array([])
        self.high = pd.to_numeric(t.get("high"), errors="coerce").to_numpy(dtype=float) if len(t) else np.array([])
        self.low = pd.to_numeric(t.get("low"), errors="coerce").to_numpy(dtype=float) if len(t) else np.array([])
        self.close = pd.to_numeric(t.get("close"), errors="coerce").to_numpy(dtype=float) if len(t) else np.array([])
        self.minutes = max(1, candles.candle_minutes(cfg))
        bars = candles.resample(t, self.minutes) if len(t) else t
        if bars is None or not len(bars):
            self.bar_close_at = np.array([], dtype="int64")
            self.atr = np.array([])
            self.st_line: list = []
            self.st_trend: list = []
            return
        bars = bars.reset_index(drop=True)
        start = bars["ts"].to_numpy(dtype="int64")
        start = np.array([candles.bucket_start(int(s), self.minutes) for s in start], dtype="int64")
        self.bar_close_at = start + self.minutes * 60
        h = pd.to_numeric(bars["high"], errors="coerce").to_numpy(dtype=float)
        lo = pd.to_numeric(bars["low"], errors="coerce").to_numpy(dtype=float)
        c = pd.to_numeric(bars["close"], errors="coerce").to_numpy(dtype=float)
        self.atr = _wilder_atr(h, lo, c)
        if self.kind == "SUPERTREND":
            period, factor = supertrend.settings(cfg)
            self.st_line, self.st_trend = supertrend.compute(bars, period, factor)
        else:
            self.st_line, self.st_trend = [], []

    def last_closed(self, at: int) -> int | None:
        """Index of the last bot candle closed at or before `at`."""
        i = int(np.searchsorted(self.bar_close_at, at, side="right")) - 1
        return i if i >= 0 else None


def _st_guard(prep: Prepared, i: int | None, side: str, entry: float) -> float | None:
    if i is None or i >= len(prep.st_line):
        return None
    line, trend = prep.st_line[i], prep.st_trend[i]
    if line is None or trend is None:
        return None
    if side == "LONG" and trend == 1 and line < entry:
        return float(line)
    if side == "SHORT" and trend == -1 and line > entry:
        return float(line)
    return None


def follow(row: dict, prep: Prepared) -> dict | None:
    """The missed trade followed as the bot would have: entry, exit, why, and the move in % signed the trade's way.
    None when the tape has no candle after the miss that day."""
    if prep is None or not len(prep.ts):
        return None
    try:
        at = int(row["ts"])
        side = "SHORT" if row.get("side") == "SHORT" else "LONG"
    except (KeyError, TypeError, ValueError):
        return None
    sign = 1.0 if side == "LONG" else -1.0
    day = dt.datetime.fromtimestamp(at, IST).date()
    day_start = int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=IST).timestamp())
    day_end = day_start + 86400
    cut = day_start + _square_off_sec(prep.cfg)
    i0 = int(np.searchsorted(prep.ts, at - ENTRY_GRACE_SEC, side="left"))
    if i0 >= len(prep.ts) or prep.ts[i0] >= day_end or prep.ts[i0] >= cut:
        return None
    entry_ts = int(prep.ts[i0])
    entry = float(prep.open[i0])
    if not math.isfinite(entry) or entry <= 0:
        return None
    cfg = prep.cfg
    kind = prep.kind
    bi = prep.last_closed(entry_ts)
    atr = float(prep.atr[bi]) if bi is not None and bi < len(prep.atr) and math.isfinite(prep.atr[bi]) else None
    stop: float | None = None
    target: float | None = None
    used = kind
    tsl_parts = None
    if kind == "TSL":
        sl_pts, step, tgt_pts = tsl.tsl_settings(cfg, entry_price=entry, atr=atr)
        stop, target = tsl.tsl_entry_levels(side, entry, sl_pts, tgt_pts)
        tsl_parts = (sl_pts, step)
    elif kind != "NONE":
        mult = _f(cfg, "atr_multiplier", 1.5)
        atr_stop = (entry - sign * mult * atr) if atr else None
        if kind == "SUPERTREND":
            stop = _st_guard(prep, bi, side, entry)
            if stop is None:
                stop, used = atr_stop, "SUPERTREND (ATR until the line guards it)"
        else:
            stop = atr_stop
            if kind != "ATR":
                used = f"{kind} (followed as the ATR stop)"
        tmult = _f(cfg, "atr_target_mult", 0.0)
        if tmult > 0 and atr and kind in ("ATR", "SUPERTREND", "VWAP"):
            target = entry + sign * tmult * atr
    best = entry
    exit_ts = exit_price = None
    reason = "DAY_END"
    last = i0
    for i in range(i0, len(prep.ts)):
        t = int(prep.ts[i])
        if t >= day_end:
            break
        o, h, lo, c = prep.open[i], prep.high[i], prep.low[i], prep.close[i]
        if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(lo) and math.isfinite(c)):
            continue
        last = i
        if t >= cut:
            exit_ts, exit_price, reason = t, float(o), "SQUARE_OFF"
            break
        if stop is not None:
            if (sign > 0 and o <= stop) or (sign < 0 and o >= stop):
                exit_ts, exit_price, reason = t, float(o), "STOP"
                break
            if (sign > 0 and lo <= stop) or (sign < 0 and h >= stop):
                exit_ts, exit_price, reason = t, float(stop), "STOP"
                break
        if target is not None:
            if (sign > 0 and o >= target) or (sign < 0 and o <= target):
                exit_ts, exit_price, reason = t, float(o), "TARGET"
                break
            if (sign > 0 and h >= target) or (sign < 0 and lo <= target):
                exit_ts, exit_price, reason = t, float(target), "TARGET"
                break
        best = max(best, h) if sign > 0 else min(best, lo)
        if tsl_parts is not None and stop is not None:
            moved = tsl.tsl_stop(side, entry, tsl_parts[0], tsl_parts[1], best)
            stop = max(stop, moved) if sign > 0 else min(stop, moved)
        if kind == "SUPERTREND":
            closed_at = t + 60
            j = int(np.searchsorted(prep.bar_close_at, closed_at, side="left"))
            if j < len(prep.bar_close_at) and int(prep.bar_close_at[j]) == closed_at:
                line = _st_guard(prep, j, side, float("inf") if sign > 0 else float("-inf"))
                if line is not None:
                    stop = line if stop is None else (max(stop, line) if sign > 0 else min(stop, line))
    if exit_ts is None:
        exit_ts, exit_price = int(prep.ts[last]) + 60, float(prep.close[last])
    pct = sign * (exit_price - entry) / entry * 100
    return {"entry_ts": entry_ts, "entry_price": round(entry, 2), "exit_ts": int(exit_ts),
            "exit_price": round(exit_price, 2), "reason": reason, "pct": round(pct, 4), "stop": used}


def tape_window(rows: list[dict]) -> tuple[dt.date, dt.date] | None:
    days = sorted({dt.datetime.fromtimestamp(int(r["ts"]), IST).date() for r in rows if r.get("ts")})
    if not days:
        return None
    return days[0] - dt.timedelta(days=WARMUP_DAYS), days[-1]


def cached_tape(symbol: str, first: dt.date, last: dt.date) -> pd.DataFrame:
    """The stock's 1-minute candles for [first, last] from the day cache only: nothing is downloaded or written."""
    import strategy_lab

    wanted = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
    today = dt.datetime.now(IST).date()
    parts, _missing = strategy_lab._read_cached_days(symbol, wanted, today)  # noqa: SLF001
    return strategy_lab._join_days(parts, wanted)  # noqa: SLF001


def follow_all(rows: list[dict], settings: dict, load=None) -> int:
    """Put `follow` on every miss that can be followed (in place). Returns how many were followed."""
    window = tape_window(rows)
    if window is None:
        return 0
    done = 0
    by_symbol: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("symbol") and r.get("ts"):
            by_symbol.setdefault(r["symbol"], []).append(r)
    for symbol, mine in by_symbol.items():
        try:
            tape = (load or cached_tape)(symbol, *window)
        except Exception:  # noqa: BLE001 - a stock without cached candles is left to the held-to-close estimate
            continue
        if tape is None or not len(tape):
            continue
        cfg = stock_cfg(settings, symbol)
        # A stock with a split: the prices the run played, on each miss's own day (split_adjust.py).
        run = split_adjust.cached_for_run(settings, symbol, *window, load or cached_tape)
        preps: dict[float, Prepared] = {}
        for r in mine:
            day = dt.datetime.fromtimestamp(int(r["ts"]), IST).date()
            scale = split_adjust.factor_on(run["acts"], day) if run and run["basis"] == split_adjust.OLD else 1.0
            if scale not in preps:
                preps[scale] = Prepared(split_adjust.priced(run["tape"], run["acts"], run["basis"], day) if run else tape, cfg)
            got = follow(r, preps[scale])
            if got is not None:
                r["follow"] = got
                done += 1
    return done
