"""MCX desk: the SMA engine on MCX commodity futures, practice money only.

Never sends an order: the feed here is a stub with prices only, and the module is scanned for any Groww order call.
"""
from __future__ import annotations

import datetime as dt
import inspect
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

IST = ZoneInfo("Asia/Kolkata")
EVENING = dt.datetime(2026, 10, 6, 20, 30, tzinfo=IST)  # a Tuesday, NSE long closed, MCX open


class FeedStub:
    """A steadily rising 1-minute tape of one commodity up to `now`."""

    kind = "SIMULATOR"
    error = ""

    def __init__(self, now: dt.datetime, price: float = 5500.0, step: float = 1.0):
        self.now, self.price, self.step = now, price, step
        self.busy = lambda: False

    def frame(self) -> pd.DataFrame:
        end = int(self.now.replace(second=0, microsecond=0).timestamp())
        rows = []
        for i in range(300):
            close = self.price - (299 - i) * self.step
            rows.append({"ts": end - (299 - i) * 60, "open": close - self.step, "high": close + 1, "low": close - self.step - 1,
                         "close": close, "volume": float(100 * (i + 1))})
        return pd.DataFrame(rows)

    async def quote(self, symbol: str):  # noqa: ARG002
        return self.price, self.frame(), "SIMULATOR"

    def multiplier(self, symbol: str) -> int:  # noqa: ARG002
        return 100

    def contract(self, symbol: str):
        from app.services.mcx_contracts import pick

        return pick(symbol, self.now.date(), 5, None)

    def view(self) -> dict:
        return {"kind": self.kind, "error": None}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/mcx.db")
    sent: list[str] = []
    monkeypatch.setattr("strategy_engine._schedule_whatsapp", sent.append)
    import database

    database.reset_engine()
    database.init_db()
    database.alerts = sent
    yield database
    database.reset_engine()


def _engine(now: dt.datetime = EVENING, **feed):
    from mcx_engine import McxEngine

    eng = McxEngine(FeedStub(now, **feed))
    eng._now = lambda: now  # noqa: SLF001
    return eng


def _arm(db, names: str, **values):
    from mcx_engine import MCX_CONFIG_ID, ensure_mcx_config
    from models import BotConfig

    ensure_mcx_config()
    with db.session_factory()() as s:
        row = s.get(BotConfig, MCX_CONFIG_ID)
        row.trade_symbols = names
        row.symbol = names.split(",")[0]
        for key, value in values.items():
            setattr(row, key, value)
        s.commit()


def test_settings_row_is_its_own_and_stays_paper(db):
    from mcx_engine import MCX_CONFIG_ID
    from models import BotConfig

    cfg = _engine().load_config()
    assert cfg.trading_mode == "MCX" and cfg.symbol == "GOLDM" and cfg.trade_symbols == ""
    assert (cfg.qty, cfg.entry_cutoff_time, cfg.square_off_time) == (1, "23:00", "23:15")
    with db.session_factory()() as s:
        assert s.get(BotConfig, MCX_CONFIG_ID).trading_mode == "PAPER"  # the book tag is never stored
        assert s.get(BotConfig, 1).trade_symbols is not None  # bot 1's row untouched


def test_only_commodities_stay_on_the_trade_list(db):
    _arm(db, "CRUDEOIL,TCS,GOLDM")
    assert _engine().load_config().trade_symbols == "CRUDEOIL,GOLDM"


def test_session_is_mcx_hours_not_nse(db):
    eng = _engine()
    assert eng._market_open(EVENING)  # noqa: SLF001
    assert not eng._market_open(EVENING.replace(hour=23, minute=58))  # noqa: SLF001
    assert not eng._market_open(dt.datetime(2026, 10, 10, 12, 0, tzinfo=IST))  # Saturday  # noqa: SLF001
    from strategy_engine import StrategyEngine

    assert not StrategyEngine._market_open(eng, EVENING)  # the stock engines still close at 15:30  # noqa: SLF001


@pytest.mark.asyncio
async def test_evening_trade_in_lots_with_mcx_charges_in_its_own_book(db):
    from models import TradeLog
    from mcx_engine import mcx_charges

    _arm(db, "CRUDEOIL", qty=2)
    eng = _engine()
    eng.status = "RUNNING"
    await eng.tick(EVENING)
    said = await eng.force_order("CRUDEOIL")
    pos = eng.positions.get("CRUDEOIL")
    assert pos is not None, said
    assert pos.direction == "LONG" and pos.qty == 200  # 2 lots × 100 barrels
    eng.feed.price = 5510.0
    await eng.tick(EVENING)
    await eng.close_symbol("CRUDEOIL")
    with db.session_factory()() as s:
        row = s.query(TradeLog).one()
    assert row.mode == "MCX" and row.qty == 200
    assert row.gross_pnl == pytest.approx((row.exit_price - row.entry_price) * 200)
    want = mcx_charges(row.entry_price, row.exit_price, 200)
    assert row.gross_pnl - row.net_pnl == pytest.approx(want["total_charges"])
    assert want["brokerage"] == 40.0  # flat ₹20 an order, not the equity 0.1 %
    book = eng.book("MCX")
    assert book["total"] == 1 and book["rows"][0]["trade_ref"].startswith("M-")
    assert eng.book("PAPER")["total"] == 0


@pytest.mark.asyncio
async def test_no_entry_after_the_evening_cut_off(db):
    from strategy_engine import ForceRefused

    late = EVENING.replace(hour=23, minute=5)
    _arm(db, "CRUDEOIL")
    eng = _engine(late)
    eng.status = "RUNNING"
    await eng.tick(late)
    with pytest.raises(ForceRefused):
        await eng.force_order("CRUDEOIL")


def test_ticks_are_the_commodity_tick_and_stocks_keep_theirs(db):
    import mcx_engine  # noqa: F401 - registers the MCX ticks
    import tick_sizes

    assert tick_sizes.round_price("GOLDM", 130_000.4) == 130_000.0
    assert tick_sizes.round_price("NATURALGAS", 330.07) == pytest.approx(330.1)
    assert tick_sizes.tick_for("SILVER", 150.0) == 0.05  # an NSE name that happens to match keeps the NSE band


def test_feed_keeps_only_session_minutes_with_a_running_volume():
    from mcx_engine import session_bars

    day = dt.datetime(2026, 10, 6, tzinfo=IST)
    at = lambda h, m: int(day.replace(hour=h, minute=m).timestamp())  # noqa: E731
    frame = pd.DataFrame([{"ts": at(h, m), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 10.0}
                          for h, m in ((8, 59), (9, 0), (9, 1), (23, 29), (23, 31))])
    out = session_bars(frame)
    assert [int(t) for t in out["ts"]] == [at(9, 0), at(9, 1), at(23, 29)]  # 6 Oct: US summer time, close 23:30
    assert list(out["volume"]) == [10.0, 20.0, 30.0]


@pytest.mark.asyncio
async def test_scanner_reads_every_commodity_on_the_simulator(monkeypatch):
    monkeypatch.setenv("MCX_FEED", "sim")
    import mcx_scan
    from mcx_engine import McxFeed

    scanner = mcx_scan.McxScanner(McxFeed(sim_seed=3))
    assert scanner.start(5, 9, 21)
    assert not scanner.start(5, 9, 21)  # one pass at a time
    await scanner._task  # noqa: SLF001
    view = scanner.view()
    assert view["state"] == "DONE" and len(view["rows"]) == len(mcx_scan.SYMBOLS)
    row = next(r for r in view["rows"] if r["symbol"] == "GOLDM")
    assert row["ready"] and row["score"] in ("TRENDING", "MIXED", "CHOPPY") and row["atr_lot"] == pytest.approx(row["atr"] * 10, rel=1e-3)
    with pytest.raises(ValueError):
        scanner.start(7, 9, 21, force=True)


def test_closed_tape_drops_the_forming_candle_in_the_evening():
    import mcx_scan

    now = EVENING.replace(minute=32, second=10)
    frame = FeedStub(now).frame()
    cut = mcx_scan.closed_tape(frame, 5, now.timestamp())
    assert int(cut["ts"].iloc[-1]) == int(now.replace(minute=29, second=0).timestamp())


def test_no_groww_order_call_anywhere():
    import mcx_engine
    import mcx_scan

    for module in (mcx_engine, mcx_scan):
        source = inspect.getsource(module)
        for word in ("place_order", "_live_order", "modify_order", "modify_sl", "cancel_order(", "square_off_all"):
            assert word not in source, f"{module.__name__} must not reach Groww's order API ({word})"
