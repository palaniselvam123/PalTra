"""One-way entry test (one_way_entry.py): rules read only closed candles, stops, money, ranking, the unseen half."""
import asyncio
import datetime as dt
import gzip
import json

import numpy as np
import pytest

import one_way_entry as owe
from charges import calculate_charges
from one_way_entry import Spec

M = np.arange(555, 930)


def candles(close, wiggle=0.02):
    close = np.asarray(close, float)
    o = np.r_[close[0], close[:-1]]
    return M, o, np.maximum(o, close) + wiggle, np.minimum(o, close) - wiggle, close


def noisy(seed, drift=0.0, start=100.0):
    r = np.random.default_rng(seed)
    return candles(np.maximum(5, start + np.cumsum(r.normal(drift, 0.06, len(M)))))


def days(n=6, seed=1):
    return [(i - 3 if i >= 3 else -1, *noisy(seed * 100 + i, drift=[.01, -.01, 0][i % 3])) for i in range(n)]


SPEC = Spec(points=(570, 600, 630, 720), after=(0, 1, 5), way_move=0.3, day_move=1.0)


def test_points_are_times_or_candles():
    assert owe.parse_points("10:00, 5 10", 5, 915) == (580, 600, 605)
    assert owe.parse_points("2", 15, 915) == (585,)
    for bad in ("", "abc", "09:15", "15:12", "80", "9:x"):
        with pytest.raises(ValueError):
            owe.parse_points(bad, 5, 915)
    assert owe.parse_after("5,0, 1") == (0, 1, 5) and owe.parse_after("") == ()
    with pytest.raises(ValueError):
        owe.check(Spec(fast=21, slow=9))


def test_no_look_ahead():
    """The rest of the day replaced by another market: every entry before it is the same trade."""
    real = days()
    rows = owe.analyze(real, SPEC)
    assert {owe.RULES[r] for r in rows["rule"]} >= {"MOVE", "WAY", "MA2", "MA3", "HA", "CROSS", "FLIP"}
    key = ["rule", "point", "at", "day", "side", "move", "entry", "rank"]
    for cut in (571, 601, 660, 721):
        for d in (3, 4, 5):
            other = list(real)
            index, m, o, h, l, c = real[d]  # noqa: E741
            k = int(np.searchsorted(m, cut))
            _, o2, h2, l2, c2 = noisy(999 + d, start=300.0)
            other[d] = (index, m, np.r_[o[:k], o2[k:]], np.r_[h[:k], h2[k:]], np.r_[l[:k], l2[k:]], np.r_[c[:k], c2[k:]])
            changed = owe.analyze(other[: d + 1], SPEC)
            pick = lambda x: x[(x["day"] == index) & (x["at"] < cut)][key]  # noqa: E731
            assert len(pick(rows)) and pick(rows).tolist() == pick(changed).tolist()


def test_candles_match_the_bots_heikin_ashi_and_averages():
    import pandas as pd

    import heikin_ashi

    _, o, h, l, c = noisy(5)  # noqa: E741
    frame = pd.DataFrame({"open": o, "high": h, "low": l, "close": c})
    ho, hc = heikin_ashi.candles(frame)
    assert (owe.ha_colours(o, h, l, c) == np.sign(hc.to_numpy() - ho.to_numpy())).all()
    assert np.allclose(owe.sma(c, 9), frame["close"].rolling(9).mean(), equal_nan=True)


def test_a_rising_day():
    flat = [(-1, *candles(100 + 0.01 * (M % 3))) for _ in range(3)]
    up = np.linspace(100, 104, len(M))
    rows = owe.analyze([*flat, (0, *candles(up))], SPEC)
    at10 = rows[rows["at"] == 600]
    assert {owe.RULES[r] for r in at10["rule"]} >= {"MOVE", "WAY", "MA2", "MA3", "HA", "ALL"}
    assert (at10["side"] == 1).all() and at10["oneway"].all() and not at10["stopped"].any()
    way = at10[at10["rule"] == owe.RULES.index("WAY")][0]
    assert way["entry"] == pytest.approx(up[44]) and way["exit"] == pytest.approx(up[359]) and way["out"] == 915


def test_stops():
    c = np.full(len(M), 100.0)
    c[60:] = 98.0                                     # one minute falls straight through the stop
    day = candles(c)
    spec = Spec(stop_pct=1.0)
    price, minute, stopped = owe.follow(day, 45, 1, spec)
    assert stopped and minute == 615 and price == pytest.approx(99.0)
    gap = list(day)
    gap[1] = gap[1].copy()
    gap[1][60] = 98.2                                 # opened beyond it: filled at the open
    assert owe.follow(tuple(gap), 45, 1, spec)[0] == pytest.approx(98.2)
    assert owe.follow(day, 45, 1, Spec(stop_pct=0)) == (98.0, 915, False)
    assert owe.follow(day, 45, -1, spec)[0] == 98.0
    # Trailing: a rise to 103 first, so the stop sits 1 % under the best price before the minute.
    up = np.r_[np.linspace(100, 103, 100), np.full(len(M) - 100, 101.0)]
    price, _, stopped = owe.follow(candles(up, 0), 0, 1, Spec(stop_pct=1.0, trail=True))
    assert stopped and price == pytest.approx(103 * .99, abs=.05)


def row(rule="WAY", point=600, day=0, sym=0, side=1, move=1.0, entry=100.0, exit=101.0, oneway=True, rank=None):  # noqa: A002
    return (owe.RULES.index(rule), point, 600, day, sym, side, move, entry, exit, 915, False, oneway, -move if rank is None else rank)


def test_money_is_the_apps_own_charges():
    rows = np.array([row(), row(side=-1, exit=97.0), row(entry=2500.0, exit=2490.0)], owe.DTYPE)
    qty, net = owe.money(rows, "QTY", 100, slip=0)
    want = [calculate_charges(100, 101, 100), calculate_charges(97, 100, 100), calculate_charges(2500, 2490, 100)]
    assert net == pytest.approx([w["net_pnl"] for w in want], abs=0.05)
    qty, _ = owe.money(rows, "RS", 100000)
    assert qty.tolist() == [1000, 1000, 40]
    assert owe.money(rows, "QTY", 100, slip=0.1)[1][0] == pytest.approx(net[0] - 20.1, abs=0.1)


def test_top_n_and_the_unseen_half():
    names = ["10:00", "10:30"]
    rows = []
    for d in range(20):
        for s in range(8):
            good = d < 10
            rows.append(row("WAY", 600, d, s, move=s, exit=103 if good and s >= 6 else 99 if s >= 6 else 90))
            rows.append(row("MA2", 630, d, s, move=s, exit=101.5))
    rows = np.array(rows, owe.DTYPE)
    d = [f"2026-11-{i + 1:02d}" for i in range(20)]
    out = owe.evaluate(rows, d, [f"S{i}" for i in range(8)], top_n=2, slip=0)
    cell = {(c["rule"], c["label"]): c for c in out["cells"]}
    way = cell["WAY", names[0]]
    assert way["trades"] == 40 and way["first_avg"] > 2800 and way["later_avg"] < 0    # only the 2 biggest movers
    assert out["best"]["rule"] == "WAY" and out["verdict"] == "NO" and out["split_day"] == d[10]
    assert {t["symbol"] for t in out["detail"]["trades"]} == {"S6", "S7"}
    assert out["detail"]["days"][-1]["total"] == pytest.approx(way["total"], abs=1)
    other = owe.evaluate(rows, d, [f"S{i}" for i in range(8)], rule="MA2", point=630)["detail"]
    assert other["rule"] == "MA2" and len(other["trades"]) == 100
    assert owe.evaluate(rows, d, ["x"] * 8, side="DOWN")["verdict"] == "NONE"
    assert owe.evaluate(rows[rows["day"] < 5], d[:5], ["x"] * 8)["verdict"] == "FEW"


def test_after_rules_take_the_days_first_ones():
    rows = np.array([row("CROSS", 5, 0, s, move=s, rank=(700 - s) * 1000) for s in range(6)], owe.DTYPE)
    assert sorted(owe.cut(rows, 2, by_side=False)["sym"].tolist()) == [4, 5]


def test_a_whole_run_and_reload(monkeypatch, tmp_path):
    monkeypatch.setenv("LAB_WORKER", "off")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    monkeypatch.setenv("ONE_WAY_ENTRY_FILE", str(tmp_path / "o.npz"))
    import strategy_lab

    first, last = dt.date(2026, 11, 2), dt.date(2026, 11, 20)
    warm = first - dt.timedelta(days=owe.warm_days(SPEC))
    holiday = dt.date(2026, 11, 10)
    for k, name in enumerate(("AAA", "BBB")):
        d = warm
        while d <= last:
            m, o, h, l, c = noisy(d.toordinal() * 7 + k)  # noqa: E741
            base = int(dt.datetime.combine(d, dt.time(0), owe.IST).timestamp())
            path = strategy_lab._cache_file(name, d)
            path.parent.mkdir(parents=True, exist_ok=True)
            empty = d.weekday() > 4 or d == holiday
            data = {"ts": [] if empty else [base + int(x) * 60 for x in m], **{n: [] if empty else v.tolist()
                    for n, v in zip(("open", "high", "low", "close"), (o, h, l, c))}, "volume": [] if empty else [1] * len(m)}
            with gzip.open(path, "wt") as fh:
                json.dump(data, fh)
            d += dt.timedelta(days=1)

    async def fetch(*_):
        raise AssertionError("every day is cached: nothing to download")

    async def go():
        t = owe.EntryTest()
        t.start(["aaa", "BBB"], fetch, first, last, SPEC)
        with pytest.raises(RuntimeError):
            t.start(["AAA"], fetch, first, last, SPEC)
        await t._task
        return t

    t = asyncio.run(go())
    assert t.status == "DONE", t.note
    assert len(t.days) == 14 and "2026-11-10" not in t.days and t.symbols == ["AAA", "BBB"] and not t.errors
    out = t.evaluate(top_n=5)
    assert out["split_day"] == t.days[7] and out["best"] and len(out["detail"]["days"]) == 14
    again = owe.EntryTest()
    assert again.status == "DONE" and again.evaluate(top_n=5) == out


def test_routes(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    import main

    monkeypatch.setenv("ONE_WAY_ENTRY_FILE", str(tmp_path / "none.npz"))
    monkeypatch.setattr(owe, "_TEST", None)
    client = TestClient(main.app)
    assert client.get("/api/one-way-entry").json()["status"] == "IDLE"
    assert client.get("/api/one-way-entry/result").status_code == 404
    body = {"symbols": ["SBIN"], "date": "2026-11-02", "end_date": "2026-11-20", "points": "noon"}
    got = client.post("/api/one-way-entry/start", json=body)
    assert got.status_code in (400, 409)
    assert client.post("/api/one-way-entry/start", json={**body, "points": "10:00", "fast": 30}).status_code in (400, 409)
