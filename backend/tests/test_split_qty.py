"""Special quantity for stocks that had a split or bonus (split_qty.py)."""
from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace as NS

import pytest

import split_qty as sq
from tests.test_replay import db  # noqa: F401 - db is a fixture
from tests.test_split_adjust import FRI, MON, SPLIT, TUE, _run, _tape

DAY = dt.date(2026, 12, 28)
ROWS = [
    {"symbol": "BOSCHLTD", "ex": "2026-12-23", "factor": 4.0, "text": "Bonus 3:1"},
    {"symbol": "BOSCHLTD", "ex": "2026-12-23", "factor": 5.0, "text": "Split"},
    {"symbol": "TECHM", "ex": "2026-11-30", "factor": 2.0, "text": "Bonus 1:1"},
    {"symbol": "UPCO", "ex": "2026-12-20", "factor": 0.1, "text": "Consolidation"},
]


@pytest.fixture
def listed(tmp_path, monkeypatch):
    file = tmp_path / "splits.json"
    file.write_text(json.dumps({"asked": DAY.isoformat(), "first": "2026-01-01", "rows": ROWS}))
    monkeypatch.setenv("SPLITS_FILE", str(file))
    return file


def cfg(mode="TIMES", own=300, days=90, **more):
    return NS(split_qty=mode, split_qty_own=own, split_qty_days=days, **more)


def test_the_quantity(listed):
    q = lambda c, sym="BOSCHLTD", day=DAY, own=False, now=False: sq.quantity(25, c, sym, day, own, now, now)  # noqa: E731
    assert q(cfg()) == 500 and q(cfg("OWN")) == 300 and q(cfg("OFF")) == 25 and q(NS()) == 25
    assert q(cfg(), "TECHM") == 50 and q(cfg(days=20), "TECHM") == 25  # split too long ago
    assert q(cfg(), "INFY") == 25 and q(cfg(), own=True) == 25  # no split; a quantity of its own
    assert q(cfg("OWN", own=0)) == 25
    assert q(cfg(), "UPCO") == 2 and q(cfg("OWN"), "UPCO") == 25  # fewer, dearer shares: never the bigger number
    before = dt.date(2026, 12, 22)
    assert q(cfg(), day=before) == 25 and q(cfg(), day=before, now=True) == 500


def test_a_split_counts_live_only_once_it_really_happened(listed):
    ex = dt.date(2026, 12, 23)
    live = lambda day: sq.quantity(25, cfg(), "BOSCHLTD", day, False)  # noqa: E731
    assert live(ex) == 25 and live(ex + dt.timedelta(days=1)) == 500  # the day itself could still be postponed
    data = json.loads(listed.read_text())
    listed.write_text(json.dumps({**data, "asked": ex.isoformat()}))  # NSE not read again since: not trusted
    assert live(DAY) == 25 and sq.view(DAY, {})["rows"][0]["symbol"] != "BOSCHLTD"
    assert sq.quantity(25, cfg(), "BOSCHLTD", ex, False, backtest=True) == 500  # a past day is known


def test_no_list_is_the_usual_quantity(tmp_path, monkeypatch):
    monkeypatch.setenv("SPLITS_FILE", str(tmp_path / "none.json"))
    assert sq.quantity(25, cfg(), "BOSCHLTD", DAY, False) == 25


def test_the_engine_orders_it_and_a_stocks_own_quantity_wins(db, listed, monkeypatch):  # noqa: F811
    from groww_client import GrowwClient
    from strategy_engine import SNAPSHOT_FIELDS, STOCK_FIELDS, StrategyEngine, settings_for

    assert "split_qty" in SNAPSHOT_FIELDS and not any(f.startswith("split_qty") for f in STOCK_FIELDS)
    eng = StrategyEngine(GrowwClient(mode="PAPER"))
    monkeypatch.setattr(eng, "_now", lambda: dt.datetime(2026, 12, 28, 10, 0))
    row = cfg(qty=25, symbol="TECHM", stock_settings=json.dumps({"BOSCHLTD": {"stock_day_loss": 3500}, "TECHM": {"qty": 7}}))
    assert eng._order_qty(settings_for(row, "TECHM")) == 7
    row.symbol = "BOSCHLTD"
    assert eng._order_qty(settings_for(row, "BOSCHLTD")) == 500


def test_the_settings_card_lists_armed_stocks_first(listed):
    rows = sq.view(DAY, {"TECHM": [1, 4]})["rows"]
    assert [r["symbol"] for r in rows] == ["TECHM", "BOSCHLTD", "UPCO"] and len(rows[1]["splits"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("basis,monday", [("CURRENT", 200), ("OLD", 10)])
async def test_a_backtest_uses_it_on_its_own_days(db, tmp_path, monkeypatch, basis, monday):  # noqa: F811
    from database import session_factory
    from models import BotConfig, TradeLog

    file = tmp_path / "splits.json"
    file.write_text(json.dumps({"rows": [{"symbol": "TCS", **a} for a in SPLIT]}))
    monkeypatch.setenv("SPLITS_FILE", str(file))
    with session_factory()() as s:
        row = s.get(BotConfig, 1)
        row.qty, row.split_qty, row.max_daily_loss = 10, "TIMES", 10_000_000
        s.commit()
    trades, _, page = await _run(monkeypatch, _tape((FRI, MON)), {"price_basis": basis, "split_qty": "TIMES"}, end=TUE)
    with session_factory()() as s:
        got = {(t.date, t.qty) for t in s.query(TradeLog).filter(TradeLog.run_id == page["id"]).all()}
    assert trades and got == {(MON.isoformat(), monday), (TUE.isoformat(), 200)}


def test_the_routes_save_it(db, listed):  # noqa: F811
    from fastapi.testclient import TestClient

    import main

    client = TestClient(main.app)
    assert client.get("/api/config").json()["split_qty"] == "OFF"
    first = client.get("/api/config").json()
    body = {k: first[k] for k in ("qty", "sma_fast", "sma_slow")}
    saved = client.put("/api/config", json={**body, "split_qty": "TIMES", "split_qty_days": 60}).json()
    assert (saved["split_qty"], saved["split_qty_days"], saved["qty"]) == ("TIMES", 60, first["qty"])
    assert client.put("/api/config", json={**body, "split_qty": "MORE"}).status_code == 422
    assert client.get("/api/split-qty").status_code == 200
