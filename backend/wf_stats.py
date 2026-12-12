"""Walk-forward arithmetic and overfitting statistics (walk_forward.py). Pure numpy: no candles, no engine, no order.

Everything here reads one table: `pnl[candidate, day]`, each settings candidate's P&L on each replayed day.

* **Walk-forward** (`walk_forward`): pick the best candidate on a window of days ("tune"), trade the next days with
  it ("test"), roll on. The test days joined together are the only result that was never seen while choosing.
* **Probability of overfitting** (`pbo`, Bailey, Borwein, López de Prado and Zhu's CSCV): the days are cut into
  blocks; for every way of using half the blocks to choose and the other half to check, where does the chosen
  candidate land among all candidates on the checking half? The share of splits where it lands in the worse half is
  the chance the choosing is no better than luck.
* **Deflated Sharpe ratio** (`deflated_sharpe`, Bailey and López de Prado): the best candidate's Sharpe ratio set
  against the best Sharpe that many tries would show by luck alone, corrected for skew, fat tails and the sample size.
* **Bootstrap** (`bootstrap`): the test days drawn again in blocks, for the spread of a month's P&L and its biggest
  drop.
"""
from __future__ import annotations

import itertools
import math
from statistics import NormalDist

import numpy as np

EULER = 0.5772156649015329
MONTH_DAYS = 21  # trading days in "next month"
BOOT_PATHS = 2000
PBO_MAX_BLOCKS = 12  # C(12, 6) = 924 splits
PBO_MIN_BLOCK_DAYS = 2
JUDGES = ("SHARPE", "NET")
MODES = ("ROLLING", "ANCHORED")
MIN_TEST_DAYS = 10  # fewer unseen days than this = no verdict
LIKELY_TEST_DAYS = 15  # … on at least this many unseen days
LIKELY_DSR = 0.7  # … the best setting to beat what that many tries show by luck with this confidence
LIKELY_PBO = 0.3  # … and the chance the choice is luck to be at most this
LIKELY_PSR = 0.8  # "likely to hold" needs the unseen days' profit to be more than chance with this confidence
_NORM = NormalDist()


def sharpe(values: np.ndarray) -> float:
    """Mean ÷ standard deviation of the daily P&L (per day, not annualised). 0 with under 2 days or no spread."""
    values = np.asarray(values, dtype="float64")
    if values.size < 2:
        return 0.0
    spread = float(values.std(ddof=1))
    return float(values.mean() / spread) if spread > 1e-12 else 0.0


def scores(pnl: np.ndarray, judge: str) -> np.ndarray:
    """Each candidate's score on these days: the Sharpe ratio per day, or the P&L added up."""
    pnl = np.asarray(pnl, dtype="float64")
    if pnl.shape[1] == 0:
        return np.zeros(pnl.shape[0])
    if judge == "NET":
        return pnl.sum(axis=1)
    if pnl.shape[1] < 2:
        return pnl.mean(axis=1)
    spread = pnl.std(axis=1, ddof=1)
    return np.where(spread > 1e-12, pnl.mean(axis=1) / np.where(spread > 1e-12, spread, 1.0), 0.0)


def best_of(pnl: np.ndarray, judge: str) -> int:
    """The best candidate on these days; the first (the settings as they are) wins a tie."""
    return int(np.argmax(scores(pnl, judge)))


def max_drawdown(values: np.ndarray) -> float:
    """The biggest fall of the running total from an earlier high (a positive number, 0 = never fell)."""
    values = np.asarray(values, dtype="float64")
    if values.size == 0:
        return 0.0
    total = np.concatenate([[0.0], np.cumsum(values)])
    return float((np.maximum.accumulate(total) - total).max())


def folds(days: int, train: int, test: int, mode: str = "ROLLING") -> list[tuple[range, range]]:
    """(tune days, test days) index ranges: tune on `train` days, test on the next `test`, move on by `test`.
    ANCHORED tunes on every day from the first."""
    out = []
    start = train
    while start + 1 <= days and start < days:
        end = min(days, start + test)
        if end - start < 1:
            break
        tune = range(0, start) if mode == "ANCHORED" else range(start - train, start)
        out.append((tune, range(start, end)))
        start = end
    return out


def walk_forward(pnl: np.ndarray, train: int, test: int, judge: str = "SHARPE", mode: str = "ROLLING") -> dict:
    """Tune, test, roll forward. Returns each fold, the unseen days' P&L of the chosen candidates (`oos`), the same
    days on candidate 0 (`base`), and the candidate to use next (`next`, tuned on the latest window)."""
    pnl = np.asarray(pnl, dtype="float64")
    count, days = pnl.shape
    out_folds = []
    oos = np.full(days, np.nan)
    tuned = []
    for tune, check in folds(days, train, test, mode):
        pick = best_of(pnl[:, tune.start:tune.stop], judge)
        seen = pnl[pick, tune.start:tune.stop]
        unseen = pnl[pick, check.start:check.stop]
        oos[check.start:check.stop] = unseen
        tuned.append(float(seen.mean()) if seen.size else 0.0)
        ranks = scores(pnl[:, check.start:check.stop], judge)
        out_folds.append({
            "train": [tune.start, tune.stop - 1], "test": [check.start, check.stop - 1], "pick": pick,
            "train_per_day": round(float(seen.mean()), 2) if seen.size else 0.0,
            "test_total": round(float(unseen.sum()), 2), "test_per_day": round(float(unseen.mean()), 2),
            "base_total": round(float(pnl[0, check.start:check.stop].sum()), 2),
            # Where the chosen one landed among all candidates on the unseen days (1 = best).
            "test_rank": int((ranks > ranks[pick]).sum()) + 1, "of": count,
        })
    tested = ~np.isnan(oos)
    series = oos[tested]
    last = range(0, days) if mode == "ANCHORED" else range(max(0, days - train), days)
    per_day = float(series.mean()) if series.size else 0.0
    seen_per_day = float(np.mean(tuned)) if tuned else 0.0
    return {
        "folds": out_folds,
        "oos": [None if np.isnan(v) else round(float(v), 2) for v in oos],
        "tested_days": int(tested.sum()),
        "total": round(float(series.sum()), 2), "per_day": round(per_day, 2),
        "sharpe": round(sharpe(series), 3), "drawdown": round(max_drawdown(series), 2),
        "green_pct": round(100.0 * float((series > 0).mean()), 1) if series.size else 0.0,
        "base_total": round(float(pnl[0, tested].sum()), 2),
        "base_drawdown": round(max_drawdown(pnl[0, tested]), 2),
        "tuned_per_day": round(seen_per_day, 2),
        # Walk-forward efficiency: what a tuned rupee kept on unseen days (1 = all of it, under 0 = it lost).
        "efficiency": round(per_day / seen_per_day, 2) if seen_per_day > 1e-9 else None,
        "picks": sorted({f["pick"] for f in out_folds}),
        "next": best_of(pnl[:, last.start:last.stop], judge) if days else 0,
        "next_from": [last.start, last.stop - 1] if days else None,
    }


def pbo_blocks(days: int) -> int:
    """How many blocks the days are cut into for the overfitting test: even, at most PBO_MAX_BLOCKS, each at least
    PBO_MIN_BLOCK_DAYS days. 0 = too few days."""
    blocks = min(PBO_MAX_BLOCKS, days // PBO_MIN_BLOCK_DAYS)
    blocks -= blocks % 2
    return blocks if blocks >= 4 else 0


def pbo(pnl: np.ndarray, judge: str = "SHARPE") -> dict | None:
    """Probability of backtest overfitting (CSCV). None with under 2 candidates or too few days."""
    pnl = np.asarray(pnl, dtype="float64")
    count, days = pnl.shape
    blocks = pbo_blocks(days)
    if count < 2 or not blocks:
        return None
    edges = np.linspace(0, days, blocks + 1).astype(int)
    parts = [np.arange(edges[i], edges[i + 1]) for i in range(blocks)]
    logits = []
    kept = 0.0
    for chosen in itertools.combinations(range(blocks), blocks // 2):
        inside = np.concatenate([parts[i] for i in chosen])
        outside = np.concatenate([parts[i] for i in range(blocks) if i not in chosen])
        pick = best_of(pnl[:, inside], judge)
        after = scores(pnl[:, outside], judge)
        # Relative rank of the chosen one on the other half: 1 / (N + 1) = worst … N / (N + 1) = best; ties share.
        rank = (float((after < after[pick]).sum()) + 0.5 * float((after == after[pick]).sum()) + 0.5) / (count + 1)
        rank = min(max(rank, 1e-9), 1 - 1e-9)
        logits.append(math.log(rank / (1 - rank)))
        kept += float(pnl[pick, outside].sum() > 0)
    logits_arr = np.asarray(logits)
    return {
        "pbo": round(float((logits_arr <= 0).mean()), 3),
        "splits": len(logits), "blocks": blocks,
        # Of all the splits: how often the candidate chosen on one half made money on the other.
        "profit_after_pct": round(100.0 * kept / len(logits), 1),
        "median_logit": round(float(np.median(logits_arr)), 3),
    }


def _moments(values: np.ndarray) -> tuple[float, float]:
    """Skewness and kurtosis (3 = a normal curve) of the daily P&L."""
    values = np.asarray(values, dtype="float64")
    spread = float(values.std())
    if values.size < 3 or spread < 1e-12:
        return 0.0, 3.0
    z = (values - values.mean()) / spread
    return float((z ** 3).mean()), float((z ** 4).mean())


def probabilistic_sharpe(values: np.ndarray, against: float = 0.0) -> float | None:
    """Chance the true Sharpe ratio is above `against`, given this sample's length, skew and fat tails."""
    values = np.asarray(values, dtype="float64")
    if values.size < 3:
        return None
    ratio = sharpe(values)
    skew, kurt = _moments(values)
    spread = 1 - skew * ratio + (kurt - 1) / 4 * ratio * ratio
    if spread <= 1e-12:
        return None
    return float(_NORM.cdf((ratio - against) * math.sqrt(values.size - 1) / math.sqrt(spread)))


def expected_best_sharpe(trial_sharpes: np.ndarray, days: int = 0) -> float:
    """The best Sharpe ratio that many tries with no real edge would show by luck (the "false strategy" level).

    The spread of the tries' Sharpe ratios sets the level. Tries that are near copies of each other spread little
    (they are really fewer tries); tries that truly differ (one loses every day) spread a lot for a reason that is
    not luck, so the spread is never taken wider than what `days` days of pure chance give, 1 / sqrt(days - 1)."""
    trial_sharpes = np.asarray(trial_sharpes, dtype="float64")
    tries = trial_sharpes.size
    if tries < 2:
        return 0.0
    spread = float(trial_sharpes.std(ddof=1))
    if days > 2:
        spread = min(spread, 1.0 / math.sqrt(days - 1))
    return spread * ((1 - EULER) * _NORM.inv_cdf(1 - 1 / tries) + EULER * _NORM.inv_cdf(1 - 1 / (tries * math.e)))


def deflated_sharpe(pnl: np.ndarray) -> dict | None:
    """The best candidate's Sharpe ratio over all the days, corrected for how many candidates were tried."""
    pnl = np.asarray(pnl, dtype="float64")
    count, days = pnl.shape
    if days < 3:
        return None
    each = scores(pnl, "SHARPE")
    best = int(np.argmax(each))
    luck = expected_best_sharpe(each, days)
    chance = probabilistic_sharpe(pnl[best], luck)
    return {
        "best": best, "sharpe": round(float(each[best]), 3), "luck_sharpe": round(luck, 3), "tries": count,
        "days": days, "dsr": None if chance is None else round(chance, 3),
    }


def bootstrap(values: np.ndarray, horizon: int = MONTH_DAYS, paths: int = BOOT_PATHS, seed: int = 7) -> dict | None:
    """The unseen days drawn again in blocks (days next to each other stay together): the spread of `horizon` days'
    P&L and of its biggest drop. None with under 5 days."""
    values = np.asarray(values, dtype="float64")
    size = values.size
    if size < 5:
        return None
    rng = np.random.default_rng(seed)
    block = max(1, int(round(size ** (1 / 3))))
    need = math.ceil(horizon / block)
    starts = rng.integers(0, size, size=(paths, need))
    index = (starts[:, :, None] + np.arange(block)[None, None, :]) % size  # circular blocks
    drawn = values[index.reshape(paths, -1)[:, :horizon]]
    totals = drawn.sum(axis=1)
    running = np.concatenate([np.zeros((paths, 1)), np.cumsum(drawn, axis=1)], axis=1)
    drops = (np.maximum.accumulate(running, axis=1) - running).max(axis=1)

    def pct(data, q):
        return round(float(np.percentile(data, q)), 2)

    return {
        "horizon": horizon, "paths": paths, "block": block,
        "profit_pct": round(100.0 * float((totals > 0).mean()), 1),
        "total_p5": pct(totals, 5), "total_p50": pct(totals, 50), "total_p95": pct(totals, 95),
        "drawdown_p50": pct(drops, 50), "drawdown_p95": pct(drops, 95),
    }


def verdict(walk: dict, over: dict | None, deflated: dict | None, boot: dict | None, oos_psr: float | None) -> tuple[str, list[str]]:
    """LIKELY / UNSURE / LUCK / FEW with the reasons in plain words."""
    if walk["tested_days"] < MIN_TEST_DAYS or boot is None:
        return "FEW", [f"Only {walk['tested_days']} unseen day(s) were tested; at least {MIN_TEST_DAYS} are needed for an answer."]
    good, bad = [], []
    (good if walk["total"] > 0 else bad).append(
        f"on the {walk['tested_days']} unseen days the tuned settings {'made' if walk['total'] > 0 else 'lost'} "
        f"₹{abs(walk['total']):,.0f}"
    )
    if boot["profit_pct"] >= 60:
        good.append(f"{boot['profit_pct']:.0f}% of the redrawn months end in profit")
    elif boot["profit_pct"] < 50:
        bad.append(f"only {boot['profit_pct']:.0f}% of the redrawn months end in profit")
    if over is not None:
        if over["pbo"] <= 0.3:
            good.append(f"the chance the choice is luck is {over['pbo'] * 100:.0f}%")
        elif over["pbo"] >= 0.5:
            bad.append(f"the chance the choice is luck is {over['pbo'] * 100:.0f}%")
    if deflated is not None and deflated.get("dsr") is not None:
        if deflated["dsr"] < 0.5:
            bad.append(
                f"the best of the {deflated['tries']} settings tried is no better than luck would show "
                f"({deflated['dsr'] * 100:.0f}% chance it is)"
            )
        elif deflated["dsr"] >= 0.9:
            good.append(f"the best setting beats what {deflated['tries']} tries would show by luck")
    if oos_psr is not None and oos_psr < 0.6:
        bad.append(f"the unseen days' profit is more than chance with only {oos_psr * 100:.0f}% confidence")
    elif oos_psr is not None and oos_psr >= LIKELY_PSR:
        good.append(f"the unseen days' profit is more than chance with {oos_psr * 100:.0f}% confidence")
    if walk["efficiency"] is not None and 0 <= walk["efficiency"] < 0.3 and walk["total"] > 0:
        bad.append(f"unseen days kept only {walk['efficiency'] * 100:.0f}% of the tuned profit per day")
    if walk["total"] <= 0 or (over is not None and over["pbo"] >= 0.5):
        return "LUCK", bad or good
    sure = over is None or over["pbo"] <= LIKELY_PBO
    beats = deflated is None or deflated.get("dsr") is None or deflated["dsr"] >= LIKELY_DSR
    enough = walk["tested_days"] >= LIKELY_TEST_DAYS
    if not bad and sure and beats and len(good) >= 2 and oos_psr is not None and oos_psr >= LIKELY_PSR:
        if enough:
            return "LIKELY", good
        return "UNSURE", good + [
            f"only {walk['tested_days']} unseen days were tested; {LIKELY_TEST_DAYS} or more are needed to call it likely"
        ]
    return "UNSURE", good + bad


def analyze(pnl, train: int, test: int, judge: str = "SHARPE", mode: str = "ROLLING", seed: int = 7) -> dict:
    """Everything for one finished table of candidates × days."""
    pnl = np.asarray(pnl, dtype="float64")
    walk = walk_forward(pnl, train, test, judge, mode)
    series = np.asarray([v for v in walk["oos"] if v is not None], dtype="float64")
    over = pbo(pnl, judge)
    deflated = deflated_sharpe(pnl)
    boot = bootstrap(series, seed=seed)
    psr = probabilistic_sharpe(series)
    kind, why = verdict(walk, over, deflated, boot, psr)
    each = scores(pnl, "SHARPE")
    return {
        "walk": walk, "pbo": over, "deflated": deflated, "bootstrap": boot,
        "oos_psr": None if psr is None else round(psr, 3),
        "verdict": kind, "why": why,
        "candidates": [
            {"index": i, "total": round(float(pnl[i].sum()), 2), "per_day": round(float(pnl[i].mean()), 2) if pnl.shape[1] else 0.0,
             "sharpe": round(float(each[i]), 3), "drawdown": round(max_drawdown(pnl[i]), 2),
             "green_pct": round(100.0 * float((pnl[i] > 0).mean()), 1) if pnl.shape[1] else 0.0,
             "picked": sum(1 for f in walk["folds"] if f["pick"] == i)}
            for i in range(pnl.shape[0])
        ],
    }
