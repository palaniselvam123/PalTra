"""Find better settings from missed entries (miss_tune.py): arithmetic only."""
import miss_tune
from skip_log import measures
from miss_tune import State, passes, tune, tuned_settings


def _miss(symbol, day, ts, side, reasons, end_pct, price=100.0):
    rs = [{"code": c, "detail": d, "measures": measures(c, d)} for c, d in reasons]
    return {"symbol": symbol, "day": day, "ts": ts, "side": side, "price": price, "reasons": rs,
            "after": {"end_pct": end_pct, "best_pct": abs(end_pct), "worst_pct": -abs(end_pct)}}


SETTINGS = {"qty": 100, "use_adx_filter": True, "adx_threshold": 25.0, "use_vwap": True, "stock_settings": {}}


def test_a_lower_level_lets_a_miss_through():
    row = _miss("A", "2026-11-20", 1, "LONG", [("adx", "ADX 21.5 is below 25")], 2.0)
    assert not passes(row, State(), SETTINGS)
    assert passes(row, State({"adx": 21.0}), SETTINGS)
    assert not passes(row, State({"adx": 22.0}), SETTINGS)
    assert passes(row, State({"adx": "off"}), SETTINGS)


def test_every_reason_must_pass_and_limits_never_do():
    row = _miss("A", "2026-11-20", 1, "LONG", [("adx", "ADX 21.5 is below 25"), ("vwap", "VWAP: 99 is below 100")], 2.0)
    assert not passes(row, State({"adx": 21.0}), SETTINGS)
    assert passes(row, State({"adx": 21.0, "vwap": "off"}), SETTINGS)
    capped = _miss("B", "2026-11-20", 1, "LONG", [("trade_cap", "trade cap reached")], 5.0)
    assert not passes(capped, State({"adx": "off", "vwap": "off"}), SETTINGS)


def test_tune_keeps_the_winners_and_leaves_the_losers():
    rows = [
        _miss("WIN1", "2026-11-19", 10, "LONG", [("adx", "ADX 23 is below 25")], 2.0),
        _miss("WIN2", "2026-11-20", 20, "SHORT", [("adx", "ADX 23.5 is below 25")], 1.5),
        _miss("LOSE", "2026-11-20", 30, "LONG", [("adx", "ADX 12 is below 25")], -3.0),
        _miss("VW", "2026-11-20", 40, "LONG", [("vwap", "VWAP: 99 is below 100")], -2.0),
    ]
    out = tune(rows, SETTINGS, {"gross": 1000, "net": 800, "trades": 5})
    best = out["best"]
    assert best is not None
    assert best["changes"] == {"adx_threshold": 23.0}
    assert best["added"]["trades"] == 2 and best["added"]["net"] > 0
    assert "use_vwap" not in best["changes"]
    assert out["answer"] and out["run"]["net"] == 800


def test_one_stock_a_day_counts_once():
    rows = [_miss("A", "2026-11-20", 10, "LONG", [("adx", "ADX 23 is below 25")], 2.0),
            _miss("A", "2026-11-20", 20, "LONG", [("adx", "ADX 23 is below 25")], 2.0)]
    got = miss_tune.Scorer(rows, SETTINGS).score(State({"adx": 23.0}))
    assert got["trades"] == 1


def test_tuned_settings_apply_to_every_stock():
    saved = {"adx_threshold": 25.0, "stock_settings": {"SBIN": {"adx_threshold": 30, "qty": 5}}, "run_note": "x"}
    out = tuned_settings(saved, {"adx_threshold": 20.0}, 7)
    assert out["adx_threshold"] == 20.0
    assert out["stock_settings"] == {"SBIN": {"qty": 5}}
    assert out["tuned"]["from_run"] == 7 and out["origin"] == "best_settings" and "run_note" not in out


def test_api_tunes_a_run_and_refuses_unknown_changes(tmp_path, monkeypatch):
    import datetime as dt
    import json

    monkeypatch.setenv("SMA_DATABASE_URL", f"sqlite:///{tmp_path}/api.db")
    monkeypatch.setenv("SKIP_LOG_FILE", str(tmp_path / "skips.db"))
    monkeypatch.delenv("GROWW_ACCESS_TOKEN", raising=False)
    import database

    database.reset_engine()
    database.init_db()
    from fastapi.testclient import TestClient
    import main
    import skip_log
    from models import ReplayRun

    with database.session_factory()() as db:
        run = ReplayRun(created_at=dt.datetime(2026, 11, 21), start_date="2026-11-20", end_date="2026-11-20",
                        start_time="09:15", symbols="A", settings=json.dumps({**SETTINGS, "bot": 1}),
                        status="FINISHED", days_total=1, days_done=1, days="2026-11-20")
        db.add(run)
        db.commit()
        rid = run.id
    row = _miss("A", "2026-11-20", 1763611200, "LONG", [("adx", "ADX 23 is below 25")], 2.0)
    for r in row["reasons"]:
        r.pop("measures")
    skip_log.save(rid, 1, [row])
    with TestClient(main.app) as client:
        got = client.get(f"/api/replay/runs/{rid}/skips/tune").json()
        assert got["best"]["changes"] == {"adx_threshold": 23.0}
        assert client.get("/api/replay/runs/99999/skips/tune").status_code == 404
        bad = client.post(f"/api/replay/runs/{rid}/tune-backtest", json={"changes": {"qty": 5}})
        assert bad.status_code == 400
    database.reset_engine()
