"""LIVE orders whose answer is lost or whose cancel lags (tests/groww_chaos.py, fake Groww; no network, no real order).

Each test forces one fault at one exact moment, so it shows the same thing every run:

* a lost answer is "unknown", never "not placed": the order is found by its own reference id
  (growwapi 1.5.0 `place_order(order_reference_id=...)` / `get_order_status_by_reference`);
* an unfilled order is called cancelled only once Groww shows it cancelled (or filled);
* while an order's state is unknown the stock takes no new entry, no second closing order and no new stop;
* an exit made outside the bot is booked at that trade's own price, not the day's average.
"""
from __future__ import annotations

import asyncio
import random

import pytest

from tests import groww_chaos as chaos


@pytest.fixture
def chaos_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/lost.db")
    monkeypatch.setenv("TRADING_MODE", "PAPER")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    yield
    database.reset_engine()


class ScriptedSdk(chaos.FakeSdk):
    """The fake Groww with no random fault: a fault happens only when a test asks for it.

    `force[name]` is a list of order tags (ENTRY / EXIT / SL, or None for any call) that each make one roll of that
    fault come true; False lets one call through first. `reads_down` makes every order read (status, by reference, positions) fail while true."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.force: dict[str, list] = {}
        self.reads_down = False
        self.lookups_down = False  # only the lookups by reference fail

    def get_order_status_by_reference(self, **kw):
        if self.lookups_down:
            self._enter("get_order_status_by_reference")
            raise chaos.ChaosError("get_order_status_by_reference: read timed out")
        return super().get_order_status_by_reference(**kw)

    def _roll(self, name: str) -> bool:
        queue = self.force.get(name) or []
        if queue and queue[0] is False:
            queue.pop(0)  # this call goes through: the next one is forced
            return False
        if queue and (queue[0] is None or queue[0] == chaos.TAG.get()):
            queue.pop(0)
            return True
        if name in ("read_fail", "positions_fail") and self.reads_down:
            return True
        return False


class Desk:
    """One LIVE bot on the fake Groww, on a simulated clock."""

    def __init__(self, symbols=("AAA",), qty=10, price=500.0, atr_mult=2.5):
        import groww_client
        import strategy_engine as se

        self.symbols, self.qty = list(symbols), qty
        self.log: list[str] = []
        self.clock = chaos.Clock()
        log = lambda text: self.log.append(f"+{self.clock.t:7.2f}  {text}")  # noqa: E731
        self.result = chaos.Result(0, "scripted")
        self.ex = chaos.Exchange(self.clock, random.Random(0), log)
        self.sdk = ScriptedSdk(self.ex, self.clock, random.Random(0), chaos.CALM, log)
        self.alerts: list = []
        for s in self.symbols:
            self.ex.price[s] = price
        self.tapes = {s: chaos._tape(price) for s in self.symbols}
        self._saved = (se.time, se.market_is_open, groww_client.run_bot_call)
        se.time, se.market_is_open, groww_client.run_bot_call = chaos._Time(self.clock), (lambda now=None: True), chaos._inline_call
        chaos._wipe_db()
        client = groww_client.GrowwClient(mode="LIVE", token="chaos-test-token")
        client._sdk = self.sdk
        ex, tapes = self.ex, self.tapes

        async def refresh(symbol):
            return ex.price[symbol], tapes[symbol], "GROWW"

        async def refresh_ltps(names):
            return {}

        client.refresh, client.refresh_ltps = refresh, refresh_ltps
        client.confirm_close = None
        client.place_entry = chaos._tagged(client.place_entry, "ENTRY")
        client.place_exit = chaos._tagged(client.place_exit, "EXIT")
        client.place_sl = chaos._tagged(client.place_sl, "SL")
        client.set_mode = lambda mode, token=None: None
        self.client, self._log = client, log
        self.eng = chaos._new_engine(client, self.clock, self.alerts, "RUNNING", log)
        self.eng.load_config()
        import database
        from models import BotConfig

        with database.session_factory()() as db:
            row = db.get(BotConfig, 1)
            row.trade_symbols, row.symbol, row.trading_mode = ",".join(self.symbols), self.symbols[0], "LIVE"
            row.qty, row.max_trades_per_day = qty, 400
            row.atr_multiplier = atr_mult
            row.entry_cutoff_time, row.square_off_time = "15:00", "15:15"
            db.commit()
        self.monitor = chaos.Monitor(self.ex, self.clock, lambda: self.eng, self.alerts, self.result)
        self.ex.on_change = self.monitor.on_change

    def close(self):
        import groww_client
        import strategy_engine as se

        se.time, se.market_is_open, groww_client.run_bot_call = self._saved

    async def passes(self, n: int = 1, gap: float = 1.0):
        for _ in range(n):
            start = self.clock.t
            try:
                await self.eng.tick(self.clock.now())
            except Exception as exc:  # noqa: BLE001 - `run` carries on the same way
                self._log(f"pass raised {type(exc).__name__}: {exc}")
            self.clock.t = max(self.clock.t, start + gap)
            self.ex.advance()
            self.monitor.step()

    async def enter(self, symbol="AAA", signal="BULLISH"):
        from strategy_engine import ForceRefused

        try:
            return await self.eng.direct_order(symbol, signal, why="NEWS")
        except (ForceRefused, Exception) as exc:  # noqa: BLE001
            return f"refused: {exc}"

    def restart(self):
        self._log("=== restart ===")
        self.eng = chaos._new_engine(self.client, self.clock, self.alerts, "RUNNING", self._log)
        self.eng.restore_open_books()

    def settle(self):
        self.monitor.settle()
        return self.result

    def critical(self, word: str) -> bool:
        return any(critical and word in text for _t, text, critical, _c in self.alerts)

    def report(self) -> str:
        return self.result.report() + "\n" + "\n".join(self.log[-60:])


@pytest.fixture
def desk(chaos_db):
    made = []

    def make(**kw):
        d = Desk(**kw)
        made.append(d)
        return d

    yield make
    for d in made:
        d.close()


def _working(ex, symbol, tag):
    return [o for o in ex.working(symbol) if o.tag == tag]


@pytest.mark.asyncio
async def test_entry_answer_lost_is_found_by_reference_and_booked_with_its_stop(desk):
    d = desk()
    await d.passes(2)
    d.sdk.force["place_lost"] = ["ENTRY"]
    out = await d.enter()
    await d.passes(5)
    pos = d.eng.positions.get("AAA")
    assert pos is not None and pos.qty == 10, d.report()
    assert d.ex.net["AAA"] == 10 and [o.id for o in _working(d.ex, "AAA", "SL")] == [pos.sl_order_id], d.report()
    assert "opened" in str(out), out
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_entry_answer_lost_while_reads_fail_blocks_the_stock_alerts_and_books_it_later(desk):
    d = desk()
    await d.passes(2)
    d.sdk.force["place_lost"] = ["ENTRY"]
    d.sdk.reads_down = True
    out = await d.enter()
    assert "refused" in str(out) and d.ex.net["AAA"] == 10  # Groww filled it; the bot does not know yet
    again = await d.enter("AAA", "BEARISH")
    assert "not known yet" in again, again  # no second entry while the first is unknown
    await d.passes(15)
    assert d.critical("AAA"), d.report()  # unknown for a while: the owner is told
    assert "AAA" not in d.eng.positions
    d.sdk.reads_down = False
    await d.passes(5)
    pos = d.eng.positions.get("AAA")
    assert pos is not None and pos.direction == "LONG" and pos.qty == 10, d.report()
    assert pos.sl_order_id and _working(d.ex, "AAA", "SL"), d.report()
    assert not d.eng._lost
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_an_entry_that_never_reached_groww_clears_and_the_next_one_goes(desk):
    d = desk()
    await d.passes(2)
    d.sdk.force["place_fail"] = ["ENTRY"]
    out = await d.enter()
    assert "refused" in str(out) and not d.ex.net.get("AAA")
    await d.passes(70)  # Groww keeps saying it has no such order for LOST_ABSENT_SEC: taken as never placed
    assert not d.eng._lost, d.report()
    out = await d.enter()
    assert "opened" in str(out), out
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_stop_answer_lost_no_exit_is_sent_next_to_it(desk):
    d = desk()
    await d.passes(2)
    d.sdk.force["place_lost"] = ["SL"]
    await d.enter()
    await d.passes(3)
    assert not [o for o in d.ex.orders.values() if o.tag == "EXIT"], d.report()
    pos = d.eng.positions.get("AAA")
    stops = _working(d.ex, "AAA", "SL")
    assert pos is not None and len(stops) == 1 and pos.sl_order_id == stops[0].id, d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_stop_answer_lost_while_reads_fail_is_adopted_later_never_doubled(desk):
    d = desk()
    await d.passes(2)
    d.sdk.force["place_lost"] = ["SL"]
    d.sdk.lookups_down = True
    await d.enter()
    assert d.critical("AAA"), d.report()  # the stop is not known: told at once
    await d.passes(10)
    d.sdk.lookups_down = False
    await d.passes(10)
    stops = _working(d.ex, "AAA", "SL")
    pos = d.eng.positions.get("AAA")
    assert pos is not None and len(stops) == 1 and pos.sl_order_id == stops[0].id, d.report()
    assert not [o for o in d.ex.orders.values() if o.tag == "EXIT"], d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_exit_answer_lost_no_second_exit_and_no_stop_next_to_it(desk):
    d = desk(atr_mult=6.0)
    await d.passes(2)
    await d.enter()
    await d.passes(2)
    d.sdk.force["place_lost"] = ["EXIT"]
    d.sdk.force["no_fill"] = ["EXIT"]  # the lost exit rests on Groww, unfilled
    d.sdk.lookups_down = True
    try:
        await d.eng.close_symbol("AAA")
    except Exception:  # noqa: BLE001 - a plain refusal: the exit's state is unknown
        pass
    await d.passes(12)
    exits = [o for o in d.ex.orders.values() if o.tag == "EXIT"]
    assert len(exits) == 1, d.report()  # never a second closing order
    assert not _working(d.ex, "AAA", "SL"), d.report()  # and no new stop next to the working exit
    assert "DOUBLE_EXIT" not in d.result.codes, d.report()
    d.sdk.lookups_down = False
    await d.passes(10)  # found working: cancelled (confirmed), then the stop goes back
    pos = d.eng.positions.get("AAA")
    assert pos is not None and pos.sl_order_id and [o.id for o in _working(d.ex, "AAA", "SL")] == [pos.sl_order_id], d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_exit_answer_lost_that_filled_is_booked_at_its_own_fill(desk):
    d = desk()
    await d.passes(2)
    await d.enter()
    await d.passes(2)
    d.sdk.force["place_lost"] = ["EXIT"]
    d.sdk.lookups_down = True
    try:
        await d.eng.close_symbol("AAA")
    except Exception:  # noqa: BLE001
        pass
    await d.passes(8)
    assert len([o for o in d.ex.orders.values() if o.tag == "EXIT"]) == 1, d.report()
    d.sdk.lookups_down = False
    await d.passes(8)
    assert "AAA" not in d.eng.positions, d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_unfilled_exit_waits_for_its_cancel_before_the_stop_is_placed_again(desk):
    d = desk(atr_mult=6.0)  # the stop stays clear of the price, so it can be placed again
    await d.passes(2)
    await d.enter()
    await d.passes(2)
    d.sdk.force["no_fill"] = ["EXIT"]
    d.sdk.force["cancel_lag"] = [False, None]  # the stop's cancel lands at once, the unfilled exit's lags
    try:
        await d.eng.close_symbol("AAA")
    except Exception:  # noqa: BLE001
        pass
    await d.passes(10)
    assert "DOUBLE_EXIT" not in d.result.codes, d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_unfilled_entry_that_fills_during_its_cancel_is_booked(desk):
    d = desk()
    await d.passes(2)
    d.sdk.force["no_fill"] = ["ENTRY"]
    d.sdk.force["cancel_lag"] = [None]

    done = asyncio.Event()

    async def bot_enters():
        try:
            return await d.enter()
        finally:
            done.set()

    async def price_comes_back():
        # The price returns to the limit just before the lagging cancel lands: the entry fills then, after the bot
        # has given its first status read.
        while True:
            await asyncio.sleep(0)
            entry = [o for o in d.ex.orders.values() if o.tag == "ENTRY"]
            o = entry[0] if entry else None
            if o is not None and o.status == "CANCELLATION_REQUESTED" and (done.is_set() or d.clock.t >= o.cancel_at - 0.4):
                d.clock.t = max(d.clock.t, o.cancel_at - 0.3)
                d.ex.set_price("AAA", 500.0)
                return
            if done.is_set() and o is not None and o.status != "CANCELLATION_REQUESTED":
                return

    await asyncio.gather(bot_enters(), price_comes_back())
    await d.passes(10)
    assert d.ex.net.get("AAA") == 10, d.report()
    pos = d.eng.positions.get("AAA")
    assert pos is not None and pos.qty == 10 and _working(d.ex, "AAA", "SL"), d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_second_trade_closed_in_the_app_is_booked_at_its_own_price(desk):
    d = desk(qty=5, price=1000.0)
    await d.passes(2)
    await d.enter()
    await d.passes(2)
    await d.eng.close_symbol("AAA")  # first trade: bought ~1000, sold ~1000
    await d.passes(2)
    d.ex.set_price("AAA", 1100.0)
    d.tapes["AAA"] = chaos._tape(1100.0)
    await d.passes(2)
    await d.enter()  # second trade at ~1100
    await d.passes(2)
    d.ex.set_price("AAA", 1110.0)
    d.ex.app_sell("AAA")  # closed in the Groww app at 1110: the day's average sell is ~1055
    await d.passes(30)
    import database
    from models import TradeLog

    with database.session_factory()() as db:
        rows = db.query(TradeLog).filter(TradeLog.symbol == "AAA").order_by(TradeLog.id).all()
        last = rows[-1]
        assert last.exit_time is not None and abs(float(last.exit_price) - 1110.0) < 0.01, (last.exit_price, d.report())
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_restart_while_an_entry_is_unknown_still_books_it(desk):
    d = desk()
    await d.passes(2)
    d.sdk.force["place_lost"] = ["ENTRY"]
    d.sdk.reads_down = True
    await d.enter()
    assert d.eng._lost and d.ex.net["AAA"] == 10
    d.restart()  # the new process must still know the order is unknown
    assert d.eng._lost, d.report()
    assert "not known yet" in await d.enter("AAA", "BEARISH")
    d.sdk.reads_down = False
    await d.passes(5)
    pos = d.eng.positions.get("AAA")
    assert pos is not None and pos.qty == 10 and _working(d.ex, "AAA", "SL"), d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_a_fill_whose_price_read_fails_once_is_booked_at_its_real_price(chaos_db):
    """Groww says EXECUTED but the read of the average price failed: the order's limit is not the fill."""
    from groww_client import OrderAck
    from strategy_engine import StrategyEngine

    reads = [("EXECUTED", None), ("EXECUTED", 2665.70)]

    class Broker:
        mode = "LIVE"

        async def read_order(self, order_id):
            return reads.pop(0) if reads else ("EXECUTED", 2665.70)

    eng = StrategyEngine(broker=Broker())

    async def no_wait(_s=0):
        return None

    eng._sleep = no_wait
    cfg = eng.load_config()
    ack = await eng._require_live_fill(OrderAck("GW1", "NEW", None), cfg, "ENTRY")
    assert ack.fill_price == 2665.70


async def _crash_after(d, coro, method, tag):
    """Run `coro`, then kill it (like a crashed process) right after the fake Groww's `method` call for `tag` returns:
    the order is in, the bot never saw the answer."""
    hit = {"v": False}
    orig = getattr(d.sdk, method)

    def wrapped(*a, **k):
        out = orig(*a, **k)
        if tag is None or chaos.TAG.get() == tag:
            hit["v"] = True
        return out

    setattr(d.sdk, method, wrapped)
    task = asyncio.create_task(coro)
    for _ in range(2000):
        await asyncio.sleep(0)
        if hit["v"] or task.done():
            break
    setattr(d.sdk, method, orig)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert hit["v"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ENTRY", "SL", "EXIT"])
async def test_a_crash_right_after_an_order_went_in_is_found_after_the_restart(desk, kind):
    """Reviewer's case: the process dies with the order working on Groww; the new process must not forget it."""
    d = desk(atr_mult=6.0)
    await d.passes(2)
    if kind == "ENTRY":
        await _crash_after(d, d.enter(), "place_order", "ENTRY")
    elif kind == "SL":
        await _crash_after(d, d.enter(), "place_order", "SL")
    else:
        await d.enter()
        await d.passes(2)
        d.sdk.force["no_fill"] = ["EXIT"]  # the exit rests unfilled on Groww when the process dies
        await _crash_after(d, d.eng.close_symbol("AAA"), "place_order", "EXIT")
    d.restart()
    assert d.eng._lost, d.report()
    await d.passes(30)
    assert "DOUBLE_EXIT" not in d.result.codes, d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_a_crash_with_the_stop_in_flight_never_leaves_two_stops_even_if_lookups_fail(desk):
    """Reviewer's case: the booking of a found entry placed a second stop next to the first, still unknown, one."""
    d = desk()
    await d.passes(2)
    await _crash_after(d, d.enter(), "place_order", "SL")
    d.restart()
    d.sdk.lookups_down = True
    await d.passes(6)
    assert len(_working(d.ex, "AAA", "SL")) == 1, d.report()
    d.sdk.lookups_down = False
    await d.passes(20)
    assert "DOUBLE_EXIT" not in d.result.codes and "UNTRACKED" not in d.result.codes, d.report()


@pytest.mark.asyncio
async def test_an_entry_found_by_reference_whose_cancel_lags_is_booked_with_its_real_quantity(desk):
    """Reviewer's case: an order found by reference was recorded with quantity 0, so its fill was never booked."""
    d = desk(atr_mult=6.0)
    await d.passes(2)
    orig_cancel = d.sdk.cancel_order

    def slow_cancel(*, groww_order_id, **kw):
        o = d.ex.orders.get(str(groww_order_id))
        if o is not None and o.tag == "ENTRY" and o.working and o.status != "CANCELLATION_REQUESTED":
            d.sdk._enter("cancel_order")
            o.status, o.cancel_at = "CANCELLATION_REQUESTED", d.clock.t + 25
            d.ex.on_change()
            return {"groww_order_id": o.id, "order_status": o.status}
        return orig_cancel(groww_order_id=groww_order_id, **kw)

    d.sdk.cancel_order = slow_cancel
    place = d.sdk.place_order

    def place_part(**kw):
        try:
            return place(**kw)
        finally:
            last = list(d.ex.orders.values())[-1]
            if last.part:
                last.rest_later = None  # the rest never fills

    d.sdk.place_order = place_part
    d.sdk.force["place_lost"] = ["ENTRY"]
    d.sdk.force["partial"] = ["ENTRY"]
    await d.enter()
    assert d.eng._lost["AAA"][0].qty == 10, d.report()
    await d.passes(50)
    held = d.ex.net.get("AAA")
    pos = d.eng.positions.get("AAA")
    assert held and pos is not None and pos.qty == held and _working(d.ex, "AAA", "SL"), d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_a_corrupt_unknown_orders_file_does_not_switch_the_journal_off(desk):
    """Reviewer's case: a half-written file made every later save fail silently."""
    from strategy_engine import lost_orders_path

    d = desk()
    await d.passes(2)
    lost_orders_path().write_text('{"1": [{"kind": "ENT')
    d.restart()
    assert d.critical("could not"), d.report()  # unreadable after a restart: the owner is told
    await _crash_after(d, d.enter(), "place_order", "ENTRY")
    d.restart()
    assert d.eng._lost, d.report()  # the journal was written all the same
    await d.passes(20)
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_unknown_orders_from_an_earlier_session_are_dropped_at_the_restart(desk):
    import json

    from strategy_engine import lost_orders_path

    d = desk()
    await d.passes(2)
    lost_orders_path().write_text(json.dumps({"1": [{"kind": "ENTRY", "symbol": "AAA", "side": "BUY", "qty": 10,
                                                     "order_id": "GW-YESTERDAY", "day": "2026-10-28"}]}))
    d.restart()
    assert not d.eng._lost
    assert "opened" in await d.enter()


@pytest.mark.asyncio
async def test_not_found_for_a_while_is_not_never_placed(desk):
    """Reviewer's case: Groww answering "not found" for 25 s while the order rests must not be read as never placed."""
    from growwapi.groww.exceptions import GrowwAPINotFoundException

    d = desk(atr_mult=6.0)
    await d.passes(2)
    until = {"t": 0.0}
    lookup = d.sdk.get_order_status_by_reference

    def slow_index(**kw):
        if d.clock.t < until["t"]:
            d.sdk._enter("get_order_status_by_reference")
            raise GrowwAPINotFoundException()
        return lookup(**kw)

    d.sdk.get_order_status_by_reference = slow_index
    await d.enter()
    await d.passes(2)
    d.sdk.force["place_lost"] = ["EXIT"]
    d.sdk.force["no_fill"] = ["EXIT"]
    until["t"] = d.clock.t + 25
    try:
        await d.eng.close_symbol("AAA")
    except Exception:  # noqa: BLE001
        pass
    await d.passes(40)
    assert "DOUBLE_EXIT" not in d.result.codes, d.report()
    assert not d.settle().violations, d.report()


# ---- Groww's error replies: only a clear refusal is "not placed" ------------------------------------------------------

@pytest.mark.parametrize("code,refused", [
    ("GA001", True), ("GA005", True), ("400", True), ("401", True), ("403", True), ("429", True),
    ("GA000", False), ("GA003", False), ("GA004", False), ("GA006", False), ("GA007", False), ("GA099", False),
    ("500", False), ("503", False), ("", False),
])
def test_only_codes_that_clearly_mean_not_placed_are_refusals(code, refused):
    from growwapi.groww.exceptions import GrowwAPIException, GrowwAPITimeoutException

    import order_refs

    assert order_refs.answered_refusal(GrowwAPIException("x", code)) is refused
    assert order_refs.answered_refusal(GrowwAPITimeoutException()) is False
    assert order_refs.answered_refusal(RuntimeError("connection reset")) is False


def test_a_failure_body_with_a_server_code_or_a_reply_without_id_is_unknown():
    from groww_client import GrowwOrderRejected, OrderUnknown, _order_ack_from_response

    for raw in ({"status": "FAILURE", "error": {"code": "GA000", "message": "Internal error occurred"}},
                {"status": "FAILURE", "error": {"code": "GA007", "message": "Duplicate order reference id"}},
                {"order_status": "NEW"}, {"payload": {}}, None):
        with pytest.raises(OrderUnknown):
            _order_ack_from_response(raw, "PTREF")
    with pytest.raises(GrowwOrderRejected):
        _order_ack_from_response({"status": "FAILURE", "error": {"code": "GA001", "message": "Bad request"}}, "PTREF")
    with pytest.raises(GrowwOrderRejected):
        _order_ack_from_response({"order_status": "REJECTED", "remark": "RMS"}, "PTREF")


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["GA000", "GA003", "GA006", "GA007", "GA099"])
async def test_a_server_error_after_the_order_went_in_is_looked_up_and_booked(desk, code):
    d = desk()
    await d.passes(2)
    d.sdk.rng = random.Random(0)
    import tests.groww_chaos as gc

    orig = gc.ERROR_CODES
    gc.ERROR_CODES = (code,)
    try:
        d.sdk.force["error_in"] = ["ENTRY"]
        await d.enter()
        await d.passes(5)
    finally:
        gc.ERROR_CODES = orig
    assert any(f"Groww answered {code}" in line for line in d.log), d.report()
    pos = d.eng.positions.get("AAA")
    assert pos is not None and pos.qty == 10 and d.ex.net["AAA"] == 10, d.report()
    assert [o.id for o in _working(d.ex, "AAA", "SL")] == [pos.sl_order_id], d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_a_server_error_when_nothing_went_in_blocks_the_stock_until_groww_says_no_such_order(desk):
    d = desk()
    await d.passes(2)
    d.sdk.force["error_out"] = ["ENTRY"]
    out = await d.enter()
    assert "refused" in str(out) and not d.ex.net.get("AAA")
    assert "not known yet" in await d.enter()  # unknown, never "not placed": no second entry yet
    await d.passes(70)  # Groww keeps saying it has no such order for LOST_ABSENT_SEC (60 s)
    assert not d.eng._lost, d.report()
    assert "opened" in str(await d.enter())
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
@pytest.mark.parametrize("tag", ["ENTRY", "SL", "EXIT"])
async def test_a_success_reply_without_an_order_id_is_looked_up(desk, tag):
    d = desk(atr_mult=6.0)
    await d.passes(2)
    d.sdk.force["no_id"] = [tag]
    await d.enter()
    await d.passes(2)
    if tag == "EXIT":
        await d.eng.close_symbol("AAA")
    await d.passes(5)
    assert any("carried no order id" in line for line in d.log), d.report()
    if tag == "EXIT":
        assert "AAA" not in d.eng.positions and not d.ex.net.get("AAA"), d.report()
    else:
        pos = d.eng.positions.get("AAA")
        assert pos is not None and [o.id for o in _working(d.ex, "AAA", "SL")] == [pos.sl_order_id], d.report()
    assert "DOUBLE_EXIT" not in d.result.codes
    assert not d.settle().violations, d.report()


# ---- A restart with the stop already gone ----------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_restart_after_the_stop_was_gone_protects_the_position_again(desk):
    """The bot cancelled the stop for an exit that then failed (or Groww dropped the stop), and the app restarted before
    it was placed again: the new process must know no stop is working and place it, not wait on a stop that is gone."""
    d = desk(atr_mult=6.0)
    await d.passes(2)
    await d.enter()
    await d.passes(2)
    d.sdk.force["place_fail"] = ["EXIT"]  # the exit never reaches Groww, after the bot cancelled the stop for it
    try:
        await d.eng.close_symbol("AAA")
    except Exception:  # noqa: BLE001
        pass
    pos = d.eng.positions["AAA"]
    assert not pos.sl_order_id and not _working(d.ex, "AAA", "SL")
    d.restart()
    restored = d.eng.positions.get("AAA")
    assert restored is not None and restored.stop_cancelled and restored.naked_since is not None, d.report()
    assert d.critical("after the restart"), d.report()
    await d.passes(90)  # the exit's reference is "not found" for 60 s, then the stop goes back
    assert [o.id for o in _working(d.ex, "AAA", "SL")] == [d.eng.positions["AAA"].sl_order_id], d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_a_restart_after_groww_dropped_the_stop_protects_the_position_again(desk):
    d = desk(atr_mult=6.0)
    await d.passes(2)
    await d.enter()
    await d.passes(2)
    d.ex.kill_stop(_working(d.ex, "AAA", "SL")[0])  # Groww cancels the stop: alert, then a market close after 5 s
    d.sdk.force["place_fail"] = ["EXIT"]  # that close never reaches Groww
    await d.passes(10)
    assert "AAA" in d.eng.positions and not _working(d.ex, "AAA", "SL"), d.report()
    d.restart()
    restored = d.eng.positions.get("AAA")
    assert restored is not None and restored.stop_cancelled and not restored.sl_order_id, d.report()
    await d.passes(90)
    assert d.ex.net.get("AAA") == 0 or [o.id for o in _working(d.ex, "AAA", "SL")] == [d.eng.positions["AAA"].sl_order_id], d.report()
    assert not d.settle().violations, d.report()


# ---- Trades made in the Groww app while the bot's stop is working ---------------------------------------------------

def _app_trade(ex, symbol, qty):
    """The owner sells (qty > 0) / buys (qty < 0) `abs(qty)` shares of `symbol` in the Groww app at the price now."""
    px = chaos._tick(ex.price[symbol])
    book = ex.sold if qty > 0 else ex.bought
    row = book.setdefault(symbol, [0, 0.0])
    row[0] += abs(qty)
    row[1] += abs(qty) * px
    ex.net[symbol] = ex.net.get(symbol, 0) - qty
    ex.on_change()


def _row(trade_id):
    import database
    from models import TradeLog

    with database.session_factory()() as db:
        r = db.get(TradeLog, trade_id)
        return r.exit_reason, r.exit_price


@pytest.mark.asyncio
async def test_a_sale_in_the_groww_app_is_noticed_the_stop_cancelled_and_booked_at_the_app_price(desk):
    d = desk(atr_mult=6.0)
    await d.passes(2)
    await d.enter()
    trade_id = d.eng.positions["AAA"].trade_id
    await d.passes(25)  # the flat check reads Groww's book from 20 s after the entry
    d.ex.set_price("AAA", 503.0)
    d.ex.app_sell("AAA")
    await d.passes(15)
    assert "AAA" not in d.eng.positions and not _working(d.ex, "AAA", "SL"), d.report()  # stop taken away
    assert _row(trade_id) == ("SOLD_ON_GROWW", 503.0), d.report()
    assert not d.settle().violations, d.report()


@pytest.mark.asyncio
async def test_a_part_sold_in_the_groww_app_gets_its_stop_placed_again_for_the_rest(desk):
    d = desk(atr_mult=6.0)
    await d.passes(2)
    await d.enter()
    await d.passes(25)
    sold_at = d.clock.t
    _app_trade(d.ex, "AAA", 4)  # 4 of 10 sold in the app: for a moment the stop covers more than Groww holds
    await d.passes(15)
    pos = d.eng.positions.get("AAA")
    stops = _working(d.ex, "AAA", "SL")
    assert pos is not None and pos.qty == 6 and len(stops) == 1 and stops[0].remaining == 6, d.report()
    assert stops[0].id == pos.sl_order_id, d.report()
    late = [v for v in d.settle().violations if v.at > sold_at]  # only the app sale's own instant, nothing after
    assert not late, d.report()


@pytest.mark.asyncio
async def test_a_stop_that_fills_after_a_groww_app_sale_is_alerted_and_the_stock_blocked(desk):
    d = desk(atr_mult=6.0)
    await d.passes(2)
    await d.enter()
    trade_id = d.eng.positions["AAA"].trade_id
    d.ex.set_price("AAA", 498.0)
    d.ex.app_sell("AAA")  # sold in the app a few seconds after the entry, before the bot's book check starts
    d.ex.set_price("AAA", 490.5)  # the price falls through the bot's stop: it sells again, opening a short
    await d.passes(5)
    assert d.ex.net["AAA"] == -10
    assert d.critical("does NOT manage"), d.report()  # told at once, with a call
    assert "AAA" not in d.eng.positions and _row(trade_id) == ("SOLD_ON_GROWW", 498.0), d.report()
    assert "flat" in await d.enter("AAA", "BEARISH")  # no new order on the stock while Groww holds the short
    assert "DOUBLE_EXIT" not in d.result.codes and "SILENT_NAKED" not in d.result.codes, d.report()
    _app_trade(d.ex, "AAA", -10)  # the owner buys it back in the app
    await d.passes(3)
    assert not d.eng._lost, d.report()  # Groww flat again: the stock can be traded


@pytest.mark.asyncio
async def test_a_stop_that_fills_after_its_cancel_failed_still_rings_about_the_opposite_position(desk):
    """Simulator seed default 70144: the app sale was noticed, the stop cancel failed (one alert: "it may open the other
    side"), then the stop filled and opened it. That second alert shared the first one's flag and never went out."""
    d = desk(atr_mult=6.0)
    await d.passes(2)
    await d.enter()
    await d.passes(25)
    trade_id = d.eng.positions["AAA"].trade_id
    d.ex.set_price("AAA", 498.0)
    d.ex.app_sell("AAA")
    d.sdk.force["cancel_fail"] = [None] * 6  # the bot's cancels of its stop do not reach Groww for a while
    await d.passes(22)
    assert d.critical("could not be cancelled yet"), d.report()
    assert not d.critical("does NOT manage"), d.report()
    d.ex.set_price("AAA", 490.5)  # through the stop: it fills and opens a short
    await d.passes(8)
    assert d.ex.net["AAA"] == -10, d.report()
    assert d.critical("does NOT manage"), d.report()  # the second alert, with a call
    assert "AAA" not in d.eng.positions and _row(trade_id) == ("SOLD_ON_GROWW", 498.0), d.report()
    assert "flat" in await d.enter("AAA", "BEARISH")


@pytest.mark.asyncio
async def test_a_trade_closed_in_the_groww_app_without_a_stop_is_booked_at_its_own_price(desk):
    """No stop on the trade (stop off), sold in the app: the 15-second 'not on Groww' sweep books it at the app's price
    (it booked ₹0 as if the trade had never been on Groww), and a failed read of Groww's book is tried again."""
    import database
    from models import BotConfig

    d = desk()
    with database.session_factory()() as db:
        db.get(BotConfig, 1).use_stop = False
        db.commit()
    await d.passes(2)
    await d.enter()
    await d.passes(25)
    trade_id = d.eng.positions["AAA"].trade_id
    d.ex.set_price("AAA", 503.0)
    d.ex.app_sell("AAA")
    d.sdk.force["positions_fail"] = [False, None]  # one read of Groww's book fails on the way
    await d.passes(20)
    assert "AAA" not in d.eng.positions and _row(trade_id) == ("SOLD_ON_GROWW", 503.0), d.report()


@pytest.mark.asyncio
async def test_a_stop_that_opened_the_other_side_is_told_even_when_groww_could_not_be_read_then(desk):
    """Simulator seed heavy 71097: the app sale and the stop fill came seconds apart, and the read of Groww's book at
    the stop's booking failed, so the trade was booked as a plain stop hit and the short the stop opened was never
    told. Groww is read again after every LIVE stop fill until it shows the stock flat."""
    d = desk(atr_mult=6.0)
    await d.passes(2)
    await d.enter()
    d.ex.set_price("AAA", 498.0)
    d.ex.app_sell("AAA")
    d.ex.set_price("AAA", 490.5)  # through the stop: it fills and opens a short
    d.sdk.force["positions_fail"] = [None]  # the book read at the stop's booking fails
    await d.passes(8)
    assert d.ex.net["AAA"] == -10, d.report()
    assert "AAA" not in d.eng.positions, d.report()
    assert d.critical("does NOT manage"), d.report()  # told, with a call
    assert "flat" in await d.enter("AAA", "BEARISH")  # and the stock is blocked until Groww is flat
    _app_trade(d.ex, "AAA", -10)
    await d.passes(3)
    assert not d.eng._lost, d.report()


@pytest.mark.asyncio
async def test_a_part_filled_entry_that_was_cancelled_is_booked_at_its_own_fill_price(desk):
    """Simulator seed exchange 72079: a part fill, the rest cancelled, booked at the order's limit price instead of
    the shares' own average; the stop was worked out from the limit and could land on the wrong side of the price."""
    d = desk(atr_mult=6.0)
    await d.passes(2)
    d.sdk.force["partial"] = ["ENTRY"]
    place = d.sdk.place_order

    def place_then_move(**kw):
        out = place(**kw)
        if kw.get("order_type") != "SL":
            d.ex.price["AAA"] = 500.8  # the price moves before the part fill (still inside the buy limit)
        return out

    d.sdk.place_order = place_then_move
    await d.enter()
    await d.passes(12)
    entries = [o for o in d.ex.orders.values() if o.tag == "ENTRY"]
    assert entries and 0 < entries[0].filled < entries[0].qty, d.report()
    filled, avg = entries[0].filled, entries[0].average
    pos = d.eng.positions.get("AAA")
    assert pos is not None and pos.qty == filled, d.report()
    assert pos.entry_price == pytest.approx(avg), (pos.entry_price, avg, entries[0].price)
    assert pos.entry_price != pytest.approx(entries[0].price), d.report()  # not the order's limit
    assert not d.settle().violations, d.report()
