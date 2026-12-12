"""Backtests in their own process (replay_worker.py). No network, no order: made-up candles from the day cache.

Off (the default) nothing changes; on, the desk passes the backtest routes to a second process that never orders,
answers only the desk, and gives the same trades as the desk playing the same backtest itself.
"""
from __future__ import annotations

import asyncio
import datetime as dt

import httpx
import pytest
from fastapi import FastAPI, Request

import replay_worker
from tests import replay_audit as ra


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setenv("REPLAY_WORKER_FILE", str(tmp_path / "replay_worker.json"))
    monkeypatch.delenv("REPLAY_WORKER", raising=False)
    monkeypatch.delenv(replay_worker.ENV_FLAG, raising=False)
    mgr = replay_worker.manager
    before = (mgr.on, mgr.state, mgr._client, mgr.port)
    yield
    mgr.stop_now()
    mgr.on, mgr.state, mgr._client, mgr.port = before


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://desk")


# ------------------------------------------------------------------------------------------------ what is passed on


def test_only_the_backtest_routes_are_passed_on():
    for path in ("/api/replay", "/api/replay/start", "/api/replay/runs/7/trades", "/api/backtest-queue",
                 "/api/backtest-queue/any", "/api/stock-rank/3/resume", "/api/trend-picks/compare"):
        assert replay_worker.proxied(path), path
    for path in ("/api/state", "/api/mode", "/api/bots/2/mode", "/api/bot/start", "/api/config", "/api/trade-symbols",
                 "/api/replayed", "/api/replay-worker", "/api/replay-worker/ping", "/api/strategy-lab/1/apply",
                 # Writing a run's strategy onto a live bot is the desk's own job (it knows the open positions).
                 "/api/replay/runs/7/apply"):
        assert not replay_worker.proxied(path), path


def test_the_switch_is_off_until_saved_and_a_secret_wins(monkeypatch):
    assert replay_worker.wanted() is False
    replay_worker.save(True)
    assert replay_worker.wanted() is True
    monkeypatch.setenv("REPLAY_WORKER", "off")
    assert replay_worker.wanted() is False
    replay_worker.save(False)
    monkeypatch.setenv("REPLAY_WORKER", "on")
    assert replay_worker.wanted() is True
    monkeypatch.setenv("PALTRA_ROLE", "backtest")  # the desk only
    assert replay_worker.wanted() is False


@pytest.mark.asyncio
async def test_off_every_request_is_answered_here(monkeypatch):
    import main

    assert replay_worker.manager.on is False

    async def boom(*a, **k):  # noqa: ARG001
        raise AssertionError("a request was passed on while the switch is off")

    monkeypatch.setattr(replay_worker.manager, "forward", boom)
    async with _client(main.app) as client:
        assert (await client.get("/api/replay?bot=1")).status_code == 200
        status = (await client.get("/api/replay-worker")).json()
    assert status["on"] is False and status["state"] in ("off", "failed")


def _fake_worker() -> FastAPI:
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def echo(path: str, request: Request):
        return {
            "path": "/" + path, "method": request.method, "query": dict(request.query_params),
            "body": (await request.body()).decode(), "secret": request.headers.get(replay_worker.HEADER),
            "cookie": request.headers.get("cookie"), "auth": request.headers.get("authorization"),
        }

    return app


@pytest.mark.asyncio
async def test_on_the_backtest_routes_go_to_the_worker_and_nothing_else(monkeypatch):
    import main

    mgr = replay_worker.manager
    mgr.on, mgr.state, mgr.port, mgr._secret = True, "ready", 1, "s3cret"
    mgr._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=_fake_worker()))
    async with _client(main.app) as client:
        got = (await client.post("/api/replay/control?bot=3", json={"action": "pause"},
                                 headers={"cookie": "desk=1", "authorization": "Bearer x"})).json()
        assert got["path"] == "/api/replay/control" and got["method"] == "POST" and got["query"] == {"bot": "3"}
        assert '"pause"' in got["body"] and got["secret"] == "s3cret"
        # The desk's own login never travels to the worker.
        assert got["cookie"] is None and got["auth"] is None
        # Not a backtest route: answered by the desk itself.
        own = (await client.get("/api/replay-worker")).json()
        assert own["on"] is True and "path" not in own
    await mgr._client.aclose()


@pytest.mark.asyncio
async def test_while_the_worker_starts_the_page_is_told_to_try_again():
    import main

    mgr = replay_worker.manager
    mgr.on, mgr.state = True, "starting"
    async with _client(main.app) as client:
        r = await client.get("/api/replay?bot=1")
    assert r.status_code == 503 and "starting" in r.json()["detail"]


# ------------------------------------------------------------------------------------------------ inside the worker


@pytest.mark.asyncio
async def test_the_worker_answers_only_the_desk_and_only_backtest_routes(monkeypatch):
    import main

    monkeypatch.setenv(replay_worker.ENV_FLAG, "1")
    monkeypatch.setenv(replay_worker.ENV_SECRET, "s3cret")
    ok = {replay_worker.HEADER: "s3cret"}
    async with _client(main.app) as client:
        assert (await client.get("/api/replay?bot=1")).status_code == 403  # no secret
        assert (await client.get("/api/replay?bot=1", headers={replay_worker.HEADER: "wrong"})).status_code == 403
        assert (await client.get("/api/replay?bot=1", headers=ok)).status_code == 200
        assert (await client.get("/api/replay-worker/ping", headers=ok)).json()["worker"] is True
        # Mode switches, bot buttons, settings and orders do not exist there, even for the desk.
        for method, path in (("POST", "/api/mode"), ("POST", "/api/bot/start"), ("POST", "/api/bot/force"),
                             ("PUT", "/api/config"), ("GET", "/api/state"), ("POST", "/api/bots/2/mode"),
                             ("POST", "/api/replay/runs/1/apply")):
            assert (await client.request(method, path, headers=ok, json={})).status_code == 404, path


def test_the_worker_never_orders(monkeypatch):
    import server_role

    server_role.refuse_orders("place_entry")  # the desk: allowed
    monkeypatch.setenv(replay_worker.ENV_FLAG, "1")
    with pytest.raises(server_role.ScannerNoOrders):
        server_role.refuse_orders("place_entry")


def test_a_backtest_gets_its_whole_cpu_in_the_worker(monkeypatch):
    import replay

    assert replay.cpu_share() == replay.CPU_SHARE
    monkeypatch.setenv(replay_worker.ENV_FLAG, "1")
    assert replay.cpu_share() == replay_worker.CPU_SHARE > replay.CPU_SHARE


def test_the_worker_waits_while_the_desks_bots_are_rate_limited(monkeypatch):
    import groww_pressure

    groww_pressure.reset_for_tests()
    replay_worker.manager.on = True
    replay_worker.note_pressure()
    assert replay_worker.pressure_age() is not None and replay_worker.pressure_age() < 5
    monkeypatch.setenv(replay_worker.ENV_FLAG, "1")
    monkeypatch.setattr(groww_pressure, "_desk_checked", [0.0, False])
    assert groww_pressure.bots_under_pressure() is True


@pytest.mark.asyncio
async def test_the_desks_own_queue_stands_still_while_the_worker_runs_it():
    import backtest_queue

    calls = []

    class Quiet(backtest_queue.Runner):
        async def step(self, *a, **k):  # noqa: ARG002
            calls.append(1)

    held = [True]
    task = asyncio.create_task(Quiet().run(None, None, None, poll=0.01, hold=lambda: held[0]))
    await asyncio.sleep(0.05)
    assert calls == []
    held[0] = False
    await asyncio.sleep(0.05)
    task.cancel()
    assert calls


# ------------------------------------------------------------------------------------------------ the real thing


def _seed_candles(frames) -> None:
    import strategy_lab

    today = dt.date.today()
    for symbol, frame in frames.items():
        first = dt.datetime.fromtimestamp(int(frame["ts"].iloc[0]), ra._ist()).date() - dt.timedelta(days=12)
        days = [first + dt.timedelta(days=i) for i in range((ra.DAY - first).days + 1)]
        strategy_lab._store_missing_days(symbol, frame, days, today, {})


def _run_trades(run_id: int) -> list[tuple]:
    import database
    from models import TradeLog

    with database.session_factory()() as db:
        rows = db.query(TradeLog).filter(TradeLog.run_id == run_id).order_by(TradeLog.entry_time, TradeLog.symbol).all()
        return [(r.symbol, r.direction, str(r.entry_time), r.entry_price, r.qty, str(r.exit_time), r.exit_price, r.exit_reason)
                for r in rows]


async def _play(client, start: str) -> tuple[dict, list[tuple]]:
    r = await client.post("/api/replay/start", json={"date": ra.DAY.isoformat(), "start": start, "speed": 300, "play_handoffs": False})
    assert r.status_code == 200, r.text
    for _ in range(600):
        await asyncio.sleep(0.5)
        r = await client.get("/api/replay?bot=1")
        info = r.json() if r.status_code == 200 else {}
        if info.get("status") in ("FINISHED", "ERROR"):
            break
    assert info.get("status") == "FINISHED", info
    return info, _run_trades(info["run_id"])


@pytest.mark.asyncio
async def test_a_backtest_in_the_worker_gives_the_desks_own_trades(tmp_path, monkeypatch):
    """The whole path: a real second process, started by the switch, plays a backtest the page asked the desk for.
    Its trades are the ones the desk's own player gives for the same day and settings."""
    for name, value in {
        "SMA_DATABASE_URL": f"sqlite:///{tmp_path}/sma.db", "STRATEGY_LAB_DIR": str(tmp_path / "lab"),
        "GROWW_ACCESS_TOKEN": "made-up-token-for-tests", "STALL_TRACE": "off", "OPEN_PNL_FILE": str(tmp_path / "pnl.db"),
        "SKIP_LOG_FILE": str(tmp_path / "skip.db"), "TREND_READS_FILE": str(tmp_path / "trend.db"),
        "BACKTEST_QUEUE_FILE": str(tmp_path / "queue.json"), "TREND_PICKS_AUTO_FILE": str(tmp_path / "tp.json"),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("strategy_engine._schedule_whatsapp", lambda msg: None)
    import database
    import main
    from models import BotConfig

    database.reset_engine()
    database.init_db()
    _seed_candles(ra.tapes(1))
    with database.session_factory()() as db:
        row = db.get(BotConfig, 1)
        row.symbol, row.trade_symbols, row.qty, row.trading_mode = "AAA", "AAA,BBB,CCC", 10, "PAPER"
        db.commit()
    mgr = replay_worker.manager
    try:
        async with _client(main.app) as client:
            _, here = await _play(client, "12:30")
            await main.replays[1].stop()
            r = await client.put("/api/replay-worker", json={"on": True})
            assert r.status_code == 200, r.text
            for _ in range(240):
                await asyncio.sleep(0.5)
                if mgr.state == "ready":
                    break
            assert mgr.state == "ready", mgr.snapshot()
            assert main.replays[1].status != "PLAYING"
            info, there = await _play(client, "12:30")
            # The desk's own player stayed idle: the run played in the other process.
            assert main.replays[1].run_id != info["run_id"]
            assert here and there == here
            # The switch cannot go off under a playing backtest's feet, and goes off once it is stopped.
            r = await client.post("/api/replay/start", json={"date": ra.DAY.isoformat(), "start": "09:15", "speed": 1, "play_handoffs": False})
            assert r.status_code == 200, r.text
            for _ in range(120):
                await asyncio.sleep(0.5)
                if (await client.get("/api/replay?bot=1")).json().get("status") == "PLAYING":
                    break
            r = await client.put("/api/replay-worker", json={"on": False})
            assert r.status_code == 409 and "Bot 1" in r.json()["detail"]
            await client.post("/api/replay/control?bot=1", json={"action": "stop"})
            r = await client.put("/api/replay-worker", json={"on": False})
            assert r.status_code == 200 and r.json()["on"] is False
            assert not mgr.alive()
    finally:
        mgr.on = False
        mgr.stop_now()
        database.reset_engine()
