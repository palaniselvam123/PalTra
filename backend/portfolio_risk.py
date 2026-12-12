"""Portfolio risk: limits on what all the bots hold together.

Each bot has its own caps, but nothing looked at the bots as one account: five bots can each be inside their limits
while together they hold ten banks, all bought. This module adds one gate before every new entry (never an exit):

* the money in open trades of all the bots together (gross), and long minus short (net);
* how many trades are open at once, and the money in one stock across the bots;
* how many open trades on the same side move together with the new stock (correlation of 5-minute moves over the last
  sessions, from the 1-minute candles the bots already hold; a short in a stock that moves opposite counts too);
* the money and the open trades in one sector (the research map's sectors; a stock not on it is in no sector);
* **the same ₹ at risk on every trade**: the quantity is set so that the bot's own stop distance at entry (its ATR
  stop, or the trailing stop's first distance) costs about that many rupees, never more than a few times the bot's own
  quantity;
* **a volatility budget**: the whole book's usual day swing in ₹ (each stock's day move from its 5-minute moves, the
  trades added up with their correlations, a short counted the other way) stays under a limit; a new trade is cut to
  the shares that fit, refused when not one does. A trade that lowers the swing is never cut by it.

Sizing comes first, then the volatility budget, then the limits on the money the trade really uses. The order then
meets the paper wallet as usual (a locked wallet may cut it further). Every entry path goes through it, hand-offs and
Force included; the one-LIVE-bot-per-stock check and the bots' own caps run before it.

Books are kept apart: PAPER trades are judged against PAPER trades, LIVE against LIVE. Bots 1-5 only: research,
replays and the MCX desk are not read or gated. Off by default. A refusal leaves the stock flat, like any other
refused entry; nothing is closed, changed or ordered by this module.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger("portfolio_risk")

#: Correlation is read on candles of this many minutes, over at most this many of them (about four sessions).
CORR_MINUTES = 5
CORR_BARS = 300
#: Fewer common candles than this = the two stocks' correlation is not known (and never refuses).
CORR_MIN_BARS = 30
RECENT_KEEP = 50
_CACHE_SEC = 5.0
_CORR_CACHE_SEC = 120.0


@dataclass
class Settings:
    on: bool = False
    #: ₹ in open trades of all the bots together (qty × last price). 0 = no limit.
    max_gross_rs: float = 0.0
    #: ₹ long minus ₹ short, either way. 0 = no limit.
    max_net_rs: float = 0.0
    #: Open trades at once across the bots. 0 = no limit.
    max_positions: int = 0
    #: ₹ in one stock across the bots. 0 = no limit.
    max_stock_rs: float = 0.0
    #: At most this many open trades that move together with a new one (the new one included). 0 = not checked.
    max_together: int = 0
    #: Two stocks "move together" from this correlation of their 5-minute moves.
    together_corr: float = 0.7
    #: ₹ in one sector across the bots (research map sectors). 0 = no limit.
    max_sector_rs: float = 0.0
    #: Open trades in one sector at once. 0 = no limit.
    max_sector_positions: int = 0
    #: ₹ each trade risks to its stop at entry; the quantity follows. 0 = the bots' own quantity.
    risk_per_trade_rs: float = 0.0
    #: The risk sizing never asks for more than this many times the bot's own quantity.
    risk_max_x: float = 3.0
    #: The whole book's usual day swing in ₹ (one standard deviation). 0 = not checked.
    vol_budget_rs: float = 0.0


def settings_path() -> Path:
    explicit = os.environ.get("PORTFOLIO_RISK_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("portfolio_risk.json")
    return Path("portfolio_risk.json")


def clean(raw: dict) -> Settings:
    s = Settings()

    def num(key, cast, low, high):
        value = raw.get(key)
        if value is None:
            return getattr(s, key)
        try:
            return max(low, min(high, cast(value)))
        except (TypeError, ValueError):
            return getattr(s, key)

    s.on = bool(raw.get("on", s.on))
    s.max_gross_rs = num("max_gross_rs", float, 0.0, 1e11)
    s.max_net_rs = num("max_net_rs", float, 0.0, 1e11)
    s.max_positions = num("max_positions", int, 0, 500)
    s.max_stock_rs = num("max_stock_rs", float, 0.0, 1e11)
    s.max_together = num("max_together", int, 0, 100)
    s.together_corr = num("together_corr", float, 0.3, 0.99)
    s.max_sector_rs = num("max_sector_rs", float, 0.0, 1e11)
    s.max_sector_positions = num("max_sector_positions", int, 0, 500)
    s.risk_per_trade_rs = num("risk_per_trade_rs", float, 0.0, 1e9)
    s.risk_max_x = num("risk_max_x", float, 1.0, 20.0)
    s.vol_budget_rs = num("vol_budget_rs", float, 0.0, 1e11)
    return s


_cached: tuple[float, Settings] | None = None


def load(fresh: bool = False) -> Settings:
    """The saved settings (re-read at most every few seconds: the gate runs before every entry)."""
    global _cached
    now = time.monotonic()
    if not fresh and _cached is not None and now - _cached[0] < _CACHE_SEC:
        return _cached[1]
    try:
        s = clean(json.loads(settings_path().read_text()))
    except FileNotFoundError:
        s = Settings()
    except Exception:  # noqa: BLE001
        log.exception("could not read the portfolio risk settings")
        s = Settings()
    _cached = (now, s)
    return s


def save(raw: dict) -> Settings:
    global _cached
    s = clean({**asdict(load(fresh=True)), **{k: v for k, v in raw.items() if v is not None}})
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(s)))
    _cached = None
    return s


# ---- what the bots hold -------------------------------------------------------------------------------------------


def _mode_of(engine) -> str:
    mode = getattr(getattr(engine, "broker", None), "mode", None)
    return mode.upper() if isinstance(mode, str) and mode else "PAPER"


def holdings(bots: dict) -> list[dict]:
    """Every open trade of the bots: bot, book (PAPER / LIVE), stock, side, shares, last price and its value in ₹."""
    out = []
    for number, engine in sorted(bots.items()):
        mode = _mode_of(engine)
        ltps = getattr(engine, "_ltps", {}) or {}
        for symbol, pos in list((getattr(engine, "positions", {}) or {}).items()):
            if pos is None:
                continue
            price = ltps.get(symbol) or getattr(pos, "entry_price", 0.0) or 0.0
            qty = int(getattr(pos, "qty", 0) or 0)
            out.append({
                "bot": int(number), "mode": mode, "symbol": symbol, "side": getattr(pos, "direction", "LONG"),
                "qty": qty, "price": round(float(price), 2), "value": round(qty * float(price), 2),
            })
    return out


def exposure(rows: list[dict]) -> dict:
    long_rs = sum(r["value"] for r in rows if r["side"] == "LONG")
    short_rs = sum(r["value"] for r in rows if r["side"] != "LONG")
    by_stock: dict[str, float] = {}
    for r in rows:
        by_stock[r["symbol"]] = by_stock.get(r["symbol"], 0.0) + r["value"]
    return {
        "positions": len(rows), "long": round(long_rs, 2), "short": round(short_rs, 2),
        "gross": round(long_rs + short_rs, 2), "net": round(long_rs - short_rs, 2), "by_stock": by_stock,
    }


# ---- moving together ----------------------------------------------------------------------------------------------


def moves(tape) -> dict[int, float] | None:
    """A stock's 5-minute moves (% close to close inside a session) keyed by the candle's start, from its 1-minute
    candles. Closed candles only (the last, forming one is dropped)."""
    if tape is None or getattr(tape, "empty", True) or "ts" not in tape.columns:
        return None
    ts = tape["ts"].to_numpy(dtype="int64")
    close = tape["close"].to_numpy(dtype="float64")
    span = CORR_MINUTES * 60
    bucket = ts - ts % span
    last = np.flatnonzero(np.diff(bucket, append=bucket[-1] + span) != 0)  # the last minute of each candle
    if len(last) < 3:
        return None
    last = last[:-1][-(CORR_BARS + 1):]  # drop the forming candle
    starts, closes = bucket[last], close[last]
    out: dict[int, float] = {}
    for i in range(1, len(starts)):
        if starts[i] - starts[i - 1] > 6 * 3600 or closes[i - 1] <= 0:  # the overnight gap is not a 5-minute move
            continue
        out[int(starts[i])] = (closes[i] / closes[i - 1] - 1.0) * 100.0
    return out or None


def correlation(a: dict[int, float] | None, b: dict[int, float] | None) -> float | None:
    """Correlation of two stocks' 5-minute moves on the candles both have. None when too few are common."""
    if not a or not b:
        return None
    keys = sorted(set(a) & set(b))
    if len(keys) < CORR_MIN_BARS:
        return None
    x = np.array([a[k] for k in keys])
    y = np.array([b[k] for k in keys])
    if x.std() <= 0 or y.std() <= 0:
        return None
    return float(np.corrcoef(x, y)[0, 1])


_moves_cache: dict[str, tuple[float, dict[int, float] | None]] = {}


def _tape_of(bots: dict, symbol: str):
    for engine in bots.values():
        tape = (getattr(engine, "_tapes", {}) or {}).get(symbol)
        if tape is not None and not getattr(tape, "empty", True):
            return tape
    return None


def moves_of(bots: dict, symbol: str) -> dict[int, float] | None:
    now = time.monotonic()
    hit = _moves_cache.get(symbol)
    if hit is not None and now - hit[0] < _CORR_CACHE_SEC:
        return hit[1]
    try:
        got = moves(_tape_of(bots, symbol))
    except Exception:  # noqa: BLE001
        log.exception("could not read %s's moves", symbol)
        got = None
    _moves_cache[symbol] = (now, got)
    if len(_moves_cache) > 600:
        for key in sorted(_moves_cache, key=lambda k: _moves_cache[k][0])[:200]:
            _moves_cache.pop(key, None)
    return got


def together(symbol: str, side: str, rows: list[dict], corr_of, level: float) -> list[dict]:
    """The open trades that bet the same way as a new `side` trade in `symbol`: the same side in a stock that moves
    with it, or the other side in a stock that moves opposite. `corr_of(a, b)` gives the correlation or None."""
    out = []
    for r in rows:
        if r["symbol"] == symbol:
            continue
        c = corr_of(symbol, r["symbol"])
        if c is None:
            continue
        same = r["side"] == side
        if (same and c >= level) or (not same and c <= -level):
            out.append({"symbol": r["symbol"], "bot": r["bot"], "side": r["side"], "corr": round(c, 2)})
    return out


# ---- sectors -------------------------------------------------------------------------------------------------------


def sector_of(symbol: str) -> str | None:
    try:
        from app.research.cross_sectional import SECTOR_OF
    except Exception:  # noqa: BLE001
        return None
    return SECTOR_OF.get((symbol or "").upper())


def by_sector(rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        sec = sector_of(r["symbol"])
        if not sec:
            continue
        cell = out.setdefault(sec, {"value": 0.0, "positions": 0, "long": 0.0, "short": 0.0})
        cell["value"] += r["value"]
        cell["positions"] += 1
        cell["long" if r["side"] == "LONG" else "short"] += r["value"]
    return out


# ---- the same ₹ at risk ---------------------------------------------------------------------------------------------


def _last_atr(engine, symbol: str) -> float | None:
    frame = (getattr(engine, "_frames", {}) or {}).get(symbol)
    if frame is None or getattr(frame, "empty", True) or "atr_14" not in frame.columns:
        return None
    vals = frame["atr_14"].to_numpy(dtype="float64")
    vals = vals[-2::-1] if len(vals) > 1 else vals  # closed candles first (the last row may be forming)
    for v in vals:
        if np.isfinite(v) and v > 0:
            return float(v)
    return None


def stop_distance(engine, cfg, symbol: str, price: float) -> float | None:
    """₹ a share from the entry to the bot's stop as it would be placed, or None (stop off, no ATR yet)."""
    if cfg is None or getattr(cfg, "use_stop", True) is False:
        return None
    atr = _last_atr(engine, symbol)
    kind = str(getattr(cfg, "stop_type", "ATR") or "ATR").upper()
    if kind == "TSL":
        try:
            from tsl import tsl_settings

            dist = float(tsl_settings(cfg, entry_price=price, atr=atr)[0])
        except Exception:  # noqa: BLE001
            dist = 0.0
        return dist if dist > 0 else None
    if atr is None:
        return None
    mult = float(getattr(cfg, "atr_multiplier", 1.5) or 1.5)
    return atr * mult if atr * mult > 0 else None


def risk_qty(s: Settings, qty: int, dist: float | None) -> tuple[int, str | None]:
    """The quantity that risks `risk_per_trade_rs` to the stop, and a note. Unchanged when off or the stop is not
    known; never above `risk_max_x` × the bot's own quantity; 0 when one share already risks more."""
    if not s.risk_per_trade_rs or not dist or qty < 1:
        return qty, None
    want = int(s.risk_per_trade_rs // dist)
    top = max(1, int(qty * s.risk_max_x))
    sized = min(want, top)
    if sized == qty:
        return qty, None
    if sized < 1:
        return 0, f"one share risks {_rs(dist)} to the stop, more than the {_rs(s.risk_per_trade_rs)} a trade may risk"
    capped = " (capped at {:g}× the bot's quantity)".format(s.risk_max_x) if want > top else ""
    return sized, f"{qty} → {sized} share(s) so the stop risks about {_rs(sized * dist)}{capped}"


# ---- the volatility budget -----------------------------------------------------------------------------------------

#: 5-minute candles in a session: a day's swing is the 5-minute swing × sqrt of this.
DAY_BARS = 75
#: Two stocks whose correlation is not known yet are counted as moving this much alike (cautious).
UNKNOWN_CORR = 0.5
#: A stock whose own swing is not known yet: the others' median, else this % a day.
UNKNOWN_DAY_PCT = 2.0


def day_sigma(mv: dict[int, float] | None) -> float | None:
    """A stock's usual day move as a fraction (from its 5-minute moves)."""
    if not mv or len(mv) < CORR_MIN_BARS:
        return None
    sd = float(np.std(list(mv.values())))
    return sd / 100.0 * np.sqrt(DAY_BARS) if sd > 0 else None


def book_swing(rows: list[dict], sigma_of, corr_of) -> float:
    """The book's usual day swing in ₹: sqrt(w' Σ w), w = ± ₹ per trade."""
    if not rows:
        return 0.0
    sig = _sigmas([r["symbol"] for r in rows], sigma_of)
    w = np.array([r["value"] * (1.0 if r["side"] == "LONG" else -1.0) for r in rows])
    s = np.array([sig[r["symbol"]] for r in rows])
    n = len(rows)
    rho = np.eye(n)
    for i in range(n):
        for j in range(i + 1, n):
            a, b = rows[i]["symbol"], rows[j]["symbol"]
            c = 1.0 if a == b else corr_of(a, b)
            rho[i, j] = rho[j, i] = UNKNOWN_CORR if c is None else c
    cov = rho * np.outer(s, s)
    return float(np.sqrt(max(0.0, w @ cov @ w)))


def _sigmas(symbols, sigma_of) -> dict[str, float]:
    known = {sym: sigma_of(sym) for sym in set(symbols)}
    have = [v for v in known.values() if v]
    fill = float(np.median(have)) if have else UNKNOWN_DAY_PCT / 100.0
    return {k: (v or fill) for k, v in known.items()}


def vol_qty(s: Settings, rows: list[dict], symbol: str, side: str, qty: int, price: float, sigma_of, corr_of
            ) -> tuple[int, str | None, float]:
    """The most shares (up to `qty`) a new trade can add while the book's day swing stays within `vol_budget_rs`.
    Returns (shares, note, swing now). A trade that lowers the swing is allowed up to where it stops lowering it."""
    if not s.vol_budget_rs or qty < 1 or price <= 0:
        return qty, None, 0.0
    sig = _sigmas([r["symbol"] for r in rows] + [symbol], sigma_of)
    now = book_swing(rows, sigma_of, corr_of)
    sn = sig[symbol]
    sign = 1.0 if side == "LONG" else -1.0
    beta = 0.0  # covariance of one share of the new trade with the book, ₹²
    for r in rows:
        c = 1.0 if r["symbol"] == symbol else corr_of(symbol, r["symbol"])
        c = UNKNOWN_CORR if c is None else c
        w = r["value"] * (1.0 if r["side"] == "LONG" else -1.0)
        beta += sign * price * sn * c * sig[r["symbol"]] * w
    a = (price * sn) ** 2
    budget = s.vol_budget_rs ** 2
    a0 = now ** 2
    cap = budget if a0 <= budget or beta >= 0 else a0  # over budget already: only a trade that lowers it
    disc = beta * beta - a * (a0 - cap)
    if a <= 0:
        return qty, None, now
    top = int((-beta + np.sqrt(disc)) / a) if disc >= 0 else 0
    if top >= qty:
        return qty, None, now
    after = np.sqrt(max(0.0, a0 + 2 * beta * qty + a * qty * qty))
    if top < 1:
        return 0, (f"the bots' usual day swing would go from {_rs(now)} to {_rs(after)}, "
                   f"the budget is {_rs(s.vol_budget_rs)}"), now
    return top, f"{qty} → {top} share(s) to keep the bots' usual day swing within {_rs(s.vol_budget_rs)}", now


# ---- the gate ------------------------------------------------------------------------------------------------------


def _rs(value: float) -> str:
    return f"₹{value:,.0f}"


def verdict(s: Settings, rows: list[dict], symbol: str, side: str, value: float, corr_of=None) -> str | None:
    """Why a new trade (`side` LONG / SHORT, `value` ₹) may not open next to the open trades `rows` of the same book,
    or None. Limits set to 0 are not read."""
    if not s.on:
        return None
    now = exposure(rows)
    if s.max_positions and now["positions"] + 1 > s.max_positions:
        return f"all the bots together already hold {now['positions']} trade(s), the limit is {s.max_positions}"
    if s.max_gross_rs and now["gross"] + value > s.max_gross_rs:
        return (f"this {_rs(value)} trade would put {_rs(now['gross'] + value)} in open trades across the bots, "
                f"the limit is {_rs(s.max_gross_rs)}")
    if s.max_net_rs:
        net = now["net"] + (value if side == "LONG" else -value)
        # A trade that brings the bots back toward balance is never refused by this limit.
        if abs(net) > s.max_net_rs and abs(net) > abs(now["net"]):
            way = "bought" if net > 0 else "sold short"
            return f"it would leave the bots {_rs(abs(net))} more {way} than the other way, the limit is {_rs(s.max_net_rs)}"
    if s.max_stock_rs:
        held = now["by_stock"].get(symbol, 0.0)
        if held + value > s.max_stock_rs:
            return f"it would put {_rs(held + value)} in {symbol} across the bots, the limit is {_rs(s.max_stock_rs)}"
    sec = sector_of(symbol)
    if sec and (s.max_sector_rs or s.max_sector_positions):
        cell = by_sector(rows).get(sec, {"value": 0.0, "positions": 0})
        if s.max_sector_positions and cell["positions"] + 1 > s.max_sector_positions:
            return (f"the bots already hold {cell['positions']} trade(s) in {sec}, "
                    f"the limit is {s.max_sector_positions}")
        if s.max_sector_rs and cell["value"] + value > s.max_sector_rs:
            return (f"it would put {_rs(cell['value'] + value)} in {sec} across the bots, "
                    f"the limit is {_rs(s.max_sector_rs)}")
    if s.max_together and corr_of is not None:
        group = together(symbol, side, rows, corr_of, s.together_corr)
        if len(group) + 1 > s.max_together:
            names = ", ".join(f"{g['symbol']} ({g['corr']:+.2f})" for g in group[:5])
            return (f"{len(group)} open trade(s) already move together with {symbol} on this side ({names}); "
                    f"the limit is {s.max_together} such trade(s) at once")
    return None


class Guard:
    """The gate the bots call before an entry, and its record of what it refused (memory only)."""

    def __init__(self) -> None:
        self.bots = lambda: {}
        self.recent: deque = deque(maxlen=RECENT_KEEP)
        self.refused_today = 0
        self._day: dt.date | None = None

    def start(self, bots) -> None:
        self.bots = bots

    def gate(self, engine, symbol: str, side: str, qty: int, price: float, cfg=None):
        """`StrategyEngine.risk_gate`: a refusal in plain words (str), the quantity to order instead (int), or None.
        Any error here lets the entry through unchanged (the bot's own caps still apply): a risk add-on must never stop
        the bots from trading by breaking."""
        note = None
        try:
            s = load()
            if not s.on:
                return None
            bots = self.bots()
            if int(getattr(engine, "bot_id", 0)) not in bots:
                return None
            mode = _mode_of(engine)
            name = (symbol or "").upper()
            rows = [r for r in holdings(bots) if r["mode"] == mode]
            corr = lambda a, b: correlation(moves_of(bots, a), moves_of(bots, b))  # noqa: E731
            sized, note = risk_qty(s, int(qty), stop_distance(engine, cfg, name, float(price)) if s.risk_per_trade_rs else None)
            refusal = note if sized < 1 else None
            if refusal is None:
                fit, vnote, _now = vol_qty(s, rows, name, side, sized, float(price),
                                           lambda sym: day_sigma(moves_of(bots, sym)), corr)
                if fit < 1:
                    refusal = vnote
                elif vnote:
                    sized, note = fit, (f"{note}; {vnote}" if note else vnote)
            if refusal is None:
                refusal = verdict(s, rows, name, side, float(sized) * float(price), corr if s.max_together else None)
        except Exception:  # noqa: BLE001
            log.exception("portfolio risk check failed for %s", symbol)
            return None
        if refusal is None:
            if sized != int(qty):
                self.recent.appendleft({
                    "at": time.time(), "bot": int(getattr(engine, "bot_id", 0)), "mode": mode, "symbol": name,
                    "side": side, "value": round(float(sized) * float(price), 2), "why": note, "kind": "sized",
                })
                return int(sized)
            return None
        today = dt.date.today()
        if self._day != today:
            self._day, self.refused_today = today, 0
        self.refused_today += 1
        self.recent.appendleft({
            "at": time.time(), "bot": int(getattr(engine, "bot_id", 0)), "mode": mode, "symbol": name, "side": side,
            "value": round(float(qty) * float(price), 2), "why": refusal, "kind": "refused",
        })
        return f"portfolio risk: {refusal}"

    def snapshot(self) -> dict:
        s = load(fresh=True)
        bots = self.bots()
        rows = holdings(bots)
        books = []
        for mode in ("LIVE", "PAPER"):
            mine = [r for r in rows if r["mode"] == mode]
            if not mine and mode == "LIVE":
                continue
            exp = exposure(mine)
            pairs = []
            names = sorted({r["symbol"] for r in mine})
            for i, a in enumerate(names):
                for b in names[i + 1:]:
                    c = correlation(moves_of(bots, a), moves_of(bots, b))
                    if c is not None and abs(c) >= s.together_corr:
                        pairs.append({"a": a, "b": b, "corr": round(c, 2)})
            pairs.sort(key=lambda p: -abs(p["corr"]))
            corr = lambda a, b: correlation(moves_of(bots, a), moves_of(bots, b))  # noqa: E731
            try:
                swing = book_swing(mine, lambda sym: day_sigma(moves_of(bots, sym)), corr)
            except Exception:  # noqa: BLE001
                log.exception("could not work out the book's day swing")
                swing = None
            sectors = sorted(({"sector": k, **{kk: round(vv, 2) if isinstance(vv, float) else vv for kk, vv in v.items()}}
                              for k, v in by_sector(mine).items()), key=lambda r: -r["value"])
            books.append({
                "swing": None if swing is None else round(swing, 2), "sectors": sectors,
                "mode": mode, **{k: v for k, v in exp.items() if k != "by_stock"},
                "largest": sorted(({"symbol": k, "value": round(v, 2)} for k, v in exp["by_stock"].items()), key=lambda r: -r["value"])[:8],
                "together": pairs[:20],
                "positions_list": sorted(mine, key=lambda r: -r["value"])[:60],
            })
        return {**asdict(s), "books": books, "recent": list(self.recent), "refused_today": self.refused_today}


guard = Guard()
