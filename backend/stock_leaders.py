"""Best stocks across backtests (read-only; owner's request: compare every backtest and pick the stocks that do well
on all the days, filtered by dates and strategy).

Every saved backtest run (`ReplayRun`) and its closed trades (`TradeLog.run_id`) are read; nothing is replayed,
changed or ordered. Filters: trade dates (From / To), bots, strategies, where the run came from (`run_source`), starred
runs only, or picked run ids.

**Strategy** (`fingerprint`): a run's strategy is the settings it played with: every snapshot field
(`strategy_engine.SNAPSHOT_FIELDS`) that is in use (`backtest_compare.in_use`: a trailing-stop number under the ATR stop
does not count; a field a run saved before it existed reads as its column default), minus the quantity and the bot's
name. Runs with the same strategy share one id and a plain label ("SMA cross · 5-min · ATR stop").

**Counting** (`analyze`): only days a run finished (`backtest_compare.finished_days`) and no trade closed flat by Stop
(`REPLAY_STOPPED`). The same stock on the same day played by several runs of one strategy counts once: the newest run's
(a re-run replaces the older result, like the stock ranking). Different strategies count apart, so a stock tested with
two strategies has two stock-days for that day. Per stock: trades, winning trades, days, green days, P&L, per trade /
day, average return per trade in % of qty × entry price (comparable across sizes), profit factor, best / worst day,
the longest run of red days, in how many runs and strategies it made money, its day-by-day P&L, and a verdict
(`stock_rank._verdict`: STRONG / GOOD / WEAK / AVOID / FEW) plus `steady` (made money in every run and strategy that
traded it, on at least `STEADY_MIN_RUNS` runs).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import statistics

import backtest_compare
import run_source
import stock_rank

STOPPED_REASON = backtest_compare.STOPPED_REASON
#: Settings that are bookkeeping, not strategy (the quantity changes the ₹, not the trades).
NOT_STRATEGY = {"qty", "bot_name", "trade_symbols", "trade_sources"} | backtest_compare.SKIP_KEYS
STEADY_MIN_RUNS = 2
MAX_DAILY = 200  # day-by-day points sent per stock

ENTRY_WORDS = {
    "SMA": "SMA cross",
    "COLOUR": "Candle colour",
    "PATTERN": "Candle patterns",
    "FLOW": "Executed volume",
    "NTH_CANDLE": "Second candle",
}


def _norm(value):
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, str):
        return value.strip().upper()
    return value


def fingerprint(settings: dict) -> str:
    """A short id for the strategy a run played (same settings in use → same id)."""
    from strategy_engine import SNAPSHOT_FIELDS

    picked = {}
    for key in SNAPSHOT_FIELDS:
        if key in NOT_STRATEGY:
            continue
        value = backtest_compare._setting_value(settings, key)
        if value is None or not backtest_compare.in_use(key, settings):
            continue
        picked[key] = _norm(value)
    raw = json.dumps(picked, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:10]


def strategy_label(settings: dict) -> str:
    """Plain words for a strategy: entry, candle, Heikin Ashi, stop."""
    v = lambda k: backtest_compare._setting_value(settings, k)  # noqa: E731
    mode = str(v("entry_mode") or "SMA").upper()
    parts = [ENTRY_WORDS.get(mode, mode.title())]
    if mode == "SMA":
        parts[0] = f"SMA {v('sma_fast') or 9}/{v('sma_slow') or 21} cross"
    candle = v("pattern_tf") if mode in ("COLOUR", "PATTERN") else v("candle_minutes")
    if candle:
        parts.append(f"{int(candle)}-min")
    if v("ha_colours"):
        parts.append("Heikin Ashi")
    if v("use_stop"):
        parts.append(f"{str(v('stop_type') or 'ATR').upper().replace('_', ' ')} stop")
    else:
        parts.append("no stop")
    return " · ".join(parts)


def _run_row(run, settings: dict) -> dict:
    days = [d for d in (run.days or "").split(",") if d]
    return {
        "id": int(run.id),
        "status": run.status,
        "start_date": run.start_date,
        "end_date": run.end_date,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "days": days,
        "days_done": int(run.days_done or 0),
        "bot": int(settings.get("bot") or 1),
        "source": run_source.describe(settings),
        "favorite": bool(settings.get("favorite")),
        "note": settings.get("run_note") if isinstance(settings.get("run_note"), str) else "",
        "strategy": fingerprint(settings),
        "strategy_label": strategy_label(settings),
    }


def all_runs() -> list[dict]:
    """Every saved backtest run, light (no trades), newest first. Blocking DB read."""
    from database import session_factory
    from models import ReplayRun

    with session_factory()() as db:
        runs = db.query(ReplayRun).order_by(ReplayRun.id.desc()).all()
        return [_run_row(r, backtest_compare._settings(r.settings)) for r in runs]


def live_runs(book: str) -> list[dict]:
    """The bots' own trades (NSE live, practice, research) as one "run" per bot, so the page ranks the stocks they really
    traded (owner's request: the backtest tools for NSE live too). Ids -1..-5 (-6 = the research desk)."""
    from sqlalchemy import func

    import live_book
    from database import session_factory
    from models import TradeLog

    book = str(book).upper()
    if book not in live_book.BOOK_CODE:
        raise ValueError("book must be LIVE, PAPER or RESEARCH")
    with session_factory()() as db:
        found = (
            db.query(TradeLog.bot, TradeLog.date)
            .filter(TradeLog.mode == book, TradeLog.run_id.is_(None), TradeLog.exit_price.isnot(None))
            .group_by(TradeLog.bot, TradeLog.date).order_by(func.min(TradeLog.date)).all()
        )
    days: dict[int, set[str]] = {}
    for bot, day in found:
        days.setdefault(6 if book == "RESEARCH" else int(bot or 1), set()).add(day)
    out = []
    for bot, got in sorted(days.items()):
        name = live_book.BOOK_WORD[book] if book == "RESEARCH" else f"Bot {bot} {live_book.BOOK_WORD[book]}"
        ordered = sorted(d for d in got if d)
        out.append({"id": -bot, "status": "LIVE_BOOK", "start_date": ordered[0], "end_date": ordered[-1], "created_at": None,
                    "days": ordered, "days_done": len(ordered), "bot": bot, "source": run_source.describe({"book": book}),
                    "favorite": False, "note": "", "strategy": f"{book}-{bot}", "strategy_label": name})
    return out


def load_live_trades(book: str, runs: list[dict]) -> list[dict]:
    """Closed trades of the picked bots' own book, in `load_trades`' shape. Blocking DB read."""
    if not runs:
        return []
    from database import session_factory
    from models import TradeLog

    picked = {r["bot"] for r in runs}
    with session_factory()() as db:
        rows = db.query(TradeLog).filter(TradeLog.mode == str(book).upper(), TradeLog.run_id.is_(None),
                                         TradeLog.exit_price.isnot(None)).all()
        out = []
        for t in rows:
            bot = 6 if str(book).upper() == "RESEARCH" else int(t.bot or 1)
            if bot in picked:
                out.append(_trade_row(t, -bot))
        return out


def options(runs: list[dict]) -> dict:
    """The filter choices: strategies (with their runs and days), bots, sources, the dates covered."""
    strategies: dict[str, dict] = {}
    sources: dict[str, str] = {}
    first = last = None
    for r in runs:
        s = strategies.setdefault(r["strategy"], {"id": r["strategy"], "label": r["strategy_label"], "runs": 0, "days": set(),
                                                  "run_ids": [], "bots": set(), "starred": False, "newest": None})
        s["runs"] += 1
        s["days"].update(r["days"][: r["days_done"]])
        s["run_ids"].append(r["id"])
        s["bots"].add(r["bot"])
        s["starred"] = s["starred"] or r["favorite"]
        if r["created_at"] and (s["newest"] is None or r["created_at"] > s["newest"]):
            s["newest"] = r["created_at"]
        code = (r["source"] or {}).get("code") or "replay"
        sources.setdefault(code, (r["source"] or {}).get("label") or code)
        for d in (r["start_date"], r["end_date"]):
            if d:
                first = d if first is None or d < first else first
                last = d if last is None or d > last else last
    # Two different strategies with the same plain label get "#2", "#3".
    seen: dict[str, int] = {}
    out = []
    for s in sorted(strategies.values(), key=lambda x: -x["runs"]):
        n = seen[s["label"]] = seen.get(s["label"], 0) + 1
        days = sorted(s["days"])
        out.append({"id": s["id"], "label": s["label"] + (f" #{n}" if n > 1 else ""), "base": s["label"], "version": n,
                    "runs": s["runs"], "days": len(days), "first_day": days[0] if days else None,
                    "last_day": days[-1] if days else None, "run_ids": sorted(s["run_ids"], reverse=True)[:6],
                    "bots": sorted(s["bots"]), "starred": s["starred"], "newest": s["newest"]})
    return {
        "strategies": out,
        "bots": sorted({r["bot"] for r in runs}),
        "sources": [{"code": k, "label": v} for k, v in sorted(sources.items(), key=lambda kv: kv[1])],
        "first": first,
        "last": last,
    }


def pick_runs(runs: list[dict], *, start: str | None = None, end: str | None = None, bots: list[int] | None = None,
              strategies: list[str] | None = None, sources: list[str] | None = None, run_ids: list[int] | None = None,
              starred: bool = False) -> list[dict]:
    """The runs the filters keep (a run counts when it played any day inside the dates)."""
    out = []
    for r in runs:
        if run_ids and r["id"] not in run_ids:
            continue
        if bots and r["bot"] not in bots:
            continue
        if strategies and r["strategy"] not in strategies:
            continue
        if sources and ((r["source"] or {}).get("code") or "replay") not in sources:
            continue
        if starred and not r["favorite"]:
            continue
        if start and (r["end_date"] or "") < start:
            continue
        if end and (r["start_date"] or "") > end:
            continue
        out.append(r)
    return out


def load_trades(run_ids: list[int]) -> list[dict]:
    """Closed trades of these runs. Blocking DB read."""
    if not run_ids:
        return []
    from database import session_factory
    from models import TradeLog

    with session_factory()() as db:
        rows = db.query(TradeLog).filter(TradeLog.run_id.in_(run_ids), TradeLog.exit_price.isnot(None)).all()
        return [_trade_row(t, int(t.run_id)) for t in rows]


def _trade_row(t, run_id: int) -> dict:
    return {"run_id": run_id, "symbol": (t.symbol or "").upper(), "date": t.date, "gross": float(t.gross_pnl or 0.0),
            "net": float(t.net_pnl if t.net_pnl is not None else (t.gross_pnl or 0.0)),
            "entry_price": t.entry_price, "qty": t.qty, "exit_reason": t.exit_reason or ""}


def _red_streak(days: dict[str, float]) -> int:
    best = cur = 0
    for d in sorted(days):
        cur = cur + 1 if days[d] < 0 else 0
        best = max(best, cur)
    return best


def analyze(runs: list[dict], trades: list[dict], *, start: str | None = None, end: str | None = None,
            basis: str = "gross", min_days: int = 0) -> dict:
    """One row per stock over the picked runs' trades (see the module notes), best first."""
    by_id = {r["id"]: r for r in runs}
    done = {r["id"]: set(backtest_compare.finished_days(r, set())) if r["days"] else None for r in runs}
    key = "net" if basis == "net" else "gross"
    kept = []
    for t in trades:
        run = by_id.get(t["run_id"])
        if run is None or t["exit_reason"] == STOPPED_REASON or not t["date"]:
            continue
        if start and t["date"] < start or end and t["date"] > end:
            continue
        finished = done[t["run_id"]]
        if finished is not None and t["date"] not in finished:
            continue
        kept.append({**t, "strategy": run["strategy"]})
    # One result per (strategy, stock, day): the newest run's.
    newest: dict[tuple, int] = {}
    for t in kept:
        k = (t["strategy"], t["symbol"], t["date"])
        newest[k] = max(newest.get(k, t["run_id"]), t["run_id"])
    by_stock: dict[str, list[dict]] = {}
    for t in kept:
        if t["run_id"] == newest[(t["strategy"], t["symbol"], t["date"])]:
            by_stock.setdefault(t["symbol"], []).append(t)

    rows = []
    for symbol, ts in by_stock.items():
        pnl = [t[key] for t in ts]
        days: dict[str, float] = {}
        per_run: dict[int, float] = {}
        per_strategy: dict[str, float] = {}
        for t in ts:
            days[t["date"]] = days.get(t["date"], 0.0) + t[key]
            per_run[t["run_id"]] = per_run.get(t["run_id"], 0.0) + t[key]
            per_strategy[t["strategy"]] = per_strategy.get(t["strategy"], 0.0) + t[key]
        if len(days) < min_days:
            continue
        rets = [t[key] / (float(t["entry_price"]) * abs(int(t["qty"]))) * 100 for t in ts if t.get("entry_price") and t.get("qty")]
        won, lost = sum(p for p in pnl if p > 0), -sum(p for p in pnl if p < 0)
        green = sum(1 for v in days.values() if v > 0)
        row = {
            "symbol": symbol,
            "trades": len(ts),
            "wins": sum(1 for p in pnl if p > 0),
            "win_rate": round(100 * sum(1 for p in pnl if p > 0) / len(ts), 1),
            "days": len(days),
            "green_days": green,
            "green_pct": round(100 * green / len(days), 1),
            "gross": round(sum(pnl), 2),  # on the chosen basis (the verdict reads it)
            "pnl": round(sum(pnl), 2),
            "per_trade": round(sum(pnl) / len(ts), 2),
            "per_day": round(sum(pnl) / len(days), 2),
            "avg_return_pct": round(statistics.fmean(rets), 3) if rets else None,
            "profit_factor": round(won / lost, 2) if lost > 0 else None,
            "best_day": round(max(days.values()), 2),
            "worst_day": round(min(days.values()), 2),
            "red_streak": _red_streak(days),
            "runs": len(per_run),
            "runs_green": sum(1 for v in per_run.values() if v > 0),
            "strategies": len(per_strategy),
            "strategies_green": sum(1 for v in per_strategy.values() if v > 0),
            "by_strategy": {k: round(v, 2) for k, v in per_strategy.items()},
            "daily": [[d, round(days[d], 2)] for d in sorted(days)][-MAX_DAILY:],
        }
        row["verdict"] = stock_rank._verdict(row)
        row["steady"] = row["runs"] >= STEADY_MIN_RUNS and row["runs_green"] == row["runs"] and row["strategies_green"] == row["strategies"]
        rows.append(row)
    order = {v: i for i, v in enumerate(stock_rank.VERDICTS)}
    rows.sort(key=lambda r: (order[r["verdict"]], not r["steady"], -r["green_pct"], -r["pnl"], r["symbol"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
        r.pop("gross")
    return {"rows": rows, "summary": _summary(rows, runs), "basis": key}


def _money(v: float) -> str:
    return f"₹{v:,.0f}" if v >= 0 else f"−₹{-v:,.0f}"


def _summary(rows: list[dict], runs: list[dict]) -> dict:
    live = bool(runs) and runs[0]["id"] < 0
    what = "bot(s)" if live else "backtest(s)"
    counts = {v: sum(1 for r in rows if r["verdict"] == v) for v in stock_rank.VERDICTS}
    steady = [r for r in rows if r["steady"]]
    lines = []
    if not runs:
        lines.append("No backtest (or live trade) matches these filters.")
    elif not rows:
        lines.append(f"The picked {what} have no closed trades inside these dates.")
    else:
        days = {d for r in rows for d, _ in r["daily"]}
        lines.append(
            f"{len(rows)} stocks over {len(runs)} {what} and {len(days)} trading day(s): {counts['STRONG']} strong, "
            f"{counts['GOOD']} good, {counts['WEAK']} weak, {counts['AVOID']} lost money, {counts['FEW']} with too few trades."
        )
        if steady:
            names = ", ".join(r["symbol"] for r in steady[:8]) + (f" and {len(steady) - 8} more" if len(steady) > 8 else "")
            lines.append(f"Made money on every bot that traded them: {names}." if live else
                         f"Made money in every backtest that traded them ({STEADY_MIN_RUNS}+ runs): {names}.")
        keep = [r for r in rows if r["verdict"] in ("STRONG", "GOOD")]
        if keep:
            lines.append(
                f"Trading only the {len(keep)} strong and good ones would have made {_money(sum(r['pnl'] for r in keep))}, "
                f"against {_money(sum(r['pnl'] for r in rows))} for every stock."
            )
        lines.append("Past results are not a promise: check the green days and the red streak, not only the total.")
    return {"counts": counts, "steady": len(steady), "answer": lines}


def parse_list(raw: str | None, cast=str) -> list:
    out = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part:
            try:
                out.append(cast(part))
            except ValueError:
                continue
    return out


def check_date(raw: str | None) -> str | None:
    if not raw:
        return None
    return dt.date.fromisoformat(raw).isoformat()
