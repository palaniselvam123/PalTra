"""Walk-forward arithmetic and the overfitting statistics (wf_stats.py)."""
from __future__ import annotations

import numpy as np
import pytest

import wf_stats as ws


def test_folds_roll_forward_and_never_test_a_day_they_tuned_on():
    got = ws.folds(20, 8, 4)
    assert [(list(a)[0], list(a)[-1], list(b)[0], list(b)[-1]) for a, b in got] == [(0, 7, 8, 11), (4, 11, 12, 15), (8, 15, 16, 19)]
    for tune, test in got:
        assert max(tune) < min(test)
    anchored = ws.folds(20, 8, 4, "ANCHORED")
    assert [a.start for a, _ in anchored] == [0, 0, 0] and [a.stop for a, _ in anchored] == [8, 12, 16]
    # a short last window is still tested; nothing to test = no fold
    assert [len(b) for _, b in ws.folds(11, 8, 4)] == [3]
    assert ws.folds(8, 8, 4) == []


def test_walk_forward_trades_each_window_with_what_the_window_before_chose():
    # candidate 1 is best on days 0-3, candidate 2 on days 4-7; the base (0) never
    pnl = np.array([
        [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        [9, 8, 9, 8, 1, 2, 1, 2, -5, -6, -5, -6],
        [1, 2, 1, 2, 9, 8, 9, 8, 7, 6, 7, 6],
    ], dtype=float)
    out = ws.walk_forward(pnl, 4, 4, "NET")
    assert [f["pick"] for f in out["folds"]] == [1, 2]
    assert out["oos"][:4] == [None] * 4
    assert out["oos"][4:8] == [1, 2, 1, 2]  # candidate 1's own days 4-7, not its tuned days
    assert out["oos"][8:] == [7, 6, 7, 6]
    assert out["total"] == 32 and out["tested_days"] == 8 and out["base_total"] == 0
    assert out["folds"][0]["test_rank"] == 2 and out["folds"][1]["test_rank"] == 1
    assert out["next"] == 2 and out["next_from"] == [8, 11]
    assert out["efficiency"] == pytest.approx(4.0 / 8.5, abs=0.01)


def test_a_tie_keeps_the_settings_as_they_are():
    assert ws.best_of(np.zeros((4, 6)), "SHARPE") == 0
    assert ws.best_of(np.ones((4, 6)), "NET") == 0


def test_drawdown_and_sharpe():
    assert ws.max_drawdown(np.array([5, -3, -4, 10, -1])) == 7
    assert ws.max_drawdown(np.array([-2, -3])) == 5  # counted from the start
    assert ws.max_drawdown(np.array([])) == 0
    assert ws.sharpe(np.array([1.0, 1.0, 1.0])) == 0  # no spread
    assert ws.sharpe(np.array([1.0, 3.0])) == pytest.approx(2 / np.std([1.0, 3.0], ddof=1))


def test_pbo_is_high_for_noise_and_low_for_a_real_edge():
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 100, size=(30, 60))
    luck = ws.pbo(noise)
    assert luck["splits"] == 924 and luck["blocks"] == 12
    # choosing among noise is a coin toss on average (one sample swings widely)
    many = [ws.pbo(np.random.default_rng(seed).normal(0, 100, size=(20, 48)))["pbo"] for seed in range(20)]
    assert 0.4 <= float(np.mean(many)) <= 0.65
    real = noise.copy()
    real[7] += 60  # one candidate with a real edge every day
    edge = ws.pbo(real)
    assert edge["pbo"] < 0.1 and edge["profit_after_pct"] > 90
    assert ws.pbo(noise[:1]) is None and ws.pbo(noise[:, :6]) is None


def test_deflated_sharpe_discounts_the_best_of_many_tries():
    rng = np.random.default_rng(2)
    noise = rng.normal(0, 100, size=(50, 60))
    out = ws.deflated_sharpe(noise)
    assert out["tries"] == 50 and out["sharpe"] > 0.1  # the best of 50 looks good …
    assert out["luck_sharpe"] > 0.1 and out["dsr"] < 0.9  # … and so would luck
    real = noise.copy()
    real[3] += 80
    assert ws.deflated_sharpe(real)["dsr"] > 0.95
    # more tries of the same spread = a higher bar
    spread = rng.normal(0, 0.15, size=10)
    assert ws.expected_best_sharpe(np.tile(spread, 10)) > ws.expected_best_sharpe(spread)


def test_probabilistic_sharpe_grows_with_the_days():
    rng = np.random.default_rng(3)
    short, long_ = rng.normal(10, 100, 20), rng.normal(10, 100, 2000)
    assert ws.probabilistic_sharpe(long_) > 0.99
    assert 0.2 < ws.probabilistic_sharpe(short) < 0.99
    assert ws.probabilistic_sharpe(np.array([1.0, 2.0])) is None


def test_bootstrap_is_repeatable_and_reads_the_unseen_days():
    rng = np.random.default_rng(4)
    days = rng.normal(500, 2000, 30)
    one, two = ws.bootstrap(days), ws.bootstrap(days)
    assert one == two and one["paths"] == ws.BOOT_PATHS and one["horizon"] == ws.MONTH_DAYS
    assert one["total_p5"] < one["total_p50"] < one["total_p95"]
    assert 0 <= one["drawdown_p50"] <= one["drawdown_p95"]
    assert ws.bootstrap(np.full(30, 100.0))["profit_pct"] == 100 and ws.bootstrap(np.full(30, -100.0))["profit_pct"] == 0
    assert ws.bootstrap(days[:4]) is None


def test_the_verdict_calls_noise_luck_and_a_real_edge_likely():
    rng = np.random.default_rng(5)
    noise = rng.normal(0, 1000, size=(25, 60))
    out = ws.analyze(noise, 20, 5)
    assert out["verdict"] in ("LUCK", "UNSURE") and out["why"]
    real = noise.copy()
    real[9] += 2500
    good = ws.analyze(real, 20, 5)
    assert good["verdict"] == "LIKELY" and good["walk"]["next"] == 9
    assert good["candidates"][9]["picked"] == len(good["walk"]["folds"]) == 8
    # pure noise is called "likely" only rarely
    calls = [ws.analyze(np.random.default_rng(seed).normal(0, 1000, size=(25, 60)), 20, 5)["verdict"] for seed in range(40)]
    assert calls.count("LIKELY") <= 3
    few = ws.analyze(noise[:, :12], 8, 2)
    assert few["verdict"] == "FEW"
    assert len(out["candidates"]) == 25 and out["walk"]["tested_days"] == 40
