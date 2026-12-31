"""Turning backtest: trade the stocks the Turning scan listed on past days, each only from the minute it was listed.

Owner's request (the Turning tab had no history and no backtest). For each day the stocks come from

* the scan **worked out from that day's candles** (`turn_scan.decide` on the candles closed by then) every `every_min`
  minutes from `pick_time` to `last` (`source` CANDLES, the default); or
* the day's **saved Turning scans** (scan_history, kind "turn", kept since this was added) made with the same choices
  (SAVED), tradable only from the minute after each finished; BOTH = saved ones, else the candles.

A stock counts once a day, from the first scan that lists it and passes the filters (way, trend at least, cross within,
price); at the same minute the soonest cross comes first. `enter`: WAIT = armed, the bot waits for its own signal; WITH =
entered at once the way it is turning; AGAINST = the other way. The bot's own settings do the rest. Practice money.
"""
from __future__ import annotations

import datetime as dt
import sys
from dataclasses import dataclass, field

import pandas as pd

import cross_scan
import day_picks
import turn_scan
from candles import resample
from groww_client import IST

KIND = "TURN"
SOURCE_LABEL = "Turning scan"
SIDES = ("BOTH", "LONG", "SHORT")
#: Entry reasons of the at-once orders (strategy_engine.ENTRY_REASONS).
WHY_WITH = "TURN_SCAN"
WHY_AGAINST = "TURN_SCAN_FADE"


@dataclass
class TurnPickRule:
    pick_time: dt.time = dt.time(9, 45)  # the first scan time of the day (the name every pick rule uses)
    last: dt.time = dt.time(14, 30)
    every_min: int = 15
    source: str = "CANDLES"
    side: str = "BOTH"                   # the way it is turning
    enter: str = "WAIT"
    minutes: int = 5
    sma_fast: int = 9
    sma_slow: int = 21
    look: str = "CANDLES"
    count: int = turn_scan.DEFAULT_COUNT
    rule: str = "COLOUR"
    need_fast: bool = True
    v_min: float = turn_scan.DEFAULT_V_MIN
    min_trend: int = 0                   # candles the trend must have lasted, 0 = any
    within_min: int = 0                  # minutes to the SMA cross at most, 0 = any
    top_n: int = 10
    qty: int = 0                         # shares per picked stock, 0 = the bot's own quantity
    price_min: float = 0.0
    price_max: float = 0.0
    scan_list: list[str] = field(default_factory=list)
    chosen: dict[str, list[dict]] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    kind: str = KIND
    until: dt.time | None = None
    on_step: object = field(default=None, repr=False, compare=False)
    on_found: object = field(default=None, repr=False, compare=False)
    should_stop: object = field(default=None, repr=False, compare=False)

    def as_dict(self) -> dict:
        return {
            **day_picks.base_dict(self), "minutes": self.minutes, "sma_fast": self.sma_fast, "sma_slow": self.sma_slow,
            "look": self.look, "count": self.count, "rule": self.rule, "need_fast": self.need_fast, "v_min": self.v_min,
            "min_trend": self.min_trend, "within_min": self.within_min,
        }


def rule_from_dict(data: dict, sma_fast: int = 9, sma_slow: int = 21) -> TurnPickRule:
    def one_of(key, allowed, default):
        v = data.get(key)
        return v if v in allowed else default

    return TurnPickRule(
        **day_picks.base_from(data, dt.time(9, 45), SIDES),
        minutes=one_of("minutes", turn_scan.CANDLE_CHOICES, 5),
        sma_fast=int(data.get("sma_fast") or sma_fast),
        sma_slow=int(data.get("sma_slow") or sma_slow),
        look=one_of("look", turn_scan.LOOKS, "CANDLES"),
        count=max(1, min(turn_scan.MAX_COUNT, int(data.get("count") or turn_scan.DEFAULT_COUNT))),
        rule=one_of("rule", turn_scan.RULES, "COLOUR"),
        need_fast=data.get("need_fast") is not False,
        v_min=max(turn_scan.V_MIN, min(turn_scan.V_MAX, float(data.get("v_min") or turn_scan.DEFAULT_V_MIN))),
        min_trend=max(0, int(data.get("min_trend") or 0)),
        within_min=max(0, int(data.get("within_min") or 0)),
    )


def passes(row: dict, rule: TurnPickRule) -> bool:
    """One Turning row against the run's own filters."""
    import auto_arm

    if row.get("turn") not in ("LONG", "SHORT") or (rule.side != "BOTH" and row["turn"] != rule.side):
        return False
    if rule.min_trend and int(row.get("trend_candles") or 0) < rule.min_trend:
        return False
    if rule.within_min:
        away = row.get("minutes_to_cross")
        if away is None or float(away) > rule.within_min:
            return False
    return auto_arm.price_ok(row.get("close"), rule.price_min, rule.price_max)


def order(row: dict) -> tuple:
    """As the scan lists them: soonest cross first, then the longest run, then the longest trend."""
    away = row.get("minutes_to_cross")
    return (float(away) if away is not None else 1e9, -int(row.get("counter_candles") or 0), -int(row.get("trend_candles") or 0))


def pick(symbol: str, at: str, row: dict, scan: str, rule: TurnPickRule) -> dict:
    up = row["turn"] == "LONG"
    why = [f"was {'falling' if up else 'rising'}, turning {'up' if up else 'down'}"]
    if row.get("counter_candles"):
        why.append(f"{row['counter_candles']} candles since {row.get('counter_since')}")
    if row.get("v_sharp") is not None:
        why.append(f"V {row['v_sharp']:.2f}")
    if row.get("minutes_to_cross") is not None:
        why.append(f"cross in about {float(row['minutes_to_cross']):.0f} min")
    return {
        "symbol": symbol.upper(), "at": at, "side": day_picks.trade_side(row["turn"], rule.enter), "way": row["turn"],
        "source": SOURCE_LABEL, "price": row.get("close"), "trend_candles": row.get("trend_candles"),
        "counter_candles": row.get("counter_candles"), "v_sharp": row.get("v_sharp"),
        "minutes_to_cross": row.get("minutes_to_cross"),
        "why": f"{scan}: {', '.join(why)} (SMA {rule.sma_fast}/{rule.sma_slow}, {rule.minutes}-min candles). "
               f"{day_picks.how(row['turn'], rule.enter).capitalize()}.",
    }


class reader:  # noqa: N801 - the name day_picks reads
    """One stock's day: candles and averages worked out once, each read uses only the candles closed by then."""

    def __init__(self, symbol: str, frame: pd.DataFrame, day: dt.date, rule: TurnPickRule) -> None:
        self.symbol, self.rule = symbol, rule
        self.midnight = int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=IST).timestamp())
        end = dt.datetime.combine(day, dt.time(15, 30), tzinfo=IST)
        known = frame[frame["ts"].astype("int64") + 60 <= int(end.timestamp())]
        known = cross_scan.cut_window(known, end, cross_scan.window_days(rule.minutes, rule.sma_slow))
        self.minute_ts = known["ts"].astype("int64").to_numpy()
        bars = resample(known, rule.minutes) if len(known) else None
        self.closed = turn_scan.prepare(bars, rule.sma_fast, rule.sma_slow)
        self.ends = self.closed["ts"].astype("int64").to_numpy() + rule.minutes * 60 if self.closed is not None else None

    def at(self, minute: int) -> dict | None:
        now, r = self.midnight + minute * 60, self.rule
        if self.closed is None:
            return None
        done = int((self.minute_ts + 60 <= now).sum())
        if not done or now - int(self.minute_ts[done - 1]) > day_picks.STALE_MIN * 60:
            return None
        row = turn_scan.decide(
            self.closed.iloc[: int((self.ends <= now).sum())], r.sma_fast, r.sma_slow, r.minutes, symbol=self.symbol,
            count=r.count, rule=r.rule, need_fast=r.need_fast, look=r.look, v_min=r.v_min,
        )
        out = row.as_dict() if row else None
        return out if out and passes(out, r) else None


def saved_scans(day: dt.date) -> list[dict]:
    """The day's saved Turning scans on this server, oldest first, with their rows."""
    import scan_history

    found = (scan_history.get(int(r["id"])) for r in scan_history.runs(day.isoformat(), "turn"))
    return [s for s in found if s]


def _same_choices(scan: dict, rule: TurnPickRule) -> bool:
    """Was this scan made with the run's candle, averages and turn rule? A looser one (fewer candles, a gentler V)
    still lists every stock the run wants, and its rows are checked again."""
    m = scan.get("meta") or {}
    if (scan.get("minutes"), m.get("sma_fast"), m.get("sma_slow")) != (rule.minutes, rule.sma_fast, rule.sma_slow):
        return False
    if m.get("look") != rule.look:
        return False
    if rule.look != "V" and (m.get("rule") != rule.rule or bool(m.get("need_fast")) != rule.need_fast or int(m.get("count") or 99) > rule.count):
        return False
    return rule.look == "CANDLES" or float(m.get("v_min") or 9) <= rule.v_min + 1e-9


def _row_ok(row: dict, rule: TurnPickRule) -> bool:
    if rule.look != "V" and int(row.get("counter_candles") or 0) < rule.count:
        return False
    if rule.look != "CANDLES" and float(row.get("v_sharp") or 0) < rule.v_min:
        return False
    return passes(row, rule)


def from_scans(scans: list[dict], rule: TurnPickRule) -> tuple[list[dict] | None, str]:
    """(the day's picks, a plain note) from its saved Turning scans; None when no saved scan can be used."""
    from cross_picks import _clock

    usable, other = [], 0
    for s in scans:
        start = _clock(s.get("as_of"))
        if start is None or not (rule.pick_time <= start.time().replace(second=0, microsecond=0) <= rule.last):
            continue
        if not _same_choices(s, rule):
            other += 1
            continue
        # Its stocks were on the page only once the pass had ended.
        end = _clock(s.get("finished_at"))
        end = end if end is not None and end >= start and end.date() == start.date() else start
        at = (end.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)).strftime("%H:%M")
        if at < day_picks.LAST_TRADE:
            usable.append((at, start, s))
    if not usable:
        if other:
            return None, f"its {other} saved Turning scan(s) used other choices"
        return None, f"no saved Turning scan between {rule.pick_time:%H:%M} and {rule.last:%H:%M}"
    picks: list[dict] = []
    for at, start, s in sorted(usable, key=lambda u: (u[0], u[1])):
        rows = {str(r["symbol"]).upper(): r for r in s.get("rows") or [] if isinstance(r, dict) and r.get("symbol") and _row_ok(r, rule)}
        day_picks.add(picks, rows, at, f"Saved scan {start:%H:%M}, finished before {at}", rule, _SELF)
    return picks, f"{len(usable)} saved scan(s), {len(picks)} stock(s)"


def warmup_days(rule: TurnPickRule) -> int:
    """Calendar days of candles before the first day, so the slow average is formed as a live scan's is."""
    return 0 if rule.source == "SAVED" else cross_scan.window_days(rule.minutes, rule.sma_slow)


def picks_for_day(frames: dict[str, pd.DataFrame], day: dt.date, rule: TurnPickRule) -> list[dict]:
    return day_picks.picks_for_day(frames, day, rule, _SELF)


def orders_on_arm(rule, picked: list[dict]) -> dict[str, tuple[str, str]]:
    return day_picks.orders_on_arm(rule, picked, WHY_WITH, WHY_AGAINST)


_SELF = sys.modules[__name__]
