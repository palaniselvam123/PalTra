"""News backtest: trade past headlines from the minute they came out, by tag (High positive, Medium negative, ...).

Owner's request: which news is worth trading? `news_events.py` reads the days' NSE filings (and, when asked, newspaper
headlines) and tags each one by the app's word rules. For each day of the range a stock is picked on its **first**
headline with a ticked tag, once a day, at most `top_n` a day in the order the news came out:

* **news in the session** (09:20 to `last`): traded from the next whole minute after its release plus `delay` minutes
  (the live watcher reads NSE once a minute, so nobody could have been faster);
* **news before the open** (`overnight`, on): everything out after the last session's 15:30, weekends and holidays
  included, is traded at 09:20, the first minute a bot may order. Later news of the day (after 15:30) belongs to the
  next session.

`enter`: `WITH` the news' way (good news buys, bad news sells short), `AGAINST` the other way (a fade), or `WAIT` = the
stock is only armed and the bot waits for its own signal. At-once orders go through the bot's `direct_order` like a live
news entry (entry reason `NEWS:<tag>` / `NEWS_FADE:<tag>`): no cross and no entry check is read; market hours, the
cut-off, the caps, the stop and every exit are the bot's own. With `only` (on) nothing else opens a trade on the picked
stocks, so the result is the news' own; `hold_min` closes the trade after that many minutes when the bot has not.
`max_move` skips a stock that already moved more than that % the news' way before it could be traded; `max_against` one
whose price went that % or more against the order over the `AGAINST_MIN` minutes before it (at the open: since the last
session's close). Not read when the bot waits for its own signal.

The events are read before the run and saved with it (`events`), so Resume plays the same. Practice money; no order,
nothing armed.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import pandas as pd

import news_events
from groww_client import IST

KIND = "NEWS"
SOURCE_LABEL = "News"
MAX_TOP_N = 50
MAX_UNIVERSE = 400
TAGS = news_events.TAGS
DEFAULT_TAGS = ("HIGH_POSITIVE", "HIGH_NEGATIVE", "MEDIUM_POSITIVE", "MEDIUM_NEGATIVE")
ENTERS = ("WITH", "AGAINST", "WAIT")
WHY_WITH = "NEWS"
WHY_AGAINST = "NEWS_FADE"
#: Exit reason of a trade closed by `hold_min`.
HOLD_EXIT = "NEWS_HOLD_OVER"
OPEN_AT = dt.time(9, 20)  # strategy_engine.OPENING_BUFFER_END: no order before it
SESSION_OPEN = dt.time(9, 15)
SESSION_CLOSE = dt.time(15, 30)
LATEST = dt.time(15, 0)
#: From here the price AGAINST_MIN earlier is today's own (the 09:15 candle has closed by then).
AGAINST_FROM = dt.time(9, 31)
MAX_DELAY = 60
MAX_HOLD = 360
#: `max_against` compares the price at the order with the price this many minutes earlier.
AGAINST_MIN = 15


@dataclass
class NewsRule:
    tags: list[str] = field(default_factory=lambda: list(DEFAULT_TAGS))
    enter: str = "WITH"
    overnight: bool = True
    session: bool = True                       # trade news that comes out during the day
    last: dt.time = dt.time(14, 45)            # the latest news of the day that is traded
    delay: int = 1
    hold_min: int = 0
    only: bool = True
    max_move: float = 0.0
    max_against: float = 0.0                   # 0 = off
    top_n: int = 10
    qty: int = 0
    price_min: float = 0.0
    price_max: float = 0.0
    google: bool = False
    until: dt.time | None = None
    #: The stocks whose news is read (Carry on reads the added days for the same ones).
    scan_list: list[str] = field(default_factory=list)
    #: The ticked tags' headlines, oldest first: {symbol, at, tag, title, url, source}.
    events: list[dict] = field(default_factory=list)
    notes: dict[str, str] = field(default_factory=dict)
    pick_time: dt.time = OPEN_AT               # the name every pick rule uses
    kind: str = KIND
    #: day → headlines not traded, with why (saved with the picks).
    left_out: dict[str, list[dict]] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "kind": KIND,
            "pick_time": self.pick_time.strftime("%H:%M"),
            "tags": list(self.tags),
            "enter": self.enter,
            "overnight": self.overnight,
            "session": self.session,
            "last": self.last.strftime("%H:%M"),
            "delay": self.delay,
            "hold_min": self.hold_min,
            "only": self.only,
            "max_move": self.max_move,
            "max_against": self.max_against,
            "top_n": self.top_n,
            "qty": self.qty,
            "price_min": self.price_min,
            "price_max": self.price_max,
            "google": self.google,
            "until": self.until.strftime("%H:%M") if self.until else None,
            "scan_list": list(self.scan_list),
            "events": list(self.events),
            "notes": dict(self.notes),
        }


def clean_tags(tags) -> list[str]:
    return [t for t in TAGS if t in {str(x).upper() for x in tags or []}]


def _int(value, low: int, high: int, default: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def rule_from_dict(data: dict) -> NewsRule:
    from scalp_picks import _hhmm

    enter = str(data.get("enter") or "WITH").upper()
    notes = data.get("notes") if isinstance(data.get("notes"), dict) else {}
    left = data.get("left_out") if isinstance(data.get("left_out"), dict) else {}
    return NewsRule(
        tags=clean_tags(data.get("tags")) or list(DEFAULT_TAGS),
        enter=enter if enter in ENTERS else "WITH",
        overnight=bool(data.get("overnight", True)),
        session=bool(data.get("session", True)),
        last=_hhmm(data.get("last"), dt.time(14, 45)),
        delay=_int(data.get("delay"), 0, MAX_DELAY, 1),
        hold_min=_int(data.get("hold_min"), 0, MAX_HOLD, 0),
        only=bool(data.get("only", True)),
        max_move=float(data.get("max_move") or 0.0),
        max_against=float(data.get("max_against") or 0.0),
        top_n=_int(data.get("top_n"), 1, MAX_TOP_N, 10),
        qty=max(0, int(data.get("qty") or 0)),
        price_min=float(data.get("price_min") or 0.0),
        price_max=float(data.get("price_max") or 0.0),
        google=bool(data.get("google")),
        until=_hhmm(data.get("until"), None) if data.get("until") else None,
        scan_list=[str(s) for s in data.get("scan_list") or []],
        events=[e for e in data.get("events") or [] if isinstance(e, dict)],
        notes={str(k): str(v) for k, v in notes.items()},
        left_out={str(k): [x for x in v if isinstance(x, dict)] for k, v in left.items() if isinstance(v, list)},
    )


def _part(at: dt.datetime) -> int:
    """Before the open / in the session / after the close of its calendar day."""
    return 0 if at.time() < OPEN_AT else 1 if at.time() < SESSION_CLOSE else 2


def keep_events(items: list[dict], tags: list[str]) -> list[dict]:
    """The scored items a run needs: ticked tags only, a stock's first of each tag in each part of a day (the rest of
    that part could never be picked), small enough to be saved with the run."""
    out, seen = [], set()
    for it in sorted(items, key=lambda i: i["at"]):
        if it.get("tag") not in tags:
            continue
        key = (it["symbol"], it["tag"], it["at"][:10], _part(dt.datetime.fromisoformat(it["at"])))
        if key in seen:
            continue
        seen.add(key)
        text = it["title"] if not it.get("detail") or it.get("kind") == "news" else f"{it['title']}: {it['detail']}"
        out.append({"symbol": it["symbol"], "at": it["at"], "tag": it["tag"], "title": text[:news_events.TITLE_MAX],
                    "url": str(it.get("url") or "")[:400], "source": it.get("source") or ""})
    return out


def previous_session(frames: dict[str, pd.DataFrame], day: dt.date) -> dt.date:
    """The last day before `day` with candles (so news on a holiday or a weekend is traded the next morning)."""
    midnight = int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=IST).timestamp())
    last = 0
    for f in frames.values():
        ts = f["ts"].astype("int64")
        before = ts[ts < midnight]
        if len(before):
            last = max(last, int(before.max()))
    if last:
        return dt.datetime.fromtimestamp(last, IST).date()
    back = day - dt.timedelta(days=1)
    while back.weekday() >= 5:
        back -= dt.timedelta(days=1)
    return back


def trade_minute(at: dt.datetime, day: dt.date, rule: NewsRule) -> dt.time | None:
    """The first minute this headline can be traded on `day` (IST), None when it is not for this run."""
    if at.date() < day or at.time() < OPEN_AT:
        return OPEN_AT if rule.overnight else None
    if not rule.session or at.time().replace(second=0, microsecond=0) > rule.last:
        return None
    first = at.replace(second=0, microsecond=0) + dt.timedelta(minutes=1 + rule.delay)
    return first.time() if first.date() == day and first.time() < dt.time(15, 25) else None


def _last_close(frame: pd.DataFrame, before: dt.datetime) -> float | None:
    """The close of the last 1-minute candle finished by `before`."""
    known = frame[frame["ts"].astype("int64") + 60 <= int(before.timestamp())]
    return float(known["close"].iloc[-1]) if len(known) else None


def _time_word(at: dt.datetime, day: dt.date) -> str:
    return at.strftime("%H:%M") if at.date() == day else at.strftime("%d %b %H:%M")


def picks_for_day(frames: dict[str, pd.DataFrame], day: dt.date, rule: NewsRule) -> list[dict]:
    """The day's picks in the order they can be traded; what was left out goes on `rule.left_out`."""
    since = dt.datetime.combine(previous_session(frames, day), SESSION_CLOSE, tzinfo=IST)
    until = dt.datetime.combine(day, SESSION_CLOSE, tzinfo=IST)
    midnight = int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=IST).timestamp())
    picks: list[dict] = []
    left: list[dict] = []
    done: set[str] = set()
    todo = []
    for e in rule.events:
        at = dt.datetime.fromisoformat(e["at"])
        if e.get("tag") not in rule.tags or not since <= at < until or e["symbol"] not in frames:
            continue
        when = trade_minute(at, day, rule)
        if when is not None:
            todo.append((when, at, e))
    for when, at, e in sorted(todo, key=lambda t: (t[0], t[1], t[2]["symbol"])):
        name = e["symbol"]
        if name in done:
            continue
        frame = frames[name]
        now = dt.datetime.combine(day, when, tzinfo=IST)
        row = {"symbol": name, "at": when.strftime("%H:%M"), "tag": e["tag"], "news_at": e["at"], "title": e["title"],
               "url": e.get("url"), "news_source": e.get("source")}
        today = frame[(frame["ts"].astype("int64") >= midnight) & (frame["ts"].astype("int64") + 60 <= int(now.timestamp()))]
        price = float(today["close"].iloc[-1]) if len(today) else None
        if price is None:
            left.append({**row, "why": "no candles that morning"})
            done.add(name)
            continue
        if (rule.price_min and price < rule.price_min) or (rule.price_max and price > rule.price_max):
            left.append({**row, "why": f"price ₹{price:,.2f} is outside your range"})
            done.add(name)
            continue
        good = e["tag"].endswith("POSITIVE")
        if rule.max_move > 0:
            base = _last_close(frame, at)
            moved = (price / base - 1) * 100 * (1 if good else -1) if base else 0.0
            if moved > rule.max_move:
                left.append({**row, "why": f"already moved {moved:.2f}% the news' way"})
                done.add(name)
                continue
        long = good if rule.enter != "AGAINST" else not good
        if rule.max_against > 0 and rule.enter != "WAIT":
            base = _last_close(frame, now - dt.timedelta(minutes=AGAINST_MIN))
            against = (price / base - 1) * 100 * (-1 if long else 1) if base else 0.0
            if against >= rule.max_against:
                since_word = "since the last close" if now.time() < AGAINST_FROM else f"in {AGAINST_MIN} minutes"
                left.append({**row, "why": f"price was {'falling' if long else 'rising'}: {against:.2f}% {since_word}"})
                done.add(name)
                continue
        if len(picks) >= rule.top_n:
            left.append({**row, "why": f"the day's {rule.top_n} stock(s) were already picked"})
            done.add(name)
            continue
        done.add(name)
        picks.append({**row, "side": "LONG" if long else "SHORT", "source": SOURCE_LABEL,
                      "why": f"{label(e['tag'])} news {_time_word(at, day)}: {e['title']}"})
    rule.left_out[day.isoformat()] = left[:60]
    return picks


def label(tag: str) -> str:
    impact, _, side = tag.partition("_")
    return f"{impact.capitalize()} {side.lower()}"


def orders_on_arm(rule, picked: list[dict]) -> dict[str, tuple[str, str]]:
    """{symbol: (LONG/SHORT, entry reason)} entered at once at each stock's minute (none when the bot waits)."""
    enter = getattr(rule, "enter", "WAIT")
    if getattr(rule, "kind", None) != KIND or enter == "WAIT":
        return {}
    why = WHY_AGAINST if enter == "AGAINST" else WHY_WITH
    return {p["symbol"]: (p["side"], f"{why}:{p['tag']}") for p in picked if p.get("side") in ("LONG", "SHORT")}


def only_news(rule, picked: list[dict]) -> set[str]:
    """The stocks on which nothing but the news opens a trade."""
    if getattr(rule, "kind", None) != KIND or not rule.only or rule.enter == "WAIT":
        return set()
    return {p["symbol"] for p in picked}


def is_news_trade(reason: str | None) -> bool:
    return str(reason or "").split(":", 1)[0] in (WHY_WITH, WHY_AGAINST)


def result(pick: dict | None, trades: list) -> dict | None:
    """What each tag made and each headline's own trade, for the run page. None for another kind of run."""
    if not isinstance(pick, dict) or str(pick.get("kind") or "").upper() != KIND:
        return None
    waits = str(pick.get("enter") or "") == "WAIT"
    by_key: dict[tuple[str, str], list] = {}
    for t in trades:
        by_key.setdefault((str(t.date), t.symbol), []).append(t)
    rows: list[dict] = []
    used: set[int] = set()
    for day, picks in sorted((pick.get("picks") or {}).items()):
        for p in picks:
            mine = [
                t for t in by_key.get((day, p.get("symbol")), [])
                if t.entry_time and t.entry_time.strftime("%H:%M") >= str(p.get("at") or "") and (waits or is_news_trade(t.entry_reason))
            ]
            used |= {t.id for t in mine}
            closed = [t for t in mine if t.exit_price is not None]
            first = min(mine, key=lambda t: t.entry_time) if mine else None
            last = max(closed, key=lambda t: t.exit_time or t.entry_time) if closed else None
            value = sum(float(t.entry_price or 0) * int(t.qty or 0) for t in closed)
            gross = sum(float(t.gross_pnl or 0) for t in closed)
            rows.append({
                "day": day, "symbol": p.get("symbol"), "tag": p.get("tag"), "side": p.get("side"), "at": p.get("at"),
                "news_at": p.get("news_at"), "title": p.get("title"), "url": p.get("url"), "source": p.get("news_source"),
                "trades": len(closed), "open": len(mine) - len(closed),
                "gross": round(gross, 2), "net": round(sum(float(t.net_pnl or 0) for t in closed), 2),
                "pct": round(gross / value * 100, 3) if value else None,
                "entry": first.entry_time.strftime("%H:%M") if first else None,
                "exit": last.exit_time.strftime("%H:%M") if last and last.exit_time else None,
                "exit_reason": last.exit_reason if last else None,
                "note": None if mine else str(p.get("result") or ("the bot saw no signal of its own" if waits else "not ordered")),
            })
    tags = []
    for tag in TAGS:
        part = [r for r in rows if r["tag"] == tag]
        if not part:
            continue
        done = [r for r in part if r["trades"]]
        wins = [r for r in done if r["gross"] > 0]
        pct = [r["pct"] for r in done if r["pct"] is not None]
        tags.append({
            "tag": tag, "label": label(tag), "headlines": len(part), "traded": len(done), "wins": len(wins),
            "win_pct": round(len(wins) / len(done) * 100, 1) if done else None,
            "gross": round(sum(r["gross"] for r in done), 2), "net": round(sum(r["net"] for r in done), 2),
            "avg_pct": round(sum(pct) / len(pct), 3) if pct else None,
            "best": max((r["gross"] for r in done), default=None), "worst": min((r["gross"] for r in done), default=None),
        })
    other = [t for t in trades if t.id not in used and t.exit_price is not None]
    left = [{**x, "day": d} for d, part in sorted((pick.get("left_out") or {}).items()) for x in part]
    return {
        "tags": tags, "headlines": rows, "left_out": left[:300],
        "other": {"trades": len(other), "gross": round(sum(float(t.gross_pnl or 0) for t in other), 2),
                  "net": round(sum(float(t.net_pnl or 0) for t in other), 2)} if other else None,
    }
