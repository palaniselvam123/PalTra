"""Backtests and replays of MCX days (mcx_replay.py): the MCX desk's settings on the stock bots' replay player.

Practice only: fills are local, on simulated MCX sessions here (MCX_FEED=sim), and never an order.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from pathlib import Path

import pytest


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/m.db")
    monkeypatch.setenv("TRADING_MODE", "PAPER")
    monkeypatch.setenv("MCX_FEED", "sim")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    import database

    database.reset_engine()
    database.init_db()
    yield database
    database.reset_engine()


def _past_weekday(back: int = 3) -> dt.date:
    day = dt.date.today() - dt.timedelta(days=back)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return day


def test_an_mcx_day_ends_at_mcx_close_not_1530():
    import mcx_replay
    from groww_client import IST
    from replay import parse_replay_day, session_cut

    summer, winter = dt.date(2026, 7, 15), dt.date(2026, 12, 9)
    assert mcx_replay.close_time(summer) == dt.time(23, 30)
    assert mcx_replay.close_time(winter) == dt.time(23, 55)
    assert session_cut(winter, dt.datetime(2026, 12, 11, 10, 0, tzinfo=IST), mcx_replay.close_time(winter)).time() == dt.time(23, 55)
    # NSE's rule is untouched.
    assert session_cut(winter, dt.datetime(2026, 12, 11, 10, 0, tzinfo=IST)).time() == dt.time(15, 30)
    # At 18:00 the stock day has closed, the MCX day has not.
    evening = dt.datetime(2026, 12, 9, 18, 0, tzinfo=IST)
    assert parse_replay_day("2026-12-09", evening) == winter
    with pytest.raises(ValueError, match="23:55"):
        parse_replay_day("2026-12-09", evening, close=mcx_replay.close_time(winter))
    # Today during the session (where allowed) stops at the last closed minute.
    assert parse_replay_day("2026-12-09", evening, allow_today=True, close=mcx_replay.close_time(winter)) == winter
    assert session_cut(winter, evening, mcx_replay.close_time(winter)).time() == dt.time(17, 59)


def test_start_times_and_commodities_only():
    import mcx_replay

    assert mcx_replay.parse_start("21:30") == dt.time(21, 30)
    assert mcx_replay.parse_start(None) == dt.time(9, 15)
    for bad in ("08:59", "23:40", "x"):
        with pytest.raises(ValueError):
            mcx_replay.parse_start(bad)
    assert mcx_replay.clean_symbols(["goldm", "CRUDEOIL", "GOLDM"]) == ["GOLDM", "CRUDEOIL"]
    with pytest.raises(ValueError, match="not an MCX commodity"):
        mcx_replay.clean_symbols(["TCS"])


@pytest.mark.asyncio
async def test_simulated_candles_cover_the_evening_session(db):
    import mcx_replay
    from groww_client import IST

    day = _past_weekday()
    loader = mcx_replay.Market().begin()
    assert loader.kind == "SIMULATOR"
    frame = await loader.load("GOLDM", day, day)
    times = [dt.datetime.fromtimestamp(int(t), IST).time() for t in frame["ts"]]
    assert min(times) == dt.time(9, 0)
    assert max(times) > dt.time(23, 0)
    # The same run asked again gives the same candles (a resumed run replays the same prices).
    again = await mcx_replay.Market().begin("SIMULATOR").load("GOLDM", day, day)
    assert frame["close"].tolist() == again["close"].tolist()


@pytest.mark.asyncio
async def test_an_evening_replay_trades_in_lots_with_mcx_charges_in_its_own_run(db):
    import mcx_replay
    import paper_wallet
    from app.services.mcx_contracts import SPECS
    from groww_client import IST
    from mcx_engine import ensure_mcx_config, mcx_charges
    from models import ReplayRun, TradeLog
    from replay import ReplaySession

    ensure_mcx_config()
    day = _past_weekday()
    session = ReplaySession(market=mcx_replay.Market(), bot=mcx_replay.BOT, bot_name=mcx_replay.NAME)
    await session.begin(None, ["CRUDEOIL"], day, dt.time(18, 0), 300, settings={"bot": mcx_replay.BOT, "bot_name": "MCX"},
                        bot=mcx_replay.BOT, bot_name="MCX")
    for _ in range(600):
        await asyncio.sleep(0.05)
        if session.status in ("PLAYING", "PAUSED", "ERROR", "FINISHED"):
            break
    assert session.status == "PLAYING", session.error
    info = session.info()
    assert info["market"] == "MCX" and info["feed"] == "SIMULATOR" and info["bot"] == 6
    assert info["session_end"] == f"{mcx_replay.close_time(day):%H:%M}"
    eng = session.engine
    assert isinstance(eng, mcx_replay.McxReplayEngine)
    assert eng.config_id == 7 and not eng.uses_wallet and not eng.day_guard
    # 18:00 is after NSE's close: the MCX engine is still in its session, and a forced order fills in lots.
    assert eng._market_open(eng.feed.clock)
    session.seek("20:00")
    for _ in range(1200):
        await asyncio.sleep(0.05)
        if eng.feed.clock.time() >= dt.time(20, 0):
            break
    assert eng.feed.clock.time() >= dt.time(20, 0)
    if "CRUDEOIL" not in eng.positions or eng.positions.get("CRUDEOIL") is None:
        await eng.force_order("CRUDEOIL")
    session.seek("23:20")
    for _ in range(2400):
        await asyncio.sleep(0.05)
        if session.status == "FINISHED":
            break
        if session.status == "PAUSED":
            session.control("play")
    assert session.status == "FINISHED", session.error
    with db.session_factory()() as s:
        run = s.get(ReplayRun, session.run_id)
        saved = json.loads(run.settings)
        assert saved["market"] == "MCX" and saved["feed"] == "SIMULATOR" and saved["bot"] == 6
        assert "fast_bot" not in saved and "chain" not in saved
        rows = s.query(TradeLog).filter(TradeLog.run_id == run.id).all()
        assert rows, "the forced evening order is in the run"
        lot = SPECS["CRUDEOIL"].multiplier
        for row in rows:
            assert row.mode == "REPLAY" and row.bot == 6
            assert row.qty % lot == 0 and row.qty >= lot
            assert row.exit_time is not None  # squared off by MCX's close at the latest
            assert row.entry_time.time() >= dt.time(18, 0)
            want = mcx_charges(
                row.entry_price if row.direction == "LONG" else row.exit_price,
                row.exit_price if row.direction == "LONG" else row.entry_price,
                row.qty,
            )["total_charges"]
            assert abs((row.gross_pnl - row.net_pnl) - want) < 0.02
        # The stock bots' practice wallet never counts an MCX run.
        clause = paper_wallet._counted(dt.datetime(2000, 1, 1))
        assert s.query(TradeLog).filter(clause).count() == 0
    await session.stop()


def test_the_replay_routes_take_the_mcx_desk_as_bot_6(db, monkeypatch):
    from fastapi.testclient import TestClient
    import main

    monkeypatch.setenv("MCX_BOT", "off")
    with TestClient(main.app) as client:
        assert client.get("/api/replay?bot=6").json()["market"] == "MCX"
        assert client.get("/api/replay?bot=1").json()["market"] is None
        assert client.get("/api/replay?bot=7").status_code == 422
        day = _past_weekday().isoformat()
        bad = client.post("/api/replay/start", json={"date": day, "bot": 6, "symbols": ["TCS"], "speed": 300})
        assert bad.status_code == 400 and "MCX commodity" in bad.json()["detail"]
        late = client.post("/api/replay/start", json={"date": day, "bot": 6, "symbols": ["GOLDM"], "start": "23:50", "speed": 300})
        assert late.status_code == 400
        ok = client.post("/api/replay/start", json={"date": day, "bot": 6, "symbols": ["GOLDM"], "start": "22:30", "speed": 300})
        assert ok.status_code == 200, ok.text
        assert ok.json()["bot"] == 6 and ok.json()["bot_name"] == "MCX"
        assert client.post("/api/replay/control?bot=6", json={"action": "stop"}).status_code == 200


def test_no_order_path_in_the_mcx_replay():
    text = Path(__file__).resolve().parents[1].joinpath("mcx_replay.py").read_text()
    code = "\n".join(line.split("#")[0] for line in text.split('"""')[-1].splitlines())
    assert not re.search(r"place_order|place_entry|place_exit|place_sl|modify_sl|_live_order|confirm_live", code)


def test_the_mcx_chart_draws_past_days(db, monkeypatch):
    from fastapi.testclient import TestClient
    import main

    monkeypatch.setenv("MCX_BOT", "off")
    day = _past_weekday().isoformat()
    with TestClient(main.app) as client:
        got = client.get(f"/api/commodity/history?symbol=GOLDM&start={day}T09:00&end={day}T23:59&interval=15")
        assert got.status_code == 200, got.text
        body = got.json()
        assert body["feed"] == "SIMULATOR" and len(body["candles"]) > 40
        hours = {dt.datetime.fromtimestamp(c["time"], dt.timezone(dt.timedelta(hours=5, minutes=30))).hour for c in body["candles"]}
        assert 21 in hours  # the evening session is there
        assert client.get(f"/api/commodity/history?symbol=TCS&start={day}T09:00&end={day}T23:59").status_code == 400
