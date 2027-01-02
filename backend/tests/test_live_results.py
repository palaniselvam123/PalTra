"""The backtest tools on a bot's real days (live_book.py, owner's request): the Live results list, the run detail, the
Analysis page, missed entries, notes, best stocks, and playing the days again. Nothing here orders."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import pytest
from fastapi import HTTPException

import live_book

D1, D2 = "2026-11-16", "2026-11-17"   # Mon, Tue
SNAP = {"entry_mode": "COLOUR", "pattern_tf": 5, "sma_fast": 9, "sma_slow": 21, "stop_type": "ATR", "use_vwap": True}


@pytest.fixture
def db(tmp_path, monkeypatch):
    for name, file in (("SMA_DATABASE_URL", None), ("OPEN_PNL_FILE", "pnl.db"), ("SCAN_HISTORY_FILE", "scans.db"),
                       ("SKIP_LOG_FILE", "skips.db"), ("LIVE_NOTES_FILE", "notes.json")):
        monkeypatch.setenv(name, f"sqlite:///{tmp_path}/d.db" if file is None else f"{tmp_path}/{file}")
    import database
    import run_analysis
    from models import TradeLog

    run_analysis._CACHE.clear()
    run_analysis._NO_LOG.clear()
    database.reset_engine()
    database.init_db()

    def row(day, symbol, pnl, qty=10, bot=1, mode="LIVE", snap=SNAP, at="09:45", price=100.0):
        t = dt.datetime.fromisoformat(f"{day}T{at}")
        return TradeLog(date=day, symbol=symbol, direction="LONG", qty=qty, entry_time=t, entry_price=price,
                        ma_cross_price=price, atr_at_entry=1.0, sl_trigger_price=99.0, exit_time=t + dt.timedelta(minutes=20),
                        exit_price=price + pnl / qty, exit_reason="COLOUR_TURN", gross_pnl=pnl, brokerage_and_taxes=5.0,
                        net_pnl=pnl - 5, entry_reason="CANDLE_COLOUR", strategy=json.dumps({**snap, "qty": qty}), mode=mode, bot=bot)

    with database.session_factory()() as s:
        s.add(row(D1, "TCS", 100.0))
        s.add(row(D1, "INFY", -40.0, bot=None))                                  # an old row is Bot 1's
        s.add(row(D2, "TCS", 30.0))
        s.add(row(D2, "BOSCHLTD", 60.0, qty=2, snap={**SNAP, "stop_type": "TSL"}))  # its own stop and quantity
        s.add(row(D1, "SBIN", 500.0, bot=2))
        s.add(row(D1, "SBIN", 999.0, mode="PAPER"))                              # never in the live book
        s.commit()
    import open_pnl_log as log

    with log._lock, log._connect() as con:
        for day, desk, mode, line in (
            (D1, "1", "LIVE", [("09:46", 20, 0), ("10:00", 150, 0), ("10:10", 0, 60)]),
            (D1, "2", "LIVE", [("09:50", 100, 0), ("10:05", 0, 500)]),
            (D2, "1", "LIVE", [("09:50", -50, 0), ("10:05", 0, 90)]),
            (D2, "2", "PAPER", [("09:50", 7000, 0)]),                            # Bot 2 was in PAPER that day
        ):
            for minute, open_, closed in line:
                con.execute("INSERT INTO open_pnl (day, minute, desk, mode, gross, net, held, stocks, closed_gross, closed_net)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?)", (day, f"{day}T{minute}", desk, mode, open_, open_, 1, "[]", closed, closed - 5))
        con.commit()
    yield database
    run_analysis._CACHE.clear()
    database.reset_engine()


def test_the_list_per_day_week_and_all_bots(db):
    days = live_book.listing(1, "LIVE")
    assert [(r["start_date"], r["totals"]["gross"], r["totals"]["trades"]) for r in days] == [(D2, 90.0, 2), (D1, 60.0, 2)]
    assert days[0]["id"] == live_book.encode(1, "LIVE", D2) and days[0]["status"] == "FINISHED"
    assert days[0]["quantities"] and days[0]["source"]["label"] == "NSE live"
    week = live_book.listing(1, "LIVE", by="week")
    assert len(week) == 1 and week[0]["totals"]["gross"] == 150.0 and week[0]["days_done"] == 2
    every = live_book.listing(0, "LIVE", by="range", start=D1, end=D2)[0]
    assert every["totals"]["gross"] == 650.0 and every["settings"]["bot_name"].startswith("All bots NSE live")
    assert live_book.listing(1, "PAPER")[0]["totals"]["gross"] == 999.0
    # A week picked by a Tuesday still holds its Monday: the row's id stands for the whole week.
    assert live_book.listing(1, "LIVE", by="week", start=D2)[0]["totals"]["trades"] == 4
    with pytest.raises(ValueError):
        live_book.listing(1, "LIVE", by="range", start="2026-01-01", end=D2)


def test_detail_analysis_and_best_pair_read_the_live_days(db):
    import replay
    import run_analysis

    i = live_book.encode(1, "LIVE", D1, D2)
    run = replay.get_run(i)
    assert [d["date"] for d in run["days"]] == [D1, D2] and run["totals"]["gross"] == 150.0
    assert run["day_swings"][D1]["high"] == 150 and run["day_swings"][D1]["high_at"] == "10:00"
    assert {t["symbol"] for t in replay.run_trades(i)} == {"TCS", "INFY", "BOSCHLTD"}
    out = run_analysis.analyze(i)
    assert [(d["pnl"], d["high"], d["low"]) for d in out["days"]] == [(60, 150, 20), (90, 90, -50)]
    assert run_analysis.square_off(i, "gross", 140, 0, None)["days"][0]["pnl"] == 150
    first = run_analysis.best_pairs([i], "gross")
    assert str(i) in json.dumps(first)
    # Every bot together: Bot 2's line is added minute by minute, and only while it was LIVE.
    both = live_book.curves(live_book.encode(0, "LIVE", D1, D2))
    assert dict((m, g) for m, g, _n in both[D1])["10:00"] == 250 and both[D1][-1][1] == 560
    assert max(g for _m, g, _n in both[D2]) == 90
    assert replay.get_run(-7) is None


def test_notes_and_stars_stay_on_a_live_day(db):
    import replay

    i = live_book.encode(1, "LIVE", D1)
    assert replay.set_run_note(i, " late entries ") == {"id": i, "note": "late entries"}
    replay.set_run_favorite(i, True)
    row = next(r for r in live_book.listing(1, "LIVE") if r["id"] == i)
    assert row["note"] == "late entries" and row["favorite"] is True
    replay.set_run_note(i, "")
    replay.set_run_favorite(i, False)
    assert live_book.notes() == {}
    live_book.notes_path().write_text("{broken")
    with pytest.raises(RuntimeError):                                            # never written over
        replay.set_run_note(i, "x")
    assert replay.delete_run(i) is False


def test_missed_entries_of_the_live_days(db):
    import skip_log

    def miss(day, symbol):
        ts = int(dt.datetime.fromisoformat(f"{day}T10:30+05:30").timestamp())
        return {"ts": ts, "day": day, "symbol": symbol, "side": "LONG", "why": "SMA_CROSS", "price": 100.0, "text": "VWAP",
                "reasons": [{"code": "vwap", "label": "VWAP", "text": "VWAP"}]}

    for bot, mode, day, symbol in ((1, "LIVE", D1, "TCS"), (1, "LIVE", "2026-11-18", "INFY"), (1, "PAPER", D1, "SBIN"), (2, "LIVE", D1, "ITC")):
        skip_log.save(skip_log.live_key(bot, mode), bot, [miss(day, symbol)])
    assert [r["symbol"] for r in live_book.skips(live_book.encode(1, "LIVE", D1, D2))] == ["TCS"]
    assert {r["symbol"] for r in live_book.skips(live_book.encode(0, "LIVE", D1))} == {"TCS", "ITC"}


def test_best_stocks_reads_the_bots_own_trades(db):
    import stock_leaders

    runs = stock_leaders.live_runs("LIVE")
    assert [(r["id"], r["strategy_label"], r["days_done"]) for r in runs] == [(-1, "Bot 1 NSE live", 2), (-2, "Bot 2 NSE live", 1)]
    out = stock_leaders.analyze(runs, stock_leaders.load_live_trades("LIVE", runs))
    tcs = next(r for r in out["rows"] if r["symbol"] == "TCS")
    assert tcs["pnl"] == 130.0 and tcs["days"] == 2
    assert {r["symbol"] for r in out["rows"]} == {"TCS", "INFY", "BOSCHLTD", "SBIN"}


def test_playing_the_days_again_uses_what_the_bot_traded(db, monkeypatch):
    """Bot 1 trades LIVE: its days are played on a PAPER bot's player, with each trade's own settings and the stocks
    armed on Bot 1. No bot's settings are read for the play or changed."""
    import main
    import arm_log
    from strategy_engine import STOCK_FIELDS

    i = live_book.encode(1, "LIVE", D1, D2)
    with db.session_factory()() as s:
        played = live_book.played_settings(s, i, STOCK_FIELDS)
    assert played["qty"] == 10 and played["stock_settings"]["BOSCHLTD"] == {"stop_type": "TSL", "qty": 2}

    got = {}

    class Player:
        status = "IDLE"

        async def begin(self, _broker, symbols, day, start, speed, **kw):
            got.update(symbols=symbols, day=day, speed=speed, **kw)

        def info(self):
            return {"status": "LOADING"}

    modes = {1: "LIVE", 2: "PAPER", 3: "PAPER", 4: "PAPER"}

    class Eng:
        def __init__(self, n):
            self.n = n

        def load_config(self):
            return type("C", (), {"trading_mode": modes[self.n], "max_trades_per_day": 12})()

    monkeypatch.setattr(main, "engine", type("E", (Eng,), {"broker": type("B", (), {"token": "x"})()})(1))
    monkeypatch.setattr(main, "bot_engines", {n: Eng(n) for n in (2, 3, 4)})
    monkeypatch.setattr(main, "_desk_engine", lambda d: Eng(int(d)))
    monkeypatch.setattr(main, "_replay_for", lambda n: Player())
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda: None)
    monkeypatch.setattr(main, "_history_broker", lambda: None)
    monkeypatch.setattr(main.fill_model, "snapshot", lambda symbols=None: None)
    monkeypatch.setattr(arm_log, "windows", lambda cid, day: {"TCS": [(0, 1)], "BOSCHLTD": [(0, 1)], "WIPRO": [(0, 1)]} if cid == 1 else {})
    monkeypatch.setattr(arm_log, "rows", lambda cid, day: [{"symbol": "TCS", "source": "Auto-arm: Most active"}])

    body = main.TuneBacktest(changes={})
    out = asyncio.run(main.replay_run_tune_backtest(i, body))
    assert out["bot"] == 2 and got["bot"] == 2                                   # Bot 1 is LIVE: never its player
    st = got["settings"]
    assert got["symbols"] == ["BOSCHLTD", "TCS", "WIPRO"] and got["end_day"] == dt.date(2026, 11, 17)
    assert st["armed_of"] == "1" and st["as_armed"] and st["entry_mode"] == "COLOUR" and st["day_trade_cap"] == 12
    assert st["stock_settings"]["BOSCHLTD"]["qty"] == 2 and "Most active" in st["trade_sources"]
    assert st["tuned"]["from_run"] == i and "from_run" not in st and st["use_rsi"] is not None
    asyncio.run(main.replay_run_tune_backtest(i, main.TuneBacktest(changes={"use_vwap": False}, bot=3)))
    assert got["bot"] == 3 and got["settings"]["use_vwap"] is False
    with pytest.raises(HTTPException) as e:
        asyncio.run(main.replay_run_tune_backtest(i, main.TuneBacktest(changes={}, bot=1)))
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:                                       # all bots: no one set of settings
        asyncio.run(main.replay_run_tune_backtest(live_book.encode(0, "LIVE", D1), body))
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):                                            # a backtest still needs a change
        asyncio.run(main.replay_run_tune_backtest(5, body))
    assert main._queue_route_model(f"/api/replay/runs/{i}/tune-backtest") is main.TuneBacktest


@pytest.mark.asyncio
async def test_a_live_day_played_again_makes_the_same_trades(monkeypatch, tmp_path):
    """End to end on made-up candles: a day Bot 1 traded, played again on Bot 2's player, gives the same trades, though
    Bot 2's own settings and Trade list are different."""
    import main
    import arm_log
    import replay
    import test_replay_resume as rr
    from models import ArmLog, BotConfig, ReplayRun, TradeLog

    for name, file in (("OPEN_PNL_FILE", "pnl.db"), ("SKIP_LOG_FILE", "s.db"), ("LIVE_NOTES_FILE", "n.json")):
        monkeypatch.setenv(name, f"{tmp_path}/{file}")
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/d.db")
    import database

    database.reset_engine()
    database.init_db()
    rr._fast(monkeypatch)
    with database.session_factory()() as s:
        s.add(ArmLog(at=dt.datetime.combine(rr.MON, dt.time(8, 0)), config_id=1, symbol="TCS", action="ARM", mode="LIVE", source="Manual"))
        s.commit()

    main.ensure_bot_config(2)

    first = replay.ReplaySession()
    await first.begin(object(), ["TCS"], rr.MON, dt.time(9, 15), 1_000_000, end_day=rr.TUE,
                      settings={**main.strategy_defaults(), "qty": 7, "tuned": {"changes": {}}, "bot": 1, "bot_name": "Bot 1"})
    await rr._until(first, lambda: first.status == "FINISHED")
    run_id = first.info()["run_id"]
    await first.stop()
    with database.session_factory()() as s:                     # those trades become Bot 1's real ones
        for t in s.query(TradeLog).filter(TradeLog.run_id == run_id):
            t.mode, t.run_id, t.bot = "LIVE", None, 1
        s.delete(s.get(ReplayRun, run_id))
        s.commit()
        real = [(t.symbol, t.direction, t.qty, t.entry_time, t.exit_time, t.entry_price, t.exit_price) for t in
                s.query(TradeLog).filter(TradeLog.mode == "LIVE").order_by(TradeLog.entry_time)]
    assert real and {r[2] for r in real} == {7}

    player = replay.ReplaySession()
    monkeypatch.setattr(main, "_live_days_player", lambda book, want: (2, player))
    monkeypatch.setattr(main, "_refuse_desk_replay_in_market", lambda: None)
    monkeypatch.setattr(main, "_history_broker", lambda: object())
    monkeypatch.setattr(main.engine.broker, "token", "x")
    monkeypatch.setattr(main, "SPEEDS", (*main.SPEEDS, 1_000_000))
    i = live_book.encode(1, "LIVE", rr.MON.isoformat(), rr.TUE.isoformat())
    await main.replay_run_tune_backtest(i, main.TuneBacktest(changes={}, speed=1_000_000))
    await rr._until(player, lambda: player.status == "FINISHED")
    again = player.info()["run_id"]
    with database.session_factory()() as s:
        got = [(t.symbol, t.direction, t.qty, t.entry_time, t.exit_time, t.entry_price, t.exit_price) for t in
               s.query(TradeLog).filter(TradeLog.run_id == again).order_by(TradeLog.entry_time)]
        assert s.get(BotConfig, 3).qty != 7                      # Bot 2's settings were not written
    assert got == real
    run = replay.get_run(again)
    assert run["source"]["label"] and "played again" in run["note"] and run["from_run"] is None
    await player.stop()
    database.reset_engine()
