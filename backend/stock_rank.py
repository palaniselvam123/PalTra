"""Stock ranking: which stocks does my strategy win on? (practice money; the Scalp page's Backtest tab).

The owner's idea: backtest a bot's own strategy on many stocks, see which stocks give the best chance of a profit and how
much, keep the winners and trade those. A ranking job backtests the chosen bot (its settings, hand-offs to Bot 2 / Bot 3
played when ticked) on the picked stocks over the same past days, `batch` stocks per run, one run after another on that
bot's replay player at full speed (`trend_compare.play`, shared). Each batch is an ordinary run in Backtests.

`rank` then reads every closed trade of those runs (and, when asked, of the bot's earlier finished backtests of the
last N days; a stock-day played twice counts once, the newest run's) and gives each stock: trades, win %, green days,
P&L before / after charges, average return per trade in % of the trade's value, profit factor (money won ÷ money lost),
best / worst trade, and a verdict: STRONG (profit factor ≥ 1.5 and green on ≥ 55 % of its days), GOOD (≥ 1.2), WEAK
(in profit but thin), AVOID (lost money), FEW (under `MIN_TRADES` trades or `MIN_DAYS` days: too little to judge).

Jobs are kept in `stock_rank.json` next to the SMA DB (`STOCK_RANK_FILE`, the last `KEEP`). Nothing here places an order,
arms a stock or changes a bot's settings.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import statistics
from pathlib import Path

import trend_compare

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
KEEP = 20
MAX_STOCKS = 250
#: A replay plays at most `strategy_engine.MAX_TRADE_SYMBOLS` (24) stocks, so a batch is never bigger (owner's case: every
#: 25-stock batch was refused "Replay at most 24 stocks at once." and only the last, shorter batch played).
MAX_BATCH = 24
BATCH_CHOICES = (10, 15, 20, 24)
MIN_TRADES = 5
MIN_DAYS = 3
VERDICTS = ("STRONG", "GOOD", "WEAK", "AVOID", "FEW")


def _path() -> Path:
    explicit = os.environ.get("STOCK_RANK_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("stock_rank.json")
    return Path("stock_rank.json")


def load_all() -> list[dict]:
    try:
        raw = json.loads(_path().read_text())
    except (OSError, ValueError):
        return []
    return [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []


def _save_all(items: list[dict]) -> None:
    path = _path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[-KEEP:]))
    tmp.replace(path)


def get(jid: int) -> dict | None:
    return next((c for c in load_all() if c.get("id") == jid), None)


def put(item: dict) -> None:
    items = [c for c in load_all() if c.get("id") != item["id"]]
    items.append(item)
    items.sort(key=lambda c: c["id"])
    _save_all(items)


def delete(jid: int) -> bool:
    items = load_all()
    kept = [c for c in items if c.get("id") != jid]
    if len(kept) == len(items):
        return False
    _save_all(kept)
    return True


def batches(symbols: list[str], size: int) -> list[list[str]]:
    return [symbols[i : i + size] for i in range(0, len(symbols), size)]


def new(start_date: str, end_date: str, symbols: list[str], bot: int, batch: int, play_handoffs: bool,
        lists: list[str] | None = None, now: dt.datetime | None = None, fixed: list[str] | None = None,
        ref_run: int | None = None, start_time: str = "09:15") -> dict:
    """A ranking job. With `fixed` (the stocks of backtest `ref_run`, at most MAX_BATCH), batch 1 is exactly those
    stocks, so it plays the same set as that run, and the other stocks follow in batches of `batch`."""
    items = load_all()
    jid = max((int(c.get("id") or 0) for c in items), default=0) + 1
    batch = max(1, min(int(batch), MAX_BATCH))
    fixed = [s.upper() for s in fixed or []]
    rest = [s for s in symbols if s.upper() not in set(fixed)]
    groups = ([fixed] if fixed else []) + batches(rest, batch)
    symbols = fixed + rest
    item = {
        "id": jid,
        "created_at": (now or dt.datetime.now(IST)).isoformat(timespec="seconds"),
        "status": "RUNNING",
        "start_date": start_date,
        "end_date": end_date,
        "bot": bot,
        "batch": batch,
        "play_handoffs": play_handoffs,
        "lists": list(lists or []),
        "universe": len(symbols),
        "runs": _run_slots(groups, bool(fixed)),
        "note": "",
    }
    if fixed:
        item.update(fixed=fixed, ref_run=int(ref_run) if ref_run else None, start_time=start_time)
    put(item)
    return item


def _run_slots(groups: list[list[str]], fixed: bool) -> list[dict]:
    out, first = [], 1
    for i, g in enumerate(groups):
        label = "your fixed stocks" if fixed and i == 0 else f"{first}-{first + len(g) - 1}"
        out.append({"time": label, "symbols": g, "run_id": None, "status": "WAITING", "note": "", "fixed": fixed and i == 0})
        first += len(g)
    return out


def interrupt_running() -> None:
    """At boot: a job that was playing when the process stopped is marked INTERRUPTED (its finished batches stay)."""
    items = load_all()
    changed = False
    for c in items:
        if c.get("status") == "RUNNING":
            c["status"] = "INTERRUPTED"
            c["note"] = "The server restarted while it ran. The finished batches are kept and ranked."
            for r in c.get("runs") or []:
                if r.get("status") in ("WAITING", "RUNNING"):
                    r["status"] = "INTERRUPTED"
            changed = True
    if changed:
        _save_all(items)


#: Batches Resume plays again: any that did not finish (DONE batches are kept as they are).
RESUMABLE = ("WAITING", "RUNNING", "STOPPED", "INTERRUPTED", "SKIPPED", "ERROR")


def resumable(item: dict) -> bool:
    """A job that ended (stopped, interrupted by a restart or failed) with batches left to play."""
    return item.get("status") in ("STOPPED", "INTERRUPTED", "ERROR") and any(
        r.get("status") in RESUMABLE for r in item.get("runs") or []
    )


def for_resume(item: dict) -> dict:
    """Reset the unfinished batches to WAITING (each plays as a fresh run; a cut-off run stays in Backtests but is no
    longer counted) and mark the job RUNNING again. The finished batches keep their runs."""
    for r in item.get("runs") or []:
        if r.get("status") in RESUMABLE:
            r.update(status="WAITING", run_id=None, note="")
    item["status"] = "RUNNING"
    item["note"] = ""
    item["resumed"] = int(item.get("resumed") or 0) + 1
    put(item)
    return item


async def play(item: dict, start_fn, info_fn, stop_fn=None, poll: float = trend_compare.POLL_SEC, should_stop=lambda: False):
    return await trend_compare.play(item, start_fn, info_fn, stop_fn=stop_fn, poll=poll, should_stop=should_stop,
                                    key="symbols", save=put)


# ---- the ranking ---------------------------------------------------------------------------------


def _verdict(row: dict) -> str:
    if row["trades"] < MIN_TRADES or row["days"] < MIN_DAYS:
        return "FEW"
    if row["gross"] <= 0:
        return "AVOID"
    pf = row["profit_factor"]
    if (pf is None or pf >= 1.5) and row["green_pct"] >= 55:
        return "STRONG"
    if pf is None or pf >= 1.2:
        return "GOOD"
    return "WEAK"


def rank(trades: list[dict]) -> list[dict]:
    """One row per stock from closed trades (dicts: run_id, symbol, date, gross, net, entry_price, qty).

    A stock-day found in more than one run counts once: the newest run's (highest run id)."""
    newest: dict[tuple[str, str], int] = {}
    for t in trades:
        k = (t["symbol"], t["date"])
        newest[k] = max(newest.get(k, 0), int(t["run_id"] or 0))
    by_stock: dict[str, list[dict]] = {}
    for t in trades:
        if int(t["run_id"] or 0) == newest[(t["symbol"], t["date"])]:
            by_stock.setdefault(t["symbol"], []).append(t)

    rows = []
    for symbol, ts in by_stock.items():
        gross = [float(t["gross"] or 0) for t in ts]
        net = [float(t["net"] if t["net"] is not None else t["gross"] or 0) for t in ts]
        rets = [
            float(t["gross"] or 0) / (float(t["entry_price"]) * abs(int(t["qty"]))) * 100
            for t in ts
            if t.get("entry_price") and t.get("qty")
        ]
        days: dict[str, float] = {}
        by_day: dict[str, dict] = {}
        for t, g, n in zip(ts, gross, net):
            days[t["date"]] = days.get(t["date"], 0.0) + g
            d = by_day.setdefault(t["date"], {"trades": 0, "wins": 0, "won": 0.0, "lost": 0.0, "gross": 0.0, "net": 0.0})
            d["trades"] += 1
            d["wins"] += 1 if g > 0 else 0
            d["won"] += g if g > 0 else 0.0
            d["lost"] += g if g < 0 else 0.0
            d["gross"] += g
            d["net"] += n
        # The stock's biggest single trade in % of the money in it (qty × entry price): what a strong one-way day gave,
        # comparable between cheap and costly stocks.
        best = None
        for t, g in zip(ts, gross):
            if not (t.get("entry_price") and t.get("qty")):
                continue
            pct = g / (float(t["entry_price"]) * abs(int(t["qty"]))) * 100
            if best is None or pct > best[0]:
                best = (pct, g, t)
        won = sum(g for g in gross if g > 0)
        lost = -sum(g for g in gross if g < 0)
        green = sum(1 for v in days.values() if v > 0)
        row = {
            "symbol": symbol,
            "trades": len(ts),
            "wins": sum(1 for g in gross if g > 0),
            "win_rate": round(100 * sum(1 for g in gross if g > 0) / len(ts), 1),
            "days": len(days),
            "green_days": green,
            "green_pct": round(100 * green / len(days), 1) if days else 0.0,
            "gross": round(sum(gross), 2),
            "net": round(sum(net), 2),
            "per_trade": round(sum(gross) / len(ts), 2),
            "per_day": round(sum(gross) / len(days), 2) if days else 0.0,
            "avg_return_pct": round(statistics.fmean(rets), 3) if rets else None,
            "profit_factor": round(won / lost, 2) if lost > 0 else None,
            "best_trade": round(max(gross), 2),
            "worst_trade": round(min(gross), 2),
            "best_day": round(max(days.values()), 2),
            "worst_day": round(min(days.values()), 2),
            "best_pct": round(best[0], 2) if best else None,
            "best_points": round(best[1] / abs(int(best[2]["qty"])), 2) if best else None,
            "best_rs": round(best[1], 2) if best else None,
            "best_date": best[2]["date"] if best else None,
            "best_side": best[2].get("side") if best else None,
            "best_entry": best[2].get("entry_time") if best else None,
            "best_run": best[2].get("run_id") if best else None,
            # The entry price of the stock's latest trade: its price at the end of the tested days (the price range).
            "last_price": round(float(last["entry_price"]), 2) if (last := max(
                (t for t in ts if t.get("entry_price")), key=lambda t: (t["date"], t.get("entry_time") or ""),
                default=None)) else None,
            # Each day's trades, wins, money won / lost, P&L before and after charges: the card adds up the stocks shown
            # into a day-wise P&L table.
            "by_day": {k: {f: (round(v, 2) if isinstance(v, float) else v) for f, v in d.items()} for k, d in sorted(by_day.items())},
        }
        row["verdict"] = _verdict(row)
        rows.append(row)
    order = {v: i for i, v in enumerate(VERDICTS)}
    rows.sort(key=lambda r: (order[r["verdict"]], -r["gross"], r["symbol"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows


def summary(rows: list[dict], tested: int) -> dict:
    counts = {v: sum(1 for r in rows if r["verdict"] == v) for v in VERDICTS}
    keep = [r for r in rows if r["verdict"] in ("STRONG", "GOOD")]
    lines = []
    if not rows:
        lines.append("No closed trades yet. The table fills in as each batch of stocks finishes.")
    else:
        lines.append(
            f"{len(rows)} of {tested} stocks traded. {counts['STRONG']} strong, {counts['GOOD']} good, {counts['WEAK']} weak, "
            f"{counts['AVOID']} lost money, {counts['FEW']} with too few trades to judge."
        )
        if keep:
            total = sum(r["gross"] for r in keep)
            all_total = sum(r["gross"] for r in rows)
            lines.append(
                f"Trading only the {len(keep)} strong and good stocks would have made ₹{total:,.0f} before charges, "
                f"against ₹{all_total:,.0f} for every stock traded."
            )
            best = keep[0]
            lines.append(
                f"Best: {best['symbol']} — {best['win_rate']:.0f}% winning trades, green on {best['green_days']} of "
                f"{best['days']} days, ₹{best['gross']:,.0f} before charges."
            )
        lines.append(
            "A past result is not a promise: re-run this every week or two and keep the stocks that stay strong."
        )
    return {"counts": counts, "answer": lines}


def trades_for_runs(run_ids: list[int]) -> list[dict]:
    """Closed trades of these runs (blocking DB read)."""
    if not run_ids:
        return []
    from database import session_factory
    from models import TradeLog

    with session_factory()() as s:
        rows = (
            s.query(TradeLog)
            .filter(TradeLog.run_id.in_(run_ids), TradeLog.exit_price.isnot(None))
            .all()
        )
        return [
            {"run_id": r.run_id, "symbol": (r.symbol or "").upper(), "date": r.date, "gross": r.gross_pnl,
             "net": r.net_pnl, "entry_price": r.entry_price, "qty": r.qty, "side": r.direction,
             "entry_time": r.entry_time.strftime("%H:%M") if r.entry_time else None}
            for r in rows
        ]


def earlier_runs(bot: int, since: dt.date) -> list[int]:
    """The bot's finished backtests whose days end on or after `since` (blocking DB read)."""
    from database import session_factory
    from models import ReplayRun

    out = []
    with session_factory()() as s:
        for run in s.query(ReplayRun).filter(ReplayRun.status == "FINISHED", ReplayRun.end_date >= since.isoformat()):
            try:
                settings = json.loads(run.settings or "{}")
            except ValueError:
                continue
            if int(settings.get("bot") or 1) == bot:
                out.append(int(run.id))
    return out


def trade_lines(run_id: int, symbols: list[str]) -> dict[str, list[dict]]:
    """Each stock's closed trades of one run, in entry order (blocking DB read; a stopped replay's cut trades left out)."""
    from database import session_factory
    from models import TradeLog

    wanted = {s.upper() for s in symbols}
    out: dict[str, list[dict]] = {s: [] for s in wanted}
    with session_factory()() as s:
        rows = (s.query(TradeLog).filter(TradeLog.run_id == run_id, TradeLog.exit_price.isnot(None))
                .order_by(TradeLog.entry_time, TradeLog.id).all())
        for r in rows:
            name = (r.symbol or "").upper()
            if name not in wanted or r.exit_reason == "REPLAY_STOPPED":
                continue
            out[name].append({
                "side": r.direction, "qty": r.qty,
                "entry": r.entry_time.strftime("%Y-%m-%d %H:%M:%S") if r.entry_time else None,
                "exit": r.exit_time.strftime("%Y-%m-%d %H:%M:%S") if r.exit_time else None,
                "entry_price": round(float(r.entry_price or 0), 2), "exit_price": round(float(r.exit_price or 0), 2),
                "net": round(float(r.net_pnl or 0), 2), "gross": round(float(r.gross_pnl or 0), 2),
                "reason": r.exit_reason,
            })
    return out


_SAME = ("side", "qty", "entry", "exit", "entry_price", "exit_price", "net")


def _first_diff(a: list[dict], b: list[dict]) -> str | None:
    for i, (x, y) in enumerate(zip(a, b)):
        bad = [k for k in _SAME if x.get(k) != y.get(k)]
        if bad:
            k = bad[0]
            return f"trade {i + 1} ({x.get('entry')}): {k} {x.get(k)} in your run, {y.get(k)} here"
    if len(a) != len(b):
        longer, who = (a, "your run") if len(a) > len(b) else (b, "here")
        extra = longer[min(len(a), len(b))]
        return f"{abs(len(a) - len(b))} more trade(s) {who}, first at {extra.get('entry')}"
    return None


def match(ref: dict[str, list[dict]], got: dict[str, list[dict]]) -> dict:
    """The fixed stocks' trades in batch 1 against the reference run, trade by trade: same side, qty, entry and exit
    time and price, same P&L after charges. {rows: per stock, matched, total, answer}."""
    rows = []
    for name in sorted(ref):
        a, b = ref.get(name) or [], got.get(name) or []
        diff = _first_diff(a, b)
        rows.append({"symbol": name, "ref_trades": len(a), "trades": len(b),
                     "ref_net": round(sum(t["net"] for t in a), 2), "net": round(sum(t["net"] for t in b), 2),
                     "same": diff is None, "diff": diff})
    same = sum(1 for r in rows if r["same"])
    ref_net = round(sum(r["ref_net"] for r in rows), 2)
    net = round(sum(r["net"] for r in rows), 2)
    if same == len(rows):
        answer = (f"Exact match: all {len(rows)} fixed stocks took the same trades as your run, at the same times and "
                  f"prices, for the same P&L ({_money(net)} after charges). Every other stock in this ranking was "
                  "tested with this same strategy.")
    else:
        answer = (f"{same} of {len(rows)} fixed stocks match your run trade for trade; {len(rows) - same} differ "
                  f"({_money(net)} here against {_money(ref_net)} in your run). The first difference of each is listed.")
    return {"rows": rows, "matched": same, "total": len(rows), "ref_net": ref_net, "net": net, "answer": answer}


def _money(v: float) -> str:
    return f"{'+' if v >= 0 else '-'}Rs {abs(v):,.0f}"


def view(item: dict, earlier_days: int = 0, today: dt.date | None = None) -> dict:
    """A job with its ranking (blocking). `earlier_days` > 0 adds the bot's earlier finished backtests of those days.
    A job with fixed stocks also carries `match`: batch 1's trades of those stocks against the reference run, once
    batch 1 has finished."""
    run_ids = [int(r["run_id"]) for r in item.get("runs") or [] if r.get("run_id") is not None]
    if earlier_days > 0:
        since = (today or dt.date.today()) - dt.timedelta(days=earlier_days)
        run_ids = sorted(set(run_ids) | set(earlier_runs(int(item.get("bot") or 1), since)))
    rows = rank(trades_for_runs(run_ids))
    fixed = {s.upper() for s in item.get("fixed") or []}
    for r in rows:
        r["fixed"] = r["symbol"] in fixed
    tested = item.get("universe") or len(rows)
    out = {**item, "earlier_days": earlier_days, "runs_used": len(run_ids), "rows": rows, **summary(rows, tested)}
    first = next((r for r in item.get("runs") or [] if r.get("fixed")), None)
    if fixed and item.get("ref_run") and first and first.get("status") == "DONE" and first.get("run_id"):
        out["match"] = match(trade_lines(int(item["ref_run"]), list(fixed)), trade_lines(int(first["run_id"]), list(fixed)))
    return out


_JOBS = trend_compare.Comparer()


def jobs() -> trend_compare.Comparer:
    return _JOBS
