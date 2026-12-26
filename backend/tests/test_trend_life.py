"""Hold chance (trend_life.py): no look-ahead, sane numbers, and never a scan that breaks because of it."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

import chop_scan
import session_clock
import trend_life as t

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAYS = [dt.date(2026, 11, 23) + dt.timedelta(days=i) for i in range(5)] + [dt.date(2026, 11, 30)]


def tape(seed: int = 1, drift: float = 0.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    parts, price = [], 1000.0
    for d in DAYS:
        start = int(dt.datetime.combine(d, dt.time(9, 15), IST).timestamp())
        step = rng.normal(drift, 0.6, 375)
        c = price + np.cumsum(step)
        o = np.r_[price, c[:-1]]
        w = abs(rng.normal(0, 0.4, 375))
        parts.append(pd.DataFrame({"ts": start + np.arange(375) * 60, "open": o, "high": np.maximum(o, c) + w, "low": np.minimum(o, c) - w,
                                   "close": c, "volume": np.cumsum(rng.integers(100, 900, 375)).astype(float)}))
        price = c[-1]
    return pd.concat(parts, ignore_index=True)


def at(hh: int, mm: int) -> dt.datetime:
    return dt.datetime.combine(DAYS[-1], dt.time(hh, mm), IST)


@pytest.mark.parametrize("hh,mm", [(9, 45), (10, 30), (12, 7), (14, 30)])
def test_a_reading_is_the_same_with_or_without_the_candles_after_it(hh, mm):
    f = tape()
    cut = f[f.ts < at(hh, mm).timestamp() // 300 * 300]
    x, side, ok = t.table(t.bars_of(cut))
    y, side2, ok2 = t.table(t.bars_of(f))
    i = len(x) - 1
    assert ok[i] and ok2[i] and side[i] == side2[i]
    np.testing.assert_allclose(x[i], y[i], rtol=1e-9, atol=1e-9)


def test_the_forming_candle_is_never_read():
    f = tape()
    a = t.read(f, at(12, 5), None)
    spoiled = f.copy()
    spoiled.loc[spoiled.ts >= at(12, 5).timestamp(), ["open", "high", "low", "close"]] = 5000.0
    assert a["hold_pct"] is not None and t.read(spoiled, at(12, 9), None) == a


def test_no_chance_early_late_turned_or_without_candles():
    f = tape(drift=0.1)
    assert "early" in t.read(f, at(9, 35), None)["hold_note"]
    assert "hour" in t.read(f, at(14, 50), None)["hold_note"]
    x, side, _ = t.table(t.bars_of(f[f.ts < at(12, 0).timestamp()]))
    own, other = ("BULLISH", "BEARISH") if side[-1] > 0 else ("BEARISH", "BULLISH")
    assert 0 <= t.read(f, at(12, 0), own)["hold_pct"] <= 100
    turned = t.read(f, at(12, 0), other)
    assert turned["hold_pct"] is None and "turned" in turned["hold_note"]
    assert t.read(f.head(50), at(12, 0), None)["hold_pct"] is None
    assert t.read(pd.DataFrame(), at(12, 0), None) == {"hold_pct": None, "hold_note": None}


def test_a_volume_total_that_drops_to_zero_and_back_is_not_a_burst():
    f = tape()
    bad = f.copy()
    i = bad.index[bad.ts == at(11, 0).timestamp()][0]
    bad.loc[i : i + 2, "volume"] = 0.0
    a, b = t.bars_of(f), t.bars_of(bad)
    assert b.vol.max() <= a.vol.max() * 2 and b.cum.iloc[-1] == a.cum.iloc[-1]


def test_a_broken_or_missing_model_leaves_the_scan_working(monkeypatch, tmp_path):
    monkeypatch.setattr(t, "MODEL_FILE", tmp_path / "none.json")
    t.load.cache_clear()
    try:
        assert t.read(tape(), at(12, 0), None)["hold_pct"] is None
    finally:
        monkeypatch.undo()
        t.load.cache_clear()


def test_only_a_scan_pass_on_nse_carries_it():
    f = tape()
    cut = f[f.ts < at(12, 0).timestamp()].reset_index(drop=True)
    row = chop_scan.analyze(cut, 9, 21, 5, at(12, 0), wide=cut).as_dict()
    assert row["hold_pct"] is not None or "turned" in row["hold_note"]
    assert chop_scan.analyze(cut, 9, 21, 5, at(12, 0)).hold_pct is None
    with session_clock.use(session_clock.US):
        assert t.read(cut, at(12, 0), None)["hold_pct"] is None


def test_the_saved_model_was_judged_on_unseen_days_and_its_chances_are_true():
    r = t.load()["report"]
    assert r["unseen_days"] >= 40 and r["auc"] > 0.75
    assert all(abs(b["said"] - b["held"]) < 5 for b in r["bands"])


def test_fit_learns_a_simple_rule():
    rng = np.random.default_rng(0)
    x = rng.normal(size=(6000, len(t.FEATURES)))
    y = (rng.random(6000) < 1 / (1 + np.exp(-2 * x[:, 3]))).astype(float)
    p = t.chance(x[4000:], t.fit(x[:4000], y[:4000], ridge=30))
    assert t.auc(y[4000:], p) > 0.75 and np.isfinite(p).all()
