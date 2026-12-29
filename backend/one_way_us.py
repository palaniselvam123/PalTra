"""Price moves one way, for US stocks (read-only; the Scalp page's "One-sided" tab, Market: US stocks).

The same rule as `one_way.py` (`read`: moved at least `min_move` % from the first price to the last, the biggest move
back at most `max_back` % of that move), but there are no saved US scans, so the prices come from Alpaca's 1-minute
candles (`us_tape.reader`, the US Trend quality scan's reader and day cache): the day's open, then the close of every
`STEP_MIN` minutes to the last one. New York's regular session, holidays and early closes from `us_market`.

A pass (`Pass`) reads the stocks once and keeps each day's prices in memory, so the filters answer without reading
again. `live` reads the current session (before the open or on a holiday: the last one that opened); `past` the last
finished days, each with what the stock did on the next trading day. Times are given in IST.

No order, no alert, nothing armed, and nothing in the strategy reads it. The NSE half's "how many candles to wait" and
reversal chance were measured on NSE stocks, so they are not given here.
"""
from __future__ import annotations

import asyncio
import datetime as dt
from array import array

import one_way
import session_clock
from app.services import us_market

STEP_MIN = 5
OPEN_MIN = us_market.OPEN.hour * 60 + us_market.OPEN.minute
EDGE_MIN = 15             # a whole day: first price this soon after the open, last this close to the close
STALE_MIN = 30            # live: a stock whose last price is this much older than the others' is not judged
RVOL_DAYS = 12            # live: calendar days read before the day, for "volume vs usual"
RVOL_MIN_DAYS = 2
MAX_DAYS = 30
PARALLEL = 3
FAIL_LIMIT = 5            # a pass that cannot read its first stocks stops and says why
SPLIT_JUMP = 0.4          # an overnight change this big is a split, not a move (Alpaca's candles are unadjusted)


def trading_days(last: dt.date, count: int) -> list[dt.date]:
    """The `count` trading days up to and including `last`, oldest first."""
    out: list[dt.date] = []
    day = last
    while len(out) < count:
        if us_market.is_trading_day(day):
            out.append(day)
        day -= dt.timedelta(days=1)
    return out[::-1]


def live_day(now: dt.datetime) -> dt.date:
    """The session to follow: today once it has opened, else the last one before."""
    if us_market.is_trading_day(now.date()) and now.time() >= us_market.OPEN:
        return now.date()
    return trading_days(now.date() - dt.timedelta(days=1), 1)[0]


def finished_day(now: dt.datetime) -> dt.date:
    """The last session that has closed."""
    today = now.date()
    if us_market.is_trading_day(today) and now.time() >= us_market.close_time(today):
        return today
    return trading_days(today - dt.timedelta(days=1), 1)[0]


def by_day(tape) -> dict[dt.date, dict]:
    """New York day -> {"t": minutes, "p": prices, "volume", "value_m"} from a 1-minute tape (`us_tape`'s shape: regular
    session, volume a running day total). Times are minutes of the New York day."""
    out: dict[dt.date, dict] = {}
    if tape is None or not len(tape):
        return out
    with session_clock.use(session_clock.US):
        ts = tape["ts"].to_numpy(dtype="int64")
        local = ts + session_clock.offset(ts)
    days, minutes = local // 86_400, local % 86_400 // 60
    opens, closes = tape["open"].to_numpy(dtype=float), tape["close"].to_numpy(dtype=float)
    total = tape["volume"].to_numpy(dtype=float)
    cuts = [0, *[i for i in range(1, len(days)) if days[i] != days[i - 1]], len(days)]
    for a, b in zip(cuts, cuts[1:]):
        t, p = array("i", [int(minutes[a])]), array("d", [float(opens[a])])
        for i in range(a, b):
            end = int(minutes[i]) + 1  # the minute the candle closed
            # The last candle of each STEP_MIN block, so a missing minute only moves the price a little earlier.
            if i + 1 == b or (int(minutes[i + 1])) // STEP_MIN != int(minutes[i]) // STEP_MIN:
                t.append(end)
                p.append(float(closes[i]))
        value = float(total[a]) * float(closes[a]) + sum(
            max(0.0, float(total[i] - total[i - 1])) * float(closes[i]) for i in range(a + 1, b))
        out[dt.date(1970, 1, 1) + dt.timedelta(days=int(days[a]))] = {
            "t": t, "p": p, "volume": float(total[b - 1]), "value_m": round(value / 1e6, 1), "value_cr": None, "rvol": None}
    return out


def volume_vs_usual(tape, day: dt.date, minute: int) -> float | None:
    """The day's volume by `minute` against the average of the earlier days in the tape by the same minute."""
    with session_clock.use(session_clock.US):
        ts = tape["ts"].to_numpy(dtype="int64")
        local = ts + session_clock.offset(ts)
    days, minutes, total = local // 86_400, local % 86_400 // 60, tape["volume"].to_numpy(dtype=float)
    today = (day - dt.date(1970, 1, 1)).days
    soon = minutes < minute
    now = total[(days == today) & soon]
    before = [float(total[(days == d) & soon].max()) for d in sorted({int(x) for x in days if x < today})
              if ((days == d) & soon).any()]
    before = [v for v in before if v > 0]
    if not len(now) or len(before) < RVOL_MIN_DAYS:
        return None
    return round(float(now.max()) / (sum(before) / len(before)), 2)


class Pass:
    """One read of the stocks' prices (`kind` live | past). The last finished read stays while a new one runs."""

    def __init__(self, kind: str, tape_of, clock=us_market.et_now):
        self.kind, self._tape_of, self._clock = kind, tape_of, clock
        self._task: asyncio.Task | None = None
        self._running = False
        self.done = self.total = self.failed = 0
        self.error: str | None = None
        self.note: str | None = None
        self.result: dict | None = None  # {"as_of", "days", "asked", "failed", "series": {day: {symbol: seq}}}

    def snapshot(self) -> dict:
        got = self.result or {}
        return {"running": self._running, "done": self.done, "total": self.total, "error": self.error,
                "stopped": self.note, "as_of": got.get("as_of"), "asked": got.get("asked", 0),
                "failed": got.get("failed", 0)}

    def start(self, names: list[str], days: int = 1) -> dict:
        if self._running:
            return self.snapshot()
        now = us_market.to_et(self._clock())
        if self.kind == "live":
            wanted = [live_day(now)]
            first, last = wanted[0] - dt.timedelta(days=RVOL_DAYS), wanted[0]
        else:
            wanted = trading_days(finished_day(now), max(1, min(MAX_DAYS, int(days))))
            first, last = wanted[0], wanted[-1]
        self._running, self.done, self.total, self.failed = True, 0, len(names), 0
        self.error = self.note = None
        self._task = asyncio.create_task(self._run(list(names), wanted, first, last, now))
        return self.snapshot()

    def stop(self, note: str) -> None:
        if self._running and self._task:
            self.note = note
            self._task.cancel()

    async def _run(self, names, wanted, first, last, now) -> None:
        series: dict[dt.date, dict] = {d: {} for d in wanted}
        queue = list(reversed(names))
        last_error = ""

        def cut(tape):
            got = by_day(tape)
            if self.kind == "live" and wanted[0] in got:
                got[wanted[0]]["rvol"] = volume_vs_usual(tape, wanted[0], got[wanted[0]]["t"][-1])
            return got

        async def worker():
            nonlocal last_error
            while queue:
                symbol = queue.pop()
                try:
                    got = await asyncio.to_thread(cut, await self._tape_of(symbol, first, last))
                    for d in wanted:
                        if d in got:
                            series[d][symbol] = got[d]
                except Exception as exc:  # noqa: BLE001 - one stock's failure never ends the pass
                    self.failed += 1
                    last_error = str(exc) or type(exc).__name__
                    if self.failed >= FAIL_LIMIT and self.failed == self.done + 1:
                        queue.clear()
                self.done += 1

        workers = [asyncio.create_task(worker()) for _ in range(PARALLEL)]
        try:
            await asyncio.gather(*workers)
            if self.failed and self.failed == self.done:
                self.error = f"No stock could be read: {last_error}"
                return
            self.result = {"as_of": now.astimezone(us_market.IST).isoformat(timespec="seconds"), "days": wanted,
                           "asked": len(names), "failed": self.failed, "series": series}
        except asyncio.CancelledError:
            for w in workers:
                w.cancel()
            self.note = self.note or "Stopped."
        finally:
            self._running = False


def _ist(day: dt.date, minute: int | None) -> str | None:
    if minute is None:
        return None
    at = dt.datetime.combine(day, dt.time(0), tzinfo=us_market.ET).replace(hour=minute // 60, minute=minute % 60)
    return at.astimezone(us_market.IST).strftime("%H:%M")


def _row(day: dt.date, symbol: str, seq: dict, got: dict) -> dict:
    back = got["back_at"]
    minute = int(back[:2]) * 60 + int(back[3:]) if back else None
    return {**one_way._row(symbol, seq, got), "value_m": seq["value_m"], "from_at": _ist(day, seq["t"][0]),
            "to_at": _ist(day, seq["t"][-1]), "back_at": _ist(day, minute)}


def live(result: dict | None, min_move: float, max_back: float) -> dict:
    """The stocks that have gone one way so far in the session read, biggest move first."""
    min_move, max_back = one_way._limits(min_move, max_back)
    out = {"day": None, "min_move": min_move, "max_back": max_back, "rows": [], "stocks": 0, "from_at": None,
           "to_at": None, "late_start": False, "note": None}
    if result is None:
        out["note"] = "US prices have not been read yet. Press Scan now: it takes a minute or two."
        return out
    day = result["days"][0]
    out["day"] = day.isoformat()
    series = result["series"].get(day) or {}
    if not series:
        out["note"] = f"No US prices for {day.isoformat()} yet."
        return out
    end = max(s["t"][-1] for s in series.values())
    out.update(from_at=_ist(day, OPEN_MIN), to_at=_ist(day, end))
    judged = {k: s for k, s in series.items() if len(s["p"]) >= one_way.MIN_READS and s["t"][0] <= OPEN_MIN + EDGE_MIN
              and s["t"][-1] >= end - STALE_MIN and s["t"][-1] - s["t"][0] >= one_way.LIVE_FROM_MIN}
    out["stocks"] = len(judged)
    if not judged:
        out["note"] = (f"Too early: a stock needs {one_way.LIVE_FROM_MIN} minutes of prices first, so scan again after "
                       f"{_ist(day, OPEN_MIN + one_way.LIVE_FROM_MIN)} IST.")
        return out
    for symbol, seq in judged.items():
        got = one_way.read(seq["t"], seq["p"])
        if one_way._passes(got, min_move, max_back):
            out["rows"].append(_row(day, symbol, seq, got))
    out["rows"].sort(key=lambda r: (-abs(r["move_pct"]), r["symbol"]))
    return out


def _whole(day: dt.date, seq: dict | None) -> bool:
    close = us_market.close_time(day)
    return bool(seq) and len(seq["p"]) >= one_way.MIN_READS and seq["t"][0] <= OPEN_MIN + EDGE_MIN \
        and seq["t"][-1] >= close.hour * 60 + close.minute - EDGE_MIN


def past(result: dict | None, min_move: float, max_back: float, day: str | None = None) -> dict:
    """The stocks that went one way all day on each day read, and the move to the next trading day's close, signed
    this day's way."""
    min_move, max_back = one_way._limits(min_move, max_back)
    out = {"days": [], "left_out": [], "min_move": min_move, "max_back": max_back, "rows": [], "answer": []}
    if result is None:
        return out
    days = result["days"]
    for i, d in enumerate(days):
        if day and d.isoformat() != day:
            continue
        whole = {k: s for k, s in result["series"][d].items() if _whole(d, s)}
        if not whole:
            out["left_out"].append({"day": d.isoformat(), "why": "no prices from the open to the close"})
            continue
        nxt = days[i + 1] if i + 1 < len(days) else None
        up = down = 0
        for symbol, seq in whole.items():
            got = one_way.read(seq["t"], seq["p"])
            if not one_way._passes(got, min_move, max_back):
                continue
            sign = 1 if got["side"] == "UP" else -1
            up, down = up + (sign > 0), down + (sign < 0)
            follow = result["series"][nxt].get(symbol) if nxt else None
            split = follow is not None and abs(follow["p"][0] / seq["p"][-1] - 1) >= SPLIT_JUMP
            known = _whole(nxt, follow) and not split if nxt else False
            out["rows"].append({
                "day": d.isoformat(), **_row(d, symbol, seq, got), "next_day": nxt.isoformat() if known else None,
                "next_day_pct": round((follow["p"][-1] / seq["p"][-1] - 1) * 100 * sign, 3) if known else None})
        out["days"].append({"day": d.isoformat(), "stocks": len(whole), "up": up, "down": down})
    # Two stocks with the same move are listed by name: the order they were read in changes from run to run.
    out["rows"].sort(key=lambda r: r["symbol"])
    out["rows"].sort(key=lambda r: (r["day"], abs(r["move_pct"])), reverse=True)
    out["answer"] = one_way._answer(out["rows"], out["days"], min_move, max_back) if out["days"] else [
        "No day could be judged: none has prices from the open to the close."]
    return out
