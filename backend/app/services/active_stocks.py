"""Most active stocks: where the money is trading on NSE right now.

The scalp monitor ranks only the stocks the desk already streams. This scans
the whole F&O stock list (about 200 of the most traded NSE names) with one
Groww quote per stock and ranks them by what the crowd is doing:

* **₹ traded today** — volume × average price. The plainest measure of where
  traders are.
* **Volume vs usual** — today's volume so far against the 20-day average
  scaled to the share of the session gone. 2× means twice the usual crowd.
* **Buy vs sell quantity** — Groww's total pending buy and sell quantity in
  the order book. More buyers waiting than sellers leans up, and the reverse.
* **vs average price** — the day's average traded price is the session VWAP:
  above it, today's buyers are in profit.
* **Speed** — the price change since the previous scan, in % per minute
  (signed; none on the day's first scan or after a gap of over 30 minutes).
* **Executed buy %** (`flow_buy`, owner's request: the waiting orders are only intentions) — of the shares that
  actually traded over the last `flow_minutes` closed minutes (0 = since 09:15), the share bought at market,
  estimated by trade_flow.py (the bots' recorded seconds by the tick rule, else each 1-minute candle's shape), plus
  the whole day's (`flow_day_buy`). One 1-minute candle download per stock, for the busiest `flow_top` stocks by money
  traded only (`flow_on`, on by default), after the quotes; Groww's rate limit goes to the bots first.

Every finished pass can be kept (`on_done`, saved to the scan history as kind
`active` by routes_scalp), so the page can show what any past scan said.

**Auto scan** (`AutoSettings`, `active_auto.json` next to the desk database, `ACTIVE_AUTO_FILE`): the server
scans by itself every `every_min` minutes (`EVERY_CHOICES`, default 5) while NSE is open, no browser needed. On by
default on the desk and the scanner (the old fixed 5-minute loop), off on the backtest server. A manual Scan now
counts as a run. Pause scans and SCANS=off still stop it.

Market data only. Nothing here places, changes or cancels an order.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path

import groww_pressure
from app.core.market_clock import IST, ist_now, is_market_open

log = logging.getLogger("active_stocks")

SCAN_EVERY_SEC = 300          # the default auto-scan interval (5 minutes)
EVERY_CHOICES = (1, 2, 3, 4, 5, 10, 15, 20, 30, 60)
DEFAULT_EVERY = 5
CHECK_SEC = 15                # how often the auto-scan loop looks at the clock
MIN_MANUAL_GAP_SEC = 60       # "Scan now" at most once a minute
CONCURRENCY = 3               # parallel quote calls, gentle on Groww's rate limit
CALL_GAP_SEC = 0.12
MAX_UNIVERSE = 250
AVG_DAYS = 20
SPEED_MAX_GAP_MIN = 30        # no speed when the previous scan is older than this
SESSION_OPEN = dt.time(9, 15)
SESSION_MINUTES = 375         # 09:15–15:30


@dataclass
class ActiveRow:
    symbol: str
    ltp: float
    change_pct: float | None        # vs previous close
    volume: int
    value_cr: float                 # volume × average price, ₹ crore
    avg_price: float | None         # Groww's average traded price today (session VWAP)
    vwap_dist_pct: float | None     # ltp vs average price
    rvol: float | None              # volume so far / usual volume by this time
    buy_qty: int | None             # total pending buy quantity
    sell_qty: int | None            # total pending sell quantity
    buy_share: float | None         # buy_qty / (buy_qty + sell_qty), 0..1
    range_pct: float | None         # today's high-low as % of open
    bias: str                       # LONG / SHORT / NONE
    speed_pct_min: float | None = None  # % per minute since the previous scan (signed)
    read_at: str | None = None          # IST time this stock's quote (order book) was read; the scan's as_of is its start
    flow_buy: float | None = None       # executed buy % of the shares traded over the last flow_minutes (0-100)
    flow_day_buy: float | None = None   # the same since 09:15
    flow_src: str | None = None         # "ticks" / "candles" / "ticks + candles" (trade_flow.source_word)
    flow_from: str | None = None        # HH:MM the window starts
    flow_to: str | None = None          # HH:MM it ends (the last closed minute's end)
    upper_circuit: float | None = None  # the day's upper / lower circuit price, when Groww's quote gives it
    lower_circuit: float | None = None  # (one_sided.py: locked / near a circuit)

    def as_dict(self) -> dict:
        return asdict(self)


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # NaN -> None


def _pick(data: dict, *keys):
    for key in keys:
        if isinstance(data, dict) and data.get(key) not in (None, ""):
            return data[key]
    return None


def session_fraction(now: dt.datetime) -> float:
    """Share of the 09:15–15:30 session gone, floored so the first minutes
    do not divide by almost nothing."""
    start = dt.datetime.combine(now.date(), SESSION_OPEN, tzinfo=now.tzinfo)
    gone = (now - start).total_seconds() / 60
    return max(0.05, min(1.0, gone / SESSION_MINUTES))


def row_from_quote(symbol: str, data: dict, avg_daily_volume: float | None, fraction: float) -> ActiveRow | None:
    """One ranked row from a Groww quote payload. None without a price or volume."""
    ltp = _num(_pick(data, "last_price", "ltp"))
    volume = _num(_pick(data, "volume", "day_volume", "total_traded_volume"))
    if not ltp or ltp <= 0 or volume is None or volume <= 0:
        return None
    ohlc = data.get("ohlc") if isinstance(data.get("ohlc"), dict) else {}
    prev_close = _num(_pick(ohlc, "close"))
    day_open = _num(_pick(ohlc, "open"))
    high, low = _num(_pick(ohlc, "high")), _num(_pick(ohlc, "low"))
    avg_price = _num(_pick(data, "average_price", "avg_price", "atp"))

    change = _num(_pick(data, "day_change_perc", "day_change_percentage"))
    if change is None and prev_close:
        change = (ltp - prev_close) / prev_close * 100
    vwap_dist = (ltp - avg_price) / avg_price * 100 if avg_price else None
    traded_at = avg_price or ltp
    rvol = None
    if avg_daily_volume and avg_daily_volume > 0:
        rvol = volume / (avg_daily_volume * fraction)

    buy = _num(_pick(data, "total_buy_quantity", "total_bid_quantity"))
    sell = _num(_pick(data, "total_sell_quantity", "total_ask_quantity"))
    # A one-sided book (no buy or no sell orders waiting) is a bad quote, not a 0 % / 100 % read: unknown.
    share = buy / (buy + sell) if buy and sell and buy > 0 and sell > 0 else None
    range_pct = (high - low) / day_open * 100 if high and low and day_open else None
    upper = _num(_pick(data, "upper_circuit_limit", "upper_circuit", "upper_circuit_price", "upper_limit"))
    lower = _num(_pick(data, "lower_circuit_limit", "lower_circuit", "lower_circuit_price", "lower_limit"))

    bias = "NONE"
    if vwap_dist is not None and change is not None:
        if vwap_dist > 0 and change > 0:
            bias = "LONG"
        elif vwap_dist < 0 and change < 0:
            bias = "SHORT"

    return ActiveRow(
        symbol=symbol,
        ltp=round(ltp, 2),
        change_pct=change,
        volume=int(volume),
        value_cr=volume * traded_at / 1e7,
        avg_price=round(avg_price, 2) if avg_price else None,
        vwap_dist_pct=vwap_dist,
        rvol=rvol,
        buy_qty=int(buy) if buy is not None else None,
        sell_qty=int(sell) if sell is not None else None,
        buy_share=share,
        range_pct=range_pct,
        bias=bias,
        upper_circuit=round(upper, 2) if upper and upper > 0 else None,
        lower_circuit=round(lower, 2) if lower and lower > 0 else None,
    )


SORTS = {
    "value": lambda r: r.value_cr,
    "rvol": lambda r: r.rvol or 0.0,
    "change": lambda r: abs(r.change_pct or 0.0),
    "pressure": lambda r: abs((r.buy_share or 0.5) - 0.5),
    "speed": lambda r: abs(r.speed_pct_min or 0.0),
    "vwap": lambda r: abs(r.vwap_dist_pct or 0.0),
    "flow": lambda r: abs((r.flow_buy if r.flow_buy is not None else 50.0) - 50.0),
}

FLOW_MINUTES = (0, 1, 3, 5, 10, 15, 30, 60)   # 0 = since 09:15
DEFAULT_FLOW_MINUTES = 15
DEFAULT_FLOW_TOP = 60
FLOW_TOP_MAX = MAX_UNIVERSE


def flow_read(symbol: str, frame, now_ts: float, minutes: int) -> dict:
    """Executed buy % of one stock from today's 1-minute candles (ts, open, high, low, close, running volume): over
    the last `minutes` closed minutes (0 = all of today's) and over the whole day. The forming minute is left out.
    {} when there is no closed minute with volume."""
    import trade_flow

    if frame is None or len(frame) == 0:
        return {}
    closed = frame[frame["ts"].astype(float) + 60 <= float(now_ts)]
    if len(closed) == 0:
        return {}
    first = float(closed["ts"].min())
    end = float(closed["ts"].max()) + 60
    start = first if not minutes else max(first, end - int(minutes) * 60)
    day = trade_flow.minutes(symbol, closed, first, end)
    win = [p for p in day if p["time"] >= start]
    out: dict = {}
    pct = trade_flow.share(win, "LONG")
    if pct is None:
        return {}
    out["flow_buy"] = pct
    out["flow_day_buy"] = trade_flow.share(day, "LONG")
    out["flow_src"] = trade_flow.source_word(win)
    when = lambda t: dt.datetime.fromtimestamp(t, IST).strftime("%H:%M")  # noqa: E731
    out["flow_from"], out["flow_to"] = when(start), when(end)
    return out


def add_speed(rows: list[ActiveRow], prev: dict[str, float], prev_at: dt.datetime | None, now: dt.datetime) -> None:
    """Each row's price change since the previous scan, in % per minute. Left None without
    a previous price, across days, or when the previous scan is under a minute or over
    SPEED_MAX_GAP_MIN minutes old."""
    if prev_at is None or prev_at.date() != now.date():
        return
    gap = (now - prev_at).total_seconds() / 60
    if gap < 1 or gap > SPEED_MAX_GAP_MIN:
        return
    for row in rows:
        before = prev.get(row.symbol)
        if before and before > 0:
            row.speed_pct_min = (row.ltp - before) / before * 100 / gap


@dataclass
class AutoSettings:
    on: bool = True
    every_min: int = DEFAULT_EVERY
    # Executed volume (flow_read): read for the busiest flow_top stocks, over the last flow_minutes (0 = the day).
    flow_on: bool = True
    flow_minutes: int = DEFAULT_FLOW_MINUTES
    flow_top: int = DEFAULT_FLOW_TOP


def auto_path() -> Path:
    """ACTIVE_AUTO_FILE, else next to the desk's SQLite file (the Fly volume), else here."""
    explicit = os.environ.get("ACTIVE_AUTO_FILE", "").strip()
    if explicit:
        return Path(explicit)
    url = os.environ.get("DATABASE_URL", "")
    if "sqlite" in url and ":///" in url:
        return Path(url.split(":///", 1)[1]).with_name("active_auto.json")
    return Path("active_auto.json")


def _default_on() -> bool:
    try:
        import server_role

        return not server_role.is_backtest()
    except Exception:  # noqa: BLE001
        return True


def clean_auto(raw: dict | None) -> AutoSettings:
    out = AutoSettings(on=_default_on())
    raw = raw or {}
    if "on" in raw:
        out.on = bool(raw["on"])
    try:
        every = int(raw.get("every_min", DEFAULT_EVERY))
    except (TypeError, ValueError):
        every = DEFAULT_EVERY
    out.every_min = every if every in EVERY_CHOICES else DEFAULT_EVERY
    if "flow_on" in raw:
        out.flow_on = bool(raw["flow_on"])
    try:
        mins = int(raw.get("flow_minutes", DEFAULT_FLOW_MINUTES))
    except (TypeError, ValueError):
        mins = DEFAULT_FLOW_MINUTES
    out.flow_minutes = mins if mins in FLOW_MINUTES else DEFAULT_FLOW_MINUTES
    try:
        top = int(raw.get("flow_top", DEFAULT_FLOW_TOP))
    except (TypeError, ValueError):
        top = DEFAULT_FLOW_TOP
    out.flow_top = max(10, min(FLOW_TOP_MAX, top))
    return out


def load_auto() -> AutoSettings:
    try:
        return clean_auto(json.loads(auto_path().read_text()))
    except FileNotFoundError:
        return clean_auto(None)
    except Exception as exc:  # noqa: BLE001 — a broken file falls back to the defaults
        log.warning("could not read the most-active auto settings: %s", exc)
        return clean_auto(None)


def save_auto(settings: AutoSettings) -> None:
    path = auto_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings)))
    tmp.replace(path)


class ActiveScanner:
    """Holds the last scan and runs the next one. Memory only (the auto settings are saved)."""

    def __init__(self) -> None:
        self.rows: list[ActiveRow] = []
        self.as_of: dt.datetime | None = None
        self.universe: int = 0
        self.failed: int = 0
        # The stocks the last pass could not read, with why (shown under "N failed" on the card and in History).
        self.missed: list[dict] = []
        self.error: str | None = None
        self.running = False
        self._avg_volume: dict[str, float] = {}
        self._avg_day: dt.date | None = None
        self._last_start: dt.datetime | None = None
        self._task: asyncio.Task | None = None
        # Last scan's prices for the speed column.
        self._prev: dict[str, float] = {}
        self._prev_at: dt.datetime | None = None
        # Called with the full snapshot after each pass with rows (the scan history).
        self.on_done = None
        self.manual_task: asyncio.Task | None = None
        # The card's Stop: the running pass asks Groww for no more stocks and keeps the last finished rows.
        self._stop = False
        # Scalp page "Pause scans": no new pass, and a running pass stops asking Groww.
        self.paused = False
        self.auto: AutoSettings | None = None
        self.auto_error: str | None = None

    @property
    def auto_settings(self) -> AutoSettings:
        if self.auto is None:
            self.auto = load_auto()
        return self.auto

    def set_auto(self, on: bool | None = None, every_min: int | None = None, flow_on: bool | None = None,
                 flow_minutes: int | None = None, flow_top: int | None = None) -> AutoSettings:
        cur = self.auto_settings
        raw = asdict(cur)
        if on is not None:
            raw["on"] = on
        if flow_on is not None:
            raw["flow_on"] = bool(flow_on)
        if flow_minutes is not None:
            if int(flow_minutes) not in FLOW_MINUTES:
                raise ValueError(f"flow_minutes must be one of {', '.join(map(str, FLOW_MINUTES))}")
            raw["flow_minutes"] = int(flow_minutes)
        if flow_top is not None:
            raw["flow_top"] = int(flow_top)
        if every_min is not None:
            if int(every_min) not in EVERY_CHOICES:
                raise ValueError(f"every_min must be one of {', '.join(map(str, EVERY_CHOICES))}")
            raw["every_min"] = int(every_min)
        self.auto = clean_auto(raw)
        save_auto(self.auto)
        return self.auto

    def next_auto_at(self, now: dt.datetime | None = None) -> dt.datetime | None:
        """When the next automatic pass starts (None while it is off or paused)."""
        cfg = self.auto_settings
        if not cfg.on or self.paused:
            return None
        now = now or ist_now()
        if self._last_start is None:
            return now
        return max(now, self._last_start + dt.timedelta(minutes=cfg.every_min))

    def auto_due(self, now: dt.datetime | None = None) -> bool:
        """The auto scan wants a pass now (market open, on, not paused, interval gone by)."""
        now = now or ist_now()
        if self.running or not is_market_open(now):
            return False
        nxt = self.next_auto_at(now)
        return nxt is not None and nxt <= now

    def auto_view(self) -> dict:
        cfg = self.auto_settings
        nxt = self.next_auto_at()
        return {
            "on": cfg.on,
            "every_min": cfg.every_min,
            "every_choices": list(EVERY_CHOICES),
            "flow_on": cfg.flow_on,
            "flow_minutes": cfg.flow_minutes,
            "flow_top": cfg.flow_top,
            "flow_choices": list(FLOW_MINUTES),
            "next_at": nxt.astimezone(IST).isoformat() if nxt and cfg.on and is_market_open() else None,
            "last_error": self.auto_error,
        }

    def universe_symbols(self) -> list[str]:
        from app.services.instruments import instrument_master

        try:
            names = instrument_master.fno_stocks()
        except Exception as exc:  # noqa: BLE001 — the list is a public CSV; a network blip must not break the page
            self.error = f"Could not load the F&O stock list: {exc}"
            return []
        return names[:MAX_UNIVERSE]

    async def _average_volumes(self, client, symbols: list[str], today: dt.date) -> None:
        """20-day average daily volume, fetched once a day per stock."""
        if self._avg_day != today:
            self._avg_volume = {}
            self._avg_day = today
        missing = [s for s in symbols if s not in self._avg_volume]
        if not missing:
            return
        before = dt.datetime.combine(today - dt.timedelta(days=1), dt.time(23, 59))
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(symbol: str) -> None:
            async with sem:
                await groww_pressure.wait_for_bots()
                try:
                    vols = await client.get_daily_volumes(symbol, AVG_DAYS, end=before)
                except Exception:  # noqa: BLE001 — no average just means no "vs usual" for that stock
                    vols = []
                good = [v for v in vols if v and v > 0]
                self._avg_volume[symbol] = sum(good) / len(good) if good else 0.0
                await asyncio.sleep(CALL_GAP_SEC)

        await asyncio.gather(*(one(s) for s in missing))

    async def scan(self, client, symbols: list[str] | None = None, now: dt.datetime | None = None) -> None:
        if self.running:
            return
        self.running = True
        self._stop = False
        self._last_start = ist_now()
        try:
            names = symbols if symbols is not None else self.universe_symbols()
            if not names:
                self.error = self.error or "No F&O stock list to scan."
                return
            now = now or ist_now()
            await self._average_volumes(client, names, now.date())
            fraction = session_fraction(now)
            sem = asyncio.Semaphore(CONCURRENCY)
            rows: list[ActiveRow] = []
            failed = 0
            errors: list[str] = []
            missed: list[dict] = []

            async def one(symbol: str) -> None:
                nonlocal failed
                async with sem:
                    if self.paused or self._stop:
                        return
                    await groww_pressure.wait_for_bots()  # bots first on Groww's rate limit
                    try:
                        data = await client.get_quote_payload(symbol)
                    except Exception as exc:  # noqa: BLE001
                        failed += 1
                        errors.append(str(exc))
                        missed.append({"symbol": symbol, "why": _why(exc)})
                        return
                    finally:
                        await asyncio.sleep(CALL_GAP_SEC)
                    row = row_from_quote(symbol, data, self._avg_volume.get(symbol), fraction)
                    if row is not None:
                        row.read_at = ist_now().isoformat(timespec="seconds")
                        rows.append(row)
                    else:
                        missed.append({"symbol": symbol, "why": "Groww sent no price or volume"})

            await asyncio.gather(*(one(s) for s in names))
            if self._stop:
                # Stopped by the person (the card's Stop): the last finished scan stays on screen.
                self.error = "Stopped by you. The last finished scan is still shown."
                return
            if self.auto_settings.flow_on and rows:
                await self._read_flow(client, rows, now)
                if self._stop:
                    self.error = "Stopped by you. The last finished scan is still shown."
                    return
            add_speed(rows, self._prev, self._prev_at, now)
            if rows:
                self._prev = {r.symbol: r.ltp for r in rows}
                self._prev_at = now
            self.rows = sorted(rows, key=SORTS["value"], reverse=True)
            self.universe = len(names)
            self.failed = failed
            self.missed = sorted(missed, key=lambda m: m["symbol"])
            self.as_of = now
            self.error = None if rows else (errors[0] if errors else "Groww sent no volume for these stocks yet.")
            if rows and self.on_done is not None:
                try:
                    self.on_done(self.snapshot(top=len(rows)))
                except Exception:  # noqa: BLE001 — history must never break a scan
                    log.exception("could not keep the most-active scan")
        finally:
            self.running = False

    async def _read_flow(self, client, rows: list[ActiveRow], now: dt.datetime) -> None:
        """Executed buy % (flow_read) for the busiest flow_top rows by money traded: one 1-minute candle download
        each, today only. A stock whose candles cannot be read keeps no executed %."""
        import pandas as pd

        cfg = self.auto_settings
        fetch = getattr(client, "get_candles_window", None)
        if fetch is None:
            return
        busiest = sorted(rows, key=SORTS["value"], reverse=True)[: cfg.flow_top]
        start = dt.datetime.combine(now.date(), SESSION_OPEN)
        end = now.astimezone(IST).replace(tzinfo=None)
        now_ts = now.timestamp()
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(row: ActiveRow) -> None:
            async with sem:
                if self.paused or self._stop:
                    return
                await groww_pressure.wait_for_bots()
                try:
                    bars = await fetch(row.symbol, 1, start, end)
                except Exception:  # noqa: BLE001 — no candles just means no executed % for that stock
                    return
                finally:
                    await asyncio.sleep(CALL_GAP_SEC)
                if not bars:
                    return
                frame = pd.DataFrame(bars, columns=["ts", "open", "high", "low", "close", "volume"])
                try:
                    got = flow_read(row.symbol, frame, now_ts, cfg.flow_minutes)
                except Exception:  # noqa: BLE001
                    log.exception("executed volume read failed for %s", row.symbol)
                    return
                for key, value in got.items():
                    setattr(row, key, value)

        await asyncio.gather(*(one(r) for r in busiest))

    def stop_pass(self) -> bool:
        """Stop the pass that is running (manual or automatic). True when one was running."""
        if not self.running:
            return False
        self._stop = True
        return True

    def can_scan_now(self) -> bool:
        if self.running:
            return False
        if self._last_start is None:
            return True
        return (ist_now() - self._last_start).total_seconds() >= MIN_MANUAL_GAP_SEC

    def start_background(self, get_client) -> None:
        """The auto scan: every `every_min` minutes while it is on, the market is open and a Groww session exists."""
        if self._task is not None and not self._task.done():
            return

        async def loop() -> None:
            while True:
                try:
                    if self.auto_due():
                        client = get_client()
                        if client is None:
                            self.auto_error = "Groww is not connected, so the auto scan waits."
                        else:
                            self.auto_error = None
                            await self.scan(client)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — never let the loop die
                    self.error = f"{type(exc).__name__}: {exc}"
                    self.auto_error = self.error
                    log.warning("active scan failed: %s", exc)
                await asyncio.sleep(CHECK_SEC)

        self._task = asyncio.create_task(loop())

    def stop_background(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def snapshot(self, sort: str = "value", top: int = 50, bias: str | None = None, min_value_cr: float = 0.0) -> dict:
        key = SORTS.get(sort, SORTS["value"])
        rows = [r for r in self.rows if r.value_cr >= min_value_cr]
        if bias in ("LONG", "SHORT"):
            rows = [r for r in rows if r.bias == bias]
        rows = sorted(rows, key=key, reverse=True)[:top]
        return {
            "as_of": self.as_of.astimezone(IST).isoformat() if self.as_of else None,
            "universe": self.universe,
            "scanned": len(self.rows),
            "failed": self.failed,
            "missed": list(self.missed),
            "running": self.running,
            "error": self.error,
            "sort": sort if sort in SORTS else "value",
            "flow": {"on": self.auto_settings.flow_on, "minutes": self.auto_settings.flow_minutes,
                     "top": self.auto_settings.flow_top},
            "rows": [r.as_dict() for r in rows],
        }


def _why(exc: Exception) -> str:
    """A short reason a stock's quote could not be read (the first line, at most 80 characters)."""
    text = (str(exc).strip().splitlines() or [""])[0] or type(exc).__name__
    return text[:80]


active_scanner = ActiveScanner()
