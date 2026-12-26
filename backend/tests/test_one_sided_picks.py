"""One-sided backtest (one_sided_picks.py): each day's stocks that went one-sided in the saved Most active scans,
traded from the minute after that read, armed for the bot's own signal or entered at once with / against the orders.
Practice money, no network, no order."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
import one_sided_picks
import replay
import run_source
import scalp_picks
from tests.test_cross_picks import _day_rows

Rule = one_sided_picks.OneSidedRule
DAY = "2026-11-20"


def _row(symbol, ltp=100.0, buy=500, sell=500, up=None, down=None, value_cr=10.0, read=None):
    out = {"symbol": symbol, "ltp": ltp, "buy_qty": buy, "sell_qty": sell, "upper_circuit": up, "lower_circuit": down,
           "value_cr": value_cr}
    if read:
        out["read_at"] = f"{DAY}T{read}+05:30"
    return out


def _scan(clock, rows):
    return {"as_of": f"{DAY}T{clock}+05:30", "rows": rows}


def _moving(scans):
    """Add a stock whose price moves in every scan, so the day does not read as a holiday (frozen)."""
    for i, s in enumerate(scans):
        s["rows"] = s["rows"] + [_row(f"MOVE{j}", ltp=100.0 + i + j) for j in range(5)]
    return scans


def test_first_one_sided_read_is_the_pick_and_trades_from_the_minute_after():
    scans = _moving([
        _scan("09:40:00", [_row("AAA"), _row("BBB", buy=50, sell=950)]),
        _scan("09:50:00", [_row("AAA", ltp=110.0, buy=9000, sell=0, up=110.0, read="09:51:30"), _row("BBB", buy=50, sell=950)]),
        _scan("10:00:00", [_row("AAA", ltp=110.0, buy=9000, sell=0, up=110.0)]),
    ])
    picks, note = one_sided_picks.choose_for_day(scans, Rule())
    assert [(p["symbol"], p["at"], p["kind"], p["side"]) for p in picks] == [
        ("BBB", "09:41", "HEAVY_SELL", "SHORT"), ("AAA", "09:52", "LOCKED_UP", "LONG")]
    assert "2 stock(s)" in note and picks[0]["source"] == one_sided_picks.SOURCE_LABEL
    # The other way round (a fade of the crowd), and only the buyers' side.
    fade, _ = one_sided_picks.choose_for_day(scans, Rule(enter="AGAINST", side="BUY"))
    assert [(p["symbol"], p["side"], p["orders"]) for p in fade] == [("AAA", "SHORT", "BUY")]


@pytest.mark.parametrize("change, left", [
    ({"groups": ["LOCKED_UP"]}, ["AAA"]),
    ({"min_value_cr": 50}, ["AAA"]),
    ({"price_max": 105}, ["BBB"]),
    ({"pick_time": dt.time(9, 45)}, ["AAA"]),
    ({"last": dt.time(9, 45)}, ["BBB"]),
    ({"top_n": 1}, ["BBB"]),
])
def test_filters(change, left):
    scans = _moving([
        _scan("09:40:00", [_row("BBB", buy=50, sell=950, value_cr=5.0)]),
        _scan("09:50:00", [_row("AAA", ltp=110.0, buy=9000, sell=0, up=110.0, value_cr=80.0)]),
    ])
    picks, _ = one_sided_picks.choose_for_day(scans, Rule(**change))
    assert [p["symbol"] for p in picks] == left


def test_a_holiday_and_scans_outside_the_session_give_no_picks():
    frozen = [_scan(f"{h}:00:00", [_row(f"S{i}", buy=950, sell=50) for i in range(10)]) for h in ("10", "11", "12")]
    picks, note = one_sided_picks.choose_for_day(frozen, Rule())
    assert picks == [] and "closed" in note
    evening = [_scan("18:00:00", [_row("AAA", buy=950, sell=50)])]
    assert one_sided_picks.choose_for_day(evening, Rule())[0] == []


def test_the_rule_survives_the_run_row_and_the_source_is_named():
    rule = Rule(pick_time=dt.time(9, 30), last=dt.time(13, 0), groups=["LOCKED_UP", "HEAVY_SELL"], side="SELL", heavy=85,
                near=1.5, top_n=4, qty=50, min_value_cr=20, price_min=100, price_max=900, enter="AGAINST",
                until=dt.time(15, 0), chosen={DAY: [{"symbol": "AAA", "at": "10:00", "side": "LONG"}]}, notes={DAY: "x"})
    back = scalp_picks.rule_from_dict(json.loads(json.dumps(rule.as_dict())))
    assert back.as_dict() == rule.as_dict()
    assert run_source.describe({"scalp_pick": rule.as_dict()})["label"] == "One-sided picks"
    assert replay.pick_sources(rule, rule.chosen[DAY]) == {"AAA": one_sided_picks.SOURCE_LABEL}
    assert one_sided_picks.orders_on_arm(rule, rule.chosen[DAY]) == {"AAA": ("LONG", "ONE_SIDED_FADE")}
    assert one_sided_picks.orders_on_arm(Rule(), rule.chosen[DAY]) == {}


@pytest.mark.asyncio
async def test_enter_at_once_orders_each_stock_at_its_own_minute(monkeypatch, tmp_path):
    import database
    import replay as replay_mod
    from database import session_factory
    from models import ReplayRun, TradeLog
    from replay import ReplaySession

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    database.reset_engine()
    database.init_db()
    before, day = dt.date(2026, 9, 25), dt.date(2026, 9, 28)

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        rise = lambda i: 1000.0 + 0.05 * i  # noqa: E731 - a steady rise: no SMA cross all day
        return pd.DataFrame(_day_rows(before, rise) + _day_rows(day, lambda i: 1020.0 + 0.05 * i))

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(12, 0))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)
    picks = [{"symbol": "AAA", "at": "10:00", "side": "LONG"}, {"symbol": "BBB", "at": "11:00", "side": "SHORT"}]
    session = ReplaySession()
    await session.begin(object(), ["AAA", "BBB", "CCC"], day, dt.time(9, 30), 1_000_000, end_day=day,
                        settings={"qty": 10}, rule=Rule(qty=7, enter="WITH", chosen={day.isoformat(): picks}))
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    with session_factory()() as s:
        run = s.get(ReplayRun, session.run_id)
        assert json.loads(run.settings)["scalp_pick"]["kind"] == "ONESIDED"
        trades = s.query(TradeLog).filter(TradeLog.run_id == run.id).order_by(TradeLog.entry_time).all()
    got = [(t.symbol, t.direction, t.entry_reason, t.entry_time.strftime("%H:%M")) for t in trades]
    assert got[0][:3] == ("AAA", "LONG", "ONE_SIDED") and "10:00" <= got[0][3] <= "10:02"
    assert got[1][:3] == ("BBB", "SHORT", "ONE_SIDED") and "11:00" <= got[1][3] <= "11:02"
    assert all(t.qty == 7 for t in trades)
    assert "CCC" not in {t.symbol for t in trades}
    database.reset_engine()


def test_api_refusals_and_what_it_starts(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("SCAN_HISTORY_FILE", str(tmp_path / "h.db"))
    import database
    import scan_history

    database.reset_engine()
    database.init_db()
    started = []

    async def fake_start(bot, names, day, end_day, *a, **k):
        started.append((bot, names, k["rule"]))
        return {"status": "LOADING"}

    monkeypatch.setattr(main, "_start_trend_picks", fake_start)
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda: None)
    body = {"date": DAY, "end_date": DAY}
    with TestClient(main.app) as client:
        post = lambda **k: client.post("/api/replay/one-sided", json={**body, **k})  # noqa: E731
        assert post().status_code == 400  # no saved scans
        assert post(first="11:00", last="10:00").status_code == 400
        for scan in _moving([_scan("09:40:00", [_row("BBB", buy=50, sell=950)]),
                             _scan("09:50:00", [_row("AAA", ltp=110.0, buy=9000, sell=0, up=110.0)])]):
            assert scan_history.save("active", scan)
        got = post(enter="WITH", bot=2)
        assert got.status_code == 200, got.text
        assert got.json()["days_with_picks"] == 1
        bot, names, rule = started[-1]
        assert bot == 2 and names == ["BBB", "AAA"] and rule.enter == "WITH"
        assert post(groups=["NEAR_UP"]).status_code == 400  # nothing in that group
    assert main._queue_route_model("/api/replay/one-sided") is main.OneSidedPickStart
    database.reset_engine()
