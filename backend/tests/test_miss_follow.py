"""The missed-entries estimate follows each let-through miss the way the bot would have traded it (owner's case, 4 Dec
2026: "Find better settings" said +₹7.5 lakh, the backtest of those settings made +₹5k). Synthetic candles; nothing is
downloaded or ordered."""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

import miss_follow
import miss_tune
from miss_follow import IST, Prepared, follow, stock_cfg

DAY = dt.date(2026, 10, 7)


def at(hh: int, mm: int, day: dt.date = DAY) -> int:
    return int(dt.datetime.combine(day, dt.time(hh, mm), tzinfo=IST).timestamp())


def tape(prices: dict[str, float] | None = None, base: float = 100.0, day: dt.date = DAY, spread: float = 0.1,
         warm: bool = True) -> pd.DataFrame:
    """1-minute candles 09:15-15:29 at `base`, with `prices` {"HH:MM": close} changing the level from that minute on.
    A flat warm-up day before gives the ATR (high - low = 2 × spread)."""
    rows = []
    days = ([day - dt.timedelta(days=1)] if warm else []) + [day]
    for d in days:
        level = base
        for m in range(375):
            t = at(9, 15, d) + m * 60
            clock = dt.datetime.fromtimestamp(t, IST).strftime("%H:%M")
            if d == day and prices and clock in prices:
                level = prices[clock]
            rows.append({"ts": t, "open": level, "high": level + spread, "low": level - spread, "close": level,
                         "volume": 1000 * (m + 1)})
    return pd.DataFrame(rows)


SETTINGS = {"use_stop": True, "stop_type": "ATR", "atr_multiplier": 2.0, "candle_minutes": 1, "square_off_time": "15:15",
            "qty": 10}


def run(row: dict, frame: pd.DataFrame, **over) -> dict | None:
    cfg = stock_cfg({**SETTINGS, **over}, row["symbol"])
    return follow(row, Prepared(frame, cfg))


def miss(hh: int, mm: int, side: str = "LONG", symbol: str = "ABC", price: float = 100.0) -> dict:
    return {"symbol": symbol, "side": side, "ts": at(hh, mm), "price": price, "day": DAY.isoformat()}


def test_a_dip_through_the_atr_stop_closes_at_the_stop_not_at_the_day_end():
    # ATR 0.2 × 2 = stop 0.4 under 100. The price dips to 99 at 11:00 and ends the day at 105.
    got = run(miss(10, 0), tape({"11:00": 99.0, "12:00": 105.0}))
    assert got["reason"] == "STOP"
    assert got["entry_price"] == 100.0 and got["exit_price"] == 99.0  # the 11:00 minute opened past the stop
    assert got["exit_ts"] == at(11, 0)
    assert got["pct"] == pytest.approx(-1.0)


def test_a_minute_that_only_touches_the_stop_fills_at_the_stop():
    frame = tape()
    i = frame.index[frame["ts"] == at(11, 0)][0]
    frame.loc[i, "low"] = 99.0  # opens at 100, wicks down to 99
    got = run(miss(10, 0), frame)
    assert got["reason"] == "STOP" and got["exit_price"] == pytest.approx(99.6)


def test_no_stop_hit_squares_off_at_the_square_off_time():
    got = run(miss(10, 0), tape({"14:00": 103.0}))
    assert got["reason"] == "SQUARE_OFF" and got["exit_ts"] == at(15, 15) and got["exit_price"] == 103.0


def test_a_short_is_stopped_by_a_rise():
    got = run(miss(10, 0, side="SHORT"), tape({"10:30": 101.0, "13:00": 95.0}))
    assert got["reason"] == "STOP" and got["pct"] == pytest.approx(-1.0)


def test_stop_off_holds_to_the_square_off():
    got = run(miss(10, 0), tape({"11:00": 99.0, "12:00": 105.0}), use_stop=False)
    assert got["reason"] == "SQUARE_OFF" and got["exit_price"] == 105.0


def test_atr_target_closes_first():
    got = run(miss(10, 0), tape({"10:30": 101.0}), atr_target_mult=3.0)  # target 100 + 0.6
    assert got["reason"] == "TARGET" and got["exit_price"] == 101.0  # opened past it


def test_tsl_trails_on_the_best_price():
    # ₹1 stop, ₹1 trail step: the price runs to 103 (stop to 102), then falls to 101.
    got = run(miss(10, 0), tape({"10:30": 103.0, "11:00": 101.0}), stop_type="TSL", tsl_sl_points=1.0,
              tsl_trail_points=1.0, tsl_target_points=0)
    assert got["reason"] == "STOP" and got["exit_price"] == 101.0 and got["pct"] == pytest.approx(1.0)


def test_supertrend_stop_follows_the_line_tighter_only():
    # A steady climb: the Supertrend line rises under the price, so a later drop is stopped well above the entry.
    prices = {f"{h:02d}:{m:02d}": 100 + (h * 60 + m - 600) * 0.05 for h in range(10, 13) for m in range(60)}
    prices["13:00"] = 90.0
    got = run(miss(10, 0), tape(prices), stop_type="SUPERTREND", st_period=10, st_mult=3.0, candle_minutes=5)
    assert got["reason"] == "STOP"
    assert got["exit_price"] == 90.0  # 13:00 opened under the trailed line …
    plain = run(miss(10, 0), tape(prices), stop_type="ATR", candle_minutes=5)
    assert plain["exit_price"] == 90.0 and plain["exit_ts"] == got["exit_ts"]
    frame = tape(prices)
    i = frame.index[frame["ts"] == at(12, 30)][0]
    frame.loc[i, "low"] = frame.loc[i, "close"] - 2.0  # a deep wick at 12:30: the trailed line catches it, not the ATR stop
    trailed = run(miss(10, 0), frame, stop_type="SUPERTREND", st_period=10, st_mult=3.0, candle_minutes=5)
    assert trailed["exit_ts"] == at(12, 30) and 105.5 < trailed["exit_price"] < 107.5  # the line, 6 points above the entry
    fixed = run(miss(10, 0), frame, stop_type="ATR", candle_minutes=5)
    assert fixed["exit_ts"] == at(13, 0)  # the fixed ATR stop sat near 100 and never saw the wick


def test_another_stop_type_is_followed_as_the_atr_stop_and_said_so():
    got = run(miss(10, 0), tape({"11:00": 99.0}), stop_type="SMART")
    assert got["reason"] == "STOP" and "ATR" in got["stop"]


def test_a_miss_after_the_square_off_cannot_be_followed():
    assert run(miss(15, 20), tape()) is None


def test_follow_all_reads_each_stock_once_and_leaves_unknown_stocks_alone():
    rows = [miss(10, 0), miss(11, 0), miss(10, 0, symbol="NOPE")]
    asked = []

    def load(symbol, first, last):
        asked.append((symbol, first, last))
        return tape({"12:00": 101.0}) if symbol == "ABC" else pd.DataFrame()

    assert miss_follow.follow_all(rows, SETTINGS, load=load) == 2
    assert [a[0] for a in asked] == ["ABC", "NOPE"]
    assert asked[0][1] == DAY - dt.timedelta(days=miss_follow.WARMUP_DAYS)
    assert "follow" in rows[0] and "follow" not in rows[2]


# ---- the scorer: stop, one trade per stock, the run's trades pushed out ---------------------------------------------
def density_miss(hh, mm, end_pct, follow_pct, follow_end, symbol="ABC", got=10.0):
    """A miss refused only by candle density (got `got`, needed 30), with a held-to-close move and a followed trade."""
    ts = at(hh, mm)
    return {"symbol": symbol, "side": "LONG", "ts": ts, "price": 100.0, "day": DAY.isoformat(),
            "reasons": [{"code": "density", "measures": [{"name": "Density", "got": got, "need": 30}]}],
            "after": {"end_pct": end_pct, "best_pct": max(end_pct, 0.0), "worst_pct": min(end_pct, 0.0)},
            "follow": {"entry_ts": ts, "entry_price": 100.0, "exit_ts": follow_end, "exit_price": 100 + follow_pct,
                       "reason": "STOP" if follow_pct < 0 else "SQUARE_OFF", "pct": follow_pct}}


S = {"use_density": True, "density_min_pct": 30, "qty": 10}
OFF = miss_tune.State({"density": "off"})


def test_the_likely_figure_uses_the_stop_and_keeps_the_held_to_close_one_as_best_case():
    rows = [density_miss(10, 0, end_pct=5.0, follow_pct=-1.0, follow_end=at(10, 30))]
    got = miss_tune.Scorer(rows, S).score(OFF)
    assert got["basis"] == "likely"
    assert got["trades"] == 1 and got["stopped"] == 1 and got["gross"] == pytest.approx(-10.0)
    assert got["close_trades"] == 1 and got["close_gross"] == pytest.approx(50.0)


def test_one_trade_per_stock_at_a_time():
    rows = [density_miss(10, 0, 1.0, 1.0, at(12, 0)), density_miss(11, 0, 1.0, 1.0, at(13, 0)),
            density_miss(12, 30, 1.0, 1.0, at(14, 0))]
    got = miss_tune.Scorer(rows, S).score(OFF)
    assert got["trades"] == 2 and got["busy"] == 1  # 11:00 came while the 10:00 trade was still open


def test_a_miss_while_the_run_held_the_stock_is_not_taken_and_pushed_out_trades_are_taken_off():
    trades = [
        {"id": 1, "symbol": "ABC", "day": DAY.isoformat(), "entry_ts": at(9, 30), "exit_ts": at(10, 15), "gross": 40.0,
         "net": 30.0},  # held when the 10:00 miss came
        {"id": 2, "symbol": "ABC", "day": DAY.isoformat(), "entry_ts": at(11, 0), "exit_ts": at(11, 30), "gross": 80.0,
         "net": 70.0},  # starts while the 10:30 miss's trade is open: it never happens
        {"id": 3, "symbol": "ABC", "day": DAY.isoformat(), "entry_ts": at(14, 0), "exit_ts": at(14, 30), "gross": 5.0,
         "net": 4.0},  # after: untouched
    ]
    rows = [density_miss(10, 0, 2.0, 2.0, at(12, 0)), density_miss(10, 30, 2.0, 2.0, at(12, 0))]
    got = miss_tune.Scorer(rows, S, trades).score(OFF)
    assert got["trades"] == 1 and got["busy"] == 1
    assert got["displaced"] == 1 and got["displaced_net"] == pytest.approx(70.0)
    assert got["gross"] == pytest.approx(20.0 - 80.0)


def test_without_followed_misses_it_falls_back_to_held_to_close():
    row = density_miss(10, 0, 5.0, 1.0, at(10, 30))
    row.pop("follow")
    got = miss_tune.Scorer([row], S).score(OFF)
    assert got["basis"] == "close" and got["trades"] == 1 and got["gross"] == pytest.approx(50.0)


def test_the_search_ranks_by_the_likely_figure_and_says_so():
    # Held to the close the misses look great; followed with the stop they lose: no change is recommended.
    rows = [density_miss(10 + i, 0, 3.0, -1.0, at(10 + i, 20), symbol=f"S{i}") for i in range(4)]
    out = miss_tune.tune(rows, S, {"gross": 0, "net": 0, "trades": 0}, [])
    assert out["basis"] == "likely" and out["followed"] == 4
    assert out["best"] is None
    rows = [density_miss(10 + i, 0, 3.0, 2.0, at(10 + i, 20), symbol=f"S{i}") for i in range(4)]
    out = miss_tune.tune(rows, S, {"gross": 0, "net": 1000, "trades": 5}, [])
    a = out["best"]["added"]
    assert a["basis"] == "likely" and a["close_net"] > a["net"] > 0
    assert any("Best case" in line for line in out["answer"])


def test_the_tune_route_follows_misses_on_cached_candles_and_reads_the_run_trades(tmp_path, monkeypatch):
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
    from models import ReplayRun, TradeLog

    loads = []
    monkeypatch.setattr(miss_follow, "cached_tape", lambda s, a, b: loads.append(s) or tape({"11:00": 99.0, "12:00": 105.0}))
    with database.session_factory()() as db:
        run = ReplayRun(created_at=dt.datetime(2026, 10, 8), start_date=DAY.isoformat(), end_date=DAY.isoformat(),
                        start_time="09:15", symbols="ABC", status="FINISHED", days_total=1, days_done=1,
                        days=DAY.isoformat(), settings=json.dumps({**SETTINGS, **S, "bot": 1}))
        db.add(run)
        db.commit()
        rid = run.id
        db.add(TradeLog(date=DAY.isoformat(), symbol="ABC", direction="LONG", qty=10, entry_price=100, ma_cross_price=100,
                        atr_at_entry=0.2, sl_trigger_price=99.6, entry_time=dt.datetime(2026, 10, 7, 13, 0),
                        exit_price=101, exit_time=dt.datetime(2026, 10, 7, 13, 30), gross_pnl=10, net_pnl=5,
                        mode="REPLAY", run_id=rid, exit_reason="MA_CROSS"))
        db.commit()
    row = density_miss(10, 0, 5.0, 0.0, 0)
    row.pop("follow")
    skip_log.save(rid, 1, [row])
    with TestClient(main.app) as client:
        got = client.get(f"/api/replay/runs/{rid}/skips/tune").json()
    database.reset_engine()
    assert loads == ["ABC"]
    assert got["basis"] == "likely" and got["followed"] == 1
    single = got["singles"][0]
    # Held to the close it made 5 % (₹50 gross); the bot's ATR stop closed it at 99 at 11:00 (₹-10 gross).
    assert single["close_gross"] == pytest.approx(50.0) and single["gross"] == pytest.approx(-10.0)
    assert single["stopped"] == 1 and single["displaced"] == 0  # the 13:00 run trade came after the stop: untouched
