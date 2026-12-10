"""Each trade's P&L through its life: the blotter's small line graph (display only; no order path, nothing in the
strategy reads it; owner's request: a small P&L line per open and closed trade, after the P&L column).

Where the minutes come from, the first that has any:

1. **The P&L log** (`open_pnl_log.stock_windows`): every logged minute between the trade's entry and exit, the stock's
   open P&L before charges on that desk, matched on the side and the fill so a reverse or a later trade on the stock is
   left out. Replays read their run (`replay_pnl`); market days the trade's desk ("1"-"5" by its bot, "research") and
   mode (`open_pnl`).
2. **The stock's 1-minute candles**: each candle's close against the fill × qty × side. From the candle day cache the
   replays and the Strategy lab share (`strategy_lab` candles, no download), else the bots' own tapes for today
   (`tape_for`).

The line starts at 0 at the entry minute and ends at the trade's P&L before charges (a closed trade's `gross_pnl`;
an open trade ends at its last point, and the page adds the live P&L). At most `2 × BUCKETS` points: the line keeps
each bucket's lowest and highest point, so a quick spike still shows. `src` says where it came from: "log",
"candles", or "ends" when only the entry and the exit are known.
"""
from __future__ import annotations

import datetime as dt
from typing import Callable

import pandas as pd

import open_pnl_log

MAX_IDS = 400
BUCKETS = 40

TapeFor = Callable[[str, str], "pd.DataFrame | None"]


def _naive(when) -> dt.datetime | None:
    if when is None:
        return None
    if isinstance(when, str):
        try:
            when = dt.datetime.fromisoformat(when)
        except ValueError:
            return None
    if when.tzinfo is not None:
        from groww_client import IST

        when = when.astimezone(IST).replace(tzinfo=None)
    return when


def _hhmm(when: dt.datetime | None) -> str | None:
    return when.strftime("%H:%M") if when is not None else None


def desk_of(trade) -> tuple[str | None, str | None]:
    """The P&L log desk and mode a market-day trade was logged under; (None, None) for a replay."""
    mode = str(getattr(trade, "mode", None) or "PAPER").upper()
    if mode == "REPLAY":
        return None, None
    if mode == "RESEARCH":
        return "research", None
    return str(int(getattr(trade, "bot", None) or 1)), mode


def ask_for(trade) -> dict | None:
    """The P&L log window of one trade, or None when it cannot have one (no entry time; a replay without its run)."""
    entry = _naive(getattr(trade, "entry_time", None))
    if entry is None:
        return None
    exit_ = _naive(getattr(trade, "exit_time", None))
    ask = {
        "key": int(trade.id),
        "day": entry.date().isoformat(),
        "symbol": str(trade.symbol),
        "side": str(trade.direction or ""),
        "entry": getattr(trade, "entry_price", None),
        "start": _hhmm(entry),
        # An intraday trade closes the same day; one carried over (a practice position closed next morning) is read
        # to the end of its entry day.
        "end": _hhmm(exit_) if exit_ is not None and exit_.date() == entry.date() else None,
    }
    if str(getattr(trade, "mode", "") or "").upper() == "REPLAY":
        if getattr(trade, "run_id", None) is None:
            return None
        ask["run_id"] = int(trade.run_id)
    else:
        ask["desk"], ask["mode"] = desk_of(trade)
    return ask


def thin(points: list[tuple[str, float]], buckets: int = BUCKETS) -> list[tuple[str, float]]:
    """At most 2 × `buckets` points in time order: the first and last kept, and each bucket's lowest and highest."""
    if len(points) <= 2 * buckets:
        return points
    inner = list(enumerate(points[1:-1]))
    size = len(inner) / buckets
    kept: dict[int, tuple[str, float]] = {}
    for b in range(buckets):
        part = inner[int(b * size) : int((b + 1) * size)]
        if not part:
            continue
        for i, p in (min(part, key=lambda q: q[1][1]), max(part, key=lambda q: q[1][1])):
            kept[i] = p
    return [points[0], *[kept[i] for i in sorted(kept)], points[-1]]


def from_candles(trade, tape: pd.DataFrame | None) -> list[tuple[str, float]]:
    """The trade's open P&L at each 1-minute close between its entry and exit, from a 1-minute tape (`ts` = minute start,
    epoch seconds). Before charges: (close − fill) × qty, signed by the side."""
    if tape is None or getattr(tape, "empty", True) or "ts" not in tape or "close" not in tape:
        return []
    entry = _naive(getattr(trade, "entry_time", None))
    if entry is None or not getattr(trade, "entry_price", None):
        return []
    from groww_client import IST

    start = int(entry.replace(second=0, microsecond=0, tzinfo=IST).timestamp())
    exit_ = _naive(getattr(trade, "exit_time", None))
    stop = int(exit_.replace(tzinfo=IST).timestamp()) if exit_ is not None else None
    sign = 1.0 if str(trade.direction or "").upper() in ("LONG", "BUY") else -1.0
    fill = float(trade.entry_price)
    qty = float(trade.qty or 0)
    ts = pd.to_numeric(tape["ts"], errors="coerce")
    keep = ts >= start
    if stop is not None:
        keep &= ts + 60 <= stop  # only candles that closed before the exit
    part = tape[keep]
    out = []
    for when, close in zip(pd.to_numeric(part["ts"], errors="coerce"), pd.to_numeric(part["close"], errors="coerce")):
        if pd.isna(when) or pd.isna(close):
            continue
        label = dt.datetime.fromtimestamp(int(when) + 60, IST).strftime("%H:%M")
        out.append((label, round((float(close) - fill) * qty * sign, 2)))
    return out


def cached_tape(symbol: str, day: dt.date) -> pd.DataFrame | None:
    """The stock's 1-minute candles of that day from the replay / Strategy lab day cache, or None (never downloads)."""
    try:
        import strategy_lab

        path = strategy_lab._cache_file(symbol, day)  # noqa: SLF001 - the shared day cache
        return strategy_lab._read_day(path) if path.is_file() else None  # noqa: SLF001
    except Exception:  # noqa: BLE001 - display only
        return None


def curves(trades: list, tape_for: TapeFor | None = None) -> dict[int, dict]:
    """{trade id: {"pts": [["HH:MM", gross], ...], "src", "open"}} for the blotter's line graphs."""
    asks = [a for a in (ask_for(t) for t in trades) if a is not None]
    logged = open_pnl_log.stock_windows(asks)
    out: dict[int, dict] = {}
    for t in trades:
        entry = _naive(getattr(t, "entry_time", None))
        if entry is None:
            continue
        exit_ = _naive(getattr(t, "exit_time", None))
        start, end = _hhmm(entry), _hhmm(exit_)
        pts = [p for p in logged.get(int(t.id), []) if p[0] >= start and (end is None or p[0] <= end)]
        src = "log"
        if not pts:
            tape = cached_tape(str(t.symbol), entry.date())
            if (tape is None or tape.empty) and tape_for is not None:
                try:
                    tape = tape_for(str(t.symbol), str(getattr(t, "mode", "") or ""))
                except Exception:  # noqa: BLE001 - display only
                    tape = None
            pts = from_candles(t, tape)
            src = "candles"
        closed = exit_ is not None and getattr(t, "gross_pnl", None) is not None
        # The entry minute starts at 0; a closed trade's exit minute is its booked P&L.
        middle = [p for p in pts if p[0] > start and (not closed or p[0] < end)]
        line: list[tuple[str, float]] = [(start, 0.0), *middle]
        if closed:
            line.append((end, round(float(t.gross_pnl), 2)))
        if not pts:
            src = "ends" if closed else "none"
        out[int(t.id)] = {"pts": [list(p) for p in thin(line)], "src": src, "open": exit_ is None}
    return out
