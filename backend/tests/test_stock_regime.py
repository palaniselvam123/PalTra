"""stock_regime: the Stocks bar's choppy / trending read of an armed stock (display only)."""
import datetime as dt
import math

import pandas as pd

import stock_regime
from groww_client import IST


def _tape(day: dt.date, closes: list[float], start=(9, 15)) -> pd.DataFrame:
    t0 = dt.datetime(day.year, day.month, day.day, *start, tzinfo=IST)
    rows = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i else c
        rows.append({"ts": int((t0 + dt.timedelta(minutes=i)).timestamp()), "open": prev, "high": max(prev, c) + 0.05,
                     "low": min(prev, c) - 0.05, "close": c, "volume": 1000 * (i + 1)})
    return pd.DataFrame(rows)


DAY = dt.date(2026, 11, 4)
PREV = dt.date(2026, 11, 3)


def _frame(today: list[float]) -> pd.DataFrame:
    warm = _tape(PREV, [100 + 0.3 * math.sin(i / 3) for i in range(120)])
    return pd.concat([warm, _tape(DAY, today)], ignore_index=True)


def test_a_steady_climb_reads_as_an_up_phase():
    closes = [100 + 0.4 * math.sin(i / 2) for i in range(60)] + [100 + 0.15 * i for i in range(1, 91)]
    frame = _frame(closes)
    now = dt.datetime(2026, 11, 4, 11, 46, tzinfo=IST)
    r = stock_regime.read(frame, 9, 21, 1, now)
    assert r is not None and r["phase"] == "BULL"
    assert r["phase_since"] is not None and r["phase_move_pct"] > 0
    assert r["minutes"] == 1


def test_back_and_forth_reads_as_choppy_with_crosses():
    closes = [100 + 1.2 * math.sin(i / 4) for i in range(150)]
    now = dt.datetime(2026, 11, 4, 11, 46, tzinfo=IST)
    r = stock_regime.read(_frame(closes), 9, 21, 1, now)
    assert r is not None and r["crosses"] >= 4
    assert r["score"] == "CHOPPY"


def test_short_tape_gives_nothing_and_cache_reuses_within_the_candle():
    now = dt.datetime(2026, 11, 4, 9, 20, tzinfo=IST)
    assert stock_regime.read(_tape(DAY, [100, 101, 102]), 9, 21, 1, now) is None
    frame = _frame([100 + 0.1 * i for i in range(90)])
    later = dt.datetime(2026, 11, 4, 10, 46, 10, tzinfo=IST)
    a = stock_regime.cached(1, "X", frame, 9, 21, 5, later)
    b = stock_regime.cached(1, "X", frame, 9, 21, 5, later + dt.timedelta(seconds=20))
    assert a is b


def test_the_sma_gap_read_says_trending_then_fading():
    # A steady climb: SMA fast above slow with the gap at its widest, so it is still trending.
    climb = [100 + 0.4 * math.sin(i / 2) for i in range(60)] + [100 + 0.15 * i for i in range(1, 91)]
    now = dt.datetime(2026, 11, 4, 11, 46, tzinfo=IST)
    r = stock_regime.read(_frame(climb), 9, 21, 1, now)
    assert r["sma_side"] == "BULLISH" and r["gap_pct"] > 0
    assert r["gap_peak_pct"] >= r["gap_pct"] and r["fading"] is False
    assert r["run_candles"] > 0 and r["run_since_ts"] < int(now.timestamp())
    assert r["run_carried"] is False  # the climb began today
    # The same climb, then a slow drift: the SMAs stay bullish but the gap shrinks under half its widest.
    drift = climb + [climb[-1] + 0.01 * i for i in range(1, 41)]
    later = now + dt.timedelta(minutes=40)
    f = stock_regime.read(_frame(drift), 9, 21, 1, later)
    assert f["sma_side"] == "BULLISH" and f["fading"] is True
    assert abs(f["gap_pct"]) < 0.5 * f["gap_peak_pct"]
    assert f["run_since_ts"] == r["run_since_ts"]


def test_a_trend_from_yesterday_counts_from_the_open_like_the_card():
    # The SMAs turned up yesterday and stay up today: the run, its widest gap and the fading read are today's.
    warm = _tape(PREV, [100 + 0.1 * i for i in range(120)])
    today = _tape(DAY, [112 + 0.1 * i for i in range(60)])
    frame = pd.concat([warm, today], ignore_index=True)
    now = dt.datetime(2026, 11, 4, 10, 16, tzinfo=IST)
    r = stock_regime.read(frame, 9, 21, 1, now)
    open_ts = int(dt.datetime(2026, 11, 4, 9, 15, tzinfo=IST).timestamp())
    assert r["sma_side"] == "BULLISH" and r["run_carried"] is True
    assert r["run_since_ts"] == open_ts and r["run_candles"] <= 61
