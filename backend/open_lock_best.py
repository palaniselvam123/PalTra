"""Open-profit lock: find the best numbers (owner's request: the Bots page's "Find the best numbers" for the per-bot
open-profit lock on the Strategy page). Read-only: nothing is saved, armed or ordered; nothing in the strategy reads it.

The past days come from the open P&L log (open_pnl_log.py), which keeps every held trade's open P&L (before charges)
once a minute: a bot's market days, or one of its backtest runs. Each day is played minute by minute as
`StrategyEngine._watch_open_lock` plays it (`open_lock.Tracker`: the open profit of the trades still open, a trade that
closes by itself takes its part out of the best, no open trade = the lock starts again): the first minute the open
profit is at or under the kept % of the best closes every trade then open at that minute's P&L, and those trades are
gone from the rest of the day; the lock starts again on the trades opened after. A closed trade's own result is the
last open P&L the log saw for it, so the change against the day as it was played is, per closed trade, its P&L at the
lock minus that. An estimate: a minute's resolution (the bot looks every pass), and a trade the lock would have closed
could have been followed by other trades than the log shows.

`try_lock(days, rule)` plays one set; `best(days, judge)` tries a grid built on the days (start: the days' best open
profits at the percentiles of `all_bots_guard._levels`; keep %; a second step at 1.5 / 2 / 3 × the start with a higher
keep, or none) and picks / ranks like the all-bots safety net (`all_bots_guard._best_out`).
"""
from __future__ import annotations

import all_bots_guard as abg

#: Locks played on one day at most (each one starts the lock again on the trades opened after).
MAX_FIRES = 8


def _key(stock: dict) -> tuple:
    return (str(stock.get("symbol") or ""), str(stock.get("side") or ""), stock.get("entry"))


def day_from_points(day: str, points: list[dict]) -> dict | None:
    """One logged day as the search reads it: each minute's open trades and their P&L, each trade's last P&L, and
    the day's P&L as it was played (closed + open at the last point). None when no trade was open that day."""
    minutes, values = [], []
    for p in points:
        vals = {}
        for s in p.get("stocks") or []:
            try:
                vals[_key(s)] = float(s.get("gross") or 0.0)
            except (TypeError, ValueError):
                continue
        minutes.append(str(p.get("t") or "")[11:16] or str(p.get("t") or ""))
        values.append(vals)
    if not any(values):
        return None
    final: dict[tuple, float] = {}
    for vals in values:
        final.update(vals)
    last = points[-1]
    close = float(last.get("total_gross") if last.get("total_gross") is not None else last.get("gross") or 0.0)
    return {"day": day, "times": minutes, "values": values, "final": final, "close": round(close, 2)}


class _Day:
    """One day's series from a minute on, with some trades left out (the ones a lock closed), memoised."""

    def __init__(self, d: dict) -> None:
        self.d = d
        self.cache: dict[tuple, tuple] = {}

    def series(self, start: int, excluded: frozenset) -> tuple:
        key = (start, excluded)
        if key in self.cache:
            return self.cache[key]
        import numpy as np

        values, final = self.d["values"], self.d["final"]
        n = len(values) - start
        total = np.full(n, np.nan)
        peak = np.full(n, np.nan)
        effect = np.zeros(n)
        best: float | None = None
        last: dict[tuple, float] = {}
        for j in range(n):
            cur = {k: g for k, g in values[start + j].items() if k not in excluded}
            if not cur:
                best, last = None, {}  # flat: the engine resets the lock
                continue
            if best is not None:
                for k in last:
                    if k not in cur:
                        best -= last[k]  # a trade that closed by itself takes its part out of the best
            now = sum(cur.values())
            best = now if best is None else max(best, now)
            last = cur
            total[j], peak[j] = now, best
            effect[j] = sum(g - final[k] for k, g in cur.items())
        out = (total, peak, effect)
        self.cache[key] = out
        return out


def _floor(peak, rule):
    import numpy as np

    start, keep, start2, keep2 = rule
    pct = np.where((start2 > 0) & (peak >= start2), keep2, keep) if start2 else np.full(peak.shape, keep)
    return peak * pct / 100.0


def _play_day(day: _Day, rule: tuple[float, float, float, float]) -> dict:
    """One day with the lock: the lock minutes and the day's P&L with it."""
    import numpy as np

    excluded: frozenset = frozenset()
    start = 0
    fires: list[dict] = []
    effect_sum = 0.0
    n = len(day.d["values"])
    while start < n and len(fires) < MAX_FIRES:
        total, peak, effect = day.series(start, excluded)
        with np.errstate(invalid="ignore"):
            hit = (peak >= rule[0]) & (total <= _floor(peak, rule))
        idx = np.flatnonzero(hit)
        if idx.size == 0:
            break
        j = int(idx[0])
        at = start + j
        effect_sum += float(effect[j])
        closing = [k for k in day.d["values"][at] if k not in excluded]
        fires.append({"at": day.d["times"][at], "open": round(float(total[j]), 2), "best": round(float(peak[j]), 2),
                      "trades": len(closing), "change": round(float(effect[j]), 2)})
        excluded = excluded | frozenset(closing)
        start = at + 1
    close = day.d["close"]
    return {"day": day.d["day"], "close": close, "result": round(close + effect_sum, 2), "fires": fires,
            "closed_at": fires[0]["at"] if fires else None, "kind": "lock" if fires else None}


def _rule(rule) -> tuple[float, float, float, float]:
    start, keep, start2, keep2 = (float(v or 0.0) for v in rule)
    return (start, keep, start2 if start2 > start else 0.0, keep2)


def try_lock(days: list[dict], rule, _cache: list[_Day] | None = None) -> dict:
    """One set of the lock's numbers (start ₹, keep %, second step ₹ or 0, keep %) played on `days`
    (`day_from_points`), against the days as they were played. Read-only."""
    r = _rule(rule)
    wrapped = _cache if _cache is not None else [_Day(d) for d in days]
    rows = [_play_day(d, r) for d in wrapped]
    hold = round(sum(x["close"] for x in rows), 2)
    with_net = round(sum(x["result"] for x in rows), 2)
    return {
        "rows": rows,
        "totals": {"days": len(rows), "hold": hold, "with_net": with_net, "diff": round(with_net - hold, 2),
                   "closed_early": sum(1 for x in rows if x["fires"]),
                   "locks": sum(len(x["fires"]) for x in rows),
                   "better": sum(1 for x in rows if x["result"] > x["close"] + 0.5),
                   "worse": sum(1 for x in rows if x["result"] < x["close"] - 0.5)},
    }


def _day_best(day: _Day) -> float:
    import numpy as np

    total, _peak, _effect = day.series(0, frozenset())
    return float(np.nanmax(total)) if np.isfinite(total).any() else 0.0


def best(days: list[dict], judge: str = "MOST") -> dict:
    """Every set of the lock's numbers from a grid built on these days, played on each day as `try_lock` plays it,
    against the days as they were played. Picks and the best rows as the all-bots safety net's search. Read-only."""
    judge = judge if judge in abg.BEST_JUDGES else "MOST"
    wrapped = [_Day(d) for d in days]
    n = len(wrapped)
    closes = [d.d["close"] for d in wrapped]
    hold = {"total": round(sum(closes), 2), "worst": round(min(closes), 2) if closes else 0.0,
            "losing_days": sum(1 for c in closes if c < 0)}
    empty = {"judge": judge, "days": n, "hold": hold, "tried": 0, "rows": [], "picks": {}, "beats_hold": False}
    if n < abg.BEST_MIN_DAYS:
        return {**empty, "note": f"Needs at least {abg.BEST_MIN_DAYS} days with open trades; these have {n}."}
    starts = abg._levels([_day_best(d) for d in wrapped])  # noqa: SLF001 - the safety net's own level picker
    if not starts:
        return {**empty, "note": "No open trade on these days was ever in profit, so there is nothing to lock."}
    rules: list[tuple] = []
    for start in starts:
        for keep in abg.BEST_KEEPS:
            rules.append((start, keep, 0.0, keep))
            for x in abg.BEST_STEP2_X:
                for keep2 in abg.BEST_KEEP2S:
                    if keep2 > keep:
                        rules.append((start, keep, abg._nice(start * x), keep2))  # noqa: SLF001
    half = n // 2
    first_hold, second_hold = sum(closes[:half]), sum(closes[half:])
    scored = []
    for r in rules:
        rows = [_play_day(d, r) for d in wrapped]
        closed = sum(1 for x in rows if x["fires"])
        if not closed:
            continue  # never switched on: the same as the days as played
        res = [x["result"] for x in rows]
        scored.append({"rule": r, "steps": r, "stop": 0.0, "total": float(sum(res)), "worst": float(min(res)),
                       "closed": closed, "simple": 0 if not r[2] else 1,
                       "holds": sum(res[:half]) >= first_hold - 0.5 and sum(res[half:]) >= second_hold - 0.5})
    if not scored:
        return {**empty, "tried": len(rules), "note": "No set of numbers would have closed a trade on these days."}

    def exact(s: dict) -> dict:
        start, keep, start2, keep2 = s["rule"]
        played = try_lock(days, s["rule"], wrapped)
        return {"rule": {"start": start, "keep": keep, "start2": start2, "keep2": keep2},
                **abg._played(played["totals"], played["rows"], "with_net"), "holds": s["holds"]}  # noqa: SLF001

    out = abg._best_out(scored, hold, judge, exact)  # noqa: SLF001
    return {**out, "days": n, "tried": len(rules)}

