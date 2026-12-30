"""Automatic morning Groww login (app/services/auto_login.py). Groww is never called: perform_login is a stub."""
from __future__ import annotations

import datetime as dt

import pytest

from app.services import auto_login as al

IST = al.IST


def _at(h, m, day=0):
    return dt.datetime(2026, 11, 30, h, m, tzinfo=IST) + dt.timedelta(days=day)


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_LOGIN_FILE", str(tmp_path / "auto.json"))
    return al.AutoLogin()


def test_due_after_the_time_once_a_day(svc):
    assert svc.on and svc.at == "06:05"
    assert not svc.should_try(_at(6, 4))
    assert svc.should_try(_at(6, 5))
    svc.note_success("auto", _at(6, 5))
    assert svc.done_today(_at(9, 0)) and not svc.should_try(_at(9, 0))
    # The next morning it is due again; a login from before 06:00 does not count (Groww resets the token then).
    assert svc.should_try(_at(6, 10, day=1))
    svc.note_success("manual", _at(5, 30, day=1))
    assert not svc.done_today(_at(7, 0, day=1))
    assert svc.next_at(_at(7, 0, day=1)) == _at(7, 0, day=1)


def test_failure_waits_before_trying_again_and_settings_are_checked(svc):
    svc.last_try, svc.last_error = _at(6, 5).isoformat(), "Groww said no"
    assert not svc.should_try(_at(6, 7)) and svc.should_try(_at(6, 11))
    with pytest.raises(ValueError):
        svc.update(at="05:30")
    with pytest.raises(ValueError):
        svc.update(at="noon")
    svc.update(on=False, at="06:30")
    again = al.AutoLogin()  # read back from the file
    assert (again.on, again.at) == (False, "06:30") and not again.should_try(_at(7, 0)) and again.next_at(_at(7, 0)) is None


@pytest.mark.asyncio
async def test_run_once_logs_in_and_alerts_once_after_repeated_failures(svc, monkeypatch):
    import app.api.routes_auth as ra
    from app.services import alert_notifier as an

    async def keys(self, broker="groww"):
        return broker == "groww"

    monkeypatch.setattr(al.AutoLogin, "_has_keys", keys)
    outcomes = ["fail", "fail", "fail", "fail", "ok"]

    async def fake_login(session, broker="groww"):
        if outcomes.pop(0) == "fail":
            raise ra.LoginFailed(502, "Invalid TOTP")
        return dt.datetime(2026, 11, 30, 23, 59)

    sent = []

    async def fake_critical(message, call=False, call_any_time=False):
        sent.append((message, call))

    monkeypatch.setattr(ra, "perform_login", fake_login)
    monkeypatch.setattr(an.alert_notifier, "send_critical", fake_critical)
    for _ in range(4):
        assert await svc.run_once() is False
    assert svc.fails == 4 and svc.last_error == "Invalid TOTP"
    assert len(sent) == 1 and "Invalid TOTP" in sent[0][0] and sent[0][1] is False  # one alert a day, no call
    assert await svc.run_once() is True
    assert svc.fails == 0 and svc.last_error is None and svc.last_ok_source == "auto"


@pytest.mark.asyncio
async def test_no_keys_means_no_login(svc, monkeypatch):
    async def none(self, broker="groww"):
        return False

    monkeypatch.setattr(al.AutoLogin, "_has_keys", none)
    assert await svc.run_once() is False and "No Groww keys" in svc.last_error


def test_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTO_LOGIN_FILE", str(tmp_path / "r.json"))
    monkeypatch.setattr(al, "auto_login", al.AutoLogin())
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        got = client.get("/api/auth/auto-login").json()
        assert got["on"] is True and got["at"] == "06:05"
        assert client.put("/api/auth/auto-login", json={"at": "06:20"}).json()["at"] == "06:20"
        assert client.put("/api/auth/auto-login", json={"at": "04:00"}).status_code == 400


@pytest.mark.asyncio
async def test_the_scans_key_logs_in_too_and_its_failure_never_alerts(svc, monkeypatch):
    import app.api.routes_auth as ra
    from app.services import alert_notifier as an

    async def keys(self, broker="groww"):
        return True

    calls = []

    async def fake_login(session, broker="groww"):
        calls.append(broker)
        if broker == "groww_scan":
            raise ra.LoginFailed(502, "scan key refused")
        return None

    sent = []

    async def fake_critical(message, call=False, call_any_time=False):
        sent.append(message)

    monkeypatch.setattr(al.AutoLogin, "_has_keys", keys)
    monkeypatch.setattr(ra, "perform_login", fake_login)
    monkeypatch.setattr(an.alert_notifier, "send_critical", fake_critical)
    monkeypatch.setattr(al, "_now", lambda: _at(7, 0))  # after Groww's 06:00 reset, whatever the real clock says
    for _ in range(4):
        assert await svc.run_once() is True
        svc.last_ok = None  # the main login due again each time, so the scans' key is tried again too
        svc.scan_last_try = None  # its own wait is over
    assert calls.count("groww_scan") == 4 and svc.scan_last_error == "scan key refused" and sent == []
    # With the main login done but the scans' key not, a pass is still due (and only the scans' key is tried).
    svc.note_success("auto")
    assert svc.should_try(_at(7, 0)) is True
    calls.clear()

    async def ok_login(session, broker="groww"):
        calls.append(broker)

    monkeypatch.setattr(ra, "perform_login", ok_login)
    assert await svc.run_once() is True and calls == ["groww_scan"]
    assert svc.view()["scan_done_today"] is True


@pytest.mark.asyncio
async def test_a_refused_scans_key_is_not_tried_every_minute(svc, monkeypatch):
    import app.api.routes_auth as ra

    async def keys(self, broker="groww"):
        return True

    clock, tries = [_at(6, 5)], []

    async def fake_login(session, broker="groww"):
        tries.append((broker, clock[0]))
        if broker == "groww_scan":
            raise ra.LoginFailed(502, answer)

    monkeypatch.setattr(al.AutoLogin, "_has_keys", keys)
    monkeypatch.setattr(ra, "perform_login", fake_login)
    monkeypatch.setattr(al, "_now", lambda: clock[0])
    svc._scan_keys = True
    answer = "Bad Request"

    async def minutes(n):
        for _ in range(n):
            if svc.should_try(clock[0]):
                await svc.run_once()
            clock[0] += dt.timedelta(minutes=1)

    await minutes(180)
    assert [b for b, _ in tries].count("groww") == 1
    waits = [int((t - _at(6, 5)).total_seconds() // 60) for b, t in tries if b == "groww_scan"]
    assert waits == [0, 5, 15, 35, 75, 135]  # 5, 10, 20, 40, then an hour apart
    # A rate limit waits half an hour at least, also when Log in now is pressed; the wait shows on the page.
    svc.scan_last_try, svc.scan_last_error, svc.scan_fails = None, None, 0
    answer = "The rate limit for the Groww API has been exceeded."
    tries.clear()
    await svc.run_once(source="button")
    clock[0] += dt.timedelta(minutes=2)
    await svc.run_once(source="button")
    assert [b for b, _ in tries] == ["groww_scan", "groww", "groww"]
    assert svc.view()["scan_next_at"] == (clock[0] + dt.timedelta(minutes=28)).isoformat(timespec="minutes")
    # The next morning starts again at once.
    assert svc.scan_wait_until(_at(6, 5, day=1)) is None
    assert al.AutoLogin().scan_fails == 1  # kept over a restart


@pytest.mark.asyncio
async def test_an_extra_login_refused_after_todays_worked_is_no_failure(svc, monkeypatch):
    import app.api.routes_auth as ra
    from app.services import alert_notifier as an

    async def keys(self, broker="groww"):
        return broker == "groww"

    async def refused(session, broker="groww"):
        raise ra.LoginFailed(502, "Groww API Error 400: Bad Request")

    sent = []

    async def fake_critical(message, call=False, call_any_time=False):
        sent.append(message)

    monkeypatch.setattr(al.AutoLogin, "_has_keys", keys)
    monkeypatch.setattr(ra, "perform_login", refused)
    monkeypatch.setattr(an.alert_notifier, "send_critical", fake_critical)
    monkeypatch.setattr(al, "_now", lambda: _at(11, 44))
    svc.note_success("button", _at(11, 42))
    for _ in range(4):
        assert await svc.run_once(source="button") is False
    view = svc.view()
    assert view["done_today"] and view["fails"] == 0 and "400" in view["last_error"] and sent == []
    assert view["last_ok"].startswith("2026-11-30T11:42")
