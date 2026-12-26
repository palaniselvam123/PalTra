"""Price moves one way (one_way.py): the rule, whole days only, holidays left out, live so far; and the waiting-orders
half (one_sided.py) leaving holidays out too."""
import one_sided
import one_way
import pytest
from test_one_sided import FakeHistory, row


@pytest.fixture(autouse=True)
def fresh():
    one_way._days.clear()
    one_way._runs.clear()
    one_sided._cache.clear()


def times(start=(9, 15), end=(15, 25), step=5):
    a, b = start[0] * 60 + start[1], end[0] * 60 + end[1]
    return [(m // 60, m % 60) for m in range(a, b + 1, step)]


def market(t, day_no=0, n=8):
    """A few stocks that wobble without going anywhere."""
    m = t[0] * 60 + t[1]
    return [row(f"S{i}", ltp=100.0 + ((m // 5 + i) % 4) * 0.2) for i in range(n)]


def share(t):
    return (t[0] * 60 + t[1] - 555) / 370


def test_the_rule():
    up = one_way.read([1, 2, 3, 4], [100.0, 102.0, 101.5, 104.0])
    assert (up["side"], up["move_pct"], up["back_pct"], up["back_share"]) == ("UP", 4.0, 0.5, 12.5)
    assert up["back_at"] == "00:03"
    down = one_way.read([1, 2, 3, 4], [100.0, 97.0, 98.0, 96.0])
    assert (down["side"], down["move_pct"], down["back_pct"], down["back_share"]) == ("DOWN", -4.0, 1.0, 25.0)
    # ADANIENSOL's 14 Dec: down, then most of the way back.
    v = one_way.read([1, 2, 3], [1335.7, 1310.3, 1330.1])
    assert v["side"] == "DOWN" and v["back_share"] > 300
    assert one_way.read([1, 2], [100.0, 100.0]) is None


def history():
    def day(t):
        s = share(t)
        dip = 1.5 if t == (12, 15) else 0
        return market(t) + [row("RISE", ltp=100 + 4 * s), row("FALL", ltp=200 - 8 * s),
                            row("TURN", ltp=100 - 3 * (s if s < .5 else 1 - s)),
                            row("DIPS", ltp=100 + 3 * s - dip), row("SMALL", ltp=100 + 1.0 * s)]

    frozen = market((10, 0)) + [row("RISE", ltp=104.0, buy=900, sell=0)]
    return FakeHistory({
        "2026-12-21": {t: day(t) for t in times()},
        "2026-12-22": {t: frozen for t in times()},                         # a holiday
        "2026-12-23": {t: market(t) + [row("RISE", ltp=104 + share(t)), row("FALL", ltp=192 + 2 * share(t))] for t in times()},
        "2026-12-24": {t: day(t) for t in times((10, 50))},                 # scans began late
    })


def test_past_days():
    out = one_way.past(days=10, history=history())
    day1 = [r for r in out["rows"] if r["day"] == "2026-12-21"]
    assert [(r["symbol"], r["side"]) for r in day1] == [("RISE", "UP"), ("FALL", "DOWN")]
    assert day1[0]["move_pct"] == 4.0 and day1[1]["move_pct"] == -4.0 and day1[0]["from_at"] == "09:15"
    assert len(day1[0]["path"]) == one_way.PATH_POINTS and day1[0]["path"][-1] == 104.0
    # The holiday in between is skipped: the next day is the 23rd, signed this day's way.
    assert day1[0]["next_day"] == "2026-12-23"
    assert day1[0]["next_day_pct"] == pytest.approx(0.962, abs=.001) and day1[1]["next_day_pct"] < 0
    assert {x["day"]: x["why"] for x in out["left_out"]} == {
        "2026-12-22": "the market was closed", "2026-12-24": "its scans only run from 10:50 to 15:25"}
    assert [d["day"] for d in out["days"]] == ["2026-12-21", "2026-12-23"]
    # The limits decide: a bigger allowance lets the dipping stock in, a bigger move keeps only the large ones.
    loose = one_way.past(days=10, max_back=60, day="2026-12-21", history=history())
    assert "DIPS" in {r["symbol"] for r in loose["rows"]} and "TURN" not in {r["symbol"] for r in loose["rows"]}
    assert one_way.past(days=10, min_move=5, history=history())["rows"] == []


def test_next_day_unknown_when_it_was_not_covered():
    h = history()
    h.book["2026-12-23"], h.metas["2026-12-23"] = {}, []
    h2 = FakeHistory({"2026-12-21": h.book["2026-12-21"], "2026-12-22": h.book["2026-12-24"],
                      "2026-12-23": h.book["2026-12-21"]})
    out = one_way.past(days=10, history=h2)
    assert all(r["next_day_pct"] is None for r in out["rows"] if r["day"] == "2026-12-21")


def test_live_so_far():
    h = history()
    full = h.book["2026-12-21"]
    early = FakeHistory({"2026-12-28": {t: r for t, r in full.items() if t <= (9, 40)}})
    out = one_way.live("2026-12-28", history=early)
    assert out["rows"] == [] and out["note"].startswith("Too early")
    one_way._days.clear()
    noon = FakeHistory({"2026-12-28": {t: r for t, r in full.items() if t <= (12, 0)}})
    out = one_way.live("2026-12-28", history=noon)
    assert {r["symbol"] for r in out["rows"]} >= {"RISE", "FALL"} and out["to_at"] == "12:00" and not out["late_start"]
    assert one_way.live("2026-12-24", history=h)["late_start"]
    assert "holiday" in one_way.live("2026-12-22", history=h)["note"]
    assert one_way.live("2026-12-29", history=h)["note"].startswith("No Most active scan")


def test_a_new_scan_is_added_and_minute_scans_are_thinned():
    full = {t: market(t) + [row("RISE", ltp=100 + 4 * share(t))] for t in times(step=1)}
    h = FakeHistory({"2026-12-28": full})
    kept = one_way.thin(h.runs("2026-12-28", "active"))
    assert 90 <= len(kept) <= 95 and kept[-1]["as_of"][11:16] == "15:25"
    all_metas = h.metas["2026-12-28"]
    h.metas["2026-12-28"] = all_metas[:200]
    first = one_way.live("2026-12-28", history=h)["to_at"]
    h.metas["2026-12-28"] = all_metas[:201]
    reads = []
    get = h.get
    h.get = lambda i: reads.append(i) or get(i)
    assert one_way.live("2026-12-28", history=h)["to_at"] > first
    assert len(reads) == 1      # only the new scan is read


def test_waiting_orders_leave_the_holiday_out():
    out = one_sided.past(days=10, history=history())
    assert [x["day"] for x in out["left_out"]] == ["2026-12-22"]
    assert out["rows"] == [] and "2026-12-22" not in [d["day"] for d in out["days"]]


def test_routes(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setenv("SCAN_HISTORY_FILE", str(tmp_path / "scan_history.db"))
    client = TestClient(app)
    live = client.get("/api/scalp/one-way").json()
    assert live["rows"] == [] and live["note"] and "auto" in live
    past = client.get("/api/scalp/one-way/past", params={"days": 3}).json()
    assert past["rows"] == [] and past["answer"]
    assert client.get("/api/scalp/one-way", params={"min_move": 0}).status_code == 422


def test_reversal_chance_falls_with_time_and_a_bigger_cleaner_move():
    at = lambda n: 9 * 60 + 15 + 5 * n  # noqa: E731
    waits = [one_way.turn_chance(2.0, 20, at(n)) for n in (3, 9, 15, 21, 31, 45, 57)]
    assert waits == sorted(waits, reverse=True) and waits[0] > 35 and waits[-1] < 10
    assert one_way.turn_chance(4, 20, at(15)) < one_way.turn_chance(1.5, 20, at(15))
    assert one_way.turn_chance(2, 5, at(15)) < one_way.turn_chance(2, 33, at(15))
    assert one_way.turn_chance(-2, 20, at(15)) == one_way.turn_chance(2, 20, at(15))
    assert one_way.turn_chance(2, 20, at(1)) is None and one_way.turn_chance(2, 20, 15 * 60) is None and one_way.turn_chance(2, 90, at(15)) is None


def test_the_wait_table_only_gets_safer():
    rows = one_way.wait_table()["rows"]
    assert [r["reversed_pct"] for r in rows] == sorted((r["reversed_pct"] for r in rows), reverse=True)
    assert next(r for r in rows if r["candles"] == 21)["at"] == "11:00"
