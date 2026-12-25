"""Cross scan backtest: trade the stocks the Cross scan listed on past days, each only from the minute it was listed.

Owner's request: the Cross scan had no backtest of its own (tick, arm, un-arm the rest, replay one day by hand). For
each day of the range the stocks come from

* the day's **saved Cross scans** (scan_history, kind "cross") taken between `pick_time` and `last` on the picked
  candle size: a scan reads the stocks one after another and shows nothing until it ends, so its stocks can be traded
  only from the minute after it finished (`finished_at`), never from its start; or
* on a day without one (a Cross scan runs only when Scan now is pressed), the same read **worked out from that day's
  candles** (`cross_scan.scan_one` on the candles before that minute) every `every_min` minutes. `source` SAVED never
  does this, CANDLES always does.

A stock counts once a day, from the first scan that listed it and passed the filters (about to cross / just crossed,
direction, minutes to the cross, price); within one scan the soonest cross comes first; at most `top_n` a day. The bot
then trades it on its own settings and its own next signal, either way. The saved scans' picks are worked out before
the run (`from_scans`) and kept with it, so Resume plays the same. Practice money; no order, nothing armed.
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field

import pandas as pd

import cross_scan
from groww_client import IST

log = logging.getLogger("sma.crosspicks")

KIND = "CROSS"
SOURCE_LABEL = "Cross scan"
MAX_TOP_N = 50
MAX_UNIVERSE = 400
SOURCES = ("BOTH", "SAVED", "CANDLES")
STATES = ("APPROACHING", "CROSSED", "ANY")
SIDES = ("BOTH", "BULLISH", "BEARISH")
#: Candle sizes: a run loads a few days before its first one, too few for a slow SMA on 30-minute or 1-hour candles.
MINUTES = (1, 2, 3, 5, 10, 15)
EVERY = (5, 10, 15, 30, 60)
LATEST = dt.time(15, 0)
#: A stock whose newest candle is older than this at the read is not trading (or the day is not that far yet).
STALE_MIN = 15


@dataclass
class CrossPickRule:
    pick_time: dt.time = dt.time(9, 30)  # the first scan time of the day (the name every pick rule uses)
    last: dt.time = dt.time(14, 30)
    every_min: int = 30                  # how often a day without saved scans is read
    source: str = "BOTH"
    state: str = "APPROACHING"
    side: str = "BOTH"
    within_min: int = 0                  # minutes to the cross at most, 0 = any (about to cross only)
    minutes: int = 5
    sma_fast: int = 9
    sma_slow: int = 21
    top_n: int = 10
    qty: int = 0                         # shares per picked stock, 0 = the bot's own quantity
    price_min: float = 0.0
    price_max: float = 0.0
    #: The scan lists' stocks: a day is worked out from the candles on these only, never on stocks that are in the run
    #: because another day's saved scan listed them.
    scan_list: list[str] = field(default_factory=list)
    #: day (ISO) → the picks from that day's saved scans ([] = there were scans, no stock passed), saved for Resume.
    chosen: dict[str, list[dict]] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    kind: str = KIND
    until: dt.time | None = None
    #: Set by ReplaySession while the candles are read (progress on the replay bar, and Stop).
    on_step: object = field(default=None, repr=False, compare=False)
    on_found: object = field(default=None, repr=False, compare=False)
    should_stop: object = field(default=None, repr=False, compare=False)

    def as_dict(self) -> dict:
        return {
            "kind": KIND,
            "pick_time": self.pick_time.strftime("%H:%M"),
            "last": self.last.strftime("%H:%M"),
            "every_min": self.every_min,
            "source": self.source,
            "state": self.state,
            "side": self.side,
            "within_min": self.within_min,
            "minutes": self.minutes,
            "sma_fast": self.sma_fast,
            "sma_slow": self.sma_slow,
            "top_n": self.top_n,
            "qty": self.qty,
            "price_min": self.price_min,
            "price_max": self.price_max,
            "scan_list": list(self.scan_list),
            "chosen": {k: list(v) for k, v in self.chosen.items()},
            "notes": dict(self.notes),
        }


def rule_from_dict(data: dict, sma_fast: int = 9, sma_slow: int = 21) -> CrossPickRule:
    from scalp_picks import _hhmm

    def one_of(key, allowed, default):
        v = data.get(key)
        return v if v in allowed else default

    chosen = data.get("chosen") if isinstance(data.get("chosen"), dict) else {}
    notes = data.get("notes") if isinstance(data.get("notes"), dict) else {}
    return CrossPickRule(
        pick_time=_hhmm(data.get("pick_time"), dt.time(9, 30)),
        last=_hhmm(data.get("last"), dt.time(14, 30)),
        every_min=one_of("every_min", EVERY, 30),
        source=one_of("source", SOURCES, "BOTH"),
        state=one_of("state", STATES, "APPROACHING"),
        side=one_of("side", SIDES, "BOTH"),
        within_min=max(0, int(data.get("within_min") or 0)),
        minutes=one_of("minutes", MINUTES, 5),
        sma_fast=int(data.get("sma_fast") or sma_fast),
        sma_slow=int(data.get("sma_slow") or sma_slow),
        top_n=max(1, min(MAX_TOP_N, int(data.get("top_n") or 10))),
        qty=max(0, int(data.get("qty") or 0)),
        price_min=float(data.get("price_min") or 0.0),
        price_max=float(data.get("price_max") or 0.0),
        scan_list=[str(s) for s in data.get("scan_list") or []],
        chosen={str(k): [p for p in v if isinstance(p, dict)] for k, v in chosen.items() if isinstance(v, list)},
        notes={str(k): str(v) for k, v in notes.items()},
    )


def _num(v) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def passes(row: dict, rule: CrossPickRule) -> bool:
    """One Cross scan row against the run's filters."""
    import auto_arm

    state, side = row.get("state"), row.get("side")
    if not str(row.get("symbol") or "").strip() or side not in ("BULLISH", "BEARISH"):
        return False
    if rule.state != "ANY" and state != rule.state:
        return False
    if rule.side != "BOTH" and side != rule.side:
        return False
    if rule.within_min and state == cross_scan.APPROACHING:
        away = _num(row.get("minutes_to_cross"))
        if away is None or away > rule.within_min:
            return False
    return auto_arm.price_ok(row.get("ltp"), rule.price_min, rule.price_max)


def _order(row: dict) -> tuple:
    """As the scan lists them: soonest cross first, then the ones that just crossed, newest first."""
    if row.get("state") == cross_scan.APPROACHING:
        return (0, _num(row.get("minutes_to_cross")) or 0.0, str(row.get("symbol")))
    return (1, _num(row.get("crossed_candles_ago")) or 0.0, str(row.get("symbol")))


def _why(row: dict, scan: str, minutes: int, smas: tuple) -> str:
    way = "bullish" if row.get("side") == "BULLISH" else "bearish"
    if row.get("state") == cross_scan.APPROACHING:
        away = _num(row.get("minutes_to_cross"))
        what = f"about to cross {way}" + (f" in about {away:.0f} min" if away is not None else "")
    else:
        what = f"just crossed {way}"
    return f"{scan}: {what} (SMA {smas[0]}/{smas[1]}, {minutes}-min candles)."


def _add(picks: list[dict], rows: list[dict], at: str, scan: str, rule: CrossPickRule, smas: tuple) -> None:
    """Add one scan's passing stocks not picked yet, soonest cross first, up to the day's `top_n`."""
    have = {p["symbol"] for p in picks}
    for row in sorted((r for r in rows if isinstance(r, dict) and passes(r, rule)), key=_order):
        if len(picks) >= rule.top_n:
            return
        name = str(row["symbol"]).upper()
        if name in have:
            continue
        have.add(name)
        picks.append({
            "symbol": name, "at": at, "side": "LONG" if row["side"] == "BULLISH" else "SHORT",
            "source": SOURCE_LABEL, "why": _why(row, scan, rule.minutes, smas),
        })


def saved_scans(day: dt.date) -> list[dict]:
    """The day's saved Cross scans on this server, oldest first, with their rows."""
    import scan_history

    found = (scan_history.get(int(r["id"])) for r in scan_history.runs(day.isoformat(), "cross"))
    return [s for s in found if s]


def _clock(value) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=IST)).astimezone(IST)


def from_scans(scans: list[dict], rule: CrossPickRule) -> tuple[list[dict] | None, str]:
    """(the day's picks, a plain note) from its saved Cross scans; None when no saved scan can be used."""
    usable, other = [], set()
    for s in scans:
        start = _clock(s.get("as_of"))
        if start is None or not (rule.pick_time <= start.time().replace(second=0, microsecond=0) <= rule.last):
            continue
        if int(s.get("minutes") or 0) != rule.minutes:
            other.add(int(s.get("minutes") or 0))
            continue
        # Its stocks were on the page only once the pass had ended.
        end = _clock(s.get("finished_at"))
        end = end if end is not None and end >= start and end.date() == start.date() else start
        at = (end.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)).time()
        if at < dt.time(15, 25):
            usable.append((at.strftime("%H:%M"), start, s))
    if not usable:
        if other:
            sizes = ", ".join(f"{m}" for m in sorted(other))
            return None, f"its saved Cross scans are on {sizes}-minute candles, not {rule.minutes}"
        return None, f"no saved Cross scan between {rule.pick_time:%H:%M} and {rule.last:%H:%M}"
    picks: list[dict] = []
    for at, start, s in sorted(usable, key=lambda u: (u[0], u[1])):
        meta = s.get("meta") or {}
        smas = (meta.get("sma_fast") or rule.sma_fast, meta.get("sma_slow") or rule.sma_slow)
        _add(picks, s.get("rows") or [], at, f"Saved scan {start:%H:%M}, finished before {at}", rule, smas)
    times = ", ".join(u[1].strftime("%H:%M") for u in usable[:6]) + (" …" if len(usable) > 6 else "")
    return picks, f"{len(usable)} saved scan(s) ({times}), {len(picks)} stock(s)"


def warmup_days(rule: CrossPickRule) -> int:
    """Calendar days of candles before the first day, so the scan's slow SMA is formed as a live scan's is."""
    return 0 if rule.source == "SAVED" else cross_scan.window_days(rule.minutes, rule.sma_slow)


def read_times(rule: CrossPickRule) -> list[dt.time]:
    day = dt.date(2000, 1, 1)
    t, end = dt.datetime.combine(day, rule.pick_time), dt.datetime.combine(day, rule.last)
    out = []
    while t <= end:
        out.append(t.time())
        t += dt.timedelta(minutes=rule.every_min)
    return out


def scan_at(frame: pd.DataFrame, symbol: str, now: dt.datetime, rule: CrossPickRule) -> dict | None:
    """One stock's Cross scan row as a scan at `now` would have read it: only the 1-minute candles closed by then."""
    ts = frame["ts"].astype("int64")
    known = frame[ts + 60 <= int(now.timestamp())]
    if known.empty or int(now.timestamp()) - int(known["ts"].iloc[-1]) > STALE_MIN * 60:
        return None
    known = cross_scan.cut_window(known, now, cross_scan.window_days(rule.minutes, rule.sma_slow))
    row = cross_scan.scan_one(symbol, known, rule.sma_fast, rule.sma_slow, rule.minutes, now)
    return row.as_dict() if row else None


def from_candles(frames: dict[str, pd.DataFrame], day: dt.date, rule: CrossPickRule) -> list[dict]:
    """The day's picks with the Cross scan worked out from the candles at each read time."""
    midnight = int(dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0, 0), tzinfo=IST).timestamp())
    listed = set(rule.scan_list) or set(frames)
    tapes = {s: f[f["ts"].astype("int64") < midnight] for s, f in frames.items() if s in listed}
    picks: list[dict] = []
    for t in read_times(rule):
        at = t.strftime("%H:%M")
        if callable(rule.on_step):
            rule.on_step(at)
        if len(picks) >= rule.top_n:
            break
        now = dt.datetime.combine(day, t, tzinfo=IST)
        have = {p["symbol"] for p in picks}
        rows = []
        for symbol, frame in tapes.items():
            if callable(rule.should_stop) and rule.should_stop():
                return []
            if symbol in have:
                continue
            try:
                row = scan_at(frame, symbol, now, rule)
            except Exception:  # noqa: BLE001 - one bad tape never stops the day
                log.exception("cross scan read failed for %s", symbol)
                continue
            if row:
                rows.append(row)
        before = len(picks)
        _add(picks, rows, at, f"Worked out from the candles at {at}", rule, (rule.sma_fast, rule.sma_slow))
        if callable(rule.on_found):
            for p in picks[before:]:
                rule.on_found(at, p["symbol"], p["side"])
    return picks


def picks_for_day(frames: dict[str, pd.DataFrame], day: dt.date, rule: CrossPickRule) -> list[dict]:
    """The day's picks: its saved scans' when it had usable ones, else (unless SAVED) worked out from the candles."""
    saved = rule.chosen.get(day.isoformat())
    if saved is not None and rule.source != "CANDLES":
        return [p for p in saved if p.get("symbol") in frames]
    return [] if rule.source == "SAVED" else from_candles(frames, day, rule)
