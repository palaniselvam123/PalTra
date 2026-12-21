"""Queue any backtest start from the "this bot is busy" prompt (POST /api/backtest-queue/any): it plays later through
its own route. Practice money; nothing is ordered."""
from __future__ import annotations

import asyncio

import backtest_queue as bq


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/q.db")
    monkeypatch.setenv("BACKTEST_QUEUE_FILE", str(tmp_path / "queue.json"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    import main

    return main, TestClient(main.app)


def test_each_queueable_start_plays_through_its_own_route(tmp_path, monkeypatch):
    main, client = _client(tmp_path, monkeypatch)
    seen: dict = {}

    def fake(name):
        async def run(body, *args, **kw):
            seen[name] = (body, args, kw)
        return run

    for name in ("replay_start", "replay_scalp_picks", "replay_auto_arm", "replay_trend_picks", "replay_active_picks", "replay_saved_scans",
                 "replay_resume", "replay_extend", "replay_run_tune_backtest"):
        monkeypatch.setattr(main, name, fake(name))

    cases = [
        ("/api/replay/start", {"date": "2026-10-14", "symbols": ["SBIN"], "speed": 300, "origin": "scalp_arm"}, "replay_start"),
        ("/api/replay/auto-arm", {"date": "2026-10-14", "speed": 300}, "replay_auto_arm"),
        ("/api/replay/scalp-picks", {"date": "2026-10-14", "universe": ["SBIN"]}, "replay_scalp_picks"),
        ("/api/replay/resume", {"run_id": 12, "speed": 300}, "replay_resume"),
        ("/api/replay/extend", {"run_id": 12, "end_date": "2026-12-18", "speed": 300}, "replay_extend"),
        ("/api/replay/runs/12/tune-backtest", {"changes": {"use_vwap": False}}, "replay_run_tune_backtest"),
    ]
    for path, payload, name in cases:
        res = client.post("/api/backtest-queue/any", json={"bot": 3, "label": f"test {name}", "path": path, "payload": payload})
        assert res.status_code == 200, res.text
        item = next(i for i in res.json()["items"] if i["id"] == res.json()["added"])
        assert item["kind"] == "ROUTE" and item["label"] == f"Bot 3 · test {name}"
        asyncio.run(main._queue_start({**item["body"], "origin": "queue"}, "ROUTE"))
        body, args, kw = seen[name]
        if hasattr(body, "bot"):
            assert body.bot == 3
    assert seen["replay_start"][0].origin == "scalp_arm", "the start's own origin is kept"
    assert seen["replay_auto_arm"][0].origin == "queue"
    assert seen["replay_resume"][2] == {"bot": 3} and seen["replay_resume"][0].run_id == 12
    assert seen["replay_extend"][0].run_id == 12 and seen["replay_extend"][0].end_date == "2026-12-18"
    run_id, (tune,), _ = seen["replay_run_tune_backtest"]
    assert run_id == 12 and tune.changes == {"use_vwap": False}


def test_unknown_or_bad_starts_are_refused(tmp_path, monkeypatch):
    _main, client = _client(tmp_path, monkeypatch)
    assert client.post("/api/backtest-queue/any", json={"bot": 1, "path": "/api/mode", "payload": {}}).status_code == 400
    bad = {"bot": 1, "path": "/api/replay/resume", "payload": {"speed": 300}}  # no run id
    assert client.post("/api/backtest-queue/any", json=bad).status_code == 400
    assert client.post("/api/backtest-queue/any", json={"bot": 5, "path": "/api/replay/start", "payload": {}}).status_code == 422


def test_a_queued_start_needs_no_day():
    state = bq.State()
    item = bq.add(state, {"bot": 2, "label": "resume run #4", "path": "/api/replay/resume", "payload": {"run_id": 4}},
                  kind="ROUTE")
    assert item.label == "Bot 2 · resume run #4"
