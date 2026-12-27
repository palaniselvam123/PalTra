"""Shared test settings."""
from __future__ import annotations

import os
import tempfile

# Tests must not download Groww's instrument list. Prices fall back to the
# NSE price-band tick unless a test sets the table itself.
os.environ.setdefault("SMA_TICK_SIZES", "off")
# The desk's news watcher (news_impact.py) stays off: it would read the desk DB from a
# TestClient's short-lived event loop and leave aiosqlite connections behind.
os.environ.setdefault("NEWS_WATCH", "off")
# Likewise the US practice desk loop (us_desk.py).
os.environ.setdefault("US_DESK", "off")
os.environ.setdefault("SPLIT_LIST", "off")  # NSE is never asked for its splits (split_adjust.py)
os.environ.setdefault("MCX_DESK", "off")  # and the MCX practice desk loop (mcx_desk.py)
os.environ.setdefault("AUTO_LOGIN", "off")  # the morning Groww login never runs in tests (it would call Groww)
os.environ.setdefault("DESK_REPLAY_HOURS", "any")  # CI runs at any hour; the market-hours refusal has its own test

# Importing the research store writes its schema. Keep that off the real
# research_data/research.db. Under pytest-xdist every worker gets its own file: the workers inherit the controller's
# environment, so a path set there was one SQLite file shared by every worker ("database is locked" while collecting).
if os.environ.get("PYTEST_XDIST_WORKER") or "RESEARCH_DB_PATH" not in os.environ or os.environ.get("_PALTRA_TEST_RESEARCH_DB"):
    os.environ["RESEARCH_DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="paltra-research-"), "research.db")
    os.environ["_PALTRA_TEST_RESEARCH_DB"] = "1"

# The ORB desk's DB (app.models.database, read when the desk app starts in a TestClient) the same way: one file per
# xdist worker. They all shared ./trading.db, and two workers starting the desk app at once both ran create_all, so
# one failed with "table broker_credentials already exists" (test_close_orders.py::test_routes, CI run 1595).
if os.environ.get("PYTEST_XDIST_WORKER") or "DATABASE_URL" not in os.environ or os.environ.get("_PALTRA_TEST_DESK_DB"):
    _desk_db = os.path.join(tempfile.mkdtemp(prefix="paltra-desk-"), "trading.db")
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_desk_db}"
    os.environ["_PALTRA_TEST_DESK_DB"] = "1"

import pytest


@pytest.fixture(autouse=True)
def _own_candle_cache(tmp_path, monkeypatch):
    """Each test its own 1-minute day cache (strategy_lab.load_tape, read by replays too), so one test's fake
    candles are never read back by another."""
    monkeypatch.setenv("STRATEGY_LAB_DIR", str(tmp_path / "candle-cache"))


@pytest.fixture(autouse=True)
def _no_alert_delivery(monkeypatch):
    """Record alerts in memory instead of reading the desk DB and sending them.

    Fills and desk orders schedule `alert_notifier.send` as a fire-and-forget
    task. The real send opens the desk's aiosqlite engine to find the alert
    channel. On a test's event loop, that connection outlived the loop, and its
    worker thread later raised "Event loop is closed". The recorder keeps the
    scheduling code under test with no DB connection and no network.
    """
    from app.services.alert_notifier import DeliveryResult, alert_notifier

    sent: list[str] = []

    async def record(message: str) -> DeliveryResult:
        sent.append(message)
        return DeliveryResult(False, None, skipped_reason="tests do not send alerts")

    monkeypatch.setattr(alert_notifier, "send", record)

    async def record_critical(message: str, call: bool = False) -> DeliveryResult:
        return await record(message)

    monkeypatch.setattr(alert_notifier, "send_critical", record_critical)
    monkeypatch.setattr(alert_notifier, "send_quiet", record)
    monkeypatch.setattr(alert_notifier, "send_news", record)
    monkeypatch.setattr(alert_notifier, "send_signal", record)
    monkeypatch.setattr(alert_notifier, "send_fast", record)

    async def record_kind(channel_type: str, message: str):
        return await record(message)

    monkeypatch.setattr(alert_notifier, "send_to", record_kind)
    return sent
