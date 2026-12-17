"""Broker fault simulator for LIVE safety.

A fake Groww (`Exchange` + `FakeSdk`) sits under the real `GrowwClient` and the real `StrategyEngine`. It keeps the
truth a real exchange keeps (orders, fills, the MIS position) and misbehaves the way Groww and the network do:
answers lost after the order went in, refusals, slow and partial fills, cancels that lag or lose a race with a fill,
stops the exchange drops, gaps through a stop's limit, outages, a sell made in the Groww app, a process restart.

`run_seed` plays one random day-fragment from a seed (same seed = same run), then turns every fault off and lets the
bot settle. `Monitor` checks the truth against what the bot believes:

  DOUBLE_EXIT    two closing orders working for the same shares (both filling would open the other side)
  SILENT_NAKED   Groww holds shares with no stop and no exit working, and the bot raised no critical alert
  UNTRACKED      after settling: Groww holds shares the bot does not know about
  PHANTOM        after settling: the bot shows a position Groww does not hold
  QTY_MISMATCH   after settling: the bot's quantity or side differs from Groww's
  UNPROTECTED    after settling: a held position with a stop setting has no working exchange stop
  WRONG_STOP     after settling: the stop on Groww is not the one the bot follows, or covers the wrong quantity
  ORPHAN_ORDER   after settling: an order still works on Groww for a stock that is flat
  OPEN_ROWS      after settling: the trade book's open rows do not match the positions
  PNL_MISMATCH   after settling flat: the booked P&L differs from what the fills really made
  ENGINE_ERROR   an action or pass raised something other than a plain refusal

No network, no real order: the SDK object is replaced, and the test never leaves this process.
"""
from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import random
import time as real_time
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
START = dt.datetime(2026, 10, 29, 11, 0, 0, tzinfo=IST)  # a Thursday, mid-session
TAG: contextvars.ContextVar[str] = contextvars.ContextVar("chaos_order_tag", default="?")

WORKING = frozenset({"NEW", "APPROVED", "TRIGGER_PENDING", "TRIGGERED", "CANCELLATION_REQUESTED"})
SILENT_NAKED_SEC = 20.0
SETTLE_SEC = 150
TICK = 0.05


class ChaosError(RuntimeError):
    """What the fake Groww raises for a failed call."""


@dataclass(frozen=True)
class Faults:
    """Chance of each misbehaviour. Per call unless it says per step."""

    place_fail: float = 0.04  # the order never reached Groww
    place_lost: float = 0.03  # the order went in, the answer was lost
    place_reject: float = 0.03  # Groww refuses it (at once, or a moment after accepting it)
    no_fill: float = 0.05  # the price ran away as the limit order arrived: it rests unfilled
    partial: float = 0.04  # part fills, the rest rests (or fills later)
    slow_fill: float = 0.06  # fills after 2-6 s
    cancel_fail: float = 0.05  # the cancel never reached Groww
    cancel_lost: float = 0.03  # cancelled, the answer was lost
    cancel_lag: float = 0.08  # CANCELLATION_REQUESTED for 1-6 s first
    modify_fail: float = 0.08
    modify_lost: float = 0.03
    read_fail: float = 0.05  # order status / detail read fails
    positions_fail: float = 0.05  # positions book read fails
    slow: float = 0.04  # the call takes 2-7 s
    outage: float = 0.02  # per step: every call fails for 3-20 s
    stop_killed: float = 0.015  # per step and working stop: the exchange cancels it
    manual_sell: float = 0.008  # per step and held stock: sold in the Groww app, its stop left working
    gap: float = 0.03  # per step and stock: a jump of 0.5-2 %
    # Groww's error replies, raised by the SDK as GrowwAPIException with Groww's code (`ERROR_CODES`):
    error_in: float = 0.0  # the order went in, then Groww answered with a server-error code
    error_out: float = 0.0  # the order did not go in, and Groww answered with the same kind of code
    no_id: float = 0.0  # the order went in, the success reply carries no order id
    restart: float = 0.0  # per step: the process restarts between passes
    crash: float = 0.0  # per step: the process is killed in the middle of whatever it was doing

    def scaled(self, k: float) -> "Faults":
        return replace(self, **{name: min(0.9, getattr(self, name) * k) for name in self.__dataclass_fields__})


CALM = Faults(**{name: 0.0 for name in Faults.__dataclass_fields__})
#: Codes a server-side failure can carry (GA000 internal error, GA003 unable to serve, GA006 cannot process, GA007
#: duplicate reference) and one Groww never documented: none of them says the order was not placed.
ERROR_CODES = ("GA000", "GA003", "GA006", "GA007", "GA099")
PROFILES = {
    "none": CALM,  # no fault at all: the plain happy path must be clean
    "network": replace(CALM, place_fail=0.05, place_lost=0.04, cancel_fail=0.06, cancel_lost=0.04, modify_fail=0.08,
                       modify_lost=0.04, read_fail=0.07, positions_fail=0.07, slow=0.05, outage=0.03),
    "exchange": replace(CALM, place_reject=0.05, no_fill=0.08, partial=0.06, slow_fill=0.1, cancel_lag=0.12,
                        stop_killed=0.03, gap=0.05),
    "default": Faults(),
    "heavy": Faults().scaled(2.0),
    "app": replace(CALM, manual_sell=0.03, gap=0.05, slow_fill=0.05),  # trades made in the Groww app
    "replies": replace(CALM, error_in=0.08, error_out=0.08, no_id=0.06, place_lost=0.03, read_fail=0.05),
    "restart": replace(Faults(), restart=0.03),
    "crash": replace(Faults(), crash=0.03),
}


class Clock:
    """Simulated time: every wait and every Groww call moves it, nothing really sleeps."""

    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> dt.datetime:
        return START + dt.timedelta(seconds=self.t)

    def mono(self) -> float:
        return 100_000.0 + self.t

    async def sleep(self, seconds: float = 0) -> None:
        self.t += max(0.0, float(seconds or 0))
        await asyncio.sleep(0)


class _Time:
    """`time` for the engine module: monotonic follows the simulated clock."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock.mono()

    def __getattr__(self, name):
        return getattr(real_time, name)


@dataclass
class Order:
    id: str
    symbol: str
    side: str
    qty: int
    kind: str  # LIMIT | SL
    price: float
    trigger: float | None
    status: str
    tag: str  # ENTRY | EXIT | SL
    placed_at: float
    filled: int = 0
    value: float = 0.0
    remark: str = ""
    delay: float = 0.0  # seconds from marketable to the fill
    part: int | None = None  # shares of the first fill when it part-fills
    rest_later: float | None = None  # seconds until the rest fills; None = it rests
    fill_at: float | None = None
    cancel_at: float | None = None
    dead_at: float | None = None
    triggered: bool = False
    ref: str = ""  # order_reference_id sent with it

    @property
    def working(self) -> bool:
        return self.status in WORKING

    @property
    def remaining(self) -> int:
        return self.qty - self.filled

    @property
    def average(self) -> float | None:
        return round(self.value / self.filled, 2) if self.filled else None


def _tick(price: float) -> float:
    return round(round(float(price) / TICK) * TICK, 2)


class Exchange:
    """The truth: orders, fills and the MIS position, on a simulated clock."""

    def __init__(self, clock: Clock, rng: random.Random, log) -> None:
        self.clock, self.rng, self.log = clock, rng, log
        self.orders: dict[str, Order] = {}
        self.price: dict[str, float] = {}
        self.net: dict[str, int] = {}
        self.bought: dict[str, list] = {}  # symbol -> [qty, value]
        self.sold: dict[str, list] = {}
        self.seq = 0
        self.on_change = lambda: None

    def working(self, symbol: str, tags: tuple[str, ...] | None = None) -> list[Order]:
        return [o for o in self.orders.values() if o.symbol == symbol and o.working and (tags is None or o.tag in tags)]

    def _marketable(self, o: Order) -> bool:
        px = self.price.get(o.symbol, 0.0)
        if px <= 0:
            return False
        return px >= o.price if o.side == "SELL" else px <= o.price

    def _events(self, now: float):
        due = []
        for o in self.orders.values():
            if not o.working:
                continue
            if o.dead_at is not None and o.dead_at <= now:
                due.append((o.dead_at, 0, o.id, "dead"))
            if o.cancel_at is not None and o.cancel_at <= now:
                due.append((o.cancel_at, 2, o.id, "cancel"))
            if o.kind == "SL" and not o.triggered:
                px = self.price.get(o.symbol, 0.0)
                if px > 0 and ((o.side == "SELL" and px <= o.trigger) or (o.side == "BUY" and px >= o.trigger)):
                    due.append((now, 1, o.id, "trigger"))
                continue
            if self._marketable(o):
                if o.fill_at is None:
                    o.fill_at = max(now if o.kind == "SL" else o.placed_at, o.placed_at) + o.delay
                if o.fill_at <= now:
                    due.append((o.fill_at, 1, o.id, "fill"))
            else:
                o.fill_at = None
        return sorted(due)

    def advance(self) -> None:
        now = self.clock.t
        for _ in range(200):
            due = self._events(now)
            if not due:
                return
            _when, _rank, oid, what = due[0]
            o = self.orders[oid]
            if what == "dead":
                o.status, o.dead_at = "REJECTED", None
                o.remark = o.remark or "RMS: order rejected by the exchange"
                self.log(f"exchange REJECTED {o.tag} {o.id} {o.symbol}")
            elif what == "cancel":
                o.status, o.cancel_at = "CANCELLED", None
                self.log(f"exchange cancelled {o.tag} {o.id} {o.symbol}")
            elif what == "trigger":
                o.triggered, o.status = True, "TRIGGERED"
                self.log(f"stop {o.id} {o.symbol} triggered at {self.price[o.symbol]:.2f} (limit {o.price:.2f})")
            else:
                self._fill(o)
            self.on_change()

    def _fill(self, o: Order) -> None:
        qty = o.remaining
        if o.part is not None and o.filled == 0:
            qty = max(1, min(o.part, o.remaining))
        px = _tick(self.price[o.symbol])
        o.filled += qty
        o.value += qty * px
        book = self.bought if o.side == "BUY" else self.sold
        row = book.setdefault(o.symbol, [0, 0.0])
        row[0] += qty
        row[1] += qty * px
        self.net[o.symbol] = self.net.get(o.symbol, 0) + (qty if o.side == "BUY" else -qty)
        if o.remaining == 0:
            o.status, o.fill_at = "EXECUTED", None
        elif o.rest_later is not None:
            o.fill_at, o.rest_later, o.part = self.clock.t + o.rest_later, None, None
        else:
            o.fill_at, o.delay = None, 1e9  # the rest never fills by itself
        self.log(f"FILL {o.tag} {o.id} {o.symbol} {o.side} {qty}@{px:.2f} -> net {self.net[o.symbol]}"
                 + ("" if o.remaining == 0 else f" (part, {o.remaining} left)"))

    def set_price(self, symbol: str, price: float) -> None:
        self.price[symbol] = _tick(max(TICK, price))
        self.advance()

    def app_sell(self, symbol: str) -> None:
        """The owner closes the position in the Groww app. The bot's stop is left working."""
        net = self.net.get(symbol, 0)
        if not net:
            return
        px = _tick(self.price[symbol])
        side = "SELL" if net > 0 else "BUY"
        row = (self.sold if net > 0 else self.bought).setdefault(symbol, [0, 0.0])
        row[0] += abs(net)
        row[1] += abs(net) * px
        self.net[symbol] = 0
        self.log(f"APP {side} {symbol} {abs(net)}@{px:.2f} (outside the bot) -> net 0")
        self.on_change()

    def kill_stop(self, o: Order) -> None:
        o.status, o.remark = "CANCELLED", "Cancelled by the exchange"
        self.log(f"exchange dropped stop {o.id} {o.symbol}")
        self.on_change()


class FakeSdk:
    """The part of growwapi's client the bot calls, backed by `Exchange`, with faults."""

    def __init__(self, ex: Exchange, clock: Clock, rng: random.Random, faults: Faults, log) -> None:
        self.ex, self.clock, self.rng, self.faults, self.log = ex, clock, rng, faults, log
        self.outage_until = 0.0
        self.calls = 0

    def _roll(self, name: str) -> bool:
        p = getattr(self.faults, name)
        return p > 0 and self.rng.random() < p

    def _enter(self, what: str) -> None:
        self.calls += 1
        slow = self._roll("slow")
        self.clock.t += self.rng.uniform(2.0, 7.0) if slow else self.rng.uniform(0.03, 0.3)
        self.ex.advance()
        if self.clock.t < self.outage_until:
            raise ChaosError(f"{what}: Groww is not reachable")

    def place_order(self, *, trading_symbol, transaction_type, quantity, order_type, price, trigger_price=None,
                    order_reference_id=None, **_kw):
        self._enter("place_order")
        tag = TAG.get()
        symbol, side, qty = str(trading_symbol), str(transaction_type), int(quantity)
        from growwapi.groww.exceptions import GrowwAPIException

        if self._roll("place_fail"):
            self.log(f"FAULT place {tag} {symbol} {side} {qty}: never reached Groww")
            raise ChaosError("place_order: connection timed out")
        if self._roll("error_out"):
            code = self.rng.choice(ERROR_CODES)
            self.log(f"FAULT place {tag} {symbol} {side} {qty}: not placed, Groww answered {code}")
            raise GrowwAPIException("Unable to serve request currently", code)
        px = self.ex.price.get(symbol, 0.0)
        if order_type == "SL" and px > 0 and (
            (side == "SELL" and float(trigger_price) >= px) or (side == "BUY" and float(trigger_price) <= px)
        ):
            # The real SDK raises a FAILURE reply as GrowwAPIException with Groww's code.
            self.log(f"place {tag} {symbol} {side}: refused, trigger {trigger_price} is through the price {px:.2f}")
            raise GrowwAPIException("Trigger price is not valid against the last price", "GA001")
        reject = self._roll("place_reject")
        if reject and self.rng.random() < 0.5:
            self.log(f"FAULT place {tag} {symbol} {side} {qty}: refused by Groww")
            raise GrowwAPIException("RMS: order refused", "GA001")
        self.ex.seq += 1
        o = Order(
            id=f"GW{self.ex.seq:05d}", symbol=symbol, side=side, qty=qty, kind="SL" if order_type == "SL" else "LIMIT",
            price=float(price), trigger=float(trigger_price) if trigger_price is not None else None,
            status="TRIGGER_PENDING" if order_type == "SL" else "NEW", tag=tag, placed_at=self.clock.t,
            delay=self.rng.uniform(0.0, 0.4), ref=str(order_reference_id or ""),
        )
        self.ex.orders[o.id] = o
        note = ""
        if reject:
            o.dead_at = self.clock.t + self.rng.uniform(0.2, 1.5)
            note = " (will be rejected)"
        elif o.kind == "LIMIT":
            if self._roll("no_fill") and px > 0:
                # The price ran away as the order arrived: it rests, and can fill later if the price comes back.
                away = px * (1 + self.rng.uniform(0.003, 0.006)) if side == "BUY" else px * (1 - self.rng.uniform(0.003, 0.006))
                self.ex.price[symbol] = _tick(away)
                note = f" (price ran to {self.ex.price[symbol]:.2f})"
            elif qty > 1 and self._roll("partial"):
                o.part = self.rng.randint(1, qty - 1)
                o.rest_later = self.rng.uniform(1.0, 6.0) if self.rng.random() < 0.5 else None
                note = f" (part-fills {o.part})"
            elif self._roll("slow_fill"):
                o.delay = self.rng.uniform(2.0, 6.0)
                note = f" (fills in {o.delay:.1f}s)"
        self.log(f"place {tag} {o.id} {symbol} {side} {qty} {o.kind} px {o.price:.2f}"
                 + (f" trig {o.trigger:.2f}" if o.trigger is not None else "") + note)
        self.ex.on_change()
        self.ex.advance()
        if self._roll("place_lost"):
            self.log(f"FAULT place {o.id}: the answer was lost")
            raise ChaosError("place_order: read timed out")
        if self._roll("error_in"):
            code = self.rng.choice(ERROR_CODES)
            self.log(f"FAULT place {o.id}: the order went in, Groww answered {code}")
            raise GrowwAPIException("Internal error occurred", code)
        if self._roll("no_id"):
            self.log(f"FAULT place {o.id}: the order went in, the reply carried no order id")
            return {"order_status": "NEW", "remark": ""}
        body = {"groww_order_id": o.id, "order_status": "NEW" if o.kind == "LIMIT" else "TRIGGER_PENDING", "remark": ""}
        if self.rng.random() < 0.3:
            body["order_status"] = o.status
            if o.status == "EXECUTED":
                body["average_fill_price"] = o.average
        return body

    def cancel_order(self, *, groww_order_id, **_kw):
        self._enter("cancel_order")
        o = self.ex.orders.get(str(groww_order_id))
        if o is None:
            raise ChaosError("cancel_order: no such order")
        if self._roll("cancel_fail"):
            self.log(f"FAULT cancel {o.id}: never reached Groww")
            raise ChaosError("cancel_order: connection timed out")
        if o.status == "EXECUTED":
            raise ChaosError("cancel_order: the order is already executed")
        if o.working and o.status != "CANCELLATION_REQUESTED":
            if self._roll("cancel_lag"):
                o.status, o.cancel_at = "CANCELLATION_REQUESTED", self.clock.t + self.rng.uniform(1.0, 6.0)
                self.log(f"cancel {o.tag} {o.id}: requested, lands at +{o.cancel_at - self.clock.t:.1f}s")
            else:
                o.status = "CANCELLED"
                self.log(f"cancel {o.tag} {o.id} {o.symbol}: cancelled")
            self.ex.on_change()
        if self._roll("cancel_lost"):
            self.log(f"FAULT cancel {o.id}: the answer was lost")
            raise ChaosError("cancel_order: read timed out")
        return {"groww_order_id": o.id, "order_status": o.status}

    def modify_order(self, *, groww_order_id, quantity, price, trigger_price=None, **_kw):
        self._enter("modify_order")
        o = self.ex.orders.get(str(groww_order_id))
        if o is None:
            raise ChaosError("modify_order: no such order")
        if self._roll("modify_fail"):
            self.log(f"FAULT modify {o.id}: refused")
            raise ChaosError("modify_order: refused")
        if not o.working or o.triggered or o.status == "CANCELLATION_REQUESTED":
            raise ChaosError(f"modify_order: the order is {o.status}")
        px = self.ex.price.get(o.symbol, 0.0)
        if trigger_price is not None and px > 0 and (
            (o.side == "SELL" and float(trigger_price) >= px) or (o.side == "BUY" and float(trigger_price) <= px)
        ):
            raise ChaosError("modify_order: trigger price is not valid against the last price")
        o.price, o.qty = float(price), max(int(quantity), o.filled)
        if trigger_price is not None:
            o.trigger = float(trigger_price)
        self.log(f"modify {o.id} {o.symbol}: trig {o.trigger} px {o.price:.2f}")
        self.ex.on_change()
        self.ex.advance()
        if self._roll("modify_lost"):
            self.log(f"FAULT modify {o.id}: the answer was lost")
            raise ChaosError("modify_order: read timed out")
        return {"groww_order_id": o.id, "order_status": o.status}

    def get_order_status(self, *, groww_order_id, **_kw):
        self._enter("get_order_status")
        if self._roll("read_fail"):
            raise ChaosError("get_order_status: read timed out")
        o = self.ex.orders.get(str(groww_order_id))
        if o is None:
            raise ChaosError("get_order_status: no such order")
        return {"groww_order_id": o.id, "order_status": o.status, "filled_quantity": o.filled, "remark": o.remark}

    def get_order_status_by_reference(self, *, order_reference_id, **_kw):
        """growwapi 1.5.0's lookup by our own reference id. An unknown reference is Groww's 404 (the SDK's
        GrowwAPINotFoundException); a failed read is a plain error."""
        from growwapi.groww.exceptions import GrowwAPINotFoundException

        self._enter("get_order_status_by_reference")
        if self._roll("read_fail"):
            raise ChaosError("get_order_status_by_reference: read timed out")
        for o in self.ex.orders.values():
            if o.ref and o.ref == str(order_reference_id):
                return {"groww_order_id": o.id, "order_status": o.status, "filled_quantity": o.filled,
                        "average_fill_price": o.average, "remark": o.remark, "order_reference_id": o.ref}
        raise GrowwAPINotFoundException()

    def get_order_detail(self, *, groww_order_id, **_kw):
        self._enter("get_order_detail")
        if self._roll("read_fail"):
            raise ChaosError("get_order_detail: read timed out")
        o = self.ex.orders.get(str(groww_order_id))
        if o is None:
            raise ChaosError("get_order_detail: no such order")
        return {"groww_order_id": o.id, "order_status": o.status, "filled_quantity": o.filled,
                "average_fill_price": o.average, "remark": o.remark}

    def get_positions_for_user(self, **_kw):
        self._enter("get_positions")
        if self._roll("positions_fail"):
            raise ChaosError("get_positions: read timed out")
        rows = []
        for symbol in sorted(set(self.ex.bought) | set(self.ex.sold)):
            b, s = self.ex.bought.get(symbol, [0, 0.0]), self.ex.sold.get(symbol, [0, 0.0])
            rows.append({
                "trading_symbol": symbol, "product": "MIS", "quantity": self.ex.net.get(symbol, 0),
                "credit_quantity": b[0], "credit_price": round(b[1] / b[0], 2) if b[0] else 0,
                "debit_quantity": s[0], "debit_price": round(s[1] / s[0], 2) if s[0] else 0,
            })
        return {"positions": rows}


@dataclass
class Violation:
    code: str
    symbol: str
    detail: str
    at: float

    def line(self) -> str:
        return f"[{self.code}] {self.symbol} at +{self.at:.1f}s: {self.detail}"


@dataclass
class Result:
    seed: int
    profile: str
    violations: list[Violation] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    @property
    def codes(self) -> set[str]:
        return {v.code for v in self.violations}

    def report(self, tail: int = 70) -> str:
        head = [f"seed {self.seed} profile {self.profile}: {len(self.violations)} violation(s)"]
        head += ["  " + v.line() for v in self.violations]
        return "\n".join(head + ["  --- trace (last lines) ---"] + ["  " + t for t in self.trace[-tail:]])


class Monitor:
    """Checks the exchange's truth against the bot. `engine` is a callable: a restart swaps the engine."""

    def __init__(self, ex: Exchange, clock: Clock, engine, alerts: list, result: Result) -> None:
        self.ex, self.clock, self.engine, self.alerts, self.result = ex, clock, engine, alerts, result
        self.naked_since: dict[str, float] = {}
        self.held_since: dict[str, float] = {}
        self._seen: set[tuple[str, str]] = set()

    def flag(self, code: str, symbol: str, detail: str) -> None:
        if (code, symbol) in self._seen:
            return
        self._seen.add((code, symbol))
        self.result.violations.append(Violation(code, symbol, detail, self.clock.t))
        self.result.trace.append(f"+{self.clock.t:7.2f}  !!! {code} {symbol}: {detail}")

    def on_change(self) -> None:
        """Every time the exchange's books change: no two closing orders for the same shares."""
        self._note_naked()
        for symbol, net in self.ex.net.items():
            if not net:
                continue
            side = "SELL" if net > 0 else "BUY"
            closing = [o for o in self.ex.working(symbol, ("SL", "EXIT")) if o.side == side]
            total = sum(o.remaining for o in closing)
            if total > abs(net):
                what = ", ".join(f"{o.tag} {o.id} {o.remaining} ({o.status})" for o in closing)
                self.flag("DOUBLE_EXIT", symbol, f"Groww holds {net}, but {total} share(s) of closing orders are working: {what}")

    def _protected(self, symbol: str, net: int) -> bool:
        side = "SELL" if net > 0 else "BUY"
        for o in self.ex.working(symbol, ("SL", "EXIT")):
            if o.side == side and o.remaining >= abs(net):
                return True
        return False

    def _note_naked(self) -> None:
        """Since when each stock has had shares on Groww with no stop and no exit working."""
        for symbol in list(self.ex.price):
            net = self.ex.net.get(symbol, 0)
            if net:
                self.held_since.setdefault(symbol, self.clock.t)
            else:
                self.held_since.pop(symbol, None)
            if not net or self._protected(symbol, net) or self._no_stop_wanted(symbol):
                self.naked_since.pop(symbol, None)
            else:
                self.naked_since.setdefault(symbol, self.clock.t)

    def step(self) -> None:
        """Between passes: shares on Groww with no stop, no exit working and no alarm raised."""
        now = self.clock.t
        self._note_naked()
        for symbol, since in list(self.naked_since.items()):
            if now - since < SILENT_NAKED_SEC:
                continue
            net = self.ex.net.get(symbol, 0)
            held = self.held_since.get(symbol, since)
            warned = any(critical and symbol in text and at >= held - 0.01 for at, text, critical, _call in self.alerts)
            if not warned:
                pos = self.engine().positions.get(symbol)
                knows = "the bot holds it" if pos is not None else "the bot shows it flat"
                self.flag("SILENT_NAKED", symbol, f"Groww has held {net} for {now - since:.0f}s with no stop or exit working "
                          f"and no critical alert ({knows})")

    def _no_stop_wanted(self, symbol: str) -> bool:
        pos = self.engine().positions.get(symbol)
        return pos is not None and not pos.stop_active

    def settle(self) -> None:
        """After the calm: the bot and Groww must agree, every position protected, nothing left working."""
        import database
        from models import TradeLog

        eng = self.engine()
        for symbol in sorted(self.ex.price):
            net = self.ex.net.get(symbol, 0)
            pos = eng.positions.get(symbol)
            orders = self.ex.working(symbol)
            listed = ", ".join(f"{o.tag} {o.id} {o.side} {o.remaining} {o.status}" for o in orders) or "none"
            if net and pos is None:
                self.flag("UNTRACKED", symbol, f"Groww holds {net}, the bot shows flat (working orders: {listed})")
            elif pos is not None and not net:
                self.flag("PHANTOM", symbol, f"the bot shows {pos.direction} {pos.qty}, Groww is flat")
            elif pos is not None:
                want = pos.qty if pos.direction == "LONG" else -pos.qty
                if want != net:
                    self.flag("QTY_MISMATCH", symbol, f"the bot shows {want}, Groww holds {net}")
                if pos.stop_active:
                    side = "SELL" if net > 0 else "BUY"
                    stops = [o for o in orders if o.tag == "SL" and o.side == side]
                    if not stops:
                        self.flag("UNPROTECTED", symbol, f"{pos.direction} {pos.qty} held with no working stop "
                                  f"(bot's stop id {pos.sl_order_id or '-'}, no-stop watch {'on' if pos.naked_since else 'off'})")
                    elif len(stops) > 1 or stops[0].id != pos.sl_order_id or stops[0].remaining != abs(net):
                        self.flag("WRONG_STOP", symbol, f"bot follows {pos.sl_order_id or '-'} for {abs(net)}; Groww has {listed}")
            if not net and orders:
                self.flag("ORPHAN_ORDER", symbol, f"flat, but still working on Groww: {listed}")
            with database.session_factory()() as db:
                rows = db.query(TradeLog).filter(TradeLog.symbol == symbol, TradeLog.mode == "LIVE").all()
                open_rows = [r for r in rows if r.exit_time is None]
                booked = sum(float(r.gross_pnl or 0.0) for r in rows if r.exit_time is not None)
            if len(open_rows) != (1 if pos is not None else 0):
                self.flag("OPEN_ROWS", symbol, f"{len(open_rows)} open trade row(s), the bot holds {'one' if pos else 'none'}")
            if not net and pos is None and not orders:
                b, s = self.ex.bought.get(symbol, [0, 0.0]), self.ex.sold.get(symbol, [0, 0.0])
                real = s[1] - b[1]
                slack = 1.0 + 0.001 * (b[1] + s[1])
                if abs(real - booked) > slack:
                    self.flag("PNL_MISMATCH", symbol, f"fills made ₹{real:,.2f}, the trade book says ₹{booked:,.2f}")


def _tape(price: float) -> pd.DataFrame:
    """Forty flat 1-minute candles whose range is 0.3 % of the price (so the ATR is about that)."""
    half = max(TICK, price * 0.0015)
    rows, running = [], 0
    for i in range(40):
        running += 1000
        rows.append({"ts": 1_758_600_000 + i * 60, "open": price, "high": price + half, "low": price - half,
                     "close": price, "volume": running})
    return pd.DataFrame(rows)


def _tagged(fn, tag: str):
    async def inner(*args, **kwargs):
        token = TAG.set(tag)
        try:
            return await fn(*args, **kwargs)
        finally:
            TAG.reset(token)

    return inner


async def _inline_call(fn, *args, **kwargs):
    """groww_pressure.run_bot_call without threads: the call is where other tasks get their turn."""
    await asyncio.sleep(0)
    try:
        return fn(*args, **kwargs)
    finally:
        await asyncio.sleep(0)


def _wipe_db() -> None:
    import database
    from models import BotConfig, TradeLog

    with database.session_factory()() as db:
        db.query(TradeLog).delete()
        db.query(BotConfig).delete()
        db.commit()
    database.init_db()
    from strategy_engine import lost_orders_path

    lost_orders_path().unlink(missing_ok=True)  # a seed starts with no unknown orders from the one before


def _new_engine(client, clock: Clock, alerts: list, status: str, log):
    from strategy_engine import StrategyEngine

    def alert(text, critical=False, call=False, kind="trade"):
        alerts.append((clock.t, str(text), bool(critical), bool(call)))
        if critical:
            words = " ".join(str(text).split())
            log(f"ALERT{' +call' if call else ''}: {words[:150]}")

    eng = StrategyEngine(broker=client)
    eng._now = clock.now
    eng._sleep = clock.sleep
    eng._alert = alert
    eng.records_ticks = False
    eng.notes_candles = False
    eng.status = status
    return eng


async def run_seed(seed: int, profile: str = "default", steps: int = 60, faults: Faults | None = None) -> Result:
    """One random run. Needs the SMA database set up (the pytest fixture `chaos_db`)."""
    import database
    import groww_client
    import strategy_engine as se
    from models import BotConfig, TradeLog

    rng = random.Random(seed)
    result = Result(seed, profile)
    clock = Clock()
    log = lambda text: result.trace.append(f"+{clock.t:7.2f}  {text}")  # noqa: E731
    plan = faults if faults is not None else PROFILES[profile]
    ex = Exchange(clock, rng, log)
    sdk = FakeSdk(ex, clock, rng, plan, log)
    alerts: list = []

    symbols = ["AAA", "BBB", "CCC"][: rng.randint(1, 3)]
    base = {s: _tick(rng.choice([85.0, 240.0, 610.0, 1450.0, 2900.0]) * rng.uniform(0.9, 1.1)) for s in symbols}
    tapes = {s: _tape(base[s]) for s in symbols}
    for s in symbols:
        ex.price[s] = base[s]
    qty = rng.choice([1, 7, 25, 100])
    tsl = rng.random() < 0.6
    ref = max(base.values())

    saved = (se.time, se.market_is_open, groww_client.run_bot_call)
    se.time, se.market_is_open, groww_client.run_bot_call = _Time(clock), (lambda now=None: True), _inline_call
    try:
        _wipe_db()
        client = groww_client.GrowwClient(mode="LIVE", token="chaos-test-token")
        client._sdk = sdk

        async def refresh(symbol):
            return ex.price[symbol], tapes[symbol], "GROWW"

        async def refresh_ltps(names):
            return {}

        client.refresh, client.refresh_ltps = refresh, refresh_ltps
        client.confirm_close = None
        client.place_entry = _tagged(client.place_entry, "ENTRY")
        client.place_exit = _tagged(client.place_exit, "EXIT")
        client.place_sl = _tagged(client.place_sl, "SL")
        client.set_mode = lambda mode, token=None: None

        box = {"eng": _new_engine(client, clock, alerts, "RUNNING", log)}
        box["eng"].load_config()
        with database.session_factory()() as db:
            row = db.get(BotConfig, 1)
            row.trade_symbols, row.symbol, row.trading_mode = ",".join(symbols), symbols[0], "LIVE"
            row.qty, row.max_trades_per_day = qty, rng.choice([400, 400, 400, 6])
            row.max_daily_loss = rng.choice([1e9, 1e9, 1e9, qty * ref * 0.01])
            row.atr_multiplier = rng.choice([1.5, 2.5, 4.0])
            row.entry_cutoff_time, row.square_off_time = "15:00", "15:15"
            if tsl:
                row.stop_type, row.tsl_mode = "TSL", "PERCENT"
                row.tsl_sl_pct, row.tsl_trail_pct = rng.choice([0.4, 0.8, 1.5]), rng.choice([0.1, 0.3])
                row.tsl_target_pct = rng.choice([0.0, 0.6, 1.2])
            db.commit()
        monitor = Monitor(ex, clock, lambda: box["eng"], alerts, result)
        ex.on_change = monitor.on_change
        errors: list[str] = []

        async def act(name: str, coro):
            from strategy_engine import ForceRefused

            try:
                out = await coro
                log(f"action {name}: {out}")
            except ForceRefused as exc:
                log(f"action {name} refused: {exc}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log(f"action {name} RAISED {type(exc).__name__}: {exc}")
                errors.append(f"{name}: {type(exc).__name__}: {exc}")

        async def one_pass():
            eng = box["eng"]
            try:
                await eng.tick(clock.now())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - `run` catches the same way and carries on
                log(f"pass raised {type(exc).__name__}: {exc}")

        def restart(why: str) -> None:
            log(f"=== {why}: a new process restores the open books ===")
            eng = _new_engine(client, clock, alerts, "STOPPED", log)
            eng.restore_open_books()
            box["eng"], box["resume_at"] = eng, clock.t + rng.uniform(2, 25)

        async def step(chaos: bool) -> None:
            eng = box["eng"]
            start = clock.t
            jobs = []
            if chaos:
                for s in symbols:
                    move = rng.gauss(0, 0.0008)
                    if rng.random() < plan.gap:
                        move += rng.choice([-1, 1]) * rng.uniform(0.005, 0.02)
                        log(f"gap {s} {move * 100:+.2f}%")
                    ex.set_price(s, ex.price[s] * (1 + move))
                if rng.random() < plan.outage and clock.t >= sdk.outage_until:
                    sdk.outage_until = clock.t + rng.uniform(3, 20)
                    log(f"OUTAGE until +{sdk.outage_until:.1f}")
                for s in symbols:
                    for o in ex.working(s, ("SL",)):
                        if not o.triggered and rng.random() < plan.stop_killed:
                            ex.kill_stop(o)
                    if ex.net.get(s) and rng.random() < plan.manual_sell:
                        ex.app_sell(s)
                if eng.status != "RUNNING" and clock.t >= box.get("resume_at", 0.0) and rng.random() < 0.3:
                    eng.release_manual_panic()
                    if eng.status in ("STOPPED", "PAUSED") or (eng.status == "HALTED" and rng.random() < 0.2):
                        log(f"Start pressed (was {eng.status})")
                        eng.status, eng.halt_reason = "RUNNING", ""
                for s in symbols:
                    held = s in eng.positions
                    roll = rng.random()
                    if not held and not ex.net.get(s) and eng.status == "RUNNING" and roll < 0.25:
                        side = rng.choice(["BULLISH", "BEARISH"])
                        jobs.append((f"enter {s} {side}", eng.direct_order(s, side, why="NEWS")))
                    elif held and roll < 0.06:
                        jobs.append((f"close {s}", eng.close_symbol(s)))
                    elif held and roll < 0.09:
                        jobs.append((f"reverse {s}", eng.reverse_position(s)))
                roll = rng.random()
                if roll < 0.012:
                    jobs.append(("PANIC", eng.kill("Manual PANIC SQUARE-OFF")))
                elif roll < 0.03 and eng.status == "RUNNING":
                    log("Pause pressed")
                    eng.status = "PAUSED"
            tasks = []
            for name, coro in jobs:
                if rng.random() < 0.5:
                    tasks.append(asyncio.create_task(act(name, coro)))  # next to the pass
                else:
                    await act(name, coro)
            tasks.append(asyncio.create_task(one_pass()))
            if chaos and rng.random() < plan.crash:
                # The process is killed wherever it happens to be: let it run a random number of turns, then stop it.
                for _ in range(rng.randint(0, 40)):
                    await asyncio.sleep(0)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                restart("CRASH")
            else:
                await asyncio.gather(*tasks)
                if chaos and rng.random() < plan.restart:
                    restart("RESTART")
            clock.t = max(clock.t, start + 1.0)
            ex.advance()
            monitor.step()

        for _ in range(steps):
            await step(True)
        log("=== calm: every fault off, prices still ===")
        sdk.faults, sdk.outage_until = CALM, 0.0
        for _ in range(SETTLE_SEC):
            await step(False)
            if box["eng"].status == "STOPPED" and clock.t >= box.get("resume_at", 0.0):
                box["eng"].status = "RUNNING"  # the owner presses Start after a restart
        monitor.settle()
        for text in dict.fromkeys(errors):
            monitor.flag("ENGINE_ERROR", text.split(":")[0], text)
        with database.session_factory()() as db:
            trades = db.query(TradeLog).count()
        result.stats = {"trades": trades, "orders": len(ex.orders), "calls": sdk.calls,
                        "fills": sum(1 for o in ex.orders.values() if o.filled), "alerts": len(alerts)}
    finally:
        se.time, se.market_is_open, groww_client.run_bot_call = saved
    return result
