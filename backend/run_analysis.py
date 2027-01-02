"""One backtest run, or a bot's real days (a negative id, live_book.py), looked at closely (read-only; the run
analysis page, owner's request).

Day by day and stock by stock P&L, each day's highest and lowest P&L (closed + open, from the run's minute P&L log,
`open_pnl_log.replay_points`), the stocks that lost (or made money) on every day they were traded, and an auto
square-off calculator: with a day profit target, a day loss limit and / or a time, every day stops at the first logged
minute that reaches one, keeping that minute's P&L (closed trades plus the open ones at that minute's price) and only
the trades entered by then. An estimate on the one-minute log, not a replay. Nothing here orders, arms or changes a run.
"""
from __future__ import annotations

import bisect
import datetime as dt
import logging
import threading
import time
from collections import defaultdict

from sqlalchemy import func

from database import session_factory
from models import ReplayRun, TradeLog
import all_bots_guard
import live_book
import open_pnl_log

log = logging.getLogger(__name__)

STOPPED_REASON = "REPLAY_STOPPED"   # rows closed by a Stop, not by the strategy (left out, like the comparison)
CACHE_SEC = 30
_CACHE: dict[int, tuple[float, dict]] = {}


def _hhmm(t: dt.datetime | None) -> str | None:
    return t.strftime("%H:%M") if t is not None else None


def load(run_id: int) -> dict | None:
    """The run, its closed trades and each day's minute curve (gross and net). Cached briefly. Blocking."""
    hit = _CACHE.get(run_id)
    if hit and time.monotonic() - hit[0] < CACHE_SEC:
        return hit[1]
    with session_factory()() as db:
        run = live_book.find(db, run_id)   # a backtest run, or a bot's real days (a negative id)
        if run is None:
            return None
        rows = (
            db.query(TradeLog)
            .filter(*live_book.trade_filter(run_id), TradeLog.exit_time.isnot(None))
            .order_by(TradeLog.entry_time, TradeLog.id)
            .all()
        )
        meta = {"id": run.id, "start_date": run.start_date, "end_date": run.end_date, "status": run.status,
                "symbols": [s for s in (run.symbols or "").split(",") if s],
                **({"label": live_book.label(run_id)} if live_book.is_live(run_id) else {})}
    trades = [
        {
            "day": r.date,
            "symbol": r.symbol,
            "side": r.direction,
            "qty": r.qty,
            "price": round(float(r.entry_price or 0.0), 2),
            "entry_at": _hhmm(r.entry_time),
            "exit_at": _hhmm(r.exit_time),
            "exit_reason": r.exit_reason,
            "gross": round(float(r.gross_pnl or 0.0), 2),
            "net": round(float(r.net_pnl or 0.0), 2),
        }
        for r in rows
        if (r.exit_reason or "") != STOPPED_REASON
    ]
    curves: dict[str, list[tuple[str, float, float]]] = {}
    try:
        curves = live_book.curves(run_id) if live_book.is_live(run_id) else open_pnl_log.replay_totals(run_id)
    except Exception:  # noqa: BLE001 - no log = no curves; the trades still answer
        curves = {}
    data = {"run": meta, "trades": trades, "curves": curves}
    _CACHE[run_id] = (time.monotonic(), data)
    return data


def _key(basis: str) -> str:
    return "net" if basis == "net" else "gross"


def _days(data: dict, basis: str) -> list[dict]:
    """Each day: P&L, trades, wins, and its high / low / close from the minute curve (when logged)."""
    k = _key(basis)
    by_day: dict[str, list[dict]] = defaultdict(list)
    for t in data["trades"]:
        by_day[t["day"]].append(t)
    out = []
    for day in sorted(set(by_day) | set(data["curves"])):
        ts = by_day.get(day, [])
        pnl = round(sum(t[k] for t in ts), 2)
        row = {"day": day, "pnl": pnl, "trades": len(ts), "wins": sum(1 for t in ts if t[k] > 0),
               "high": None, "high_at": None, "low": None, "low_at": None, "close": pnl, "first": None, "logged": False}
        curve = data["curves"].get(day) or []
        if curve:
            idx = 1 if k == "gross" else 2
            vals = [(p[0], p[idx]) for p in curve]
            hi = max(vals, key=lambda v: v[1])
            lo = min(vals, key=lambda v: v[1])
            # The close is the log's last minute too, so high >= close >= low on the same basis.
            row.update(high=round(hi[1], 2), high_at=hi[0], low=round(lo[1], 2), low_at=lo[0], logged=True,
                       close=round(vals[-1][1], 2),
                       first="HIGH" if hi[0] <= lo[0] else "LOW")
        out.append(row)
    return out


PRICE_BANDS = (0, 250, 500, 1_000, 2_500, 5_000, 10_000)   # ₹, each range from its number up to the next


def _tally(trades: list[dict], k: str) -> dict:
    """How many of these trades ended in profit / in loss / at zero, what each side adds up to, and the prices they
    were entered at."""
    won = [t[k] for t in trades if t[k] > 0]
    lost = [t[k] for t in trades if t[k] < 0]
    prices = [t["price"] for t in trades if t.get("price")]
    return {
        "trades": len(trades), "wins": len(won), "losses": len(lost), "flat": len(trades) - len(won) - len(lost),
        "profit": round(sum(won), 2), "loss": round(sum(lost), 2), "pnl": round(sum(won) + sum(lost), 2),
        "best": round(max(won), 2) if won else None, "worst": round(min(lost), 2) if lost else None,
        "price": round(sum(prices) / len(prices), 2) if prices else None,
        "price_low": min(prices) if prices else None, "price_high": max(prices) if prices else None,
    }


def _price_bands(data: dict, basis: str) -> list[dict]:
    """The same counts per share-price range, by the price each trade was entered at (ranges without a trade are left
    out). `stocks_up` / `stocks_down`: the stocks whose trades in that range added up to a profit / a loss."""
    k = _key(basis)
    groups: dict[int, list[dict]] = defaultdict(list)
    for t in data["trades"]:
        if t.get("price"):
            groups[bisect.bisect_right(PRICE_BANDS, t["price"]) - 1].append(t)
    out = []
    for i, ts in sorted(groups.items()):
        per: dict[str, float] = defaultdict(float)
        for t in ts:
            per[t["symbol"]] += t[k]
        out.append({"from": PRICE_BANDS[i], "to": PRICE_BANDS[i + 1] if i + 1 < len(PRICE_BANDS) else None,
                    "stocks": len(per), "stocks_up": sum(1 for v in per.values() if round(v, 2) > 0),
                    "stocks_down": sum(1 for v in per.values() if round(v, 2) < 0), **_tally(ts, k)})
    return out


def _stocks(data: dict, basis: str) -> list[dict]:
    """Each stock: P&L, trades, and per day (days in profit / loss; every day a loss or every day a profit)."""
    k = _key(basis)
    per: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    own: dict[str, list[dict]] = defaultdict(list)
    for t in data["trades"]:
        per[t["symbol"]][t["day"]] += t[k]
        own[t["symbol"]].append(t)
    out = []
    for sym, days in per.items():
        vals = list(days.values())
        up = sum(1 for v in vals if v > 0)
        down = sum(1 for v in vals if v < 0)
        out.append({
            "symbol": sym,
            **_tally(own[sym], k),
            "days": len(vals),
            "days_up": up,
            "days_down": down,
            "always": "PROFIT" if up == len(vals) else "LOSS" if down == len(vals) else None,
            "by_day": {d: round(v, 2) for d, v in sorted(days.items())},
        })
    out.sort(key=lambda s: -s["pnl"])
    return out


def _summary(days: list[dict]) -> dict:
    logged = [d for d in days if d["logged"]]
    avg = lambda xs: round(sum(xs) / len(xs), 2) if xs else None  # noqa: E731
    half: dict[str, dict[str, int]] = defaultdict(lambda: {"high": 0, "low": 0})
    for d in logged:
        for kind in ("high", "low"):
            hh, mm = d[f"{kind}_at"].split(":")
            m = int(mm) // 30 * 30
            half[f"{hh}:{m:02d}"][kind] += 1
    return {
        "days": len(days),
        "logged_days": len(logged),
        "green": sum(1 for d in days if d["pnl"] > 0),
        "red": sum(1 for d in days if d["pnl"] < 0),
        "total": round(sum(d["pnl"] for d in days), 2),
        "trades": sum(d["trades"] for d in days),
        "best_day": max(days, key=lambda d: d["pnl"])["day"] if days else None,
        "worst_day": min(days, key=lambda d: d["pnl"])["day"] if days else None,
        "avg_high": avg([d["high"] for d in logged]),
        "avg_low": avg([d["low"] for d in logged]),
        "avg_close": avg([d["close"] for d in logged]),
        "avg_give_back": avg([d["high"] - d["close"] for d in logged]),
        "high_first": sum(1 for d in logged if d["first"] == "HIGH"),
        "highest": max((d["high"] for d in logged), default=None),
        "lowest": min((d["low"] for d in logged), default=None),
        "by_half_hour": [{"at": k, **v} for k, v in sorted(half.items())],
    }


def analyze(run_id: int, basis: str = "gross") -> dict | None:
    data = load(run_id)
    if data is None:
        return None
    days = _days(data, basis)
    return {"run": data["run"], "basis": _key(basis), "days": days, "stocks": _stocks(data, basis),
            "price_bands": _price_bands(data, basis), "totals": _tally(data["trades"], k=_key(basis)),
            "summary": _summary(days)}


def _parse_at(at: str | None) -> str | None:
    if not at:
        return None
    try:
        return dt.datetime.strptime(at.strip(), "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


def square_off(run_id: int, basis: str = "gross", target: float = 0, loss: float = 0, at: str | None = None,
               net_start: float = 0, net_keep: float = 70, net_start2: float = 0, net_keep2: float = 75) -> dict | None:
    """Every day stopped at the first logged minute whose P&L reaches the time, the target (≥), the loss limit
    (≤ −loss) or the profit safety net (once the day's best reached `net_start`, a fall to `net_keep` % of that best;
    `net_keep2` % once the best reached `net_start2`; the all-bots guard's own rule, `all_bots_guard.trail_floor`):
    that minute's P&L and the trades entered by then. A day without a minute log keeps its trades as they were.
    0 / blank = that rule off."""
    data = load(run_id)
    if data is None:
        return None
    k = _key(basis)
    idx = 1 if k == "gross" else 2
    at = _parse_at(at)
    target = max(0.0, float(target or 0))
    loss = max(0.0, float(loss or 0))
    net_start = max(0.0, float(net_start or 0))
    net_keep = min(100.0, max(1.0, float(net_keep or 70)))
    net_start2 = max(0.0, float(net_start2 or 0))
    net_keep2 = min(100.0, max(1.0, float(net_keep2 or 75)))
    rule = (net_start, net_keep, net_start2 if net_start2 > net_start else 0.0, net_keep2) if net_start else None
    by_day: dict[str, list[dict]] = defaultdict(list)
    for t in data["trades"]:
        by_day[t["day"]].append(t)
    rows = []
    for day in sorted(set(by_day) | set(data["curves"])):
        ts = by_day.get(day, [])
        actual = round(sum(t[k] for t in ts), 2)
        curve = data["curves"].get(day) or []
        hit, stop_at, pnl, peak = "END", None, actual, None
        if curve:
            for minute, *vals in curve:
                v = vals[idx - 1]
                peak = v if peak is None else max(peak, v)
                floor = all_bots_guard.trail_floor(peak, rule)
                why = ("TIME" if at and minute >= at else "TARGET" if target and v >= target
                       else "LOSS" if loss and v <= -loss else "NET" if floor is not None and v <= floor else None)
                if why:
                    hit, stop_at, pnl = why, minute, round(v, 2)
                    break
        kept = [t for t in ts if stop_at is None or (t["entry_at"] or "") <= stop_at]
        rows.append({"day": day, "hit": hit if curve else "NO_LOG", "at": stop_at, "pnl": pnl, "actual": actual,
                     "best": round(peak, 2) if peak is not None else None,
                     "trades": len(kept), "actual_trades": len(ts)})
    total = round(sum(r["pnl"] for r in rows), 2)
    actual = round(sum(r["actual"] for r in rows), 2)
    count = lambda h: sum(1 for r in rows if r["hit"] == h)  # noqa: E731
    return {
        "basis": k, "target": target, "loss": loss, "at": at,
        "net": {"start": net_start, "keep": net_keep, "start2": rule[2] if rule else 0.0, "keep2": net_keep2} if rule else None,
        "total": total, "actual": actual, "change": round(total - actual, 2),
        "trades": sum(r["trades"] for r in rows), "actual_trades": sum(r["actual_trades"] for r in rows),
        "green": sum(1 for r in rows if r["pnl"] > 0), "red": sum(1 for r in rows if r["pnl"] < 0),
        "hits": {h: count(h) for h in ("TARGET", "LOSS", "NET", "TIME", "END", "NO_LOG")},
        "days": rows,
    }


# ---- Auto calculate: the best square-off rules for this run (read-only) ------------------------------------------

BEST_PCTS = (25, 40, 50, 60, 75, 90)          # day highs / lows percentiles tried as targets / loss limits
NET_PCTS = (25, 50, 75)                       # day highs percentiles tried as the net's start
NET_KEEPS = (50, 60, 70, 80)                  # % of the day's best the net keeps
BEST_TIMES = ("10:00", "10:30", "11:00", "12:00", "13:00", "14:00", "15:00")
TOP = 10


def _nice(x: float) -> float:
    """A round rupee amount near x (500 / 1,000 / 5,000 steps by size), never 0 for a non-zero x."""
    a = abs(x)
    if a < 1:
        return 0.0
    step = 100 if a < 2_000 else 500 if a < 20_000 else 1_000 if a < 100_000 else 5_000
    return float(max(step, round(a / step) * step))


def _levels(values: list[float], pcts=BEST_PCTS) -> list[float]:
    import numpy as np

    vals = [v for v in values if v > 0]
    if not vals:
        return []
    return sorted({_nice(float(np.percentile(vals, p))) for p in pcts} - {0.0})


def best_rules(run_id: int, basis: str = "gross") -> dict | None:
    """Try every combination of day target, loss limit, profit safety net and time drawn from this run's own day highs
    and lows, on the minute P&L log, and rank them. Each combination is also judged on the first and second half of the
    run's days, so a rule that only helped on a few lucky days shows as such. Blocking."""
    import numpy as np

    data = load(run_id)
    if data is None:
        return None
    k = _key(basis)
    idx = 1 if k == "gross" else 2
    by_day: dict[str, list[dict]] = defaultdict(list)
    for t in data["trades"]:
        by_day[t["day"]].append(t)
    days = sorted(set(by_day) | set(data["curves"]))
    if not days:
        return {"basis": k, "days": 0, "logged_days": 0, "baseline": None, "best": [], "safest": [], "singles": {},
                "levels": {}, "answer": ["This run has no trades."]}
    half = len(days) // 2
    rows = []   # one per day: values, minutes, sorted entry minutes, actual, trades
    for i, day in enumerate(days):
        ts = by_day.get(day, [])
        actual = round(sum(t[k] for t in ts), 2)
        curve = data["curves"].get(day) or []
        vals = np.array([p[idx] for p in curve], dtype=float)
        mins = [p[0] for p in curve]
        entries = sorted((t["entry_at"] or "") for t in ts)
        rows.append({"day": day, "v": vals, "m": mins, "entries": entries, "actual": actual, "n": len(ts),
                     "second": i >= half, "logged": bool(curve)})
    logged = [r for r in rows if r["logged"]]
    highs = [float(r["v"].max()) for r in logged]
    lows = [-float(r["v"].min()) for r in logged]
    targets = [0.0] + _levels(highs)
    losses = [0.0] + _levels(lows)
    starts = _levels(highs, NET_PCTS)
    nets = [None] + [(s, keep) for s in starts for keep in NET_KEEPS]
    times = [None, *BEST_TIMES]
    big = 10 ** 9

    # First minute (index) each rule fires, per day, worked out once per rule value.
    def first(mask: np.ndarray) -> int:
        hit = np.flatnonzero(mask)
        return int(hit[0]) if hit.size else big

    for r in rows:
        v = r["v"]
        if not r["logged"]:
            continue
        peak = np.maximum.accumulate(v)
        trough = np.minimum.accumulate(v)
        r["t"] = {T: first(peak >= T) if T else big for T in targets}
        r["l"] = {L: first(trough <= -L) if L else big for L in losses}
        r["net"] = {}
        for n in nets:
            if n is None:
                r["net"][n] = big
                continue
            s, keep = n
            floor = np.where(peak >= s, peak * keep / 100.0, -np.inf)
            r["net"][n] = first(v <= floor)
        r["time"] = {tm: (next((j for j, m in enumerate(r["m"]) if m >= tm), big) if tm else big) for tm in times}

    def play(T, L, n, tm) -> dict:
        total = first_half = second_half = 0.0
        trades = green = red = 0
        worst = None
        for r in rows:
            if r["logged"]:
                j = min(r["t"][T], r["l"][L], r["net"][n], r["time"][tm])
                if j < big:
                    pnl = float(r["v"][j])
                    stop = r["m"][j]
                    count = bisect.bisect_right(r["entries"], stop)
                else:
                    pnl, count = r["actual"], r["n"]
            else:
                pnl, count = r["actual"], r["n"]
            total += pnl
            trades += count
            green += pnl > 0
            red += pnl < 0
            worst = pnl if worst is None else min(worst, pnl)
            if r["second"]:
                second_half += pnl
            else:
                first_half += pnl
        return {"target": T, "loss": L, "net_start": n[0] if n else 0.0, "net_keep": n[1] if n else 0.0,
                "at": tm, "total": round(total, 2), "trades": trades, "green": green,
                "red": red, "worst": round(worst or 0.0, 2), "first_half": round(first_half, 2), "second_half": round(second_half, 2),
                "rules": sum(1 for x in (T, L, n, tm) if x)}

    base = play(0.0, 0.0, None, None)
    results = []
    for T in targets:
        for L in losses:
            for n in nets:
                for tm in times:
                    out = play(T, L, n, tm)
                    out["gain"] = round(out["total"] - base["total"], 2)
                    # Holds up: better than as run in both halves of the days (not one lucky stretch).
                    out["holds"] = (out["first_half"] > base["first_half"] and out["second_half"] > base["second_half"])
                    results.append(out)
    # Best: holding up first, then P&L, then fewer rules.
    ranked = sorted(results, key=lambda x: (not x["holds"], -x["total"], x["rules"]))
    best = [x for x in ranked if x["rules"]][:TOP]
    safest = sorted((x for x in results if x["rules"] and x["total"] >= base["total"]),
                    key=lambda x: (-x["worst"], -x["total"], x["rules"]))[:5]

    def single(kind: str) -> dict | None:
        pick = [x for x in results if x["rules"] == 1 and {
            "target": x["target"], "loss": x["loss"], "net": x["net_start"], "time": x["at"]}[kind]]
        return max(pick, key=lambda x: x["total"]) if pick else None

    singles = {kind: single(kind) for kind in ("target", "loss", "net", "time")}
    high_first = sum(1 for r in logged if int(np.argmax(r["v"])) <= int(np.argmin(r["v"])))
    answer = _best_answer(base, best, singles, len(rows), len(logged), high_first, highs, lows)
    return {
        "basis": k, "days": len(rows), "logged_days": len(logged), "tried": len(results),
        "levels": {"targets": targets[1:], "losses": losses[1:], "net_starts": starts, "net_keeps": list(NET_KEEPS),
                   "times": list(BEST_TIMES)},
        "baseline": base, "best": best, "safest": safest, "singles": singles, "answer": answer,
    }


def _rs(v: float) -> str:
    sign = "−" if v < 0 else ""
    return f"{sign}₹{abs(v):,.0f}"


def _rule_words(x: dict) -> str:
    parts = []
    if x["target"]:
        parts.append(f"day target {_rs(x['target'])}")
    if x["loss"]:
        parts.append(f"loss limit {_rs(x['loss'])}")
    if x["net_start"]:
        parts.append(f"safety net from {_rs(x['net_start'])} keeping {x['net_keep']:.0f}%")
    if x["at"]:
        parts.append(f"square off at {x['at']}")
    return ", ".join(parts) or "no rule"


def _best_answer(base, best, singles, days, logged, high_first, highs, lows) -> list[str]:
    import numpy as np

    out = []
    if not logged:
        return ["This run has no minute-by-minute P&L log, so the rules cannot be tried on it."]
    out.append(f"As run: {_rs(base['total'])} over {days} days ({base['green']} green, {base['red']} red).")
    if highs and lows:
        out.append(
            f"A typical day reached {_rs(float(np.median(highs)))} at its best and {_rs(-float(np.median(lows)))} at its worst; "
            f"the best came before the worst on {high_first} of {logged} days."
        )
    if best:
        b = best[0]
        tag = "and it helped in both halves of the run" if b["holds"] else "but only in one half of the run, so treat it with care"
        out.append(f"Best found: {_rule_words(b)} → {_rs(b['total'])} ({_rs(b['gain'])} against as run), {tag}.")
    names = {"target": "a day target", "loss": "a loss limit", "net": "the profit safety net", "time": "a square-off time"}
    alone = sorted(((k, v) for k, v in singles.items() if v), key=lambda kv: -kv[1]["gain"])
    if alone:
        top_k, top_v = alone[0]
        if top_v["gain"] > 0:
            out.append(f"On its own, {names[top_k]} helps most: {_rule_words(top_v)} adds {_rs(top_v['gain'])}.")
        hurts = [names[k] for k, v in alone if v["gain"] <= 0]
        if hurts:
            out.append(f"No setting of {', '.join(hurts)} on its own beat the run as played.")
    if days < 15:
        out.append(f"Only {days} days: run more days before trusting these numbers.")
    return out


# ---- Stop loss × target grid from the day highs and lows (read-only) ---------------------------------------------

GRID_PCTS = (10, 20, 30, 40, 50, 60, 70, 80, 90)   # day highs / lows percentiles tried as targets / stop losses
GRID_MAX = 12                                      # typed levels kept per side
SPREAD_PCTS = (10, 25, 50, 75, 90)


def _typed(levels: list[float] | None) -> list[float] | None:
    if not levels:
        return None
    clean = sorted({round(abs(float(x)), 2) for x in levels if x and abs(float(x)) >= 1})
    return clean[:GRID_MAX] or None


def grid(run_id: int, basis: str = "gross", targets: list[float] | None = None,
         losses: list[float] | None = None) -> dict | None:
    """Every pair of day target and day stop loss (each day closed at the first logged minute whose P&L, closed +
    open, reaches +target or −stop), the levels taken from the run's own day highs and lows (`GRID_PCTS`) unless typed.
    Per pair: total, green / red days, worst day, trades and each half of the days. Also how often each level was
    reached and the spread of the day highs / lows. An estimate on the minute log, like the calculator. Blocking."""
    import numpy as np

    data = load(run_id)
    if data is None:
        return None
    k = _key(basis)
    idx = 1 if k == "gross" else 2
    by_day: dict[str, list[dict]] = defaultdict(list)
    for t in data["trades"]:
        by_day[t["day"]].append(t)
    days = sorted(set(by_day) | set(data["curves"]))
    half = len(days) // 2
    rows = []
    for i, day in enumerate(days):
        ts = by_day.get(day, [])
        curve = data["curves"].get(day) or []
        rows.append({"day": day, "v": np.array([p[idx] for p in curve], dtype=float), "m": [p[0] for p in curve],
                     "entries": sorted((t["entry_at"] or "") for t in ts), "actual": round(sum(t[k] for t in ts), 2),
                     "n": len(ts), "second": i >= half, "logged": bool(curve)})
    logged = [r for r in rows if r["logged"]]
    highs = [float(r["v"].max()) for r in logged]
    lows = [-float(r["v"].min()) for r in logged]
    tl = _typed(targets) or _levels(highs, GRID_PCTS)
    ll = _typed(losses) or _levels(lows, GRID_PCTS)
    big = 10 ** 9

    def first(mask) -> int:
        hit = np.flatnonzero(mask)
        return int(hit[0]) if hit.size else big

    for r in logged:
        peak = np.maximum.accumulate(r["v"])
        trough = np.minimum.accumulate(r["v"])
        r["t"] = {T: first(peak >= T) for T in tl}
        r["l"] = {L: first(trough <= -L) for L in ll}

    def play(T: float, L: float) -> dict:
        total = fh = sh = 0.0
        trades = green = red = tgt = stp = 0
        worst = None
        for r in rows:
            pnl, count = r["actual"], r["n"]
            if r["logged"]:
                jt = r["t"][T] if T else big
                jl = r["l"][L] if L else big
                j = min(jt, jl)
                if j < big:
                    pnl = float(r["v"][j])
                    count = bisect.bisect_right(r["entries"], r["m"][j])
                    if jl <= jt:   # the same minute counts as the stop: the cautious order
                        stp += 1
                    else:
                        tgt += 1
            total += pnl
            trades += count
            green += pnl > 0
            red += pnl < 0
            worst = pnl if worst is None else min(worst, pnl)
            if r["second"]:
                sh += pnl
            else:
                fh += pnl
        return {"target": T, "loss": L, "total": round(total, 2), "trades": trades, "green": green, "red": red,
                "worst": round(worst or 0.0, 2), "first_half": round(fh, 2), "second_half": round(sh, 2),
                "target_days": tgt, "stop_days": stp}

    base = play(0.0, 0.0)
    cells = []
    for L in [0.0, *ll]:
        for T in [0.0, *tl]:
            c = play(T, L)
            c["gain"] = round(c["total"] - base["total"], 2)
            c["holds"] = c["first_half"] > base["first_half"] and c["second_half"] > base["second_half"]
            cells.append(c)
    tried = [c for c in cells if c["target"] or c["loss"]]
    best = max(tried, key=lambda c: (c["holds"], c["total"]), default=None)
    safest = max((c for c in tried if c["total"] >= base["total"]), key=lambda c: (c["worst"], c["total"]), default=None)
    n = len(logged)
    reach = {
        "targets": [{"level": T, "days": sum(1 for h in highs if h >= T), "pct": round(100 * sum(1 for h in highs if h >= T) / n, 1) if n else 0}
                    for T in tl],
        "losses": [{"level": L, "days": sum(1 for x in lows if x >= L), "pct": round(100 * sum(1 for x in lows if x >= L) / n, 1) if n else 0}
                   for L in ll],
    }
    spread = [{"pct": p, "high": round(float(np.percentile(highs, p)), 2) if highs else None,
               "low": round(-float(np.percentile(lows, p)), 2) if lows else None} for p in SPREAD_PCTS]
    answer = _grid_answer(base, best, safest, len(rows), n, highs, lows)
    return {"basis": k, "days": len(rows), "logged_days": n, "targets": tl, "losses": ll, "typed": bool(_typed(targets) or _typed(losses)),
            "baseline": base, "cells": cells, "best": best, "safest": safest, "reach": reach, "spread": spread,
            "answer": answer}


def _grid_answer(base, best, safest, days, logged, highs, lows) -> list[str]:
    import numpy as np

    if not logged:
        return ["This run has no minute-by-minute P&L log, so the stop loss and target cannot be tried on it."]
    out = [f"As run: {_rs(base['total'])} over {days} days ({base['green']} green, {base['red']} red, worst day {_rs(base['worst'])})."]
    out.append(f"Half the days reached {_rs(float(np.median(highs)))} or more at their best and fell to "
               f"{_rs(-float(np.median(lows)))} or less at their worst.")
    if best:
        words = _rule_words({**best, "net_start": 0, "net_keep": 0, "at": None})
        tag = "and it helped in both halves of the run" if best["holds"] else "but not in both halves of the run, so treat it with care"
        out.append(f"Best pair: {words} → {_rs(best['total'])} ({_rs(best['gain'])} against as run), {tag}. "
                   f"Target hit on {best['target_days']} days, stop on {best['stop_days']}.")
    if safest and safest is not best:
        words = _rule_words({**safest, "net_start": 0, "net_keep": 0, "at": None})
        out.append(f"Smallest worst day without losing money against as run: {words} → worst day {_rs(safest['worst'])}, "
                   f"total {_rs(safest['total'])}.")
    if days < 15:
        out.append(f"Only {days} days: run more days before trusting these numbers.")
    return out


# ---- The best pair of every listed run (the Backtests list's "Best stop / target" column, read-only) ---------------

PAIR_V = 1              # raise it when the grid's arithmetic changes, so kept answers are worked out again
PAIR_BUDGET_SEC = 2.0   # one answer works out runs for about this long; the rest are "pending" and asked for again
PAIR_REST_SEC = 0.02    # a breath between two runs: the bots share this process
_PAIR_LOCK = threading.Lock()
_NO_LOG: dict[tuple[int, str], str] = {}   # runs without a minute log (memory only: a log can be copied in later)


def _pair_stamps(run_ids: list[int]) -> dict[int, str | None]:
    """What each run looked like when its pair was worked out; None while it plays (the numbers still move)."""
    with session_factory()() as db:
        runs = db.query(ReplayRun.id, ReplayRun.status, ReplayRun.days_done, ReplayRun.created_at).filter(ReplayRun.id.in_(run_ids)).all()
        rows = (
            db.query(TradeLog.run_id, func.count(TradeLog.id), func.count(TradeLog.exit_time), func.max(TradeLog.id))
            .filter(TradeLog.run_id.in_(run_ids))
            .group_by(TradeLog.run_id)
            .all()
        )
        live: dict[int, str | None] = {}
        for i in (x for x in run_ids if live_book.is_live(x)):
            run = live_book.find(db, i)
            if run is not None:
                n, top = db.query(func.count(TradeLog.id), func.max(TradeLog.id)).filter(
                    *live_book.trade_filter(i), TradeLog.exit_time.isnot(None)).one()
                live[int(i)] = None if run.status == "RUNNING" else f"{PAIR_V}|live|{run.end_date}|{n}|{top}"
    trades = {int(r[0]): (int(r[1] or 0), int(r[2] or 0), int(r[3] or 0)) for r in rows}
    return live | {
        int(i): None if status == "RUNNING" else f"{PAIR_V}|{made}|{status}|{done}|{'|'.join(map(str, trades.get(int(i), (0, 0, 0))))}"
        for i, status, done, made in runs
    }


def _pair(run_id: int, basis: str) -> dict | None:
    out = grid(run_id, basis)
    _CACHE.pop(run_id, None)   # a long list must not keep every run's curves in memory
    if out is None:
        return None
    best = out["best"]
    keep = ("target", "loss", "total", "gain", "holds", "target_days", "stop_days", "worst", "green", "red")
    return {"days": out["days"], "logged_days": out["logged_days"], "as_run": out["baseline"]["total"],
            "best": {k: best[k] for k in keep} if best and out["logged_days"] else None}


def best_pairs(run_ids: list[int], basis: str = "gross", budget: float = PAIR_BUDGET_SEC) -> dict:
    """Each run's best day stop loss + day target: the "Best pair" of its analysis page (`grid`), kept once worked out.
    `pairs` = the answers there are, `pending` = runs still to work out (ask again). A playing run is left out. Blocking."""
    k = _key(basis)
    ids = list(dict.fromkeys(int(i) for i in run_ids))
    stamps = {i: s for i, s in _pair_stamps(ids).items() if s} if ids else {}
    pairs: dict[int, dict] = {}

    def known() -> list[int]:
        kept = open_pnl_log.saved_best([i for i in stamps if i not in pairs], k)
        for i, (stamp, result) in kept.items():
            if stamp == stamps[i]:
                pairs[i] = result
        for i, stamp in stamps.items():
            if i not in pairs and _NO_LOG.get((i, k)) == stamp:
                pairs[i] = {"days": 0, "logged_days": 0, "as_run": 0.0, "best": None}
        return [i for i in ids if i in stamps and i not in pairs]

    todo = known()
    if todo and _PAIR_LOCK.acquire(timeout=budget):
        try:
            until = time.monotonic() + budget
            for i in known():   # another page may have worked some out while this one waited
                try:
                    result = _pair(i, k)
                except Exception:  # noqa: BLE001 - one odd run must not empty the whole column
                    log.exception("could not work out run %s's best stop / target", i)
                    result = None
                if result is None or not result["logged_days"]:
                    _NO_LOG[(i, k)] = stamps[i]
                    pairs[i] = result or {"days": 0, "logged_days": 0, "as_run": 0.0, "best": None}
                else:
                    open_pnl_log.save_best(i, k, stamps[i], result)
                    pairs[i] = result
                if time.monotonic() >= until:
                    break
                time.sleep(PAIR_REST_SEC)
        finally:
            _PAIR_LOCK.release()
    return {"basis": k, "pairs": pairs, "pending": [i for i in ids if i in stamps and i not in pairs]}
