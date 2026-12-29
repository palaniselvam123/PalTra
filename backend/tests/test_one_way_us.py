"""Price moves one way for US stocks (one_way_us.py): the day from 1-minute candles, live, past days, the pass."""
import asyncio
import datetime as dt

import numpy as np
import pandas as pd
import pytest

import one_way_us
import session_clock

ET = session_clock.US.tz
MON, TUE, WED = dt.date(2026, 12, 21), dt.date(2026, 12, 22), dt.date(2026, 12, 23)
EVE = dt.date(2026, 12, 24)  # closes at 13:00


def at(day, hh, mm):
    return dt.datetime.combine(day, dt.time(hh, mm), tzinfo=ET)


def bars(day, path, minutes=390, volume=1000.0):
    """1-minute candles whose close follows `path` (share of the day 0-1 -> price); volume a running total."""
    start = int(at(day, 9, 30).timestamp())
    share = np.arange(minutes + 1) / 390
    price = np.array([path(s) for s in share], dtype=float)
    return pd.DataFrame({"ts": start + np.arange(minutes) * 60, "open": price[:-1], "high": np.maximum(price[:-1], price[1:]),
                         "low": np.minimum(price[:-1], price[1:]), "close": price[1:], "volume": volume * np.arange(1, minutes + 1)})


def rise(s):
    return 100 + 4 * s


def fall(s):
    return 200 - 8 * s


def turn(s):
    return 100 + 20 * (s if s < 0.3 else max(0.4 - s, 0) * 3)


def reader(tapes, asked=None):
    async def tape_of(symbol, first, last):
        if asked is not None:
            asked.append((symbol, first, last))
        got = tapes[symbol]
        if isinstance(got, Exception):
            raise got
        return pd.concat(got, ignore_index=True)

    return tape_of


async def run(kind, tapes, now, days=1, asked=None):
    p = one_way_us.Pass(kind, reader(tapes, asked), clock=lambda: now)
    p.start(list(tapes), days)
    await p._task
    return p


def test_the_day_is_the_open_and_every_five_minutes():
    day = one_way_us.by_day(pd.concat([bars(MON, rise), bars(TUE, fall, minutes=7)], ignore_index=True))
    seq = day[MON]
    assert (seq["t"][0], seq["t"][1], seq["t"][-1], len(seq["t"])) == (570, 575, 960, 79)
    assert seq["p"][0] == 100 and seq["p"][-1] == pytest.approx(104)
    assert list(day[TUE]["t"]) == [570, 575, 577]
    assert seq["value_m"] == pytest.approx(390 * 1000 * 102 / 1e6, abs=0.1)


@pytest.mark.asyncio
async def test_live_so_far_today_in_india_time():
    tapes = {"UPP": [bars(MON, rise), bars(TUE, rise), bars(WED, rise, 240, 3000)],
             "DWN": [bars(WED, fall, 240)], "TRN": [bars(WED, turn, 240)], "FLAT": [bars(WED, lambda s: 50 + s * .1, 240)]}
    p = await run("live", tapes, at(WED, 13, 30))
    out = one_way_us.live(p.result, 1.5, 33)
    assert sorted(r["symbol"] for r in out["rows"]) == ["DWN", "UPP"] and out["stocks"] == 4
    up = next(r for r in out["rows"] if r["symbol"] == "UPP")
    assert up["side"] == "UP" and up["from_at"] == "20:00" and up["to_at"] == "00:00" and up["rvol"] == 3.0
    assert "turn_pct" not in up  # measured on NSE stocks only
    # The filters answer from the prices already read.
    assert one_way_us.live(p.result, 3.5, 33)["rows"] == []


@pytest.mark.asyncio
async def test_too_early_and_before_the_open():
    p = await run("live", {"UPP": [bars(WED, rise, 20)]}, at(WED, 9, 50))
    assert one_way_us.live(p.result, 1.5, 33)["note"].startswith("Too early")
    assert "Press Scan now" in one_way_us.live(None, 1.5, 33)["note"]
    asked = []
    p = await run("live", {"UPP": [bars(TUE, rise)]}, at(WED, 8, 0), asked=asked)  # the last session
    assert asked[0][2] == TUE and one_way_us.live(p.result, 1.5, 33)["day"] == "2026-12-22"
    # Saturday after Christmas: the last session is the short Thursday.
    assert one_way_us.live_day(at(dt.date(2026, 12, 26), 12, 0)) == EVE


@pytest.mark.asyncio
async def test_past_days_with_the_next_day():
    up2 = lambda s: 104 + 2 * s  # noqa: E731
    tapes = {"UPP": [bars(TUE, rise), bars(WED, up2), bars(EVE, lambda s: 106 + 5 * s, 210)],
             "DWN": [bars(TUE, fall), bars(WED, lambda s: 192 + 8 * s), bars(EVE, lambda s: 200, 210)],
             "SPL": [bars(TUE, rise), bars(WED, lambda s: 10 + s), bars(EVE, lambda s: 11, 210)],
             "CUT": [bars(TUE, rise, 200)]}
    p = await run("past", tapes, at(dt.date(2026, 12, 25), 12, 0), days=3)
    assert p.result["days"] == [TUE, WED, EVE]
    out = one_way_us.past(p.result, 1.5, 33)
    rows = {(r["day"], r["symbol"]): r for r in out["rows"]}
    assert rows[("2026-12-22", "UPP")]["next_day_pct"] == pytest.approx((106 / 104 - 1) * 100, abs=0.01)
    assert rows[("2026-12-22", "DWN")]["next_day_pct"] == pytest.approx(-(200 / 192 - 1) * 100, abs=0.01)  # turned
    assert rows[("2026-12-22", "SPL")]["next_day_pct"] is None   # a split, not a crash
    assert ("2026-12-22", "CUT") not in rows                     # prices stop before the close
    assert ("2026-12-24", "UPP") in rows and rows[("2026-12-24", "UPP")]["next_day_pct"] is None  # 13:00 close counts
    assert {d["day"]: d["stocks"] for d in out["days"]} == {"2026-12-22": 3, "2026-12-23": 3, "2026-12-24": 3}
    one = one_way_us.past(p.result, 1.5, 33, "2026-12-22")
    assert {r["day"] for r in one["rows"]} == {"2026-12-22"}
    assert next(r for r in one["rows"] if r["symbol"] == "UPP")["next_day"] == "2026-12-23"
    # The same order whatever stock was read first (UPP and SPL moved the same).
    p.result["series"][TUE] = dict(reversed(list(p.result["series"][TUE].items())))
    assert one_way_us.past(p.result, 1.5, 33, "2026-12-22")["rows"] == one["rows"]


@pytest.mark.asyncio
async def test_today_is_no_past_day_until_it_closes():
    assert one_way_us.finished_day(at(WED, 15, 59)) == TUE
    assert one_way_us.finished_day(at(WED, 16, 0)) == WED


@pytest.mark.asyncio
async def test_failures_and_stop_keep_the_last_result():
    tapes = {"UPP": [bars(WED, rise, 240)], "BAD": RuntimeError("no such stock")}
    p = await run("live", tapes, at(WED, 13, 30))
    assert p.snapshot()["failed"] == 1 and p.error is None
    before = p.result
    p._tape_of = reader({f"X{i}": RuntimeError("rate limit") for i in range(50)})
    p.start([f"X{i}" for i in range(50)])
    await p._task
    assert "rate limit" in p.error and p.done < 15 and p.result is before

    async def slow(*_):
        await asyncio.sleep(30)

    p._tape_of = slow
    p.start(["UPP"])
    await asyncio.sleep(0)
    p.stop("Stopped by you.")
    await p._task
    assert p.snapshot()["stopped"] == "Stopped by you." and not p.snapshot()["running"] and p.result is before


@pytest.mark.asyncio
async def test_routes(monkeypatch):
    import main
    import us_tape

    async def client():
        raise us_tape.NoKey("No Alpaca key saved.")

    monkeypatch.setattr(us_tape.reader, "client", client)
    with pytest.raises(main.HTTPException) as no_key:
        await main.us_one_way_start(main.UsOneWayStart(symbols=["AAPL"]))
    assert no_key.value.status_code == 409
    with pytest.raises(main.HTTPException) as empty:
        await main.us_one_way_start(main.UsOneWayStart())
    assert empty.value.status_code == 400
    out = await main.us_one_way_live(1.5, 33)
    assert out["rows"] == [] and out["running"] is False and "us_market" in out
    assert (await main.us_one_way_past(1.5, 33, None))["days"] == []
    assert (await main.scan_stop("onewayus"))["stopped"] is False
