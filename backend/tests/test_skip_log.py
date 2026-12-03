"""Missed entries of a backtest (skip_log.py): what the bot did not take, and why."""
from __future__ import annotations

import asyncio
import datetime as dt

import pandas as pd
import pytest

import skip_log
from tests.test_gap_mode import _day

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAY = dt.date(2026, 9, 28)
T0 = int(dt.datetime.combine(DAY, dt.time(10, 0), tzinfo=IST).timestamp())


def test_reasons_are_sorted_into_plain_groups():
    got = skip_log.reasons_of(
        "VWAP: 101.20 is below 102.00; RSI 75.0 is outside 40–70; Cumulative delta +1,200 has not risen since 09:40 (-50); "
        "Fresh trend: no SMA cross to this side in the last 3 candles; SMA gap +0.050% is not wider than +0.060%; "
        "volume 1.1× usual, needs 1.5×; volume 900 is below 1× the 20-candle average 1000"
    )
    assert [r["code"] for r in got] == ["vwap", "rsi", "cvd", "fresh", "volume"]
    assert got[3]["detail"].endswith("needs 1.5×"), "the fresh-trend check's own parts stay with it"
    assert [r["code"] for r in skip_log.reasons_of("no new entries after 15:00 IST")] == ["cutoff"]
    assert [r["code"] for r in skip_log.reasons_of("ADX below 20")] == ["adx"]
    assert [r["code"] for r in skip_log.reasons_of(
        "Wallet is locked: ACME x100 needs ₹20,000 margin and only ₹5,000 is free. No loan taken")] == ["wallet"]
    assert [r["code"] for r in skip_log.reasons_of("ACME has had its 3 trade(s) today (per-stock cap)")] == ["stock_cap"]
    assert [r["code"] for r in skip_log.reasons_of("order-flow check: buyers waiting 40%, needs 60% ✗")] == ["order_flow"]
    assert [r["code"] for r in skip_log.reasons_of("something new")] == ["other"]


def test_refusals_are_told_from_entries():
    assert skip_log.refusal("BULLISH", "BULLISH ignored — VWAP: a is below b") == ("VWAP: a is below b", False)
    assert skip_log.refusal("BEARISH", "closed on BEARISH — ADX filter blocked the reverse")[1] is True
    assert skip_log.refusal("BULLISH", "blocked — Wallet is locked: …")[0].startswith("Wallet")
    assert skip_log.refusal("BULLISH", "opened LONG") is None
    assert skip_log.refusal("BULLISH", "already LONG") is None


def test_the_same_miss_asked_again_is_one_and_an_entry_later_marks_it():
    book = skip_log.Book()
    for i in range(3):  # asked on three candles in a row for the same reason
        book.note("acme", "LONG", "STACK_WIDEN", 100.0, T0 + 300 * i, "VWAP: 100.00 is below 101.00")
    assert len(book.rows) == 1 and book.rows[0]["asks"] == 3 and book.rows[0]["last_ts"] == T0 + 600
    book.note("ACME", "LONG", "STACK_WIDEN", 100.5, T0 + 900, "RSI 75.0 is outside 40–70")  # another reason: a new miss
    book.note("ACME", "SHORT", "SMA_CROSS", 100.5, T0 + 900, "RSI 20.0 is outside 30–60")
    assert len(book.rows) == 3
    book.entered("ACME", "LONG", T0 + 1200)
    assert [r["entered_ts"] for r in book.rows] == [None, T0 + 1200, None]
    # After the entry a new refusal is a new miss, not the old one again.
    book.note("ACME", "LONG", "STACK_WIDEN", 101.0, T0 + 1500, "RSI 76.0 is outside 40–70")
    assert len(book.rows) == 4


def test_the_move_after_a_miss_is_signed_the_trades_way():
    rows = [{"ts": T0 + 60 * i, "open": 100 + i, "high": 100.5 + i, "low": 99.5 + i, "close": 100 + i} for i in range(1, 11)]
    tape = pd.DataFrame(rows)
    long_ = skip_log.outcome({"ts": T0, "price": 100.0, "side": "LONG"}, tape)
    short = skip_log.outcome({"ts": T0, "price": 100.0, "side": "SHORT"}, tape)
    assert long_["end_pct"] == 10.0 and long_["best_pct"] == 10.5 and long_["worst_pct"] == 0.5
    assert short["end_pct"] == -10.0 and short["best_pct"] == -0.5 and short["worst_pct"] == -10.5
    assert skip_log.outcome({"ts": T0 + 10_000, "price": 100.0, "side": "LONG"}, tape) is None


def test_saved_rows_are_added_up_by_reason_stock_and_time(tmp_path, monkeypatch):
    monkeypatch.setenv("SKIP_LOG_FILE", str(tmp_path / "skips.db"))
    book = skip_log.Book()
    book.note("AAA", "LONG", "SMA_CROSS", 100.0, T0, "VWAP: 100 is below 101; RSI 75.0 is outside 40–70")
    book.note("AAA", "SHORT", "SMA_CROSS", 100.0, T0 + 1800, "VWAP: 100 is above 99")
    book.note("BBB", "LONG", "SMA_CROSS", 50.0, T0 + 2400, "Wallet is locked: BBB x10 needs more")
    book.entered("AAA", "SHORT", T0 + 2100)
    rows = [dict(r, after={"end_pct": 1.0 if r["symbol"] == "AAA" else -1.0, "best_pct": 2.0, "worst_pct": -1.0})
            for r in book.rows]
    assert skip_log.save(7, 1, rows) == 3 and skip_log.save(7, 1, rows) == 3, "saving again replaces, never doubles"
    out = skip_log.analyze(skip_log.for_run(7), trades=4)
    assert out["total"]["missed"] == 3 and out["total"]["never"] == 2 and out["total"]["later"] == 1
    by = {r["code"]: r for r in out["reasons"]}
    assert by["vwap"]["missed"] == 2 and by["vwap"]["alone"] == 1 and by["vwap"]["alone_never"] == 0
    assert by["rsi"]["alone"] == 0 and by["wallet"]["alone_never"] == 1 and by["wallet"]["paid_pct"] == 0.0
    assert by["vwap"]["paid_pct"] == 100.0
    assert [s["name"] for s in out["stocks"]] == ["AAA", "BBB"] and out["stocks"][0]["top_reason"] == "VWAP"
    assert [h["name"] for h in out["hours"]] == ["10:00", "10:30"]
    assert out["rows"][0]["at"] == "10:00" and out["days"][0]["name"] == DAY.isoformat()
    assert "7 times" in out["answer"][0]
    assert skip_log.delete_run(7, [DAY.isoformat()]) == 3 and skip_log.for_run(7) == []
    assert "No missed entries" in skip_log.analyze([], 0)["answer"][0]


@pytest.mark.asyncio
async def test_a_backtest_keeps_what_its_entry_checks_refused(monkeypatch, tmp_path):
    import replay as replay_mod
    from replay import ReplaySession

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    monkeypatch.setenv("SKIP_LOG_FILE", str(tmp_path / "skips.db"))
    import database

    database.reset_engine()
    database.init_db()
    days = (dt.date(2026, 9, 25), DAY)
    flat = lambda i, p: 1000.0 + (0.02 if i % 2 else -0.02)  # noqa: E731
    wave = lambda i, p: 1000.0 + 3.0 * ((i // 12) % 2)  # noqa: E731 - crosses all day

    async def fake_fetch(broker, symbol, start, end):  # noqa: ARG001
        return pd.DataFrame(_day(days[0], flat) + _day(days[1], wave))

    monkeypatch.setattr(replay_mod, "fetch_frame", fake_fetch)
    monkeypatch.setattr(replay_mod, "SESSION_END", dt.time(11, 0))
    monkeypatch.setattr(replay_mod, "STEP_SECONDS", 60)
    monkeypatch.setattr(replay_mod, "CPU_SHARE", 1000.0)
    monkeypatch.setattr(replay_mod, "LOOP_SECONDS", 0.01)
    from models import BotConfig

    with database.session_factory()() as db:
        row = db.get(BotConfig, 1)
        row.use_adx_filter, row.adx_threshold = True, 99.0  # an ADX floor no wave reaches: every cross is refused
        db.commit()
    session = ReplaySession()
    await session.begin(object(), ["AAA"], DAY, dt.time(9, 30), 1_000_000, end_day=DAY, settings={"qty": 10})
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("FINISHED", "ERROR"):
            break
    assert session.status == "FINISHED", session.error
    for _ in range(40):
        if skip_log.for_run(session.run_id):
            break
        await asyncio.sleep(0.05)
    rows = skip_log.for_run(session.run_id)
    assert rows and all(r["symbol"] == "AAA" and [x["code"] for x in r["reasons"]] == ["adx"] for r in rows)
    assert all(r["entered_ts"] is None and r["price"] for r in rows)
    out = skip_log.analyze(rows, 0)
    assert out["reasons"][0]["code"] == "adx" and out["reasons"][0]["alone"] == len(rows)
    database.reset_engine()


def test_a_live_book_starts_each_day_fresh_and_is_saved_per_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("SKIP_LOG_FILE", str(tmp_path / "skips.db"))
    book = skip_log.Book()
    book.note("AAA", "LONG", "SMA_CROSS", 100.0, T0, "VWAP: 100 is below 101", mode="LIVE")
    book.note("BBB", "LONG", "SMA_CROSS", 100.0, T0 + 60, "RSI 75.0 is outside 40–70", mode="PAPER")
    assert book.day == DAY.isoformat() and len(book.rows) == 2
    assert skip_log.save_live(2, book) == 2
    assert [r["symbol"] for r in skip_log.for_day(skip_log.live_key(2, "LIVE"), DAY.isoformat())] == ["AAA"]
    assert [r["symbol"] for r in skip_log.for_day(skip_log.live_key(2, "PAPER"), DAY.isoformat())] == ["BBB"]
    assert skip_log.live_key(2, "LIVE") != skip_log.live_key(3, "LIVE") < 0
    assert skip_log.live_days(skip_log.live_key(2, "LIVE")) == [DAY.isoformat()]
    book.note("CCC", "SHORT", "SMA_CROSS", 50.0, T0 + 86400, "ADX below 20", mode="LIVE")  # the next day
    assert [r["symbol"] for r in book.rows] == ["CCC"]


def test_api_lists_a_live_desks_missed_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("SKIP_LOG_FILE", str(tmp_path / "skips.db"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main

    with TestClient(main.app) as client:
        main.engine.skips.note("ACME", "LONG", "SMA_CROSS", 100.0, T0, "VWAP: 100 is below 101", mode="PAPER")
        got = client.get(f"/api/skips?desk=1&day={DAY.isoformat()}").json()
        assert got["mode"] == "PAPER" and got["total"]["missed"] == 1 and got["reasons"][0]["code"] == "vwap"
        assert got["saved_days"] == [DAY.isoformat()]
        assert client.get(f"/api/skips?desk=1&day={DAY.isoformat()}&mode=LIVE").json()["total"]["missed"] == 0
        assert client.get("/api/skips?desk=9").status_code == 422
    database.reset_engine()


def test_each_reason_carries_what_it_got_and_needed():
    """Owner's request: the list said only the needed number ("needs 60%"); each reason now also gives what it got."""
    from skip_log import analyze, measures

    assert measures("density", "density 27% is below 30%") == [
        {"name": "Density", "got": 27.0, "need": 30.0, "unit": "%", "got_text": "27%", "need_text": "≥ 30%"}]
    both = measures("order_flow", "order-flow check: executed buyers 45% (09:40–09:45), needs 60% ✗; "
                                  "waiting sellers 52% (read 09:41), needs 60% ✗")
    assert [(m["name"], m["got"], m["need"]) for m in both] == [("Executed share", 45.0, 60.0), ("Waiting share", 52.0, 60.0)]
    none = measures("order_flow", "order-flow check: waiting: no Most active read in the last 20 min, needs 60% ✗")
    assert none[0]["got"] is None and none[0]["got_text"] == "no reading" and none[0]["need"] == 60.0
    assert measures("vwap", "VWAP: 876.30 is above 876.24")[0]["need_text"] == "below VWAP"
    assert measures("cvd", "Cumulative delta +1,163,824 has not fallen since 5 candles (+24,893)")[0]["got"] == 24893.0
    assert measures("supertrend", "Supertrend is down") == []
    row = {"symbol": "X", "side": "LONG", "ts": 1_764_000_000, "day": "2025-11-24", "reasons": [{"code": "density", "label": "Candle density",
                                                                          "detail": "density 16% is below 30%"}]}
    out = analyze([row])
    assert out["rows"][0]["reasons"][0]["measures"][0]["got"] == 16.0
