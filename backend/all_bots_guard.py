"""All-bots day target, stop loss and square-off time (all_bots_guard.py).

Off by default. Two numbers on bot 1's settings row (`BotConfig` id 1):
`all_bots_target` and `all_bots_stop`, in ₹, 0 = off. While NSE is open the
watcher (`run`, started in `boot_engine`) adds up today's P&L of bots 1-4,
each in its own current book (PAPER or LIVE): closed trades plus open positions
at their last price, before charges, the same figure the screens show. The
research desk and replays are not counted.

When the total reaches the target, or falls to minus the stop, every bot gets
the same panic as "Panic all bots" (`StrategyEngine.kill`: open trades squared
off, the LIVE stop cancelled first, the bot HALTED) with a reason starting
`HALT_PREFIX`. Start then refuses for the rest of the day, unless the limits are
changed so the total no longer hits them (`may_restart`).

A third setting, `all_bots_squareoff` ("HH:MM" IST, empty = off, between 09:15 and
15:30), does the same at that time of day: from then on every bot is squared off
and stays stopped for the rest of the day, whatever the P&L (each bot's own
`square_off_time` still applies too). Bookkeeping and the existing kill path only:
nothing here places an order of its own.

**Profit safety net** (`all_bots_trail`, off by default; owner's request): once today's combined P&L has reached
`all_bots_trail_start` (₹5,000), a floor sits at `all_bots_trail_keep` (70) % of the day's best P&L so far
(`peak`); from `all_bots_trail_start2` (₹10,000, 0 = no second step) it keeps `all_bots_trail_keep2` (75) % of
the best. The floor only rises with the best; the P&L falling to it trips the same panic (`kind` "trail"). The
best is kept per IST day in memory (`note_peak`), seeded after a restart from the open P&L log
(`seed_peak`). Backtests keep their own day's best on the replay engine.

**In % of capital** (`all_bots_unit` "PCT", owner's request; "RS" = the ₹ fields, the default): the target, stop
loss and both Profit Arm levels are read from their `*_pct` fields as that % of the practice wallet's money
(`capital`: `PaperWallet.funds`, the money loaded); with no money loaded they are off. The keep % are unchanged.

**Automatic numbers** (`all_bots_trail_mode` "AUTO"; "STEPS" = the numbers typed above, the default; owner's request:
let a good day run as far as it goes, close before it turns into a loss, without having to pick numbers). A usual
good day (`usual_day`) is the median best P&L of the last AUTO_DAYS (10) days that had any P&L, counting only days
that were up at some point; under AUTO_MIN_DAYS (3) such days it is not known yet and the net waits. Then
(`auto_rule`): once today's best reaches AUTO_START_X (2) × it, the day may not end in a loss (the net sits at ₹0);
from AUTO_BIG_X (8) × it, AUTO_BIG_KEEP (50) % of the best is kept. `all_bots_auto_loss` (on by default) adds a loss
quit at AUTO_LOSS_X (4) × it (`auto_loss`; a ₹ stop loss that is tighter still wins). Live, the usual day comes from
the open P&L log (Bots 1-4 added up per minute, `live_usual`, once per IST day); a backtest reads its own earlier
replayed days (ReplaySession keeps each day's best). Sized from the owner's own backtests (Dec 2026, 16 runs, about
300 days): it closed 7 days early, 6 for more and 1 for a little less, and left every other day alone, while tighter
nets (from 1.5 ×, or keeping 25-70 % of the best) cost lakhs against holding to the close (`try_days` repeats that
test on any days).

**Trailing stop on the day's P&L** (`all_bots_tsl`, off by default; owner's request: the per-trade trailing stop, tsl.py, on
the bots' combined day P&L): the stop starts `all_bots_tsl_sl` (₹5,000) under ₹0 and moves `all_bots_tsl_move` (₹1,000,
0 = the step, never more than the step) higher for each full `all_bots_tsl_step` (₹1,000) the day's best P&L gains; it
never moves down (`tsl_level`). The P&L falling to it trips the same panic (`kind` "tsl"). `all_bots_tsl_unit` "PCT" reads
the three numbers as % of capital (the practice wallet's money; none loaded = off), "RS" (default) as ₹. It follows the
same day's best as the safety net (`note_peak` / `seed_peak` live, `_day_peak` in a backtest). `try_tsl` plays it on
past days for the Settings card's chart (read-only).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import re
import statistics

log = logging.getLogger("sma.all_bots_guard")

HALT_PREFIX = "All-bots day"
POLL_SEC = 5.0
MAX_AMOUNT = 1e9


def _amount(value) -> float:
    try:
        out = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(out) or out < 0:
        return 0.0
    return min(out, MAX_AMOUNT)


def capital() -> float:
    """The practice wallet's money loaded (₹), 0 when none. A DB read."""
    try:
        from database import session_factory
        from models import PaperWallet

        with session_factory()() as db:
            row = db.get(PaperWallet, 1)
            return max(0.0, float(row.funds or 0.0)) if row is not None else 0.0
    except Exception:  # noqa: BLE001
        log.exception("all-bots guard: could not read the wallet")
        return 0.0


def in_pct(cfg) -> bool:
    return str(getattr(cfg, "all_bots_unit", "RS") or "RS").upper() == "PCT"


def _pct_amount(cfg, field: str, cap: float | None) -> float:
    """`field`_pct of the capital in ₹ (0 when the % or the capital is 0)."""
    cap = capital() if cap is None else cap
    try:
        pct = float(getattr(cfg, f"{field}_pct", 0) or 0)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(pct) or pct <= 0 or cap <= 0:
        return 0.0
    return round(min(pct, 1000.0) * cap / 100.0, 2)


def level(cfg, field: str, cap: float | None = None) -> float:
    """One level in ₹: the ₹ field, or its % of capital when the unit is PCT."""
    return _pct_amount(cfg, field, cap) if in_pct(cfg) else _amount(getattr(cfg, field, 0))


def limits(cfg, cap: float | None = None, usual: float | None = None) -> tuple[float, float]:
    """(target, stop) in ₹ from bot 1's settings row; 0 = off. With the automatic net and its loss quit on, the stop
    is the tighter of the ₹ stop loss and AUTO_LOSS_X × the usual good day (`usual`)."""
    target, stop = level(cfg, "all_bots_target", cap), level(cfg, "all_bots_stop", cap)
    auto = auto_loss(cfg, usual)
    if auto > 0 and (stop <= 0 or auto < stop):
        stop = auto
    return target, stop


# ---- automatic numbers (all_bots_trail_mode "AUTO")

AUTO_DAYS = 10  # the last days with any P&L that size a usual good day
AUTO_MIN_DAYS = 3  # fewer days that were up at some point = not known yet: the net waits
AUTO_START_X = 2.0  # from 2 × a usual good day the day may not end in a loss
AUTO_BIG_X = 8.0  # from 8 × a usual good day ...
AUTO_BIG_KEEP = 50.0  # ... half of the best is kept
AUTO_LOSS_X = 4.0  # the automatic loss quit: 4 × a usual good day


def auto_mode(cfg) -> bool:
    return str(getattr(cfg, "all_bots_trail_mode", None) or "STEPS").upper() == "AUTO"


def auto_loss_on(cfg) -> bool:
    """The automatic loss quit is on unless switched off (NULL on older rows = on)."""
    return getattr(cfg, "all_bots_auto_loss", None) is not False


def usual_day(bests) -> float | None:
    """A usual good day in ₹: the median of the last AUTO_DAYS day bests (oldest first, days with any P&L) that were
    above 0; None with fewer than AUTO_MIN_DAYS of them."""
    good = sorted(b for b in (float(x) for x in list(bests)[-AUTO_DAYS:]) if math.isfinite(b) and b > 0)
    if len(good) < AUTO_MIN_DAYS:
        return None
    return round(statistics.median(good), 2)


def auto_rule(usual: float | None) -> tuple[float, float, float, float] | None:
    """(start, keep %, start2, keep2 %) of the automatic net for a usual good day; None when it is not known."""
    if not usual or usual <= 0:
        return None
    return round(AUTO_START_X * usual, 2), 0.0, round(AUTO_BIG_X * usual, 2), AUTO_BIG_KEEP


def auto_loss(cfg, usual: float | None) -> float:
    """The automatic loss quit in ₹ (0 = off): needs the net on in automatic mode, its loss quit on and a usual day."""
    if not (bool(getattr(cfg, "all_bots_trail", False)) and auto_mode(cfg) and auto_loss_on(cfg)):
        return 0.0
    return round(AUTO_LOSS_X * usual, 2) if usual and usual > 0 else 0.0


def day_curve_best(curve) -> tuple[float, bool]:
    """(the day's best P&L, never under 0 since the day starts at 0; whether the day had any P&L at all)."""
    values = [float(v or 0.0) for v in curve]
    return round(max([0.0, *values]), 2), any(abs(v) > 1e-9 for v in values)


def day_bests_live(day: dt.date, desks=("1", "2", "3", "4"), limit: int = AUTO_DAYS) -> list[tuple[str, float]]:
    """The last `limit` market days before `day` with any P&L in the open P&L log, Bots 1-4 added up minute by minute
    the way the P&L dashboard adds them: [(day, best)], oldest first. A DB read: call it off the event loop."""
    import open_pnl_log
    import pnl_dashboard

    kept = open_pnl_log.closed_days()  # older days hold only the open trades: not the day's P&L
    seen = sorted({d["day"] for desk in desks for d in open_pnl_log.days(desk, 90)
                   if d["day"] < day.isoformat() and d["day"] in kept}, reverse=True)
    out: list[tuple[str, float]] = []
    for name in seen:
        curves = []
        for desk in desks:
            pts = open_pnl_log.points(name, desk)
            if pts:
                curves.append(pnl_dashboard.day_curve((p["t"], p.get("total_gross")) for p in pts))
        best, active = day_curve_best(pnl_dashboard.add_curves(curves) if curves else [])
        if active:
            out.append((name, best))
            if len(out) >= limit:
                break
    return list(reversed(out))


# The automatic net's usual good day for live trading, worked out once per IST day (the earlier days do not change).
_USUAL: dict = {"day": None, "info": None}


def live_usual(day: dt.date) -> dict:
    """{"usual": ₹ or None, "days": [{"day", "best"}]} for live trading on `day`. Cached per day; never raises."""
    if _USUAL["day"] == day and _USUAL["info"] is not None:
        return _USUAL["info"]
    try:
        bests = day_bests_live(day)
    except Exception:  # noqa: BLE001
        log.exception("all-bots guard: could not read the P&L log for the automatic net")
        return {"usual": None, "days": []}
    info = {"usual": usual_day(b for _, b in bests), "days": [{"day": d, "best": b} for d, b in bests]}
    _USUAL["day"], _USUAL["info"] = day, info
    return info


def usual_today(day: dt.date) -> float | None:
    """The cached usual good day for `day` (None until `live_usual` has worked it out)."""
    info = _USUAL["info"] if _USUAL["day"] == day else None
    return info["usual"] if info else None


def try_days(days: list[dict], auto: bool, steps: tuple[float, float, float, float] | None = None, stop: float = 0.0,
             loss: bool = True, extra: dict | None = None) -> dict:
    """The net played on past days, minute by minute: what each day would have ended at. Read-only.

    `days`: [{"day", "curve": [P&L per minute, closed + open], "times": ["HH:MM" per minute]}], oldest first (a day
    with no P&L at all is skipped). `auto`: the
    automatic numbers, each day sized from the days before it (as live); else `steps` = (start, keep %, start2,
    keep2 %) and `stop` = a ₹ loss quit (0 = none). The first minute at or under the net or the loss quit closes the
    day at that minute's P&L (the live guard looks every 5 s, so a fast fall can close a little lower). `extra`: the
    net's options (`net_extra` / `extra_from`, typed numbers only), read on each minute's time."""
    rows, bests = [], []
    for d in days:
        curve = [float(v or 0.0) for v in d.get("curve") or []]
        day_best, active = day_curve_best(curve)
        if not active:
            continue  # no trade that day: not a day of the bots' P&L
        usual = usual_day(bests) if auto else None
        rule = auto_rule(usual) if auto else steps
        limit = round(AUTO_LOSS_X * usual, 2) if auto and loss and usual else float(stop or 0.0)
        best, result, closed_at, kind, net = 0.0, curve[-1], None, None, None
        clock = [_minute(t) for t in d.get("times") or []]
        ex = extra if extra and not auto else None
        early, strong_m = 0.0, _mins(ex["strong_at"]) if ex else None
        for i, value in enumerate(curve):
            best = max(best, value)
            m = clock[i] if i < len(clock) else None
            if strong_m is not None and m is not None and m < strong_m:
                early = max(early, value)
            net = net_floor(best, rule, ex, dt.time(m // 60, m % 60) if m is not None else None, early)
            if limit > 0 and value <= -limit:
                result, closed_at, kind = value, i, "loss"
                break
            if net is not None and value <= net:
                result, closed_at, kind = value, i, "net"
                break
        times = d.get("times") or []
        if closed_at is not None and closed_at < len(times):
            closed_at = times[closed_at]
        rows.append({
            "day": d.get("day"), "usual": usual, "best": day_best, "low": round(min([0.0, *curve]), 2),
            "close": round(curve[-1], 2), "result": round(result, 2), "closed_at": closed_at, "kind": kind,
            "net": net if kind == "net" else None, "loss": limit if kind == "loss" else None,
        })
        bests.append(day_best)
    judged = [r for r in rows if not auto or r["usual"] is not None]
    hold = round(sum(r["close"] for r in judged), 2)
    with_net = round(sum(r["result"] for r in judged), 2)
    better = sum(1 for r in judged if r["result"] > r["close"] + 0.5)
    worse = sum(1 for r in judged if r["result"] < r["close"] - 0.5)
    return {
        "rows": rows,
        "totals": {"days": len(rows), "judged": len(judged), "waiting": len(rows) - len(judged), "hold": hold,
                   "with_net": with_net, "diff": round(with_net - hold, 2),
                   "closed_early": sum(1 for r in judged if r["kind"]), "better": better, "worse": worse},
    }


# ---- "Find the best numbers" (owner's request): many sets of the net's numbers played on the same past days

#: Keep % of the best to try, and the second step's (only above the first keep).
BEST_KEEPS = (50.0, 60.0, 70.0, 75.0, 80.0, 90.0)
BEST_KEEP2S = (75.0, 80.0, 85.0, 90.0)
#: The start and the loss quit come from the days' own bests / lows at these percentiles, rounded to round amounts.
BEST_LEVEL_PCTS = (20, 35, 50, 65, 80)
#: The second step starts at this many times the first start (or none).
BEST_STEP2_X = (1.5, 2.0, 3.0)
#: The options tried on the best sets found: a time the net waits for, and strong-start days (the best by a time
#: reached a level from the days' own early bests, at these percentiles) with their own keep %.
BEST_FROM = ("10:30", "11:30", "12:30", "13:30")
BEST_STRONG_AT = ("10:00", "10:30", "11:00")
BEST_STRONG_PCTS = (35, 50, 65)
BEST_STRONG_KEEPS = (40.0, 50.0, 60.0, 80.0, 90.0)
#: How many of the best plain sets (per judge) the options are tried on.
BEST_EXTRA_BASES = 10
#: Number sets listed (by the judge), and the fewest days worth searching.
BEST_TOP = 15
BEST_MIN_DAYS = 5
BEST_JUDGES = ("MOST", "SAFEST", "BALANCED")


def _nice(x: float) -> float:
    """A round rupee amount near x (100 / 500 / 1,000 / 5,000 steps by size), never 0 for a non-zero x."""
    a = abs(float(x))
    if a < 1:
        return 0.0
    step = 100 if a < 2_000 else 500 if a < 20_000 else 1_000 if a < 100_000 else 5_000
    return float(max(step, round(a / step) * step))


def _levels(values: list[float]) -> list[float]:
    import numpy as np

    vals = [v for v in values if v > 0]
    if not vals:
        return []
    return sorted({_nice(float(np.percentile(vals, p))) for p in BEST_LEVEL_PCTS} - {0.0})


#: The emergency loss quit sits this far beyond the deepest the days went (the log has one point a minute, the live
#: guard looks every 5 s, so a real dip can go a little deeper than the logged one).
EMERGENCY_X = 1.15


def emergency_quit(days: list[dict]) -> dict | None:
    """A wide loss quit for "Find the best numbers" (owner's request: its best sets often have none): a round amount
    beyond the deepest these days' P&L went, so it closes none of them and only guards a worse day than any seen.
    `tighter` = the days' usual lows as a loss quit on its own: how many days each closed, and what that made or cost
    against holding, i.e. why a tight one is not picked. None when no day went under zero. Read-only."""
    played = []
    for d in days:
        curve = [float(v or 0.0) for v in d.get("curve") or []]
        if day_curve_best(curve)[1]:
            played.append((d.get("day"), curve))
    lows = [(-min([0.0, *curve]), day) for day, curve in played]
    deepest, day = max(lows, key=lambda x: x[0], default=(0.0, None))
    if deepest <= 0:
        return None
    stop = _nice(deepest * EMERGENCY_X)
    while stop <= deepest:
        stop = _nice(stop + 100) if _nice(stop + 100) > stop else stop + 1_000
    hold = sum(curve[-1] for _, curve in played)
    tighter = []
    for level_rs in _levels([low for low, _ in lows]):
        hits = [next((v for v in curve if v <= -level_rs), None) for _, curve in played]
        total = sum(curve[-1] if hit is None else hit for hit, (_, curve) in zip(hits, played))
        if any(hit is not None for hit in hits):
            tighter.append({"stop": level_rs, "closed": sum(1 for hit in hits if hit is not None),
                            "diff": round(total - hold, 2)})
    return {"stop": stop, "deepest": round(-deepest, 2), "day": day, "days": len(played), "tighter": tighter}


def best_numbers(days: list[dict], judge: str = "MOST", options: bool = True) -> dict:
    """Every set of the net's numbers from a grid built on these days (loss quit: none or the days' usual lows; start:
    the days' usual bests; keep %; a second step at 1.5 / 2 / 3 × the start with a higher keep, or none), each played
    on every day minute by minute as `try_days` plays it, against holding to the close. Read-only.

    Picks: MOST = the most P&L; SAFEST = the best worst day (the least lost on the worst day), then the most P&L;
    BALANCED = the most P&L among sets that beat holding overall and in both halves of the days (less likely luck) and
    lose no more on their worst day than holding. Sets that close no day early are left out (they are holding), and
    sets that play out the same are listed once, the simplest first. `rows` = the best BEST_TOP by `judge`. The picks and rows are played again with
    `try_days`, so their figures are exact. `days` as `try_days` takes them. `options` False leaves the net's two
    options (a time it waits for, strong-start days) out: the plain sets only (stock_net.py, much quicker)."""
    import numpy as np

    judge = judge if judge in BEST_JUDGES else "MOST"
    curves = []
    for d in days:
        curve = np.array([float(v or 0.0) for v in d.get("curve") or []], dtype=float)
        if curve.size and np.any(np.abs(curve) > 1e-9):
            curves.append(curve)
    n = len(curves)
    hold_days = np.array([c[-1] for c in curves]) if n else np.zeros(0)
    hold = {"total": round(float(hold_days.sum()), 2), "worst": round(float(hold_days.min()), 2) if n else 0.0,
            "losing_days": int((hold_days < 0).sum())}
    if n < BEST_MIN_DAYS:
        return {"judge": judge, "days": n, "hold": hold, "tried": 0, "rows": [], "picks": {},
                "beats_hold": False, "note": f"Needs at least {BEST_MIN_DAYS} days with P&L; these have {n}."}
    bests = [max(0.0, float(c.max())) for c in curves]
    lows = [-min(0.0, float(c.min())) for c in curves]
    starts = _levels(bests)
    stops = [0.0, *_levels(lows)]
    peaks = [np.maximum.accumulate(np.maximum(c, 0.0)) for c in curves]
    last = [c.size - 1 for c in curves]
    # the first minute at or under the loss quit, per stop and day (the size of the day = never)
    loss_at = {stop: [int(np.argmax(c <= -stop)) if stop > 0 and np.any(c <= -stop) else c.size for c in curves] for stop in stops}
    nets = []
    for start in starts:
        for keep in BEST_KEEPS:
            seconds = [(0.0, keep)] + [(_nice(start * x), k2) for x in BEST_STEP2_X for k2 in BEST_KEEP2S if k2 > keep]
            for start2, keep2 in seconds:
                at = []
                for c, pk in zip(curves, peaks):
                    keep_arr = np.where((start2 > 0) & (pk >= start2), keep2, keep) if start2 > 0 else keep
                    floor = np.where(pk >= start, np.round(pk * keep_arr / 100.0, 2), -np.inf)
                    hit = c <= floor
                    at.append(int(np.argmax(hit)) if hit.any() else c.size)
                nets.append(((start, keep, start2, keep2), at))
    half = n // 2
    hold_first, hold_second = float(hold_days[:half].sum()), float(hold_days[half:].sum())
    scored = []
    for stop in stops:
        losses = loss_at[stop]
        for steps, at in nets:
            hits = [min(a, b) for a, b in zip(at, losses)]
            closed = sum(1 for h, c in zip(hits, curves) if h < c.size)
            if not closed:
                continue  # never switches on: the same as holding, which is the baseline already
            res = np.array([c[h] if h < c.size else c[e] for c, h, e in zip(curves, hits, last)])
            total = float(res.sum())
            worst = float(res.min())
            holds = float(res[:half].sum()) >= hold_first - 0.5 and float(res[half:].sum()) >= hold_second - 0.5
            simple = int(steps[2] > 0) + int(stop > 0)
            scored.append({"stop": stop, "steps": steps, "total": total, "worst": worst, "holds": holds, "closed": closed,
                           "simple": simple, "extra": None})
    if not scored:
        return {"judge": judge, "days": n, "hold": hold, "tried": len(stops) * len(nets), "rows": [], "picks": {},
                "beats_hold": False, "note": "No set of numbers closed any day early on these days."}
    tried = len(stops) * len(nets)

    # The options (a time the net waits for, strong-start days) tried on the best plain sets of each judge.
    clocks = []
    for d in days:
        curve = [float(v or 0.0) for v in d.get("curve") or []]
        if curve and any(abs(v) > 1e-9 for v in curve):
            times = list(d.get("times") or [])
            clocks.append(np.array([(_minute(times[i]) if i < len(times) else None) or 10**6
                                    for i in range(len(curve))], dtype=float))
    timed = any(np.any(ck < 10**6) for ck in clocks)
    if timed and options:
        bases: list[dict] = []
        for judge_ in BEST_JUDGES:
            keyf = (lambda r: (r["worst"], r["total"])) if judge_ == "SAFEST" else (lambda r: (r["holds"], r["total"])) \
                if judge_ == "BALANCED" else (lambda r: (r["total"], r["worst"]))
            for r in sorted(scored, key=keyf, reverse=True)[:BEST_EXTRA_BASES]:
                if r not in bases:
                    bases.append(r)
        froms = [None, *(parse_time(t) for t in BEST_FROM)]
        strongs = [None]
        for at_text in BEST_STRONG_AT:
            at_m = _mins(parse_time(at_text))
            early = [float(np.max(np.where(ck < at_m, c, 0.0))) for c, ck in zip(curves, clocks)]
            vals = [v for v in early if v > 0]
            levels = sorted({_nice(float(np.percentile(vals, p))) for p in BEST_STRONG_PCTS} - {0.0}) if vals else []
            for rs in levels:
                strong_day = [e >= rs for e in early]
                for sk in BEST_STRONG_KEEPS:
                    strongs.append((parse_time(at_text), at_m, rs, sk, strong_day))
        for base in bases:
            start, keep, start2, keep2 = base["steps"]
            floors = []
            for c, pk in zip(curves, peaks):
                keep_arr = np.where((start2 > 0) & (pk >= start2), keep2, keep) if start2 > 0 else np.full(c.size, keep)
                floors.append((pk >= start, np.round(pk * keep_arr / 100.0, 2)))
            losses = loss_at[base["stop"]]
            for t0 in froms:
                t0_m = _mins(t0)
                for strong in strongs:
                    if t0 is None and strong is None:
                        continue  # the plain set, already scored
                    tried += 1
                    hits = []
                    for i, (c, ck, (on, fl)) in enumerate(zip(curves, clocks, floors)):
                        floor = fl
                        if strong is not None and strong[4][i]:
                            floor = np.where(ck >= strong[1], np.round(peaks[i] * strong[3] / 100.0, 2), fl)
                        floor = np.where(on, floor, -np.inf)
                        if t0_m is not None:
                            floor = np.where(ck < t0_m, -np.inf, floor)
                        hit = c <= floor
                        hits.append(min(int(np.argmax(hit)) if hit.any() else c.size, losses[i]))
                    closed = sum(1 for h, c in zip(hits, curves) if h < c.size)
                    if not closed:
                        continue
                    res = np.array([c[h] if h < c.size else c[e] for c, h, e in zip(curves, hits, last)])
                    extra = {"from": t0, "strong_at": strong[0] if strong else None,
                             "strong_rs": strong[2] if strong else 0.0, "strong_keep": strong[3] if strong else 50.0}
                    scored.append({"stop": base["stop"], "steps": base["steps"], "total": float(res.sum()),
                                   "worst": float(res.min()), "closed": closed, "extra": extra,
                                   "holds": float(res[:half].sum()) >= hold_first - 0.5
                                   and float(res[half:].sum()) >= hold_second - 0.5,
                                   "simple": base["simple"] + int(t0 is not None) + int(strong is not None)})

    def exact(r: dict) -> dict:
        start, keep, start2, keep2 = r["steps"]
        ex = r.get("extra")
        played = try_days(days, False, (start, keep, start2, keep2), r["stop"], extra=ex)
        return {"rule": {"stop": r["stop"], "start": start, "keep": keep, "start2": start2, "keep2": keep2,
                         **extra_view(ex)},
                **_played(played["totals"], played["rows"], "with_net"), "holds": r["holds"]}

    out = _best_out(scored, hold, judge, exact)
    return {**out, "days": n, "tried": tried, "options": _options_table(scored, judge, exact) if options else None,
            "emergency": emergency_quit(days),
            "grid": {"stops": stops, "starts": starts, "keeps": list(BEST_KEEPS), "keep2s": list(BEST_KEEP2S),
                     "step2_x": list(BEST_STEP2_X)}}


#: Rows of the options table (the best set's option combinations, best first).
BEST_OPTION_ROWS = 20


def _options_table(scored: list[dict], judge: str, exact) -> dict | None:
    """The options on the best plain set (by `judge`): that set as is, then every combination of "close nothing before"
    and strong-start tried on it, best first, played exactly. None when no options were tried (no times on the days)."""
    rank = (lambda r: (r["worst"], r["total"])) if judge == "SAFEST" else (lambda r: (r["total"], r["worst"]))
    plain = [r for r in scored if not r.get("extra")]
    if not plain:
        return None
    base = max(plain, key=rank)
    same = [r for r in scored if r.get("extra") and r["stop"] == base["stop"] and r["steps"] == base["steps"]]
    if not same:
        return None
    # a combination that plays out exactly like the set as is changes nothing: left out
    rows, seen = [], {(round(base["total"]), round(base["worst"]), base["closed"])}
    for r in sorted(same, key=rank, reverse=True):
        sig = (round(r["total"]), round(r["worst"]), r["closed"])
        if sig in seen:
            continue
        seen.add(sig)
        rows.append(exact(r))
        if len(rows) >= BEST_OPTION_ROWS:
            break
    return {"base": exact(base), "rows": rows, "tried": len(same)}


def _played(totals: dict, rows: list[dict], key: str) -> dict:
    """One set's figures from its exact replay (try_days / try_tsl): the total, the change against holding, the worst
    day, the losing days and the days closed early."""
    results = [row["result"] for row in rows]
    return {"with_net": totals[key], "diff": totals["diff"], "worst": round(min(results), 2) if results else 0.0,
            "losing_days": sum(1 for v in results if v < 0), "closed_early": totals["closed_early"],
            "better": totals["better"], "worse": totals["worse"]}


def _best_out(scored: list[dict], hold: dict, judge: str, exact) -> dict:
    """The three picks and the best BEST_TOP sets by `judge` from `scored` ({total, worst, holds, closed, simple}),
    each played again with `exact` (the slow, exact replay). Shared by the safety net and the day trailing stop."""

    def steady(r: dict) -> bool:
        return r["holds"] and r["worst"] >= hold["worst"] - 0.5 and r["total"] > hold["total"] + 0.5

    def key(judge_: str):
        # ties: the simpler set first
        if judge_ == "SAFEST":
            return lambda r: (r["worst"], r["total"], -r["simple"])
        if judge_ == "BALANCED":
            return lambda r: (steady(r), r["total"], -r["simple"])
        return lambda r: (r["total"], r["worst"], -r["simple"])

    picks: dict[str, dict | None] = {}
    for name in BEST_JUDGES:
        top = max(scored, key=key(name))
        # BALANCED: none when no set beat holding overall and in both halves without a worse worst day
        picks[name] = None if name == "BALANCED" and not steady(top) else exact(top)
    rows, seen = [], set()
    for r in sorted(scored, key=key(judge), reverse=True):
        sig = (round(r["total"]), round(r["worst"]), r["closed"])  # sets that play out the same: the simplest only
        if sig in seen:
            continue
        seen.add(sig)
        rows.append(exact(r))
        if len(rows) >= BEST_TOP:
            break
    return {"judge": judge, "hold": hold, "rows": rows, "picks": picks,
            "beats_hold": max(r["total"] for r in scored) > hold["total"] + 0.5, "note": None}


#: The day trailing stop's search: its numbers from the days' own usual best (as fractions of it) and usual lows.
TSL_SL_X = (0.1, 0.25, 0.5)
TSL_STEP_X = (0.05, 0.1, 0.15, 0.25, 0.4, 0.6)
TSL_MOVE_X = (1.0, 0.75, 0.5, 0.25)


def best_tsl(days: list[dict], judge: str = "MOST") -> dict:
    """Every set of the day trailing stop's numbers from a grid built on these days ("stop starts under ₹0 by": the
    days' usual lows (`_levels`) and TSL_SL_X × the median best; "each time the best gains": TSL_STEP_X × the median
    best; "move the stop up by": TSL_MOVE_X of the step), each played on every day minute by minute as `try_tsl`
    plays it (numpy: each set's first hit per day), against holding to the close. Sets that close no day early are
    left out. Picks and rows as `best_numbers` (`_best_out`), played again with `try_tsl`, so exact. Read-only."""
    import numpy as np

    judge = judge if judge in BEST_JUDGES else "MOST"
    curves = []
    for d in days:
        curve = np.array([float(v or 0.0) for v in d.get("curve") or []], dtype=float)
        if curve.size and np.any(np.abs(curve) > 1e-9):
            curves.append(curve)
    n = len(curves)
    hold_days = np.array([c[-1] for c in curves]) if n else np.zeros(0)
    hold = {"total": round(float(hold_days.sum()), 2), "worst": round(float(hold_days.min()), 2) if n else 0.0,
            "losing_days": int((hold_days < 0).sum())}
    empty = {"judge": judge, "days": n, "hold": hold, "tried": 0, "rows": [], "picks": {}, "beats_hold": False}
    if n < BEST_MIN_DAYS:
        return {**empty, "note": f"Needs at least {BEST_MIN_DAYS} days with P&L; these have {n}."}
    bests = [max(0.0, float(c.max())) for c in curves]
    usual = float(np.median([b for b in bests if b > 0])) if any(b > 0 for b in bests) else 0.0
    lows = [-min(0.0, float(c.min())) for c in curves]
    sls = sorted(set(_levels(lows)) | {_nice(usual * x) for x in TSL_SL_X} - {0.0})
    steps = sorted({_nice(usual * x) for x in TSL_STEP_X} - {0.0})
    if not sls or not steps:
        return {**empty, "note": "These days never went up: there is no best to trail."}
    peaks = [np.maximum.accumulate(np.maximum(c, 0.0)) for c in curves]
    half = n // 2
    hold_first, hold_second = float(hold_days[:half].sum()), float(hold_days[half:].sum())
    scored, tried, sets = [], 0, set()
    for sl in sls:
        for step in steps:
            for mx in TSL_MOVE_X:
                rule = make_tsl(sl, step, _nice(step * mx) if mx < 1 else step)
                if rule is None or rule in sets:
                    continue
                sets.add(rule)
                tried += 1
                res, closed = [], 0
                for c, pk in zip(curves, peaks):
                    level = np.round(-rule[0] + rule[2] * np.floor(pk / rule[1] + 1e-9), 2)
                    hit = c <= level
                    if hit.any():
                        closed += 1
                        res.append(c[int(np.argmax(hit))])
                    else:
                        res.append(c[-1])
                if not closed:
                    continue  # never reached: the same as holding
                res = np.array(res)
                scored.append({"rule": rule, "total": float(res.sum()), "worst": float(res.min()), "closed": closed,
                               "holds": float(res[:half].sum()) >= hold_first - 0.5 and float(res[half:].sum()) >= hold_second - 0.5,
                               "simple": int(rule[2] < rule[1])})
    if not scored:
        return {**empty, "tried": tried, "note": "No set of numbers closed any day early on these days."}

    def exact(r: dict) -> dict:
        played = try_tsl(days, r["rule"])
        return {"rule": dict(zip(("sl", "step", "move"), r["rule"])), **_played(played["totals"], played["rows"], "with_tsl"),
                "holds": r["holds"]}

    out = _best_out(scored, hold, judge, exact)
    return {**out, "days": n, "tried": tried, "grid": {"sls": sls, "steps": steps, "move_x": list(TSL_MOVE_X)}}


EARLIEST, LATEST = dt.time(9, 15), dt.time(15, 30)
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_time(value) -> dt.time | None:
    """'HH:MM' inside the session (09:15-15:30) as a time, else None (off)."""
    match = _HHMM.match(str(value or "").strip())
    if not match:
        return None
    at = dt.time(int(match.group(1)), int(match.group(2)))
    return at if EARLIEST <= at <= LATEST else None


def squareoff_at(cfg) -> dt.time | None:
    return parse_time(getattr(cfg, "all_bots_squareoff", None))


def _pct(value, default: float) -> float:
    try:
        out = float(value if value is not None else default)
    except (TypeError, ValueError):
        return default
    return min(99.0, max(1.0, out)) if math.isfinite(out) else default


def trail_rule(cfg, cap: float | None = None, usual: float | None = None) -> tuple[float, float, float, float] | None:
    """(start, keep %, start2, keep2 %) of the profit safety net, or None when it is off. In automatic mode the
    numbers come from the usual good day (`usual`; None = not known yet, the net waits)."""
    if not bool(getattr(cfg, "all_bots_trail", False)):
        return None
    if auto_mode(cfg):
        return auto_rule(usual)
    if in_pct(cfg):
        cap = capital() if cap is None else cap
        start, start2 = _pct_amount(cfg, "all_bots_trail_start", cap), _pct_amount(cfg, "all_bots_trail_start2", cap)
    else:
        start = _amount(getattr(cfg, "all_bots_trail_start", 5000.0))
        start2 = _amount(getattr(cfg, "all_bots_trail_start2", 0.0))
    if start <= 0:
        return None
    return (start, _pct(getattr(cfg, "all_bots_trail_keep", 70.0), 70.0),
            start2 if start2 > start else 0.0, _pct(getattr(cfg, "all_bots_trail_keep2", 75.0), 75.0))


def trail_floor(peak: float, rule) -> float | None:
    """The safety net for the day's best P&L `peak` (None until the best reaches the start)."""
    if not rule or peak < rule[0]:
        return None
    keep = rule[3] if rule[2] and peak >= rule[2] else rule[1]
    return round(peak * keep / 100.0, 2)


# ---- two options on the typed numbers (owner's request): a time the net waits for, and strong-start days

def net_extra(cfg) -> dict | None:
    """The profit safety net's two options on "My own numbers" (None when neither is set, or in automatic mode):
    `from` = the net closes nothing before this time (the best still counts from the open; the loss quit is not
    held); `strong_at` / `strong_rs` / `strong_keep` = on a day whose best reached `strong_rs` ₹ by `strong_at`, the net
    keeps `strong_keep` % of the best from then on instead of its usual keep %."""
    if auto_mode(cfg):
        return None
    start = parse_time(getattr(cfg, "all_bots_trail_from", None))
    strong_at = parse_time(getattr(cfg, "all_bots_trail_strong_at", None))
    strong_rs = _amount(getattr(cfg, "all_bots_trail_strong_rs", 0.0))
    if not (strong_at and strong_rs > 0):
        strong_at, strong_rs = None, 0.0
    if not start and not strong_at:
        return None
    return {"from": start, "strong_at": strong_at, "strong_rs": strong_rs,
            "strong_keep": _pct(getattr(cfg, "all_bots_trail_strong_keep", 50.0), 50.0)}


def extra_from(start: str | None, strong_at: str | None, strong_rs: float, strong_keep: float) -> dict | None:
    """The same options from typed values (the "Try it" and search routes); None when neither is set."""
    t0, ts = parse_time(start), parse_time(strong_at)
    if not (ts and strong_rs > 0):
        ts, strong_rs = None, 0.0
    if not t0 and not ts:
        return None
    return {"from": t0, "strong_at": ts, "strong_rs": float(strong_rs), "strong_keep": _pct(strong_keep, 50.0)}


def net_floor(peak: float, rule, extra: dict | None, now: dt.time | None, early_best: float | None) -> float | None:
    """The net with its options: None before `from`; on a strong-start day (the best by `strong_at`, `early_best`,
    reached `strong_rs`) the strong keep % from `strong_at` on. Without options the same as `trail_floor`."""
    floor = trail_floor(peak, rule)
    if floor is None or not extra:
        return floor
    if extra["from"] and now is not None and now < extra["from"]:
        return None
    at = extra["strong_at"]
    if at and now is not None and now >= at and (early_best or 0.0) >= extra["strong_rs"]:
        return round(peak * extra["strong_keep"] / 100.0, 2)
    return floor


def extra_view(extra: dict | None) -> dict:
    """The options as the API sends them ("" / 0 = not set)."""
    extra = extra or {}
    fmt = lambda t: t.strftime("%H:%M") if t else ""  # noqa: E731
    return {"from": fmt(extra.get("from")), "strong_at": fmt(extra.get("strong_at")),
            "strong_rs": float(extra.get("strong_rs") or 0.0), "strong_keep": float(extra.get("strong_keep") or 50.0)}


def _minute(text) -> int | None:
    """Minutes since midnight of "HH:MM" (also the end of "YYYY-MM-DDTHH:MM"), else None."""
    raw = str(text or "")
    raw = raw.split("T")[-1][:5]
    m = _HHMM.match(raw)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def _mins(t: dt.time | None) -> int | None:
    return t.hour * 60 + t.minute if t else None


# ---- trailing stop on the day's P&L (all_bots_tsl), like the per-trade trailing stop (tsl.py)

TSL_DEFAULTS = {"sl": 5000.0, "step": 1000.0, "move": 1000.0}


def tsl_unit(cfg) -> str:
    """"RS" (₹, the default) or "PCT" (% of capital) for the trailing stop's three numbers."""
    raw = str(getattr(cfg, "all_bots_tsl_unit", None) or "RS").upper()
    return raw if raw in ("RS", "PCT") else "RS"


def _tsl_number(cfg, name: str) -> float:
    value = getattr(cfg, f"all_bots_tsl_{name}", None)
    return _amount(TSL_DEFAULTS[name] if value is None else value)


def tsl_rule(cfg, cap: float | None = None) -> tuple[float, float, float] | None:
    """(stop ₹ under ₹0 at the start, trail step ₹, move ₹) of the trailing stop on the day's P&L, or None when off.

    With the unit "PCT" the numbers are % of capital (`capital`, read only then; none loaded = off). The move is never
    more than the step (0 = the step), so the stop never sits above the day's best."""
    if not bool(getattr(cfg, "all_bots_tsl", False)):
        return None
    sl, step, move = (_tsl_number(cfg, name) for name in ("sl", "step", "move"))
    if tsl_unit(cfg) == "PCT":
        cap = capital() if cap is None else cap
        if cap <= 0:
            return None
        sl, step, move = (round(min(v, 1000.0) * cap / 100.0, 2) for v in (sl, step, move))
    return make_tsl(sl, step, move)


def make_tsl(sl: float, step: float, move: float = 0.0) -> tuple[float, float, float] | None:
    """A trailing stop rule from ₹ numbers (None unless the stop and the step are above 0)."""
    sl, step, move = _amount(sl), _amount(step), _amount(move)
    if sl <= 0 or step <= 0:
        return None  # a stop at ₹0 would trip before the first trade
    return sl, step, min(move, step) if move > 0 else step


def tsl_level(best: float | None, rule) -> float | None:
    """The trailing stop for the day's best P&L so far: `sl` under ₹0 at the start, `move` higher for each full `step`
    the best has gained (it follows the best, so it never moves down). None when off."""
    if not rule:
        return None
    sl, step, move = rule
    steps = math.floor(max(0.0, float(best or 0.0)) / step + 1e-9)
    return round(-sl + move * steps, 2)


def try_tsl(days: list[dict], rule, chart_day: str | None = None) -> dict:
    """The trailing stop played on past days, minute by minute (read-only): what each day would have ended at.

    `days`: [{"day", "curve": [P&L per minute, closed + open], "times": ["HH:MM" per minute]}], oldest first; a day
    with no P&L at all is skipped. The first minute at or under the stop closes the day at that minute's P&L (the live
    guard looks every 5 s, so a fast fall can close a little lower). `chart` is one day minute by minute (`chart_day`,
    else the last day): the P&L, the stop (none after it closed the day) and the minute it closed."""
    rows, charts = [], {}
    for d in days:
        curve = [float(v or 0.0) for v in d.get("curve") or []]
        day_best, active = day_curve_best(curve)
        if not active:
            continue
        times = list(d.get("times") or [])
        best, hit, stops = 0.0, None, []
        for i, value in enumerate(curve):
            if hit is not None:
                stops.append(None)
                continue
            best = max(best, value)
            level = tsl_level(best, rule)
            stops.append(level)
            if level is not None and value <= level:
                hit = i
        at = times[hit] if hit is not None and hit < len(times) else None
        rows.append({
            "day": d.get("day"), "best": day_best, "low": round(min([0.0, *curve]), 2), "close": round(curve[-1], 2),
            "result": round(curve[hit] if hit is not None else curve[-1], 2), "closed_at": at,
            "kind": "tsl" if hit is not None else None, "stop": stops[hit] if hit is not None else None,
            "stop_at_close": stops[-1] if hit is None and stops else None,
        })
        charts[d.get("day")] = {"day": d.get("day"), "times": times, "pnl": [round(v, 2) for v in curve], "stop": stops,
                                "hit": hit}
    hold = round(sum(r["close"] for r in rows), 2)
    with_tsl = round(sum(r["result"] for r in rows), 2)
    pick = chart_day if chart_day in charts else (rows[-1]["day"] if rows else None)
    return {
        "rows": rows,
        "totals": {"days": len(rows), "hold": hold, "with_tsl": with_tsl, "diff": round(with_tsl - hold, 2),
                   "closed_early": sum(1 for r in rows if r["kind"]),
                   "better": sum(1 for r in rows if r["result"] > r["close"] + 0.5),
                   "worse": sum(1 for r in rows if r["result"] < r["close"] - 0.5)},
        "chart": charts.get(pick),
    }


def verdict(total: float, target: float, stop: float, now: dt.datetime | None = None, at: dt.time | None = None,
            floor: float | None = None, tsl: float | None = None) -> str | None:
    """'time' / 'target' / 'stop' / 'trail' / 'tsl' when a limit has been reached today, else None."""
    if at is not None and now is not None and now.time() >= at:
        return "time"
    if target > 0 and total >= target:
        return "target"
    if stop > 0 and total <= -stop:
        return "stop"
    if floor is not None and total <= floor:
        return "trail"
    if tsl is not None and total <= tsl:
        return "tsl"
    return None


# The day's best combined P&L (live guard), per IST day, memory only.
_PEAK: dict = {"day": None, "peak": None}


def peak_today(day: dt.date) -> float | None:
    return _PEAK["peak"] if _PEAK["day"] == day else None


def note_peak(day: dt.date, amount: float) -> float:
    """Raise today's best to `amount` when higher; returns the best."""
    if _PEAK["day"] != day or _PEAK["peak"] is None:
        _PEAK["day"], _PEAK["peak"] = day, float(amount)
    elif amount > _PEAK["peak"]:
        _PEAK["peak"] = float(amount)
    return _PEAK["peak"]


_EARLY: dict = {"day": None, "best": 0.0, "seeded": False}


def note_early(day: dt.date, amount: float, now: dt.time, at: dt.time | None) -> float:
    """Today's best before the strong-start time `at` (rises only while the clock is before it); returns it."""
    if _EARLY["day"] != day:
        _EARLY.update(day=day, best=0.0, seeded=False)
    if at is not None and now < at:
        _EARLY["best"] = max(_EARLY["best"], float(amount))
    return _EARLY["best"]


def seed_early(day: dt.date, at: dt.time | None, desks=("1", "2", "3", "4")) -> None:
    """After a restart: today's best before `at` from the open P&L log (bots 1-4 added up per minute). Never raises."""
    if at is None or (_EARLY["day"] == day and _EARLY["seeded"]):
        return
    if _EARLY["day"] != day:
        _EARLY.update(day=day, best=0.0, seeded=False)
    _EARLY["seeded"] = True
    try:
        import open_pnl_log

        per_minute: dict[str, float] = {}
        for desk in desks:
            for p in open_pnl_log.points(day.isoformat(), desk):
                per_minute[p["t"]] = per_minute.get(p["t"], 0.0) + float(p.get("total_gross") or 0.0)
    except Exception:  # noqa: BLE001
        log.exception("all-bots guard: could not read today's P&L log")
        return
    at_m = _mins(at)
    early = [v for t, v in per_minute.items() if (_minute(t) or 10**6) < at_m]
    if early:
        _EARLY["best"] = max(_EARLY["best"], max(early))


def early_today(day: dt.date) -> float:
    return _EARLY["best"] if _EARLY["day"] == day else 0.0


def seed_peak(day: dt.date, desks=("1", "2", "3", "4")) -> float | None:
    """After a restart: today's best from the open P&L log (bots 1-4 added up per minute). Never raises."""
    if _PEAK["day"] == day and _PEAK["peak"] is not None:
        return _PEAK["peak"]
    try:
        import open_pnl_log

        per_minute: dict[str, float] = {}
        for desk in desks:
            for p in open_pnl_log.points(day.isoformat(), desk):
                per_minute[p["t"]] = per_minute.get(p["t"], 0.0) + float(p.get("total_gross") or 0.0)
    except Exception:  # noqa: BLE001
        log.exception("all-bots guard: could not read today's P&L log")
        return None
    if per_minute:
        return note_peak(day, max(per_minute.values()))
    return None


def closed_by_bot(engines, net: bool = False) -> dict:
    """Today's closed P&L of each bot, in its current book: before charges, or after with `net`.
    A DB read: call it off the event loop."""
    out = {}
    for engine in engines:
        cfg = engine.load_config()
        mode = (cfg.trading_mode or "PAPER").upper()
        kpis = engine._kpis(mode)  # noqa: SLF001 - the screen's own sum
        out[engine.bot_id] = float(kpis["net"] if net else kpis["actual_gross"])
    return out


def _ist_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))


class PriceMissing(Exception):
    """A held stock has no last price yet (right after a restart): its open P&L is unknown, not ₹0."""


def open_by_bot(engines, net: bool = False, strict: bool = False) -> dict:
    """Open P&L of each bot's held stocks at their last price. On the event loop: _open_pnl moves the focus.

    `strict` (the guard and the P&L alerts) raises PriceMissing when a held stock has no price yet: counted as ₹0,
    a restart in market hours could trip the day target / stop on the closed P&L alone and panic every bot."""
    out = {}
    for engine in engines:
        total = 0.0
        for name in list(engine.positions):
            ltps = getattr(engine, "_ltps", None)
            if strict and ltps is not None and not float(ltps.get(name) or 0.0):
                raise PriceMissing(f"bot {getattr(engine, 'bot_id', '?')}: no price for {name} yet")
            value = engine._open_pnl(name)  # noqa: SLF001
            if value:
                total += float(value["net" if net else "gross"])
        out[engine.bot_id] = total
    return out


def closed_total(engines, net: bool = False) -> float:
    """Today's closed P&L of every bot, each in its current book (a DB read: off the event loop)."""
    return sum(closed_by_bot(engines, net).values())


def open_total(engines, net: bool = False, strict: bool = False) -> float:
    """Open P&L of every held stock at its last price. On the event loop: _open_pnl moves the focus."""
    return sum(open_by_bot(engines, net, strict).values())


def total(engines) -> float:
    return round(closed_total(engines) + open_total(engines), 2)


def is_guard_halt(engine) -> bool:
    return engine.status == "HALTED" and (engine.halt_reason or "").startswith(HALT_PREFIX)


def may_restart(engines, cfg, now: dt.datetime | None = None) -> bool:
    """A bot halted by this guard may start again today only if no limit hits any more."""
    usual = usual_today(now.date()) if now else None
    target, stop = limits(cfg, usual=usual)
    amount = total(engines)
    peak = peak_today(now.date()) if now else None
    best = max(peak or amount, amount)
    floor = net_floor(best, trail_rule(cfg, usual=usual), net_extra(cfg), now.time() if now else None,
                      early_today(now.date()) if now else 0.0)
    return verdict(amount, target, stop, now, squareoff_at(cfg), floor, tsl_level(best, tsl_rule(cfg))) is None


def auto_note(cfg, kind: str | None, stop: float, usual: float | None) -> str:
    """Why an automatic limit tripped, in plain words ("" for the numbers typed)."""
    if not usual or not auto_mode(cfg):
        return ""
    if kind == "trail":
        return f"automatic net: a usual good day is ₹{usual:,.0f}"
    if kind == "stop" and stop and abs(stop - auto_loss(cfg, usual)) < 0.01:
        return f"automatic loss quit: {AUTO_LOSS_X:g} × a usual good day of ₹{usual:,.0f}"
    return ""


async def trip(engines, kind: str, amount: float, target: float, stop: float, at: dt.time | None = None,
               floor: float | None = None, peak: float | None = None, note: str = "", tsl: float | None = None) -> str:
    """Panic every bot. Returns the reason given to each."""
    why = f"; {note}" if note else ""
    if kind == "trail":
        reason = (f"{HALT_PREFIX} profit safety net hit: P&L ₹{amount:,.2f} fell to the net ₹{(floor or 0):,.2f}"
                  f" (best today ₹{(peak or 0):,.2f}{why}) — every bot squared off")
    elif kind == "tsl":
        reason = (f"{HALT_PREFIX} trailing stop hit: P&L ₹{amount:,.2f} fell to the trailing stop ₹{(tsl or 0):,.2f}"
                  f" (best today ₹{(peak or 0):,.2f}) — every bot squared off")
    elif kind == "time":
        when = at.strftime("%H:%M") if at else "?"
        reason = f"{HALT_PREFIX} square-off time {when} reached: P&L ₹{amount:,.2f} — every bot squared off"
    else:
        limit = target if kind == "target" else -stop
        word = "target" if kind == "target" else "stop loss"
        reason = f"{HALT_PREFIX} {word} hit: P&L ₹{amount:,.2f} (limit ₹{limit:,.2f}{why}) — every bot squared off"
    todo = [eng for eng in engines if not (is_guard_halt(eng) and not eng.positions)]
    # Every bot at once, like "Panic all bots": one after another, the last bot's exits waited for every other
    # bot's stop cancels, exits and fill waits while the loss kept running.
    results = await asyncio.gather(*(eng.kill(reason) for eng in todo), return_exceptions=True)
    for eng, result in zip(todo, results):
        if isinstance(result, BaseException):  # one bot's failure must not leave the others running
            log.error("all-bots guard: kill failed on bot %s: %r", getattr(eng, "bot_id", "?"), result)
    return reason


async def run(engines_fn, config_fn, is_open_fn, poll: float = POLL_SEC, now_fn=None) -> None:
    """Watch the day's total and the clock while the market is open; trip once a limit is reached."""
    while True:
        try:
            if is_open_fn():
                cfg = config_fn()
                cap = await asyncio.to_thread(capital) if in_pct(cfg) or tsl_unit(cfg) == "PCT" else 0.0
                usual = None
                if auto_mode(cfg) and bool(getattr(cfg, "all_bots_trail", False)):
                    today = (now_fn() if now_fn else _ist_now()).date()
                    usual = usual_today(today)
                    if usual is None and _USUAL["day"] != today:
                        usual = (await asyncio.to_thread(live_usual, today))["usual"]
                target, stop = limits(cfg, cap, usual)
                at = squareoff_at(cfg)
                rule = trail_rule(cfg, cap, usual)
                trailing = tsl_rule(cfg, cap)
                floor = peak = tsl = None
                if target > 0 or stop > 0 or at is not None or rule or trailing:
                    engines = list(engines_fn())
                    closed = await asyncio.to_thread(closed_total, engines)
                    try:
                        amount = round(closed + open_total(engines, strict=True), 2)
                        now = now_fn() if now_fn else _ist_now()
                        if (rule or trailing) and _PEAK["day"] != now.date():
                            await asyncio.to_thread(seed_peak, now.date())
                        peak = note_peak(now.date(), amount)
                        extra = net_extra(cfg) if rule else None
                        early = 0.0
                        if extra and extra["strong_at"]:
                            await asyncio.to_thread(seed_early, now.date(), extra["strong_at"])
                            early = note_early(now.date(), amount, now.time(), extra["strong_at"])
                        floor = net_floor(peak, rule, extra, now.time(), early)
                        tsl = tsl_level(peak, trailing)
                        kind = verdict(amount, target, stop, now_fn() if now_fn else None, at, floor, tsl)
                    except PriceMissing as exc:
                        # The P&L is not known this pass: only the time of day can trip.
                        log.info("all-bots guard: %s; P&L limits not judged this pass", exc)
                        amount = round(closed, 2)
                        kind = verdict(amount, 0.0, 0.0, now_fn() if now_fn else None, at)
                    if kind and any(not is_guard_halt(eng) or eng.positions for eng in engines):
                        reason = await trip(engines, kind, amount, target, stop, at, floor, peak,
                                            auto_note(cfg, kind, stop, usual), tsl)
                        log.warning("all-bots guard tripped: %s", reason)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("all-bots guard pass failed")
        await asyncio.sleep(poll)
