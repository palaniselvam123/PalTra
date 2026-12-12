"""Indicator library: the indicators of Groww's chart as entry checks and exits (owner's request: "there are a lot of
indicators in the Groww app, I don't know what they are for; let me try every one in the Strategy lab").

Every indicator here is read the same plain way, on the bot's own closed candles:

* **bullish** (it agrees with a buy), **bearish** (it agrees with a sell) or **no view**;
* as an **entry check** (``ind_entry``, a CSV of keys, "" = off): every ticked indicator must agree with the signal's
  side on the closed signal candle, else the entry is refused like the other checks (so late entry can retry it);
* as an **exit** (``ind_exit``, a CSV of keys, "" = off): a trade closes (``INDICATOR_EXIT``) on the first candle closed
  after the entry on which a ticked indicator **turns** against it (it was not against it on the candle before).

The lengths are the usual defaults of Groww's / TradingView's chart, fixed here on purpose: the question the lab
answers is "does this indicator help my strategy at all", not "which of 500 lengths fits the past best". Each entry of
``CATALOG`` says what the indicator is, what it is used for and how this library reads it.

Every reading only looks back (closed candles up to the one judged), so the lab, a replay and the live bot read the
same answer. Volume indicators use the shares traded in each candle (Groww's running session total differenced; the
first candle of a session has none and counts as 0).

Per bot and per stock, PAPER and LIVE, replays too. Nothing here places an order: the exit goes through the bot's
``_exit_now`` like every other exit.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Callable

import numpy as np
import pandas as pd

from indicators import derive_minute_volume, rsi_wilder

REASON = "INDICATOR_EXIT"
#: The lab's rule names for these: "i_" + key, in its entry-check and exit lists.
PREFIX = "i_"
#: Closed candles kept when the live bot reads an indicator (the longest look-back is about 110 candles; the
#: smoothed ones settle well inside this).
LIVE_BARS = 600
MAX_KEYS = 12

GROUPS = {
    "momentum": "Momentum (how fast the price is moving)",
    "trend": "Trend (which way the price is heading)",
    "volume": "Volume (is money behind the move)",
    "regime": "Trending or sideways",
}


class Base:
    """The candles as float series, with the pieces several indicators share worked out once."""

    def __init__(self, frame: pd.DataFrame):
        self.frame = frame
        idx = frame.index
        self.o = pd.to_numeric(frame["open"], errors="coerce").astype(float)
        self.h = pd.to_numeric(frame["high"], errors="coerce").astype(float)
        self.l = pd.to_numeric(frame["low"], errors="coerce").astype(float)
        self.c = pd.to_numeric(frame["close"], errors="coerce").astype(float)
        self.n = len(idx)

    @cached_property
    def v(self) -> pd.Series:
        return derive_minute_volume(self.frame).fillna(0.0).clip(lower=0.0)

    @cached_property
    def hl2(self) -> pd.Series:
        return (self.h + self.l) / 2.0

    @cached_property
    def tp(self) -> pd.Series:
        return (self.h + self.l + self.c) / 3.0

    @cached_property
    def pc(self) -> pd.Series:
        return self.c.shift(1)

    @cached_property
    def tr(self) -> pd.Series:
        pc = self.pc
        return pd.concat([self.h - self.l, (self.h - pc).abs(), (self.l - pc).abs()], axis=1).max(axis=1)

    @cached_property
    def adl(self) -> pd.Series:
        span = (self.h - self.l).replace(0.0, np.nan)
        mfm = ((self.c - self.l) - (self.h - self.c)) / span
        return (mfm.fillna(0.0) * self.v).cumsum()


def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _rma(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def _sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n).mean()


def _wma(s: pd.Series, n: int) -> pd.Series:
    w = np.arange(1, n + 1, dtype=float)
    return s.rolling(n).apply(lambda a: float(np.dot(a, w) / w.sum()), raw=True)


def _pair(a, b) -> tuple[np.ndarray, np.ndarray]:
    """bullish where a > b, bearish where a < b (never on a missing value)."""
    x = np.asarray(a, dtype=float)
    y = np.broadcast_to(np.asarray(b, dtype=float), x.shape)
    ok = np.isfinite(x) & np.isfinite(y)
    with np.errstate(invalid="ignore"):
        return ok & (x > y), ok & (x < y)


def _cci(b: Base):
    ma = _sma(b.tp, 20)
    md = b.tp.rolling(20).apply(lambda a: float(np.mean(np.abs(a - a.mean()))), raw=True)
    return _pair((b.tp - ma) / (0.015 * md.replace(0.0, np.nan)), 0.0)


def _mfi(b: Base):
    flow = b.tp * b.v
    up = flow.where(b.tp > b.tp.shift(1), 0.0).rolling(14).sum()
    down = flow.where(b.tp < b.tp.shift(1), 0.0).rolling(14).sum()
    total = (up + down).replace(0.0, np.nan)
    return _pair(100.0 * up / total, 50.0)


def _roc(b: Base):
    return _pair(b.c, b.c.shift(9))


def _mom(b: Base):
    return _pair(b.c, b.c.shift(10))


def _stoch_k(c: pd.Series, h: pd.Series, l: pd.Series, n: int) -> pd.Series:
    hh, ll = h.rolling(n).max(), l.rolling(n).min()
    return 100.0 * (c - ll) / (hh - ll).replace(0.0, np.nan)


def _stoch(b: Base):
    k = _sma(_stoch_k(b.c, b.h, b.l, 14), 3)
    return _pair(k, _sma(k, 3))


def _stochrsi(b: Base):
    r = rsi_wilder(b.c, 14)
    k = _sma(_stoch_k(r, r, r, 14), 3)
    return _pair(k, _sma(k, 3))


def _willr(b: Base):
    return _pair(_stoch_k(b.c, b.h, b.l, 14), 50.0)


def _ao(b: Base):
    return _pair(_sma(b.hl2, 5), _sma(b.hl2, 34))


def _trix(b: Base):
    e = _ema(_ema(_ema(np.log(b.c.where(b.c > 0)), 18), 18), 18)
    return _pair(e, e.shift(1))


def _tsi_line(c: pd.Series, long: int, short: int) -> pd.Series:
    m = c.diff()
    return 100.0 * _ema(_ema(m, long), short) / _ema(_ema(m.abs(), long), short).replace(0.0, np.nan)


def _tsi(b: Base):
    return _pair(_tsi_line(b.c, 25, 13), 0.0)


def _smi(b: Base):
    t = _tsi_line(b.c, 20, 5)
    return _pair(t, _ema(t, 5))


def _uo(b: Base):
    low = pd.concat([b.l, b.pc], axis=1).min(axis=1)
    bp = b.c - low
    tr = pd.concat([b.h, b.pc], axis=1).max(axis=1) - low
    avg = [bp.rolling(n).sum() / tr.rolling(n).sum().replace(0.0, np.nan) for n in (7, 14, 28)]
    return _pair(100.0 * (4 * avg[0] + 2 * avg[1] + avg[2]) / 7.0, 50.0)


def _cmo(b: Base):
    d = b.c.diff()
    return _pair(d.clip(lower=0).rolling(9).sum(), (-d.clip(upper=0)).rolling(9).sum())


def _dpo(b: Base):
    return _pair(b.c, _sma(b.c, 21).shift(21 // 2 + 1))


def _coppock(b: Base):
    r = (b.c / b.c.shift(14) - 1.0) + (b.c / b.c.shift(11) - 1.0)
    return _pair(_wma(r, 10), 0.0)


def _kst(b: Base):
    def part(n: int, smooth: int) -> pd.Series:
        return _sma(b.c / b.c.shift(n) - 1.0, smooth)

    k = part(10, 10) + 2 * part(15, 10) + 3 * part(20, 10) + 4 * part(30, 15)
    return _pair(k, _sma(k, 9))


def _swma(s: pd.Series) -> pd.Series:
    return (s + 2 * s.shift(1) + 2 * s.shift(2) + s.shift(3)) / 6.0


def _rvgi(b: Base):
    r = _swma(b.c - b.o).rolling(10).sum() / _swma(b.h - b.l).rolling(10).sum().replace(0.0, np.nan)
    return _pair(r, _swma(r))


def _fisher(b: Base):
    hh, ll = b.hl2.rolling(9).max(), b.hl2.rolling(9).min()
    raw = ((b.hl2 - ll) / (hh - ll).replace(0.0, np.nan) - 0.5).to_numpy(dtype=float)
    out = np.full(b.n, np.nan)
    value = fish = 0.0
    for i in range(b.n):
        if not np.isfinite(raw[i]):
            continue
        value = max(-0.999, min(0.999, 0.66 * raw[i] + 0.67 * value))
        fish = 0.5 * np.log((1 + value) / (1 - value)) + 0.5 * fish
        out[i] = fish
    s = pd.Series(out, index=b.c.index)
    return _pair(s, s.shift(1))


def _crsi(b: Base):
    d = np.sign(b.c.diff().fillna(0.0).to_numpy())
    streak = np.zeros(b.n)
    for i in range(1, b.n):
        streak[i] = streak[i - 1] + d[i] if d[i] != 0 and np.sign(streak[i - 1]) in (0, d[i]) else d[i]
    one = b.c.pct_change(fill_method=None)
    rank = one.rolling(100).apply(lambda a: float(np.mean(a[:-1] < a[-1]) * 100.0), raw=True)
    crsi = (rsi_wilder(b.c, 3) + rsi_wilder(pd.Series(streak, index=b.c.index), 2) + rank) / 3.0
    return _pair(crsi, 50.0)


def _rvi(b: Base):
    std = b.c.rolling(10).std(ddof=0)
    d = b.c.diff()
    up = _ema(std.where(d > 0, 0.0), 14)
    down = _ema(std.where(d <= 0, 0.0), 14)
    return _pair(up, down)


def _ppo(b: Base):
    return _pair(_ema(b.c, 10), _ema(b.c, 21))


def _majority(b: Base):
    share = (b.c > b.o).astype(float).rolling(14).mean() * 100.0
    return _pair(share, 50.0)


def _dmi(b: Base):
    up, down = b.h.diff(), -b.l.diff()
    plus = up.where((up > down) & (up > 0), 0.0)
    minus = down.where((down > up) & (down > 0), 0.0)
    atr = _rma(b.tr, 14).replace(0.0, np.nan)
    return _pair(_rma(plus, 14) / atr, _rma(minus, 14) / atr)


def _aroon(b: Base):
    n = 14
    up = b.h.rolling(n + 1).apply(lambda a: float(np.argmax(a[::-1])), raw=True)
    down = b.l.rolling(n + 1).apply(lambda a: float(np.argmin(a[::-1])), raw=True)
    # candles since the highest high / lowest low: fewer = that side is fresher
    return _pair(down, up)


def _vortex(b: Base):
    plus = (b.h - b.l.shift(1)).abs().rolling(14).sum()
    minus = (b.l - b.h.shift(1)).abs().rolling(14).sum()
    return _pair(plus, minus)


def _psar(b: Base):
    h, l, c = b.h.to_numpy(dtype=float), b.l.to_numpy(dtype=float), b.c.to_numpy(dtype=float)
    sar = np.full(b.n, np.nan)
    start = next((i for i in range(1, b.n) if np.isfinite(h[i]) and np.isfinite(h[i - 1])), None)
    if start is None:
        return _pair(sar, sar)
    up = c[start] >= c[start - 1]
    ep = h[start] if up else l[start]
    value = l[start - 1] if up else h[start - 1]
    af = 0.02
    sar[start] = value
    for i in range(start + 1, b.n):
        if not (np.isfinite(h[i]) and np.isfinite(l[i])):
            sar[i] = value
            continue
        value = value + af * (ep - value)
        if up:
            value = min(value, l[i - 1], l[i - 2] if i >= 2 else l[i - 1])
            if l[i] < value:
                up, value, ep, af = False, ep, l[i], 0.02
            elif h[i] > ep:
                ep, af = h[i], min(0.2, af + 0.02)
        else:
            value = max(value, h[i - 1], h[i - 2] if i >= 2 else h[i - 1])
            if h[i] > value:
                up, value, ep, af = True, ep, h[i], 0.02
            elif l[i] < ep:
                ep, af = l[i], min(0.2, af + 0.02)
        sar[i] = value
    return _pair(c, sar)


def _ichimoku(b: Base):
    def mid(n: int) -> pd.Series:
        return (b.h.rolling(n).max() + b.l.rolling(n).min()) / 2.0

    a = ((mid(9) + mid(26)) / 2.0).shift(26)
    span_b = mid(52).shift(26)
    top = pd.concat([a, span_b], axis=1).max(axis=1, skipna=False)
    bottom = pd.concat([a, span_b], axis=1).min(axis=1, skipna=False)
    return _pair(b.c, top)[0], _pair(b.c, bottom)[1]


def _donchian(b: Base):
    return _pair(b.c, (b.h.rolling(20).max() + b.l.rolling(20).min()) / 2.0)


def _keltner(b: Base):
    mid = _ema(b.c, 20)
    band = 2.0 * _rma(b.tr, 10)
    return _pair(b.c, mid + band)[0], _pair(b.c, mid - band)[1]


def _hma(b: Base):
    n = 9
    hull = _wma(2 * _wma(b.c, n // 2) - _wma(b.c, n), int(round(n ** 0.5)))
    return _pair(hull, hull.shift(1))


def _dema(b: Base):
    e = _ema(b.c, 9)
    return _pair(b.c, 2 * e - _ema(e, 9))


def _tema(b: Base):
    e1 = _ema(b.c, 9)
    e2 = _ema(e1, 9)
    return _pair(b.c, 3 * e1 - 3 * e2 + _ema(e2, 9))


def _linreg(b: Base):
    n = 25
    x = np.arange(n, dtype=float)
    x = x - x.mean()
    slope = b.c.rolling(n).apply(lambda a: float(np.dot(a - a.mean(), x)), raw=True)
    return _pair(slope, 0.0)


def _mcginley(b: Base):
    c = b.c.to_numpy(dtype=float)
    out = np.full(b.n, np.nan)
    md = None
    for i in range(b.n):
        if not np.isfinite(c[i]) or c[i] <= 0:
            continue
        md = c[i] if md is None else md + (c[i] - md) / (14 * (c[i] / md) ** 4)
        out[i] = md
    out[:14] = np.nan
    return _pair(c, out)


def _kama(b: Base):
    n = 10
    c = b.c.to_numpy(dtype=float)
    change = b.c.diff(n).abs()
    path = b.c.diff().abs().rolling(n).sum().replace(0.0, np.nan)
    er = (change / path).fillna(0.0).to_numpy(dtype=float)
    fast, slow = 2.0 / 3.0, 2.0 / 31.0
    out = np.full(b.n, np.nan)
    k = None
    for i in range(n, b.n):
        if not np.isfinite(c[i]):
            continue
        sc = (er[i] * (fast - slow) + slow) ** 2
        k = c[i] if k is None else k + sc * (c[i] - k)
        out[i] = k
    return _pair(c, out)


def _smma(b: Base):
    return _pair(b.c, _rma(b.c, 7))


def _above_own_average(line: pd.Series, n: int = 20):
    return _pair(line, _sma(line, n))


def _obv(b: Base):
    return _above_own_average((np.sign(b.c.diff().fillna(0.0)) * b.v).cumsum())


def _cmf(b: Base):
    span = (b.h - b.l).replace(0.0, np.nan)
    mfv = (((b.c - b.l) - (b.h - b.c)) / span).fillna(0.0) * b.v
    return _pair(mfv.rolling(20).sum() / b.v.rolling(20).sum().replace(0.0, np.nan), 0.0)


def _pvt(b: Base):
    return _above_own_average((b.c.pct_change(fill_method=None).fillna(0.0) * b.v).cumsum())


def _efi(b: Base):
    return _pair(_ema(b.c.diff() * b.v, 13), 0.0)


def _eom(b: Base):
    box = b.v.replace(0.0, np.nan) / (b.h - b.l).replace(0.0, np.nan)
    return _pair(_sma((b.hl2.diff() / box).fillna(0.0), 14), 0.0)


def _vwma(b: Base):
    return _pair(b.c, (b.c * b.v).rolling(20).sum() / b.v.rolling(20).sum().replace(0.0, np.nan))


def _adl(b: Base):
    return _above_own_average(b.adl)


def _chaikin(b: Base):
    return _pair(_ema(b.adl, 3), _ema(b.adl, 10))


def _chop(b: Base):
    n = 14
    span = (b.h.rolling(n).max() - b.l.rolling(n).min()).replace(0.0, np.nan)
    chop = 100.0 * np.log10(b.tr.rolling(n).sum() / span) / np.log10(n)
    trending = _pair(50.0 - chop, 0.0)[0]
    return trending, trending


@dataclass(frozen=True)
class Indicator:
    key: str
    label: str
    group: str
    #: what it is and what traders use it for, in plain words
    about: str
    #: how this library reads it as bullish / bearish
    reads: str
    fn: Callable[[Base], tuple]
    #: False = it has no direction (says trending / sideways only): an entry check, never an exit
    exits: bool = True


CATALOG: tuple[Indicator, ...] = (
    # --- momentum -------------------------------------------------------------------------------------------------
    Indicator("cci", "Commodity Channel Index (CCI 20)", "momentum",
              "How far the price is from its 20-candle average, measured against its usual wobble. Used to spot a "
              "move that has real push behind it (above +100 / below -100 is a strong move).",
              "Bullish above 0, bearish below 0.", _cci),
    Indicator("mfi", "Money Flow Index (MFI 14)", "momentum",
              "An RSI that also counts volume: were the last 14 candles' shares traded on up moves or down moves? "
              "Used to check that money, not just price, is going the trade's way.",
              "Bullish above 50, bearish below 50.", _mfi),
    Indicator("roc", "Rate of Change (ROC 9)", "momentum",
              "The price now against 9 candles ago, in %. The plainest speed reading there is.",
              "Bullish when the price is above where it was 9 candles ago, bearish when below.", _roc),
    Indicator("mom", "Momentum (10)", "momentum",
              "The price now minus the price 10 candles ago. Same idea as Rate of Change, in rupees.",
              "Bullish above 0, bearish below 0.", _mom),
    Indicator("stoch", "Stochastic (14, 3, 3)", "momentum",
              "Where the close sits inside the last 14 candles' high-low range (0 = at the low, 100 = at the high). "
              "Used to time entries: %K crossing above %D means the price is turning up inside its range.",
              "Bullish while %K is above %D, bearish while below.", _stoch),
    Indicator("stochrsi", "Stochastic RSI (14, 14, 3, 3)", "momentum",
              "The Stochastic worked out on the RSI instead of the price: a faster, jumpier timing tool.",
              "Bullish while %K is above %D, bearish while below.", _stochrsi),
    Indicator("willr", "Williams %R (14)", "momentum",
              "Like the Stochastic: how close the close is to the top of the last 14 candles' range.",
              "Bullish in the upper half of the range (above -50), bearish in the lower half.", _willr),
    Indicator("ao", "Awesome Oscillator (5, 34)", "momentum",
              "The 5-candle average of the mid price minus the 34-candle one: is the recent push stronger than the "
              "longer one?",
              "Bullish above 0, bearish below 0.", _ao),
    Indicator("trix", "TRIX (18)", "momentum",
              "A triple-smoothed average's rate of change. It ignores small wiggles, so it turns late but rarely "
              "by mistake.",
              "Bullish while it is rising, bearish while falling.", _trix),
    Indicator("tsi", "True Strength Index (25, 13)", "momentum",
              "Double-smoothed momentum: the smoothed price change against the smoothed size of changes.",
              "Bullish above 0, bearish below 0.", _tsi),
    Indicator("smi", "SMI Ergodic (5, 20, 5)", "momentum",
              "A quicker True Strength Index with its own signal line, used like MACD for turns.",
              "Bullish while the line is above its signal line, bearish while below.", _smi),
    Indicator("uo", "Ultimate Oscillator (7, 14, 28)", "momentum",
              "Buying pressure over three time spans (7, 14 and 28 candles) in one number, so one fast spike does "
              "not fool it.",
              "Bullish above 50, bearish below 50.", _uo),
    Indicator("cmo", "Chande Momentum Oscillator (9)", "momentum",
              "The last 9 candles' gains minus their losses, over their total: a rawer RSI.",
              "Bullish when gains outweigh losses, bearish when losses do.", _cmo),
    Indicator("dpo", "Detrended Price Oscillator (21)", "momentum",
              "The price against an older value of its 21-candle average: it takes the trend out to show the "
              "shorter swing.",
              "Bullish above 0, bearish below 0.", _dpo),
    Indicator("coppock", "Coppock Curve (10, 14, 11)", "momentum",
              "A smoothed sum of two rates of change, built to find the start of a new up move.",
              "Bullish above 0, bearish below 0.", _coppock),
    Indicator("kst", "Know Sure Thing (KST)", "momentum",
              "Four rates of change (10, 15, 20, 30 candles) added up, the longer ones counting more, with a signal "
              "line.",
              "Bullish while KST is above its signal line, bearish while below.", _kst),
    Indicator("rvgi", "Relative Vigor Index (10)", "momentum",
              "Do candles close near their highs (vigour) or near their lows? In an up move closes sit above opens.",
              "Bullish while the line is above its signal line, bearish while below.", _rvgi),
    Indicator("fisher", "Fisher Transform (9)", "momentum",
              "Stretches the price's place in its 9-candle range so turns show as sharp peaks. Used for early "
              "turning points.",
              "Bullish while it is rising, bearish while falling.", _fisher),
    Indicator("crsi", "Connors RSI (3, 2, 100)", "momentum",
              "Three readings averaged: a 3-candle RSI, how many candles in a row the price has gone one way, and "
              "how big the last move is against the last 100.",
              "Bullish above 50, bearish below 50.", _crsi),
    Indicator("rvi", "Relative Volatility Index (10, 14)", "momentum",
              "An RSI of volatility: is the price's wobble happening on up candles or down candles?",
              "Bullish when the wobble is mostly on up candles (above 50), bearish when on down candles.", _rvi),
    Indicator("ppo", "Price Oscillator (10, 21)", "momentum",
              "The gap between a 10-candle and a 21-candle EMA: MACD's line in % terms.",
              "Bullish while the fast EMA is above the slow one, bearish while below.", _ppo),
    Indicator("majority", "Majority Rule (14)", "momentum",
              "How many of the last 14 candles closed above their open.",
              "Bullish when more than half were green, bearish when fewer than half.", _majority),
    # --- trend ----------------------------------------------------------------------------------------------------
    Indicator("dmi", "Directional Movement (+DI / -DI 14)", "trend",
              "The two lines behind ADX: +DI measures upward movement, -DI downward. ADX says how strong the trend "
              "is; these say which way.",
              "Bullish while +DI is above -DI, bearish while below.", _dmi),
    Indicator("aroon", "Aroon (14)", "trend",
              "How long ago the last 14 candles' highest high and lowest low were. A fresh high and an old low = an "
              "up-trend.",
              "Bullish when the highest high is more recent than the lowest low, bearish the other way.", _aroon),
    Indicator("vortex", "Vortex Indicator (14)", "trend",
              "Compares upward and downward price swings over 14 candles (VI+ and VI-).",
              "Bullish while VI+ is above VI-, bearish while below.", _vortex),
    Indicator("psar", "Parabolic SAR (0.02, 0.2)", "trend",
              "Dots that trail the price and jump to the other side when the trend flips. Used as a trailing stop "
              "and a trend flag.",
              "Bullish while the dots are under the price, bearish while above.", _psar),
    Indicator("ichimoku", "Ichimoku Cloud (9, 26, 52)", "trend",
              "A band (the cloud) built from the mid-points of the last 9, 26 and 52 candles. Above the cloud is an "
              "up-trend, below it a down-trend, inside it no trend.",
              "Bullish above the cloud, bearish below it, no view inside it.", _ichimoku),
    Indicator("donchian", "Donchian Channels (20)", "trend",
              "The highest high and lowest low of the last 20 candles, with the line half-way between.",
              "Bullish in the upper half of the channel, bearish in the lower half.", _donchian),
    Indicator("keltner", "Keltner Channels (20, 2)", "trend",
              "A 20-candle EMA with a band two ATRs either side. A close outside the band is a strong breakout.",
              "Bullish on a close above the upper band, bearish below the lower band, no view inside.", _keltner),
    Indicator("hma", "Hull Moving Average (9)", "trend",
              "A moving average built to lag less than an SMA or EMA.",
              "Bullish while it is rising, bearish while falling.", _hma),
    Indicator("dema", "Double EMA (9)", "trend",
              "An EMA with part of its lag taken out.",
              "Bullish while the close is above it, bearish while below.", _dema),
    Indicator("tema", "Triple EMA (9)", "trend",
              "An EMA with even more of its lag taken out: it hugs the price.",
              "Bullish while the close is above it, bearish while below.", _tema),
    Indicator("linreg", "Linear Regression Slope (25)", "trend",
              "The slope of the best-fit straight line through the last 25 closes (the Linear Regression Curve and "
              "Least Squares Moving Average are the same line).",
              "Bullish when the line slopes up, bearish when it slopes down.", _linreg),
    Indicator("mcginley", "McGinley Dynamic (14)", "trend",
              "A moving average that speeds up when the price moves fast and slows down when it is quiet.",
              "Bullish while the close is above it, bearish while below.", _mcginley),
    Indicator("kama", "Moving Average Adaptive (KAMA 10)", "trend",
              "A moving average that goes flat in a sideways market and follows closely in a trend.",
              "Bullish while the close is above it, bearish while below.", _kama),
    Indicator("smma", "Smoothed Moving Average (7)", "trend",
              "A slow, steady moving average (the one RSI and ATR are built on).",
              "Bullish while the close is above it, bearish while below.", _smma),
    # --- volume ---------------------------------------------------------------------------------------------------
    Indicator("obv", "On Balance Volume (OBV)", "volume",
              "A running total: each candle's volume is added when it closes up and taken off when it closes down. "
              "Rising OBV = buyers are doing the volume.",
              "Bullish while OBV is above its own 20-candle average, bearish while below.", _obv),
    Indicator("cmf", "Chaikin Money Flow (20)", "volume",
              "Volume weighted by where each candle closed in its range, over 20 candles. Closes near the highs on "
              "good volume = buying.",
              "Bullish above 0, bearish below 0.", _cmf),
    Indicator("pvt", "Price Volume Trend (PVT)", "volume",
              "Like OBV, but each candle adds volume in proportion to how much the price moved.",
              "Bullish while it is above its own 20-candle average, bearish while below.", _pvt),
    Indicator("efi", "Elder's Force Index (13)", "volume",
              "Price change times volume, smoothed: how hard buyers or sellers are pushing.",
              "Bullish above 0, bearish below 0.", _efi),
    Indicator("eom", "Ease of Movement (14)", "volume",
              "How far the price moves for each share traded. A price that rises on little volume moves easily.",
              "Bullish above 0, bearish below 0.", _eom),
    Indicator("vwma", "Volume Weighted Moving Average (20)", "volume",
              "A 20-candle average in which candles with more volume count more.",
              "Bullish while the close is above it, bearish while below.", _vwma),
    Indicator("adl", "Accumulation / Distribution", "volume",
              "A running total of volume, weighted by where each candle closed in its range.",
              "Bullish while it is above its own 20-candle average, bearish while below.", _adl),
    Indicator("chaikin", "Chaikin Oscillator (3, 10)", "volume",
              "The momentum of the Accumulation / Distribution line (its 3-candle EMA minus its 10-candle EMA).",
              "Bullish above 0, bearish below 0.", _chaikin),
    # --- regime ---------------------------------------------------------------------------------------------------
    Indicator("chop", "Choppiness Index (14)", "regime",
              "Says whether the market is trending or going sideways, not which way: high (above 61.8) = choppy, "
              "low (below 38.2) = a clean trend.",
              "Passes for a buy or a sell while it is below 50 (more trend than chop). Entry check only.", _chop,
              exits=False),
)

BY_KEY: dict[str, Indicator] = {i.key: i for i in CATALOG}
KEYS: tuple[str, ...] = tuple(BY_KEY)
EXIT_KEYS: tuple[str, ...] = tuple(i.key for i in CATALOG if i.exits)


def clean(value, *, exits: bool = False) -> str:
    """A CSV of known keys, in catalogue order, no repeats ("" = off). Raises ValueError on an unknown key."""
    if value is None:
        return ""
    parts = value if isinstance(value, (list, tuple, set)) else str(value).split(",")
    asked = [str(p).strip().lower() for p in parts if str(p).strip()]
    allowed = EXIT_KEYS if exits else KEYS
    for key in asked:
        if key not in BY_KEY:
            raise ValueError(f"'{key}' is not an indicator this app knows.")
        if key not in allowed:
            raise ValueError(f"{BY_KEY[key].label} has no direction, so it cannot close a trade.")
    kept = [k for k in allowed if k in asked]
    if len(kept) > MAX_KEYS:
        raise ValueError(f"At most {MAX_KEYS} indicators at a time.")
    return ",".join(kept)


def _keys(cfg, field: str, allowed: tuple[str, ...]) -> list[str]:
    raw = str(getattr(cfg, field, None) or "")
    asked = {p.strip().lower() for p in raw.split(",") if p.strip()}
    return [k for k in allowed if k in asked]


def entry_keys(cfg) -> list[str]:
    return _keys(cfg, "ind_entry", KEYS)


def exit_keys(cfg) -> list[str]:
    return _keys(cfg, "ind_exit", EXIT_KEYS)


def entry_on(cfg) -> bool:
    return bool(entry_keys(cfg))


def exit_on(cfg) -> bool:
    return bool(exit_keys(cfg))


def read(frame: pd.DataFrame | None, keys=None) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Each asked indicator on these closed candles: key → (bullish per candle, bearish per candle)."""
    if frame is None or getattr(frame, "empty", True):
        return {}
    base = Base(frame)
    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for key in keys if keys is not None else KEYS:
        ind = BY_KEY.get(key)
        if ind is None:
            continue
        try:
            bull, bear = ind.fn(base)
            out[key] = (np.asarray(bull, dtype=bool), np.asarray(bear, dtype=bool))
        except Exception:  # noqa: BLE001 - one odd tape must not take the other readings down
            none = np.zeros(base.n, dtype=bool)
            out[key] = (none, none)
    return out


def _tail(closed: pd.DataFrame | None) -> pd.DataFrame | None:
    if closed is None or getattr(closed, "empty", True):
        return None
    return closed.iloc[-LIVE_BARS:]


def entry_reason(closed: pd.DataFrame | None, side: str, cfg) -> str | None:
    """Why the ticked indicators refuse an entry on `side` at the last closed candle, or None when all agree."""
    keys = entry_keys(cfg)
    if not keys:
        return None
    frame = _tail(closed)
    if frame is None:
        return "Indicators: no closed candles yet"
    got = read(frame, keys)
    want = "bullish" if side == "LONG" else "bearish"
    bad = [BY_KEY[k].label for k in keys if not bool(got[k][0 if side == "LONG" else 1][-1])]
    if not bad:
        return None
    return f"Indicators: {', '.join(bad)} not {want}"


def exit_note(closed: pd.DataFrame | None, side: str, cfg) -> str | None:
    """The ticked indicators that turned against a trade on `side` on the last closed candle (not against it on the
    candle before), or None."""
    keys = exit_keys(cfg)
    frame = _tail(closed)
    if not keys or frame is None or len(frame) < 2:
        return None
    got = read(frame, keys)
    col = 1 if side == "LONG" else 0
    turned = [BY_KEY[k].label for k in keys if bool(got[k][col][-1]) and not bool(got[k][col][-2])]
    if not turned:
        return None
    return f"{', '.join(turned)} turned {'bearish' if side == 'LONG' else 'bullish'}"


def catalog() -> list[dict]:
    """The library for the screens: every indicator with what it is and how it is read."""
    return [
        {"key": i.key, "label": i.label, "group": i.group, "group_label": GROUPS[i.group], "about": i.about,
         "reads": i.reads, "exits": i.exits}
        for i in CATALOG
    ]
