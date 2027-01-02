"""Each stock's own quantity as one list, per bot (owner's request: special quantities for several stocks, as for Bosch).

The quantity itself is the stock's own `qty` in `BotConfig.stock_settings`, which every entry already reads
(`StrategyEngine._cfg_for`): PAPER, LIVE, backtests and hand-offs follow it with no new order rule. This module only edits
many of them in one go (all or nothing). `BotConfig.qty_list` remembers which stocks the person typed here, so the wallet's
auto quantity leaves them alone when the stock is armed (`typed`). A quantity equal to the bot's is kept too: it stays when
the bot's quantity changes later.
"""

from __future__ import annotations

import json

from strategy_engine import is_nse_symbol, stock_settings

QTY_MAX = 100_000
MAX_STOCKS = 200


class QtyError(ValueError):
    """A quantity list that cannot be saved; nothing was changed."""


class HeldError(QtyError):
    """An open trade holds another number of shares than the new quantity."""


def names(row) -> set[str]:
    return {s for s in str(getattr(row, "qty_list", None) or "").split(",") if s}


def typed(row, symbol: str) -> bool:
    """The person typed this stock's quantity in the list, and it is still set."""
    name = (symbol or "").upper()
    return name in names(row) and "qty" in stock_settings(row).get(name, {})


def _known() -> set[str]:
    """Groww's stock names when the desk has them loaded; empty = accept any well-formed name."""
    try:
        from app.services.instruments import instrument_master

        return set(getattr(instrument_master, "_by_symbol", None) or {})
    except Exception:  # noqa: BLE001 - the terminal on its own
        return set()


def apply(row, changes: dict[str, int | None], held: dict[str, int], check_list: bool = True) -> dict[str, dict]:
    """Put the changes on `row` ({symbol: shares}, None = use the bot's quantity again); the stocks' settings after it.
    `held` = shares of the open trades: a quantity that no longer matches an open trade is refused, as for one stock."""
    clean: dict[str, int | None] = {}
    for raw, qty in changes.items():
        name = str(raw or "").strip().upper()
        if not is_nse_symbol(name):
            raise QtyError(f"{name or 'A blank name'} is not a stock symbol")
        if qty is not None and not 1 <= int(qty) <= QTY_MAX:
            raise QtyError(f"{name}: the quantity must be 1 to {QTY_MAX:,}")
        clean[name] = None if qty is None else int(qty)
    known = _known() if check_list else set()
    unknown = [n for n, q in clean.items() if q is not None and known and n not in known]
    if unknown:
        raise QtyError(f"Not on NSE's list: {', '.join(unknown[:5])}. Pick the stock from the suggestions.")
    everything = stock_settings(row)
    busy = []
    for name, qty in clean.items():
        own = everything.get(name, {})
        before = own.get("qty")
        if qty is None:
            own.pop("qty", None)
        else:
            own["qty"] = qty
        if name in held and before != qty and int(held[name]) != int(row.qty if qty is None else qty):
            busy.append(name)
        if own:
            everything[name] = own
        else:
            everything.pop(name, None)
    if busy:
        raise HeldError(f"Close the open {', '.join(busy)} trade before changing its quantity. Nothing was saved.")
    if sum(1 for own in everything.values() if "qty" in own) > MAX_STOCKS:
        raise QtyError(f"At most {MAX_STOCKS} stocks can have a quantity of their own")
    pinned = (names(row) | {n for n, q in clean.items() if q is not None}) - {n for n, q in clean.items() if q is None}
    row.stock_settings = json.dumps(everything)
    row.qty_list = ",".join(sorted(n for n in pinned if "qty" in everything.get(n, {})))
    return everything
