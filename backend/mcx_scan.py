"""MCX scanner: every MCX commodity read once, the way the Scalp page's Cross scan and Trend quality read stocks.

Read-only: candles and prices from the MCX desk's feed (`mcx_engine.McxFeed`: Groww's MCX candles on the desk's
session, else the simulator). No order path, and nothing in the strategy reads it. For each commodity, on the picked
candle size and SMA periods (the MCX desk's own unless asked):

* **price**: last price, the day's move from its first open, the day's high / low and range in %, and the 10-minute
  speed (`cross_scan.activity`);
* **trend** (`chop_scan.analyze`, the Trend quality card's arithmetic): today's SMA crosses, minutes since the last,
  the score (TRENDING / MIXED / CHOPPY), the strong-trend read with its 7 checks, the phase now (up / down /
  choppy), the SMA side and gap, fresh trend, volume against the earlier sessions;
* **cross** (`cross_scan.scan_one`): about to cross (and in how many minutes) or just crossed;
* **what a move costs**: the ATR 14 of the scan's candles in ₹ and % of the price, one ATR in rupees for one lot,
  the lot size, the value of one lot and an estimate of its margin, the contract quoted and days to its expiry.

MCX's evening session runs past 15:30, where the stock scans' "closed candle" helper ends its day, so the forming
candle is cut off the 1-minute tape here before those helpers read it (`closed_tape`).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import time

import pandas as pd

import chop_scan
import cross_scan
from app.services import mcx_market
from app.services.mcx_contracts import SPECS, SUPPORTED
from candles import bucket_start
from indicators import enrich

SYMBOLS: tuple[str, ...] = SUPPORTED
MINUTES = (1, 3, 5, 10, 15, 30, 60)
MIN_RESCAN_SEC = 15
IST = mcx_market.IST
KEEP = (
    "crosses_today", "minutes_since_last_cross", "avg_minutes_between", "last_cross_direction", "score",
    "trend", "trend_side", "trend_score", "trend_checks", "trend_notes", "trend_mode", "sma_gap_pct", "vwap", "rvol",
    "day_move_pct", "fresh", "phase", "phase_since_ts", "phase_move_pct", "phase_candles", "phase_early", "phases",
    "move_pct", "speed_pct_per_min", "volume", "volume_window", "candle_ts",
)


def closed_tape(frame_1m: pd.DataFrame, minutes: int, now_ts: float) -> pd.DataFrame:
    """The 1-minute tape without the minutes of the candle still forming."""
    if frame_1m is None or frame_1m.empty:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    forming = bucket_start(int(now_ts), int(minutes))
    return frame_1m[frame_1m["ts"].astype("int64") < forming].reset_index(drop=True)


def day_range(frame_1m: pd.DataFrame) -> dict:
    """The latest session's high, low and range (% of the low)."""
    if frame_1m is None or frame_1m.empty:
        return {"day_high": None, "day_low": None, "day_range_pct": None}
    ts = frame_1m["ts"].astype("int64")
    today = frame_1m[(ts + 19_800) // 86_400 == (int(ts.iloc[-1]) + 19_800) // 86_400]
    high, low = float(today["high"].max()), float(today["low"].min())
    return {"day_high": high, "day_low": low, "day_range_pct": round((high - low) / low * 100, 3) if low > 0 else None}


def read_one(symbol: str, frame_1m: pd.DataFrame, ltp: float | None, minutes: int, fast: int, slow: int,
             now: dt.datetime, contract: dict | None = None) -> dict:
    """One commodity's row. Never raises for a short tape: the row then says `ready: False`."""
    spec = SPECS[symbol]
    contract = contract or {}
    multiplier = int(contract.get("multiplier") or spec.multiplier)
    row: dict = {
        "symbol": symbol, "name": spec.name, "group": spec.group, "unit": spec.unit, "lot_text": spec.lot_text,
        "multiplier": multiplier, "tick": spec.tick, "margin_pct": spec.margin_pct,
        "trading_symbol": contract.get("trading_symbol"), "expiry": contract.get("expiry"),
        "days_left": contract.get("days_left"), "ltp": ltp, "minutes": minutes, "ready": False,
    }
    if ltp:
        row["lot_value"] = round(ltp * multiplier, 2)
        row["margin_lot"] = round(ltp * multiplier * spec.margin_pct / 100.0, 2)
    tape = closed_tape(frame_1m, minutes, now.timestamp())
    row.update(day_range(frame_1m))
    if len(tape) < 2:
        return row
    chop = chop_scan.analyze(tape, fast, slow, minutes, now, symbol)
    if chop is None:
        return row
    data = chop.as_dict()
    row.update({k: data.get(k) for k in KEEP})
    row["side"] = (data.get("side_by_minutes") or {}).get(str(minutes)) or (data.get("side_by_minutes") or {}).get(minutes)
    cross = cross_scan.scan_one(symbol, tape, fast, slow, minutes, now)
    row["cross"] = None if cross is None else {
        "state": cross.state, "side": cross.side, "minutes_to_cross": cross.minutes_to_cross,
        "crossed_candles_ago": cross.crossed_candles_ago, "gap_pct": round(cross.gap_pct, 4),
    }
    bars = cross_scan.closed_bars(tape, minutes, now)
    atr = None
    if len(bars) > 15:
        value = enrich(bars.drop(columns=["volume"], errors="ignore"), fast, slow)["atr_14"].iloc[-1]
        atr = float(value) if pd.notna(value) else None
    row["atr"] = None if atr is None else round(atr, 2)
    row["atr_pct"] = round(atr / ltp * 100, 3) if atr and ltp else None
    row["atr_lot"] = round(atr * multiplier, 2) if atr else None
    row["ready"] = True
    return row


def sort_key(row: dict):
    """Strong trends first, then about-to-cross soonest, then the biggest day move."""
    strong = 0 if row.get("trend") else 1
    cross = row.get("cross") or {}
    soon = cross.get("minutes_to_cross")
    return (0 if row.get("ready") else 1, strong, soon if soon is not None else 1e9, -abs(row.get("day_move_pct") or 0))


class McxScanner:
    """One pass at a time over the commodities; the last finished rows stay until the next pass ends."""

    def __init__(self, feed):
        self.feed = feed
        self.rows: list[dict] = []
        self.state = "IDLE"  # IDLE | RUNNING | DONE | FAILED
        self.error = ""
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.minutes = 5
        self.sma = (9, 21)
        self.done = 0
        self.total = 0
        self.source = ""
        self._task: asyncio.Task | None = None

    def start(self, minutes: int, fast: int, slow: int, symbols: list[str] | None = None, force: bool = False) -> bool:
        if int(minutes) not in MINUTES:
            raise ValueError(f"The candle size must be one of {', '.join(map(str, MINUTES))} minutes.")
        names = [s.upper() for s in (symbols or SYMBOLS)]
        names = [s for s in dict.fromkeys(names) if s in SPECS]
        if not names:
            raise ValueError("None of those is an MCX commodity this scanner knows.")
        if self._task is not None and not self._task.done():
            return False
        if not force and self.finished_at and time.time() - self.finished_at < MIN_RESCAN_SEC and int(minutes) == self.minutes and (fast, slow) == self.sma:
            return False
        self.minutes, self.sma = int(minutes), (int(fast), int(slow))
        self.state, self.error, self.done, self.total = "RUNNING", "", 0, len(names)
        self.started_at = time.time()
        self._task = asyncio.create_task(self._run(names))
        return True

    async def _run(self, names: list[str]) -> None:
        rows: list[dict] = []
        failed: list[str] = []
        fast, slow = self.sma
        try:
            for symbol in names:
                try:
                    ltp, frame, source = await self.feed.quote(symbol)
                    self.source = source
                    contract = self.feed.contract(symbol).out()
                    now = mcx_market.ist_now()
                    rows.append(await asyncio.to_thread(read_one, symbol, frame, ltp, self.minutes, fast, slow, now, contract))
                except Exception as exc:  # noqa: BLE001 - one commodity's failure never stops the pass
                    failed.append(f"{symbol}: {str(exc)[:120]}")
                self.done += 1
            if rows:
                self.rows = sorted(rows, key=sort_key)
                self.state = "DONE"
                self.error = "; ".join(failed)
            else:
                self.state = "FAILED"
                self.error = "; ".join(failed) or "No commodity could be read."
        except asyncio.CancelledError:
            self.state = "IDLE"
            raise
        finally:
            self.finished_at = time.time()

    def view(self) -> dict:
        return {
            "state": self.state, "error": self.error or None, "rows": self.rows, "minutes": self.minutes,
            "sma_fast": self.sma[0], "sma_slow": self.sma[1], "done": self.done, "total": self.total,
            "started_at": self.started_at, "finished_at": self.finished_at, "source": self.source or None,
            "feed": self.feed.view(), "market": mcx_market.status(), "symbols": list(SYMBOLS), "sizes": list(MINUTES),
        }
