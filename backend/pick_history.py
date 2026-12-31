"""Past days of the Turning and "Price moves one way" lists (read-only; the Scalp page's Turning and One-sided tabs).

For each past day: the stocks the list would have shown, at the first time it did (the very picks the backtest trades:
turn_picks.py / one_way_picks.py, worked out from the candles closed by then or read from the saved scans), and what the
price did after that. Per row, from the open of the next minute, signed the way the stock was turning / moving (+ = it kept
going that way):

* the move 30 and 60 minutes later and by 15:15, and the best and worst move on the way (with when the best came);
* Turning: `crossed_at`, when the two averages crossed the turn's way later that day; one way: `reversed_at`, when half of
  the move since the open was lost.

`summarize`: per way and together, how often it kept going and the average move, plus plain-words lines. Arithmetic only:
no order, nothing armed, nothing in the strategy reads it. Each stock is read in one separate low-priority process
(`_job`), so the bots and the pages never wait. The last finished list of each kind is kept on disk.
"""
from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import logging
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import pandas as pd

import day_picks

log = logging.getLogger("sma.pickhistory")

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
KINDS = ("turn", "oneway")
MAX_STOCKS = 250
MAX_DAYS = 30
END = 15 * 60 + 15
AFTER = (30, 60)
DAY_BARS = 100          # a day with fewer minutes of candles (a holiday, a stock not trading) is not read
PROCESS_MB = 300
#: Charges and slippage of one trade, % of its value (the figure the One-sided tab quotes).
COST_PCT = 0.18


def module(kind: str):
    if kind == "turn":
        import turn_picks

        return turn_picks
    import one_way_picks

    return one_way_picks


def follow(bars: pd.DataFrame, at: int, way: str) -> dict | None:
    """What the price did from minute `at` (its open) to 15:15, signed `way`. None without a candle there."""
    minutes = ((bars["ts"].astype("int64") + 19_800) % 86_400 // 60).to_numpy()
    after = bars[(minutes >= at) & (minutes < END)]
    if after.empty:
        return None
    m = minutes[(minutes >= at) & (minutes < END)]
    entry = float(after["open"].iloc[0])
    if entry <= 0 or m[0] - at > day_picks.STALE_MIN:
        return None
    sign = 1 if way == "LONG" else -1

    def pct(price: float) -> float:
        return round((float(price) / entry - 1) * 100 * sign, 3)

    closes, good, bad = after["close"].to_numpy(float), *(
        (after["high"].to_numpy(float), after["low"].to_numpy(float)) if sign > 0
        else (after["low"].to_numpy(float), after["high"].to_numpy(float)))
    best = int(good.argmax() if sign > 0 else good.argmin())
    worst = int(bad.argmin() if sign > 0 else bad.argmax())
    out = {"price": round(entry, 2), "close_pct": pct(closes[-1]), "best_pct": max(0.0, pct(good[best])),
           "best_at": day_picks.hhmm(int(m[best]) + 1), "worst_pct": min(0.0, pct(bad[worst]))}
    for k in AFTER:
        upto = closes[m < at + k]
        out[f"after_{k}"] = pct(upto[-1]) if at + k <= END and len(upto) else None
    return out


def _crossed(reader, midnight: int, at: int, way: str) -> str | None:
    """When the averages first crossed `way` on a candle that closed after `at`, by 15:15."""
    if reader.closed is None:
        return None
    sign = 1 if way == "LONG" else -1
    gap = (reader.closed["sma_9"] - reader.closed["sma_21"]).to_numpy(float) * sign
    for end, g in zip(reader.ends, gap):
        if end > midnight + at * 60 and end <= midnight + END * 60 and g > 0:
            return day_picks.hhmm((int(end) - midnight) // 60)
    return None


def _reversed(reader, at: int, way: str) -> str | None:
    """When half of the move since the open had been lost, on the 5-minute prices after `at`, by 15:15."""
    sign, first = (1 if way == "LONG" else -1), reader.p[0] if reader.p else 0.0
    known = [p for t, p in zip(reader.t, reader.p) if t <= at]
    if not known:
        return None
    move = (known[-1] - first) * sign
    for t, p in zip(reader.t, reader.p):
        if at < t <= END and (p - first) * sign <= move / 2:
            return day_picks.hhmm(t)
    return None


def read_stock(kind: str, symbol: str, frame: pd.DataFrame, rule, days: list[str], saved: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """(the stock's rows, the days it had candles). `days` are worked out from the candles; `saved` gives the picks the
    saved scans already found, per day."""
    mod = module(kind)
    rows, traded = [], []
    for key in sorted({*days, *saved}):
        day = dt.date.fromisoformat(key)
        bars = day_picks.day_frame(frame, day)
        if len(bars) < DAY_BARS:
            continue
        traded.append(key)
        reader = mod.reader(symbol, frame, day, rule)
        pick = saved.get(key) if key not in days else day_picks.first_of_day(symbol, reader, rule, mod)
        if not pick:
            continue
        at = int(pick["at"][:2]) * 60 + int(pick["at"][3:5])
        after = follow(bars, at, pick["way"])
        if after is None:
            continue
        midnight = int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=IST).timestamp())
        row = {**{k: v for k, v in pick.items() if k not in ("source", "side")},
               "why": str(pick["why"]).removesuffix(" The bot waits for its own signal."), "day": key, "saved": key not in days, **after}
        if kind == "turn":
            row["crossed_at"] = _crossed(reader, midnight, at, pick["way"])
        else:
            row["reversed_at"] = _reversed(reader, at, pick["way"])
        rows.append(row)
    return rows, traded


def _init() -> None:
    try:
        os.nice(10)
    except OSError:
        pass


def _job(kind: str, symbol: str, frame: pd.DataFrame, rule: dict, days: list[str], saved: dict[str, dict]):
    return read_stock(kind, symbol, frame, module(kind).rule_from_dict(rule), days, saved)


def _group(rows: list[dict], kind: str) -> dict:
    def avg(key):
        v = [r[key] for r in rows if r.get(key) is not None]
        return round(sum(v) / len(v), 3) if v else None

    def share(key):
        v = [r[key] for r in rows if r.get(key) is not None]
        return round(sum(1 for x in v if x > 0) / len(v) * 100, 1) if v else None

    out = {"count": len(rows), "best": avg("best_pct"), "worst": avg("worst_pct")}
    for key in ("after_30", "after_60", "close_pct"):
        out[key], out[f"{key}_right"] = avg(key), share(key)
    marked = sum(1 for r in rows if r.get("crossed_at" if kind == "turn" else "reversed_at"))
    out["marked_pct"] = round(marked / len(rows) * 100, 1) if rows else None
    return out


def summarize(kind: str, rows: list[dict], days: int) -> dict:
    """Per way and together: counts, how often it kept going and by how much; plain-words lines."""
    groups = {"ALL": _group(rows, kind), **{w: _group([r for r in rows if r["way"] == w], kind) for w in ("LONG", "SHORT")}}
    many = f"{days} trading day{'s' if days != 1 else ''}"
    if not rows:
        return {"groups": groups, "answer": [f"No stock was found on {many} with these choices."]}
    names = (("LONG", "turning up"), ("SHORT", "turning down")) if kind == "turn" else (("LONG", "going up"), ("SHORT", "going down"))
    lines = [f"{len(rows)} finds on {many}, about {len(rows) / max(1, days):.0f} a day."]
    for way, word in names:
        g = groups[way]
        if not g["count"]:
            continue
        lines.append(f"{g['count']} {word}: by 15:15 the price had kept going that way {g['close_pct_right']:g}% of the time, "
                     f"on average {g['close_pct']:+.2f}% after it was found.")
    if kind == "turn":
        lines.append(f"The averages crossed later that day in {groups['ALL']['marked_pct']:g}% of them.")
    else:
        lines.append(f"{groups['ALL']['marked_pct']:g}% lost half of their move again before 15:15.")
    average = groups["ALL"]["close_pct"]
    if average is not None:
        lines.append(f"Charges and slippage take about {COST_PCT:.2f}% a trade, so taking every one of them at once and holding to "
                     f"15:15 would have {'made' if average > COST_PCT else 'lost'} about {abs(average - COST_PCT):.2f}% a trade.")
    if days < 5:
        lines.append("Under 5 days is too few to trust.")
    return {"groups": groups, "answer": lines}


def _folder() -> Path:
    explicit = os.environ.get("PICK_HISTORY_DIR", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    return Path(url[len("sqlite:///"):]).parent if url.startswith("sqlite:///") else Path(".")


class PickHistory:
    """One list at a time per kind; the last finished one is kept."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.status, self.note = "IDLE", None
        self.done = self.total = 0
        self.errors: list[dict] = []
        self.report: dict | None = None
        self._pool: ProcessPoolExecutor | None = None
        self._task: asyncio.Task | None = None
        self._stop = False
        try:
            saved = json.loads(self.path().read_text())
            if isinstance(saved, dict) and isinstance(saved.get("rows"), list):
                self.report, self.status = saved, "DONE"
        except (OSError, ValueError):
            pass

    def path(self) -> Path:
        return _folder() / f"pick_history_{self.kind}.json"

    def _save(self) -> None:
        tmp = self.path().with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.report, separators=(",", ":")))
            os.replace(tmp, self.path())
        except OSError as exc:
            log.warning("could not save the %s history: %s", self.kind, exc)

    @property
    def running(self) -> bool:
        return self.status == "RUNNING"

    def view(self, rows: bool = True) -> dict:
        report = self.report
        if report and not rows:
            report = {k: v for k, v in report.items() if k != "rows"}
        return {"kind": self.kind, "status": self.status, "note": self.note, "done": self.done, "total": self.total,
                "failed": len(self.errors), "errors": self.errors[-10:], "report": report}

    def view_json(self, rows: bool = True) -> str:
        return json.dumps(self.view(rows), separators=(",", ":"))

    def start(self, rule, symbols: list[str], days: list[dt.date], fetch, wait=None) -> dict:
        """`rule` carries the saved scans' picks (`chosen`); every other day is worked out from the candles."""
        if self.running:
            raise RuntimeError("This list is already being worked out.")
        names = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))[:MAX_STOCKS]
        if not names:
            raise ValueError("Pick at least one stock.")
        if not days:
            raise ValueError("Pick finished trading days.")
        if len(days) > MAX_DAYS:
            raise ValueError(f"At most {MAX_DAYS} weekdays at a time.")
        self.status, self.note, self.done, self.total = "RUNNING", None, 0, len(names)
        self.errors, self._stop = [], False
        self._task = asyncio.create_task(self._run(rule, names, days, fetch, wait))
        return self.view(rows=False)

    def stop(self) -> dict:
        self._stop = True
        return self.view(rows=False)

    async def _crunch(self, *args):
        import lab_worker

        if not lab_worker.enabled():
            return await asyncio.to_thread(_job, *args)
        if self._pool is None:
            self._pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"), initializer=_init)
        return await asyncio.get_running_loop().run_in_executor(self._pool, _job, *args)

    async def _run(self, rule, names, days, fetch, wait) -> None:
        import memory_guard
        import strategy_lab

        first = min(days) - dt.timedelta(days=module(self.kind).warmup_days(rule))
        worked_out = [] if rule.source == "SAVED" else [d.isoformat() for d in days if d.isoformat() not in rule.chosen]
        listed = set(rule.scan_list)
        plain = {k: v for k, v in rule.as_dict().items() if k not in ("chosen", "notes", "scan_list")}
        rows, traded = [], set()
        try:
            await memory_guard.wait_for_room(PROCESS_MB, "this list", 120.0)
            for name in names:
                if self._stop:
                    break
                try:
                    saved = {k: p for k, v in rule.chosen.items() for p in v if p.get("symbol") == name}
                    todo = worked_out if name in listed else []
                    if saved or todo:
                        def load(symbol, start, end):
                            return self._fetch(fetch, wait, symbol, start, end)

                        frame = await strategy_lab.load_tape(name, first, max(days), load)
                        got, had = await self._crunch(self.kind, name, frame, plain, todo, saved)
                        rows += got
                        traded.update(had)
                        if not had:
                            self.errors.append({"symbol": name, "error": "no candles on these days"})
                except BrokenProcessPool:
                    raise
                except Exception as exc:  # noqa: BLE001 - one stock never stops the list
                    self.errors.append({"symbol": name, "error": str(exc)[:200]})
                self.done += 1
            if not traded:
                raise ValueError(self.errors[0]["error"] if self.errors else "Stopped before any stock was read.")
            rows.sort(key=lambda r: (r["day"], r["at"], r["symbol"]))
            self.report = {
                "params": {**plain, "from": min(days).isoformat(), "to": max(days).isoformat(), "stocks": len(names),
                           "read": self.done, "stopped": self._stop},
                "days": sorted(traded), "notes": rule.notes, "rows": rows, **summarize(self.kind, rows, len(traded)),
                "finished_at": dt.datetime.now(IST).isoformat(timespec="seconds"),
            }
            await asyncio.to_thread(self._save)
            self.status = "DONE"
            if self._stop:
                self.note = f"Stopped early: this covers the first {self.done} stocks."
        except asyncio.CancelledError:
            self.status, self.note = "FAILED", "The app restarted before the list was finished. Start it again."
            raise
        except BrokenProcessPool:
            self.status, self.note = "FAILED", "The work stopped before it finished. Start it again."
        except Exception as exc:  # noqa: BLE001
            log.warning("%s history failed: %s", self.kind, exc)
            self.status, self.note = "FAILED", str(exc)[:300]
        finally:
            pool, self._pool = self._pool, None
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    async def _fetch(fetch, wait, symbol, start, end):
        """A download goes after the bots' own calls (groww_pressure.wait_for_bots)."""
        if wait is not None:
            await wait()
        return await fetch(symbol, start, end)


_LISTS: dict[str, PickHistory] = {}


def history(kind: str) -> PickHistory:
    if kind not in KINDS:
        raise ValueError("Unknown list")
    if kind not in _LISTS:
        _LISTS[kind] = PickHistory(kind)
    return _LISTS[kind]


def any_running() -> bool:
    return any(h.running for h in _LISTS.values())


def for_history(rule):
    """The rule as the list reads it: every find, whatever the bot would do with it."""
    return dataclasses.replace(rule, top_n=1_000_000, enter="WAIT")
