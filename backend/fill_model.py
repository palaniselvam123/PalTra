"""Realistic fills for backtests: what an order would really have paid, learned from this desk's own records.

A replay fills every order at the last traded price of its 10-second step. A real order pays more: a buy lifts the
ask, a big order moves the price, and a stop sells into whatever is bid once it is triggered. This module learns those
costs per stock and hands the replay a price for each fill (`Model.fill`). Practice arithmetic only: nothing here places,
changes or reads an order on Groww.

What is learned (`learn`, read-only, from files already on this server):

* **Spread** from the per-second prices the bots record (`tick_store`): the bid / ask bounce in them (Roll's measure:
  2 x sqrt(-covariance of one second's change with the next); when the changes do not bounce, the small non-zero
  changes), never under one tick.
* **What live fills really paid** from the LIVE trade book: each entry and exit against the last price the bot saw
  before the fill (the recorded seconds), else against a backtest of the same trade (same stock, day and side, entered
  within `PAIR_SEC`; runs that already played with this model are left out); each stop exit against its trigger. A
  stock's own median is pulled toward all stocks' median by n / (n + `SHRINK`).
* **Depth** from the saved Most active scans: the usual quantity waiting to buy and to sell.

What a fill costs, in bps (hundredths of a percent) of the price, always against the trade:

    entry / exit = max(half the spread, the learned live gap) + size
    stop         = max(the spread, the learned stop slip) + size, from the trigger (from the price when the stock gapped
                   through it: the minute opened beyond it)
    size         = the larger of  IMPACT_Y x the last minutes' usual range x sqrt(shares / shares traded a minute)
                   and            half of BOOK_BAND_BPS x shares / quantity waiting on the other side

The size terms use fixed textbook shapes (square-root impact; the waiting quantity spread evenly over `BOOK_BAND_BPS`);
the spread, live gaps, stop slip and waiting quantities are this desk's own.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import statistics
import threading
from pathlib import Path

import numpy as np

from tick_sizes import tick_for

logger = logging.getLogger(__name__)

VERSION = 1
IMPACT_Y = 0.5  # square-root impact coefficient (minute range x sqrt(participation))
BOOK_BAND_BPS = 100.0  # the waiting quantity is taken to sit within this far of the touch, evenly
MAX_PARTICIPATION = 25.0  # shares / shares a minute, capped
MAX_COST_BPS = 150.0  # one fill never costs more than this
DEFAULT_SPREAD_BPS = 2.0  # a stock with no recorded seconds, until the others give a usual one
MAX_SPREAD_BPS = 30.0
MIN_TICK_CHANGES = 300  # seconds with a change needed to read a spread
TICK_DAYS = 5  # days of recorded seconds read
TICK_GAP_SEC = 2  # two prices this close in time are "one second after the other"
LIVE_DAYS = 90  # LIVE trades read
REF_BEFORE_SEC = 10  # the price the bot saw: the last recorded second this long before the fill
PAIR_SEC = 120  # a backtest trade entered this close to the live one is the same trade
SHRINK = 10  # a stock's own median counts n / (n + SHRINK)
MIN_POOL = 5  # samples needed for "all stocks" to have a usual value
GAP_CLIP = (-50.0, 150.0)  # a single live gap outside this is a bad record
SCAN_DAYS = 10  # days of saved Most active scans read for the waiting quantity
STOP_REASONS = frozenset({
    "ATR_SL_HIT", "TSL_HIT", "ST_SL_HIT", "GAP_SL_HIT", "VWAP_SL_HIT", "PLAN_SL_HIT", "SMART_SL_HIT", "NET_SL_HIT",
})
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

_lock = threading.Lock()


# ------------------------------------------------------------------ the saved file


def path() -> Path:
    explicit = os.environ.get("FILL_MODEL_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("fill_model.json")
    return Path("fill_model.json")


def load() -> dict:
    try:
        data = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    target = path()
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(target)


def is_on() -> bool:
    data = load()
    return bool(data.get("on")) and bool(data.get("learned_at"))


def set_on(on: bool) -> dict:
    with _lock:
        data = load()
        if on and not data.get("learned_at"):
            raise ValueError("Nothing is learned yet. Press Learn first.")
        data["on"] = bool(on)
        _save(data)
    return view()


def view() -> dict:
    """The saved model as the Settings card reads it."""
    data = load()
    job = learner()
    return {
        "on": bool(data.get("on")) and bool(data.get("learned_at")),
        "learned_at": data.get("learned_at"),
        "defaults": data.get("defaults") or {},
        "stocks": data.get("stocks") or {},
        "summary": data.get("summary") or {},
        "answer": data.get("answer") or [],
        "running": job.running,
        "error": job.error,
        "rules": {"impact_y": IMPACT_Y, "book_band_bps": BOOK_BAND_BPS, "max_cost_bps": MAX_COST_BPS},
    }


# ------------------------------------------------------------------ learning: pure arithmetic


def spread_from_ticks(ts, px, tick: float) -> tuple[float, int] | None:
    """(spread in bps, changes read) from one stock's recorded seconds, or None with too few.

    Roll's measure when the changes bounce (a negative covariance of one change with the next), else the lower
    quartile of the non-zero changes; never under one tick, never over MAX_SPREAD_BPS."""
    ts = np.asarray(ts, dtype="float64")
    px = np.asarray(px, dtype="float64")
    if len(px) < 3:
        return None
    step = np.diff(ts)
    move = np.diff(px)
    near = step <= TICK_GAP_SEC
    changes = np.abs(move[near & (move != 0)])
    if len(changes) < MIN_TICK_CHANGES:
        return None
    mid = float(np.median(px))
    if mid <= 0:
        return None
    pair = near[:-1] & near[1:]
    first, second = move[:-1][pair], move[1:][pair]
    spread = None
    if len(first) >= MIN_TICK_CHANGES:
        cov = float(np.mean(first * second) - np.mean(first) * np.mean(second))
        if cov < 0:
            spread = 2.0 * math.sqrt(-cov)
    if spread is None:
        spread = float(np.quantile(changes, 0.25))
    spread = max(spread, float(tick or 0.0))
    return round(min(spread / mid * 1e4, MAX_SPREAD_BPS), 2), int(len(changes))


def gap_bps(side: str, paid: float, ref: float) -> float | None:
    """How much worse than `ref` an order on `side` (BUY / SELL) filled, in bps; negative = better."""
    try:
        paid, ref = float(paid), float(ref)
    except (TypeError, ValueError):
        return None
    if ref <= 0 or paid <= 0:
        return None
    raw = (paid - ref) / ref * 1e4
    value = raw if (side or "").upper() == "BUY" else -raw
    if not GAP_CLIP[0] <= value <= GAP_CLIP[1]:
        return None
    return value


def shrunk(own: list[float], pool: float | None) -> float | None:
    """A stock's own median pulled toward all stocks' usual value; None when neither is known."""
    if not own:
        return pool
    mine = statistics.median(own)
    if pool is None:
        return mine if len(own) >= MIN_POOL else None
    n = len(own)
    return (n * mine + SHRINK * pool) / (n + SHRINK)


def _pool(samples: dict[str, list[float]]) -> float | None:
    flat = [v for values in samples.values() for v in values]
    return statistics.median(flat) if len(flat) >= MIN_POOL else None


def _r(value, places: int = 2):
    return None if value is None else round(float(value), places)


def build(
    spreads: dict[str, tuple[float, int]],
    entries: dict[str, list[float]],
    exits: dict[str, list[float]],
    stops: dict[str, list[float]],
    waiting: dict[str, tuple[float | None, float | None]],
    *,
    sources: dict | None = None,
    now: dt.datetime | None = None,
) -> dict:
    """The model from the gathered evidence (every argument keyed by stock)."""
    usual_spread = statistics.median([s for s, _ in spreads.values()]) if spreads else DEFAULT_SPREAD_BPS
    pools = {"entry": _pool(entries), "exit": _pool(exits), "stop": _pool(stops)}
    names = sorted(set(spreads) | set(entries) | set(exits) | set(stops) | set(waiting))
    stocks: dict[str, dict] = {}
    for name in names:
        spread, changes = spreads.get(name, (None, 0))
        buy, sell = waiting.get(name, (None, None))
        stocks[name] = {
            "spread": _r(spread),
            "ticks": changes,
            "entry": _r(shrunk(entries.get(name, []), pools["entry"])) if name in entries else None,
            "entry_n": len(entries.get(name, [])),
            "exit": _r(shrunk(exits.get(name, []), pools["exit"])) if name in exits else None,
            "exit_n": len(exits.get(name, [])),
            "stop": _r(shrunk(stops.get(name, []), pools["stop"])) if name in stops else None,
            "stop_n": len(stops.get(name, [])),
            "wait_buy": None if buy is None else int(buy),
            "wait_sell": None if sell is None else int(sell),
        }
    defaults = {
        "spread": _r(usual_spread),
        "entry": _r(pools["entry"]),
        "exit": _r(pools["exit"]),
        "stop": _r(pools["stop"]),
    }
    count = lambda d: sum(len(v) for v in d.values())  # noqa: E731
    summary = {
        "stocks": len(stocks),
        "with_spread": len(spreads),
        "with_depth": sum(1 for b, s in waiting.values() if b or s),
        "entry_fills": count(entries),
        "exit_fills": count(exits),
        "stop_fills": count(stops),
        **(sources or {}),
    }
    return {
        "version": VERSION,
        "learned_at": (now or dt.datetime.now(IST)).isoformat(timespec="seconds"),
        "defaults": defaults,
        "stocks": stocks,
        "summary": summary,
        "answer": _answer(defaults, summary),
    }


def _answer(defaults: dict, summary: dict) -> list[str]:
    lines = []
    if summary["with_spread"]:
        lines.append(
            f"Spread read from the recorded seconds of {summary['with_spread']} stock(s); the usual one is "
            f"{defaults['spread']:.1f} bps (₹{defaults['spread'] * 10:.0f} on ₹1 lakh, half paid on each order)."
        )
    else:
        lines.append(
            f"No recorded seconds to read a spread from yet, so {DEFAULT_SPREAD_BPS:.0f} bps is used for every stock. "
            "The bots record them while they run in market hours with the 1s feed on."
        )
    live = summary["entry_fills"] + summary["exit_fills"] + summary["stop_fills"]
    if live:
        parts = []
        for key, word in (("entry", "entries"), ("exit", "exits"), ("stop", "stops")):
            if defaults.get(key) is not None:
                parts.append(f"{word} {defaults[key]:+.1f} bps")
        lines.append(
            f"{live} LIVE fill(s) read ({summary['entry_fills']} entries, {summary['exit_fills']} exits, "
            f"{summary['stop_fills']} stops)" + (": usually " + ", ".join(parts) + " against the price." if parts else
                                                 "; too few for a usual value yet.")
        )
    else:
        lines.append("No LIVE fills to learn from yet: entries and exits cost half the spread plus the size cost, "
                     "stops the whole spread.")
    if summary["with_depth"]:
        lines.append(f"Waiting buy / sell quantity known for {summary['with_depth']} stock(s) from the saved Most "
                     "active scans.")
    else:
        lines.append("No saved Most active scans on this server, so a big order's cost comes from the traded volume "
                     "only.")
    return lines


# ------------------------------------------------------------------ learning: reading this server's records


def _read_spreads(since: int) -> dict[str, tuple[float, int]]:
    from sqlalchemy import distinct

    from database import session_factory
    from models import PriceTick

    out: dict[str, tuple[float, int]] = {}
    with session_factory()() as db:
        names = [n for (n,) in db.query(distinct(PriceTick.symbol)).filter(PriceTick.ts >= since)]
        for name in names:
            rows = (
                db.query(PriceTick.ts, PriceTick.price)
                .filter(PriceTick.symbol == name, PriceTick.ts >= since)
                .order_by(PriceTick.ts)
                .all()
            )
            if len(rows) < MIN_TICK_CHANGES:
                continue
            ts = np.fromiter((r[0] for r in rows), dtype="float64", count=len(rows))
            px = np.fromiter((r[1] for r in rows), dtype="float64", count=len(rows))
            got = spread_from_ticks(ts, px, tick_for(name, float(np.median(px))))
            if got is not None:
                out[name] = got
    return out


def _epoch(naive_ist: dt.datetime | None) -> float | None:
    return None if naive_ist is None else naive_ist.replace(tzinfo=IST).timestamp()


def _tick_before(db, symbol: str, when: float | None) -> float | None:
    from models import PriceTick

    if when is None:
        return None
    row = (
        db.query(PriceTick.price)
        .filter(PriceTick.symbol == symbol, PriceTick.ts < int(when), PriceTick.ts >= int(when) - REF_BEFORE_SEC)
        .order_by(PriceTick.ts.desc())
        .first()
    )
    return float(row[0]) if row else None


def _plays_model(raw: str | None) -> bool:
    try:
        return bool((json.loads(raw or "{}") or {}).get("fill_model"))
    except (TypeError, ValueError):
        return False


def _read_live(since_day: str) -> tuple[dict, dict, dict, dict]:
    """(entries, exits, stops, sources) from the LIVE trade book: bps against the trade, per stock."""
    from database import session_factory
    from models import ReplayRun, TradeLog

    entries: dict[str, list[float]] = {}
    exits: dict[str, list[float]] = {}
    stops: dict[str, list[float]] = {}
    sources = {"from_seconds": 0, "from_backtests": 0}
    with session_factory()() as db:
        live = (
            db.query(TradeLog)
            .filter(TradeLog.mode == "LIVE", TradeLog.date >= since_day, TradeLog.exit_time.isnot(None))
            .all()
        )
        if not live:
            return entries, exits, stops, sources
        skip = {r.id for r in db.query(ReplayRun) if _plays_model(r.settings)}
        twins: dict[tuple, list] = {}
        spots = {(t.date, (t.symbol or "").upper()) for t in live}
        for t in db.query(TradeLog).filter(
            TradeLog.mode == "REPLAY", TradeLog.date.in_({d for d, _ in spots}), TradeLog.exit_time.isnot(None)
        ):
            spot = (t.date, (t.symbol or "").upper())
            if spot in spots and t.run_id not in skip and (t.exit_reason or "") != "REPLAY_STOPPED":
                twins.setdefault((*spot, t.direction), []).append(t)
        for t in live:
            name = (t.symbol or "").upper()
            buy_in = (t.direction or "").upper() == "LONG"
            side_in, side_out = ("BUY", "SELL") if buy_in else ("SELL", "BUY")
            at_in, at_out = _epoch(t.entry_time), _epoch(t.exit_time)
            twin = None
            near = [
                x for x in twins.get((t.date, name, t.direction), [])
                if abs((_epoch(x.entry_time) or 0) - (at_in or 0)) <= PAIR_SEC
            ]
            if near:
                twin = max(near, key=lambda x: x.run_id or 0)
            # the entry
            ref, how = _tick_before(db, name, at_in), "from_seconds"
            if ref is None and twin is not None:
                ref, how = float(twin.entry_price), "from_backtests"
            gap = gap_bps(side_in, t.entry_price, ref) if ref else None
            if gap is not None:
                entries.setdefault(name, []).append(gap)
                sources[how] += 1
            # the exit: a stop against its trigger, anything else against the price then
            reason = (t.exit_reason or "").upper()
            if reason in STOP_REASONS:
                gap = gap_bps(side_out, t.exit_price, t.sl_trigger_price)
                if gap is not None:
                    stops.setdefault(name, []).append(gap)
                continue
            if reason in ("SOLD_ON_GROWW", "STOP_LOST"):
                continue
            ref, how = _tick_before(db, name, at_out), "from_seconds"
            if ref is None and twin is not None and (twin.exit_reason or "").upper() == reason and abs(
                (_epoch(twin.exit_time) or 0) - (at_out or 0)
            ) <= PAIR_SEC:
                ref, how = float(twin.exit_price), "from_backtests"
            gap = gap_bps(side_out, t.exit_price, ref) if ref else None
            if gap is not None:
                exits.setdefault(name, []).append(gap)
                sources[how] += 1
    return entries, exits, stops, sources


def _read_waiting() -> dict[str, tuple[float | None, float | None]]:
    """Each stock's usual quantity waiting to buy / to sell, from the last saved Most active scans."""
    try:
        import scan_history

        days = [d["day"] for d in scan_history.days("active", limit=SCAN_DAYS)]
    except Exception:  # noqa: BLE001
        logger.exception("fill model: saved scans not readable")
        return {}
    buys: dict[str, list[int]] = {}
    sells: dict[str, list[int]] = {}
    for day in days:
        try:
            reads = scan_history.active_qty(day)
        except Exception:  # noqa: BLE001
            logger.exception("fill model: saved scans of %s not readable", day)
            continue
        for name, by_time in reads.items():
            for buy, sell in by_time.values():
                if buy and buy > 0:
                    buys.setdefault(name.upper(), []).append(int(buy))
                if sell and sell > 0:
                    sells.setdefault(name.upper(), []).append(int(sell))
    return {
        name: (
            statistics.median(buys[name]) if name in buys else None,
            statistics.median(sells[name]) if name in sells else None,
        )
        for name in set(buys) | set(sells)
    }


def learn(now: dt.datetime | None = None) -> dict:
    """Read this server's records and save the model (the on / off switch is kept). Blocking: run it in a thread."""
    now = now or dt.datetime.now(IST)
    spreads = _read_spreads(int(now.timestamp()) - TICK_DAYS * 86_400)
    entries, exits, stops, sources = _read_live((now.date() - dt.timedelta(days=LIVE_DAYS)).isoformat())
    model = build(spreads, entries, exits, stops, _read_waiting(), sources=sources, now=now)
    with _lock:
        model["on"] = bool(load().get("on"))
        _save(model)
    return model


class Learner:
    """One learning job at a time, in a worker thread."""

    def __init__(self) -> None:
        self.running = False
        self.error = ""

    def start(self) -> bool:
        if self.running:
            return False
        self.running = True
        self.error = ""
        threading.Thread(target=self._run, name="fill-model-learn", daemon=True).start()
        return True

    def _run(self) -> None:
        try:
            learn()
        except Exception as exc:  # noqa: BLE001
            logger.exception("fill model: learning failed")
            self.error = str(exc) or exc.__class__.__name__
        finally:
            self.running = False


_learner = Learner()


def learner() -> Learner:
    return _learner


# ------------------------------------------------------------------ the model a replay fills with

_KEYS = ("spread", "entry", "exit", "stop", "wait_buy", "wait_sell")


def snapshot(symbols: list[str] | None = None) -> dict | None:
    """The saved model in the compact form a run keeps in its settings, or None while the switch is off.

    `symbols` keeps only those stocks (a plain replay knows its stocks; a pick run does not)."""
    data = load()
    if not data.get("on") or not data.get("learned_at"):
        return None
    stocks = data.get("stocks") or {}
    wanted = None if symbols is None else {(s or "").upper() for s in symbols}
    return {
        "v": VERSION,
        "learned_at": data.get("learned_at"),
        "defaults": data.get("defaults") or {},
        "y": IMPACT_Y,
        "band": BOOK_BAND_BPS,
        "stocks": {
            name: [row.get(k) for k in _KEYS]
            for name, row in stocks.items()
            if isinstance(row, dict) and (wanted is None or name in wanted)
        },
    }


def for_page(snap) -> dict | None:
    """A run's snapshot without the per-stock table (the runs list stays small)."""
    if not isinstance(snap, dict):
        return None
    return {k: v for k, v in snap.items() if k != "stocks"} | {"stock_count": len(snap.get("stocks") or {})}


def _num(value) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


class Model:
    """Prices each replay fill. Built from a run's saved snapshot, so a resumed run fills the same."""

    def __init__(self, snap: dict):
        self.snap = snap if isinstance(snap, dict) else {}
        defaults = self.snap.get("defaults") or {}
        self.spread = _num(defaults.get("spread")) or DEFAULT_SPREAD_BPS
        self.usual = {k: _num(defaults.get(k)) for k in ("entry", "exit", "stop")}
        self.y = _num(self.snap.get("y")) if _num(self.snap.get("y")) is not None else IMPACT_Y
        self.band = _num(self.snap.get("band")) if _num(self.snap.get("band")) is not None else BOOK_BAND_BPS
        self.stocks = self.snap.get("stocks") or {}

    def _row(self, symbol: str) -> dict:
        raw = self.stocks.get((symbol or "").upper())
        if isinstance(raw, (list, tuple)):
            return dict(zip(_KEYS, raw))
        return raw if isinstance(raw, dict) else {}

    def size_bps(self, symbol: str, side: str, qty: int, ctx: dict | None) -> float:
        """What the order's size adds: the larger of the volume and the waiting-quantity reading."""
        qty = abs(int(qty or 0))
        if qty <= 0:
            return 0.0
        ctx = ctx or {}
        impact = 0.0
        rng, vol = _num(ctx.get("range_bps")), _num(ctx.get("vol"))
        if rng and vol and rng > 0 and vol > 0:
            impact = self.y * rng * math.sqrt(min(qty / vol, MAX_PARTICIPATION))
        row = self._row(symbol)
        # a buy takes the sell orders waiting, a sell the buy orders
        wait = _num(row.get("wait_sell" if (side or "").upper() == "BUY" else "wait_buy"))
        book = 0.5 * self.band * min(qty / wait, 1.0) if wait and wait > 0 else 0.0
        return max(impact, book)

    def cost_bps(self, symbol: str, side: str, qty: int, kind: str, ctx: dict | None = None) -> float:
        row = self._row(symbol)
        spread = _num(row.get("spread")) or self.spread
        learned = _num(row.get(kind))
        if learned is None:
            learned = self.usual.get(kind)
        floor = spread if kind == "stop" else spread / 2.0
        return min(max(floor, learned or 0.0) + self.size_bps(symbol, side, qty, ctx), MAX_COST_BPS)

    def fill(
        self,
        symbol: str,
        side: str,
        qty: int,
        price: float,
        kind: str = "entry",
        ctx: dict | None = None,
        trigger: float | None = None,
    ) -> tuple[float, float]:
        """(fill price, bps charged) for an order on `side` (BUY / SELL) the replay would have filled at `price`.

        `kind` entry / exit / stop. A stop with its `trigger` is priced from the trigger when the price traded
        through it in the last step (`ctx["through"]`), else from `price` (a gap: the stop fills where the stock
        opened)."""
        price = float(price)
        if not math.isfinite(price) or price <= 0:
            return price, 0.0
        buy = (side or "").upper() == "BUY"
        ref = price
        if kind == "stop" and trigger and (ctx or {}).get("through"):
            trigger = float(trigger)
            # never better than the trigger, never worse than where the replay had it
            if (buy and trigger <= price) or (not buy and trigger >= price):
                ref = trigger
        bps = self.cost_bps(symbol, side, qty, kind, ctx)
        raw = ref * (1 + bps / 1e4) if buy else ref * (1 - bps / 1e4)
        tick = tick_for(symbol, raw) or 0.05
        steps = raw / tick
        # onto a tick, against the trade: an order cannot fill between two prices, nor better than the touch
        px = (math.ceil(steps - 1e-9) if buy else math.floor(steps + 1e-9)) * tick
        return round(px, 4), bps


class Tally:
    """What the model cost one replayed day: ₹ against the replay's plain fills, per kind."""

    def __init__(self) -> None:
        self.fills = 0
        self.cost = 0.0
        self.by: dict[str, list[float]] = {}

    def add(self, kind: str, side: str, qty: int, plain: float, px: float) -> None:
        worse = (px - plain) if (side or "").upper() == "BUY" else (plain - px)
        rupees = worse * abs(int(qty or 0))
        self.fills += 1
        self.cost += rupees
        slot = self.by.setdefault(kind, [0, 0.0])
        slot[0] += 1
        slot[1] += rupees

    def as_dict(self) -> dict:
        return {
            "fills": self.fills,
            "cost": round(self.cost, 2),
            "by": {k: {"fills": int(n), "cost": round(c, 2)} for k, (n, c) in self.by.items()},
        }


def run_cost(days: dict | None) -> dict | None:
    """A run's fill cost added over its days (`fill_cost` in its settings: day -> Tally.as_dict())."""
    if not isinstance(days, dict) or not days:
        return None
    total = {"fills": 0, "cost": 0.0, "by": {}}
    for row in days.values():
        if not isinstance(row, dict):
            continue
        total["fills"] += int(row.get("fills") or 0)
        total["cost"] += float(row.get("cost") or 0.0)
        for kind, part in (row.get("by") or {}).items():
            slot = total["by"].setdefault(kind, {"fills": 0, "cost": 0.0})
            slot["fills"] += int(part.get("fills") or 0)
            slot["cost"] = round(slot["cost"] + float(part.get("cost") or 0.0), 2)
    total["cost"] = round(total["cost"], 2)
    return total
