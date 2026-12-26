"""Price moves one way (read-only; the Scalp page's "One-sided" tab, "Price moves one way").

The owner's meaning of a one-sided market: the price keeps going up, or keeps going down, for the whole day. (The tab's
other half, `one_sided.py`, reads which side holds the waiting orders, and those often point nowhere: ADANIENSOL on
14 Dec had 96 % buyers waiting and still fell.) Judged on the prices of the saved Most active scans (`scan_history`,
kind `active`), one scan about every `STEP_MIN` minutes:

* the move from the day's first scan to its last (live: to the latest scan) is at least `min_move` %;
* the biggest move back against it on the way (`read`: from the best price so far) is at most `max_back` % of that move.

Prices between two scans are not seen, so a quick spike can be missed. A day is judged only when its scans cover it (the
first by `START_BY`, the last from the close, `CLOSE_FROM`); a holiday (hardly any price changed, `pressure_study.frozen`)
is left out. No Groww call, no order, nothing in the strategy reads it.
"""
from __future__ import annotations

import datetime as dt
import math
import threading

from active_study import CLOSE_FROM, IST, MAX_DAYS, MIN_DAYS, _clock, _f
from one_sided import _in_session, _minute
from pressure_study import FROZEN_SHARE

DEFAULT_MOVE = 1.5        # % from the first scan to the last
DEFAULT_BACK = 33.0       # biggest move back, % of that move
STEP_MIN = 4              # scans closer together than this are thinned, so days scanned every minute compare with others
START_BY = 9 * 60 + 45    # a day (or a stock) first scanned later than this is not a whole day
CLOSE_MIN = CLOSE_FROM.hour * 60 + CLOSE_FROM.minute
LIVE_FROM_MIN = 45        # live: at least this many minutes of prices before a stock is called one-way
MIN_READS = 6
PATH_POINTS = 40          # points of the small price line sent per row
KEEP_DAYS = MAX_DAYS + 2

# "How long should I wait?" (owner's question): measured on 80 days of 220 stocks' real candles (28 Aug to 24 Dec 2026),
# prices every 5 minutes, for stocks one way so far by the page's own rule (1.5 %, 33 % given back). A reversal = the
# price later loses half of the move it had made since the open, before 15:15.
# (candles waited, % that reversed later, average % the price still went the same way to 15:15)
WAIT = ((3, 48, 0.11), (6, 42, 0.16), (9, 37, 0.18), (12, 33, 0.15), (15, 29, 0.16), (18, 26, 0.19), (21, 24, 0.16),
        (24, 21, 0.17), (27, 18, 0.16), (31, 16, 0.13), (36, 13, 0.10), (45, 9, 0.03), (57, 3, 0.04))
WAIT_DAYS, WAIT_STOCKS = 80, 220
# The same reversal for one stock: a logistic fit on its move, the share given back and the hours left. Fitted on the
# first half of those days, it was right on the second half (said 25 %, 25.5 % reversed; said 12 %, 13 %).
TURN = (-2.1529, -1.7564, 1.0815, 0.7683, 0.3428, 0.4177)
TURN_FROM, TURN_TO = 9 * 60 + 30, 14 * 60 + 50

_lock = threading.Lock()
_days: dict[str, tuple[tuple, dict]] = {}   # day -> (run ids read, series)
_runs: dict[int, list[tuple]] = {}          # the newest day's scans already read (run id -> rows cut down)


def thin(metas: list[dict]) -> list[dict]:
    """The day's in-session scans at least STEP_MIN apart, plus the last one."""
    out: list[dict] = []
    last = None
    metas = [m for m in sorted(metas, key=lambda m: m.get("as_of") or "") if _in_session(m)]
    for meta in metas:
        at = _minute(_clock(meta.get("as_of")))
        if last is None or at - last >= STEP_MIN:
            out.append(meta)
            last = at
    if metas and out[-1] is not metas[-1]:
        out.append(metas[-1])
    return out


def _cut(run: dict | None, meta: dict) -> list[tuple]:
    """One scan's rows as (symbol, minute, price, money traded, volume vs usual)."""
    start = _clock(meta.get("as_of"))
    out = []
    for row in (run or {}).get("rows") or []:
        price = _f(row.get("ltp"))
        if row.get("symbol") and price and price > 0:
            t = (_clock(row.get("read_at")) if row.get("read_at") else None) or start
            out.append((row["symbol"], _minute(t), price, _f(row.get("value_cr")), _f(row.get("rvol"))))
    return out


def day_series(day: str, history, newest: bool = False) -> dict:
    """symbol -> {"t": minutes, "p": prices, "value_cr", "rvol"} over the day's thinned scans. Cached until a scan of
    that day is added."""
    metas = thin(history.runs(day, "active"))
    ids = tuple(m["id"] for m in metas)
    with _lock:
        hit = _days.get(day)
        if hit and hit[0] == ids:
            return hit[1]
        known = {i: _runs[i] for i in ids if i in _runs}
    out: dict[str, dict] = {}
    read: dict[int, list[tuple]] = {}
    for meta in metas:
        rows = known.get(meta["id"])
        if rows is None:
            rows = _cut(history.get(meta["id"]), meta)
        read[meta["id"]] = rows
        for symbol, minute, price, value, rvol in rows:
            seq = out.setdefault(symbol, {"t": [], "p": [], "value_cr": None, "rvol": None})
            if seq["t"] and seq["t"][-1] >= minute:
                continue
            seq["t"].append(minute)
            seq["p"].append(price)
            seq["value_cr"], seq["rvol"] = value, rvol
    with _lock:
        if newest:
            _runs.clear()
            _runs.update(read)
        _days[day] = (ids, out)
        for old in sorted(_days)[:-KEEP_DAYS]:
            del _days[old]
    return out


def closed_market(series: dict) -> bool:
    """A holiday: hardly any stock's price changed over the day's scans (`pressure_study.frozen`'s rule)."""
    long = [s["p"] for s in series.values() if len(s["p"]) >= 3]
    return len(long) >= 5 and sum(1 for p in long if len(set(p)) > 1) / len(long) < FROZEN_SHARE


def is_holiday(day: str, history=None) -> bool:
    """True when that day's saved scans show a closed market. Blocking."""
    if history is None:
        import scan_history as history  # noqa: PLC0415
    return closed_market(day_series(day, history, newest=True))


def _hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def read(times: list[int], prices: list[float]) -> dict | None:
    """The move from the first price to the last and the biggest move back against it on the way (% of the first
    price), with when it bottomed out. None without two different prices."""
    if len(prices) < 2 or prices[0] <= 0 or prices[-1] == prices[0]:
        return None
    first = prices[0]
    sign = 1 if prices[-1] > first else -1
    best, back, back_at = first, 0.0, None
    for t, p in zip(times, prices):
        if (p - best) * sign > 0:
            best = p
        elif (best - p) * sign > back:
            back, back_at = (best - p) * sign, t
    move = abs(prices[-1] - first)
    return {
        "side": "UP" if sign > 0 else "DOWN", "move_pct": round(move / first * 100 * sign, 3),
        "back_pct": round(back / first * 100, 3), "back_share": round(back / move * 100, 1),
        "back_at": _hhmm(back_at) if back_at is not None else None,
    }


def turn_chance(move_pct: float, back_share: float, minute: int) -> int | None:
    """How likely (%) a stock that has gone one way so far reverses before 15:15: loses half of its move since the
    open. None outside the times and moves it was measured on."""
    move = abs(move_pct)
    if not TURN_FROM <= minute <= TURN_TO or move < 0.5 or not 0 <= back_share <= 60:
        return None
    m, left = math.log(min(move, 6.0)), math.log((15 * 60 + 15 - minute) / 60)
    z = sum(w * x for w, x in zip(TURN, (1.0, m, back_share / 100, left, left * left, m * left)))
    return round(100 / (1 + math.exp(-z)))


def wait_table() -> dict:
    return {"days": WAIT_DAYS, "stocks": WAIT_STOCKS,
            "rows": [{"candles": n, "at": _hhmm(9 * 60 + 15 + 5 * n), "reversed_pct": r, "left_pct": left} for n, r, left in WAIT]}


def _passes(got: dict | None, min_move: float, max_back: float) -> bool:
    return got is not None and abs(got["move_pct"]) >= min_move and got["back_share"] <= max_back


def _path(prices: list[float]) -> list[float]:
    if len(prices) <= PATH_POINTS:
        return list(prices)
    step = (len(prices) - 1) / (PATH_POINTS - 1)
    return [prices[round(i * step)] for i in range(PATH_POINTS)]


def _row(symbol: str, seq: dict, got: dict) -> dict:
    return {
        "symbol": symbol, **got, "from_at": _hhmm(seq["t"][0]), "to_at": _hhmm(seq["t"][-1]),
        "first_price": seq["p"][0], "last_price": seq["p"][-1], "value_cr": seq["value_cr"], "rvol": seq["rvol"],
        "path": _path(seq["p"]),
    }


def _limits(min_move: float, max_back: float) -> tuple[float, float]:
    return max(0.1, min(20.0, float(min_move))), max(0.0, min(100.0, float(max_back)))


def live(day: str | None = None, min_move: float = DEFAULT_MOVE, max_back: float = DEFAULT_BACK, history=None) -> dict:
    """The stocks whose price has gone one way so far today, biggest move first. Blocking."""
    if history is None:
        import scan_history as history  # noqa: PLC0415
    min_move, max_back = _limits(min_move, max_back)
    day = day or dt.datetime.now(IST).date().isoformat()
    series = day_series(day, history, newest=True)
    out = {"day": day, "min_move": min_move, "max_back": max_back, "rows": [], "stocks": 0, "from_at": None,
           "to_at": None, "late_start": False, "note": None, "wait": wait_table()}
    if not series:
        out["note"] = "No Most active scan is saved for today yet, so there are no prices to follow."
        return out
    start, end = min(s["t"][0] for s in series.values()), max(s["t"][-1] for s in series.values())
    out.update(from_at=_hhmm(start), to_at=_hhmm(end), late_start=start > START_BY)
    if closed_market(series):
        out["note"] = "No stock's price is changing, so the market looks closed today (a holiday)."
        return out
    # A stock counts when it was read from near the start of today's scans up to about now.
    judged = {k: s for k, s in series.items() if len(s["p"]) >= MIN_READS and s["t"][0] <= max(START_BY, start + 15)
              and s["t"][-1] >= end - 30 and s["t"][-1] - s["t"][0] >= LIVE_FROM_MIN}
    out["stocks"] = len(judged)
    if not judged:
        out["note"] = (f"Too early: a stock needs {LIVE_FROM_MIN} minutes and {MIN_READS} scans of prices first "
                       f"(today's scans run from {_hhmm(start)} to {_hhmm(end)}).")
        return out
    for symbol, seq in judged.items():
        got = read(seq["t"], seq["p"])
        if _passes(got, min_move, max_back):
            # Counted from the first scan: when that was late, the move since the open is not known.
            chance = None if out["late_start"] else turn_chance(got["move_pct"], got["back_share"], seq["t"][-1])
            out["rows"].append({**_row(symbol, seq, got), "turn_pct": chance})
    out["rows"].sort(key=lambda r: -abs(r["move_pct"]))
    return out


def _whole(seq: dict) -> bool:
    return len(seq["p"]) >= MIN_READS and seq["t"][0] <= START_BY and seq["t"][-1] >= CLOSE_MIN


def past(days: int = 10, min_move: float = DEFAULT_MOVE, max_back: float = DEFAULT_BACK, day: str | None = None,
         history=None) -> dict:
    """The stocks whose price went one way all day on the last `days` saved days (or one `day`), and what they did on
    the next judged day (from this day's last scan to that one's, signed this day's way). Blocking."""
    if history is None:
        import scan_history as history  # noqa: PLC0415
    min_move, max_back = _limits(min_move, max_back)
    days = max(MIN_DAYS, min(MAX_DAYS, int(days)))
    listed = sorted(d["day"] for d in history.days("active", limit=MAX_DAYS + 1))
    wanted = [d for d in listed if d == day] if day else listed[-days:]
    after = [d for d in listed if wanted and d > wanted[-1]][:3]  # the last day's next day may be a holiday
    whole: dict[str, dict] = {}
    left_out = []
    for d in wanted + after:
        series = day_series(d, history)
        why = None
        if not series:
            why = "no scan while the market was open"
        elif closed_market(series):
            why = "the market was closed"
        elif not any(_whole(s) for s in series.values()):
            start, end = min(s["t"][0] for s in series.values()), max(s["t"][-1] for s in series.values())
            why = f"its scans only run from {_hhmm(start)} to {_hhmm(end)}"
        if why is None:
            whole[d] = series
        elif d in wanted:
            left_out.append({"day": d, "why": why})
    judged_days = sorted(whole)
    rows, used = [], []
    for d in (x for x in wanted if x in whole):
        nxt = next((x for x in judged_days if x > d), None)
        # Only the next saved trading day counts: a day in between that could not be judged leaves it unknown.
        gap = [x for x in listed if nxt and d < x < nxt and not closed_market(day_series(x, history))
               and day_series(x, history)]
        nxt = None if gap else nxt
        stocks, up, down = 0, 0, 0
        for symbol, seq in whole[d].items():
            if not _whole(seq):
                continue
            stocks += 1
            got = read(seq["t"], seq["p"])
            if not _passes(got, min_move, max_back):
                continue
            up, down = up + (got["side"] == "UP"), down + (got["side"] == "DOWN")
            follow = whole[nxt].get(symbol) if nxt else None
            sign = 1 if got["side"] == "UP" else -1
            rows.append({
                "day": d, **_row(symbol, seq, got), "next_day": nxt if follow and _whole(follow) else None,
                "next_day_pct": round((follow["p"][-1] / seq["p"][-1] - 1) * 100 * sign, 3)
                if follow and _whole(follow) else None,
            })
        used.append({"day": d, "stocks": stocks, "up": up, "down": down})
    rows.sort(key=lambda r: (r["day"], abs(r["move_pct"])), reverse=True)
    return {"days": used, "left_out": left_out, "min_move": min_move, "max_back": max_back, "rows": rows,
            "answer": _answer(rows, used, min_move, max_back)}


def _answer(rows: list[dict], used: list[dict], min_move: float, max_back: float) -> list[str]:
    if not used:
        return ["No saved day could be judged: a day needs Most active scans from the open to the close."]
    n = len(used)
    many = f"{n} day{'s' if n != 1 else ''}"
    if not rows:
        return [f"No stock moved {min_move:g}% or more one way with at most {max_back:g}% of it given back, over {many}."]
    up = sum(u["up"] for u in used)
    lines = [f"Over {many}: {up} up and {len(rows) - up} down, about {len(rows) / n:.0f} stocks a day of "
             f"{round(sum(u['stocks'] for u in used) / n)} read."]
    for side, word in (("UP", "rose"), ("DOWN", "fell")):
        mine = [r["next_day_pct"] for r in rows if r["side"] == side and r["next_day_pct"] is not None]
        if mine:
            kept = sum(1 for m in mine if m > 0)
            lines.append(f"The next day, {kept} of the {len(mine)} stocks that {word} all day kept going the same way "
                         f"({kept / len(mine) * 100:.0f}%), on average {sum(mine) / len(mine):+.2f}% that way.")
    return lines
