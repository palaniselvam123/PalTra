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


SECRET, SECRET2 = "JBSWY3DPEHPK3PXP", "KRSXG5CTMVRXEZLU"


class _RealShape(_Vault):
    def decrypt(self, text):
        return text.removeprefix("enc:")


def _row(key="KEY1", secret="", totp=""):
    return SimpleNamespace(api_key_encrypted=f"enc:{key}", api_secret_encrypted=f"enc:{secret}", totp_secret_encrypted=f"enc:{totp}")


@pytest.mark.asyncio
async def test_the_two_kinds_of_groww_key_are_never_mixed(monkeypatch):
    from fastapi import HTTPException

    from app.api import routes_auth as ra

    monkeypatch.setattr(ra, "get_vault", lambda: _RealShape())

    async def save(row, **body):
        full = {"broker": "groww", "api_key": "", "api_secret": "", "totp_secret": "", **body}
        session = _Session(row)
        await ra.save_credentials(ra.SaveCredentialsRequest(**full), session)
        return session

    async def refused(row, words, **body):
        with pytest.raises(HTTPException) as err:
            await save(row, **body)
        assert err.value.status_code == 400 and words in err.value.detail

    # A new TOTP key replaces both; spaces inside the pasted secret are dropped.
    row = _row(totp=SECRET)
    assert ra.saved_key_type(row) == "totp"
    await save(row, key_type="totp", api_key="KEY2", totp_secret="KRSX G5CT MVRX EZLU")
    assert (row.api_key_encrypted, row.totp_secret_encrypted) == ("enc:KEY2", f"enc:{SECRET2}")
    # The 6-digit code, or anything else that is no TOTP secret, never replaces a working one.
    for wrong in ("382295", "234567", "not-a-secret!"):
        await refused(row, "not a TOTP secret", key_type="totp", api_key="KEY3", totp_secret=wrong)
    assert (row.api_key_encrypted, row.totp_secret_encrypted) == ("enc:KEY2", f"enc:{SECRET2}")
    # An approval key drops the old TOTP secret: with one saved the login would still go the TOTP way.
    await refused(row, "needs its API secret", key_type="approval", api_key="KEY4")
    await save(row, key_type="approval", api_key="KEY4", api_secret="SEC4")
    assert (row.api_key_encrypted, row.api_secret_encrypted, row.totp_secret_encrypted) == ("enc:KEY4", "enc:SEC4", "enc:")
    assert ra.saved_key_type(row) == "approval"
    await refused(row, "needs its TOTP secret", key_type="totp", api_key="KEY5")
    # Nothing saved yet: half a pair is refused.
    await refused(None, "first box", key_type="totp", totp_secret=SECRET)
    assert len((await save(None, key_type="totp", api_key="K", totp_secret=SECRET)).added) == 1


def test_a_refused_login_says_what_it_most_likely_means():
    from app.api.routes_auth import login_hint

    bad = "Groww access-token request failed: Groww API Error 400: Bad Request"
    assert "same TOTP key" in login_hint(bad, True) and bad in login_hint(bad, True)
    assert "approved" in login_hint(bad, False)
    limit = login_hint("The rate limit for the Groww API has been exceeded.", True)
    assert "Wait 30 minutes" in limit and "rate limit" in limit.lower()  # auto_login reads the words "rate limit"
    assert login_hint("getaddrinfo failed", True) == "getaddrinfo failed"
