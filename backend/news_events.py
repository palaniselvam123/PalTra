"""Past news with the minute it came out, for the news backtest (news_picks.py). Read-only: no key, no order path.

Two public sources, the ones the live news watcher reads (`app/services/stock_news.py`):

* **NSE filings** (always): NSE's corporate announcements of one calendar day in one answer for the whole market
  (`from_date` = `to_date`; checked against the per-stock answers by `app/research/announcement_snapshot_capture.py`).
  A filing counts from NSE's own release time (`exchdisstime`, never earlier than the time it was filed). A day the
  market-wide answer fails on, or a weekday it is empty for, is read stock by stock instead.
* **Newspaper headlines** (`google`, optional): Google News' search for the company's name, one request per stock and
  week, at most `GOOGLE_MAX_REQUESTS` new ones a read. Only headlines that name the company count, and an old results
  story put up again is left out (`stock_news.mark_stale`), as live.

Each item is scored by the app's word rules (`news_impact.score_text`: positive / negative, high / medium / low
impact), the same rules the live news entries use without AI, and gets its **tag** (`tag_of`), e.g. HIGH_POSITIVE.

What was read is kept (`news_events.db` next to the SMA database, `NEWS_EVENTS_FILE`): a finished day never changes,
so only days not read before are asked for again. A day that could not be read is named in `failed`; a backtest does
not start on a range with one (it would look like a day without news).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import json
import logging
import os
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from groww_client import IST

log = logging.getLogger("sma.newsevents")

#: Days read before the first backtest day, so news from a long weekend still counts on the first morning.
LEAD_DAYS = 5
MAX_STOCKS = 400
GOOGLE_MAX_REQUESTS = 250
NSE_GAP_SEC = 0.4
GOOGLE_GAP_SEC = 0.35
GOOGLE_AT_ONCE = 3
RETRY_SEC = (2.0, 5.0)
#: A day not finished yet (today) is asked again after this long.
FRESH_SEC = 300
KEEP_DAYS = 400
SENTIMENTS = ("POSITIVE", "NEGATIVE")
IMPACTS = ("HIGH", "MEDIUM", "LOW")
TAGS = tuple(f"{i}_{s}" for i in IMPACTS for s in SENTIMENTS)
TITLE_MAX = 160

_lock = threading.Lock()


def tag_of(item: dict) -> str | None:
    """HIGH_POSITIVE … LOW_NEGATIVE; None for a neutral headline."""
    side, impact = str(item.get("sentiment") or "").upper(), str(item.get("impact") or "LOW").upper()
    if side not in SENTIMENTS:
        return None
    return f"{impact if impact in IMPACTS else 'LOW'}_{side}"


# ---- what was read before ----------------------------------------------------------------------------------------------
def path() -> Path:
    explicit = os.environ.get("NEWS_EVENTS_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///") and ":memory:" not in url:
        return Path(url[len("sqlite:///"):]).parent / "news_events.db"
    return Path(__file__).resolve().parent / "news_events.db"


def _connect() -> sqlite3.Connection:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(file, timeout=10)
    con.execute(
        "CREATE TABLE IF NOT EXISTS read (kind TEXT NOT NULL, key TEXT NOT NULL, day TEXT NOT NULL, final INTEGER NOT NULL,"
        " at REAL NOT NULL, data BLOB NOT NULL, PRIMARY KEY (kind, key, day))"
    )
    return con


def _load(kind: str, key: str, day: str) -> list[dict] | None:
    """What was read before: a finished day always, an unfinished one only while it is fresh."""
    try:
        with _lock:
            con = _connect()
            try:
                row = con.execute("SELECT final, at, data FROM read WHERE kind = ? AND key = ? AND day = ?", (kind, key, day)).fetchone()
            finally:
                con.close()
        if row is None or (not row[0] and dt.datetime.now().timestamp() - float(row[1]) > FRESH_SEC):
            return None
        return json.loads(gzip.decompress(row[2]))
    except Exception:  # noqa: BLE001 - a damaged row is simply read again
        log.exception("could not read the saved news of %s %s", kind, day)
        return None


def _save(kind: str, key: str, day: str, items: list[dict], final: bool) -> None:
    try:
        blob = gzip.compress(json.dumps(items, separators=(",", ":")).encode())
        old = (dt.datetime.now(IST).date() - dt.timedelta(days=KEEP_DAYS)).isoformat()
        with _lock:
            con = _connect()
            try:
                con.execute("INSERT OR REPLACE INTO read (kind, key, day, final, at, data) VALUES (?, ?, ?, ?, ?, ?)",
                            (kind, key, day, int(final), dt.datetime.now().timestamp(), blob))
                con.execute("DELETE FROM read WHERE day < ?", (old,))
                con.commit()
            finally:
                con.close()
    except Exception:  # noqa: BLE001 - not kept: the next read asks again
        log.exception("could not keep the news of %s %s", kind, day)


# ---- NSE ---------------------------------------------------------------------------------------------------------------
def _nse_clock(raw) -> dt.datetime | None:
    for fmt in ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(str(raw or "").strip(), fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def parse_nse(rows: object) -> list[dict]:
    """NSE's announcement rows as {symbol, title, detail, url, at}, `at` being when NSE released it."""
    from app.services import stock_news

    if isinstance(rows, dict):
        rows = rows.get("data") or []
    out = []
    for row in rows if isinstance(rows, list) else []:
        got = stock_news.parse_nse_market([row]) if isinstance(row, dict) else []
        if not got:
            continue
        item = got[0]
        times = [t for t in (_nse_clock(row.get("exchdisstime")), _nse_clock(row.get("an_dt")), _nse_clock(row.get("sort_date"))) if t]
        if not times:
            continue  # without a time it can never be traded at the right minute
        out.append({"symbol": item["symbol"], "title": item["title"], "detail": (item.get("detail") or "")[:600] or None,
                    "url": item.get("url"), "at": max(times).isoformat(timespec="seconds")})
    return out


class _Nse:
    """One NSE conversation: its home page first (cookies), then paced requests, asked again when refused."""

    def __init__(self, client: httpx.AsyncClient):
        self.client, self.warm = client, False

    async def get(self, start: dt.date, end: dt.date, symbol: str | None = None) -> list[dict]:
        from urllib.parse import quote_plus

        from app.services import stock_news

        headers = {"User-Agent": stock_news.UA, "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}
        url = stock_news.NSE_MARKET_API + f"&from_date={start:%d-%m-%Y}&to_date={end:%d-%m-%Y}"
        if symbol:
            url += f"&symbol={quote_plus(symbol)}"
        for wait in (*RETRY_SEC, None):
            try:
                if not self.warm:
                    await self.client.get(stock_news.NSE_HOME, headers={**headers, "Accept": "text/html"})
                    self.warm = True
                res = await self.client.get(url, headers={**headers, "Referer": stock_news.NSE_MARKET_PAGE})
                res.raise_for_status()
                body = res.json()
                await asyncio.sleep(NSE_GAP_SEC)
                return parse_nse(body)
            except (httpx.HTTPError, ValueError):
                self.warm = False  # NSE drops its cookies now and then: open the home page again
                if wait is None:
                    raise
                await asyncio.sleep(wait)
        return []


def _on(items: list[dict], day: dt.date) -> list[dict]:
    return [i for i in items if str(i.get("at") or "")[:10] == day.isoformat()]


def _why(exc: BaseException) -> str:
    from app.services import stock_news

    return stock_news._why(exc) if isinstance(exc, Exception) else str(exc)


# ---- the read ---------------------------------------------------------------------------------------------------------
@dataclass
class Found:
    """What one read found: scored items (oldest first) and what is missing."""

    items: list[dict] = field(default_factory=list)
    #: day → {"filings": every NSE filing of the day, "yours": items about the asked stocks}
    per_day: dict[str, dict] = field(default_factory=dict)
    #: day → why NSE's filings could not be read
    failed: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {t: 0 for t in TAGS} | {"NEUTRAL": 0}
        for it in self.items:
            out[it.get("tag") or "NEUTRAL"] += 1
        return out


class Stopped(Exception):
    """The person pressed Stop."""


class _Reader:
    #: NSE refusals in a row (each already asked three times) after which the read gives up on it.
    GIVE_UP = 3

    def __init__(self, client, names: list[str], days: list[dt.date], today: dt.date, on_step, should_stop):
        self.client, self.names, self.days, self.today = client, names, days, today
        self.on_step, self.should_stop = on_step, should_stop
        self.nse = _Nse(client)
        self.out = Found()
        self.done, self.total = 0, len(days)

    def step(self, text: str) -> None:
        if callable(self.should_stop) and self.should_stop():
            raise Stopped
        if callable(self.on_step):
            self.on_step(self.done, self.total, text)

    async def filings(self) -> list[dict]:
        """NSE's filings of every day about the asked stocks."""
        wanted, got, empty, refused, why = set(self.names), [], [], 0, ""
        for day in self.days:
            key = day.isoformat()
            self.step(f"NSE filings of {day:%d %b}")
            items = await asyncio.to_thread(_load, "nse", "*", key)
            if items is None and refused >= self.GIVE_UP:
                self.out.failed[key] = why
                items = []
            elif items is None:
                try:
                    items = _on(await self.nse.get(day, day), day)
                    refused = 0
                    if items or day.weekday() >= 5:
                        await asyncio.to_thread(_save, "nse", "*", key, items, day < self.today)
                    else:
                        empty.append(day)  # NSE has filings every weekday: an empty answer is asked for again
                except Exception as exc:  # noqa: BLE001 - named in `failed`, or read stock by stock below
                    items, refused, why = [], refused + 1, _why(exc)
                    self.out.failed[key] = why
                    empty.append(day)
            self.out.per_day[key] = {"filings": len(items), "yours": 0}
            got += [i for i in items if i["symbol"] in wanted]
            self.done += 1
        if empty and refused < self.GIVE_UP:
            got += await self._stock_by_stock(empty)
        return [{**i, "kind": "announcement", "source": "NSE"} for i in got]

    async def _stock_by_stock(self, days: list[dt.date]) -> list[dict]:
        """The days the market-wide answer failed on, asked per stock (one request a stock for all of them)."""
        keys = [d.isoformat() for d in days]
        got: list[dict] = []
        refused = 0
        self.total += len(self.names)
        for name in self.names:
            self.step(f"NSE filings of {name}")
            saved = [await asyncio.to_thread(_load, "nse1", name, k) for k in keys]
            if any(s is None for s in saved):
                try:
                    rows = await self.nse.get(days[0], days[-1], name)
                    refused = 0
                except Exception as exc:  # noqa: BLE001
                    refused += 1
                    for k in keys:
                        self.out.failed[k] = _why(exc)
                    if refused >= self.GIVE_UP:
                        return []
                    self.done += 1
                    continue
                saved = [[r for r in _on(rows, d) if r["symbol"] == name] for d in days]
                for d, part in zip(days, saved, strict=True):
                    await asyncio.to_thread(_save, "nse1", name, d.isoformat(), part, d < self.today)
            got += [i for part in saved for i in part or []]
            self.done += 1
        if refused == 0 and not any("stock by stock" in n for n in self.out.notes):
            for k in keys:
                self.out.failed.pop(k, None)
                self.out.per_day[k]["filings"] = sum(1 for i in got if i["at"][:10] == k)
            self.out.notes.append(f"{len(keys)} day(s) were read from NSE stock by stock.")
        return got

    # ---- newspaper headlines ----
    async def plan_google(self) -> list[tuple[str, dt.date]]:
        """(stock, Monday) still to ask Google for; refuses a read that needs too many requests."""
        weeks = sorted({d - dt.timedelta(days=d.weekday()) for d in self.days})
        self.weeks = weeks
        todo = []
        for name in self.names:
            for w in weeks:
                if await asyncio.to_thread(_load, "google", name, w.isoformat()) is None:
                    todo.append((name, w))
        if len(todo) > GOOGLE_MAX_REQUESTS:
            raise ValueError(
                f"Newspaper headlines need one request per stock and week: {len(todo)} here, at most {GOOGLE_MAX_REQUESTS} "
                "in one read. Pick fewer stocks or fewer days, or leave newspaper headlines off."
            )
        self.total += len(todo)
        return todo

    async def headlines(self, todo: list[tuple[str, dt.date]]) -> list[dict]:
        from urllib.parse import quote_plus

        from app.services import news_impact, stock_news

        company = {n: await asyncio.to_thread(stock_news._name_of, n) for n in self.names}
        gate, bad = asyncio.Semaphore(GOOGLE_AT_ONCE), []

        async def one(name: str, week: dt.date) -> None:
            async with gate:
                if len(bad) >= self.GIVE_UP * GOOGLE_AT_ONCE:
                    bad.append(name)
                    return
                self.step(f"Headlines about {name}, week of {week:%d %b}")
                last = week + dt.timedelta(days=6)
                term = stock_news.company_query(name, company[name]).removesuffix(" when:7d")
                query = f"{term} after:{week - dt.timedelta(days=1):%Y-%m-%d} before:{last + dt.timedelta(days=1):%Y-%m-%d}"
                for wait in (*RETRY_SEC, None):
                    try:
                        res = await self.client.get(stock_news.GOOGLE_RSS.format(q=quote_plus(query)), headers={"User-Agent": stock_news.UA})
                        res.raise_for_status()
                        rows = [
                            {"symbol": name, "title": i["title"][:300], "url": i["url"], "source": i["source"], "at": i["at"]}
                            for i in stock_news.parse_google_rss(res.text)
                            if i.get("at") and week.isoformat() <= i["at"][:10] <= last.isoformat()
                        ]
                        await asyncio.to_thread(_save, "google", name, week.isoformat(), rows, last < self.today)
                        break
                    except (httpx.HTTPError, SyntaxError) as exc:  # SyntaxError: an answer that is not XML
                        if wait is None:
                            bad.append(name)
                            log.warning("no headlines for %s (%s)", name, _why(exc))
                        else:
                            await asyncio.sleep(wait)
                await asyncio.sleep(GOOGLE_GAP_SEC)
                self.done += 1

        jobs = [asyncio.create_task(one(n, w)) for n, w in todo]
        try:
            await asyncio.gather(*jobs)
        finally:
            for j in jobs:
                j.cancel()
        if bad:
            self.out.notes.append(
                f"Google News did not answer {len(bad)} of {len(todo)} requests ({', '.join(sorted(set(bad))[:8])}): "
                "headlines about those stocks are missing. Read the news again to ask for them."
            )
        out: list[dict] = []
        first, last_day = self.days[0].isoformat(), self.days[-1].isoformat()
        for name in self.names:
            rows = [r for w in self.weeks for r in (await asyncio.to_thread(_load, "google", name, w.isoformat()) or [])]
            rows = [{**r, "kind": "news"} for r in rows if first <= r["at"][:10] <= last_day]
            rows = [r for r in rows if news_impact.about_stock(r, name, company[name])]
            if any(stock_news.is_results_story(r) for r in rows):
                filed = await self._results_filed(name)
                rows = [r for r in stock_news.mark_stale(rows, filed) if not r.get("stale")]
            out += rows
        return out

    async def _results_filed(self, name: str) -> list[dt.datetime]:
        """When the company filed results with NSE lately, so a write-up put up again weeks later is left out."""
        from app.services import stock_news

        key = self.days[-1].isoformat()
        saved = await asyncio.to_thread(_load, "filed", name, key)
        if saved is None:
            self.step(f"Results filings of {name}")
            try:
                rows = await self.nse.get(self.days[-1] - dt.timedelta(days=stock_news.RESULTS_LOOKBACK_DAYS), self.days[-1], name)
            except Exception as exc:  # noqa: BLE001 - without them nothing is marked old
                self.out.notes.append(f"{name}: old results stories could not be told apart ({_why(exc)}).")
                return []
            saved = [{"at": t.isoformat()} for t in stock_news.filing_times(rows)]
            await asyncio.to_thread(_save, "filed", name, key, saved, self.days[-1] < self.today)
        return [dt.datetime.fromisoformat(r["at"]) for r in saved]


def score(items: list[dict]) -> list[dict]:
    """Each item with its direction, impact and tag by the app's word rules, oldest first, without repeats."""
    from app.services import news_impact

    out, seen = [], set()
    for it in sorted(items, key=lambda i: (i["at"], i["symbol"])):
        key = (it["symbol"], it["title"].strip().lower(), (it.get("detail") or "")[:200].lower(), it["at"][:10])
        if key in seen:
            continue
        seen.add(key)
        got = news_impact.score_text(it["title"], it.get("detail"))
        out.append({**it, "sentiment": got["sentiment"], "impact": got["impact"], "critical": got["critical"],
                    "words": got["why"], "score": got["score"], "tag": tag_of(got)})
    return out


async def read(start: dt.date, end: dt.date, symbols: list[str], google: bool = False, on_step=None, should_stop=None,
               client: httpx.AsyncClient | None = None) -> Found:
    """Every filing (and, with `google`, headline) about `symbols` from `LEAD_DAYS` before `start` to `end`, scored
    and tagged. `on_step(done, total, text)` follows it; `should_stop` ends it (`Stopped`)."""
    names = list(dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()))[:MAX_STOCKS]
    today = dt.datetime.now(IST).date()
    first, last = start - dt.timedelta(days=LEAD_DAYS), min(end, today)
    days = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)]
    own = client is None
    client = client or httpx.AsyncClient(timeout=30.0, follow_redirects=True)
    try:
        r = _Reader(client, names, days, today, on_step, should_stop)
        todo = await r.plan_google() if google else []
        items = await r.filings()
        if google:
            items += await r.headlines(todo)
        r.out.items = await asyncio.to_thread(score, items)
    finally:
        if own:
            await client.aclose()
    for it in r.out.items:
        r.out.per_day.setdefault(it["at"][:10], {"filings": 0, "yours": 0})["yours"] += 1
    return r.out


# ---- the page's read ("Show the news first") ---------------------------------------------------------------------------
class NewsReader:
    """One read at a time, followed by the page (`view`). The backtest's own start reads from what this one kept."""

    ROWS = 1500

    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.state: dict = {"status": "IDLE"}
        self._stop = False

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self, start: dt.date, end: dt.date, symbols: list[str], google: bool) -> dict:
        ask = {"start": start.isoformat(), "end": end.isoformat(), "stocks": len(symbols), "google": google}
        if self.running:
            raise RuntimeError("The news is already being read. Wait for it, or press Stop.")
        self._stop = False
        self.state = {"status": "READING", **ask, "done": 0, "total": 0, "step": "Starting"}
        self.task = asyncio.create_task(self._run(start, end, symbols, google))
        return self.view()

    async def _run(self, start, end, symbols, google) -> None:
        def step(done: int, total: int, text: str) -> None:
            self.state.update(done=done, total=total, step=text)

        try:
            found = await read(start, end, symbols, google, step, lambda: self._stop)
            tagged = [i for i in found.items if i["tag"]]
            self.state.update(status="DONE", step="", counts=found.counts(), days=found.per_day, failed=found.failed,
                              notes=found.notes, more=max(0, len(tagged) - self.ROWS), items=tagged[-self.ROWS:][::-1])
        except Stopped:
            self.state.update(status="STOPPED", step="")
        except ValueError as exc:
            self.state.update(status="ERROR", step="", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - shown on the page
            log.exception("reading past news failed")
            self.state.update(status="ERROR", step="", error=f"The news could not be read: {_why(exc)}")

    def stop(self) -> dict:
        self._stop = True
        return self.view()

    def view(self) -> dict:
        return dict(self.state)


_reader: NewsReader | None = None


def reader() -> NewsReader:
    global _reader
    if _reader is None:
        _reader = NewsReader()
    return _reader
