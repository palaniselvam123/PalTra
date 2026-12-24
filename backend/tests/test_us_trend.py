"""US stocks on the Trend quality scan: the New York session clock, Alpaca bars as a tape, and the US scanner."""
from __future__ import annotations

import asyncio
import datetime as dt

import numpy as np
import pandas as pd
import pytest

import candles
import chop_scan
import cross_scan
import indicators
import session_clock
import us_tape

ET = session_clock.US.tz


def _us_days(days: list[dt.date], drift: float = 0.0004, seed: int = 3) -> pd.DataFrame:
    """Regular-session 1-minute bars (Groww shape: running volume per day) for each New York day."""
    rng = np.random.default_rng(seed)
    rows = []
    price = 100.0
    for day in days:
        start = int(dt.datetime.combine(day, dt.time(9, 30), tzinfo=ET).timestamp())
        total = 0.0
        for i in range(390):
            o = price
            price = price * (1 + drift + rng.normal(0, 0.0004))
            total += 1000 + i
            rows.append({"ts": start + i * 60, "open": o, "high": max(o, price) * 1.0002, "low": min(o, price) * 0.9998,
                         "close": price, "volume": total})
    return pd.DataFrame(rows)


def test_nse_clock_is_the_old_arithmetic():
    ts = np.arange(1_700_000_000, 1_700_000_000 + 86_400 * 9, 977, dtype="int64")
    assert session_clock.current() is session_clock.NSE
    assert (session_clock.day_of(ts) == (ts + 19_800) // 86_400).all()
    assert session_clock.day_start(20_000) == 20_000 * 86_400 - 19_800
    series = pd.Series(ts)
    assert (session_clock.day_of(series) == (series + 19_800) // 86_400).all()


def test_us_day_holds_the_whole_session_across_ist_midnight_and_daylight_saving():
    with session_clock.use(session_clock.US):
        for day in (dt.date(2026, 7, 15), dt.date(2026, 12, 15)):  # summer and winter time
            first = int(dt.datetime.combine(day, dt.time(9, 30), tzinfo=ET).timestamp())
            last = int(dt.datetime.combine(day, dt.time(15, 59), tzinfo=ET).timestamp())
            assert session_clock.day_of(first) == session_clock.day_of(last)
            d = session_clock.day_of(first)
            assert session_clock.day_start(d) == int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=ET).timestamp())
            arr = session_clock.day_of(np.array([first, last], dtype="int64"))
            assert arr[0] == arr[1] == d
    assert session_clock.current() is session_clock.NSE


def test_us_candles_start_at_the_new_york_open():
    tape = _us_days([dt.date(2026, 12, 14)])
    with session_clock.use(session_clock.US):
        for minutes in (5, 10, 30, 60):
            bars = candles.resample(tape, minutes)
            first = dt.datetime.fromtimestamp(int(bars["ts"].iloc[0]), ET)
            assert first.time() == dt.time(9, 30)
            assert dt.datetime.fromtimestamp(int(bars["ts"].iloc[1]), ET).time() == (
                dt.datetime.combine(dt.date.today(), dt.time(9, 30)) + dt.timedelta(minutes=minutes)).time()
        vol = indicators.derive_minute_volume(tape)
        # One session: only its first minute has no volume (the running total starts there).
        assert vol.isna().sum() == 1


def test_session_frame_drops_extended_hours_and_runs_the_volume():
    day = dt.date(2026, 12, 14)

    def at(h, m):
        return int(dt.datetime.combine(day, dt.time(h, m), tzinfo=ET).timestamp())

    rows = [
        {"ts": at(8, 0), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 50},
        {"ts": at(9, 30), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 10},
        {"ts": at(9, 31), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 5},
        {"ts": at(16, 5), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 99},
    ]
    frame = us_tape.to_session_frame(rows)
    assert frame["ts"].tolist() == [at(9, 30), at(9, 31)]
    assert frame["volume"].tolist() == [10.0, 15.0]


def test_universe_lists_and_typed_tickers():
    names = us_tape.universe(["funds", "desk"], ["aapl", "bad ticker", "AAPL"], ["TSLA"])
    assert names[:2] == ["TSLA", "SPY"] and "AAPL" in names and "BAD TICKER" not in names
    assert len(set(us_tape.SP100)) == len(us_tape.SP100)


def test_us_trend_read_of_a_rising_stock():
    days = [dt.date(2026, 12, d) for d in (14, 15, 16, 17, 18)]
    tape = _us_days(days)
    now = dt.datetime.combine(days[-1], dt.time(15, 0), tzinfo=ET)
    with session_clock.use(session_clock.US):
        frame, wide = chop_scan.scan_frames(tape, 5, 21, now)
        row = chop_scan.analyze(frame, 9, 21, 5, now, symbol="TEST", wide=wide)
    assert row is not None
    d = row.as_dict()
    assert d["symbol"] == "TEST" and d["day_move_pct"] > 0
    assert d["side_by_minutes"].get(5, d["side_by_minutes"].get("5")) == "BULLISH", d["side_by_minutes"]
    # The trend age counts today's run only: it starts at today's New York open or later.
    since = d["run_since_ts_by_minutes"].get("5") or d["run_since_ts_by_minutes"].get(5)
    assert dt.datetime.fromtimestamp(since, ET).date() == days[-1]


def test_us_scanner_pass(monkeypatch):
    import main

    days = [dt.date(2026, 12, d) for d in (14, 15, 16, 17, 18)]
    tapes = {"UP": _us_days(days, 0.0004), "DOWN": _us_days(days, -0.0004, seed=5), "SPY": _us_days(days, 0.0001, 9)}

    async def fake_tape(symbol, first, last):
        return tapes[symbol]

    monkeypatch.setattr(us_tape.reader, "tape", fake_tape)
    scanner = chop_scan.ChopScanner(session=session_clock.US, index_symbol="SPY")
    now = dt.datetime.combine(days[-1], dt.time(15, 0), tzinfo=ET)

    async def run():
        job = main._us_chop_job(9, 21, 5, 60, "NORMAL", 0, 0)

        async def index(symbol, start, end):
            return tapes[symbol]

        scanner.start(["UP", "DOWN"], index, minutes=5, job=job, now=now, force=True)
        while scanner.status.running:
            await asyncio.sleep(0.01)
        return scanner.snapshot()

    snap = asyncio.run(run())
    assert snap["market"] == "US" and snap["error"] is None, snap
    assert len(snap["rows"]) == 2, snap
    rows = {r["symbol"]: r for r in snap["rows"]}
    assert rows["UP"]["day_move_pct"] > 0 > rows["DOWN"]["day_move_pct"]
    assert rows["UP"]["index_move_pct"] is not None  # SPY read as the market
    assert rows["UP"]["alerted_at"] is None
    # The NSE clock is untouched outside the pass.
    assert session_clock.current() is session_clock.NSE


def test_us_scan_without_a_key_says_so(monkeypatch):
    from fastapi.testclient import TestClient

    import main

    async def no_keys():
        return None

    monkeypatch.setattr(us_tape.reader, "_keys_fn", no_keys)
    monkeypatch.setattr(main, "_scans_paused", False)
    with TestClient(main.app) as client:
        r = client.post("/api/chop-scan/us/start", json={"lists": ["funds"]})
        assert r.status_code == 409 and "Alpaca" in r.json()["detail"]
        r = client.post("/api/chop-scan/us/start", json={"lists": []})
        assert r.status_code == 400
        got = client.get("/api/chop-scan/us").json()
        assert got["market"] == "US" and got["lists"]["sp100"] == len(us_tape.SP100)


def test_us_tape_cache_lives_apart(tmp_path, monkeypatch):
    import strategy_lab

    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    day = dt.date(2026, 12, 14)
    nse = strategy_lab._cache_file("AAPL", day)
    with session_clock.use(session_clock.US):
        us = strategy_lab._cache_file("AAPL", day)
    assert nse != us and us.parent.name == "US-AAPL"

    calls = []

    async def fetch(symbol, start, end):
        calls.append((start, end))
        return _us_days([day])

    async def run():
        with session_clock.use(session_clock.US):
            return await strategy_lab.load_tape("AAPL", day, day, fetch, today=dt.date(2026, 12, 20))

    tape = asyncio.run(run())
    assert len(tape) == 390 and calls and calls[0][0].tzinfo == ET
    again = asyncio.run(run())
    assert len(again) == 390 and len(calls) == 1  # read from the cache
