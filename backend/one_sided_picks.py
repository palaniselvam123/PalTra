"""One-sided backtest: trade the stocks that went one-sided in the saved Most active scans, from the minute they did.

The third part of the Scalp page's "One-sided" tab (`one_sided.py` reads the groups). For each day of the range, the
day's saved Most active scans (scan_history, kind `active`, from 2 Nov 2026) are read in time order and every stock is
sorted into its one-sided group (`one_sided.classify`: locked at a circuit, only buyers / sellers waiting, near a
circuit, one side heavy). A stock is picked the first time it lands in one of the ticked groups between `pick_time` and
`last`, on the ticked side, and inside the money and price filters; it counts once a day, at most `top_n` a day, earliest
first (at the same minute the stronger group first). It is traded from the minute after its own order-book read
(`read_at`, else the scan's start): a pass reads the stocks one after another, so nobody could have seen it earlier.

How it is entered (`enter`):

* `WAIT` (default): armed from that minute; the bot waits for its own next signal and trades on its own settings;
* `WITH`: entered at once the way the orders point (buyers → buy, sellers → sell), then the bot's own exits;
* `AGAINST`: entered at once the other way (a fade of the crowd), then the bot's own exits.

A day on which hardly any price moved (a holiday: the auto scan keeps saving Groww's leftover books, which all look
one-sided) gives no picks. The picks are worked out before the run (`choose_for_day`, on this server's saved scans or
the desk's over the link) and saved with it, so Resume plays the same. Practice money; no order, nothing armed.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import one_sided

KIND = "ONESIDED"
#: The source chip of a picked stock; it holds "Most active" so the bot's Most active rules see it as one
#: (pressure_exit.from_most_active), as for the other picks taken from saved Most active scans.
SOURCE_LABEL = "One-sided (Most active)"
MAX_TOP_N = 50
MAX_UNIVERSE = 400
SIDES = ("BOTH", "BUY", "SELL")
ENTERS = ("WAIT", "WITH", "AGAINST")
#: Entry reasons of the at-once orders (strategy_engine.ENTRY_REASONS).
WHY_WITH = "ONE_SIDED"
WHY_AGAINST = "ONE_SIDED_FADE"
LATEST = dt.time(15, 0)
#: The last minute a pick can still be traded from (the bot's own cut-off still applies).
LAST_TRADE = "15:25"


@dataclass
class OneSidedRule:
    pick_time: dt.time = dt.time(9, 15)        # read the scans from (the name every pick rule uses)
    last: dt.time = dt.time(14, 30)
    groups: list[str] = field(default_factory=lambda: list(one_sided.KINDS))
    side: str = "BOTH"                         # BOTH / BUY (buyers one-sided) / SELL
    heavy: float = one_sided.DEFAULT_HEAVY
    near: float = one_sided.DEFAULT_NEAR
    top_n: int = 10
    qty: int = 0                               # shares per picked stock, 0 = the bot's own quantity
    min_value_cr: float = 0.0
    price_min: float = 0.0
    price_max: float = 0.0
    enter: str = "WAIT"
    until: dt.time | None = None
    #: day (ISO) → the picks worked out before the run (choose_for_day), saved with it for Resume.
    chosen: dict[str, list[dict]] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)
    kind: str = KIND

    def as_dict(self) -> dict:
        return {
            "kind": KIND,
            "pick_time": self.pick_time.strftime("%H:%M"),
            "last": self.last.strftime("%H:%M"),
            "groups": list(self.groups),
            "side": self.side,
            "heavy": self.heavy,
            "near": self.near,
            "top_n": self.top_n,
            "qty": self.qty,
            "min_value_cr": self.min_value_cr,
            "price_min": self.price_min,
            "price_max": self.price_max,
            "enter": self.enter,
            "until": self.until.strftime("%H:%M") if self.until else None,
            "chosen": {k: list(v) for k, v in self.chosen.items()},
            "notes": dict(self.notes),
        }

    def query(self) -> dict:
        """The settings choose_for_day reads (sent to the desk over the link)."""
        return {k: v for k, v in self.as_dict().items() if k not in ("chosen", "notes", "kind", "until")}


def clean_groups(keys) -> list[str]:
    out = [str(k).upper() for k in (keys or []) if str(k).upper() in one_sided.KINDS]
    return list(dict.fromkeys(out)) or list(one_sided.KINDS)


def _hhmm(value, default):
    try:
        hh, mm = str(value).split(":")[:2]
        return dt.time(int(hh), int(mm))
    except (TypeError, ValueError):
        return default


def rule_from_dict(data: dict) -> OneSidedRule:
    chosen = data.get("chosen") if isinstance(data.get("chosen"), dict) else {}
    notes = data.get("notes") if isinstance(data.get("notes"), dict) else {}

    def num(key, default, lo, hi):
        try:
            v = float(data.get(key) if data.get(key) is not None else default)
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    side = str(data.get("side") or "BOTH").upper()
    enter = str(data.get("enter") or "WAIT").upper()
    return OneSidedRule(
        pick_time=_hhmm(data.get("pick_time"), dt.time(9, 15)),
        last=_hhmm(data.get("last"), dt.time(14, 30)),
        groups=clean_groups(data.get("groups")),
        side=side if side in SIDES else "BOTH",
        heavy=num("heavy", one_sided.DEFAULT_HEAVY, 55.0, 100.0),
        near=num("near", one_sided.DEFAULT_NEAR, 0.1, 20.0),
        top_n=int(num("top_n", 10, 1, MAX_TOP_N)),
        qty=int(num("qty", 0, 0, 1_000_000)),
        min_value_cr=num("min_value_cr", 0.0, 0.0, 100_000.0),
        price_min=num("price_min", 0.0, 0.0, 1_000_000.0),
        price_max=num("price_max", 0.0, 0.0, 1_000_000.0),
        enter=enter if enter in ENTERS else "WAIT",
        until=_hhmm(data.get("until"), None) if data.get("until") else None,
        chosen={str(k): [p for p in v if isinstance(p, dict)] for k, v in chosen.items() if isinstance(v, list)},
        notes={str(k): str(v) for k, v in notes.items()},
    )


def _passes(row: dict, rule: OneSidedRule) -> bool:
    import auto_arm

    if (one_sided._f(row.get("value_cr")) or 0.0) < rule.min_value_cr:
        return False
    return auto_arm.price_ok(row.get("ltp"), rule.price_min, rule.price_max)


def trade_side(orders: str, enter: str) -> str:
    """LONG / SHORT the stock is entered on: the orders' way, or the other way for a fade."""
    with_orders = "LONG" if orders == "BUY" else "SHORT"
    if enter == "AGAINST":
        return "SHORT" if with_orders == "LONG" else "LONG"
    return with_orders


def choose_for_day(scans: list[dict], rule: OneSidedRule) -> tuple[list[dict], str]:
    """The day's picks from its saved Most active scans (each {as_of, rows}) and a plain note.

    Each pick: {symbol, at "HH:MM", side LONG/SHORT (the trade), orders BUY/SELL, kind, label, buy_pct, price, source,
    why}."""
    series = one_sided._series(scans, lambda s: [r for r in s.get("rows") or [] if isinstance(r, dict)])
    if not series:
        return [], "no saved Most active scans in the session"
    if one_sided._frozen(series):
        return [], "the market was closed (hardly any price moved)"
    groups = set(clean_groups(rule.groups))
    sides = ("BUY", "SELL") if rule.side == "BOTH" else (rule.side,)
    lo, hi = one_sided._minute(rule.pick_time), one_sided._minute(rule.last)
    found = []
    for symbol, seq in series.items():
        for minute, clock, row in seq:
            if not (lo <= minute <= hi):
                continue
            kind = one_sided.classify(row, rule.heavy, rule.near)
            if kind is None or kind not in groups or one_sided.SIDE_OF[kind] not in sides or not _passes(row, rule):
                continue
            found.append((minute, one_sided.RANK[kind], -(one_sided._f(row.get("value_cr")) or 0.0), str(symbol), clock, kind, row))
            break
    found.sort()
    picks: list[dict] = []
    for minute, _rank, _value, symbol, clock, kind, row in found:
        if len(picks) >= rule.top_n:
            break
        at = dt.datetime.combine(dt.date(2000, 1, 1), dt.time(minute // 60, minute % 60)) + dt.timedelta(minutes=1)
        at_text = max("09:16", at.strftime("%H:%M"))
        if at_text >= LAST_TRADE:
            continue
        orders = one_sided.SIDE_OF[kind]
        share = one_sided.raw_share(row.get("buy_qty"), row.get("sell_qty"))
        buy_pct = round(share * 100, 1) if share is not None else None
        price = one_sided._f(row.get("ltp"))
        side = trade_side(orders, rule.enter)
        if rule.enter == "WAIT":
            how = "the bot waits for its own signal"
        else:
            how = f"entered at once ({'buy' if side == 'LONG' else 'sell'}{', against the orders' if rule.enter == 'AGAINST' else ''})"
        detail = f"buyers {buy_pct:g} %" if buy_pct is not None else "share not known"
        picks.append({
            "symbol": symbol.upper(), "at": at_text, "side": side, "orders": orders, "kind": kind,
            "label": one_sided.LABEL[kind], "buy_pct": buy_pct, "price": price, "read": clock,
            "source": SOURCE_LABEL,
            "why": f"Read {clock}: {one_sided.LABEL[kind]} ({detail}"
                   f"{f', Rs {price:g}' if price else ''}). Traded from {at_text}; {how}.",
        })
    if not picks:
        return [], f"no stock went one-sided in the ticked groups between {rule.pick_time:%H:%M} and {rule.last:%H:%M}"
    return picks, f"{len(picks)} stock(s), first at {picks[0]['at']}"


def picks_for_day(frames: dict, day: dt.date, rule: OneSidedRule) -> list[dict]:
    """The picks worked out before the run, for the stocks whose candles were loaded."""
    return [p for p in rule.chosen.get(day.isoformat(), []) if p.get("symbol") in frames]


def orders_on_arm(rule, picked: list[dict]) -> dict[str, tuple[str, str]]:
    """{symbol: (LONG/SHORT, entry reason)} the replay enters at once at each stock's arm minute (empty when the bot
    waits for its own signal)."""
    enter = getattr(rule, "enter", "WAIT")
    if getattr(rule, "kind", None) != KIND or enter == "WAIT":
        return {}
    why = WHY_AGAINST if enter == "AGAINST" else WHY_WITH
    return {p["symbol"]: (p["side"], why) for p in picked if p.get("side") in ("LONG", "SHORT")}
