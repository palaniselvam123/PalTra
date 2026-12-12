"""Stock-to-strategy router: which strategy suits which stock on which kind of day, measured on your own backtests.

Read-only. Nothing here arms, moves or orders anything: the page proposes, the owner presses the button (PAPER bots
only), and the move goes through the usual arm routes.

* **What each strategy made** (`observations`): every saved backtest run (`stock_leaders.all_runs`, the strategy is its
  settings' fingerprint) gives, for each stock and finished day it played, the P&L of the trades it **entered at or
  after the decision time** (`decide_at`, 09:45 by default: a stock moved then can only earn from then on). A plain
  run's stock that day with no trade is an observation of ₹0; a pick run (`scalp_pick`) counts only the stocks it
  traded that day. Several runs of the same strategy on one stock-day: the newest run's. Stopped-replay rows are left
  out.
* **Kind of day** (`day_kind`, per stock and day, from the stock's 1-minute candles in the shared day cache, never
  downloaded): `GAP` when the open is at least `GAP_PCT` from the previous session's close, else `TREND` when the
  morning to the decision time moved at least `TREND_MOVE_PCT` with efficiency (|net| ÷ path of the closes) at least
  `TREND_EFF`, else `CHOP`. No candles cached = `UNKNOWN`.
* **The estimate** (`Model.score`): a stock-strategy-kind's average day P&L pulled toward the stock-strategy average
  (all kinds) by n ÷ (n + `SHRINK`), which is itself pulled toward the strategy's average across all stocks; a
  strategy with fewer than `MIN_STOCK_DAYS` days on the stock is not a candidate. "Leave it flat" (₹0) is always a
  candidate, so a stock every strategy loses on is proposed for no bot.
* **Walk-forward** (`walk`): days in order; for each stock-day with at least two strategies observed, the router picks
  with only the days before it, and the pick is scored on that day against the strategy that was best overall
  (all stocks, all kinds) up to then, on the same stock-days where both are observed. Verdict `USE` only with at least
  `MIN_SCORED` scored days, a mean gain per day above 0 with a t-stat of at least `MIN_T`, and the gain positive in
  both halves of the days; else `NOT_YET` with why. Without `USE` the page still shows the proposals but no move button.
* **Proposals** (`propose`): for each stock armed on Bots 1-5, today's kind (from the bots' own candles once the
  decision time has passed, else not known: the stock's all-kinds estimate), the best strategy, the bots whose current
  settings play that strategy (`settings_snapshot` fingerprint; per-stock settings are not read), and the gain per day
  against the strategy of the bot it is on now.
"""
from __future__ import annotations

import datetime as dt
import logging
import math
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

import backtest_compare
import stock_leaders

log = logging.getLogger("strategy_router")

GAP_PCT = 1.0
TREND_MOVE_PCT = 0.4
TREND_EFF = 0.35
KINDS = ("GAP", "TREND", "CHOP", "UNKNOWN")
KIND_WORDS = {"GAP": "gap day", "TREND": "trending morning", "CHOP": "choppy morning", "UNKNOWN": "kind not known"}
SHRINK = 5.0
MIN_STOCK_DAYS = 3
MIN_SCORED = 20
MIN_T = 2.0
FLAT = "FLAT"
#: At most this many stock-days are read for their kind (each one opens a small cached file).
MAX_KIND_READS = 20000


def _time(raw: str) -> dt.time:
    try:
        h, m = (int(x) for x in str(raw).split(":")[:2])
        return dt.time(max(9, min(15, h)), max(0, min(59, m)))
    except (TypeError, ValueError):
        return dt.time(9, 45)


# ---- what each strategy made ---------------------------------------------------------------------------------------


@dataclass
class Data:
    """P&L per (strategy, stock, day), and the strategies' labels."""

    pnl: dict[tuple[str, str, str], float] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    runs: int = 0


def observations(runs: list[dict], trades: list[dict], decide_at: dt.time, basis: str = "gross",
                 start: str | None = None, end: str | None = None) -> Data:
    """`runs` from `stock_leaders.all_runs` (plus `symbols` and `pick`), `trades` with `entry_at` (HH:MM:SS)."""
    key = "net" if basis == "net" else "gross"
    by_id = {r["id"]: r for r in runs}
    cut = decide_at.strftime("%H:%M:%S")
    sums: dict[tuple[int, str, str], float] = defaultdict(float)
    for t in trades:
        run = by_id.get(t["run_id"])
        if run is None or t.get("exit_reason") == stock_leaders.STOPPED_REASON or not t.get("date"):
            continue
        if (t.get("entry_at") or "") < cut:
            continue
        sums[(t["run_id"], t["symbol"], t["date"])] += float(t[key])
    seen: dict[tuple[str, str, str], tuple[int, float]] = {}
    traded = defaultdict(set)
    for (rid, sym, day) in sums:
        traded[rid].add((sym, day))
    for t in trades:  # a trade entered before the decision time still marks the stock-day as played by a pick run
        if t["run_id"] in by_id and t.get("date"):
            traded[t["run_id"]].add((t["symbol"], t["date"]))
    for run in runs:
        days = set(backtest_compare.finished_days(run, set()))
        if start:
            days = {d for d in days if d >= start}
        if end:
            days = {d for d in days if d <= end}
        if not days:
            continue
        if run.get("pick") or not run.get("symbols"):
            played = {(s, d) for (s, d) in traded[run["id"]] if d in days}
        else:
            played = {(s, d) for s in run["symbols"] for d in days}
        for sym, day in played:
            k = (run["strategy"], sym, day)
            value = sums.get((run["id"], sym, day), 0.0)
            if k not in seen or run["id"] > seen[k][0]:
                seen[k] = (run["id"], value)
    out = Data(runs=len(runs))
    out.pnl = {k: v for k, (_rid, v) in seen.items()}
    out.labels = {r["strategy"]: r["strategy_label"] for r in runs}
    return out


def load(decide_at: dt.time, basis: str = "gross", start: str | None = None, end: str | None = None) -> Data:
    """Every saved run's observations. Blocking DB read."""
    from database import session_factory
    from models import ReplayRun, TradeLog

    runs = stock_leaders.all_runs()
    with session_factory()() as db:
        extra = {
            int(r.id): ([s.upper() for s in (r.symbols or "").split(",") if s],
                        bool(backtest_compare._settings(r.settings).get("scalp_pick")))
            for r in db.query(ReplayRun.id, ReplayRun.symbols, ReplayRun.settings).all()
        }
        ids = [r["id"] for r in runs]
        rows = (
            db.query(TradeLog.run_id, TradeLog.symbol, TradeLog.date, TradeLog.entry_time, TradeLog.gross_pnl,
                     TradeLog.net_pnl, TradeLog.exit_reason)
            .filter(TradeLog.run_id.in_(ids), TradeLog.exit_price.isnot(None))
            .all()
        ) if ids else []
    for r in runs:
        r["symbols"], r["pick"] = extra.get(r["id"], ([], False))
    trades = [
        {"run_id": int(r[0]), "symbol": (r[1] or "").upper(), "date": r[2],
         "entry_at": r[3].strftime("%H:%M:%S") if r[3] else "", "gross": float(r[4] or 0.0),
         "net": float(r[5] if r[5] is not None else (r[4] or 0.0)), "exit_reason": r[6] or ""}
        for r in rows
    ]
    return observations(runs, trades, decide_at, basis, start, end)


# ---- kind of day ---------------------------------------------------------------------------------------------------


def day_kind(day_bars, prev_close: float | None, decide_at: dt.time) -> tuple[str, dict]:
    """The kind of a stock's day from its 1-minute candles up to the decision time (`day_bars`: ts epoch seconds,
    open, close; IST session) and the previous session's close."""
    if day_bars is None or len(day_bars) == 0:
        return "UNKNOWN", {}
    ts = day_bars["ts"].to_numpy(dtype="int64")
    from strategy_lab import IST

    first = dt.datetime.fromtimestamp(int(ts[0]), IST)
    cut = int(dt.datetime.combine(first.date(), decide_at, tzinfo=IST).timestamp())
    keep = ts < cut
    if keep.sum() < 3:
        return "UNKNOWN", {}
    closes = day_bars["close"].to_numpy(dtype="float64")[keep]
    open_ = float(day_bars["open"].to_numpy(dtype="float64")[0])
    if open_ <= 0:
        return "UNKNOWN", {}
    gap = (open_ / prev_close - 1) * 100 if prev_close and prev_close > 0 else None
    move = (closes[-1] / open_ - 1) * 100
    path = float(np.abs(np.diff(np.concatenate([[open_], closes]))).sum())
    eff = abs(closes[-1] - open_) / path if path > 0 else 0.0
    info = {"gap_pct": None if gap is None else round(gap, 2), "move_pct": round(move, 2), "eff": round(eff, 2)}
    if gap is not None and abs(gap) >= GAP_PCT:
        return "GAP", info
    if abs(move) >= TREND_MOVE_PCT and eff >= TREND_EFF:
        return "TREND", info
    return "CHOP", info


def kinds_from_cache(stock_days: set[tuple[str, str]], decide_at: dt.time) -> dict[tuple[str, str], str]:
    """Each stock-day's kind from the day cache (read only; a day not cached is UNKNOWN). Blocking file reads."""
    import strategy_lab

    by_stock: dict[str, list[str]] = defaultdict(list)
    for sym, day in sorted(stock_days)[:MAX_KIND_READS]:
        by_stock[sym].append(day)
    today = dt.datetime.now(strategy_lab.IST).date()
    out: dict[tuple[str, str], str] = {}
    for sym, days in by_stock.items():
        dates = sorted(dt.date.fromisoformat(d) for d in days)
        wanted = [dates[0] - dt.timedelta(days=i) for i in range(7, 0, -1)]
        span = (dates[-1] - dates[0]).days + 1
        wanted += [dates[0] + dt.timedelta(days=i) for i in range(span)]
        try:
            parts, _missing = strategy_lab._read_cached_days(sym, wanted, today)
        except Exception:  # noqa: BLE001
            log.exception("could not read %s's cached candles", sym)
            parts = {}
        prev_close = None
        for day in sorted(parts):
            bars = parts[day]
            if day.isoformat() in days:
                out[(sym, day.isoformat())] = day_kind(bars, prev_close, decide_at)[0]
            if bars is not None and len(bars):
                prev_close = float(bars["close"].iloc[-1])
    for sym, days in by_stock.items():
        for d in days:
            out.setdefault((sym, d), "UNKNOWN")
    return out


# ---- the model -----------------------------------------------------------------------------------------------------


class Model:
    """Shrunk averages of day P&L per strategy, stock and kind, from the observations given."""

    def __init__(self, rows: list[tuple[str, str, str, float]]):
        # rows: (strategy, stock, kind, pnl)
        self.g = defaultdict(lambda: [0.0, 0])
        self.sg = defaultdict(lambda: [0.0, 0])
        self.sgk = defaultdict(lambda: [0.0, 0])
        for strat, sym, kind, pnl in rows:
            for table, key in ((self.g, strat), (self.sg, (sym, strat)), (self.sgk, (sym, strat, kind))):
                table[key][0] += pnl
                table[key][1] += 1

    def strategies(self, symbol: str) -> list[str]:
        return [s for (sym, s), (_t, n) in self.sg.items() if sym == symbol and n >= MIN_STOCK_DAYS]

    def score(self, symbol: str, strat: str, kind: str | None) -> tuple[float, int]:
        """(estimated ₹ a day, days behind it on this stock) for a strategy on a stock on a kind of day."""
        gt, gn = self.g.get(strat, (0.0, 0))
        g_mean = gt / gn if gn else 0.0
        st, sn = self.sg.get((symbol, strat), (0.0, 0))
        s_mean = (st + SHRINK * g_mean) / (sn + SHRINK)
        if kind is None or kind == "UNKNOWN":
            return s_mean, sn
        kt, kn = self.sgk.get((symbol, strat, kind), (0.0, 0))
        return (kt + SHRINK * s_mean) / (kn + SHRINK), kn

    def pick(self, symbol: str, kind: str | None) -> tuple[str, float, int]:
        """The best strategy for a stock on a kind of day, or FLAT when none is expected to make money."""
        best = (FLAT, 0.0, 0)
        for strat in self.strategies(symbol):
            est, n = self.score(symbol, strat, kind)
            if est > best[1]:
                best = (strat, est, n)
        return best

    def global_best(self) -> str | None:
        best, top = None, -math.inf
        for strat, (t, n) in self.g.items():
            if n >= MIN_STOCK_DAYS and t / n > top:
                best, top = strat, t / n
        return best


# ---- walk-forward ---------------------------------------------------------------------------------------------------


def walk(data: Data, kinds: dict[tuple[str, str], str]) -> dict:
    """Pick each stock-day with only earlier days, score it against the strategy best overall up to then."""
    by_day: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
    for (strat, sym, day), pnl in data.pnl.items():
        by_day[day].append((strat, sym, pnl))
    days = sorted(by_day)
    history: list[tuple[str, str, str, float]] = []
    scored = []
    model = Model([])
    for day in days:
        if history:
            model = Model(history)
        per_stock: dict[str, dict[str, float]] = defaultdict(dict)
        for strat, sym, pnl in by_day[day]:
            per_stock[sym][strat] = pnl
        base = model.global_best() if history else None
        for sym, got in per_stock.items():
            if len(got) < 2 or base is None or base not in got:
                continue
            kind = kinds.get((sym, day), "UNKNOWN")
            pick, est, _n = model.pick(sym, kind)
            if pick != FLAT and pick not in got:
                continue
            mine = 0.0 if pick == FLAT else got[pick]
            scored.append({
                "day": day, "symbol": sym, "kind": kind, "pick": pick, "pick_pnl": round(mine, 2),
                "base": base, "base_pnl": round(got[base], 2), "best_pnl": round(max(max(got.values()), 0.0), 2),
                "avg_pnl": round(float(np.mean(list(got.values()))), 2),
            })
        for strat, sym, pnl in by_day[day]:
            history.append((strat, sym, kinds.get((sym, day), "UNKNOWN"), pnl))
    return _verdict(scored)


def _verdict(scored: list[dict]) -> dict:
    n = len(scored)
    diff = np.array([s["pick_pnl"] - s["base_pnl"] for s in scored]) if n else np.array([])
    out = {
        "scored": n,
        "router": round(sum(s["pick_pnl"] for s in scored), 2),
        "base": round(sum(s["base_pnl"] for s in scored), 2),
        "average": round(sum(s["avg_pnl"] for s in scored), 2),
        "hindsight": round(sum(s["best_pnl"] for s in scored), 2),
        "flat_picks": sum(1 for s in scored if s["pick"] == FLAT),
        "rows": scored[-400:],
    }
    if n < MIN_SCORED:
        out.update(verdict="NOT_YET", why=f"only {n} stock-day(s) could be scored; it needs {MIN_SCORED}. Backtest the "
                   "same stocks and days with two or more strategies (bots) to give it more.", t=None, halves=None)
        return out
    mean = float(diff.mean())
    sd = float(diff.std(ddof=1)) if n > 1 else 0.0
    t = mean / (sd / math.sqrt(n)) if sd > 0 else (math.inf if mean > 0 else 0.0)
    days = sorted({s["day"] for s in scored})
    mid = days[len(days) // 2] if days else ""
    first = sum(s["pick_pnl"] - s["base_pnl"] for s in scored if s["day"] < mid)
    second = sum(s["pick_pnl"] - s["base_pnl"] for s in scored if s["day"] >= mid)
    out.update(t=None if not math.isfinite(t) else round(t, 2), halves=[round(first, 2), round(second, 2)],
               gain_per_day=round(mean, 2))
    if mean > 0 and t >= MIN_T and first > 0 and second > 0:
        out.update(verdict="USE", why=(f"on {n} stock-days it never saw, its picks made ₹{mean:,.0f} a stock-day more "
                                       "than always using the strategy best overall, in both halves of the days."))
    elif mean <= 0:
        out.update(verdict="NOT_YET", why="its picks did no better than always using the strategy best overall.")
    elif first <= 0 or second <= 0:
        out.update(verdict="NOT_YET", why="it did better in one half of the days only: it may have learned noise.")
    else:
        out.update(verdict="NOT_YET", why=f"it did better, but not clearly (t = {t:.1f}, needs {MIN_T:g}).")
    return out


# ---- proposals -----------------------------------------------------------------------------------------------------


def bot_strategies(configs: dict[int, dict]) -> dict[int, str]:
    """Bot number → the fingerprint of its settings now (`configs`: bot → settings snapshot)."""
    return {b: stock_leaders.fingerprint(s) for b, s in configs.items()}


def propose(model: Model, labels: dict[str, str], armed: dict[str, list[int]], bot_strat: dict[int, str],
            bot_modes: dict[int, str], today_kind: dict[str, str]) -> list[dict]:
    """Where each armed stock should go. `armed`: stock → bots it is armed on."""
    out = []
    for sym in sorted(armed):
        kind = today_kind.get(sym)
        pick, est, n = model.pick(sym, kind)
        on = armed[sym]
        now_rows = []
        for b in on:
            strat = bot_strat.get(b)
            score, sn = model.score(sym, strat, kind) if strat and (sym, strat) in model.sg else (None, 0)
            now_rows.append({"bot": b, "strategy": strat, "label": labels.get(strat or "", "not backtested"),
                             "estimate": None if score is None else round(score, 2), "days": sn})
        targets = [b for b, s in bot_strat.items() if s == pick] if pick != FLAT else []
        current = max((r["estimate"] for r in now_rows if r["estimate"] is not None), default=None)
        gain = None if current is None else round(est - current, 2)
        if pick == FLAT:
            action = "UNARM" if current is not None and current < 0 else "KEEP"
        elif any(b in targets for b in on):
            action = "KEEP"
        elif targets:
            action = "MOVE"
        else:
            action = "NO_BOT"
        out.append({
            "symbol": sym, "kind": kind or "UNKNOWN", "on": now_rows, "pick": pick,
            "pick_label": "Leave it flat" if pick == FLAT else labels.get(pick, pick), "estimate": round(est, 2),
            "days": n, "targets": targets, "target_modes": {b: bot_modes.get(b, "PAPER") for b in targets},
            "gain": gain, "action": action,
        })
    out.sort(key=lambda r: (r["action"] not in ("MOVE", "UNARM"), -(r["gain"] or 0)))
    return out


def summarize_strategies(model: Model, labels: dict[str, str], bot_strat: dict[int, str]) -> list[dict]:
    rows = []
    for strat, (t, n) in model.g.items():
        rows.append({"strategy": strat, "label": labels.get(strat, strat), "stock_days": n,
                     "per_day": round(t / n, 2) if n else 0.0, "total": round(t, 2),
                     "bots": sorted(b for b, s in bot_strat.items() if s == strat)})
    rows.sort(key=lambda r: -r["per_day"])
    return rows


def run(decide_at: str = "09:45", basis: str = "gross", start: str | None = None, end: str | None = None,
        configs: dict[int, dict] | None = None, modes: dict[int, str] | None = None,
        armed: dict[str, list[int]] | None = None, today: dict[str, str] | None = None) -> dict:
    """The whole report. Blocking (DB and cached candle files)."""
    at = _time(decide_at)
    data = load(at, basis, start, end)
    stock_days = {(sym, day) for (_s, sym, day) in data.pnl}
    kinds = kinds_from_cache(stock_days, at)
    check = walk(data, kinds)
    model = Model([(s, sym, kinds.get((sym, day), "UNKNOWN"), p) for (s, sym, day), p in data.pnl.items()])
    bot_strat = bot_strategies(configs or {})
    kind_counts: dict[str, int] = defaultdict(int)
    for k in kinds.values():
        kind_counts[k] += 1
    proposals = propose(model, data.labels, armed or {}, bot_strat, modes or {}, today or {})
    return {
        "decide_at": at.strftime("%H:%M"), "basis": "net" if basis == "net" else "gross",
        "runs": data.runs, "observations": len(data.pnl), "stocks": len({s for (s, _d) in stock_days}),
        "days": len({d for (_s, d) in stock_days}), "kinds": dict(kind_counts),
        "check": check, "strategies": summarize_strategies(model, data.labels, bot_strat),
        "bots": [{"bot": b, "strategy": s, "label": data.labels.get(s, "not backtested with these settings"),
                  "mode": (modes or {}).get(b, "PAPER")} for b, s in sorted(bot_strat.items())],
        "proposals": proposals, "can_move": check.get("verdict") == "USE",
    }
