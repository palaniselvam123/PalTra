"""One-way entry test (read-only research; the Scalp page's "Entry time" tab): when should I enter a one-way day?

The owner's question: judged only on what is known at the entry, does an entry at 10:00, or after 5 / 10 candles, on the
price, the moving averages or Heikin Ashi candles, catch the stocks that go one way all day, and what does it earn?

Past days on the cached 1-minute candles (the Strategy lab's day files). At each **entry point** every rule reads only
candles that had closed by then, and the trade enters at the next minute's open:

* time rules, point = minutes of the day (typed as 10:00, or as N candles after 09:15): `MOVE` (the side of the move so
  far, no rule: the baseline), `WAY` (moved `way_move` % one way so far, at most `back` % of it given back), `MA2` / `MA3`
  (close beyond fast beyond slow (beyond third) SMA), `HA` (the last `ha_count` Heikin Ashi candles of one colour), `ALL`
  (WAY, MA3 and HA the same way);
* after rules, point = N candles after the turn, while it still holds: `CROSS` (SMA fast / slow), `FLIP` (Heikin Ashi colour).

Each trade runs to a stop (`stop_pct`, optionally trailing the best price before that minute; filled at the open when the
minute opened beyond it) or the square-off. A day "went one way" when it moved `day_move` % from its first price to its
last with at most `back` % of that given back.

A day's trades are the `top_n` strongest at that entry (time rules: biggest move so far) or its first `top_n` (after
rules: which later cross is the strongest is not known yet). `evaluate` turns the kept trades into money (₹ or shares a
trade, charges, slippage) per rule and entry point, and picks the best on the first half of the days to show what it did
on the second half, which it had not seen.

The candles are crunched in one separate low-priority process (`_job`), so the bots and pages never wait. No order path.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import glob
import gzip
import json
import logging
import math
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from charges import BROKERAGE_CAP, BROKERAGE_MIN, BROKERAGE_PCT, EXCHANGE_PCT

log = logging.getLogger("sma.onewayentry")

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OPEN, CLOSE = 555, 930                    # minutes of the day
TIME_RULES = ("MOVE", "WAY", "MA2", "MA3", "HA", "ALL")
AFTER_RULES = ("CROSS", "FLIP")
RULES = TIME_RULES + AFTER_RULES
SIZES = (1, 3, 5, 10, 15, 30)
KEEP = 15                                 # trades kept per rule, entry point, day and side (the most `top_n` can be)
MAX_POINTS = 24
MAX_STOCKS = 250
MAX_RANGE_DAYS = 120                      # calendar days
DAY_BARS = 300                            # a day with fewer minutes of candles is not read
MIN_SPLIT_DAYS = 10                       # fewer days than this: no seen / unseen check
PROCESS_MB = 300
DEFAULT_POINTS = "3, 6, 9, 12, 15, 18, 21, 27, 33, 39, 45"
DEFAULT_AFTER = "0, 1, 2, 3, 5, 10, 15, 20"
_FIELDS = [("rule", "i1"), ("point", "i2"), ("at", "i2"), ("day", "i2"), ("sym", "i2"), ("side", "i1"), ("move", "f4"),
           ("entry", "f8"), ("exit", "f8"), ("out", "i2"), ("stopped", "?"), ("oneway", "?"), ("rank", "f8")]
DTYPE = np.dtype(_FIELDS)


def hhmm(minute: int) -> str:
    return f"{int(minute) // 60:02d}:{int(minute) % 60:02d}"


@dataclass(frozen=True)
class Spec:
    minutes: int = 5
    points: tuple[int, ...] = ()
    after: tuple[int, ...] = ()
    fast: int = 9
    slow: int = 21
    third: int = 50
    way_move: float = 1.0
    back: float = 33.0
    day_move: float = 1.5
    ha_count: int = 3
    stop_pct: float = 1.0
    trail: bool = False
    square_off: int = 915


def parse_points(text: str, minutes: int, square_off: int) -> tuple[int, ...]:
    """"10:00, 5, 10" -> minutes of the day: HH:MM as typed, a plain number = that many candles after 09:15."""
    out = set()
    for part in str(text or "").replace(";", ",").replace(" ", ",").split(","):
        if not part:
            continue
        try:
            if ":" in part:
                h, m = part.split(":")
                at = int(h) * 60 + int(m)
            else:
                at = OPEN + int(part) * minutes
        except ValueError:
            raise ValueError(f"'{part}' is not a time (10:00) or a number of candles (5).") from None
        if not OPEN < at <= square_off - 5:
            raise ValueError(f"Entry {part} is {hhmm(at) if at < 1440 else 'too late'}: it must be after 09:15 and at least 5 minutes "
                             f"before the {hhmm(square_off)} square-off.")
        out.add(at)
    if not out:
        raise ValueError("Type at least one entry time or number of candles.")
    if len(out) > MAX_POINTS:
        raise ValueError(f"At most {MAX_POINTS} entry points.")
    return tuple(sorted(out))


def parse_after(text: str) -> tuple[int, ...]:
    try:
        out = sorted({int(p) for p in str(text or "").replace(" ", ",").split(",") if p})
    except ValueError:
        raise ValueError("Candles after the turn are whole numbers, like 0, 5, 10.") from None
    if any(n < 0 or n > 100 for n in out) or len(out) > MAX_POINTS:
        raise ValueError(f"Candles after the turn go from 0 to 100, at most {MAX_POINTS} of them.")
    return tuple(out)


def check(spec: Spec) -> Spec:
    if spec.minutes not in SIZES:
        raise ValueError(f"The candle size must be one of {', '.join(map(str, SIZES))} minutes.")
    if not 1 <= spec.fast < spec.slow < spec.third <= 200:
        raise ValueError("The moving averages must go from the shortest to the longest, like 9, 21, 50 (at most 200).")
    if not OPEN + 30 <= spec.square_off <= CLOSE:
        raise ValueError("The square-off must be between 09:45 and 15:30.")
    return replace(spec, ha_count=max(1, min(6, spec.ha_count)))


# ---- one stock (the separate process) ----------------------------------------------------------------------------


def sma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def way(path: np.ndarray) -> tuple[float, float]:
    """(signed move % from the first price to the last, biggest move back as a % of that move)."""
    first, last = path[0], path[-1]
    if first <= 0 or first == last:
        return 0.0, 1e9
    q = path if last > first else -path
    back = float((np.maximum.accumulate(q) - q).max())
    return float((last - first) / first * 100), back / abs(last - first) * 100


def ha_colours(o, h, l, c) -> np.ndarray:  # noqa: E741
    """+1 green / -1 red / 0 doji of each Heikin Ashi candle (heikin_ashi.candles' arithmetic)."""
    close = (o + h + l + c) / 4
    opened = np.empty_like(close)
    prev = (o[0] + c[0]) / 2
    for i in range(len(close)):
        opened[i] = prev
        prev = (prev + close[i]) / 2
    return np.sign(close - opened).astype(int)


def follow(day: tuple, e: int, side: int, spec: Spec) -> tuple[float, int, bool]:
    """(exit price, minute, stopped) of a trade entered at the open of candle `e`, held to its stop or the square-off."""
    m, o, h, l, c = day  # noqa: E741
    x = int(np.searchsorted(m, spec.square_off))
    entry = o[e]
    if spec.stop_pct > 0:
        cut = spec.stop_pct / 100
        if side > 0:
            best = np.maximum.accumulate(np.r_[entry, h[e:x]])[:-1] if spec.trail else np.full(x - e, entry)
            stop = best * (1 - cut)
            hit = l[e:x] <= stop
        else:
            best = np.minimum.accumulate(np.r_[entry, l[e:x]])[:-1] if spec.trail else np.full(x - e, entry)
            stop = best * (1 + cut)
            hit = h[e:x] >= stop
        if hit.any():
            i = int(hit.argmax())
            opened = o[e + i]
            price = min(stop[i], opened) if side > 0 else max(stop[i], opened)
            return float(price), int(m[e + i]), True
    return float(c[x - 1]), int(m[x - 1]) + 1, False


def analyze(days: list[tuple], spec: Spec) -> np.ndarray:
    """Every rule's entries of one stock. `days` = (day index or -1 for warm-up, minutes, o, h, l, c), oldest first."""
    tf = spec.minutes
    O, H, L, C, D, B = [], [], [], [], [], []  # noqa: E741
    for d, (_, m, o, h, l, c) in enumerate(days):  # noqa: E741
        b = (m - OPEN) // tf
        st = np.r_[0, np.flatnonzero(np.diff(b)) + 1]
        O.append(o[st]); H.append(np.maximum.reduceat(h, st)); L.append(np.minimum.reduceat(l, st))  # noqa: E702
        C.append(c[np.r_[st[1:], len(m)] - 1]); D.append(np.full(len(st), d)); B.append(b[st])  # noqa: E702
    if not days:
        return np.empty(0, DTYPE)
    O, H, L, C, D, B = map(np.concatenate, (O, H, L, C, D, B))  # noqa: E741
    fast, slow, third = sma(C, spec.fast), sma(C, spec.slow), sma(C, spec.third)
    colour = ha_colours(O, H, L, C)
    with np.errstate(invalid="ignore"):
        ma2 = np.where((C > fast) & (fast > slow), 1, np.where((C < fast) & (fast < slow), -1, 0))
        ma3 = np.where((ma2 > 0) & (slow > third), 1, np.where((ma2 < 0) & (slow < third), -1, 0))
        cross = np.nan_to_num(np.sign(fast - slow)).astype(int)
    out: list[tuple] = []
    for d, (index, m, o, h, l, c) in enumerate(days):  # noqa: E741
        if index < 0:
            continue
        bars = (m, o, h, l, c)
        end = int(np.searchsorted(m, spec.square_off))
        move, back = way(np.r_[o[0], c])
        whole = (1 if move > 0 else -1) if abs(move) >= spec.day_move and back <= spec.back else 0
        lo, hi = int(np.searchsorted(D, d)), int(np.searchsorted(D, d + 1))
        done: dict[tuple[int, int], tuple] = {}

        def add(rule: str, point: int, at: int, side: int, strength: float, rank: float) -> None:
            e = int(np.searchsorted(m, at))
            if e >= end or m[e] - at > 2:   # no candle right after the entry point: nothing to buy at
                return
            if (e, side) not in done:
                done[(e, side)] = follow(bars, e, side, spec)
            price, minute, stopped = done[(e, side)]
            out.append((RULES.index(rule), point, at, index, 0, side, strength, o[e], price, minute, stopped,
                        whole == side, rank))

        for at in spec.points:
            seen = int(np.searchsorted(m, at))        # 1-minute candles that began before `at`: all closed
            if not seen:
                continue
            so_far, gave = way(np.r_[o[0], c[:seen]])
            size = abs(so_far)
            side = int(np.sign(so_far))
            calls = {"MOVE": side}
            calls["WAY"] = side if size >= spec.way_move and gave <= spec.back else 0
            i = lo + int(np.searchsorted(B[lo:hi], (at - OPEN) // tf)) - 1   # the last candle closed by `at`
            if i >= lo:
                calls["MA2"], calls["MA3"] = int(ma2[i]), int(ma3[i])
                run = colour[max(0, i - spec.ha_count + 1): i + 1]
                calls["HA"] = int(colour[i]) if len(run) == spec.ha_count and (run == colour[i]).all() else 0
                if calls["WAY"] and calls["WAY"] == calls["MA3"] == calls["HA"]:
                    calls["ALL"] = side
            for rule, s in calls.items():
                if s:
                    add(rule, at, at, s, size, -size)
        if spec.after:
            for rule, line in (("CROSS", cross), ("FLIP", colour)):
                for i in range(max(lo, 1), hi):
                    s = int(line[i])
                    if not s or line[i - 1] != -s:
                        continue
                    for n in spec.after:
                        k = i + n
                        if k >= hi or (line[i: k + 1] != s).any():
                            break
                        at = OPEN + (int(B[k]) + 1) * tf
                        if at > spec.square_off - 5:
                            break
                        size = abs(way(np.r_[o[0], c[:int(np.searchsorted(m, at))]])[0])
                        add(rule, n, at, s, size, at * 1000 - min(size, 900))
    return np.array(out, DTYPE)


def read_days(folder: str, first: str, last: str, wanted: dict[str, int]) -> list[tuple]:
    """A stock's cached sessions from `first` to `last`; days not in `wanted` only warm the averages up (-1)."""
    out = []
    for file in sorted(glob.glob(os.path.join(glob.escape(folder), "*.json.gz"))):
        name = os.path.basename(file)[:10]
        if not first <= name <= last:
            continue
        try:
            with gzip.open(file, "rt") as fh:
                raw = json.load(fh)
        except (OSError, ValueError, EOFError):
            continue
        ts = np.array(raw.get("ts") or [], dtype="int64")
        if len(ts) < DAY_BARS:
            continue
        m = ((ts + 19800) // 60) % 1440
        keep = (m >= OPEN) & (m < CLOSE)
        o, h, l, c = (np.array(raw[k], float)[keep] for k in ("open", "high", "low", "close"))  # noqa: E741
        m = m[keep]
        if len(m) < DAY_BARS or m[0] > OPEN + 5 or (np.diff(m) <= 0).any() or len(np.unique(c)) < 5 or (o <= 0).any():
            continue
        out.append((wanted.get(name, -1), m, o, h, l, c))
    return out


def _init() -> None:
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass


def _job(folder: str, first: str, last: str, wanted: dict[str, int], spec: Spec) -> tuple[np.ndarray, int]:
    days = read_days(folder, first, last, wanted)
    return cut(analyze(days, spec)), sum(1 for d in days if d[0] >= 0)


# ---- the kept trades -----------------------------------------------------------------------------------------------


def cut(rows: np.ndarray, keep: int = KEEP, by_side: bool = True) -> np.ndarray:
    """The first `keep` rows by rank of each rule, entry point and day (and side)."""
    if not len(rows):
        return rows
    side = rows["side"] if by_side else np.zeros(len(rows), "i1")
    order = np.lexsort((rows["sym"], rows["rank"], side, rows["day"], rows["point"], rows["rule"]))
    rows, side = rows[order], side[order]
    new = np.r_[True, (np.diff(rows["rule"]) != 0) | (np.diff(rows["point"]) != 0) | (np.diff(rows["day"]) != 0) | (np.diff(side) != 0)]
    start = np.flatnonzero(new)
    place = np.arange(len(rows)) - np.repeat(start, np.diff(np.r_[start, len(rows)]))
    return rows[place < keep]


def money(rows: np.ndarray, unit: str = "RS", amount: float = 100000, slip: float = 0.05) -> tuple[np.ndarray, np.ndarray]:
    """(quantity, ₹ after slippage and Groww's charges) of each trade; the same rates as charges.calculate_charges."""
    entry, side = rows["entry"], rows["side"].astype(float)
    qty = np.maximum(1, np.floor(amount / entry)) if unit == "RS" else np.full(len(rows), max(1.0, float(int(amount))))
    paid = entry * (1 + slip / 100 * side)
    got = rows["exit"] * (1 - slip / 100 * side)
    buy, sell = np.where(side > 0, paid, got) * qty, np.where(side > 0, got, paid) * qty
    leg = lambda t: np.maximum(BROKERAGE_MIN, np.minimum(BROKERAGE_CAP, BROKERAGE_PCT * t))  # noqa: E731
    brokerage, turnover = leg(buy) + leg(sell), buy + sell
    fees = EXCHANGE_PCT * turnover + 0.000001 * turnover
    return qty, sell - buy - (brokerage + 0.00025 * sell + fees + 0.00003 * buy + 0.18 * (brokerage + fees))


def _r(v, n: int = 2):
    return None if v is None or not math.isfinite(v) else round(float(v), n)


def _cell(rows: np.ndarray, net: np.ndarray, n_days: int, split: int) -> dict:
    by_day = np.bincount(rows["day"], net, minlength=n_days)
    traded = np.unique(rows["day"])
    daily = by_day[traded]
    early = rows["day"] < split
    spread = daily.std(ddof=1) if len(daily) > 1 else 0.0
    return {
        "trades": len(rows), "days": len(traded), "one_way_pct": _r(rows["oneway"].mean() * 100, 1),
        "win_pct": _r((net > 0).mean() * 100, 1), "avg": _r(net.mean()), "total": _r(net.sum()),
        "first_avg": _r(net[early].mean()) if early.any() else None, "later_avg": _r(net[~early].mean()) if (~early).any() else None,
        "first_days": int((traded < split).sum()), "later_days": int((traded >= split).sum()),
        "green_pct": _r((daily > 0).mean() * 100, 1), "worst_day": _r(daily.min()), "best_day": _r(daily.max()),
        "best3": _r(np.sort(daily)[-3:].sum()), "t": _r(daily.mean() / spread * math.sqrt(len(daily))) if spread > 0 else None,
    }


def evaluate(rows: np.ndarray, days: list[str], symbols: list[str], *, top_n: int = 5, side: str = "BOTH", unit: str = "RS",
             amount: float = 100000, slip: float = 0.05, rule: str | None = None, point: int | None = None) -> dict:
    """Per rule and entry point: how often the day went one way, wins and ₹; what the best of the first half of the
    days did on the second half; and one cell's days and trades (`rule` / `point`, else that best one)."""
    if side in ("UP", "DOWN"):
        rows = rows[rows["side"] == (1 if side == "UP" else -1)]
    rows = cut(rows, max(1, min(KEEP, int(top_n))), by_side=False)
    qty, net = money(rows, unit, amount, slip)
    split = len(days) // 2
    cells = []
    for r, name in enumerate(RULES):
        mine = rows["rule"] == r
        for p in np.unique(rows["point"][mine]):
            at = mine & (rows["point"] == p)
            cells.append({"rule": name, "point": int(p), "label": hhmm(p) if name in TIME_RULES else str(int(p)),
                          **_cell(rows[at], net[at], len(days), split)})
    best = _best(cells, len(days))
    found = next((c for c in cells if c["rule"] == rule and c["point"] == point), None) or best or (cells[0] if cells else None)
    detail = None
    if found:
        at = (rows["rule"] == RULES.index(found["rule"])) & (rows["point"] == found["point"])
        mine, won, count = rows[at], net[at], qty[at]
        daily = np.bincount(mine["day"], won, minlength=len(days))
        number = np.bincount(mine["day"], minlength=len(days))
        right = np.bincount(mine["day"], mine["oneway"], minlength=len(days))
        run = np.cumsum(daily)
        detail = {
            "rule": found["rule"], "point": found["point"],
            "days": [{"day": d, "trades": int(number[i]), "one_way": int(right[i]), "net": _r(daily[i]), "total": _r(run[i]),
                      "unseen": i >= split} for i, d in enumerate(days)],
            "trades": [{"day": days[t["day"]], "symbol": symbols[t["sym"]], "side": "BUY" if t["side"] > 0 else "SELL",
                        "at": hhmm(t["at"]), "out": hhmm(t["out"]), "entry": _r(t["entry"]), "exit": _r(t["exit"]),
                        "move": _r(t["move"]), "stopped": bool(t["stopped"]), "one_way": bool(t["oneway"]),
                        "qty": int(q), "net": _r(w)} for t, w, q in zip(mine, won, count)],
        }
    return {"names": NAMES, "cells": cells, "best": best, "detail": detail, "split_day": days[split] if len(days) >= MIN_SPLIT_DAYS else None,
            **_answer(cells, best, days, split)}


def _best(cells: list[dict], n_days: int) -> dict | None:
    """The most ₹ a trade on the first half of the days, of the cells that traded on at least half of those days."""
    if n_days < MIN_SPLIT_DAYS:
        return None
    ok = [c for c in cells if c["first_avg"] is not None and c["later_avg"] is not None and c["first_days"] * 2 >= n_days // 2]
    return max(ok, key=lambda c: c["first_avg"], default=None)


NAMES = {"MOVE": "Any move (no rule)", "WAY": "Price one way so far", "MA2": "Two moving averages", "MA3": "Three moving averages",
         "HA": "Heikin Ashi colour", "ALL": "Price, averages and Heikin Ashi agree", "CROSS": "After a moving average cross",
         "FLIP": "After a Heikin Ashi colour change"}


def _named(c: dict) -> str:
    when = f"entering at {c['label']}" if c["rule"] in TIME_RULES else f"entering {c['label']} candles later"
    return f"{NAMES[c['rule']]}, {when}"


def _rs(v: float) -> str:
    return f"{'-' if v < 0 else ''}₹{abs(v):,.0f}"


def _answer(cells: list[dict], best: dict | None, days: list[str], split: int) -> dict:
    if not cells:
        return {"verdict": "NONE", "answer": ["No stock passed any rule on these days."]}
    lines = []
    if best is None:
        lines.append(f"Only {len(days)} days: too few to keep some unseen. Read at least {MIN_SPLIT_DAYS}, better 40 or more.")
        return {"verdict": "FEW", "answer": lines}
    later = len(days) - split
    lines.append(f"Best on the first {split} days: {_named(best)}, {_rs(best['first_avg'])} a trade. On the next {later} days, "
                 f"which it had not seen, it made {_rs(best['later_avg'])} a trade.")
    both = [c for c in cells if c["first_avg"] is not None and c["later_avg"] is not None]
    good = [c for c in both if c["first_avg"] > 0]
    lines.append(f"{len(good)} of {len(both)} set-ups made money on the first days; {sum(1 for c in good if c['later_avg'] > 0)} of those "
                 "still made money on the unseen days.")
    ways = [c for c in cells if c["rule"] == "WAY" and c["days"] * 2 >= len(days)]
    if len(ways) > 1:
        sure, rich = max(ways, key=lambda c: c["one_way_pct"]), max(ways, key=lambda c: c["avg"])
        lines.append(f"Price one way so far: entering at {sure['label']} was right most often (the day finished one way "
                     f"{sure['one_way_pct']:.0f}% of the time, {_rs(sure['avg'])} a trade); entering at {rich['label']} earned the most "
                     f"({rich['one_way_pct']:.0f}%, {_rs(rich['avg'])} a trade).")
    rest = best["total"] - best["best3"]
    lines.append(f"Without its 3 best days, that best set-up's total goes from {_rs(best['total'])} to {_rs(rest)}.")
    if best["later_avg"] <= 0:
        verdict = "NO"
    elif rest > 0 and (best["t"] or 0) >= 2 and best["later_days"] >= 15:
        verdict = "PROMISING"
    else:
        verdict = "WEAK"
    return {"verdict": verdict, "answer": lines}


# ---- the test (main process) ---------------------------------------------------------------------------------------


def report_path() -> Path:
    explicit = os.environ.get("ONE_WAY_ENTRY_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("one_way_entry.npz")
    return Path("one_way_entry.npz")


def warm_days(spec: Spec) -> int:
    """Calendar days before the first one, so the longest average is formed at its open."""
    sessions = math.ceil(spec.third * spec.minutes / (CLOSE - OPEN)) + 2
    return sessions * 7 // 5 + 5


class EntryTest:
    """One test at a time; the last finished one is kept in memory and on disk."""

    def __init__(self) -> None:
        self.status, self.note = "IDLE", None
        self.done = self.total = 0
        self.errors: list[dict] = []
        self.params: dict = {}
        self.finished_at: str | None = None
        self.rows, self.days, self.symbols = np.empty(0, DTYPE), [], []
        self.result_params: dict = {}
        self._pool: ProcessPoolExecutor | None = None
        self._task: asyncio.Task | None = None
        self._stop = False
        self._load()

    def _load(self) -> None:
        try:
            with np.load(report_path(), allow_pickle=False) as raw:
                meta = json.loads(str(raw["meta"]))
                rows = raw["rows"]
        except (OSError, ValueError, KeyError, EOFError):
            return
        if rows.dtype == DTYPE:
            self.rows, self.days, self.symbols = rows, meta["days"], meta["symbols"]
            self.result_params = self.params = meta["params"]
            self.finished_at, self.status = meta["finished_at"], "DONE"

    def _save(self) -> None:
        path = report_path()
        tmp = path.with_name(path.name + ".tmp.npz")
        try:
            np.savez_compressed(tmp, rows=self.rows, meta=json.dumps(
                {"days": self.days, "symbols": self.symbols, "params": self.result_params, "finished_at": self.finished_at}))
            os.replace(tmp, path)
        except OSError as exc:
            log.warning("could not save the entry test: %s", exc)

    @property
    def running(self) -> bool:
        return self.status == "RUNNING"

    def view(self) -> dict:
        return {"status": self.status, "note": self.note, "done": self.done, "total": self.total, "errors": self.errors[-20:],
                "failed": len(self.errors), "params": self.params, "finished_at": self.finished_at,
                "result": {"params": self.result_params, "days": len(self.days), "stocks": len(self.symbols),
                           "first_day": self.days[0], "last_day": self.days[-1]} if self.days else None}

    def start(self, symbols: list[str], fetch, first: dt.date, last: dt.date, spec: Spec, wait=None) -> dict:
        if self.running:
            raise RuntimeError("An entry test is already running.")
        names = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))[:MAX_STOCKS]
        if not names:
            raise ValueError("Pick at least one stock.")
        yesterday = dt.datetime.now(IST).date() - dt.timedelta(days=1)
        last = min(last, yesterday)
        if first > last:
            raise ValueError("Pick finished days: the first day must be before today and not after the last one.")
        if (last - first).days >= MAX_RANGE_DAYS:
            raise ValueError(f"At most {MAX_RANGE_DAYS} calendar days at a time.")
        self.status, self.note, self.done, self.total = "RUNNING", None, 0, len(names)
        self.errors, self._stop = [], False
        self.params = {"stocks": len(names), "from": first.isoformat(), "to": last.isoformat(), "minutes": spec.minutes,
                       "points": [hhmm(p) for p in spec.points], "after": list(spec.after), "fast": spec.fast, "slow": spec.slow,
                       "third": spec.third, "way_move": spec.way_move, "back": spec.back, "day_move": spec.day_move,
                       "ha_count": spec.ha_count, "stop_pct": spec.stop_pct, "trail": spec.trail, "square_off": hhmm(spec.square_off)}
        self._task = asyncio.create_task(self._run(names, fetch, first, last, spec, wait))
        return self.view()

    def stop(self) -> dict:
        self._stop = True
        return self.view()

    async def _crunch(self, *args):
        import lab_worker

        if not lab_worker.enabled():
            return await asyncio.to_thread(_job, *args)
        if self._pool is None:
            self._pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"), initializer=_init)
        return await asyncio.get_running_loop().run_in_executor(self._pool, _job, *args)

    async def _run(self, names, fetch, first: dt.date, last: dt.date, spec: Spec, wait) -> None:
        import memory_guard
        import strategy_lab

        warm = first - dt.timedelta(days=warm_days(spec))
        every = [warm + dt.timedelta(days=i) for i in range((last - warm).days + 1)]
        week = [d for d in every if d.weekday() < 5]
        wanted = {d.isoformat(): i for i, d in enumerate(d for d in week if d >= first)}
        parts, read, kept = [], np.zeros(max(1, len(wanted)), int), []
        try:
            await memory_guard.wait_for_room(PROCESS_MB, "this entry test", 120.0)
            for name in names:
                if self._stop:
                    break
                try:
                    missing = await asyncio.to_thread(lambda n=name: [d for d in week if not strategy_lab._cache_file(n, d).is_file()])
                    if missing:
                        if wait is not None:
                            await wait()
                        await strategy_lab.load_tape(name, missing[0], missing[-1], fetch)
                    folder = str(strategy_lab._cache_file(name, last).parent)
                    rows, count = await self._crunch(folder, warm.isoformat(), last.isoformat(), wanted, spec)
                    if count:
                        rows["sym"] = len(kept)
                        kept.append(name)
                        parts.append(rows)
                        read[np.unique(rows["day"])] += 1
                    else:
                        self.errors.append({"symbol": name, "error": "no candles on these days"})
                except BrokenProcessPool:
                    raise
                except Exception as exc:  # noqa: BLE001 - one stock never stops the test
                    self.errors.append({"symbol": name, "error": str(exc)[:200]})
                self.done += 1
            if not parts or not read.any():
                raise ValueError(self.errors[0]["error"] if self.errors else "Stopped before any stock was read.")
            # Holidays have no trades at all: drop them, so "days" counts trading days only.
            days = sorted(wanted, key=wanted.get)
            place = np.cumsum(read > 0) - 1
            rows = await asyncio.to_thread(lambda: cut(np.concatenate(parts)))
            rows["day"] = place[rows["day"]]
            self.rows, self.symbols, self.days = rows, kept, [d for i, d in enumerate(days) if read[i]]
            self.finished_at = dt.datetime.now(IST).isoformat(timespec="seconds")
            self.params["stopped"] = self._stop
            self.result_params = dict(self.params)
            await asyncio.to_thread(self._save)
            self.status = "DONE"
            if self._stop:
                self.note = f"Stopped early: the result covers the first {len(kept)} stocks."
        except asyncio.CancelledError:
            self.status, self.note = "FAILED", "The app restarted before the test finished. Run it again."
            raise
        except BrokenProcessPool:
            self.status, self.note = "FAILED", "The test's process stopped before it finished. Run it again."
        except Exception as exc:  # noqa: BLE001
            log.warning("entry test failed: %s", exc)
            self.status, self.note = "FAILED", str(exc)[:300]
        finally:
            pool, self._pool = self._pool, None
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)

    def evaluate(self, **choice) -> dict:
        if not self.days:
            raise ValueError("Run the test first.")
        return evaluate(self.rows, self.days, self.symbols, **choice)


_TEST: EntryTest | None = None


def test() -> EntryTest:
    global _TEST
    if _TEST is None:
        _TEST = EntryTest()
    return _TEST
