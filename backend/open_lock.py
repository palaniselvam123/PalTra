"""Open-profit lock, per bot (owner's request: lock the profit of the trades still open; even after the profit is reached
let them run, but once it falls back to a certain point, close them at that profit).

`open_lock` (off by default) on a bot's settings row, per bot (not per stock), PAPER and LIVE, replays too. Each pass
`StrategyEngine._watch_open_lock` adds up the P&L before charges of every trade the bot holds (`_open_pnl`, at each
stock's last price; a stock with no price yet means nothing is judged that pass). Once that open profit has reached
`open_lock_start` ₹ (5,000), the lock keeps `open_lock_keep` % (70) of the best open profit since; from
`open_lock_start2` ₹ (0 = no second step) it keeps `open_lock_keep2` % (75) instead (`floor`). When the open profit
falls to the lock, every trade the bot still holds is closed (`REASON`, through `_square_off(symbols=…)`, which cancels a
LIVE stop first) and the bot **keeps trading**: no halt, new signals open new trades, and the lock starts again from
zero on them.

A trade that closes on its own (its stop, target or exit) takes its part out of the best (`Tracker.update`), so one
trade booking its profit never makes the rest look like they gave it back. A new trade joins at its own P&L. The best is
kept in memory: a restart starts it again from the open profit then.
"""
from __future__ import annotations

import math

REASON = "OPEN_PROFIT_LOCK"
MAX_AMOUNT = 1e9


def _amount(value, default: float) -> float:
    try:
        out = float(value if value is not None else default)
    except (TypeError, ValueError):
        return default
    return min(MAX_AMOUNT, max(0.0, out)) if math.isfinite(out) else default


def _pct(value, default: float) -> float:
    try:
        out = float(value if value is not None else default)
    except (TypeError, ValueError):
        return default
    return min(99.0, max(1.0, out)) if math.isfinite(out) else default


def on(cfg) -> bool:
    return bool(getattr(cfg, "open_lock", False))


def rule(cfg) -> tuple[float, float, float, float] | None:
    """(start ₹, keep %, second step ₹ or 0, keep %) or None when off."""
    if not on(cfg):
        return None
    start = _amount(getattr(cfg, "open_lock_start", None), 5000.0)
    if start <= 0:
        return None
    start2 = _amount(getattr(cfg, "open_lock_start2", None), 0.0)
    return (start, _pct(getattr(cfg, "open_lock_keep", None), 70.0),
            start2 if start2 > start else 0.0, _pct(getattr(cfg, "open_lock_keep2", None), 75.0))


def floor(peak: float, rule_) -> float | None:
    """The locked amount for the best open profit `peak` (None until it reaches the start)."""
    if not rule_ or peak < rule_[0]:
        return None
    keep = rule_[3] if rule_[2] and peak >= rule_[2] else rule_[1]
    return round(peak * keep / 100.0, 2)


def settings(cfg) -> dict:
    r = rule(cfg) or (_amount(getattr(cfg, "open_lock_start", None), 5000.0), _pct(getattr(cfg, "open_lock_keep", None), 70.0),
                      _amount(getattr(cfg, "open_lock_start2", None), 0.0), _pct(getattr(cfg, "open_lock_keep2", None), 75.0))
    return {"open_lock": on(cfg), "open_lock_start": r[0], "open_lock_keep": r[1], "open_lock_start2": r[2], "open_lock_keep2": r[3]}


class Tracker:
    """The best open profit of the trades still open, for one bot (memory only)."""

    def __init__(self) -> None:
        self.peak: float | None = None
        self.last: dict[tuple, float] = {}
        self.note = ""

    def reset(self) -> None:
        self.peak = None
        self.last = {}

    def update(self, values: dict[tuple, float]) -> tuple[float, float]:
        """`values` = each open trade's P&L now (key: stock and trade id). Returns (open profit now, best)."""
        gone = [k for k in self.last if k not in values]
        if self.peak is not None:
            for k in gone:
                self.peak -= self.last[k]
        total = round(sum(values.values()), 2)
        self.peak = total if self.peak is None else max(self.peak, total)
        self.last = dict(values)
        return total, round(self.peak, 2)
