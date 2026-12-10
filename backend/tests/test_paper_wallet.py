"""Practice wallet for the PAPER bots: margin blocked per entry, loans when short.

PAPER only, local fills (stub Groww session). Replays share the wallet;
LIVE and the research engines never touch it, and with no money loaded PAPER
trades as before.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

IST = ZoneInfo("Asia/Kolkata")
NOW = dt.datetime(2026, 9, 29, 10, 30, tzinfo=IST)


@pytest.fixture
def eng(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/sma.db")
    monkeypatch.setattr("strategy_engine._schedule_whatsapp", lambda _msg: None)
    monkeypatch.setattr("groww_client.desk_session_token", lambda: "")
    monkeypatch.setattr("groww_client._env_access_token", lambda: "")
    import database

    database.reset_engine()
    database.init_db()
    from groww_client import GrowwClient
    from strategy_engine import StrategyEngine

    engine = StrategyEngine(broker=GrowwClient(mode="PAPER"))
    yield engine
    database.reset_engine()


def _cfg(eng, symbol: str = "RELIANCE", qty: int = 100):
    import database
    from models import BotConfig

    with database.session_factory()() as db:
        row = db.get(BotConfig, 1)
        row.symbol = symbol
        row.trade_symbols = symbol
        row.qty = qty
        row.use_stop = False
        db.commit()
    return eng.load_config()


def _load(amount: float):
    """Load money, with the account starting before the test's trades."""
    import database
    import paper_wallet
    from models import PaperWallet

    paper_wallet.add(amount)
    with database.session_factory()() as db:
        db.get(PaperWallet, 1).since = dt.datetime(2026, 1, 1)
        db.commit()


async def _buy(eng, cfg, price: float):
    eng._focus = cfg.symbol
    eng._ltps[cfg.symbol] = price
    await eng._open("LONG", price, 2.0, cfg, NOW)


@pytest.mark.asyncio
async def test_an_entry_blocks_20_percent_and_the_rest_stays_free(eng):
    import paper_wallet

    _load(1000)
    await _buy(eng, _cfg(eng, qty=100), 10.0)  # 100 x Rs 10 = Rs 1,000 -> Rs 200 margin
    w = paper_wallet.summary()
    assert w["blocked"] == pytest.approx(200.0)
    assert w["available"] == pytest.approx(800.0)
    assert w["loan"] == 0
    assert eng.snapshot()["wallet_loan"] is None


@pytest.mark.asyncio
async def test_a_short_balance_borrows_the_gap_and_still_places_the_order(eng):
    import paper_wallet

    _load(100)
    await _buy(eng, _cfg(eng, qty=100), 10.0)  # needs Rs 200, Rs 100 free -> borrow Rs 100
    assert "RELIANCE" in eng.positions  # the order went
    w = paper_wallet.summary()
    assert w["loan"] == pytest.approx(100.0)
    assert w["available"] == pytest.approx(0.0)
    loan = eng.snapshot()["wallet_loan"]
    assert loan["borrowed"] == pytest.approx(100.0) and loan["loan"] == pytest.approx(100.0)
    assert "Loan to pay back" in loan["text"]


@pytest.mark.asyncio
async def test_closing_returns_the_margin_and_the_pnl_before_charges(eng):
    import paper_wallet

    _load(1000)
    cfg = _cfg(eng, qty=100)
    await _buy(eng, cfg, 10.0)
    await eng._exit_now(cfg, 12.0, "MANUAL_CLOSE")  # +Rs 2 x 100 = +Rs 200 before charges
    w = paper_wallet.summary()
    assert w["blocked"] == 0
    assert w["realized"] == pytest.approx(200.0)
    assert w["available"] == pytest.approx(1200.0)


@pytest.mark.asyncio
async def test_repay_pays_the_loan_from_the_free_balance(eng):
    import paper_wallet

    _load(100)
    cfg = _cfg(eng, qty=100)
    await _buy(eng, cfg, 10.0)  # loan Rs 100
    await eng._exit_now(cfg, 10.0, "MANUAL_CLOSE")  # margin back, flat P&L: Rs 200 free, Rs 100 owed
    w = paper_wallet.repay()
    assert w["loan"] == 0
    assert w["available"] == pytest.approx(100.0)


@pytest.mark.asyncio
async def test_no_money_loaded_trades_as_before(eng):
    import paper_wallet

    await _buy(eng, _cfg(eng, qty=100), 10.0)
    assert "RELIANCE" in eng.positions
    assert paper_wallet.summary()["active"] is False
    assert eng.snapshot()["wallet_loan"] is None


def test_replays_use_the_wallet_and_research_engines_never_do():
    from bots import BotEngine
    from replay import ReplayEngine
    from research import ResearchEngine
    from sma_research.replayer import ResearchEngine as StockResearchEngine
    from strategy_engine import StrategyEngine

    assert StrategyEngine.uses_wallet and BotEngine.uses_wallet and ReplayEngine.uses_wallet
    assert not ResearchEngine.uses_wallet and not StockResearchEngine.uses_wallet


def _run(created_at: dt.datetime) -> int:
    import database
    from models import ReplayRun

    with database.session_factory()() as db:
        run = ReplayRun(created_at=created_at, start_date="2026-09-01", end_date="2026-09-01")
        db.add(run)
        db.commit()
        return run.id


@pytest.mark.asyncio
async def test_a_replay_entry_blocks_margin_and_its_pnl_comes_back(eng):
    import paper_wallet

    _load(1000)
    eng.run_id = _run(dt.datetime(2026, 9, 1, 18, 0))  # a run started after the wallet opened
    cfg = _cfg(eng, qty=100)
    cfg.trading_mode = "REPLAY"
    await _buy(eng, cfg, 10.0)  # replayed day is in the past; the run's start counts
    w = paper_wallet.summary()
    assert w["blocked"] == pytest.approx(200.0) and w["available"] == pytest.approx(800.0)
    assert w["open"][0]["replay"] is True
    await eng._exit_now(cfg, 11.0, "MANUAL_CLOSE")  # +Rs 100 before charges
    w = paper_wallet.summary()
    assert w["blocked"] == 0 and w["available"] == pytest.approx(1100.0)


@pytest.mark.asyncio
async def test_a_short_replay_borrows_like_paper(eng):
    import paper_wallet

    _load(50)
    eng.run_id = _run(dt.datetime(2026, 9, 1, 18, 0))
    cfg = _cfg(eng, qty=100)
    cfg.trading_mode = "REPLAY"
    await _buy(eng, cfg, 10.0)  # needs Rs 200, Rs 50 free
    w = paper_wallet.summary()
    assert w["loan"] == pytest.approx(150.0)
    assert w["last_loan"]["replay"] is True
    assert "replay entry" in paper_wallet.loans()[0]["note"]


def test_replay_runs_before_the_wallet_opened_do_not_count(eng):
    import database
    import paper_wallet
    from models import TradeLog

    _load(1000)
    old = _run(dt.datetime(2025, 12, 1, 18, 0))
    with database.session_factory()() as db:
        db.add(TradeLog(
            date="2025-11-28", symbol="TCS", direction="LONG", qty=10, entry_time=dt.datetime(2025, 11, 28, 10, 0),
            entry_price=100.0, ma_cross_price=100.0, atr_at_entry=1.0, sl_trigger_price=99.0,
            exit_time=dt.datetime(2025, 11, 28, 11, 0), exit_price=150.0, gross_pnl=500.0, mode="REPLAY", run_id=old, bot=1,
        ))
        db.commit()
    assert paper_wallet.summary()["available"] == pytest.approx(1000.0)


def test_load_limits_and_api(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app

    with TestClient(app) as client:
        assert client.get("/api/wallet").json()["active"] is False
        assert client.post("/api/wallet/add", json={"amount": 0}).status_code == 422
        assert client.post("/api/wallet/add", json={"amount": 1_000_000_001}).status_code == 422
        w = client.post("/api/wallet/add", json={"amount": 1_000_000_000}).json()
        assert w["active"] and w["available"] == 1_000_000_000
        assert client.put("/api/wallet/margin", json={"margin_pct": 100}).json()["margin_pct"] == 100
        assert client.post("/api/wallet/withdraw", json={"amount": 2_000_000_000}).status_code == 422
        assert client.post("/api/wallet/withdraw", json={"amount": 1}).json()["available"] == 999_999_999
        assert client.post("/api/wallet/repay", json={}).status_code == 422  # nothing owed
        assert client.post("/api/wallet/reset").json()["active"] is False
    database.reset_engine()


@pytest.mark.asyncio
async def test_loans_are_kept_as_records_and_repaid_oldest_first(eng):
    import paper_wallet

    _load(100)
    await _buy(eng, _cfg(eng, "RELIANCE", qty=100), 10.0)  # needs 200, 100 free -> loan #1 Rs 100
    await _buy(eng, _cfg(eng, "TCS", qty=10), 30.0)  # needs 60, 0 free -> loan #2 Rs 60
    loans = paper_wallet.loans()
    assert [(l["symbol"], l["amount"], l["status"]) for l in loans] == [("TCS", 60.0, "OPEN"), ("RELIANCE", 100.0, "OPEN")]
    first = loans[-1]
    assert first["bot"] == 1 and first["qty"] == 100 and first["price"] == 10.0 and first["need"] == 200.0
    assert paper_wallet.summary()["loan"] == pytest.approx(160.0)
    assert paper_wallet.summary()["open_loans"] == 2

    paper_wallet.add(130)  # free 130
    paper_wallet.repay(130)  # clears loan #1 (100) and 30 of loan #2
    by_symbol = {l["symbol"]: l for l in paper_wallet.loans()}
    assert by_symbol["RELIANCE"]["status"] == "REPAID" and by_symbol["RELIANCE"]["due"] == 0
    assert by_symbol["TCS"]["repaid"] == pytest.approx(30.0) and by_symbol["TCS"]["due"] == pytest.approx(30.0)
    assert paper_wallet.summary()["loan"] == pytest.approx(30.0)

    lines = paper_wallet.statement()
    assert [l["kind"] for l in lines] == ["REPAY", "ADD", "LOAN", "LOAN", "ADD"]
    assert lines[0]["amount"] == 130.0 and lines[0]["loan_after"] == pytest.approx(30.0)
    assert "RELIANCE" in lines[0]["note"] and "TCS" in lines[0]["note"]


def test_close_writes_off_the_loan_on_the_statement(eng):
    import paper_wallet

    paper_wallet.add(50)
    paper_wallet.set_margin(50)
    paper_wallet.reset()
    kinds = [l["kind"] for l in paper_wallet.statement()]
    assert kinds == ["RESET", "MARGIN", "ADD"]
    assert "Margin 20% -> 50%" in paper_wallet.statement()[1]["note"]


@pytest.mark.asyncio
async def test_a_locked_wallet_refuses_instead_of_borrowing_when_set_not_to_cut(eng):
    import paper_wallet
    from strategy_engine import SlCancelFailed

    _load(100)
    paper_wallet.set_lock(True)
    paper_wallet.set_fit(False)  # the old way: refuse rather than buy fewer shares
    with pytest.raises(SlCancelFailed, match="Wallet is locked"):
        await _buy(eng, _cfg(eng, qty=100), 10.0)  # needs Rs 200, Rs 100 free
    assert "RELIANCE" not in eng.positions  # no order
    w = paper_wallet.summary()
    assert w["locked"] and w["loan"] == 0 and w["blocked"] == 0
    await _buy(eng, _cfg(eng, qty=50), 10.0)  # Rs 100 margin: fits, still goes
    assert "RELIANCE" in eng.positions
    kinds = [e["kind"] for e in paper_wallet.statement()]
    assert "LOCK" in kinds and "LOAN" not in kinds


@pytest.mark.asyncio
async def test_replays_are_locked_too_and_unlocking_borrows_again(eng):
    import paper_wallet

    _load(100)
    paper_wallet.set_lock(True)
    with pytest.raises(paper_wallet.WalletLocked):
        paper_wallet.cover("SBIN", 100, 10.0, replay=True)  # a backtest trades only the money there is
    assert paper_wallet.summary()["loan"] == 0
    paper_wallet.set_lock(False)
    assert paper_wallet.summary()["locked"] is False
    await _buy(eng, _cfg(eng, qty=300), 10.0)  # Rs 600 margin, Rs 100 free: borrows again
    assert "RELIANCE" in eng.positions and paper_wallet.summary()["loan"] == pytest.approx(500.0)


def test_auto_quantity_from_the_free_balance(eng):
    import paper_wallet

    assert paper_wallet.auto_plan() is None  # off and no money
    _load(10_000)
    assert paper_wallet.auto_plan() is None  # money but switched off
    paper_wallet.set_auto_qty(True, 10)
    plan = paper_wallet.auto_plan()
    assert plan == {"free": 10_000, "pct": 10, "margin_pct": 20.0}
    # 10% of Rs 10,000 = Rs 1,000 margin = Rs 5,000 of stock at 5x: 50 shares at Rs 100, 3 at Rs 1,500.
    assert paper_wallet.qty_for(100.0, plan) == 50
    assert paper_wallet.qty_for(1500.0, plan) == 3
    assert paper_wallet.qty_for(6000.0, plan) == 0
    assert paper_wallet.qty_for(None, plan) == 0
    with pytest.raises(ValueError):
        paper_wallet.set_auto_qty(True, 0)


def test_arming_a_paper_stock_sets_the_auto_quantity(eng, monkeypatch):
    import paper_wallet
    from fastapi.testclient import TestClient

    import main

    _load(10_000)
    paper_wallet.set_auto_qty(True, 10)
    monkeypatch.setattr(main, "news_prices", lambda symbols: {s: 100.0 for s in symbols})
    with TestClient(main.app) as client:
        res = client.post("/api/trade-symbols", json={"symbol": "TCS", "armed": True})
        assert res.status_code == 200 and res.json()["auto_qty"]["qty"] == 50
        assert client.get("/api/config/stock/TCS").json()["qty"] == 50
        # Typed their own quantity: left alone.
        res = client.post("/api/trade-symbols", json={"symbol": "INFY", "armed": True, "auto_qty": False})
        assert "auto_qty" not in res.json()
        assert client.get("/api/config/stock/INFY").json()["qty"] != 50
        # The Arm dialogs' preview.
        size = client.get("/api/wallet/size?symbols=TCS,WIPRO").json()
        assert [r["qty"] for r in size["rows"]] == [50, 50] and size["auto_qty"] is True
        assert client.put("/api/wallet/lock", json={"locked": True}).json()["locked"] is True
        assert client.put("/api/wallet/auto-qty", json={"on": False}).json()["auto_qty"] is False
        assert client.put("/api/wallet/auto-qty", json={"on": True, "pct": 500}).status_code == 422


@pytest.mark.asyncio
async def test_a_locked_wallet_buys_as_many_shares_as_the_free_balance_covers(eng):
    """Owner's case: Rs 10 lakh loaded, Rs 9 lakh in trades, Rs 1 lakh free, 1,000 shares at Rs 600 asked.

    1,000 x 600 x 20 % = Rs 1.2 lakh margin > Rs 1 lakh free, so it is cut to 1,00,000 / (600 x 20 %) = 833 shares."""
    import paper_wallet

    _load(1_000_000)
    paper_wallet.set_lock(True)
    assert paper_wallet.summary()["fit_qty"] is True  # on by default
    await _buy(eng, _cfg(eng, symbol="BIGCO", qty=7500), 600.0)  # 7,500 x 600 x 20 % = Rs 9 lakh blocked
    eng.positions.pop("BIGCO")  # keep its margin blocked, free the engine for the next stock
    eng.position = None
    w = paper_wallet.summary()
    assert w["blocked"] == pytest.approx(900_000.0) and w["available"] == pytest.approx(100_000.0)
    assert paper_wallet.fits(1000, 600.0) == (833, paper_wallet.fits(1000, 600.0)[1])
    await _buy(eng, _cfg(eng, symbol="NEXTCO", qty=1000), 600.0)
    pos = eng.positions["NEXTCO"]
    assert pos.qty == 833
    assert "1000 → 833 share(s)" in eng._signals["NEXTCO"] and "wallet locked" in eng._signals["NEXTCO"]
    w = paper_wallet.summary()
    assert w["loan"] == 0 and w["available"] == pytest.approx(100_000 - 833 * 120.0)
    assert "LOAN" not in [e["kind"] for e in paper_wallet.statement()]


@pytest.mark.asyncio
async def test_the_cut_leaves_enough_and_unlocked_wallets_alone(eng):
    import paper_wallet
    from strategy_engine import SlCancelFailed

    _load(100)
    assert paper_wallet.fits(100, 10.0) == (100, None)  # unlocked: full size, the shortfall is borrowed later
    paper_wallet.set_lock(True)
    assert paper_wallet.fits(50, 10.0) == (50, None)  # covered: untouched
    assert paper_wallet.fits(100, 10.0)[0] == 50
    # Not even one share fits: refused, no order.
    with pytest.raises(SlCancelFailed, match="covers 0 of 1"):
        await _buy(eng, _cfg(eng, qty=1), 1000.0)  # one share needs Rs 200, Rs 100 free
    assert "RELIANCE" not in eng.positions
    kinds = [e["kind"] for e in paper_wallet.statement()]
    paper_wallet.set_fit(False)
    assert paper_wallet.fits(100, 10.0) == (100, None) and paper_wallet.summary()["fit_qty"] is False
    assert "FIT_OFF" in [e["kind"] for e in paper_wallet.statement()] and "FIT_OFF" not in kinds


def test_the_route_switches_it(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    from main import app

    with TestClient(app) as client:
        assert client.get("/api/wallet").json()["fit_qty"] is True
        assert client.put("/api/wallet/fit-qty", json={"on": False}).json()["fit_qty"] is False
        assert client.put("/api/wallet/fit-qty", json={"on": True}).json()["fit_qty"] is True
    database.reset_engine()
