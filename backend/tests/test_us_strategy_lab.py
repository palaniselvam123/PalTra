"""The Strategy lab on US stocks: New York's session, whole shares of a dollar amount, US charges, NSE-only rules
left out, and the API's US start (Alpaca reader stubbed; nothing is ordered or armed)."""
from __future__ import annotations

import datetime as dt
import time
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import session_clock
import strategy_lab as lab
from models import BotConfig
from tests.test_strategy_lab import _tape as nse_tape, D1 as N1, D2 as N2, _cfg as nse_cfg

ET = ZoneInfo("America/New_York")
# 1-3 Dec 2026 (no holiday). New York's 09:30-16:00 is 20:00-02:30 IST: the session crosses IST midnight.
U0, U1, U2 = dt.date(2026, 12, 1), dt.date(2026, 12, 2), dt.date(2026, 12, 3)


def _path(i, p):
    if i < 60:
        return 200.0 + (0.01 if i % 2 else -0.01)
    if i < 90:
        return p + 0.03
    if i < 150:
        return p + (0.01 if i % 2 else -0.01)
    if i < 250:
        return p - 0.03
    return p + 0.02


def _us_day(day: dt.date, path) -> list[dict]:
    rows, cum, price = [], 0, 200.0
    t = dt.datetime.combine(day, dt.time(9, 30), tzinfo=ET)
    for i in range(390):
        o = price
        price = path(i, price)
        cum += 5000
        rows.append({"ts": int(t.timestamp()), "open": o, "high": max(o, price) + 0.01,
                     "low": min(o, price) - 0.01, "close": price, "volume": cum})
        t += dt.timedelta(minutes=1)
    return rows


def _us_tape() -> pd.DataFrame:
    flat = lambda i, p: 200.0 + (0.01 if i % 2 else -0.01)  # noqa: E731
    return pd.DataFrame(_us_day(U0, flat) + _us_day(U1, _path) + _us_day(U2, _path))


def _cfg(**over):
    cfg = BotConfig(**{"id": 1, "sma_fast": 9, "sma_slow": 21, "qty": 100, "candle_minutes": 5, **over})
    return lab._Over(cfg, us_dollars=2000.0)


def _et(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, ET).strftime("%H:%M")


def test_us_base_trades_read_new_yorks_day_in_dollars():
    with session_clock.use(session_clock.US):
        trades, s = lab.analyze_stock("AAPL", _us_tape(), _cfg(), [U1, U2])
    assert trades and s["market"] == "US" and s["us_dollars"] == 2000.0
    assert {t["day"] for t in trades} == {U1.isoformat(), U2.isoformat()}  # New York dates, the warm-up day left out
    for t in trades:
        # five minutes after the open, before the cut-off as far before 16:00 as the bot's 15:00 is before 15:30
        assert "09:35" <= _et(t["entry_ts"]) < "15:30"
        assert _et(t["square"][0]) == "15:45"
        assert t["qty"] == int(2000 // t["entry_price"])
        for rule in lab.US_OFF:
            kind, name = rule.split(":")
            box = {"entry": "checks", "exit": "exits", "stop": "stops", "target": "targets"}[kind]
            assert name not in t[box]
    assert set(lab.US_OFF) <= set(lab.missing_rules(trades))  # greyed on the page, skipped by the search


def test_us_evaluate_uses_us_charges_and_the_session_clock():
    with session_clock.use(session_clock.US):
        trades, s = lab.analyze_stock("AAPL", _us_tape(), _cfg(), [U1, U2])
    out = lab.evaluate(trades, {"exits": ["cross"], "stop": "NONE"}, s)
    assert out["market"] == "US" and out["currency"] == "USD" and out["totals"]["trades"] > 0
    from app.services import us_desk

    for k in out["trades"]:
        sell = k["exit_price"] if k["side"] == "LONG" else k["entry_price"]
        assert k["charges"] == pytest.approx(round(us_desk.charges(k["qty"], sell), 2), abs=0.01)
        assert k["day"] in (U1.isoformat(), U2.isoformat())
    # "Enter between 09:20 and 09:40" (NSE times) moves to 09:35-09:55 New York time
    narrow = lab.evaluate(trades, {"exits": ["cross"], "stop": "NONE", "entry_from": "09:20", "entry_to": "09:40"}, s)
    for k in narrow["trades"]:
        assert "09:35" <= _et(k["entry_ts"]) <= "09:55"


def test_nse_reads_are_unchanged_outside_a_us_session():
    trades, s = lab.analyze_stock("TEST", nse_tape(), nse_cfg(), [N1, N2])
    assert "market" not in s and trades[0]["qty"] == 100
    out = lab.evaluate(trades, {"exits": ["cross"], "stop": "NONE"}, s)
    assert "market" not in out and "us_off" not in out


def test_api_starts_a_us_run_and_refuses_to_put_it_on_a_bot(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "lab"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main
    import us_tape

    monkeypatch.setattr(lab, "_LAB", None)
    tape = _us_tape()
    seen = []

    async def fake_client():
        return object()

    async def fake_tape(symbol, first, last):
        seen.append((symbol, session_clock.current().name))
        return tape

    monkeypatch.setattr(us_tape.reader, "client", fake_client)
    monkeypatch.setattr(us_tape.reader, "tape", fake_tape)
    with TestClient(main.app) as client:
        body = {"symbols": ["aapl", "MSFT"], "date": U1.isoformat(), "end_date": U2.isoformat(), "market": "US",
                "dollars": 2000}
        assert client.post("/api/strategy-lab/start", json={**body, "date": "2999-01-01", "end_date": None}).status_code == 400
        assert client.post("/api/strategy-lab/start", json={**body, "symbols": []}).status_code == 400
        ok = client.post("/api/strategy-lab/start", json=body)
        assert ok.status_code == 200, ok.text
        job_id = ok.json()["job"]["id"]
        assert ok.json()["job"]["market"] == "US"
        for _ in range(600):
            view = client.get("/api/strategy-lab").json()
            if not view["running"]:
                break
            time.sleep(0.05)
        assert view["jobs"][0]["status"] == "DONE" and view["jobs"][0]["trades"] > 0
        assert {name for name, _ in seen} == {"AAPL", "MSFT"} and {m for _, m in seen} == {"US"}
        detail = client.get(f"/api/strategy-lab/{job_id}").json()
        assert detail["result"]["market"] == "US" and detail["result"]["totals"]["trades"] > 0
        ev = client.post(f"/api/strategy-lab/{job_id}/evaluate", json={"exits": ["cross"], "stop": "ATR"})
        assert ev.status_code == 200 and ev.json()["currency"] == "USD"
        assert client.post(f"/api/strategy-lab/{job_id}/apply", json={"exits": ["cross"]}).status_code == 400
