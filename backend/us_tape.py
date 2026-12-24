"""US stocks' 1-minute candles for the read-only US scans and research (Trend quality, Strategy lab).

Prices come from Alpaca's market data (`app.services.alpaca`, the free IEX feed, read-only), with the key the US
practice desk already uses (saved on the /us page, or `ALPACA_API_KEY_ID` / `ALPACA_API_SECRET_KEY`). Only the
regular session (09:30 to the close, New York time) is kept, and each day's volume is turned into a running session
total, the shape Groww's candles have, so `indicators.derive_minute_volume` and every reader work unchanged.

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
        return self._client

    async def fetch(self, symbol: str, start: dt.datetime, end: dt.datetime) -> pd.DataFrame:
        """`strategy_lab.load_tape`'s download: one stock's bars from `start` to `end` (aware, or New York time)."""
        client = await self.client()
        zone = session_clock.US.tz
        start = start if start.tzinfo else start.replace(tzinfo=zone)
        end = end if end.tzinfo else end.replace(tzinfo=zone)
        async with self._gate:
            wait = CALL_GAP_SEC - (time.monotonic() - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()
        got = await client.bars([symbol], start.astimezone(dt.timezone.utc), end.astimezone(dt.timezone.utc))
        return to_session_frame(got.get(symbol) or [])

    async def tape(self, symbol: str, first: dt.date, last: dt.date) -> pd.DataFrame:
        """[first, last] (New York dates) from the day cache, the missing days downloaded once."""
        import strategy_lab

        with session_clock.use(session_clock.US):
            return await strategy_lab.load_tape(symbol, first, last, self.fetch)


reader = Reader()
