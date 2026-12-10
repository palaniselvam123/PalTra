"""trade_curve: each trade's P&L through its life, for the blotter's small line graph (display only)."""
import datetime as dt
from types import SimpleNamespace

import pandas as pd

import open_pnl_log
import trade_curve
from groww_client import IST

DAY = dt.date(2026, 12, 10)


def _at(hh: int, mm: int) -> dt.datetime:
    return dt.datetime(DAY.year, DAY.month, DAY.day, hh, mm, tzinfo=IST)


def _sample(*held) -> dict:
    stocks = [{"symbol": s, "side": side, "qty": 100, "entry": entry, "ltp": None, "gross": g, "net": g} for s, side, entry, g in held]
    total = round(sum(h[3] for h in held), 2)
    return {"gross": total, "net": total, "held": len(stocks), "stocks": stocks}


def _trade(**kw):
    base = dict(id=1, symbol="AMBER", direction="SHORT", qty=100, entry_price=6855.0, mode="REPLAY", run_id=7, bot=1,
                entry_time=dt.datetime(2026, 12, 10, 12, 20), exit_time=dt.datetime(2026, 12, 10, 12, 25),
                gross_pnl=350.0)
    base.update(kw)
    return SimpleNamespace(**base)


def test_a_replay_trade_reads_its_minutes_from_the_run_log(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "open_pnl.db"))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    open_pnl_log.save_replay(7, 1, [
        (_at(12, 20), _sample(("AMBER", "SHORT", 6855.0, -40.0))),
        (_at(12, 21), _sample(("AMBER", "SHORT", 6855.0, -450.0), ("SYRMA", "SHORT", 1656.4, 90.0))),
        (_at(12, 22), _sample(("AMBER", "SHORT", 6855.0, 120.0))),
        (_at(12, 23), _sample(("AMBER", "SHORT", 6855.0, 5000.0))),
        (_at(12, 24), _sample(("AMBER", "SHORT", 6855.0, 900.0))),
        # Reversed at the exit minute: the new long is another trade.
        (_at(12, 25), _sample(("AMBER", "LONG", 6851.5, -10.0))),
    ])
    got = trade_curve.curves([_trade()])[1]
    assert got["src"] == "log" and got["open"] is False
    assert got["pts"] == [["12:20", 0.0], ["12:21", -450.0], ["12:22", 120.0], ["12:23", 5000.0], ["12:24", 900.0],
                          ["12:25", 350.0]]


def test_a_market_day_trade_reads_its_desk_and_mode_and_an_open_trade_has_no_end(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "open_pnl.db"))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    open_pnl_log.save(_at(10, 1), [("2", "PAPER", _sample(("SBIN", "LONG", 800.0, 50.0))),
                                   ("1", "PAPER", _sample(("SBIN", "LONG", 800.0, 999.0)))])
    open_pnl_log.save(_at(10, 2), [("2", "PAPER", _sample(("SBIN", "LONG", 800.0, 80.0)))])
    trade = _trade(id=5, symbol="SBIN", direction="LONG", entry_price=800.0, mode="PAPER", run_id=None, bot=2,
                   entry_time=dt.datetime(2026, 12, 10, 10, 0), exit_time=None, gross_pnl=None)
    got = trade_curve.curves([trade])[5]
    assert got["src"] == "log" and got["open"] is True
    assert got["pts"] == [["10:00", 0.0], ["10:01", 50.0], ["10:02", 80.0]]  # bot 1's SBIN is not this trade
    # A LIVE trade of the same desk and minutes reads only LIVE rows (none here).
    live = _trade(id=6, symbol="SBIN", direction="LONG", entry_price=800.0, mode="LIVE", run_id=None, bot=2,
                  entry_time=dt.datetime(2026, 12, 10, 10, 0), exit_time=dt.datetime(2026, 12, 10, 10, 3), gross_pnl=20.0)
    assert trade_curve.curves([live])[6] == {"pts": [["10:00", 0.0], ["10:03", 20.0]], "src": "ends", "open": False}


def test_without_a_log_the_candle_cache_draws_the_line(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "open_pnl.db"))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    import strategy_lab

    t0 = int(_at(12, 20).timestamp())
    closes = [6850.0, 6860.0, 6840.0, 6845.0, 6830.0]
    tape = pd.DataFrame({"ts": [t0 + 60 * i for i in range(5)], "open": closes, "high": closes, "low": closes,
                         "close": closes, "volume": [1000] * 5})
    strategy_lab._write_day(strategy_lab._cache_file("AMBER", DAY), tape)
    got = trade_curve.curves([_trade(run_id=99)])[1]
    assert got["src"] == "candles"
    # A short: (fill − close) × 100 at each close before the 12:25 exit, then the booked P&L.
    assert got["pts"] == [["12:20", 0.0], ["12:21", 500.0], ["12:22", -500.0], ["12:23", 1500.0], ["12:24", 1000.0],
                          ["12:25", 350.0]]


def test_today_falls_back_to_the_bots_tape_and_long_lines_are_thinned(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "open_pnl.db"))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    t0 = int(_at(9, 20).timestamp())
    closes = [100.0 + (i % 7) for i in range(300)]
    closes[150] = 150.0  # one spike must survive the thinning
    tape = pd.DataFrame({"ts": [t0 + 60 * i for i in range(300)], "close": closes})
    trade = _trade(id=9, symbol="ITC", direction="LONG", entry_price=100.0, qty=10, mode="PAPER", run_id=None, bot=1,
                   entry_time=dt.datetime(2026, 12, 10, 9, 20), exit_time=None, gross_pnl=None)
    got = trade_curve.curves([trade], tape_for=lambda sym, mode: tape if sym == "ITC" else None)[9]
    assert got["src"] == "candles" and got["open"] is True
    assert len(got["pts"]) <= 2 * trade_curve.BUCKETS + 2
    assert max(v for _, v in got["pts"]) == 500.0 and got["pts"][0] == ["09:20", 0.0]


def test_the_route_answers_by_trade_id(tmp_path, monkeypatch):
    monkeypatch.setenv("OPEN_PNL_FILE", str(tmp_path / "open_pnl.db"))
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("TRADING_MODE", "PAPER")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("PALTRA_ROLE", raising=False)
    from fastapi.testclient import TestClient

    from config import get_settings

    get_settings.cache_clear()
    import database

    database.reset_engine()
    database.init_db()
    from main import app
    from models import TradeLog

    try:
        with database.session_factory()() as db:
            row = TradeLog(date="2026-12-10", symbol="AMBER", direction="SHORT", qty=100, entry_price=6855.0,
                           ma_cross_price=6855.0, atr_at_entry=5.0, sl_trigger_price=6900.0, mode="REPLAY", run_id=7,
                           bot=1, entry_time=dt.datetime(2026, 12, 10, 12, 20), exit_time=dt.datetime(2026, 12, 10, 12, 25),
                           exit_price=6851.5, gross_pnl=350.0, net_pnl=300.0)
            db.add(row)
            db.commit()
            tid = row.id
        open_pnl_log.save_replay(7, 1, [(_at(12, 22), _sample(("AMBER", "SHORT", 6855.0, 120.0)))])
        with TestClient(app) as client:
            body = client.get(f"/api/trades/curves?ids={tid},abc,{tid}").json()
            assert body["curves"][str(tid)]["pts"] == [["12:20", 0.0], ["12:22", 120.0], ["12:25", 350.0]]
            assert client.get("/api/trades/curves").json() == {"curves": {}}
    finally:
        database.reset_engine()
        get_settings.cache_clear()
