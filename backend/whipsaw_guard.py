"""Whipsaw and give-back guards (whipsaw_guard.py; owner's request, Dec 2026).

Two problems with a lagging entry such as the three-SMA stack: (1) the lines line up only after the move has run, so the
bot often buys a stretched price, the price turns at once and the exit (an opposite cross / stack) comes much later, at
a loss; (2) a trade runs to a big open profit, the move tires and turns, and the late exit closes it with little left.
Three rules, each off by default, per bot and per stock, PAPER and LIVE, replays too. None places an order itself: the
entry check goes through `_entry_block`, the exits through the bot's `_exit_now` (a LIVE stop is cancelled first).

**Don't chase** (`use_stretch`, entry check `stretch`, chart ✕ "Stretch"): refuse an entry while the closed signal
candle's close is more than `stretch_max_atr` (1.5) × ATR 14 beyond the line on the trade's side (`stretch_line` FAST =
SMA fast, default, or SLOW = SMA slow): a buy far above the line is a chase. Late entry (and the room check's wait) can
take it on a later candle once the price has come back toward the line. Not enough candles refuses like the other
checks.

**Setup failed exit** (`fail_exit`, `FAIL_REASON` "SETUP_FAILED"): where the trade is wrong is decided at the entry.
On each candle the bot's exits read (`_exit_minutes`) that closed after the entry, within the first `fail_candles` (3,
0 = any time) of them, the trade closes when the candle closes beyond that level against it:
`fail_level` SIGNAL (default) = the low of the signal candle (the last candle closed before the entry) for a buy, its
high for a sell; MEDIUM = the middle SMA (`sma_medium` when set, else SMA slow). `fail_buffer_atr` (0, up to 2) × ATR
beyond the level is allowed first. A close, not a touch, so a wick does not stop it out; it reacts on the first candle
instead of waiting for the SMAs to cross back.

**Peak guard** (`peak_guard`, `PEAK_REASON` "PEAK_GUARD"): nobody knows the top, so the trade tightens when the move
looks tired. Once the best price since the entry is at least `peak_min_atr` (1.5) × the ATR at entry in profit, a
closed candle after the entry showing a sign of a peak arms it: a climax candle in the trade's way (range at least
`peak_climax_atr` 2.0 × ATR, 0 = not read) or the close stretched at least `peak_stretch_atr` (2.5, 0 = not read) × ATR
beyond SMA fast. From then the trade keeps `peak_keep` (85) % of its best profit: a price at or through that floor closes
it, and with the stop on the stop is moved up to it (tighter only). Armed state is memory only (a restart waits for the
next sign). Pure helpers here; `StrategyEngine._watch_setup_failed` / `_watch_peak_guard` call them.
"""
from __future__ import annotations

import math

import pandas as pd

FAIL_REASON = "SETUP_FAILED"
PEAK_REASON = "PEAK_GUARD"

STRETCH_LINES = ("FAST", "SLOW")
STRETCH_DEFAULT, STRETCH_MIN, STRETCH_MAX = 1.5, 0.2, 10.0
FAIL_LEVELS = ("SIGNAL", "MEDIUM")
FAIL_CANDLES_DEFAULT, FAIL_CANDLES_MAX = 3, 30
FAIL_BUFFER_MAX = 2.0
PEAK_MIN_DEFAULT, PEAK_MIN_MAX = 1.5, 20.0
PEAK_CLIMAX_DEFAULT, PEAK_STRETCH_DEFAULT, PEAK_SIGN_MAX = 2.0, 2.5, 20.0
PEAK_KEEP_DEFAULT = 85.0
ATR_PERIOD = 14


def _num(cfg, name: str, default: float, lo: float, hi: float) -> float:
    raw = getattr(cfg, name, None)
    try:
        value = float(default if raw is None else raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    return max(lo, min(hi, value))


def _choice(cfg, name: str, choices: tuple[str, ...]) -> str:
    value = str(getattr(cfg, name, None) or choices[0]).upper()
    return value if value in choices else choices[0]


# ------------------------------------------------------------------ settings
def stretch_on(cfg) -> bool:
    return bool(getattr(cfg, "use_stretch", False))


def stretch_line(cfg) -> str:
    return _choice(cfg, "stretch_line", STRETCH_LINES)


def stretch_max(cfg) -> float:
    return _num(cfg, "stretch_max_atr", STRETCH_DEFAULT, STRETCH_MIN, STRETCH_MAX)


def fail_on(cfg) -> bool:
    return bool(getattr(cfg, "fail_exit", False))


def fail_level(cfg) -> str:
    return _choice(cfg, "fail_level", FAIL_LEVELS)


def fail_candles(cfg) -> int:
    return int(_num(cfg, "fail_candles", FAIL_CANDLES_DEFAULT, 0, FAIL_CANDLES_MAX))


def fail_buffer(cfg) -> float:
    return _num(cfg, "fail_buffer_atr", 0.0, 0.0, FAIL_BUFFER_MAX)


def peak_on(cfg) -> bool:
    return bool(getattr(cfg, "peak_guard", False))


def peak_min(cfg) -> float:
    return _num(cfg, "peak_min_atr", PEAK_MIN_DEFAULT, 0.0, PEAK_MIN_MAX)


def peak_climax(cfg) -> float:
    return _num(cfg, "peak_climax_atr", PEAK_CLIMAX_DEFAULT, 0.0, PEAK_SIGN_MAX)


def peak_stretch(cfg) -> float:
    return _num(cfg, "peak_stretch_atr", PEAK_STRETCH_DEFAULT, 0.0, PEAK_SIGN_MAX)


def peak_keep(cfg) -> float:
    return _num(cfg, "peak_keep", PEAK_KEEP_DEFAULT, 10.0, 99.0)


# ------------------------------------------------------------------ candle arithmetic
def _cols(closed: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    return tuple(pd.to_numeric(closed[c], errors="coerce") for c in ("open", "high", "low", "close"))  # type: ignore[return-value]


def atr_series(closed: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    """Wilder ATR of these candles (the same arithmetic as indicators.enrich's atr_14)."""
    _o, high, low, close = _cols(closed)
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def _sma(closed: pd.DataFrame, n: int) -> pd.Series:
    return pd.to_numeric(closed["close"], errors="coerce").rolling(max(1, int(n))).mean()


def _periods(cfg) -> tuple[int, int, int]:
    fast = int(getattr(cfg, "sma_fast", 9) or 9)
    slow = int(getattr(cfg, "sma_slow", 21) or 21)
    try:
        medium = int(getattr(cfg, "sma_medium", 0) or 0)
    except (TypeError, ValueError):
        medium = 0
    return fast, (medium if fast < medium < slow else slow), slow


def _finite(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


# ------------------------------------------------------------------ don't chase
def stretch_read(frame: pd.DataFrame | None, direction: str, cfg) -> dict | None:
    """{close, line, atr, atrs, name} for the newest closed candle (the frame's last row is the forming one)."""
    if frame is None or len(frame) < 2:
        return None
    closed = frame.iloc[:-1]
    fast, _mid, slow = _periods(cfg)
    n = fast if stretch_line(cfg) == "FAST" else slow
    if len(closed) < max(n, ATR_PERIOD + 1):
        return None
    line = _finite(_sma(closed, n).iloc[-1])
    atr = _finite(atr_series(closed).iloc[-1])
    close = _finite(closed["close"].iloc[-1])
    if line is None or close is None or atr is None or atr <= 0:
        return None
    sign = 1.0 if direction == "LONG" else -1.0
    return {"close": close, "line": line, "atr": atr, "atrs": (close - line) * sign / atr, "name": f"SMA {n}"}


def stretch_reason(frame: pd.DataFrame | None, direction: str, cfg) -> str | None:
    """Why the entry is refused (a chase), or None when it may go."""
    got = stretch_read(frame, direction, cfg)
    if got is None:
        return "Stretch: not enough candles for the SMA and ATR yet"
    k = stretch_max(cfg)
    if got["atrs"] > k:
        side = "above" if direction == "LONG" else "below"
        return (f"Stretch: close {got['close']:.2f} is {got['atrs']:.2f} ATR {side} {got['name']} "
                f"{got['line']:.2f}, more than {k:g} ATR (don't chase; wait for a pullback)")
    return None


def stretch_passed(frame: pd.DataFrame | None, direction: str, cfg) -> str:
    got = stretch_read(frame, direction, cfg)
    if got is None:
        return "Stretch: not read"
    return f"Stretch: {got['atrs']:+.2f} ATR from {got['name']} (at most {stretch_max(cfg):g})"


# ------------------------------------------------------------------ setup failed
def candles_after(closed: pd.DataFrame, span_sec: int, opened_ts: float) -> int:
    """Closed candles that closed after the entry moment."""
    ts = pd.to_numeric(closed["ts"], errors="coerce")
    return int((ts + span_sec > opened_ts).sum())


def signal_candle(closed: pd.DataFrame, span_sec: int, opened_ts: float) -> pd.Series | None:
    """The last candle that had closed by the entry (the signal candle), or None."""
    ts = pd.to_numeric(closed["ts"], errors="coerce")
    before = closed[(ts + span_sec) <= opened_ts + 1]
    return None if before.empty else before.iloc[-1]


def fail_verdict(closed: pd.DataFrame, side: str, cfg, span_sec: int, opened_ts: float) -> tuple[bool, str]:
    """(close it?, why) on the newest of these closed candles."""
    if closed is None or len(closed) < 2:
        return False, ""
    after = candles_after(closed, span_sec, opened_ts)
    if after <= 0:
        return False, ""
    limit = fail_candles(cfg)
    if limit and after > limit:
        return False, ""
    close = _finite(closed["close"].iloc[-1])
    if close is None:
        return False, ""
    atr = _finite(atr_series(closed).iloc[-1]) if len(closed) > ATR_PERIOD else None
    buffer = fail_buffer(cfg) * (atr or 0.0)
    if fail_level(cfg) == "SIGNAL":
        bar = signal_candle(closed, span_sec, opened_ts)
        if bar is None:
            return False, ""
        level = _finite(bar["low"] if side == "LONG" else bar["high"])
        name = "the signal candle's low" if side == "LONG" else "the signal candle's high"
    else:
        _f, mid, _s = _periods(cfg)
        level = _finite(_sma(closed, mid).iloc[-1])
        name = f"SMA {mid}"
    if level is None:
        return False, ""
    if side == "LONG" and close < level - buffer:
        return True, f"candle {after} after the entry closed at {close:.2f}, under {name} {level:.2f}" + (
            f" − {fail_buffer(cfg):g} ATR" if buffer else "")
    if side == "SHORT" and close > level + buffer:
        return True, f"candle {after} after the entry closed at {close:.2f}, over {name} {level:.2f}" + (
            f" + {fail_buffer(cfg):g} ATR" if buffer else "")
    return False, ""


# ------------------------------------------------------------------ peak guard
def best_profit(direction: str, entry: float, best: float | None) -> float:
    if best is None:
        return 0.0
    return max(0.0, (best - entry) if direction == "LONG" else (entry - best))


def peak_sign(closed: pd.DataFrame, side: str, cfg) -> str | None:
    """A sign of a peak on the newest closed candle in the trade's way, in words, or None."""
    if closed is None or len(closed) < ATR_PERIOD + 2:
        return None
    o, h, l, c = (_finite(s.iloc[-1]) for s in _cols(closed))
    if None in (o, h, l, c):
        return None
    atrs = atr_series(closed)
    atr = _finite(atrs.iloc[-2])  # the ATR before this candle, so the candle does not measure itself
    if atr is None or atr <= 0:
        return None
    sign = 1.0 if side == "LONG" else -1.0
    climax = peak_climax(cfg)
    if climax > 0 and (c - o) * sign > 0 and (h - l) >= climax * atr:
        return f"climax candle {(h - l) / atr:.1f} ATR tall"
    stretch = peak_stretch(cfg)
    if stretch > 0:
        fast, _m, _s = _periods(cfg)
        line = _finite(_sma(closed, fast).iloc[-1])
        if line is not None and (c - line) * sign >= stretch * atr:
            return f"close {(c - line) * sign / atr:.1f} ATR beyond SMA {fast}"
    return None


def peak_floor(direction: str, entry: float, best: float, cfg) -> float:
    """The price that keeps `peak_keep` % of the best profit."""
    sign = 1.0 if direction == "LONG" else -1.0
    return entry + sign * best_profit(direction, entry, best) * peak_keep(cfg) / 100.0


def hit(direction: str, price: float, level: float) -> bool:
    return price <= level if direction == "LONG" else price >= level
