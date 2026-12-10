"""Waiting vs executed: does the executed buy / sell split from candles tell the same story as the waiting orders?
(owner's request).

No Most active scans were saved before 2 Nov, so a backtest of those days has no waiting-orders reading. The executed
split can be worked out for any day Groww keeps candles (`trade_flow.candle_share`: ½ + ½ × (close − open) ÷ (high −
low) on each 1-minute candle, weighted by its volume), so it could stand in. Before relying on it, this test sets the
two side by side on the days that do have saved scans: for each saved read of a stock (the busiest `top` stocks of each
day, one read every `every_min` minutes), the waiting buyers % against the executed buyers % of the `window` minutes
of candles closed before that read. It always uses the candle shape (never the recorded seconds), because that is all
the older days have.

Read-only research: saved scans plus cached Groww 1-minute candles (`strategy_lab.load_tape`). No order, nothing armed,
nothing in the strategy reads it.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path

import pandas as pd

log = logging.getLogger("sma.waitagree")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

MAX_DAYS = 30
MAX_TOP = 150
#: Reads are judged from 09:30 (the window needs candles) to 15:25.
FIRST = dt.time(9, 30)
LAST = dt.time(15, 25)
#: A waiting read within this many points of 50 % says neither side; it is left out of the side agreement.
NEUTRAL = 2.0
#: Readings needed before a number is called a result rather than "too few".
MIN_PAIRS = 30
#: Waiting buyers % ranges for the table.
BUCKETS = ((0, 30), (30, 40), (40, 45), (45, 55), (55, 60), (60, 70), (70, 101))


@dataclass
class Rule:
    days: int = 10
    window: int = 15
    top: int = 40
    every_min: int = 15
    level: float = 60.0

    def clean(self) -> "Rule":
        return Rule(
            days=max(1, min(MAX_DAYS, int(self.days))),
            window=max(1, min(60, int(self.window))),
            top=max(1, min(MAX_TOP, int(self.top))),
            every_min=max(1, min(120, int(self.every_min))),
            level=max(51.0, min(95.0, float(self.level))),
        )


def report_path() -> Path:
    explicit = os.environ.get("WAIT_AGREE_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("wait_agree.json")
    return Path("wait_agree.json")


def _clock(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, IST).strftime("%H:%M")


def executed_buy_pct(tape: pd.DataFrame, start: float, end: float) -> float | None:
    """Buyers' share (%) of the shares traded in the 1-minute candles that began at or after `start` and closed by
    `end`, from each candle's shape. None when under half of those minutes had a known volume."""
    if tape is None or len(tape) == 0:
        return None
    from indicators import derive_minute_volume
    from trade_flow import candle_share

    vols = derive_minute_volume(tape)
    ts = pd.to_numeric(tape["ts"], errors="coerce")
    keep = (ts >= start) & (ts + 60 <= end)
    if not keep.any():
        return None
    want = max(1, int(round((end - start) / 60)))
    buy = total = 0.0
    seen = 0
    for o, h, low, c, v in zip(tape["open"][keep], tape["high"][keep], tape["low"][keep], tape["close"][keep], vols[keep]):
        if v is None or not (v == v) or v <= 0:
            continue
        seen += 1
        buy += float(v) * candle_share(o, h, low, c)
        total += float(v)
    if total <= 0 or seen * 2 < want:
        return None
    return round(buy / total * 100, 2)


def pick_reads(reads: list[tuple], day: dt.date, every_min: int) -> list[tuple[float, float]]:
    """(epoch, waiting buyers %) of the reads inside 09:30-15:25, at least `every_min` minutes apart."""
    lo = dt.datetime.combine(day, FIRST, tzinfo=IST).timestamp()
    hi = dt.datetime.combine(day, LAST, tzinfo=IST).timestamp()
    out: list[tuple[float, float]] = []
    for read in reads:
        if len(read) < 2 or read[1] is None:
            continue
        at, share = float(read[0]), float(read[1])
        if not lo <= at <= hi or not 0 < share < 1:
            continue
        if out and at - out[-1][0] < every_min * 60:
            continue
        out.append((at, round(share * 100, 2)))
    return out


def busiest(reads: dict[str, list[tuple]], top: int) -> list[str]:
    """The `top` stocks with the most money traded at any read of the day."""
    def money(rows) -> float:
        values = [r[3] for r in rows if len(r) > 3 and r[3] is not None]
        return max(values) if values else 0.0

    return [s for s, _ in sorted(reads.items(), key=lambda kv: -money(kv[1]))[:top]]


def pairs_for(symbol: str, day: dt.date, reads: list[tuple], tape: pd.DataFrame, rule: Rule) -> list[dict]:
    out = []
    for at, wait in pick_reads(reads, day, rule.every_min):
        execd = executed_buy_pct(tape, at - rule.window * 60, at)
        if execd is None:
            continue
        out.append({"symbol": symbol, "day": day.isoformat(), "at": _clock(at), "wait": wait, "exec": execd})
    return out


def _side(v: float) -> int:
    return 1 if v > 50 + 1e-9 else (-1 if v < 50 - 1e-9 else 0)


def _corr(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return round(sxy / math.sqrt(sxx * syy), 3)


def _pct(a: int, b: int) -> float | None:
    return round(a / b * 100, 1) if b else None


def verdict(agree_pct: float | None, n: int) -> str:
    if agree_pct is None or n < MIN_PAIRS:
        return "few"
    if agree_pct >= 70:
        return "strong"
    if agree_pct >= 60:
        return "some"
    return "weak"


def summarize(pairs: list[dict], rule: Rule) -> dict:
    sided = [p for p in pairs if abs(p["wait"] - 50) > NEUTRAL and _side(p["exec"]) != 0]
    agree = sum(1 for p in sided if _side(p["wait"]) == _side(p["exec"]))
    base_buy = _pct(sum(1 for p in pairs if p["exec"] > 50), len(pairs))
    lvl = rule.level
    strong = []
    for name, keep, sign in (("buyers", lambda p: p["wait"] >= lvl, 1), ("sellers", lambda p: p["wait"] <= 100 - lvl, -1)):
        got = [p for p in pairs if keep(p)]
        same = sum(1 for p in got if _side(p["exec"]) == sign)
        also = sum(1 for p in got if (p["exec"] >= lvl if sign > 0 else p["exec"] <= 100 - lvl))
        strong.append({"side": name, "reads": len(got), "agree": same, "agree_pct": _pct(same, len(got)),
                       "also_level": also, "also_level_pct": _pct(also, len(got)),
                       "verdict": verdict(_pct(same, len(got)), len(got))})
    buckets = []
    for lo, hi in BUCKETS:
        got = [p for p in pairs if lo <= p["wait"] < hi]
        buckets.append({"range": f"{lo}–{min(hi, 100)}%", "reads": len(got),
                        "avg_exec": round(sum(p["exec"] for p in got) / len(got), 1) if got else None,
                        "exec_buy_pct": _pct(sum(1 for p in got if p["exec"] > 50), len(got))})
    days: dict[str, list[dict]] = {}
    for p in sided:
        days.setdefault(p["day"], []).append(p)
    by_day = [{"day": d, "reads": len(g), "agree_pct": _pct(sum(1 for p in g if _side(p["wait"]) == _side(p["exec"])), len(g))}
              for d, g in sorted(days.items())]
    stocks: dict[str, list[dict]] = {}
    for p in sided:
        stocks.setdefault(p["symbol"], []).append(p)
    by_stock = sorted(
        ({"symbol": s, "reads": len(g), "agree_pct": _pct(sum(1 for p in g if _side(p["wait"]) == _side(p["exec"])), len(g))}
         for s, g in stocks.items()),
        key=lambda x: (-(x["reads"]), x["symbol"]),
    )
    agree_pct = _pct(agree, len(sided))
    corr = _corr([p["wait"] for p in pairs], [p["exec"] for p in pairs])
    lines: list[str] = []
    if not pairs:
        lines.append("No readings to compare: no saved Most active scan on these days, or no candles could be read.")
    else:
        lines.append(
            f"Compared {len(pairs)} saved waiting-orders readings of {len(stocks) or len({p['symbol'] for p in pairs})} stocks "
            f"over {len({p['day'] for p in pairs})} day(s) with the executed split worked out from the {rule.window} minutes of "
            f"candles before each reading (the candle shape, as the older days have it)."
        )
        if agree_pct is not None:
            lines.append(
                f"They pointed the same way (both buyers or both sellers) {agree_pct:g}% of the time, against 50% for a coin "
                f"toss{f'; correlation {corr:+.2f}' if corr is not None else ''}."
            )
        for s in strong:
            if s["reads"]:
                lines.append(
                    f"When {s['side']} held {lvl:g}% or more of the waiting orders ({s['reads']} readings), the executed split "
                    f"said {s['side']} too on {s['agree_pct']:g}% and was itself at the {lvl:g}% level on {s['also_level_pct']:g}%."
                )
        v = verdict(agree_pct, len(sided))
        lines.append({
            "strong": "Verdict: the executed split is a reasonable stand-in for the waiting orders on older days.",
            "some": "Verdict: it agrees more often than not, but loosely: treat backtests that use it for older days as a rough guide.",
            "weak": "Verdict: it often disagrees: the executed split is not a good stand-in for the waiting orders, so test the waiting check only on days with saved scans.",
            "few": f"Too few readings (under {MIN_PAIRS}) to judge: read more days or more stocks.",
        }[v])
    return {"pairs": len(pairs), "sided": len(sided), "agree": agree, "agree_pct": agree_pct, "corr": corr,
            "base_exec_buy_pct": base_buy, "verdict": verdict(agree_pct, len(sided)), "strong": strong,
            "buckets": buckets, "by_day": by_day, "by_stock": by_stock[:60], "answer": lines}


class WaitAgree:
    """One test at a time: read the saved scans and candles, keep the pairs, summarize. Memory plus disk (last run)."""

    def __init__(self) -> None:
        self.status = "IDLE"
        self.done = self.total = 0
        self.errors: list[dict] = []
        self.params: dict = {}
        self.started_at: str | None = None
        self.finished_at: str | None = None
        self.report: dict | None = None
        self.rows: list[dict] = []
        self._task: asyncio.Task | None = None
        self._stop = False
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(report_path().read_text())
        except (OSError, ValueError):
            return
        if isinstance(raw, dict) and raw.get("report"):
            self.report, self.rows = raw["report"], raw.get("rows") or []
            self.params, self.finished_at = raw.get("params") or {}, raw.get("finished_at")
            self.status = "DONE"

    def _save(self) -> None:
        try:
            report_path().write_text(json.dumps({"report": self.report, "rows": self.rows, "params": self.params,
                                                 "finished_at": self.finished_at}, default=str))
        except OSError as exc:
            log.warning("could not save the waiting vs executed test: %s", exc)

    @property
    def running(self) -> bool:
        return self.status == "RUNNING"

    def view(self, with_rows: bool = True) -> dict:
        return {"status": self.status, "done": self.done, "total": self.total, "errors": self.errors[-20:],
                "params": self.params, "started_at": self.started_at, "finished_at": self.finished_at,
                "report": self.report, "rows": self.rows if with_rows else []}

    def start(self, rule: Rule, fetch, wait=None, saved_days=None, reads_of=None) -> dict:
        if self.running:
            raise RuntimeError("A waiting vs executed test is already running.")
        import scan_history

        rule = rule.clean()
        today = dt.datetime.now(IST).date()
        listed = saved_days() if saved_days else [d["day"] for d in scan_history.days("active", limit=MAX_DAYS * 2)]
        days = sorted(d for d in listed if dt.date.fromisoformat(d) < today)[-rule.days:]
        if not days:
            raise ValueError("No finished day has saved Most active scans on this server yet.")
        self.status, self.done, self.total = "RUNNING", 0, 0
        self.errors, self._stop, self.rows, self.report = [], False, [], None
        self.params = {**asdict(rule), "day_list": days}
        self.started_at = dt.datetime.now(IST).isoformat(timespec="seconds")
        self.finished_at = None
        self._task = asyncio.create_task(self._run(rule, days, fetch, wait, reads_of or scan_history.active_reads))
        return self.view(with_rows=False)

    def stop(self) -> dict:
        self._stop = True
        return self.view(with_rows=False)

    async def _run(self, rule: Rule, days: list[str], fetch, wait, reads_of) -> None:
        from strategy_lab import load_tape

        today = dt.datetime.now(IST).date()
        finished = False
        try:
            plan = []
            for day in days:
                reads = await asyncio.to_thread(reads_of, day)
                plan.extend((day, s, reads[s]) for s in busiest(reads, rule.top))
            self.total = len(plan)
            rows: list[dict] = []
            for day, symbol, reads in plan:
                if self._stop:
                    break
                try:
                    if wait is not None:
                        await wait()
                    d = dt.date.fromisoformat(day)
                    tape = await load_tape(symbol, d, d, fetch, today=today)
                    rows.extend(await asyncio.to_thread(pairs_for, symbol, d, reads, tape, rule))
                except Exception as exc:  # noqa: BLE001 - one stock never stops the test
                    self.errors.append({"symbol": symbol, "day": day, "error": str(exc)[:200]})
                self.done += 1
                await asyncio.sleep(0)
            self.rows = rows
            self.report = await asyncio.to_thread(summarize, rows, rule)
            self.report["stopped"] = self._stop
            finished = True
        except Exception as exc:  # noqa: BLE001
            log.exception("waiting vs executed test failed")
            self.errors.append({"symbol": "", "error": str(exc)[:200]})
            self.status = "FAILED"
        finally:
            self.finished_at = dt.datetime.now(IST).isoformat(timespec="seconds")
            if finished:
                try:
                    await asyncio.to_thread(self._save)
                finally:
                    self.status = "DONE"


_TEST: WaitAgree | None = None


def test() -> WaitAgree:
    global _TEST
    if _TEST is None:
        _TEST = WaitAgree()
    return _TEST
