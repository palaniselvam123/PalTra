"""Automatic Groww login every morning (owner's request: no hand login after Groww's 6 AM token reset).

Groww's access token ends every day at 06:00 IST. With keys saved (Settings → Account → Broker keys: API key, secret,
TOTP secret) and `on` (default on), `AutoLogin.run` checks every `CHECK_SEC` (60 s) and, once the IST clock is past
`at` (06:05) and no login has worked since that time today, runs the same login as the Login button
(`routes_auth.perform_login`: a fresh TOTP code, the day's token saved encrypted and handed to every price feed). Also
at start-up when today's login has not been done yet. A failure is tried again every `RETRY_SEC` (5 min); after
`ALERT_AFTER` (3) failures in a row one critical alert goes out (Telegram, no call), once a day. A Login button press
counts as the day's login (`note_success`). Every day, weekends too (replays and scans read prices then).

The Scalp scans' own key (broker row "groww_scan", Settings → Broker keys → "Groww (Scalp scans only)"), when saved,
is logged in on the same run as the main one (`run_once`); its result is kept apart (`scan_*`), and a pass is due while
either login is not done today. A refused scans' key waits on its own clock (`scan_wait_until`: 5 minutes, doubled each
time up to an hour, at least `SCAN_RATE_WAIT_SEC` 30 minutes after a "rate limit" answer): it used to be tried every
minute once the main key was in, which kept Groww's rate limit on it all day.

An extra login pressed while today's login is already done and refused by Groww changes nothing (the day's token stays):
it is noted, but not counted as a failed morning login and never alerted.

Settings and the last results live in `groww_auto_login.json` next to the desk's SQLite file (`AUTO_LOGIN_FILE`).
`AUTO_LOGIN=off` stops the loop. It never places, changes or cancels an order and never logs a secret: only the
time and Groww's error text are kept.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
DEFAULT_AT = "06:05"
EARLIEST = dt.time(6, 1)  # before Groww's reset a new token would die at 06:00
CHECK_SEC = 60
RETRY_SEC = 300
SCAN_RETRY_MAX_SEC = 3600
SCAN_RATE_WAIT_SEC = 1800
ALERT_AFTER = 3


def path() -> Path:
    explicit = os.environ.get("AUTO_LOGIN_FILE", "").strip()
    if explicit:
        return Path(explicit)
    url = os.environ.get("DATABASE_URL", "")
    if "sqlite" in url and ":///" in url:
        return Path(url.split(":///", 1)[1]).with_name("groww_auto_login.json")
    return Path("groww_auto_login.json")


def parse_at(text: str) -> dt.time:
    try:
        hh, mm = str(text).strip().split(":")
        t = dt.time(int(hh), int(mm))
    except (ValueError, TypeError):
        raise ValueError("Time must be HH:MM, e.g. 06:05") from None
    if t < EARLIEST or t > dt.time(9, 0):
        raise ValueError("Pick a time between 06:01 and 09:00 IST (Groww's token resets at 06:00)")
    return t


def _now() -> dt.datetime:
    return dt.datetime.now(IST)


class AutoLogin:
    def __init__(self) -> None:
        self.on = True
        self.at = DEFAULT_AT
        self.last_ok: str | None = None  # ISO time in IST
        self.last_ok_source: str | None = None
        self.last_try: str | None = None
        self.last_error: str | None = None
        self.fails = 0
        self.alerted_day: str | None = None
        self.scan_last_ok: str | None = None
        self.scan_last_error: str | None = None
        self.scan_last_try: str | None = None
        self.scan_fails = 0
        self._scan_keys: bool | None = None  # cached: are the scans' keys saved
        self._task: asyncio.Task | None = None
        self._busy = False
        self.load()

    # -- settings ---------------------------------------------------------------------------------------------
    def load(self) -> None:
        try:
            raw = json.loads(path().read_text())
        except (OSError, ValueError):
            return
        self.on = bool(raw.get("on", True))
        try:
            self.at = parse_at(raw.get("at", DEFAULT_AT)).strftime("%H:%M")
        except ValueError:
            self.at = DEFAULT_AT
        for key in ("last_ok", "last_ok_source", "last_try", "last_error", "alerted_day", "scan_last_ok", "scan_last_error", "scan_last_try"):
            v = raw.get(key)
            setattr(self, key, v if isinstance(v, str) else None)
        for key in ("fails", "scan_fails"):
            try:
                setattr(self, key, max(0, int(raw.get(key, 0))))
            except (TypeError, ValueError):
                setattr(self, key, 0)

    def save(self) -> None:
        data = {k: getattr(self, k) for k in ("on", "at", "last_ok", "last_ok_source", "last_try", "last_error", "fails", "alerted_day",
                                              "scan_last_ok", "scan_last_error", "scan_last_try", "scan_fails")}
        try:
            p = path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data))
        except OSError as exc:
            log.warning("auto login: could not save settings: %s", exc)

    def update(self, on: bool | None = None, at: str | None = None) -> None:
        if at is not None:
            self.at = parse_at(at).strftime("%H:%M")
        if on is not None:
            self.on = bool(on)
        self.save()

    # -- the rule ---------------------------------------------------------------------------------------------
    def due_at(self, now: dt.datetime) -> dt.datetime:
        """Today's login time."""
        t = parse_at(self.at)
        return now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)

    def done_today(self, now: dt.datetime) -> bool:
        """A login worked since 06:00 today (a token from before the reset is already dead)."""
        return self._since_reset(self.last_ok, now)

    def scan_done_today(self, now: dt.datetime) -> bool:
        return self._since_reset(self.scan_last_ok, now)

    @staticmethod
    def _since_reset(stamp: str | None, now: dt.datetime) -> bool:
        if not stamp:
            return False
        try:
            ok = dt.datetime.fromisoformat(stamp)
        except ValueError:
            return False
        if ok.tzinfo is None:
            ok = ok.replace(tzinfo=IST)
        reset = now.replace(hour=6, minute=0, second=0, microsecond=0)
        return ok >= reset

    def scan_wait_until(self, now: dt.datetime) -> dt.datetime | None:
        """When a refused scans' key may be tried again (None = now): each failure since 06:00 today doubles the wait."""
        if not self.scan_last_error or not self._since_reset(self.scan_last_try, now):
            return None
        wait = min(SCAN_RETRY_MAX_SEC, RETRY_SEC * 2 ** min(max(self.scan_fails, 1) - 1, 10))
        if "rate limit" in self.scan_last_error.lower():
            wait = max(wait, SCAN_RATE_WAIT_SEC)
        tried = dt.datetime.fromisoformat(self.scan_last_try)
        until = (tried if tried.tzinfo else tried.replace(tzinfo=IST)) + dt.timedelta(seconds=wait)
        return until if until > now else None

    def should_try(self, now: dt.datetime) -> bool:
        if not self.on or now < self.due_at(now):
            return False
        if self.done_today(now):
            return bool(self._scan_keys) and not self.scan_done_today(now) and self.scan_wait_until(now) is None
        if self.last_try and self.last_error:
            try:
                tried = dt.datetime.fromisoformat(self.last_try)
                if tried.tzinfo is None:
                    tried = tried.replace(tzinfo=IST)
                if (now - tried).total_seconds() < RETRY_SEC and tried >= now.replace(hour=6, minute=0, second=0, microsecond=0):
                    return False
            except ValueError:
                pass
        return True

    def next_at(self, now: dt.datetime) -> dt.datetime | None:
        if not self.on:
            return None
        due = self.due_at(now)
        if self.done_today(now):
            return due + dt.timedelta(days=1)
        return max(due, now)

    def note_scan_success(self, source: str, now: dt.datetime | None = None) -> None:
        now = now or _now()
        self.scan_last_ok = now.isoformat(timespec="seconds")
        self.scan_last_error = None
        self.scan_fails = 0
        self._scan_keys = True
        self.save()

    def note_success(self, source: str, now: dt.datetime | None = None) -> None:
        now = now or _now()
        self.last_ok = now.isoformat(timespec="seconds")
        self.last_ok_source = source
        self.last_error = None
        self.fails = 0
        self.save()

    # -- running ----------------------------------------------------------------------------------------------
    async def _has_keys(self, broker: str = "groww") -> bool:
        from sqlalchemy import select

        from app.models.database import BrokerCredential, async_session

        async with async_session() as session:
            row = await session.scalar(select(BrokerCredential).where(BrokerCredential.broker == broker))
            return bool(row and row.api_key_encrypted and row.totp_secret_encrypted)

    async def _scan_login(self, now: dt.datetime) -> None:
        """The scans' own key, when saved and not logged in since 06:00 today. Its failure never alerts: the scans fall
        back to the main login."""
        self._scan_keys = await self._has_keys("groww_scan")
        if not self._scan_keys or self.scan_done_today(now) or self.scan_wait_until(now):
            return
        if not self._since_reset(self.scan_last_try, now):
            self.scan_fails = 0  # a new day starts the waits again
        self.scan_last_try = now.isoformat(timespec="seconds")
        try:
            from app.api.routes_auth import perform_login
            from app.models.database import async_session

            async with async_session() as session:
                await perform_login(session, "groww_scan")
            self.note_scan_success("auto", now)
        except Exception as exc:  # noqa: BLE001
            self.scan_last_error = str(exc)[:300] or type(exc).__name__
            self.scan_fails += 1
            self.save()
            log.warning("auto login: the scans' Groww login failed: %s", self.scan_last_error)

    async def run_once(self, source: str = "auto") -> bool:
        """One login attempt now. True when Groww gave a token."""
        if self._busy:
            return False
        self._busy = True
        now = _now()
        done = self.done_today(now)
        try:
            await self._scan_login(now)
            if done and source == "auto":
                return True  # only the scans' key was due
            self.last_try = now.isoformat(timespec="seconds")
            if not await self._has_keys():
                self.last_error = "No Groww keys saved (Settings → Account → Broker keys)."
                self.save()
                return False
            from app.api.routes_auth import perform_login
            from app.models.database import async_session

            async with async_session() as session:
                await perform_login(session, "groww")
            self.note_success(source, now)  # perform_login noted "manual"; the source here is the right one
            log.info("auto login: Groww login worked (%s)", source)
            return True
        except Exception as exc:  # noqa: BLE001
            self.fails = 0 if done else self.fails + 1
            self.last_error = str(exc)[:300] or type(exc).__name__
            self.save()
            log.warning("auto login: Groww login failed (%s): %s", self.fails, self.last_error)
            if not done:
                await self._maybe_alert(now)
            return False
        finally:
            self._busy = False

    async def _maybe_alert(self, now: dt.datetime) -> None:
        day = now.date().isoformat()
        if self.fails < ALERT_AFTER or self.alerted_day == day:
            return
        self.alerted_day = day
        self.save()
        try:
            from app.services.alert_notifier import alert_notifier

            await alert_notifier.send_critical(
                f"Groww morning login failed {self.fails} times since {self.at} IST: {self.last_error} "
                "Prices and LIVE orders need it. Press Login under Settings → Account → Broker keys, or check the keys."
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("auto login: alert not sent: %s", exc)

    async def run(self) -> None:
        while True:
            try:
                if self._scan_keys is None:
                    self._scan_keys = await self._has_keys("groww_scan")
                if self.should_try(_now()) and (await self._has_keys() or self._scan_keys):
                    await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must keep going
                log.warning("auto login loop: %s", exc)
            await asyncio.sleep(CHECK_SEC)

    def start(self) -> None:
        if os.environ.get("AUTO_LOGIN", "").strip().lower() == "off":
            return
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run())

    def view(self) -> dict:
        now = _now()
        nxt = self.next_at(now)
        scan_next = None if self.scan_done_today(now) else self.scan_wait_until(now)
        return {
            "on": self.on,
            "at": self.at,
            "done_today": self.done_today(now),
            "last_ok": self.last_ok,
            "last_ok_source": self.last_ok_source,
            "last_try": self.last_try,
            "last_error": self.last_error,
            "fails": self.fails,
            "next_at": nxt.isoformat(timespec="minutes") if nxt else None,
            "running": bool(self._task and not self._task.done()),
            "scan_keys": bool(self._scan_keys),
            "scan_done_today": self.scan_done_today(now),
            "scan_last_ok": self.scan_last_ok,
            "scan_last_error": self.scan_last_error,
            "scan_next_at": scan_next.isoformat(timespec="minutes") if scan_next else None,
        }


auto_login = AutoLogin()
