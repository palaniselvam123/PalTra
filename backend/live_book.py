"""A bot's own book of real days (NSE live or practice trades) as one "run" on the Compare page (owner's request:
compare what the bot really did on a day with a backtest of the same day and strategy).

Backtest runs are ReplayRun rows with positive ids; a live book is a **negative id** that carries what it is:

    -(first day YYYYMMDD × 10_000 + span in days × 100 + bot × 10 + book)

`book` 1 = LIVE (real Groww orders), 2 = PAPER (practice), 3 = RESEARCH (the research desk, bot 0). Bot 0 of the LIVE /
PAPER book is every bot (1-5) together. `span` is the calendar days after the first day (0 = one day, at most MAX_SPAN). backtest_compare.load and backtest_detail.load
read these trades straight from the trade book (`mode`, `bot`, `date`, no `run_id`), so every part of the Compare
page works on them. The settings shown are the most common strategy snapshot saved on the trades at their entry
(`TradeLog.strategy`); how many different ones there were is in `settings_variants`.

**The backtest tools on real days** (owner's request: the analysis, compare, best results ... for NSE live too): `find`
gives a book the shape of a ReplayRun row and `trade_filter` its trades, so the run detail, the Analysis page
(run_analysis.py), the missed entries and their best settings, the PDF and the Compare page read a negative id like a
run. `listing` is the blotter's Live results tab (one row per day, week, month or the picked dates), `curves` /
`swings` the minute P&L from the open P&L log, and notes / stars are kept in `live_notes.json` next to the SMA DB
(`LIVE_NOTES_FILE`).

Read-only: nothing here orders, changes a setting or arms a stock.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import logging
import os
import threading
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

log = logging.getLogger(__name__)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
BOTS = (1, 2, 3, 4, 5)

BOOKS = {1: "LIVE", 2: "PAPER", 3: "RESEARCH"}
BOOK_CODE = {v: k for k, v in BOOKS.items()}
MAX_SPAN = 92   # the open P&L log keeps 90 days; two digits in the id
BOOK_WORD = {"LIVE": "NSE live", "PAPER": "practice", "RESEARCH": "research desk"}


def is_live(run_id: int) -> bool:
    return int(run_id) < 0


def encode(bot: int, book: str, start: str, end: str | None = None) -> int:
    """The id of a bot's book over start..end (YYYY-MM-DD). Raises ValueError for a bad request."""
    book = str(book).upper()
    if book not in BOOK_CODE:
        raise ValueError("book must be LIVE, PAPER or RESEARCH")
    bot = 0 if book == "RESEARCH" else int(bot)
    if book != "RESEARCH" and not 0 <= bot <= 5:
        raise ValueError("bot must be 1-5 (0 = all bots)")
    first = dt.date.fromisoformat(start)
    last = dt.date.fromisoformat(end) if end else first
    span = (last - first).days
    if not 0 <= span <= MAX_SPAN:
        raise ValueError(f"A live book covers 1 to {MAX_SPAN + 1} calendar days, last day after the first.")
    return -(int(first.strftime("%Y%m%d")) * 10_000 + span * 100 + bot * 10 + BOOK_CODE[book])


def decode(run_id: int) -> dict:
    """{bot, book, start, end, days} of a negative id. Raises ValueError for one that is not a live book."""
    raw = -int(run_id)
    if raw <= 0:
        raise ValueError("not a live book id")
    code, raw = raw % 10, raw // 10
    bot, raw = raw % 10, raw // 10
    span, day = raw % 100, raw // 100
    if code not in BOOKS:
        raise ValueError(f"No live book {run_id}.")
    try:
        first = dt.datetime.strptime(str(day), "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError(f"No live book {run_id}.") from exc
    last = first + dt.timedelta(days=span)
    days = [(first + dt.timedelta(days=i)).isoformat() for i in range(span + 1)
            if (first + dt.timedelta(days=i)).weekday() < 5]
    return {"bot": bot, "book": BOOKS[code], "start": first.isoformat(), "end": last.isoformat(), "days": days}


def label(run_id: int) -> str:
    """Plain name, e.g. "Bot 1 NSE live · 17 Nov" or "Research desk · 12-14 Nov"."""
    d = decode(run_id)
    first, last = dt.date.fromisoformat(d["start"]), dt.date.fromisoformat(d["end"])
    when = first.strftime("%-d %b") if first == last else f"{first.strftime('%-d %b')} - {last.strftime('%-d %b')}"
    who = "Research desk" if d["book"] == "RESEARCH" else f"{bot_word(d['bot'])} {BOOK_WORD[d['book']]}"
    return f"{who} · {when}"


def bot_word(bot: int) -> str:
    return f"Bot {bot}" if bot else "All bots"


def name(run_id: int) -> str:
    """A run in a sentence: "run #12", or the live book's own name."""
    return label(run_id) if is_live(run_id) else f"run #{int(run_id)}"


def desks(run_id: int) -> list[str]:
    """The open P&L log's desk names ('1'-'5' or 'research') of this book."""
    d = decode(run_id)
    if d["book"] == "RESEARCH":
        return ["research"]
    return [str(d["bot"])] if d["bot"] else [str(b) for b in BOTS]


def _bot_filter(bot: int):
    from models import TradeLog

    if bot == 1:
        return (TradeLog.bot == 1) | (TradeLog.bot.is_(None))
    return TradeLog.bot == int(bot)


def _mode(book: str):
    from strategy_engine import _mode_filter

    return _mode_filter(book)


def trade_filter(run_id: int) -> tuple:
    """The TradeLog conditions of a run: its own `run_id`, or the live book's mode, bot and days."""
    from models import TradeLog

    if not is_live(run_id):
        return (TradeLog.run_id == int(run_id),)
    d = decode(run_id)
    out = (_mode(d["book"]), TradeLog.run_id.is_(None), TradeLog.date >= d["start"], TradeLog.date <= d["end"])
    return out if d["book"] == "RESEARCH" or not d["bot"] else (*out, _bot_filter(d["bot"]))


def _query(db, run_id: int):
    from models import TradeLog

    return (db.query(TradeLog).filter(*trade_filter(run_id), TradeLog.exit_price.isnot(None))
            .order_by(TradeLog.entry_time, TradeLog.id))


def trades(db, run_id: int) -> list:
    """The book's closed TradeLog rows, oldest first."""
    return _query(db, run_id).all()


def _armed(run_id: int, days: list[str]) -> set[str]:
    """Stocks the bot had armed on those days (arm log), for the common ground of the comparison."""
    try:
        import arm_log

        out: set[str] = set()
        for desk_name in desks(run_id):
            cid = arm_log.config_id_of(desk_name)
            for day in days:
                out |= {s.upper() for s in arm_log.windows(cid, dt.date.fromisoformat(day))}
        return out
    except Exception:  # noqa: BLE001
        return set()


def _common_snapshot(rows: list) -> dict:
    """The strategy settings most of these trades were entered with ({} when none saved theirs)."""
    snaps = Counter(t.strategy for t in rows if t.strategy)
    for raw, _n in snaps.most_common(1):
        try:
            return json.loads(raw) or {}
        except (TypeError, ValueError):
            return {}
    return {}


def run(db, run_id: int, rows: list | None = None) -> dict:
    """The book as a backtest_compare run dict (same keys as a ReplayRun's)."""
    d = decode(run_id)
    rows = trades(db, run_id) if rows is None else rows
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date().isoformat()
    days = [x for x in d["days"] if x <= today]
    snaps = Counter(t.strategy for t in rows if t.strategy)
    settings = {k: v for k, v in _common_snapshot(rows).items() if k != "qty"} | {
        "bot": d["bot"] or 1,
        "bot_name": label(run_id),
        "book": d["book"],
    }
    symbols = {(t.symbol or "").upper() for t in rows} | _armed(run_id, days)
    return {
        "id": int(run_id),
        "kind": "live",
        "label": label(run_id),
        "book": d["book"],
        "status": "LIVE_BOOK",
        "start_date": d["start"],
        "end_date": d["end"],
        "created_at": None,
        "days_total": len(days),
        "days_done": len(days),
        "days": days,
        "symbols": sorted(s for s in symbols if s),
        "settings": settings,
        "settings_variants": len(snaps),
    }


def days_with_trades(bot: int, book: str, limit: int = 60) -> list[dict]:
    """The recent days this bot's book traded, newest first: [{day, id, trades, gross}] for the blotter's picker."""
    from sqlalchemy import func

    from database import session_factory
    from models import TradeLog

    book = str(book).upper()
    if book not in BOOK_CODE:
        raise ValueError("book must be LIVE, PAPER or RESEARCH")
    with session_factory()() as db:
        q = db.query(TradeLog.date, func.count(TradeLog.id), func.sum(TradeLog.gross_pnl)).filter(
            TradeLog.mode == book, TradeLog.run_id.is_(None), TradeLog.exit_price.isnot(None)
        )
        if book != "RESEARCH":
            q = q.filter((TradeLog.bot == int(bot)) | (TradeLog.bot.is_(None)) if int(bot) == 1 else TradeLog.bot == int(bot))
        rows = q.group_by(TradeLog.date).order_by(TradeLog.date.desc()).limit(int(limit)).all()
    return [
        {"day": day, "id": encode(bot, book, day), "trades": int(n or 0), "gross": round(float(g or 0.0), 2)}
        for day, n, g in rows
        if day
    ]


# ---- a live book in the shape of a backtest run ------------------------------------------------------------------


def _today() -> str:
    return dt.datetime.now(IST).date().isoformat()


def _still_trading(d: dict) -> bool:
    """The book's last day is today and NSE has not closed: its numbers still move."""
    now = dt.datetime.now(IST)
    return d["start"] <= now.date().isoformat() <= d["end"] and now.weekday() < 5 and now.time() < dt.time(15, 31)


def _as_row(run_id: int, rows: list, armed: bool = True) -> SimpleNamespace:
    d = decode(run_id)
    traded = sorted({t.date for t in rows if t.date})
    settings = {k: v for k, v in _common_snapshot(rows).items() if k != "qty"}
    settings |= {"bot": d["bot"] or 1, "bot_name": label(run_id), "book": d["book"], "live_bot": d["bot"]}
    kept = notes().get(str(int(run_id))) or {}
    if kept.get("note"):
        settings["run_note"] = kept["note"]
    if kept.get("favorite"):
        settings["favorite"] = True
    symbols = {(t.symbol or "").upper() for t in rows} | (_armed(run_id, traded) if armed else set())
    return SimpleNamespace(
        id=int(run_id), created_at=None, start_date=d["start"], end_date=min(d["end"], max(_today(), d["start"])),
        start_time="09:15", symbols=",".join(sorted(s for s in symbols if s)), settings=json.dumps(settings, default=str),
        status="RUNNING" if _still_trading(d) else "FINISHED", days_total=len(traded), days_done=len(traded),
        days=",".join(traded),
    )


def find(db, run_id: int):
    """The ReplayRun row, or a live book in its shape; None when there is no such run (or a malformed id)."""
    from models import ReplayRun

    if not is_live(run_id):
        return db.get(ReplayRun, int(run_id))
    try:
        decode(run_id)
    except ValueError:
        return None
    return _as_row(run_id, trades(db, run_id))


def day_points(run_id: int, day: str) -> list[dict]:
    """The book's minutes that day in the open P&L log, in `open_pnl_log.points`' shape. All bots: added up per
    minute, each bot at its last logged minute. A day logged before the closed P&L was saved has none."""
    import open_pnl_log

    d = decode(run_id)
    series = [[p for p in open_pnl_log.points(day, one) if p.get("mode") == d["book"]] for one in desks(run_id)]
    series = [s for s in series if s]
    if len(series) <= 1:
        return series[0] if series else []
    keys = ("gross", "net", "closed_gross", "closed_net", "total_gross", "total_net")
    at = [{p["t"]: p for p in s} for s in series]
    last: list[dict | None] = [None] * len(series)
    out = []
    for minute in sorted({t for one in at for t in one}):
        last = [one.get(minute, prev) for one, prev in zip(at, last)]
        now = [p for p in last if p]
        stocks: dict[str, dict] = {}
        for p in now:
            for s in p.get("stocks") or []:
                have = stocks.get(s["symbol"])
                stocks[s["symbol"]] = dict(s) if have is None else {
                    **have, "gross": round(have["gross"] + s["gross"], 2), "net": round(have["net"] + s["net"], 2)}
        out.append({"t": minute, "mode": d["book"], **{k: round(sum(float(p[k] or 0.0) for p in now), 2) for k in keys},
                    "held": len(stocks), "stocks": list(stocks.values())})
    return out


def _logged_days(run_id: int) -> list[str]:
    import open_pnl_log

    try:
        good = open_pnl_log.closed_days()
    except Exception:  # noqa: BLE001 - no log = no curves
        log.exception("could not read the open P&L log's days")
        return []
    return [day for day in decode(run_id)["days"] if day in good]


def curves(run_id: int) -> dict[str, list[tuple[str, float, float]]]:
    """Each logged day's P&L (closed + open) per minute as ("HH:MM", before charges, after charges), like
    `open_pnl_log.replay_totals`. Days on which the book never held or closed anything are left out."""
    import open_pnl_log

    d = decode(run_id)
    days = _logged_days(run_id)
    if not days:
        return {}
    found = open_pnl_log.market_totals(days, desks(run_id), d["book"])
    out: dict[str, list[tuple[str, float, float]]] = {}
    for day, per_desk in found.items():
        at = [{m: (g, n) for m, g, n in rows} for rows in per_desk.values()]
        last: list[tuple[float, float]] = [(0.0, 0.0)] * len(at)
        line = []
        for minute in sorted({m for one in at for m in one}):
            last = [one.get(minute, prev) for one, prev in zip(at, last)]
            line.append((minute, round(sum(v[0] for v in last), 2), round(sum(v[1] for v in last), 2)))
        if any(g or n for _m, g, n in line):
            out[day] = line
    return out


def swings(run_id: int) -> dict[str, dict]:
    """Each logged day's highest and lowest P&L with when and which came first (`open_pnl_log.replay_swings`)."""
    import open_pnl_log

    out = {}
    for day, line in curves(run_id).items():
        hi, lo = max(line, key=lambda p: p[1]), min(line, key=lambda p: p[1])
        hin, lon = max(line, key=lambda p: p[2]), min(line, key=lambda p: p[2])
        out[day] = {
            "high": hi[1], "high_at": hi[0], "low": lo[1], "low_at": lo[0], "high_net": hin[2], "high_net_at": hin[0],
            "low_net": lon[2], "low_net_at": lon[0], "last": line[-1][1], "last_at": line[-1][0], "points": len(line),
            "first": open_pnl_log._first(hi[1], hi[0], lo[1], lo[0]),  # noqa: SLF001 - the same rule as a backtest's
            "first_net": open_pnl_log._first(hin[2], hin[0], lon[2], lon[0]),  # noqa: SLF001
        }
    return out


def handoffs(run_id: int) -> list[dict]:
    """The hand-offs between the bots on the book's days, newest first."""
    import handoff_log

    d = decode(run_id)
    if d["book"] == "RESEARCH":
        return []
    out: list[dict] = []
    for day in reversed([x for x in d["days"] if x <= _today()]):
        out.extend(handoff_log.rows(day=day, mode=d["book"], bot=d["bot"] or None))
    return out


def skips(run_id: int) -> list[dict]:
    """The book's missed entries on its days (skip_log.py; the desk saves today's every few minutes)."""
    import skip_log

    d = decode(run_id)
    days = set(d["days"])
    # The research desk's rows are kept under bot 1 (main._skip_desk_bot).
    bots = [1] if d["book"] == "RESEARCH" else [d["bot"]] if d["bot"] else list(BOTS)
    out: list[dict] = []
    for bot in bots:
        out.extend(r for r in skip_log.for_run(skip_log.live_key(bot, d["book"])) if r.get("day") in days)
    return sorted(out, key=lambda r: r.get("ts") or 0)


def stock_part(rows: list, base: dict, fields) -> dict[str, dict]:
    """What each stock was really traded with where it differs from `base` (the book's most common settings and
    quantity): so a backtest or an estimate of these days plays each stock as the bot did."""
    by_stock: dict[str, list] = defaultdict(list)
    for t in rows:
        by_stock[(t.symbol or "").upper()].append(t)
    out: dict[str, dict] = {}
    for symbol, mine in by_stock.items():
        snap = _common_snapshot(mine)
        own = {k: v for k, v in snap.items() if k in fields and k != "qty" and v != base.get(k)}
        sizes = Counter(abs(int(t.qty or 0)) for t in mine if t.qty)
        if sizes and sizes.most_common(1)[0][0] != base.get("qty"):
            own["qty"] = sizes.most_common(1)[0][0]
        if own:
            out[symbol] = own
    return out


def played_settings(db, run_id: int, fields) -> dict:
    """The book's settings for an estimate or a backtest of its days: the most common ones its trades saved, each
    stock's differences and its traded quantity as that stock's own."""
    rows = trades(db, run_id)
    base = _common_snapshot(rows)
    sizes = Counter(abs(int(t.qty or 0)) for t in rows if t.qty)
    if sizes:
        base = {**base, "qty": sizes.most_common(1)[0][0]}
    return {**base, "stock_settings": stock_part(rows, base, fields)}


# ---- the Live results list ------------------------------------------------------------------------------------------

LIST_MAX = {"day": 90, "week": 26, "month": 12}


def _period(day: str, by: str) -> tuple[str, str]:
    d = dt.date.fromisoformat(day)
    if by == "week":
        first = d - dt.timedelta(days=d.weekday())
        return first.isoformat(), (first + dt.timedelta(days=4)).isoformat()
    if by == "month":
        return d.replace(day=1).isoformat(), d.replace(day=calendar.monthrange(d.year, d.month)[1]).isoformat()
    return day, day


def listing(bot: int, book: str, by: str = "day", start: str | None = None, end: str | None = None, limit: int = 30) -> list[dict]:
    """The Live results tab: a bot's book (0 = all bots) per day, week, month, or `range` = the picked dates as one row,
    newest first, each in the shape of the Backtests list's rows. Blocking DB read."""
    from database import session_factory
    from models import TradeLog
    import replay

    book = str(book).upper()
    if book not in BOOK_CODE:
        raise ValueError("book must be LIVE, PAPER or RESEARCH")
    today = dt.date.fromisoformat(_today())
    last = dt.date.fromisoformat(end) if end else today
    if by == "range":
        first = dt.date.fromisoformat(start) if start else last - dt.timedelta(days=MAX_SPAN - 1)
        if not 0 <= (last - first).days <= MAX_SPAN:
            raise ValueError(f"Pick up to {MAX_SPAN + 1} calendar days, the last day after the first.")
        spans = [(first.isoformat(), last.isoformat())]
    elif by in LIST_MAX:
        limit = max(1, min(int(limit), LIST_MAX[by]))
        reach = {"day": limit * 2 + 10, "week": limit * 7 + 7, "month": limit * 31 + 31}[by]
        first = dt.date.fromisoformat(start) if start else last - dt.timedelta(days=reach)
        # Whole weeks / months: a row's id stands for all its days.
        first, last = dt.date.fromisoformat(_period(first.isoformat(), by)[0]), dt.date.fromisoformat(_period(last.isoformat(), by)[1])
        spans = []
    else:
        raise ValueError("by must be day, week, month or range")
    who = 0 if book == "RESEARCH" else int(bot)
    with session_factory()() as db:
        q = db.query(TradeLog).filter(_mode(book), TradeLog.run_id.is_(None), TradeLog.exit_price.isnot(None),
                                      TradeLog.date >= first.isoformat(), TradeLog.date <= last.isoformat())
        if who:
            q = q.filter(_bot_filter(who))
        groups: dict[tuple[str, str], list] = defaultdict(list)
        for t in q.order_by(TradeLog.entry_time, TradeLog.id).all():
            groups[spans[0] if spans else _period(t.date, by)].append(t)
        keys = sorted(groups, reverse=True)[: limit if not spans else 1]
        return [replay._run_dict(_as_row(encode(who, book, a, b), groups[(a, b)], armed=False), groups[(a, b)], with_days=False)  # noqa: SLF001
                for a, b in keys]


# ---- notes and stars ------------------------------------------------------------------------------------------------

_notes_lock = threading.Lock()


def notes_path() -> Path:
    explicit = os.environ.get("LIVE_NOTES_FILE", "").strip()
    if explicit:
        return Path(explicit)
    import strategy_presets

    return strategy_presets.settings_path().with_name("live_notes.json")


def notes() -> dict[str, dict]:
    """{id: {"note", "favorite"}} of the live books the person wrote on or starred."""
    try:
        data = json.loads(notes_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        log.exception("could not read the live results' notes")
        return {}


def set_note(run_id: int, **changes) -> None:
    """Keep a note / a star on a live book ("" / False removes it). Display only."""
    decode(run_id)
    with _notes_lock:
        path = notes_path()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as exc:   # never write over notes that could not be read
                raise RuntimeError("The saved notes could not be read, so nothing was changed.") from exc
        else:
            data = {}
        mine = {**(data.get(str(int(run_id))) or {}), **changes}
        mine = {k: v for k, v in mine.items() if v}
        if mine:
            data[str(int(run_id))] = mine
        else:
            data.pop(str(int(run_id)), None)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
