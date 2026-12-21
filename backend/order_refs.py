"""Our own reference id on every real Groww order, and how to read Groww's answer to a place.

Shared by the SMA terminal's order client (`groww_client.py`) and the ORB manual desk's (`app/brokers/groww_client.py`).

growwapi 1.5.0 takes `place_order(order_reference_id=...)` and finds the order again with
`get_order_status_by_reference(segment, order_reference_id)` (checked in the installed SDK). A place whose answer is
lost or unclear is "unknown": the order may be working on Groww. Only an answer that clearly says "not placed" is a
refusal.
"""
from __future__ import annotations

import uuid

#: Groww's own error codes (the `code` of a FAILURE reply, which the SDK raises as GrowwAPIException) that clearly say
#: the order was not placed: GA001 bad request, GA005 not authorised. Every other code is unknown: GA000 internal error,
#: GA003 unable to serve the request, GA006 cannot process the request, GA007 duplicate order reference id (an order
#: with this id already exists), GA004 and any code not listed here. The SDK's own typed errors for a request Groww
#: turned away before reading it (HTTP 400 / 401 / 403 / 429, raised with those codes) are refusals too.
REFUSAL_CODES = frozenset({"GA001", "GA005", "400", "401", "403", "429"})


def new_order_ref() -> str:
    """Our own reference id for one Groww order: 16 letters / digits (the SDK's own default is a random 8-digit
    number)."""
    return "PT" + uuid.uuid4().hex[:14].upper()


def error_code(exc: BaseException) -> str:
    return str(getattr(exc, "code", "") or "").strip().upper()


def answered_refusal(exc: BaseException) -> bool:
    """True only when Groww itself answered "not placed" (a refusal code). A timeout, a server error, an unlisted
    code or anything that is not Groww's own answer is not a refusal: the order may have gone in."""
    try:
        from growwapi.groww.exceptions import GrowwAPIException, GrowwAPITimeoutException
    except Exception:  # noqa: BLE001 - no SDK installed: nothing can be called a clear refusal
        return False
    if not isinstance(exc, GrowwAPIException) or isinstance(exc, GrowwAPITimeoutException):
        return False
    return error_code(exc) in REFUSAL_CODES


def refusal_body(raw) -> tuple[bool, str]:
    """A place reply that is a FAILURE body: (refused for sure, Groww's words). A FAILURE with a refusal code, or with
    no code at all, is a refusal; one with any other code is unknown."""
    err = raw.get("error") if isinstance(raw, dict) else None
    code, message = "", ""
    if isinstance(err, dict):
        code = str(err.get("code") or "").strip().upper()
        message = str(err.get("message") or err.get("code") or "")
    elif err:
        message = str(err)
    return (not code or code in REFUSAL_CODES), (message or code)


def not_found(exc: BaseException) -> bool:
    """Groww answered that no order has this reference id (a read that worked, with the answer "none")."""
    try:
        from growwapi.groww.exceptions import GrowwAPINotFoundException

        if isinstance(exc, GrowwAPINotFoundException):
            return True
    except Exception:  # noqa: BLE001
        pass
    if error_code(exc) in ("404", "GA004"):  # GA004: requested entity does not exist
        return True
    text = str(exc).lower()
    return type(exc).__name__.startswith("GrowwAPI") and any(
        word in text for word in ("not found", "no such order", "does not exist", "no order found")
    )
