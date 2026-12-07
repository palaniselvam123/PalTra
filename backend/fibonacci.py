"""Fibonacci levels on the last swing: an entry check, a wait-for-pullback order and an extension target.

Owner's request (all off by default; per bot and per stock, PAPER and LIVE, replays too). The swing is the most
recent move on the bot's own closed candles (the candles its exits read, `_exit_minutes`): the lowest low and the
highest high of the last `fib_lookback` (20) closed candles. For a buy it must be an **up leg** (the low came before
the high), for a sell a **down leg** (the high before the low); a leg smaller than `fib_min_swing_pct` (0.3) % of the
price is no swing.

    retracement r %   long:  high − r × (high − low)        short: low + r × (high − low)
    extension e %     long:  low + e × (high − low)         short: high − e × (high − low)

**Entry check** (`use_fib`, check name `fib`, chart ✕ "Fib"): through `strategy_engine._entry_block` like the other
checks, the closed signal candle's close must sit inside the pullback zone `fib_zone_from`..`fib_zone_to` (38.2 to
61.8 %) of the swing on the signal's side; no swing refuses. A signal at a fresh high (0 % pullback) or below the swing
low (past 100 %) is refused. Not read while a Fibonacci pullback order waits (that order already enters on a level).

**Wait for a pullback** (`fib_pull`, `fib_pull_level` 50 %, `fib_pull_candles` 3): the entry does not go at once; it
waits as a `PullbackOrder` at that retracement of the swing on the real order's side (a flipped stock's buy signal
sells, so it waits on the down leg). `_watch_pullbacks` fills it on the first price at or past the level (every entry
rule, the stop, caps and one LIVE bot per stock apply; nothing rests on Groww's book), drops it once the price breaks
the swing's start (the low for a buy, `invalid_at`), the SMAs cross against the signal, or `fib_pull_candles` more
candles close. No swing = the entry goes as it would without it.

**Extension target** (`fib_target`, `fib_target_ext` 161.8 %): worked out once per trade from the candles closed before
the entry on the trade's real side; a price at or past it closes the trade in profit (`FIB_TARGET` via `_exit_now`,
LIVE stop cancelled first; a LIVE position restored without its stop id is left to that stop). A level not beyond the
entry, or no swing, means no target for that trade.

Nothing here places or changes an order.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

DEFAULT_LOOKBACK = 20
MIN_LOOKBACK = 5
MAX_LOOKBACK = 200
DEFAULT_MIN_SWING = 0.3
MAX_MIN_SWING = 10.0
DEFAULT_ZONE_FROM = 38.2
DEFAULT_ZONE_TO = 61.8
DEFAULT_PULL_LEVEL = 50.0
DEFAULT_PULL_CANDLES = 3
MAX_PULL_CANDLES = 10
DEFAULT_TARGET_EXT = 161.8
MIN_TARGET_EXT = 100.0
MAX_TARGET_EXT = 500.0

#: Retracements and extensions traders read (the Settings menus offer these; any number in range is accepted).
RETRACEMENTS = (23.6, 38.2, 50.0, 61.8, 78.6)
EXTENSIONS = (127.2, 161.8, 200.0, 261.8)

EXIT_REASON = "FIB_TARGET"
NOTE = "fibonacci"


@dataclass(frozen=True)
class Swing:
    direction: str  # LONG = up leg (low first), SHORT = down leg (high first)
    low: float
    high: float
    low_ts: int
    high_ts: int

    @property
    def span(self) -> float:
        return self.high - self.low


def _num(value, default: float, lo: float, hi: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(out):
        return default
    return max(lo, min(hi, out))


def check_on(cfg) -> bool:
    return bool(getattr(cfg, "use_fib", False))


def pull_on(cfg) -> bool:
    return bool(getattr(cfg, "fib_pull", False))


def target_on(cfg) -> bool:
    return bool(getattr(cfg, "fib_target", False))


def lookback(cfg) -> int:
    return int(_num(getattr(cfg, "fib_lookback", DEFAULT_LOOKBACK), DEFAULT_LOOKBACK, MIN_LOOKBACK, MAX_LOOKBACK))


def min_swing(cfg) -> float:
    return _num(getattr(cfg, "fib_min_swing_pct", DEFAULT_MIN_SWING), DEFAULT_MIN_SWING, 0.0, MAX_MIN_SWING)


def zone(cfg) -> tuple[float, float]:
    """The pullback zone in % (low, high), put in order."""
    a = _num(getattr(cfg, "fib_zone_from", DEFAULT_ZONE_FROM), DEFAULT_ZONE_FROM, 0.0, 100.0)
    b = _num(getattr(cfg, "fib_zone_to", DEFAULT_ZONE_TO), DEFAULT_ZONE_TO, 0.0, 100.0)
    return (a, b) if a <= b else (b, a)


def pull_level(cfg) -> float:
    return _num(getattr(cfg, "fib_pull_level", DEFAULT_PULL_LEVEL), DEFAULT_PULL_LEVEL, 0.0, 100.0)


def pull_candles(cfg) -> int:
    return int(_num(getattr(cfg, "fib_pull_candles", DEFAULT_PULL_CANDLES), DEFAULT_PULL_CANDLES, 1, MAX_PULL_CANDLES))


def target_ext(cfg) -> float:
    return _num(getattr(cfg, "fib_target_ext", DEFAULT_TARGET_EXT), DEFAULT_TARGET_EXT, MIN_TARGET_EXT, MAX_TARGET_EXT)


def _pct(value: float) -> str:
    return f"{value:g}%"


def read_swing(closed: pd.DataFrame | None, direction: str, cfg) -> tuple[Swing | None, str | None]:
    """The swing on the last `fib_lookback` closed candles for `direction`, or (None, why there is none)."""
    n = lookback(cfg)
    if closed is None or getattr(closed, "empty", True) or not {"high", "low"} <= set(closed.columns):
        return None, "no candles yet"
    win = closed.tail(n)
    highs = pd.to_numeric(win["high"], errors="coerce")
    lows = pd.to_numeric(win["low"], errors="coerce")
    ok = highs.notna() & lows.notna()
    if int(ok.sum()) < 3:
        return None, "too few candles"
    highs, lows = highs[ok].to_numpy(), lows[ok].to_numpy()
    stamps = pd.to_numeric(win["ts"], errors="coerce")[ok].to_numpy() if "ts" in win.columns else range(len(highs))
    hi_at, lo_at = int(highs.argmax()), int(lows.argmin())
    high, low = float(highs[hi_at]), float(lows[lo_at])
    if not (high > low > 0):
        return None, "no price range"
    size = (high - low) / low * 100.0
    floor = min_swing(cfg)
    if size < floor:
        return None, f"the last {n} candles moved only {size:.2f}% (swing under {floor:g}%)"
    if direction == "LONG" and not lo_at < hi_at:
        return None, f"no up swing in the last {n} candles (the low came after the high)"
    if direction == "SHORT" and not hi_at < lo_at:
        return None, f"no down swing in the last {n} candles (the high came after the low)"
    return Swing(direction, low, high, int(stamps[lo_at]), int(stamps[hi_at])), None


def retracement(swing: Swing, price: float) -> float:
    """How far `price` has pulled back into the swing, in % (0 = at its end, 100 = back at its start)."""
    if swing.span <= 0:
        return 0.0
    back = swing.high - price if swing.direction == "LONG" else price - swing.low
    return back / swing.span * 100.0


def level(swing: Swing, pct: float) -> float:
    """The `pct` % retracement of the swing."""
    return swing.high - pct / 100.0 * swing.span if swing.direction == "LONG" else swing.low + pct / 100.0 * swing.span


def extension(swing: Swing, pct: float) -> float:
    """The `pct` % extension of the swing (161.8 = 0.618 of the swing beyond its end)."""
    return swing.low + pct / 100.0 * swing.span if swing.direction == "LONG" else swing.high - pct / 100.0 * swing.span


def _closed(frame: pd.DataFrame | None) -> pd.DataFrame | None:
    if frame is None or getattr(frame, "empty", True) or len(frame) < 2:
        return None
    return frame.iloc[:-1]


def _swing_text(swing: Swing) -> str:
    return f"{swing.low:.2f} → {swing.high:.2f}" if swing.direction == "LONG" else f"{swing.high:.2f} → {swing.low:.2f}"


def entry_reason(frame: pd.DataFrame | None, direction: str, cfg) -> str | None:
    """Why the Fibonacci check refuses this entry (the signal candle's close outside the pullback zone), or None."""
    closed = _closed(frame)
    swing, why = read_swing(closed, direction, cfg)
    if swing is None:
        return f"Fibonacci: {why}"
    close = float(pd.to_numeric(closed["close"], errors="coerce").iloc[-1])
    if not math.isfinite(close):
        return "Fibonacci: no close yet"
    back = retracement(swing, close)
    lo, hi = zone(cfg)
    if lo <= back <= hi:
        return None
    # Joined without "; ": the engine splits a refusal into checks on "; ".
    return (
        f"Fibonacci: close {close:.2f} is a {back:.1f}% pullback of the {_swing_text(swing)} swing, "
        f"outside {_pct(lo)}-{_pct(hi)}"
    )


def passed_text(frame: pd.DataFrame | None, direction: str, cfg) -> str:
    closed = _closed(frame)
    swing, _ = read_swing(closed, direction, cfg)
    if swing is None:
        return "Fibonacci zone"
    close = float(pd.to_numeric(closed["close"], errors="coerce").iloc[-1])
    return f"Fibonacci: {retracement(swing, close):.1f}% pullback of the {_swing_text(swing)} swing"


def pull_plan(frame: pd.DataFrame | None, real: str, cfg) -> tuple[float, float, Swing] | None:
    """(limit, invalid_at, swing) for the wait-for-pullback order on the real order's side, or None (no swing)."""
    swing, _ = read_swing(_closed(frame), real, cfg)
    if swing is None:
        return None
    start = swing.low if real == "LONG" else swing.high
    return level(swing, pull_level(cfg)), start, swing


def target_for(closed: pd.DataFrame | None, direction: str, entry: float, cfg) -> tuple[float, Swing] | None:
    """(target price, swing) for a trade on `direction` entered at `entry`, from candles closed before the entry;
    None when there is no swing or the extension is not beyond the entry (in profit)."""
    swing, _ = read_swing(closed, direction, cfg)
    if swing is None:
        return None
    goal = extension(swing, target_ext(cfg))
    if (direction == "LONG" and goal <= entry) or (direction == "SHORT" and goal >= entry):
        return None
    return goal, swing


def reached(direction: str, price: float | None, goal: float) -> bool:
    if price is None or price <= 0:
        return False
    return price >= goal if direction == "LONG" else price <= goal


def closed_before(frame: pd.DataFrame | None, entry_ts: float, span_sec: int) -> pd.DataFrame | None:
    """The candles of `frame` that had closed by `entry_ts` (start + candle length at or before it)."""
    if frame is None or getattr(frame, "empty", True) or "ts" not in frame.columns:
        return None
    stamps = pd.to_numeric(frame["ts"], errors="coerce")
    return frame[(stamps + int(span_sec)) <= float(entry_ts)]
