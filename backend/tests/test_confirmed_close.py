"""Confirmed close: a closing candle is judged on Groww's recorded last minute, not on the last price fetched
(owner's TATAELXSI case of 7 Dec: judged green at 4,093.00, Groww closed it red at 4,090.00). Candles only, no order."""
from __future__ import annotations

import asyncio
import datetime as dt
import time

import pandas as pd

from groww_client import IST

# 14:10 IST on 7 Dec 2026, a 5-minute candle boundary.
BOUNDARY = int(dt.datetime(2026, 12, 7, 14, 10, tzinfo=IST).timestamp())


def _tape(last_close: float) -> pd.DataFrame:
    rows = [{"ts": BOUNDARY - (40 - i) * 60, "open": 4090.0, "high": 4095.0, "low": 4085.0, "close": 4091.0,
             "volume": 1000 * (i + 1)} for i in range(40)]
    rows[-1].update(open=4092.5, close=last_close)  # 14:09, ended on the last price the bot fetched
    rows.append({"ts": BOUNDARY, "open": 4089.0, "high": 4089.0, "low": 4089.0, "close": 4089.0, "volume": 41000})
    return pd.DataFrame(rows)


class RecentSdk:
    def __init__(self, with_last: bool = True):
        self.calls = 0
        self.with_last = with_last

    def get_historical_candle_data(self, **kwargs):  # noqa: ARG002
        self.calls += 1
        rows = [[BOUNDARY - (6 - i) * 60, 4090.0, 4095.0, 4085.0, 4091.0, 35000 + i] for i in range(6)]
        rows[-1] = [BOUNDARY - 60, 4092.5, 4093.4, 4083.2, 4090.0, 40500]  # Groww's real 14:09
        if not self.with_last:
            rows = rows[:-1]
        rows.append([BOUNDARY, 4090.6, 4090.6, 4088.0, 4088.0, 41200])  # the forming minute: not taken
        return {"candles": rows}


def _client(monkeypatch, sdk, open_=True):
    import groww_client
    from groww_client import GrowwClient

    monkeypatch.setattr(groww_client, "desk_session_token", lambda: "")
    monkeypatch.setattr(groww_client, "_env_access_token", lambda: "")
    monkeypatch.setattr(groww_client, "market_is_open", lambda now=None: open_)
    client = GrowwClient(mode="PAPER", token="test-token")
    client._require_sdk = lambda: sdk
    tape = _tape(4093.0)
    client._candle_frames["TATAELXSI"] = tape
    client._quotes["TATAELXSI"] = (4089.0, tape, time.monotonic())
    return client


def test_the_closing_minute_takes_groww_s_close(monkeypatch):
    sdk = RecentSdk()
    client = _client(monkeypatch, sdk)
    got = asyncio.run(client.confirm_close("TATAELXSI", BOUNDARY))
    assert got is not None and sdk.calls == 1
    last = got[got["ts"] == BOUNDARY - 60].iloc[-1]
    assert last["close"] == 4090.0 and last["open"] == 4092.5  # red now, as Groww recorded it
    forming = got[got["ts"] == BOUNDARY].iloc[-1]
    assert forming["close"] == 4089.0, "the forming minute stays on the live price"
    assert got["ts"].is_unique and got["ts"].is_monotonic_increasing and len(got) == 41
    assert client.close_fixes[-1] == {"symbol": "TATAELXSI", "minute": BOUNDARY - 60, "was": 4093.0, "now": 4090.0}
    assert client._quotes["TATAELXSI"][1] is got
    # once per boundary, whichever bot asks
    assert asyncio.run(client.confirm_close("TATAELXSI", BOUNDARY)) is None and sdk.calls == 1


def test_no_confirmation_leaves_the_tape(monkeypatch):
    sdk = RecentSdk(with_last=False)
    client = _client(monkeypatch, sdk)
    assert asyncio.run(client.confirm_close("TATAELXSI", BOUNDARY)) is None
    assert client._candle_frames["TATAELXSI"].iloc[-2]["close"] == 4093.0
    closed = _client(monkeypatch, RecentSdk(), open_=False)
    assert asyncio.run(closed.confirm_close("TATAELXSI", BOUNDARY)) is None


def test_the_engine_waits_then_judges_on_the_confirmed_tape(monkeypatch):
    import strategy_engine
    from strategy_engine import StrategyEngine

    monkeypatch.setattr(strategy_engine, "market_is_open", lambda now=None: True)
    eng = StrategyEngine.__new__(StrategyEngine)
    eng._close_confirmed = {}
    eng._frames = {"TATAELXSI": object()}
    asked = []
    confirmed = _tape(4090.0)

    class Broker:
        async def confirm_close(self, symbol, boundary):
            asked.append((symbol, boundary))
            return confirmed

    eng.broker = Broker()

    class Cfg:
        candle_minutes = 5
        entry_mode = "SMA"
        stock_settings = ""

    monkeypatch.setattr(strategy_engine, "_cfg_for", lambda cfg, symbol: cfg)
    monkeypatch.setattr(strategy_engine, "stock_overrides", lambda cfg, symbol: {})
    monkeypatch.setattr(StrategyEngine, "_exit_minutes", lambda self, symbol, cfg: 5)
    tape = _tape(4093.0)
    at = lambda sec: dt.datetime.fromtimestamp(BOUNDARY + sec, IST)  # noqa: E731
    run = lambda sec: asyncio.run(eng._confirmed_close("TATAELXSI", Cfg(), at(sec), tape))  # noqa: E731
    assert run(0.5) is True and asked == []  # a moment for Groww to record the last minute
    assert run(2.5) is confirmed and asked == [("TATAELXSI", BOUNDARY)]
    assert run(3.5) is None and len(asked) == 1  # once per boundary
    assert asyncio.run(eng._confirmed_close("TATAELXSI", Cfg(), at(300 + 45), tape)) is None  # past the window
    assert asyncio.run(eng._confirmed_close("TATAELXSI", Cfg(), at(120), tape)) is None  # inside a candle
    eng.broker = object()  # replays / research: no confirmation
    assert asyncio.run(eng._confirmed_close("TATAELXSI", Cfg(), at(305), tape)) is None
