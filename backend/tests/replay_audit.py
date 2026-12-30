"""Backtest auditor: can a backtest be trusted? Tests only: local fills, no network, no order path.

Three questions, each asked of the real engines on made-up candles, for any set of strategy settings:

* FUTURE  Does any rule read candles that had not happened yet? The same morning is played twice; the second time every
          candle from a cut minute on is replaced by a different market. Every order, exit and stop before the cut must
          be the same. A difference means some rule saw the future (in a backtest that is free profit that never
          comes live).
* LIVE    Does the backtest engine (`ReplayEngine`) trade what the live bot's own engine (`StrategyEngine`, the class
          bots 1-5 run) trades on the very same prices? A difference is a rule that behaves one way in backtests and
          another way live.
* REPEAT  Does the same backtest give the same trades when it is simply played again in the same process? A difference
          is something kept in memory from one run that leaks into the next.

`cases()` builds the settings to try from the Settings model itself (`main.ConfigUpdate`): every on / off switch
flipped and every choice picked, one at a time, with the switches each one needs (`NEEDS`), plus hand-written
set-ups (`RECIPES`) and random mixes by seed (`mixed`). A setting added later is audited without touching this file.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import random
import typing

import pandas as pd

DAY = dt.date(2026, 9, 29)  # a Tuesday
SYMBOLS = ("AAA", "BBB", "CCC")
PRIOR_DAYS = 4
GRID_SEC = 10
OPEN = dt.time(9, 15)
CLOSE = dt.time(15, 30)


def _ist():
    from groww_client import IST

    return IST


def _weekdays_before(day: dt.date, count: int) -> list[dt.date]:
    out: list[dt.date] = []
    d = day
    while len(out) < count:
        d -= dt.timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return sorted(out)


def _session(rng: random.Random, day: dt.date, start: float, first_minute: int = 0, cum: float = 0.0) -> list[dict]:
    """One session's 1-minute candles from `first_minute` on: stretches of trend and of chop, so the SMAs cross."""
    ist = _ist()
    t0 = dt.datetime.combine(day, OPEN, tzinfo=ist)
    rows, price, drift, left = [], float(start), 0.0, 0
    for i in range(first_minute, 375):
        if left <= 0:
            left = rng.randint(12, 45)
            drift = rng.choice((0.0, 0.0, 1.0, -1.0, 1.6, -1.6)) * price * 0.00035
        left -= 1
        o = price
        c = max(1.0, o + drift + rng.gauss(0.0, price * 0.0007))
        hi = max(o, c) + abs(rng.gauss(0.0, price * 0.0004))
        lo = max(0.5, min(o, c) - abs(rng.gauss(0.0, price * 0.0004)))
        cum += rng.randint(400, 4000) * (3 if i < 20 else 1)
        rows.append({"ts": int((t0 + dt.timedelta(minutes=i)).timestamp()), "open": round(o, 2), "high": round(hi, 2),
                     "low": round(lo, 2), "close": round(c, 2), "volume": int(cum)})
        price = c
    return rows


def tapes(seed: int, symbols=SYMBOLS, day: dt.date = DAY) -> dict[str, pd.DataFrame]:
    """A few earlier sessions (the indicators warm up on them) and the audited day, per stock."""
    out = {}
    for n, symbol in enumerate(symbols):
        rng = random.Random(seed * 1000 + n)
        price = rng.uniform(300.0, 2500.0)
        rows: list[dict] = []
        for d in [*_weekdays_before(day, PRIOR_DAYS), day]:
            part = _session(rng, d, price)
            price = part[-1]["close"] * (1 + rng.gauss(0.0, 0.004))
            rows += part
        out[symbol] = pd.DataFrame(rows)
    return out


def other_future(frames: dict[str, pd.DataFrame], cut: dt.datetime, seed: int) -> dict[str, pd.DataFrame]:
    """The same candles before `cut`, a different market from it on (a jump, then its own walk)."""
    out = {}
    cut_ts = int(cut.timestamp())
    minute = int((cut - dt.datetime.combine(cut.date(), OPEN, tzinfo=cut.tzinfo)).total_seconds() // 60)
    for n, (symbol, frame) in enumerate(frames.items()):
        rng = random.Random(seed * 7919 + n + 1)
        past = frame[frame["ts"] < cut_ts]
        last = past.iloc[-1]
        start = float(last["close"]) * rng.choice((0.97, 1.03))
        same_day = dt.datetime.fromtimestamp(int(last["ts"]), cut.tzinfo).date() == cut.date()
        rows = _session(rng, cut.date(), start, first_minute=minute, cum=float(last["volume"]) if same_day else 0.0)
        out[symbol] = pd.concat([past, pd.DataFrame(rows)], ignore_index=True)
    return out


# ------------------------------------------------------------------------------------------------------- playing


@dataclasses.dataclass
class Played:
    kind: str
    trades: list[tuple]
    held: list[tuple]
    status: str
    signals: dict[str, str]
    snaps: dict = dataclasses.field(default_factory=dict)  # time → the open trades then
    error: str = ""  # the engine's last error, if a pass failed (a failed pass trades nothing, which hides bugs)

    def before(self, cut: dt.datetime) -> list[tuple]:
        """What had happened before the cut: every entry, and every exit made by then."""
        stamp = cut.strftime("%H:%M:%S")
        return [t if t[6] and t[6] < stamp else (*t[:6], "", None, "") for t in self.trades if t[2] < stamp]


def _wipe() -> None:
    import database
    from models import BotConfig, TradeLog

    with database.session_factory()() as db:
        db.query(TradeLog).delete()
        db.query(BotConfig).delete()
        db.commit()
    database.init_db()


def _forget() -> None:
    """Only what a server restart would also forget is cleared between two different plays; REPEAT clears nothing."""
    import trade_flow

    trade_flow._CACHE.clear()


BASE = {"qty": 10, "max_trades_per_day": 100000, "max_daily_loss": 1e9, "second_ticks": False}


def _save_settings(settings: dict, symbols) -> None:
    import database
    from models import BotConfig

    with database.session_factory()() as db:
        row = db.get(BotConfig, 1)
        row.symbol = symbols[0]
        row.trade_symbols = ",".join(symbols)
        row.trading_mode = "PAPER"
        for key, value in {**BASE, **settings}.items():
            if not hasattr(row, key):
                raise KeyError(f"no such setting: {key}")
            setattr(row, key, value)
        db.commit()


def _time(value) -> str:
    return value.strftime("%H:%M:%S") if value is not None else ""


def _held(engine) -> list[tuple]:
    return sorted(
        (s, p.direction, int(p.qty), round(float(p.entry_price), 2), round(float(p.sl_trigger or 0), 2),
         round(float(p.target), 2) if p.target is not None else None, bool(p.stop_active))
        for s, p in engine.positions.items()
    )


async def play(kind: str, frames: dict[str, pd.DataFrame], settings: dict, until: dt.time = CLOSE,
               day: dt.date = DAY, fresh: bool = True, snap: dt.time | None = None) -> Played:
    """Play the day to `until` on the replay's own 10-second grid. `kind`: "replay" (ReplayEngine) or "live"
    (StrategyEngine, the live bots' class, on the same feed and fills)."""
    import database
    import strategy_engine as se
    from models import TradeLog
    from replay import ReplayBroker, ReplayEngine, ReplayFeed

    ist = _ist()
    symbols = list(frames)
    _wipe()
    if fresh:
        _forget()
    _save_settings(settings, symbols)
    clock = dt.datetime.combine(day, OPEN, tzinfo=ist)
    feed = ReplayFeed(frames, clock)
    if kind == "replay":
        engine = ReplayEngine(feed, symbols)
        engine.day_guard = False
        engine.uses_wallet = False
    else:
        engine = se.StrategyEngine(broker=ReplayBroker(feed))
        engine._now = lambda: feed.clock
        engine._alert = lambda *a, **k: None
        engine.records_ticks = False
        engine.asks_history = False
        engine.uses_wallet = False
    engine.notes_candles = False
    engine.load_config()
    await engine.tick(clock)
    engine.hold_for_next_cross(symbols)
    engine.status = "RUNNING"
    end = dt.datetime.combine(day, until, tzinfo=ist)
    step = dt.timedelta(seconds=GRID_SEC)
    snaps, error = {}, ""
    while feed.clock + step <= end:
        feed.clock += step
        await engine.tick(feed.clock)
        if not error and getattr(engine, "last_error", ""):
            error = f"{feed.clock:%H:%M:%S} {engine.last_error}"
        if snap is not None and feed.clock.time() == snap:
            snaps[snap] = _held(engine)
    with database.session_factory()() as db:
        rows = db.query(TradeLog).order_by(TradeLog.entry_time, TradeLog.symbol, TradeLog.id).all()
        trades = [
            (r.symbol, r.direction, _time(r.entry_time), round(float(r.entry_price), 2), int(r.qty),
             (r.entry_reason or "").split("@")[0], _time(r.exit_time),
             round(float(r.exit_price), 2) if r.exit_price is not None else None, r.exit_reason or "")
            for r in rows
        ]
    return Played(kind, trades, _held(engine), engine.status, dict(engine._signals), snaps, error)


# ------------------------------------------------------------------------------------------------------- the audits


@dataclasses.dataclass
class Finding:
    check: str
    case: str
    seed: int
    text: str

    def __str__(self) -> str:
        return f"[{self.check}] {self.case} (seed {self.seed}): {self.text}"


def _first_difference(a: list, b: list, names=("first", "second")) -> str:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return f"#{i + 1}: {names[0]} {x} | {names[1]} {y}"
    if len(a) == len(b):
        return "no difference"
    longer, name = (a, names[0]) if len(a) > len(b) else (b, names[1])
    return f"#{min(len(a), len(b)) + 1}: only {name} has {longer[min(len(a), len(b))]}"


def cut_for(seed: int, until: dt.time = CLOSE) -> dt.datetime:
    rng = random.Random(seed * 31 + 7)
    span = (until.hour * 60 + until.minute) - (9 * 60 + 15)
    minute = rng.randrange(60, max(61, span - 45))  # from 10:15, leaving time after the cut
    return dt.datetime.combine(DAY, OPEN, tzinfo=_ist()) + dt.timedelta(minutes=minute)


SWEEP_UNTIL = dt.time(13, 30)

# Settings that are meant to act in backtests only (each says so on its Settings card): LIVE is not asked of them.
BACKTEST_ONLY = {"og_entry_wait_missing_pass"}


async def audit(name: str, settings: dict, seed: int, checks=("FUTURE", "LIVE", "REPEAT"),
                until: dt.time = CLOSE) -> list[Finding]:
    """Run the asked checks on one set of settings and one seed's candles; the plays are shared between them."""
    frames = tapes(seed)
    cut = cut_for(seed, until)
    last = (cut - dt.timedelta(seconds=GRID_SEC)).time()
    out: list[Finding] = []
    replay = await play("replay", frames, settings, until, snap=last)
    if replay.error:
        out.append(Finding("ERROR", name, seed, f"a pass of the backtest failed: {replay.error}"))
    if "FUTURE" in checks:
        other = await play("replay", other_future(frames, cut, seed), settings, last, snap=last)
        a, b = replay.before(cut), other.before(cut)
        if a != b:
            out.append(Finding("FUTURE", name, seed, f"orders before {cut:%H:%M} changed with the candles after it — "
                                                     + _first_difference(a, b, ("as played", "other future"))))
        elif replay.snaps.get(last) != other.snaps.get(last):
            out.append(Finding("FUTURE", name, seed, f"an open trade's stop or target at {cut:%H:%M} changed with the "
                               "candles after it — " + _first_difference(replay.snaps.get(last) or [], other.snaps.get(last) or [],
                                                                         ("as played", "other future"))))
    if "LIVE" in checks and not any(settings.get(key) for key in BACKTEST_ONLY):
        live = await play("live", frames, settings, until)
        if replay.trades != live.trades:
            out.append(Finding("LIVE", name, seed, f"backtest {len(replay.trades)} trade(s), live engine {len(live.trades)} — "
                                                   + _first_difference(replay.trades, live.trades, ("backtest", "live"))))
    if "REPEAT" in checks:
        again = await play("replay", frames, settings, until, fresh=False)
        if replay.trades != again.trades:
            out.append(Finding("REPEAT", name, seed, "the same backtest played again gave other trades — "
                                                     + _first_difference(replay.trades, again.trades, ("first", "again"))))
    return out


# ------------------------------------------------------------------------------------------------------- the settings

# Not strategy rules (names, lists, modes, money limits that only stop the day, the all-bots rows, alerts).
SKIP = {
    "symbol", "qty", "bot_name", "auto_start", "second_ticks", "review_on", "turn_alert", "recovery_handoff",
    "breakout_handoff", "vturn_handoff", "handoff_now", "fade_unarm", "own_exit", "own_exit_replace", "use_high52",
    "use_index", "news_entry_bot",
}
SKIP_PREFIX = ("all_bots_", "pnl_alert", "news_entry", "review_", "own_exit", "open_lock")

# A switch that does nothing alone: what else must be on for it to be read.
NEEDS: dict[str, dict] = {
    "smart_follow": {"stop_type": "SMART"}, "smart_live": {"stop_type": "SMART"},
    "tsl_mode": {"stop_type": "TSL"},
    "stop_plan": {"stop_type": "ATR"},
    "gap_fade_confirm_sma": {"use_gap_mode": True}, "gap_fade_intrabar": {"use_gap_mode": True},
    "gap_fade_minute": {"use_gap_mode": True, "candle_minutes": 5},
    "always_in_reverse": {"always_in": True},
    "counter_reenter": {"counter_exit_count": 2}, "counter_need_fast": {"counter_exit_count": 2},
    "counter_rule": {"counter_exit_count": 2}, "counter_entry": {"counter_exit_count": 2},
    "reverse_colour_exit": {"counter_exit_count": 2, "reverse_on_exit": "CANDLES"},
    "slope_turn": {"slope_exit": True}, "turn_toward_cross": {"turn_entry": True}, "uturn_on": {"turn_entry": True},
    "turn_gap_on": {"turn_entry": True}, "turn_exit_candle": {"turn_entry": True}, "turn_colour_exit": {"turn_entry": True},
    "decel_peak_from": {"decel_exit": True}, "decel_confirm": {"decel_exit": True},
    "triple_exit": {"sma_medium": 15}, "stack_only": {"stack_entry": True}, "stack_fresh": {"stack_entry": True},
    "stack_pairs": {"stack_entry": True},
    "tq_only": {"tq_entry": True, "tq_all": True}, "tq_entry": {"tq_all": True}, "tq_exit": {"tq_entry": True, "tq_all": True},
    "tq_entry_phase": {"tq_entry": True, "tq_all": True}, "tq_exit_phase": {"tq_entry": True, "tq_exit": True, "tq_all": True},
    "tq_skip_doji": {"tq_entry": True, "tq_all": True},
    "colour_exit_on": {"entry_mode": "COLOUR", "pattern_tf": 5}, "colour_exit_inside": {"entry_mode": "COLOUR", "pattern_tf": 5, "colour_exit_on": True},
    "colour_force": {"entry_mode": "COLOUR", "pattern_tf": 5}, "colour_pull": {"entry_mode": "COLOUR", "pattern_tf": 5},
    "colour_pull_market": {"entry_mode": "COLOUR", "pattern_tf": 5, "colour_pull": "HALF"},
    "colour_body_unit": {"entry_mode": "COLOUR", "pattern_tf": 5, "colour_body_atr": 0.3},
    "pattern_set": {"entry_mode": "PATTERN", "pattern_tf": 5}, "pattern_trend": {"entry_mode": "PATTERN", "pattern_tf": 5},
    "nth_side_rule": {"entry_mode": "NTH_CANDLE"}, "nth_majority_by": {"entry_mode": "NTH_CANDLE", "nth_side_rule": "MAJORITY"},
    "nth_dir_rule": {"entry_mode": "NTH_CANDLE"}, "nth_skip_checks": {"entry_mode": "NTH_CANDLE"},
    "flow_exit_loss": {"flow_exit": True}, "flow_exit_book": {"flow_exit": True}, "flow_exit_mode": {"flow_exit": True, "counter_exit_count": 2},
    "pressure_exit_any": {"pressure_exit": True, "pressure_exit_all": True}, "pressure_exit_all": {"pressure_exit": True},
    "pressure_over_counter": {"pressure_exit": True, "counter_exit_count": 2}, "pressure_flip": {"entry_mode": "COLOUR", "pattern_tf": 5},
    "og_entry_wait_missing_pass": {"og_entry_wait": True},
    "small_exit_cross": {"small_exit_minutes": "1", "candle_minutes": 5}, "small_exit_slope": {"small_exit_minutes": "1", "candle_minutes": 5},
    "small_exit_when": {"small_exit_minutes": "1", "candle_minutes": 5}, "small_exit_upper_must": {"small_exit_minutes": "1", "candle_minutes": 5, "small_exit_upper": "15"},
    "sc_entry": {"sc_minutes": "1", "candle_minutes": 5}, "sc_confirm": {"sc_minutes": "1", "candle_minutes": 5, "turn_entry": True, "turn_colour_exit": True},
    "sc_join": {"sc_minutes": "1,3", "candle_minutes": 15, "sc_entry": True},
    "pc_set": {"pc_entry": True}, "fib_pull": {}, "fib_target": {},
    "day_target": {}, "target_net": {}, "target_net_start": {"target_net": True},
    "stock_day_net": {"stock_day_net_start": 50.0, "stock_day_loss": 80.0},
    "group_loss": {"group_loss_symbols": "AAA,BBB", "group_loss_rs": 60.0},
    "extreme_anchor": {"extreme_entry": True}, "extreme_cancel_on_cross": {"extreme_entry": True},
    "handoff_candle": {}, "recovery_sma_target": {"recovery_hold": True}, "recovery_hold": {},
    "breakout_rule": {}, "breakout_cut": {}, "breakout_when": {}, "stop_handoff": {}, "stop_handoff_loss": {},
    "exit_join": {"exit_group": "COUNTER,BB", "counter_exit_count": 2, "bb_exit": "BOTH"},
    "setup_trend": {"setup_entry": "ORB,BREAKOUT"}, "setup_only": {"setup_entry": "ORB,BREAKOUT"}, "setup_side": {"setup_entry": "ORB,BREAKOUT"},
    "peak_guard": {}, "fail_exit": {}, "fail_level": {"fail_exit": True}, "stretch_line": {"use_stretch": True},
    "live_sma_check": {}, "macd_shrink_exit": {}, "use_macd_grow": {},
    "level_line": {"use_level": True}, "candle_dir_rule": {"use_candle_dir": True}, "index_rule": {},
    "room_levels": {"use_room": True}, "high52_side": {}, "fade_unarm_rule": {},
    "pc_minutes": {"pc_entry": True, "pc_exit": True, "pc_set": "ALL", "pc_within": 3},
    "ha_colours": {"use_candle_dir": True, "counter_exit_count": 2}, "ha_scope": {"ha_colours": True, "use_candle_dir": True, "counter_exit_count": 2},
    "pattern_tf": {"entry_mode": "COLOUR"}, "nth_candle_minutes": {"entry_mode": "NTH_CANDLE"},
    "slope_minutes": {"slope_exit": True, "vturn_exit": True, "candle_minutes": 15},
    "colour_inside_minutes": {"entry_mode": "COLOUR", "pattern_tf": 30, "colour_count": 3},
    "exit_candle_minutes": {"candle_minutes": 5}, "ema_exit": {"ema_slow": 30},
    "flow_trigger": {"flow_trigger_book": 0, "candle_minutes": 5}, "setup_side": {"setup_entry": "ORB,BREAKOUT", "setup_vol_mult": 0},
    "arm_entry": {}, "use_adx_filter": {"adx_threshold": 30},
    "pressure_entry": {}, "review_default_answer": {}, "review_check_mode": {}, "review_join": {},
}

# Whole set-ups worth a case of their own.
RECIPES: dict[str, dict] = {
    "plain SMA cross": {},
    "5-minute candles": {"candle_minutes": 5},
    "15-minute candles": {"candle_minutes": 15},
    "trailing stop in ATRs with a target": {"stop_type": "TSL", "tsl_mode": "ATR", "tsl_target_atr": 2.0},
    "smart stop on 5-minute candles": {"stop_type": "SMART", "candle_minutes": 5},
    "VWAP stop": {"stop_type": "VWAP", "candle_minutes": 3},
    "Supertrend stop, check and exit": {"stop_type": "SUPERTREND", "use_supertrend": True, "st_exit": True, "candle_minutes": 3},
    "stop plan with an ATR target": {"stop_plan": True, "atr_target_mult": 3.0, "candle_minutes": 3},
    "every classic check": {"use_vwap": True, "use_rsi": True, "use_adx_filter": True, "use_volume": True, "late_entry_min": 10},
    "candle colour, 5-minute": {"entry_mode": "COLOUR", "pattern_tf": 5, "colour_count": 2},
    "candle colour, Heikin Ashi": {"entry_mode": "COLOUR", "pattern_tf": 5, "ha_colours": True},
    "candle patterns": {"entry_mode": "PATTERN", "pattern_tf": 5, "pattern_set": "ALL"},
    "second candle": {"entry_mode": "NTH_CANDLE", "nth_candle_minutes": 5, "nth_candle_no": 2},
    "executed volume only": {"entry_mode": "FLOW", "flow_exit": True, "candle_minutes": 5},
    "executed volume check and exit": {"flow_entry": True, "flow_exit": True, "flow_exit_window": 0, "candle_minutes": 5},
    "order-flow check, executed": {"og_entry_exec": True, "og_exit_exec": True, "candle_minutes": 5},
    "gap mode": {"use_gap_mode": True, "gap_entry_long": 0.05, "gap_entry_short": -0.05, "candle_minutes": 3},
    "always in a trade": {"always_in": True, "always_in_reverse": True, "candle_minutes": 5},
    "join the morning trend": {"join_trend": True, "candle_minutes": 5},
    "three SMAs stack": {"stack_entry": True, "stack_third": 50, "stack_min_gap": 0.0, "stack_widen": 1, "candle_minutes": 3},
    "technical setups": {"setup_entry": "ORB,VWAP_PULL,SQUEEZE,BREAKOUT,INSIDE", "setup_vol_mult": 0, "candle_minutes": 5},
    "trend reading trades": {"tq_entry": True, "tq_exit": True, "tq_all": True, "tq_entry_score": 55, "candle_minutes": 5},
    "smaller candles watch a 15-minute bot": {"candle_minutes": 15, "small_exit_minutes": "1,5", "sc_minutes": "5", "sc_entry": True},
    "exit candle on another size": {"candle_minutes": 3, "exit_candle_minutes": 15},
    "SMA 9 slope exits": {"slope_exit": True, "vturn_exit": True, "decel_exit": True, "slope_minutes": 1, "candle_minutes": 5},
    "SMA 9 turn entries": {"turn_entry": True, "uturn_on": True, "candle_minutes": 3},
    "counter candles, reverse on exit": {"counter_exit_count": 2, "counter_entry": True, "counter_reenter": True, "reverse_on_exit": "CANDLES"},
    "pullback waits": {"tall_pullback": True, "day_extreme_guard": True, "entry_candle_confirm": True, "live_sma_check": True, "candle_minutes": 3},
    "candle-extreme limit": {"extreme_entry": True, "candle_minutes": 3},
    "Fibonacci": {"use_fib": True, "fib_zone_from": 0, "fib_zone_to": 100, "fib_pull": True, "fib_target": True, "candle_minutes": 3},
    "day and pivot targets with the safety net": {"day_target": True, "pivot_target": "R1", "target_net": True, "trade_loss_rs": 60, "candle_minutes": 3},
    "opening range checks": {"use_or_volume": True, "use_or_vwap": True, "use_or_spread": True, "use_or_break": True, "candle_minutes": 5},
    "room, sideways, stretch and fresh checks": {"use_room": True, "use_sideways": True, "use_stretch": True, "use_fresh": True, "fresh_rvol": 0, "candle_minutes": 5},
    "indicator checks and exits": {"ind_entry": "roc,dmi,obv", "ind_exit": "stoch,psar", "candle_minutes": 3},
    "MACD, EMA, CVD, Bollinger": {"use_macd": True, "macd_exit": True, "use_ema": True, "ema_slow": 50, "ema_exit": True, "use_cvd": True,
                                  "cvd_div_exit": True, "bb_exit": "BOTH", "candle_minutes": 3},
    "loss guards": {"time_stop_candles": 4, "loss_streak_max": 2, "loss_streak_pause_min": 20, "max_trades_per_stock": 3,
                    "reentry_wait_candles": 2, "fail_exit": True, "peak_guard": True, "candle_minutes": 3},
    "recovery hold": {"recovery_hold": True, "slow_sma_exit": True, "candle_minutes": 3},
    "flip": {"flip_orders": True, "candle_minutes": 3},
}


def _choices(annotation) -> tuple:
    for part in typing.get_args(annotation) or ():
        if typing.get_origin(part) is typing.Literal:
            return typing.get_args(part)
    return ()


def _is_bool(annotation) -> bool:
    return annotation is bool or bool in (typing.get_args(annotation) or ())


def defaults() -> dict:
    from models import BotConfig

    out = {}
    for column in BotConfig.__table__.columns:
        default = column.default.arg if column.default is not None and not callable(column.default.arg) else None
        out[column.name] = default
    return out


def switches() -> dict[str, dict]:
    """One case per on / off switch flipped and per choice picked, read from the Settings model."""
    import main

    base = defaults()
    out: dict[str, dict] = {}
    for field, info in main.ConfigUpdate.model_fields.items():
        if field in SKIP or field.startswith(SKIP_PREFIX) or field not in base:
            continue
        needs = NEEDS.get(field, {})
        if _is_bool(info.annotation):
            out[f"{field} = {not bool(base[field])}"] = {**needs, field: not bool(base[field])}
        else:
            for choice in _choices(info.annotation):
                if choice != base[field] and needs.get(field) != choice:
                    out[f"{field} = {choice}"] = {**needs, field: choice}
    return out


def mixed(seed: int, parts: int = 4) -> tuple[str, dict]:
    """A random mix: one recipe and a few switches on top (later ones win where they clash)."""
    rng = random.Random(seed * 104729 + 3)
    pool = switches()
    recipe = rng.choice(sorted(RECIPES))
    names = rng.sample(sorted(pool), parts)
    settings = dict(RECIPES[recipe])
    for name in names:
        settings.update(pool[name])
    return f"mix {seed}: {recipe} + " + ", ".join(names), settings


def cases() -> dict[str, dict]:
    return {**RECIPES, **switches()}
