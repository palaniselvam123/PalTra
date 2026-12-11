"""The MCX desk's trading rules, as plain functions shared by the live desk (`mcx_desk.py`) and its backtest
(`mcx_backtest.py`), so both trade the same way. Practice money only: nothing here places an order.

**Candles**: 1-minute bars grouped into `candle_minutes` candles counted from midnight IST (so from the 09:00 open).
Signals are read on closed candles only.

**What opens a trade** (`entry_rule`):
* `MA_CROSS`: the fast moving average crosses the slow one (`ma_type` EMA or SMA, `ma_fast` / `ma_slow`).
* `SUPERTREND`: Supertrend (`st_period`, `st_mult`) turns up (buy) or down (sell).
* `BREAKOUT`: a close beyond the highest high / lowest low of the `breakout_candles` candles before it (a Donchian
  channel breakout, the classic commodity trend entry).

**Checks** (each a tick box; all ticked must pass): the close on the trade's side of the trend EMA (`trend_ma`); ADX at
least `adx_min` with +DI above -DI for a buy (below for a sell); the close on the trade's side of today's VWAP;
Supertrend pointing the trade's way; the higher-timeframe trend (`htf_minutes` candles' close against their EMA
`htf_ma`) the same way.

**Exits** (`initial_levels`, `hit`, `advance`): a stop `atr_mult` × ATR from the fill; a target `target_r` × that risk
(0 = none); the stop moves to breakeven plus charges once the trade has gained `breakeven_r` × the risk, and trails
`trail_atr` × the entry ATR behind the best price once it has gained `trail_start_r` × the risk. The stop only ever
tightens. When a bar reaches both the stop and the target, the stop is counted first (the cautious order).

**Size** (`lots_for`): lots from the rupees risked per trade over the stop distance × the lot multiplier, or a fixed
number of lots; at most `max_lots`, and never more margin than the capital limit leaves free.

**Charges** (`charges`, a Groww estimate for commodity futures): ₹20 a order, CTT 0.01 % on the sell, MCX transaction
charges 0.0021 %, SEBI 0.0001 %, stamp duty 0.002 % on the buy, GST 18 % on brokerage + exchange + SEBI.
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd

from app.services import mcx_market
from app.services.mcx_contracts import ENERGY_CRUDE, ENERGY_GAS, round_tick

IST_OFFSET = 19800
CANDLE_MINUTES = (1, 3, 5, 10, 15, 30, 60)
HTF_MINUTES = (30, 60)
ENTRY_RULES = ("MA_CROSS", "SUPERTREND", "BREAKOUT")
MA_TYPES = ("EMA", "SMA")
SIZE_MODES = ("RISK", "FIXED")

BROKERAGE_PER_ORDER = 20.0
CTT_SELL = 0.0001
EXCHANGE_RATE = 0.000021
SEBI_RATE = 0.000001
STAMP_BUY = 0.00002
GST = 0.18

EXIT_BY_STAGE = {"INITIAL": "STOP_LOSS", "BREAKEVEN": "BREAKEVEN_STOP", "TRAIL": "TRAIL_STOP"}


# ---- numbers in words -------------------------------------------------------------


def inr(value: float | None, digits: int | None = None) -> str:
    """Indian digit grouping: 130550 → '1,30,550'; 330.4 → '330.40'."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    if digits is None:
        digits = 0 if abs(value) >= 1000 else 2
    sign = "-" if value < 0 else ""
    text = f"{abs(value):.{digits}f}"
    whole, _, frac = text.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{sign}{whole}{'.' + frac if frac else ''}"


def hhmm(ts: int | float) -> str:
    return dt.datetime.fromtimestamp(int(ts), mcx_market.IST).strftime("%H:%M")


# ---- candles ------------------------------------------------------------------------


def to_frame(rows) -> pd.DataFrame:
    frame = pd.DataFrame(list(rows), columns=["ts", "open", "high", "low", "close", "volume"])
    if frame.empty:
        return frame
    frame["ts"] = frame["ts"].astype("int64")
    return frame.drop_duplicates("ts", keep="last").sort_values("ts").reset_index(drop=True)


def bar_volume(frame: pd.DataFrame) -> pd.Series:
    """Volume traded in each bar. Groww's candles can carry the session's running total (as they do on NSE): a day
    whose volumes never fall is read as a running total and differenced (its first bar keeps its own number)."""
    vol = pd.to_numeric(frame["volume"], errors="coerce").astype(float)
    if len(frame) < 5:
        return vol
    day = (frame["ts"].to_numpy(dtype="int64") + IST_OFFSET) // 86400
    out = vol.to_numpy(copy=True)
    values = vol.to_numpy()
    for d in np.unique(day):
        idx = np.flatnonzero(day == d)
        v = values[idx]
        if len(v) >= 5 and not np.isnan(v).any() and np.all(np.diff(v) >= 0) and v[-1] > v[0]:
            diff = np.diff(v, prepend=0.0)
            out[idx] = diff
    return pd.Series(out, index=frame.index)


def resample(frame: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Bars as `minutes` candles counted from midnight IST (start ts per candle); `volume` = traded in the candle."""
    if frame is None or frame.empty:
        return to_frame([])
    vol = bar_volume(frame).fillna(0.0).to_numpy(dtype="float64")
    if minutes <= 1:
        out = frame[["ts", "open", "high", "low", "close"]].copy()
        out["volume"] = vol
        return out.reset_index(drop=True)
    ts = frame["ts"].to_numpy(dtype="int64")
    span = int(minutes) * 60
    local = ts + IST_OFFSET
    start = local - local % span - IST_OFFSET
    first = np.flatnonzero(np.r_[True, start[1:] != start[:-1]])
    last = np.r_[first[1:] - 1, len(ts) - 1]
    return pd.DataFrame(
        {
            "ts": start[first],
            "open": frame["open"].to_numpy(dtype="float64")[first],
            "high": np.maximum.reduceat(frame["high"].to_numpy(dtype="float64"), first),
            "low": np.minimum.reduceat(frame["low"].to_numpy(dtype="float64"), first),
            "close": frame["close"].to_numpy(dtype="float64")[last],
            "volume": np.add.reduceat(vol, first),
        }
    )


def closed_candles(frame: pd.DataFrame, minutes: int, now_ts: float) -> pd.DataFrame:
    """Only candles that have ended by `now_ts` (the forming one is dropped)."""
    candles = resample(frame, minutes)
    if candles.empty:
        return candles
    return candles[candles["ts"] + int(minutes) * 60 <= now_ts].reset_index(drop=True)


# ---- indicators ---------------------------------------------------------------------


def moving_average(series: pd.Series, n: int, kind: str = "EMA") -> pd.Series:
    n = max(1, int(n))
    if kind == "SMA":
        return series.rolling(n).mean()
    out = series.ewm(span=n, adjust=False).mean()
    out.iloc[: n - 1] = np.nan  # not formed before n candles
    return out


def adx_di(df: pd.DataFrame, period: int = 14) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Wilder ADX with +DI and -DI (NaN until formed)."""
    from indicators import true_range

    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    alpha = 1 / period
    atr = true_range(df).ewm(alpha=alpha, min_periods=period, adjust=False).mean()
    pdi = 100 * plus_dm.ewm(alpha=alpha, min_periods=period, adjust=False).mean() / atr.replace(0, np.nan)
    mdi = 100 * minus_dm.ewm(alpha=alpha, min_periods=period, adjust=False).mean() / atr.replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    adx = dx.ewm(alpha=alpha, min_periods=period, adjust=False).mean()
    return adx, pdi, mdi


def session_vwap(candles: pd.DataFrame) -> pd.Series:
    """VWAP after each candle, restarting each IST day: typical price weighted by the candle's volume."""
    typical = (candles["high"] + candles["low"] + candles["close"]) / 3
    vol = pd.to_numeric(candles["volume"], errors="coerce").fillna(0.0)
    day = (candles["ts"].astype("int64") + IST_OFFSET) // 86400
    num = (typical * vol).groupby(day).cumsum()
    den = vol.groupby(day).cumsum()
    return (num / den.where(den > 0)).astype(float)


def htf_sides(base: pd.DataFrame, htf_minutes: int, period: int, ends: np.ndarray) -> np.ndarray:
    """For each time in `ends`, the side of the last `htf_minutes` candle closed by then: 1 when its close is above
    its EMA `period`, -1 below, NaN when not formed. `base` is any bar frame that nests into those candles."""
    nan = np.full(len(ends), np.nan)
    big = resample(base, htf_minutes)
    if len(big) < period:
        return nan
    ema = moving_average(big["close"], period, "EMA").to_numpy()
    close = big["close"].to_numpy()
    side = np.where(close > ema, 1.0, np.where(close < ema, -1.0, 0.0))
    side[np.isnan(ema)] = np.nan
    big_end = big["ts"].to_numpy(dtype="int64") + int(htf_minutes) * 60
    idx = np.searchsorted(big_end, ends, side="right") - 1
    return np.where(idx >= 0, side[np.clip(idx, 0, None)], np.nan)


def enrich(candles: pd.DataFrame, cfg, base: pd.DataFrame | None = None) -> pd.DataFrame:
    """Every number the rules read, per closed candle. `base`: the finer bars for the higher-timeframe check."""
    from indicators import atr_wilder
    from supertrend import compute as supertrend

    out = candles.reset_index(drop=True).copy()
    if out.empty:
        for col in ("fast", "slow", "trend", "atr", "adx", "pdi", "mdi", "st", "st_dir", "dc_high", "dc_low", "vwap", "htf"):
            out[col] = pd.Series(dtype=float)
        return out
    close = out["close"].astype(float)
    kind = cfg.ma_type if cfg.ma_type in MA_TYPES else "EMA"
    out["fast"] = moving_average(close, cfg.ma_fast, kind)
    out["slow"] = moving_average(close, cfg.ma_slow, kind)
    out["trend"] = moving_average(close, cfg.trend_ma, "EMA")
    out["atr"] = atr_wilder(out, int(cfg.atr_period))
    out["adx"], out["pdi"], out["mdi"] = adx_di(out, 14)
    line, direction = supertrend(out, int(cfg.st_period), float(cfg.st_mult))
    out["st"] = pd.to_numeric(pd.Series(line, index=out.index), errors="coerce")
    out["st_dir"] = pd.to_numeric(pd.Series(direction, index=out.index), errors="coerce")
    n = max(2, int(cfg.breakout_candles))
    out["dc_high"] = out["high"].shift(1).rolling(n).max()
    out["dc_low"] = out["low"].shift(1).rolling(n).min()
    out["vwap"] = session_vwap(out)
    minutes = _candle_span(out)
    if cfg.use_htf and base is not None and cfg.htf_minutes > minutes and cfg.htf_minutes % minutes == 0:
        ends = out["ts"].to_numpy(dtype="int64") + minutes * 60
        out["htf"] = htf_sides(base, int(cfg.htf_minutes), int(cfg.htf_ma), ends)
    else:
        out["htf"] = np.nan
    return out


def _candle_span(candles: pd.DataFrame) -> int:
    """The candle size in minutes, from the most common gap between candles."""
    if len(candles) < 2:
        return 1
    gaps = np.diff(candles["ts"].to_numpy(dtype="int64"))
    gaps = gaps[gaps > 0]
    if not len(gaps):
        return 1
    return max(1, int(np.bincount((gaps // 60).astype(int)).argmax()))


class Cols:
    """The enriched columns as numpy arrays (fast indexing in the backtest loop)."""

    def __init__(self, e: pd.DataFrame):
        self.n = len(e)
        for name in ("ts", "open", "high", "low", "close", "fast", "slow", "trend", "atr", "adx", "pdi", "mdi",
                     "st", "st_dir", "dc_high", "dc_low", "vwap", "htf"):
            setattr(self, name, e[name].to_numpy(dtype="float64") if name in e else np.full(len(e), np.nan))


def _ok(*values) -> bool:
    return all(v is not None and not (isinstance(v, float) and math.isnan(v)) for v in values)


# ---- signals ------------------------------------------------------------------------


def trigger(c: Cols, i: int, cfg) -> str | None:
    """BUY / SELL when the entry rule fired on closed candle `i`, else None."""
    if i < 1 or i >= c.n:
        return None
    rule = cfg.entry_rule
    if rule == "SUPERTREND":
        a, b = c.st_dir[i - 1], c.st_dir[i]
        if not _ok(a, b):
            return None
        if a < 0 < b:
            return "BUY"
        if b < 0 < a:
            return "SELL"
        return None
    if rule == "BREAKOUT":
        hi, lo, hi0, lo0 = c.dc_high[i], c.dc_low[i], c.dc_high[i - 1], c.dc_low[i - 1]
        if _ok(hi) and c.close[i] > hi and not (_ok(hi0) and c.close[i - 1] > hi0):
            return "BUY"
        if _ok(lo) and c.close[i] < lo and not (_ok(lo0) and c.close[i - 1] < lo0):
            return "SELL"
        return None
    a_f, a_s, b_f, b_s = c.fast[i - 1], c.slow[i - 1], c.fast[i], c.slow[i]
    if not _ok(a_f, a_s, b_f, b_s):
        return None
    if a_f <= a_s and b_f > b_s:
        return "BUY"
    if a_f >= a_s and b_f < b_s:
        return "SELL"
    return None


def bias(c: Cols, i: int, cfg) -> str | None:
    """Which way the entry rule points on candle `i` (LONG / SHORT), whether or not it fired there."""
    if i < 0 or i >= c.n:
        return None
    rule = cfg.entry_rule
    if rule == "SUPERTREND":
        d = c.st_dir[i]
        return None if not _ok(d) else "LONG" if d > 0 else "SHORT" if d < 0 else None
    if rule == "BREAKOUT":
        hi, lo = c.dc_high[i], c.dc_low[i]
        if not _ok(hi, lo):
            return None
        mid = (hi + lo) / 2
        return "LONG" if c.close[i] > mid else "SHORT" if c.close[i] < mid else None
    f, s = c.fast[i], c.slow[i]
    if not _ok(f, s):
        return None
    return "LONG" if f > s else "SHORT" if f < s else None


def rule_words(cfg) -> str:
    if cfg.entry_rule == "SUPERTREND":
        return f"Supertrend ({cfg.st_period}, {cfg.st_mult:g}) turns"
    if cfg.entry_rule == "BREAKOUT":
        return f"Close beyond the {cfg.breakout_candles}-candle high / low"
    return f"{cfg.ma_type} {cfg.ma_fast} / {cfg.ma_slow} cross"


def trigger_text(cfg, signal: str, ts: int) -> str:
    when = hhmm(ts)
    if cfg.entry_rule == "SUPERTREND":
        return f"Supertrend turned {'up' if signal == 'BUY' else 'down'} on the {when} candle"
    if cfg.entry_rule == "BREAKOUT":
        side = "above the high" if signal == "BUY" else "below the low"
        return f"Closed {side} of the last {cfg.breakout_candles} candles on the {when} candle"
    side = "above" if signal == "BUY" else "below"
    return f"{cfg.ma_type} {cfg.ma_fast} crossed {side} {cfg.ma_type} {cfg.ma_slow} on the {when} candle"


def state_text(c: Cols, i: int, cfg) -> str:
    b = bias(c, i, cfg)
    if b is None:
        return "Not enough candles yet"
    if cfg.entry_rule == "SUPERTREND":
        return f"Supertrend {'up' if b == 'LONG' else 'down'} ({inr(c.st[i])})"
    if cfg.entry_rule == "BREAKOUT":
        return (f"{'Upper' if b == 'LONG' else 'Lower'} half of the {cfg.breakout_candles}-candle range "
                f"({inr(c.dc_low[i])} – {inr(c.dc_high[i])})")
    side = "above" if b == "LONG" else "below"
    return f"{cfg.ma_type} {cfg.ma_fast} {side} {cfg.ma_type} {cfg.ma_slow} ({inr(c.fast[i])} vs {inr(c.slow[i])})"


def checks(c: Cols, i: int, side: str, cfg) -> list[dict]:
    """Each ticked check for a trade on `side` at candle `i`: key, label, ok, text."""
    out: list[dict] = []
    long = side == "LONG"
    close = c.close[i]

    def add(key: str, label: str, ok: bool | None, text: str) -> None:
        out.append({"key": key, "label": label, "ok": bool(ok) if ok is not None else False, "text": text})

    if cfg.use_trend:
        t = c.trend[i]
        if not _ok(t):
            add("trend", f"Trend EMA {cfg.trend_ma}", None, f"EMA {cfg.trend_ma} not formed yet")
        else:
            ok = close > t if long else close < t
            add("trend", f"Trend EMA {cfg.trend_ma}", ok,
                f"Close {inr(close)} {'above' if close > t else 'below'} EMA {cfg.trend_ma} {inr(t)}")
    if cfg.use_adx:
        a, p, m = c.adx[i], c.pdi[i], c.mdi[i]
        if not _ok(a, p, m):
            add("adx", f"ADX ≥ {cfg.adx_min:g}", None, "ADX not formed yet")
        else:
            strong = a >= cfg.adx_min
            way = p > m if long else m > p
            add("adx", f"ADX ≥ {cfg.adx_min:g}", strong and way,
                f"ADX {a:.0f} ({'strong' if strong else 'weak'}), +DI {p:.0f} / -DI {m:.0f}"
                + ("" if way else f" (points {'down' if long else 'up'})"))
    if cfg.use_vwap:
        v = c.vwap[i]
        if not _ok(v):
            add("vwap", "VWAP", None, "No volume today yet, so no VWAP")
        else:
            ok = close > v if long else close < v
            add("vwap", "VWAP", ok, f"Close {inr(close)} {'above' if close > v else 'below'} VWAP {inr(v)}")
    if cfg.use_st and cfg.entry_rule != "SUPERTREND":
        d = c.st_dir[i]
        if not _ok(d):
            add("st", "Supertrend", None, "Supertrend not formed yet")
        else:
            ok = d > 0 if long else d < 0
            add("st", "Supertrend", ok, f"Supertrend {'up' if d > 0 else 'down'} at {inr(c.st[i])}")
    if cfg.use_htf:
        h = c.htf[i]
        label = f"{cfg.htf_minutes}-min trend"
        if not _ok(h):
            add("htf", label, None, f"{cfg.htf_minutes}-minute EMA {cfg.htf_ma} not formed yet")
        else:
            ok = h > 0 if long else h < 0
            add("htf", label, ok, f"{cfg.htf_minutes}-minute close {'above' if h > 0 else 'below'} its EMA {cfg.htf_ma}")
    return out


# ---- times --------------------------------------------------------------------------


def parse_times(text: str | None) -> list[dt.time]:
    out: list[dt.time] = []
    for part in str(text or "").replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        t = mcx_market.parse_hhmm(part, None)  # type: ignore[arg-type]
        if t is not None and t not in out:
            out.append(t)
    return sorted(out)[:6]


def news_windows(day: dt.date, symbol: str, cfg) -> list[dict]:
    """No-entry windows around scheduled US news on `day` (IST): the typed New York times every weekday, the EIA
    crude oil stocks report (Wednesday 10:30 New York) for crude and the EIA gas storage report (Thursday 10:30 New
    York) for natural gas. Each: start, end (IST datetimes), at (IST HH:MM), label."""
    if not cfg.use_news_guard or day.weekday() >= 5:
        return []
    pad = dt.timedelta(minutes=max(0, int(cfg.news_guard_min)))
    events: list[tuple[dt.time, str]] = [(t, f"US data at {t:%H:%M} New York") for t in parse_times(cfg.news_times)]
    if symbol in ENERGY_CRUDE and day.weekday() == 2:
        events.append((dt.time(10, 30), "EIA crude oil stocks (10:30 New York)"))
    if symbol in ENERGY_GAS and day.weekday() == 3:
        events.append((dt.time(10, 30), "EIA gas storage (10:30 New York)"))
    out = []
    for t, label in events:
        at = mcx_market.ny_to_ist(day, t)
        out.append({"start": at - pad, "end": at + pad, "at": at.strftime("%H:%M"), "label": label})
    return sorted(out, key=lambda w: w["start"])


def in_news(when: dt.datetime, windows: list[dict]) -> dict | None:
    for w in windows:
        if w["start"] <= when < w["end"]:
            return w
    return None


def entry_window(day: dt.date, cfg) -> tuple[dt.datetime, dt.datetime]:
    """When new trades may open on `day` (IST): from `entry_start` to `entry_stop_before_min` before the close."""
    start = dt.datetime.combine(day, mcx_market.parse_hhmm(cfg.entry_start, dt.time(9, 15)), tzinfo=mcx_market.IST)
    close = dt.datetime.combine(day, mcx_market.close_time(day), tzinfo=mcx_market.IST)
    return start, close - dt.timedelta(minutes=int(cfg.entry_stop_before_min))


def square_off_at(day: dt.date, cfg) -> dt.datetime:
    close = dt.datetime.combine(day, mcx_market.close_time(day), tzinfo=mcx_market.IST)
    return close - dt.timedelta(minutes=int(cfg.square_off_before_min))


# ---- money --------------------------------------------------------------------------


def charges(side: str, entry: float, exit_: float, units: float) -> float:
    """Estimated Groww charges for one round trip of a commodity future (two orders), ₹."""
    buy, sell = (entry, exit_) if side == "LONG" else (exit_, entry)
    buy_value, sell_value = buy * units, sell * units
    brokerage = 2 * BROKERAGE_PER_ORDER
    exchange = (buy_value + sell_value) * EXCHANGE_RATE
    sebi = (buy_value + sell_value) * SEBI_RATE
    total = brokerage + sell_value * CTT_SELL + exchange + sebi + buy_value * STAMP_BUY + GST * (brokerage + exchange + sebi)
    return round(total, 2)


def margin_for(price: float, multiplier: int, lots: int, margin_pct: float) -> float:
    return round(price * multiplier * lots * margin_pct / 100.0, 2)


def lots_for(cfg, price: float, stop_dist: float, multiplier: int, margin_pct: float, free_margin: float) -> tuple[int, str | None]:
    """How many lots to trade, and why fewer (or none)."""
    note = None
    if cfg.size_mode == "FIXED":
        lots = max(0, int(cfg.fixed_lots))
    else:
        risk_lot = stop_dist * multiplier
        if risk_lot <= 0:
            return 0, "no stop distance"
        lots = int(cfg.risk_per_trade // risk_lot)
        if lots < 1:
            return 0, f"one lot risks ₹{inr(risk_lot)}, more than the ₹{inr(cfg.risk_per_trade)} a trade"
    if cfg.max_lots and lots > cfg.max_lots:
        lots = int(cfg.max_lots)
    margin_lot = margin_for(price, multiplier, 1, margin_pct)
    if margin_lot > 0:
        fit = int(max(0.0, free_margin) // margin_lot)
        if fit < lots:
            if fit < 1:
                return 0, f"not enough margin: one lot needs about ₹{inr(margin_lot)}, ₹{inr(max(0.0, free_margin))} free"
            note = f"cut to {fit} lot(s) by the margin limit"
            lots = fit
    return lots, note


# ---- a trade's stop and target --------------------------------------------------------


def initial_levels(side: str, fill: float, atr: float | None, cfg, tick: float) -> tuple[float, float | None, float] | None:
    """(stop, target, risk per unit) for a fill, or None when the ATR is not formed (never a trade without a stop)."""
    if atr is None or not _ok(atr) or atr <= 0:
        return None
    dist = max(atr * float(cfg.atr_mult), tick)
    if side == "LONG":
        stop = round_tick(fill - dist, tick, "down")
    else:
        stop = round_tick(fill + dist, tick, "up")
    risk = abs(fill - stop)
    target = None
    if cfg.target_r and cfg.target_r > 0:
        target = round_tick(fill + cfg.target_r * risk if side == "LONG" else fill - cfg.target_r * risk, tick)
    return stop, target, risk


def hit(pos: dict, o: float, h: float, low: float) -> tuple[str, float] | None:
    """The stop or target reached in a bar (open o, high h, low): the stop first when both are (the cautious order).
    The stop fills at its level, or at the open when the bar opened past it; the target likewise."""
    long = pos["direction"] == "LONG"
    stop, target = pos.get("stop_price"), pos.get("target_price")
    reason = EXIT_BY_STAGE.get(pos.get("stop_stage") or "INITIAL", "STOP_LOSS")
    if stop is not None:
        if long and low <= stop:
            return reason, min(o, stop)
        if not long and h >= stop:
            return reason, max(o, stop)
    if target is not None:
        if long and h >= target:
            return "TARGET", max(o, target)
        if not long and low <= target:
            return "TARGET", min(o, target)
    return None


def advance(pos: dict, h: float, low: float, cfg, tick: float) -> list[str]:
    """After a bar: note the best price since the entry and move the stop to breakeven / the trail, tighter only.
    `pos`: direction, entry_price, stop_price, stop_stage, risk, atr, best_price, cost_unit. Returns notes."""
    long = pos["direction"] == "LONG"
    entry = float(pos["entry_price"])
    best = pos.get("best_price") or entry
    best = max(best, h) if long else min(best, low)
    pos["best_price"] = best
    risk = float(pos.get("risk") or 0.0)
    if risk <= 0:
        return []
    gain = (best - entry) if long else (entry - best)
    cands: list[tuple[float, str, str]] = []
    if cfg.breakeven_r and cfg.breakeven_r > 0 and gain >= cfg.breakeven_r * risk:
        cost = float(pos.get("cost_unit") or 0.0)
        be = round_tick(entry + cost, tick, "up") if long else round_tick(entry - cost, tick, "down")
        cands.append((be, "BREAKEVEN", f"breakeven (+{cfg.breakeven_r:g}R)"))
    atr = pos.get("atr")
    if cfg.trail_start_r and cfg.trail_start_r > 0 and atr and gain >= cfg.trail_start_r * risk:
        level = best - cfg.trail_atr * atr if long else best + cfg.trail_atr * atr
        level = round_tick(level, tick, "down" if long else "up")
        cands.append((level, "TRAIL", f"trail {cfg.trail_atr:g} ATR behind the best {inr(best)}"))
    if not cands:
        return []
    level, stage, words = max(cands, key=lambda c: c[0]) if long else min(cands, key=lambda c: c[0])
    stop = pos.get("stop_price")
    if stop is not None and not (level > stop + 1e-9 if long else level < stop - 1e-9):
        return []
    pos["stop_price"] = level
    pos["stop_stage"] = stage
    return [f"stop → {inr(level)} ({words})"]


def r_multiple(side: str, entry: float, exit_: float, risk: float | None) -> float | None:
    if not risk:
        return None
    move = (exit_ - entry) if side == "LONG" else (entry - exit_)
    return round(move / risk, 2)


# ---- what to do at a candle's close ---------------------------------------------------


def decide(c: Cols, i: int, cfg, held: str | None, pending: dict | None) -> dict:
    """What the rules say at closed candle `i`, given the side held (or None) and a refused signal kept for a late
    entry (`pending`: side, left). Returns signal, bias, close (an opposite signal closes the held trade), side (enter
    this way if the caller's guards agree), checks, why, pending (to keep) and if_blocked (the pending to keep when a
    guard says no to the entry)."""
    sig = trigger(c, i, cfg)
    b = bias(c, i, cfg)
    out: dict = {"signal": sig, "bias": b, "close": False, "side": None, "checks": [], "why": "", "pending": pending,
                 "if_blocked": None, "late": False}
    if sig:
        side = "LONG" if sig == "BUY" else "SHORT"
        out["pending"] = None
        if held == side:
            out["why"] = f"{sig.lower()} signal: already holding that way"
            return out
        if held:
            if not cfg.exit_on_opposite:
                out["why"] = "opposite signal: trade kept (exit on an opposite signal is off)"
                return out
            out["close"] = True
            if not cfg.reverse_on_signal:
                out["why"] = "opposite signal: trade closed, no reverse (reverse is off)"
                return out
        if side == "SHORT" and not cfg.allow_short:
            out["why"] = "sell signal: shorts are off"
            return out
        out["checks"] = checks(c, i, side, cfg)
        keep = {"side": side, "left": int(cfg.late_entry_candles), "ts": int(c.ts[i])} if cfg.late_entry_candles > 0 else None
        failed = [x for x in out["checks"] if not x["ok"]]
        if failed:
            out["why"] = f"{sig.lower()} signal refused: " + "; ".join(x["text"] for x in failed)
            out["pending"] = keep
            return out
        out["side"] = side
        out["why"] = f"{sig.lower()} signal, every check agrees"
        out["if_blocked"] = keep
        return out
    if pending and held:
        out["pending"] = None
        return out
    if pending:
        side = pending["side"]
        if b != side:
            out["pending"] = None
            out["why"] = "the refused signal faded before the checks agreed"
            return out
        out["checks"] = checks(c, i, side, cfg)
        left = int(pending.get("left", 1)) - 1
        later = {**pending, "left": left} if left > 0 else None
        failed = [x for x in out["checks"] if not x["ok"]]
        if failed:
            out["pending"] = later
            out["why"] = "waiting for the checks: " + "; ".join(x["text"] for x in failed)
            return out
        out["side"] = side
        out["late"] = True
        out["pending"] = None
        out["if_blocked"] = later
        out["why"] = f"late entry: the checks agree on the {hhmm(c.ts[i])} candle"
        return out
    return out


def pause_until(cfg, closed: list[tuple[dt.datetime, float]]) -> dt.datetime | None:
    """After `loss_streak_max` losing trades in a row (net), no entries for `loss_streak_pause_min` minutes from the
    last loss. `closed`: (close time IST, net ₹) of today's closed trades, oldest first."""
    n = int(cfg.loss_streak_max or 0)
    if n <= 0 or len(closed) < n:
        return None
    last = closed[-n:]
    if all(net < 0 for _, net in last):
        return last[-1][0] + dt.timedelta(minutes=int(cfg.loss_streak_pause_min))
    return None


def guard(cfg, symbol: str, when: dt.datetime, *, session: bool, trades_today: int, symbol_trades: int,
          open_count: int, halted: str | None, paused_until: dt.datetime | None) -> str | None:
    """Why no new trade may open now (None = it may). Times are IST."""
    if halted:
        return halted
    if session:
        start, end = entry_window(when.date(), cfg)
        if when < start:
            return f"entries start at {start:%H:%M} IST"
        if when >= end:
            return f"no new trades after {end:%H:%M} IST (the last {cfg.entry_stop_before_min} minutes)"
    w = in_news(when, news_windows(when.date(), symbol, cfg))
    if w:
        return f"news guard: {w['label']} at {w['at']} IST, clear at {w['end']:%H:%M}"
    if paused_until and when < paused_until:
        return f"{cfg.loss_streak_max} losing trades in a row: paused until {paused_until:%H:%M}"
    if cfg.max_trades_per_day and trades_today >= cfg.max_trades_per_day:
        return f"{trades_today} trades today (limit {cfg.max_trades_per_day})"
    if cfg.max_trades_per_symbol and symbol_trades >= cfg.max_trades_per_symbol:
        return f"{symbol_trades} trades on {symbol} today (limit {cfg.max_trades_per_symbol})"
    if cfg.max_positions and open_count >= cfg.max_positions:
        return f"{open_count} trades open (limit {cfg.max_positions})"
    return None
