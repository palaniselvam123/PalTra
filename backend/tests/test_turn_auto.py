"""Turning tab's automatic re-scan (turn_auto.py): off by default, market hours, its own saved choices, the API."""
from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from fastapi.testclient import TestClient

import turn_auto
from groww_client import IST


def _at(h: int, m: int) -> dt.datetime:
    return dt.datetime(2026, 10, 13, h, m, tzinfo=IST)  # a Tuesday


@pytest.mark.parametrize("role", ["", "scanner"])
def test_off_by_default_everywhere(tmp_path, monkeypatch, role):
    monkeypatch.setenv("PALTRA_ROLE", role)
    s = turn_auto.TurnAuto(path=tmp_path / "t.json").settings
    assert s.on is False and s.lists == ["fno"] and s.look == "CANDLES"


def test_runs_every_n_minutes_in_market_hours_and_keeps_its_choices(tmp_path, monkeypatch):
    monkeypatch.delenv("PALTRA_ROLE", raising=False)
    monkeypatch.delenv("SCANS", raising=False)
    auto = turn_auto.TurnAuto(path=tmp_path / "t.json")
    got = []

    async def start(s):
        got.append((s.look, s.sma_fast, s.sma_slow, s.v_min))

    auto.update(on=True, every_min=5, look="V", sma_fast=5, sma_slow=9, v_min=0.15)
    assert asyncio.run(auto.tick(start, _at(9, 0))) is False  # before the open
    assert asyncio.run(auto.tick(start, _at(10, 0))) is True
    assert asyncio.run(auto.tick(start, _at(10, 4))) is False
    assert asyncio.run(auto.tick(start, _at(10, 5))) is True
    assert got == [("V", 5, 9, 0.15)] * 2
    assert turn_auto.TurnAuto(path=tmp_path / "t.json").settings == auto.settings


def test_bad_saved_values_fall_back():
    s = turn_auto.clean({"on": 1, "every_min": 1, "minutes": 7, "count": "x", "rule": "?", "look": "?", "v_min": 9, "sma_fast": 21, "sma_slow": 9, "lists": ["zzz"]})
    assert (s.on, s.every_min, s.minutes, s.count, s.rule, s.look, s.v_min) == (True, 10, 5, 3, "COLOUR", "CANDLES", 1.0)
    assert (s.sma_fast, s.sma_slow, s.lists) == (0, 0, ["fno"])


def test_api_saves_the_choices_and_scans_with_its_own_averages(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("TURN_AUTO_FILE", str(tmp_path / "turn_auto.json"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("PALTRA_ROLE", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    import main

    seen = {}

    def fake_start(symbols, fetch, **kw):
        seen.update(kw, symbols=symbols)
        return main.turn_scanner.snapshot()

    monkeypatch.setattr(main.turn_scanner, "start", fake_start)
    try:
        with TestClient(main.app) as client:
            got = client.get("/api/turn-scan").json()
            assert got["auto"]["on"] is False and got["desk_sma"] == {"fast": 9, "slow": 21}
            body = {"symbols": ["SBIN"], "look": "V", "v_min": 0.15}
            assert client.post("/api/turn-scan/start", json={**body, "sma_fast": 5, "sma_slow": 9}).status_code == 200
            assert (seen["sma_fast"], seen["sma_slow"], seen["look"], seen["v_min"]) == (5, 9, "V", 0.15)
            assert client.post("/api/turn-scan/start", json=body).status_code == 200
            assert (seen["sma_fast"], seen["sma_slow"]) == (9, 21)  # none asked for: the main desk's
            assert client.post("/api/turn-scan/start", json={**body, "sma_fast": 9, "sma_slow": 5}).status_code == 400
            assert client.put("/api/turn-scan/auto", json={"sma_fast": 9, "sma_slow": 9}).status_code == 400
            assert client.put("/api/turn-scan/auto", json={"every_min": 1}).status_code == 422
            out = client.put("/api/turn-scan/auto", json={"every_min": 5, "sma_fast": 5, "sma_slow": 9, "look": "BOTH"}).json()
            assert (out["on"], out["every_min"], out["sma_fast"], out["look"]) == (False, 5, 5, "BOTH")
    finally:
        main.turn_autos.stop()
        database.reset_engine()
