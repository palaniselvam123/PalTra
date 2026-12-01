"""Backtest server (PALTRA_ROLE=backtest): never an order, no live bots; settings and the Groww session
from the desk over its own link; stops itself when idle. No real Groww call: the desk is faked."""
from __future__ import annotations

import asyncio
import datetime as dt
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backtest_server
import server_role
from app.api import routes_link

TOKEN = "b" * 32


@pytest.fixture
def backtest(monkeypatch):
    monkeypatch.setenv("PALTRA_ROLE", "backtest")


@pytest.fixture(autouse=True)
def fresh_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BACKTEST_SETTINGS_FILE", str(tmp_path / "backtest_server.json"))
    backtest_server.state.reset()
    yield
    backtest_server.state.reset()


def _no_sdk(*_a, **_k):
    raise AssertionError("the backtest server reached the Groww SDK")


def test_role_never_orders_and_scans_on_demand(monkeypatch, backtest):
    monkeypatch.setenv("SCANS", "off")
    assert server_role.role() == "backtest" and server_role.is_backtest() and not server_role.is_desk()
    assert server_role.no_orders() and server_role.scans_enabled()
    with pytest.raises(server_role.ScannerNoOrders, match="backtest server"):
        server_role.refuse_orders()
    monkeypatch.setenv("BACKTEST_LINK_TOKEN", TOKEN)
    assert TOKEN not in str(server_role.describe())
    monkeypatch.setenv("PALTRA_ROLE", "desk")
    assert server_role.is_desk() and not server_role.no_orders()
    monkeypatch.setenv("BACKTEST_LINK_TOKEN", "short")
    assert server_role.backtest_link_token() == ""


def test_sma_client_never_orders_on_the_backtest_server(monkeypatch, backtest):
    from groww_client import GrowwClient

    client = GrowwClient(mode="LIVE", token="test-token")
    monkeypatch.setattr(client, "_require_sdk", _no_sdk)
    for call in (
        client.place_entry("RELIANCE", "BUY", 1, 1200.0),
        client.place_exit("RELIANCE", "SELL", 1, 1200.0),
        client.place_sl("RELIANCE", "SELL", 1, 1190.0),
    ):
        with pytest.raises(server_role.ScannerNoOrders):
            asyncio.run(call)


def test_desk_broker_never_orders_on_the_backtest_server(monkeypatch, backtest):
    from app.brokers.base import BrokerOrderError
    from app.brokers.groww_client import GrowwClient

    client = GrowwClient()
    monkeypatch.setattr(client, "_require_session", _no_sdk)
    with pytest.raises(BrokerOrderError, match="backtest server"):
        asyncio.run(client.cancel_order("GW-1"))


def test_quotes_use_the_desk_session_from_the_link(monkeypatch, backtest):
    import groww_client

    monkeypatch.setattr(groww_client, "_desk_token_cache", None)
    monkeypatch.setattr(groww_client, "_read_desk_token", lambda broker="groww": "" if broker == "groww" else "")  # no login saved on this server
    backtest_server.state.token = "desk-session"
    assert groww_client.desk_session_token() == "desk-session"
    monkeypatch.setenv("PALTRA_ROLE", "desk")
    assert backtest_server.remote_token() == ""


def test_without_a_desk_session_its_own_saved_login_is_used(monkeypatch, backtest):
    import groww_client

    monkeypatch.setattr(groww_client, "_desk_token_cache", None)
    monkeypatch.setattr(groww_client, "_read_desk_token", lambda broker="groww": "own-login" if broker == "groww" else "")
    backtest_server.state.token = ""
    backtest_server.state.token_error = "The desk has no Groww session today: log in to Groww on the desk."
    assert groww_client.desk_session_token() == "own-login"
    assert backtest_server._groww_note() is None  # its own login is in use, nothing to warn about
    backtest_server.state.token = "desk-session"
    monkeypatch.setattr(groww_client, "_desk_token_cache", None)
    assert groww_client.desk_session_token() == "own-login"  # its own login comes first, the desk's is the fallback


# ---- idle stop ----


class _Replay:
    def __init__(self, status: str):
        self.status = status


def test_idle_time_and_busy_backtests(monkeypatch):
    assert backtest_server.idle_minutes() == 30
    assert backtest_server.set_idle_minutes(5) == 10 and backtest_server.idle_minutes() == 10
    assert backtest_server.set_idle_minutes(999) == 240
    backtest_server.set_idle_minutes(10)
    now = time.monotonic()
    backtest_server.state.last_request = backtest_server.state.last_busy = now - 9 * 60
    idle = {1: _Replay("FINISHED"), 2: _Replay("PAUSED")}
    assert 50 < backtest_server.idle_seconds_left(idle, now) <= 60
    assert backtest_server.idle_seconds_left(idle, now + 120) == 0
    playing = {1: _Replay("PLAYING")}
    assert backtest_server.busy(playing) and backtest_server.idle_seconds_left(playing, now + 120) == 600
    backtest_server.note_request("/api/health")
    assert backtest_server.state.last_request < now
    backtest_server.note_request("/sma/api/state")
    assert backtest_server.state.last_request >= now


def test_run_stops_the_server_once_idle(monkeypatch, backtest):
    stopped = []
    monkeypatch.setattr(backtest_server, "CHECK_EVERY_SEC", 0)
    monkeypatch.setattr(backtest_server, "idle_minutes", lambda: 0)
    monkeypatch.setattr(backtest_server, "stop_now", lambda reason: stopped.append(reason))
    monkeypatch.delenv("BACKTEST_LINK_TOKEN", raising=False)
    backtest_server.set_auto_sync(True)  # the start-up copy (off by default) is tried and its error shown
    asyncio.run(asyncio.wait_for(backtest_server.run(lambda rows: [], lambda: {}), 5))
    assert stopped and "idle" in stopped[0]
    assert "BACKTEST_LINK_TOKEN" in (backtest_server.state.sync_error or "")


# ---- the link, backtest side ----


def _desk(settings=None, token="desk-session", status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if status != 200:
            return httpx.Response(status)
        if request.url.path == backtest_server.GROWW_PATH:
            return httpx.Response(200, json={"token": token})
        return httpx.Response(200, json={"rows": settings if settings is not None else {"1": {"qty": 5}}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_sync_and_token_from_the_desk(monkeypatch, backtest):
    monkeypatch.setenv("BACKTEST_LINK_TOKEN", TOKEN)
    applied = []

    async def go():
        async with _desk() as client:
            assert await backtest_server.refresh_token(client)
            return await backtest_server.sync(lambda rows: applied.append(rows) or ["1"], client)

    assert asyncio.run(go()) == {"synced": ["1"]}
    assert applied == [{"1": {"qty": 5}}] and backtest_server.state.token == "desk-session"
    status = backtest_server.status({})
    assert status["groww"] and status["synced"] == ["1"] and "desk-session" not in str(status)


def test_link_failures_keep_the_last_copy_and_say_why(monkeypatch, backtest):
    monkeypatch.setenv("BACKTEST_LINK_TOKEN", TOKEN)
    backtest_server.state.token = "older"

    async def go():
        async with _desk(status=503) as client:
            assert not await backtest_server.refresh_token(client)
            with pytest.raises(RuntimeError):
                await backtest_server.sync(lambda rows: ["1"], client)

    asyncio.run(go())
    assert backtest_server.state.token == "older"
    assert "503" in backtest_server.state.sync_error and TOKEN not in backtest_server.state.sync_error

    async def no_session():
        async with _desk(token="") as client:
            return await backtest_server.refresh_token(client)

    assert asyncio.run(no_session()) is False
    assert "log in to Groww on the desk" in backtest_server.state.token_error


# ---- the link, desk side ----


class _Terminal:
    @staticmethod
    def export_bot_settings():
        return {"rows": {"1": {"id": 1, "qty": 7}}}


@pytest.fixture
def link(monkeypatch):
    monkeypatch.delenv("PALTRA_ROLE", raising=False)
    monkeypatch.setattr("app.sma_host.load_terminal", lambda: _Terminal)
    monkeypatch.setattr("groww_client.desk_session_token", lambda: "desk-session")
    app = FastAPI()
    app.include_router(routes_link.router)
    return TestClient(app)


def test_desk_link_needs_its_own_token(link, monkeypatch):
    good = {"Authorization": f"Bearer {TOKEN}"}
    for path in (routes_link.BACKTEST_SETTINGS, routes_link.BACKTEST_GROWW):
        monkeypatch.delenv("BACKTEST_LINK_TOKEN", raising=False)
        assert link.get(path, headers=good).status_code == 404
        monkeypatch.setenv("BACKTEST_LINK_TOKEN", TOKEN)
        assert link.get(path).status_code == 401
        assert link.get(path, headers={"Authorization": "Bearer " + "x" * 32}).status_code == 401
        # The scanner's token is not this link's token.
        monkeypatch.setenv("SCANNER_LINK_TOKEN", "s" * 32)
        assert link.get(path, headers={"Authorization": "Bearer " + "s" * 32}).status_code == 401
    assert link.get(routes_link.BACKTEST_SETTINGS, headers=good).json() == {"rows": {"1": {"id": 1, "qty": 7}}}
    assert link.get(routes_link.BACKTEST_GROWW, headers=good).json() == {"token": "desk-session"}
    for other in ("scanner", "backtest"):
        monkeypatch.setenv("PALTRA_ROLE", other)
        assert link.get(routes_link.BACKTEST_GROWW, headers=good).status_code == 404


def test_desk_link_paths_pass_the_google_lock():
    assert routes_link.token_path(routes_link.BACKTEST_SETTINGS)
    assert routes_link.token_path(routes_link.BACKTEST_GROWW)
    assert not routes_link.token_path("/api/link/backtest/other")


# ---- the terminal on the backtest server ----


@pytest.fixture
def sma_api(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("TRADING_MODE", "PAPER")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    from config import get_settings

    get_settings.cache_clear()
    import database

    database.reset_engine()
    database.init_db()
    from main import app

    with TestClient(app) as client:
        yield client
    database.reset_engine()
    get_settings.cache_clear()


def test_settings_round_trip_forces_paper(sma_api, monkeypatch):
    import main
    from database import session_factory
    from models import BotConfig

    monkeypatch.delenv("PALTRA_ROLE", raising=False)
    assert sma_api.put("/api/config", json={"qty": 9}).status_code == 200
    exported = main.export_bot_settings()["rows"]
    assert exported["1"]["qty"] == 9
    with pytest.raises(RuntimeError):
        main.import_bot_settings(exported)  # never on the desk

    monkeypatch.setenv("PALTRA_ROLE", "backtest")
    rows = {k: dict(v) for k, v in exported.items()}
    rows["1"].update(qty=11, trading_mode="LIVE", trade_symbols="RELIANCE,TCS", not_a_column=1)
    rows["99"] = {"qty": 1}
    stamp = next((k for k, v in rows["1"].items() if isinstance(v, str) and "T" in v and v[:4].isdigit()), None)
    done = main.import_bot_settings(rows)
    assert "1" in done and "99" not in done
    with session_factory()() as db:
        row = db.get(BotConfig, 1)
        assert row.qty == 11 and row.trading_mode == "PAPER" and row.trade_symbols == "RELIANCE,TCS"
        if stamp:
            assert isinstance(getattr(row, stamp), dt.datetime)


def test_backtest_server_routes(sma_api, monkeypatch):
    import main

    assert sma_api.get("/api/backtest/status").status_code == 404  # desk
    monkeypatch.setenv("PALTRA_ROLE", "backtest")
    status = sma_api.get("/api/backtest/status").json()
    assert status["role"] == "backtest" and status["idle_min"] == 30
    assert sma_api.put("/api/backtest/idle", json={"minutes": 60}).json()["idle_min"] == 60
    assert sma_api.put("/api/backtest/idle", json={"minutes": 5}).status_code == 422
    # The bots trade on the desk only; LIVE is refused like on the scanner.
    assert sma_api.post("/api/bot/start").status_code == 409
    refused = sma_api.post("/api/mode", json={"mode": "LIVE", "confirm_live": True})
    assert refused.status_code == 403 and "backtest server" in refused.json()["detail"]

    stopped = []
    monkeypatch.setattr(backtest_server, "stop_now", lambda reason: stopped.append(reason))
    monkeypatch.setattr(main, "replays", {1: _Replay("PLAYING")})
    assert sma_api.post("/api/backtest/stop").status_code == 409
    assert sma_api.post("/api/backtest/sync").status_code == 409
    assert sma_api.post("/api/backtest/stop?force=true").json() == {"stopping": True}
    monkeypatch.setattr(main, "replays", {1: _Replay("FINISHED")})
    assert sma_api.post("/api/backtest/stop").json() == {"stopping": True}
    time.sleep(1.3)
    assert len(stopped) == 2

    async def no_desk(apply, client=None):
        raise RuntimeError("the desk answered 503")

    monkeypatch.setattr(backtest_server, "sync", no_desk)
    failed = sma_api.post("/api/backtest/sync")
    assert failed.status_code == 502 and "503" in failed.json()["detail"]


# ---- arming on the backtest server from the scanner ------------------------------------------


def test_scanner_arm_list_survives_the_idle_setting():
    backtest_server.set_idle_minutes(45)
    backtest_server.note_scanner_arm(4, "infy")
    backtest_server.note_scanner_arm(4, "INFY")
    backtest_server.note_scanner_arm(1, "TCS")
    assert backtest_server.scanner_armed() == {4: ["INFY"], 1: ["TCS"]}
    assert backtest_server.idle_minutes() == 45
    backtest_server.set_idle_minutes(60)
    assert backtest_server.scanner_armed() == {4: ["INFY"], 1: ["TCS"]}
    backtest_server.clear_scanner_armed()
    assert backtest_server.scanner_armed() == {} and backtest_server.idle_minutes() == 60


def test_boot_copy_keeps_scanner_arms_and_waits(monkeypatch, backtest):
    monkeypatch.setenv("BACKTEST_LINK_TOKEN", TOKEN)
    backtest_server.set_auto_sync(True)
    backtest_server.note_scanner_arm(4, "INFY")
    seen = []

    def apply(rows, keep=None):
        seen.append(keep)
        return ["4"]

    async def go():
        async def fake_get(path, client=None):
            if path == backtest_server.GROWW_PATH:
                return {"token": ""}
            return {"rows": {"4": {"qty": 1}}}

        monkeypatch.setattr(backtest_server, "_desk_get", fake_get)
        monkeypatch.setattr(backtest_server, "CHECK_EVERY_SEC", 60)
        task = asyncio.create_task(backtest_server.run(apply, lambda: {}))
        await asyncio.wait_for(backtest_server.wait_first_sync(), 5)
        assert backtest_server.state.first_sync_done
        task.cancel()

    asyncio.run(go())
    assert seen == [{4: ["INFY"]}]


def test_boot_does_not_copy_the_desk_settings_by_default(monkeypatch, backtest):
    """Owner's choice: a deploy or restart keeps this server's own settings; only Sync from desk copies."""
    monkeypatch.setenv("BACKTEST_LINK_TOKEN", TOKEN)
    assert backtest_server.auto_sync() is False
    seen = []
    asked = []

    async def go():
        async def fake_get(path, client=None):
            asked.append(path)
            return {"token": ""} if path == backtest_server.GROWW_PATH else {"rows": {"4": {"qty": 1}}}

        monkeypatch.setattr(backtest_server, "_desk_get", fake_get)
        monkeypatch.setattr(backtest_server, "CHECK_EVERY_SEC", 60)
        task = asyncio.create_task(backtest_server.run(lambda rows, keep=None: seen.append(rows) or [], lambda: {}))
        await asyncio.wait_for(backtest_server.wait_first_sync(), 5)
        task.cancel()

    asyncio.run(go())
    assert seen == [] and backtest_server.SETTINGS_PATH not in asked
    assert backtest_server.status({})["auto_sync"] is False


def test_import_keeps_scanner_arms_still_armed_here(sma_api, monkeypatch):
    import json

    import main
    from database import session_factory
    from models import BotConfig

    monkeypatch.setenv("PALTRA_ROLE", "backtest")
    rid = main.link_config_id(3)
    main.ensure_bot_config(3)
    with session_factory()() as db:
        row = db.get(BotConfig, rid)
        row.trade_symbols = "INFY,SBIN"
        row.trade_sources = json.dumps({"INFY": "Trend quality", "SBIN": "Manual"})
        row.stock_settings = json.dumps({"INFY": {"qty": 7, "stop_type": "TSL"}})
        db.commit()
    desk_rows = {str(rid): {"qty": 2, "trade_symbols": "RELIANCE", "trade_sources": "{}", "stock_settings": json.dumps({"RELIANCE": {"qty": 3}})}}
    # TCS was armed from the scanner but has since been unarmed here: it is dropped.
    main.import_bot_settings(desk_rows, keep={rid: ["INFY", "TCS"]})
    with session_factory()() as db:
        row = db.get(BotConfig, rid)
        assert row.trade_symbols == "RELIANCE,INFY" and row.trading_mode == "PAPER"
        assert json.loads(row.trade_sources) == {"INFY": "Trend quality"}
        assert json.loads(row.stock_settings) == {"RELIANCE": {"qty": 3}, "INFY": {"qty": 7, "stop_type": "TSL"}}
    assert backtest_server.scanner_armed() == {rid: ["INFY"]}
    # SBIN (armed here by hand, not from the scanner) follows the desk; a full copy keeps nothing.
    main.import_bot_settings(desk_rows)
    with session_factory()() as db:
        assert db.get(BotConfig, rid).trade_symbols == "RELIANCE"


def test_manual_sync_clears_scanner_arms(sma_api, monkeypatch):
    monkeypatch.setenv("PALTRA_ROLE", "backtest")
    backtest_server.note_scanner_arm(1, "INFY")

    async def ok(apply, client=None, keep=None):
        assert keep is None
        return {"synced": ["1"]}

    async def no_token(client=None):
        return False

    monkeypatch.setattr(backtest_server, "sync", ok)
    monkeypatch.setattr(backtest_server, "refresh_token", no_token)
    assert sma_api.get("/api/backtest/status").json()["scanner_armed"] == 1
    assert sma_api.post("/api/backtest/sync").status_code == 200
    assert backtest_server.scanner_armed() == {}


LINK = "s" * 32


def test_scanner_arms_on_the_backtest_server(monkeypatch):
    monkeypatch.setenv("PALTRA_ROLE", "scanner")
    monkeypatch.setenv("SCANNER_LINK_TOKEN", LINK)
    monkeypatch.setattr(routes_link, "_cache", {})
    app = FastAPI()
    app.include_router(routes_link.router)
    http = TestClient(app)
    monkeypatch.delenv("BACKTEST_URL", raising=False)
    refused = http.post("/api/link/desk-arm?server=backtest", json={"target": "3", "symbol": "INFY"})
    assert refused.status_code == 409 and "BACKTEST_URL" in refused.json()["detail"]
    assert "BACKTEST_URL" in http.get("/api/link/desk-armed?server=backtest").json()["error"]

    monkeypatch.setenv("BACKTEST_URL", "https://bt.example")
    sent = []

    class _Client:
        def __init__(self, timeout=None):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, headers=None, json=None):
            sent.append((method, url, json, self.timeout, headers["Authorization"]))
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(routes_link.httpx, "AsyncClient", _Client)
    assert http.post("/api/link/desk-arm?server=backtest", json={"target": "3", "symbol": "INFY"}).status_code == 200
    http.get("/api/link/desk-stock/3/infy?server=backtest")
    http.post("/api/link/desk-arm", json={"target": "3", "symbol": "INFY"})
    assert sent[0][:2] == ("POST", "https://bt.example/api/link/arm") and sent[0][3] == 60.0
    assert sent[0][4] == f"Bearer {LINK}"
    assert sent[1][:2] == ("GET", "https://bt.example/api/link/stock/3/INFY")
    assert sent[2][1].startswith(server_role.desk_url()) and sent[2][3] == 15
    assert http.post("/api/link/desk-arm?server=elsewhere", json={"target": "3", "symbol": "INFY"}).status_code == 422


def test_backtest_server_takes_a_scanner_arm_and_remembers_it(monkeypatch, backtest):
    from fastapi import FastAPI as _FastAPI

    monkeypatch.setenv("SCANNER_LINK_TOKEN", LINK)
    term = _FastAPI()
    calls = []

    @term.post("/api/bots/{bot}/trade-symbols")
    def arm_bot(bot: int, body: dict):
        calls.append((bot, body["symbol"]))
        return {"trade_symbols": [body["symbol"]]}

    class _Mod:
        app = term

        @staticmethod
        def armed_lists():
            return {"bots": [{"bot": 3, "name": "Bot 3", "mode": "PAPER", "armed": []}]}

        @staticmethod
        def link_config_id(target):
            return 4

    monkeypatch.setattr("app.sma_host.load_terminal", lambda: _Mod)
    app = FastAPI()
    app.include_router(routes_link.router)
    http = TestClient(app)
    backtest_server.state.first_sync_done = True
    res = http.post("/api/link/arm", headers={"Authorization": f"Bearer {LINK}"}, json={"target": "3", "symbol": "INFY"})
    assert res.status_code == 200 and calls == [(3, "INFY")]
    assert backtest_server.scanner_armed() == {4: ["INFY"]}
    # The backtest server's own link token does not open the scanner's routes.
    monkeypatch.setenv("BACKTEST_LINK_TOKEN", TOKEN)
    assert http.post("/api/link/arm", headers={"Authorization": f"Bearer {TOKEN}"}, json={"target": "3", "symbol": "TCS"}).status_code == 401


# ---- Scalp scans here: this server's own Groww login, never the desk's ----


def test_scans_use_this_servers_own_login_not_the_desk_session(monkeypatch, backtest):
    import groww_client
    import main
    import scan_session

    backtest_server.state.token = "desk-session"  # what the replays borrow
    monkeypatch.setattr(groww_client, "_read_desk_token", lambda broker="groww": "own-login" if broker == "groww" else "")
    broker = main._scan_broker()
    assert isinstance(broker, scan_session.OwnSession) and broker is not main.engine.broker
    broker.adopt_saved_session()
    assert broker.token == "own-login"
    # A rejected login is not tried again; with nothing else saved the scan says where to log in.
    assert broker._recover_from_auth_failure() is False and broker.token == ""
    monkeypatch.setattr(groww_client, "_read_desk_token", lambda broker="groww": "" if broker == "groww" else "")
    fresh = scan_session.OwnSession()
    with pytest.raises(RuntimeError, match="this server's Settings"):
        fresh._require_sdk()
    monkeypatch.setenv("PALTRA_ROLE", "desk")
    assert main._scan_broker() is main.engine.broker


def test_no_login_message_names_this_server(monkeypatch, backtest):
    import groww_client
    import scan_session
    import scan_worker
    from candle_history import HistoryError, fetch_frame

    monkeypatch.setattr(groww_client, "_read_desk_token", lambda broker="groww": "" if broker == "groww" else "")
    start, end = dt.datetime(2026, 10, 8), dt.datetime(2026, 10, 12, 10)
    for call in (fetch_frame(scan_session.OwnSession(), "TCS", start, end),
                 scan_worker.run(scan_session.OwnSession(), lambda *a: None, "TCS", start, end)):
        with pytest.raises(HistoryError, match="this server's Settings"):
            asyncio.run(call)


def test_a_running_scan_keeps_the_machine_awake(monkeypatch):
    running = [True]
    monkeypatch.setattr(backtest_server, "_busy_checks", [lambda: running[0], lambda: 1 / 0])
    now = time.monotonic()
    backtest_server.set_idle_minutes(10)
    backtest_server.state.last_request = backtest_server.state.last_busy = now - 11 * 60
    assert backtest_server.busy({}) and backtest_server.idle_seconds_left({}, now) == 600
    running[0] = False
    assert not backtest_server.busy({})  # a broken check never keeps it up


def test_auto_rescan_runs_and_keeps_the_backtest_server_awake(monkeypatch, backtest, tmp_path):
    monkeypatch.setenv("CHOP_AUTO_FILE", str(tmp_path / "chop_auto.json"))
    monkeypatch.setenv("SCAN_ARM_FILE", str(tmp_path / "scan_arm.json"))
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/bt.db")
    import database

    database.reset_engine()
    database.init_db()
    import main

    started = []
    monkeypatch.setattr(main.chop_autos, "start_loop", lambda start: started.append(start))
    monkeypatch.setattr(main.scan_arm_runner, "start_loop", lambda *a: None)
    monkeypatch.setattr(main.backtest_server, "_busy_checks", [])

    async def no_run(*_a, **_k):
        return None

    monkeypatch.setattr(main.backtest_server, "run", no_run)

    async def boot():
        task = main._boot_backtest_server()
        await task

    asyncio.run(boot())
    assert started == [main._chop_auto_start]  # the auto re-scan loop runs on this server too
    assert main._auto_scans_due in main.backtest_server._busy_checks
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    open_at, night = dt.datetime(2026, 10, 27, 11, 0, tzinfo=ist), dt.datetime(2026, 10, 27, 20, 0, tzinfo=ist)
    monkeypatch.setattr(main, "_scans_paused", False)
    main.chop_autos.settings.on = False
    assert main._auto_scans_due(open_at) is False
    main.chop_autos.settings.on = True
    assert main._auto_scans_due(open_at) is True and main._auto_scans_due(night) is False
    main.chop_autos.settings.on = False
    import scan_arm

    scan_arm.save({"bot": 3, "sizes": [5], "times": ["10:00"], "on": True})
    assert main._auto_scans_due(open_at) is True
    database.reset_engine()


# ---- Practice bots on the backtest server (main._start_backtest_bots) ----


def test_start_bot_here_needs_this_servers_own_groww_login(monkeypatch, backtest):
    import groww_client
    import main
    from fastapi import HTTPException

    monkeypatch.setattr(groww_client, "_read_desk_token", lambda broker="groww": "" if broker == "groww" else "")
    monkeypatch.setattr(main, "_backtest_bots_on", False)
    with pytest.raises(HTTPException) as err:
        asyncio.run(main._start_backtest_bots())
    assert err.value.status_code == 409 and "Log in to Groww on this backtest server" in err.value.detail
    assert main._backtest_bots_on is False and not backtest_server.own_login_on()


def test_first_start_switches_to_its_own_login_and_starts_the_loops(monkeypatch, backtest):
    import fast_bot
    import groww_client
    import main

    monkeypatch.setattr(groww_client, "_read_desk_token", lambda broker="groww": "OWN-TOKEN" if broker == "groww" else "")
    monkeypatch.setattr(main, "_backtest_bots_on", False)
    monkeypatch.setattr(backtest_server, "_own_login", False)
    monkeypatch.setattr(groww_client, "_desk_token_cache", None)
    backtest_server.state.token = "DESK-TOKEN"
    assert groww_client.desk_session_token() == "OWN-TOKEN"  # its own saved login is used from the start
    started: list[str] = []

    async def fake_run(self=None):
        started.append("run")

    for eng in (main.engine, *main.bot_engines.values()):
        monkeypatch.setattr(type(eng), "run", fake_run)
        monkeypatch.setattr(type(eng), "restore_open_books", lambda self: None)
        monkeypatch.setattr(type(eng), "restore_trades_today", lambda self: None)
    monkeypatch.setattr(fast_bot.watcher, "start", lambda *_a: started.append("fast"))
    checks = list(backtest_server._busy_checks)

    async def go():
        await main._start_backtest_bots()
        await asyncio.sleep(0)
        await main._start_backtest_bots()  # a second Start does not start the loops twice
        await asyncio.sleep(0)

    try:
        asyncio.run(go())
        assert backtest_server.own_login_on()
        monkeypatch.setattr(groww_client, "_desk_token_cache", None)
        assert groww_client.desk_session_token() == "OWN-TOKEN"  # never the desk's session for live quotes
        assert started.count("fast") == 1 and started.count("run") == 1 + len(main.bot_engines)
        assert main.engine.broker.mode == "PAPER"
        # Each bot's book is the practice one, and the machine stays awake while one runs.
        assert main._bot_running_here in backtest_server._busy_checks
    finally:
        backtest_server._busy_checks[:] = checks
        main._bot_tasks.clear()
        main._bt_bot1_task = None


def test_bots_on_the_backtest_server_send_no_alert(monkeypatch, backtest):
    import strategy_engine

    sent = []
    monkeypatch.setattr(strategy_engine, "_schedule_whatsapp", lambda m: sent.append(m))
    monkeypatch.setattr(strategy_engine, "_schedule_critical_whatsapp", lambda m, call=False: sent.append(m))
    eng = strategy_engine.StrategyEngine.__new__(strategy_engine.StrategyEngine)
    strategy_engine.StrategyEngine._alert(eng, "fill", critical=True, call=True)
    strategy_engine.StrategyEngine._alert(eng, "fill")
    assert sent == []
    monkeypatch.delenv("PALTRA_ROLE")
    strategy_engine.StrategyEngine._alert(eng, "fill")
    assert sent == ["fill"]


def test_boot_note_and_auto_resume_count(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/b.db")
    import backtest_server

    backtest_server._boot.clear()
    assert backtest_server.note_boot()["kind"] == "restart"          # no clean stop recorded: a deploy or a crash
    backtest_server._write_file(last_stop={"reason": "idle for 30 minutes", "at": "2026-11-17T16:10:00+05:30"})
    note = backtest_server.note_boot()
    assert note["kind"] == "idle" and "16:10" in note["note"] and "idle for 30 minutes" in note["note"]
    assert backtest_server.note_boot()["kind"] == "restart"          # read once
    # A run is carried on by itself at most AUTO_RESUME_MAX times.
    assert [backtest_server.take_auto_resume(7) for _ in range(4)] == [True, True, True, False]
    assert backtest_server.take_auto_resume(8)
    monkeypatch.setenv("BACKTEST_AUTO_RESUME", "off")
    assert not backtest_server.auto_resume_on()


def test_a_run_cut_short_is_resumed_by_itself(tmp_path, monkeypatch):
    """main._auto_resume_replays: only INTERRUPTED runs, on their own bot's player, counted per run."""
    import asyncio
    from types import SimpleNamespace

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    import backtest_server
    import main

    resumed = []

    class Player:
        active = False

        async def resume(self, broker, run_id, speed):
            resumed.append((run_id, speed))

    runs = [
        {"id": 11, "bot": 2, "status": "INTERRUPTED"},
        {"id": 12, "bot": 1, "status": "STOPPED"},       # stopped by hand: left alone
    ]
    monkeypatch.setattr(main, "resumable_runs", lambda bot=None: runs)
    monkeypatch.setattr(main, "_replay_for", lambda bot: Player())
    monkeypatch.setattr(main, "engine", SimpleNamespace(broker=SimpleNamespace(token="t", adopt_saved_session=lambda: None)))
    main.auto_resume_notes.clear()
    asyncio.run(main._auto_resume_replays([11, 12, 13], wait=0))
    assert resumed == [(11, main.AUTO_RESUME_SPEED)]
    assert "Run #11 (Bot 2) resumed" in main.auto_resume_notes[0]
    # After AUTO_RESUME_MAX times the same run is not started again.
    for _ in range(backtest_server.AUTO_RESUME_MAX):
        asyncio.run(main._auto_resume_replays([11], wait=0))
    assert len(resumed) == backtest_server.AUTO_RESUME_MAX
    assert "not resumed again" in main.auto_resume_notes[-1]
