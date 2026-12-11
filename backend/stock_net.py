"""Stock-wise safety net: the best numbers for each stock, from past P&L records (owner's request).

The all-bots card finds the best safety net for the bots' whole day (all_bots_guard.best_numbers). This does the same
for one stock at a time: each stock's own P&L through each past day (its closed trades plus its open trade, minute by
minute, before charges; the P&L log's per-stock curves of backtest runs or of the bots' market days) is played against
many sets of numbers (a loss quit, where the net starts, the % of the best kept, a second step),
and against simply closing the stock at one fixed time, next to holding everything to the close.

Read-only arithmetic on logged P&L: an estimate, not a replay (closing a stock early would also have changed whether
the bot re-entered it). Nothing is saved, armed or ordered here.
"""
from __future__ import annotations

import all_bots_guard

MAX_STOCKS = 80
MIN_DAYS = all_bots_guard.BEST_MIN_DAYS
TIME_STEP_MIN = 15
#: Exit times are judged from here on (closing at the open is not trading the stock at all).
TIME_FROM = "10:00"
#: A pick must beat holding by this much (₹ over the days read) to be called worth using.
MIN_GAIN_RS = 1.0


def _rs(value: float) -> str:
    return f"{'-' if value < 0 else ''}₹{abs(value):,.0f}"


def stock_days(built: list[dict], grid: list[str]) -> dict[str, list[dict]]:
    """{symbol: [{"day", "curve", "times"}]} oldest first, from the P&L dashboard's built days (each with `stocks`:
    {symbol: P&L per grid minute}, `first` / `last` and `key` "run:day" or "day"). A day on which the stock had no P&L
    at all is left out; a day played in several runs counts once, the newest run's (the highest run id)."""
    best: dict[tuple[str, str], tuple[int, dict]] = {}
    for d in built:
        key = str(d.get("key") or "")
        run, _, day = key.rpartition(":")
        day = day or key
        try:
            rank = int(run) if run else 0
        except ValueError:
            rank = 0
        first, last = grid.index(d["first"]), grid.index(d["last"])
        for name, curve in (d.get("stocks") or {}).items():
            cut = [float(v or 0.0) for v in curve[first: last + 1]]
            if not any(abs(v) > 1e-9 for v in cut):
                continue
            slot = (str(name).upper(), day)
            if slot not in best or rank >= best[slot][0]:
                best[slot] = (rank, {"day": day, "curve": cut, "times": grid[first: last + 1]})
    out: dict[str, list[dict]] = {}
    for (name, _day), (_rank, row) in sorted(best.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        out.setdefault(name, []).append(row)
    return out


def best_time(days: list[dict]) -> dict | None:
    """The one time of day at which closing the stock every day made the most (its P&L at that minute, added over the
    days), every TIME_STEP_MIN minutes, against holding to the close. None without days."""
    if not days:
        return None
    hold = sum(d["curve"][-1] for d in days)
    marks = sorted({t for d in days for t in d["times"] if t >= TIME_FROM and not int(t[3:5]) % TIME_STEP_MIN})
    slots: dict[str, list[float]] = {}
    for d in days:
        at = dict(zip(d["times"], d["curve"]))
        last_t = d["times"][-1]
        for t in marks:
            # A day that ended before this time counts at its close; one that began after it at ₹0.
            slots.setdefault(t, []).append(at.get(t, d["curve"][-1] if t > last_t else 0.0))
    if not slots:
        return None
    scored = [(sum(v), min(v), t) for t, v in slots.items()]
    total, worst, at = max(scored, key=lambda s: (s[0], s[1], s[2]))
    return {"at": at, "total": round(float(total), 2), "worst": round(float(worst), 2),
            "diff": round(float(total - hold), 2),
            "losing_days": sum(1 for v in slots[at] if v < 0)}


def day_rows(days: list[dict], rule: dict | None, time: dict | None) -> list[dict]:
    """One stock's days, oldest first (owner's request: the card's totals day by day): held to the close, the day's
    best and worst P&L with their minutes, the picked net's result that day (`net`: closed early at `net_at` by the net
    or the loss quit, `net_kind`; None without a pick) and the P&L at the best exit time (`at_time`)."""
    played = {}
    if rule:
        steps = (float(rule.get("start") or 0), float(rule.get("keep") or 0), float(rule.get("start2") or 0),
                 float(rule.get("keep2") or 0))
        for r in all_bots_guard.try_days(days, False, steps, float(rule.get("stop") or 0))["rows"]:
            played[r["day"]] = r
    at = time["at"] if time else None
    out = []
    for d in days:
        curve, times = d["curve"], d["times"]
        hi = max(range(len(curve)), key=lambda i: curve[i])
        lo = min(range(len(curve)), key=lambda i: curve[i])
        if at is None:
            at_time = None
        elif at in times:
            at_time = curve[times.index(at)]
        else:  # the same rule as best_time: a day that ended before the time counts at its close, one after it ₹0
            at_time = curve[-1] if at > times[-1] else 0.0
        p = played.get(d["day"])
        out.append({
            "day": d["day"], "close": round(curve[-1], 2),
            "best": round(curve[hi], 2), "best_at": times[hi], "low": round(curve[lo], 2), "low_at": times[lo],
            "net": p["result"] if p else None, "net_at": p["closed_at"] if p else None,
            "net_kind": p["kind"] if p else None,
            "at_time": round(float(at_time), 2) if at_time is not None else None,
        })
    return out


def _pick_view(pick: dict | None) -> dict | None:
    if not pick:
        return None
    return {"rule": pick.get("rule"), "total": pick.get("with_net"), "worst": pick.get("worst"),
            "diff": pick.get("diff"), "closed_early": pick.get("closed_early"), "better": pick.get("better"),
            "worse": pick.get("worse"), "losing_days": pick.get("losing_days"), "holds": pick.get("holds")}


def one(symbol: str, days: list[dict], judge: str = "BALANCED") -> dict:
    """One stock's answer: holding, the best net by `judge` (and the three picks), the best fixed exit time and a plain
    verdict (NET = the net beat holding, TIME = a fixed exit time beat both, HOLD = nothing beat holding, AVOID = it
    lost money even on its best choice, FEW = too few days to say)."""
    closes = [d["curve"][-1] for d in days]
    hold = {"total": round(sum(closes), 2), "worst": round(min(closes), 2) if closes else 0.0,
            "best": round(max(closes), 2) if closes else 0.0, "losing_days": sum(1 for c in closes if c < 0),
            "day_best_avg": round(sum(max(0.0, max(d["curve"])) for d in days) / len(days), 2) if days else 0.0,
            "day_low_avg": round(sum(min(0.0, min(d["curve"])) for d in days) / len(days), 2) if days else 0.0}
    row = {"symbol": symbol, "days": len(days), "hold": hold, "time": best_time(days), "pick": None, "picks": {},
           "verdict": "FEW", "why": f"Only {len(days)} day(s) with P&L; at least {MIN_DAYS} are needed."}
    if len(days) < MIN_DAYS:
        row["day_rows"] = day_rows(days, None, row["time"])
        return row
    found = all_bots_guard.best_numbers(days, judge, options=False)
    picks = {k: _pick_view(v) for k, v in (found.get("picks") or {}).items()}
    pick = picks.get(found.get("judge") or judge) or picks.get("MOST")
    row.update(picks=picks, pick=pick, tried=found.get("tried", 0))
    row["day_rows"] = day_rows(days, pick["rule"] if pick else None, row["time"])
    net_gain = float(pick["diff"]) if pick and pick.get("diff") is not None else 0.0
    time_gain = float(row["time"]["diff"]) if row["time"] else 0.0
    best_total = hold["total"] + max(0.0, net_gain, time_gain)
    if hold["total"] < 0 and best_total <= 0:
        row["verdict"] = "AVOID"
        row["why"] = (f"It lost ₹{-hold['total']:,.0f} held to the close and still lost ₹{-best_total:,.0f} on its best "
                      "net or exit time: on these days it was not worth trading.")
    elif pick and net_gain > MIN_GAIN_RS and net_gain >= time_gain:
        row["verdict"] = "NET"
        row["why"] = (f"The net made ₹{net_gain:,.0f} more than holding over {len(days)} days"
                      f" (worst day {_rs(pick['worst'])} against {_rs(hold['worst'])}).")
    elif row["time"] and time_gain > MIN_GAIN_RS:
        row["verdict"] = "TIME"
        row["why"] = (f"Closing it at {row['time']['at']} every day made ₹{time_gain:,.0f} more than holding"
                      f" over {len(days)} days.")
    else:
        row["verdict"] = "HOLD"
        row["why"] = "No set of numbers and no exit time beat holding to the close on these days."
    return row


def analyze(by_stock: dict[str, list[dict]], judge: str = "BALANCED", symbols: list[str] | None = None) -> dict:
    """Every stock's answer (`one`), the ones named in `symbols` only when given (those without any P&L are listed in
    `missing`), at most MAX_STOCKS (the ones with the most days first), plus the totals: holding against each stock
    on its own best choice."""
    want = [s.upper() for s in symbols] if symbols else None
    names = [n for n in by_stock if want is None or n in want]
    names.sort(key=lambda n: (-len(by_stock[n]), n))
    left = names[MAX_STOCKS:]
    rows = [one(n, by_stock[n], judge) for n in names[:MAX_STOCKS]]
    order = {"NET": 0, "TIME": 1, "HOLD": 2, "AVOID": 3, "FEW": 4}

    def gain(r: dict) -> float:
        if r["verdict"] == "NET":
            return float(r["pick"]["diff"])
        if r["verdict"] == "TIME":
            return float(r["time"]["diff"])
        return 0.0

    rows.sort(key=lambda r: (order[r["verdict"]], -gain(r), r["symbol"]))
    judged = [r for r in rows if r["verdict"] != "FEW"]
    hold = round(sum(r["hold"]["total"] for r in judged), 2)
    best = round(hold + sum(gain(r) for r in judged), 2)
    lines = []
    if judged:
        helped = [r for r in judged if r["verdict"] in ("NET", "TIME")]
        lines.append(f"{len(judged)} stock(s) had enough days. Holding every one to the close made {_rs(hold)}; "
                     f"each stock on its own best choice would have made {_rs(best)} ({_rs(best - hold)} more).")
        avoid = [r["symbol"] for r in judged if r["verdict"] == "AVOID"]
        lines.append(f"A net or an exit time helped on {len(helped)} of them; on "
                     f"{len(judged) - len(helped) - len(avoid)} holding to the close was best.")
        if avoid:
            lines.append(f"Lost money whatever the exit ({len(avoid)}): {', '.join(avoid[:12])}"
                         + (" and more." if len(avoid) > 12 else "."))
        top = sorted(helped, key=gain, reverse=True)[:3]
        if top:
            lines.append("Most gained: " + ", ".join(f"{r['symbol']} (₹{gain(r):,.0f})" for r in top) + ".")
    else:
        lines.append(f"No stock has {MIN_DAYS} or more days with P&L in these records yet.")
    lines.append("An estimate from the logged P&L, before charges: closing a stock early would also have changed "
                 "whether the bot entered it again that day.")
    return {
        "judge": judge if judge in all_bots_guard.BEST_JUDGES else "MOST", "rows": rows, "answer": lines,
        "totals": {"stocks": len(rows), "judged": len(judged), "hold": hold, "best": best, "diff": round(best - hold, 2)},
        "missing": sorted(set(want or []) - set(by_stock)), "left_out": len(left), "min_days": MIN_DAYS,
    }
