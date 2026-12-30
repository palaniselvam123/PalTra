"""Tool score: which picking tool finds the stocks that go one way all day? (read-only research, no order path, nothing
armed; the Scalp page's "Tool score" tab, `frontend/src/components/Scalp/ToolScore.tsx`; nothing in the strategy reads it).

The owner's question: Trend quality, Most active, news, One-sided and the others all hand out stocks. On past days, how
many of each tool's stocks really went one way for the whole day, how many candles were left, and what did it earn?

* **What happened** (`day_truth`): each stock's day on its cached 1-minute candles (`strategy_lab.load_tape`) in candles
  of `minutes`: the move from the 09:15 open to the close and the biggest move back on the way (`one_way.read`, the
  One-sided tab's own arithmetic). One way = moved `min_move` % with at most `max_back` % of it given back.
* **What each tool said** (`scan_picks`, `news_picks_of`, `armed_picks`): a stock's *first* pick of the day by each tool
  with its side, from what was saved that day. A scan's stock counts from the minute after the scan **finished** (nobody
  saw it before), news from the minute it could be traded (`news_picks.trade_minute`), an armed stock from its arm minute.
* **What followed** (`outcome`): entered at the open of that minute the pick's way, held to `square_off`; the best and
  worst on the way, how many candles were left, how many of them went its way, and what a stop would have made of it.
* **Is that good?** A stock picked at 14:00 has most of its day behind it, so late picks look right by themselves.
  `bench` reads every stock of the list each half hour, "the way it has moved so far": a tool is compared with that at
  the same times (`fair_pct`). Only the points above it are the tool's own.

`evaluate` turns the kept picks into the page's tables for any one-way rule, latest pick time, picks a day, money a trade
and stop, without reading the days again. Only stocks of the picked lists count, for every tool and for the comparison.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import json
import logging
import os
from pathlib import Path

import numpy as np
import pandas as pd

import one_way
from charges import calculate_charges

log = logging.getLogger("sma.toolscore")

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OPEN, CLOSE, SQUARE_OFF = 555, 930, 915      # minutes of the day
FIRST_PICK, LAST_PICK = 560, 900             # a pick is counted from 09:20 to 15:00
SIZES = (1, 3, 5, 10, 15)
STOPS = (0.5, 1.0, 1.5, 2.0, 3.0)
MAX_STOCKS, MAX_DAYS = 250, 30
DAY_BARS = 300                               # a day with fewer minutes of candles is not judged
STRONG_CHECKS, PRESSURE_PCT, BUSY_TOP = 6, 70.0, 20
NEWS_TAGS = ("HIGH_POSITIVE", "HIGH_NEGATIVE", "MEDIUM_POSITIVE", "MEDIUM_NEGATIVE")
BENCH = tuple(range(570, LAST_PICK + 1, 30))
MIN_PICKS, MIN_DAYS = 30, 5                  # fewer: "not enough yet"
MAX_ROWS = 1500                              # picks listed at once; the filters are applied before the cut

#: id, name, what it picks (shown on the page), the kind of saved data it needs.
TOOLS = (
    ("trend", "Trend quality: strong trend", f"Strong up or down with at least {STRONG_CHECKS} of the 7 checks passed.", "chop"),
    ("trend7", "Trend quality: 7 of 7", "Strong up or down with all 7 checks passed.", "chop"),
    ("fresh", "Trend quality: fresh trend", "A trend that had only just started.", "chop"),
    ("stack", "Trend quality: three averages", "The three averages in order with both gaps widening (only scans run with a third average).", "chop"),
    ("pressure", "Most active: one side in control", f"Buyers (or sellers) held {PRESSURE_PCT:.0f}% or more of the waiting orders.", "active"),
    ("busy", "Most active: busiest", f"The {BUSY_TOP} with the most volume against usual, the way the card leaned (long or short).", "active"),
    ("oneway", "One-sided: price one way so far", "The One-sided tab's list: up or down 1.5% or more, with at most a third given back.", "active"),
    ("cross", "Cross scan: just crossed", "The two averages had just crossed.", "cross"),
    ("news", "News", "Good or bad company news (high or medium impact) filed with NSE.", "news"),
    ("armed", "Armed on a bot", "Stocks put on any bot's list that day. The list has no side, so the way it had moved so far is used.", "armed"),
)
NAMES = {t[0]: t[1] for t in TOOLS}


def hhmm(minute: int) -> str:
    return f"{int(minute) // 60:02d}:{int(minute) % 60:02d}"


def _minute(text) -> int | None:
    try:
        at = dt.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    if at.tzinfo is not None:
        at = at.astimezone(IST)
    return at.hour * 60 + at.minute


# ---- what each tool said ----------------------------------------------------------------------------------------------
class Picks:
    """The first pick of each stock by each tool on one day."""

    def __init__(self, symbols: set[str]) -> None:
        self.symbols = symbols
        self.rows: dict[tuple[str, str], dict] = {}
        self.outside: set[str] = set()

    def add(self, tool: str, symbol: str, side: str | None, at: int, why: str, source: str | None = None) -> None:
        if at > LAST_PICK:
            return
        if symbol not in self.symbols:
            self.outside.add(symbol)
            return
        at = max(at, FIRST_PICK)
        old = self.rows.get((tool, symbol))
        if old is None or at < old["at"]:
            self.rows[(tool, symbol)] = {"tool": tool, "symbol": symbol, "side": side, "at": at, "why": why, "source": source}


def _shown_at(meta: dict) -> int | None:
    """The first minute a scan's result could be used: the one after it finished (its start when that was not saved)."""
    if meta["day"] != str(meta.get("finished_at") or meta.get("as_of") or "")[:10]:
        return None
    at = _minute(meta.get("finished_at") or meta.get("as_of"))
    return at + 1 if at is not None and OPEN <= at < CLOSE else None


def scan_picks(day: str, picks: Picks, history) -> dict[str, int]:
    """Every saved scan of the day, oldest first. Returns how many scans of each kind were read."""
    counts = {"chop": 0, "active": 0, "cross": 0}
    for meta in sorted(history.runs(day, "chop"), key=lambda m: m.get("finished_at") or m.get("as_of") or ""):
        at = _shown_at(meta)
        run = history.get(meta["id"]) if at else None
        if run is None:
            continue
        counts["chop"] += 1
        for r in run["rows"]:
            s = r.get("symbol")
            side = {"STRONG_BULLISH": "UP", "STRONG_BEARISH": "DOWN"}.get(r.get("trend") or "")
            passed = sum(1 for v in (r.get("trend_checks") or {}).values() if v is True)
            if side and passed >= STRONG_CHECKS:
                picks.add("trend", s, side, at, f"{passed} of 7 checks")
                if passed >= 7:
                    picks.add("trend7", s, side, at, "7 of 7 checks")
            fresh = {"BULLISH": "UP", "BEARISH": "DOWN"}.get(r.get("fresh") or "")
            if fresh:
                picks.add("fresh", s, fresh, at, "fresh trend")
            stack = {"BULLISH": "UP", "BEARISH": "DOWN"}.get(r.get("stack3") or "")
            if stack and (r.get("widen_candles") or 0) > 0:
                picks.add("stack", s, stack, at, f"gaps {r.get('gap_fast_slow_pct')}% and {r.get('gap_slow_third_pct')}%")
    for meta in sorted(history.runs(day, "cross"), key=lambda m: m.get("finished_at") or m.get("as_of") or ""):
        at = _shown_at(meta)
        run = history.get(meta["id"]) if at else None
        if run is None:
            continue
        counts["cross"] += 1
        for r in run["rows"]:
            if r.get("state") == "CROSSED":
                picks.add("cross", r.get("symbol"), "UP" if r.get("side") == "BULLISH" else "DOWN", at, "averages crossed")
    seen: dict[str, tuple[list[int], list[float]]] = {}
    for meta in one_way.thin(history.runs(day, "active")):
        at = _shown_at(meta)
        run = history.get(meta["id"]) if at else None
        if run is None:
            continue
        counts["active"] += 1
        rows = [r for r in run["rows"] if r.get("symbol") in picks.symbols]
        for r in rows:
            share = history.usable_share(r.get("buy_share"))
            if share is not None:
                buyers = share * 100
                if buyers >= PRESSURE_PCT:
                    picks.add("pressure", r["symbol"], "UP", at, f"buyers {buyers:.0f}%")
                elif buyers <= 100 - PRESSURE_PCT:
                    picks.add("pressure", r["symbol"], "DOWN", at, f"sellers {100 - buyers:.0f}%")
        for r in sorted((r for r in rows if r.get("rvol")), key=lambda r: -r["rvol"])[:BUSY_TOP]:
            if r.get("bias") in ("LONG", "SHORT"):
                picks.add("busy", r["symbol"], "UP" if r["bias"] == "LONG" else "DOWN", at, f"volume {r['rvol']:.1f}x usual")
        for r in rows:
            price, when = r.get("ltp"), _minute(r.get("read_at") or meta.get("as_of"))
            if not price or price <= 0 or when is None:
                continue
            t, p = seen.setdefault(r["symbol"], ([], []))
            if t and when <= t[-1]:
                continue
            t.append(when)
            p.append(float(price))
            if ("oneway", r["symbol"]) in picks.rows or len(p) < one_way.MIN_READS or t[0] > one_way.START_BY \
                    or t[-1] - t[0] < one_way.LIVE_FROM_MIN:
                continue
            got = one_way.read(t, p)
            if one_way._passes(got, one_way.DEFAULT_MOVE, one_way.DEFAULT_BACK):
                picks.add("oneway", r["symbol"], got["side"], at, f"{got['move_pct']:+.1f}% so far")
    return counts


def news_picks_of(day: dt.date, before: dt.date, items: list[dict], picks: Picks) -> None:
    """News out after the last session's close (`before`) and up to 14:45, from the first minute it could be traded."""
    import news_picks

    rule = news_picks.NewsRule()
    since = dt.datetime.combine(before, news_picks.SESSION_CLOSE, tzinfo=IST)
    for it in items:
        if it.get("tag") not in NEWS_TAGS:
            continue
        at = dt.datetime.fromisoformat(it["at"])
        at = at.replace(tzinfo=IST) if at.tzinfo is None else at.astimezone(IST)
        if at < since or at.date() > day:
            continue
        when = news_picks.trade_minute(at, day, rule)
        if when is not None:
            picks.add("news", it["symbol"], "UP" if it["tag"].endswith("POSITIVE") else "DOWN",
                      when.hour * 60 + when.minute, str(it.get("title") or "")[:140])


def armed_picks(day: dt.date, picks: Picks) -> None:
    """Every stock armed on Bots 1-5 that day (not the ones carried over from the day before), with where it came from."""
    import arm_log
    from database import session_factory
    from models import ArmLog

    start = dt.datetime.combine(day, dt.time(0, 0))
    with session_factory()() as db:
        found = db.query(ArmLog).filter(ArmLog.action == "ARM", ArmLog.at >= start, ArmLog.at < start + dt.timedelta(days=1),
                                        ArmLog.config_id.in_((1, 3, 4, 5, 6))).order_by(ArmLog.at, ArmLog.id).all()
        rows = [(r.symbol, r.at, r.source, r.config_id) for r in found]
    for symbol, at, source, config_id in rows:
        # Armed before 09:30: there is no move to read a side from yet.
        minute = max(570, at.hour * 60 + at.minute + 1)
        picks.add("armed", symbol, None, minute, f"Bot {arm_log.desk_of(config_id)}", source or "Not noted")


# ---- what happened ------------------------------------------------------------------------------------------------------
class Day:
    """One stock's session as arrays: minutes of the day and 1-minute candles."""

    def __init__(self, part: pd.DataFrame) -> None:
        ts = part["ts"].to_numpy(dtype="int64")
        self.t = ((ts + 19800) % 86400) // 60
        self.o, self.h, self.l, self.c = (part[k].to_numpy(dtype="float64") for k in ("open", "high", "low", "close"))

    @property
    def whole(self) -> bool:
        return len(self.t) >= DAY_BARS and self.t[0] <= OPEN + 5 and self.t[-1] >= SQUARE_OFF and self.o[0] > 0

    def candles(self, minutes: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(end minute, open, close) of each candle from 09:15."""
        slot = (self.t - OPEN) // minutes
        first = np.r_[0, np.flatnonzero(np.diff(slot)) + 1]
        last = np.r_[first[1:] - 1, len(slot) - 1]
        return OPEN + (slot[first] + 1) * minutes, self.o[first], self.c[last]


def split_days(tape: pd.DataFrame) -> dict[dt.date, Day]:
    tape = tape.sort_values("ts").drop_duplicates("ts")
    ts = tape["ts"].astype("int64")
    minute = ((ts + 19800) % 86400) // 60
    tape = tape[(minute >= OPEN) & (minute < CLOSE)]
    if tape.empty:
        return {}
    number = (tape["ts"].astype("int64") + 19800) // 86400
    return {dt.date(1970, 1, 1) + dt.timedelta(days=int(n)): Day(part) for n, part in tape.groupby(number)}


def day_truth(d: Day, minutes: int) -> dict:
    ends, opens, closes = d.candles(minutes)
    got = one_way.read([OPEN, *ends.tolist()], [float(d.o[0]), *closes.tolist()])
    # "Straight" candles: how many of the day's candles went the day's way.
    way = 0 if got is None else (1 if got["side"] == "UP" else -1)
    return {"open": round(float(d.o[0]), 2), "close": round(float(d.c[-1]), 2), "candles": len(ends),
            "side": got["side"] if got else None, "move": got["move_pct"] if got else 0.0,
            "back": got["back_share"] if got else 100.0, "with": int(((closes - opens) * way > 0).sum()),
            "range": round(float((d.h.max() - d.l.min()) / d.o[0] * 100), 2)}


def outcome(d: Day, at: int, side: str | None, minutes: int) -> dict | None:
    """Entered at the open of the first minute from `at`, held to the square-off. `side` None = the way it has moved."""
    i = int(np.searchsorted(d.t, at, side="left"))
    end = int(np.searchsorted(d.t, SQUARE_OFF, side="left"))
    if i >= end:
        return None
    entry = float(d.o[i])
    if side is None:
        known = float(d.c[i - 1]) if i else entry
        if known == d.o[0]:
            return None
        side = "UP" if known > d.o[0] else "DOWN"
    sign = 1 if side == "UP" else -1
    last = float(d.o[end]) if end < len(d.t) else float(d.c[-1])
    fav = (d.h[i:end] - entry) if sign > 0 else (entry - d.l[i:end])
    adv = (entry - d.l[i:end]) if sign > 0 else (d.h[i:end] - entry)
    best = int(np.argmax(fav))
    stops = []
    for pct in STOPS:
        hit = np.flatnonzero(adv >= entry * pct / 100)
        if not len(hit):
            stops.append(None)
            continue
        # The stop's price, or the minute's open when it opened beyond it.
        opened = (entry - float(d.o[i + hit[0]])) * sign / entry * 100
        stops.append(-round(max(pct, opened), 3))
    ends, opens, closes = d.candles(minutes)
    after = (ends - minutes >= at) & (ends <= SQUARE_OFF)
    return {
        "side": side, "entry": round(entry, 2), "exit": round(last, 2), "pct": round((last - entry) * sign / entry * 100, 3),
        "best": round(max(0.0, float(fav[best])) / entry * 100, 3), "best_at": int(d.t[i + best]),
        "worst": -round(max(0.0, float(adv.max())) / entry * 100, 3), "stops": stops,
        "left": int(after.sum()), "with": int((((closes - opens) * sign > 0) & after).sum()),
        "to_best": int((d.t[i + best] - at) // minutes) + 1, "gone": round((entry - float(d.o[0])) * sign / d.o[0] * 100, 3),
    }


def read_stock(symbol: str, tape: pd.DataFrame, days: list[dt.date], picks: dict[str, Picks], minutes: int) -> tuple[list, list, list]:
    """(what happened each day, each tool's picks with what followed, the half-hour comparison) for one stock."""
    truth, rows, bench = [], [], []
    by_day = split_days(tape)
    for day in days:
        d = by_day.get(day)
        if d is None or not d.whole:
            continue
        key = day.isoformat()
        truth.append({"day": key, "symbol": symbol, **day_truth(d, minutes)})
        for t in BENCH:
            got = outcome(d, t, None, minutes)
            if got:
                bench.append([key, symbol, t, got["side"], got["pct"]])
        for (_tool, name), p in picks[key].rows.items():
            if name == symbol:
                got = outcome(d, p["at"], p["side"], minutes)
                if got:
                    rows.append({**p, "day": key, **got})
    return truth, rows, bench


# ---- the page's numbers -------------------------------------------------------------------------------------------------
def _avg(xs) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 3) if xs else None


def _share(part: int, whole: int) -> float | None:
    return round(part / whole * 100, 1) if whole else None


def verdict(t: dict) -> tuple[str, str]:
    """(code, plain words) for one tool's line."""
    if not t["picks"]:
        return "NONE", "Nothing saved to judge on these days."
    if t["picks"] < MIN_PICKS or t["days"] < MIN_DAYS:
        return "FEW", f"Too few to trust yet ({t['picks']} picks on {t['days']} day{'s' if t['days'] != 1 else ''})."
    edge = (t["hit_pct"] or 0) - (t["fair_pct"] or 0)
    if edge < 3:
        return "LUCK", "Finds no more one-way days than taking any stock at the same time."
    return ("GOOD", "Finds more one-way days than chance, and made money after charges.") if t["net"] > 0 else (
        "FINDS", "Finds more one-way days than chance, but holding them lost money after charges.")


def evaluate(result: dict, min_move: float = 1.5, max_back: float = 33.0, latest: int = LAST_PICK, earliest: int = FIRST_PICK,
             top_n: int = 0, side: str = "BOTH", amount: float = 100_000, stop: float = 0.0,
             show: dict | None = None) -> dict:
    """`show` ({tool, day, result, symbol}) only narrows the list of picks; every total stays over all of them."""
    truth = {(r["day"], r["symbol"]): r for r in result["truth"]}
    way = {k: r["side"] if abs(r["move"]) >= min_move and r["back"] <= max_back else None for k, r in truth.items()}
    want = (lambda s: side == "BOTH" or s == side)
    ones = {k: s for k, s in way.items() if s and want(s)}
    days = sorted({k[0] for k in truth})

    # Every stock at each half hour, the way it had moved so far: what "any stock" gets at that time.
    bench: dict[int, list] = {}
    for day, symbol, t, s, pct in result["bench"]:
        if want(s):
            b = bench.setdefault(t, [0, 0, 0.0])
            b[0] += 1
            b[1] += way.get((day, symbol)) == s
            b[2] += pct
    chance = {t: (b[1] / b[0] * 100, b[2] / b[0], b[0]) for t, b in bench.items() if b[0]}

    def at_time(minute: int):
        known = [t for t in chance if t <= max(minute, BENCH[0])]
        return chance[max(known)] if known else (None, None, 0)

    stop_i = STOPS.index(stop) if stop in STOPS else None
    kept: dict[str, list[dict]] = {}
    for p in result["picks"]:
        if want(p["side"]) and earliest <= p["at"] <= latest:
            kept.setdefault(p["tool"], []).append(p)
    rows: list[dict] = []
    tools = []
    for tid, name, about, kind in TOOLS:
        mine = []
        by_day: dict[str, list[dict]] = {}
        for p in sorted(kept.get(tid, []), key=lambda p: (p["day"], p["at"], p["symbol"])):
            by_day.setdefault(p["day"], []).append(p)
        for part in by_day.values():
            mine += part[:top_n] if top_n else part
        out = []
        for p in mine:
            k = (p["day"], p["symbol"])
            pct, stopped = p["pct"], False
            if stop_i is not None and p["stops"][stop_i] is not None:
                pct, stopped = p["stops"][stop_i], True
            qty = max(1, int(amount // p["entry"]))
            sign = 1 if p["side"] == "UP" else -1
            leave = p["entry"] * (1 + sign * pct / 100)
            pnl = p["entry"] * pct / 100 * qty
            fees = calculate_charges(p["entry"] if sign > 0 else leave, leave if sign > 0 else p["entry"], qty)["total_charges"]
            real = way.get(k)
            out.append({"day": p["day"], "symbol": p["symbol"], "tool": tid, "source": p["source"], "side": p["side"],
                        "at": hhmm(p["at"]), "why": p["why"], "hit": real == p["side"], "against": bool(real) and real != p["side"],
                        "day_move": truth[k]["move"], "day_back": truth[k]["back"], "entry": p["entry"], "pct": round(pct, 3),
                        "stopped": stopped, "best": p["best"], "best_at": hhmm(p["best_at"]), "worst": p["worst"],
                        "left": p["left"], "with": p["with"], "to_best": p["to_best"], "gone": p["gone"],
                        "qty": qty, "pnl": round(pnl, 2), "net": round(pnl - fees, 2), "_at": p["at"]})
        hits = [r for r in out if r["hit"]]
        found = {(r["day"], r["symbol"]) for r in hits}
        # One-way stocks only on the days this tool has something saved, so a tool is not blamed for days it did not run.
        ran = [d for d in days if tid == "armed" or (result["days"].get(d, {}).get(kind) or 0) > 0]
        there = sum(1 for (d, _s) in ones if d in set(ran))
        day_net: dict[str, float] = {}
        for r in out:
            day_net[r["day"]] = day_net.get(r["day"], 0.0) + r["net"]
        fair = [at_time(r["_at"]) for r in out]
        t = {
            "id": tid, "name": name, "about": about, "days_ran": len(ran), "days": len(day_net), "picks": len(out),
            "per_day": round(len(out) / len(day_net), 1) if day_net else None,
            "hits": len(hits), "hit_pct": _share(len(hits), len(out)), "fair_pct": _avg([f[0] for f in fair]),
            "fair_move": _avg([f[1] for f in fair]), "against_pct": _share(sum(r["against"] for r in out), len(out)),
            "one_way": there, "found": len(found), "found_pct": _share(len(found), there),
            "win_pct": _share(sum(r["pnl"] > 0 for r in out), len(out)), "avg_pct": _avg([r["pct"] for r in out]),
            "avg_best": _avg([r["best"] for r in out]), "avg_worst": _avg([r["worst"] for r in out]),
            "avg_at": hhmm(round(sum(r["_at"] for r in out) / len(out))) if out else None,
            "left": _avg([r["left"] for r in out]), "to_best": _avg([r["to_best"] for r in out]),
            "with_pct": _share(sum(r["with"] for r in out), sum(r["left"] for r in out)), "gone": _avg([r["gone"] for r in out]),
            "hit_avg_pct": _avg([r["pct"] for r in hits]), "miss_avg_pct": _avg([r["pct"] for r in out if not r["hit"]]),
            "pnl": round(sum(r["pnl"] for r in out), 2), "net": round(sum(r["net"] for r in out), 2),
            "green_days": sum(v > 0 for v in day_net.values()),
            "best_day": round(max(day_net.values()), 2) if day_net else None,
            "worst_day": round(min(day_net.values()), 2) if day_net else None,
        }
        t["verdict"], t["verdict_text"] = verdict(t)
        tools.append(t)
        rows += out

    # The one-way stocks of each day and who found them, the ones nobody found included.
    finders: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        if r["hit"]:
            finders.setdefault((r["day"], r["symbol"]), []).append({"tool": r["tool"], "at": r["at"]})
    one_rows = [{"day": d, "symbol": s, "side": ones[(d, s)], "move": truth[(d, s)]["move"], "back": truth[(d, s)]["back"],
                 "candles": truth[(d, s)]["candles"], "with": truth[(d, s)]["with"], "range": truth[(d, s)]["range"],
                 "open": truth[(d, s)]["open"], "close": truth[(d, s)]["close"],
                 "found": sorted(finders.get((d, s), []), key=lambda f: f["at"])} for d, s in ones]
    one_rows.sort(key=lambda r: r["symbol"])
    one_rows.sort(key=lambda r: (r["day"], abs(r["move"])), reverse=True)

    # Do several tools pointing the same way do better? Counted once per stock and day, at the Nth tool's pick.
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for r in rows:
        # The same card's own variants are one voice; the arm list has no opinion of its own.
        if r["tool"] != "armed":
            groups.setdefault((r["day"], r["symbol"], r["side"]), []).append(r)
    kind_of = {t[0]: t[3] if t[0] != "oneway" else "oneway" for t in TOOLS}
    agree = []
    for n in (1, 2, 3, 4):
        got = []
        for part in groups.values():
            first: dict[str, dict] = {}
            for r in sorted(part, key=lambda r: r["_at"]):
                first.setdefault(kind_of[r["tool"]], r)
            if len(first) >= n:
                got.append(list(first.values())[n - 1])
        agree.append({"tools": n, "picks": len(got), "hits": sum(r["hit"] for r in got), "hit_pct": _share(sum(r["hit"] for r in got), len(got)),
                      "fair_pct": _avg([at_time(r["_at"])[0] for r in got]), "avg_pct": _avg([r["pct"] for r in got]),
                      "net": round(sum(r["net"] for r in got), 2), "win_pct": _share(sum(r["pnl"] > 0 for r in got), len(got))})

    sources: dict[str, list[dict]] = {}
    for r in rows:
        if r["tool"] == "armed":
            sources.setdefault(r["source"] or "Not noted", []).append(r)
    by_source = sorted(({"source": s, "picks": len(p), "hits": sum(r["hit"] for r in p), "hit_pct": _share(sum(r["hit"] for r in p), len(p)),
                         "fair_pct": _avg([at_time(r["_at"])[0] for r in p]), "avg_pct": _avg([r["pct"] for r in p]),
                         "net": round(sum(r["net"] for r in p), 2)} for s, p in sources.items()), key=lambda x: -x["picks"])

    by_day = []
    for d in days:
        stocks = [k for k in truth if k[0] == d]
        mine = [k for k in ones if k[0] == d]
        by_day.append({"day": d, "stocks": len(stocks), "one_way": len(mine), "up": sum(ones[k] == "UP" for k in mine),
                       "down": sum(ones[k] == "DOWN" for k in mine), "found": sum(k in finders for k in mine),
                       "saved": result["days"].get(d, {})})
    rows.sort(key=lambda r: (r["day"], r["_at"], r["symbol"], r["tool"]), reverse=True)
    for r in rows:
        r.pop("_at")
    show = show or {}
    listed = [r for r in rows if (not show.get("tool") or r["tool"] == show["tool"]) and (not show.get("day") or r["day"] == show["day"])
              and (show.get("result") in (None, "ALL") or (show["result"] == "HIT") == r["hit"])
              and (show.get("symbol") or "").strip().upper() in r["symbol"]]
    n = len(truth)
    out = {
        "min_move": min_move, "max_back": max_back, "minutes": result["minutes"], "days": by_day, "stock_days": n,
        "one_way": len(ones), "one_way_pct": _share(len(ones), n), "candles": _avg([r["candles"] for r in one_rows]),
        "with_pct": _share(sum(r["with"] for r in one_rows), sum(r["candles"] for r in one_rows)),
        "avg_move": _avg([abs(r["move"]) for r in one_rows]), "nobody": sum(not r["found"] for r in one_rows),
        "tools": tools, "chance": [{"at": hhmm(t), "hit_pct": round(c[0], 1), "avg_pct": round(c[1], 3), "stocks": c[2]} for t, c in sorted(chance.items())],
        "agree": agree, "sources": by_source, "one_way_rows": one_rows, "rows": listed[:MAX_ROWS],
        "row_count": len(listed), "notes": result["notes"],
    }
    out["answer"] = _answer(out)
    return out


def _rs(v: float) -> str:
    """₹ with Indian commas (12,34,567), as the page writes it."""
    whole = f"{abs(v):.0f}"
    head, tail = whole[:-3], whole[-3:]
    parts = []
    while head:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return f"{'−' if v < 0 else ''}₹{','.join([*parts, tail])}"


def _in100(v: float | None) -> int:
    return int((v or 0) + 0.5)


def _answer(out: dict) -> list[str]:
    if not out["stock_days"]:
        return ["No day could be judged: none of these stocks has candles from the open to the close."]
    days = len(out["days"])
    lines = [f"On {days} day{'s' if days != 1 else ''}, about {out['one_way'] / days:.0f} stocks a day went one way all day "
             f"({_in100(out['one_way_pct'])} in 100)."]
    judged = [t for t in out["tools"] if t["verdict"] in ("GOOD", "FINDS", "LUCK")]
    if judged:
        best = max(judged, key=lambda t: (t["hit_pct"] or 0) - (t["fair_pct"] or 0))
        if (best["hit_pct"] or 0) - (best["fair_pct"] or 0) >= 3:
            lines.append(f"Best at finding them: {best['name']}. {_in100(best['hit_pct'])} of 100 picks went one way its way; any stock "
                         f"taken at the same times gave {_in100(best['fair_pct'])}.")
        else:
            lines.append("No tool found clearly more of them than taking any stock at the same times.")
        rich = max(judged, key=lambda t: t["net"])
        lines.append(f"Most money: {rich['name']}, {_rs(rich['net'])} after charges over {rich['picks']} picks." if rich["net"] > 0
                     else "Holding the picks to 15:15 lost money after charges with every tool.")
    else:
        lines.append("No tool has enough saved picks to judge yet. Take more days.")
    if out["one_way"]:
        lines.append(f"{out['nobody']} of the {out['one_way']} one-way stocks were found by no tool.")
    if days < 10:
        lines.append("Under 10 days is a hint, not proof.")
    return lines


# ---- the job --------------------------------------------------------------------------------------------------------------
def report_path() -> Path:
    explicit = os.environ.get("TOOL_SCORE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    return Path(url[len("sqlite:///"):]).with_name("tool_score.json.gz") if url.startswith("sqlite:///") else Path("tool_score.json.gz")


class ToolScore:
    """One read at a time; the last finished one is kept on disk and answers every choice of the page."""

    def __init__(self) -> None:
        self.status, self.step = "IDLE", ""
        self.done = self.total = 0
        self.error: str | None = None
        self.finished_at: str | None = None
        self.params: dict = {}
        self.result: dict | None = None
        self._task: asyncio.Task | None = None
        self._stop = False
        try:
            with gzip.open(report_path(), "rt") as fh:
                saved = json.load(fh)
            self.result, self.params, self.finished_at = saved["result"], saved["params"], saved["finished_at"]
            self.status = "DONE"
        except (OSError, ValueError, KeyError, TypeError):
            pass

    @property
    def running(self) -> bool:
        return self.status == "RUNNING"

    def view(self) -> dict:
        return {"status": self.status, "step": self.step, "done": self.done, "total": self.total, "error": self.error,
                "finished_at": self.finished_at, "params": self.params, "ready": self.result is not None,
                "tools": [{"id": t[0], "name": t[1], "about": t[2]} for t in TOOLS], "stops": list(STOPS)}

    def start(self, symbols: list[str], first: dt.date, last: dt.date, minutes: int, fetch, wait=None, news=True, history=None) -> dict:
        if self.running:
            raise RuntimeError("The tools are already being scored. Wait for it, or press Stop.")
        names = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))
        if not names:
            raise ValueError("Pick at least one stock list.")
        if len(names) > MAX_STOCKS:
            raise ValueError(f"Pick at most {MAX_STOCKS} stocks ({len(names)} now).")
        if minutes not in SIZES:
            raise ValueError(f"Candle size must be one of {', '.join(map(str, SIZES))} minutes.")
        now = dt.datetime.now(IST)
        days = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
        days = [d for d in days if d.weekday() < 5 and (d < now.date() or (d == now.date() and now.hour * 60 + now.minute >= CLOSE))]
        if not days:
            raise ValueError("Pick at least one finished trading day.")
        if len(days) > MAX_DAYS:
            raise ValueError(f"Pick at most {MAX_DAYS} trading days ({len(days)} now).")
        self.status, self.step, self.error, self._stop = "RUNNING", "Reading the saved scans", None, False
        self.done, self.total = 0, len(days) + len(names)
        asked = {"symbols": len(names), "from": days[0].isoformat(), "to": days[-1].isoformat(), "minutes": minutes, "news": news}
        self._task = asyncio.create_task(self._run(names, days, minutes, fetch, wait, news, history, asked))
        return self.view()

    def stop(self) -> dict:
        self._stop = True
        return self.view()

    async def _run(self, names, days, minutes, fetch, wait, news, history, asked) -> None:
        from strategy_lab import load_tape

        if history is None:
            import scan_history as history  # noqa: PLC0415
        try:
            wanted, notes = set(names), []
            picks = {d.isoformat(): Picks(wanted) for d in days}
            saved: dict[str, dict] = {}
            for d in days:
                if self._stop:
                    raise asyncio.CancelledError
                key = d.isoformat()
                self.step = f"Reading what the scans said on {d:%d %b}"
                saved[key] = await asyncio.to_thread(scan_picks, key, picks[key], history)
                await asyncio.to_thread(armed_picks, d, picks[key])
                self.done += 1
            items: list[dict] = []
            failed: dict[str, str] = {}
            if news:
                import news_events

                try:
                    found = await news_events.read(days[0], days[-1], names, on_step=lambda _d, _t, text: setattr(self, "step", f"News: {text}"),
                                                   should_stop=lambda: self._stop)
                    items, failed = found.items, found.failed
                except news_events.Stopped:
                    raise asyncio.CancelledError from None
                except Exception as exc:  # noqa: BLE001 - the other tools are still worth scoring
                    log.exception("tool score: news failed")
                    failed = {d.isoformat(): str(exc)[:120] for d in days}
                missing = [d for d in saved if d in failed]
                if missing:
                    notes.append(f"NSE's news could not be read for {len(missing)} day(s), so News is not scored there.")
            tapes: dict[str, pd.DataFrame] = {}
            truth, rows, bench, unread = [], [], [], []
            today = dt.datetime.now(IST).date()
            sessions: set[dt.date] = set()

            async def tape_of(name):
                if wait is not None:
                    await wait()
                return await load_tape(name, days[0] - dt.timedelta(days=7), days[-1], fetch, today=today)

            # The trading days, from the first stock that can be read: Monday's news counts from Friday's close.
            for name in names[:5]:
                try:
                    tapes[name] = await tape_of(name)
                    sessions = set(split_days(tapes[name]))
                except Exception:  # noqa: BLE001 - asked again below, where the reason is kept
                    continue
                if sessions:
                    break
            for d in days:
                key = d.isoformat()
                known = [x for x in sessions if x < d]
                if news and key not in failed:
                    news_picks_of(d, max(known) if known else d - dt.timedelta(days=3 if d.weekday() == 0 else 1), items, picks[key])
                    saved[key]["news"] = 1
            for name in names:
                if self._stop:
                    raise asyncio.CancelledError
                self.step = f"Reading {name}'s candles"
                try:
                    tape = tapes.pop(name, None)
                    if tape is None:
                        tape = await tape_of(name)
                    got = await asyncio.to_thread(read_stock, name, tape, days, picks, minutes) if len(tape) else ([], [], [])
                    truth += got[0]
                    rows += got[1]
                    bench += got[2]
                except Exception as exc:  # noqa: BLE001 - one stock never stops the rest
                    log.warning("tool score: %s not read: %s", name, exc)
                    unread.append(name)
                self.done += 1
            if not truth:
                raise ValueError("None of these stocks has candles for these days."
                                 + (f" {len(unread)} could not be read (is Groww logged in?)." if unread else ""))
            if unread:
                notes.append(f"{len(unread)} stock(s) could not be read and are left out: {', '.join(unread[:8])}{'…' if len(unread) > 8 else ''}.")
            for kind, label in (("chop", "Trend quality"), ("active", "Most active"), ("cross", "Cross scan")):
                none = sum(1 for d in {r["day"] for r in truth} if not saved.get(d, {}).get(kind))
                if none:
                    notes.append(f"{label}: no saved scan on {none} of {len({r['day'] for r in truth})} day(s).")
            outside = set().union(*(p.outside for p in picks.values()))
            if outside:
                notes.append(f"{len(outside)} stock(s) the tools picked are not in your stock lists and are left out.")
            self.result = {"truth": truth, "picks": rows, "bench": bench, "days": saved, "minutes": minutes, "notes": notes}
            self.params, self.finished_at = asked, dt.datetime.now(IST).isoformat(timespec="seconds")
            await asyncio.to_thread(self._save)
            self.status = "DONE"
        except asyncio.CancelledError:
            self.status = "STOPPED"
        except ValueError as exc:
            self.status, self.error = "ERROR", str(exc)
        except Exception as exc:  # noqa: BLE001 - shown on the page
            log.exception("tool score failed")
            self.status, self.error = "ERROR", f"The scoring stopped: {exc}"
        finally:
            self.step = ""

    def _save(self) -> None:
        try:
            with gzip.open(report_path(), "wt") as fh:
                json.dump({"result": self.result, "params": self.params, "finished_at": self.finished_at}, fh)
        except OSError as exc:
            log.warning("could not save the tool score: %s", exc)


_TEST: ToolScore | None = None


def test() -> ToolScore:
    global _TEST
    if _TEST is None:
        _TEST = ToolScore()
    return _TEST
