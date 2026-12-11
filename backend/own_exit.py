"""Each stock's own exit, learned from its own candles (owner's request).

The counter-candle exit and the SMA 9 turn exits use one set of numbers for every armed stock, but stocks pull back
in their own way: one goes two or three candles against the trade and carries on, another five. A fixed number closes
the first kind on a normal pullback or holds the second kind through a real turn.

**Learn** (`OwnExitLearner`, a read-only job): each stock's last N sessions of 1-minute candles (the shared day
cache) are grouped into the candle the bot's exits read. Every stretch the SMAs stayed on one side is walked as a
trade in that direction, and every pullback inside it (candles since the trade's best close) is measured four ways:
how long (candles), how deep (in ATRs), how sharply the fast SMA turned against it (a V) and how many candles in a
row it kept pointing against it (a U). A pullback that made a new best is "recovered"; one that ran into the opposite
SMA cross is "reversed". The stock's usual is a high percentile of its recovered pullbacks, pulled toward the
all-stocks pool when it has few of them (shrinkage). The percentile and how many of the four signs must agree are
picked on the first two thirds of the sessions and then checked on the last third, which the choice never saw: the
profile is offered only when it beat both the bot's common counter-candle exit and holding to the SMA cross there.

**Trade** (`judge`, called by `StrategyEngine._watch_own_exit` once per closed exit candle): the same four measures
on the open trade; it closes (`OWN_EXIT`) only when enough of them are beyond that stock's usual. While a stock's
profile is usable, its fixed counter-candle and SMA 9 turn / bend / V-turn / deceleration exits are skipped
(`own_exit_replace`). No profile, another candle size or another fast SMA = idle: the fixed exits run as before.

No look-ahead in backtests: a profile carries two sets of levels, `train` (learned before `test_from`) and `all`
(every session up to `asof`). A replayed day before `test_from` does not use it at all, a day from `test_from` up to
`asof` uses `train`, a later day `all` (`active`).

numpy / pandas only. Nothing here places an order: the engine's `_exit_now` does, as for every other exit.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import functools
import json
import logging
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("sma.own_exit")

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
REASON = "OWN_EXIT"
VERSION = 1
K = 2  # the fast SMA's slope is read over this many candles
ATR_PERIOD = 14
QS = (80, 90, 95)  # percentiles of the recovered pullbacks tried as "the usual"
NEEDS = (1, 2)  # how many of the four signs must be beyond the usual
SHRINK = 20  # a stock with this many recovered pullbacks counts half its own, half the pool
POOL_MIN_STOCKS = 3
TABLE_PRIOR = 10
MIN_SESSIONS = 15
MIN_RECOVERED = 20
MIN_REVERSED = 5
MIN_TEST_TRADES = 15
MAX_FALSE_SHARE = 0.35
MIN_TEST_FIRED = 8  # the learned exit must have closed at least this many unseen trades to be judged
MIN_EDGE_PCT = 0.01  # ... and beat each baseline by this much a trade and by one standard error (not noise)
#: The fixed exits the learned exit stands in for (exit_join keys): with one of them in an AND group it never replaces.
REPLACED_KEYS = ("COUNTER", "VTURN", "TURN", "BEND", "DECEL")
MAX_STOCKS = 60
STALE_DAYS = 30
DAYS_DEFAULT, DAYS_MIN, DAYS_MAX = 40, 15, 60
SIZES = (1, 2, 3, 5, 10, 15, 30, 60)
N_RANGE, U_RANGE, D_RANGE, T_RANGE = (2, 12), (2, 12), (0.30, 6.00), (0.02, 2.00)
SIGNS = ("long", "deep", "sharp", "slow")
_SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,30}$")
_LEVEL_KEYS = ("n", "d", "t", "u")
_PROFILE_KEYS = {"v", "sym", "m", "fast", "k", "q", "need", "asof", "test_from", "days", "all", "train"}


# ---- settings --------------------------------------------------------------------------------------------------

def on(cfg) -> bool:
    return bool(getattr(cfg, "own_exit", False))


def replaces(cfg) -> bool:
    """While a stock's learned exit is usable, its fixed counter-candle and SMA 9 turn exits are skipped."""
    return on(cfg) and getattr(cfg, "own_exit_replace", True) is not False


def _levels(raw) -> dict:
    if not isinstance(raw, dict) or set(raw) != set(_LEVEL_KEYS):
        raise ValueError("levels need n, d, t and u")
    n, u = int(raw["n"]), int(raw["u"])
    d, t = round(float(raw["d"]), 2), round(float(raw["t"]), 3)
    if not (N_RANGE[0] <= n <= N_RANGE[1] and U_RANGE[0] <= u <= U_RANGE[1]):
        raise ValueError("candle counts must be 2 to 12")
    if not (D_RANGE[0] <= d <= D_RANGE[1] and T_RANGE[0] <= t <= T_RANGE[1]):
        raise ValueError("depth must be 0.3 to 6 ATR and the turn 0.02 to 2 ATR a candle")
    return {"n": n, "d": d, "t": t, "u": u}


def clean_profile(value) -> str:
    """"" or the canonical JSON of a learned profile. Raises ValueError for anything that is not one."""
    if value in (None, "", {}):
        return ""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError("the learned exit is not valid JSON") from exc
    if not isinstance(value, dict) or set(value) != _PROFILE_KEYS:
        raise ValueError("the learned exit has missing or unknown fields")
    try:
        out = {
            "v": int(value["v"]), "sym": str(value["sym"]).upper(), "m": int(value["m"]), "fast": int(value["fast"]),
            "k": int(value["k"]), "q": int(value["q"]), "need": int(value["need"]), "days": int(value["days"]),
            "asof": dt.date.fromisoformat(str(value["asof"])).isoformat(),
            "test_from": dt.date.fromisoformat(str(value["test_from"])).isoformat(),
            "all": _levels(value["all"]), "train": _levels(value["train"]),
        }
    except (TypeError, KeyError) as exc:
        raise ValueError("the learned exit has a bad value") from exc
    if out["v"] != VERSION or out["k"] != K:
        raise ValueError("the learned exit is from another version: learn it again")
    if not _SYMBOL.match(out["sym"]):
        raise ValueError("the learned exit names no stock")
    if out["m"] not in SIZES or not 2 <= out["fast"] <= 200:
        raise ValueError("the learned exit has a bad candle size or SMA")
    if out["q"] not in QS or not 1 <= out["need"] <= 4 or not 1 <= out["days"] <= 400:
        raise ValueError("the learned exit has a bad rule")
    if out["test_from"] > out["asof"]:
        raise ValueError("the learned exit's dates are the wrong way round")
    return json.dumps(out, sort_keys=True, separators=(",", ":"))


def as_text(raw) -> str:
    """A saved profile as text, whatever shape it was saved in (a settings import can hold the JSON object)."""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        try:
            return json.dumps(raw, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            return ""
    return ""


def enough(closed_candles: int, fast: int) -> bool:
    """Whether `judge` can read a trade on this many closed candles (the fast SMA, the ATR and its slope formed)."""
    return int(closed_candles) >= int(fast) + ATR_PERIOD + K


@functools.lru_cache(maxsize=512)
def parse(raw: str | None) -> dict | None:
    """The profile a setting holds, or None when it is empty or not one."""
    if not raw:
        return None
    try:
        return json.loads(clean_profile(raw))
    except ValueError:
        return None


def active(cfg, symbol: str, minutes: int, day: dt.date) -> tuple[dict | None, str]:
    """({"levels", "need"} | None, why): the levels this stock's trades are judged on today, or why it is idle."""
    if not on(cfg):
        return None, "off"
    profile = parse(as_text(getattr(cfg, "own_exit_profile", "")))
    if profile is None:
        return None, "no learned exit for this stock yet"
    if profile["sym"] != (symbol or "").upper():
        return None, f"the learned exit is {profile['sym']}'s"
    if profile["m"] != int(minutes):
        return None, f"learned on {profile['m']}-minute candles, the exits now read {int(minutes)}-minute ones"
    if profile["fast"] != int(getattr(cfg, "sma_fast", 0) or 0):
        return None, f"learned with SMA {profile['fast']}, the bot now uses SMA {getattr(cfg, 'sma_fast', '?')}"
    today = day.isoformat()
    if today < profile["test_from"]:
        return None, "learned from this day: not used in a backtest of it"
    which = "all" if today >= profile["asof"] else "train"
    return {"levels": profile[which], "need": profile["need"]}, which


def words(levels: dict, need: int) -> str:
    """The rule in plain words."""
    parts = (f"pullback {levels['n']}+ candles, {levels['d']:g}+ ATR deep, a sharp turn of SMA fast "
             f"({levels['t']:g}+ ATR a candle) or SMA fast against the trade {levels['u']}+ candles in a row")
    return f"closes when {'any one' if need <= 1 else f'{need}'} of: {parts}"


# ---- the measures, shared by the learner and the engine -----------------------------------------------------------

def _atr(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    prev = np.concatenate(([np.nan], close[:-1]))
    tr = np.nanmax(np.vstack([high - low, np.abs(high - prev), np.abs(low - prev)]), axis=0)
    return pd.Series(tr).ewm(alpha=1.0 / ATR_PERIOD, adjust=False, min_periods=ATR_PERIOD).mean().to_numpy()


def series(bars: pd.DataFrame, fast: int, slow: int | None = None) -> dict:
    """Numpy columns of closed candles: prices, SMA fast (and slow), Wilder ATR 14 and the fast SMA's slope in ATR
    per candle over K candles."""
    num = lambda name: pd.to_numeric(bars[name], errors="coerce").to_numpy(dtype=float)  # noqa: E731
    close = num("close")
    sma_f = pd.Series(close).rolling(int(fast)).mean().to_numpy()
    atr = _atr(num("high"), num("low"), close)
    back = np.concatenate((np.full(K, np.nan), sma_f[:-K])) if len(sma_f) > K else np.full(len(sma_f), np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = np.where(atr > 0, (sma_f - back) / (K * atr), np.nan)
    out = {"ts": bars["ts"].astype("int64").to_numpy(), "open": num("open"), "high": num("high"), "low": num("low"),
           "close": close, "sma_f": sma_f, "atr": atr, "slope": slope}
    if slow:
        out["sma_s"] = pd.Series(close).rolling(int(slow)).mean().to_numpy()
    return out


def measures(close, slope, atr, s: int, start: int, end: int, entry_price: float) -> dict:
    """Rows start..end of a trade on side `s` (+1 long, -1 short) entered at `entry_price`: L = candles since its best
    close (0 on a new best), depth = how far under that best in ATRs, adv = the fast SMA's slope against the trade
    (ATR a candle, 0 when with it) and roll = candles in a row the slope has been against it. Each row reads only the
    rows up to itself."""
    size = max(0, end - start + 1)
    L, roll = np.zeros(size, dtype=int), np.zeros(size, dtype=int)
    depth, adv, best_at = np.zeros(size), np.zeros(size), np.zeros(size)
    best, run, turn = s * float(entry_price), 0, 0
    for i in range(size):
        j = start + i
        sc = s * close[j]
        best_at[i] = best
        if sc > best:
            best, run = sc, 0
        else:
            run += 1
            a = atr[j]
            depth[i] = (best - sc) / a if a and a > 0 and not math.isnan(a) else 0.0
        sl = slope[j]
        against = (not math.isnan(sl)) and s * sl < 0
        turn = turn + 1 if against else 0
        adv[i] = -s * sl if against else 0.0
        L[i], roll[i] = run, turn
    return {"L": L, "depth": depth, "adv": adv, "roll": roll, "best": best_at}


def hits(L: int, depth: float, adv: float, roll: int, levels: dict) -> list[str]:
    out = []
    if L >= levels["n"]:
        out.append("long")
    if depth >= levels["d"]:
        out.append("deep")
    if adv >= levels["t"]:
        out.append("sharp")
    if roll >= levels["u"]:
        out.append("slow")
    return out


@dataclass
class Verdict:
    fire: bool
    length: int
    depth: float
    note: str
    hits: tuple[str, ...] = ()


def _note(found: list[str], L: int, depth: float, adv: float, roll: int, levels: dict, symbol: str = "") -> str:
    if not found:
        whose = f"{symbol}'s" if symbol else "its"
        return (f"pullback {L} candle(s), {depth:.2f} ATR: inside {whose} usual "
                f"(under {levels['n']} candles / {levels['d']:g} ATR)")
    said = {
        "long": f"long pullback {L} candles (usual under {levels['n']})",
        "deep": f"deep {depth:.2f} ATR (usual under {levels['d']:g})",
        "sharp": f"sharp turn (V): SMA fast moving {adv:.2f} ATR a candle against (usual under {levels['t']:g})",
        "slow": f"slow turn (U): SMA fast against the trade {roll} candles in a row (usual under {levels['u']})",
    }
    return " + ".join(said[h] for h in found)


def judge(closed: pd.DataFrame | None, direction: str, entry_price: float, entry_ts: float, minutes: int,
          levels: dict, need: int, fast: int, symbol: str = "") -> Verdict | None:
    """The open trade's pullback on the last closed candle against the stock's own usual. `closed` = closed exit
    candles only (stamped at their start). None while there are too few candles to read, or no candle has closed
    since the entry."""
    if closed is None or not enough(len(closed), fast):
        return None
    data = series(closed, int(fast))
    after = np.nonzero(data["ts"] + int(minutes) * 60 > int(entry_ts))[0]
    if after.size == 0:
        return None
    s = 1 if str(direction).upper() == "LONG" else -1
    last = len(data["close"]) - 1
    m = measures(data["close"], data["slope"], data["atr"], s, int(after[0]), last, float(entry_price))
    L, depth, adv, roll = int(m["L"][-1]), float(m["depth"][-1]), float(m["adv"][-1]), int(m["roll"][-1])
    found = hits(L, depth, adv, roll, levels) if L >= 1 else []
    fire = L >= 1 and len(found) >= max(1, int(need))
    return Verdict(fire, L, round(depth, 2), _note(found if fire else [], L, depth, adv, roll, levels, symbol),
                   tuple(found))


# ---- the learner ---------------------------------------------------------------------------------------------------

@dataclass
class Spec:
    """What the learner needs of a stock's settings (built from the bot's own row for that stock)."""
    minutes: int = 1
    fast: int = 9
    slow: int = 21
    counter_n: int = 0
    counter_rule: str = "COLOUR"
    counter_need_fast: bool = True
    counter_min_body: float = 0.0
    use_stop: bool = True
    atr_mult: float = 1.5
    atr_period: int = ATR_PERIOD
    #: The bot reads Heikin Ashi colours for its exits (the common counter-candle exit then does too).
    ha: bool = False

    @classmethod
    def of(cls, raw: dict) -> "Spec":
        return cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})

    def common_text(self) -> str:
        return f"counter-candle exit after {self.counter_n} candles" if self.counter_n > 0 else "none (holds to the SMA cross)"


def _day_keys(ts: np.ndarray) -> np.ndarray:
    return (ts + 19800) // 86400


def prepare(tape: pd.DataFrame, spec: Spec, sessions: list[dt.date]) -> dict | None:
    """The stock's closed candles of the exit size with their indicators, and the sessions that can be learned from
    (asked days with at least half a session of candles)."""
    from candles import resample

    if tape is None or tape.empty:
        return None
    bars = resample(tape.sort_values("ts").reset_index(drop=True), spec.minutes) if spec.minutes > 1 else tape.sort_values("ts").reset_index(drop=True)
    data = series(bars, spec.fast, spec.slow)
    days = _day_keys(data["ts"])
    half = max(3, (375 // spec.minutes) // 2)
    want = {int(dt.datetime.combine(d, dt.time(0, 0), tzinfo=dt.timezone.utc).timestamp()) // 86400: d for d in sessions}
    kept = sorted(want[k] for k in want if int((days == k).sum()) >= half)
    return {"bars": bars, "data": data, "days": days, "sessions": kept, "spec": spec, "rich": None}


def _rich(prep: dict) -> pd.DataFrame:
    """The enriched candles the bot's own counter-candle rule reads (built once, only for the baseline)."""
    if prep["rich"] is None:
        from indicators import enrich

        import heikin_ashi
        from types import SimpleNamespace

        spec = prep["spec"]
        rich = enrich(prep["bars"], spec.fast, spec.slow, int(spec.atr_period or ATR_PERIOD))
        if spec.ha:
            rich = heikin_ashi.view(rich, SimpleNamespace(ha_colours=True))
        prep["rich"] = rich
        prep["rich_open"] = pd.to_numeric(rich["open"], errors="coerce").to_numpy(dtype=float)
    return prep["rich"]


def legs(prep: dict, sessions: list[dt.date] | None = None) -> list[dict]:
    """Every stretch the SMAs stayed on one side inside a session, as a trade on that side: entered at the open of
    the candle after the stretch began, walked up to the candle that showed the opposite cross (or the day's last)."""
    data, days = prep["data"], prep["days"]
    side = np.sign(data["sma_f"] - data["sma_s"])
    ok = np.isfinite(data["sma_f"]) & np.isfinite(data["sma_s"]) & np.isfinite(data["atr"]) & (data["atr"] > 0)
    side = np.where(ok, side, 0.0)
    out = []
    for day in (sessions if sessions is not None else prep["sessions"]):
        key = int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=dt.timezone.utc).timestamp()) // 86400
        rows = np.nonzero(days == key)[0]
        if rows.size < 3:
            continue
        lo, hi = int(rows[0]), int(rows[-1])
        a = lo
        while a <= hi:
            s = int(side[a])
            if s == 0:
                a += 1
                continue
            b = a
            while b + 1 <= hi and int(side[b + 1]) == s:
                b += 1
            crossed = b < hi  # another candle that day ended the stretch
            x = b + 1 if crossed else b
            if x - (a + 1) + 1 >= 2:
                out.append({"day": day, "s": s, "a": a, "x": x, "crossed": crossed, "day_end": hi,
                            "entry": float(data["open"][a + 1])})
            a = b + 1
    return out


def _leg_measures(prep: dict, leg: dict) -> dict:
    data = prep["data"]
    return measures(data["close"], data["slope"], data["atr"], leg["s"], leg["a"] + 1, leg["x"], leg["entry"])


def episodes(prep: dict, some_legs: list[dict]) -> list[dict]:
    """Every pullback (rows since the trade's best close) with its length, depth, sharpest and longest turn of the
    fast SMA, and how it ended: RECOVERED (a new best followed), REVERSED (it ran into the opposite cross) or OPEN
    (the day ended first; counted but kept out of the rates)."""
    out = []
    for leg in some_legs:
        m = _leg_measures(prep, leg)
        L, size, i = m["L"], len(m["L"]), 0
        while i < size:
            if L[i] < 1:
                i += 1
                continue
            j = i
            while j + 1 < size and L[j + 1] >= 1:
                j += 1
            ended = "RECOVERED" if j + 1 < size else ("REVERSED" if leg["crossed"] else "OPEN")
            out.append({"len": int(L[i:j + 1].max()), "dep": float(m["depth"][i:j + 1].max()),
                        "turn": float(m["adv"][i:j + 1].max()), "roll": int(m["roll"][i:j + 1].max()), "end": ended, "day": leg["day"]})
            i = j + 1
    return out


def survival(eps: list[dict], pool_rate: float | None = None) -> list[dict]:
    """For n = 1..10: of the pullbacks that lasted at least n candles, how many came back."""
    done = [e for e in eps if e["end"] != "OPEN"]
    rate = pool_rate if pool_rate is not None else (sum(e["end"] == "RECOVERED" for e in done) / len(done) if done else 0.5)
    out = []
    for n in range(1, 11):
        reached = [e for e in done if e["len"] >= n]
        rec = sum(e["end"] == "RECOVERED" for e in reached)
        out.append({"n": n, "reached": len(reached), "recovered": rec,
                    "pct": round(100.0 * rec / len(reached), 1) if reached else None,
                    "shrunk_pct": round(100.0 * (rec + TABLE_PRIOR * rate) / (len(reached) + TABLE_PRIOR), 1)})
    return out


def _clamp(value: float, bounds: tuple) -> float:
    return max(bounds[0], min(bounds[1], value))


def thresholds(eps: list[dict], q: int, pool: list[dict] | None = None) -> tuple[dict, float] | None:
    """The stock's usual at percentile `q` of its recovered pullbacks, pulled toward the pool's (the recovered
    pullbacks of the other stocks on the same candle) by w = own / (own + SHRINK). Returns (levels, w)."""
    own = [e for e in eps if e["end"] == "RECOVERED"]
    if not own:
        return None
    pool = [e for e in (pool or []) if e["end"] == "RECOVERED"] or None
    w = len(own) / (len(own) + SHRINK) if pool else 1.0
    raw = {}
    for key in ("len", "dep", "turn", "roll"):
        mine = float(np.percentile([e[key] for e in own], q))
        raw[key] = w * mine + (1.0 - w) * float(np.percentile([e[key] for e in pool], q)) if pool else mine
    levels = {
        "n": int(_clamp(math.floor(raw["len"]) + 1, N_RANGE)),
        "u": int(_clamp(math.floor(raw["roll"]) + 1, U_RANGE)),
        "d": round(_clamp(math.ceil(raw["dep"] * 100) / 100.0, D_RANGE), 2),
        "t": round(_clamp(raw["turn"], T_RANGE), 3),
    }
    return levels, round(w, 3)


def _common_fire(prep: dict, leg: dict, j: int) -> bool:
    """The bot's own counter-candle exit on row j of this leg, as `_watch_counter_candles` reads it."""
    import counter_candles

    spec: Spec = prep["spec"]
    n = spec.counter_n
    if n <= 0 or j - (leg["a"] + 1) + 1 < n:
        return False
    data, s = prep["data"], leg["s"]
    rich = _rich(prep)
    # A quick look first: the last candle must itself have gone against the trade (its colour as the bot reads it).
    if spec.counter_rule in ("COLOUR", "BOTH") and not s * (data["close"][j] - prep["rich_open"][j]) < 0:
        return False
    if spec.counter_rule in ("CLOSES", "BOTH") and not s * (data["close"][j] - data["close"][j - 1]) < 0:
        return False
    hit, _ = counter_candles.run_towards(rich.iloc[: j + 1], "SHORT" if s > 0 else "LONG", n,
                                         spec.counter_rule, bool(spec.counter_need_fast), float(spec.counter_min_body))
    return bool(hit)


def walk(prep: dict, leg: dict, rule=None) -> dict:
    """One leg as a trade: the ATR stop first (judged on each candle's low / high, the cautious order), then `rule`
    (a function of the row index within the walk, the leg's measures and the candle index → fires?) on each close,
    else held to the opposite cross / the day's end. Result in % of the entry, before charges."""
    data, spec, s = prep["data"], prep["spec"], leg["s"]
    entry, first, x = leg["entry"], leg["a"] + 1, leg["x"]
    m = _leg_measures(prep, leg) if rule is not None else None
    stop = None
    if spec.use_stop:
        atr = data["atr"][leg["a"]]
        if atr and atr > 0:
            stop = entry - s * float(spec.atr_mult) * float(atr)

    def after(j: int) -> float:
        return float(data["open"][j + 1]) if j + 1 <= leg["day_end"] else float(data["close"][j])

    price, kind, at = (after(x) if leg["crossed"] else float(data["close"][x])), "hold", x
    for j in range(first, x + 1):
        if stop is not None:
            worst = data["low"][j] if s > 0 else data["high"][j]
            if s * (worst - stop) <= 0:
                opened = float(data["open"][j])
                price, kind, at = (opened if s * (opened - stop) < 0 else stop), "stop", j
                break
        if rule is not None and rule(j - first, m, j):
            price, kind, at = after(j), "rule", j
            break
    false_exit = False
    if kind == "rule":
        best = m["best"][at - first] if m is not None else s * entry
        # The best close up to and including the exit candle; a later close beyond it = it came back.
        best = max(best, s * data["close"][at])
        false_exit = bool(np.any(s * data["close"][at + 1: x + 1] > best)) if at < x else False
    return {"pct": s * (price - entry) / entry * 100.0, "kind": kind, "at": int(at), "false": false_exit}


def own_rule(levels: dict, need: int):
    def fire(i: int, m: dict, _j: int) -> bool:
        L = int(m["L"][i])
        return L >= 1 and len(hits(L, float(m["depth"][i]), float(m["adv"][i]), int(m["roll"][i]), levels)) >= need

    return fire


def _score(prep: dict, some_legs: list[dict], rule=None, common: bool = False) -> dict:
    if common:
        results = [walk(prep, leg, lambda _i, _m, j, leg=leg: _common_fire(prep, leg, j)) for leg in some_legs]
    else:
        results = [walk(prep, leg, rule) for leg in some_legs]
    n = len(results)
    fired = [r for r in results if r["kind"] == "rule"]
    return {"trades": n, "avg": round(sum(r["pct"] for r in results) / n, 4) if n else 0.0,
            "fired": len(fired), "false": sum(1 for r in fired if r["false"]), "each": [r["pct"] for r in results]}


def _beats(own: dict, other: dict) -> bool:
    """The learned exit beat this baseline on the same unseen trades by more than noise: the average difference per
    trade is at least MIN_EDGE_PCT and at least one standard error of the trade-by-trade differences."""
    diff = np.array(own["each"]) - np.array(other["each"])
    if diff.size < 2:
        return False
    mean = float(diff.mean())
    error = float(diff.std(ddof=1)) / math.sqrt(diff.size)
    return mean >= MIN_EDGE_PCT and mean > error


def fit_stock(symbol: str, prep: dict | None, pool_train: list[dict] | None = None, pool_all: list[dict] | None = None,
              asked_days: int = DAYS_DEFAULT, asof: dt.date | None = None) -> dict:
    """One stock's row: the evidence table, the usual, the check on unseen days and the verdict (USE with a profile,
    KEEP_COMMON, or FEW)."""
    spec: Spec = prep["spec"] if prep else Spec()
    row = {"symbol": symbol, "minutes": spec.minutes, "verdict": "FEW", "why": "", "sessions": 0, "test_from": None,
           "episodes": {"recovered": 0, "reversed": 0, "open": 0}, "survival": [], "usual": None, "q": None,
           "need": None, "weight": None, "common": spec.common_text(), "test": None, "profile": "",
           "train_usual": None}
    if prep is None:
        row["why"] = "No candles for this stock."
        return row
    sessions = prep["sessions"]
    row["sessions"] = len(sessions)
    all_legs = legs(prep)
    all_eps = episodes(prep, all_legs)
    count = lambda eps, end: sum(1 for e in eps if e["end"] == end)  # noqa: E731
    row["episodes"] = {"recovered": count(all_eps, "RECOVERED"), "reversed": count(all_eps, "REVERSED"),
                       "open": count(all_eps, "OPEN")}
    pool_done = [e for e in (pool_all or []) if e["end"] != "OPEN"]
    pool_rate = sum(e["end"] == "RECOVERED" for e in pool_done) / len(pool_done) if pool_done else None
    row["survival"] = survival(all_eps, pool_rate)
    if len(sessions) < MIN_SESSIONS:
        row["why"] = f"Only {len(sessions)} session(s) with candles; at least {MIN_SESSIONS} are needed."
        return row
    cut = (2 * len(sessions)) // 3
    train_days, test_days = sessions[:cut], sessions[cut:]
    row["test_from"] = test_days[0].isoformat()
    train_legs = [g for g in all_legs if g["day"] in set(train_days)]
    test_legs = [g for g in all_legs if g["day"] in set(test_days)]
    train_eps = episodes(prep, train_legs)
    if count(train_eps, "RECOVERED") < MIN_RECOVERED or count(train_eps, "REVERSED") < MIN_REVERSED:
        row["why"] = (f"Too few pullbacks to learn from ({count(train_eps, 'RECOVERED')} that came back, "
                      f"{count(train_eps, 'REVERSED')} that did not; {MIN_RECOVERED} and {MIN_REVERSED} are needed).")
        return row
    best = None
    for q in QS:
        got = thresholds(train_eps, q, pool_train)
        if got is None:
            continue
        for need in NEEDS:
            avg = _score(prep, train_legs, own_rule(got[0], need))["avg"]
            key = (avg, q, need)  # ties: the higher percentile, then two signs (the more patient)
            if best is None or key > best[0]:
                best = (key, q, need, got[0], got[1])
    if best is None:
        row["why"] = "No pullback that came back on the learning days."
        return row
    _key, q, need, train_levels, weight = best
    all_levels = (thresholds(all_eps, q, pool_all) or (train_levels, weight))[0]
    row.update(usual=all_levels, q=q, need=need, weight=weight, train_usual=train_levels)
    own = _score(prep, test_legs, own_rule(train_levels, need))
    hold = _score(prep, test_legs)
    common = _score(prep, test_legs, common=True) if spec.counter_n > 0 else {**hold, "fired": 0, "false": 0}
    beats_hold, beats_common = _beats(own, hold), (_beats(own, common) if spec.counter_n > 0 else True)
    row["test"] = {"trades": own["trades"], "own_avg": own["avg"], "common_avg": common["avg"], "hold_avg": hold["avg"],
                   "own_false": own["false"], "common_false": common["false"], "own_fired": own["fired"],
                   "common_fired": common["fired"]}
    share = own["false"] / own["fired"] if own["fired"] else 0.0
    if own["trades"] < MIN_TEST_TRADES:
        row.update(verdict="KEEP_COMMON", why=f"Too few unseen trades to judge ({own['trades']}; {MIN_TEST_TRADES} are needed).")
    elif own["fired"] < MIN_TEST_FIRED:
        row.update(verdict="KEEP_COMMON", why=f"The learned exit closed only {own['fired']} unseen trade(s); too few to judge it ({MIN_TEST_FIRED} are needed).")
    elif own["avg"] <= 0:
        row.update(verdict="KEEP_COMMON", why="On the unseen days it lost money a trade, so it is not offered.")
    elif not beats_hold:
        row.update(verdict="KEEP_COMMON", why="On the unseen days holding to the SMA cross did as well or better"
                   + (": the counter-candle exit only cost money on this stock." if spec.counter_n > 0 and common["avg"] < hold["avg"] else "."))
    elif not beats_common:
        row.update(verdict="KEEP_COMMON", why="On the unseen days the common setting did as well or better.")
    elif share > MAX_FALSE_SHARE:
        row.update(verdict="KEEP_COMMON", why=f"It closed too many trades that then came back ({own['false']} of {own['fired']}) on the unseen days.")
    else:
        day = (asof or dt.datetime.now(IST).date()).isoformat()
        row["profile"] = clean_profile({"v": VERSION, "sym": symbol.upper(), "m": spec.minutes, "fast": spec.fast,
                                        "k": K, "q": q, "need": need, "asof": day, "test_from": row["test_from"],
                                        "days": asked_days, "all": all_levels, "train": train_levels})
        row.update(verdict="USE", why=(f"On {own['trades']} unseen trades it made {own['avg']:+.3f}% a trade against "
                                       f"{common['avg']:+.3f}% for the common setting and {hold['avg']:+.3f}% holding."))
    return row


def answer_lines(rows: list[dict]) -> list[str]:
    use = [r for r in rows if r["verdict"] == "USE"]
    keep = [r for r in rows if r["verdict"] == "KEEP_COMMON"]
    few = [r for r in rows if r["verdict"] == "FEW"]
    lines = [f"{len(use)} of {len(rows)} stock(s) have their own exit worth using; {len(keep)} did as well or better on "
             f"the common setting or simply held; {len(few)} have too little history."]
    tested = [r["test"] for r in rows if r.get("test")]
    if tested:
        lines.append(f"On the unseen days the common counter-candle exit closed {sum(t['common_false'] for t in tested)} "
                     f"trade(s) that then came back; the learned exits closed {sum(t['own_false'] for t in tested)}.")
    quick = sorted((r for r in rows if r.get("usual")), key=lambda r: r["usual"]["n"])
    if len(quick) >= 2 and quick[0]["usual"]["n"] != quick[-1]["usual"]["n"]:
        lines.append(f"Shortest usual pullback: {quick[0]['symbol']} (under {quick[0]['usual']['n']} candles); longest: "
                     f"{quick[-1]['symbol']} (under {quick[-1]['usual']['n']} candles).")
    lines.append("Before charges, with a simple ATR stop, on every stretch the SMAs stayed one side. The unseen days "
                 "were used once to accept or reject each exit, so practice days after today are the real proof.")
    return lines


def report_path() -> Path:
    explicit = os.environ.get("OWN_EXIT_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("own_exit.json")
    return Path("own_exit.json")


class OwnExitLearner:
    """One learning job at a time: read each stock's sessions, pool them, fit and check each stock. Memory plus disk
    (the last job). Read-only: it saves nothing on a bot."""

    def __init__(self) -> None:
        self.status = "IDLE"
        self.done = self.total = 0
        self.errors: list[dict] = []
        self.params: dict = {}
        self.started_at: str | None = None
        self.finished_at: str | None = None
        self.answer: list[str] = []
        self.rows: list[dict] = []
        self._task: asyncio.Task | None = None
        self._stop = False
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(report_path().read_text())
        except (OSError, ValueError):
            return
        if isinstance(raw, dict) and isinstance(raw.get("rows"), list):
            self.rows, self.answer = raw["rows"], raw.get("answer") or []
            self.params, self.finished_at = raw.get("params") or {}, raw.get("finished_at")
            self.status = "DONE"

    def _save(self) -> None:
        try:
            report_path().write_text(json.dumps({"rows": self.rows, "answer": self.answer, "params": self.params,
                                                 "finished_at": self.finished_at}, default=str))
        except OSError as exc:
            log.warning("could not save the own-exit job: %s", exc)

    @property
    def running(self) -> bool:
        return self.status == "RUNNING"

    def view(self, with_rows: bool = True) -> dict:
        return {"status": self.status, "done": self.done, "total": self.total, "errors": self.errors[-20:],
                "params": self.params, "started_at": self.started_at, "finished_at": self.finished_at,
                "answer": self.answer, "rows": self.rows if with_rows else []}

    def start(self, specs: dict[str, dict], fetch, days: int, bot: int, bot_name: str = "", wait=None,
              today: dt.date | None = None) -> dict:
        """`specs`: {symbol: Spec fields} for each stock to learn. `fetch(symbol, first, last)` gives its candles."""
        if self.running:
            raise RuntimeError("An own-exit learning job is already running.")
        names = [s for s in dict.fromkeys(str(x).strip().upper() for x in specs) if s]
        if not names:
            raise ValueError("Pick at least one stock.")
        if len(names) > MAX_STOCKS:
            raise ValueError(f"At most {MAX_STOCKS} stocks in one job.")
        days = max(DAYS_MIN, min(DAYS_MAX, int(days)))
        today = today or dt.datetime.now(IST).date()
        self.status, self.done, self.total = "RUNNING", 0, len(names)
        self.errors, self._stop = [], False
        self.rows, self.answer = [], []  # the last job's rows belong to its own bot and day
        self.params = {"bot": int(bot), "bot_name": bot_name or f"Bot {bot}", "days": days, "asof": today.isoformat(),
                       "symbols": len(names)}
        self.started_at = dt.datetime.now(IST).isoformat(timespec="seconds")
        self.finished_at = None
        upper = {str(k).strip().upper(): v for k, v in specs.items()}
        clean = {n: Spec.of(upper[n]) for n in names}
        self._task = asyncio.create_task(self._run(names, clean, fetch, days, today, wait))
        return self.view(with_rows=False)

    def stop(self) -> dict:
        self._stop = True
        return self.view(with_rows=False)

    async def _tape(self, name: str, sessions: list[dt.date], fetch, today: dt.date) -> pd.DataFrame:
        from strategy_lab import load_tape

        first, last = sessions[0] - dt.timedelta(days=7), sessions[-1]
        parts, start = [], first
        while start <= last:  # in chunks: one download has a time limit
            end = min(last, start + dt.timedelta(days=29))
            parts.append(await load_tape(name, start, end, fetch, today=today))
            start = end + dt.timedelta(days=1)
        frames = [p for p in parts if p is not None and not p.empty]
        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, ignore_index=True).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)

    async def _run(self, names: list[str], specs: dict[str, Spec], fetch, days: int, today: dt.date, wait) -> None:
        from trend_hold import last_trading_days

        sessions = last_trading_days(today, days)
        preps: dict[str, dict | None] = {}
        finished = False
        try:
            for name in names:
                if self._stop:
                    break
                try:
                    if wait is not None:
                        await wait()
                    tape = await self._tape(name, sessions, fetch, today)
                    preps[name] = await asyncio.to_thread(prepare, tape, specs[name], sessions)
                except Exception as exc:  # noqa: BLE001 - one stock never stops the job
                    self.errors.append({"symbol": name, "error": str(exc)[:200]})
                    preps[name] = None
                self.done += 1
                await asyncio.sleep(0)
            self.rows = await asyncio.to_thread(self._fit_all, names, preps, specs, days, today)
            self.answer = answer_lines(self.rows)
            self.params["stopped"] = self._stop
            finished = True
        except Exception as exc:  # noqa: BLE001
            log.exception("own-exit learning failed")
            self.errors.append({"symbol": "", "error": str(exc)[:200]})
            self.status = "FAILED"
        finally:
            self.finished_at = dt.datetime.now(IST).isoformat(timespec="seconds")
            if finished:
                try:
                    await asyncio.to_thread(self._save)
                finally:
                    self.status = "DONE"

    def _fit_all(self, names, preps, specs, days: int, today: dt.date) -> list[dict]:
        return fit_all([n for n in names if n in preps], preps, specs, days, today,
                       {e["symbol"]: e["error"] for e in self.errors})


def fit_all(names: list[str], preps: dict, specs: dict, days: int, today: dt.date, failed: dict | None = None) -> list[dict]:
    """Every stock's row. The pool a stock leans on is the OTHER stocks' pullbacks on the same candle size; for the
    levels used on its unseen days only their pullbacks from before its own `test_from` (no look-ahead through the
    pool)."""
    failed = failed or {}
    eps_of: dict[str, list[dict]] = {}
    for name in names:
        prep = preps.get(name)
        if prep is not None and len(prep["sessions"]) >= MIN_SESSIONS:
            eps_of[name] = episodes(prep, legs(prep))
    rows = []
    for name in names:
        prep = preps.get(name)
        m = prep["spec"].minutes if prep else specs[name].minutes
        others = [o for o in eps_of if o != name and preps[o]["spec"].minutes == m]
        pool_train = pool_all = None
        if prep is not None and len(others) + (1 if name in eps_of else 0) >= POOL_MIN_STOCKS and len(prep["sessions"]) >= MIN_SESSIONS:
            test_from = prep["sessions"][(2 * len(prep["sessions"])) // 3]
            pool_all = [e for o in others for e in eps_of[o]] or None
            pool_train = [e for o in others for e in eps_of[o] if e["day"] < test_from] or None
        try:
            row = fit_stock(name, prep, pool_train, pool_all, days, today)
        except Exception as exc:  # noqa: BLE001
            log.exception("own exit: %s could not be fitted", name)
            row = fit_stock(name, None)
            row["why"] = f"Could not be worked out ({str(exc)[:120]})."
        if name in failed:
            row["error"] = failed[name]
            row["why"] = f"Could not be read: {failed[name]}"
        rows.append(row)
    order = {"USE": 0, "KEEP_COMMON": 1, "FEW": 2}
    rows.sort(key=lambda r: (order[r["verdict"]], r["symbol"]))
    return rows


_LEARNER: OwnExitLearner | None = None


def learner() -> OwnExitLearner:
    global _LEARNER
    if _LEARNER is None:
        _LEARNER = OwnExitLearner()
    return _LEARNER
