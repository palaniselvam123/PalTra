"""Day loss for a group of stocks, per bot (owner's request: high-priced stocks like Bosch move thousands of rupees a
trade, so they get one daily stop loss of their own, apart from the cheaper stocks).

`group_loss` (off by default) on a bot's settings row, the bot's own (not a stock's), PAPER and LIVE, replays too.
`group_loss_symbols` is the list the owner picks (comma-separated NSE symbols, at most `MAX_SYMBOLS`) and
`group_loss_rs` the ₹ limit. The group's day P&L before charges = the listed stocks' trades this bot closed today in its
book (`StrategyEngine._stock_day_gross`, rebuilt after a restart) plus their open trades at the last price.

Judged once a minute (the first pass of each minute, like the stock's day loss, so a spike inside a minute does not close
it) by `StrategyEngine._watch_group_loss`. At or under -limit every listed stock the bot holds is closed (`REASON`,
through `_square_off(symbols=…)`, which cancels a LIVE stop first) and none of them takes a new entry for the rest of the
day (`StrategyEngine._group_hit`, next to the stock's day loss). The other stocks carry on and the bot keeps running.
The entry block is worked out from the closed trades as well, so a restart keeps the group stopped.
"""
from __future__ import annotations

import math
import re

REASON = "GROUP_DAY_LOSS"
MAX_SYMBOLS = 50
MAX_AMOUNT = 1e9
_NAME = re.compile(r"^[A-Z0-9&_.-]{1,20}$")


def clean(text) -> str:
    """The list as saved: upper case, comma-separated, no repeats, valid names only, at most MAX_SYMBOLS."""
    out: list[str] = []
    for part in re.split(r"[\s,;]+", str(text or "")):
        name = part.strip().upper()
        if name and _NAME.match(name) and name not in out:
            out.append(name)
    return ",".join(out[:MAX_SYMBOLS])


def symbols(cfg) -> list[str]:
    text = clean(getattr(cfg, "group_loss_symbols", "") or "")
    return text.split(",") if text else []


def limit(cfg) -> float:
    try:
        out = float(getattr(cfg, "group_loss_rs", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return min(MAX_AMOUNT, max(0.0, out)) if math.isfinite(out) else 0.0


def on(cfg) -> bool:
    return bool(getattr(cfg, "group_loss", False)) and limit(cfg) > 0 and bool(symbols(cfg))


def hit(day: float, cfg) -> bool:
    return on(cfg) and day <= -limit(cfg)


def words(day: float, cfg) -> str:
    return (f"group day loss — the listed stocks are down ₹{-day:,.0f} today (limit ₹{limit(cfg):,.0f}); "
            f"no more trades in them today")


def settings(cfg) -> dict:
    return {"group_loss": bool(getattr(cfg, "group_loss", False)),
            "group_loss_symbols": clean(getattr(cfg, "group_loss_symbols", "") or ""),
            "group_loss_rs": limit(cfg)}
