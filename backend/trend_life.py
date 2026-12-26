"""Hold chance: will this trend still be on in an hour? A small trained model next to the Trend quality checks.

The owner's case: a stock passes 7 of 7 and its trend changes straight away. The 7 checks say a trend is clean now, not
how long it lasts. This model was trained on past days (`python trend_life.py train <candle folder>`): for each stock
and time it saw only the candles closed by then, and learnt how often SMA 9 did not cross SMA 21 against the trend in
the next hour. The answer is that chance in %, always read on 5-minute candles with SMA 9 / 21, whatever the scan uses.

It says how likely the trend is to LAST, not that the trade makes money: on days it had not seen it sorted lasting from
turning trends much better than the 7 checks, but the picks were not profitable by themselves (`report` in the model
file). Read-only: nothing in the strategy, an alert or an auto-arm reads it, and it places no order.

Logistic regression on numpy alone; boosted trees, a forest and a neural network were no better on unseen days."""

from __future__ import annotations

import datetime as dt
import json
import logging
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

import session_clock

logger = logging.getLogger("sma.trend_life")

MODEL_FILE = Path(__file__).with_name("trend_life_model.json")
MINUTES = 5
AHEAD = 12  # candles: one hour
IST_SEC = 19800
OPEN_MIN = 555  # 09:15
FROM_MIN, TO_MIN = 585, 870  # 09:45 to 14:30: later there is no full hour left
PRIOR = 4  # earlier sessions the usual day range and volume are taken from (fewer when the download is shorter)
MIN_PRIOR = 2
KNOTS = 21

FEATURES = (
    "gap_atr", "gap_change", "gap_of_widest", "slope_fast", "slope_slow", "accel", "from_fast", "from_slow", "from_vwap",
    "third", "run", "hold", "ha", "adx", "di", "rsi", "hist", "hist_change", "move", "off_best", "eff_day", "eff_hour",
    "range_used", "open_gap", "yesterday", "beyond_yesterday", "atr_day", "usual_range", "rvol", "vol_now", "body",
    "mom3", "mom12", "crosses", "minute",
)


def _ewm(x: np.ndarray, **kw) -> np.ndarray:
    return pd.Series(x).ewm(adjust=False, **kw).mean().to_numpy()


def _roll(x: np.ndarray, n: int) -> pd.core.window.rolling.Rolling:
    return pd.Series(x).rolling(n)


def _lag(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    out[n:] = x[:-n]
    return out


def bars_of(frame_1m: pd.DataFrame) -> pd.DataFrame:
    """5-minute candles from 09:15 with their own volume and the day's running volume and VWAP at each close."""
    f = frame_1m.sort_values("ts")
    ts = f["ts"].to_numpy(dtype="int64")
    minute = (ts + IST_SEC) // 60 % 1440
    keep = (minute >= OPEN_MIN) & (minute < 930)
    f, ts, minute = f[keep], ts[keep], minute[keep]
    if not len(f):
        return pd.DataFrame()
    day = (ts + IST_SEC) // 86400
    total = pd.to_numeric(f["volume"], errors="coerce").to_numpy("float64") if "volume" in f.columns else np.full(len(f), np.nan)
    x = pd.DataFrame({"day": day, "bar": (minute - OPEN_MIN) // MINUTES})
    for c in ("open", "high", "low", "close"):
        x[c] = f[c].to_numpy("float64")
    # Groww's volume is the session's running total. A missing print, or one that drops (to 0 and back), adds nothing.
    running = pd.Series(total).fillna(0.0).groupby(day).cummax()
    x["vol"] = running.groupby(day).diff().fillna(running).to_numpy()
    x["pv"] = (x.high + x.low + x.close) / 3 * x.vol
    b = x.groupby(["day", "bar"], sort=True).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"), vol=("vol", "sum"), pv=("pv", "sum")
    ).reset_index()
    g = b.groupby("day")
    b["cum"] = g.vol.cumsum()
    b["vwap"] = (g.pv.cumsum() / b.cum.where(b.cum > 0)).fillna(b.close)
    return b


def table(b: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(features, side, usable) for every candle, each from that candle and the ones before it only."""
    n = len(b)
    if n < 60:
        return np.full((n, len(FEATURES)), np.nan), np.zeros(n), np.zeros(n, bool)
    o, h, l, c = (b[k].to_numpy() for k in ("open", "high", "low", "close"))
    day, bar, vwap = b.day.to_numpy(), b.bar.to_numpy(), b.vwap.to_numpy()
    s9, s21, s50 = (_roll(c, k).mean().to_numpy() for k in (9, 21, 50))
    prev = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(abs(h - prev), abs(l - prev)))
    atr = np.maximum(_ewm(tr, alpha=1 / 14), c * 1e-5)
    gap = s9 - s21
    side = np.nan_to_num(np.sign(gap))
    run_id = np.cumsum(np.r_[True, side[1:] != side[:-1]])
    run = pd.Series(side).groupby(run_id).cumcount().to_numpy() + 1
    widest = pd.Series(abs(gap)).groupby(run_id).cummax().to_numpy()
    ha_close = (o + h + l + c) / 4
    ha_open = np.empty(n)
    ha_open[0] = (o[0] + c[0]) / 2
    for i in range(1, n):
        ha_open[i] = (ha_open[i - 1] + ha_close[i - 1]) / 2
    ha = np.sign(ha_close - ha_open)
    d = np.r_[0.0, np.diff(c)]
    gain, loss = _ewm(np.maximum(d, 0), alpha=1 / 14), _ewm(np.maximum(-d, 0), alpha=1 / 14)
    rsi = np.where(gain + loss > 0, 100 * gain / np.maximum(gain + loss, 1e-12), 50)
    up, down = np.r_[0.0, np.diff(h)], -np.r_[0.0, np.diff(l)]
    pdi = 100 * _ewm(np.where((up > down) & (up > 0), up, 0), alpha=1 / 14) / atr
    mdi = 100 * _ewm(np.where((down > up) & (down > 0), down, 0), alpha=1 / 14) / atr
    adx = _ewm(100 * abs(pdi - mdi) / np.maximum(pdi + mdi, 1e-9), alpha=1 / 14)
    macd = _ewm(c, span=12) - _ewm(c, span=26)
    hist = macd - _ewm(macd, span=9)

    g = b.groupby("day")
    first, hi, lo = g.open.transform("first").to_numpy(), g.high.cummax().to_numpy(), g.low.cummin().to_numpy()
    days = g.agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
    spread = (days.high - days.low) / days.close * 100
    usual = spread.shift().rolling(PRIOR, min_periods=MIN_PRIOR).mean()
    last = days.shift()
    back = pd.Series(day)
    adr = back.map(usual).to_numpy()
    y_close, y_high, y_low = (back.map(last[k]).to_numpy() for k in ("close", "high", "low"))
    y_move = back.map((days.close / days.close.shift() - 1).shift() * 100).to_numpy()
    path = pd.Series(abs(np.where(day == np.r_[-1, day[:-1]], d, c - o))).groupby(day).cumsum().to_numpy()
    usual_cum = b.groupby("bar").cum.transform(lambda v: v.shift().rolling(PRIOR, min_periods=MIN_PRIOR).mean()).to_numpy()
    same = pd.Series(np.r_[False, (side[1:] != side[:-1]) & (day[1:] == day[:-1])].astype(float)).groupby(day).cumsum().to_numpy()
    one = c / 100 * np.where(adr > 0, adr, np.nan)  # the stock's usual day range in ₹
    vol = b.vol.to_numpy()

    def share(a: np.ndarray, k: int, s: int) -> np.ndarray:
        return _roll((a == s).astype(float), k).sum().to_numpy()

    above = np.sign(c - s9)
    pick = lambda a, k: np.where(side > 0, share(a, k, 1), share(a, k, -1))  # noqa: E731
    with np.errstate(divide="ignore", invalid="ignore"):
        cols = {
            "gap_atr": gap * side / atr, "gap_change": (gap - _lag(gap, 3)) * side / atr, "gap_of_widest": abs(gap) / widest,
            "slope_fast": (s9 - _lag(s9, 2)) * side / atr, "slope_slow": (s21 - _lag(s21, 3)) * side / atr,
            "accel": (s9 - 2 * _lag(s9, 2) + _lag(s9, 4)) * side / atr,
            "from_fast": (c - s9) * side / atr, "from_slow": (c - s21) * side / atr, "from_vwap": (c - vwap) * side / atr,
            "third": (s21 - s50) * side / atr, "run": np.minimum(run, 60), "hold": pick(above, 12), "ha": pick(ha, 6),
            "adx": adx, "di": (pdi - mdi) * side, "rsi": 50 + (rsi - 50) * side, "hist": hist * side / atr,
            "hist_change": (hist - _lag(hist, 2)) * side / atr, "move": (c - first) * side / one,
            "off_best": np.where(side > 0, hi - c, c - lo) / one, "eff_day": abs(c - first) / np.maximum(path, 1e-9),
            "eff_hour": (c - _lag(c, 12)) * side / np.maximum(_roll(abs(d), 12).sum().to_numpy(), 1e-9),
            "range_used": (hi - lo) / one, "open_gap": (first - y_close) * side / one, "yesterday": y_move * side / adr,
            "beyond_yesterday": np.where(side > 0, c - y_high, y_low - c) / one, "atr_day": atr / one, "usual_range": adr,
            "rvol": b.cum.to_numpy() / np.where(usual_cum > 0, usual_cum, np.nan),
            "vol_now": _roll(vol, 3).mean().to_numpy() / np.maximum(_lag(_roll(vol, 20).mean().to_numpy(), 3), 1),
            "body": (c - o) * side / atr, "mom3": (c - _lag(c, 3)) * side / atr, "mom12": (c - _lag(c, 12)) * side / atr,
            "crosses": same, "minute": (OPEN_MIN + (bar + 1) * MINUTES).astype(float),
        }
    x = np.column_stack([cols[k] for k in FEATURES])
    x[~np.isfinite(x)] = np.nan
    minute = cols["minute"]
    ok = (side != 0) & (minute >= FROM_MIN) & (minute <= TO_MIN) & np.isfinite(s50) & np.isfinite(adr) & (adr > 0)
    return x, side, ok


# ---- the model -------------------------------------------------------------------------------------------------------


def _warp(x: np.ndarray, model: dict) -> np.ndarray:
    """Each feature through its own learnt scale (its place among the training values, -2 to 2; unknown = the middle)."""
    out = np.zeros_like(x)
    for i, knots in enumerate(model["knots"]):
        v = np.interp(x[:, i], knots, model["scale"])
        out[:, i] = np.where(np.isfinite(x[:, i]), v, 0.0)
    return np.column_stack([out, out * out - 1.0])


def chance(x: np.ndarray, model: dict) -> np.ndarray:
    z = _warp(np.atleast_2d(x), model) @ np.asarray(model["weights"]) + model["bias"]
    return 1 / (1 + np.exp(-z))


def fit(x: np.ndarray, y: np.ndarray, ridge: float = 300.0) -> dict:
    q = np.linspace(0, 1, KNOTS)
    knots = []
    for i in range(x.shape[1]):
        k = np.nanquantile(x[:, i], q)
        knots.append(np.maximum.accumulate(k + np.arange(KNOTS) * 1e-9).round(8).tolist())
    # Near-normal places: the ends count for more than the middle.
    scale = np.sign(q - .5) * (2 * abs(q - .5)) ** 1.3 * 2
    model = {"features": list(FEATURES), "knots": knots, "scale": scale.round(5).tolist()}
    a = np.column_stack([_warp(x, model), np.ones(len(x))])
    w = np.zeros(a.shape[1])
    pen = np.r_[np.full(a.shape[1] - 1, ridge), 0.0]
    for _ in range(12):  # Newton
        p = 1 / (1 + np.exp(-a @ w))
        step = np.linalg.solve((a * (p * (1 - p))[:, None]).T @ a + np.diag(pen + 1e-9), a.T @ (y - p) - pen * w)
        w += step
        if abs(step).max() < 1e-6:
            break
    model["weights"], model["bias"] = w[:-1].round(6).tolist(), round(float(w[-1]), 6)
    return model


@lru_cache(maxsize=1)
def load() -> dict | None:
    try:
        model = json.loads(MODEL_FILE.read_text())
        if tuple(model["features"]) != FEATURES:
            raise ValueError("made for other inputs")
        return model
    except Exception as exc:  # the scan goes on without the reading
        logger.warning("hold chance off: %s", exc)
        return None


def read(frame_1m: pd.DataFrame, now: dt.datetime, trend_side: str | None) -> dict:
    """{hold_pct, hold_note} for a scan row. `trend_side` is the row's own side (BULLISH / BEARISH): when SMA 9 / 21 on
    5-minute candles already points the other way, the trend has turned and there is no chance to give. Never raises."""
    blank = {"hold_pct": None, "hold_note": None}
    try:
        model = load()
        if model is None or not session_clock.is_nse() or frame_1m is None or frame_1m.empty:
            return blank
        b = bars_of(frame_1m[frame_1m["ts"].astype("int64") < int(now.timestamp()) // 60 * 60])
        if b.empty:
            return blank
        ends = b.day * 86400 - IST_SEC + (OPEN_MIN + (b.bar + 1) * MINUTES) * 60
        b = b[ends <= int(now.timestamp())]
        if len(b) < 60:
            return {**blank, "hold_note": "not enough candles"}
        x, side, ok = table(b)
        if not ok[-1]:
            m = x[-1][FEATURES.index("minute")]
            late, early = m > TO_MIN, m < FROM_MIN
            return {**blank, "hold_note": "under an hour left" if late else "too early (from 09:45)" if early else "not enough candles"}
        own = "BULLISH" if side[-1] > 0 else "BEARISH"
        if trend_side and trend_side != own:
            return {**blank, "hold_note": "already turned on 5-minute SMA 9 / 21"}
        return {"hold_pct": round(float(chance(x[-1:], model)[0]) * 100), "hold_note": None}
    except Exception as exc:
        logger.warning("hold chance not read: %s", exc)
        return blank


# ---- training (run by hand, never by the app) ------------------------------------------------------------------------


def _samples(folder: str):
    """(day, features, held an hour, side) of every third candle of one stock's cached days (strategy_lab's day files)."""
    import gzip

    parts = []
    for f in sorted(Path(folder).glob("*.json.gz")):
        j = json.loads(gzip.open(f).read())
        if len(j.get("ts", [])) >= 300 and len(set(j["close"])) >= 5:
            parts.append(pd.DataFrame({k: j[k] for k in ("ts", "open", "high", "low", "close", "volume")}))
    if len(parts) < 20:
        return None
    b = bars_of(pd.concat(parts, ignore_index=True))
    x, side, ok = table(b)
    day = b.day.to_numpy()
    ahead = np.lib.stride_tricks.sliding_window_view(np.r_[side, np.zeros(AHEAD)], AHEAD)[1:]
    held = ~(ahead == -side[:, None]).any(axis=1)
    pick = ok & (b.bar.to_numpy() % 3 == 2)
    return day[pick], x[pick], held[pick].astype(float), side[pick]


def auc(y: np.ndarray, p: np.ndarray) -> float:
    r = pd.Series(p).rank().to_numpy()
    n1 = y.sum()
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * (len(y) - n1)))


def train(folder: str) -> dict:
    """Fit on every day; the report comes from walking forward (each block of days judged by the days before it)."""
    from concurrent.futures import ProcessPoolExecutor

    with ProcessPoolExecutor(6) as pool:
        got = [s for s in pool.map(_samples, map(str, sorted(Path(folder).iterdir())), chunksize=4) if s is not None]
    day, x, y, _ = (np.concatenate([s[i] for s in got]) for i in range(4))
    days = np.unique(day)
    cuts = np.linspace(int(len(days) * .4), len(days), 6).astype(int)
    p = np.full(len(y), np.nan)
    for a, z in zip(cuts, cuts[1:]):
        test = (day >= days[a]) & (day <= days[z - 1])
        p[test] = chance(x[test], fit(x[day < days[a]], y[day < days[a]]))
    seen = np.isfinite(p)
    y1, p1 = y[seen], p[seen]
    bands = [{"from": lo, "to": lo + 20, "said": round(float(p1[m].mean()) * 100, 1), "held": round(float(y1[m].mean()) * 100, 1), "readings": int(m.sum())}
             for lo in range(0, 100, 20) if (m := (p1 >= lo / 100) & (p1 < lo / 100 + .2 + (lo == 80))).sum()]
    name = lambda d: (dt.date(1970, 1, 1) + dt.timedelta(days=int(d))).isoformat()  # noqa: E731
    model = fit(x, y)
    model["report"] = {"stocks": len(got), "first_day": name(days[0]), "last_day": name(days[-1]), "days": len(days),
                       "unseen_days": len(days) - int(cuts[0]), "unseen_readings": int(seen.sum()), "auc": round(auc(y1, p1), 3), "bands": bands}
    return model


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "train":
        made = train(sys.argv[2])
        MODEL_FILE.write_text(json.dumps(made, separators=(",", ":")))
        print(json.dumps(made["report"], indent=1))
    else:
        print("python trend_life.py train <folder with one folder of day files per stock>")
