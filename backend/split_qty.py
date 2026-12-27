"""Special quantity for stocks that had a split or bonus (entries only; PAPER and LIVE, replays too; off by default).

Owner's case (28 Dec 2026): Bosch became 20 shares for 1, so Bot 4's 25 shares were worth Rs 72,500 instead of 14 lakh, and
its rupee limits (day loss, safety net) no longer fitted. With `split_qty` on, a new entry on a stock whose split or bonus
was within `split_qty_days` (90) orders:

* `TIMES`: the bot's own quantity x the split (25 x 20 = 500), so a trade is worth what it was before;
* `OWN`: `split_qty_own` shares (only after a split that made more shares, never after a consolidation).

A stock with a quantity of its own (Settings for that stock, the Arm prompt, the wallet's auto quantity) keeps it. The
bot's own setting, not a stock's. The quantity then goes through every other check (portfolio risk, the wallet, Groww's
margin). Open trades are never changed. The list is NSE's (`split_adjust.py`): `refresh_loop` keeps today's on the desk, and
`recent` only reads the saved file, so an order never waits for NSE; no list = the usual quantity.

**Only a split that really happened** (`confirmed`, every bot but a backtest): from the day after the ex date, and only once
NSE's list was read again after that date and still shows it. A split postponed at the last minute would otherwise order 20x
the shares at the old price. On the ex date itself the usual quantity is used.

A backtest reads the list on its own day. Played at today's price (`CURRENT`) the days before the split already have the
low price, so they get the special quantity too; at the old price only the days from the split on do.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math

import split_adjust

log = logging.getLogger(__name__)

OFF, TIMES, OWN = "OFF", "TIMES", "OWN"
MODES = (OFF, TIMES, OWN)
DAYS_DEFAULT, DAYS_MAX = 90, 180
QTY_MAX = 1_000_000
REFRESH_SEC = 900.0

_cache: tuple[tuple, dict[str, list[dict]]] | None = None


def mode(cfg) -> str:
    value = str(getattr(cfg, "split_qty", "") or OFF).upper()
    return value if value in MODES else OFF


def _int(cfg, name: str, default: int, low: int, high: int) -> int:
    try:
        raw = getattr(cfg, name, None)
        return max(low, min(high, int(default if raw is None else raw)))
    except (TypeError, ValueError):
        return default


def own_qty(cfg) -> int:
    return _int(cfg, "split_qty_own", 0, 0, QTY_MAX)


def days(cfg) -> int:
    return _int(cfg, "split_qty_days", DAYS_DEFAULT, 1, DAYS_MAX)


def saved() -> dict[str, list[dict]]:
    """The saved list by stock, read again only when the file changed."""
    global _cache
    try:
        file = split_adjust.path()
        stat = file.stat()
        key = (str(file), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return {}
    if _cache is None or _cache[0] != key:
        _cache = (key, split_adjust.by_symbol(split_adjust._saved().get("rows") or []))  # noqa: SLF001
    return _cache[1]


def confirmed(ex: str, day: dt.date) -> bool:
    asked = str(split_adjust._saved().get("asked") or "")  # noqa: SLF001
    return ex < day.isoformat() and ex < asked


def factor(symbol: str, day: dt.date, within: int, todays_price: bool = False, backtest: bool = False) -> float:
    """Shares one old share became in the stock's splits of the last `within` days (1 = none)."""
    since = (day - dt.timedelta(days=within)).isoformat()
    return math.prod(
        float(a["factor"]) for a in saved().get((symbol or "").upper(), [])
        if a["ex"] > since and (todays_price or (a["ex"] <= day.isoformat() if backtest else confirmed(a["ex"], day)))
    )


def quantity(qty: int, cfg, symbol: str, day: dt.date, has_own: bool, todays_price: bool = False,
             backtest: bool = False) -> int:
    """The shares a new entry orders."""
    kind = mode(cfg)
    if kind == OFF or has_own:
        return qty
    times = factor(symbol, day, days(cfg), todays_price, backtest)
    if abs(times - 1) < 1e-9:
        return qty
    if kind == OWN:
        return own_qty(cfg) if times > 1 and own_qty(cfg) > 0 else qty
    return max(1, min(QTY_MAX, int(round(qty * times))))


async def refresh(today: dt.date | None = None) -> str | None:
    today = today or dt.datetime.now(split_adjust.IST).date()
    _, note = await split_adjust.actions(today - dt.timedelta(days=DAYS_MAX), today)
    return note


async def refresh_loop() -> None:
    """Today's list on disk before the market opens; asks NSE once a day, again every 15 minutes while it fails."""
    while True:
        try:
            await refresh()
        except Exception:  # noqa: BLE001 - the usual quantity is used without it
            log.exception("split list refresh failed")
        await asyncio.sleep(REFRESH_SEC)


def view(day: dt.date, armed: dict[str, list[int]]) -> dict:
    """The splits of the last DAYS_MAX days for the Settings card, the bots' armed stocks first."""
    since = (day - dt.timedelta(days=DAYS_MAX)).isoformat()
    rows = []
    for symbol, acts in saved().items():
        mine = [a for a in acts if since < a["ex"] and confirmed(a["ex"], day)]
        if mine:
            rows.append({"symbol": symbol, "bots": armed.get(symbol, []),
                         "splits": [{"ex": a["ex"], "factor": a["factor"], "text": a["text"]} for a in mine]})
    rows.sort(key=lambda r: r["splits"][-1]["ex"], reverse=True)
    rows.sort(key=lambda r: not r["bots"])
    return {"rows": rows, "asked": split_adjust._saved().get("asked")}  # noqa: SLF001
