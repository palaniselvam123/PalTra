"""Shared pieces of the Turning and one-way backtests (turn_picks.py, one_way_picks.py) and their history
(pick_history.py): read a past day as the scan would have, at each scan time, on the candles closed by then.

A rule module (`mod`) gives:

* `reader(symbol, frame, day, rule)` → an object whose `at(minute)` is the stock's row as a scan at that minute would list
  it (only candles closed by then, the rule's filters included), else None;
* `order(row)` → sort key of the stocks found at the same minute;
* `pick(symbol, at, row, scan, rule)` → the pick saved with the run.

A stock counts once a day, from the first time it is found. No order path; practice money.
"""
from __future__ import annotations

import datetime as dt
import logging

import pandas as pd

from groww_client import IST

log = logging.getLogger("sma.daypicks")

SOURCES = ("BOTH", "SAVED", "CANDLES")
ENTERS = ("WAIT", "WITH", "AGAINST")
EVERY = (5, 10, 15, 30, 60)
MAX_TOP_N = 50
MAX_UNIVERSE = 400
LATEST = dt.time(15, 0)
#: The last minute a pick can still be traded from (the bot's own cut-off still applies).
LAST_TRADE = "15:25"
#: A stock whose newest candle is older than this at the read is not trading (or the day is not that far yet).
STALE_MIN = 15


def hhmm(minute: int) -> str:
    return f"{int(minute) // 60:02d}:{int(minute) % 60:02d}"


def minute_of(t: dt.time) -> int:
    return t.hour * 60 + t.minute


def times(rule) -> list[int]:
    """The minutes of the day a day worked out from its candles is read at."""
    return list(range(minute_of(rule.pick_time), minute_of(rule.last) + 1, max(1, int(rule.every_min))))


def day_frame(frame: pd.DataFrame, day: dt.date) -> pd.DataFrame:
    """That day's own 1-minute candles, 09:15 to 15:30."""
    start = int(dt.datetime.combine(day, dt.time(9, 15), tzinfo=IST).timestamp())
    ts = frame["ts"].astype("int64")
    return frame[(ts >= start) & (ts < start + 375 * 60)]


def trade_side(way: str, enter: str) -> str:
    """LONG / SHORT the stock is entered on: `way` (LONG / SHORT), or the other way with AGAINST."""
    if enter == "AGAINST":
        return "SHORT" if way == "LONG" else "LONG"
    return way


def how(way: str, enter: str) -> str:
    if enter == "WAIT":
        return "the bot waits for its own signal"
    word = "buy" if trade_side(way, enter) == "LONG" else "sell"
    return f"entered at once ({word}{', against it' if enter == 'AGAINST' else ''})"


def add(picks: list[dict], rows: dict[str, dict], at: str, scan: str, rule, mod, top_n: int | None = None) -> None:
    """Add one scan's stocks not picked yet, best first, up to the day's `top_n`."""
    top_n = rule.top_n if top_n is None else top_n
    have = {p["symbol"] for p in picks}
    for symbol, row in sorted(rows.items(), key=lambda kv: (mod.order(kv[1]), kv[0])):
        if len(picks) >= top_n:
            return
        if symbol not in have:
            picks.append(mod.pick(symbol, at, row, scan, rule))


def from_candles(frames: dict[str, pd.DataFrame], day: dt.date, rule, mod) -> list[dict]:
    """The day's picks with the scan worked out from the candles at each read time."""
    midnight = int(dt.datetime.combine(day + dt.timedelta(days=1), dt.time(0, 0), tzinfo=IST).timestamp())
    listed = set(rule.scan_list) or set(frames)
    readers: dict = {}
    picks: list[dict] = []
    for minute in times(rule):
        at = hhmm(minute)
        if callable(rule.on_step):
            rule.on_step(at)
        if len(picks) >= rule.top_n:
            break
        have = {p["symbol"] for p in picks}
        rows: dict[str, dict] = {}
        for symbol, frame in frames.items():
            if callable(rule.should_stop) and rule.should_stop():
                return []
            if symbol in have or symbol not in listed:
                continue
            try:
                if symbol not in readers:
                    readers[symbol] = mod.reader(symbol, frame[frame["ts"].astype("int64") < midnight], day, rule)
                row = readers[symbol].at(minute)
            except Exception:  # noqa: BLE001 - one bad tape never stops the day
                log.exception("%s read failed for %s", rule.kind, symbol)
                continue
            if row:
                rows[symbol] = row
        before = len(picks)
        add(picks, rows, at, f"Worked out from the candles at {at}", rule, mod)
        if callable(rule.on_found):
            for p in picks[before:]:
                rule.on_found(at, p["symbol"], p["side"])
    return picks


def first_of_day(symbol: str, reader, rule, mod) -> dict | None:
    """One stock's pick on that day (the first read of its `reader` that finds it), whatever the other stocks do."""
    for minute in times(rule):
        row = reader.at(minute)
        if row:
            return mod.pick(symbol, hhmm(minute), row, f"Worked out from the candles at {hhmm(minute)}", rule)
    return None


def picks_for_day(frames: dict[str, pd.DataFrame], day: dt.date, rule, mod) -> list[dict]:
    """The day's picks: its saved scans' when it had usable ones, else (unless SAVED) worked out from the candles."""
    saved = rule.chosen.get(day.isoformat())
    if saved is not None and rule.source != "CANDLES":
        return [p for p in saved if p.get("symbol") in frames]
    return [] if rule.source == "SAVED" else from_candles(frames, day, rule, mod)


def put_saved(day: dt.date, rule, saved: tuple[list[dict] | None, str]) -> list[str]:
    """Keep one day's saved-scan picks and its note on the rule; the stocks picked."""
    key = day.isoformat()
    picks, note = saved
    if picks is None:
        rule.notes[key] = note + ("" if rule.source == "SAVED" else ", so worked out from the candles")
        return []
    rule.chosen[key], rule.notes[key] = picks, note
    return [p["symbol"] for p in picks]


def orders_on_arm(rule, picked: list[dict], why_with: str, why_against: str) -> dict[str, tuple[str, str]]:
    """{symbol: (LONG/SHORT, entry reason)} the replay enters at once at each stock's arm minute (empty when the bot
    waits for its own signal)."""
    if rule.enter == "WAIT":
        return {}
    why = why_against if rule.enter == "AGAINST" else why_with
    return {p["symbol"]: (p["side"], why) for p in picked if p.get("side") in ("LONG", "SHORT")}


def base_dict(rule) -> dict:
    """The fields both rules save with a run."""
    return {
        "kind": rule.kind,
        "pick_time": rule.pick_time.strftime("%H:%M"),
        "last": rule.last.strftime("%H:%M"),
        "every_min": rule.every_min,
        "source": rule.source,
        "side": rule.side,
        "enter": rule.enter,
        "top_n": rule.top_n,
        "qty": rule.qty,
        "price_min": rule.price_min,
        "price_max": rule.price_max,
        "scan_list": list(rule.scan_list),
        "chosen": {k: list(v) for k, v in rule.chosen.items()},
        "notes": dict(rule.notes),
    }


def base_from(data: dict, first: dt.time, sides: tuple[str, ...]) -> dict:
    """Those fields read back, each kept inside its bounds."""
    from scalp_picks import _hhmm

    def one_of(key, allowed, default):
        v = data.get(key)
        return v if v in allowed else default

    chosen = data.get("chosen") if isinstance(data.get("chosen"), dict) else {}
    notes = data.get("notes") if isinstance(data.get("notes"), dict) else {}
    return {
        "pick_time": _hhmm(data.get("pick_time"), first),
        "last": _hhmm(data.get("last"), dt.time(14, 30)),
        "every_min": one_of("every_min", EVERY, 15),
        "source": one_of("source", SOURCES, "CANDLES"),
        "side": one_of("side", sides, sides[0]),
        "enter": one_of("enter", ENTERS, "WAIT"),
        "top_n": max(1, min(MAX_TOP_N, int(data.get("top_n") or 10))),
        "qty": max(0, int(data.get("qty") or 0)),
        "price_min": float(data.get("price_min") or 0.0),
        "price_max": float(data.get("price_max") or 0.0),
        "scan_list": [str(s) for s in data.get("scan_list") or []],
        "chosen": {str(k): [p for p in v if isinstance(p, dict)] for k, v in chosen.items() if isinstance(v, list)},
        "notes": {str(k): str(v) for k, v in notes.items()},
    }
