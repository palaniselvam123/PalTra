"""What the bot read on each closed candle, in its own words (display only).

Owner's request: hovering a candle on the chart said vague or wrong things ("the bot enters on a fresh cross" on a bot
that only trades the three-SMA stack), because the chart guessed from the candles in the browser. Now the bot itself
writes one note per closed candle of each armed or held stock (`StrategyEngine._note_candles`, at the end of every pass
that saw a new closed candle of that stock), after it has acted on that candle:

* flat: what its entry signal read (the three-SMA stack, the SMA cross, or the entry mode's own signal line), and when
  a signal asked for an order, either the order it placed or the exact refusal (`apply_signal`'s words, kept by
  `_note_skip`), plus every ticked entry check with ✓ / ✗ and its numbers (`strategy_engine.entry_checks` and the
  checks `_entry_checks` adds), the entry hours, and whether the bot was running;
* in a trade: the stop and target levels against the candle's high / low, and each exit that is on with its reading
  (counter candles so far, fast / medium SMAs, the SMA cross, Supertrend, the SMA 9 slope / V-turn), so the note says
  why none of them closed the trade; the rest of the exits that are on are named ("on, did not fire").

Each note also carries the trades opened / closed inside the candle (`events`) and the bot's signal line if this
candle changed it. Kept in memory per stock (`StrategyEngine._why_log`, last `KEEP` notes; the chart payload's
`candle_notes`) and, in a replay, saved per run in its own SQLite file next to the SMA DB (`candle_why.db`,
`CANDLE_WHY_FILE`; a run's notes go with the run, an unfinished day's with a resume / rewind), so a finished backtest's
chart (`/api/history?run_id=`) shows them. A live desk's notes are saved too (every few minutes and at shutdown,
`main._save_live_why` → `save_live`, key `live_key`: -(bot × 10), research -13, kept `LIVE_KEEP_DAYS`), so the chart of
an earlier live day (`/api/history` without a run, e.g. the blotter's chart button) shows them after a restart. The
notes are stored compressed (`pack`), and `tidy` (run by `main._why_tidy_loop` while NSE is closed) keeps a backtest's
notes only for the newest `KEEP_RUNS` runs and the starred ones: at one note per stock and candle the file had grown to
2.6 GB in 17 days and filled the disk. An older run loses only the hover notes on its chart. Nothing in the strategy reads this; no order path.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from typing import Iterable

import pandas as pd

log = logging.getLogger("sma.candlewhy")

KEEP = 600  # notes kept per stock in memory
TAIL_BARS = 600  # candles a note reads (enough for the slow SMA, ATR, Supertrend and today's VWAP)
EVENT_GRACE_SEC = 90  # an order placed this long after a candle closed counts as that candle's decision

_lock = threading.Lock()


# ---- storage (replays) --------------------------------------------------------------------------------------


def path() -> Path:
    """CANDLE_WHY_FILE, else next to the SMA terminal's SQLite file (the Fly volume), else here."""
    explicit = os.environ.get("CANDLE_WHY_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("candle_why.db")
    return Path("candle_why.db")


def _connect() -> sqlite3.Connection:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(file, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS candle_why (
            run_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            symbol TEXT NOT NULL,
            ts INTEGER NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (run_id, symbol, ts)
        );
        CREATE INDEX IF NOT EXISTS candle_why_day ON candle_why (run_id, day);
        """
    )
    return con


def _day_of(ts: int) -> str:
    from groww_client import IST

    return dt.datetime.fromtimestamp(int(ts), IST).date().isoformat()


def save(run_id: int, rows: Iterable[tuple[str, dict]]) -> int:
    """Store (symbol, note) pairs of a run. Never raises: the notes must not hurt the replay."""
    data = [
        (int(run_id), _day_of(note["start"]), symbol, int(note["start"]), pack(note))
        for symbol, note in rows
    ]
    if not data:
        return 0
    try:
        with _lock, _connect() as con:
            con.executemany(
                "INSERT OR REPLACE INTO candle_why (run_id, day, symbol, ts, data) VALUES (?, ?, ?, ?, ?)", data
            )
        return len(data)
    except Exception:  # noqa: BLE001
        log.exception("could not save run %s's candle notes", run_id)
        return 0


def delete_run(run_id: int, days: list[str] | None = None) -> int:
    """Drop a run's notes (all, or those days). Never raises."""
    try:
        with _lock, _connect() as con:
            if days is None:
                cur = con.execute("DELETE FROM candle_why WHERE run_id = ?", (int(run_id),))
            else:
                cur = con.executemany(
                    "DELETE FROM candle_why WHERE run_id = ? AND day = ?", [(int(run_id), d) for d in days]
                )
            return int(cur.rowcount or 0)
    except Exception:  # noqa: BLE001
        log.exception("could not drop run %s's candle notes", run_id)
        return 0


# ---- keeping the file small ------------------------------------------------------------------------------------


KEEP_RUNS = 50  # the newest backtest runs that keep their notes (starred runs always do)
TIDY_ROWS = 500  # old plain notes compressed per step, so nobody waits long for the file
TIDY_PAUSE_SEC = 0.05


# The notes' usual words (from made-up test candles), shared by every note: a note is too short to compress well alone
# (a third saved), with these it takes a fifth or less. NEVER change this file: saved notes cannot be read without it.
WORDS = Path(__file__).with_name("candle_why_words.txt").read_bytes()


def _squeeze(text: str) -> bytes:
    z = zlib.compressobj(6, zdict=WORDS)
    return z.compress(text.encode()) + z.flush()


def pack(note: dict) -> bytes:
    """One note as stored: its JSON, compressed."""
    return _squeeze(json.dumps(note, separators=(",", ":")))


def unpack(data: str | bytes) -> dict:
    """A stored note back (notes saved before compression are plain JSON text)."""
    return json.loads(zlib.decompressobj(zdict=WORDS).decompress(data) if isinstance(data, bytes) else data)


def _runs_to_keep() -> set[int]:
    """The newest KEEP_RUNS runs, the starred ones and any that is playing. Raises when they cannot be read."""
    from database import session_factory
    from models import ReplayRun
    from replay import favorite_ids

    with session_factory()() as db:
        newest = {i for (i,) in db.query(ReplayRun.id).order_by(ReplayRun.id.desc()).limit(KEEP_RUNS)}
        playing = {i for (i,) in db.query(ReplayRun.id).filter(ReplayRun.status == "RUNNING")}
    return newest | playing | favorite_ids()


def tidy(may_run=lambda: True) -> dict:
    """Drop the notes of older backtests, then compress the notes saved as plain text, in small steps; `may_run` is
    asked before each step (False = stop here, the next call goes on). SQLite reuses the room inside the file, so the
    file stops growing but does not get smaller. Blocking: call it in a thread. Never raises."""
    out = {"runs": 0, "dropped": 0, "packed": 0}
    try:
        with _lock, _connect() as con:
            days = con.execute("SELECT DISTINCT run_id, day FROM candle_why WHERE run_id > 0").fetchall()
        keep = _runs_to_keep()  # read after the notes' runs, so a run started meanwhile is never on the list
        old = [(r["run_id"], r["day"]) for r in days if r["run_id"] not in keep]
        out["runs"] = len({run for run, _ in old})
        for run, day in old:
            if not may_run():
                return out
            with _lock, _connect() as con:
                out["dropped"] += con.execute("DELETE FROM candle_why WHERE run_id = ? AND day = ?", (run, day)).rowcount
            time.sleep(TIDY_PAUSE_SEC)
        with _lock, _connect() as con:
            done = con.execute("PRAGMA user_version").fetchone()[0] >= 1
        last = 0
        while not done:
            if not may_run():
                return out
            with _lock, _connect() as con:
                rows = con.execute(
                    "SELECT rowid AS id, data FROM candle_why WHERE rowid > ? ORDER BY rowid LIMIT ?", (last, TIDY_ROWS)
                ).fetchall()
                plain_rows = [(_squeeze(r["data"]), r["id"]) for r in rows if isinstance(r["data"], str)]
                con.executemany("UPDATE candle_why SET data = ? WHERE rowid = ?", plain_rows)
                out["packed"] += len(plain_rows)
                if rows:
                    last = rows[-1]["id"]
                else:
                    con.execute("PRAGMA user_version = 1")  # every note is compressed; new ones are saved that way
                    done = True
            time.sleep(TIDY_PAUSE_SEC)
    except Exception:  # noqa: BLE001
        log.exception("could not tidy the candle notes")
    return out


LIVE_KEEP_DAYS = 30  # a live desk's notes are kept this many days
LIVE_KEEP_ROWS = 5000  # notes a live engine holds for the next save at most
_pruned_day: str | None = None


def live_key(bot: int, research: bool = False) -> int:
    """The key a live desk's notes are saved under (negative, never a replay run's id): -(bot × 10), research -13."""
    return -13 if research else -(int(bot) * 10)


def save_live(key: int, rows: list[tuple[str, dict]]) -> int:
    """Store a live desk's notes since the last save (owner's request: the chart of an earlier live day said "the bot
    kept no notes"), and once a day drop live notes older than LIVE_KEEP_DAYS. Never raises."""
    global _pruned_day
    saved = save(key, rows)
    today = dt.date.today().isoformat()
    if _pruned_day != today:
        _pruned_day = today
        cut = (dt.date.today() - dt.timedelta(days=LIVE_KEEP_DAYS)).isoformat()
        try:
            with _lock, _connect() as con:
                con.execute("DELETE FROM candle_why WHERE run_id < 0 AND day < ?", (cut,))
        except Exception:  # noqa: BLE001
            log.exception("could not prune the live candle notes")
    return saved


def merged(saved: list[dict], memory: list[dict], start: int, end: int) -> list[dict]:
    """Saved and in-memory notes of one stock, one per candle (memory wins), in [start, end], oldest first."""
    by_start: dict[int, dict] = {}
    for note in [*saved, *memory]:
        try:
            ts = int(note.get("start"))
        except (TypeError, ValueError):
            continue
        if start <= ts <= end:
            by_start[ts] = note
    return [by_start[k] for k in sorted(by_start)]


def for_run(run_id: int, symbol: str, start: int, end: int) -> list[dict]:
    """A run's saved notes for one stock whose candle began in [start, end], oldest first."""
    try:
        with _lock, _connect() as con:
            rows = con.execute(
                "SELECT data FROM candle_why WHERE run_id = ? AND symbol = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                (int(run_id), (symbol or "").upper(), int(start), int(end)),
            ).fetchall()
    except Exception:  # noqa: BLE001
        log.exception("could not read run %s's candle notes", run_id)
        return []
    return [unpack(r["data"]) for r in rows]


# ---- the signal line, with when each stock's line last changed ------------------------------------------------


class SignalLines(dict):
    """The engine's per-stock signal line (`StrategyEngine._signals`), noting when each line was set (engine clock),
    so a candle's note quotes the line only when that candle changed it."""

    def __init__(self, clock=None):
        super().__init__()
        self.clock = clock
        self.at: dict[str, float] = {}

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        try:
            self.at[key] = float(self.clock().timestamp()) if self.clock else 0.0
        except Exception:  # noqa: BLE001
            self.at[key] = 0.0


# ---- helpers ---------------------------------------------------------------------------------------------------


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(out) else out


def _px(value) -> str:
    v = _num(value)
    return "-" if v is None else f"{v:,.2f}"


def _clock(ts: float) -> str:
    from groww_client import IST

    return dt.datetime.fromtimestamp(float(ts), IST).strftime("%H:%M")


def _entry_ts(pos) -> float:
    from groww_client import IST

    opened = pos.entry_time
    return (opened if opened.tzinfo else opened.replace(tzinfo=IST)).timestamp()


def line(ok: bool | None, text: str) -> dict:
    """One reading: ok True = lets it through / holds the trade, False = says no / would close, None = information."""
    return {"ok": None if ok is None else bool(ok), "text": str(text)[:300]}


def check_lines(texts: list[str]) -> list[dict]:
    """`entry_checks`' "✅ …" / "❌ …" strings as readings."""
    out = []
    for t in texts:
        t = str(t or "")
        if t.startswith("✅"):
            out.append(line(True, t[1:].strip()))
        elif t.startswith("❌"):
            out.append(line(False, t[1:].strip()))
        elif t:
            out.append(line(None, t))
    return out


def extra_check_lines(block: str | None, shown: list[dict]) -> list[dict]:
    """Refusals from `_entry_checks` that `entry_checks` does not list (executed volume, order flow, smaller candles,
    patterns, Nifty, live SMA, Most active), each as a ✗ reading."""
    if not block:
        return []
    known = " ".join(x["text"] for x in shown).lower()
    out = []
    for part in str(block).split("; "):
        p = part.strip()
        if p and p.lower() not in known:
            out.append(line(False, p))
    return out


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:] if text[:2] != "SM" else text


_STATUS = {
    "DAY_COMPLETED": "had finished for the day (its square-off or a daily limit was reached)",
    "HALTED": "was halted (a loss limit, the trade cap or a panic)",
    "PAUSED": "was paused",
    "STOPPED": "was stopped",
}


def _status_words(status: str) -> str:
    return _STATUS.get((status or "").upper(), f"was {(status or 'not running').lower()}")


def _exit_words(e: dict) -> str:
    side = "buy" if e.get("side") == "LONG" else "short"
    try:
        from strategy_engine import _ALERT_REASON

        reason = _ALERT_REASON.get(e.get("reason") or "", "") or str(e.get("reason") or "closed").replace("_", " ").lower()
    except Exception:  # noqa: BLE001
        reason = str(e.get("reason") or "closed")
    text = f"Closed the {side} at {_px(e.get('price'))} ({_clock(e['t'])}): {reason}"
    detail = str(e.get("detail") or "")
    if " — " in detail:
        text += f" — {detail.split(' — ', 1)[1]}"
    gross = _num(e.get("gross"))
    if gross is not None:
        text += f" (P&L before charges {gross:+,.0f})"
    return text + "."


_ASKED = {
    "SMA_CROSS": "the SMA cross", "STACK_WIDEN": "the three-SMA entry", "GAP_MODE": "SMA gap mode",
    "JOIN_TREND": "join the morning trend", "LATE_ENTRY": "late entry", "EARLY_REVERSAL": "the early reversal entry",
    "COUNTER_REENTRY": "the counter-candle re-entry", "SMA9_TURN": "the SMA 9 turn entry", "ALWAYS_IN": "always in a trade",
    "CANDLE_COLOUR": "the candle colour", "CANDLE_PATTERN": "a candle pattern", "NTH_CANDLE": "the second candle",
    "TREND_QUALITY": "the trend score entry", "AUTO_ARM_TREND": "the auto-arm entry", "EXECUTED_VOLUME": "executed volume",
}


def _asked_words(why: str) -> str:
    base = str(why or "SMA_CROSS").split(":", 1)[0].split("@", 1)[0]
    if base.startswith("SETUP_"):
        return f"the {base[6:].replace('_', ' ').lower()} setup"
    return _ASKED.get(base, base.replace("_", " ").lower() or "a signal")


def _opens_nothing(cfg, why: str) -> str:
    """Why this signal could not open a trade whatever the checks said ("only this opens trades"), or ""."""
    try:
        import setups
        import stack_entry

        if stack_entry.blocks(cfg, why or "SMA_CROSS"):
            return "only the three-SMA stack opens trades on this bot"
        if setups.blocks(cfg, why or "SMA_CROSS"):
            return "only the technical setups open trades on this bot"
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _side_word(side: str | None) -> str:
    return "buy" if side == "LONG" else "sell" if side == "SHORT" else "-"


# ---- exits while in a trade ------------------------------------------------------------------------------------


def _after_entry(closed: pd.DataFrame, entry_ts: float, minutes: int) -> pd.DataFrame:
    ts = pd.to_numeric(closed["ts"], errors="coerce")
    return closed[ts + minutes * 60 > entry_ts]


def _counter_reading(closed: pd.DataFrame, pos, cfg, entry_ts: float, minutes: int) -> dict | None:
    import counter_candles
    import heikin_ashi
    import recovery

    count = counter_candles.exit_count(cfg)
    if count <= 0:
        return None
    if recovery.slow_exit_on(cfg):
        return line(None, "Counter-candle exit: skipped while the slow SMA exit is on")
    view = heikin_ashi.view(closed, cfg, "exit")
    after = _after_entry(view, entry_ts, minutes)
    towards = counter_candles.against(pos.signal_direction)
    how = counter_candles.rule(cfg)
    colour = "green" if towards == "LONG" else "red"
    streak = 0
    rows = list(after.itertuples(index=False))
    for i in range(len(rows) - 1, -1, -1):
        r = rows[i]
        o, c = _num(getattr(r, "open", None)), _num(getattr(r, "close", None))
        p = _num(getattr(rows[i - 1], "close", None)) if i > 0 else None
        up_colour = c is not None and o is not None and (c > o if towards == "LONG" else c < o)
        up_close = c is not None and p is not None and (c > p if towards == "LONG" else c < p)
        hit = up_colour if how == "COLOUR" else up_close if how == "CLOSES" else (up_colour and up_close)
        if not hit:
            break
        streak += 1
    want = f"{count} {colour} candle{'s' if count > 1 else ''} in a row" if how == "COLOUR" else (
        f"{count} candle{'s' if count > 1 else ''} closing {'up' if towards == 'LONG' else 'down'} in a row")
    if streak < count:
        return line(True, f"Counter-candle exit: {streak} of {count} needed against the trade since the entry "
                          f"(it closes on {want}{', past the fast SMA' if counter_candles.need_fast(cfg) else ''})")
    _hit, note = counter_candles.run_towards(
        view, towards, count, how, counter_candles.need_fast(cfg), counter_candles.min_body(cfg),
    )
    return line(True, f"Counter-candle exit held: {note or want}")


def _triple_reading(closed: pd.DataFrame, pos, cfg) -> dict | None:
    import triple_exit

    if not triple_exit.on(cfg):
        return None
    fast_n, mid_n = int(getattr(cfg, "sma_fast", 9) or 9), triple_exit.medium(cfg)
    close = pd.to_numeric(closed["close"], errors="coerce")
    f, m = close.rolling(fast_n).mean().iloc[-1], close.rolling(mid_n).mean().iloc[-1]
    if pd.isna(f) or pd.isna(m):
        return line(None, f"Fast / medium SMA exit: SMA {mid_n} not formed yet")
    side = pos.signal_direction
    holds = f > m if side == "LONG" else f < m
    rel = "above" if f > m else "below"
    return line(holds, f"Fast / medium SMA exit: SMA {fast_n} {_px(f)} is {rel} SMA {mid_n} {_px(m)}"
                       + ("" if holds else " (crossed against the trade)") +
                       f" — it closes when SMA {fast_n} crosses {'under' if side == 'LONG' else 'over'} SMA {mid_n}")


def _cross_reading(closed: pd.DataFrame, pos, cfg) -> dict | None:
    from strategy_engine import cross_exits

    if not cross_exits(cfg):
        return None
    fast_n, slow_n = int(cfg.sma_fast or 9), int(cfg.sma_slow or 21)
    f, s = _num(closed.iloc[-1].get("sma_9")), _num(closed.iloc[-1].get("sma_21"))
    if f is None or s is None:
        return line(None, f"SMA cross exit: SMA {slow_n} not formed yet")
    side = pos.signal_direction
    holds = f > s if side == "LONG" else f < s
    return line(holds, f"SMA cross exit: SMA {fast_n} {_px(f)} is {'above' if f > s else 'below'} SMA {slow_n} {_px(s)}"
                       f" — it closes on a cross {'under' if side == 'LONG' else 'over'}")


def _supertrend_reading(closed: pd.DataFrame, pos, cfg) -> dict | None:
    import supertrend

    if not supertrend.exit_on(cfg):
        return None
    period, factor = supertrend.settings(cfg)
    if len(closed) <= period:
        return line(None, "Supertrend exit: not ready")
    lines_, trend = supertrend.compute(closed, period, factor)
    if trend[-1] is None:
        return line(None, "Supertrend exit: not ready")
    up = trend[-1] == 1
    side = pos.signal_direction
    holds = up if side == "LONG" else not up
    return line(holds, f"Supertrend exit: Supertrend is {'up' if up else 'down'} ({_px(lines_[-1])}, "
                       f"close {_px(closed['close'].iloc[-1])}) — it closes when it turns {'down' if side == 'LONG' else 'up'}")


def _slope_reading(closed: pd.DataFrame, pos, cfg) -> list[dict]:
    import slope_exit

    out: list[dict] = []
    if not (slope_exit.on(cfg) or slope_exit.vturn_on(cfg)):
        return out
    value = slope_exit.slope(closed, int(cfg.sma_fast or 9), slope_exit.lookback(cfg))
    if value is None:
        return [line(None, "SMA 9 slope exits: slope not ready")]
    side = pos.signal_direction
    signed = value if side == "LONG" else -value
    way = "with" if signed >= 0 else "against"
    if slope_exit.vturn_on(cfg):
        need = slope_exit.vturn_turn_pct(cfg)
        out.append(line(signed > -need, f"V-turn exit: SMA {int(cfg.sma_fast or 9)} slope {value:+.3f}%/candle ({way} the trade)"
                                        f" — it closes at {need:g}%/candle against within {slope_exit.vturn_within(cfg)} candles"
                                        f" of a {slope_exit.vturn_move_pct(cfg):g}%/candle run with it"))
    if slope_exit.on(cfg):
        bits = []
        if slope_exit.turn_on(cfg):
            bits.append(f"turns at {slope_exit.turn_pct(cfg):g}%/candle against")
        if slope_exit.bend_pct(cfg) > 0:
            bits.append(f"bends {slope_exit.bend_pct(cfg):g}% from its steepest")
        out.append(line(True, f"SMA 9 slope exit: slope {value:+.3f}%/candle ({way} the trade) — closes when it {' or '.join(bits) or 'turns'}"))
    return out


# Exits that are on but not read out above: (is it on?, name).
def _other_exits(cfg) -> list[str]:
    names: list[str] = []

    def add(flag, name):
        try:
            if flag():
                names.append(name)
        except Exception:  # noqa: BLE001
            pass

    import cum_delta
    import ema_filter
    import exit_candle
    import flow_exit
    import loss_guard
    import macd
    import order_gate
    import indicator_lib
    import pattern_check
    import recovery
    import small_candles
    from candles import candle_minutes

    add(lambda: (getattr(cfg, "bb_exit", None) or "OFF").upper() != "OFF", "Bollinger exit")
    add(lambda: ema_filter.exit_on(cfg), "EMA cross exit")
    add(lambda: macd.exit_on(cfg), "MACD cross exit")
    add(lambda: bool(getattr(cfg, "macd_shrink_exit", False)), "MACD histogram exit")
    add(lambda: cum_delta.exit_on(cfg), "Cumulative delta divergence exit")
    add(lambda: pattern_check.exit_on(cfg), "Candle-pattern exit")
    add(lambda: indicator_lib.exit_on(cfg), "Chart-indicator exit")
    add(lambda: loss_guard.time_on(cfg), "Time stop")
    add(lambda: exit_candle.active(cfg, candle_minutes(cfg)), "Exit-candle cross")
    add(lambda: bool(small_candles.sizes(cfg)), "Smaller-candle exit")
    add(lambda: recovery.slow_exit_on(cfg), "Slow SMA exit")
    add(lambda: bool(getattr(cfg, "decel_exit", False)), "SMA 9 deceleration guard")
    add(lambda: bool(getattr(cfg, "pressure_exit", False)), "Buyers / sellers fade exit")
    add(lambda: bool(getattr(cfg, "flow_exit", False)) and flow_exit.closes(cfg), "Executed volume exit")
    add(lambda: order_gate.exit_on(cfg), "Order-flow exit")
    add(lambda: bool(getattr(cfg, "tq_exit", False)), "Trend score exit")
    add(lambda: (getattr(cfg, "pivot_target", None) or "OFF").upper() != "OFF", "Pivot target")
    add(lambda: bool(getattr(cfg, "day_target", False)), "Day high / low target")
    add(lambda: bool(getattr(cfg, "target_net", False)), "Profit safety net")
    add(lambda: float(getattr(cfg, "trade_loss_rs", 0) or 0) > 0, "Loss limit per trade")
    return names


def held_lines(engine, symbol: str, cfg, pos, raw: pd.DataFrame) -> list[dict]:
    """Each exit that is on, read on the candle that just closed, while the trade is still open."""
    from indicators import enrich

    out: list[dict] = []
    closed_raw = raw.iloc[:-1]
    bar = closed_raw.iloc[-1]
    hi, lo = _num(bar.get("high")), _num(bar.get("low"))
    side = pos.direction
    # The stop and target guard the real position (pos.direction), whatever the signal side.
    if getattr(pos, "stop_active", True) and _num(pos.sl_trigger):
        sl = float(pos.sl_trigger)
        kind = "Supertrend stop" if getattr(pos, "st_stop", False) else "VWAP stop" if getattr(pos, "vwap_stop", False) else (
            "Smart stop" if getattr(pos, "smart", False) else "Trailing stop" if getattr(pos, "tsl_points", None) else "Stop")
        if side == "LONG":
            out.append(line(True, f"{kind} at {_px(sl)}: the candle's low {_px(lo)} stayed above it ({_px((lo or sl) - sl)} away)"))
        else:
            out.append(line(True, f"{kind} at {_px(sl)}: the candle's high {_px(hi)} stayed below it ({_px(sl - (hi or sl))} away)"))
    elif not getattr(pos, "stop_active", True):
        out.append(line(None, "Stop: off for this trade"))
    target = _num(getattr(pos, "target", None))
    if target:
        if side == "LONG":
            out.append(line(True, f"Target at {_px(target)}: the candle's high {_px(hi)} did not reach it ({_px(target - (hi or target))} to go)"))
        else:
            out.append(line(True, f"Target at {_px(target)}: the candle's low {_px(lo)} did not reach it ({_px((lo or target) - target)} to go)"))
    try:
        exit_raw = engine._exit_frame(symbol, cfg)  # noqa: SLF001
        minutes = engine._exit_minutes(symbol, cfg)  # noqa: SLF001
    except Exception:  # noqa: BLE001
        exit_raw, minutes = raw, int(getattr(cfg, "candle_minutes", 1) or 1)
    if exit_raw is not None and len(exit_raw) > TAIL_BARS:
        exit_raw = exit_raw.iloc[-TAIL_BARS:].reset_index(drop=True)
    if exit_raw is None or len(exit_raw) < 3:
        out.append(line(None, "Exits: not enough candles to read"))
        return out
    enriched = enrich(exit_raw, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))
    closed = enriched.iloc[:-1]
    entry_ts = _entry_ts(pos)
    for fn in (
        lambda: _counter_reading(closed, pos, cfg, entry_ts, minutes),
        lambda: _triple_reading(closed, pos, cfg),
        lambda: _cross_reading(closed, pos, cfg),
        lambda: _supertrend_reading(closed, pos, cfg),
    ):
        try:
            got = fn()
        except Exception:  # noqa: BLE001
            log.debug("exit reading failed", exc_info=True)
            got = None
        if got:
            out.append(got)
    try:
        out.extend(_slope_reading(closed, pos, cfg))
    except Exception:  # noqa: BLE001
        log.debug("slope reading failed", exc_info=True)
    others = _other_exits(cfg)
    if others:
        out.append(line(True, f"Also on, did not close it on this candle: {', '.join(others)}"))
    return out


# ---- entries while flat ----------------------------------------------------------------------------------------


def signal_read(engine, symbol: str, cfg, raw: pd.DataFrame, enriched: pd.DataFrame) -> tuple[str | None, str, bool]:
    """(side the bot's entry signal asks for on this candle or None, what it read, the signal is the bot's own rule
    read here). Mirrors the passes: the three-SMA stack (only it, with "only this opens trades"), else the SMA cross;
    other entry modes are told by their own signal line."""
    import flow_exit
    import stack_entry
    from strategy_engine import _pick_cross, per_candle, uses_gap_mode

    if uses_gap_mode(cfg):
        return None, "SMA gap mode: a cross only arms the trade; the order waits for the gap entry level", False
    if per_candle(cfg) or flow_exit.only_mode(cfg):
        mode = (getattr(cfg, "entry_mode", None) or "SMA").upper()
        if mode == "COLOUR" and not flow_exit.only_mode(cfg):
            return colour_read(cfg, raw, enriched)
        words = {"COLOUR": "Candle colour", "PATTERN": "Candle pattern", "NTH_CANDLE": "Second candle", "FLOW": "Executed volume only"}
        return None, f"Entry mode: {words.get(mode, mode)} (its own signal line below says what it read)", False
    texts: list[str] = []
    side = None
    if stack_entry.enabled(cfg):
        got, run, note = stack_entry.call(raw, cfg)
        if got is not None:
            done = getattr(engine, "_stack_done", {}).get(symbol)
            if done is not None and done[0] == got and run is not None and run <= done[1]:
                texts.append(f"Three-SMA entry: {note}, but this widening run was already traded (entry at {_clock(done[1])})")
                got = None
            else:
                texts.append(f"Three-SMA entry: {note} → asks for a {_side_word(got)}")
        else:
            texts.append(f"Three-SMA entry: no signal — {note}")
        side = got
        if stack_entry.only(cfg):
            return side, " ".join(texts), True
    cross = _pick_cross(enriched)
    names = (f"SMA {int(cfg.sma_fast or 9)} / {int(cfg.sma_medium)} / {int(cfg.sma_slow or 21)}"
             if "sma_medium" in enriched.columns and getattr(cfg, "sma_medium", None) else
             f"SMA {int(cfg.sma_fast or 9)} / {int(cfg.sma_slow or 21)}")
    if cross:
        want = "LONG" if cross == "BULLISH" else "SHORT"
        texts.append(f"{names} {'crossed up' if want == 'LONG' else 'crossed down'} on this candle → asks for a {_side_word(want)}")
        side = side or want
    else:
        f, s = _num(enriched.iloc[-2].get("sma_9")), _num(enriched.iloc[-2].get("sma_21"))
        where = "" if f is None or s is None else f" (SMA {int(cfg.sma_fast or 9)} {'above' if f > s else 'below'} SMA {int(cfg.sma_slow or 21)})"
        texts.append(f"No {names} cross on this candle{where}")
    return side, " ".join(texts), True


def _colour_call(cfg, enriched: pd.DataFrame) -> tuple[str | None, str]:
    """("LONG" | "SHORT" | None, the colour rule's note) on the last closed colour candle (`colour_force.side`: the
    bot's own colour rule, candles in a row, body, Heikin Ashi colours for entries)."""
    import colour_force

    got, why = colour_force.side(enriched, cfg)
    return ("LONG" if got == "BULLISH" else "SHORT" if got == "BEARISH" else None), why


def colour_read(cfg, raw: pd.DataFrame, enriched: pd.DataFrame) -> tuple[str | None, str, bool]:
    """Candle-colour mode: the bot's own candle is 1 minute, the colour candle `pattern_tf` minutes. On the minute
    that closes a colour candle, the side its colour asks for (so the note lists the entry checks for it, as for a
    cross); on the minutes in between, no signal yet (the checks then show for the last colour's side)."""
    from candle_patterns import SESSION_OPEN_MIN, _minute_of_day, closes_bucket, setting

    tf = int(setting(cfg, "pattern_tf") or 1)
    ha = " Heikin Ashi" if getattr(cfg, "ha_colours", False) else ""
    side, why = _colour_call(cfg, enriched)
    last = int(raw.iloc[-2]["ts"])
    if tf <= 1 or closes_bucket(last, tf):
        start = last - (tf - 1) * 60
        span = f"{_clock(start)}–{_clock(last + 60)}"
        if side:
            return side, f"The {tf}-min{ha} colour candle {span} closed {'green' if side == 'LONG' else 'red'} ({why}) → asks for a {_side_word(side)}", True
        return None, f"The {tf}-min{ha} colour candle {span} closed with no colour to trade ({why})", True
    k = (_minute_of_day(last) - SESSION_OPEN_MIN) % tf   # this minute's place in its colour candle, from 09:15
    closes = last + (tf - k) * 60
    seen = f"; the last closed one: {why}" if why else ""
    return None, f"No colour signal on this minute: the {tf}-min{ha} colour candle closes at {_clock(closes)}{seen}", True


def colour_lean(cfg, enriched: pd.DataFrame) -> str | None:
    """The side the last closed colour candle points to in candle-colour mode, else None."""
    if (getattr(cfg, "entry_mode", None) or "SMA").upper() != "COLOUR":
        return None
    try:
        return _colour_call(cfg, enriched)[0]
    except Exception:  # noqa: BLE001
        return None


def _rich(engine, symbol: str, cfg, raw: pd.DataFrame) -> pd.DataFrame:
    """The averages on `raw`: the reading the bot made on this very candle when it has one, else worked out."""
    from indicators import enrich

    got = getattr(engine, "_why_rich", {}).get(symbol)
    try:
        if got is not None and len(got) >= 3 and int(got.iloc[-2]["ts"]) == int(raw.iloc[-2]["ts"]) and "sma_9" in got.columns:
            if bool(getattr(cfg, "sma_medium", None)) == ("sma_medium" in got.columns):
                return got.iloc[-TAIL_BARS:].reset_index(drop=True) if len(got) > TAIL_BARS else got
    except (KeyError, TypeError, ValueError):
        pass
    return enrich(raw, cfg.sma_fast, cfg.sma_slow, cfg.atr_period, getattr(cfg, "sma_medium", None))


def plain(value):
    """`value` with numpy / pandas scalars turned into plain Python ones (NaN = None), so a note always goes into JSON:
    a numpy bool in one reading made the chart answer 500 for every stock traded that day (owner's BOSCH case)."""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, float)) and not hasattr(value, "dtype"):
        return None if isinstance(value, float) and value != value else value
    item = getattr(value, "item", None)
    if callable(item):
        try:
            return plain(item())
        except (TypeError, ValueError):
            pass
    return str(value)


def build(engine, symbol: str, cfg, raw: pd.DataFrame, now_ts: float) -> dict | None:
    """The note for the candle that just closed in `raw` (last row = forming candle). None when it cannot be read."""
    note = _build(engine, symbol, cfg, raw, now_ts)
    return None if note is None else plain(note)


def _build(engine, symbol: str, cfg, raw: pd.DataFrame, now_ts: float) -> dict | None:
    from strategy_engine import OPENING_BUFFER_END, _entry_cutoff, _finite, entry_checks, market_is_open

    if raw is None or len(raw) < 3:
        return None
    start = int(raw.iloc[-2]["ts"])
    nxt = int(raw.iloc[-1]["ts"])
    minutes = max(1, int(round((nxt - start) / 60))) if nxt > start else 1
    end = start + minutes * 60
    note: dict = {"start": start, "end": end, "minutes": minutes, "lines": [], "checks": [], "events": []}
    # Trades opened / closed inside this candle, and the orders placed right after it closed (its decisions). Each
    # event goes on one note only: the first note built after it happened.
    events = [e for e in getattr(engine, "_why_events", {}).get(symbol, [])
              if not e.get("noted") and start <= e["t"] < end + EVENT_GRACE_SEC]
    for e in events:
        e["noted"] = True
    note["events"] = [{k: v for k, v in e.items() if k != "noted"} for e in events]
    signals = getattr(engine, "_signals", {})
    at = getattr(signals, "at", {}).get(symbol)
    if at is not None and at >= start:
        note["signal"] = str(signals.get(symbol) or "")[:300]
    pos = engine.positions.get(symbol)
    status = getattr(engine, "status", "")
    exits = [e for e in events if e["kind"] == "exit"]
    closed_text = " ".join(_exit_words(e) for e in exits)
    closed_bar = raw.iloc[-2]
    note["close"] = _finite(closed_bar.get("close"))
    # The order this candle's close asked for (placed right after it closed, at the start of the next candle).
    entered = [e for e in events if e["kind"] == "entry" and e["t"] >= end]
    if entered:
        e = entered[-1]
        rich = _rich(engine, symbol, cfg, raw)
        try:
            _side, read, _own = signal_read(engine, symbol, cfg, raw, rich)
        except Exception:  # noqa: BLE001
            read = ""
        why = str(e.get("reason") or "")
        if not read or "no signal" in read.lower() or read.startswith("No "):
            read = f"entry reason {why}" if why else "the bot's entry rule"
        note["state"] = "ENTERED"
        note["read"] = read
        note["head"] = (f"{closed_text + ' ' if closed_text else ''}Entry: {read}. The bot {'bought' if e.get('side') == 'LONG' else 'sold short'} at "
                        f"{_px(e.get('price'))} ({_clock(e['t'])}, start of the next candle).")
        try:
            want = "LONG" if (e.get("side") == "LONG") != bool(getattr(pos, "flipped", False)) else "SHORT"
            note["side"] = want
            note["checks"] = check_lines(entry_checks(rich, want, cfg))
        except Exception:  # noqa: BLE001
            pass
        return note
    if pos is not None:
        note["state"] = "HELD"
        price = _num(closed_bar.get("close")) or pos.entry_price
        pts = (price - pos.entry_price) * (1 if pos.direction == "LONG" else -1)
        note["head"] = (f"{closed_text + ' Now: ' if closed_text else ''}In a {'buy' if pos.direction == 'LONG' else 'short'} since {_clock(_entry_ts(pos))}"
                        f" at {_px(pos.entry_price)}; this candle closed {_px(price)} ({pts:+,.2f} points). Nothing closed the trade on this candle:")
        if status != "RUNNING":
            note["lines"].append(line(None, f"The bot is {status.lower()}: the stop, target and exits still guard the trade"))
        note["lines"].extend(held_lines(engine, symbol, cfg, pos, raw))
        return note
    # Flat after this candle.
    if exits:
        note["state"] = "EXITED"
        note["head"] = closed_text
        if status != "RUNNING":
            return note
    if status != "RUNNING":
        note["state"] = note.get("state") or "OFF"
        note["head"] = ((note.get("head") or "") + f" No new order: the bot {_status_words(status)}.").strip()
        return note
    now = dt.datetime.fromtimestamp(end, engine._now().tzinfo)  # noqa: SLF001
    timing = None
    if not market_is_open(now):
        timing = "the market was closed"
    elif now.time() < OPENING_BUFFER_END:
        timing = "before 09:20 the bot takes no entries"
    elif now.time() >= _entry_cutoff(cfg):
        timing = f"after the entry cut-off ({getattr(cfg, 'entry_cutoff_time', None) or '15:00'}) no new trade opens"
    enriched = _rich(engine, symbol, cfg, raw)
    side, read, own = signal_read(engine, symbol, cfg, raw, enriched)
    note["read"] = read
    if side is not None:
        note["side"] = side
        try:
            note["checks"] = check_lines(entry_checks(enriched, side, cfg))
            tape = engine._tapes.get(symbol)  # noqa: SLF001
            _adx, block = engine._entry_checks(  # noqa: SLF001
                "BULLISH" if side == "LONG" else "BEARISH", enriched, cfg, focus=symbol, tape=tape, waits=False,
                price=_num(closed_bar.get("close")), record=False,
            )
            note["checks"].extend(extra_check_lines(block, note["checks"]))
        except Exception:  # noqa: BLE001
            log.debug("entry checks failed", exc_info=True)
    note.setdefault("state", "FLAT")
    lead = (note["head"] + " Then: ") if note.get("head") else ""
    refusal = getattr(engine, "_why_refused", {}).get(symbol)
    # A refusal belongs to the last candle closed when it happened: decided after this candle closed and before the
    # next one did (it used to show on two notes: this one and the one before).
    if refusal is not None and end <= refusal[0] < end + minutes * 60:
        why = str(refusal[2]).split(" — ", 1)[-1]
        asked = refusal[3] if len(refusal) > 3 else ""
        note["refused"] = why
        note["refused_at"] = int(refusal[0])
        what = _asked_words(asked)
        blocked = _opens_nothing(cfg, asked)
        if blocked and own:
            # The rule that opens trades had no signal; another one asked and the entry checks said no first.
            note["head"] = (lead + f"No order: {_lower(read)}. {what[:1].upper() + what[1:]} asked to "
                            f"{'buy' if refusal[1] == 'LONG' else 'sell'} and the entry checks refused it — {why}. "
                            f"It could not have opened a trade anyway: {blocked}.")
        else:
            note["head"] = lead + f"No order: the {_side_word(refusal[1])} signal ({what}) was refused — {why}."
    elif side is not None and timing:
        note["head"] = lead + f"No order: {_lower(read)}, but {timing}."
    elif side is not None:
        failed = [c["text"] for c in note["checks"] if c["ok"] is False]
        if failed:
            note["head"] = lead + f"No order: the {_side_word(side)} signal was refused — {'; '.join(failed)}."
        else:
            line_ = note.get("signal") or signals.get(symbol) or ""
            note["head"] = lead + f"No order on the {_side_word(side)} signal{f' — the bot noted: {line_}' if line_ else ' (no reason recorded: the trade cap, a wait after the last exit or a pending order)'}."
    elif not own:
        line_ = note.get("signal") or ""
        note["head"] = lead + f"No order: {_lower(read)}{f'. The bot noted: {line_}' if line_ else ''}."
    else:
        note["head"] = lead + f"No order: {_lower(read)}." + (f" Also, {timing}." if timing else "")
    if side is None and own and not timing:
        # What the entry checks would say if a signal came now on the side the SMAs lean (information).
        try:
            lean = colour_lean(cfg, enriched)
            if lean is None:
                f, s = _num(enriched.iloc[-2].get("sma_9")), _num(enriched.iloc[-2].get("sma_21"))
                lean = "LONG" if (f or 0) > (s or 0) else "SHORT"
            note["checks_side"] = lean
            note["checks"] = check_lines(entry_checks(enriched, lean, cfg))
        except Exception:  # noqa: BLE001
            pass
    return note
