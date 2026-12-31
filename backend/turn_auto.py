"""Turning tab: the server's own re-scan (owner's request: the scan ran only when Scan now was pressed).

The Trend quality card's loop (chop_auto.ChopAuto: market hours only, one interval after the last run, a manual Scan now
counts as a run, paused with the scans) with the Turning tab's choices: candle size, what lists a stock, its SMA periods, the
stock lists and the Telegram. Every 5 minutes at the most, since a pass reads about 200 stocks on Groww's limit; the bots'
own calls still go first (groww_pressure.py). Kept in `turn_auto.json` next to the SMA terminal's database.

Off by default on every server. Read-only: candles only, no order, nothing is armed.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path

import chop_auto
import turn_scan
from cross_scan import SMA_MAX, SMA_MIN

EVERY_CHOICES = (5, 10, 15, 20, 30, 45, 60)
DEFAULT_EVERY = 10


@dataclass
class TurnAutoSettings:
    on: bool = False
    every_min: int = DEFAULT_EVERY
    minutes: int = 5
    count: int = turn_scan.DEFAULT_COUNT
    rule: str = "COLOUR"
    need_fast: bool = True
    look: str = "CANDLES"
    v_min: float = turn_scan.DEFAULT_V_MIN
    # 0 / 0 = the main desk's own SMA periods.
    sma_fast: int = 0
    sma_slow: int = 0
    alert: bool = False
    lists: list = field(default_factory=lambda: ["fno"])


def settings_path() -> Path:
    """TURN_AUTO_FILE, else next to the Trend quality card's file (the Fly volume)."""
    explicit = os.environ.get("TURN_AUTO_FILE", "").strip()
    return Path(explicit) if explicit else chop_auto.settings_path().with_name("turn_auto.json")


def _number(value, default, low, high, kind=int):
    try:
        out = kind(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, out)) if out == out else default


def clean(raw: dict) -> TurnAutoSettings:
    base = TurnAutoSettings()
    known = {f.name for f in fields(TurnAutoSettings)}
    for key, value in raw.items():
        if key in known:
            setattr(base, key, value)
    base.on, base.need_fast, base.alert = bool(base.on), bool(base.need_fast), bool(base.alert)
    base.every_min = base.every_min if base.every_min in EVERY_CHOICES else DEFAULT_EVERY
    base.minutes = base.minutes if base.minutes in turn_scan.CANDLE_CHOICES else 5
    base.count = _number(base.count, turn_scan.DEFAULT_COUNT, 1, turn_scan.MAX_COUNT)
    base.rule = base.rule if base.rule in turn_scan.RULES else "COLOUR"
    base.look = base.look if base.look in turn_scan.LOOKS else "CANDLES"
    base.v_min = _number(base.v_min, turn_scan.DEFAULT_V_MIN, turn_scan.V_MIN, turn_scan.V_MAX, float)
    fast, slow = _number(base.sma_fast, 0, 0, SMA_MAX), _number(base.sma_slow, 0, 0, SMA_MAX)
    base.sma_fast, base.sma_slow = (fast, slow) if SMA_MIN <= fast < slow else (0, 0)
    lists = base.lists if isinstance(base.lists, (list, tuple)) else []
    base.lists = [k for k in dict.fromkeys(str(x).lower() for x in lists) if k in chop_auto.SCAN_LISTS] or ["fno"]
    return base


class TurnAuto(chop_auto.ChopAuto):
    every_choices = EVERY_CHOICES

    def _clean(self, raw: dict) -> TurnAutoSettings:
        return clean(raw)

    def _default_path(self) -> Path:
        return settings_path()
