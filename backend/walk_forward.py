"""Is a Strategy lab result real, or luck? Walk-forward and overfitting statistics (read-only arithmetic).

The lab's "best found" is the best of many rule sets tried on the same days, so its P&L flatters it: try enough
sets and one looks good by chance. This module asks the question honestly, on the run's own base trades
(strategy_lab.evaluate: no candles are read again, nothing is saved, no order path):

* **Walk-forward** (`walk`): the days are cut into folds. For each fold the rules are picked only from the days
  before it (the lab's own greedy climb, `climb`) and then traded on the fold's days, which the pick never saw.
  The folds added up are what the lab's way of picking would really have made, next to keeping the rules as they
  are and next to the pick made with hindsight.
* **Chance the pick is overfit** (`pbo`, combinatorially symmetric cross-validation, Bailey et al.): the days are cut
  into blocks; for every way of taking half of them as "seen", the rule set that was best on the seen half is ranked
  on the unseen half. The share of splits in which it lands in the bottom half there is the chance that "best in
  the backtest" means nothing.
* **Luck test** (`reality_check`, White's reality check): how often would the best of this many rule sets beat the
  rules as they are by this much if none of them had any real edge (days resampled).
`analyze` runs all three and gives a plain-words verdict. Rule sets compared: the choice now, every single change of it,
the lab's best found and every single change of that (`candidate_choices`), sets that give the same day-by-day P&L
counted once.
"""
from __future__ import annotations

import itertools
import math
import random

import numpy as np

import strategy_lab

MIN_DAYS = 6  # under this many trading days nothing here means anything
MIN_TRAIN_DAYS = 3
MAX_CANDIDATES = 160
MAX_BLOCKS = 12  # C(12, 6) = 924 splits
MAX_SPLITS = 1500
BOOTSTRAPS = 2000


def trading_days(trades: list[dict]) -> list[str]:
    return sorted({t["day"] for t in trades})


def day_net(trades: list[dict], choice: dict, settings: dict | None, days: list[str]) -> np.ndarray:
    """Net P&L after charges per day of `days` under `choice` (0 on a day without a trade)."""
    out = strategy_lab.evaluate(trades, choice, settings, with_trades=False)
    by_day = {d["day"]: float(d["net"]) for d in out.get("per_day") or []}
    return np.array([by_day.get(d, 0.0) for d in days], dtype="float64")


def climb(trades: list[dict], choice: dict, settings: dict | None, judge: str = "NET",
          skip: set[str] | None = None, min_trades: int | None = None) -> tuple[dict, list[dict]]:
    """The lab's greedy search (strategy_lab.recommend's own loop): from `choice`, the single change that adds the
    most, until nothing adds. Returns (the best choice, the steps taken)."""
    judge = judge if judge in strategy_lab.JUDGES else "NET"
    skip = set(strategy_lab.missing_rules(trades)) if skip is None else skip
    floor = strategy_lab.SEARCH_MIN_TRADES if min_trades is None else min_trades
    best_choice = strategy_lab.clean_choice(choice)
    best = strategy_lab._brief(strategy_lab.evaluate(trades, best_choice, settings, with_trades=False))
    steps: list[dict] = []
    for _ in range(strategy_lab.SEARCH_STEPS):
        found = None
        for kind, name, changed in strategy_lab._toggles(best_choice, skip):
            got = strategy_lab._brief(strategy_lab.evaluate(trades, changed, settings, with_trades=False))
            if got["trades"] < floor:
                continue
            score = strategy_lab._score(got, judge)
            if score > strategy_lab._score(best, judge) + 1e-9 and (found is None or score > found[0]):
                found = (score, kind, name, changed, got)
        if found is None:
            break
        _, kind, name, changed, got = found
        steps.append({"kind": kind, "name": name, "label": strategy_lab.rule_label(kind, name), "net_after": got["net"]})
        best_choice, best = changed, got
    return best_choice, steps


def _key(choice: dict) -> tuple:
    c = strategy_lab.clean_choice(choice)
    return (tuple(sorted(c["entries"])), tuple(sorted(c["exits"])), c["stop"], tuple(sorted(c["targets"])), bool(c.get("fib_pull")))


def candidate_choices(trades: list[dict], choice: dict, settings: dict | None, judge: str, skip: set[str]) -> list[tuple[str, dict]]:
    """(label, choice): the choice now first, then every single change of it, the best found, every change of that."""
    now = strategy_lab.clean_choice(choice)
    out: list[tuple[str, dict]] = [("The rules now", now)]
    seen = {_key(now)}

    def add(label: str, c: dict) -> None:
        if _key(c) not in seen and len(out) < MAX_CANDIDATES:
            seen.add(_key(c))
            out.append((label, c))

    for kind, name, changed in strategy_lab._toggles(now, skip):
        add(f"{'±'} {strategy_lab.rule_label(kind, name)}", changed)
    best, steps = climb(trades, now, settings, judge, skip)
    if steps:
        add("Best found", best)
        for kind, name, changed in strategy_lab._toggles(best, skip):
            add(f"Best found ± {strategy_lab.rule_label(kind, name)}", changed)
    return out


def matrix(trades: list[dict], cands: list[tuple[str, dict]], settings: dict | None, days: list[str]) -> tuple[np.ndarray, list[int]]:
    """Day-by-day net of each candidate (days x sets), sets with the same column counted once. Returns the matrix and,
    for each kept column, the index of its candidate."""
    columns: list[np.ndarray] = []
    kept: list[int] = []
    seen: set[bytes] = set()
    for i, (_, c) in enumerate(cands):
        col = day_net(trades, c, settings, days)
        sig = np.round(col, 2).tobytes()
        if sig in seen:
            continue
        seen.add(sig)
        columns.append(col)
        kept.append(i)
    return (np.column_stack(columns) if columns else np.zeros((len(days), 0))), kept


# ---------------------------------------------------------------------------------------------- walk-forward


def folds_for(n_days: int, train_days: int = 0, test_days: int = 0) -> list[tuple[int, int, int]]:
    """(train end, test start, test end) index triples: the train window always starts at day 0 and grows."""
    if n_days < MIN_DAYS:
        return []
    test = int(test_days) if test_days else max(1, n_days // 6)
    train = int(train_days) if train_days else max(MIN_TRAIN_DAYS, n_days // 3)
    train = max(MIN_TRAIN_DAYS, min(train, n_days - 1))
    test = max(1, min(test, n_days - train))
    out = []
    start = train
    while start < n_days:
        end = min(n_days, start + test)
        out.append((start, start, end))
        start = end
    return out


def walk(trades: list[dict], choice: dict, settings: dict | None, judge: str = "NET",
         train_days: int = 0, test_days: int = 0, hindsight: dict | None = None) -> dict:
    days = trading_days(trades)
    skip = set(strategy_lab.missing_rules(trades))
    now = strategy_lab.clean_choice(choice)
    rows = []
    picked_count: dict[str, int] = {}
    for train_end, test_start, test_end in folds_for(len(days), train_days, test_days):
        seen_days, test = set(days[:train_end]), days[test_start:test_end]
        seen = [t for t in trades if t["day"] in seen_days]
        unseen = [t for t in trades if t["day"] in set(test)]
        # The trade floor scales with how much of the run the pick may see, so short train windows can still pick.
        floor = max(5, int(strategy_lab.SEARCH_MIN_TRADES * train_end / max(1, len(days))))
        best, steps = climb(seen, now, settings, judge, skip, min_trades=floor)
        in_sample = float(day_net(seen, best, settings, days[:train_end]).sum())
        row = {
            "train_from": days[0], "train_to": days[train_end - 1], "test_from": test[0], "test_to": test[-1],
            "train_days": train_end, "test_days": len(test),
            "steps": steps,
            "train_net_per_day": round(in_sample / train_end, 2),
            "picked": round(float(day_net(unseen, best, settings, test).sum()), 2),
            "now": round(float(day_net(unseen, now, settings, test).sum()), 2),
            "hindsight": round(float(day_net(unseen, hindsight, settings, test).sum()), 2) if hindsight else None,
        }
        row["test_net_per_day"] = round(row["picked"] / len(test), 2)
        rows.append(row)
        for s in steps:
            picked_count[s["label"]] = picked_count.get(s["label"], 0) + 1
    tested = sum(r["test_days"] for r in rows)
    picked = round(sum(r["picked"] for r in rows), 2)
    kept = round(sum(r["now"] for r in rows), 2)
    hind = round(sum(r["hindsight"] for r in rows), 2) if rows and hindsight else None
    train_rate = float(np.mean([r["train_net_per_day"] for r in rows])) if rows else 0.0
    test_rate = picked / tested if tested else 0.0
    return {
        "folds": rows,
        "tested_days": tested,
        "picked": picked,
        "now": kept,
        "hindsight": hind,
        "beats_now": sum(1 for r in rows if r["picked"] > r["now"]),
        # What a day of unseen trading made for each rupee a day the pick showed on the days it was made from.
        "efficiency": round(test_rate / train_rate, 2) if train_rate > 0 else None,
        "stable": sorted(({"label": k, "folds": v} for k, v in picked_count.items()), key=lambda r: -r["folds"]),
    }


# ---------------------------------------------------------------------------------------------- overfitting


def _blocks(n_days: int) -> int:
    blocks = min(MAX_BLOCKS, n_days)
    return blocks - blocks % 2


def pbo(m: np.ndarray, seed: int = 7) -> dict | None:
    """Probability of backtest overfitting by CSCV on a days x sets matrix. None with too few days or sets."""
    n_days, n_sets = m.shape
    blocks = _blocks(n_days)
    if blocks < 4 or n_sets < 3:
        return None
    edges = np.linspace(0, n_days, blocks + 1).astype(int)
    sums = np.vstack([m[edges[i]:edges[i + 1]].sum(axis=0) for i in range(blocks)])  # blocks x sets
    total = sums.sum(axis=0)
    combos = list(itertools.combinations(range(blocks), blocks // 2))
    if len(combos) > MAX_SPLITS:
        combos = random.Random(seed).sample(combos, MAX_SPLITS)
    logits, seen_best, unseen_of_best, lost = [], [], [], 0
    for combo in combos:
        seen = sums[list(combo)].sum(axis=0)
        unseen = total - seen
        pick = int(np.argmax(seen))
        # Where the pick lands among all sets on the unseen half: 1 = best, 0 = worst (ties share a place).
        below = float((unseen < unseen[pick]).sum()) + 0.5 * float((unseen == unseen[pick]).sum() - 1)
        place = (below + 0.5) / n_sets
        place = min(max(place, 1e-6), 1 - 1e-6)
        logits.append(math.log(place / (1 - place)))
        seen_best.append(float(seen[pick]))
        unseen_of_best.append(float(unseen[pick]))
        lost += unseen[pick] < 0
    logits_a = np.array(logits)
    slope = float(np.polyfit(seen_best, unseen_of_best, 1)[0]) if len(set(np.round(seen_best, 2))) > 1 else None
    return {
        "splits": len(combos),
        "blocks": blocks,
        "sets": n_sets,
        "pbo": round(float((logits_a <= 0).mean()), 3),
        "loss_share": round(lost / len(combos), 3),
        "seen_avg": round(float(np.mean(seen_best)), 2),
        "unseen_avg": round(float(np.mean(unseen_of_best)), 2),
        # Under 0: the better a set looked on the seen half, the worse it did on the unseen one.
        "slope": round(slope, 3) if slope is not None else None,
    }


def reality_check(m: np.ndarray, base: int = 0, seed: int = 11, rounds: int = BOOTSTRAPS) -> dict | None:
    """White's reality check: the chance the best set's edge over column `base` is luck, given how many were tried."""
    n_days, n_sets = m.shape
    if n_days < MIN_DAYS or n_sets < 2:
        return None
    diff = np.delete(m - m[:, [base]], base, axis=1)  # each other set's day-by-day edge over the base
    means = diff.mean(axis=0)
    observed = float(means.max())
    centred = diff - means
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n_days, size=(rounds, n_days))
    best = centred[idx].mean(axis=1).max(axis=1)  # rounds
    p = float((best >= observed).mean())
    return {"edge_per_day": round(observed, 2), "p": round(p, 3), "rounds": rounds, "sets": n_sets - 1}


def sharpe(col: np.ndarray) -> float:
    sd = float(col.std(ddof=1)) if len(col) > 1 else 0.0
    return float(col.mean()) / sd if sd > 0 else 0.0


def steadiness(col: np.ndarray) -> dict | None:
    """How steady the picked set's days were: mean day ÷ the days' spread (a Sharpe ratio), per day and per year.
    Information only. (A "deflated" Sharpe was tried and left out: the rule sets compared here are near copies of
    each other, which that statistic's allowance for the number of tries cannot handle; the luck test above does.)"""
    if len(col) < MIN_DAYS:
        return None
    sr = sharpe(col)
    return {"sharpe_day": round(sr, 3), "sharpe_year": round(sr * math.sqrt(250), 2),
            "green_days": int((col > 0).sum()), "days": int(len(col))}


# ---------------------------------------------------------------------------------------------- the answer

REAL, LIKELY, UNCLEAR, LUCK, FEW = "REAL", "LIKELY", "UNCLEAR", "LUCK", "FEW"


def _against(luck: dict) -> str:
    return "not trading at all" if luck.get("against") == "not trading" else "the rules now"


def _verdict(n_days: int, wf: dict, over: dict | None, luck: dict | None, has_best: bool) -> tuple[str, list[str]]:
    lines: list[str] = []
    if n_days < MIN_DAYS or not wf["folds"]:
        return FEW, [f"Only {n_days} trading day(s) in this run: too few to tell skill from luck. Read at least {MIN_DAYS}, better 20 or more."]
    if not has_best:
        return UNCLEAR, ["The search found nothing better than the rules as they are, so there is no pick to test."]
    good = bad = 0
    gain = wf["picked"] - wf["now"]
    folds = len(wf["folds"])
    loses = wf["picked"] <= 0
    if loses and gain > 0:
        lines.append(f"Picked only from earlier days, the rules lost ₹{-wf['picked']:,.0f} on {wf['tested_days']} unseen day(s). That is "
                     f"₹{gain:,.0f} less than the rules as they are lost, but losing less (fewer trades, fewer charges) is not an edge.")
    elif gain > 0 and wf["beats_now"] * 2 > folds:
        good += 1
        lines.append(f"Picked only from earlier days, the rules made ₹{wf['picked']:,.0f} on {wf['tested_days']} unseen day(s), "
                     f"₹{gain:,.0f} more than leaving the rules as they are, and beat them in {wf['beats_now']} of {folds} stretches.")
    elif gain > 0:
        lines.append(f"Picked only from earlier days, the rules made ₹{gain:,.0f} more than leaving them as they are on unseen days, "
                     f"but won only {wf['beats_now']} of {folds} stretches: the gain came from a few days.")
    else:
        bad += 1
        lines.append(f"Picked only from earlier days, the rules made ₹{wf['picked']:,.0f} on {wf['tested_days']} unseen day(s), "
                     f"₹{-gain:,.0f} less than leaving the rules as they are. The search's picks did not carry over.")
    if wf["hindsight"] is not None and wf["hindsight"] > max(wf["picked"], 0) * 1.5 + 1:
        lines.append(f"With hindsight (the best found, picked using these same days) those days show ₹{wf['hindsight']:,.0f}: "
                     "that figure is flattering, the walk-forward one is the honest one.")
    if over is not None:
        pct = round(over["pbo"] * 100)
        if over["pbo"] <= 0.2:
            good += 1
            lines.append(f"Chance the pick is overfit: {pct}% (the set that was best on half the days stayed in the top half on the other half in most splits).")
        elif over["pbo"] >= 0.5:
            bad += 1
            lines.append(f"Chance the pick is overfit: {pct}%. The set that looks best on half the days is as likely as not to be below average on the other half.")
        else:
            lines.append(f"Chance the pick is overfit: {pct}%: neither clearly sound nor clearly luck.")
    if luck is not None:
        pct = round(luck["p"] * 100)
        if luck["p"] <= 0.1:
            good += 1
            lines.append(f"Luck test: with no real edge, the best of {luck['sets']} sets would beat {_against(luck)} by this much only {pct}% of the time.")
        elif luck["p"] >= 0.4:
            bad += 1
            lines.append(f"Luck test: with no real edge at all, the best of {luck['sets']} sets would still look this good {pct}% of the time.")
        else:
            lines.append(f"Luck test: the best of {luck['sets']} sets would look this good by chance {pct}% of the time.")
    if n_days < 15:
        lines.append(f"Only {n_days} trading days: treat every number here as a rough guide and test on more days.")
    if bad >= 2 or (bad and not good):
        return LUCK, lines
    if loses:
        return UNCLEAR, lines
    if good >= 3 and not bad:
        return REAL, lines
    if good >= 2 and not bad:
        return LIKELY, lines
    return UNCLEAR, lines


def robust_choice(choice: dict, wf: dict, trades: list[dict], skip: set[str]) -> dict | None:
    """The changes the search picked in more than half the stretches, on top of the choice now; None when none."""
    folds = len(wf["folds"])
    often = {s["label"] for s in wf["stable"] if s["folds"] * 2 > folds}
    if not often:
        return None
    now = strategy_lab.clean_choice(choice)
    out = dict(now)
    flip = {"entry": "entries", "exit": "exits", "target": "targets"}
    for kind, name, _changed in strategy_lab._toggles(now, skip):
        if strategy_lab.rule_label(kind, name) not in often:
            continue
        if kind in flip:
            out[flip[kind]] = sorted(set(out[flip[kind]]) ^ {name})
        elif kind == "stop":
            out["stop"] = name
        elif kind == "pull":
            out["fib_pull"] = not now.get("fib_pull")
    return out if _key(out) != _key(now) else None


def analyze(trades: list[dict], choice: dict, settings: dict | None = None, judge: str = "NET",
            train_days: int = 0, test_days: int = 0) -> dict:
    """Everything: the walk-forward, the overfitting chance, the luck test, the deflated Sharpe and a verdict."""
    judge = judge if judge in strategy_lab.JUDGES else "NET"
    now = strategy_lab.clean_choice(choice)
    days = trading_days(trades)
    skip = set(strategy_lab.missing_rules(trades))
    best, steps = climb(trades, now, settings, judge, skip) if days else (now, [])
    wf = walk(trades, now, settings, judge, train_days, test_days, hindsight=best if steps else None)
    over = luck = steady = None
    cands: list[tuple[str, dict]] = []
    if len(days) >= MIN_DAYS:
        cands = candidate_choices(trades, now, settings, judge, skip)
        m, _kept = matrix(trades, cands, settings, days)
        over = pbo(m)
        # Against the rules as they are, or against not trading at all when they lose money: beating a loser by
        # losing less is not an edge.
        luck = reality_check(m) if float(m[:, 0].sum()) > 0 else reality_check(np.column_stack([np.zeros(len(days)), m]))
        if luck is not None:
            luck["against"] = "now" if float(m[:, 0].sum()) > 0 else "not trading"
        steady = steadiness(day_net(trades, best, settings, days)) if steps else None
    verdict, lines = _verdict(len(days), wf, over, luck, bool(steps))
    robust = robust_choice(now, wf, trades, skip) if wf["folds"] else None
    return {
        "judge": judge,
        "days": len(days),
        "first_day": days[0] if days else None,
        "last_day": days[-1] if days else None,
        "sets_tried": len(cands),
        "walk": wf,
        "overfit": over,
        "luck": luck,
        "steady": steady,
        "best": {"choice": best, "steps": steps, "net": round(float(day_net(trades, best, settings, days).sum()), 2) if days else 0.0},
        "now_net": round(float(day_net(trades, now, settings, days).sum()), 2) if days else 0.0,
        "robust": {"choice": robust, "net": round(float(day_net(trades, robust, settings, days).sum()), 2)} if robust else None,
        "verdict": verdict,
        "answer": lines,
    }
