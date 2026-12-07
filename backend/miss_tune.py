"""Find better settings from a backtest's missed entries (owner's request: like the Strategy lab's "best found", but from
the record of why each trade was missed).

Every missed entry of a run (skip_log.py) carries its reasons and, for most checks, the number the check read and the
number it needed, plus what the price did afterwards (`after.end_pct`: the move to the day's last candle, signed the
trade's way). This tries settings that loosen the checks (a lower level, or the check off) and works out, for each
combination, which misses would have passed every one of their reasons and what those trades would have made held to
the day's end, after charges, at the run's quantity. A greedy climb (one change at a time, the best one kept) gives the
best combination; a second climb only keeps changes that pay in both halves of the run's days (less likely luck).

What it is not: a backtest. Loosening a check can also change trades the run did take (it cannot be judged from the
misses, so it is left out), the bot would have closed most trades before the day's end (its stop and exits), and one
new trade can change what follows on that stock. The pick is meant to be checked with a real backtest of the same days
(`tuned_settings`, the run page's "Backtest these settings"), which never touches the bot's own settings.

Since 4 Dec 2026 (owner's case: estimate +₹7.5 lakh, backtest +₹5k) the main figure is the *likely* one: each miss is
followed with the run's own stop, target and square-off (miss_follow.py), one trade per stock at a time, and the run's
trades a new trade would have pushed out are taken off at their real P&L. The held-to-close figure stays as the best case.

Read-only: nothing is saved, replayed or ordered here.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

from charges import calculate_charges

#: The greedy climb stops after this many changes.
MAX_STEPS = 8
#: Lower levels tried per numeric check (picked from the readings the misses got), besides the check off.
LEVELS_PER_KNOB = 6
#: A change must add at least this much (₹) to be kept, so noise does not pile up changes.
MIN_GAIN_RS = 1.0


@dataclass(frozen=True)
class Knob:
    """One setting a miss's reason depends on."""

    key: str  # unique id of the knob
    code: str  # skip_log reason code
    label: str
    off: dict  # the fields that turn the check off
    level: str | None = None  # the field holding the level (min-type: a reading at or above passes)
    measure: str | None = None  # skip_log measure name the level is judged on
    step: float = 1.0  # rounding of candidate levels
    floor: float = 0.0  # lowest sensible level
    kind: str = "min"  # min | rsi | off


KNOBS: tuple[Knob, ...] = (
    Knob("og_exec", "order_flow", "Order-flow check: executed share", {"og_entry_exec": False}, "og_entry_exec_pct",
         "Executed share", 1, 1),
    Knob("og_wait", "order_flow", "Order-flow check: waiting share", {"og_entry_wait": False}, "og_entry_wait_pct",
         "Waiting share", 1, 1),
    Knob("most_active", "most_active", "Most active waiting orders", {"pressure_entry": "OFF"}, "pressure_entry_pct",
         "Waiting share", 1, 30),
    Knob("flow", "flow", "Executed volume check", {"flow_entry": False}, "flow_entry_pct", "Executed share", 1, 50),
    Knob("density", "density", "Candle density", {"use_density": False}, "density_min_pct", "Density", 1, 0),
    Knob("adx", "adx", "ADX", {"use_adx_filter": False}, "adx_threshold", "ADX", 0.5, 0),
    Knob("volume", "volume", "Volume", {"use_volume": False}, "volume_min_ratio", "Volume vs average", 0.05, 0),
    Knob("rsi", "rsi", "RSI range", {"use_rsi": False}, kind="rsi"),
    Knob("vwap", "vwap", "VWAP", {"use_vwap": False}, kind="off"),
    Knob("ema", "ema", "EMA", {"use_ema": False}, kind="off"),
    Knob("cvd", "cvd", "Cumulative delta", {"use_cvd": False}, kind="off"),
    Knob("macd", "macd", "MACD", {"use_macd": False, "use_macd_grow": False}, kind="off"),
    Knob("bollinger", "bollinger", "Bollinger", {"use_bollinger": False}, kind="off"),
    Knob("gap", "gap", "SMA gap range", {"use_gap_long": False, "use_gap_short": False}, kind="off"),
    Knob("candle_dir", "candle_dir", "Candle direction", {"use_candle_dir": False}, kind="off"),
    Knob("supertrend", "supertrend", "Supertrend", {"use_supertrend": False}, kind="off"),
    Knob("level_chk", "level", "Price level", {"use_level": False}, kind="off"),
    Knob("fresh", "fresh", "Fresh trend", {"use_fresh": False}, kind="off"),
    Knob("sideways", "sideways", "Sideways candles", {"use_sideways": False}, kind="off"),
    Knob("room", "room", "Room and reward", {"use_room": False}, kind="off"),
    Knob("fib", "fib", "Fibonacci zone", {"use_fib": False}, kind="off"),
    Knob("high52", "high52", "52-week high", {"use_high52": False}, kind="off"),
    Knob("opening", "opening", "Opening range",
         {"use_or_volume": False, "use_or_vwap": False, "use_or_spread": False, "use_or_break": False}, kind="off"),
    Knob("small_candles", "small_candles", "Smaller candles' colour", {"sc_entry": False}, kind="off"),
    Knob("pattern", "pattern", "Candle pattern", {"pc_entry": False}, kind="off"),
    Knob("index", "index", "Nifty direction", {"use_index": False}, kind="off"),
    Knob("live_sma", "live_sma", "Live SMA re-check", {"live_sma_check": False}, kind="off"),
)
BY_CODE: dict[str, list[Knob]] = {}
for _k in KNOBS:
    BY_CODE.setdefault(_k.code, []).append(_k)
#: RSI: each side's range widened by this many points either way.
RSI_WIDEN = (5.0, 10.0, 15.0)


def _bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() not in ("", "0", "false", "off", "no", "none")
    return bool(v)


def _round(v: float, step: float) -> float:
    return round(math.floor(v / step + 1e-9) * step, 4)


# ---- one setting state ---------------------------------------------------------------------------------------------------
@dataclass
class State:
    """Per knob: "on" (as the run had it), "off", or a lower level / an RSI widening."""

    moves: dict[str, object] = field(default_factory=dict)

    def with_(self, key: str, value) -> "State":
        return State({**self.moves, key: value})


def _is_on(knob: Knob, settings: dict) -> bool:
    for name, off_value in knob.off.items():
        value = settings.get(name)
        if isinstance(off_value, str):
            if str(value or off_value).upper() != off_value:
                return True
        elif _bool(value):
            return True
    return False


def _rsi_range(settings: dict, side: str, widen: float) -> tuple[float, float]:
    lo_f, hi_f = ("rsi_long_min", "rsi_long_max") if side == "LONG" else ("rsi_short_min", "rsi_short_max")
    lo = float(settings.get(lo_f) if settings.get(lo_f) is not None else (40 if side == "LONG" else 30))
    hi = float(settings.get(hi_f) if settings.get(hi_f) is not None else (70 if side == "LONG" else 60))
    return max(0.0, lo - widen), min(100.0, hi + widen)


def _reason_passes(reason: dict, side: str, state: State, settings: dict) -> bool:
    knobs = BY_CODE.get(reason.get("code") or "")
    if not knobs:
        return False  # a limit (cut-off, caps, wallet …) or a reason no setting here changes
    measures = reason.get("measures") or []
    for knob in knobs:
        move = state.moves.get(knob.key)
        if move == "off":
            continue
        if knob.kind == "off":
            return False
        if knob.kind == "rsi":
            if not isinstance(move, (int, float)):
                return False
            got = next((m.get("got") for m in measures if m.get("name") == "RSI"), None)
            if got is None:
                return False
            lo, hi = _rsi_range(settings, side, float(move))
            if not lo <= got <= hi:
                return False
            continue
        mine = [m for m in measures if m.get("name") == knob.measure]
        if not mine:
            # The order-flow reason names only the part that failed: a knob with no part here did not refuse it.
            if knob.code == "order_flow":
                continue
            return False
        for m in mine:
            if knob.key == "og_wait" and m.get("got") is None and m.get("need") is None and _bool(
                    settings.get("og_entry_wait_missing_pass")):
                continue  # "no read saved, not checked (backtest switch) ✓"
            need = move if isinstance(move, (int, float)) else m.get("need")
            if need is None or m.get("got") is None or float(m["got"]) < float(need) - 1e-9:
                return False
    return True


def passes(row: dict, state: State, settings: dict) -> bool:
    return all(_reason_passes(r, row.get("side") or "LONG", state, settings) for r in row.get("reasons") or [])


# ---- money of one miss ---------------------------------------------------------------------------------------------------
def qty_of(symbol: str, settings: dict) -> int:
    own = settings.get("stock_settings")
    if isinstance(own, str):
        try:
            own = json.loads(own or "{}")
        except ValueError:
            own = {}
    mine = (own or {}).get(symbol) or {}
    for value in (mine.get("qty"), settings.get("qty")):
        try:
            if value and int(value) > 0:
                return int(value)
        except (TypeError, ValueError):
            continue
    return 1


def money(row: dict, settings: dict) -> dict | None:
    """What the missed trade would have made held to the day's last candle: ₹ before and after charges."""
    after = row.get("after") or {}
    price = float(row.get("price") or 0)
    if price <= 0 or after.get("end_pct") is None:
        return None
    qty = qty_of(row.get("symbol") or "", settings)
    move = float(after["end_pct"]) / 100 * price
    exit_price = price + move if row.get("side") == "LONG" else price - move
    buy, sell = (price, exit_price) if row.get("side") == "LONG" else (exit_price, price)
    gross = move * qty
    try:
        cost = float(calculate_charges(buy, sell, qty).get("total_charges", 0.0))
    except Exception:  # noqa: BLE001
        cost = 0.0
    return {"gross": round(gross, 2), "net": round(gross - cost, 2), "qty": qty}


# ---- the search ----------------------------------------------------------------------------------------------------------
def candidates(rows: list[dict], settings: dict) -> dict[str, list]:
    """The moves worth trying per knob that is on in the run and named by at least one miss."""
    named = {r.get("code") for row in rows for r in row.get("reasons") or []}
    out: dict[str, list] = {}
    for knob in KNOBS:
        if knob.code not in named or not _is_on(knob, settings):
            continue
        moves: list = ["off"]
        if knob.kind == "rsi":
            moves = list(RSI_WIDEN) + moves
        elif knob.kind == "min" and knob.level:
            now = settings.get(knob.level)
            got = sorted({float(m["got"]) for row in rows for r in row.get("reasons") or [] if r.get("code") == knob.code
                          for m in r.get("measures") or [] if m.get("name") == knob.measure and m.get("got") is not None})
            if now is not None:
                got = [g for g in got if g < float(now)]
            levels: list[float] = []
            if got:
                for i in range(LEVELS_PER_KNOB):
                    pick = got[min(len(got) - 1, int(round((len(got) - 1) * (1 - i / max(1, LEVELS_PER_KNOB - 1)))))]
                    lvl = max(knob.floor, _round(pick, knob.step))
                    if lvl not in levels and (now is None or lvl < float(now)):
                        levels.append(lvl)
            moves = sorted(levels, reverse=True) + moves
        out[knob.key] = moves
    return out


def money_follow(row: dict, settings: dict) -> dict | None:
    """What the missed trade would have made followed as the bot would have (miss_follow.py: the run's stop, target
    and square-off): ₹ before and after charges, and when it was open."""
    f = row.get("follow") or {}
    entry, exit_ = float(f.get("entry_price") or 0), float(f.get("exit_price") or 0)
    if entry <= 0 or exit_ <= 0:
        return None
    qty = qty_of(row.get("symbol") or "", settings)
    sign = 1.0 if row.get("side") == "LONG" else -1.0
    gross = sign * (exit_ - entry) * qty
    buy, sell = (entry, exit_) if sign > 0 else (exit_, entry)
    try:
        cost = float(calculate_charges(buy, sell, qty).get("total_charges", 0.0))
    except Exception:  # noqa: BLE001
        cost = 0.0
    return {"gross": round(gross, 2), "net": round(gross - cost, 2), "qty": qty, "start": int(f["entry_ts"]),
            "end": int(f["exit_ts"]), "reason": f.get("reason")}


class Scorer:
    """Scores a setting state two ways:

    - **likely** (the main numbers, when the misses could be followed on cached candles): each let-through miss is
      followed with the run's stop / target / square-off (`follow`), a miss is not taken while the run already held
      that stock or a new trade on it is still open (one trade per stock at a time), and every trade the run took on
      that stock while a new trade was open is taken back off (`displaced`, at its real P&L);
    - **close** (`close_*`, the best case): each let-through miss held to the day's last candle, once per stock a day.
    """

    def __init__(self, rows: list[dict], settings: dict, trades: list[dict] | None = None) -> None:
        self.settings = settings
        days = sorted({r.get("day") or "" for r in rows})
        self.half = set(days[: len(days) // 2]) if len(days) >= 2 else set()
        self.rows = []
        for r in sorted(rows, key=lambda x: int(x.get("ts") or 0)):
            if r.get("entered_ts"):
                continue  # it became a trade later anyway: entering earlier cannot be judged from the record
            m = money(r, settings)
            f = money_follow(r, settings)
            if m is None and f is None:
                continue
            self.rows.append((r, m, f, (r.get("day") or "") in self.half))
        self.measurable = len(self.rows)
        self.followed = sum(1 for _r, _m, f, _h in self.rows if f is not None)
        self.likely = self.followed > 0
        self.trades: dict[str, list[dict]] = {}
        for t in trades or []:
            if t.get("symbol") and t.get("entry_ts") is not None:
                self.trades.setdefault(t["symbol"], []).append(t)
        for mine in self.trades.values():
            mine.sort(key=lambda t: t["entry_ts"])

    def _held(self, symbol: str, at: int, gone: set) -> bool:
        for t in self.trades.get(symbol, ()):
            if t["entry_ts"] > at:
                break
            if t["id"] not in gone and t["entry_ts"] <= at < (t.get("exit_ts") or t["entry_ts"]):
                return True
        return False

    def score(self, state: State) -> dict:
        close = {"trades": 0, "gross": 0.0, "net": 0.0, "wins": 0}
        seen: set[tuple[str, str]] = set()
        out = {"trades": 0, "gross": 0.0, "net": 0.0, "wins": 0, "first": 0.0, "second": 0.0, "symbols": set(),
               "displaced": 0, "displaced_net": 0.0, "stopped": 0, "busy": 0}
        busy: dict[str, int] = {}
        gone: set = set()
        close_halves = {"first": 0.0, "second": 0.0}
        close_syms: set = set()
        for r, m, f, first in self.rows:
            if not passes(r, state, self.settings):
                continue
            symbol, day = r.get("symbol") or "", r.get("day") or ""
            if m is not None and (symbol, day) not in seen:
                seen.add((symbol, day))  # held to the day's end: later misses that day would be the same trade
                close["trades"] += 1
                close["gross"] += m["gross"]
                close["net"] += m["net"]
                close["wins"] += 1 if m["net"] > 0 else 0
                close_halves["first" if first else "second"] += m["net"]
                close_syms.add(symbol)
            if not self.likely or f is None:
                continue
            if f["start"] < busy.get(symbol, 0) or self._held(symbol, f["start"], gone):
                out["busy"] += 1  # the stock already had a trade open: the bot takes one at a time
                continue
            busy[symbol] = f["end"]
            half = "first" if first else "second"
            out["trades"] += 1
            out["gross"] += f["gross"]
            out["net"] += f["net"]
            out["wins"] += 1 if f["net"] > 0 else 0
            out["stopped"] += 1 if f["reason"] == "STOP" else 0
            out[half] += f["net"]
            out["symbols"].add(symbol)
            for t in self.trades.get(symbol, ()):
                if t["id"] in gone or not f["start"] <= t["entry_ts"] < f["end"]:
                    continue
                gone.add(t["id"])  # the run took this trade while the new one would have kept the stock busy
                out["displaced"] += 1
                out["displaced_net"] += float(t.get("net") or 0)
                out["gross"] -= float(t.get("gross") or 0)
                out["net"] -= float(t.get("net") or 0)
                out["first" if (t.get("day") or "") in self.half else "second"] -= float(t.get("net") or 0)
        if not self.likely:
            out.update(close)
            out.update(close_halves)
            out["symbols"] = close_syms
        out["symbols"] = len(out["symbols"])
        out["basis"] = "likely" if self.likely else "close"
        out["close_trades"], out["close_wins"] = close["trades"], close["wins"]
        out["close_gross"], out["close_net"] = round(close["gross"], 2), round(close["net"], 2)
        for k in ("gross", "net", "first", "second", "displaced_net"):
            out[k] = round(out[k], 2)
        return out


def _climb(scorer: Scorer, cands: dict[str, list], safe: bool) -> tuple[State, dict, list[dict]]:
    state, best = State(), scorer.score(State())
    steps: list[dict] = []
    for _ in range(MAX_STEPS):
        pick = None
        for key, moves in cands.items():
            for move in moves:
                if state.moves.get(key) == move:
                    continue
                trial = state.with_(key, move)
                got = scorer.score(trial)
                gain = got["net"] - best["net"]
                if gain < MIN_GAIN_RS:
                    continue
                if safe and (got["first"] < best["first"] - 1e-6 or got["second"] < best["second"] - 1e-6):
                    continue
                # Prefer the gentler change on a tie: a level before "off".
                rank = (gain, move != "off")
                if pick is None or rank > pick[0]:
                    pick = (rank, key, move, got)
        if pick is None:
            break
        _rank, key, move, got = pick
        steps.append({"knob": key, "move": move, "gain": round(got["net"] - best["net"], 2), "after": got})
        state, best = state.with_(key, move), got
    return state, best, steps


def changes_of(state: State, settings: dict) -> dict:
    """The settings fields a state sets."""
    out: dict = {}
    by_key = {k.key: k for k in KNOBS}
    for key, move in state.moves.items():
        knob = by_key[key]
        if move == "off":
            out.update(knob.off)
        elif knob.kind == "rsi":
            for side in ("LONG", "SHORT"):
                lo, hi = _rsi_range(settings, side, float(move))
                pre = "rsi_long" if side == "LONG" else "rsi_short"
                out[f"{pre}_min"], out[f"{pre}_max"] = lo, hi
        elif knob.level:
            out[knob.level] = move
    return out


def _move_text(knob: Knob, move, settings: dict, before=None) -> str:
    if move == "off":
        return f"{knob.label}: turn off"
    if knob.kind == "rsi":
        lo_l, hi_l = _rsi_range(settings, "LONG", float(move))
        lo_s, hi_s = _rsi_range(settings, "SHORT", float(move))
        return f"{knob.label}: widen by {move:g} (buys {lo_l:g}–{hi_l:g}, sells {lo_s:g}–{hi_s:g})"
    now = before if isinstance(before, (int, float)) else (settings.get(knob.level) if knob.level else None)
    return f"{knob.label}: {now:g} → {move:g}" if isinstance(now, (int, float)) else f"{knob.label}: → {move:g}"


def _plan(state: State, result: dict, steps: list[dict], settings: dict) -> dict:
    by_key = {k.key: k for k in KNOBS}
    texts, prev = [], {}
    for s in steps:
        texts.append(_move_text(by_key[s["knob"]], s["move"], settings, prev.get(s["knob"])))
        prev[s["knob"]] = s["move"]
    return {
        "changes": changes_of(state, settings),
        "lines": texts,
        "steps": [{"text": t, "gain": s["gain"], "trades": s["after"]["trades"]} for t, s in zip(texts, steps)],
        "added": result,
        "holds": result["first"] > 0 and result["second"] > 0,
    }


def tune(rows: list[dict], settings: dict, run_pnl: dict | None = None, trades: list[dict] | None = None) -> dict:
    """The best settings found from the misses. `rows` from skip_log.analyze (reasons carry `measures`); `settings` the
    run's saved settings; `run_pnl` {gross, net, trades} of the run as it played; `trades` the run's own trades
    ({id, symbol, day, entry_ts, exit_ts, gross, net}) for one trade per stock at a time. Misses that carry `follow`
    (miss_follow.follow_all) are scored as the bot would have traded them; else held to the day's end."""
    scorer = Scorer(rows, settings, trades)
    cands = candidates(rows, settings)
    by_key = {k.key: k for k in KNOBS}
    singles = []
    for key, moves in cands.items():
        for move in moves:
            got = scorer.score(State({key: move}))
            if got["trades"]:
                singles.append({"knob": key, "label": by_key[key].label, "text": _move_text(by_key[key], move, settings),
                                "changes": changes_of(State({key: move}), settings), **got,
                                "holds": got["first"] > 0 and got["second"] > 0})
    singles.sort(key=lambda x: -x["net"])
    best_state, best, best_steps = _climb(scorer, cands, safe=False)
    safe_state, safe, safe_steps = _climb(scorer, cands, safe=True)
    pnl = run_pnl or {}
    out = {
        "run": {"gross": round(float(pnl.get("gross") or 0), 2), "net": round(float(pnl.get("net") or 0), 2),
                "trades": int(pnl.get("trades") or 0)},
        "misses": len(rows),
        "measurable": scorer.measurable,
        "followed": scorer.followed,
        "basis": "likely" if scorer.likely else "close",
        "knobs": [{"key": k, "label": by_key[k].label, "moves": [m if m == "off" else float(m) for m in v]}
                  for k, v in cands.items()],
        "best": _plan(best_state, best, best_steps, settings) if best_steps else None,
        "safe": _plan(safe_state, safe, safe_steps, settings) if safe_steps else None,
        "singles": singles[:40],
    }
    out["answer"] = _answer(out)
    return out


def _rs(v: float) -> str:
    return f"₹{v:+,.0f}"


def _answer(out: dict) -> list[str]:
    lines: list[str] = []
    if not out["misses"]:
        return ["This run has no missed entries saved (runs played before the record existed have none): run it again first."]
    if not out["knobs"]:
        return ["None of the missed entries was refused by a check whose setting can be loosened here (they were the "
                "cut-off, trade caps, the wallet and the like), so there is nothing to tune from them."]
    best, safe, run = out["best"], out["safe"], out["run"]
    if best is None:
        lines.append("No looser setting would have added money: the misses the checks held back would, on the whole, "
                     "have lost after charges. The checks are doing their job on these days.")
        return lines
    a = best["added"]
    if out.get("basis") == "likely":
        dropped = (f", and {a['displaced']} of the run's own trades would not have happened (the stock was busy), "
                   f"together {_rs(a['displaced_net'])}") if a.get("displaced") else ""
        lines.append(
            f"Best found: {'; '.join(best['lines'])}. Traded as the bot would (its stop, target and square-off, one "
            f"trade per stock at a time), it would have let {a['trades']} more trades through ({a['wins']} in profit, "
            f"{a['stopped']} closed by the stop){dropped}. Likely change: about {_rs(a['net'])} after charges to the "
            f"run's {_rs(run['net'])}."
        )
        lines.append(
            f"Best case, every new trade held to the day's last candle: {_rs(a['close_net'])} "
            f"({a['close_trades']} trades). The real result is usually near the likely figure, not this one."
        )
    else:
        lines.append(
            f"Best found: {'; '.join(best['lines'])}. It would have let {a['trades']} more trades through "
            f"({a['wins']} ending the day in profit), adding about {_rs(a['net'])} after charges "
            f"to the run's {_rs(run['net'])}."
        )
    if not best["holds"]:
        lines.append("It does not pay in both halves of the run's days, so part of it may be luck.")
    if safe is not None and safe["changes"] != best["changes"]:
        lines.append(
            f"Safer pick (every change pays in both halves): {'; '.join(safe['lines'])}, about {_rs(safe['added']['net'])}."
        )
    if out.get("basis") == "likely":
        lines.append(
            "Still an estimate: the bot's other exits (crosses, counter candles, V-turn …), the wallet balance and the "
            "trades after a dropped one are not played. Press \"Backtest these settings\" to play the same days with "
            "them: your bot's own settings are not touched."
        )
    else:
        lines.append(
            "The candles of these days are not in the cache, so this assumes each new trade was held to the day's last "
            "candle; the bot's own stop and exits would close most of them sooner, and the trades the run did take may "
            "change too. Press \"Backtest these settings\" to play the same days with them: your bot's own settings are "
            "not touched."
        )
    return lines


def tuned_settings(saved: dict, changes: dict, run_id: int) -> dict:
    """The run's saved settings with the changes on top, for a backtest of the same days. A changed field is dropped from
    every stock's own settings, so the change applies to all stocks."""
    out = {k: v for k, v in saved.items() if k not in ("run_note", "favorite", "from_run", "origin", "tuned")}
    out.update(changes)
    own = out.get("stock_settings")
    if isinstance(own, str):
        try:
            own = json.loads(own or "{}")
        except ValueError:
            own = {}
    if isinstance(own, dict):
        out["stock_settings"] = {s: {k: v for k, v in (f or {}).items() if k not in changes} for s, f in own.items()}
    pick = out.get("scalp_pick")
    if isinstance(pick, dict):
        out["scalp_pick"] = {k: v for k, v in pick.items() if k not in ("picks", "not_ready", "not_ready_more")}
    out["tuned"] = {"from_run": int(run_id), "changes": changes}
    out["from_run"] = int(run_id)
    out["origin"] = "best_settings"
    return out
