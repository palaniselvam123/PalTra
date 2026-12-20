"""The Supertrend / VWAP stop is placed on the candles it trails on (owner's R2122-392 case).

In candle-colour mode the bot's own candle is 1 minute, so the stop was placed from the 1-minute Supertrend line (or the
1-minute ATR) while it trailed on the 15-minute colour candles: a 15-minute colour buy got a stop a 1-minute swing away
and was stopped out 40 seconds in. The stop at entry now reads the same colour candles."""
from __future__ import annotations

import pandas as pd
import pytest

from tests.test_candle_patterns import DAY, DAY0, _rows
from tests.test_gap_mode import _settings, db  # noqa: F401  (db is a fixture)


def _zigzag(n: int, base: float = 1000.0) -> list[tuple[float, float]]:
    # Seven minutes up 0.5 each, seven down, one flat: 15-minute candles about 3.5 wide, 1-minute ones 0.6.
    out, price = [], base
    for k in range(n):
        step = k % 15
        move = 0.5 if step < 7 else (-0.5 if step < 14 else 0.0)
        out.append((price, price + move))
        price += move
    return out


def _day() -> pd.DataFrame:
    morning = _zigzag(30)  # 09:15-09:44
    rise = [(1000.0 + 0.2 * k, 1000.2 + 0.2 * k) for k in range(15)]  # 09:45-09:59: one green 15-minute candle
    top = 1003.0
    # 10:00-10:14: a 2.5-point dip in the first minutes, then back up: still a green 15-minute candle.
    dip = [(top, top - 1.0), (top - 1.0, top - 2.0), (top - 2.0, top - 2.5)]
    back = [(top - 2.5 + 0.5 * k, top - 2.0 + 0.5 * k) for k in range(12)]
    after = _zigzag(330, base=back[-1][1])
    frame = pd.DataFrame(_rows(DAY0, _zigzag(375)) + _rows(DAY, morning + rise + dip + back + after))
    return frame


async def _first_long(database, **over):
    from sma_research.replayer import replay_symbol

    trades = await replay_symbol(
        _day(), "STX", [DAY],
        _settings(database, entry_mode="COLOUR", pattern_tf=15, qty=1, use_stop=True, **over),
    )
    longs = [t for t in trades if t["direction"] == "LONG"]
    assert longs, trades
    return longs[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_type", ["SUPERTREND", "VWAP"])
async def test_the_colour_buy_rides_out_a_one_minute_dip(db, stop_type):  # noqa: F811
    first = await _first_long(db, stop_type=stop_type)
    assert first["entry_time"].strftime("%H:%M") == "10:00"
    # A 2.5-point dip is nothing on 15-minute candles about 3.5 wide: the stop is not hit in the first minutes.
    assert first["exit_reason"] not in ("ST_SL_HIT", "VWAP_SL_HIT") or first["exit_time"].strftime("%H:%M") >= "10:15", first


@pytest.mark.asyncio
async def test_the_bot_candle_keeps_its_own_stop(db):  # noqa: F811
    """A plain SMA bot (its own candle is the exit candle) places the stop as before."""
    from sma_research.replayer import replay_symbol

    trades = await replay_symbol(
        _day(), "STX", [DAY], _settings(db, qty=1, use_stop=True, stop_type="SUPERTREND", st_period=5, st_mult=1.5),
    )
    assert all(t["exit_reason"] for t in trades)
