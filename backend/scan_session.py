"""The backtest server's own Groww login, for the Scalp scans only (scan_session.py).

On the backtest server the replays use its own login first and borrow the desk's Groww session only
without one (backtest_server.remote_token); a scan never borrows it, since its downloads would count
against the same Groww rate limit as the live bots. The scans use this server's own login, the one saved on its own Settings → Broker keys
(the encrypted access token in its own trading.db, `groww_client._read_desk_token`). It never logs
in by itself, so it cannot end any other server's session.

Candles only: the scans call `get_historical_candle_data` through `candle_history.fetch_frame` or
`scan_worker.run`; there is no order path here. The token is never logged or sent over HTTP.
"""
from __future__ import annotations

NO_LOGIN = "Scans on the backtest server use its own Groww login. Log in to Groww on this server's Settings → Broker keys first."


class OwnSession:
    """The attributes the scans read from a broker: token, adopt_saved_session, _recover_from_auth_failure, _require_sdk.

    `broker` is the saved login row it reads: "groww" (this server's main login) or "groww_scan" (the scans' own key,
    Settings → Broker keys → "Groww (Scalp scans only)")."""

    no_login_text = NO_LOGIN

    def __init__(self, broker: str = "groww") -> None:
        self.broker = broker
        self.token = ""
        self._sdk = None
        self._rejected: set[str] = set()

    def adopt_saved_session(self, *, force: bool = False) -> None:
        from groww_client import _read_desk_token

        saved = _read_desk_token(self.broker).strip()
        if saved and saved not in self._rejected and saved != self.token:
            self.token = saved
            self._sdk = None

    def _recover_from_auth_failure(self) -> bool:
        if self.token:
            self._rejected.add(self.token)
        self.token = ""
        self._sdk = None
        self.adopt_saved_session(force=True)
        return bool(self.token)

    def _require_sdk(self):
        self.adopt_saved_session()
        if self._sdk is not None:
            return self._sdk
        if not self.token:
            raise RuntimeError(NO_LOGIN)
        from growwapi import GrowwAPI

        # Same as GrowwClient._require_sdk: the SDK's changelog call has no HTTP timeout.
        GrowwAPI._get_changelog = lambda _self: {}
        self._sdk = GrowwAPI(self.token)
        return self._sdk


_own = OwnSession()
_scan_key = OwnSession("groww_scan")


def own_session() -> OwnSession:
    return _own


def scan_key_session() -> OwnSession | None:
    """The Scalp scans' own Groww login (broker row "groww_scan"), or None when none is saved or it has expired, so the
    scans fall back to the server's main login."""
    _scan_key.adopt_saved_session()
    return _scan_key if _scan_key.token else None


def note_fresh_scan_token() -> None:
    """The scans' login just saved a new token: use it now."""
    _scan_key._rejected.clear()
    _scan_key.token = ""
    _scan_key._sdk = None
    try:
        import groww_client

        groww_client._desk_token_cache = None
    except Exception:  # noqa: BLE001
        pass
