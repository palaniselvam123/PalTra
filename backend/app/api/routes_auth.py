from __future__ import annotations

import datetime as dt
from typing import Literal

import pyotp
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.brokers.groww_client import GrowwClient, token_expiry
from app.core.encryption import get_vault
from app.models.database import BrokerCredential, async_session, get_session

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Single-broker session held in memory for now; a multi-broker registry can
# replace this dict once more than one adapter is wired up live.
_active_clients: dict[str, GrowwClient] = {}


async def restore_broker_sessions() -> list[str]:
    """Rebuilds broker sessions from stored, still-valid access tokens.

    Called once at startup. Without it a backend restart silently dropped the
    live feed and made the saved credentials look lost, even though the token
    was on disk and good until end of day.
    """
    async with async_session() as session:
        rows = (await session.execute(select(BrokerCredential))).scalars().all()

    vault = get_vault()
    now = dt.datetime.now()
    restored: list[str] = []

    for row in rows:
        if row.broker not in LOGIN_BROKERS or not row.access_token_encrypted:
            continue
        if not row.token_expires_at or row.token_expires_at <= now:
            continue  # expired overnight — the morning login has to run again
        client = GrowwClient()
        try:
            await client.restore_session(vault.decrypt(row.access_token_encrypted), row.token_expires_at)
        except Exception:  # noqa: BLE001
            continue  # a broken token must not stop the app from starting
        _active_clients[row.broker] = client
        restored.append(row.broker)

    return restored


class SaveCredentialsRequest(BaseModel):
    broker: str
    api_key: str
    api_secret: str
    totp_secret: str
    # Which kind of Groww key this is (the form's choice); left out = the old three boxes, nothing checked.
    key_type: Literal["totp", "approval"] | None = None


class CredentialStatus(BaseModel):
    broker: str
    configured: bool
    token_valid: bool
    token_expires_at: dt.datetime | None = None
    key_type: str | None = None  # totp | approval: how the app logs in with what is saved


def saved_key_type(row: BrokerCredential) -> str | None:
    """`login` uses the TOTP secret whenever one is saved, and the API secret only without one."""
    vault = get_vault()
    try:
        if vault.decrypt(row.totp_secret_encrypted):
            return "totp"
        return "approval" if vault.decrypt(row.api_secret_encrypted) else None
    except Exception:  # noqa: BLE001 - an unreadable row only leaves the hint out
        return None


def check_totp_secret(text: str) -> None:
    """Refuse what cannot be a TOTP secret (a 6-digit code, a link, the token) before it replaces a working one."""
    try:
        pyotp.TOTP(text).now()
        ok = len(text) >= 10
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        raise HTTPException(
            400,
            "That is not a TOTP secret. It is the longer code of capital letters and digits 2 to 7 that Groww shows next "
            "to the TOTP token, not the 6-digit code that changes. Nothing was saved.",
        )


@router.post("/credentials")
async def save_credentials(body: SaveCredentialsRequest, session: AsyncSession = Depends(get_session)):
    vault = get_vault()
    existing = await session.scalar(select(BrokerCredential).where(BrokerCredential.broker == body.broker))
    if body.key_type == "totp":
        body.totp_secret = "".join(body.totp_secret.split())
        if body.totp_secret:
            check_totp_secret(body.totp_secret)
        elif not existing or saved_key_type(existing) != "totp":
            raise HTTPException(400, "A TOTP key needs its TOTP secret too. Nothing was saved.")
    elif body.key_type == "approval":
        # The login takes the TOTP way whenever a TOTP secret is saved, so an approval key must come with its own secret
        # and the old TOTP secret has to go.
        body.totp_secret = ""
        if not body.api_secret.strip() and (not existing or saved_key_type(existing) != "approval"):
            raise HTTPException(400, "An approval key needs its API secret too. Nothing was saved.")
    if body.key_type and not existing and not body.api_key.strip():
        raise HTTPException(400, "Fill in the first box too (the TOTP token or the API key). Nothing was saved.")
    if existing:
        # A box left empty keeps the saved value: the form never shows saved keys, so saving only a new TOTP secret
        # used to wipe the API key (owner's case: "Authentication failed" right after Save).
        if body.api_key.strip():
            existing.api_key_encrypted = vault.encrypt(body.api_key.strip())
        if body.api_secret.strip():
            existing.api_secret_encrypted = vault.encrypt(body.api_secret.strip())
        if body.totp_secret.strip():
            existing.totp_secret_encrypted = vault.encrypt(body.totp_secret.strip())
        elif body.key_type == "approval":
            existing.totp_secret_encrypted = vault.encrypt("")
    else:
        session.add(
            BrokerCredential(
                broker=body.broker,
                api_key_encrypted=vault.encrypt(body.api_key),
                api_secret_encrypted=vault.encrypt(body.api_secret),
                totp_secret_encrypted=vault.encrypt(body.totp_secret),
            )
        )
    await session.commit()
    if body.broker == SCAN_BROKER:
        try:
            from app.services.auto_login import auto_login

            auto_login._scan_keys = True
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True}


@router.get("/credentials/{broker}", response_model=CredentialStatus)
async def get_credential_status(broker: str, session: AsyncSession = Depends(get_session)):
    row = await session.scalar(select(BrokerCredential).where(BrokerCredential.broker == broker))
    if not row:
        return CredentialStatus(broker=broker, configured=False, token_valid=False)
    client = _active_clients.get(broker)
    token_valid = await client.is_token_valid() if client else False
    return CredentialStatus(broker=broker, configured=True, token_valid=token_valid, token_expires_at=row.token_expires_at, key_type=saved_key_type(row))


#: The Groww login rows: the main one (prices, balance, LIVE orders) and the Scalp scans' own key (candles and quotes
#: for the scans only; never orders, never the price feed).
SCAN_BROKER = "groww_scan"
LOGIN_BROKERS = ("groww", SCAN_BROKER)


class LoginFailed(Exception):
    """The Groww login could not be done (no keys saved, or Groww refused). `status` is the HTTP code to answer."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def login_hint(message: str, uses_totp: bool) -> str:
    """Groww's own words, with what they most likely mean in front."""
    low = message.lower()
    if "rate limit" in low:
        return f"Groww is refusing logins for now because there were too many tries. Wait 30 minutes, then try once. ({message})"
    if "400" in message or "authentic" in low or "authoris" in low or "authoriz" in low:
        if uses_totp:
            return (
                "Groww did not accept this key. Most likely the TOTP token and the TOTP secret are not from the same TOTP key: "
                f"save both again from one key, then try once. ({message})"
            )
        return (
            "Groww did not accept this key. An approval key must be approved on Groww's API page every day before the app can "
            f"log in; also check that the API key and the API secret belong together. ({message})"
        )
    return message


async def perform_login(session: AsyncSession, broker: str = "groww") -> dt.datetime:
    """The morning login: decrypt the stored keys, make a TOTP code, exchange them for the day's access token, save it
    encrypted and hand it to every price feed. Used by the Login button and the automatic morning login
    (app/services/auto_login.py). Read-only towards Groww's order book: it never places an order."""
    if broker not in LOGIN_BROKERS:
        raise LoginFailed(400, f"No live adapter implemented for '{broker}' yet — use Paper mode.")
    row = await session.scalar(select(BrokerCredential).where(BrokerCredential.broker == broker))
    if not row:
        raise LoginFailed(404, "No credentials saved for this broker. Save them in Settings first.")

    vault = get_vault()
    client = GrowwClient()
    uses_totp = True
    try:
        totp_secret = vault.decrypt(row.totp_secret_encrypted)
        uses_totp = bool(totp_secret)
        token = await client.login(vault.decrypt(row.api_key_encrypted), vault.decrypt(row.api_secret_encrypted), totp_secret)
    except Exception as exc:  # noqa: BLE001
        raise LoginFailed(502, login_hint(str(exc), uses_totp)) from exc

    row.access_token_encrypted = vault.encrypt(token)
    row.token_expires_at = token_expiry()
    await session.commit()
    _active_clients[broker] = client
    if broker == SCAN_BROKER:
        # The scans' key: only the Scalp scans use it (never the price feed, the bots or orders).
        try:
            import scan_session

            scan_session.note_fresh_scan_token()
        except Exception:  # noqa: BLE001
            pass
        try:
            from app.services.auto_login import auto_login

            auto_login.note_scan_success("manual")
        except Exception:  # noqa: BLE001
            pass
        return row.token_expires_at
    # A LIVE feed already running still holds the old client and its dead
    # token. Hand it the new one so quotes recover without a source switch.
    from app.services.market_data import market_data

    market_data.adopt_client(client)
    try:
        from groww_client import note_fresh_desk_token

        note_fresh_desk_token()
    except Exception:
        pass
    try:
        from app.services.auto_login import auto_login

        auto_login.note_success("manual")
    except Exception:  # noqa: BLE001
        pass
    return row.token_expires_at


@router.post("/login/{broker}")
async def login(broker: str, session: AsyncSession = Depends(get_session)):
    """Runs the morning login workflow: decrypt stored creds, generate TOTP,
    exchange for a daily access token. Only Groww is wired to a real SDK
    today; other brokers 404 until their adapters are implemented.
    """
    try:
        expires = await perform_login(session, broker)
    except LoginFailed as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {"ok": True, "token_expires_at": expires}


class AutoLoginUpdate(BaseModel):
    on: bool | None = None
    at: str | None = None


@router.get("/auto-login")
async def auto_login_status():
    from app.services.auto_login import auto_login

    return auto_login.view()


@router.put("/auto-login")
async def auto_login_update(body: AutoLoginUpdate):
    from app.services.auto_login import auto_login

    try:
        auto_login.update(on=body.on, at=body.at)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return auto_login.view()


@router.post("/auto-login/now")
async def auto_login_now():
    from app.services.auto_login import auto_login

    await auto_login.run_once(source="button")
    return auto_login.view()


@router.post("/test-totp/{broker}")
async def test_totp(broker: str, session: AsyncSession = Depends(get_session)):
    """Cheap connection sanity check: just proves the stored TOTP secret is
    valid and can produce a current 6-digit code, without hitting the broker.
    """
    row = await session.scalar(select(BrokerCredential).where(BrokerCredential.broker == broker))
    if not row:
        raise HTTPException(404, "No credentials saved for this broker.")
    vault = get_vault()
    try:
        code = pyotp.TOTP(vault.decrypt(row.totp_secret_encrypted)).now()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Stored TOTP secret is invalid: {exc}") from exc
    return {"ok": True, "sample_code": code}
