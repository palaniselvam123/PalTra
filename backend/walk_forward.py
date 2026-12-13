"""Walk-forward optimiser: a search over the real replay engine, with the chance the answer is luck.

The Strategy lab, "Find best settings" and "Find the best numbers" each climb to the best result on the same days
they are then judged on, so their answer always looks good. This asks the question the other way round: **will this
setting work next month?**

* **Candidates**: the bot's settings as they are (candidate 0) plus every combination of the values picked for a few
  settings (`params`), or whole sets handed over by another tool (`sets`). Or, with `search = "CLIMB"` ("Find the
  best", like the Strategy lab's best found), any number of settings: each value is first tried on its own, then the
  ones that helped (or did nothing alone) are added one at a time on top of the best so far (`climb`), each step's
  combinations replayed before the next is chosen, until nothing adds more or the "most settings to try" is used up.
* **Replays**: every candidate is replayed on every past day by the real `ReplayEngine` (the Backtests tab's engine:
  local fills, the 10-second grid, every rule the bot has), all the picked stocks together, one fresh engine per day
  as a backtest plays them. The result is one table: P&L after charges per candidate per day.
* **Parallel**: each (candidate, day) is its own replay, so they run side by side in worker processes (`Pool`), each
  with its own throw-away SQLite book. Nothing is written to the bots' books, settings or wallet.
* **Walk-forward and the statistics**: arithmetic on that table (wf_stats.py): tune on one window, test on the next,
  roll forward; the probability of overfitting, the Sharpe ratio corrected for the number of tries, and a bootstrap
  of the unseen days.

Practice money only: no order path, nothing armed, no bot's settings changed. What a day here does not play: the
hand-offs between bots, the fast-mover hand-off, the all-bots day limits and the practice wallet (one bot is judged on
its own), and the 52-week-high check (its levels need Groww).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import itertools
import json
import multiprocessing
import os
import pickle
import random
import shutil
import tempfile
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

import memory_guard
import wf_stats

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

MAX_STOCKS = 50  # a replay's stock limit (strategy_engine.MAX_TRADE_SYMBOLS)
MAX_RANGE_DAYS = 120  # calendar days, about 80 trading days
MIN_DAYS = 8
MAX_CANDIDATES = 200
DEFAULT_CANDIDATES = 40
MAX_PARAMS = 6
MAX_CLIMB_PARAMS = 40  # "Find the best" takes every setting the page offers
MAX_CLIMB_STEPS = 8
SEARCHES = ("GRID", "CLIMB")
MAX_VALUES = 8
MAX_REPLAYS = 6000  # candidates × days in one job
KEEP_JOBS = 10
SAVE_EVERY_SEC = 20.0
NICE = 10
#: How finely a replayed day is walked. EXACT = a backtest's own 10-second grid: the same trades as the Backtests
#: tab. FAST = 20-second steps while a trade is open or an order waits (each minute's open and both extremes are
#: still walked, so every stop and target is seen; a stop fills at the extreme, a touch more cautious) and whole
#: minutes while the bot holds nothing: about 2-3 times faster, trades can differ by a few paise or seconds.
STEPS = ("EXACT", "FAST")
FAST_HELD_SEC = 20
FAST_AFTER_CLOSE_SEC = 60  # after a trade closes, keep the fine steps this long (an entry that follows at once)

#: Settings offered on the page, with the values tried by default. Any other strategy setting can be sent by name.
KNOBS: list[dict] = [
    {"field": "candle_minutes", "label": "Candle size (minutes)", "group": "Signal", "values": [1, 3, 5, 15]},
    {"field": "sma_fast", "label": "Fast SMA length", "group": "Signal", "values": [5, 9, 13]},
    {"field": "sma_slow", "label": "Slow SMA length", "group": "Signal", "values": [21, 34, 50]},
    {"field": "late_entry_min", "label": "Late entry (minutes)", "group": "Signal", "values": [0, 15, 30]},
    {"field": "flip_orders", "label": "Flip the orders", "group": "Signal", "values": [False, True]},
    {"field": "use_vwap", "label": "VWAP check", "group": "Entry checks", "values": [False, True]},
    {"field": "use_adx_filter", "label": "ADX check", "group": "Entry checks", "values": [False, True]},
    {"field": "adx_threshold", "label": "ADX at least", "group": "Entry checks", "values": [15, 20, 25, 30]},
    {"field": "use_rsi", "label": "RSI check", "group": "Entry checks", "values": [False, True]},
    {"field": "use_supertrend", "label": "Supertrend check", "group": "Entry checks", "values": [False, True]},
    {"field": "use_sideways", "label": "Skip sideways candles", "group": "Entry checks", "values": [False, True]},
    {"field": "use_stretch", "label": "Don't chase (stretch check)", "group": "Entry checks", "values": [False, True]},
    {"field": "use_macd", "label": "MACD check", "group": "Entry checks", "values": [False, True]},
    {"field": "cross_exit", "label": "SMA cross exit", "group": "Exits", "values": [True, False]},
    {"field": "counter_exit_count", "label": "Counter-candle exit (candles)", "group": "Exits", "values": [0, 2, 3, 4]},
    {"field": "st_exit", "label": "Supertrend exit", "group": "Exits", "values": [False, True]},
    {"field": "time_stop_candles", "label": "Time stop (candles)", "group": "Exits", "values": [0, 6, 12]},
    {"field": "stop_type", "label": "Stop type", "group": "Stop and target", "values": ["ATR", "TSL", "SUPERTREND", "SMART"]},
    {"field": "atr_multiplier", "label": "ATR stop ×", "group": "Stop and target", "values": [1.0, 1.5, 2.0, 2.5, 3.0]},
    {"field": "atr_target_mult", "label": "ATR target ×", "group": "Stop and target", "values": [0, 2.0, 3.0, 4.0]},
    {"field": "tsl_sl_atr", "label": "Trailing stop: stop × ATR", "group": "Stop and target", "values": [1.0, 1.5, 2.0]},
    {"field": "tsl_trail_atr", "label": "Trailing stop: step × ATR", "group": "Stop and target", "values": [0.25, 0.5, 1.0]},
    {"field": "target_net", "label": "Profit safety net per trade", "group": "Stop and target", "values": [False, True]},
    {"field": "reentry_wait_candles", "label": "Wait after an exit (candles)", "group": "Limits", "values": [0, 1, 2, 3]},
    {"field": "max_trades_per_stock", "label": "Max trades per stock a day", "group": "Limits", "values": [0, 2, 3]},
    {"field": "entry_cutoff_time", "label": "Entry cut-off", "group": "Limits", "values": ["13:30", "14:30", "15:00"]},
]

_LABELS = {k["field"]: k["label"] for k in KNOBS}

#: Settings a job never changes: bookkeeping, the Trade list, the mode, and the rows that belong to every bot.
NEVER = frozenset({"id", "symbol", "trade_symbols", "trade_sources", "trading_mode", "bot_name", "stock_settings"})


class Refused(ValueError):
    """A start the job cannot take; the message is for the person."""


# ── one replayed day ───────────────────────────────────────────────────────────────────────────────────────────────


def _engine_class():
    from replay import ReplayEngine
    from strategy_engine import config_from

    class DayEngine(ReplayEngine):
        """ReplayEngine on fixed settings (never a bot's saved row), with no chart work and no wallet."""

        uses_wallet = False  # the practice wallet is the bots'; a search never takes margin from it
        day_guard = False  # the all-bots day limits judge every bot together; one bot is judged here
        notes_candles = False  # no chart: the per-candle notes are not written

        def __init__(self, feed, symbols, settings: dict):
            self._settings = dict(settings)
            super().__init__(feed, symbols)

        def load_config(self):
            data = getattr(self, "_fixed", None)
            if data is None:
                from models import BotConfig
                from replay import REPLAY_TRADE_CAP

                names = {c.name for c in BotConfig.__table__.columns}
                data = {k: v for k, v in self._settings.items() if k in names}
                own = data.get("stock_settings")
                data["stock_settings"] = own if isinstance(own, str) else json.dumps(own or {})
                data["trading_mode"] = "REPLAY"
                data["max_trades_per_day"] = REPLAY_TRADE_CAP
                data["symbol"] = self.replay_symbols[0] if self.replay_symbols else ""
                self._fixed = data
            cfg = config_from({**data, "trade_symbols": ",".join(self._armed_now())})
            self._cfg_cache = cfg
            return cfg

        def _view_frame(self, view, frame, cfg):  # noqa: ARG002
            return frame, False

    return DayEngine


_ENGINE = None


def _bars(settings: dict, symbols: list[str]) -> dict[str, int]:
    """1-minute bars each stock is quoted with for these settings (replay.frame_bars)."""
    from replay import frame_bars, settings_for

    snap = dict(settings)
    own = snap.get("stock_settings")
    if isinstance(own, str):
        try:
            snap["stock_settings"] = json.loads(own or "{}")
        except ValueError:
            snap["stock_settings"] = {}
    space = SimpleNamespace(**snap)
    return {name: frame_bars(settings_for(space, name)) for name in symbols}


def _gap(clock: dt.datetime, seconds: int) -> float:
    """Seconds to the next multiple of `seconds` inside the minute (or the next minute)."""
    into = clock.second + clock.microsecond / 1e6
    return (int(into // seconds) + 1) * seconds - into if seconds < 60 else 60 - into


async def play_day(frames: dict[str, pd.DataFrame], symbols: list[str], day: dt.date, settings: dict,
                   index: pd.DataFrame | None = None, feed=None, step: str = "EXACT") -> dict:
    """One candidate on one past day, as a backtest plays it: a fresh engine, the tape read at 09:15, a cross already
    on it not traded, the 10-second grid to 15:30, then the square-off. Returns the day's totals and deletes its
    trades from the (throw-away) book."""
    global _ENGINE
    from database import session_factory
    from models import TradeLog
    from replay import SESSION_END, SESSION_OPEN, ReplayFeed, _to_next_grid

    if _ENGINE is None:
        _ENGINE = _engine_class()
    clock = dt.datetime.combine(day, SESSION_OPEN, tzinfo=IST)
    end = dt.datetime.combine(day, SESSION_END, tzinfo=IST)
    names = [s for s in symbols if s in frames]
    bars = _bars(settings, names)
    if feed is None:
        import index_check

        quoted = frames if index is None else {**frames, index_check.INDEX: index}
        feed = ReplayFeed(quoted, clock, bars)
    else:
        feed._bars = {k.upper(): int(v) for k, v in bars.items()}
    feed.clock = clock
    engine = _ENGINE(feed, names, settings)
    first_id = engine._min_trade_id
    engine.load_config()
    await engine.tick(clock)
    engine.hold_for_next_cross(names)
    engine.status = "RUNNING"
    errors = 0
    fine_until = clock
    held = 0
    while feed.clock < end:
        if step == "FAST":
            waiting = bool(engine.positions) or bool(engine._pullback) or bool(getattr(engine, "_handoff_wait", None))
            if len(engine.positions) != held:
                held = len(engine.positions)
                fine_until = feed.clock + dt.timedelta(seconds=FAST_AFTER_CLOSE_SEC)
            gap = _gap(feed.clock, FAST_HELD_SEC if waiting or feed.clock < fine_until else 60)
        else:
            gap = _to_next_grid(feed.clock)
        feed.clock = min(end, feed.clock + dt.timedelta(seconds=gap))
        try:
            await engine.tick(feed.clock)
        except Exception:  # noqa: BLE001 - as a backtest: a failed pass is skipped, the day goes on
            errors += 1
        if engine.status == "HALTED" and not engine.positions:
            break  # the daily loss limit: nothing more can trade today (ReplaySession._halted_flat)
    if engine.positions:
        await engine._square_off("EOD_SQUARE_OFF")
    with session_factory()() as db:
        rows = db.query(TradeLog).filter(TradeLog.id > first_id, TradeLog.mode == "REPLAY").all()
        gross = sum(float(r.gross_pnl or 0.0) for r in rows if r.exit_time is not None)
        net = sum(float(r.net_pnl or 0.0) for r in rows if r.exit_time is not None)
        closed = [r for r in rows if r.exit_time is not None]
        out = {
            "gross": round(gross, 2), "net": round(net, 2), "trades": len(closed),
            "wins": sum(1 for r in closed if float(r.gross_pnl or 0.0) > 0), "errors": errors,
        }
        for r in rows:
            db.delete(r)
        db.commit()
    return out


# ── worker processes ───────────────────────────────────────────────────────────────────────────────────────────────

_W: dict = {}


def _worker_init(tape_file: str, book_dir: str, scan_file: str) -> None:
    """A worker's own world: a throw-away SQLite book, the tapes read once, a low CPU priority."""
    try:
        os.nice(NICE)
    except OSError:
        pass
    # The saved Most active scans stay the real ones (the buyers / sellers rules read them), wherever the book is.
    if scan_file:
        os.environ["SCAN_HISTORY_FILE"] = scan_file
    os.environ["SMA_DATABASE_URL"] = f"sqlite:///{book_dir}/wf-{os.getpid()}.db"
    os.environ["SMA_TICK_SIZES"] = os.environ.get("SMA_TICK_SIZES", "")
    import database

    database.reset_engine()
    database.init_db()
    with open(tape_file, "rb") as handle:
        data = pickle.load(handle)  # noqa: S301 - our own file, written a moment ago by this server
    _W.update(frames=data["frames"], index=data.get("index"), symbols=data["symbols"], feed=None,
              loop=asyncio.new_event_loop(), ticks=data.get("ticks") or {})
    if _W["ticks"]:
        import tick_sizes

        tick_sizes.set_ticks(_W["ticks"])  # Groww's own tick per stock, as the bots round prices


def _worker_task(candidate: int, day_index: int, day_iso: str, settings: dict, step: str = "EXACT") -> tuple[int, int, dict]:
    import index_check
    from replay import SESSION_OPEN, ReplayFeed

    day = dt.date.fromisoformat(day_iso)
    if _W.get("feed") is None:
        frames = _W["frames"]
        quoted = frames if _W["index"] is None else {**frames, index_check.INDEX: _W["index"]}
        _W["feed"] = ReplayFeed(quoted, dt.datetime.combine(day, SESSION_OPEN, tzinfo=IST))
    began = time.perf_counter()
    try:
        out = _W["loop"].run_until_complete(
            play_day(_W["frames"], _W["symbols"], day, settings, _W["index"], feed=_W["feed"], step=step)
        )
    except Exception as exc:  # noqa: BLE001 - one failed replay never stops the search
        out = {"gross": 0.0, "net": 0.0, "trades": 0, "wins": 0, "errors": 1,
               "failed": str(exc).strip()[:200] or type(exc).__name__}
    out["sec"] = round(time.perf_counter() - began, 2)
    return candidate, day_index, out


#: Memory of one worker process (MB): Python with the engine, plus the candles (several times their file's size).
WORKER_MB, TAPE_FACTOR = 260, 4
#: Once it has made way for another job it stays aside at least this long (s): that job takes its memory bit by bit.
PAUSE_SEC = 20.0


def max_workers() -> int:
    """One CPU always stays free for the bots and the pages (two workers on pritra's two CPUs left them none)."""
    return max(1, (os.cpu_count() or 2) - 1)


def default_workers() -> int:
    """Worker processes when none is asked for: every CPU but one outside market hours, half of them inside."""
    cpus = os.cpu_count() or 2
    try:
        from groww_client import market_is_open

        busy = bool(market_is_open())
    except Exception:  # noqa: BLE001
        busy = False
    return max(1, min(cpus // 2 if busy else cpus, max_workers()))


# ── candidates ─────────────────────────────────────────────────────────────────────────────────────────────────────


def _same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return str(a) == str(b)


def changes_of(base: dict, changes: dict) -> dict:
    """Only the fields that really differ from the base settings."""
    return {k: v for k, v in changes.items() if not _same(base.get(k), v)}


def build_candidates(base: dict, params: list[dict], sets: list[dict], limit: int, seed: int = 7,
                     check=None) -> tuple[list[dict], dict]:
    """[{changes, label}], candidate 0 = the settings as they are. `params` = [{field, values}] tried in every
    combination (a random sample when there are more than `limit`); `sets` = [{label, changes}] kept whole.
    `check(changes)` returns the changes as the settings form would save them, or None for a set it would refuse
    (left out and counted in `dropped`)."""
    out: list[dict] = [{"changes": {}, "label": "As it is now"}]
    seen = {json.dumps({}, sort_keys=True)}
    dropped = 0

    def add(changes: dict, label: str | None = None) -> bool:
        nonlocal dropped
        real = changes_of(base, changes)
        if check is not None and real:
            real = check(real)
            if real is None:
                dropped += 1
                return False
            real = changes_of(base, real)
        key = json.dumps(real, sort_keys=True, default=str)
        if key in seen:
            return False
        seen.add(key)
        out.append({"changes": real, "label": label or ""})
        return True

    for item in sets:
        if len(out) >= limit:
            break
        add(dict(item.get("changes") or {}), str(item.get("label") or "").strip()[:80] or None)
    fields = [p["field"] for p in params]
    values = [list(p["values"]) for p in params]
    total = 1
    for v in values:
        total *= max(1, len(v))
    room = limit - len(out)
    info = {"grid": total if params else 0, "sampled": False}
    if params and room > 0:
        if total <= room * 4:
            combos = list(itertools.product(*values))
            if len(combos) > room:
                random.Random(seed).shuffle(combos)
                info["sampled"] = True
        else:
            rng = random.Random(seed)
            combos, tried = [], set()
            # One setting changed at a time first (the plain "what does this one do"), then random combinations.
            for i, vals in enumerate(values):
                for v in vals:
                    combo = tuple(base.get(f) if j != i else v for j, f in enumerate(fields))
                    if combo not in tried:
                        tried.add(combo)
                        combos.append(combo)
            guard = 0
            while len(combos) < room * 3 and guard < room * 50:
                guard += 1
                combo = tuple(rng.choice(v) for v in values)
                if combo not in tried:
                    tried.add(combo)
                    combos.append(combo)
            info["sampled"] = True
        for combo in combos:
            if len(out) >= limit:
                break
            add(dict(zip(fields, combo)))
    if dropped:
        info["dropped"] = dropped
    return out, info


def climb_candidates(base: dict, params: list[dict], sets: list[dict], check=None) -> tuple[list[dict], dict]:
    """"Find the best", round 1: the settings as they are, the handed-over sets, then every value of every ticked
    setting on its own (`kind` "single"). The combining rounds are added while the search runs (`climb`)."""
    out: list[dict] = [{"changes": {}, "label": "As it is now", "kind": "base"}]
    seen = {json.dumps({}, sort_keys=True)}
    dropped = 0

    def add(changes: dict, label: str | None, kind: str) -> None:
        nonlocal dropped
        real = changes_of(base, changes)
        if check is not None and real:
            real = check(real)
            if real is None:
                dropped += 1
                return
            real = changes_of(base, real)
        key = json.dumps(real, sort_keys=True, default=str)
        if key in seen:
            return
        seen.add(key)
        out.append({"changes": real, "label": label or "", "kind": kind})

    for item in sets:
        add(dict(item.get("changes") or {}), str(item.get("label") or "").strip()[:80] or None, "set")
    for p in params:
        for v in p["values"]:
            add({p["field"]: v}, None, "single")
    info = {"grid": sum(len(p["values"]) for p in params), "sampled": False, "climb": True}
    if dropped:
        info["dropped"] = dropped
    return out, info


def _key(changes: dict) -> str:
    return json.dumps(changes, sort_keys=True, default=str)


def climb(job: dict, check=None) -> tuple[list[int], list[dict], str]:
    """The climb so far, worked out again from the table every time (so a resumed search climbs the same way):
    (path of candidate indices from the settings as they are to the best found, the combinations still to replay
    before the next step can be chosen, why it stopped or "" while it goes on). Scores are the job's judge on every
    day (the Sharpe ratio a day, or the P&L added up)."""
    cands = job["candidates"]
    net = job.get("net") or []
    days = len(job.get("days") or [])
    judge = job.get("judge") or "SHARPE"
    base = job["base"]
    limit = int(job.get("limit") or MAX_CANDIDATES)

    def complete(i: int) -> bool:
        return i < len(net) and len(net[i]) == days and all(v is not None for v in net[i])

    def score(i: int) -> float:
        return float(wf_stats.scores(np.asarray([net[i]], dtype="float64"), judge)[0])

    eps = 1.0 if judge == "NET" else 1e-6
    if not complete(0):
        return [0], [], ""
    index = {_key(c["changes"]): i for i, c in enumerate(cands)}
    s0 = score(0)
    # The options: values that helped on their own, or changed nothing alone (they may matter once another
    # setting is on, e.g. the ADX level with the ADX check off).
    options: list[dict] = []
    for i, c in enumerate(cands):
        if c.get("kind") != "single" or not complete(i):
            continue
        same = all(abs(float(a) - float(b)) < 1e-9 for a, b in zip(net[i], net[0]))
        if same or score(i) > s0 + eps:
            options.append(c["changes"])
    path = [0]
    best_single = max((i for i, c in enumerate(cands) if c.get("kind") in ("single", "set") and complete(i)),
                      key=lambda i: (score(i), -i), default=None)
    if best_single is not None and score(best_single) > s0 + eps:
        path.append(best_single)
    for _ in range(MAX_CLIMB_STEPS):
        cur = path[-1]
        here = cands[cur]["changes"]
        combos, missing = [], []
        for opt in options:
            if any(k in here for k in opt):
                continue
            changes = {**here, **opt}
            real = changes_of(base, changes)
            if check is not None:
                real = check(real)
                if real is None:
                    continue
                real = changes_of(base, real)
            key = _key(real)
            if key in index:
                if index[key] != cur:
                    combos.append(index[key])
            elif all(_key(m) != key for m in missing):
                missing.append(real)
        room = limit - len(cands)
        if missing and room > 0:
            return path, missing[:room], ""
        ready = [i for i in combos if complete(i)]
        if len(ready) < len(combos):
            return path, [], ""  # still being replayed
        if not ready:
            return path, [], "nothing left to add" if room > 0 or not missing else "the most settings to try was used up"
        top = max(ready, key=lambda i: (score(i), -i))
        if score(top) <= score(cur) + eps:
            return path, [], "nothing added on top of the best made it better"
        path.append(top)
    return path, [], f"stopped after {MAX_CLIMB_STEPS} steps"


def settings_of(base: dict, changes: dict) -> dict:
    """The base settings with a candidate's changes on; a changed field is taken off every stock's own settings, so
    the candidate's value is the one every stock trades on."""
    data = dict(base)
    data.update(changes)
    own = data.get("stock_settings")
    if isinstance(own, str):
        try:
            own = json.loads(own or "{}")
        except ValueError:
            own = {}
    if isinstance(own, dict) and changes:
        own = {sym: {k: v for k, v in fields.items() if k not in changes}
               for sym, fields in own.items() if isinstance(fields, dict)}
    data["stock_settings"] = json.dumps(own or {})
    return data


def label_of(changes: dict, labels: dict[str, str] | None = None) -> str:
    if not changes:
        return "As it is now"
    names = labels or {}

    def show(v):
        if isinstance(v, bool):
            return "on" if v else "off"
        return f"{v:g}" if isinstance(v, float) else str(v)

    return " · ".join(f"{names.get(k, k)} {show(v)}" for k, v in changes.items())


# ── the job ────────────────────────────────────────────────────────────────────────────────────────────────────────


def store_path() -> Path:
    explicit = os.environ.get("WALK_FORWARD_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).parent / "walk_forward.json"
    return Path("walk_forward.json")


def weekdays(first: dt.date, last: dt.date) -> list[dt.date]:
    out = []
    day = first
    while day <= last:
        if day.weekday() < 5:
            out.append(day)
        day += dt.timedelta(days=1)
    return out


def days_with_candles(frames: dict[str, pd.DataFrame], days: list[dt.date]) -> list[dt.date]:
    """The asked days on which any stock has candles (a holiday has none)."""
    have: set[dt.date] = set()
    for frame in frames.values():
        if frame is None or frame.empty:
            continue
        stamps = pd.to_datetime(frame["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.date
        have.update(stamps.unique())
    return [d for d in days if d in have]


def _rs(value: float) -> str:
    return f"{'−' if value < 0 else ''}₹{abs(value):,.0f}"


def _made(value: float) -> str:
    return f"{'made' if value >= 0 else 'lost'} ₹{abs(value):,.0f}"


def plain_answer(report: dict, job: dict) -> list[str]:
    """The result in plain words, most important first."""
    walk, over, deflated, boot = report["walk"], report["pbo"], report["deflated"], report["bootstrap"]
    kind = report["verdict"]
    head = {
        "LIKELY": "Likely to hold up next month.",
        "UNSURE": "Not proven either way.",
        "LUCK": "Probably luck: do not trust these settings.",
        "FEW": "Too few days to say.",
    }[kind]
    lines = [head]
    cands = job["candidates"]
    if walk["tested_days"]:
        lines.append(
            f"Tuned on {job['train']} days and then traded on the next {job['test']} it had not seen, {len(walk['folds'])} "
            f"time(s): on those {walk['tested_days']} unseen days the tuned settings {_made(walk['total'])} "
            f"({_rs(walk['per_day'])} a day, {walk['green_pct']:.0f}% green days, biggest drop ₹{walk['drawdown']:,.0f}); "
            f"the settings as they are {_made(walk['base_total'])} on the same days."
        )
    if walk.get("efficiency") is not None:
        lines.append(
            f"On the days it was tuned on, the pick made {_rs(walk['tuned_per_day'])} a day; unseen days kept "
            f"{walk['efficiency'] * 100:.0f}% of that."
        )
    if over is not None:
        lines.append(
            f"Chance the choice is luck (probability of overfitting): {over['pbo'] * 100:.0f}%, from {over['splits']} ways "
            f"of splitting the days in two; the pick from one half made money on the other half {over['profit_after_pct']:.0f}% of the time."
        )
    if deflated is not None and deflated.get("dsr") is not None:
        lines.append(
            f"{deflated['tries']} settings were tried. The best one's Sharpe ratio is {deflated['sharpe']:.2f} a day; trying that "
            f"many with no real edge would show about {deflated['luck_sharpe']:.2f} by luck. Chance the best one is really better "
            f"than that: {deflated['dsr'] * 100:.0f}%."
        )
    if boot is not None:
        lines.append(
            f"A month ({boot['horizon']} trading days) drawn {boot['paths']:,} times from the unseen days: {boot['profit_pct']:.0f}% end in "
            f"profit, usually {_rs(boot['total_p50'])} (from {_rs(boot['total_p5'])} in a bad month to {_rs(boot['total_p95'])} in a good one); "
            f"the biggest drop inside the month is usually ₹{boot['drawdown_p50']:,.0f} and ₹{boot['drawdown_p95']:,.0f} in a bad one."
        )
    path = (job.get("climb") or {}).get("path") or []
    if job.get("search") == "CLIMB" and path:
        best = path[-1]
        if best == 0:
            lines.append("Find the best: no setting tried, alone or combined, beat the bot as it is now on these days.")
        else:
            lines.append(
                f"Find the best tried {len(cands)} settings and climbed in {len(path) - 1} step(s) to: {cands[best]['label']}. "
                "The combinations were built from all the days, so the unseen-day numbers above are a little kinder than "
                "a clean search: trust the verdict more than the total."
            )
    nxt = walk.get("next")
    if nxt is not None and 0 <= nxt < len(cands):
        if kind == "LIKELY":
            lines.append(f"To trade next: {cands[nxt]['label']} (the best on the latest {job['train']} days).")
        elif nxt == 0:
            lines.append("On the latest days nothing beat the settings as they are.")
        else:
            lines.append(
                f"The best on the latest {job['train']} days is: {cands[nxt]['label']}. Treat it as a guess, not a result."
            )
    return lines


class WalkForward:
    """One search at a time. The table of results is saved as it fills, so a search cut short can carry on."""

    def __init__(self) -> None:
        self.running = False
        self.note = ""
        self._stop = False
        self._task: asyncio.Task | None = None
        self._pool: ProcessPoolExecutor | None = None
        self.jobs: list[dict] = self._load()
        for job in self.jobs:
            if job.get("status") == "RUNNING":
                job["status"] = "INTERRUPTED"
                job["note"] = "The server restarted while it ran. Resume plays only the replays still missing."

    # storage ------------------------------------------------------------------------------------------------------

    def _load(self) -> list[dict]:
        try:
            data = json.loads(store_path().read_text())
        except (OSError, ValueError):
            return []
        return [j for j in data.get("jobs", []) if isinstance(j, dict)][:KEEP_JOBS]

    def _save(self) -> None:
        file = store_path()
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"jobs": self.jobs[:KEEP_JOBS]}, default=str))
            tmp.replace(file)
        except OSError:
            pass

    # reading ------------------------------------------------------------------------------------------------------

    def find(self, job_id: int) -> dict | None:
        return next((j for j in self.jobs if j.get("id") == job_id), None)

    @staticmethod
    def brief(job: dict) -> dict:
        keep = ("id", "status", "note", "bot", "label", "symbols", "days", "train", "test", "mode", "judge", "step", "created",
                "finished", "done", "total", "workers", "eta_sec", "per_replay_sec", "grid", "skipped", "limits", "search")
        out = {k: job.get(k) for k in keep}
        out["candidates"] = len(job.get("candidates") or [])
        report = job.get("report") or {}
        out["verdict"] = report.get("verdict")
        out["answer"] = (job.get("answer") or [None])[0]
        return out

    def view(self) -> dict:
        return {"running": self.running, "jobs": [self.brief(j) for j in self.jobs], "knobs": KNOBS,
                "limits": {"stocks": MAX_STOCKS, "candidates": MAX_CANDIDATES, "replays": MAX_REPLAYS,
                           "range_days": MAX_RANGE_DAYS, "min_days": MIN_DAYS, "params": MAX_PARAMS,
                           "values": MAX_VALUES, "default_candidates": DEFAULT_CANDIDATES,
                           "climb_params": MAX_CLIMB_PARAMS, "climb_steps": MAX_CLIMB_STEPS},
                "workers": default_workers(), "cpus": max_workers()}

    def detail(self, job_id: int) -> dict | None:
        job = self.find(job_id)
        if job is None:
            return None
        out = {k: v for k, v in job.items() if k not in ("base", "net", "gross", "trades")}
        out["candidates"] = [
            {**c, **(stat or {})}
            for c, stat in itertools.zip_longest(job.get("candidates") or [], (job.get("report") or {}).get("candidates") or [])
            if c is not None
        ]
        report = dict(job.get("report") or {})
        report.pop("candidates", None)
        out["report"] = report or None
        if job.get("status") == "DONE":
            # The table itself, for the page's own charts (each candidate's P&L after charges per day).
            out["net"] = job.get("net")
            out["trades"] = job.get("trades")
        return out

    def delete(self, job_id: int) -> bool:
        job = self.find(job_id)
        if job is None or (self.running and job.get("status") == "RUNNING"):
            return False
        self.jobs = [j for j in self.jobs if j is not job]
        self._save()
        return True

    def stop(self) -> None:
        self._stop = True

    def shutdown(self) -> None:
        """The server is stopping: the search is marked interrupted (Resume carries on) and its workers end."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
        pool = self._pool
        if pool is not None:
            for proc in list(getattr(pool, "_processes", {}).values()):
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
            pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    # running ------------------------------------------------------------------------------------------------------

    def start(self, job: dict, fetch, check=None) -> dict:
        """`job` is checked and built by the route (new_job); `fetch(symbol, start, end)` downloads 1-minute candles."""
        if self.running:
            raise Refused("A walk-forward search is already running. Stop it or wait for it to finish.")
        job["id"] = max([int(j.get("id") or 0) for j in self.jobs] + [0]) + 1
        self.jobs.insert(0, job)
        del self.jobs[KEEP_JOBS:]
        self._begin(job, fetch, check)
        return job

    def resume(self, job_id: int, fetch, check=None) -> dict:
        if self.running:
            raise Refused("A walk-forward search is already running. Stop it or wait for it to finish.")
        job = self.find(job_id)
        if job is None:
            raise Refused("That search is not saved any more.")
        if job.get("status") not in ("STOPPED", "INTERRUPTED", "FAILED"):
            raise Refused("Only a stopped or interrupted search can be resumed.")
        self._begin(job, fetch, check)
        return job

    def _begin(self, job: dict, fetch, check=None) -> None:
        self.running = True
        self._stop = False
        job["status"] = "RUNNING"
        job["note"] = "Reading the candles…"
        job["finished"] = None
        self._save()
        self._task = asyncio.create_task(self._run(job, fetch, check))

    async def _tapes(self, job: dict, fetch) -> tuple[dict[str, pd.DataFrame], pd.DataFrame | None, list[dt.date]]:
        import index_check
        import strategy_lab
        from replay import warmup_days

        asked = [dt.date.fromisoformat(d) for d in job["asked_days"]]
        base = job["base"]
        warm = max(warmup_days(settings_of(base, c["changes"])) for c in job["candidates"])
        first = asked[0] - dt.timedelta(days=warm)
        frames: dict[str, pd.DataFrame] = {}
        skipped: list[str] = []
        for n, symbol in enumerate(job["symbols"]):
            if self._stop:
                break
            job["note"] = f"Reading the candles: {symbol} ({n + 1} of {len(job['symbols'])})"
            try:
                frame = await strategy_lab.load_tape(symbol, first, asked[-1], fetch)
            except Exception as exc:  # noqa: BLE001 - a stock that cannot be read is left out and named
                skipped.append(f"{symbol} ({str(exc).strip()[:80] or type(exc).__name__})")
                continue
            if frame is None or frame.empty:
                skipped.append(f"{symbol} (no candles)")
                continue
            frames[symbol] = frame
        index = None
        if any(index_check.wanted(settings_of(base, c["changes"])) for c in job["candidates"]):
            try:
                got = await strategy_lab.load_tape(index_check.INDEX, first, asked[-1], fetch)
                index = None if got is None or got.empty else got
            except Exception:  # noqa: BLE001 - the Nifty check then refuses, as in a backtest without it
                index = None
        job["skipped"] = skipped
        return frames, index, days_with_candles(frames, asked)

    async def _run(self, job: dict, fetch, check=None) -> None:
        folder = Path(tempfile.mkdtemp(prefix="paltra-wf-"))
        pool: ProcessPoolExecutor | None = None
        try:
            frames, index, days = await self._tapes(job, fetch)
            if self._stop:
                job["status"], job["note"] = "STOPPED", "Stopped before any replay."
                return
            if not frames:
                raise Refused("No candles could be read for any of the stocks: " + "; ".join(job.get("skipped") or []))
            if job.get("days") and job["days"] != [d.isoformat() for d in days]:
                # A resume whose days no longer match (a day's candles arrived since): the table starts again.
                job["net"] = job["gross"] = job["trades"] = None
            job["days"] = [d.isoformat() for d in days]
            if len(days) < MIN_DAYS:
                raise Refused(f"Only {len(days)} of those days have candles; at least {MIN_DAYS} are needed.")
            if len(days) < job["train"] + 1:
                raise Refused(f"{len(days)} days with candles is not more than the {job['train']} tuning days: nothing is left to test on.")
            count = len(job["candidates"])
            if not job.get("net") or len(job["net"]) != count:
                job["net"] = [[None] * len(days) for _ in range(count)]
                job["gross"] = [[None] * len(days) for _ in range(count)]
                job["trades"] = [[None] * len(days) for _ in range(count)]
            climbing = job.get("search") == "CLIMB"
            todo = [(c, d) for d in range(len(days)) for c in range(count) if job["net"][c][d] is None]
            job["total"] = (max(count, int(job.get("limit") or count)) if climbing else count) * len(days)
            job["done"] = sum(1 for row in job["net"] for v in row if v is not None)
            tape_file = folder / "tapes.pkl"
            names = [s for s in job["symbols"] if s in frames]
            import tick_sizes

            ticks = {s: tick_sizes._ticks[s] for s in names if s in tick_sizes._ticks}

            def dump():
                with open(tape_file, "wb") as handle:
                    pickle.dump({"frames": frames, "index": index, "symbols": names, "ticks": ticks}, handle,
                                protocol=pickle.HIGHEST_PROTOCOL)

            await asyncio.to_thread(dump)
            try:
                import scan_history

                scan_file = str(scan_history.path())
            except Exception:  # noqa: BLE001
                scan_file = ""
            wanted = max(1, min(int(job.get("workers") or default_workers()), max_workers(),
                                max(1, len(todo)) if not climbing else 64))
            each_mb = WORKER_MB + TAPE_FACTOR * tape_file.stat().st_size / (1 << 20)
            workers = 0

            def low() -> bool:
                """Too little memory left, or another job waits for some: this search makes way."""
                free = memory_guard.available_mb()
                return free is not None and free < memory_guard.floor_mb() + memory_guard.asked_mb()

            async def open_pool() -> bool:
                """The worker processes, as many as fit in the memory. False when stopped while waiting."""
                nonlocal pool, workers

                def waiting(text: str) -> None:
                    job["note"] = f"Paused, {text}. It carries on by itself; nothing is lost."

                if not await memory_guard.wait_for_room(each_mb, "this search", float("inf"), on_wait=waiting,
                                                        stopped=lambda: self._stop):
                    return False
                free = memory_guard.available_mb()
                fits = wanted if free is None else int((free - memory_guard.floor_mb()) // each_mb)
                workers = job["workers"] = max(1, min(wanted, fits))
                pool = self._pool = ProcessPoolExecutor(
                    max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                    initializer=_worker_init, initargs=(str(tape_file), str(folder), scan_file))
                return True

            async def make_way() -> bool:
                """End the worker processes (their memory goes back), wait, then open them again."""
                nonlocal pool, began
                job["eta_sec"] = None
                job["note"] = "Paused to leave memory for another job. It carries on by itself; nothing is lost."
                old, pool, self._pool = pool, None, None
                since = time.monotonic()
                await asyncio.to_thread(old.shutdown, True)
                await asyncio.to_thread(self._save)
                while time.monotonic() - since < PAUSE_SEC and not self._stop:
                    await asyncio.sleep(0.5)
                opened = await open_pool()
                began += time.monotonic() - since  # the time aside is not its pace
                return opened

            began = time.monotonic()
            if not await open_pool():
                job["status"], job["note"] = "STOPPED", "Stopped before any replay."
                return
            settings = [settings_of(job["base"], c["changes"]) for c in job["candidates"]]
            job["note"] = f"Replaying on {workers} worker(s)…"
            pending: set = set()
            queue = deque(todo)
            holding = False
            began = time.monotonic()
            finished = 0
            saved = time.monotonic()
            failed: list[str] = []
            spent = 0.0

            def next_round() -> bool:
                """"Find the best": once a round is in, the next step's combinations go on the table."""
                path, adds, why = climb(job, check)
                job["climb"] = {"path": path, "stopped": why}
                if not adds:
                    return False
                for changes in adds:
                    job["candidates"].append({"changes": changes, "label": label_of(changes, _LABELS), "kind": "climb"})
                    settings.append(settings_of(job["base"], changes))
                    for table in ("net", "gross", "trades"):
                        job[table].append([None] * len(days))
                first = len(job["candidates"]) - len(adds)
                new = [(c, d) for d in range(len(days)) for c in range(first, len(job["candidates"]))]
                queue.extend(new)
                job["note"] = f"Combining the winners: step {len(path)}, {len(adds)} combination(s) to replay"
                return True

            def feed_pool():
                nonlocal holding
                holding = bool(queue) and low()
                while queue and not holding and len(pending) < workers * 2:
                    c, d = queue.popleft()
                    pending.add(pool.submit(_worker_task, c, d, days[d].isoformat(), settings[c], job.get("step") or "EXACT"))

            feed_pool()
            if not pending and not holding and climbing and next_round():
                feed_pool()
            while pending or holding:
                if not pending:  # made way: its last replays are in
                    if not await make_way():
                        break
                    feed_pool()
                    if not pending and not holding and climbing and next_round():
                        feed_pool()
                    continue
                done, _ = await asyncio.to_thread(wait, pending, 1.0, FIRST_COMPLETED)
                for fut in done:
                    pending.discard(fut)
                    c, d, out = fut.result()
                    job["net"][c][d], job["gross"][c][d], job["trades"][c][d] = out["net"], out["gross"], out["trades"]
                    finished += 1
                    spent += float(out.get("sec") or 0.0)
                    if out.get("failed") and len(failed) < 5:
                        failed.append(f"{job['candidates'][c]['label']} on {days[d]}: {out['failed']}")
                job["done"] = sum(1 for row in job["net"] for v in row if v is not None)
                if finished:
                    pace = (time.monotonic() - began) / finished
                    job["eta_sec"] = int(pace * max(0, job["total"] - job["done"]))
                    job["per_replay_sec"] = round(spent / finished, 2)
                    step_no = f" · combining, step {len(job.get('climb', {}).get('path') or [0])}" if job.get("climb") else ""
                    job["note"] = f"Replaying on {workers} worker(s): {job['done']} of {job['total']} done{step_no}"
                if self._stop:
                    for fut in pending:
                        fut.cancel()
                    break
                feed_pool()
                if not pending and not holding and climbing and next_round():
                    feed_pool()
                if time.monotonic() - saved > SAVE_EVERY_SEC:
                    saved = time.monotonic()
                    await asyncio.to_thread(self._save)
            job["failed"] = failed
            if self._stop:
                job["status"] = "STOPPED"
                job["note"] = f"Stopped at {job['done']} of {job['total']} replays. Resume plays only the rest."
                return
            if climbing:
                path, _, why = climb(job, check)
                job["climb"] = {"path": path, "stopped": why}
                job["total"] = job["done"] = len(job["candidates"]) * len(days)
            self.finish(job)
        except Refused as exc:
            job["status"], job["note"] = "FAILED", str(exc)
        except asyncio.CancelledError:
            job["status"] = "INTERRUPTED"
            job["note"] = "The server restarted while it ran. Resume plays only the replays still missing."
            raise
        except Exception as exc:  # noqa: BLE001
            job["status"], job["note"] = "FAILED", f"It stopped with an error: {str(exc).strip()[:300] or type(exc).__name__}"
        finally:
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
            shutil.rmtree(folder, ignore_errors=True)
            job["eta_sec"] = None
            job["finished"] = dt.datetime.now(IST).isoformat(timespec="seconds")
            self.running = False
            self._save()

    @staticmethod
    def finish(job: dict) -> None:
        """The statistics of a full table."""
        net = np.asarray(job["net"], dtype="float64")
        report = wf_stats.analyze(net, int(job["train"]), int(job["test"]), job.get("judge") or "SHARPE",
                                  job.get("mode") or "ROLLING")
        trades = np.asarray(job["trades"], dtype="float64")
        gross = np.asarray(job["gross"], dtype="float64")
        for row in report["candidates"]:
            i = row["index"]
            row["trades"] = int(trades[i].sum())
            row["gross"] = round(float(gross[i].sum()), 2)
        job["report"] = report
        job["answer"] = plain_answer(report, job)
        job["status"] = "DONE"
        job["note"] = ""
        if job.get("failed"):
            job["note"] = f"{len(job['failed'])} replay(s) failed and count as ₹0: {job['failed'][0]}"


def new_job(*, bot: int, base: dict, symbols: list[str], first: dt.date, last: dt.date, params: list[dict],
            sets: list[dict], train: int, test: int, mode: str, judge: str, max_candidates: int, workers: int,
            label: str, step: str = "EXACT", labels: dict[str, str] | None = None, seed: int = 7, check=None,
            search: str = "GRID") -> dict:
    """A job ready to start, or Refused with the reason. `base` is the bot's settings row as plain values; the
    route has already checked every changed field against the settings form's own rules."""
    names = [s.upper() for s in dict.fromkeys(symbols) if s]
    if not names:
        raise Refused("Pick at least one stock.")
    if len(names) > MAX_STOCKS:
        raise Refused(f"At most {MAX_STOCKS} stocks in one search (a backtest's limit).")
    if last < first:
        raise Refused("The last day is before the first day.")
    if (last - first).days > MAX_RANGE_DAYS:
        raise Refused(f"At most {MAX_RANGE_DAYS} calendar days in one search.")
    asked = weekdays(first, last)
    if len(asked) < MIN_DAYS:
        raise Refused(f"At least {MIN_DAYS} trading days are needed.")
    if mode not in wf_stats.MODES or judge not in wf_stats.JUDGES or step not in STEPS:
        raise Refused("Unknown window or judge choice.")
    if train < 3 or test < 1:
        raise Refused("Tune on at least 3 days and test on at least 1.")
    if train + test > len(asked):
        raise Refused(f"{train} tuning days + {test} test days is more than the {len(asked)} days picked.")
    if search not in SEARCHES:
        raise Refused("Unknown search choice.")
    most = MAX_CLIMB_PARAMS if search == "CLIMB" else MAX_PARAMS
    if len(params) > most:
        raise Refused(f"At most {most} settings in one search." + (" Pick 'Find the best' to tick more." if search == "GRID" else ""))
    for p in params:
        if p["field"] in NEVER:
            raise Refused(f"{p['field']} cannot be searched.")
        if not 1 <= len(p["values"]) <= MAX_VALUES:
            raise Refused(f"{p['field']}: give 1 to {MAX_VALUES} values.")
    limit = max(2, min(int(max_candidates or DEFAULT_CANDIDATES), MAX_CANDIDATES))
    if search == "CLIMB":
        cands, info = climb_candidates(base, params, sets, check)
        if len(cands) > limit:
            raise Refused(
                f"Trying each value on its own already takes {len(cands)} settings, more than the {limit} allowed: raise "
                f"'Most settings to try' to at least {min(len(cands) + 20, MAX_CANDIDATES)} or tick fewer values."
            )
    else:
        cands, info = build_candidates(base, params, sets, limit, seed, check)
    if len(cands) < 2:
        raise Refused("Nothing to compare: every value picked is what the bot already has. Pick other values.")
    budget = limit if search == "CLIMB" else len(cands)
    if budget * len(asked) > MAX_REPLAYS:
        raise Refused(
            f"{budget} settings × {len(asked)} days = {budget * len(asked):,} replays, more than the {MAX_REPLAYS:,} one "
            "search may run. Pick fewer days or a lower 'most settings to try'."
        )
    if len(cands) * len(asked) > MAX_REPLAYS:
        raise Refused(
            f"{len(cands)} settings × {len(asked)} days = {len(cands) * len(asked):,} replays, more than the {MAX_REPLAYS:,} one "
            "search may run. Pick fewer values, fewer days or a lower 'most settings to try'."
        )
    for c in cands:
        if not c["label"]:
            c["label"] = label_of(c["changes"], labels)
    return {
        "id": 0, "status": "RUNNING", "note": "", "bot": int(bot), "label": (label or "").strip()[:80],
        "symbols": names, "asked_days": [d.isoformat() for d in asked], "days": [],
        "train": int(train), "test": int(test), "mode": mode, "judge": judge, "step": step,
        "params": params, "candidates": cands, "grid": info, "base": base, "search": search, "limit": limit,
        "climb": None,
        "workers": int(workers or 0), "created": dt.datetime.now(IST).isoformat(timespec="seconds"),
        "finished": None, "done": 0, "total": budget * len(asked), "eta_sec": None, "per_replay_sec": None,
        "net": None, "gross": None, "trades": None, "report": None, "answer": None, "skipped": [], "failed": [],
    }


_RUNNER: WalkForward | None = None


def runner() -> WalkForward:
    global _RUNNER
    if _RUNNER is None:
        _RUNNER = WalkForward()
    return _RUNNER
