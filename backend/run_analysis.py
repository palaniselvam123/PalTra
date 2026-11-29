"""One backtest run, looked at closely (read-only; the run analysis page, owner's request).

Day by day and stock by stock P&L, each day's highest and lowest P&L (closed + open, from the run's minute P&L log,
`open_pnl_log.replay_points`), the stocks that lost (or made money) on every day they were traded, and an auto
square-off calculator: with a day profit target, a day loss limit and / or a time, every day stops at the first logged
minute that reaches one, keeping that minute's P&L (closed trades plus the open ones at that minute's price) and only
the trades entered by then. An estimate on the one-minute log, not a replay. Nothing here orders, arms or changes a run.
"""
from __future__ import annotations

import datetime as dt
import time
from collections import defaultdict

from database import session_factory
from models import ReplayRun, TradeLog
import all_bots_guard
import open_pnl_log

STOPPED_REASON = "REPLAY_STOPPED"   # rows closed by a Stop, not by the strategy (left out, like the comparison)
CACHE_SEC = 30
_CACHE: dict[int, tuple[float, dict]] = {}


def _hhmm(t: dt.datetime | None) -> str | None:
    return t.strftime("%H:%M") if t is not None else None


def _minute(stamp: str) -> str:
    text = str(stamp or "")
    return text.split("T", 1)[1][:5] if "T" in text else text[:5]


def load(run_id: int) -> dict | None:
    """The run, its closed trades and each day's minute curve (gross and net). Cached briefly. Blocking."""
    hit = _CACHE.get(run_id)
    if hit and time.monotonic() - hit[0] < CACHE_SEC:
        return hit[1]
    with session_factory()() as db:
        run = db.get(ReplayRun, run_id)
        if run is None:
            return None
        rows = (
            db.query(TradeLog)
            .filter(TradeLog.run_id == run_id, TradeLog.exit_time.isnot(None))
            .order_by(TradeLog.entry_time, TradeLog.id)
            .all()
        )
        meta = {"id": run.id, "start_date": run.start_date, "end_date": run.end_date, "status": run.status,
                "symbols": [s for s in (run.symbols or "").split(",") if s]}
    trades = [
        {
            "day": r.date,
            "symbol": r.symbol,
            "side": r.direction,
            "qty": r.qty,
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
        for d in open_pnl_log.replay_days(run_id):
            pts = open_pnl_log.replay_points(run_id, d["day"])
            # The log keeps "2026-11-17T09:20"; the page and the calculator read the time of day.
            curves[d["day"]] = [(_minute(p["t"]), float(p["total_gross"]), float(p["total_net"])) for p in pts]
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


def _stocks(data: dict, basis: str) -> list[dict]:
    """Each stock: P&L, trades, and per day (days in profit / loss; every day a loss or every day a profit)."""
    k = _key(basis)
    per: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    count: dict[str, int] = defaultdict(int)
    wins: dict[str, int] = defaultdict(int)
    for t in data["trades"]:
        per[t["symbol"]][t["day"]] += t[k]
        count[t["symbol"]] += 1
        wins[t["symbol"]] += t[k] > 0
    out = []
    for sym, days in per.items():
        vals = list(days.values())
        up = sum(1 for v in vals if v > 0)
        down = sum(1 for v in vals if v < 0)
        out.append({
            "symbol": sym,
            "pnl": round(sum(vals), 2),
            "trades": count[sym],
            "wins": wins[sym],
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
