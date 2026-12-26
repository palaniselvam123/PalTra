"""Past scores: "Holds 1 hour" and "Reversal chance" on a saved Trend quality scan, and what really happened next.

The scans saved before the scores existed carry none, so for one saved scan each stock's scores are worked out again from
the candles closed by the scan's own time (`trend_life.read`, `one_way.turn_chance`), then the rest of that day says
whether they came true: did SMA 9 stay on its side of SMA 21 for the next hour (5-minute candles), and did the stock lose
half of its move since the open before 15:15. The Scalp page's History tab shows it ("Scores & what happened").

The hold chance was learnt from days up to the model's `last_day`, so on those days it looks a little better than it is
(`taught`). Read-only: past candles only (the shared day cache, the missing days downloaded once), no order, and nothing in
the strategy reads it."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections import OrderedDict

import numpy as np
import pandas as pd

import one_way
import trend_life

log = logging.getLogger("sma.past_scores")

IST = one_way.IST
OPEN_MIN, END_MIN = 9 * 60 + 15, 15 * 60 + 15
WARMUP_DAYS = 11  # calendar days before the scan's day: enough sessions for the averages and the usual range
KEEP = 20
HOLD_BANDS = ((80, 101, "80% or more"), (60, 80, "60 to 79%"), (0, 60, "Under 60%"))
TURN_BANDS = ((0, 21, "20% or less"), (21, 36, "21 to 35%"), (36, 101, "Over 35%"))


def scan_time(as_of: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(as_of)
    return (t if t.tzinfo else t.replace(tzinfo=IST)).astimezone(IST)


def _hhmm(ts: int) -> str:
    return dt.datetime.fromtimestamp(int(ts), IST).strftime("%H:%M")


def _hold(frame: pd.DataFrame, now: dt.datetime, side: str | None) -> dict:
    """The hold chance at `now`, and whether SMA 9 / 21 crossed against the trend in the next hour."""
    got = trend_life.read(frame, now, side)
    out = {**got, "held": None, "crossed_at": None}
    if got["hold_pct"] is None:
        return out
    bars = trend_life.bars_of(frame)
    _, sides, _ = trend_life.table(bars)
    ends = (bars.day * 86400 - trend_life.IST_SEC + (OPEN_MIN + (bars.bar + 1) * 5) * 60).to_numpy()
    i = int(np.searchsorted(ends, int(now.timestamp()), side="right")) - 1
    after = slice(i + 1, i + 1 + trend_life.AHEAD)
    against = np.flatnonzero(sides[after] == -sides[i])
    if len(against):
        return {**out, "held": False, "crossed_at": _hhmm(ends[after][against[0]])}
    return {**out, "held": True if len(sides[after]) == trend_life.AHEAD else None}


def _turn(today: pd.DataFrame, now: dt.datetime, side: str | None) -> dict:
    """The reversal chance of today's move at `now`, whether half of it was lost before 15:15, and the move after."""
    out = {"day_move_pct": None, "turn_pct": None, "turn_note": None, "reversed": None, "reversed_at": None, "after_pct": None}
    ts = today["ts"].to_numpy("int64")
    e = int(np.searchsorted(ts, int(now.timestamp()) // 60 * 60))
    end = int(np.searchsorted(ts, int(now.replace(hour=15, minute=15, second=0, microsecond=0).timestamp())))
    if e < 1 or end <= e:
        return {**out, "turn_note": "no candles after the scan"}
    o, c = today["open"].to_numpy(float), today["close"].to_numpy(float)
    first, price = o[0], c[e - 1]
    own = {"BULLISH": 1, "BEARISH": -1}.get(side or "")
    out["day_move_pct"] = round((price / first - 1) * 100, 2)
    if own:
        out["after_pct"] = round((c[end - 1] / price - 1) * 100 * own, 2)
    if price == first:
        return {**out, "turn_note": "no move since the open"}
    way = 1 if price > first else -1
    if own and way != own:
        return {**out, "turn_note": "today's move is against its trend"}
    # The prices the live list would have seen: about one every five minutes, then the scan's own.
    seen = np.r_[first, c[np.arange(4, e, 5)], price] * way
    back = float((np.maximum.accumulate(seen) - seen).max()) / abs(price - first) * 100
    chance = one_way.turn_chance((price / first - 1) * 100, back, now.hour * 60 + now.minute)
    if chance is None:
        why = "not one way" if back > 60 else "moved under 0.5%" if abs(price / first - 1) < 0.005 else "outside 09:30 to 14:50"
        return {**out, "turn_note": why}
    worst = today["low" if way > 0 else "high"].to_numpy(float)[e:end]
    lost = np.flatnonzero((price - worst) * way >= abs(price - first) / 2)
    return {**out, "turn_pct": chance, "reversed": bool(len(lost)), "reversed_at": _hhmm(ts[e + lost[0]]) if len(lost) else None}


def score(frame: pd.DataFrame, as_of: str, row: dict) -> dict:
    """One saved row's scores at the scan's time and what happened after it. Raises ValueError without that day's candles."""
    now = scan_time(as_of)
    start = int(now.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
    ts = frame["ts"].astype("int64") if len(frame) else pd.Series(dtype="int64")
    today = frame[(ts >= start) & (ts < start + 375 * 60)]
    if len(today) < 30:
        raise ValueError("no candles for that day")
    upto = frame[ts < start + 375 * 60]
    checks = row.get("trend_checks") or {}
    side = row.get("trend_side") or {"STRONG_BULLISH": "BULLISH", "STRONG_BEARISH": "BEARISH"}.get(row.get("trend") or "")
    return {
        "symbol": row["symbol"], "trend_side": side, "strong": bool(row.get("trend")),
        "passed": sum(1 for v in checks.values() if v is True), "of": len(checks), "price": row.get("ltp"),
        **_hold(upto, now, side), **_turn(today, now, side),
    }


def summarize(rows: list[dict]) -> dict:
    def share(items: list[dict], key: str) -> dict:
        known = [r[key] for r in items if r[key] is not None]
        return {"stocks": len(known), "yes": sum(known)}

    full = [r for r in rows if r["of"] and r["passed"] == r["of"]]
    return {
        "hold": [{"label": t, **share([r for r in rows if r["hold_pct"] is not None and a <= r["hold_pct"] < b], "held")} for a, b, t in HOLD_BANDS],
        "turn": [{"label": t, **share([r for r in rows if r["turn_pct"] is not None and a <= r["turn_pct"] < b], "reversed")} for a, b, t in TURN_BANDS],
        "full": share(full, "held"),
        "turned_already": sum(1 for r in rows if (r["hold_note"] or "").startswith("already")),
    }


class PastScores:
    """One saved scan at a time, stock by stock in the background; the last few results are kept in memory."""

    def __init__(self) -> None:
        self.kept: OrderedDict[int, dict] = OrderedDict()
        self.now: dict | None = None
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.now is not None

    def view(self, run_id: int) -> dict:
        if self.now and self.now["run_id"] == run_id:
            return self.now
        return self.kept.get(run_id) or {"run_id": run_id, "status": "IDLE", "busy": self.running}

    def start(self, run: dict, fetch, wait=None, download: bool = True) -> dict:
        """`run` is scan_history.get's; `fetch(symbol, start, end)` downloads the candle days not on this server."""
        if run.get("kind") != "chop":
            raise ValueError("Only Trend quality scans have these scores.")
        if self.now and self.now["run_id"] != run["id"]:
            raise RuntimeError("Another saved scan is being worked out. Try again in a moment.")
        if self.now:
            return self.now
        kept = self.kept.get(run["id"])
        if kept and not kept["errors"]:
            return kept
        report = (trend_life.load() or {}).get("report") or {}
        rows = [r for r in run.get("rows") or [] if isinstance(r, dict) and r.get("symbol")]
        day = scan_time(run["as_of"]).date()
        self.now = {"run_id": run["id"], "status": "RUNNING", "done": 0, "total": len(rows), "rows": [], "errors": [],
                    "summary": None, "taught": bool(report) and report["first_day"] <= day.isoformat() <= report["last_day"],
                    "taught_to": report.get("last_day")}
        self._task = asyncio.create_task(self._run(self.now, run["as_of"], day, rows, fetch, wait, download))
        return self.now

    async def _run(self, job: dict, as_of: str, day: dt.date, rows: list[dict], fetch, wait, download: bool) -> None:
        from strategy_lab import load_tape

        async def get(symbol, start, end):
            if not download:
                raise ValueError("its candles are not on this server yet; open this after 15:45")
            if wait is not None:
                await wait()
            await asyncio.sleep(0.35)
            return await fetch(symbol, start, end)

        try:
            for row in rows:
                try:
                    tape = await load_tape(row["symbol"], day - dt.timedelta(days=WARMUP_DAYS), day, get)
                    job["rows"].append(await asyncio.to_thread(score, tape, as_of, row))
                except Exception as exc:  # noqa: BLE001 - one stock never stops the rest
                    job["errors"].append({"symbol": row["symbol"], "error": str(exc)[:200] or type(exc).__name__})
                job["done"] += 1
                await asyncio.sleep(0.005)  # the bots share this loop
            job["rows"].sort(key=lambda r: (-(r["hold_pct"] or -1), r["symbol"]))  # the likeliest to last first
            job["summary"] = summarize(job["rows"])
            job["status"] = "DONE"
            self.kept[job["run_id"]] = job
            while len(self.kept) > KEEP:
                self.kept.popitem(last=False)
        finally:
            self.now = None


_SCORES: PastScores | None = None


def scores() -> PastScores:
    global _SCORES
    if _SCORES is None:
        _SCORES = PastScores()
    return _SCORES
