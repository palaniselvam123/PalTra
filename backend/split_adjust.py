"""Splits and bonuses in a backtest's candles: today's price or the price then (practice money, no order path).

Owner's case (Dec 2026): BOSCHLTD split 1 into 5 and gave a 3:1 bonus on 23 Dec, so one share became 20 and the price
went from about 56,500 to 2,815 overnight. A backtest across that day read a 95% crash.

* **The list**: NSE's corporate actions (`parse`: face value splits, consolidations and equity bonuses with their ex
  date), kept in `splits.json` next to the SMA DB (`SPLITS_FILE`), asked again once a day or when an earlier day is needed.
  `SPLIT_LIST=off` (tests) never asks NSE.
* **What scale is a saved day on?** Groww adjusts its history from the ex date on, so the day cache is a mix: a day
  downloaded before the split holds the price then, one downloaded after it today's price (TECHM: up to 14 Oct adjusted,
  15 Oct to 27 Nov not). `scales` walks back from the ex date and gives each day the scale that joins it to the next
  day's price. Nothing in the cache is changed.
* **`price_basis` on a run**: `CURRENT` (default) = every day in today's shares (price ÷ factor, volume × factor);
  `OLD` = each day at the price it really traded at, with the earlier candles its averages read put on that day's scale,
  so neither shows a crash. A run saved before this has none and plays the candles as saved.

Not covered: demergers, rights and dividends (their price change is not a plain ratio).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import re
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
CURRENT, OLD = "CURRENT", "OLD"
BASES = (CURRENT, OLD)
NSE_URL = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}"
NSE_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-actions"
TIMEOUT_SEC = 15.0
#: Calendar days read from the ex date on, so the day before it has a price after it to be compared with.
ANCHOR_DAYS = 6
_SERIES = {"EQ", "BE", "BZ", "SM", "ST"}
_SPLIT = re.compile(r"from\s+r[se]\.?\s*([\d.]+).*?to\s+r[se]\.?\s*([\d.]+)", re.I)
_BONUS = re.compile(r"bonus\D{0,12}?(\d+)\s*:\s*(\d+)", re.I)
_NOT_SHARES = re.compile(r"ncrps|debenture|preference|\bncd", re.I)


def clean(basis) -> str:
    value = str(basis or "").upper()
    return value if value in BASES else CURRENT


def factor_of(subject: str) -> float | None:
    """How many shares one old share became, from NSE's own words; None when it is neither a split nor a bonus."""
    text = subject or ""
    out = 1.0
    if re.search(r"split|sub-?\s?division|consolidation", text, re.I):
        hit = _SPLIT.search(text)
        if hit and float(hit[1]) > 0 and float(hit[2]) > 0:
            out *= float(hit[1]) / float(hit[2])
    if not _NOT_SHARES.search(text):
        hit = _BONUS.search(text)
        if hit and int(hit[2]) > 0:
            out *= 1 + int(hit[1]) / int(hit[2])
    return out if abs(out - 1) > 1e-9 else None


def parse(data) -> list[dict]:
    rows = data.get("data") if isinstance(data, dict) else data
    out, seen = [], set()
    for row in rows or []:
        if not isinstance(row, dict) or str(row.get("series") or "").upper() not in _SERIES:
            continue
        text = " ".join(str(row.get("subject") or "").split())
        factor = factor_of(text)
        try:
            ex = dt.datetime.strptime(str(row.get("exDate")), "%d-%b-%Y").date().isoformat()
        except ValueError:
            continue
        key = (row.get("symbol"), ex, text)
        if factor is None or key in seen:
            continue
        seen.add(key)
        out.append({"symbol": str(row["symbol"]).upper(), "ex": ex, "factor": round(factor, 6), "text": text})
    return out


def path() -> Path:
    explicit = os.environ.get("SPLITS_FILE", "").strip()
    if explicit:
        return Path(explicit)
    import strategy_lab

    return strategy_lab._data_dir() / "splits.json"


def _saved() -> dict:
    try:
        data = json.loads(path().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


async def _ask_nse(first: dt.date, last: dt.date) -> list[dict]:
    head = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/126.0 Safari/537.36", "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    async with httpx.AsyncClient(timeout=TIMEOUT_SEC, follow_redirects=True) as client:
        await client.get("https://www.nseindia.com/", headers=head)
        res = await client.get(NSE_URL.format(a=first, b=last), headers={**head, "Referer": NSE_PAGE})
        res.raise_for_status()
        data = res.json()
    if not isinstance(data, (list, dict)):
        raise ValueError("NSE sent no list")
    return parse(data)


async def actions(first: dt.date, today: dt.date | None = None) -> tuple[list[dict], str | None]:
    """Every split and bonus with an ex date after `first` up to today, and a note when NSE could not be asked."""
    today = today or dt.datetime.now(IST).date()
    saved, note = _saved(), None
    rows = saved.get("rows") or []
    if os.environ.get("SPLIT_LIST", "").strip().lower() != "off" and (
        saved.get("asked") != today.isoformat() or str(saved.get("first") or "9") > first.isoformat()
    ):
        start = min(first, dt.date.fromisoformat(saved["first"])) if saved.get("first") else first
        try:
            rows = await _ask_nse(start, today)
            file = path()
            file.parent.mkdir(parents=True, exist_ok=True)
            tmp = file.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"asked": today.isoformat(), "first": start.isoformat(), "rows": rows}))
            tmp.replace(file)
        except Exception as exc:  # noqa: BLE001 - a backtest never fails for want of the list
            log.warning("split list: %s", exc)
            note = "NSE's list of splits and bonuses could not be read, so a recent one may be missing."
    return [r for r in rows if first.isoformat() < r["ex"] <= today.isoformat()], note


def by_symbol(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in sorted(rows, key=lambda r: r["ex"]):
        out.setdefault(r["symbol"], []).append({k: r[k] for k in ("ex", "factor", "text")})
    return out


def factor_on(acts: list[dict] | None, day: dt.date) -> float:
    """Today's shares for one share of `day` (20 for BOSCHLTD before 23 Dec 2026, 1 from then on)."""
    return math.prod(float(a["factor"]) for a in acts or [] if a["ex"] > day.isoformat())


def _days(frame: pd.DataFrame) -> np.ndarray:
    return (frame["ts"].to_numpy(dtype="int64") + 19_800) // 86_400


_EPOCH = dt.date(1970, 1, 1)


def scales(frame: pd.DataFrame, acts: list[dict]) -> dict[int, float] | None:
    """Each saved day's own scale (what its prices are divided by to be today's). None = no day on or after the last
    ex date to compare with, so it cannot be told."""
    day = _days(frame)
    starts = np.flatnonzero(np.r_[True, day[1:] != day[:-1]])
    ends = np.r_[starts[1:], len(day)] - 1
    opens, closes = frame["open"].to_numpy(dtype=float), frame["close"].to_numpy(dtype=float)
    last_ex = max(a["ex"] for a in acts)
    out: dict[int, float] = {}
    ahead = None  # the next day's open in today's price
    for s, e in zip(starts[::-1], ends[::-1]):
        date = _EPOCH + dt.timedelta(days=int(day[s]))
        if date.isoformat() >= last_ex:
            scale = 1.0
        elif ahead is None:
            return None
        else:
            # Downloaded on some later day: Groww had adjusted for the ex dates up to then, not for those after it.
            left = [a for a in acts if a["ex"] > date.isoformat()]
            choices = {math.prod(float(a["factor"]) for a in left if a["ex"] > cut)
                       for cut in [date.isoformat(), *(a["ex"] for a in left)]}
            scale = min(choices, key=lambda c: abs(math.log(closes[e] / c / ahead)))
        out[int(day[s])] = scale
        if opens[s] > 0:
            ahead = opens[s] / scale
    return out


def _times(frame: pd.DataFrame, factor) -> pd.DataFrame:
    """Prices × factor, volume ÷ factor (a number, or one per row)."""
    out = frame.copy()
    for col in ("open", "high", "low", "close"):
        out[col] = out[col].astype(float) * factor
    out["volume"] = out["volume"].astype(float) / factor
    return out


def to_current(frame: pd.DataFrame, acts: list[dict]) -> pd.DataFrame | None:
    """The saved candles in today's price, unrounded; None when a day's scale cannot be told."""
    if frame is None or frame.empty or not acts:
        return frame
    found = scales(frame, acts)
    if found is None:
        return None
    return _times(frame, 1 / np.array([found[int(d)] for d in _days(frame)]))


def priced(current: pd.DataFrame, acts: list[dict] | None, basis: str, day: dt.date) -> pd.DataFrame:
    """Today's-price candles as a backtest of `day` plays them: the whole tape on one scale, to the paisa."""
    if current is None or current.empty or not acts:
        return current
    out = _times(current, factor_on(acts, day) if basis == OLD else 1.0)
    for col in ("open", "high", "low", "close"):
        out[col] = out[col].round(2)
    out["volume"] = out["volume"].round()
    return out


def _until(acts: list[dict], last: dt.date, today: dt.date) -> dt.date:
    return max(last, min(today, dt.date.fromisoformat(acts[-1]["ex"]) + dt.timedelta(days=ANCHOR_DAYS)))


async def load_current(symbol: str, first: dt.date, last: dt.date, acts: list[dict], fetch) -> pd.DataFrame | None:
    """The stock's candles for [first, last] in today's price, read on to the ex date so each day's scale is known."""
    import strategy_lab

    end = _until(acts, last, dt.datetime.now(IST).date())
    tape = to_current(await strategy_lab.load_tape(symbol, first, end, fetch), acts)
    return None if tape is None else _cut(tape, last)


def _cut(frame: pd.DataFrame, last: dt.date) -> pd.DataFrame:
    return frame if frame.empty else frame[_days(frame) <= (last - _EPOCH).days].reset_index(drop=True)


def of_run(settings, symbol: str) -> tuple[str, list[dict]] | None:
    """(basis, this stock's splits) of a saved run's settings (a dict or a namespace); None = the candles as saved."""
    get = settings.get if isinstance(settings, dict) else lambda k: getattr(settings, k, None)
    acts = get("splits")
    acts = acts.get(symbol) if isinstance(acts, dict) else None
    return (clean(get("price_basis")), acts) if get("price_basis") and acts else None


async def for_chart(settings, symbol: str, frame: pd.DataFrame, start: dt.date, end: dt.date, fetch) -> pd.DataFrame:
    """A run's candles on the prices it played, for its chart. `frame` (as Groww sent it) when it had no split."""
    mine = of_run(settings, symbol)
    if mine is None or frame.empty:
        return frame
    basis, acts = mine
    first = _EPOCH + dt.timedelta(days=int(_days(frame)[0]))
    current = await load_current(symbol, first, end, acts, fetch)
    if current is None or current.empty:
        return frame
    current = current[current["ts"] <= int(frame["ts"].iloc[-1])].reset_index(drop=True)
    if basis == CURRENT or factor_on(acts, start) == factor_on(acts, end):
        return priced(current, acts, basis, end)
    # The days shown lie on both sides of the split: each at its own price then.
    factor = np.array([factor_on(acts, _EPOCH + dt.timedelta(days=int(d))) for d in _days(current)])
    return priced(_times(current, factor), acts, CURRENT, end)


def cached_for_run(settings, symbol: str, first: dt.date, last: dt.date, load) -> dict | None:
    """Without downloading: {"acts", "basis", "tape"} (today's price) from the day cache, or None when the run's
    candles for this stock are the ones saved. `load(symbol, first, last)` reads the cache."""
    mine = of_run(settings, symbol)
    if mine is None:
        return None
    tape = to_current(load(symbol, first, _until(mine[1], last, dt.datetime.now(IST).date())), mine[1])
    return None if tape is None else {"basis": mine[0], "acts": mine[1], "tape": _cut(tape, last)}


def for_page(settings: dict, symbols: list[str]) -> dict | None:
    """What a run's detail says about it: the basis and the splits of its stocks; None when nothing was changed."""
    if not settings.get("price_basis"):
        return None
    splits = settings.get("splits") if isinstance(settings.get("splits"), dict) else {}
    rows = [{"symbol": s, **a} for s in symbols for a in splits.get(s) or []]
    note = settings.get("splits_note")
    return {"basis": clean(settings["price_basis"]), "splits": rows, "note": note} if rows or note else None
