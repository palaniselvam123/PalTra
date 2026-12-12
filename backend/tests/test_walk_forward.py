"""Walk-forward and overfitting statistics on Strategy lab base trades (walk_forward.py). Arithmetic only."""
from __future__ import annotations

import datetime as dt
import random

import numpy as np
import pytest

import strategy_lab as lab
import walk_forward as wf
from groww_client import IST

CHECKS = ["vwap", "volume", "density", "rsi", "bb", "sma_gap", "candle_dir", "ema", "macd", "cvd", "supertrend", "level", "adx"]


def _days(n: int) -> list[dt.date]:
    out, d = [], dt.date(2026, 9, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def _trades(n_days: int, seed: int, edge: bool, per_day: int = 12) -> list[dict]:
    """One trade per stock per day, held to the square-off. With `edge`, trades the VWAP check passes really do win
    and the others lose, on every day; without it every outcome is a coin toss whatever the checks say."""
    rng = random.Random(seed)
    known = [c for c in CHECKS if c in lab.ENTRY_CHECKS]
    out = []
    for day in _days(n_days):
        at = lambda hh, mm: int(dt.datetime.combine(day, dt.time(hh, mm), tzinfo=IST).timestamp())  # noqa: E731
        for k in range(per_day):
            checks = {name: False for name in lab.ENTRY_CHECKS}
            for name in known:
                checks[name] = rng.random() < 0.5
            move = rng.gauss(0.0, 1.0)
            if edge:
                move = abs(move) + 0.4 if checks["vwap"] else -abs(move) - 0.2
            out.append({
                "symbol": f"S{k}", "day": day.isoformat(), "side": "LONG", "cross_ts": at(9, 55), "entry_ts": at(10, 0),
                "entry_price": 500.0, "atr": 2.0, "qty": 100, "checks": checks,
                "exits": {name: None for name in lab.EXIT_RULES},
                "stops": {name: None for name in lab.STOPS if name != "NONE"},
                "targets": {name: None for name in lab.TARGETS},
                "square": [at(15, 15), round(500.0 + move, 2)], "best": max(move, 0.0), "worst": min(move, 0.0),
            })
    return out


CHOICE = {"entries": [], "exits": [], "stop": "NONE", "targets": []}


def test_the_folds_never_let_a_pick_see_its_own_test_days():
    for n in (6, 9, 20, 31):
        folds = wf.folds_for(n)
        assert folds and folds[0][0] >= wf.MIN_TRAIN_DAYS
        covered = []
        for train_end, start, end in folds:
            assert train_end == start < end <= n
            covered += list(range(start, end))
        assert covered == list(range(folds[0][1], n))  # every later day is tested once, in order
    assert wf.folds_for(5) == []


def test_a_real_edge_is_found_again_on_days_the_pick_never_saw():
    out = wf.analyze(_trades(24, 1, edge=True), CHOICE)
    walk = out["walk"]
    assert out["verdict"] in (wf.REAL, wf.LIKELY), out["answer"]
    assert walk["picked"] > walk["now"] and walk["beats_now"] == len(walk["folds"])
    assert walk["stable"][0]["label"] == lab.rule_label("entry", "vwap") and walk["stable"][0]["folds"] == len(walk["folds"])
    assert out["overfit"]["pbo"] <= 0.2
    assert out["luck"]["p"] <= 0.05
    assert out["robust"] is not None and "vwap" in out["robust"]["choice"]["entries"]
    assert out["steady"]["sharpe_day"] > 1 and out["steady"]["green_days"] == 24


def test_noise_is_not_called_real_whatever_the_best_found_shows():
    verdicts = []
    for seed in range(8):
        out = wf.analyze(_trades(24, 100 + seed, edge=False), CHOICE)
        # The search always finds something that looks good on the days it was picked from ...
        assert out["best"]["net"] >= out["now_net"]
        verdicts.append(out["verdict"])
    # ... and the honest test almost never calls it real (one likely in eight is chance; real never).
    assert wf.REAL not in verdicts
    assert sum(v == wf.LIKELY for v in verdicts) <= 1, verdicts
    assert sum(v in (wf.LUCK, wf.UNCLEAR) for v in verdicts) >= 7


def test_the_hindsight_figure_flatters_noise_and_the_walk_forward_one_does_not():
    gaps = []
    for seed in range(6):
        out = wf.analyze(_trades(24, 200 + seed, edge=False), CHOICE)
        walk = out["walk"]
        if walk["hindsight"] is not None:
            gaps.append(walk["hindsight"] - walk["picked"])
    assert gaps and np.mean(gaps) > 0


def test_overfitting_chance_on_made_up_matrices():
    noises = [np.random.default_rng(seed).normal(0, 1, size=(24, 30)) for seed in range(30)]
    noise = noises[3]
    # The best of noise is a coin toss on the unseen half (one small matrix alone swings widely around it).
    assert 0.35 <= np.mean([wf.pbo(m)["pbo"] for m in noises]) <= 0.6
    real = noise.copy()
    real[:, 4] += 3.0  # one set is truly better every day
    assert wf.pbo(real)["pbo"] <= 0.05
    assert wf.pbo(noise[:3]) is None and wf.pbo(noise[:, :2]) is None
    assert wf.reality_check(real)["p"] <= 0.01
    assert np.mean([wf.reality_check(m)["p"] <= 0.05 for m in noises]) <= 0.2


def test_same_sets_are_counted_once_and_too_few_days_say_so():
    trades = _trades(24, 5, edge=True)
    days = wf.trading_days(trades)
    cands = [("a", CHOICE), ("same as a", dict(CHOICE)), ("b", {**CHOICE, "entries": ["vwap"]})]
    m, kept = wf.matrix(trades, cands, None, days)
    assert m.shape == (24, 2) and kept == [0, 2]
    few = wf.analyze(_trades(4, 5, edge=True), CHOICE)
    assert few["verdict"] == wf.FEW and few["overfit"] is None and few["walk"]["folds"] == []
    assert wf.analyze([], CHOICE)["verdict"] == wf.FEW


def test_the_search_here_is_the_labs_own_search():
    trades = _trades(20, 9, edge=True)
    best, steps = wf.climb(trades, CHOICE, None)
    rec = lab.recommend(trades, CHOICE, None)
    assert wf._key(best) == wf._key(rec["best"]["choice"])
    assert [s["name"] for s in steps] == [s["name"] for s in rec["best"]["steps"]]
