"""Practice desk orders can fill after the close. Real Groww orders cannot."""
from __future__ import annotations

import pytest

from app import state
from app.services import manual_desk
from app.services.manual_desk import ManualOrderRejected
from app.services.market_data import DataSource, FeedHealth, market_data
from app.services.paper_engine import PaperEngine


def _closed_health() -> FeedHealth:
    return FeedHealth(
        source="live",
        session="CLOSED",
        market_open=False,
        connected=True,
        last_tick_at=None,
        last_change_at=None,
        stale=False,
        error=None,
        symbols=1,
        poll_interval_sec=2.0,
    )


@pytest.fixture
def desk(monkeypatch, tmp_path):
    # Each test starts with no real order in an unknown state, and keeps its own file of them.
    monkeypatch.setenv("MANUAL_UNKNOWN_FILE", str(tmp_path / "manual_unknown.json"))
    monkeypatch.setattr(manual_desk, "_unknown", {})
    monkeypatch.setattr(manual_desk, "_sending", {})
    monkeypatch.setattr(manual_desk, "_loaded", True)
    engine = PaperEngine()
    monkeypatch.setattr(state, "manual_engine", engine)
    monkeypatch.setattr(state, "manual_live", False)
    monkeypatch.setattr(
        state,
        "latest_quotes",
        {"WIPRO": {"ltp": 100.0, "bid": 99.9, "ask": 100.1, "volume": 1}},
    )
    monkeypatch.setattr(market_data, "source", DataSource.LIVE)
    monkeypatch.setattr(market_data, "health", _closed_health)
    monkeypatch.setattr(manual_desk.instrument_master, "get", lambda _symbol: None)

    async def margin():
        return {
            "funds_source": "paper",
            "margin_available": 1_000_000,
            "balance": 100_000,
            "max_leverage": 50,
            "open_exposure": 0,
        }

    async def record_open_trade(**_kwargs):
        return 7

    async def publish(*_args, **_kwargs):
        return None

    async def trade_opened(**_kwargs):
        return None

    monkeypatch.setattr(manual_desk, "margin_snapshot", margin)
    monkeypatch.setattr(manual_desk, "record_open_trade", record_open_trade)
    monkeypatch.setattr(manual_desk.broadcaster, "publish", publish)
    monkeypatch.setattr(manual_desk.notifications, "trade_opened", trade_opened)
    return engine


@pytest.mark.asyncio
async def test_practice_buy_fills_after_the_close(desk):
    fill = await manual_desk.place(symbol="WIPRO", side="BUY", quantity=1)
    assert fill.order_id.startswith("PAPER-")
    assert fill.symbol == "WIPRO"
    assert fill.quantity == 1
    assert "WIPRO" in desk.positions


@pytest.mark.asyncio
async def test_real_groww_buy_waits_until_the_open(desk, monkeypatch):
    monkeypatch.setattr(state, "manual_live", True)
    with pytest.raises(ManualOrderRejected) as exc:
        await manual_desk.place(symbol="WIPRO", side="BUY", quantity=1)
    assert exc.value.status_code == 409
    assert "09:15" in exc.value.reason
    assert "WIPRO" not in desk.positions


def _open_health() -> FeedHealth:
    closed = _closed_health()
    return FeedHealth(
        source=closed.source,
        session="OPEN",
        market_open=True,
        connected=True,
        last_tick_at=closed.last_tick_at,
        last_change_at=closed.last_change_at,
        stale=False,
        error=None,
        symbols=1,
        poll_interval_sec=2.0,
    )


def _arm_live(monkeypatch):
    monkeypatch.setattr(state, "manual_live", True)
    monkeypatch.setattr(market_data, "health", _open_health)

    async def margin():
        return {
            "funds_source": "groww",
            "margin_available": 1_000_000,
            "balance": 100_000,
            "max_leverage": 1,
            "open_exposure": 0,
            "funds_error": None,
        }

    monkeypatch.setattr(manual_desk, "margin_snapshot", margin)


@pytest.mark.asyncio
async def test_live_order_without_a_groww_id_is_not_booked(desk, monkeypatch):
    from app.brokers.base import OrderResult

    _arm_live(monkeypatch)

    class Client:
        async def is_token_valid(self):
            return True

        async def place_order(self, _order):
            return OrderResult(broker_order_id="", status="PLACED", message="Invalid trading symbol.")

    monkeypatch.setattr("app.services.groww_funds.groww_client", lambda: Client())
    with pytest.raises(ManualOrderRejected) as exc:
        await manual_desk.place(symbol="WIPRO", side="BUY", quantity=1)
    assert exc.value.status_code == 502
    assert "Invalid trading symbol" in exc.value.reason
    assert "WIPRO" not in desk.positions


@pytest.mark.asyncio
async def test_live_order_books_only_the_groww_id(desk, monkeypatch):
    from app.brokers.base import OrderResult

    _arm_live(monkeypatch)

    class Client:
        async def is_token_valid(self):
            return True

        async def place_order(self, _order):
            return OrderResult(broker_order_id="GMKTESTORDER1", status="EXECUTED", filled_price=100.0)

        async def get_order_fill(self, order_id):
            assert order_id == "GMKTESTORDER1"
            return "EXECUTED", 100.0

    monkeypatch.setattr("app.services.groww_funds.groww_client", lambda: Client())
    fill = await manual_desk.place(symbol="WIPRO", side="BUY", quantity=1)
    assert fill.sent_to_groww is True
    assert fill.order_id == "GMKTESTORDER1"
    assert fill.status == "EXECUTED"
    assert fill.filled_price == 100.0
    assert desk.positions["WIPRO"].order_id == "GMKTESTORDER1"


@pytest.mark.asyncio
async def test_practice_position_is_not_sold_on_groww(desk, monkeypatch):
    await manual_desk.place(symbol="WIPRO", side="BUY", quantity=1)
    assert desk.positions["WIPRO"].order_id.startswith("PAPER-")
    monkeypatch.setattr(state, "manual_live", True)

    async def explode(_order):
        raise AssertionError("a practice close must not call Groww")

    async def settle(symbol, _reason, account=None, exit_price=None):
        assert exit_price is None
        state.manual_engine.positions.pop(symbol, None)

        class _Closed:
            pnl = 0.0
            exit_price = 100.0

        return _Closed(), None

    monkeypatch.setattr(manual_desk, "_send_groww_order", explode)
    monkeypatch.setattr(manual_desk, "close_and_settle", settle)
    await manual_desk.close("WIPRO")
    assert "WIPRO" not in desk.positions


@pytest.mark.asyncio
async def test_a_rejected_desk_exit_is_not_retried_on_the_next_tick(desk, monkeypatch):
    manual_desk._exiting.clear()
    manual_desk._exit_blocked_until.clear()
    await manual_desk.place(symbol="WIPRO", side="BUY", quantity=1, stop_loss=90)
    calls: list[str] = []

    async def boom(symbol, reason="MANUAL CLOSE"):
        calls.append(reason)
        raise ManualOrderRejected("Intraday orders are not available as market is about to close")

    monkeypatch.setattr(manual_desk, "close", boom)
    await manual_desk.monitor_tick("WIPRO", 80)
    await manual_desk.monitor_tick("WIPRO", 80)
    assert calls == ["DESK STOP-LOSS HIT"]


# ---- Real desk orders whose answer is lost: unknown, never "not placed" ------------------------------------------------

class LostClient:
    """A Groww order client whose place answers can be lost. `book` is what Groww really holds (ref -> order)."""

    def __init__(self, *, lose=False, find_works=True, fill=100.0):
        self.lose, self.find_works, self.fill = lose, find_works, fill
        self.book: dict[str, dict] = {}
        self.placed: list = []

    async def is_token_valid(self):
        return True

    async def place_order(self, order):
        from app.brokers.base import BrokerOrderUnknown, OrderResult

        oid = f"GMK{len(self.book) + 1}"
        self.book[order.ref] = {"order_id": oid, "status": "EXECUTED", "price": self.fill}
        self.placed.append((order.side, order.quantity, order.ref))
        if self.lose:
            raise BrokerOrderUnknown("read timed out", order.ref)
        return OrderResult(broker_order_id=oid, status="EXECUTED", filled_price=self.fill)

    async def find_order(self, ref):
        from app.brokers.base import BrokerOrderError

        if not self.find_works:
            raise BrokerOrderError("lookup failed")
        return self.book.get(ref)

    async def get_order_fill(self, order_id):
        for o in self.book.values():
            if o["order_id"] == order_id:
                return o["status"], o["price"]
        return "", None


def _quiet_alerts(monkeypatch):
    sent: list = []
    monkeypatch.setattr(manual_desk, "_schedule_alert", lambda text, critical=False: sent.append((critical, text)))
    return sent


@pytest.mark.asyncio
async def test_a_lost_answer_found_by_reference_is_booked(desk, monkeypatch):
    _arm_live(monkeypatch)
    client = LostClient(lose=True)
    monkeypatch.setattr("app.services.groww_funds.groww_client", lambda: client)
    _quiet_alerts(monkeypatch)
    fill = await manual_desk.place(symbol="WIPRO", side="BUY", quantity=2)
    assert fill.order_id == "GMK1" and desk.positions["WIPRO"].order_id == "GMK1"
    assert not manual_desk._unknown and not manual_desk._sending


@pytest.mark.asyncio
async def test_a_lost_answer_still_unknown_blocks_the_stock_alerts_and_is_booked_once_known(desk, monkeypatch):
    _arm_live(monkeypatch)
    client = LostClient(lose=True, find_works=False)
    monkeypatch.setattr("app.services.groww_funds.groww_client", lambda: client)
    sent = _quiet_alerts(monkeypatch)
    with pytest.raises(ManualOrderRejected) as exc:
        await manual_desk.place(symbol="WIPRO", side="BUY", quantity=2)
    assert "check WIPRO on Groww" in exc.value.reason and "not placed" not in exc.value.reason.lower()
    assert "WIPRO" not in desk.positions and "WIPRO" in manual_desk._unknown
    assert any(critical and "WIPRO" in text for critical, text in sent)  # told at once, with a call
    with pytest.raises(ManualOrderRejected) as again:
        await manual_desk.place(symbol="WIPRO", side="BUY", quantity=2)  # no repeat order while unknown
    assert again.value.status_code == 409 and len(client.placed) == 1
    client.find_works = True
    await manual_desk.resolve_unknown(force=True)
    assert desk.positions["WIPRO"].order_id == "GMK1" and not manual_desk._unknown
    assert len(client.placed) == 1


@pytest.mark.asyncio
async def test_a_lost_exit_is_never_sent_twice_and_closes_once_known(desk, monkeypatch):
    _arm_live(monkeypatch)
    client = LostClient()
    monkeypatch.setattr("app.services.groww_funds.groww_client", lambda: client)
    _quiet_alerts(monkeypatch)
    await manual_desk.place(symbol="WIPRO", side="BUY", quantity=2)
    closed: list = []

    async def settle(symbol, _reason, account=None, exit_price=None):
        state.manual_engine.positions.pop(symbol, None)
        closed.append(exit_price)

        class _Closed:
            pnl = 0.0

        _Closed.exit_price = exit_price
        return _Closed(), None

    monkeypatch.setattr(manual_desk, "close_and_settle", settle)
    client.lose, client.find_works = True, False
    with pytest.raises(ManualOrderRejected):
        await manual_desk.close("WIPRO")
    assert "WIPRO" in desk.positions and "WIPRO" in manual_desk._unknown
    with pytest.raises(ManualOrderRejected) as again:
        await manual_desk.close("WIPRO")  # a second exit could sell twice
    assert again.value.status_code == 409
    assert [p[0] for p in client.placed] == ["BUY", "SELL"]
    client.find_works = True
    await manual_desk.resolve_unknown(force=True)
    assert "WIPRO" not in desk.positions and closed == [100.0] and not manual_desk._unknown


@pytest.mark.asyncio
async def test_an_order_groww_never_got_clears_only_after_a_minute_of_not_found(desk, monkeypatch):
    _arm_live(monkeypatch)
    client = LostClient(lose=True, find_works=False)

    async def place_nothing(order):
        from app.brokers.base import BrokerOrderUnknown

        client.placed.append((order.side, order.quantity, order.ref))
        raise BrokerOrderUnknown("connection reset", order.ref)  # it never reached Groww

    client.place_order = place_nothing
    monkeypatch.setattr("app.services.groww_funds.groww_client", lambda: client)
    _quiet_alerts(monkeypatch)
    with pytest.raises(ManualOrderRejected):
        await manual_desk.place(symbol="WIPRO", side="BUY", quantity=2)
    client.find_works = True  # from now on Groww answers "no such order"
    clock = {"t": 1000.0}
    monkeypatch.setattr(manual_desk.time, "monotonic", lambda: clock["t"])
    await manual_desk.resolve_unknown(force=True)
    assert "WIPRO" in manual_desk._unknown  # not found once is not "never placed"
    clock["t"] += 61
    await manual_desk.resolve_unknown(force=True)
    assert not manual_desk._unknown


@pytest.mark.asyncio
async def test_a_restart_in_the_middle_of_a_desk_order_still_knows_it(desk, monkeypatch):
    _arm_live(monkeypatch)
    client = LostClient(find_works=False)
    monkeypatch.setattr("app.services.groww_funds.groww_client", lambda: client)
    _quiet_alerts(monkeypatch)

    async def crash(order):
        from app.brokers.base import OrderResult  # noqa: F401

        client.book[order.ref] = {"order_id": "GMK9", "status": "EXECUTED", "price": 100.0}
        raise KeyboardInterrupt  # the process dies right after the order went in

    client.place_order = crash
    with pytest.raises(KeyboardInterrupt):
        await manual_desk.place(symbol="WIPRO", side="BUY", quantity=2)
    # A new process: the lists in memory are gone, the file is not.
    monkeypatch.setattr(manual_desk, "_unknown", {})
    monkeypatch.setattr(manual_desk, "_sending", {})
    monkeypatch.setattr(manual_desk, "_loaded", False)
    assert "check WIPRO on Groww" in manual_desk.blocked("WIPRO")
    client.find_works = True
    await manual_desk.resolve_unknown(force=True)
    assert desk.positions["WIPRO"].order_id == "GMK9" and not manual_desk._unknown


def _broker_with(sdk):
    from app.brokers.groww_client import GrowwClient

    client = GrowwClient()
    client._sdk, client._access_token = sdk, "token"
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("code,unknown", [("GA000", True), ("GA003", True), ("GA006", True), ("GA007", True),
                                          ("GA099", True), ("GA001", False), ("GA005", False)])
async def test_the_desk_broker_reads_groww_codes_the_same_way(code, unknown):
    from growwapi.groww.exceptions import GrowwAPIException

    from app.brokers.base import BrokerOrderError, BrokerOrderUnknown, OrderRequest

    class Sdk:
        def place_order(self, **kw):
            assert kw["order_reference_id"]
            raise GrowwAPIException("x", code)

    with pytest.raises(BrokerOrderError) as exc:
        await _broker_with(Sdk()).place_order(OrderRequest(symbol="WIPRO", side="BUY", quantity=1))
    assert isinstance(exc.value, BrokerOrderUnknown) is unknown


@pytest.mark.asyncio
async def test_the_desk_broker_calls_a_reply_without_an_order_id_unknown_and_finds_it_by_reference():
    from growwapi.groww.exceptions import GrowwAPINotFoundException

    from app.brokers.base import BrokerOrderUnknown, OrderRequest

    class Sdk:
        def place_order(self, **kw):
            self.ref = kw["order_reference_id"]
            return {"order_status": "NEW"}

        def get_order_status_by_reference(self, *, order_reference_id, **_kw):
            if order_reference_id != self.ref:
                raise GrowwAPINotFoundException()
            return {"groww_order_id": "GMK5", "order_status": "EXECUTED", "average_fill_price": 101.5}

    sdk = Sdk()
    client = _broker_with(sdk)
    with pytest.raises(BrokerOrderUnknown) as exc:
        await client.place_order(OrderRequest(symbol="WIPRO", side="BUY", quantity=1))
    assert exc.value.ref == sdk.ref
    assert await client.find_order(sdk.ref) == {"order_id": "GMK5", "status": "EXECUTED", "price": 101.5}
    assert await client.find_order("PTNOSUCH") is None
