"""MCX futures the MCX practice desk can trade: contract specs and which month to trade today.

Groww's public instrument list (`instruments.InstrumentMaster.mcx_futures`) gives each MCX future's trading symbol
(`CRUDEOIL19JAN27FUT`), expiry and lot size. For MCX, Groww's `lot_size` is the quantity in one lot in the price's own
unit, so it is the rupee P&L of one lot for a ₹1 move: Gold 100 (1 kg quoted per 10 g), Gold mini 10, Silver 30 (30 kg
quoted per kg), Crude oil 100 barrels, Natural gas 1,250 mmBtu. The table below holds the same numbers for when the
list is not loaded (the simulated feed, tests). Ticks are MCX's own (Groww stores MCX ticks in paise).

**Which month**: the nearest contract with more than `roll_days` days to expiry. Bullion contracts enter a delivery
(tender) period in their last days and trading moves to the next month before expiry, so the desk switches early. The
desk squares off every day, so a roll never carries a position.

Margins are estimates (MCX's SPAN + exposure margin as a share of the contract value) for the page and the capital
limit. Groww's real margin can differ and changes with volatility.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Spec:
    symbol: str  # MCX underlying, e.g. GOLDM
    name: str
    group: str  # BULLION | ENERGY | BASE
    unit: str  # what one quoted price is for
    lot_text: str  # one lot, in words
    multiplier: int  # rupee P&L of one lot for a ₹1 move (Groww's lot_size)
    tick: float  # ₹
    margin_pct: float  # estimate, % of the contract value
    sim_price: float  # simulated feed's starting price
    sim_vol: float  # simulated feed's 1-minute volatility (fraction of the price)


SPECS: dict[str, Spec] = {
    s.symbol: s
    for s in (
        Spec("GOLD", "Gold", "BULLION", "10 g", "1 kg", 100, 1.0, 9.0, 130_000.0, 0.00045),
        Spec("GOLDM", "Gold mini", "BULLION", "10 g", "100 g", 10, 1.0, 9.0, 130_000.0, 0.00045),
        Spec("SILVER", "Silver", "BULLION", "1 kg", "30 kg", 30, 1.0, 11.0, 160_000.0, 0.0007),
        Spec("SILVERM", "Silver mini", "BULLION", "1 kg", "5 kg", 5, 1.0, 11.0, 160_000.0, 0.0007),
        Spec("SILVERMIC", "Silver micro", "BULLION", "1 kg", "1 kg", 1, 1.0, 11.0, 160_000.0, 0.0007),
        Spec("CRUDEOIL", "Crude oil", "ENERGY", "barrel", "100 barrels", 100, 1.0, 35.0, 5_500.0, 0.0009),
        Spec("CRUDEOILM", "Crude oil mini", "ENERGY", "barrel", "10 barrels", 10, 1.0, 35.0, 5_500.0, 0.0009),
        Spec("NATURALGAS", "Natural gas", "ENERGY", "mmBtu", "1,250 mmBtu", 1250, 0.10, 40.0, 330.0, 0.0013),
        Spec("NATGASMINI", "Natural gas mini", "ENERGY", "mmBtu", "250 mmBtu", 250, 0.10, 40.0, 330.0, 0.0013),
        Spec("COPPER", "Copper", "BASE", "1 kg", "2,500 kg", 2500, 0.05, 10.0, 1_000.0, 0.0006),
        Spec("ZINC", "Zinc", "BASE", "1 kg", "5,000 kg", 5000, 0.05, 10.0, 290.0, 0.0006),
        Spec("ALUMINIUM", "Aluminium", "BASE", "1 kg", "5,000 kg", 5000, 0.05, 10.0, 255.0, 0.0006),
        Spec("LEAD", "Lead", "BASE", "1 kg", "5,000 kg", 5000, 0.05, 10.0, 180.0, 0.0005),
        Spec("NICKEL", "Nickel", "BASE", "1 kg", "250 kg", 250, 0.10, 12.0, 1_350.0, 0.0008),
    )
}
SUPPORTED: tuple[str, ...] = tuple(SPECS)
DEFAULT_SYMBOLS: tuple[str, ...] = ("GOLDM", "SILVERM", "CRUDEOIL")
ENERGY_CRUDE = {"CRUDEOIL", "CRUDEOILM"}
ENERGY_GAS = {"NATURALGAS", "NATGASMINI"}
MAX_SYMBOLS = 8


def parse_symbols(text) -> list[str]:
    """Known MCX underlyings from a comma / space separated text or a list, in order, no repeats."""
    raw = ",".join(text) if isinstance(text, (list, tuple)) else str(text or "")
    out: list[str] = []
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        s = part.strip().upper()
        if s in SPECS and s not in out:
            out.append(s)
    return out[:MAX_SYMBOLS]


def round_tick(price: float, tick: float, how: str = "nearest") -> float:
    """`price` on the tick grid: `down`, `up` or `nearest`."""
    import math

    if not tick or tick <= 0:
        return round(price, 2)
    steps = price / tick
    n = math.floor(steps + 1e-9) if how == "down" else math.ceil(steps - 1e-9) if how == "up" else round(steps)
    return round(n * tick, 2)


@dataclass(frozen=True)
class Contract:
    symbol: str
    trading_symbol: str | None  # Groww's trading symbol; None without the instrument list
    expiry: str | None  # YYYY-MM-DD
    days_left: int | None
    multiplier: int
    tick: float
    next_symbol: str | None  # the contract after it
    next_expiry: str | None
    roll_on: str | None  # first day the desk trades the next contract
    from_list: bool  # read from Groww's instrument list
    note: str | None = None

    def out(self) -> dict:
        return asdict(self)


def pick(symbol: str, today: dt.date, roll_days: int, rows: list[tuple[str, str, int]] | None) -> Contract:
    """The contract to trade on `today`: the nearest expiry more than `roll_days` days away.

    `rows`: (expiry YYYY-MM-DD, trading symbol, lot size) of the underlying's futures, any order. Without rows (no
    instrument list) the spec table's numbers are used and there is no trading symbol (Groww's feed cannot be used).
    """
    spec = SPECS[symbol]
    live: list[tuple[dt.date, str, int]] = []
    for expiry, trading_symbol, lot in rows or []:
        try:
            day = dt.date.fromisoformat(str(expiry)[:10])
        except ValueError:
            continue
        if day >= today and trading_symbol:
            live.append((day, trading_symbol, int(lot or 0)))
    live.sort()
    if not live:
        return Contract(symbol, None, None, None, spec.multiplier, spec.tick, None, None, None, False,
                        None if rows is None else "Groww's list has no live future for it")
    keep = [c for c in live if (c[0] - today).days > max(0, int(roll_days))]
    chosen = keep[0] if keep else live[-1]
    after = [c for c in live if c[0] > chosen[0]]
    nxt = after[0] if after else None
    lot = chosen[2] if chosen[2] > 0 else spec.multiplier
    note = None
    if lot != spec.multiplier:
        note = f"Groww's lot size {lot} differs from the usual {spec.multiplier}: Groww's is used"
    roll_on = None
    if nxt is not None:
        roll_on = (chosen[0] - dt.timedelta(days=max(0, int(roll_days)))).isoformat()
    return Contract(
        symbol=symbol,
        trading_symbol=chosen[1],
        expiry=chosen[0].isoformat(),
        days_left=(chosen[0] - today).days,
        multiplier=lot,
        tick=spec.tick,
        next_symbol=nxt[1] if nxt else None,
        next_expiry=nxt[0].isoformat() if nxt else None,
        roll_on=roll_on,
        from_list=True,
        note=note,
    )
