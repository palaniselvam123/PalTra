"""Backtests read past candles with the Scalp scans' own Groww key when it is logged in (main._history_broker), so a
long backtest never uses up the main key the live bots and the price feed share (owner's "too many requests" case)."""
from __future__ import annotations

import types


def test_backtests_use_the_scans_key_when_logged_in(monkeypatch):
    import main

    scans = types.SimpleNamespace(token="scan-token")
    monkeypatch.setattr(main, "_scan_broker", lambda: scans)
    assert main._history_broker() is scans
    # the scans' key not logged in: the main login, as before
    monkeypatch.setattr(main, "_scan_broker", lambda: types.SimpleNamespace(token=""))
    assert main._history_broker() is main.engine.broker
    monkeypatch.setattr(main, "_scan_broker", lambda: main.engine.broker)
    assert main._history_broker() is main.engine.broker
