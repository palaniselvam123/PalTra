"""Exits Groww made are booked at Groww's real price (owner's ADANIENSOL / SYRMA case of 8 Dec: two LIVE shorts stopped
out were booked at their own entry price, +0.10 and +0.50, instead of the stop's buy). Read-only: no order is placed."""
from __future__ import annotations

import asyncio

from groww_client import GrowwClient


def _live(monkeypatch, sdk):
    import groww_client

    monkeypatch.setattr(groww_client, "desk_session_token", lambda: "")
    monkeypatch.setattr(groww_client, "_env_access_token", lambda: "")
    client = GrowwClient(mode="LIVE", token="test-token")
    client._require_sdk = lambda: sdk
    return client


class Book:
    """Groww's positions book after a short (sold at 1,324.90) was bought back by its stop at 1,339.40."""

    def __init__(self, rows):
        self.rows = rows

    def get_positions_for_user(self, segment, timeout=None):  # noqa: ARG002
        return {"positions": self.rows}


def test_a_short_is_closed_by_the_bought_side(monkeypatch):
    row = {"trading_symbol": "ADANIENSOL", "product": "MIS", "net_quantity": 0,
           "credit_quantity": 1, "credit_price": 1339.4, "debit_quantity": 1, "debit_price": 1324.9}
    client = _live(monkeypatch, Book([row]))
    assert asyncio.run(client.closed_price("ADANIENSOL", "SHORT")) == 1339.4
    assert asyncio.run(client.closed_price("ADANIENSOL", "LONG")) == 1324.9


def test_plain_buy_sell_names_win(monkeypatch):
    row = {"trading_symbol": "SYRMA", "product": "MIS", "buy_price": 1648.0, "sell_price": 1641.4,
           "credit_price": 1.0, "debit_price": 2.0}
    client = _live(monkeypatch, Book([row]))
    assert asyncio.run(client.closed_price("SYRMA", "SHORT")) == 1648.0
    assert asyncio.run(client.closed_price("SYRMA", "LONG")) == 1641.4


class Orders:
    def __init__(self, detail_price):
        self.detail_price = detail_price
        self.calls = []

    def get_order_status(self, groww_order_id, segment, timeout=None):  # noqa: ARG002
        self.calls.append("status")
        return {"groww_order_id": groww_order_id, "order_status": "EXECUTED", "filled_quantity": 1}

    def get_order_detail(self, groww_order_id, segment, timeout=None):  # noqa: ARG002
        self.calls.append("detail")
        return {"groww_order_id": groww_order_id, "order_status": "EXECUTED", "average_fill_price": self.detail_price}


def test_a_filled_order_without_a_price_reads_its_detail(monkeypatch):
    sdk = Orders(1339.4)
    client = _live(monkeypatch, sdk)
    assert asyncio.run(client.read_order("GRW-SL-1")) == ("EXECUTED", 1339.4)
    assert sdk.calls == ["status", "detail"]
    # a pending order is not asked for its detail
    class Pending(Orders):
        def get_order_status(self, groww_order_id, segment, timeout=None):  # noqa: ARG002
            self.calls.append("status")
            return {"order_status": "OPEN"}

    pending = Pending(None)
    assert asyncio.run(_live(monkeypatch, pending).read_order("GRW-SL-2")) == ("OPEN", None)
    assert pending.calls == ["status"]
