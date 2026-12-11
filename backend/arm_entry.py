"""Enter when the Trend quality auto-arm arms a stock (owner's request, pritra).

A stock the Trend quality auto-arm put on the Trade list (source chip "Auto-arm: Trend quality": its strong trend, e.g.
7 of 7 checks) was armed and then waited for the bot's own signal: with "only the three-SMA stack opens trades" on, both
SMA gaps had to widen two candles in a row first, so most arms never traded. With `arm_entry` on, the arm itself is the
entry signal:

* from the first pass that sees the stock armed, once per closed candle, a flat stock is asked for an entry on the side
  the SMAs point to (fast vs slow on the last closed candle; with a medium SMA set, fast vs medium must agree too);
* the order goes through `apply_signal` with every entry check the bot has ticked (VWAP, volume, CVD, Supertrend, candle
  direction, waiting orders…), the stop, flip, cut-off, caps, "wait after an exit" and one LIVE bot per stock; a check
  that says no is asked again on the next closed candle;
* for `arm_entry_wait_min` minutes (default 30; 0 = until the entry cut-off), then the stock waits for the bot's own
  signals as before;
* once a day per stock: after that trade the bot's own strategy decides.

"Only the three-SMA stack / setups / trend reading opens trades" let it through (`ENTRY_REASON` is in
`trend_trade.PASS_REASONS`). Exits and the stop are the bot's own. Per bot and per stock, PAPER and LIVE, backtests
too (the auto-arm backtest's Trend quality picks carry the same source). The window is kept in memory: a restart starts
it again for a stock still armed and not yet entered that day.
"""
from __future__ import annotations

import pandas as pd

ENTRY_REASON = "AUTO_ARM_TREND"
WAIT_DEFAULT = 30
WAIT_MAX = 330


def enabled(cfg) -> bool:
    return bool(getattr(cfg, "arm_entry", False))


def wait_min(cfg) -> int:
    """Minutes after the arm in which the entry is asked (0 = until the entry cut-off)."""
    raw = getattr(cfg, "arm_entry_wait_min", None)
    try:
        value = int(raw if raw is not None else WAIT_DEFAULT)
    except (TypeError, ValueError):
        value = WAIT_DEFAULT
    return max(0, min(WAIT_MAX, value))


def in_window(cfg, armed_at: float, now_ts: float) -> bool:
    minutes = wait_min(cfg)
    return minutes == 0 or now_ts - armed_at <= minutes * 60


def side(enriched: pd.DataFrame) -> tuple[str | None, str]:
    """The side the SMAs point to on the last closed candle (the forming one, the last row, is not read)."""
    if enriched is None or len(enriched) < 2:
        return None, "not enough candles yet"
    row = enriched.iloc[-2]
    fast, slow = row.get("sma_fast"), row.get("sma_slow")
    if pd.isna(fast) or pd.isna(slow) or fast == slow:
        return None, "the SMAs are not formed or are level"
    want = "LONG" if fast > slow else "SHORT"
    medium = row.get("sma_medium") if "sma_medium" in row.index else None
    if medium is not None and not pd.isna(medium) and (fast > medium) != (want == "LONG"):
        return None, "SMA fast and medium point different ways"
    return want, f"SMA fast {'above' if want == 'LONG' else 'below'} slow"


def side_age(enriched: pd.DataFrame) -> int | None:
    """Closed candles since the SMAs crossed to the side they are on now (1 = the last closed candle is the cross
    candle); None when no cross is on the candles read. The forming candle (the last row) is not read."""
    if enriched is None or len(enriched) < 3:
        return None
    closed = enriched.iloc[:-1]
    diff = (closed["sma_fast"] - closed["sma_slow"]).tolist()
    last = diff[-1]
    if pd.isna(last) or last == 0:
        return None
    age = 0
    for value in reversed(diff):
        if pd.isna(value):
            return None
        if (value > 0) != (last > 0) or value == 0:
            return age
        age += 1
    return None
