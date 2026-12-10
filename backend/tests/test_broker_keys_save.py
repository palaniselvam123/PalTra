"""Broker keys: an empty box keeps the saved key; the token ends at the next 06:00 IST. Groww is never called."""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest
from zoneinfo import ZoneInfo

from app.brokers.groww_client import token_expiry

IST = ZoneInfo("Asia/Kolkata")


def _ist(local_naive: dt.datetime) -> dt.datetime:
    return local_naive.astimezone(IST)  # a naive time is read as this host's clock


def test_token_ends_at_the_next_six_am_ist():
    assert _ist(token_expiry(dt.datetime(2026, 11, 30, 23, 25, tzinfo=IST))) == dt.datetime(2026, 12, 1, 6, 0, tzinfo=IST)
    assert _ist(token_expiry(dt.datetime(2026, 12, 1, 6, 5, tzinfo=IST))) == dt.datetime(2026, 12, 2, 6, 0, tzinfo=IST)
    assert _ist(token_expiry(dt.datetime(2026, 12, 1, 5, 0, tzinfo=IST))) == dt.datetime(2026, 12, 1, 6, 0, tzinfo=IST)


class _Vault:
    def encrypt(self, text):
        return f"enc:{text}"


class _Session:
    def __init__(self, row):
        self.row = row
        self.added = []

    async def scalar(self, _query):
        return self.row

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_an_empty_box_keeps_the_saved_key(monkeypatch):
    from app.api import routes_auth as ra

    monkeypatch.setattr(ra, "get_vault", lambda: _Vault())
    row = SimpleNamespace(api_key_encrypted="enc:KEY1", api_secret_encrypted="enc:SEC1", totp_secret_encrypted="enc:OLD")
    body = ra.SaveCredentialsRequest(broker="groww", api_key="", api_secret=" ", totp_secret="NEWTOTP")
    assert await ra.save_credentials(body, _Session(row)) == {"ok": True}
    assert (row.api_key_encrypted, row.api_secret_encrypted, row.totp_secret_encrypted) == ("enc:KEY1", "enc:SEC1", "enc:NEWTOTP")
    body = ra.SaveCredentialsRequest(broker="groww", api_key="KEY2", api_secret="", totp_secret="")
    await ra.save_credentials(body, _Session(row))
    assert (row.api_key_encrypted, row.totp_secret_encrypted) == ("enc:KEY2", "enc:NEWTOTP")


def test_scans_use_their_own_key_when_saved(monkeypatch):
    import groww_client
    import scan_session

    tokens = {"groww": "MAIN", "groww_scan": ""}
    monkeypatch.setattr(groww_client, "_read_desk_token", lambda broker="groww": tokens[broker])
    scan_session.note_fresh_scan_token()
    assert scan_session.scan_key_session() is None  # none saved: the scans use the main login
    tokens["groww_scan"] = "SCANS"
    got = scan_session.scan_key_session()
    assert got is not None and got.token == "SCANS" and got.broker == "groww_scan"
    import main

    assert main._scan_broker() is got
    tokens["groww_scan"] = ""
    scan_session.note_fresh_scan_token()
    assert main._scan_broker() is not got
