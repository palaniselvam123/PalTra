"""Strategy lab: hold a buy for N trading days (delivery) instead of squaring it off the same day."""
from __future__ import annotations

import datetime as dt

import pandas as pd

import strategy_lab as lab
from charges import calculate_charges, delivery_charges
from tests.test_gap_mode import IST
from tests.test_strategy_lab import D0, D1, D2, _cfg, _day, _hhmm, _tape, _trend

D3, D4 = dt.date(2026, 11, 5), dt.date(2026, 11, 6)


def _t(day: dt.date, hh: int, mm: int) -> int:
    return int(dt.datetime.combine(day, dt.time(hh, mm), tzinfo=IST).timestamp())


def _held_trade(**over) -> dict:
    none = {name: None for name in lab.EXIT_RULES}
    t = {
        "symbol": "X", "day": D1.isoformat(), "side": "LONG", "cross_ts": _t(D1, 9, 55), "entry_ts": _t(D1, 10, 0),
        "entry_price": 100.0, "atr": 1.0, "qty": 10, "checks": {n: True for n in lab.ENTRY_CHECKS},
        "exits": dict(none), "stops": {"ATR": None, "TSL": None, "SUPERTREND": None, "VWAP": None},
        "targets": {"tsl": None, "pivot_r1": None, "pivot_r2": None}, "square": [_t(D1, 15, 15), 101.0],
        "best": 2.0, "worst": -1.0,
        "carry": {"closes": [[_t(D2, 15, 30), 103.0], [_t(D3, 15, 30), 106.0], [_t(D4, 15, 30), 99.0]],
                  "stop": None, "cross": None},
    }
    t.update(over)
    return t


def test_a_held_buy_sells_at_the_close_of_its_last_day_with_delivery_charges():
    trades = [_held_trade()]
    day = lab.evaluate(trades, {"exits": [], "stop": "NONE"})
    assert day["trades"][0]["reason"] == "EOD_SQUARE_OFF" and "held_days" not in day["trades"][0]
    two = lab.evaluate(trades, {"exits": [], "stop": "NONE", "hold_days": 2})["trades"][0]
    assert (two["reason"], two["exit_price"], two["held_days"], two["gross"]) == ("HELD_CLOSE", 106.0, 2, 60.0)
    assert two["charges"] == round(delivery_charges(100.0, 106.0, 10)["total_charges"], 2)
    assert two["charges"] > calculate_charges(100.0, 106.0, 10)["total_charges"]  # delivery STT on both legs
    # more days than the tape has: sold at the last day there is
    ten = lab.evaluate(trades, {"exits": [], "stop": "NONE", "hold_days": 10})["trades"][0]
    assert (ten["exit_price"], ten["held_days"]) == (99.0, 3)


def test_the_entry_day_exits_still_close_it_and_the_overnight_stop_and_cross_cut_it_short():
    same_day = _held_trade(exits={**{n: None for n in lab.EXIT_RULES}, "cross": [_t(D1, 11, 0), 102.0]})
    got = lab.evaluate([same_day], {"exits": ["cross"], "stop": "NONE", "hold_days": 3})["trades"][0]
    assert got["reason"] == "MA_CROSS" and "held_days" not in got  # closed on the day: an intraday trade
    stopped = _held_trade(carry={**_held_trade()["carry"], "stop": [_t(D3, 9, 15), 97.5]})
    got = lab.evaluate([stopped], {"exits": [], "stop": "ATR", "hold_days": 3})["trades"][0]
    assert (got["reason"], got["exit_price"], got["held_days"]) == ("HELD_STOP", 97.5, 2)
    # without a stop chosen, the overnight stop is not read
    assert lab.evaluate([stopped], {"exits": [], "stop": "NONE", "hold_days": 3})["trades"][0]["reason"] == "HELD_CLOSE"
    crossed = _held_trade(carry={**_held_trade()["carry"], "cross": [_t(D2, 11, 0), 104.0]})
    got = lab.evaluate([crossed], {"exits": ["cross"], "stop": "NONE", "hold_days": 3})["trades"][0]
    assert (got["reason"], got["held_days"]) == ("HELD_MA_CROSS", 1)


def test_sells_are_never_held_and_a_held_buy_blocks_its_whole_value():
    short = _held_trade(side="SHORT")
    short.pop("carry")
    got = lab.evaluate([short], {"exits": [], "stop": "NONE", "hold_days": 3})
    assert got["trades"][0]["reason"] == "EOD_SQUARE_OFF"
    held = lab.evaluate([_held_trade()], {"exits": [], "stop": "NONE", "hold_days": 2, "margin_pct": 20})
    assert held["capital"]["peak_margin"] == 1000.0  # 10 shares × ₹100, paid in full
    day = lab.evaluate([_held_trade()], {"exits": [], "stop": "NONE", "margin_pct": 20})
    assert day["capital"]["peak_margin"] == 200.0


def test_while_held_the_next_signal_on_the_stock_is_skipped():
    later = _held_trade(entry_ts=_t(D2, 10, 0), day=D2.isoformat(), carry={"closes": [], "stop": None, "cross": None})
    got = lab.evaluate([_held_trade(), later], {"exits": [], "stop": "NONE", "hold_days": 2})
    assert got["totals"]["trades"] == 1 and got["skipped"]["in_position"] == 1


def test_analyze_stock_answers_the_later_days_for_a_buy():
    tape = pd.DataFrame(_tape().to_dict("records") + _day(D3, _trend))
    trades, _ = lab.analyze_stock("TEST", tape, _cfg(), [D1])
    buys = [t for t in trades if t["side"] == "LONG"]
    assert buys and all("carry" not in t for t in trades if t["side"] == "SHORT")
    closes = buys[0]["carry"]["closes"]
    assert [_hhmm(c[0] - 60) for c in closes] == ["15:29", "15:29"]  # D2's and D3's last minute
    assert all(c[0] > buys[0]["square"][0] for c in closes)
    # the days after the run never become base trades
    assert {t["day"] for t in trades} == {D1.isoformat()}


def test_the_search_tries_each_hold_length():
    trades = [_held_trade()] * 1
    names = [(k, n) for k, n, _ in lab._toggles(lab.clean_choice({"exits": [], "stop": "NONE"}))]
    assert [n for k, n in names if k == "hold"] == ["1", "2", "3", "5", "10"]
    assert lab.rule_label("hold", "3") == "Hold 3 days (delivery)"
    # a run read before has no later days' answers: left out of the search
    old = [{k: v for k, v in _held_trade().items() if k != "carry"}]
    assert "hold" in lab.missing_rules(old) and "hold" not in lab.missing_rules(trades)
    assert not any(k == "hold" for k, _, _ in lab._toggles(lab.clean_choice({}), set(lab.missing_rules(old))))


def test_a_run_reads_candles_past_its_last_day():
    assert lab.hold_tape_end(D1, today=dt.date(2026, 12, 25)) == D1 + dt.timedelta(days=lab.HOLD_TAPE_DAYS)
    assert lab.hold_tape_end(D1, today=D2) == D2
    assert lab.hold_tape_end(D2, today=D0) == D2


def test_the_later_days_are_added_and_a_failed_read_keeps_the_run_as_it_was(monkeypatch, tmp_path):
    import asyncio

    run_days = pd.DataFrame(_tape().to_dict("records"))
    after = pd.DataFrame(_day(D3, _trend))
    calls = []

    async def fake_load(name, first, last, fetch, today=None):
        calls.append((first, last))
        if fetch == "fail":
            raise RuntimeError("Groww said no")
        return after

    monkeypatch.setattr(lab, "load_tape", fake_load)
    monkeypatch.setattr(lab, "hold_tape_end", lambda last, today=None: last + dt.timedelta(days=3))
    got = asyncio.run(lab.with_later_days(run_days, "TEST", D2, "ok"))
    assert len(got) == len(run_days) + len(after) and calls[-1] == (D3, D2 + dt.timedelta(days=3))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path))
    kept = asyncio.run(lab.with_later_days(run_days, "TEST", D2, "fail"))
    assert kept is run_days  # nothing cached after the run: its own days as they were
    # the days already cached still count when Groww cannot send the rest
    lab._write_day(lab._cache_file("TEST", D3), after)
    monkeypatch.setattr(lab.session_clock, "local_date", lambda ts: D4 + dt.timedelta(days=5))
    got = asyncio.run(lab.with_later_days(run_days, "TEST", D2, "fail"))
    assert len(got) == len(run_days) + len(after)
