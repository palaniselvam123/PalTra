"""Portfolio risk (portfolio_risk.py): limits on what all the bots hold together. Entries only, no order path."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import portfolio_risk as pr
from strategy_engine import StrategyEngine
from tests import replay_audit as ra


def _pos(side, qty, price):
    return SimpleNamespace(direction=side, qty=qty, entry_price=price)


def _bot(number, mode="PAPER", held=None, tapes=None):
    held = held or {}
    return SimpleNamespace(
        bot_id=number, broker=SimpleNamespace(mode=mode),
        positions={k: _pos(*v) for k, v in held.items()}, _ltps={k: v[2] for k, v in held.items()}, _tapes=tapes or {},
    )


def _tape(seed, like=None, sign=1.0, minutes=900):
    """1-minute candles; with `like`, the closes follow that tape's moves (times `sign`) plus a little noise."""
    rng = np.random.default_rng(seed)
    start = int(dt.datetime(2026, 9, 28, 3, 45, tzinfo=dt.timezone.utc).timestamp())
    ts = start + 60 * np.arange(minutes)
    if like is None:
        steps = rng.normal(0, 0.05, minutes)
    else:
        base = np.diff(np.log(like["close"].to_numpy()), prepend=np.log(like["close"].iloc[0])) * 100
        steps = sign * base + rng.normal(0, 0.005, minutes)
    close = 100 * np.exp(np.cumsum(steps) / 100)
    return pd.DataFrame({"ts": ts, "open": close, "high": close, "low": close, "close": close, "volume": np.arange(minutes)})


@pytest.fixture(autouse=True)
def _file(tmp_path, monkeypatch):
    monkeypatch.setenv("PORTFOLIO_RISK_FILE", str(tmp_path / "portfolio_risk.json"))
    monkeypatch.setattr(pr, "_cached", None)
    pr._moves_cache.clear()


def test_off_by_default_and_saved_values_are_bounded():
    assert pr.load().on is False
    s = pr.save({"on": True, "max_positions": 9999, "together_corr": 0.01, "max_gross_rs": -5})
    assert s.on and s.max_positions == 500 and s.together_corr == 0.3 and s.max_gross_rs == 0
    assert pr.load().on is True
    # off = nothing is ever refused, whatever the limits say
    assert pr.verdict(pr.Settings(on=False, max_positions=1), [{"symbol": "A", "side": "LONG", "value": 1.0, "bot": 1}], "B", "LONG", 1.0) is None


def test_exposure_adds_the_bots_up():
    bots = {1: _bot(1, held={"AAA": ("LONG", 10, 100.0)}), 2: _bot(2, held={"AAA": ("LONG", 5, 100.0), "BBB": ("SHORT", 10, 50.0)})}
    exp = pr.exposure(pr.holdings(bots))
    assert exp["positions"] == 3 and exp["long"] == 1500 and exp["short"] == 500
    assert exp["gross"] == 2000 and exp["net"] == 1000 and exp["by_stock"]["AAA"] == 1500


def test_each_limit_refuses_only_past_its_level():
    rows = pr.holdings({1: _bot(1, held={"AAA": ("LONG", 10, 100.0), "BBB": ("LONG", 10, 100.0)})})
    on = lambda **k: pr.Settings(on=True, **k)  # noqa: E731
    assert pr.verdict(on(max_positions=3), rows, "CCC", "LONG", 1000) is None
    assert "limit is 2" in pr.verdict(on(max_positions=2), rows, "CCC", "LONG", 1000)
    assert pr.verdict(on(max_gross_rs=3000), rows, "CCC", "LONG", 1000) is None
    assert "open trades across the bots" in pr.verdict(on(max_gross_rs=2999), rows, "CCC", "LONG", 1000)
    assert "in AAA" in pr.verdict(on(max_stock_rs=1500), rows, "AAA", "LONG", 1000)
    assert pr.verdict(on(max_stock_rs=1500), rows, "CCC", "LONG", 1000) is None
    # net: another buy is refused, a short that brings the bots back toward balance never is
    assert "more bought" in pr.verdict(on(max_net_rs=2500), rows, "CCC", "LONG", 1000)
    assert pr.verdict(on(max_net_rs=2500), rows, "CCC", "SHORT", 1000) is None
    assert pr.verdict(on(max_net_rs=500), rows, "CCC", "SHORT", 1000) is None


def test_correlation_reads_stocks_that_move_together_and_opposite():
    a = _tape(1)
    same, other, mirror = _tape(2, like=a), _tape(3), _tape(4, like=a, sign=-1.0)
    ma = pr.moves(a)
    assert pr.correlation(ma, pr.moves(same)) > 0.9
    assert abs(pr.correlation(ma, pr.moves(other))) < 0.3
    assert pr.correlation(ma, pr.moves(mirror)) < -0.9
    assert pr.correlation(ma, pr.moves(a.head(40))) is None  # too few candles in common: not known
    assert pr.moves(None) is None


def test_the_gate_counts_trades_that_bet_the_same_way_across_bots_and_keeps_books_apart():
    a = _tape(1)
    tapes = {"AAA": a, "SAME": _tape(2, like=a), "MIRROR": _tape(4, like=a, sign=-1.0), "OTHER": _tape(3), "NEW": _tape(5, like=a)}
    b1 = _bot(1, held={"AAA": ("LONG", 10, 100.0)}, tapes=tapes)
    b2 = _bot(2, held={"SAME": ("LONG", 10, 100.0), "MIRROR": ("SHORT", 10, 100.0), "OTHER": ("LONG", 10, 100.0)})
    live = _bot(3, mode="LIVE", held={"AAA": ("LONG", 10, 100.0)})
    g = pr.Guard()
    g.start(lambda: {1: b1, 2: b2, 3: live})
    pr.save({"on": True, "max_together": 3})
    # AAA, SAME and the short in MIRROR all bet with a NEW long: a fourth is refused; OTHER does not count
    why = g.gate(b1, "NEW", "LONG", 10, 100.0)
    assert why and why.startswith("portfolio risk:") and "3 open trade(s)" in why
    assert g.gate(b1, "NEW", "SHORT", 10, 100.0) is None  # the other way is a hedge, not more of the same
    assert g.snapshot()["refused_today"] == 1 and g.snapshot()["recent"][0]["symbol"] == "NEW"
    # the LIVE book holds one trade only: PAPER trades are never counted against it
    pr.save({"max_together": 0, "max_positions": 2})
    assert g.gate(live, "NEW", "LONG", 10, 100.0) is None
    assert g.gate(b1, "NEW", "LONG", 10, 100.0)
    books = {b["mode"]: b for b in g.snapshot()["books"]}
    assert books["PAPER"]["positions"] == 4 and books["LIVE"]["positions"] == 1
    assert any({p["a"], p["b"]} == {"AAA", "SAME"} for p in books["PAPER"]["together"])


def test_a_broken_check_never_blocks_trading(monkeypatch):
    g = pr.Guard()
    g.start(lambda: {1: _bot(1)})
    pr.save({"on": True, "max_positions": 1})
    monkeypatch.setattr(pr, "holdings", lambda bots: 1 / 0)
    assert g.gate(_bot(1), "AAA", "LONG", 1, 1.0) is None


def test_engines_outside_the_bots_are_never_gated():
    g = pr.Guard()
    g.start(lambda: {1: _bot(1, held={"AAA": ("LONG", 1, 1.0)})})
    pr.save({"on": True, "max_positions": 1})
    assert g.gate(_bot(9), "BBB", "LONG", 1, 1.0) is None


@pytest.fixture
def _own_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/risk.db")
    import database

    database.reset_engine()
    database.init_db()
    monkeypatch.setattr("strategy_engine._schedule_whatsapp", lambda msg: None)
    yield
    database.reset_engine()


@pytest.mark.asyncio
async def test_a_refusal_leaves_the_stock_flat_and_exits_still_work(_own_db, monkeypatch):
    """The real engine: with the gate refusing every short, no short is ever opened; longs still open and close."""
    frames = ra.tapes(1)
    until = dt.time(11, 45)
    free = await ra.play("live", frames, {**ra.BASE}, until=until)
    assert {t[1] for t in free.trades} == {"LONG", "SHORT"}
    asked = []

    def gate(engine, symbol, side, qty, price, cfg=None):
        asked.append((symbol, side, qty, price))
        return "portfolio risk: test says no shorts" if side == "SHORT" else None

    monkeypatch.setattr(StrategyEngine, "risk_gate", staticmethod(gate), raising=False)
    gated = await ra.play("live", frames, {**ra.BASE}, until=until)
    assert "portfolio risk: test says no shorts" in gated.error  # said like any other refused entry
    assert gated.trades and {t[1] for t in gated.trades} == {"LONG"}
    assert all(q > 0 and p > 0 for _s, _side, q, p in asked) and any(side == "SHORT" for _s, side, _q, _p in asked)
    assert any(t[6] for t in gated.trades)  # trades the gate let in were closed as usual


def test_sector_limits_count_the_bots_together():
    rows = [{"bot": 1, "symbol": "HDFCBANK", "side": "LONG", "value": 50_000.0}, {"bot": 2, "symbol": "ICICIBANK", "side": "SHORT", "value": 30_000.0}]
    sec = pr.sector_of("HDFCBANK")
    assert sec and pr.sector_of("ICICIBANK") == sec
    assert pr.by_sector(rows)[sec]["positions"] == 2
    s = pr.Settings(on=True, max_sector_positions=2)
    why = pr.verdict(s, rows, "AXISBANK" if pr.sector_of("AXISBANK") == sec else "KOTAKBANK", "LONG", 1.0)
    assert why and sec in why
    s = pr.Settings(on=True, max_sector_rs=90_000)
    assert pr.verdict(s, rows, "ICICIBANK", "LONG", 5_000.0) is None
    assert "90,000" in pr.verdict(s, rows, "ICICIBANK", "LONG", 20_000.0)
    assert pr.verdict(s, rows, "NOTASTOCK", "LONG", 1e9) is None  # a stock in no sector is not counted


def _frame(atr):
    return pd.DataFrame({"atr_14": [atr, atr, atr]})


def test_every_trade_risks_the_same_rupees():
    s = pr.Settings(on=True, risk_per_trade_rs=1_000, risk_max_x=3)
    cfg = SimpleNamespace(use_stop=True, stop_type="ATR", atr_multiplier=2.0)
    calm = SimpleNamespace(_frames={"A": _frame(1.0)})
    wild = SimpleNamespace(_frames={"A": _frame(10.0)})
    # ₹2 a share to the stop → 500 shares, capped at 3 × 100
    assert pr.risk_qty(s, 100, pr.stop_distance(calm, cfg, "A", 100.0))[0] == 300
    # ₹20 a share → 50 shares
    q, note = pr.risk_qty(s, 100, pr.stop_distance(wild, cfg, "A", 100.0))
    assert q == 50 and "₹1,000" in note
    # one share past the ₹ allowed is refused; stop off or no ATR keeps the bot's own quantity
    assert pr.risk_qty(s, 100, 2_000.0)[0] == 0
    assert pr.stop_distance(calm, SimpleNamespace(use_stop=False), "A", 100.0) is None
    assert pr.stop_distance(SimpleNamespace(_frames={}), cfg, "A", 100.0) is None
    assert pr.risk_qty(s, 100, None) == (100, None)


def test_the_volatility_budget_cuts_a_trade_that_adds_to_the_swing_but_not_a_hedge():
    sigma = lambda sym: 0.02  # noqa: E731  2 % a day each
    corr = lambda a, b: 0.9  # noqa: E731
    rows = [{"bot": 1, "symbol": "A", "side": "LONG", "value": 100_000.0}]
    assert abs(pr.book_swing(rows, sigma, corr) - 2_000) < 1
    s = pr.Settings(on=True, vol_budget_rs=3_000)
    # each share of B at ₹100 adds ~₹2 of swing almost one for one: about 520 more shares fit
    q, note, now = pr.vol_qty(s, rows, "B", "LONG", 5_000, 100.0, sigma, corr)
    assert 400 < q < 600 and "3,000" in note and abs(now - 2_000) < 1
    after = pr.book_swing(rows + [{"bot": 2, "symbol": "B", "side": "LONG", "value": q * 100.0}], sigma, corr)
    assert after <= 3_000 + 1
    # a short in B hedges A: never cut until it starts adding swing again
    assert pr.vol_qty(s, rows, "B", "SHORT", 500, 100.0, sigma, corr)[0] == 500
    # over the budget already: more of the same is refused, a hedge still goes
    tight = pr.Settings(on=True, vol_budget_rs=1_000)
    assert pr.vol_qty(tight, rows, "B", "LONG", 10, 100.0, sigma, corr)[0] == 0
    assert pr.vol_qty(tight, rows, "B", "SHORT", 10, 100.0, sigma, corr)[0] == 10


def test_the_gate_returns_the_quantity_to_order():
    a = _tape(1)
    eng = _bot(1, held={"AAA": ("LONG", 1_000, 100.0)}, tapes={"AAA": a, "NEW": _tape(5, like=a)})
    eng._frames = {"NEW": _frame(1.0)}
    g = pr.Guard()
    g.start(lambda: {1: eng})
    cfg = SimpleNamespace(use_stop=True, stop_type="ATR", atr_multiplier=2.0)
    pr.save({"on": True, "risk_per_trade_rs": 100})
    assert g.gate(eng, "NEW", "LONG", 200, 100.0, cfg=cfg) == 50
    assert g.snapshot()["recent"][0]["kind"] == "sized" and g.snapshot()["refused_today"] == 0
    pr.save({"risk_per_trade_rs": 0, "vol_budget_rs": 1.0})
    why = g.gate(eng, "NEW", "LONG", 200, 100.0, cfg=cfg)
    assert isinstance(why, str) and "day swing" in why
    assert g.gate(eng, "NEW", "SHORT", 1, 100.0, cfg=cfg) is None  # a short in a stock that moves with AAA lowers the swing
    book = g.snapshot()["books"][0]
    assert book["swing"] and book["swing"] > 0


@pytest.mark.asyncio
async def test_the_engine_orders_the_quantity_the_gate_gives(_own_db, monkeypatch):
    frames = ra.tapes(1)
    until = dt.time(11, 45)
    monkeypatch.setattr(StrategyEngine, "risk_gate", staticmethod(lambda engine, symbol, side, qty, price, cfg=None: 7), raising=False)
    got = await ra.play("live", frames, {**ra.BASE}, until=until)
    assert got.trades
    assert all(t[4] == 7 for t in got.trades)
