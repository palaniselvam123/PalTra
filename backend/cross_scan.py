"""Cross scan: which stocks' SMA fast / slow are about to cross on the N-minute candle.

Read-only. It downloads each stock's recent 1-minute candles from Groww, builds
N-minute candles the way the bot does (`candles.resample`, from 09:15 IST),
averages the closes the way the bot does (`indicators.enrich`), and ranks the
stocks by how close the two averages are to crossing. It places no order and
changes no setting; arming a stock from the list goes through the arm prompt.

Only closed candles are read: the candle still forming is dropped first, so a
row says what the last finished candle said. The estimate of how long a cross
is away is the bot's own heads-up arithmetic (`strategy_engine.minutes_until_cross`)
turned into candles x the candle length, which is what the bot's number means
once the candle is longer than a minute.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import re
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Awaitable, Callable

import pandas as pd

from candles import bucket_start, resample
from groww_client import IST, market_is_open
import session_clock
from indicators import enrich, sma_gap_pct

log = logging.getLogger("sma.crossscan")

MAX_SYMBOLS = 250


def _concurrency() -> int:
    """Downloads at once. One by default so a pass never competes with the bots for the process; 1-4 via CROSS_SCAN_CONCURRENCY."""
    try:
        return min(4, max(1, int(os.environ.get("CROSS_SCAN_CONCURRENCY", "1"))))
    except ValueError:
        return 1


CONCURRENCY = _concurrency()  # parallel candle downloads: gentle on Groww's rate limit and on the desk
CALL_GAP_SEC = 0.2  # between starting two downloads
WARMUP_DAYS = 4  # calendar days of 1-minute candles before now, so SMA 21 is formed at the open
# Candle sizes the Scalp scans read (Cross scan, Trend quality). The bots' own sizes stop at 15 (candles.CANDLE_MINUTES);
# 30 minutes and 1 hour are for the scans only (owner's request). Nothing in the strategy reads them.
SCAN_MINUTES = (1, 2, 3, 5, 10, 15, 30, 60)
# SMA periods a scan may be asked for (owner's request: 20 / 50 and his own numbers). 0 / 0 = the main desk's.
SMA_MIN, SMA_MAX = 2, 200
SESSION_MINUTES = 375  # 09:15-15:30
SESSION_CLOSE_SEC = 15 * 3600 + 30 * 60  # 15:30 IST, seconds after IST midnight
MAX_WINDOW_DAYS = 29  # candle_history refuses more than 30 days in one download
OTHER_SIZES_DAYS = 15  # the most days downloaded only so the bigger sizes (30 min, 1 hour) of a row can be read
MIN_RESCAN_SEC = 60  # "Scan now" at most once a minute
LOOKBACK = 3  # closed candles whose gap slope is read (the bot's heads-up uses the same)
GIVE_UP_AFTER = 5  # this many failures before any success: stop and say why
ACTIVITY_WINDOW_MIN = 10  # minutes the price speed and the recent volume look back over
_SYMBOL = re.compile(r"^[A-Z0-9&_-]{1,20}$")

APPROACHING = "APPROACHING"
CROSSED = "CROSSED"
BULLISH = "BULLISH"  # fast SMA is (or will be) above slow
BEARISH = "BEARISH"

Fetch = Callable[[str, dt.datetime, dt.datetime], Awaitable[pd.DataFrame]]
# One stock's whole read (download + analysis), e.g. in the scanner process (scan_worker.py).
Job = Callable[[str, dt.datetime, dt.datetime], Awaitable["ScanRow | None"]]


@dataclass
class ScanRow:
    symbol: str
    state: str  # APPROACHING | CROSSED
    side: str  # BULLISH | BEARISH
    ltp: float | None
    sma_fast: float
    sma_slow: float
    gap_pct: float  # signed (fast - slow) / slow x 100 on the last closed candle
    slope_pct: float  # gap change per candle
    candles_to_cross: float | None  # APPROACHING only
    minutes_to_cross: float | None
    crossed_candles_ago: int | None  # CROSSED only: 0 = the last closed candle
    candle_ts: int  # start of the last closed candle (epoch seconds)
    # How busy the stock is, from the same 1-minute candles (None when they do not say).
    volume: float | None = None  # shares traded today so far
    volume_window: float | None = None  # shares traded in the last `window_min` minutes
    move_pct: float | None = None  # price change over the last `window_min` minutes, signed
    speed_pct_per_min: float | None = None  # move_pct / minutes it took, signed
    window_min: int = ACTIVITY_WINDOW_MIN

    def as_dict(self) -> dict:
        out = asdict(self)
        for key in ("gap_pct", "slope_pct", "sma_fast", "sma_slow", "candles_to_cross", "minutes_to_cross"):
            if out[key] is not None:
                out[key] = round(out[key], 4)
        for key in ("move_pct", "speed_pct_per_min"):
            if out[key] is not None:
                out[key] = round(out[key], 4)
        return out


def outlook(closed: pd.DataFrame, minutes: int, symbol: str = "", ltp: float | None = None) -> ScanRow | None:
    """Read one stock's enriched CLOSED candles. None when nothing is close to a cross.

    A cross on the last two closed candles is `CROSSED`; otherwise the gap closing
    toward zero is `APPROACHING` (the same rule as `strategy_engine.minutes_until_cross`).
    """
    if closed is None or len(closed) < LOOKBACK:
        return None
    tail = closed.iloc[-LOOKBACK:]
    gaps: list[float] = []
    for _, row in tail.iterrows():
        gap = sma_gap_pct(row.get("sma_9"), row.get("sma_21"))
        if gap is None:
            return None
        gaps.append(gap)
    last = tail.iloc[-1]
    gap, prev = gaps[-1], gaps[-2]
    slope = (gaps[-1] - gaps[0]) / (len(gaps) - 1)
    base = dict(
        symbol=symbol,
        ltp=ltp,
        sma_fast=float(last["sma_9"]),
        sma_slow=float(last["sma_21"]),
        gap_pct=gap,
        slope_pct=slope,
        candle_ts=int(last["ts"]),
    )
    # Crossed between the last two closed candles (0), or one candle earlier and still on that side (1).
    def flipped(then: float, now: float) -> bool:
        return then != 0 and now != 0 and (then < 0) != (now < 0)

    ago = 0 if flipped(prev, gap) else 1 if flipped(gaps[0], prev) and (gap < 0) == (prev < 0) else None
    if ago is not None:
        side = BULLISH if gap > 0 else BEARISH
        return ScanRow(state=CROSSED, side=side, candles_to_cross=None, minutes_to_cross=None, crossed_candles_ago=ago, **base)
    if gap < 0 and slope > 0:
        candles = abs(gap) / slope
        return ScanRow(state=APPROACHING, side=BULLISH, candles_to_cross=candles, minutes_to_cross=candles * minutes, crossed_candles_ago=None, **base)
    if gap > 0 and slope < 0:
        candles = gap / abs(slope)
        return ScanRow(state=APPROACHING, side=BEARISH, candles_to_cross=candles, minutes_to_cross=candles * minutes, crossed_candles_ago=None, **base)
    return None


def _close_sec() -> int:
    """The session's close in seconds after local midnight (15:30 IST; 16:00 New York time in a US read)."""
    return SESSION_CLOSE_SEC if session_clock.is_nse() else session_clock.current().close_sec


def closed_bars(frame_1m: pd.DataFrame, minutes: int, now: dt.datetime) -> pd.DataFrame:
    """The stock's N-minute candles with the one still forming dropped."""
    bars = resample(frame_1m, minutes)
    if bars is None or bars.empty:
        return pd.DataFrame()
    now_ts = int(now.timestamp())
    # A bar is closed once its whole span is in the past, or the session it is in has ended: the day's last candle of
    # a size that does not divide the session (the 15:15 candle of 30 minutes or 1 hour) closes at 15:30.
    ts = bars["ts"].astype("int64")
    day_close = session_clock.day_start(session_clock.day_of(ts)) + _close_sec()
    ends = (ts + minutes * 60).where(ts + minutes * 60 <= day_close, day_close)
    bars = bars[ends <= now_ts]
    return bars.reset_index(drop=True)


def activity(frame_1m: pd.DataFrame, window: int = ACTIVITY_WINDOW_MIN) -> dict:
    """Volume and price speed from today's 1-minute candles. Read-only; no indicator code.

    Speed is the signed price change over the last `window` minutes divided by the
    minutes it took (the same idea as the Movers page's "fast movers"). Volume is
    Groww's running total for the session at the last candle, and the shares in the
    window are the difference of two running totals. A running total that fell
    (a reset) gives no window volume rather than a wrong one.
    """
    none = {"volume": None, "volume_window": None, "move_pct": None, "speed_pct_per_min": None, "window_min": window}
    if frame_1m is None or getattr(frame_1m, "empty", True) or not {"ts", "close"}.issubset(frame_1m.columns):
        return none
    df = frame_1m.sort_values("ts")
    last_ts = int(df["ts"].iloc[-1])
    today = df[session_clock.day_of(df["ts"].astype("int64")) == session_clock.day_of(last_ts)]
    if len(today) < 2:
        return none
    last = today.iloc[-1]
    older = today[today["ts"] <= last_ts - window * 60]
    base = older.iloc[-1] if len(older) else today.iloc[0]
    span_min = (last_ts - int(base["ts"])) / 60
    out = dict(none)
    base_close, last_close = float(base["close"]), float(last["close"])
    if span_min > 0 and base_close > 0:
        move = (last_close / base_close - 1) * 100
        out["move_pct"] = move
        out["speed_pct_per_min"] = move / span_min
    if "volume" in today.columns:
        total = pd.to_numeric(today["volume"], errors="coerce")
        now_vol, then_vol = total.iloc[-1], total.loc[base.name]
        if pd.notna(now_vol) and now_vol > 0:
            out["volume"] = float(now_vol)
            if pd.notna(then_vol) and 0 <= then_vol <= now_vol:
                out["volume_window"] = float(now_vol - then_vol)
    return out


def scan_one(symbol: str, frame_1m: pd.DataFrame, sma_fast: int, sma_slow: int, minutes: int, now: dt.datetime) -> ScanRow | None:
    if frame_1m is None or getattr(frame_1m, "empty", True):
        return None
    bars = closed_bars(frame_1m, minutes, now)
    if len(bars) < max(int(sma_slow), LOOKBACK) + 1:
        return None
    # The cross reads closes only. Dropping Groww's running volume keeps enrich() from working out
    # each candle's volume, which logs a warning at every day boundary: four days of 213 stocks flooded the log.
    enriched = enrich(bars.drop(columns=["volume"], errors="ignore"), sma_fast, sma_slow)
    ltp = float(frame_1m["close"].iloc[-1])
    row = outlook(enriched, minutes, symbol=symbol, ltp=round(ltp, 2))
    return None if row is None else replace(row, **activity(frame_1m))


def clean_symbols(raw: list[str]) -> list[str]:
    out: list[str] = []
    for item in raw:
        name = (item or "").strip().upper()
        if _SYMBOL.match(name) and name not in out:
            out.append(name)
    return out[:MAX_SYMBOLS]


def pick_smas(fast, slow, default_fast: int, default_slow: int) -> tuple[int, int]:
    """The SMA periods a scan reads: the ones asked for, else the main desk's (0 / none = not asked).

    Raises ValueError (in plain words) for periods outside SMA_MIN..SMA_MAX or a fast one that is not shorter."""
    try:
        fast, slow = int(fast or 0), int(slow or 0)
    except (TypeError, ValueError):
        raise ValueError("The SMA periods must be whole numbers.") from None
    if not fast and not slow:
        return int(default_fast), int(default_slow)
    if not fast or not slow:
        raise ValueError("Give both SMA periods, the fast one and the slow one.")
    if not (SMA_MIN <= fast <= SMA_MAX and SMA_MIN <= slow <= SMA_MAX):
        raise ValueError(f"The SMA periods must be between {SMA_MIN} and {SMA_MAX}.")
    if fast >= slow:
        raise ValueError("The fast SMA must be shorter than the slow SMA (for example 20 and 50).")
    return fast, slow


def window_days(minutes: int, sma_slow: int) -> int:
    """Calendar days of 1-minute candles a scan on `minutes` candles needs before now for its slow SMA to be formed.

    Never under WARMUP_DAYS (so SMA 21 on candles up to 15 minutes reads the same days as always) and never over
    MAX_WINDOW_DAYS: an hour candle has 7 a session, so SMA 21 needs 4 sessions and SMA 50 needs 8."""
    per_session = -(-(SESSION_MINUTES if session_clock.is_nse() else session_clock.current().minutes) // max(1, int(minutes)))
    sessions = -(-(max(2, int(sma_slow)) + 1) // per_session)
    days = -(-sessions * 7 // 5) + 2  # weekends, and a holiday to spare
    return max(WARMUP_DAYS, min(MAX_WINDOW_DAYS, days))


def download_days(minutes: int, sma_slow: int, sizes: tuple = ()) -> int:
    """Days a pass downloads: its own candle's window, widened (to OTHER_SIZES_DAYS at most) for the other `sizes` a row reads."""
    own = window_days(minutes, sma_slow)
    others = max((window_days(m, sma_slow) for m in sizes), default=own)
    return min(MAX_WINDOW_DAYS, max(own, min(OTHER_SIZES_DAYS, others)))


def window_start(now: dt.datetime, days: int) -> dt.datetime:
    """Midnight `days` calendar days before `now`, without a time zone (what the candle download takes)."""
    return (now - dt.timedelta(days=int(days))).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)


def cut_window(frame_1m: pd.DataFrame, now: dt.datetime, days: int) -> pd.DataFrame:
    """`frame_1m` from `window_start(now, days)` on: a longer download read as a scan with that window would have."""
    if frame_1m is None or getattr(frame_1m, "empty", True) or "ts" not in frame_1m.columns:
        return frame_1m
    start = window_start(now, days).replace(tzinfo=session_clock.tz())
    cut = int(start.timestamp())
    ts = frame_1m["ts"].astype("int64")
    if int(ts.iloc[0]) >= cut:
        return frame_1m
    return frame_1m[ts >= cut].reset_index(drop=True)


def cache_key(now: dt.datetime, minutes: int) -> int:
    """Changes when a new candle closes; constant after the close and on weekends."""
    if not (market_is_open(now) if session_clock.is_nse() else session_clock.is_open(now)):
        return -1
    return bucket_start(int(now.timestamp()), minutes)


@dataclass
class Status:
    running: bool = False
    done: int = 0
    total: int = 0
    failed: int = 0
    error: str | None = None
    minutes: int = 5
    sma_fast: int = 9
    sma_slow: int = 21
    as_of: str | None = None  # when the last finished pass started (IST)
    finished_at: str | None = None  # wall-clock time (IST) the last pass ended
    market_open: bool = False
    rows: list[dict] = field(default_factory=list)


class CrossScanner:
    """One scan at a time; the last finished result is kept until the next candle closes."""

    def __init__(self) -> None:
        self.status = Status()
        self._task: asyncio.Task | None = None
        self._key: tuple | None = None
        self._started_at = 0.0
        # Called with (snapshot, meta) when a pass finishes with something read (scan_history).
        self.on_done: Callable[[dict, dict], None] | None = None
        self._meta: dict = {}

    def stop(self, reason: str) -> None:
        """Cancel a running pass (the Scalp page's Pause scans). The last finished rows stay."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
        if self.status.running:
            self.status.running = False
            self.status.error = reason
            self._key = None

    def snapshot(self) -> dict:
        s = self.status
        return {
            "running": s.running,
            "done": s.done,
            "total": s.total,
            "failed": s.failed,
            "error": s.error,
            "minutes": s.minutes,
            "finished_at": s.finished_at,
            "sma_fast": s.sma_fast,
            "sma_slow": s.sma_slow,
            "as_of": s.as_of,
            "market_open": s.market_open,
            "rows": s.rows,
        }

    def start(
        self,
        symbols: list[str],
        fetch: Fetch,
        *,
        minutes: int = 5,
        sma_fast: int = 9,
        sma_slow: int = 21,
        force: bool = False,
        now: dt.datetime | None = None,
        job: Job | None = None,
        meta: dict | None = None,
    ) -> dict:
        """Begin a pass unless one is running or the result is already for this candle.

        With `job`, each stock is read by it (download and analysis) instead of `fetch` + `scan_one`.
        """
        if minutes not in SCAN_MINUTES:
            raise ValueError(f"Candle size must be one of {', '.join(str(m) for m in SCAN_MINUTES)} minutes")
        names = clean_symbols(symbols)
        if not names:
            raise ValueError("No stocks to scan")
        now = now or dt.datetime.now(IST)
        key = (cache_key(now, minutes), minutes, sma_fast, sma_slow, tuple(names))
        if self.status.running:
            return self.snapshot()
        fresh = self._key == key and self.status.as_of is not None
        if fresh and not force:
            return self.snapshot()
        if time.monotonic() - self._started_at < MIN_RESCAN_SEC and self._key is not None:
            return self.snapshot()
        self._started_at = time.monotonic()
        self._meta = dict(meta or {})
        self.status.running = True
        self.status.done = 0
        self.status.total = len(names)
        self.status.failed = 0
        self.status.error = None
        self.status.minutes, self.status.sma_fast, self.status.sma_slow = minutes, sma_fast, sma_slow
        self._task = asyncio.get_running_loop().create_task(self._run(names, fetch, key, minutes, sma_fast, sma_slow, now, job))
        return self.snapshot()

    async def _run(
        self, names: list[str], fetch: Fetch, key: tuple, minutes: int, sma_fast: int, sma_slow: int, now: dt.datetime,
        job: Job | None = None,
    ) -> None:
        start = window_start(now, window_days(minutes, sma_slow))
        end = now.replace(tzinfo=None)
        rows: list[ScanRow] = []
        errors: dict[str, int] = {}
        ok = 0
        gate = asyncio.Semaphore(CONCURRENCY)
        abort = asyncio.Event()

        async def one(symbol: str, delay: float) -> None:
            nonlocal ok
            await asyncio.sleep(delay)
            if abort.is_set():
                return
            async with gate:
                if abort.is_set():
                    return
                try:
                    if job is not None:
                        row = await job(symbol, start, end)
                    else:
                        row = scan_one(symbol, await fetch(symbol, start, end), sma_fast, sma_slow, minutes, now)
                    ok += 1
                    if row is not None:
                        rows.append(row)
                except Exception as exc:  # noqa: BLE001
                    text = (str(exc).strip() or type(exc).__name__)[:200]
                    errors[text] = errors.get(text, 0) + 1
                    self.status.failed += 1
                    if ok == 0 and self.status.failed >= GIVE_UP_AFTER:
                        abort.set()
                finally:
                    self.status.done += 1

        try:
            await asyncio.gather(*(one(name, i * CALL_GAP_SEC) for i, name in enumerate(names)))
        except Exception as exc:  # noqa: BLE001
            log.exception("cross scan failed")
            errors[str(exc)[:200] or type(exc).__name__] = 1
        # Soonest to cross first, then the stocks that just crossed (newest first).
        rows.sort(key=lambda r: (0, r.minutes_to_cross or 0.0) if r.state == APPROACHING else (1, r.crossed_candles_ago or 0))
        self.status.rows = [r.as_dict() for r in rows]
        self.status.as_of = now.isoformat(timespec="seconds")
        self.status.market_open = market_is_open(now)
        if ok == 0 and errors:
            self.status.error = max(errors, key=errors.get)
            self._key = None  # nothing worth caching: the next ask tries again
        else:
            self.status.error = None if not errors else f"{self.status.failed} stock(s) could not be read ({max(errors, key=errors.get)})"
            self._key = key
        self.status.finished_at = dt.datetime.now(IST).isoformat(timespec="seconds")
        self.status.running = False
        if self.on_done is not None and ok > 0:
            try:
                self.on_done(self.snapshot(), self._meta)
            except Exception:  # noqa: BLE001
                log.exception("could not hand the finished scan to history")
