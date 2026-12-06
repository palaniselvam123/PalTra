"""Fixed stocks plus auto-armed extra stocks (owner's request, 6 Dec 2026: the fixed stocks' P&L must match exactly).
The auto-arm never picks a fixed stock, and the checker lists what would make them differ. Nothing is armed or ordered."""
from __future__ import annotations

import datetime as dt

import pandas as pd

import auto_arm
import exact_arm
import scalp_alerts
import scalp_picks

BASE = {"sma_fast": 9, "sma_slow": 50, "use_vwap": True, "stop_type": "SUPERTREND"}


def _check(**over):
    kw = dict(fixed_bot=1, extra_bot=4, fixed=["SBIN", "TCS"], fixed_cfg=dict(BASE), extra_cfg=dict(BASE),
              fixed_trade_list=["SBIN", "TCS"], extra_mode="PAPER", wallet={"active": True, "locked": False},
              guard={}, alerts={"arm_exclude": ["SBIN", "TCS"], "arm_strong_bot": 4, "arm_strong_on": True}, fast=None)
    kw.update(over)
    return exact_arm.check(**kw)


def _bad(out) -> set[str]:
    return {i["key"] for i in out["items"] if not i["ok"]}


def test_a_clean_set_up_passes():
    out = _check()
    assert out["ok"] and out["ok_live"] and out["to_change"] == 0


def test_each_coupling_rule_is_named_with_what_to_change():
    assert _bad(_check(extra_bot=1, alerts={"arm_exclude": ["SBIN", "TCS"], "arm_strong_bot": 1})) == {"own_bot"}
    assert _bad(_check(extra_cfg={**BASE, "use_vwap": False})) == {"same_settings"}
    locked = _check(wallet={"active": True, "locked": True})
    assert _bad(locked) == {"wallet"} and not locked["ok"]
    assert "Unlock" in next(i["fix"] for i in locked["items"] if i["key"] == "wallet")
    assert _bad(_check(fixed_trade_list=["SBIN"])) == {"fixed_armed"}
    assert _bad(_check(alerts={"arm_exclude": ["SBIN"], "arm_strong_bot": 4})) == {"excluded"}
    assert _bad(_check(extra_mode="LIVE")) == {"extra_paper"}


def test_qty_is_not_a_coupling_setting():
    assert _check(extra_cfg={**BASE, "qty": 5})["ok"]


def test_a_handoff_into_the_extra_bot_is_flagged():
    cfg = {**BASE, "breakout_handoff": True}
    out = _check(extra_bot=3, fixed_cfg=cfg, extra_cfg=cfg, alerts={"arm_exclude": ["SBIN", "TCS"], "arm_strong_bot": 3})
    assert _bad(out) == {"handoff"}
    # A fixed stock's own settings count too.
    own = {**BASE, "stock_settings": {"TCS": {"stop_handoff": "BOT2"}}}
    assert exact_arm.handoff_targets(own, ["TCS"]) == {2: "a stop-loss exit sends a stock to Bot 2"}
    assert 5 in exact_arm.handoff_targets(BASE, [], {"on": True, "sources": [1, 2]}, bot=1)


def test_live_only_items_do_not_spoil_the_backtest_match():
    out = _check(guard={"all_bots_stop": 5000}, alerts={"arm_exclude": ["SBIN", "TCS"], "arm_strong_bot": 2})
    assert _bad(out) == {"all_bots_guard", "arm_bot"}
    assert out["ok"] and not out["ok_live"]


def test_the_fixed_backtest_run_is_checked_too():
    run = {"id": 1909, "settings": {"wallet_locked": True}, "strategy": {**BASE, "use_vwap": False},
           "symbols": ["SBIN", "TCS", "INFY"]}
    assert _bad(_check(run=run)) == {"run_settings", "run_wallet", "run_stocks"}


def test_alerts_keep_a_clean_fixed_list():
    s = scalp_alerts.clean({"arm_exclude": "sbin, tcs\nSBIN  m&m bad!name"})
    assert s.arm_exclude == ["SBIN", "TCS", "M&M"]
    assert scalp_alerts.clean({}).arm_exclude == []


def test_the_live_auto_arm_never_picks_a_fixed_stock(monkeypatch):
    rows = [{"symbol": "SBIN", "price": 800, "side": "UP"}, {"symbol": "INFY", "price": 1500, "side": "UP"}]
    monkeypatch.setattr(scalp_alerts, "strong_picks", lambda rows, s, now, alerting: list(rows))
    s = scalp_alerts.clean({"arm_strong_stack": False, "arm_exclude": ["SBIN"], "defaults_v": 4})
    got = auto_arm.candidates("strong", rows, s, dt.datetime(2026, 12, 4, 10, 0))
    assert [p["symbol"] for p in got] == ["INFY"]


def test_the_replay_never_picks_a_fixed_stock_and_keeps_the_list_on_resume():
    day = dt.date(2026, 12, 4)
    frames = {"SBIN": pd.DataFrame({"ts": []}), "INFY": pd.DataFrame({"ts": []})}
    rule = auto_arm.AutoArmRule(source="ACTIVE", exclude=("SBIN",),
                                active_hits={day.isoformat(): [("10:00", "SBIN", "BUY", 80.0), ("10:05", "INFY", "BUY", 75.0)]})
    assert [p["symbol"] for p in auto_arm.picks_for_day(frames, day, rule)] == ["INFY"]
    again = scalp_picks.rule_from_dict(rule.as_dict())
    assert again.exclude == ("SBIN",)


def test_the_route_answers_for_two_bots(tmp_path, monkeypatch):
    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/x.db")
    monkeypatch.setenv("SCALP_ALERTS_FILE", str(tmp_path / "alerts.json"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient

    import main

    with TestClient(main.app) as client:
        got = client.get("/api/auto-arm/exact-check?fixed_bot=1&extra_bot=4&fixed=sbin,tcs").json()
        assert got["fixed"] == ["SBIN", "TCS"]
        keys = {i["key"]: i for i in got["items"]}
        assert keys["fixed_armed"]["ok"] is False and keys["excluded"]["ok"] is False
        assert keys["own_bot"]["ok"] is True
        assert client.get("/api/auto-arm/exact-check?fixed_bot=9").status_code == 400
        assert client.get("/api/auto-arm/exact-check?run_id=99999").status_code == 404
    database.reset_engine()
