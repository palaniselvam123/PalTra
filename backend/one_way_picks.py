"""One-way backtest: trade the stocks whose price had gone one way so far, from the minute that was known.

The Scalp page's One-sided tab, "Price moves one way": Past days lists the stocks that went one way ALL day, which nobody
knows before the close. This is what could be known on the day: at each read time a stock is found when, by the page's own
rule (`one_way.read`), its price since the open has moved at least `min_move` % one way with at most `max_back` % of that
given back. The prices come from

* the day's 1-minute **candles** (`source` CANDLES, the default): the open, then every 5-minute close, read every
  `every_min` minutes from `pick_time` to `last`; or
* the day's **saved Most active scans** (SAVED): each scan's own prices, tradable from the minute after the stock was read;
  BOTH = saved ones, else the candles.

`max_turn` keeps only stocks whose reversal chance (`one_way.turn_chance`) is at most that %. A stock counts once a day,
from the first read that finds it; at the same minute the biggest move first. `enter`: WAIT = armed, the bot waits for its
own signal; WITH = entered at once the way it moves; AGAINST = the other way (a bet that it reverses). Practice money.
"""
from __future__ import annotations

import datetime as dt
import sys
from dataclasses import dataclass, field

import pandas as pd

import day_picks
import one_way

KIND = "ONEWAY"
SOURCE_LABEL = "One-way price"
SIDES = ("BOTH", "UP", "DOWN")
#: Entry reasons of the at-once orders (strategy_engine.ENTRY_REASONS).
WHY_WITH = "ONE_WAY"
WHY_AGAINST = "ONE_WAY_FADE"
OPEN = 9 * 60 + 15
CANDLE = 5
#: Nothing can be found before the page's own 45 minutes of prices.
FIRST = dt.time(10, 0)


@dataclass
class OneWayPickRule:
    pick_time: dt.time = FIRST           # the first read of the day (the name every pick rule uses)
    last: dt.time = dt.time(14, 30)
    every_min: int = 15
    source: str = "CANDLES"
    side: str = "BOTH"
    enter: str = "WAIT"
    min_move: float = one_way.DEFAULT_MOVE
    max_back: float = one_way.DEFAULT_BACK
    max_turn: int = 100                  # reversal chance at most, 100 = any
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
        return {**day_picks.base_dict(self), "min_move": self.min_move, "max_back": self.max_back, "max_turn": self.max_turn}


def rule_from_dict(data: dict) -> OneWayPickRule:
    def num(key, default):
        try:
            return float(data[key])
        except (KeyError, TypeError, ValueError):
            return float(default)

    move, back = one_way._limits(num("min_move", one_way.DEFAULT_MOVE), num("max_back", one_way.DEFAULT_BACK))
    return OneWayPickRule(**day_picks.base_from(data, FIRST, SIDES), min_move=move, max_back=back,
                          max_turn=int(max(0, min(100, num("max_turn", 100)))))


def find(times: list[int], prices: list[float], rule: OneWayPickRule) -> dict | None:
    """The stock's row on the prices known so far (the last one = now), when it passes the rule."""
    import auto_arm

    if len(prices) < one_way.MIN_READS or times[0] > one_way.START_BY or times[-1] - times[0] < one_way.LIVE_FROM_MIN:
        return None
    got = one_way.read(times, prices)
    if not one_way._passes(got, rule.min_move, rule.max_back) or (rule.side != "BOTH" and got["side"] != rule.side):
        return None
    chance = one_way.turn_chance(got["move_pct"], got["back_share"], times[-1])
    if rule.max_turn < 100 and (chance is None or chance > rule.max_turn):
        return None
    if not auto_arm.price_ok(prices[-1], rule.price_min, rule.price_max):
        return None
    return {**got, "turn_pct": chance, "price": prices[-1]}


def order(row: dict) -> tuple:
    return (-abs(row["move_pct"]),)


def pick(symbol: str, at: str, row: dict, scan: str, rule: OneWayPickRule) -> dict:
    way = "LONG" if row["side"] == "UP" else "SHORT"
    chance = f", reversal chance {row['turn_pct']} %" if row.get("turn_pct") is not None else ""
    return {
        "symbol": symbol.upper(), "at": at, "side": day_picks.trade_side(way, rule.enter), "way": way,
        "source": SOURCE_LABEL, "price": round(row["price"], 2), "move_pct": row["move_pct"], "back_share": row["back_share"],
        "turn_pct": row.get("turn_pct"),
        "why": f"{scan}: {'up' if way == 'LONG' else 'down'} {abs(row['move_pct']):.2f} % since the open, "
               f"{row['back_share']:.0f} % of it given back{chance}. {day_picks.how(way, rule.enter).capitalize()}.",
    }


def candle_prices(frame: pd.DataFrame, day: dt.date) -> tuple[list[int], list[float]]:
    """(minutes of the day, prices): the day's open, then the close of each 5 minutes at the minute it closed."""
    bars = day_picks.day_frame(frame, day)
    if bars.empty:
        return [], []
    minutes = ((bars["ts"].astype("int64") + 19_800) % 86_400 // 60).tolist()
    closes = bars["close"].astype(float).tolist()
    t, p = [minutes[0]], [float(bars["open"].iloc[0])]
    for i, m in enumerate(minutes):
        end = OPEN + ((m - OPEN) // CANDLE + 1) * CANDLE
        if t[-1] == end:
            p[-1] = closes[i]
        else:
            t.append(end)
            p.append(closes[i])
    return t, p


class reader:  # noqa: N801 - the name day_picks reads
    def __init__(self, symbol: str, frame: pd.DataFrame, day: dt.date, rule: OneWayPickRule) -> None:
        self.rule = rule
        self.t, self.p = candle_prices(frame, day)

    def at(self, minute: int) -> dict | None:
        n = sum(1 for t in self.t if t <= minute)
        if not n or minute - self.t[n - 1] > day_picks.STALE_MIN:
            return None
        return find(self.t[:n], self.p[:n], self.rule)


def from_scans(day: str, rule: OneWayPickRule, history=None) -> tuple[list[dict] | None, str]:
    """(the day's picks, a plain note) from the day's saved Most active scans; None when they cannot be used. Blocking."""
    if history is None:
        import scan_history as history  # noqa: PLC0415
    series = one_way.day_series(day, history)
    if not series:
        return None, "no saved Most active scan"
    if one_way.closed_market(series):
        return [], "the market was closed"
    start = min(s["t"][0] for s in series.values())
    if start > one_way.START_BY:
        return None, f"its saved scans only began at {day_picks.hhmm(start)}"
    lo, hi = day_picks.minute_of(rule.pick_time), day_picks.minute_of(rule.last)
    found: dict[int, dict[str, dict]] = {}
    for symbol, seq in series.items():
        for n, minute in enumerate(seq["t"], start=1):
            if lo <= minute <= hi:
                row = find(seq["t"][:n], seq["p"][:n], rule)
                if row:
                    # Read during that minute, so tradable from the next one.
                    found.setdefault(minute, {})[str(symbol).upper()] = row
                    break
    picks: list[dict] = []
    for minute in sorted(found):
        day_picks.add(picks, found[minute], day_picks.hhmm(minute + 1), f"Saved scan, read {day_picks.hhmm(minute)}", rule, _SELF)
    return picks, f"saved scans from {day_picks.hhmm(start)}, {len(picks)} stock(s)"


def warmup_days(rule: OneWayPickRule) -> int:  # noqa: ARG001
    """The rule reads only the day itself."""
    return 0


def picks_for_day(frames: dict[str, pd.DataFrame], day: dt.date, rule: OneWayPickRule) -> list[dict]:
    return day_picks.picks_for_day(frames, day, rule, _SELF)


def orders_on_arm(rule, picked: list[dict]) -> dict[str, tuple[str, str]]:
    return day_picks.orders_on_arm(rule, picked, WHY_WITH, WHY_AGAINST)


_SELF = sys.modules[__name__]
