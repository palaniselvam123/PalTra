"""P&L log (open_pnl_log.py): each desk's day P&L, kept minute by minute.

The terminal's Stocks bar shows the open (unrealized) P&L of every held stock right
now, and it changes every second. This records it once a minute while NSE is open,
for the main desk (bot 1), bots 2-4 and the research desk, so the day can be read
back afterwards: what the open P&L was at 10:42, its high and low and when.

Each point: the minute (IST), the desk, its mode (PAPER / LIVE), the open P&L before
charges (the screen's figure) and after charges, and every held stock (side, qty,
entry, last price, open P&L). Its own small SQLite file next to the SMA terminal's
database (`open_pnl.db`, `OPEN_PNL_FILE`), kept `OPEN_PNL_DAYS` (default 90) days.

Each point also keeps today's **closed** P&L of the desk's current book at that minute (the engine's
`realized_gross` / `realized_net`, refreshed after every close from the screen's KPI sum, so no extra DB
read), and `total_*` = closed + open: the day's P&L as it stood then. Rows saved before closed P&L was
kept read 0 closed.

Read-only: it only reads the engines' positions and last prices (`_open_pnl`, the
same arithmetic as the screen); no order path, nothing in the strategy reads it.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Callable, Iterable

from groww_client import IST, market_is_open

log = logging.getLogger("sma.openpnl")

DEFAULT_KEEP_DAYS = 90
EVERY_SEC = 60
_lock = threading.Lock()


def keep_days() -> int:
    try:
        return max(1, int(os.environ.get("OPEN_PNL_DAYS", DEFAULT_KEEP_DAYS)))
    except ValueError:
        return DEFAULT_KEEP_DAYS


def path() -> Path:
    """OPEN_PNL_FILE, else next to the SMA terminal's SQLite file (the Fly volume), else here."""
    explicit = os.environ.get("OPEN_PNL_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("open_pnl.db")
    return Path("open_pnl.db")


def _connect() -> sqlite3.Connection:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(file, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS open_pnl (
            day TEXT NOT NULL,
            minute TEXT NOT NULL,
            desk TEXT NOT NULL,
            mode TEXT,
            gross REAL,
            net REAL,
            held INTEGER,
            stocks TEXT,
            closed_gross REAL,
            closed_net REAL,
            PRIMARY KEY (desk, minute)
        );
        CREATE INDEX IF NOT EXISTS open_pnl_day ON open_pnl (day, desk);
        CREATE TABLE IF NOT EXISTS replay_pnl (
            run_id INTEGER NOT NULL,
            bot INTEGER NOT NULL,
            day TEXT NOT NULL,
            minute TEXT NOT NULL,
            gross REAL,
            net REAL,
            held INTEGER,
            stocks TEXT,
            saved_at TEXT NOT NULL,
            closed_gross REAL,
            closed_net REAL,
            PRIMARY KEY (run_id, minute)
        );
        CREATE INDEX IF NOT EXISTS replay_pnl_bot ON replay_pnl (bot, run_id);
        CREATE TABLE IF NOT EXISTS replay_best (
            run_id INTEGER NOT NULL,
            basis TEXT NOT NULL,
            stamp TEXT NOT NULL,
            result TEXT NOT NULL,
            PRIMARY KEY (run_id, basis)
        );
        """
    )
    # Files made before closed P&L was kept: add the two columns (older rows read 0 closed).
    for table in ("open_pnl", "replay_pnl"):
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col in ("closed_gross", "closed_net"):
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} REAL")
    return con


def sample(engine) -> dict:
    """One desk's open P&L right now, from its positions and last prices (the screen's arithmetic)."""
    stocks = []
    gross = net = 0.0
    for name in list(getattr(engine, "positions", {}) or {}):
        book = engine.positions.get(name)
        value = engine._open_pnl(name)  # noqa: SLF001 - the same figure the Stocks bar shows
        if book is None or not value:
            continue
        g, n = float(value["gross"]), float(value["net"])
        gross += g
        net += n
        ltp = engine._ltps.get(name)  # noqa: SLF001
        stocks.append(
            {
                "symbol": name,
                "side": book.direction,
                "qty": book.qty,
                "entry": round(float(book.entry_price), 2) if book.entry_price else None,
                "ltp": round(float(ltp), 2) if ltp else None,
                "gross": round(g, 2),
                "net": round(n, 2),
            }
        )
    closed_gross = float(getattr(engine, "realized_gross", 0.0) or 0.0)
    closed_net = float(getattr(engine, "realized_net", 0.0) or 0.0)
    return {
        "gross": round(gross, 2),
        "net": round(net, 2),
        "held": len(stocks),
        "stocks": stocks,
        "closed_gross": round(closed_gross, 2),
        "closed_net": round(closed_net, 2),
    }


def _point(r, mode: str) -> dict:
    """One stored row as the API sends it: open, closed and their total (the day's P&L at that minute)."""
    cg = float(r["closed_gross"] or 0.0)
    cn = float(r["closed_net"] or 0.0)
    return {
        "t": r["minute"],
        "mode": mode,
        "gross": r["gross"],
        "net": r["net"],
        "closed_gross": round(cg, 2),
        "closed_net": round(cn, 2),
        "total_gross": round(cg + float(r["gross"] or 0.0), 2),
        "total_net": round(cn + float(r["net"] or 0.0), 2),
        "held": r["held"],
        "stocks": json.loads(r["stocks"] or "[]"),
    }


def _mode(engine) -> str:
    cfg = getattr(engine, "_cfg_cache", None)
    return str(getattr(cfg, "trading_mode", None) or "PAPER") if cfg is not None else "PAPER"


def save(minute: dt.datetime, rows: Iterable[tuple[str, str, dict]]) -> int:
    """Store one minute's points ((desk, mode, sample) each). Never raises: the log must not hurt the bots."""
    stamp = minute.astimezone(IST).replace(second=0, microsecond=0)
    day, at = stamp.date().isoformat(), stamp.isoformat(timespec="minutes")
    data = [
        (day, at, desk, mode, s["gross"], s["net"], s["held"], json.dumps(s["stocks"], separators=(",", ":")),
         s.get("closed_gross", 0.0), s.get("closed_net", 0.0))
        for desk, mode, s in rows
    ]
    if not data:
        return 0
    try:
        with _lock, _connect() as con:
            con.executemany(
                "INSERT OR REPLACE INTO open_pnl (day, minute, desk, mode, gross, net, held, stocks, closed_gross, closed_net)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                data,
            )
            cutoff = (stamp.date() - dt.timedelta(days=keep_days())).isoformat()
            con.execute("DELETE FROM open_pnl WHERE day < ?", (cutoff,))
        return len(data)
    except Exception:  # noqa: BLE001
        log.exception("could not save the open P&L log")
        return 0


def days(desk: str | None = None, limit: int = 120) -> list[dict]:
    where, args = ("WHERE desk = ?", [desk]) if desk else ("", [])
    with _lock, _connect() as con:
        out = con.execute(
            f"SELECT day, COUNT(*) AS points, SUM(held > 0) AS held FROM open_pnl {where} GROUP BY day ORDER BY day DESC LIMIT ?",
            (*args, limit),
        ).fetchall()
    return [{"day": r["day"], "points": r["points"], "held_points": r["held"] or 0} for r in out]


def closed_days() -> set[str]:
    """The market days whose points kept the closed P&L too. Days logged before it was saved read only the open
    trades: their "day P&L" falls back to ₹0 as each trade closes, whatever the day made."""
    with _lock, _connect() as con:
        out = con.execute("SELECT DISTINCT day FROM open_pnl WHERE closed_gross IS NOT NULL").fetchall()
    return {r["day"] for r in out}


def points(day: str, desk: str) -> list[dict]:
    with _lock, _connect() as con:
        out = con.execute(
            "SELECT minute, mode, gross, net, held, stocks, closed_gross, closed_net FROM open_pnl"
            " WHERE day = ? AND desk = ? ORDER BY minute",
            (day, desk),
        ).fetchall()
    return [_point(r, r["mode"]) for r in out]


def market_totals(days: list[str], desks: list[str], mode: str) -> dict[str, dict[str, list[tuple[str, float, float]]]]:
    """Market days' P&L (closed + open) per logged minute of each desk while it was in `mode`: {day: {desk: [("HH:MM",
    before charges, after charges)]}}. The figures of `points` without reading every held stock (live_book.curves)."""
    if not days or not desks:
        return {}
    marks = lambda xs: ",".join("?" * len(xs))  # noqa: E731
    with _lock, _connect() as con:
        rows = con.execute(
            "SELECT day, desk, minute, gross, net, closed_gross, closed_net FROM open_pnl"
            f" WHERE mode = ? AND day IN ({marks(days)}) AND desk IN ({marks(desks)}) ORDER BY minute",
            (mode, *days, *desks),
        ).fetchall()
    out: dict[str, dict[str, list[tuple[str, float, float]]]] = {}
    for day, desk, minute, gross, net, cg, cn in rows:
        out.setdefault(day, {}).setdefault(desk, []).append(
            (str(minute)[11:16], round(float(cg or 0.0) + float(gross or 0.0), 2), round(float(cn or 0.0) + float(net or 0.0), 2)))
    return out


def by_stock(series: list[dict], closed: list[tuple[str, str, float]]) -> dict[str, list[dict]]:
    """Each stock's P&L through the day, one point per logged minute (before charges).

    `closed` is the day's closed trades of that book as (symbol, exit "HH:MM", gross P&L). At each minute a
    stock's total is its closed trades up to that minute plus its open P&L in the point."""
    names = sorted({s.get("symbol") for p in series for s in p.get("stocks") or [] if s.get("symbol")} | {c[0] for c in closed})
    out: dict[str, list[dict]] = {}
    for name in names:
        mine = sorted((at, g) for sym, at, g in closed if sym == name)
        rows = []
        for p in series:
            minute = str(p["t"])[11:16]
            done = round(sum(g for at, g in mine if at <= minute), 2)
            held = next((s for s in p.get("stocks") or [] if s.get("symbol") == name), None)
            opened = float(held.get("gross", held.get("net")) or 0.0) if held else 0.0
            rows.append({"t": p["t"], "closed": done, "open": round(opened, 2), "total": round(done + opened, 2),
                         "side": held.get("side") if held else None})
        out[name] = rows
    return out


def summary(series: list[dict], key: str = "total_gross") -> dict | None:
    """High, low and last of the day's P&L (closed + open, before charges by default), with when."""
    if not series:
        return None
    val = lambda p: p.get(key, p["gross"])  # noqa: E731
    high = max(series, key=val)
    low = min(series, key=val)
    return {
        "high": val(high),
        "high_at": high["t"],
        "low": val(low),
        "low_at": low["t"],
        "last": val(series[-1]),
        "last_at": series[-1]["t"],
        "basis": key,
        "open": summary(series, "gross") if key != "gross" else None,
    }


# ---- replays: the same figure, one point per replayed minute, kept per run ------------------


def delete_replay_day(run_id: int, day: dt.date) -> int:
    """Drop one replayed day's points (a rewind plays the day again). Never raises."""
    try:
        with _lock, _connect() as con:
            cur = con.execute("DELETE FROM replay_pnl WHERE run_id = ? AND day = ?", (int(run_id), day.isoformat()))
            return int(cur.rowcount or 0)
    except Exception:  # noqa: BLE001
        log.exception("could not drop replay %s's points for %s", run_id, day)
        return 0


def save_replay(run_id: int, bot: int, rows: Iterable[tuple[dt.datetime, dict]]) -> int:
    """Store a replay's points ((replay minute, sample) each). Never raises: the log must not hurt the replay."""
    now = dt.datetime.now(dt.timezone.utc)
    data = []
    for minute, s in rows:
        stamp = minute.astimezone(IST).replace(second=0, microsecond=0)
        data.append(
            (
                int(run_id), int(bot), stamp.date().isoformat(), stamp.isoformat(timespec="minutes"),
                s["gross"], s["net"], s["held"], json.dumps(s["stocks"], separators=(",", ":")),
                now.isoformat(timespec="seconds"), s.get("closed_gross", 0.0), s.get("closed_net", 0.0),
            )
        )
    if not data:
        return 0
    try:
        with _lock, _connect() as con:
            con.executemany(
                "INSERT OR REPLACE INTO replay_pnl (run_id, bot, day, minute, gross, net, held, stocks, saved_at,"
                " closed_gross, closed_net) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                data,
            )
            cutoff = (now - dt.timedelta(days=keep_days())).isoformat(timespec="seconds")
            con.execute("DELETE FROM replay_pnl WHERE saved_at < ?", (cutoff,))
        return len(data)
    except Exception:  # noqa: BLE001
        log.exception("could not save the replay's open P&L log")
        return 0


def delete_replay(run_id: int) -> None:
    try:
        with _lock, _connect() as con:
            con.execute("DELETE FROM replay_pnl WHERE run_id = ?", (int(run_id),))
            con.execute("DELETE FROM replay_best WHERE run_id = ?", (int(run_id),))
    except Exception:  # noqa: BLE001
        log.exception("could not delete a replay's open P&L log")


def replay_runs(bot: int, limit: int = 100) -> list[dict]:
    """A bot's replay runs with recorded points, newest first: their days and point counts."""
    with _lock, _connect() as con:
        out = con.execute(
            "SELECT run_id, MIN(day) AS first, MAX(day) AS last, COUNT(DISTINCT day) AS days, COUNT(*) AS points,"
            " MAX(saved_at) AS saved_at FROM replay_pnl WHERE bot = ? GROUP BY run_id ORDER BY run_id DESC LIMIT ?",
            (int(bot), limit),
        ).fetchall()
    return [dict(r) for r in out]


def all_replay_runs(limit: int = 200) -> list[dict]:
    """Every bot's replay runs with recorded points, newest first (the P&L dashboard's run picker)."""
    with _lock, _connect() as con:
        out = con.execute(
            "SELECT run_id, MIN(bot) AS bot, MIN(day) AS first, MAX(day) AS last, COUNT(DISTINCT day) AS days,"
            " COUNT(*) AS points, MAX(saved_at) AS saved_at FROM replay_pnl GROUP BY run_id ORDER BY run_id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [dict(r) for r in out]


def replay_days(run_id: int) -> list[dict]:
    with _lock, _connect() as con:
        out = con.execute(
            "SELECT day, COUNT(*) AS points, SUM(held > 0) AS held FROM replay_pnl WHERE run_id = ? GROUP BY day ORDER BY day",
            (int(run_id),),
        ).fetchall()
    return [{"day": r["day"], "points": r["points"], "held_points": r["held"] or 0} for r in out]


def replay_points(run_id: int, day: str) -> list[dict]:
    with _lock, _connect() as con:
        out = con.execute(
            "SELECT minute, gross, net, held, stocks, closed_gross, closed_net FROM replay_pnl"
            " WHERE run_id = ? AND day = ? ORDER BY minute",
            (int(run_id), day),
        ).fetchall()
    return [_point(r, "REPLAY") for r in out]


def replay_totals(run_id: int) -> dict[str, list[tuple[str, float, float]]]:
    """Each replayed day's P&L (closed + open) per logged minute as ("HH:MM", before charges, after charges): the same
    figures as `replay_points`, without reading every held stock, so a long run is read quickly."""
    with _lock, _connect() as con:
        rows = con.execute(
            "SELECT day, minute, gross, net, closed_gross, closed_net FROM replay_pnl WHERE run_id = ? ORDER BY minute",
            (int(run_id),),
        ).fetchall()
    out: dict[str, list[tuple[str, float, float]]] = {}
    for day, minute, gross, net, cg, cn in rows:
        out.setdefault(day, []).append(
            (str(minute)[11:16], round(float(cg or 0.0) + float(gross or 0.0), 2), round(float(cn or 0.0) + float(net or 0.0), 2))
        )
    return out


def saved_best(run_ids: list[int], basis: str) -> dict[int, tuple[str, dict]]:
    """The kept best stop loss / target of each run (run_analysis.best_pairs): run id -> (stamp, result). Never raises."""
    if not run_ids:
        return {}
    try:
        with _lock, _connect() as con:
            rows = con.execute(
                f"SELECT run_id, stamp, result FROM replay_best WHERE basis = ? AND run_id IN ({','.join('?' * len(run_ids))})",
                (basis, *map(int, run_ids)),
            ).fetchall()
        return {int(r["run_id"]): (r["stamp"], json.loads(r["result"])) for r in rows}
    except Exception:  # noqa: BLE001
        log.exception("could not read the kept best stop / target")
        return {}


def save_best(run_id: int, basis: str, stamp: str, result: dict) -> None:
    """Keep a run's best stop loss / target, so the list does not work it out again. Never raises."""
    try:
        with _lock, _connect() as con:
            con.execute(
                "INSERT OR REPLACE INTO replay_best (run_id, basis, stamp, result) VALUES (?, ?, ?, ?)",
                (int(run_id), basis, stamp, json.dumps(result, separators=(",", ":"))),
            )
    except Exception:  # noqa: BLE001
        log.exception("could not keep replay %s's best stop / target", run_id)


def stock_windows(asks: list[dict]) -> dict:
    """One stock's open P&L (before charges) at every logged minute of each ask's window, all read on one connection.

    An ask: {"key", "day" (YYYY-MM-DD), "symbol", "side" (LONG / SHORT), "entry" (fill price or None), "start" / "end"
    ("HH:MM"; end None = to the day's last point), and "run_id" (a replay's run) or "desk" with an optional "mode"
    (a market day)}. Each answer is [("HH:MM", gross), ...] for the minutes the stock was held on that side at that fill
    (so a reverse or a later trade on the stock is left out). For the blotter's small P&L line graph (trade_curve.py).
    Never raises: a missing log gives no points."""
    out: dict = {}
    if not asks:
        return out
    try:
        with _lock, _connect() as con:
            for ask in asks:
                day = str(ask["day"])
                lo = f"{day}T{ask['start']}"
                hi = f"{day}T{ask['end']}~" if ask.get("end") else f"{day}T~"
                if ask.get("run_id") is not None:
                    rows = con.execute(
                        "SELECT minute, stocks FROM replay_pnl WHERE run_id = ? AND minute >= ? AND minute <= ? ORDER BY minute",
                        (int(ask["run_id"]), lo, hi),
                    ).fetchall()
                elif ask.get("desk"):
                    sql = "SELECT minute, stocks FROM open_pnl WHERE desk = ? AND minute >= ? AND minute <= ?"
                    args: list = [str(ask["desk"]), lo, hi]
                    if ask.get("mode"):
                        sql += " AND mode = ?"
                        args.append(str(ask["mode"]))
                    rows = con.execute(sql + " ORDER BY minute", args).fetchall()
                else:
                    continue
                sym = str(ask["symbol"]).upper()
                side = str(ask.get("side") or "").upper()
                entry = ask.get("entry")
                near = max(0.05, abs(float(entry)) * 0.0005) if entry else None
                pts = []
                for r in rows:
                    if sym not in (r["stocks"] or ""):
                        continue  # cheap skip before the JSON read
                    for held in json.loads(r["stocks"] or "[]"):
                        if str(held.get("symbol") or "").upper() != sym or str(held.get("side") or "").upper() != side:
                            continue
                        if near is not None and held.get("entry") is not None and abs(float(held["entry"]) - float(entry)) > near:
                            continue
                        value = held.get("gross", held.get("net"))
                        if value is not None:
                            pts.append((str(r["minute"])[11:16], round(float(value), 2)))
                        break
                out[ask["key"]] = pts
    except Exception:  # noqa: BLE001 - display only
        log.exception("could not read the P&L log for trade lines")
    return out


def replay_swings(run_id: int) -> dict[str, dict]:
    """Each replayed day's highest and lowest P&L (closed + open, at each logged minute), with when and which came
    first: the run detail's day rows. Before charges (`high` / `low`) and after (`high_net` / `low_net`). Never raises."""
    try:
        with _lock, _connect() as con:
            rows = con.execute(
                "SELECT day, minute, gross, net, closed_gross, closed_net FROM replay_pnl WHERE run_id = ?"
                " ORDER BY day, minute",
                (int(run_id),),
            ).fetchall()
    except Exception:  # noqa: BLE001
        log.exception("could not read replay %s's P&L log", run_id)
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        g = round(float(r["closed_gross"] or 0.0) + float(r["gross"] or 0.0), 2)
        n = round(float(r["closed_net"] or 0.0) + float(r["net"] or 0.0), 2)
        t = str(r["minute"])[11:16]
        d = out.get(r["day"])
        if d is None:
            out[r["day"]] = {"high": g, "high_at": t, "low": g, "low_at": t, "high_net": n, "high_net_at": t,
                             "low_net": n, "low_net_at": t, "last": g, "last_at": t, "points": 1}
            continue
        d["points"] += 1
        d["last"], d["last_at"] = g, t
        if g > d["high"]:
            d["high"], d["high_at"] = g, t
        if g < d["low"]:
            d["low"], d["low_at"] = g, t
        if n > d["high_net"]:
            d["high_net"], d["high_net_at"] = n, t
        if n < d["low_net"]:
            d["low_net"], d["low_net_at"] = n, t
    for d in out.values():
        d["first"] = _first(d["high"], d["high_at"], d["low"], d["low_at"])
        d["first_net"] = _first(d["high_net"], d["high_net_at"], d["low_net"], d["low_net_at"])
    return out


def _first(high: float, high_at: str, low: float, low_at: str) -> str | None:
    """HIGH / LOW: which of the day's extremes came first (None when the P&L never left 0)."""
    if high <= 0 and low >= 0:
        return None
    if high <= 0:
        return "LOW"
    if low >= 0:
        return "HIGH"
    return "HIGH" if high_at < low_at else "LOW" if low_at < high_at else None


class ReplayRecorder:
    """Collects one point per replayed minute and saves them in batches, off the event loop."""

    BATCH = 30

    def __init__(self, run_id: int | None, bot: int) -> None:
        self.run_id = run_id
        self.bot = int(bot)
        self._last: str | None = None
        self._buffer: list[tuple[dt.datetime, dict]] = []
        self._tasks: set = set()
        # The day's best P&L (closed + open, before charges) over the points kept, and whether it ever left 0:
        # the automatic profit safety net sizes the next days from it (all_bots_guard.usual_day).
        self.best = 0.0
        self.active = False

    def note(self, engine, clock: dt.datetime) -> None:
        """Called after each replay tick: keeps the first tick of each new replay minute."""
        if self.run_id is None:
            return
        key = clock.strftime("%Y-%m-%d %H:%M")
        if key == self._last:
            return
        self._last = key
        try:
            point = sample(engine)
        except Exception:  # noqa: BLE001
            log.exception("could not read the replay's open P&L")
            return
        self._buffer.append((clock, point))
        total = float(point.get("closed_gross") or 0.0) + float(point.get("gross") or 0.0)
        self.active = self.active or abs(total) > 1e-9
        self.best = max(self.best, total)
        if len(self._buffer) >= self.BATCH:
            self.flush()

    def flush(self) -> None:
        if not self._buffer or self.run_id is None:
            return
        rows, self._buffer = self._buffer, []
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            save_replay(self.run_id, self.bot, rows)
            return
        task = loop.create_task(asyncio.to_thread(save_replay, self.run_id, self.bot, rows))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


class OpenPnlRecorder:
    """Every minute while NSE is open, one point per desk."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None

    def start(self, desks: Callable[[], list[tuple[str, object]]]) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.get_running_loop().create_task(self._loop(desks))

    def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def _loop(self, desks: Callable[[], list[tuple[str, object]]]) -> None:
        while True:
            now = dt.datetime.now(IST)
            # Wake just after each minute starts, so a point is that minute's figure.
            await asyncio.sleep(max(1.0, EVERY_SEC - now.second - now.microsecond / 1e6 + 1))
            try:
                await self.record_once(desks)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("open P&L sample failed")

    async def record_once(self, desks: Callable[[], list[tuple[str, object]]], now: dt.datetime | None = None) -> int:
        now = now or dt.datetime.now(IST)
        if not market_is_open(now):
            return 0
        rows = []
        for desk, engine in desks():
            try:
                rows.append((desk, "RESEARCH" if desk == "research" else _mode(engine), sample(engine)))
            except Exception:  # noqa: BLE001
                log.exception("could not read desk %s's open P&L", desk)
        return await asyncio.to_thread(save, now, rows)
