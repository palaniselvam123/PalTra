"""Where a stock's own safety-net numbers were learned from (owner's request; bookkeeping / display only).

The stock-wise safety net card (stock_net.py, Settings → Bots) finds each stock's best numbers on past days and its
"Use on this stock" saves them as the stock's own settings. The settings themselves carry no date, so this file keeps,
per bot and stock, the days the numbers were read from (first / last day, how many), where (backtest runs or the bots'
market days), when they were saved and the values saved. The Settings page shows it next to the stock ("learned
12 Nov – 10 Dec · saved 15 Dec") and marks it old once the last day read is more than STALE_DAYS ago.

Nothing in the strategy reads it; no order path. Kept in stock_net_learned.json next to the SMA DB
(STOCK_NET_LEARNED_FILE overrides).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading
from pathlib import Path

#: The numbers count as old once the last day they were learned from is more than this many days ago.
STALE_DAYS = 14
BOTS = (1, 2, 3, 4, 5)
_LOCK = threading.Lock()


def path() -> Path:
    explicit = os.environ.get("STOCK_NET_LEARNED_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("stock_net_learned.json")
    return Path("stock_net_learned.json")


def _read() -> dict:
    try:
        data = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _day(value: str) -> dt.date:
    return dt.date.fromisoformat(str(value)[:10])


def note(bot: int, symbol: str, entry: dict) -> dict:
    """Keep where `symbol`'s numbers on `bot` came from (replaces the stock's earlier note)."""
    first, last = _day(entry["first"]), _day(entry["last"])
    if first > last:
        first, last = last, first
    row = {
        "first": first.isoformat(),
        "last": last.isoformat(),
        "days": int(entry.get("days") or 0),
        "source": "market" if entry.get("source") == "market" else "replay",
        "runs": [int(r) for r in (entry.get("runs") or [])][:20],
        "saved_at": str(entry.get("saved_at") or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")),
        "values": {str(k): v for k, v in (entry.get("values") or {}).items() if isinstance(v, (int, float, bool))},
    }
    with _LOCK:
        data = _read()
        data.setdefault(str(int(bot)), {})[symbol.upper()] = row
        _write(data)
    return row


def drop(bot: int, symbol: str) -> None:
    """Forget a stock's note (its own settings were cleared)."""
    with _LOCK:
        data = _read()
        notes = data.get(str(int(bot))) or {}
        if notes.pop(symbol.upper(), None) is not None:
            _write(data)


def view(bot: int, today: dt.date | None = None) -> dict:
    """{"stale_days", "rows": {SYMBOL: note + age_days (days since the last day read) + stale}}."""
    today = today or dt.date.today()
    rows = {}
    for sym, row in (_read().get(str(int(bot))) or {}).items():
        try:
            age = (today - _day(row["last"])).days
        except (KeyError, ValueError):
            continue
        rows[sym] = {**row, "age_days": age, "stale": age > STALE_DAYS}
    return {"bot": int(bot), "stale_days": STALE_DAYS, "rows": rows}


def bot_of_config(config_id: int) -> int | None:
    """Bot number of a settings row (1 = bot 1, 3-6 = bots 2-5); None for research / MCX."""
    cid = int(config_id)
    if cid == 1:
        return 1
    return cid - 1 if 3 <= cid <= 6 else None
