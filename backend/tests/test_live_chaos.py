"""LIVE safety under a misbehaving Groww (tests/groww_chaos.py). No network, no real order.

Every run is one seed: the same seed plays the same faults. A longer soak:

    CHAOS_SEEDS=2000 CHAOS_PROFILE=default python -m pytest tests/test_live_chaos.py -k soak -s
"""
from __future__ import annotations

import collections
import os

import pytest

from tests import groww_chaos as chaos


@pytest.fixture
def chaos_db(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/chaos.db")
    monkeypatch.setenv("TRADING_MODE", "PAPER")
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    yield
    database.reset_engine()


@pytest.mark.asyncio
async def test_soak(chaos_db):
    """Not part of the normal run: set CHAOS_SEEDS to play many seeds and print what broke."""
    count = int(os.environ.get("CHAOS_SEEDS", "0") or 0)
    if not count:
        pytest.skip("set CHAOS_SEEDS to run the soak")
    first = int(os.environ.get("CHAOS_SEED_START", "1") or 1)
    profile = os.environ.get("CHAOS_PROFILE", "default")
    show = int(os.environ.get("CHAOS_SHOW", "1") or 1)
    by_code: dict[str, list] = collections.defaultdict(list)
    totals = collections.Counter()
    for seed in range(first, first + count):
        result = await chaos.run_seed(seed, profile)
        totals.update(result.stats)
        for code in result.codes:
            by_code[code].append(result)
    print(f"\n{count} seeds, profile {profile}: {dict(totals)}")
    for code, results in sorted(by_code.items(), key=lambda kv: -len(kv[1])):
        print(f"\n===== {code}: {len(results)} seed(s): {[r.seed for r in results][:25]}")
        for result in results[:show]:
            print(result.report())
    assert not by_code, {code: len(results) for code, results in by_code.items()}


def _only(**chances) -> chaos.Faults:
    return chaos.replace(chaos.CALM, **chances)


def test_a_stop_triggers_and_fills_on_the_fake_exchange():
    clock, log = chaos.Clock(), []
    ex = chaos.Exchange(clock, chaos.random.Random(1), log.append)
    sdk = chaos.FakeSdk(ex, clock, chaos.random.Random(1), chaos.CALM, log.append)
    ex.price["AAA"] = 100.0
    token = chaos.TAG.set("ENTRY")
    buy = sdk.place_order(trading_symbol="AAA", transaction_type="BUY", quantity=10, order_type="LIMIT", price=100.2)
    chaos.TAG.set("SL")
    stop = sdk.place_order(trading_symbol="AAA", transaction_type="SELL", quantity=10, order_type="SL", price=98.8, trigger_price=99.0)
    chaos.TAG.reset(token)
    clock.t += 1
    ex.advance()
    assert ex.net["AAA"] == 10 and ex.orders[buy["groww_order_id"]].status == "EXECUTED"
    ex.set_price("AAA", 98.9)  # through the trigger, inside the limit
    clock.t += 1
    ex.advance()
    assert ex.net["AAA"] == 0 and ex.orders[stop["groww_order_id"]].status == "EXECUTED"


def test_a_gap_through_the_limit_leaves_the_stop_triggered_and_unfilled():
    clock, log = chaos.Clock(), []
    ex = chaos.Exchange(clock, chaos.random.Random(1), log.append)
    sdk = chaos.FakeSdk(ex, clock, chaos.random.Random(1), chaos.CALM, log.append)
    ex.price["AAA"], ex.net["AAA"] = 100.0, 10
    token = chaos.TAG.set("SL")
    stop = sdk.place_order(trading_symbol="AAA", transaction_type="SELL", quantity=10, order_type="SL", price=98.8, trigger_price=99.0)
    chaos.TAG.reset(token)
    ex.set_price("AAA", 97.0)
    clock.t += 5
    ex.advance()
    order = ex.orders[stop["groww_order_id"]]
    assert order.status == "TRIGGERED" and order.filled == 0 and ex.net["AAA"] == 10


@pytest.mark.asyncio
async def test_the_same_seed_plays_the_same_run(chaos_db):
    first = await chaos.run_seed(11, "default", steps=25)
    again = await chaos.run_seed(11, "default", steps=25)
    assert first.trace == again.trace and first.stats["orders"] > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", [1, 2, 3, 4])
async def test_with_no_fault_the_bot_and_groww_agree(chaos_db, seed):
    result = await chaos.run_seed(seed, "none")
    assert not result.violations, result.report()
    assert result.stats["fills"] > 0


# Faults the LIVE safeguards already ride out: after them the bot and Groww agree, every position has its stop,
# nothing is left working and no action ends in an error of the bot's own.
HOLDS = {
    "refused orders": _only(place_fail=0.2, place_reject=0.1),
    "failed reads": _only(read_fail=0.3, positions_fail=0.3),
    "slow calls": _only(slow=0.3),
    "refused stop changes": _only(modify_fail=0.3, modify_lost=0.2),
    "stops the exchange drops": _only(stop_killed=0.06),
    "gaps through the stop": _only(gap=0.15),
    "outages": _only(outage=0.08),
    # Groww's error replies: a server-error code after the order went in or when it did not, and a success reply
    # without an order id. None of them is "not placed" (order_refs.REFUSAL_CODES).
    "error replies": _only(error_in=0.15, error_out=0.15, no_id=0.1),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(HOLDS))
async def test_safeguards_that_hold(chaos_db, name):
    for seed in (1, 2, 3):
        result = await chaos.run_seed(seed, name, faults=HOLDS[name])
        assert not result.violations, result.report()


# What the simulator found (Dec 2026). Each is pinned to one seed and marked as an expected failure; `strict` makes the
# test fail the day a fix lands, so the marker is taken off with the fix. (name, faults or profile, seed, violation)
FOUND: list = [
    # Nothing open (Dec 2026): the six found first are fixed and listed in FIXED. Add a new finding here with its seed.
]

# Found by the simulator and fixed (Dec 2026): the seeds that showed each one, kept as ordinary tests.
FIXED = [
    # The stop watch judged one trade, waited on Groww, then closed whatever trade the stock held by then.
    ("stop watch closes only the trade it judged", _only(manual_sell=0.05), 8, "UNTRACKED"),
    # Stop refused at entry and the exit at once failed too: one alert, then nothing retried.
    ("refused stop and failed exit: the bot keeps trying", "default", 6, "UNPROTECTED"),
    # Close / Reverse passed Groww's raw error on when the stop cancel call itself failed.
    ("a failed stop cancel is a plain refusal", _only(cancel_fail=0.25), 2, "ENGINE_ERROR"),
    ("a failed stop cancel is a plain refusal (network)", "network", 1, "ENGINE_ERROR"),
    # A part-filled exit left the bot's quantity unchanged; the next stop move set the stop to the old quantity.
    ("part-filled exit: the bot keeps the old quantity", _only(partial=0.3), 6, "QTY_MISMATCH"),
    ("part-filled exit: the stop is moved with the old quantity", _only(partial=0.3), 5, "DOUBLE_EXIT"),
    # A place_order whose answer was lost was treated as "not placed" while the order could be live on Groww. Every
    # order now carries our own reference id and a lost answer is looked up by it (tests/test_live_lost_orders.py).
    ("entry answer lost: the fill is never booked", _only(place_lost=0.12), 2, "UNTRACKED"),
    ("stop / exit answer lost: a second closing order goes out", _only(place_lost=0.12), 3, "DOUBLE_EXIT"),
    ("order whose answer was lost is left working", _only(place_lost=0.12), 3, "ORPHAN_ORDER"),
    # An unfilled order was called cancelled after one status read, while Groww still showed CANCELLATION_REQUESTED.
    ("unfilled exit not confirmed cancelled before the stop is placed again", _only(cancel_lag=0.5, no_fill=0.15, slow_fill=0.15), 3, "DOUBLE_EXIT"),
    ("unfilled entry not confirmed cancelled: it fills later", _only(cancel_lag=0.5, no_fill=0.15, slow_fill=0.15), 7, "UNTRACKED"),
    # An exit Groww made was booked at the stock's average closing price of the whole day.
    ("second trade of the day booked at the day's average price", "default", 16, "PNL_MISMATCH"),
    # Found while fixing those: the no-stop watch placed the stop again without the order lock, next to the exit a
    # Close action was sending at that moment.
    ("no-stop watch re-places the stop next to a Close's exit", "default", 1137, "DOUBLE_EXIT"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name,faults,seed,code", FIXED, ids=[row[0] for row in FIXED])
async def test_fixed_after_the_simulator_found_it(chaos_db, name, faults, seed, code):
    if isinstance(faults, str):
        result = await chaos.run_seed(seed, faults)
    else:
        result = await chaos.run_seed(seed, name, faults=faults)
    assert code not in result.codes, result.report()


@pytest.mark.asyncio
@pytest.mark.parametrize("name,faults,seed,code", FOUND, ids=[row[0] for row in FOUND])
@pytest.mark.xfail(strict=True, reason="found by the broker fault simulator; not fixed yet")
async def test_found_by_the_simulator(chaos_db, name, faults, seed, code):
    if isinstance(faults, str):
        result = await chaos.run_seed(seed, faults)
    else:
        result = await chaos.run_seed(seed, name, faults=faults)
    assert code not in result.codes, result.report()
