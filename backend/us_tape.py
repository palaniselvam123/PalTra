"""US stocks' 1-minute candles for the read-only US scans and research (Trend quality, Strategy lab).

Prices come from Alpaca's market data (`app.services.alpaca`, read-only), with the key the US practice desk
already uses (saved on the /us page, or `ALPACA_API_KEY_ID` / `ALPACA_API_SECRET_KEY`). Only the regular session
(09:30 to the close, New York time) is kept, and each day's volume is turned into a running session total, the shape
Groww's candles have, so `indicators.derive_minute_volume` and every reader work unchanged.

**Which feed** (`Reader.feed`, asked once per key and kept `FEED_RECHECK_SEC`): Alpaca's docs say the free plan
limits only the latest 15 minutes of the full-market SIP feed, so the key is tried on SIP bars of a few days ago
(`probe`). Allowed: every bar older than `alpaca.SIP_DELAY` is SIP (whole-market volume); the newest minutes, which
only IEX serves free, are IEX bars whose volume is scaled by the SIP / IEX ratio of the hour before (`_live_tail`),
so today's running total still compares with full-market history (an estimate for those minutes only, never
cached: the day cache keeps days before today). Refused (403 / 422): IEX for everything, as before. The day cache is
kept apart per feed (`SIP~<ticker>` / `IEX~<ticker>`), so the two kinds of volume never mix in one history.

Days are read through `strategy_lab.load_tape` inside `session_clock.use(session_clock.US)`, so past days are kept in
the same day cache under `US-<ticker>` and only new days are downloaded.

There is no order path here: Alpaca's trading API is never called.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import time

import pandas as pd

import session_clock

#: The free IEX feed reports only that exchange's trades: volume is a few % of the whole market's, so volume vs
#: usual still compares like with like, but shares and money traded read low.
FEED_NOTE = "US volume is the IEX exchange's share only (Alpaca's free feed), so shares traded read low."
SIP_NOTE = (
    "US volume is the whole market's (Alpaca's SIP feed). The newest 15 minutes come from IEX, scaled to the "
    "whole market by the hour before, so their volume is an estimate."
)
UNKNOWN_NOTE = "US feed not checked yet: the first scan tries the whole-market (SIP) feed, else IEX."
#: Seconds the probe's answer is kept (a plan change is noticed within this).
FEED_RECHECK_SEC = 6 * 3600
#: Minutes of overlap (both feeds) used to scale the newest IEX minutes to the whole market.
SCALE_MINUTES = 60
#: Cache names: the feed goes in front of the ticker (`~` never appears in a ticker).
_SEP = "~"

#: Large US stocks (S&P 100 members, December 2026 copy). Edit when the index changes.
SP100 = (
    "AAPL", "ABBV", "ABT", "ACN", "ADBE", "AIG", "AMD", "AMGN", "AMT", "AMZN", "AVGO", "AXP", "BA", "BAC", "BK",
    "BKNG", "BLK", "BMY", "BRK.B", "C", "CAT", "CHTR", "CL", "CMCSA", "COF", "COP", "COST", "CRM", "CSCO", "CVS",
    "CVX", "DE", "DHR", "DIS", "DUK", "EMR", "F", "FDX", "GD", "GE", "GILD", "GM", "GOOG", "GOOGL", "GS", "HD",
    "HON", "IBM", "INTC", "INTU", "ISRG", "JNJ", "JPM", "KHC", "KO", "LIN", "LLY", "LMT", "LOW", "MA", "MCD",
    "MDLZ", "MDT", "MET", "META", "MMM", "MO", "MRK", "MS", "MSFT", "NEE", "NFLX", "NKE", "NOW", "NVDA", "ORCL",
    "PEP", "PFE", "PG", "PLTR", "PM", "PYPL", "QCOM", "RTX", "SBUX", "SCHW", "SO", "SPG", "T", "TGT", "TMO",
    "TMUS", "TSLA", "TXN", "UBER", "UNH", "UNP", "UPS", "USB", "V", "VZ", "WFC", "WMT", "XOM",
)
#: A few index funds, to read the market itself.
INDEX_FUNDS = ("SPY", "QQQ", "DIA", "IWM")

MAX_STOCKS = 250
_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
#: Seconds between two Alpaca requests (the free plan allows about 200 a minute).
CALL_GAP_SEC = 0.35


class NoKey(RuntimeError):
    pass


def clean_symbols(symbols) -> list[str]:
    """Upper-case tickers, repeats dropped, anything that is not a ticker left out; at most MAX_STOCKS."""
    out: list[str] = []
    for raw in symbols or []:
        name = str(raw or "").strip().upper()
        if name and _SYMBOL.match(name) and name not in out:
            out.append(name)
    return out[:MAX_STOCKS]


def universe(lists: list[str] | None, typed: list[str] | None = None, desk: list[str] | None = None) -> list[str]:
    """The stocks of the ticked lists (`sp100`, `funds`, `desk` = the US desk's own stocks) plus typed ones."""
    names: list[str] = []
    want = {str(x).lower() for x in (lists or [])}
    if "desk" in want:
        names += list(desk or [])
    if "sp100" in want:
        names += list(SP100)
    if "funds" in want:
        names += list(INDEX_FUNDS)
    names += list(typed or [])
    return clean_symbols(names)


def to_session_frame(rows: list[dict]) -> pd.DataFrame:
    """Alpaca's 1-minute bars as a Groww-shaped tape: regular session only, volume a running total per day."""
    cols = ["ts", "open", "high", "low", "close", "volume"]
    if not rows:
        return pd.DataFrame(columns=cols)
    frame = pd.DataFrame(rows)[cols].copy()
    frame["ts"] = frame["ts"].astype("int64")
    frame = frame.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    from app.services import us_market

    local = pd.to_datetime(frame["ts"], unit="s", utc=True).dt.tz_convert(session_clock.US.tz)
    dates = local.dt.date
    times = local.dt.time
    close = dates.map(us_market.close_time)
    keep = (times >= session_clock.US.open) & (times < close)
    frame, dates = frame[keep].reset_index(drop=True), dates[keep].reset_index(drop=True)
    frame["volume"] = pd.to_numeric(frame["volume"], errors="coerce").fillna(0.0).groupby(dates).cumsum()
    return frame


class Reader:
    """Downloads with one Alpaca client, re-made when the saved key changes. Keys are never logged."""

    def __init__(self, keys_fn=None, client_fn=None):
        self._keys_fn = keys_fn
        self._client_fn = client_fn
        self._client = None
        self._sig = None
        self._gate = asyncio.Lock()
        self._last = 0.0
        self._feed: str | None = None
        self._feed_at = 0.0
        self._ratios: dict[str, float] = {}

    async def _keys(self):
        if self._keys_fn is not None:
            return await self._keys_fn()
        from app.services.us_desk import us_desk

        return await us_desk.keys()

    async def client(self):
        keys = await self._keys()
        if keys is None:
            raise NoKey("No Alpaca key saved. Save the free Alpaca key on the US desk page (/us) to read US prices.")
        sig = (keys.key_id, keys.secret)
        if sig != self._sig:
            if self._client is not None and hasattr(self._client, "aclose"):
                await self._client.aclose()
            if self._client_fn is not None:
                self._client = self._client_fn(keys)
            else:
                from app.services import alpaca

                self._client = alpaca.AlpacaData(keys)
            self._sig = sig
            self._feed = None  # a new key: ask which feed it may read
        return self._client

    async def _pace(self) -> None:
        async with self._gate:
            wait = CALL_GAP_SEC - (time.monotonic() - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()

    async def _bars(self, client, symbol: str, start: dt.datetime, end: dt.datetime, feed: str) -> list[dict]:
        await self._pace()
        got = await client.bars([symbol], start.astimezone(dt.timezone.utc), end.astimezone(dt.timezone.utc), feed=feed)
        return list(got.get(symbol) or [])

    async def feed(self) -> str:
        """`sip` when this key may read full-market bars older than 15 minutes, else `iex` (kept FEED_RECHECK_SEC)."""
        client = await self.client()
        if self._feed is not None and time.monotonic() - self._feed_at < FEED_RECHECK_SEC:
            return self._feed
        from app.services import alpaca

        end = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)
        try:
            await self._bars(client, "SPY", end - dt.timedelta(hours=2), end, alpaca.SIP)
            found = alpaca.SIP
        except alpaca.AlpacaError as exc:
            if not exc.not_permitted:
                raise  # a bad key or an outage: say so, ask again next time
            found = alpaca.FEED
        self._feed, self._feed_at = found, time.monotonic()
        return found

    def current_feed(self) -> str | None:
        """The feed found for the saved key (`sip` | `iex`), None until a scan has asked."""
        return self._feed

    def note(self) -> str:
        if self._feed is None:
            return UNKNOWN_NOTE
        return SIP_NOTE if self._feed == "sip" else FEED_NOTE

    async def fetch(self, symbol: str, start: dt.datetime, end: dt.datetime) -> pd.DataFrame:
        """`strategy_lab.load_tape`'s download: one stock's bars from `start` to `end` (aware, or New York time).

        `symbol` carries the feed (`SIP~AAPL`); a bare ticker reads IEX."""
        from app.services import alpaca

        feed, _, ticker = symbol.rpartition(_SEP)
        feed = (feed or alpaca.FEED).lower()
        client = await self.client()
        zone = session_clock.US.tz
        start = start if start.tzinfo else start.replace(tzinfo=zone)
        end = end if end.tzinfo else end.replace(tzinfo=zone)
        if feed != alpaca.SIP:
            return to_session_frame(await self._bars(client, ticker, start, end, alpaca.FEED))
        cut = min(end, dt.datetime.now(dt.timezone.utc) - alpaca.SIP_DELAY)
        rows = await self._bars(client, ticker, start, cut, alpaca.SIP) if start < cut else []
        if end > cut:
            rows = rows + await self._live_tail(client, ticker, rows, max(start, cut), end)
        return to_session_frame(rows)

    async def _live_tail(self, client, ticker: str, sip_rows: list[dict], cut: dt.datetime, end: dt.datetime) -> list[dict]:
        """The minutes after `cut` from IEX, their volume scaled by SIP ÷ IEX over the SCALE_MINUTES before it."""
        from app.services import alpaca

        iex = await self._bars(client, ticker, cut - dt.timedelta(minutes=SCALE_MINUTES), end, alpaca.FEED)
        edge = int(cut.timestamp())
        ratio = scale_ratio(sip_rows, iex, edge - SCALE_MINUTES * 60, edge)
        if ratio is None:
            ratio = self._ratios.get(ticker)  # no overlap this time: the stock's last ratio, if any
        else:
            self._ratios[ticker] = ratio
        last_sip = max((r["ts"] for r in sip_rows), default=0)
        tail = [dict(r) for r in iex if r["ts"] > last_sip and r["ts"] >= edge]
        if ratio is not None:
            for r in tail:
                r["volume"] = float(r.get("volume") or 0) * ratio
        return tail

    async def tape(self, symbol: str, first: dt.date, last: dt.date) -> pd.DataFrame:
        """[first, last] (New York dates) from the day cache (kept per feed), the missing days downloaded once."""
        import strategy_lab

        feed = await self.feed()
        with session_clock.use(session_clock.US):
            return await strategy_lab.load_tape(f"{feed.upper()}{_SEP}{symbol}", first, last, self.fetch)


def scale_ratio(sip: list[dict], iex: list[dict], start: int, end: int) -> float | None:
    """Whole-market ÷ IEX volume over the minutes both feeds have in [start, end); None when either is empty."""
    sip_vol = {r["ts"]: float(r.get("volume") or 0) for r in sip if start <= r["ts"] < end}
    both = [r for r in iex if r["ts"] in sip_vol]
    a = sum(sip_vol[r["ts"]] for r in both)
    b = sum(float(r.get("volume") or 0) for r in both)
    if a <= 0 or b <= 0:
        return None
    return max(1.0, a / b)


reader = Reader()
