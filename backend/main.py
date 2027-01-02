"""SMA(9, 21) + 1.5× ATR intraday terminal API.

Run from `backend/`:

    uvicorn main:app --port 8001

WebSocket `/ws/stream` pushes a 1-second snapshot (LTP, SMAs, ATR, position,
stop, P&L, bot status). REST lives under `/api`.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import threading
import time
import datetime as dt
import os
import json
import csv
import io
import re
import types
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
import gzip

from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, ValidationError, field_validator

from candle_history import HistoryError, fetch_frame, load_history
import all_bots_guard
import pnl_alerts
import pivots
import pressure_exit as pressure_exit_mod
import flow_exit as flow_exit_mod
import order_gate as order_gate_mod
import auto_start
import scalp_alerts
import auto_arm
import cross_picks
import one_sided
import news_events
import news_picks
import one_sided_picks
import one_way_picks
import pick_history
import turn_picks
import day_picks
import saved_picks
import run_source
import scan_trade_test
import hold_test
import trend_rank
import scan_arm
import target_net as target_net_mod
import trade_loss as trade_loss_mod
import stock_day_net as stock_day_net_mod
import day_target as day_target_mod
import live_sma as live_sma_mod
import turn_entry as turn_entry_mod
import day_extreme as day_extreme_mod
import backtest_compare
import backtest_detail
import live_book
import fast_bot
import fill_model
import split_adjust
import split_qty as split_qty_mod
import stock_qty
import tsl_calc as tsl_calc_mod
import regime_study
import second_candle
import one_way_entry
import tool_score
import trend_hold
import walk_forward
import miss_follow
import miss_tune
import wait_agree
import past_scores
import strategy_lab
import skip_log
import trend_log
import candle_why
import morning_study
import trend_picks
import backtest_queue
import active_picks
import trend_compare
import stock_rank
import stock_leaders
import exit_join as exit_join_mod
import strategy_presets
import fast_move
import portfolio_risk
import fresh_entry
import sideways_check
import whipsaw_guard
import room_check
import fibonacci
import level_check
import news_entry
import arm_log
import handoff_log
import chop_auto
import chop_scan
import session_clock
import us_tape
import one_way_us
import cross_scan
import high52
import morning_scan
import first_candles
import carry_scan
import turn_auto
import turn_scan
import bot_scan
import stock_net
import strategy_router
import own_exit
import candles as candles_mod
import groww_pressure
import open_pnl_log
import pnl_dashboard
import handoff_chain
import scan_accuracy
import scan_history
import scan_sync
import lab_rows
import lab_worker
import memory_guard
import scan_worker
import backtest_server
import server_role
import replay_worker
import tick_sizes
import counter_candles
import ema_filter
import heikin_ashi
import macd
import index_check
import indicator_lib
import pattern_check
import loss_guard
import setups as setups_mod
import stack_entry as stack_entry_mod
import arm_entry as arm_entry_mod
import cum_delta
import reverse_exit
import supertrend
import tall_pullback as tall_pb
import extreme_entry as extreme_mod
import entry_candle as entry_candle_mod
import handoff_candle as handoff_candle_mod
import slope_exit as slope_mod
import stop_handoff as stop_handoff_mod
import stop_plan as stop_plan_mod
import decel_guard as decel_mod
import open_lock
import group_loss
import backtest_settings
import open_lock_best
import recovery as recovery_mod
import fade_unarm
import trend_trade
import breakout as breakout_mod
import opening_range
import always_in
import join_trend
from join_trend import MAX_AFTER_MIN as JOIN_AFTER_MAX
import late_entry
import exit_candle
import small_candles
import small_colour
from chop_scan import ChopScanner
from cross_scan import CrossScanner, MAX_SYMBOLS as CROSS_SCAN_MAX
from stall_tracer import tracer as stall_tracer
import deep_health as deep_health_mod
import replay as replay_mod
from replay import (
    SPEEDS,
    ReplaySession,
    close_orphan_replay_rows,
    resumable_runs,
    extendable as replay_extendable,
    extend_days as replay_extend_days,
    add_to_run as replay_add_to_run,
    delete_run,
    set_run_note as replay_set_run_note,
    set_run_favorite as replay_set_run_favorite,
    armed_part,
    day_cap_part,
    favorite_ids as replay_favorite_ids,
    get_run,
    run_market_reads,
    run_trades,
    list_runs,
    parse_replay_range,
    parse_replay_day,
    MAX_RANGE_DAYS,
    session_cut,
    parse_start,
    settings_snapshot,
)
import gap_mode
from groww_client import IST, market_is_open, preferred_quote_token
from scalp_picks import MAX_UNIVERSE, PickRule
from database import init_db, session_factory
from models import BotConfig
import candle_patterns
import nth_candle
import paper_wallet
import review
import tick_store
from research import MAX_RESEARCH_SYMBOLS, ResearchEngine, ensure_research_config
from mcx_engine import McxEngine, ensure_mcx_config, is_commodity
import mcx_replay
import mcx_scan
import bots as bots_mod
from bots import EXTRA_BOTS, BotEngine, ensure_bot_config
from strategy_engine import (
    BOOK_LIMIT,
    BOOKS,
    STOCK_FIELDS,
    _cfg_for,
    pack_strategies,
    stock_settings,
    MAX_TRADE_SYMBOLS,
    SNAPSHOT_FIELDS,
    ForceRefused,
    StrategyEngine,
    attach_market_prices,
    apply_trade_sources,
    config_row,
    config_from,
    is_nse_symbol,
    trade_names,
    trade_sources,
)

engine = StrategyEngine()
cross_scanner = CrossScanner()
chop_scanner = ChopScanner()
# The Trend quality card's US twin (read-only; New York session, Alpaca prices, SPY as the market). No alert, no arm.
us_chop_scanner = ChopScanner(session=session_clock.US, index_symbol="SPY")
# One-sided tab, US stocks: the price moves one way, live and past days (one_way_us.py; read-only).
us_one_way = {kind: one_way_us.Pass(kind, lambda *a: us_tape.reader.tape(*a)) for kind in ("live", "past")}
# The Scalp page's 09:30 Morning tab: five opening checks per stock (morning_scan.py).
morning_scanner = morning_scan.MorningScanner()
first_candle_scanner = first_candles.FirstCandleScanner()
# The Scalp page's 52-week high tab: each stock's distance from its 52-week high / low (high52.py).
high52_scanner = high52.High52Scanner()
# The Scalp page's Carry-over tab: did yesterday's SMA trend carry on today (carry_scan.py).
carry_scanner = carry_scan.CarryScanner()
# The Scalp page's Turning tab: candles turning against the SMA trend before the cross (turn_scan.py).
turn_scanner = turn_scan.TurnScanner()
_turn_alert = {"on": False}
_turn_sent = turn_scan.AlertMemory()


def _turn_done(snapshot: dict, meta: dict) -> None:
    """A finished Turning pass: keep it in the scan history (the backtest and Past days read it), then Telegram the
    stocks newly turning (each stock and way once a day), in market hours, when asked for."""
    _keep_turn(snapshot, meta)
    now, rows, minutes = dt.datetime.now(IST), snapshot["rows"], snapshot["minutes"]
    if not _turn_alert["on"] or not rows or not market_is_open(now):
        return
    fresh = _turn_sent.fresh(rows, now)
    if fresh:
        _chop_alert(turn_scan.alert_text(fresh, minutes))


turn_scanner.on_done = _turn_done
# The Turning tab's own automatic re-scan (turn_auto.py), off until switched on.
turn_autos = turn_auto.TurnAuto()
# Trend quality re-scan run by the server every N minutes (chop_auto.py).
chop_autos = chop_auto.ChopAuto()
# Scan & arm presets: a Trend quality pass, then arm the matches on a bot, now or at set times (scan_arm.py).
scan_arm_runner = scan_arm.Runner()
scan_checker = scan_accuracy.AccuracyChecker()
open_pnl_recorder = open_pnl_log.OpenPnlRecorder()


def _save_scan(kind: str, snapshot: dict, meta: dict) -> None:
    """Keep a finished pass here, and on the backtest server also in the desk's history (worker thread)."""
    scan_history.save(kind, snapshot, meta)
    backtest_server.push_scan(kind, snapshot, meta)


def _save_check(run: dict):
    """Save an accuracy check here, and on the backtest server also on the desk's copy of the scan."""

    def save(run_id: int, result: dict) -> None:
        scan_history.save_check(run_id, result)
        backtest_server.push_check(run.get("kind"), run.get("as_of"), result)

    return save


def _keep_scan(kind: str):
    """Save each finished pass to the scan history (off the event loop). Never raises."""

    def keep(snapshot: dict, meta: dict) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(asyncio.to_thread(_save_scan, kind, snapshot, meta))
        _history_tasks.add(task)
        task.add_done_callback(_history_tasks.discard)

    return keep


_history_tasks: set = set()
cross_scanner.on_done = _keep_scan("cross")
_keep_chop = _keep_scan("chop")
_keep_turn = _keep_scan("turn")


def _chop_done(snapshot: dict, meta: dict) -> None:
    """A finished Trend quality pass: keep it in the history, then the trend-rank alert (trend_rank.py)."""
    _keep_chop(snapshot, meta)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send(message: str):
        from app.services.alert_notifier import alert_notifier

        # The delivery result goes back, so scalp_alerts can tell a sent Telegram from a refused one.
        return await alert_notifier.send_quiet(message)

    async def _call(message: str) -> None:
        from app.services.alert_notifier import alert_notifier

        await alert_notifier.place_call(message)

    task = loop.create_task(trend_rank.after_scan(snapshot, _send, _call))
    _history_tasks.add(task)
    task.add_done_callback(_history_tasks.discard)
    task = loop.create_task(_fast_move_scan(snapshot))
    _history_tasks.add(task)
    task.add_done_callback(_history_tasks.discard)
    task = loop.create_task(scalp_alerts.after_trend_scan(snapshot, _send))
    _history_tasks.add(task)
    task.add_done_callback(_history_tasks.discard)
    task = loop.create_task(auto_arm_after("strong", snapshot))
    _history_tasks.add(task)
    task.add_done_callback(_history_tasks.discard)


async def _fast_move_send(message: str) -> None:
    from app.services.alert_notifier import alert_notifier

    await alert_notifier.send_fast(message)


async def _fast_move_call(message: str) -> None:
    from app.services.alert_notifier import alert_notifier

    await alert_notifier.place_call(message)


async def _fast_move_scan(snapshot: dict) -> None:
    """Fast-move alert on a finished Trend quality pass (fast_move.py, `scan_on`). Never raises."""
    try:
        s = await asyncio.to_thread(fast_move.load)
        if not s.scan_on or not market_is_open(dt.datetime.now(IST)):
            return
        hits = fast_move.watcher.scan_hits(snapshot.get("rows") or [], s)
        if hits:
            await _fast_move_send(fast_move.scan_text(hits, s))
            if s.call:
                await _fast_move_call(fast_move.call_text(hits))
    except Exception:  # noqa: BLE001
        logging.getLogger("sma.fast_move").exception("fast-move scan alert failed")


def _fast_move_prices() -> dict[str, float]:
    """Last prices of every stock armed or held on bots 1-5 (the bots' own quotes; no extra Groww call)."""
    out: dict[str, float] = {}
    for eng in _all_bots():
        cfg = getattr(eng, "_cfg_cache", None)
        names = set(trade_names(cfg)) if cfg is not None else set()
        names |= {name for name, pos in eng.positions.items() if pos is not None}
        for name in names:
            price = eng._ltps.get(name)
            if price:
                out[name] = float(price)
    return out


chop_scanner.on_done = _chop_done
#: One replay player per SMA bot (1-4), so all four bots can replay at once
#: (meant for after market hours; the machine has 4 CPUs). Bot 1's is `replay`.
replays: dict[int, ReplaySession] = {n: ReplaySession() for n in (1, *EXTRA_BOTS)}
replay = replays[1]
#: The MCX desk's own player (mcx_replay.py): "bot 6" on the replay routes, MCX's hours, charges, lots and candles.
replays[mcx_replay.BOT] = ReplaySession(market=mcx_replay.Market(), bot=mcx_replay.BOT, bot_name=mcx_replay.NAME)


def _replay_for(bot: int) -> ReplaySession:
    session = replays.get(int(bot))
    if session is None:
        raise HTTPException(422, f"bot must be 1 to {EXTRA_BOTS[-1]} (or {mcx_replay.BOT} for the MCX desk)")
    return session


_ACTIVE_REPLAY = ("LOADING", "PLAYING", "PAUSED", "FINISHED")


def _bot5_follows() -> ReplaySession | None:
    """The Bot 5 tab follows another bot's replay (owner's choice): when Bot 5 has no replay of its own and a
    Bot 1-4 replay plays with the fast-mover hand-off, the Bot 5 tab shows that run's Bot 5 part
    (replay.bot5_view). The one playing (else paused, else the last finished) is followed."""
    own = replays.get(fast_bot.TARGET_BOT)
    if own is not None and own.status in _ACTIVE_REPLAY:
        return None
    five = bot_engines.get(fast_bot.TARGET_BOT)
    try:
        five_live = five is not None and (five.load_config().trading_mode or "PAPER").upper() == "LIVE"
    except Exception:  # noqa: BLE001 - no settings row to read: follow as before
        five_live = False
    if five is not None and (five.positions or five_live or (replay_worker.is_worker() and _bot_holds_in_book(fast_bot.TARGET_BOT))):
        # A LIVE Bot 5 (or one holding positions) keeps its own page: following a replay re-routes its Panic, Close
        # and Start buttons to a replay it does not have, so they answered 409 while real positions were open.
        return None
    best = None
    for n, session in replays.items():
        if n == fast_bot.TARGET_BOT or session.status not in _ACTIVE_REPLAY:
            continue
        eng = session.engine
        if eng is None or not getattr(eng, "fast", None):
            continue
        rank = ("FINISHED", "LOADING", "PAUSED", "PLAYING").index(session.status)
        if best is None or rank > best[0]:
            best = (rank, session)
    return best[1] if best else None


def _bot_holds_in_book(bot: int) -> bool:
    """The replay worker has no live bots in memory: whether a bot holds a trade is read from the trade book."""
    try:
        with session_factory()() as db:
            from models import TradeLog

            return db.query(TradeLog.id).filter(
                TradeLog.bot == int(bot), TradeLog.exit_time.is_(None), TradeLog.mode.in_(("PAPER", "LIVE"))
            ).first() is not None
    except Exception:  # noqa: BLE001 - cannot tell: do not follow a replay (the bot keeps its own page)
        return True


def _replay_view(bot: int) -> tuple[ReplaySession, bool]:
    """The replay a desk shows: its own, or for Bot 5 the run it follows. (session, following)."""
    if int(bot) == fast_bot.TARGET_BOT:
        source = _bot5_follows()
        if source is not None:
            return source, True
    return _replay_for(bot), False
# Paper-only second bot on the same live quotes (research.py). It reads quotes
# through the live client's refresh and nothing else.


async def _live_quote(symbol: str):
    return await engine.broker.refresh(symbol)


research_engine = ResearchEngine(_live_quote)
# The SMA engine on MCX commodity futures (mcx_engine.py): practice money, its own feed and book, no order path.
mcx_engine = McxEngine()
mcx_scanner = mcx_scan.McxScanner(mcx_engine.feed)
# Bots 2-4 (bots.py): full SMA bots with their own settings, book and order
# client; quotes come through the main desk's client.
bot_engines: dict[int, BotEngine] = {n: BotEngine(n, engine.broker) for n in EXTRA_BOTS}


_booted = False
_task: asyncio.Task | None = None
_research_task: asyncio.Task | None = None
_mcx_task: asyncio.Task | None = None
_bot_tasks: list[asyncio.Task] = []
_guard_task: asyncio.Task | None = None
_pnl_alert_task: asyncio.Task | None = None
_auto_start_task: asyncio.Task | None = None
_split_task: asyncio.Task | None = None  # NSE's splits, kept fresh (split_qty.py)
_handoff_return_task: asyncio.Task | None = None


_trend_picks_task: asyncio.Task | None = None


def _start_trend_picks_loop() -> None:
    """The daily strong-trend pick backtest (trend_picks.run, off until switched on); one loop per process."""
    global _trend_picks_task
    if _trend_picks_task is None or _trend_picks_task.done():
        _trend_picks_task = asyncio.create_task(trend_picks.run(_trend_picks_daily, hold=_backtests_elsewhere))


def boot_engine() -> asyncio.Task | None:
    """Start the 1-second loop once. Safe if both the standalone app and a mount call it."""
    global _booted, _task, _research_task, _mcx_task
    if _booted:
        return _task
    _booted = True
    # First, so a stall while the rest boots is traced too. Logging only; see stall_tracer.py.
    stall_tracer.start()
    init_db()
    # A deploy or restart mid-replay: those runs can be resumed where they stopped.
    close_orphan_replay_rows(interrupted=True)
    trend_compare.interrupt_running()
    stock_rank.interrupt_running()
    if replay_worker.is_worker():
        return _boot_replay_worker()
    if server_role.is_backtest():
        return _boot_backtest_server()
    if replay_worker.wanted():
        # Backtests in their own process (replay_worker.py): started now, ready a few seconds later.
        replay_worker.manager.on_give_up = _take_backtests_back
        try:
            asyncio.get_running_loop().create_task(replay_worker.manager.start())
        except Exception:  # noqa: BLE001
            logging.getLogger("sma.replay_worker").exception("the replay worker could not be started")
    cfg = engine.load_config()
    tick_store.set_enabled(getattr(cfg, "second_ticks", None) is not False)
    engine.restore_open_books()
    engine.restore_trades_today()
    engine.broker.set_mode(cfg.trading_mode)
    engine.broker.adopt_saved_session(force=True)
    _task = asyncio.create_task(engine.run())
    chop_autos.reload()
    chop_autos.start_loop(_chop_auto_start)
    turn_autos.reload()
    turn_autos.start_loop(_turn_auto_start)
    _start_bot_scan_loop()
    _start_skip_save_loop()
    _start_why_tidy_loop()
    scan_arm_runner.start_loop(_scan_arm_scheduled, _scan_arm_can_scan)
    _start_trend_picks_loop()
    if not server_role.is_scanner():
        _start_backtest_queue()
    open_pnl_recorder.start(_open_pnl_desks)
    ensure_research_config()
    research_engine.restore_open_books()
    research_engine.restore_trades_today()
    _research_task = asyncio.create_task(research_engine.run())
    if server_role.is_desk() and os.environ.get("MCX_BOT", "").lower() != "off":
        ensure_mcx_config()
        mcx_engine.restore_open_books()
        mcx_engine.restore_trades_today()
        _mcx_task = asyncio.create_task(mcx_engine.run())
    bots_mod.register(engine)
    for eng in bot_engines.values():
        ensure_bot_config(eng.bot_id)
        bots_mod.register(eng)
        eng.restore_open_books()
        eng.restore_trades_today()
        _bot_tasks.append(asyncio.create_task(eng.run()))
    # Arm log (arm_log.py): stocks already armed get a start row, so "replay as armed" can place them.
    try:
        arm_log.baseline()
    except Exception:  # noqa: BLE001
        logging.getLogger("sma.arm_log").exception("arm log baseline failed")
    # All-bots day target / stop loss (all_bots_guard.py): off until set on Settings.
    global _guard_task
    _guard_task = asyncio.create_task(
        all_bots_guard.run(_all_bots, engine.load_config, lambda: market_is_open(engine._now()), now_fn=engine._now)
    )
    # All-bots P&L alerts (pnl_alerts.py): a message / call at a profit or loss level; alerts only.
    global _pnl_alert_task
    _pnl_alert_task = asyncio.create_task(
        pnl_alerts.run(_all_bots, engine.load_config, lambda: market_is_open(engine._now()), engine._now)
    )
    # Fast-move alerts on armed / held stocks (fast_move.py): off until turned on; alerts only.
    if not server_role.no_orders():
        fast_move.watcher.start(_fast_move_prices, _fast_move_send, _fast_move_call)
        # Fast-mover hand-off (fast_bot.py): a held stock running its trade's way moves to Bot 5.
        fast_bot.watcher.start(_bots_by_number)
    _start_portfolio_risk()
    # NSE's splits and bonuses, for the special quantity after one (split_qty.py).
    global _split_task
    _split_task = asyncio.create_task(split_qty_mod.refresh_loop())
    # Auto-start (auto_start.py): presses Start for a STOPPED PAPER bot with it on while NSE is open.
    global _auto_start_task, _handoff_return_task
    if not server_role.no_orders():
        _auto_start_task = asyncio.create_task(
            auto_start.run(_all_bots, _start_bot, lambda: market_is_open(engine._now()))
        )
        # Send handed-off stocks back to the bot they came from after the close (handoff_chain.py); off by default.
        _handoff_return_task = asyncio.create_task(handoff_chain.run(bots_mod.engines, engine._now))
    return _task


_worker_parent_task: asyncio.Task | None = None


def _boot_replay_worker() -> asyncio.Task:
    """The replay worker (replay_worker.py): the backtest half only. No bot loop, scan, guard or alert runs here,
    it never orders (server_role.refuse_orders), and it answers only the backtest routes, only to the desk."""
    global _task, _worker_parent_task
    engine.load_config()
    bots_mod.register(engine)
    for eng in bot_engines.values():
        ensure_bot_config(eng.bot_id)
        bots_mod.register(eng)
    engine.broker.set_mode("PAPER")
    _start_trend_picks_loop()
    _start_backtest_queue()
    _worker_parent_task = asyncio.create_task(replay_worker.watch_parent())
    global _worker_ticks_task
    _worker_ticks_task = asyncio.create_task(_worker_tick_sizes())
    _task = asyncio.create_task(asyncio.Event().wait())  # nothing to run: the routes and the two loops do the work
    return _task


_worker_ticks_task: asyncio.Task | None = None
_worker_booted_at = time.monotonic()


async def _worker_tick_sizes(poll: float = 600.0) -> None:
    """Worker: Groww's per-stock tick sizes, as the desk's live engine loads them (a replay rounds its fills with
    them, so without this the worker's fills would use the wider price-band step and differ by a few paise)."""
    while True:
        if os.environ.get("SMA_TICK_SIZES", "").lower() != "off" and tick_sizes.is_stale():
            try:
                await asyncio.to_thread(tick_sizes.load_from_groww)
            except Exception:  # noqa: BLE001
                logging.getLogger("sma.replay_worker").warning("tick sizes not loaded; trying again later")
        await asyncio.sleep(poll)


def _take_backtests_back() -> None:
    """The worker was given up: runs it left playing can be resumed, like after a restart."""
    try:
        close_orphan_replay_rows(interrupted=True)
        trend_compare.interrupt_running()
        stock_rank.interrupt_running()
    except Exception:  # noqa: BLE001
        logging.getLogger("sma.replay_worker").exception("marking the worker's runs interrupted failed")


def _backtests_elsewhere() -> bool:
    """The desk's own backtest loops (queue, daily pick run) stand still while the worker runs them."""
    return replay_worker.active()


async def _replay_status_of(bot: int) -> str:
    """A bot's replay status, wherever backtests play (here, or in the replay worker)."""
    if replay_worker.active():
        try:
            status, info = await replay_worker.manager.json("GET", "/api/replay", params={"bot": int(bot)}, timeout=10.0)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(503, replay_worker.DOWN_TEXT) from exc
        if status != 200 or not isinstance(info, dict):
            raise HTTPException(503, replay_worker.DOWN_TEXT)
        return str(info.get("status") or "IDLE")
    session = replays.get(int(bot))
    return session.status if session is not None else "IDLE"


async def _replay_stop_of(bot: int) -> None:
    if replay_worker.active():
        try:
            await replay_worker.manager.json("POST", "/api/replay/control", params={"bot": int(bot)}, body={"action": "stop"}, timeout=30.0)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(503, replay_worker.DOWN_TEXT) from exc
        return
    session = replays.get(int(bot))
    if session is not None:
        await session.stop()


def _boot_backtest_server() -> asyncio.Task:
    """Backtest server (backtest_server.py): settings rows and replay players only. No live bot loop,
    scans, guard or alerts run here; the desk's settings are copied in and its Groww session is used."""
    global _task
    engine.load_config()
    ensure_research_config()
    bots_mod.register(engine)
    for eng in bot_engines.values():
        ensure_bot_config(eng.bot_id)
        bots_mod.register(eng)
    engine.broker.set_mode("PAPER")
    try:
        backtest_server.note_boot()
    except Exception:  # noqa: BLE001
        logging.getLogger("sma.backtest").exception("boot note not written")
    # A scan pass (on demand, its own Groww login) keeps the machine awake like a playing replay.
    backtest_server.add_busy_check(
        lambda: any(s.snapshot().get("running") for s in (cross_scanner, chop_scanner, us_chop_scanner, morning_scanner, high52_scanner, carry_scanner, turn_scanner, first_candle_scanner, *us_one_way.values()))
    )
    backtest_server.add_busy_check(lambda: scan_arm_runner.busy)
    backtest_server.add_busy_check(lambda: regime_study.study().running)
    backtest_server.add_busy_check(lambda: strategy_lab.lab().running)
    backtest_server.add_busy_check(lambda: second_candle.test().running)
    backtest_server.add_busy_check(lambda: trend_hold.test().running)
    backtest_server.add_busy_check(lambda: tool_score.test().running)
    backtest_server.add_busy_check(lambda: one_way_entry.test().running)
    backtest_server.add_busy_check(pick_history.any_running)
    backtest_server.add_busy_check(lambda: walk_forward.runner().running)
    backtest_server.add_busy_check(lambda: own_exit.learner().running)
    backtest_server.add_busy_check(lambda: wait_agree.test().running)
    backtest_server.add_busy_check(lambda: news_events.reader().running)
    backtest_server.add_busy_check(lambda: past_scores.scores().running)
    backtest_server.add_busy_check(lambda: morning_study.study().running)
    backtest_server.add_busy_check(lambda: trend_compare.comparer().running)
    backtest_server.add_busy_check(lambda: stock_rank.jobs().running)
    backtest_server.add_busy_check(backtest_queue.runner.busy)
    # The Trend quality auto re-scan runs here too, and keeps the machine awake while it is on in market hours,
    # so it does not stop itself between two passes.
    chop_autos.reload()
    chop_autos.start_loop(_chop_auto_start)
    turn_autos.reload()
    turn_autos.start_loop(_turn_auto_start)
    backtest_server.add_busy_check(_auto_scans_due)
    scan_arm_runner.start_loop(_scan_arm_scheduled, _scan_arm_can_scan)
    _start_trend_picks_loop()
    _start_backtest_queue()
    _start_why_tidy_loop()
    _task = asyncio.create_task(backtest_server.run(import_bot_settings, lambda: replays))
    if backtest_server.auto_resume_on() and replay_mod.cut_short_at_boot:
        global _auto_resume_task
        _auto_resume_task = asyncio.create_task(_auto_resume_replays(list(replay_mod.cut_short_at_boot)))
    return _task


_auto_resume_task: asyncio.Task | None = None
AUTO_RESUME_SPEED = 300
auto_resume_notes: list[str] = []


async def _auto_resume_replays(run_ids: list[int], wait: float = 20.0) -> None:
    """Backtest server: carry on by itself the backtests a restart (a deploy, a crash) cut short, each on its own
    bot's player at full speed, from the first day it had not finished (ReplaySession.resume: the same result as
    if it never stopped). At most backtest_server.AUTO_RESUME_MAX times per run. Practice money; no order path."""
    await asyncio.sleep(wait)  # the start-up copy of the settings and the Groww session first
    for run_id in run_ids:
        try:
            found = {r["id"]: r for r in await asyncio.to_thread(resumable_runs, None)}.get(run_id)
            if found is None or found["status"] != "INTERRUPTED":
                continue
            bot = int(found["bot"])
            session = _replay_for(bot)
            if session.active:
                continue
            if not backtest_server.take_auto_resume(run_id):
                auto_resume_notes.append(f"Run #{run_id}: not resumed again (already resumed {backtest_server.AUTO_RESUME_MAX} times).")
                continue
            if bot == mcx_replay.BOT:
                await session.resume(None, run_id, AUTO_RESUME_SPEED)
                auto_resume_notes.append(f"Run #{run_id} (MCX) resumed by itself after the restart.")
                continue
            if not engine.broker.token:
                engine.broker.adopt_saved_session()
            if not engine.broker.token:
                auto_resume_notes.append(f"Run #{run_id}: not resumed, no Groww session yet.")
                continue
            await session.resume(_history_broker(), run_id, AUTO_RESUME_SPEED)
            auto_resume_notes.append(f"Run #{run_id} (Bot {bot}) resumed by itself after the restart.")
            logging.getLogger("sma.backtest").warning("resumed run #%s on bot %s after a restart", run_id, bot)
        except Exception as exc:  # noqa: BLE001
            auto_resume_notes.append(f"Run #{run_id}: could not resume ({exc}).")
            logging.getLogger("sma.backtest").warning("auto-resume of run #%s failed: %s", run_id, exc)


_backtest_bots_on = False
_bt_bot1_task: asyncio.Task | None = None  # bot 1's loop on the backtest server (_task there is the idle watcher)


def _bot_running_here() -> bool:
    """Backtest server: a practice bot is running or paused, or holds a trade (keeps the machine awake)."""
    return any(e.status in ("RUNNING", "PAUSED") or e.positions for e in (engine, *bot_engines.values()))


async def _start_backtest_bots() -> None:
    """Backtest server: Start bot runs the bots here on today's live prices, practice money only (PAPER forced;
    server_role.refuse_orders stops any Groww order, and no alert or call is sent). The first Start starts every
    bot's loop and the fast-mover hand-off, and switches this server to its own Groww login for good (until it
    restarts), so the desk's rate limit is never used by them. Refused without that login."""
    global _backtest_bots_on
    from groww_client import _read_desk_token

    if not await asyncio.to_thread(_read_desk_token):
        raise HTTPException(
            409,
            "Log in to Groww on this backtest server first (Settings → Broker keys). Its practice bots use its own "
            "Groww login, never the main desk's, so they do not slow the desk's bots.",
        )
    if _backtest_bots_on:
        return
    _backtest_bots_on = True
    backtest_server.use_own_login()
    engine.broker.adopt_saved_session(force=True)
    for eng in (engine, *bot_engines.values()):
        eng.broker.set_mode("PAPER")
        eng.restore_open_books()
        eng.restore_trades_today()
    global _bt_bot1_task
    _bt_bot1_task = asyncio.create_task(engine.run())
    for eng in bot_engines.values():
        _bot_tasks.append(asyncio.create_task(eng.run()))
    fast_bot.watcher.start(_bots_by_number)
    _start_portfolio_risk()
    backtest_server.add_busy_check(_bot_running_here)


def _auto_scans_due(now: dt.datetime | None = None) -> bool:
    """Backtest server: the auto re-scan or a scheduled Scan & arm wants this machine during market hours."""
    now = now or dt.datetime.now(IST)
    if _scans_paused or not market_is_open(now):
        return False
    if chop_autos.settings.on or turn_autos.settings.on:
        return True
    return any(p.on and p.times for p in scan_arm.load())


def _bots_by_number() -> dict[int, StrategyEngine]:
    """Every SMA bot by its number (1 = the main desk)."""
    return {1: engine, **bot_engines}


def _start_portfolio_risk() -> None:
    """Portfolio risk (portfolio_risk.py): one gate before every entry of Bots 1-5, on what they all hold together.
    Off until switched on in Settings; entries only."""
    portfolio_risk.guard.start(_bots_by_number)
    for eng in _bots_by_number().values():
        eng.risk_gate = portfolio_risk.guard.gate


def _all_bots() -> list[StrategyEngine]:
    """Bots 1-4, the ones the all-bots target / stop loss adds up and stops (not research)."""
    return [engine, *bot_engines.values()]


async def announce_shutdown_all() -> None:
    """One alert (and a call) for every SMA bot when the process stops."""
    from strategy_engine import announce_process_stop

    await announce_process_stop([engine, *bot_engines.values()])


def stop_engine() -> None:
    stall_tracer.stop()
    replay_worker.manager.on = False
    replay_worker.manager.stop_now()
    chop_autos.stop()
    turn_autos.stop()
    fast_move.watcher.stop()
    fast_bot.watcher.stop()
    scan_arm_runner.stop()
    if _trend_picks_task is not None and not _trend_picks_task.done():
        _trend_picks_task.cancel()
    open_pnl_recorder.stop()
    try:
        _save_live_skips()  # the day's missed entries survive a deploy or restart
    except Exception:  # noqa: BLE001
        logging.getLogger("sma.skiplog").exception("saving the live missed entries failed")
    if _skip_save_task is not None and not _skip_save_task.done():
        _skip_save_task.cancel()
    if _why_tidy_task is not None and not _why_tidy_task.done():
        _why_tidy_task.cancel()
    scan_checker.stop("Stopped: the app is shutting down.")
    scan_worker.shutdown()
    lab_worker.shutdown()
    walk_forward.runner().shutdown()
    engine.stop()
    research_engine.stop()
    mcx_engine.stop()
    for eng in bot_engines.values():
        eng.stop()
    for task in (_task, _research_task, _mcx_task, _guard_task, _pnl_alert_task, _auto_start_task, _split_task, _handoff_return_task, _bt_bot1_task, *_bot_tasks):
        if task is not None and not task.done():
            task.cancel()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = boot_engine()
    try:
        yield
    finally:
        stop_engine()
        if task is not None:
            try:
                await task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="SMA ATR Intraday Terminal", lifespan=lifespan)


class _ReplayWorkerGate:
    """Backtests in their own process (replay_worker.py). On the desk: pass the backtest routes on while the worker
    is on. In the worker: answer only those routes, only to the desk. Off (the default): every request goes
    straight through, untouched."""

    def __init__(self, app):
        self.inner = app

    async def __call__(self, scope, receive, send):
        worker = replay_worker.is_worker()
        if scope["type"] != "http" or (not worker and not replay_worker.manager.on):
            if worker and scope["type"] == "websocket":
                return  # the worker serves no socket
            await self.inner(scope, receive, send)
            return
        from starlette._utils import get_route_path
        from starlette.requests import Request

        path = get_route_path(scope)
        if worker:
            import hmac

            given = dict(scope.get("headers") or []).get(replay_worker.HEADER.encode(), b"").decode("latin-1")
            if not hmac.compare_digest(given, replay_worker.secret() or "-"):
                await JSONResponse({"detail": "Forbidden"}, status_code=403)(scope, receive, send)
            elif not replay_worker.allowed_in_worker(path):
                await JSONResponse({"detail": "Not found"}, status_code=404)(scope, receive, send)
            else:
                await self.inner(scope, receive, send)
            return
        if replay_worker.proxied(path):
            response = await replay_worker.manager.forward(Request(scope, receive), path)
            await response(scope, receive, send)
            return
        await self.inner(scope, receive, send)


app.add_middleware(_ReplayWorkerGate)


class ReplayWorkerSwitch(BaseModel):
    on: bool


async def _backtests_busy_here() -> str | None:
    """What is playing in this process (a reason the switch cannot change now), or None."""
    for n, session in replays.items():
        if session.status in ("LOADING", "PLAYING", "PAUSED"):
            return f"Bot {n}'s backtest is playing"
    if trend_compare.comparer().running:
        return "a pick-time comparison is playing"
    if stock_rank.jobs().running:
        return "a stock ranking is playing"
    return None


@app.get("/api/replay-worker/ping")
async def replay_worker_ping():
    if replay_worker.is_worker() and os.environ.get("SMA_TICK_SIZES", "").lower() != "off" and tick_sizes.is_stale():
        # Not ready until the tick sizes are in (or 20 s passed: Groww's list may be unreachable), so the first
        # backtest rounds its fills as the desk does.
        if time.monotonic() - _worker_booted_at < 20.0:
            return JSONResponse({"ok": False, "why": "loading tick sizes"}, status_code=503)
    return {"ok": True, "worker": replay_worker.is_worker()}


@app.get("/api/replay-worker")
async def replay_worker_status():
    """Backtests in their own process: the switch and how the worker is doing. No secrets."""
    return {**replay_worker.manager.snapshot(), "available": server_role.is_desk()}


@app.put("/api/replay-worker")
async def replay_worker_switch(body: ReplayWorkerSwitch):
    """Turn "backtests in their own process" on or off. Only while no backtest plays on either side. Practice
    money only either way: the worker never orders."""
    if not server_role.is_desk():
        raise HTTPException(409, "Backtests in their own process are for the main desk only.")
    force = replay_worker.forced()
    if force is not None and force != body.on:
        raise HTTPException(409, f"The REPLAY_WORKER secret is set to {'on' if force else 'off'} on this server; it wins over this switch.")
    mgr = replay_worker.manager
    if body.on and not mgr.on:
        busy = await _backtests_busy_here()
        if busy:
            raise HTTPException(409, f"Stop it or let it finish first: {busy}.")
        await asyncio.to_thread(replay_worker.save, True)
        mgr.on_give_up = _take_backtests_back
        await mgr.start()
    elif not body.on and mgr.on:
        if mgr.state == "ready":
            try:
                status, busy = await mgr.json("GET", "/api/replay-worker/busy", timeout=10.0)
            except Exception:  # noqa: BLE001
                status, busy = 0, None
            if status == 200 and isinstance(busy, dict) and busy.get("busy"):
                raise HTTPException(409, f"Stop it or let it finish first: {busy['busy']}.")
        await asyncio.to_thread(replay_worker.save, False)
        await mgr.stop()
        _take_backtests_back()
    else:
        await asyncio.to_thread(replay_worker.save, body.on)
    return {**mgr.snapshot(), "available": True}


@app.get("/api/replay-worker/busy")
async def replay_worker_busy():
    """Worker: what is playing here (asked by the desk before the switch goes off)."""
    return {"busy": await _backtests_busy_here()}
# A full trade book is a few MB of repetitive JSON; gzip cuts it ~10x.
app.add_middleware(GZipMiddleware, minimum_size=16384)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:3001",
    ],
    # Phone browsers send Origin http://<your-LAN-ip>:3000, not localhost.
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1|192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ConfigUpdate(BaseModel):
    symbol: str | None = None
    qty: int | None = Field(default=None, ge=1, le=100_000)
    sma_fast: int | None = Field(default=None, ge=2, le=100)
    sma_medium: int | None = Field(default=None, ge=3, le=200)
    sma_slow: int | None = Field(default=None, ge=3, le=300)
    atr_period: int | None = Field(default=None, ge=2, le=100)
    atr_multiplier: float | None = Field(default=None, gt=0, le=10)
    use_adx_filter: bool | None = None
    use_stop: bool | None = None
    stop_type: Literal["ATR", "SMA_GAP", "TSL", "SUPERTREND", "VWAP", "SMART"] | None = None
    # Smart stop (smart_stop.py): advanced numbers; the defaults are meant to be left alone.
    smart_pct: float | None = Field(default=None, ge=50, le=99)
    smart_days: int | None = Field(default=None, ge=1, le=10)
    smart_min_pct: float | None = Field(default=None, ge=0.05, le=10)
    smart_max_pct: float | None = Field(default=None, ge=0.1, le=10)
    smart_follow: bool | None = None
    smart_live: bool | None = None
    # VWAP + ATR buffer stop: stop = VWAP − this × ATR for a buy (+ for a sell), tighter only each candle.
    vwap_stop_atr: float | None = Field(default=None, ge=0, le=5)
    atr_target_mult: float | None = Field(default=None, ge=0, le=50)
    tsl_sl_points: float | None = Field(default=None, gt=0, le=100000)
    tsl_trail_points: float | None = Field(default=None, gt=0, le=100000)
    tsl_target_points: float | None = Field(default=None, ge=0, le=100000)
    tsl_mode: Literal["POINTS", "PERCENT", "ATR"] | None = None
    tsl_sl_pct: float | None = Field(default=None, gt=0, le=50)
    tsl_trail_pct: float | None = Field(default=None, gt=0, le=50)
    tsl_target_pct: float | None = Field(default=None, ge=0, le=100)
    # ATR multiples (tsl_mode ATR): sized from the stock's own ATR at entry, so one setting fits every stock.
    tsl_sl_atr: float | None = Field(default=None, gt=0, le=20)
    tsl_trail_atr: float | None = Field(default=None, gt=0, le=20)
    tsl_target_atr: float | None = Field(default=None, ge=0, le=50)
    gap_sl_mult: float | None = Field(default=None, gt=0, le=10)
    gap_tp_mult: float | None = Field(default=None, gt=0, le=20)
    gap_min_pct: float | None = Field(default=None, ge=0.01, le=5)
    adx_threshold: float | None = Field(default=None, ge=0, le=100)
    use_vwap: bool | None = None
    use_volume: bool | None = None
    volume_min_ratio: float | None = Field(default=None, gt=0, le=10)
    use_density: bool | None = None
    density_min_pct: float | None = Field(default=None, ge=1, le=100)
    use_rsi: bool | None = None
    rsi_long_min: float | None = Field(default=None, ge=0, le=100)
    rsi_long_max: float | None = Field(default=None, ge=0, le=100)
    rsi_short_min: float | None = Field(default=None, ge=0, le=100)
    rsi_short_max: float | None = Field(default=None, ge=0, le=100)
    use_bollinger: bool | None = None
    bb_period: int | None = Field(default=None, ge=5, le=100)
    bb_std: float | None = Field(default=None, gt=0, le=5)
    bb_min_width_pct: float | None = Field(default=None, ge=0, le=10)
    bb_exit: Literal["OFF", "BAND", "MIDDLE", "BOTH"] | None = None
    use_gap_long: bool | None = None
    gap_long_min: float | None = Field(default=None, ge=-10, le=10)
    gap_long_max: float | None = Field(default=None, ge=-10, le=10)
    use_gap_short: bool | None = None
    gap_short_min: float | None = Field(default=None, ge=-10, le=10)
    gap_short_max: float | None = Field(default=None, ge=-10, le=10)
    use_gap_mode: bool | None = None
    use_candle_dir: bool | None = None
    candle_dir_count: int | None = Field(default=None, ge=1, le=10)
    candle_dir_rule: Literal["CLOSES", "COLOUR", "BOTH"] | None = None
    gap_entry_long: float | None = Field(default=None, ge=-10, le=10)
    gap_exit_long: float | None = Field(default=None, ge=-10, le=10)
    gap_entry_short: float | None = Field(default=None, ge=-10, le=10)
    gap_exit_short: float | None = Field(default=None, ge=-10, le=10)
    gap_giveback_pct: float | None = Field(default=None, ge=0, le=100)
    gap_fade_confirm_sma: bool | None = None
    gap_fade_min_candles: int | None = Field(default=None, ge=0, le=30)
    gap_fade_intrabar: bool | None = None
    gap_fade_minute: bool | None = None
    flip_orders: bool | None = None
    cross_exit: bool | None = None
    late_entry_min: int | None = Field(default=None, ge=0, le=late_entry.MAX_MIN)
    join_trend: bool | None = None
    always_in: bool | None = None
    always_in_reverse: bool | None = None
    counter_exit_count: int | None = Field(default=None, ge=0, le=counter_candles.MAX_COUNT)
    counter_entry: bool | None = None
    counter_rule: Literal["COLOUR", "CLOSES", "BOTH"] | None = None
    counter_need_fast: bool | None = None
    counter_min_body: float | None = Field(default=None, ge=0, le=counter_candles.MAX_MIN_BODY)
    counter_reenter: bool | None = None
    counter_reenter_max: int | None = Field(default=None, ge=1, le=counter_candles.MAX_REENTER)
    use_ema: bool | None = None
    ema_exit: bool | None = None
    ema_fast: int | None = Field(default=None, ge=1, le=ema_filter.MAX_LEN)
    ema_slow: int | None = Field(default=None, ge=1, le=ema_filter.MAX_LEN)
    use_macd: bool | None = None
    macd_exit: bool | None = None
    macd_fast: int | None = Field(default=None, ge=1, le=macd.MAX_LEN)
    macd_slow: int | None = Field(default=None, ge=1, le=macd.MAX_LEN)
    macd_signal: int | None = Field(default=None, ge=1, le=macd.MAX_LEN)
    use_macd_grow: bool | None = None
    macd_grow_candles: int | None = Field(default=None, ge=1, le=macd.MAX_RUN)
    macd_shrink_exit: bool | None = None
    macd_shrink_candles: int | None = Field(default=None, ge=1, le=macd.MAX_RUN)
    # Candle patterns as an entry check and an exit (pattern_check.py).
    pc_entry: bool | None = None
    pc_exit: bool | None = None
    pc_minutes: Literal[0, 1, 3, 5, 10, 15, 30, 60] | None = None
    pc_set: Literal["STRONG", "ALL"] | None = None
    pc_within: int | None = Field(default=None, ge=1, le=pattern_check.WITHIN_MAX)
    # Three-line mode: close on the fast / medium SMA cross (triple_exit.py).
    triple_exit: bool | None = None
    use_cvd: bool | None = None
    cvd_lookback: int | None = Field(default=None, ge=1, le=cum_delta.MAX_LOOKBACK)
    cvd_div_exit: bool | None = None
    cvd_div_lookback: int | None = Field(default=None, ge=cum_delta.MIN_DIV_LOOKBACK, le=cum_delta.MAX_DIV_LOOKBACK)
    # Reverse instead of only closing (reverse_exit.py): CSV of VTURN / TURN / CANDLES / SMALL, "" = off.
    reverse_on_exit: str | None = Field(default=None, max_length=40)

    # Groww's chart indicators as entry checks and exits (indicator_lib.py): CSVs of its keys, "" = off.
    ind_entry: str | None = Field(default=None, max_length=200)
    ind_exit: str | None = Field(default=None, max_length=200)

    @field_validator("ind_entry", mode="before")
    @classmethod
    def _ind_entry_keys(cls, value):
        return None if value is None else indicator_lib.clean(value)

    @field_validator("ind_exit", mode="before")
    @classmethod
    def _ind_exit_keys(cls, value):
        return None if value is None else indicator_lib.clean(value, exits=True)

    @field_validator("reverse_on_exit", mode="before")
    @classmethod
    def _reverse_keys(cls, value):
        return None if value is None else reverse_exit.clean(value)

    # A reversed trade closes on the first candle of the other colour (reverse_exit.colour_exit_on).
    reverse_colour_exit: bool | None = None
    # How exits combine (exit_join.py): OR = any one closes; AND = the ticked group (CSV of exit_join.KEYS) must agree,
    # exit_need of them (0 = all) within exit_within candles.
    exit_join: Literal["OR", "AND"] | None = None
    exit_group: str | None = Field(default=None, max_length=120)
    exit_need: int | None = Field(default=None, ge=0, le=len(exit_join_mod.KEYS))
    exit_within: int | None = Field(default=None, ge=1, le=exit_join_mod.MAX_WITHIN)

    @field_validator("room_levels", mode="before")
    @classmethod
    def _room_levels(cls, value):
        return None if value is None else room_check.clean_levels(value)

    @field_validator("breakout_trend_checks", mode="before")
    @classmethod
    def _trend_checks(cls, value):
        """Strong-trend checks for the breakout rule (breakout.parse_trend_rules); stored as the full list."""
        if value is None:
            return None
        rules = breakout_mod.parse_trend_rules(value)
        return ",".join(f"{k}:{v}" for k, v in rules.items())

    @field_validator("colour_body_by_tf", mode="before")
    @classmethod
    def _colour_body_by_tf(cls, value):
        """Smallest candle-colour body per candle size (candle_patterns.clean_body_by_tf): "5:0.05,15:0.15"."""
        import candle_patterns

        return None if value is None else candle_patterns.clean_body_by_tf(value)

    @field_validator("colour_body_seq", mode="before")
    @classmethod
    def _colour_body_seq(cls, value):
        """Each colour candle's own smallest body, oldest first (candle_patterns.clean_body_seq): "0.1,0.5"."""
        import candle_patterns

        return None if value is None else candle_patterns.clean_body_seq(value)

    @field_validator("exit_group", mode="before")
    @classmethod
    def _exit_group_keys(cls, value):
        return None if value is None else exit_join_mod.clean_group(value)

    # Reversed trades' own entry checks / exits / stop (reverse_exit.FIELDS), a JSON object; "" = none.
    reverse_settings: str | dict | None = None

    @field_validator("reverse_settings", mode="before")
    @classmethod
    def _reverse_settings(cls, value):
        if value is None:
            return None

        def check(fields: dict) -> dict:
            try:
                cleaned = ConfigUpdate(**fields)
            except ValidationError as exc:
                first = exc.errors()[0]
                where = ".".join(str(p) for p in first.get("loc", ()))
                raise ValueError(f"reverse_settings {where}: {first.get('msg')}") from None
            return cleaned.model_dump(include=set(fields), exclude_none=True)

        return reverse_exit.clean_settings(value, check)
    ha_colours: bool | None = None
    # Heikin Ashi colours for entries and exits, entries only or exits only (heikin_ashi.py).
    ha_scope: Literal["BOTH", "ENTRY", "EXIT"] | None = None
    use_supertrend: bool | None = None
    use_level: bool | None = None
    use_fresh: bool | None = None
    fresh_rvol: float | None = Field(default=None, ge=0, le=fresh_entry.MAX_RVOL)
    # Skip sideways candles (sideways_check.py): no entry while the last N candles went nowhere.
    use_sideways: bool | None = None
    sideways_candles: int | None = Field(default=None, ge=sideways_check.MIN_CANDLES, le=sideways_check.MAX_CANDLES)
    sideways_eff: float | None = Field(default=None, ge=sideways_check.MIN_EFF, le=sideways_check.MAX_EFF)
    sideways_atr: float | None = Field(default=None, ge=0, le=sideways_check.MAX_ATR)
    # Room and reward check (room_check.py): room to the nearest floor / ceiling and reward : risk before entering.
    use_room: bool | None = None
    room_min_atr: float | None = Field(default=None, ge=0, le=room_check.MAX_MIN_ATR)
    room_min_rr: float | None = Field(default=None, ge=0, le=room_check.MAX_MIN_RR)
    room_levels: str | None = Field(default=None, max_length=40)
    room_swing_candles: int | None = Field(default=None, ge=room_check.MIN_SWING, le=room_check.MAX_SWING)
    room_wait_min: int | None = Field(default=None, ge=0, le=room_check.MAX_WAIT)
    # Fibonacci (fibonacci.py): the pullback-zone entry check, the wait-for-pullback order and the extension target.
    use_fib: bool | None = None
    fib_zone_from: float | None = Field(default=None, ge=0, le=100)
    fib_zone_to: float | None = Field(default=None, ge=0, le=100)
    fib_lookback: int | None = Field(default=None, ge=fibonacci.MIN_LOOKBACK, le=fibonacci.MAX_LOOKBACK)
    fib_min_swing_pct: float | None = Field(default=None, ge=0, le=fibonacci.MAX_MIN_SWING)
    fib_pull: bool | None = None
    fib_pull_level: float | None = Field(default=None, ge=0, le=100)
    fib_pull_candles: int | None = Field(default=None, ge=1, le=fibonacci.MAX_PULL_CANDLES)
    fib_target: bool | None = None
    fib_target_ext: float | None = Field(default=None, ge=fibonacci.MIN_TARGET_EXT, le=fibonacci.MAX_TARGET_EXT)
    level_line: str | None = Field(default=None, pattern="^(BB_MIDDLE|BB_UPPER|PIVOT_P|PIVOT_R1|CPR|PREV_DAY)$")
    # Nifty direction check (index_check.py): a buy only while Nifty is up, a sell only while it is down.
    use_index: bool | None = None
    index_rule: Literal["SMA", "DAY", "BOTH"] | None = None
    use_high52: bool | None = None
    high52_side: str | None = Field(default=None, pattern="^(LONG|SHORT|BOTH)$")
    high52_pct: float | None = Field(default=None, ge=0, le=high52.MAX_PCT)
    st_exit: bool | None = None
    st_period: int | None = Field(default=None, ge=1, le=supertrend.MAX_PERIOD)
    st_mult: float | None = Field(default=None, ge=supertrend.MIN_FACTOR, le=supertrend.MAX_FACTOR)
    tall_pullback: bool | None = None
    tall_atr_mult: float | None = Field(default=None, ge=tall_pb.MIN_MULT, le=tall_pb.MAX_MULT)
    tall_expiry_candles: int | None = Field(default=None, ge=1, le=tall_pb.MAX_EXPIRY)
    extreme_entry: bool | None = None
    extreme_anchor: Literal["CANDLE_EXTREME", "SMA_9"] | None = None
    extreme_invalid_pct: float | None = Field(default=None, ge=0, le=extreme_mod.MAX_INVALID_PCT)
    extreme_expiry_candles: int | None = Field(default=None, ge=1, le=extreme_mod.MAX_EXPIRY)
    extreme_cancel_on_cross: bool | None = None
    entry_candle_confirm: bool | None = None
    entry_candle_pct: float | None = Field(default=None, ge=0, le=entry_candle_mod.MAX_PCT)
    entry_candle_max: int | None = Field(default=None, ge=1, le=entry_candle_mod.MAX_CANDLES)
    handoff_candle: Literal["OFF", "WAIT", "FOLLOW"] | None = None
    slope_exit: bool | None = None
    slope_lookback: int | None = Field(default=None, ge=1, le=slope_mod.MAX_LOOKBACK)
    slope_bend_pct: float | None = Field(default=None, ge=0, le=100)
    slope_turn: bool | None = None
    slope_turn_pct: float | None = Field(default=None, ge=0, le=slope_mod.MAX_TURN_PCT)
    vturn_exit: bool | None = None
    turn_alert: bool | None = None
    turn_entry: bool | None = None
    uturn_on: bool | None = None
    turn_toward_cross: bool | None = None
    turn_exit_candle: bool | None = None
    turn_colour_exit: bool | None = None
    uturn_run: int | None = Field(default=None, ge=2, le=turn_entry_mod.MAX_U_RUN)
    uturn_min_pct: float | None = Field(default=None, ge=0, le=turn_entry_mod.MAX_U_MIN)
    turn_gap_on: bool | None = None
    turn_gap_long_min: float | None = Field(default=None, ge=-turn_entry_mod.MAX_GAP, le=turn_entry_mod.MAX_GAP)
    turn_gap_long_max: float | None = Field(default=None, ge=-turn_entry_mod.MAX_GAP, le=turn_entry_mod.MAX_GAP)
    turn_gap_short_min: float | None = Field(default=None, ge=-turn_entry_mod.MAX_GAP, le=turn_entry_mod.MAX_GAP)
    turn_gap_short_max: float | None = Field(default=None, ge=-turn_entry_mod.MAX_GAP, le=turn_entry_mod.MAX_GAP)
    live_sma_check: bool | None = None
    live_sma_min_gap: float | None = Field(default=None, ge=0, le=5)
    day_target: bool | None = None
    day_target_min_pct: float | None = Field(default=None, ge=0, le=day_target_mod.MAX_MIN_PCT)
    day_target_early_pct: float | None = Field(default=None, ge=0, le=day_target_mod.MAX_EARLY_PCT)
    day_target_skip_min: int | None = Field(default=None, ge=0, le=day_target_mod.MAX_SKIP_MIN)
    target_net: bool | None = None
    target_net_keep: float | None = Field(default=None, ge=1, le=99)
    target_net_keep2: float | None = Field(default=None, ge=1, le=99)
    target_net_at2: float | None = Field(default=None, ge=0, le=target_net_mod.MAX_AT2)
    target_net_start: Literal["TARGET", "PCT", "RS", "ATR"] | None = None
    target_net_start_pct: float | None = Field(default=None, ge=0.01, le=20)
    target_net_start_rs: float | None = Field(default=None, ge=1, le=10_000_000)
    target_net_start_atr: float | None = Field(default=None, ge=0.05, le=20)
    #: Loss limit per trade in ₹ before charges (trade_loss.py); 0 = off.
    trade_loss_rs: float | None = Field(default=None, ge=0, le=trade_loss_mod.MAX_RS)
    #: Per-stock day net / day loss (stock_day_net.py): the stock closes and stops for the day.
    stock_day_net: bool | None = None
    stock_day_net_start: float | None = Field(default=None, ge=0, le=stock_day_net_mod.MAX_RS)
    stock_day_net_keep: float | None = Field(default=None, ge=1, le=100)
    stock_day_net_start2: float | None = Field(default=None, ge=0, le=stock_day_net_mod.MAX_RS)
    stock_day_net_keep2: float | None = Field(default=None, ge=1, le=100)
    stock_day_loss: float | None = Field(default=None, ge=0, le=stock_day_net_mod.MAX_RS)
    day_extreme_guard: bool | None = None
    day_extreme_pct: float | None = Field(default=None, ge=0, le=day_extreme_mod.MAX_PCT)
    day_extreme_pull_pct: float | None = Field(default=None, ge=0, le=day_extreme_mod.MAX_PCT)
    day_extreme_candles: int | None = Field(default=None, ge=1, le=day_extreme_mod.MAX_CANDLES)
    vturn_move_pct: float | None = Field(default=None, ge=0, le=slope_mod.MAX_TURN_PCT)
    vturn_turn_pct: float | None = Field(default=None, ge=0, le=slope_mod.MAX_TURN_PCT)
    vturn_within: int | None = Field(default=None, ge=1, le=slope_mod.MAX_VTURN_WITHIN)
    vturn_handoff: bool | None = None
    stop_handoff: Literal["OFF", "BACK", "BOT2", "BOT3"] | None = None
    stop_handoff_loss: bool | None = None
    handoff_now: bool | None = None
    auto_start: bool | None = None
    pivot_target: Literal["OFF", "R1", "R2"] | None = None
    # Most active stocks: close once the buyers (a buy) / sellers (a sell) fade to this % (pressure_exit.py).
    pressure_exit: bool | None = None
    pressure_exit_pct: float | None = Field(default=None, ge=30, le=95)
    pressure_over_counter: bool | None = None
    pressure_exit_any: bool | None = None
    pressure_exit_all: bool | None = None
    pressure_exit_flow: float | None = Field(default=None, ge=0, le=95)
    pressure_exit_flow_window: int | None = Field(default=None, ge=0, le=60)
    pressure_entry: Literal["OFF", "CHECK", "AT_ARM"] | None = None
    pressure_entry_pct: float | None = Field(default=None, ge=30, le=95)
    # Candle-colour mode, Most active stocks: buyers / sellers at this % overrule the colour (pressure_exit.py).
    pressure_flip: bool | None = None
    pressure_flip_pct: float | None = Field(default=None, ge=55, le=95)
    # ... and the other side's % of the colour candle's executed volume, estimated (trade_flow.py); 0 = off.
    pressure_flip_flow: float | None = Field(default=None, ge=0, le=95)
    # Close once the other side did this % of the shares traded at market over the window (flow_exit.py).
    flow_exit: bool | None = None
    flow_exit_pct: float | None = Field(default=None, ge=flow_exit_mod.MIN_PCT, le=flow_exit_mod.MAX_PCT)
    flow_exit_window: int | None = Field(default=None, ge=0, le=flow_exit_mod.MAX_WINDOW)
    flow_exit_loss: bool | None = None
    flow_exit_streak: int | None = Field(default=None, ge=1, le=5)
    flow_exit_book: bool | None = None
    # EXIT = close the trade itself; CONFIRM = only let the other signal exits close when it agrees (flow_exit.py).
    flow_exit_mode: Literal["EXIT", "CONFIRM"] | None = None
    # Simple order-flow check (order_gate.py): executed / waiting tick boxes for the entry and the exit, typed %.
    og_entry_exec: bool | None = None
    og_entry_exec_pct: float | None = Field(default=None, ge=order_gate_mod.MIN_PCT, le=order_gate_mod.MAX_PCT)
    og_entry_wait: bool | None = None
    og_entry_wait_pct: float | None = Field(default=None, ge=order_gate_mod.MIN_PCT, le=order_gate_mod.MAX_PCT)
    og_entry_wait_missing_pass: bool | None = None
    og_exit_exec: bool | None = None
    og_exit_exec_pct: float | None = Field(default=None, ge=order_gate_mod.MIN_PCT, le=order_gate_mod.MAX_PCT)
    og_exit_wait: bool | None = None
    og_exit_wait_pct: float | None = Field(default=None, ge=order_gate_mod.MIN_PCT, le=order_gate_mod.MAX_PCT)
    # Enter only when the order's own side did this % of the shares traded over the window (flow_exit.py).
    flow_entry: bool | None = None
    flow_entry_pct: float | None = Field(default=None, ge=flow_exit_mod.MIN_PCT, le=flow_exit_mod.MAX_PCT)
    flow_entry_window: int | None = Field(default=None, ge=0, le=flow_exit_mod.MAX_WINDOW)
    # Executed volume starts the trade; the waiting orders are the check (0 = not checked).
    flow_trigger: bool | None = None
    flow_trigger_pct: float | None = Field(default=None, ge=flow_exit_mod.MIN_PCT, le=flow_exit_mod.MAX_PCT)
    flow_trigger_window: int | None = Field(default=None, ge=0, le=flow_exit_mod.MAX_WINDOW)
    flow_trigger_book: float | None = Field(default=None, ge=0, le=flow_exit_mod.MAX_PCT)
    stop_plan: bool | None = None
    plan_be_r: float | None = Field(default=None, gt=0, le=stop_plan_mod.MAX_R)
    plan_trail_r: float | None = Field(default=None, gt=0, le=stop_plan_mod.MAX_R)
    decel_exit: bool | None = None
    decel_lookback: int | None = Field(default=None, ge=1, le=10)
    decel_arm_atr: float | None = Field(default=None, ge=0, le=5)
    decel_drop_pct: float | None = Field(default=None, ge=0, le=100)
    decel_min_atr: float | None = Field(default=None, ge=0, le=5)
    decel_candles: int | None = Field(default=None, ge=1, le=5)
    decel_confirm: Literal["OFF", "CLOSE"] | None = None
    decel_pierce_atr: float | None = Field(default=None, ge=0, le=5)
    decel_peak_from: Literal["ENTRY", "RUN"] | None = None
    slow_sma_exit: bool | None = None
    recovery_hold: bool | None = None
    recovery_tolerance_pct: float | None = Field(default=None, ge=0, le=5)
    recovery_emergency_mult: float | None = Field(default=None, ge=1, le=10)
    recovery_atr_mult: float | None = Field(default=None, ge=0.5, le=20)
    recovery_max_candles: int | None = Field(default=None, ge=1, le=recovery_mod.MAX_CANDLES)
    recovery_handoff: bool | None = None
    recovery_sma_target: bool | None = None
    open_lock: bool | None = None
    open_lock_start: float | None = Field(default=None, ge=0, le=1e9)
    open_lock_keep: float | None = Field(default=None, ge=1, le=99)
    open_lock_start2: float | None = Field(default=None, ge=0, le=1e9)
    open_lock_keep2: float | None = Field(default=None, ge=1, le=99)
    group_loss: bool | None = None
    group_loss_symbols: str | None = Field(default=None, max_length=2000)
    group_loss_rs: float | None = Field(default=None, ge=0, le=1e9)

    @field_validator("group_loss_symbols", mode="before")
    @classmethod
    def _group_loss_symbols(cls, value):
        return None if value is None else group_loss.clean(value)

    breakout_handoff: bool | None = None
    breakout_atr_mult: float | None = Field(default=None, ge=0.5, le=10)
    breakout_gap_pct: float | None = Field(default=None, ge=0, le=5)
    breakout_volume_mult: float | None = Field(default=None, ge=1, le=10)
    breakout_rule: Literal["CANDLE", "STRONG"] | None = None
    breakout_cut: bool | None = None
    breakout_trend_checks: str | None = Field(default=None, max_length=160)
    breakout_trend_need: int | None = Field(default=None, ge=1, le=7)
    breakout_when: Literal["ANY", "IN_PROFIT"] | None = None
    breakout_min_profit_pct: float | None = Field(default=None, ge=0, le=20)
    breakout_min_profit_rs: float | None = Field(default=None, ge=0, le=10000)
    chop_losses: int | None = Field(default=None, ge=0, le=10)
    fade_unarm: bool | None = None
    fade_unarm_rule: Literal["PHASE", "SCORE", "EITHER"] | None = None
    fade_unarm_min: int | None = Field(default=None, ge=5, le=240)
    tq_entry: bool | None = None
    tq_entry_score: int | None = Field(default=None, ge=0, le=100)
    tq_entry_phase: bool | None = None
    tq_only: bool | None = None
    tq_exit: bool | None = None
    tq_exit_score: int | None = Field(default=None, ge=0, le=100)
    tq_exit_phase: bool | None = None
    tq_all: bool | None = None
    tq_skip_doji: bool | None = None
    tq_doji_pct: int | None = Field(default=None, ge=1, le=90)
    # Three SMAs stacked with widening gaps as an entry (stack_entry.py).
    stack_entry: bool | None = None
    stack_widen: int | None = Field(default=None, ge=1, le=stack_entry_mod.WIDEN_MAX)
    stack_third: int | None = Field(default=None, ge=3, le=stack_entry_mod.THIRD_MAX)
    stack_min_gap: float | None = Field(default=None, ge=0, le=5)
    stack_only: bool | None = None
    stack_fresh: bool | None = None
    stack_fresh_candles: int | None = Field(default=None, ge=1, le=stack_entry_mod.FRESH_MAX)
    stack_pairs: Literal["BOTH", "FAST"] | None = None
    # Enter when the Trend quality auto-arm arms a stock (arm_entry.py).
    arm_entry: bool | None = None
    arm_entry_wait_min: int | None = Field(default=None, ge=0, le=arm_entry_mod.WAIT_MAX)
    # Technical setups as entries (setups.py): a CSV of ORB / VWAP_PULL / SQUEEZE / BREAKOUT / INSIDE, "" = off.
    setup_entry: str | None = Field(default=None, max_length=80)
    setup_only: bool | None = None
    setup_side: Literal["BOTH", "LONG", "SHORT"] | None = None
    setup_trend: bool | None = None
    setup_vol_mult: float | None = Field(default=None, ge=0, le=setups_mod.VOL_MAX)
    setup_orb_minutes: int | None = Field(default=None, ge=setups_mod.ORB_MIN, le=setups_mod.ORB_MAX)
    setup_break_candles: int | None = Field(default=None, ge=setups_mod.BREAK_MIN, le=setups_mod.BREAK_MAX)
    setup_squeeze_candles: int | None = Field(default=None, ge=setups_mod.SQUEEZE_MIN, le=setups_mod.SQUEEZE_MAX)
    # Loss guards (loss_guard.py): the time stop and the pause after losing trades in a row.
    time_stop_candles: int | None = Field(default=None, ge=0, le=loss_guard.TIME_MAX_CANDLES)
    # Each stock's own exit, learned from its candles (own_exit.py). The profile is the learning job's canonical JSON.
    own_exit: bool | None = None
    own_exit_replace: bool | None = None
    own_exit_profile: str | dict | None = None

    @field_validator("own_exit_profile", mode="before")
    @classmethod
    def _own_exit_profile(cls, value):
        return None if value is None else own_exit.clean_profile(value)

    time_stop_atr: float | None = Field(default=None, ge=loss_guard.TIME_ATR_MIN, le=loss_guard.TIME_ATR_MAX)
    loss_streak_max: int | None = Field(default=None, ge=0, le=loss_guard.STREAK_MAX)
    loss_streak_pause_min: int | None = Field(default=None, ge=0, le=loss_guard.PAUSE_MAX)
    # Special quantity for stocks that had a split or bonus (split_qty.py).
    split_qty: Literal["OFF", "TIMES", "OWN"] | None = None
    split_qty_own: int | None = Field(default=None, ge=0, le=split_qty_mod.QTY_MAX)
    split_qty_days: int | None = Field(default=None, ge=1, le=split_qty_mod.DAYS_MAX)
    # Whipsaw and give-back guards (whipsaw_guard.py).
    use_stretch: bool | None = None
    stretch_line: Literal["FAST", "SLOW"] | None = None
    stretch_max_atr: float | None = Field(default=None, ge=whipsaw_guard.STRETCH_MIN, le=whipsaw_guard.STRETCH_MAX)
    fail_exit: bool | None = None
    fail_level: Literal["SIGNAL", "MEDIUM"] | None = None
    fail_candles: int | None = Field(default=None, ge=0, le=whipsaw_guard.FAIL_CANDLES_MAX)
    fail_buffer_atr: float | None = Field(default=None, ge=0, le=whipsaw_guard.FAIL_BUFFER_MAX)
    peak_guard: bool | None = None
    peak_min_atr: float | None = Field(default=None, ge=0, le=whipsaw_guard.PEAK_MIN_MAX)
    peak_climax_atr: float | None = Field(default=None, ge=0, le=whipsaw_guard.PEAK_SIGN_MAX)
    peak_stretch_atr: float | None = Field(default=None, ge=0, le=whipsaw_guard.PEAK_SIGN_MAX)
    peak_keep: float | None = Field(default=None, ge=10, le=99)

    @field_validator("setup_entry")
    @classmethod
    def _setup_keys(cls, value: str | None) -> str | None:
        if value is None:
            return None
        asked = [p.strip().upper() for p in value.replace(";", ",").split(",") if p.strip()]
        unknown = [p for p in asked if p not in setups_mod.KEYS]
        if unknown:
            raise ValueError(f"unknown setup(s): {', '.join(unknown)}. Choose from {', '.join(setups_mod.KEYS)}")
        return setups_mod.clean(asked)
    use_or_volume: bool | None = None
    use_or_vwap: bool | None = None
    use_or_spread: bool | None = None
    use_or_break: bool | None = None
    or_volume_ratio: float | None = Field(default=None, ge=0, le=20)
    or_spread_pct: float | None = Field(default=None, ge=0, le=5)
    join_after_min: int | None = Field(default=None, ge=0, le=JOIN_AFTER_MAX)
    entry_mode: Literal["SMA", "PATTERN", "COLOUR", "NTH_CANDLE", "FLOW"] | None = None
    pattern_tf: Literal[1, 3, 5, 10, 15, 30, 60] | None = None
    candle_minutes: Literal[1, 2, 3, 5, 10, 15, 30, 60] | None = None  # candles.CANDLE_MINUTES
    exit_candle_minutes: Literal[0, 1, 2, 3, 5, 10, 15, 30, 60] | None = None
    # Watch smaller candles while in a trade (small_candles.py): CSV of sizes, "" = off.
    small_exit_minutes: str | None = Field(default=None, max_length=32)
    small_exit_cross: bool | None = None
    small_exit_slope: bool | None = None
    small_exit_counter: int | None = Field(default=None, ge=0, le=small_candles.MAX_COUNTER)
    small_exit_loss_pct: float | None = Field(default=None, ge=0, le=50)
    small_exit_agree: int | None = Field(default=None, ge=1, le=small_candles.MAX_AGREE)
    small_exit_when: Literal["ALWAYS", "TROUBLE"] | None = None
    small_exit_giveback: float | None = Field(default=None, ge=1, le=100)
    small_exit_upper: str | None = Field(default=None, max_length=32)
    small_exit_upper_must: bool | None = None
    # Smaller-candle colours (small_colour.py): sizes (CSV, "" = off), N in a row, how sizes combine, and the two uses.
    sc_minutes: str | None = Field(default=None, max_length=32)
    sc_count: int | None = Field(default=None, ge=1, le=small_colour.MAX_COUNT)
    sc_join: Literal["ALL", "ANY", "AT_LEAST"] | None = None
    sc_need: int | None = Field(default=None, ge=1, le=small_colour.MAX_NEED)
    sc_entry: bool | None = None
    sc_confirm: bool | None = None

    @field_validator("sc_minutes", mode="before")
    @classmethod
    def _sc_sizes(cls, value):
        return None if value is None else small_colour.clean_sizes(value)

    slope_minutes: Literal[0, 1, 2, 3, 5, 10, 15] | None = None
    pattern_trend: bool | None = None
    pattern_set: Literal["STRONG", "ALL"] | None = None
    pattern_min_edge: float | None = Field(default=None, ge=0, le=10)
    colour_count: int | None = Field(default=None, ge=1, le=5)
    colour_min_body: float | None = Field(default=None, ge=0, le=2)
    colour_body_unit: Literal["PCT", "ATR"] | None = None
    colour_body_by_tf: str | None = Field(default=None, max_length=120)
    colour_body_seq: str | None = Field(default=None, max_length=60)
    colour_body_atr: float | None = Field(default=None, ge=0, le=5)
    # Inside candles agree (candle_patterns.inside_colour): size 0 = off, body floor in % of the close.
    colour_inside_minutes: Literal[0, 1, 2, 3, 5, 10] | None = None
    colour_inside_body: float | None = Field(default=None, ge=0, le=2)
    # Candle colour: a separate rule for closing a trade (colour_exit.py).
    colour_exit_on: bool | None = None
    colour_exit_count: int | None = Field(default=None, ge=1, le=5)
    colour_exit_body: float | None = Field(default=None, ge=0, le=2)
    colour_exit_inside: bool | None = None
    # Candle colour: Force order follows the last closed colour candle (colour_force.py).
    colour_force: bool | None = None
    # Candle-colour entries wait for a pullback (colour_pull.py).
    colour_pull: Literal["OFF", "HALF", "LOW", "SMA9"] | None = None
    colour_pull_candles: int | None = Field(default=None, ge=1, le=3)
    colour_pull_market: bool | None = None
    # Second candle entries (nth_candle.py).
    nth_candle_no: int | None = Field(default=None, ge=1, le=nth_candle.CANDLE_NO_MAX)
    nth_candle_minutes: Literal[1, 3, 5, 10, 15] | None = None
    nth_min_body_pct: float | None = Field(default=None, ge=0, le=nth_candle.BODY_MAX)
    nth_min_rvol: float | None = Field(default=None, ge=0, le=nth_candle.RVOL_MAX)
    nth_side_rule: Literal["NTH", "MAJORITY", "AGREE"] | None = None
    nth_majority_by: Literal["COUNT", "SIZE"] | None = None
    nth_skip_checks: bool | None = None
    nth_dir_rule: Literal["COLOUR", "CLOSES", "BOTH"] | None = None
    review_on: bool | None = None
    review_gap_pct: float | None = Field(default=None, gt=0, le=2)
    review_cooldown_min: int | None = Field(default=None, ge=0, le=375)
    review_check_minutes: list[Literal[1, 2, 3, 5, 10, 15]] | Literal[1, 2, 3, 5, 10, 15] | None = None
    review_check_mode: Literal["ALWAYS", "ONLY_IF_AGAINST", "ONLY_IF_NOT_WITH"] | None = None
    review_default_answer: Literal["PROMPT", "EXIT", "REVERSE", "CONTINUE"] | None = None
    review_conditions: str | None = Field(default=None, max_length=32, pattern=r"^(GAP|SLOPE|STEEP)(,(GAP|SLOPE|STEEP)){0,2}$")
    review_join: Literal["OR", "AND"] | None = None
    review_slope_candles: int | None = Field(default=None, ge=1, le=review.MAX_SLOPE_CANDLES)
    review_slope_flat: float | None = Field(default=None, ge=-1, le=1)
    review_steep_pct: float | None = Field(default=None, gt=0, le=2)
    bot_name: str | None = Field(default=None, min_length=1, max_length=24)
    gap_entry_delay_min: int | None = Field(default=None, ge=0, le=120)
    gap_entry_window_min: int | None = Field(default=None, ge=0, le=375)
    max_daily_loss: float | None = Field(default=None, gt=0)
    max_trades_per_day: int | None = Field(default=None, ge=1, le=100)
    # Entries one stock may take per day on this bot (0 = no cap); also a per-stock override.
    max_trades_per_stock: int | None = Field(default=None, ge=0, le=100)
    # Candles a stock waits after any exit before its next entry (0 = off); also a per-stock override.
    reentry_wait_candles: int | None = Field(default=None, ge=0, le=10)
    square_off_time: str | None = None
    entry_cutoff_time: str | None = None


class ModeUpdate(BaseModel):
    mode: str
    confirm_live: bool = False


def _config_dict(row: BotConfig) -> dict:
    return {
        "bot_name": getattr(row, "bot_name", None) or None,
        "symbol": row.symbol,
        "trade_symbols": trade_names(row),
        "trade_sources": trade_sources(row),
        "exchange": row.exchange,
        "qty": row.qty,
        "sma_fast": row.sma_fast,
        "sma_medium": getattr(row, "sma_medium", None),
        "sma_slow": row.sma_slow,
        "atr_period": row.atr_period,
        "atr_multiplier": row.atr_multiplier,
        "use_adx_filter": row.use_adx_filter,
        "use_stop": True if row.use_stop is None else bool(row.use_stop),
        "stop_type": (getattr(row, "stop_type", None) or "ATR").upper(),
        "gap_sl_mult": float(getattr(row, "gap_sl_mult", 1.0) or 1.0),
        "gap_tp_mult": float(getattr(row, "gap_tp_mult", 2.0) or 2.0),
        "gap_min_pct": float(getattr(row, "gap_min_pct", 0.2) or 0.2),
        "tsl_sl_points": float(getattr(row, "tsl_sl_points", 20.0) or 20.0),
        "tsl_trail_points": float(getattr(row, "tsl_trail_points", 10.0) or 10.0),
        "tsl_target_points": float(getattr(row, "tsl_target_points", 0.0) or 0.0),
        "tsl_mode": str(getattr(row, "tsl_mode", None) or "POINTS").upper(),
        "tsl_sl_pct": float(getattr(row, "tsl_sl_pct", 1.0) or 1.0),
        "tsl_trail_pct": float(getattr(row, "tsl_trail_pct", 0.5) or 0.5),
        "tsl_target_pct": float(getattr(row, "tsl_target_pct", 0.0) or 0.0),
        "tsl_sl_atr": float(getattr(row, "tsl_sl_atr", 1.5) or 1.5),
        "tsl_trail_atr": float(getattr(row, "tsl_trail_atr", 0.5) or 0.5),
        "tsl_target_atr": 3.0 if getattr(row, "tsl_target_atr", None) is None else float(row.tsl_target_atr),
        "vwap_stop_atr": 0.5 if getattr(row, "vwap_stop_atr", None) is None else float(row.vwap_stop_atr),
        "smart_pct": 85.0 if getattr(row, "smart_pct", None) is None else float(row.smart_pct),
        "smart_days": 3 if getattr(row, "smart_days", None) is None else int(row.smart_days),
        "smart_min_pct": 0.3 if getattr(row, "smart_min_pct", None) is None else float(row.smart_min_pct),
        "smart_max_pct": 2.0 if getattr(row, "smart_max_pct", None) is None else float(row.smart_max_pct),
        "smart_follow": True if getattr(row, "smart_follow", None) is None else bool(row.smart_follow),
        "smart_live": True if getattr(row, "smart_live", None) is None else bool(row.smart_live),
        "atr_target_mult": float(getattr(row, "atr_target_mult", 0.0) or 0.0),
        "adx_threshold": row.adx_threshold,
        "use_vwap": bool(getattr(row, "use_vwap", False)),
        "use_volume": bool(getattr(row, "use_volume", False)),
        "volume_min_ratio": float(getattr(row, "volume_min_ratio", 1.0) or 1.0),
        "use_density": bool(getattr(row, "use_density", False)),
        "density_min_pct": float(getattr(row, "density_min_pct", 50.0) or 50.0),
        "use_rsi": bool(getattr(row, "use_rsi", False)),
        "rsi_long_min": float(40.0 if getattr(row, "rsi_long_min", None) is None else getattr(row, "rsi_long_min")),
        "rsi_long_max": float(70.0 if getattr(row, "rsi_long_max", None) is None else getattr(row, "rsi_long_max")),
        "rsi_short_min": float(30.0 if getattr(row, "rsi_short_min", None) is None else getattr(row, "rsi_short_min")),
        "rsi_short_max": float(60.0 if getattr(row, "rsi_short_max", None) is None else getattr(row, "rsi_short_max")),
        "use_bollinger": bool(getattr(row, "use_bollinger", False)),
        "bb_period": int(getattr(row, "bb_period", 20) or 20),
        "bb_std": float(getattr(row, "bb_std", 2.0) or 2.0),
        "bb_min_width_pct": float(getattr(row, "bb_min_width_pct", 0.15) if getattr(row, "bb_min_width_pct", None) is not None else 0.15),
        "bb_exit": (getattr(row, "bb_exit", None) or "OFF").upper(),
        **_gap_dict(row),
        "use_candle_dir": bool(getattr(row, "use_candle_dir", False)),
        "candle_dir_count": int(getattr(row, "candle_dir_count", None) or 2),
        "candle_dir_rule": (getattr(row, "candle_dir_rule", None) or "CLOSES").upper(),
        "max_daily_loss": row.max_daily_loss,
        "max_trades_per_day": row.max_trades_per_day,
        "max_trades_per_stock": int(getattr(row, "max_trades_per_stock", 0) or 0),
        "reentry_wait_candles": int(getattr(row, "reentry_wait_candles", 0) or 0),
        "square_off_time": row.square_off_time,
        "entry_cutoff_time": row.entry_cutoff_time or "15:00",
        "trading_mode": row.trading_mode,
        # Each stock's own strategy settings over the shared ones above.
        "stock_settings": stock_settings(row),
        "qty_list": sorted(stock_qty.names(row)),
        "stock_fields": list(STOCK_FIELDS),
    }


@app.get("/api/health")
async def health():
    return {"ok": True, "mode": engine.load_config().trading_mode, "bot": engine.status}


def deep_health() -> tuple[dict, bool]:
    """What a watcher needs: the loop is beating and every bot has ticked lately."""
    tasks = {1: _task, **{n: t for n, t in zip(bot_engines, _bot_tasks)}}
    rows = [deep_health_mod.bot_row(1, engine, tasks.get(1))]
    rows += [deep_health_mod.bot_row(n, eng, tasks.get(n)) for n, eng in bot_engines.items()]
    out = deep_health_mod.evaluate(
        market_open=market_is_open(engine._now()), tracer=stall_tracer.snapshot(), bots=rows
    )
    return out, out["ok"]


@app.get("/api/health/deep")
async def health_deep():
    body, ok = deep_health()
    return JSONResponse(body, status_code=200 if ok else 503)


async def _state(eng: StrategyEngine):
    return eng.snapshot()


@app.get("/api/state")
async def state():
    return await _state(engine)


@app.get("/api/research/state")
async def research_state():
    return await _state(_research())


def _chart_symbol(symbol: str | None) -> str | None:
    name = (symbol or "").strip().upper()
    if not name:
        return None
    if not is_nse_symbol(name):
        raise HTTPException(400, f"{symbol!r} is not an NSE trading symbol.")
    return name


MCX_NOTE_KEY = -17  # the MCX desk's candle notes (candle_why.live_key gives -(bot × 10), research -13)


def _note_key(eng: StrategyEngine) -> int:
    if isinstance(eng, McxEngine):
        return MCX_NOTE_KEY
    research = isinstance(eng, ResearchEngine)
    return candle_why.live_key(1 if research else eng.bot_id, research)


NOTE_LOOKBACK_SEC = 4 * 3600  # a saved note whose candle began this long before the chart's first candle is not read


def _with_saved_notes(eng, out) -> None:
    """The live chart's candles from before a deploy or restart keep the bot's notes: the desk's saved notes
    (candle_why.save_live) under the ones in memory, for the candles shown. Replays keep their own. Display only."""
    if getattr(eng, "is_backtest", False) or not isinstance(out, dict):
        return
    candles = out.get("candles")
    view = str(out.get("symbol") or "").upper()
    if not candles or not view:
        return
    first, last = int(candles[0]["time"]), int(candles[-1]["time"])
    memory = out.get("candle_notes") or []
    earliest = min((int(n.get("start") or 0) for n in memory), default=None)
    if earliest is not None and earliest <= first:
        return  # memory already covers every candle on the chart (no restart since then)
    key = _note_key(eng)
    saved = [n for n in candle_why.for_run(key, view, first - NOTE_LOOKBACK_SEC, last + 86_400) if (n.get("end") or 0) > first]
    if saved:
        out["candle_notes"] = candle_why.plain(candle_why.merged(saved, memory, first - NOTE_LOOKBACK_SEC, last + 86_400))


async def _chart(eng: StrategyEngine, limit: int = 240, symbol: str | None = None, interval: int | None = None):
    # The 5/15/30/60-minute views build their bars from more 1-minute candles.
    # `interval` draws the 1-minute tape in candles of that size (finer than the bot's own).
    # Off the event loop: building the chart must not hold up /api/state.
    def build():
        out = eng.chart_payload(max(30, min(int(limit), 2500)), _chart_symbol(symbol), interval)
        try:
            _with_saved_notes(eng, out)
        except Exception:  # noqa: BLE001 - display only
            logging.getLogger("sma.candlewhy").exception("reading the saved candle notes failed")
        return out

    return await asyncio.to_thread(build)


@app.get("/api/chart")
async def chart(limit: int = 240, symbol: str | None = None, interval: int | None = None):
    return await _chart(engine, limit, symbol, interval)


@app.get("/api/research/chart")
async def research_chart(limit: int = 240, symbol: str | None = None, interval: int | None = None):
    return await _chart(_research(), limit, symbol, interval)


async def _history(eng: StrategyEngine, symbol: str, start: str, end: str, interval: int = 1, run_id: int | None = None):
    """Past candles from Groww for the chart's From/To view. Read-only.

    `run_id` marks one replay run's trades; without it, the practice/real
    trades plus the latest replay run in the range.
    """
    if isinstance(eng, McxEngine):
        return await _mcx_history(eng, symbol, start, end, interval, run_id)
    try:
        # Candles come through the live desk's Groww client; the research desk
        # marks only its own trades on them.
        book = "RESEARCH" if isinstance(eng, ResearchEngine) else None
        bot = None if isinstance(eng, ResearchEngine) else eng.bot_id
        out = await load_history(_history_broker(), symbol, start, end, eng.load_config(), interval, run_id, book, bot)
    except HistoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # A backtest's own note on each closed candle (candle_why.py), saved with the run: the chart's hover line.
    candles = out.get("candles") if isinstance(out, dict) else None
    if run_id is not None and candles:
        first, last = int(candles[0]["time"]) - 86_400, int(candles[-1]["time"]) + 86_400
        out["candle_notes"] = await asyncio.to_thread(candle_why.for_run, run_id, symbol, first, last)
    elif candles:
        # A live desk's own notes for those days: saved ones (candle_why.save_live) and the ones still in memory.
        first, last = int(candles[0]["time"]), int(candles[-1]["time"])
        key = _note_key(eng)
        saved = await asyncio.to_thread(candle_why.for_run, key, symbol, first - 86_400, last + 86_400)
        memory = eng._candle_notes(symbol.upper(), candles)  # noqa: SLF001
        out["candle_notes"] = candle_why.merged(saved, memory, first - 86_400, last + 86_400)
    return out


async def _mcx_history(eng, symbol: str, start_text: str, end_text: str, interval: int, run_id: int | None) -> dict:
    """Past MCX candles for the chart's From / To view and a backtest run's day (mcx_replay.py's candles: Groww's
    MCX candles, or the simulated sessions a run without Groww played). Read-only."""
    import candle_history as ch

    try:
        if interval not in ch.INTERVALS:
            raise HistoryError(f"Candle size must be one of {', '.join(str(i) for i in ch.INTERVALS)} minutes.")
        now = dt.datetime.now(IST).replace(tzinfo=None, second=0, microsecond=0)
        name, first, last = ch.check_range(symbol, ch.parse_ist(start_text), ch.parse_ist(end_text, end_of_day=True), now)
        if not is_commodity(name):
            raise HistoryError(f"{name} is not an MCX commodity this desk knows.")
        cfg = eng.load_config()
        saved = await asyncio.to_thread(ch.run_settings, cfg, run_id)
        # A run's chart reads the kind of candles the run played (Groww's or simulated), never the other.
        kind = getattr(saved, "feed", None) if run_id is not None else None
        loader = mcx_replay.Market().begin(kind if kind in ("GROWW", "SIMULATOR") else None)
        warmup = ch.WARMUP_DAYS if interval <= 15 else 10
        frame = await loader.load(name, (first - dt.timedelta(days=warmup)).date(), last.date())
        if len(frame):
            frame = frame[frame["ts"] <= int(last.replace(tzinfo=IST).timestamp())].reset_index(drop=True)
        settings = ch.settings_for(saved, name)
        book = "MCX" if run_id is None else None
        out = await asyncio.to_thread(ch.build_payload, frame, name, first, last, settings, interval, run_id, book, None)
    except HistoryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    candles = out.get("candles") if isinstance(out, dict) else None
    if run_id is not None and candles:
        lo, hi = int(candles[0]["time"]) - 86_400, int(candles[-1]["time"]) + 86_400
        out["candle_notes"] = await asyncio.to_thread(candle_why.for_run, run_id, name, lo, hi)
    out["feed"] = loader.kind
    return out


@app.get("/api/history")
async def history(symbol: str, start: str, end: str, interval: int = 1, run_id: int | None = None):
    return await _history(engine, symbol, start, end, interval, run_id)


@app.get("/api/research/history")
async def research_history(symbol: str, start: str, end: str, interval: int = 1, run_id: int | None = None):
    return await _history(_research(), symbol, start, end, interval, run_id)


async def _get_config(eng: StrategyEngine):
    return _config_dict(eng.load_config())


@app.get("/api/config")
async def get_config():
    return await _get_config(engine)


@app.get("/api/research/config")
async def research_get_config():
    return await _get_config(_research())


class TradeSymbolUpdate(BaseModel):
    symbol: str
    armed: bool
    # Where the arm came from, shown as a chip on the Stocks panel. Information only.
    source: str | None = Field(default=None, max_length=40)
    # The practice wallet's auto quantity (paper_wallet.auto_qty): None follows the wallet's switch,
    # False keeps the stock's quantity as it is (the person typed their own in the Arm prompt).
    auto_qty: bool | None = None


class TradeSymbolCopy(BaseModel):
    """Copy stocks from one bot's Trade list onto another bot's. The source bot keeps them."""

    from_bot: Literal[1, 2, 3, 4, 5]
    to_bot: Literal[1, 2, 3, 4, 5]
    symbols: list[str] = Field(default_factory=list, max_length=MAX_TRADE_SYMBOLS)
    source: str | None = Field(default=None, max_length=40)


def _research() -> ResearchEngine:
    return research_engine


def _mcx() -> McxEngine:
    ensure_mcx_config()
    return mcx_engine


def _symbol_cap(eng: StrategyEngine) -> int:
    if isinstance(eng, McxEngine):
        return len(mcx_scan.SYMBOLS)
    return MAX_RESEARCH_SYMBOLS if isinstance(eng, ResearchEngine) else MAX_TRADE_SYMBOLS


def _reload(eng: StrategyEngine, payload: dict) -> None:
    """Point the engine at the row just saved; report its book (RESEARCH on that desk)."""
    cfg = eng.load_config()
    if "trading_mode" in payload:
        payload["trading_mode"] = cfg.trading_mode


def _open_symbols(eng: StrategyEngine | None = None) -> set[str]:
    eng = engine if eng is None else eng
    return {symbol for symbol, pos in eng.positions.items() if pos is not None}


def _commodity_only(eng: StrategyEngine, symbol: str) -> None:
    """The MCX desk takes MCX commodities only."""
    if isinstance(eng, McxEngine) and not is_commodity(symbol):
        raise HTTPException(400, f"{symbol} is not an MCX commodity this desk trades ({', '.join(mcx_scan.SYMBOLS)})")


async def _set_trade_symbol(eng: StrategyEngine, body: TradeSymbolUpdate):
    """Arm or disarm a stock without changing the chart on screen."""
    symbol = (body.symbol or "").upper().strip()
    if not is_nse_symbol(symbol):
        raise HTTPException(400, "Symbol must be an NSE trading symbol")
    _commodity_only(eng, symbol)
    with session_factory()() as db:
        row = db.get(BotConfig, eng.config_id)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        names = trade_names(row)
        source_update: dict[str, str | None] = {}
        if body.armed:
            if symbol not in names:
                cap = _symbol_cap(eng)
                if len(names) >= cap:
                    raise HTTPException(409, f"Trade is limited to {cap} stocks at once")
                if (row.trading_mode or "PAPER").upper() == "LIVE":
                    why = bots_mod.live_conflict(eng.bot_id, [symbol])
                    if why:
                        raise HTTPException(409, why)
                names.append(symbol)
                eng.hold_for_next_cross([symbol])
            if body.source:
                source_update[symbol] = body.source
        else:
            if symbol in _open_symbols(eng):
                raise HTTPException(409, f"Close {symbol} before taking it off the trade buttons")
            names = [name for name in names if name != symbol]
            source_update[symbol] = None
        newly = body.armed and symbol not in trade_names(row)
        paper = (row.trading_mode or "PAPER").upper() == "PAPER"
        row.trade_symbols = ",".join(names)
        row.trade_sources = apply_trade_sources(row, source_update, names)
        db.commit()
        db.refresh(row)
        payload = _config_dict(row)
        db.expunge(row)
    _reload(eng, payload)
    if newly and paper and body.auto_qty is not False and getattr(eng, "uses_wallet", False):
        sized = await _auto_size(eng, symbol)
        if sized is not None:
            payload = {**payload, "auto_qty": sized}
    return payload


async def _arm_price(symbol: str) -> float | None:
    """A last price for sizing an arm: the bots' own, else the desk's price lookup when it runs in this process."""
    found = news_prices([symbol]).get(symbol)
    if found:
        return found
    try:
        from app.services import news_lists  # the desk, when the terminal runs inside it
    except Exception:  # noqa: BLE001 - the terminal on its own
        return None
    try:
        return (await news_lists.prices([symbol])).get(symbol)
    except Exception:  # noqa: BLE001 - sized without a price is not sized
        logging.getLogger("sma.wallet").info("auto quantity: no price for %s", symbol)
        return None


async def _auto_size(eng: StrategyEngine, symbol: str) -> dict | None:
    """Set a stock just armed on a PAPER bot to the wallet's auto quantity. Arming never fails for it."""
    plan = paper_wallet.auto_plan()
    if plan is None:
        return None
    row = eng.load_config()
    if row is not None and stock_qty.typed(row, symbol):
        qty = stock_settings(row)[symbol]["qty"]
        return {"price": None, "pct": plan["pct"], "free": plan["free"], "qty": None,
                "note": f"{symbol} keeps its own quantity of {qty} (your quantity list)."}
    price = await _arm_price(symbol)
    qty = paper_wallet.qty_for(price, plan)
    out = {"price": price, "pct": plan["pct"], "free": plan["free"], "qty": qty or None}
    if not price:
        return {**out, "note": f"No price for {symbol} yet, so its quantity was not changed."}
    if qty < 1:
        return {**out, "note": f"{plan['pct']:g}% of the free balance does not buy one {symbol} share; quantity not changed."}
    try:
        await _put_stock_config(eng, symbol, StockConfigUpdate(qty=qty))
    except HTTPException as exc:
        return {**out, "qty": None, "note": f"Quantity not changed: {exc.detail}"}
    return {**out, "note": f"{symbol} quantity set to {qty} ({plan['pct']:g}% of the free balance at {price:,.2f})."}


@app.post("/api/trade-symbols")
async def set_trade_symbol(body: TradeSymbolUpdate):
    return await _set_trade_symbol(engine, body)


@app.post("/api/research/trade-symbols")
async def research_set_trade_symbol(body: TradeSymbolUpdate):
    return await _set_trade_symbol(_research(), body)


def _bot_engine_for(bot: int) -> StrategyEngine:
    return engine if bot == 1 else bot_engines[bot]


@app.post("/api/trade-symbols/copy")
async def copy_trade_symbols(body: TradeSymbolCopy):
    """Copy stocks onto another bot's Trade list. The source bot keeps them."""
    if body.from_bot not in (1, *EXTRA_BOTS) or body.to_bot not in (1, *EXTRA_BOTS):
        raise HTTPException(400, "Pick a bot between 1 and 4")
    if body.from_bot == body.to_bot:
        raise HTTPException(400, "Pick a different destination bot")
    wanted = [s.strip().upper() for s in body.symbols if is_nse_symbol((s or "").strip().upper())]
    wanted = [s for s in dict.fromkeys(wanted) if s]
    if not wanted:
        raise HTTPException(400, "No stocks to copy")
    src_eng = _bot_engine_for(body.from_bot)
    dst_eng = _bot_engine_for(body.to_bot)
    # In tests (and the first touch after a fresh DB) the extra bots' rows have not been
    # created yet; the live app does this at boot but tests ask ad-hoc. No-op otherwise.
    for bot in (body.from_bot, body.to_bot):
        if bot in EXTRA_BOTS:
            ensure_bot_config(bot)
    added: list[str] = []
    skipped: list[dict] = []
    with session_factory()() as db:
        src_row = db.get(BotConfig, src_eng.config_id)
        dst_row = db.get(BotConfig, dst_eng.config_id)
        if src_row is None or dst_row is None:
            raise HTTPException(500, "BotConfig missing")
        src_names = trade_names(src_row)
        on_source = [s for s in wanted if s in src_names]
        off_source = [s for s in wanted if s not in src_names]
        for name in off_source:
            skipped.append({"symbol": name, "why": f"not on bot {body.from_bot}'s Trade list"})
        dst_names = trade_names(dst_row)
        cap = _symbol_cap(dst_eng)
        source_label = (body.source or f"Copied from bot {body.from_bot}").strip() or f"Copied from bot {body.from_bot}"
        src_sources = trade_sources(src_row)
        source_update: dict[str, str | None] = {}
        is_live = (dst_row.trading_mode or "PAPER").upper() == "LIVE"
        for name in on_source:
            if name in dst_names:
                skipped.append({"symbol": name, "why": f"already on bot {body.to_bot}'s Trade list"})
                continue
            if len(dst_names) >= cap:
                skipped.append({"symbol": name, "why": f"bot {body.to_bot} is at its {cap} stock cap"})
                continue
            if is_live:
                why = bots_mod.live_conflict(dst_eng.bot_id, [name])
                if why:
                    skipped.append({"symbol": name, "why": why})
                    continue
            dst_names.append(name)
            added.append(name)
            # Keep each stock's own source note if any; else say which bot the copy came from.
            source_update[name] = src_sources.get(name) or source_label
        if added:
            dst_row.trade_symbols = ",".join(dst_names)
            dst_row.trade_sources = apply_trade_sources(dst_row, source_update, dst_names)
            db.commit()
            db.refresh(dst_row)
            dst_eng.hold_for_next_cross(added)
            payload = _config_dict(dst_row)
            db.expunge(dst_row)
        else:
            payload = _config_dict(dst_row)
            db.expunge(dst_row)
    if added:
        _reload(dst_eng, payload)
    return {"added": added, "skipped": skipped, "config": payload}


class SettingsCopy(BaseModel):
    """Copy one bot's strategy settings onto another bot (or the research desk)."""

    # bt1..bt5: that bot's Backtest copy of its settings (backtest_settings.py).
    from_desk: Literal["1", "2", "3", "4", "5", "research", "bt1", "bt2", "bt3", "bt4", "bt5"]
    to_desk: Literal["1", "2", "3", "4", "5", "research", "bt1", "bt2", "bt3", "bt4", "bt5"]
    # Also replace the destination's own per-stock settings with the source's.
    stock_settings: bool = False
    # The destination trades real money: the page asked first.
    confirm_live: bool = False


# Never copied: the row's identity, its Trade list, its PAPER/LIVE switch, the
# chart focus, bookkeeping, and the desk-wide switches kept on bot 1's row.
COPY_SKIP = frozenset({
    "id", "symbol", "trade_symbols", "trade_sources", "trading_mode", "bot_name", "stock_settings",
    "second_ticks", "trade_count_reset_id", "trade_count_reset_date", "max_trades_bumped",
    "all_bots_target", "all_bots_stop", "all_bots_squareoff",
    "all_bots_trail", "all_bots_trail_start", "all_bots_trail_keep", "all_bots_trail_start2", "all_bots_trail_keep2",
    "all_bots_unit", "all_bots_target_pct", "all_bots_stop_pct", "all_bots_trail_start_pct", "all_bots_trail_start2_pct",
    "all_bots_trail_mode", "all_bots_auto_loss",
    "all_bots_trail_from", "all_bots_trail_strong_at", "all_bots_trail_strong_rs", "all_bots_trail_strong_keep",
    "all_bots_tsl", "all_bots_tsl_unit", "all_bots_tsl_sl", "all_bots_tsl_step", "all_bots_tsl_move",
    "pnl_alert_profit", "pnl_alert_loss", "pnl_alert_telegram", "pnl_alert_call", "pnl_alert_basis",
    "news_entry_bot", "news_entry_impact", "news_entry_scope", "news_entry_max_age_min", "news_entry_max_day",
    "auto_start", "qty_list",
})


class BacktestDesk:
    """A bot's Backtest copy of its settings (backtest_settings.py), handed to the settings routes where they take a
    desk engine: they read `config_id`, `positions` (none: a copy never holds a trade) and `load_config`. Nothing
    trades on it."""

    def __init__(self, bot: int):
        self.bot = int(bot)
        self.bot_id = self.bot  # a Save that raises the trade cap lets a playing backtest of this bot go on too
        self.config_id = backtest_settings.row_id(self.bot)
        self.positions: dict = {}

    def load_config(self) -> BotConfig:
        backtest_settings.ensure(self.bot)
        backtest_settings.touched(self.bot)  # a Save just went through the ORM: replays read it at once
        live = config_row(backtest_settings.live_id(self.bot))
        return config_from(backtest_settings.overlay(self.bot, live))

    def release_trade_cap(self, new_max: int | None = None) -> bool:  # noqa: ARG002
        return False


def _desk_engine(desk: str) -> StrategyEngine:
    if isinstance(desk, str) and desk.startswith("bt") and backtest_settings.is_bot(desk[2:]):
        return BacktestDesk(int(desk[2:]))  # type: ignore[return-value]
    if desk == "mcx":
        return _mcx()
    if desk == "research":
        ensure_research_config()
        return _research()
    bot = int(desk)
    if bot in EXTRA_BOTS:
        ensure_bot_config(bot)
    return _bot_engine_for(bot)


@app.post("/api/bots/copy-settings")
async def copy_settings(body: SettingsCopy):
    """Replace one desk's strategy settings with another's. The Trade list, mode and name stay."""
    if body.from_desk == body.to_desk:
        raise HTTPException(400, "Pick a different bot to copy to")
    src_eng, dst_eng = _desk_engine(body.from_desk), _desk_engine(body.to_desk)
    with session_factory()() as db:
        src = db.get(BotConfig, src_eng.config_id)
        row = db.get(BotConfig, dst_eng.config_id)
        if src is None or row is None:
            raise HTTPException(500, "BotConfig missing")
        if (row.trading_mode or "PAPER").upper() == "LIVE" and not body.confirm_live:
            raise HTTPException(409, "That bot is LIVE: confirm before changing its settings")
        copied = [col.name for col in BotConfig.__table__.columns if col.name not in COPY_SKIP]
        own = stock_settings(src) if body.stock_settings else stock_settings(row)
        held = {symbol: pos.qty for symbol, pos in dst_eng.positions.items() if pos is not None}
        if any(qty != int(src.qty) for symbol, qty in held.items() if "qty" not in own.get(symbol, {})):
            raise HTTPException(409, "Close the open position before changing quantity")
        changed = [name for name in copied if getattr(row, name) != getattr(src, name)]
        for name in copied:
            setattr(row, name, getattr(src, name))
        if body.stock_settings:
            row.stock_settings = src.stock_settings or "{}"
        _check_settings(row)
        for symbol in own:
            _check_settings(_cfg_for(row, symbol), symbol)
        db.commit()
        db.refresh(row)
        payload = _config_dict(row)
        cap = int(row.max_trades_per_day)
        db.expunge(row)
    _reload(dst_eng, payload)
    if "max_trades_per_day" in changed:
        dst_eng.release_trade_cap(cap)
    return {"changed": changed, "config": payload}


# ---- Export / import settings (Settings → "Export / import settings") --------------------------------
# A JSON file of the desks' strategy settings, and optionally each stock's own settings, the Trade lists and
# the fast-mover card. The PAPER/LIVE switch, names and the desk-wide rows (COPY_SKIP) are never written by an
# import; values go through ConfigUpdate (bounds, choices) and the same checks as Save.
SETTINGS_FILE_KIND = "paltra-settings"
SETTINGS_FILE_VERSION = 1
SETTINGS_DESKS = ("1", "2", "3", "4", "5", "research")


def _desk_label(desk: str) -> str:
    if isinstance(desk, str) and desk.startswith("bt"):
        return f"Bot {desk[2:]} (backtest settings)"
    return "Research" if desk == "research" else f"Bot {desk}"


def _export_desk(desk: str) -> dict:
    eng = _desk_engine(desk)
    with session_factory()() as db:
        row = db.get(BotConfig, eng.config_id)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        payload = _config_dict(row)
        return {
            "name": getattr(row, "bot_name", None) or _desk_label(desk),
            "mode": (row.trading_mode or "PAPER").upper(),
            "settings": _strategy_fields(payload),
            "stock_settings": stock_settings(row),
            "trade_symbols": trade_names(row),
        }


@app.get("/api/settings/export")
async def export_settings(desks: str = "1,2,3,4,5,research", fast: bool = True):
    """Every chosen desk's strategy settings, each stock's own settings and Trade list, and the fast-mover card,
    as one JSON file. Read-only."""
    picked = [d.strip() for d in desks.split(",") if d.strip() in SETTINGS_DESKS]
    if not picked:
        raise HTTPException(400, "Pick at least one bot to export")
    out = {
        "kind": SETTINGS_FILE_KIND,
        "version": SETTINGS_FILE_VERSION,
        "exported_at": dt.datetime.now(IST).isoformat(timespec="seconds"),
        "server": server_role.role(),
        "app_version": server_role.app_version(),
        "desks": {d: await asyncio.to_thread(_export_desk, d) for d in dict.fromkeys(picked)},
    }
    if fast:
        from dataclasses import asdict

        out["fast_bot"] = asdict(fast_bot.load())
    return out


class SettingsImport(BaseModel):
    file: dict
    # Which desks of the file to write ("1"-"5", "research"); each onto the same desk here.
    desks: list[str] = Field(default_factory=list)
    stock_settings: bool = True
    # Add the file's stocks to each Trade list (never removes one); PAPER bots only.
    trade_lists: bool = False
    fast_bot: bool = False
    # A LIVE bot trades real money: the page asked first.
    confirm_live: bool = False


def _import_desk(desk: str, data: dict, body: SettingsImport, dry: bool = False) -> dict:
    eng = _desk_engine(desk)
    raw = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    allowed = set(ConfigUpdate.model_fields) - COPY_SKIP
    fields = {k: v for k, v in raw.items() if k in allowed}
    try:
        checked = ConfigUpdate(**fields).model_dump(exclude_unset=True)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(x) for x in first.get("loc", ()))
        raise HTTPException(400, f"{_desk_label(desk)}: {where} {first.get('msg', 'is not valid')}".strip()) from exc
    # The same clean-ups as Save (_put_config).
    if "square_off_time" in checked:
        _validate_hhmm(checked["square_off_time"])
    if "entry_cutoff_time" in checked:
        _validate_hhmm(checked["entry_cutoff_time"], "entry_cutoff_time")
    if "review_check_minutes" in checked:
        checked["review_check_minutes"] = _as_check_minutes_csv(checked["review_check_minutes"])
    if "small_exit_minutes" in checked:
        checked["small_exit_minutes"] = small_candles.clean_sizes(checked["small_exit_minutes"])
    if "small_exit_upper" in checked:
        checked["small_exit_upper"] = small_candles.clean_upper(checked["small_exit_upper"])
    notes: list[str] = []
    with session_factory()() as db:
        row = db.get(BotConfig, eng.config_id)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        live = (row.trading_mode or "PAPER").upper() == "LIVE"
        if live and not body.confirm_live:
            raise HTTPException(409, f"{_desk_label(desk)} is LIVE: confirm before changing its settings")
        own_in = data.get("stock_settings") if isinstance(data.get("stock_settings"), dict) else {}
        own = {str(k).upper(): v for k, v in own_in.items() if isinstance(v, dict)} if body.stock_settings else stock_settings(row)
        qty = int(checked.get("qty", row.qty))
        held = {symbol: pos.qty for symbol, pos in eng.positions.items() if pos is not None}
        if any(int(q) != qty for symbol, q in held.items() if "qty" not in own.get(symbol, {})):
            raise HTTPException(409, f"{_desk_label(desk)}: close the open position before changing quantity")
        changed = sorted(name for name, value in checked.items() if getattr(row, name) != value)
        for name, value in checked.items():
            setattr(row, name, value)
        if body.stock_settings:
            for symbol, values in own.items():
                if not is_nse_symbol(symbol):
                    raise HTTPException(400, f"{_desk_label(desk)}: {symbol} is not an NSE trading symbol")
                bad = sorted(k for k in values if k not in STOCK_FIELDS)
                if bad:
                    raise HTTPException(400, f"{_desk_label(desk)}: {symbol} has unknown settings {', '.join(bad[:5])}")
                probe = dict(values)
                if isinstance(probe.get("review_check_minutes"), str):
                    probe["review_check_minutes"] = [int(x) for x in probe["review_check_minutes"].split(",") if x.strip()]
                try:
                    ConfigUpdate(**probe)
                    if "review_check_minutes" in values:
                        values["review_check_minutes"] = _as_check_minutes_csv(probe["review_check_minutes"])
                    if "small_exit_minutes" in values:
                        values["small_exit_minutes"] = small_candles.clean_sizes(values["small_exit_minutes"])
                    if "small_exit_upper" in values:
                        values["small_exit_upper"] = small_candles.clean_upper(values["small_exit_upper"])
                except (ValidationError, ValueError, TypeError) as exc:
                    if not isinstance(exc, ValidationError):
                        raise HTTPException(400, f"{_desk_label(desk)}: {symbol} has a setting that is not valid") from exc
                    first = exc.errors()[0] if exc.errors() else {}
                    raise HTTPException(
                        400, f"{_desk_label(desk)}: {symbol} {'.'.join(str(x) for x in first.get('loc', ()))} {first.get('msg', '')}"
                    ) from exc
            if json.dumps(own, sort_keys=True) != json.dumps(stock_settings(row), sort_keys=True):
                changed.append("stock_settings")
            row.stock_settings = json.dumps(own)
        _check_settings(row)
        for symbol in stock_settings(row):
            _check_settings(_cfg_for(row, symbol), symbol)
        added: list[str] = []
        if body.trade_lists:
            if live:
                notes.append("Trade list not changed: the bot is LIVE (arm its stocks on the terminal)")
            else:
                names = trade_names(row)
                cap = _symbol_cap(eng)
                for symbol in data.get("trade_symbols") or []:
                    name = str(symbol or "").strip().upper()
                    if not is_nse_symbol(name) or name in names:
                        continue
                    if len(names) >= cap:
                        notes.append(f"Trade list full ({cap}): the rest were not added")
                        break
                    names.append(name)
                    added.append(name)
                if added:
                    row.trade_symbols = ",".join(names)
                    row.trade_sources = apply_trade_sources(row, {n: "Imported" for n in added}, names)
                    if not dry:
                        eng.hold_for_next_cross(added)
        if dry:
            db.rollback()
            return {"desk": desk, "changed": changed, "added": added, "notes": notes}
        db.commit()
        db.refresh(row)
        payload = _config_dict(row)
        cap_now = int(row.max_trades_per_day)
        db.expunge(row)
    _reload(eng, payload)
    if "max_trades_per_day" in changed:
        eng.release_trade_cap(cap_now)
    try:
        strategy_presets.remember(_preset_desk(eng), _strategy_fields(payload))
    except Exception:  # noqa: BLE001 - bookkeeping only
        logging.getLogger("sma.presets").exception("strategy history not written")
    return {"desk": desk, "changed": changed, "added": added, "notes": notes}


@app.post("/api/settings/import")
async def import_settings(body: SettingsImport):
    """Write a settings file from Export onto the chosen desks (and the fast-mover card). Each desk is checked
    first, so a bad value or an unconfirmed LIVE bot changes nothing. No order is placed."""
    if body.file.get("kind") != SETTINGS_FILE_KIND:
        raise HTTPException(400, "That is not a PalTra settings file (export one from Settings first)")
    desks_in = body.file.get("desks") if isinstance(body.file.get("desks"), dict) else {}
    picked = [d for d in dict.fromkeys(body.desks) if d in SETTINGS_DESKS and isinstance(desks_in.get(d), dict)]
    fast_in = body.file.get("fast_bot") if body.fast_bot and isinstance(body.file.get("fast_bot"), dict) else None
    if not picked and fast_in is None:
        raise HTTPException(400, "Nothing to import: tick a bot that is in the file")
    for desk in picked:  # LIVE first, before anything is written
        eng = _desk_engine(desk)
        cfg = eng.load_config()
        if (cfg.trading_mode or "PAPER").upper() == "LIVE" and not body.confirm_live:
            raise HTTPException(409, f"{_desk_label(desk)} is LIVE: confirm before changing its settings")
    if fast_in is not None and fast_in.get("on"):
        ensure_bot_config(fast_bot.TARGET_BOT)
        target = bot_engines[fast_bot.TARGET_BOT].load_config()
        if (target.trading_mode or "PAPER").upper() == "LIVE" and not body.confirm_live:
            raise HTTPException(
                409, f"Bot {fast_bot.TARGET_BOT} is LIVE: fast movers would place real Groww orders at its size. Confirm first."
            )
    fast_checked = None
    if fast_in is not None:
        allowed_fast = set(FastBotSettings.model_fields) - {"confirm_live"}
        try:
            fast_checked = FastBotSettings(**{k: v for k, v in fast_in.items() if k in allowed_fast})
        except ValidationError as exc:
            raise HTTPException(400, f"Fast movers: {exc.errors()[0].get('msg', 'not valid')}") from exc
    for desk in picked:  # every desk checked in full before any is written
        await asyncio.to_thread(_import_desk, desk, desks_in[desk], body, True)
    results = [await asyncio.to_thread(_import_desk, desk, desks_in[desk], body) for desk in picked]
    fast_done = None
    if fast_checked is not None:
        fast_bot.save(fast_checked.model_dump(exclude={"confirm_live"}, exclude_none=True))
        fast_done = True
    return {"desks": results, "fast_bot": fast_done}


async def _put_config(eng: StrategyEngine, body: ConfigUpdate):
    # The chart symbol can change while another stock stays open. Quantity is
    # shared, so an open book still blocks a size change. Raising the trade
    # cap must not be blocked by that check.
    with session_factory()() as db:
        row = db.get(BotConfig, eng.config_id)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        own = stock_settings(row)
        if (
            body.qty is not None
            and int(body.qty) != int(row.qty)
            and any(
                pos.qty != body.qty
                for symbol, pos in eng.positions.items()
                if "qty" not in own.get(symbol, {})
            )
        ):
            raise HTTPException(409, "Close the open position before changing quantity")
        data = body.model_dump(exclude_none=True)
        # sma_medium is the only nullable column that can be explicitly cleared to NULL;
        # exclude_none above would silently drop it, so re-insert when the client sent null.
        if "sma_medium" in body.model_fields_set and body.sma_medium is None:
            data["sma_medium"] = None
        if "symbol" in data:
            data["symbol"] = data["symbol"].upper().strip()
            if not is_nse_symbol(data["symbol"]):
                raise HTTPException(400, "Symbol must be an NSE trading symbol")
            _commodity_only(eng, data["symbol"])
        if "square_off_time" in data:
            _validate_hhmm(data["square_off_time"])
        if "entry_cutoff_time" in data:
            _validate_hhmm(data["entry_cutoff_time"], "entry_cutoff_time")
        if "review_check_minutes" in data:
            data["review_check_minutes"] = _as_check_minutes_csv(data["review_check_minutes"])
        if "small_exit_minutes" in data:
            data["small_exit_minutes"] = small_candles.clean_sizes(data["small_exit_minutes"])
        if "small_exit_upper" in data:
            data["small_exit_upper"] = small_candles.clean_upper(data["small_exit_upper"])
        if "sma_fast" in data and "sma_slow" in data and data["sma_fast"] >= data["sma_slow"]:
            raise HTTPException(400, "Fast SMA period must be shorter than the slow period")
        for key, value in data.items():
            setattr(row, key, value)
        if row.sma_fast >= row.sma_slow:
            raise HTTPException(400, "Fast SMA period must be shorter than the slow period")
        _check_sma_medium(row)
        if float(row.rsi_long_min) > float(row.rsi_long_max):
            raise HTTPException(400, "Buy RSI low must be at or below the buy RSI high")
        if float(row.rsi_short_min) > float(row.rsi_short_max):
            raise HTTPException(400, "Sell RSI low must be at or below the sell RSI high")
        _check_gap(row)
        for symbol in own:
            _check_settings(_cfg_for(row, symbol), symbol)
        db.commit()
        db.refresh(row)
        payload = _config_dict(row)
        cap = int(row.max_trades_per_day)
        changed_cap = "max_trades_per_day" in data
        db.expunge(row)
    _reload(eng, payload)
    if changed_cap:
        eng.release_trade_cap(cap)
        # A replay of this bot halted on the same cap resumes from the same Save.
        session = (
            replays.get(mcx_replay.BOT) if eng is mcx_engine
            else replays.get(getattr(eng, "bot_id", 0)) if eng is not research_engine else None
        )
        if session is not None and session.engine is not None:
            session.engine.release_trade_cap(cap)
    # "What was it before?": every Save keeps the strategy fields in the desk's history (strategy_presets.py).
    try:
        strategy_presets.remember(_preset_desk(eng), _strategy_fields(payload))
    except Exception:  # noqa: BLE001 - bookkeeping only; a failed snapshot never fails the save
        logging.getLogger("sma.presets").exception("strategy history not written")
    return payload


def _preset_desk(eng: StrategyEngine) -> str:
    if isinstance(eng, BacktestDesk):
        return f"bt{eng.bot}"
    if eng is mcx_engine:
        return "mcx"
    return "research" if eng is research_engine else str(getattr(eng, "bot_id", 1) or 1)


def _strategy_fields(settings: dict) -> dict:
    return strategy_presets.strategy_only(settings, set(ConfigUpdate.model_fields), COPY_SKIP)


class PresetBody(BaseModel):
    name: str
    desk: str = "1"
    settings: dict


@app.get("/api/config/presets")
async def get_presets(desk: str = "1"):
    """Saved strategies (every desk) and this desk's history of saves, newest first."""
    return strategy_presets.listing(desk)


@app.post("/api/config/presets")
async def post_preset(body: PresetBody):
    """Save the strategy fields sent as a named preset. Loading one is done in the form; Save then applies it."""
    settings = _strategy_fields(body.settings)
    if not settings:
        raise HTTPException(400, "Nothing to save: send the strategy settings")
    if not body.name.strip():
        raise HTTPException(400, "Give the preset a name")
    return strategy_presets.save_preset(body.name, body.desk, settings)


@app.delete("/api/config/presets/{pid}")
async def delete_preset(pid: int, desk: str = "1"):
    return strategy_presets.delete_preset(pid, desk)


class ResetBody(BaseModel):
    # The bot trades real money: the page asked first.
    confirm_live: bool = False
    # Also drop every stock's own settings, so each follows the defaults too.
    stock_settings: bool = False


def strategy_defaults() -> dict:
    """Every strategy field (the update fields minus COPY_SKIP) at its BotConfig column default."""
    out: dict = {}
    for name in ConfigUpdate.model_fields:
        if name in COPY_SKIP:
            continue
        column = BotConfig.__table__.columns.get(name)
        if column is None:
            continue
        arg = getattr(column.default, "arg", None)
        out[name] = None if column.default is None or callable(arg) else arg
    return out


async def _reset_config(eng: StrategyEngine, body: ResetBody) -> dict:
    """Put the desk's strategy settings back to the defaults, the way Copy settings replaces them.

    The Trade list, mode, name, per-stock settings (unless asked) and the all-bots rows stay.
    """
    defaults = strategy_defaults()
    with session_factory()() as db:
        row = db.get(BotConfig, eng.config_id)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        if (row.trading_mode or "PAPER").upper() == "LIVE" and not body.confirm_live:
            raise HTTPException(409, "That bot is LIVE: confirm before resetting its settings")
        own = {} if body.stock_settings else stock_settings(row)
        held = {symbol: pos.qty for symbol, pos in eng.positions.items() if pos is not None}
        if any(int(qty) != int(defaults["qty"]) for symbol, qty in held.items() if "qty" not in own.get(symbol, {})):
            raise HTTPException(409, "Close the open position before changing quantity")
        changed = sorted(name for name, value in defaults.items() if getattr(row, name) != value)
        for name, value in defaults.items():
            setattr(row, name, value)
        if body.stock_settings:
            row.stock_settings = "{}"
            changed.append("stock_settings")
        _check_settings(row)
        for symbol in own:
            _check_settings(_cfg_for(row, symbol), symbol)
        db.commit()
        db.refresh(row)
        payload = _config_dict(row)
        cap = int(row.max_trades_per_day)
        db.expunge(row)
    _reload(eng, payload)
    if "max_trades_per_day" in changed:
        eng.release_trade_cap(cap)
    try:
        strategy_presets.remember(_preset_desk(eng), _strategy_fields(payload))
    except Exception:  # noqa: BLE001 - bookkeeping only
        logging.getLogger("sma.presets").exception("strategy history not written")
    return {"changed": changed, "config": payload}


@app.get("/api/config/defaults")
async def get_config_defaults():
    """The default value of every strategy field, as "Reset to defaults" sets them."""
    return strategy_defaults()


@app.post("/api/config/reset")
async def reset_config(body: ResetBody):
    return await _reset_config(engine, body)


@app.post("/api/research/config/reset")
async def research_reset_config(body: ResetBody):
    # Like Copy settings: the research row (id 2) is created first if the desk has not been opened yet.
    return await _reset_config(_desk_engine("research"), body)


@app.put("/api/config")
async def put_config(body: ConfigUpdate):
    return await _put_config(engine, body)


@app.put("/api/research/config")
async def research_put_config(body: ConfigUpdate):
    return await _put_config(_research(), body)


def _check_sma_medium(cfg) -> None:
    med = getattr(cfg, "sma_medium", None)
    if med is None:
        return
    fast, slow = int(cfg.sma_fast), int(cfg.sma_slow)
    if not (fast < int(med) < slow):
        raise HTTPException(400, f"Medium SMA period ({med}) must be between fast ({fast}) and slow ({slow})")


def _check_settings(cfg: BotConfig, symbol: str = "") -> None:
    """The same consistency checks as Save, on one stock's settings."""
    who = f"{symbol}: " if symbol else ""
    if int(cfg.sma_fast) >= int(cfg.sma_slow):
        raise HTTPException(400, f"{who}Fast SMA period must be shorter than the slow period")
    _check_sma_medium(cfg)
    if float(cfg.rsi_long_min) > float(cfg.rsi_long_max):
        raise HTTPException(400, f"{who}Buy RSI low must be at or below the buy RSI high")
    if float(cfg.rsi_short_min) > float(cfg.rsi_short_max):
        raise HTTPException(400, f"{who}Sell RSI low must be at or below the sell RSI high")
    _check_gap(cfg, who)


_GAP_DEFAULTS = {"gap_long_min": 0.02, "gap_long_max": 0.5, "gap_short_min": -0.5, "gap_short_max": -0.02}


def _gap_value(row, key: str) -> float:
    value = getattr(row, key, None)
    return _GAP_DEFAULTS[key] if value is None else float(value)


def _gap_dict(row) -> dict:
    """The SMA gap range filter. 0 and negative numbers are real settings."""
    return {
        "use_gap_long": bool(getattr(row, "use_gap_long", False)),
        "use_gap_short": bool(getattr(row, "use_gap_short", False)),
        **{key: _gap_value(row, key) for key in _GAP_DEFAULTS},
        "use_gap_mode": bool(getattr(row, "use_gap_mode", False)),
        **{key: gap_mode.setting(row, key) for key in gap_mode.DEFAULTS},
        "gap_entry_delay_min": int(gap_mode.setting(row, "gap_entry_delay_min")),
        "gap_entry_window_min": int(gap_mode.setting(row, "gap_entry_window_min")),
        "gap_fade_min_candles": int(gap_mode.setting(row, "gap_fade_min_candles")),
        "gap_fade_confirm_sma": bool(getattr(row, "gap_fade_confirm_sma", False)),
        "gap_fade_intrabar": bool(getattr(row, "gap_fade_intrabar", False)),
        "gap_fade_minute": bool(getattr(row, "gap_fade_minute", False)),
        "flip_orders": bool(getattr(row, "flip_orders", False)),
        "cross_exit": getattr(row, "cross_exit", None) is not False,
        "late_entry_min": late_entry.window_min(row),
        "join_trend": join_trend.enabled(row),
        "always_in": always_in.enabled(row),
        "always_in_reverse": bool(getattr(row, "always_in_reverse", False)),
        "join_after_min": join_trend.after_min(row),
        "counter_exit_count": counter_candles.exit_count(row),
        "counter_entry": counter_candles.entry_on(row),
        "counter_rule": counter_candles.rule(row),
        "counter_need_fast": counter_candles.need_fast(row),
        "counter_min_body": counter_candles.min_body(row),
        "counter_reenter": bool(getattr(row, "counter_reenter", False)),
        "counter_reenter_max": counter_candles.reenter_max(row),
        "use_ema": ema_filter.entry_on(row),
        "ema_exit": ema_filter.exit_on(row),
        "ema_fast": ema_filter.lengths(row)[0],
        "ema_slow": ema_filter.lengths(row)[1],
        "use_macd": macd.entry_on(row),
        "macd_exit": macd.exit_on(row),
        "macd_fast": macd.lengths(row)[0],
        "macd_slow": macd.lengths(row)[1],
        "macd_signal": macd.lengths(row)[2],
        "use_macd_grow": macd.grow_on(row),
        "macd_grow_candles": macd.grow_candles(row),
        "macd_shrink_exit": macd.shrink_on(row),
        "macd_shrink_candles": macd.shrink_candles(row),
        "ind_entry": ",".join(indicator_lib.entry_keys(row)),
        "ind_exit": ",".join(indicator_lib.exit_keys(row)),
        "pc_entry": pattern_check.entry_on(row),
        "pc_exit": pattern_check.exit_on(row),
        "pc_minutes": int(getattr(row, "pc_minutes", 0) or 0),
        "pc_set": pattern_check.pattern_set(row),
        "pc_within": pattern_check.within(row),
        "triple_exit": bool(getattr(row, "triple_exit", False)),
        "use_cvd": cum_delta.entry_on(row),
        "cvd_lookback": cum_delta.lookback(row),
        "cvd_div_exit": cum_delta.exit_on(row),
        "cvd_div_lookback": cum_delta.div_lookback(row),
        "reverse_on_exit": ",".join(k for k in reverse_exit.KEYS if k in reverse_exit.keys(row)),
        "reverse_colour_exit": reverse_exit.colour_exit_on(row),
        "reverse_settings": reverse_exit.own_settings(row),
        "exit_join": "AND" if str(getattr(row, "exit_join", "") or "OR").upper() == "AND" else "OR",
        "exit_group": ",".join(exit_join_mod.group(row)),
        "exit_need": int(getattr(row, "exit_need", 0) or 0),
        "exit_within": exit_join_mod.within(row),
        "ha_colours": heikin_ashi.on(row),
        "ha_scope": heikin_ashi.scope(row),
        "use_supertrend": supertrend.entry_on(row),
        "use_level": bool(getattr(row, "use_level", False)),
        "use_fresh": fresh_entry.on(row),
        "fresh_rvol": fresh_entry.min_rvol(row),
        "use_sideways": sideways_check.on(row),
        "sideways_candles": sideways_check.candles(row),
        "sideways_eff": sideways_check.min_eff(row),
        "sideways_atr": sideways_check.min_atr(row),
        "use_room": room_check.on(row),
        "room_min_atr": room_check.min_atr(row),
        "room_min_rr": room_check.min_rr(row),
        "room_levels": room_check.clean_levels(getattr(row, "room_levels", None)),
        "room_swing_candles": room_check.swing_candles(row),
        "room_wait_min": int(getattr(row, "room_wait_min", room_check.DEFAULT_WAIT) or 0),
        "use_fib": fibonacci.check_on(row),
        "fib_zone_from": fibonacci.zone(row)[0],
        "fib_zone_to": fibonacci.zone(row)[1],
        "fib_lookback": fibonacci.lookback(row),
        "fib_min_swing_pct": fibonacci.min_swing(row),
        "fib_pull": fibonacci.pull_on(row),
        "fib_pull_level": fibonacci.pull_level(row),
        "fib_pull_candles": fibonacci.pull_candles(row),
        "fib_target": fibonacci.target_on(row),
        "fib_target_ext": fibonacci.target_ext(row),
        "use_high52": high52.on(row),
        "high52_side": high52.side_of(row),
        "high52_pct": high52.pct_of(row),
        "level_line": level_check.line_of(row),
        "use_index": index_check.on(row),
        "index_rule": index_check.rule(row),
        "st_exit": supertrend.exit_on(row),
        "st_period": supertrend.settings(row)[0],
        "st_mult": supertrend.settings(row)[1],
        "tall_pullback": tall_pb.on(row),
        "tall_atr_mult": tall_pb.mult(row),
        "tall_expiry_candles": tall_pb.expiry(row),
        "extreme_entry": extreme_mod.on(row),
        "extreme_anchor": extreme_mod.anchor(row),
        "extreme_invalid_pct": extreme_mod.invalid_pct(row),
        "extreme_expiry_candles": extreme_mod.expiry(row),
        "extreme_cancel_on_cross": extreme_mod.cancel_on_cross(row),
        "entry_candle_confirm": entry_candle_mod.on(row),
        "entry_candle_pct": entry_candle_mod.margin_pct(row),
        "entry_candle_max": entry_candle_mod.max_candles(row),
        "handoff_candle": handoff_candle_mod.mode(row),
        "slope_exit": slope_mod.on(row),
        "slope_lookback": slope_mod.lookback(row),
        "slope_bend_pct": slope_mod.bend_pct(row),
        "slope_turn": slope_mod.turn_on(row),
        "slope_turn_pct": slope_mod.turn_pct(row),
        "vturn_exit": slope_mod.vturn_on(row),
        "turn_alert": bool(getattr(row, "turn_alert", False)),
        "turn_entry": bool(getattr(row, "turn_entry", False)),
        "uturn_on": turn_entry_mod.u_on(row),
        "turn_toward_cross": turn_entry_mod.toward_on(row),
        "turn_exit_candle": turn_entry_mod.exit_candle_on(row),
        "turn_colour_exit": turn_entry_mod.colour_exit_on(row),
        "uturn_run": turn_entry_mod.u_run(row),
        "uturn_min_pct": turn_entry_mod.u_min(row),
        "turn_gap_on": turn_entry_mod.gap_on(row),
        "turn_gap_long_min": turn_entry_mod.gap_range(row)["LONG"][0],
        "turn_gap_long_max": turn_entry_mod.gap_range(row)["LONG"][1],
        "turn_gap_short_min": turn_entry_mod.gap_range(row)["SHORT"][0],
        "turn_gap_short_max": turn_entry_mod.gap_range(row)["SHORT"][1],
        "live_sma_check": live_sma_mod.on(row),
        "live_sma_min_gap": live_sma_mod.min_gap(row),
        "day_target": day_target_mod.on(row),
        "day_target_min_pct": day_target_mod.min_pct(row),
        "day_target_early_pct": day_target_mod.early_pct(row),
        "day_target_skip_min": day_target_mod.skip_min(row),
        "target_net": target_net_mod.on(row),
        "target_net_keep": target_net_mod.keep(row),
        "target_net_keep2": target_net_mod.keep2(row),
        "target_net_at2": target_net_mod.at2(row),
        "target_net_start": target_net_mod.start(row),
        "target_net_start_pct": target_net_mod.start_pct(row),
        "target_net_start_rs": target_net_mod.start_rs(row),
        "target_net_start_atr": target_net_mod.start_atr(row),
        "trade_loss_rs": trade_loss_mod.limit(row),
        "stock_day_net": bool(getattr(row, "stock_day_net", False)),
        "stock_day_net_start": float(getattr(row, "stock_day_net_start", 0) or 0),
        "stock_day_net_keep": float(getattr(row, "stock_day_net_keep", 70) or 70),
        "stock_day_net_start2": float(getattr(row, "stock_day_net_start2", 0) or 0),
        "stock_day_net_keep2": float(getattr(row, "stock_day_net_keep2", 75) or 75),
        "stock_day_loss": stock_day_net_mod.loss(row),
        "day_extreme_guard": day_extreme_mod.on(row),
        "day_extreme_pct": day_extreme_mod.near_pct(row),
        "day_extreme_pull_pct": day_extreme_mod.pull_pct(row),
        "day_extreme_candles": day_extreme_mod.candles(row),
        "vturn_move_pct": slope_mod.vturn_move_pct(row),
        "vturn_turn_pct": slope_mod.vturn_turn_pct(row),
        "vturn_within": slope_mod.vturn_within(row),
        "vturn_handoff": bool(getattr(row, "vturn_handoff", False)),
        "stop_handoff": stop_handoff_mod.choice(row),
        "stop_handoff_loss": stop_handoff_mod.loss_only(row),
        "handoff_now": recovery_mod.handoff_now_on(row),
        "auto_start": bool(getattr(row, "auto_start", False)),
        "pivot_target": pivots.target_mode(row),
        "pressure_exit": pressure_exit_mod.on(row),
        "pressure_exit_pct": pressure_exit_mod.pct(row),
        "pressure_over_counter": bool(getattr(row, "pressure_over_counter", False)),
        "pressure_exit_any": bool(getattr(row, "pressure_exit_any", False)),
        "pressure_exit_all": bool(getattr(row, "pressure_exit_all", False)),
        "pressure_exit_flow": pressure_exit_mod.exit_flow_pct(row),
        "pressure_exit_flow_window": pressure_exit_mod.exit_flow_window(row),
        "pressure_entry": pressure_exit_mod.entry_mode(row),
        "pressure_entry_pct": pressure_exit_mod.entry_pct(row),
        "pressure_flip": pressure_exit_mod.flip_on(row),
        "pressure_flip_pct": pressure_exit_mod.flip_pct(row),
        "pressure_flip_flow": pressure_exit_mod.flip_flow_pct(row),
        "flow_exit": flow_exit_mod.on(row),
        "flow_exit_pct": flow_exit_mod.pct(row),
        "flow_exit_window": flow_exit_mod.window(row),
        "flow_exit_loss": flow_exit_mod.loss_only(row),
        "flow_exit_streak": flow_exit_mod.streak(row),
        "flow_exit_book": flow_exit_mod.book_agree(row),
        "flow_exit_mode": flow_exit_mod.mode(row),
        "og_entry_exec": order_gate_mod.entry_exec(row),
        "og_entry_exec_pct": order_gate_mod.entry_exec_pct(row),
        "og_entry_wait": order_gate_mod.entry_wait(row),
        "og_entry_wait_pct": order_gate_mod.entry_wait_pct(row),
        "og_entry_wait_missing_pass": order_gate_mod.wait_missing_pass(row),
        "og_exit_exec": order_gate_mod.exit_exec(row),
        "og_exit_exec_pct": order_gate_mod.exit_exec_pct(row),
        "og_exit_wait": order_gate_mod.exit_wait(row),
        "og_exit_wait_pct": order_gate_mod.exit_wait_pct(row),
        "flow_entry": flow_exit_mod.entry_on(row),
        "flow_entry_pct": flow_exit_mod.entry_pct(row),
        "flow_entry_window": flow_exit_mod.entry_window(row),
        "flow_trigger": flow_exit_mod.trigger_on(row),
        "flow_trigger_pct": flow_exit_mod.trigger_pct(row),
        "flow_trigger_window": flow_exit_mod.trigger_window(row),
        "flow_trigger_book": flow_exit_mod.trigger_book(row),
        "stop_plan": stop_plan_mod.on(row),
        "plan_be_r": stop_plan_mod.be_r(row),
        "plan_trail_r": stop_plan_mod.trail_r(row),
        "decel_exit": decel_mod.on(row),
        **{f"decel_{key}": value for key, value in decel_mod.settings(row).items()},
        "slow_sma_exit": recovery_mod.slow_exit_on(row),
        "recovery_hold": recovery_mod.on(row),
        "recovery_tolerance_pct": recovery_mod.tolerance_pct(row),
        "recovery_emergency_mult": recovery_mod.emergency_mult(row),
        "recovery_atr_mult": recovery_mod.atr_mult(row),
        "recovery_max_candles": recovery_mod.max_candles(row),
        "recovery_handoff": recovery_mod.handoff_on(row),
        "recovery_sma_target": recovery_mod.sma_target_on(row),
        **open_lock.settings(row),
        **group_loss.settings(row),
        "breakout_handoff": breakout_mod.on(row),
        "breakout_atr_mult": breakout_mod.atr_mult(row),
        "breakout_gap_pct": breakout_mod.gap_pct(row),
        "breakout_volume_mult": breakout_mod.volume_mult(row),
        "breakout_rule": breakout_mod.rule(row),
        "breakout_cut": breakout_mod.cut(row),
        "breakout_trend_checks": ",".join(f"{k}:{v}" for k, v in breakout_mod.trend_rules(row).items()),
        "breakout_trend_need": breakout_mod.trend_need(row),
        "breakout_when": breakout_mod.when(row),
        "breakout_min_profit_pct": breakout_mod.min_profit_pct(row),
        "breakout_min_profit_rs": breakout_mod.min_profit_rs(row),
        "chop_losses": recovery_mod.chop_losses(row),
        "fade_unarm": fade_unarm.on(row),
        "fade_unarm_rule": fade_unarm.rule(row),
        "fade_unarm_min": fade_unarm.after_min(row),
        "tq_entry": trend_trade.entry_on(row),
        "tq_entry_score": trend_trade.entry_score(row),
        "tq_entry_phase": trend_trade.entry_phase(row),
        "tq_only": trend_trade.only_trend(row),
        "tq_exit": trend_trade.exit_on(row),
        "tq_exit_score": trend_trade.exit_score(row),
        "tq_exit_phase": trend_trade.exit_phase(row),
        "tq_all": trend_trade.every_stock(row),
        "tq_skip_doji": trend_trade.skip_doji(row),
        "tq_doji_pct": trend_trade.doji_pct(row),
        "stack_entry": stack_entry_mod.enabled(row),
        "stack_widen": stack_entry_mod.widen_need(row),
        "stack_third": int(getattr(row, "stack_third", None) or stack_entry_mod.THIRD_DEFAULT),
        "stack_min_gap": stack_entry_mod.min_gap(row),
        "stack_only": bool(getattr(row, "stack_only", False)),
        "stack_fresh": bool(getattr(row, "stack_fresh", False)),
        "stack_fresh_candles": int(getattr(row, "stack_fresh_candles", None) or stack_entry_mod.FRESH_DEFAULT),
        "stack_pairs": stack_entry_mod.pairs(row),
        "arm_entry": arm_entry_mod.enabled(row),
        "arm_entry_wait_min": arm_entry_mod.wait_min(row),
        "setup_entry": setups_mod.clean(getattr(row, "setup_entry", "") or ""),
        "setup_only": bool(getattr(row, "setup_only", False)),
        "setup_side": setups_mod.side_rule(row),
        "setup_trend": setups_mod.with_trend(row),
        "setup_vol_mult": setups_mod.vol_mult(row),
        "setup_orb_minutes": setups_mod.orb_minutes(row),
        "setup_break_candles": setups_mod.break_candles(row),
        "setup_squeeze_candles": setups_mod.squeeze_candles(row),
        "time_stop_candles": loss_guard.time_candles(row),
        "own_exit": own_exit.on(row),
        "own_exit_replace": getattr(row, "own_exit_replace", True) is not False,
        "own_exit_profile": own_exit.as_text(getattr(row, "own_exit_profile", "")),
        "time_stop_atr": loss_guard.time_atr(row),
        "loss_streak_max": loss_guard.streak_max(row),
        "loss_streak_pause_min": loss_guard.pause_minutes(row),
        "split_qty": split_qty_mod.mode(row),
        "split_qty_own": split_qty_mod.own_qty(row),
        "split_qty_days": split_qty_mod.days(row),
        "use_stretch": whipsaw_guard.stretch_on(row),
        "stretch_line": whipsaw_guard.stretch_line(row),
        "stretch_max_atr": whipsaw_guard.stretch_max(row),
        "fail_exit": whipsaw_guard.fail_on(row),
        "fail_level": whipsaw_guard.fail_level(row),
        "fail_candles": whipsaw_guard.fail_candles(row),
        "fail_buffer_atr": whipsaw_guard.fail_buffer(row),
        "peak_guard": whipsaw_guard.peak_on(row),
        "peak_min_atr": whipsaw_guard.peak_min(row),
        "peak_climax_atr": whipsaw_guard.peak_climax(row),
        "peak_stretch_atr": whipsaw_guard.peak_stretch(row),
        "peak_keep": whipsaw_guard.peak_keep(row),
        "use_or_volume": bool(getattr(row, "use_or_volume", False)),
        "use_or_vwap": bool(getattr(row, "use_or_vwap", False)),
        "use_or_spread": bool(getattr(row, "use_or_spread", False)),
        "use_or_break": bool(getattr(row, "use_or_break", False)),
        "or_volume_ratio": opening_range.ratio(row),
        "or_spread_pct": opening_range.spread_pct(row),
        "candle_minutes": int(getattr(row, "candle_minutes", None) or 1),
        "exit_candle_minutes": exit_candle.minutes(row),
        "small_exit_minutes": ",".join(str(s) for s in small_candles.sizes(row)),
        "small_exit_cross": small_candles.cross_on(row),
        "small_exit_slope": small_candles.slope_on(row),
        "small_exit_counter": small_candles.counter(row),
        "small_exit_loss_pct": small_candles.loss_pct(row),
        "small_exit_agree": small_candles.agree(row),
        "small_exit_when": small_candles.when(row),
        "small_exit_giveback": small_candles.giveback(row),
        "small_exit_upper": ",".join(str(s) for s in small_candles.upper_sizes(row)),
        "small_exit_upper_must": small_candles.upper_must(row),
        "sc_minutes": ",".join(str(s) for s in small_colour.sizes(row)),
        "sc_count": small_colour.count(row),
        "sc_join": small_colour.join(row),
        "sc_need": small_colour.need(row),
        "sc_entry": small_colour.entry_on(row),
        "sc_confirm": small_colour.confirm_on(row),
        "slope_minutes": slope_mod.minutes(row),
        **{key: candle_patterns.setting(row, key) for key in candle_patterns.DEFAULTS},
        **{key: nth_candle.setting(row, key) for key in nth_candle.DEFAULTS},
        "review_on": review.review_on(row),
        "review_gap_pct": review.gap_band(row),
        "review_cooldown_min": int(review.cooldown(row).total_seconds() // 60),
        "review_check_minutes": review.check_minutes_list(row),
        "review_check_mode": review.check_mode(row),
        "review_default_answer": review.default_answer(row),
        "review_conditions": ",".join(review.conditions(row)),
        "review_join": review.join(row),
        "review_slope_candles": review.slope_candles(row),
        "review_slope_flat": review.slope_flat(row),
        "review_steep_pct": review.steep_pct(row),
    }


def _check_gap(cfg, who: str = "") -> None:
    if _gap_value(cfg, "gap_long_min") > _gap_value(cfg, "gap_long_max"):
        raise HTTPException(400, f"{who}Buy SMA gap min must be at or below the buy max")
    if _gap_value(cfg, "gap_short_min") > _gap_value(cfg, "gap_short_max"):
        raise HTTPException(400, f"{who}Sell SMA gap min must be at or below the sell max")
    problem = gap_mode.check(cfg)
    if problem:
        raise HTTPException(400, f"{who}{problem}")


class StockConfigUpdate(ConfigUpdate):
    """One stock's strategy settings. Account-wide fields are refused."""


async def _get_stock_config(eng: StrategyEngine, symbol: str):
    """This stock's settings as the bot will use them, and which are its own."""
    name = _stock_name(symbol)
    row = eng.load_config()
    return {**_config_dict(_cfg_for(row, name)), "symbol": name, "own": stock_settings(row).get(name, {})}


@app.get("/api/config/stock/{symbol}")
async def get_stock_config(symbol: str):
    return await _get_stock_config(engine, symbol)


@app.get("/api/research/config/stock/{symbol}")
async def research_get_stock_config(symbol: str):
    return await _get_stock_config(_research(), symbol)


async def _put_stock_config(eng: StrategyEngine, symbol: str, body: StockConfigUpdate):
    """Set this stock's own strategy settings.

    A value equal to the shared setting is not stored, so the stock keeps
    following the shared value when that changes later.
    """
    name = _stock_name(symbol)
    data = body.model_dump(exclude_none=True)
    # sma_medium can be explicitly cleared to NULL; re-insert when the client sent null.
    if "sma_medium" in body.model_fields_set and body.sma_medium is None:
        data["sma_medium"] = None
    data.pop("symbol", None)
    shared_only = sorted(k for k in data if k not in STOCK_FIELDS)
    if shared_only:
        raise HTTPException(
            400, f"{', '.join(shared_only)} apply to every stock. Change them with All stocks selected."
        )
    with session_factory()() as db:
        row = db.get(BotConfig, eng.config_id)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        everything = stock_settings(row)
        own = dict(everything.get(name, {}))
        if "review_check_minutes" in data:
            data["review_check_minutes"] = _as_check_minutes_csv(data["review_check_minutes"])
        if "small_exit_minutes" in data:
            data["small_exit_minutes"] = small_candles.clean_sizes(data["small_exit_minutes"])
        if "small_exit_upper" in data:
            data["small_exit_upper"] = small_candles.clean_upper(data["small_exit_upper"])
        for key, value in data.items():
            if value == getattr(row, key) and not (key == "qty" and own.get("qty") == value and name in stock_qty.names(row)):
                own.pop(key, None)
            else:
                own[key] = value
        pos = eng.positions.get(name)
        new_qty = int(own.get("qty", row.qty))
        if pos is not None and int(pos.qty) != new_qty:
            raise HTTPException(409, f"Close the open {name} position before changing its quantity")
        if own:
            everything[name] = own
        else:
            everything.pop(name, None)
        row.stock_settings = json.dumps(everything)
        _check_settings(_cfg_for(row, name), name)
        db.commit()
        db.refresh(row)
        payload = {**_config_dict(_cfg_for(row, name)), "symbol": name, "own": own}
        db.expunge(row)
    _reload(eng, payload)
    return payload


@app.put("/api/config/stock/{symbol}")
async def put_stock_config(symbol: str, body: StockConfigUpdate):
    return await _put_stock_config(engine, symbol, body)


@app.put("/api/research/config/stock/{symbol}")
async def research_put_stock_config(symbol: str, body: StockConfigUpdate):
    return await _put_stock_config(_research(), symbol, body)


async def _reset_stock_config(eng: StrategyEngine, symbol: str):
    """Drop this stock's own settings. It follows the shared ones again."""
    name = _stock_name(symbol)
    with session_factory()() as db:
        row = db.get(BotConfig, eng.config_id)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        everything = stock_settings(row)
        own = everything.pop(name, {})
        pos = eng.positions.get(name)
        if pos is not None and "qty" in own and int(pos.qty) != int(row.qty):
            raise HTTPException(409, f"Close the open {name} position before changing its quantity")
        row.stock_settings = json.dumps(everything)
        db.commit()
        db.refresh(row)
        payload = {**_config_dict(_cfg_for(row, name)), "symbol": name, "own": {}}
        db.expunge(row)
    _reload(eng, payload)
    return payload


@app.delete("/api/config/stock/{symbol}")
async def reset_stock_config(symbol: str):
    return await _reset_stock_config(engine, symbol)


@app.delete("/api/research/config/stock/{symbol}")
async def research_reset_stock_config(symbol: str):
    return await _reset_stock_config(_research(), symbol)


class StockQuantities(BaseModel):
    """Each stock's own quantity, many at once (stock_qty.py): shares, or null = the bot's quantity again."""

    changes: dict[str, int | None] = Field(min_length=1, max_length=stock_qty.MAX_STOCKS)
    confirm_live: bool = False


async def _put_stock_quantities(eng: StrategyEngine, body: StockQuantities):
    """Save the quantity list: all of it or none. New trades use it; no order is placed."""
    with session_factory()() as db:
        row = db.get(BotConfig, eng.config_id)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        if (row.trading_mode or "PAPER").upper() == "LIVE" and not body.confirm_live:
            raise HTTPException(409, "This bot is LIVE: confirm the new quantities first")
        commodities = isinstance(eng, McxEngine)
        if commodities:
            for name in body.changes:
                _commodity_only(eng, name.strip().upper())
        held = {s: int(p.qty) for s, p in eng.positions.items() if p is not None}
        try:
            stock_qty.apply(row, body.changes, held, check_list=not commodities)
        except stock_qty.QtyError as exc:
            raise HTTPException(409 if isinstance(exc, stock_qty.HeldError) else 400, str(exc)) from exc
        db.commit()
        db.refresh(row)
        payload = _config_dict(row)
        db.expunge(row)
    _reload(eng, payload)
    return payload


@app.put("/api/config/stock-qty")
async def put_stock_quantities(body: StockQuantities):
    return await _put_stock_quantities(engine, body)


@app.put("/api/research/config/stock-qty")
async def research_put_stock_quantities(body: StockQuantities):
    return await _put_stock_quantities(_research(), body)


@app.put("/api/commodity/config/stock-qty")
async def mcx_desk_put_stock_quantities(body: StockQuantities):
    return await _put_stock_quantities(_mcx(), body)


@app.put("/api/bots/{bot}/config/stock-qty")
async def bot_put_stock_quantities(bot: int, body: StockQuantities):
    return await _put_stock_quantities(_bot(bot), body)


@app.put("/api/backtest-settings/{bot}/config/stock-qty")
async def backtest_settings_put_stock_quantities(bot: int, body: StockQuantities):
    eng = _bt_desk(bot)
    await asyncio.to_thread(backtest_settings.ensure, bot)
    out = await _put_stock_quantities(eng, body)  # type: ignore[arg-type]
    backtest_settings.touched(bot)
    return out


# ---- Backtest settings: each bot's own copy for backtests (backtest_settings.py) ---------------------------------
# The Settings page's Backtest tab is the same form as the Live tab, saved here. Replays of that bot read this copy;
# the live bot never does. Practice settings only: no order path reads them.


def _bt_desk(bot: int) -> BacktestDesk:
    if not backtest_settings.is_bot(bot):
        raise HTTPException(404, f"Bot {bot} has no backtest settings (bots 1-5 do)")
    return BacktestDesk(bot)


@app.get("/api/backtest-settings/{bot}")
async def backtest_settings_view(bot: int):
    """Whether the bot has a Backtest copy, and what differs between it and the live settings."""
    _bt_desk(bot)
    fields = set(ConfigUpdate.model_fields) - COPY_SKIP
    out = await asyncio.to_thread(backtest_settings.differences, bot, fields)
    return {"bot": bot, **out}


@app.delete("/api/backtest-settings/{bot}")
async def backtest_settings_remove(bot: int):
    """Drop the Backtest copy: backtests of this bot read the live settings again."""
    _bt_desk(bot)
    return {"bot": bot, "removed": await asyncio.to_thread(backtest_settings.remove, bot)}


class BacktestCopy(BaseModel):
    # "backtest" = Live → Backtest, "live" = Backtest → Live.
    to: Literal["backtest", "live"]
    stock_settings: bool = True
    # The live bot trades real money: the page asked first.
    confirm_live: bool = False


@app.post("/api/backtest-settings/{bot}/copy")
async def backtest_settings_copy(bot: int, body: BacktestCopy):
    """Make one tab the same as the other: every strategy setting, and each stock's own settings when ticked. The
    Trade list, PAPER / LIVE and the name are never copied."""
    _bt_desk(bot)
    await asyncio.to_thread(backtest_settings.ensure, bot)
    live, copy = str(bot), f"bt{bot}"
    src, dst = (live, copy) if body.to == "backtest" else (copy, live)
    result = await copy_settings(SettingsCopy(from_desk=src, to_desk=dst, stock_settings=body.stock_settings,
                                              confirm_live=body.confirm_live))
    backtest_settings.touched(bot)
    return result


@app.get("/api/backtest-settings/{bot}/config")
async def backtest_settings_get(bot: int):
    eng = _bt_desk(bot)
    return await _get_config(eng)  # type: ignore[arg-type]


@app.put("/api/backtest-settings/{bot}/config")
async def backtest_settings_put(bot: int, body: ConfigUpdate):
    eng = _bt_desk(bot)
    await asyncio.to_thread(backtest_settings.ensure, bot)
    out = await _put_config(eng, body)  # type: ignore[arg-type]
    backtest_settings.touched(bot)
    return out


@app.post("/api/backtest-settings/{bot}/config/reset")
async def backtest_settings_reset(bot: int, body: ResetBody):
    eng = _bt_desk(bot)
    await asyncio.to_thread(backtest_settings.ensure, bot)
    out = await _reset_config(eng, body)  # type: ignore[arg-type]
    backtest_settings.touched(bot)
    return out


@app.get("/api/backtest-settings/{bot}/config/stock/{symbol}")
async def backtest_settings_get_stock(bot: int, symbol: str):
    return await _get_stock_config(_bt_desk(bot), symbol)  # type: ignore[arg-type]


@app.put("/api/backtest-settings/{bot}/config/stock/{symbol}")
async def backtest_settings_put_stock(bot: int, symbol: str, body: StockConfigUpdate):
    eng = _bt_desk(bot)
    await asyncio.to_thread(backtest_settings.ensure, bot)
    out = await _put_stock_config(eng, symbol, body)  # type: ignore[arg-type]
    backtest_settings.touched(bot)
    return out


@app.delete("/api/backtest-settings/{bot}/config/stock/{symbol}")
async def backtest_settings_reset_stock(bot: int, symbol: str):
    eng = _bt_desk(bot)
    await asyncio.to_thread(backtest_settings.ensure, bot)
    out = await _reset_stock_config(eng, symbol)  # type: ignore[arg-type]
    backtest_settings.touched(bot)
    return out


def _stock_name(symbol: str) -> str:
    name = (symbol or "").upper().strip()
    if not is_nse_symbol(name):
        raise HTTPException(400, "Symbol must be an NSE trading symbol")
    return name


def _as_check_minutes_csv(value) -> str:
    """Serialize `review_check_minutes` into the comma-separated string stored on the row."""
    if isinstance(value, (list, tuple, set)):
        parts = [int(v) for v in value]
    else:
        parts = [int(value)]
    allowed = {1, 2, 3, 5, 10, 15}
    kept: list[int] = []
    for v in parts:
        if v in allowed and v not in kept:
            kept.append(v)
    if not kept:
        raise HTTPException(400, "review_check_minutes must be at least one of 1, 2, 3, 5, 10, 15")
    return ",".join(str(v) for v in kept)


def _validate_hhmm(value: str, field: str = "square_off_time") -> None:
    try:
        parts = (value or "").split(":")
        if len(parts) != 2:
            raise ValueError
        hh, mm = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        raise HTTPException(400, f"{field} must be HH:MM") from None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise HTTPException(400, f"{field} must be HH:MM")


def _live_token() -> str:
    """Desk login when Settings has one, otherwise the Fly secret."""
    return preferred_quote_token()


@app.post("/api/mode")
async def set_mode(body: ModeUpdate):
    """PAPER is the default. LIVE requires confirm_live and a Groww token."""
    return await _set_mode(engine, body)


async def _set_mode(eng: StrategyEngine, body: ModeUpdate):
    """One bot's PAPER/LIVE switch. LIVE needs confirm_live, a Groww session,
    and none of its stocks traded LIVE by another bot."""
    from strategy_engine import _ist_now

    eng._roll_session(_ist_now())
    mode = body.mode.upper()
    if mode not in ("PAPER", "LIVE"):
        raise HTTPException(400, "mode must be PAPER or LIVE")
    if mode == "LIVE":
        if server_role.no_orders():
            raise HTTPException(403, server_role.no_orders_text())
        if not body.confirm_live:
            raise HTTPException(
                400,
                "LIVE REAL MONEY requires explicit confirmation (confirm_live=true).",
            )
        token = _live_token()
        if not token:
            raise HTTPException(
                503,
                "No Groww session is saved. Connect Groww on the desk, then confirm LIVE again.",
            )
        # Overnight practice can halt itself. That must not block this confirm.
        eng.release_paper_halt()
    if eng.status == "HALTED" and mode == "LIVE":
        # Back to PAPER is the safe way and is always allowed; a halted bot never goes LIVE the same day.
        raise HTTPException(423, "Bot is halted for the day — restart tomorrow or reset after review")
    if eng.status == "HALTED" and (eng.load_config().trading_mode or "PAPER").upper() == "LIVE":
        # A LIVE halt going back to PAPER stays a LIVE halt for the day (no LIVE again before tomorrow).
        eng.live_halt_day = _ist_now().date()
    if _open_symbols(eng):
        raise HTTPException(409, "Close the open position before switching execution mode")
    if eng.inflight:
        # An order is being placed or closed right now under the old mode: switching under it could send a real
        # order for a trade booked as practice (or leave real shares with a practice stop).
        raise HTTPException(409, "An order is in progress on this bot. Switch again in a moment.")
    async with eng.lock:
        if _open_symbols(eng):
            raise HTTPException(409, "Close the open position before switching execution mode")
        with session_factory()() as db:
            row = db.get(BotConfig, eng.config_id)
            if row is None:
                raise HTTPException(500, "BotConfig missing")
            if mode == "LIVE":
                why = bots_mod.live_conflict(eng.bot_id, trade_names(row))
                if why:
                    raise HTTPException(409, why)
            row.trading_mode = mode
            db.commit()
            armed = trade_names(row)
        eng.broker.set_mode(mode, _live_token())
        if mode == "LIVE":
            # Entries armed while practising (a waiting pullback, gap-mode or late entry, a hand-off wait) must not
            # become real orders on the next price: LIVE starts from the next fresh signal, as Start does.
            for waits in ("_pullback", "_gap_pending", "_late_pending", "_handoff_wait", "_arrivals", "_reentry"):
                table = getattr(eng, waits, None)
                if hasattr(table, "clear"):
                    table.clear()
            eng.hold_for_next_cross(armed)
    return {"trading_mode": mode}


async def _start_bot(eng: StrategyEngine):
    from strategy_engine import _ist_now

    if server_role.is_backtest():
        await _start_backtest_bots()

    eng._roll_session(_ist_now())
    eng.release_manual_panic()
    eng.release_trade_cap()
    if all_bots_guard.is_guard_halt(eng) and eng in _all_bots():
        # Halted by the all-bots target / stop loss: only once the limits no longer hit.
        closed = await asyncio.to_thread(all_bots_guard.closed_total, _all_bots())
        cfg = engine.load_config()
        now = engine._now()
        usual = (await asyncio.to_thread(all_bots_guard.live_usual, now.date()))["usual"] if all_bots_guard.auto_mode(cfg) else None
        target, stop = all_bots_guard.limits(cfg, usual=usual)
        amount = closed + all_bots_guard.open_total(_all_bots())
        peak = all_bots_guard.peak_today(now.date())
        best = max(peak if peak is not None else amount, amount)
        floor = all_bots_guard.net_floor(best, all_bots_guard.trail_rule(cfg, usual=usual), all_bots_guard.net_extra(cfg),
                                         now.time(), all_bots_guard.early_today(now.date()))
        tsl = all_bots_guard.tsl_level(best, all_bots_guard.tsl_rule(cfg))
        if all_bots_guard.verdict(amount, target, stop, now, all_bots_guard.squareoff_at(cfg), floor, tsl) is None:
            eng.status, eng.halt_reason = "STOPPED", ""
    if eng.status == "HALTED":
        raise HTTPException(423, eng.halt_reason or "Halted for the day")
    if eng.status == "DAY_COMPLETED":
        raise HTTPException(423, eng.halt_reason or "Session already squared off")
    # A cross already on the tape is not an order. The next cross is.
    eng.hold_for_next_cross(trade_names(eng.load_config()))
    eng.status = "RUNNING"
    eng.halt_reason = ""
    return {"bot_status": eng.status}


@app.post("/api/bot/start")
async def start_bot():
    return await _start_bot(engine)


# ---- Backtest server (backtest_server.py): status, sync, idle time, stop ----


DESK_REPLAY_BLOCK = (dt.time(9, 0), dt.time(15, 45))


def desk_market_hours_free() -> bool:
    """True when the main desk may run backtests and accuracy checks in market hours too (the default, the
    owner's choice: he decides when). `DESK_REPLAY_HOURS=after` brings back the old 09:00-15:45 refusal."""
    return os.environ.get("DESK_REPLAY_HOURS", "any").lower() != "after"


def _replay_today_ok() -> bool:
    """Today may be replayed during the session (up to the last closed minute): always on the backtest server,
    and on the desk unless DESK_REPLAY_HOURS=after."""
    return server_role.is_backtest() or desk_market_hours_free()


def _refuse_desk_replay_in_market(now: dt.datetime | None = None) -> None:
    """With `DESK_REPLAY_HOURS=after`, backtests start on the main desk only outside market hours (09:00-15:45
    IST, Mon-Fri), so a heavy replay never slows the live bots. By default the desk replays at any time."""
    if not server_role.is_desk() or desk_market_hours_free():
        return
    now = now or dt.datetime.now(IST)
    if now.weekday() < 5 and DESK_REPLAY_BLOCK[0] <= now.time() < DESK_REPLAY_BLOCK[1]:
        raise HTTPException(
            409,
            "Backtests run on the main desk only after 15:45 IST (and on weekends), so they never slow the live bots. "
            "Use the backtest server during market hours.",
        )


class MarketHoursUpdate(BaseModel):
    on: bool
    stop_at: str | None = Field(None, pattern=r"^\d{2}:\d{2}$")


def _backtest_only() -> None:
    if not server_role.is_backtest():
        raise HTTPException(404, "Not the backtest server")


@app.get("/api/backtest/status")
async def backtest_status():
    _backtest_only()
    return {**backtest_server.status(replays), "auto_resume": backtest_server.auto_resume_on(), "resumed": auto_resume_notes[-5:]}


@app.post("/api/backtest/sync")
async def backtest_sync():
    """Copy every bot's settings from the desk again (PAPER forced). Refused while a backtest plays."""
    _backtest_only()
    if backtest_server.busy(replays):
        raise HTTPException(409, "A backtest is running: sync once it has finished, so it keeps the settings it started with.")
    try:
        out = await backtest_server.sync(import_bot_settings)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Could not copy the settings from the desk: {exc}") from exc
    # A full copy: stocks armed here from the scanner are replaced like everything else.
    backtest_server.clear_scanner_armed()
    await backtest_server.refresh_token()
    return {**out, **backtest_server.status(replays)}


class IdleUpdate(BaseModel):
    minutes: int = Field(ge=backtest_server.IDLE_MIN, le=backtest_server.IDLE_MAX)


@app.put("/api/backtest/idle")
async def backtest_idle(body: IdleUpdate):
    _backtest_only()
    await asyncio.to_thread(backtest_server.set_idle_minutes, body.minutes)
    return backtest_server.status(replays)


class HandoffReturnUpdate(BaseModel):
    on: bool
    at: str | None = None
    #: UNARM = take handed-off stocks off Bot 2 / Bot 3 after the close; BACK = send them back where they came from.
    mode: Literal["UNARM", "BACK"] | None = None


@app.get("/api/bots/handoff-return")
async def handoff_return_get():
    """Send handed-off stocks back to the bot they came from at the end of the day (handoff_chain.py)."""
    return await asyncio.to_thread(handoff_chain.state)


@app.put("/api/bots/handoff-return")
async def handoff_return_put(body: HandoffReturnUpdate):
    """Turn the end-of-day send-back on or off (arming only: no order is placed)."""
    try:
        await asyncio.to_thread(handoff_chain.save, body.on, body.at, body.mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await asyncio.to_thread(handoff_chain.state)


@app.post("/api/bots/handoff-return/now")
async def handoff_return_now():
    """Send every handed-off stock that is flat back now, whatever the time (arming only)."""
    lines = await asyncio.to_thread(handoff_chain.send_back, bots_mod.engines())
    return {**(await asyncio.to_thread(handoff_chain.state)), "lines": lines}


class AutoSyncUpdate(BaseModel):
    on: bool


@app.put("/api/backtest/auto-sync")
async def backtest_auto_sync(body: AutoSyncUpdate):
    """Copy the desk's settings at every start of this server (off: only "Sync from desk" copies them)."""
    _backtest_only()
    await asyncio.to_thread(backtest_server.set_auto_sync, body.on)
    return backtest_server.status(replays)


@app.put("/api/backtest/hours")
async def backtest_hours(body: MarketHoursUpdate):
    """Market hours only: after the stop time (and on weekends) the server stops once nothing is running."""
    _backtest_only()
    try:
        await asyncio.to_thread(backtest_server.set_market_hours, body.on, body.stop_at)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return backtest_server.status(replays)


@app.post("/api/backtest/stop")
async def backtest_stop(force: bool = False):
    """Stop the backtest server now (Fly stops the machine; opening the page starts it again)."""
    _backtest_only()
    if backtest_server.busy(replays) and not force:
        raise HTTPException(409, "A backtest is running. Stop it first, or stop the server anyway (it can be resumed later).")
    asyncio.get_running_loop().call_later(1.0, backtest_server.stop_now, "stopped from the page")
    return {"stopping": True}


@app.post("/api/research/bot/start")
async def research_start_bot():
    return await _start_bot(_research())


class ForceOrder(BaseModel):
    symbol: str = ""
    # Auto-arm's "Force order when armed": the entry rule picks the side, a stopped bot is not started.
    auto: bool = False


async def _force_order(eng: StrategyEngine, body: ForceOrder):
    """Manual check order. Starts the bot. Does not wait for a cross."""
    try:
        result = await eng.force_order(body.symbol, auto=body.auto)
    except ForceRefused as exc:
        code = 423 if eng.status in ("HALTED", "DAY_COMPLETED") else 400
        raise HTTPException(code, str(exc)) from exc
    return {"bot_status": eng.status, "last_signal": result}


@app.post("/api/bot/force")
async def force_order(body: ForceOrder):
    return await _force_order(engine, body)


@app.post("/api/research/bot/force")
async def research_force_order(body: ForceOrder):
    return await _force_order(_research(), body)


async def _pause_bot(eng: StrategyEngine):
    if eng.status == "RUNNING":
        eng.status = "PAUSED"
    return {"bot_status": eng.status}


@app.post("/api/bot/pause")
async def pause_bot():
    return await _pause_bot(engine)


@app.post("/api/research/bot/pause")
async def research_pause_bot():
    return await _pause_bot(_research())


class CloseOrder(BaseModel):
    symbol: str = ""


async def _close_position(eng: StrategyEngine, body: CloseOrder):
    """Close one open stock. Does not halt the bot."""
    try:
        result = await eng.close_symbol(body.symbol)
    except ForceRefused as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"bot_status": eng.status, "last_signal": result}


@app.post("/api/bot/close")
async def close_position(body: CloseOrder):
    return await _close_position(engine, body)


class ReverseOrder(BaseModel):
    symbol: str = ""
    confirm_live: bool = False


async def _reverse_position(eng: StrategyEngine, body: ReverseOrder):
    """Close one open stock and open it the other way at once (reverse_exit.py). A LIVE bot needs confirm_live."""
    try:
        live = (eng.load_config().trading_mode or "PAPER").upper() == "LIVE"
    except Exception:  # noqa: BLE001
        live = False
    if live and not body.confirm_live:
        raise HTTPException(409, "This bot is LIVE: a reverse sends two real Groww orders. Confirm to go ahead.")
    try:
        result = await eng.reverse_position(body.symbol)
    except ForceRefused as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"bot_status": eng.status, "last_signal": result}


@app.post("/api/bot/reverse")
async def reverse_position(body: ReverseOrder):
    return await _reverse_position(engine, body)


@app.post("/api/research/bot/reverse")
async def research_reverse_position(body: ReverseOrder):
    return await _reverse_position(_research(), body)


@app.post("/api/bots/{bot}/bot/reverse")
async def bot_reverse(bot: int, body: ReverseOrder):
    return await _reverse_position(_bot(bot), body)


@app.post("/api/replay/bot/reverse")
async def replay_bot_reverse(body: ReverseOrder, bot: int = 1):
    return await _reverse_position(_replay_engine(bot), body)


async def _answer_review(eng: StrategyEngine, review_id: int, action: str):
    """EXIT or WAIT on a 1-minute review (review.py). Only EXIT sends an order."""
    if action not in ("exit", "wait"):
        raise HTTPException(404, "Answer exit or wait")
    try:
        return await eng.answer_review(review_id, action.upper())
    except ForceRefused as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/bot/review/{review_id}/{action}")
async def answer_review(review_id: int, action: str):
    return await _answer_review(engine, review_id, action)


@app.post("/api/research/bot/review/{review_id}/{action}")
async def research_answer_review(review_id: int, action: str):
    return await _answer_review(_research(), review_id, action)


@app.post("/api/research/bot/close")
async def research_close_position(body: CloseOrder):
    return await _close_position(_research(), body)


async def _reset_trades(eng: StrategyEngine):
    """Set today's trade count back to 0 (the daily cap counts again from here)."""
    before = eng.reset_trade_count()
    return {"bot_status": eng.status, "trades_today": eng.trades_today, "was": before, "last_signal": eng.last_signal}


@app.post("/api/bot/reset-trades")
async def reset_trades():
    return await _reset_trades(engine)


@app.post("/api/research/bot/reset-trades")
async def research_reset_trades():
    return await _reset_trades(_research())


async def _kill_bot(eng: StrategyEngine):
    """Panic: cancel SL, flatten MIS, lock the strategy. Each desk only its own."""
    await eng.kill("Manual PANIC SQUARE-OFF (research)" if isinstance(eng, ResearchEngine) else "Manual PANIC SQUARE-OFF")
    return {"bot_status": eng.status, "halt_reason": eng.halt_reason}


@app.post("/api/bot/kill")
async def kill_bot():
    return await _kill_bot(engine)


@app.post("/api/research/bot/kill")
async def research_kill_bot():
    return await _kill_bot(_research())


# ---- MCX desk (mcx_engine.py): the same engine and routes on MCX commodity futures, practice money only ----


@app.get("/api/commodity/state")
async def mcx_desk_state():
    return await _state(_mcx())


@app.get("/api/commodity/chart")
async def mcx_desk_chart(limit: int = 240, symbol: str | None = None, interval: int | None = None):
    return await _chart(_mcx(), limit, symbol, interval)


@app.get("/api/commodity/history")
async def mcx_desk_history(symbol: str, start: str, end: str, interval: int = 1, run_id: int | None = None):
    return await _history(_mcx(), symbol, start, end, interval, run_id)


@app.get("/api/commodity/config")
async def mcx_desk_get_config():
    return await _get_config(_mcx())


@app.post("/api/commodity/trade-symbols")
async def mcx_desk_set_trade_symbol(body: TradeSymbolUpdate):
    return await _set_trade_symbol(_mcx(), body)


@app.post("/api/commodity/config/reset")
async def mcx_desk_reset_config(body: ResetBody):
    return await _reset_config(_desk_engine("mcx"), body)


@app.put("/api/commodity/config")
async def mcx_desk_put_config(body: ConfigUpdate):
    return await _put_config(_mcx(), body)


@app.get("/api/commodity/config/stock/{symbol}")
async def mcx_desk_get_stock_config(symbol: str):
    return await _get_stock_config(_mcx(), symbol)


@app.put("/api/commodity/config/stock/{symbol}")
async def mcx_desk_put_stock_config(symbol: str, body: StockConfigUpdate):
    return await _put_stock_config(_mcx(), symbol, body)


@app.delete("/api/commodity/config/stock/{symbol}")
async def mcx_desk_reset_stock_config(symbol: str):
    return await _reset_stock_config(_mcx(), symbol)


@app.post("/api/commodity/bot/start")
async def mcx_desk_start_bot():
    return await _start_bot(_mcx())


@app.post("/api/commodity/bot/force")
async def mcx_desk_force_order(body: ForceOrder):
    return await _force_order(_mcx(), body)


@app.post("/api/commodity/bot/pause")
async def mcx_desk_pause_bot():
    return await _pause_bot(_mcx())


@app.post("/api/commodity/bot/reverse")
async def mcx_desk_reverse_position(body: ReverseOrder):
    return await _reverse_position(_mcx(), body)


@app.post("/api/commodity/bot/review/{review_id}/{action}")
async def mcx_desk_answer_review(review_id: int, action: str):
    return await _answer_review(_mcx(), review_id, action)


@app.post("/api/commodity/bot/close")
async def mcx_desk_close_position(body: CloseOrder):
    return await _close_position(_mcx(), body)


@app.post("/api/commodity/bot/reset-trades")
async def mcx_desk_reset_trades():
    return await _reset_trades(_mcx())


@app.post("/api/commodity/bot/kill")
async def mcx_desk_kill_bot():
    return await _kill_bot(_mcx())


class McxScanStart(BaseModel):
    minutes: int = 5
    sma_fast: int | None = None
    sma_slow: int | None = None
    symbols: list[str] | None = None
    force: bool = False


@app.get("/api/commodity-scan")
async def commodity_scan():
    """The MCX scanner's last result (mcx_scan.py). Read-only."""
    armed = trade_names(_mcx().load_config())
    return {**mcx_scanner.view(), "armed": armed, "held": [s for s, p in mcx_engine.positions.items() if p is not None]}


@app.post("/api/commodity-scan/start")
async def commodity_scan_start(body: McxScanStart):
    """Read every MCX commodity once (candles only, no order). The SMA periods default to the MCX desk's own."""
    cfg = _mcx().load_config()
    try:
        fast, slow = cross_scan.pick_smas(body.sma_fast, body.sma_slow, int(cfg.sma_fast), int(cfg.sma_slow))
        started = mcx_scanner.start(body.minutes, fast, slow, body.symbols, force=body.force)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {**mcx_scanner.view(), "started": started}


class ReplayStart(BaseModel):
    date: str
    #: Last day of a multi-day run. Empty or equal to `date` replays one day.
    end_date: str | None = None
    start: str = "09:15"
    speed: int = 60
    #: Stocks to replay. Empty replays the armed stocks, as before. Lets the
    #: Scalp page test a shortlist without arming it.
    symbols: list[str] | None = None
    #: The SMA bot whose settings and armed stocks to replay: 1 (main desk, the
    #: default) or 2-4. Practice money whichever bot; never sends an order.
    bot: int = Field(default=1, ge=1, le=6)  # 6 = the MCX desk (mcx_replay.py)
    #: Replay as armed (arm_log.py): the stocks this bot had armed on those days, each traded
    #: only while it was armed live, from 09:15. `symbols` is ignored then.
    as_armed: bool = False
    #: Play the hand-offs (handoff_chain.py): a stock handed to Bot 2 / Bot 3 stays in the run and trades with
    #: that bot's settings, and the live Trade lists are not touched. Off = dropped from the run (and moved live).
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)
    #: The completed run this one is started from (Run again / Queue again), shown as "from run #N"; display only.
    from_run: int | None = Field(default=None, ge=1)
    #: The person's own notes on the new run (editable later on the run detail); display only.
    run_note: str | None = Field(default=None, max_length=2000)


class ScalpPickStart(BaseModel):
    date: str
    end_date: str | None = None
    #: The stocks to choose from each day (the Scalp page's streaming list).
    universe: list[str]
    pick_time: str = "09:45"
    top_n: int = Field(default=3, ge=1, le=30)
    min_atr_pct: float = Field(default=0.08, ge=0, le=5)
    min_value_cr: float = Field(default=5.0, ge=0, le=100000)
    require_bias: bool = True
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    speed: int = 300
    #: Last price (LTP) range in ₹ at the pick time; 0 = no bound (typed the wrong way round = swapped).
    price_min: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)
    price_max: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)


class ReplayControl(BaseModel):
    action: Literal["play", "pause", "stop", "speed", "seek"]
    speed: int | None = None
    # seek: the replayed day's time to move to, IST HH:MM (forward = fast-forward, back = the day replays to there).
    at: str | None = Field(default=None, max_length=5)


def _replay_engine(bot: int = 1):
    eng = _replay_for(bot).engine
    if eng is None:
        raise HTTPException(409, "No replay is playing. Start one first.")
    return eng


@app.get("/api/replay")
async def replay_info(bot: int = 1):
    """One bot's replay (`bot` 1-5, default 1). Each bot has its own and they can run together. Bot 5 with
    none of its own follows a Bot 1-4 replay that plays the fast-mover hand-off (`follows`: that bot)."""
    session, following = _replay_view(bot)
    info = session.info()
    if following:
        info = {**info, "bot": fast_bot.TARGET_BOT, "follows": session.bot, "bot_name": f"Bot {fast_bot.TARGET_BOT}"}
    return info


@app.get("/api/replay/all")
async def replay_all():
    """Every bot's replay, for screens that show what the other bots are replaying."""
    return {str(n): s.info() for n, s in replays.items()}


@app.post("/api/replay/scalp-picks")
async def replay_scalp_picks(body: ScalpPickStart):
    """Backtest the Scalp page's picks: each past day, score the universe at
    the pick time as the live page would, then let the SMA bot trade only the
    top picks for the rest of that day. Practice money; never sends an order.
    """
    _refuse_desk_replay_in_market()
    cfg = backtest_settings.apply(engine.load_config(), 1)
    if (cfg.trading_mode or "PAPER").upper() == "LIVE":
        raise HTTPException(409, "Switch to PAPER before starting a replay.")
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        pick_time = parse_start(body.pick_time)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not (dt.time(9, 20) <= pick_time <= dt.time(14, 30)):
        raise HTTPException(400, "Pick a time between 09:20 and 14:30 IST.")
    universe: list[str] = []
    for raw in body.universe:
        name = (raw or "").strip().upper()
        if not is_nse_symbol(name):
            raise HTTPException(400, f"{raw!r} is not an NSE trading symbol.")
        if name not in universe:
            universe.append(name)
    if not universe:
        raise HTTPException(400, "Give at least one stock to pick from.")
    if len(universe) > MAX_UNIVERSE:
        raise HTTPException(400, f"Pick from at most {MAX_UNIVERSE} stocks.")
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the desk Settings page first.")
    rule = PickRule(
        pick_time=pick_time,
        top_n=body.top_n,
        min_atr_pct=body.min_atr_pct,
        min_value_cr=body.min_value_cr,
        require_bias=body.require_bias,
        **dict(zip(("price_min", "price_max"), trend_picks.price_range(body.price_min, body.price_max))),
    )
    await replay.begin(
        _history_broker(),
        universe,
        day,
        pick_time,
        body.speed,
        end_day=end_day,
        settings={**settings_snapshot(cfg), "stock_settings": stock_settings(cfg), **day_cap_part(cfg, True), **armed_part(cfg, body.with_armed)},
        rule=rule,
    )
    return replay.info()


class TrendPickStart(BaseModel):
    date: str
    end_date: str | None = None
    #: The stocks to choose from each day (the card's scan lists).
    universe: list[str]
    pick_time: str = "10:00"
    top_n: int = Field(default=10, ge=1, le=trend_picks.MAX_TOP_N)
    direction: Literal["BULLISH", "BEARISH", "BOTH"] = "BOTH"
    minutes: Literal[1, 3, 5, 10, 15] = 5
    #: NORMAL = real candles, HA = the Trend quality read on Heikin Ashi candles (as the card's "Candles" menu).
    candles: Literal["NORMAL", "HA"] = "NORMAL"
    #: Today's first N candles left out of the trend read (the Trend quality card's "Skip today's first candles").
    skip_candles: int = Field(default=0, ge=0, le=chop_scan.MAX_SKIP_CANDLES)
    #: Trade until this time each day ("HH:MM", 09:20-15:30; positions squared off there); None = 15:30.
    until: str | None = None
    bot: int = Field(default=1, ge=1, le=4)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    speed: int = 300
    #: Play Bot 1's hand-offs inside the run on Bot 2's / Bot 3's settings (handoff_chain.py), like the replay bar.
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)
    #: Last price (LTP) range in ₹ at the pick time; 0 = no bound (typed the wrong way round = swapped).
    price_min: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)
    price_max: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)


async def _start_trend_picks(
    bot: int, universe: list[str], day: dt.date, end_day: dt.date, pick_time: dt.time, top_n: int, direction: str,
    minutes: int, speed: int, play_handoffs: bool = True, active: dict | None = None, rule=None,
    candles: str = "NORMAL", until: dt.time | None = None, cap: int | None = None, skip_candles: int = 0,
    origin: str | None = None, price_min: float = 0.0, price_max: float = 0.0, day_cap: bool = True,
    price_basis: str = "CURRENT", with_armed: bool = False,
) -> dict:
    """Start a strong-trend pick backtest on `bot`'s replay player, or with `active` (rank, bias, min_value_cr) a Most
    active pick backtest (active_picks.py). Raises HTTPException on a refusal."""
    eng = engine if bot == 1 else bot_engines.get(bot)
    if eng is None:
        raise HTTPException(404, f"No bot {bot}")
    cfg = backtest_settings.apply(eng.load_config(), bot)
    bot_label = getattr(cfg, "bot_name", None) or f"Bot {bot}"
    if (cfg.trading_mode or "PAPER").upper() == "LIVE":
        raise HTTPException(409, f"Switch {bot_label} to PAPER before replaying its settings.")
    names: list[str] = []
    for raw in universe:
        name = (raw or "").strip().upper()
        if is_nse_symbol(name) and name not in names:
            names.append(name)
    if not names:
        raise HTTPException(400, "Give at least one stock to pick from.")
    names = names[: cap or trend_picks.MAX_UNIVERSE]
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the Settings page first.")
    lo, hi = trend_picks.price_range(price_min, price_max)
    if rule is not None:
        pass  # given by the caller (the auto-arm replay)
    elif active is not None:
        rule = active_picks.ActivePickRule(
            pick_time=pick_time, top_n=top_n, rank=active.get("rank", "rvol"), bias=active.get("bias", "BOTH"),
            min_value_cr=float(active.get("min_value_cr", 5.0)), until=until, price_min=lo, price_max=hi,
        )
    else:
        rule = trend_picks.TrendPickRule(
            pick_time=pick_time, top_n=top_n, direction=direction, minutes=minutes,
            sma_fast=int(cfg.sma_fast), sma_slow=int(cfg.sma_slow), candles=candles,
            skip_candles=skip_candles, until=until, price_min=lo, price_max=hi,
        )
    session = replays[bot]
    await session.begin(
        _history_broker(),
        names,
        day,
        pick_time,
        speed,
        end_day=end_day,
        settings={
            **settings_snapshot(cfg),
            "stock_settings": stock_settings(cfg),
            "bot": bot,
            "bot_name": bot_label,
            **({"play_handoffs": True} if play_handoffs else {}),
            **day_cap_part(cfg, day_cap),
            **armed_part(cfg, with_armed),
            "price_basis": price_basis,
            **({"origin": run_source.clean(origin)} if run_source.clean(origin) else {}),
        },
        rule=rule,
        bot=bot,
        bot_name=bot_label,
    )
    return session.info()


@app.post("/api/replay/trend-picks")
async def replay_trend_picks(body: TrendPickStart):
    """Backtest the strong-trend picks (trend_picks.py): each past day, read every stock as the Trend quality card would
    have at the pick time, keep the strong bullish / bearish ones, take the top N and let the chosen bot trade only those
    from that minute to the square-off. Practice money; never sends an order, never changes a Trade list."""
    _refuse_desk_replay_in_market()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        pick_time, until = trend_picks.parse_window(body.pick_time, body.until)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return await _start_trend_picks(
        body.bot, body.universe, day, end_day, pick_time, body.top_n, body.direction, body.minutes, body.speed,
        play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed, candles=body.candles, until=until, skip_candles=body.skip_candles,
        origin=body.origin, price_min=body.price_min, price_max=body.price_max,
    )


class AutoArmStart(BaseModel):
    date: str
    end_date: str | None = None
    #: The stocks the Trend quality rule reads (the card's scan lists); Most active hits are added to them.
    universe: list[str] = Field(default_factory=list)
    #: READY = the Bot-ready scan's backtest (auto_arm.READY): no scan rule, the bot's own entry and checks arm a stock.
    source: Literal["TREND", "ACTIVE", "BOTH", "READY"] = "BOTH"
    first: str = "09:30"
    last: str = "14:30"
    every_min: Literal[1, 2, 3, 5, 10, 15, 30] = 5
    minutes: Literal[1, 3, 5, 10, 15] = 5
    #: NORMAL = real candles, HA = the Trend quality read on Heikin Ashi candles (as the card's "Candles" menu).
    candles: Literal["NORMAL", "HA"] = "NORMAL"
    #: Today's first N candles left out of the trend read (the Trend quality card's "Skip today's first candles").
    skip_candles: int = Field(default=0, ge=0, le=chop_scan.MAX_SKIP_CANDLES)
    #: None = the Scalp alerts' own thresholds (scalp_alerts.json), as the live auto-arm reads them. 1-4 = any trend with
    #: that many checks passed, not only one labelled Strong (auto_arm.LOOSE_BELOW).
    min_checks: int | None = Field(default=None, ge=1, le=7)
    side: Literal["BOTH", "UP", "DOWN"] | None = None
    #: Trend quality picks need the three SMAs stacked the trend's way / both gaps widening N candles, with this third
    #: SMA; None = the auto-arm's own (arm_strong_stack / arm_strong_widen / arm_strong_third).
    stack: bool | None = None
    widen: int | None = Field(default=None, ge=0, le=scalp_alerts.STACK_WIDEN_MAX)
    third: int | None = Field(default=None, ge=2, le=200)
    #: The SMA periods the Trend quality picks are read on (both or neither); None / 0 = the main desk's (Bot 1's), as
    #: the live scan reads them. Only the picking: the replayed bot trades on its own settings.
    sma_fast: int | None = Field(default=None, ge=0, le=200)
    sma_slow: int | None = Field(default=None, ge=0, le=200)
    pct: float | None = Field(default=None, ge=50, le=99)
    pressure_side: Literal["BOTH", "BUY", "SELL"] | None = None
    min_value_cr: float | None = Field(default=None, ge=0, le=100000)
    #: Volume vs usual at least (×, 0 = any); None = the alert's own (pressure_min_rvol).
    min_rvol: float | None = Field(default=None, ge=0, le=100)
    #: Buyers / sellers judged by WAITING orders, EXECUTED volume or BOTH; None = the alert's own (pressure_basis).
    basis: Literal["WAITING", "EXECUTED", "BOTH"] | None = None
    flow_pct: float | None = Field(default=None, ge=50, le=95)
    max_day: int | None = Field(default=None, ge=1, le=auto_arm.MAX_DAY)
    #: Who takes the day's places first: STRONG (strongest) or AZ (by name); None = the auto-arm's own (arm_order).
    order: Literal["STRONG", "AZ"] | None = None
    #: Price range (₹, 0 = no bound); None = the auto-arm's own (arm_price_min / arm_price_max).
    price_min: float | None = Field(default=None, ge=0, le=1_000_000)
    price_max: float | None = Field(default=None, ge=0, le=1_000_000)
    #: "Force order when armed" per source; None = the auto-arm's own (arm_strong_force / arm_pressure_force).
    force_strong: bool | None = None
    force_pressure: bool | None = None
    #: Trend quality picks armed only once the replayed bot would trade them at once; None = the auto-arm's own
    #: (arm_strong_ready).
    ready_strong: bool | None = None
    #: Bot-ready backtest (source READY) only: enter at once when a stock is armed, and (plain SMA signal) only a
    #: cross within this many closed candles (0 = the SMAs' side is enough).
    ready_enter: bool | None = None
    ready_cross: int | None = Field(default=None, ge=0, le=bot_scan.CROSS_MAX)
    #: Trade until this time each day ("HH:MM", 09:20-15:30; positions squared off there); None = 15:30.
    until: str | None = None
    bot: int = Field(default=1, ge=1, le=4)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    speed: int = 300
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)


async def _auto_arm_scans(day: dt.date, rule: "auto_arm.AutoArmRule") -> tuple[list, str | None]:
    """One day's Most active hits for the auto-arm replay: this server's saved scans, else (on the backtest server)
    the desk's over the link. Returns (hits, note)."""
    scans = await asyncio.to_thread(auto_arm.saved_scans, day)
    if scans:
        return auto_arm.active_hits(scans, rule.pct, rule.pressure_side, rule.min_value_cr, rule.price_min, rule.price_max,
                                    rule.min_rvol, rule.basis, rule.flow_pct), None
    if server_role.is_backtest() and server_role.backtest_link_token():
        from urllib.parse import urlencode

        query = urlencode({"day": day.isoformat(), "pct": rule.pct, "side": rule.pressure_side,
                           "min_value_cr": rule.min_value_cr, "min_rvol": rule.min_rvol, "price_min": rule.price_min,
                           "price_max": rule.price_max, "basis": rule.basis, "flow_pct": rule.flow_pct})
        try:
            body = await backtest_server._desk_get(f"/api/link/backtest/active-scans?{query}")
        except Exception as exc:  # noqa: BLE001
            return [], f"{day:%d %b}: the desk's saved Most active scans could not be read ({exc})."
        hits = [tuple(h) for h in body.get("hits") or [] if isinstance(h, list) and len(h) == 4]
        if not body.get("scans"):
            return [], f"{day:%d %b}: no saved Most active scans on the desk."
        return hits, None
    return [], f"{day:%d %b}: no saved Most active scans."


def _auto_arm_rule(body, source: str, first: dt.time, last: dt.time, until: dt.time | None, alerts, scan_cfg) -> "auto_arm.AutoArmRule":
    """The auto-arm rule from a start body (the auto-arm replay's, or the Strategy lab's auto-arm picks): each value left
    None takes the Scalp alerts' own (scalp_alerts.json), as the live auto-arm reads them. The Trend quality scan (and so
    its History and the live auto-arm) reads the main desk's SMA periods whichever bot it arms (`scan_cfg`), so this does
    too, unless the body names its own `sma_fast` / `sma_slow` (the auto-arm replay's "Moving averages" choice). Raises
    HTTPException 400 for a bad SMA pair or when the third SMA repeats one of the two."""
    def get(name: str):
        return getattr(body, name, None)

    try:
        fast, slow = cross_scan.pick_smas(get("sma_fast"), get("sma_slow"), scan_cfg.sma_fast, scan_cfg.sma_slow)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    rule = auto_arm.AutoArmRule(
        source=source, first=first, last=last, every_min=get("every_min") or 5, minutes=get("minutes") or 5, until=until,
        sma_fast=int(fast), sma_slow=int(slow), candles=get("candles") or "NORMAL",
        skip_candles=get("skip_candles") or 0,
        min_checks=get("min_checks") or alerts.strong_min_checks, side=get("side") or alerts.strong_side,
        stack=alerts.arm_strong_stack if get("stack") is None else get("stack"),
        widen=alerts.arm_strong_widen if get("widen") is None else get("widen"),
        third=get("third") or alerts.arm_strong_third,
        pct=get("pct") or alerts.pressure_pct, pressure_side=get("pressure_side") or alerts.pressure_side,
        min_value_cr=alerts.pressure_min_value_cr if get("min_value_cr") is None else get("min_value_cr"),
        min_rvol=alerts.pressure_min_rvol if get("min_rvol") is None else get("min_rvol"),
        basis=get("basis") or alerts.pressure_basis,
        flow_pct=get("flow_pct") or alerts.pressure_flow_pct,
        max_day=get("max_day") or alerts.arm_max_day, order=get("order") or alerts.arm_order,
        price_min=alerts.arm_price_min if get("price_min") is None else get("price_min"),
        price_max=alerts.arm_price_max if get("price_max") is None else get("price_max"),
        force_strong=alerts.arm_strong_force if get("force_strong") is None else get("force_strong"),
        force_pressure=alerts.arm_pressure_force if get("force_pressure") is None else get("force_pressure"),
        ready_strong=bool(getattr(alerts, "arm_strong_ready", False)) if get("ready_strong") is None else bool(get("ready_strong")),
    )
    if source == auto_arm.READY:
        # The bot's own settings are the whole rule: none of the Trend quality / Most active thresholds is read.
        rule.stack, rule.widen, rule.ready_strong = False, 0, False
        rule.force_strong = rule.force_pressure = False
        rule.side = get("side") or "BOTH"
        rule.ready_enter, rule.ready_cross = bool(get("ready_enter")), int(get("ready_cross") or 0)
    if source == "ACTIVE":
        # Most active picks come from the saved scans: the three-SMA stack is a Trend quality rule and is never read
        # (owner's case, 4 Dec: a bot on SMA 9 / 50 with the stack's third SMA 50 refused every Most active replay).
        rule.stack, rule.widen = False, 0
    if (rule.stack or rule.widen) and rule.third in (rule.sma_fast, rule.sma_slow):
        raise HTTPException(
            400,
            f"The third SMA ({rule.third}) must be a different length from SMA {rule.sma_fast} and SMA {rule.sma_slow}. "
            "Pick another third SMA (the form's \"Third SMA\" or the Alerts tab's), untick \"Three SMAs stacked\", "
            "or pick Most active only.",
        )
    return rule


@app.post("/api/replay/auto-arm")
async def replay_auto_arm(body: AutoArmStart):
    """Auto-arm replay (auto_arm.py): past days played like live ones, each stock armed at the minute the Scalp
    auto-arm would have armed it (strong trend from the candles, buyers / sellers from the saved Most active scans)
    and traded by the bot only from then on. Practice money; never sends an order, never changes a Trade list."""
    _refuse_desk_replay_in_market()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        first = parse_start(body.first)
        last = parse_start(body.last)
        _, until = trend_picks.parse_window(body.first, body.until)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not (dt.time(9, 15) <= first <= last <= dt.time(15, 25)):
        raise HTTPException(400, "Arm between 09:15 and 15:25 IST, the first time before the last.")
    if until is not None and last >= until:
        raise HTTPException(400, "The last arm time must be before 'Trade until'.")
    alerts = await asyncio.to_thread(scalp_alerts.load)
    eng = engine if body.bot == 1 else bot_engines.get(body.bot)
    if eng is None:
        raise HTTPException(404, f"No bot {body.bot}")
    rule = _auto_arm_rule(body, body.source, first, last, until, alerts, engine.load_config())
    names = list(body.universe)
    notes: list[str] = []
    if body.source in ("ACTIVE", "BOTH"):
        d = day
        while d <= end_day:
            if d.weekday() < 5:
                hits, note = await _auto_arm_scans(d, rule)
                if hits:
                    rule.active_hits[d.isoformat()] = hits
                    names += [h[1] for h in hits]
                if note:
                    notes.append(note)
            d += dt.timedelta(days=1)
        if body.source == "ACTIVE" and not rule.active_hits:
            raise HTTPException(400, " ".join(notes[:3]) or "No saved Most active scans for those days.")
    if body.source in ("TREND", "BOTH", "READY") and not body.universe:
        raise HTTPException(400, "Pick the stocks to read (the scan lists).")
    if len(names) > auto_arm.MAX_UNIVERSE:
        names = names[: auto_arm.MAX_UNIVERSE]
    info = await _start_trend_picks(
        body.bot, names, day, end_day, first, rule.max_day, "BOTH", body.minutes, body.speed,
        play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed, rule=rule, origin=body.origin,
    )
    return {**info, "notes": notes[:10]}


class SavedScanStart(BaseModel):
    date: str
    end_date: str | None = None
    #: The asked time: each day's first saved Most active scan at or after it with enough usable stocks.
    at: str = "09:15"
    #: One or more ranking columns (saved_picks.COLUMNS); several = average place.
    rank_by: list[str] = Field(default_factory=lambda: ["rvol"])
    top_n: int = Field(default=24, ge=1, le=saved_picks.MAX_TOP_N)
    #: Shares per picked stock, 0 = the bot's own quantity.
    qty: int = Field(default=0, ge=0, le=1_000_000)
    side: Literal["ANY", "BUYERS", "SELLERS"] = "ANY"
    min_value_cr: float = Field(default=0.0, ge=0, le=100000)
    min_rvol: float = Field(default=0.0, ge=0, le=100)
    price_min: float = Field(default=0.0, ge=0, le=1_000_000)
    price_max: float = Field(default=0.0, ge=0, le=1_000_000)
    until: str | None = None
    bot: int = Field(default=1, ge=1, le=4)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    speed: int = 300
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)


async def _saved_scan_picks(day: dt.date, rule: "saved_picks.SavedScanRule") -> tuple[list[dict], str]:
    """One day's saved-scan picks: this server's saved Most active scans, else (on the backtest server) the desk's."""
    scans = await asyncio.to_thread(auto_arm.saved_scans, day)
    if scans:
        return await asyncio.to_thread(saved_picks.choose_for_day, scans, rule)
    if server_role.is_backtest() and server_role.backtest_link_token():
        from urllib.parse import urlencode

        query = urlencode({"day": day.isoformat(), "rule": json.dumps(rule.query())})
        try:
            body = await backtest_server._desk_get(f"/api/link/backtest/saved-picks?{query}")
        except Exception as exc:  # noqa: BLE001
            return [], f"the desk's saved Most active scans could not be read ({exc})"
        return [p for p in body.get("picks") or [] if isinstance(p, dict)], str(body.get("note") or "")
    return [], "no saved Most active scans"


@app.post("/api/replay/saved-scans")
async def replay_saved_scans(body: SavedScanStart):
    """Saved-scan backtest (saved_picks.py): each day's first saved Most active scan at or after the asked time, the
    top N by the chosen columns, traded by the bot from the minute after the scan read them. Practice money; never
    sends an order, never changes a Trade list."""
    _refuse_desk_replay_in_market()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    bad = [k for k in body.rank_by if k not in saved_picks.COLUMNS]
    if bad or not body.rank_by:
        raise HTTPException(400, f"Rank by one or more of: {', '.join(saved_picks.COLUMNS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        at = parse_start(body.at)
        _, until = trend_picks.parse_window(body.at, body.until)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not (dt.time(9, 15) <= at <= dt.time(15, 0)):
        raise HTTPException(400, "Pick a time between 09:15 and 15:00 IST.")
    lo, hi = sorted((body.price_min, body.price_max)) if body.price_min and body.price_max else (body.price_min, body.price_max)
    rule = saved_picks.SavedScanRule(
        pick_time=at, top_n=body.top_n, rank_by=saved_picks.clean_rank(body.rank_by), qty=body.qty, side=body.side,
        min_value_cr=body.min_value_cr, min_rvol=body.min_rvol, price_min=lo, price_max=hi, until=until,
    )
    names: list[str] = []
    d = day
    while d <= end_day:
        if d.weekday() < 5:
            picks, note = await _saved_scan_picks(d, rule)
            rule.notes[d.isoformat()] = note
            if picks:
                rule.chosen[d.isoformat()] = picks
                names += [p["symbol"] for p in picks if p["symbol"] not in names]
        d += dt.timedelta(days=1)
    notes = [f"{k}: {v}" for k, v in rule.notes.items()]
    if not rule.chosen:
        raise HTTPException(400, " · ".join(notes[:5]) or "No saved Most active scans for those days.")
    info = await _start_trend_picks(
        body.bot, names[: saved_picks.MAX_UNIVERSE], day, end_day, at, body.top_n, "BOTH", 5, body.speed,
        play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed, rule=rule, cap=saved_picks.MAX_UNIVERSE, origin=body.origin,
    )
    return {**info, "notes": notes, "days_with_picks": len(rule.chosen)}


class CrossPickStart(BaseModel):
    date: str
    end_date: str | None = None
    #: The stocks a day without a saved Cross scan is worked out on (the card's scan lists).
    universe: list[str] = Field(default_factory=list)
    #: BOTH = the day's saved Cross scans, else worked out from its candles; SAVED = saved ones only; CANDLES = always
    #: worked out.
    source: Literal["BOTH", "SAVED", "CANDLES"] = "BOTH"
    first: str = "09:30"
    last: str = "14:30"
    every_min: Literal[5, 10, 15, 30, 60] = 30
    state: Literal["APPROACHING", "CROSSED", "ANY"] = "APPROACHING"
    side: Literal["BOTH", "BULLISH", "BEARISH"] = "BOTH"
    #: Minutes to the cross at most, 0 = any.
    within_min: int = Field(default=0, ge=0, le=240)
    minutes: Literal[1, 2, 3, 5, 10, 15] = 5
    top_n: int = Field(default=10, ge=1, le=cross_picks.MAX_TOP_N)
    #: Shares per picked stock, 0 = the bot's own quantity.
    qty: int = Field(default=0, ge=0, le=1_000_000)
    price_min: float = Field(default=0.0, ge=0, le=1_000_000)
    price_max: float = Field(default=0.0, ge=0, le=1_000_000)
    bot: int = Field(default=1, ge=1, le=4)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    speed: int = 300
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)


async def _cross_scan_picks(day: dt.date, rule: "cross_picks.CrossPickRule") -> list[str]:
    """Put one day's saved Cross scan picks and its note on the rule; the stocks picked."""
    key = day.isoformat()
    if rule.source == "CANDLES":
        rule.notes[key] = "worked out from the candles"
        return []
    scans = await asyncio.to_thread(cross_picks.saved_scans, day)
    picks, note = cross_picks.from_scans(scans, rule)
    if picks is None:
        rule.notes[key] = note + ("" if rule.source == "SAVED" else ", so worked out from the candles")
        return []
    rule.chosen[key], rule.notes[key] = picks, note
    return [p["symbol"] for p in picks]


@app.post("/api/replay/cross-scans")
async def replay_cross_scans(body: CrossPickStart):
    """Cross scan backtest (cross_picks.py): each day's saved Cross scans (else the same scan worked out from that
    day's candles), every stock traded by the bot only from the minute it was listed. Practice money; never sends an
    order, never changes a Trade list."""
    _refuse_desk_replay_in_market()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        first, last = parse_start(body.first), parse_start(body.last)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not (dt.time(9, 15) <= first <= last <= cross_picks.LATEST):
        raise HTTPException(400, "Scan between 09:15 and 15:00 IST, the first time before the last.")
    lo, hi = trend_picks.price_range(body.price_min, body.price_max)
    scan_cfg = engine.load_config()
    rule = cross_picks.CrossPickRule(
        pick_time=first, last=last, every_min=body.every_min, source=body.source, state=body.state, side=body.side,
        within_min=body.within_min, minutes=body.minutes, sma_fast=int(scan_cfg.sma_fast), sma_slow=int(scan_cfg.sma_slow),
        top_n=body.top_n, qty=body.qty, price_min=lo, price_max=hi,
        scan_list=cross_scan.clean_symbols(body.universe),
    )
    names: list[str] = []
    days = [day + dt.timedelta(days=i) for i in range((end_day - day).days + 1)]
    days = [d for d in days if d.weekday() < 5]
    for d in days:
        names += [s for s in await _cross_scan_picks(d, rule) if s not in names]
    notes = [f"{k}: {v}" for k, v in rule.notes.items()]
    if body.source == "SAVED":
        if not names:
            raise HTTPException(400, " · ".join(notes[:5]) or "No saved Cross scans for those days.")
    elif len(rule.chosen) < len(days):
        if not rule.scan_list:
            raise HTTPException(400, "Pick the stocks to scan (the scan lists) for the days without a saved scan.")
        names += [s for s in rule.scan_list if s not in names]
    elif not names:
        raise HTTPException(400, "No stock in the saved Cross scans passes these filters. " + " · ".join(notes[:5]))
    info = await _start_trend_picks(
        body.bot, names, day, end_day, first, body.top_n, "BOTH", body.minutes, body.speed,
        play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed, rule=rule, cap=cross_picks.MAX_UNIVERSE, origin=body.origin,
    )
    return {**info, "notes": notes, "saved_days": len(rule.chosen), "candle_days": len(days) - len(rule.chosen) if body.source != "SAVED" else 0}


class OneSidedPickStart(BaseModel):
    date: str
    end_date: str | None = None
    #: Read the day's saved Most active scans from / to (IST).
    first: str = "09:15"
    last: str = "14:30"
    #: The one-sided groups that count (one_sided.KINDS); empty = all of them.
    groups: list[str] = Field(default_factory=list)
    side: Literal["BOTH", "BUY", "SELL"] = "BOTH"
    heavy: float = Field(default=one_sided.DEFAULT_HEAVY, ge=55, le=100)
    near: float = Field(default=one_sided.DEFAULT_NEAR, ge=0.1, le=20)
    top_n: int = Field(default=10, ge=1, le=one_sided_picks.MAX_TOP_N)
    #: Shares per picked stock, 0 = the bot's own quantity.
    qty: int = Field(default=0, ge=0, le=1_000_000)
    min_value_cr: float = Field(default=0.0, ge=0, le=100000)
    price_min: float = Field(default=0.0, ge=0, le=1_000_000)
    price_max: float = Field(default=0.0, ge=0, le=1_000_000)
    #: WAIT = armed, the bot waits for its own signal; WITH = entered at once the orders' way; AGAINST = the other way.
    enter: Literal["WAIT", "WITH", "AGAINST"] = "WAIT"
    until: str | None = None
    bot: int = Field(default=1, ge=1, le=4)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    speed: int = 300
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)


async def _one_sided_picks(day: dt.date, rule: "one_sided_picks.OneSidedRule") -> tuple[list[dict], str]:
    """One day's one-sided picks: this server's saved Most active scans, else (on the backtest server) the desk's."""
    scans = await asyncio.to_thread(auto_arm.saved_scans, day)
    if scans:
        return await asyncio.to_thread(one_sided_picks.choose_for_day, scans, rule)
    if server_role.is_backtest() and server_role.backtest_link_token():
        from urllib.parse import urlencode

        query = urlencode({"day": day.isoformat(), "rule": json.dumps(rule.query())})
        try:
            body = await backtest_server._desk_get(f"/api/link/backtest/one-sided-picks?{query}")
        except Exception as exc:  # noqa: BLE001
            return [], f"the desk's saved Most active scans could not be read ({exc})"
        return [p for p in body.get("picks") or [] if isinstance(p, dict)], str(body.get("note") or "")
    return [], "no saved Most active scans"


@app.post("/api/replay/one-sided")
async def replay_one_sided(body: OneSidedPickStart):
    """One-sided backtest (one_sided_picks.py): each day's stocks that went one-sided in the saved Most active scans
    (locked at a circuit, only buyers / sellers waiting, near a circuit, one side heavy), traded by the bot from the
    minute after that read: armed for its own signal, or entered at once with or against the orders. Practice money;
    never sends an order, never changes a Trade list."""
    _refuse_desk_replay_in_market()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        first, last = parse_start(body.first), parse_start(body.last)
        _, until = trend_picks.parse_window(body.first, body.until)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not (dt.time(9, 15) <= first <= last <= one_sided_picks.LATEST):
        raise HTTPException(400, "Read the scans between 09:15 and 15:00 IST, the first time before the last.")
    lo, hi = trend_picks.price_range(body.price_min, body.price_max)
    rule = one_sided_picks.OneSidedRule(
        pick_time=first, last=last, groups=one_sided_picks.clean_groups(body.groups), side=body.side,
        heavy=body.heavy, near=body.near, top_n=body.top_n, qty=body.qty, min_value_cr=body.min_value_cr,
        price_min=lo, price_max=hi, enter=body.enter, until=until,
    )
    names: list[str] = []
    d = day
    while d <= end_day:
        if d.weekday() < 5:
            picks, note = await _one_sided_picks(d, rule)
            rule.notes[d.isoformat()] = note
            if picks:
                rule.chosen[d.isoformat()] = picks
                names += [p["symbol"] for p in picks if p["symbol"] not in names]
        d += dt.timedelta(days=1)
    notes = [f"{k}: {v}" for k, v in rule.notes.items()]
    if not rule.chosen:
        raise HTTPException(400, " · ".join(notes[:5]) or "No saved Most active scans for those days.")
    info = await _start_trend_picks(
        body.bot, names[: one_sided_picks.MAX_UNIVERSE], day, end_day, first, body.top_n, "BOTH", 5, body.speed,
        play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed, rule=rule, cap=one_sided_picks.MAX_UNIVERSE,
        origin=body.origin,
    )
    return {**info, "notes": notes, "days_with_picks": len(rule.chosen)}


# ---- Turning and one-way price backtests and their past days (turn_picks.py, one_way_picks.py, pick_history.py) ----


class DayPickStart(BaseModel):
    """What both backtests and both past-day lists take."""

    date: str
    end_date: str | None = None
    #: The stocks a day is worked out on (the tab's scan lists).
    universe: list[str] = Field(default_factory=list)
    #: CANDLES = worked out from each day's candles; SAVED = the saved scans only; BOTH = saved ones, else the candles.
    source: Literal["CANDLES", "SAVED", "BOTH"] = "CANDLES"
    first: str = "09:45"
    last: str = "14:30"
    every_min: Literal[5, 10, 15, 30, 60] = 15
    #: WAIT = armed, the bot waits for its own signal; WITH = entered at once the found way; AGAINST = the other way.
    enter: Literal["WAIT", "WITH", "AGAINST"] = "WAIT"
    top_n: int = Field(default=10, ge=1, le=day_picks.MAX_TOP_N)
    #: Shares per picked stock, 0 = the bot's own quantity.
    qty: int = Field(default=0, ge=0, le=1_000_000)
    price_min: float = Field(default=0.0, ge=0, le=1_000_000)
    price_max: float = Field(default=0.0, ge=0, le=1_000_000)
    bot: int = Field(default=1, ge=1, le=4)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    speed: int = 300
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)


class TurnPickStart(DayPickStart):
    side: Literal["BOTH", "LONG", "SHORT"] = "BOTH"
    minutes: Literal[1, 3, 5, 10, 15] = 5
    count: int = Field(default=turn_scan.DEFAULT_COUNT, ge=1, le=turn_scan.MAX_COUNT)
    rule: Literal["COLOUR", "CLOSES", "BOTH"] = "COLOUR"
    need_fast: bool = True
    look: Literal["CANDLES", "V", "BOTH"] = "CANDLES"
    v_min: float = Field(default=turn_scan.DEFAULT_V_MIN, ge=turn_scan.V_MIN, le=turn_scan.V_MAX)
    #: The scan's own SMA periods; 0 / 0 = the main desk's.
    sma_fast: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    sma_slow: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    #: Candles the trend must have lasted / minutes to the cross at most, 0 = any.
    min_trend: int = Field(default=0, ge=0, le=500)
    within_min: int = Field(default=0, ge=0, le=240)


class OneWayPickStart(DayPickStart):
    first: str = "10:00"
    side: Literal["BOTH", "UP", "DOWN"] = "BOTH"
    min_move: float = Field(default=1.5, ge=0.1, le=20)
    max_back: float = Field(default=33.0, ge=0, le=100)
    #: Reversal chance at most, 100 = any.
    max_turn: int = Field(default=100, ge=0, le=100)


def _day_pick_rule(body: DayPickStart):
    """The rule a start body asks for. HTTPException in plain words."""
    try:
        first, last = parse_start(body.first), parse_start(body.last)
        smas = _scan_smas(body.sma_fast, body.sma_slow) if isinstance(body, TurnPickStart) else None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not (dt.time(9, 15) <= first <= last <= day_picks.LATEST):
        raise HTTPException(400, "Look between 09:15 and 15:00 IST, the first time before the last.")
    lo, hi = trend_picks.price_range(body.price_min, body.price_max)
    shared = dict(
        pick_time=first, last=last, every_min=body.every_min, source=body.source, side=body.side, enter=body.enter,
        top_n=body.top_n, qty=body.qty, price_min=lo, price_max=hi, scan_list=cross_scan.clean_symbols(body.universe),
    )
    if isinstance(body, TurnPickStart):
        return turn_picks.TurnPickRule(
            **shared, minutes=body.minutes, sma_fast=smas[0], sma_slow=smas[1], look=body.look, count=body.count, rule=body.rule,
            need_fast=body.need_fast, v_min=body.v_min, min_trend=body.min_trend, within_min=body.within_min,
        )
    return one_way_picks.OneWayPickRule(**shared, min_move=body.min_move, max_back=body.max_back, max_turn=body.max_turn)


def _saved_day_picks(day: dt.date, rule) -> tuple[list[dict] | None, str]:
    if rule.kind == turn_picks.KIND:
        return turn_picks.from_scans(turn_picks.saved_scans(day), rule)
    return one_way_picks.from_scans(day.isoformat(), rule)


async def _day_scan_picks(days: list[dt.date], rule) -> list[str]:
    """Put each day's saved-scan picks and note on the rule; every stock the run has to load."""
    names: list[str] = []
    for d in days:
        if rule.source == "CANDLES":
            rule.notes[d.isoformat()] = "worked out from the candles"
        else:
            saved = await asyncio.to_thread(_saved_day_picks, d, rule)
            names += [s for s in day_picks.put_saved(d, rule, saved) if s not in names]
    if rule.source != "SAVED" and any(d.isoformat() not in rule.chosen for d in days):
        if not rule.scan_list:
            raise HTTPException(400, "Pick the stocks to look at (the stock lists).")
        names += [s for s in rule.scan_list if s not in names]
    if not names:
        said = " · ".join(f"{k}: {v}" for k, v in list(rule.notes.items())[:5])
        raise HTTPException(400, f"The saved scans have no stock for these days. {said}")
    return names


async def _replay_day_picks(body: DayPickStart) -> dict:
    _refuse_desk_replay_in_market()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    rule = _day_pick_rule(body)
    days = [d for d in (day + dt.timedelta(days=i) for i in range((end_day - day).days + 1)) if d.weekday() < 5]
    names = await _day_scan_picks(days, rule)
    info = await _start_trend_picks(
        body.bot, names, day, end_day, rule.pick_time, body.top_n, "BOTH", getattr(rule, "minutes", 5), body.speed,
        play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed,
        rule=rule, cap=day_picks.MAX_UNIVERSE, origin=body.origin,
    )
    return {**info, "notes": [f"{k}: {v}" for k, v in rule.notes.items()], "saved_days": len(rule.chosen),
            "candle_days": 0 if rule.source == "SAVED" else len(days) - len(rule.chosen)}


@app.post("/api/replay/turn-scans")
async def replay_turn_scans(body: TurnPickStart):
    """Turning backtest (turn_picks.py): each day's stocks the Turning scan would have listed, traded by the bot only from
    the minute each was listed. Practice money; never sends an order, never changes a Trade list."""
    return await _replay_day_picks(body)


@app.post("/api/replay/one-way")
async def replay_one_way(body: OneWayPickStart):
    """One-way price backtest (one_way_picks.py): each day's stocks whose price had gone one way so far, traded by the bot
    only from the minute that was known. Practice money; never sends an order, never changes a Trade list."""
    return await _replay_day_picks(body)


async def _pick_history_start(kind: str, body: DayPickStart) -> dict:
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours work this out on the backtest server, so it never shares the bots' Groww limit.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    found = pick_history.history(kind)
    if found.running:
        raise HTTPException(409, "This list is already being worked out.")
    rule = pick_history.for_history(_day_pick_rule(body))
    days = [d for d in (day + dt.timedelta(days=i) for i in range((end_day - day).days + 1)) if d.weekday() < 5]
    if len(days) > pick_history.MAX_DAYS:
        raise HTTPException(400, f"At most {pick_history.MAX_DAYS} weekdays at a time.")
    names = await _day_scan_picks(days, rule)

    async def fetch(name, start, end):
        return await fetch_frame(_history_broker(), name, start, end)

    try:
        return found.start(rule, names, days, fetch, wait=groww_pressure.wait_for_bots)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/pick-history/turn/start")
async def pick_history_turn_start(body: TurnPickStart):
    """Past days of the Turning list and what each stock did after (pick_history.py). Candles only: no order."""
    return await _pick_history_start("turn", body)


@app.post("/api/pick-history/oneway/start")
async def pick_history_one_way_start(body: OneWayPickStart):
    """Past days of the one-way price list, as it stood during the day, and what each stock did after. No order."""
    return await _pick_history_start("oneway", body)


@app.get("/api/pick-history/{kind}")
async def pick_history_get(kind: Literal["turn", "oneway"], rows: bool = True):
    """The last finished list of that kind and how far a running one is. Read-only."""
    text = await asyncio.to_thread(pick_history.history(kind).view_json, rows)
    return Response(content=text, media_type="application/json")


@app.post("/api/pick-history/{kind}/stop")
async def pick_history_stop(kind: Literal["turn", "oneway"]):
    """Stop after the stock being read; the list covers the stocks read so far."""
    return pick_history.history(kind).stop()


# ---- News backtest (news_events.py reads past news, news_picks.py trades it): practice money, nothing armed ----


class NewsRead(BaseModel):
    date: str
    end_date: str | None = None
    #: The stocks whose news is read (scan lists and typed ones).
    universe: list[str] = Field(default_factory=list, max_length=1000)
    #: Newspaper headlines (Google News) too, next to NSE's filings.
    google: bool = False


class NewsPickStart(NewsRead):
    #: Which news is traded (news_events.TAGS): HIGH_POSITIVE, HIGH_NEGATIVE, MEDIUM_POSITIVE, ...
    tags: list[str] = Field(default_factory=lambda: list(news_picks.DEFAULT_TAGS), max_length=12)
    #: WITH = the news' way, AGAINST = the other way, WAIT = armed only, the bot waits for its own signal.
    enter: Literal["WITH", "AGAINST", "WAIT"] = "WITH"
    #: News out before 09:20 (since the last session's close), traded at 09:20.
    overnight: bool = True
    #: News out during the session, up to `last`.
    session: bool = True
    last: str = "14:45"
    #: Minutes between the news and the order, on top of the next whole minute.
    delay: int = Field(default=1, ge=0, le=news_picks.MAX_DELAY)
    #: Close the trade after this many minutes when the bot has not, 0 = the bot's own exits only.
    hold_min: int = Field(default=0, ge=0, le=news_picks.MAX_HOLD)
    #: Nothing but the news opens a trade on these stocks.
    only: bool = True
    #: Skip a stock that already moved more than this % the news' way, 0 = never skip.
    max_move: float = Field(default=0.0, ge=0, le=50)
    #: Skip a stock whose price went this % or more against the order just before it (news_picks.AGAINST_MIN), 0 = off.
    max_against: float = Field(default=0.0, ge=0, le=50)
    top_n: int = Field(default=10, ge=1, le=news_picks.MAX_TOP_N)
    #: Shares per stock, 0 = the bot's own quantity.
    qty: int = Field(default=0, ge=0, le=1_000_000)
    price_min: float = Field(default=0.0, ge=0, le=1_000_000)
    price_max: float = Field(default=0.0, ge=0, le=1_000_000)
    until: str | None = None
    bot: int = Field(default=1, ge=1, le=4)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day (replay.armed_part).
    with_armed: bool = False
    speed: int = 300
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)


def _news_ask(body: NewsRead) -> tuple[dt.date, dt.date, list[str]]:
    """The days and stocks of a news read, checked."""
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    names: list[str] = []
    for raw in body.universe:
        name = (raw or "").strip().upper()
        if is_nse_symbol(name) and name not in names:
            names.append(name)
    if not names:
        raise HTTPException(400, "Pick the stocks whose news should be read (tick a list or type names).")
    if len(names) > news_events.MAX_STOCKS:
        raise HTTPException(400, f"Pick at most {news_events.MAX_STOCKS} stocks ({len(names)} now).")
    return day, end_day, names


@app.get("/api/news-backtest")
async def news_backtest_view():
    """The past news read last, or how far the read has got (news_events.NewsReader). Read-only."""
    return news_events.reader().view()


@app.post("/api/news-backtest/read")
async def news_backtest_read(body: NewsRead):
    """Read and tag the past news of these days and stocks (NSE filings, optionally newspaper headlines). Returns at
    once; poll GET. Read-only: nothing is traded."""
    day, end_day, names = _news_ask(body)
    try:
        return news_events.reader().start(day, end_day, names, body.google)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/news-backtest/stop")
async def news_backtest_stop():
    return news_events.reader().stop()


async def _news_found(rule: "news_picks.NewsRule", day: dt.date, end_day: dt.date) -> "news_events.Found":
    """The days' news for a run, refused when a day could not be read: it would look like a day without news."""
    try:
        found = await news_events.read(day, end_day, rule.scan_list, rule.google)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if found.failed:
        days = sorted(found.failed)
        raise HTTPException(
            502,
            f"NSE did not give its filings for {len(days)} day(s) ({', '.join(days[:4])}{'…' if len(days) > 4 else ''}: "
            f"{found.failed[days[0]]}), so the backtest was not started: those days would look as if there was no news. "
            "Try again in a few minutes; the days already read are kept.",
        )
    return found


def _news_notes(rule: "news_picks.NewsRule", found: "news_events.Found") -> list[str]:
    counts = found.counts()
    got = ", ".join(f"{counts[t]} {news_picks.label(t).lower()}" for t in rule.tags)
    return [f"News read: {got}; {counts['NEUTRAL']} with no clear direction were not traded.", *found.notes]


@app.post("/api/replay/news")
async def replay_news(body: NewsPickStart):
    """News backtest (news_picks.py): past headlines with the ticked tags, each traded by the bot from the minute it
    came out, the news' way, the other way, or only armed. Practice money; never sends an order, never changes a Trade
    list."""
    _refuse_desk_replay_in_market()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    tags = news_picks.clean_tags(body.tags)
    if not tags:
        raise HTTPException(400, "Tick at least one kind of news.")
    if not body.overnight and not body.session:
        raise HTTPException(400, "Tick news before the open, news during the day, or both.")
    day, end_day, names = _news_ask(body)
    try:
        last = parse_start(body.last)
        _, until = trend_picks.parse_window("09:20", body.until)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not (news_picks.OPEN_AT <= last <= news_picks.LATEST):
        raise HTTPException(400, "The latest news to trade must be between 09:20 and 15:00 IST.")
    lo, hi = trend_picks.price_range(body.price_min, body.price_max)
    rule = news_picks.NewsRule(
        tags=tags, enter=body.enter, overnight=body.overnight, session=body.session, last=last, delay=body.delay,
        hold_min=body.hold_min, only=body.only, max_move=body.max_move, max_against=body.max_against, top_n=body.top_n, qty=body.qty,
        price_min=lo, price_max=hi, google=body.google, until=until, scan_list=names,
    )
    found = await _news_found(rule, day, end_day)
    rule.events = news_picks.keep_events(found.items, tags)
    notes = _news_notes(rule, found)
    rule.notes = {"news": " ".join(notes)}
    if not rule.events:
        raise HTTPException(400, "No news with the ticked tags in those days for those stocks. " + notes[0])
    universe = list(dict.fromkeys(e["symbol"] for e in rule.events))
    info = await _start_trend_picks(
        body.bot, universe, day, end_day, rule.pick_time, body.top_n, "BOTH", 5, body.speed,
        play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed,
        rule=rule, cap=news_picks.MAX_UNIVERSE, origin=body.origin,
    )
    return {**info, "notes": notes[:10], "headlines": len(rule.events), "stocks_with_news": len(universe)}


# ---- Backtest queue and schedule (backtest_queue.py): auto-arm backtests one after another, practice money ----

_backtest_queue_task: asyncio.Task | None = None
_backtest_wake_task: asyncio.Task | None = None


async def _queue_start(body: dict, kind: str = "AUTOARM") -> None:
    """Start one queued backtest through the ordinary route (every refusal applies): an auto-arm backtest, or a plain
    replay (a run queued again from the Backtests tab)."""
    if kind == "ROUTE":
        await _queued_route(str(body.get("path") or ""), dict(body.get("payload") or {}), int(body.get("bot") or 1),
                            body.get("origin"))
        return
    if kind == "REPLAY":
        fields = {k: v for k, v in body.items() if k in ReplayStart.model_fields}
        await replay_start(ReplayStart(**{**fields, "speed": max(SPEEDS)}))
        return
    await replay_auto_arm(AutoArmStart(**{**body, "speed": max(SPEEDS)}))


#: Backtest starts the "bot is busy" prompt may queue (path → its body model); tune-backtest carries the run id.
_TUNE_PATH = re.compile(r"^/api/replay/runs/(-?\d+)/tune-backtest$")


def _queue_route_model(path: str):
    return {
        "/api/replay/start": ReplayStart,
        "/api/replay/auto-arm": AutoArmStart,
        "/api/replay/trend-picks": TrendPickStart,
        "/api/replay/active-picks": ActivePickStart,
        "/api/replay/saved-scans": SavedScanStart,
        "/api/replay/cross-scans": CrossPickStart,
        "/api/replay/one-sided": OneSidedPickStart,
        "/api/replay/news": NewsPickStart,
        "/api/replay/turn-scans": TurnPickStart,
        "/api/replay/one-way": OneWayPickStart,
        "/api/replay/scalp-picks": ScalpPickStart,
        "/api/replay/resume": ReplayResume,
        "/api/replay/extend": ReplayExtend,
    }.get(path) or (TuneBacktest if _TUNE_PATH.match(path) else None)


def _queue_route_body(path: str, payload: dict, bot: int, origin: str | None = None):
    """The route's own body model for a queued start (ValueError / ValidationError when it does not fit)."""
    model = _queue_route_model(path)
    if model is None:
        raise ValueError("That backtest cannot be queued.")
    data = dict(payload)
    if "bot" in model.model_fields:
        data["bot"] = bot
    if origin and "origin" in model.model_fields and not data.get("origin"):
        data["origin"] = origin
    return model(**data)


async def _queued_route(path: str, payload: dict, bot: int, origin: str | None = None) -> None:
    """Start a queued backtest through its own route (every refusal applies, as when it is pressed)."""
    body = _queue_route_body(path, payload, bot, origin)
    if path == "/api/replay/start":
        await replay_start(body)
    elif path == "/api/replay/auto-arm":
        await replay_auto_arm(body)
    elif path == "/api/replay/trend-picks":
        await replay_trend_picks(body)
    elif path == "/api/replay/active-picks":
        await replay_active_picks(body)
    elif path == "/api/replay/saved-scans":
        await replay_saved_scans(body)
    elif path == "/api/replay/cross-scans":
        await replay_cross_scans(body)
    elif path == "/api/replay/one-sided":
        await replay_one_sided(body)
    elif path == "/api/replay/news":
        await replay_news(body)
    elif path == "/api/replay/turn-scans":
        await replay_turn_scans(body)
    elif path == "/api/replay/one-way":
        await replay_one_way(body)
    elif path == "/api/replay/scalp-picks":
        await replay_scalp_picks(body)
    elif path == "/api/replay/resume":
        await replay_resume(body, bot=bot)
    elif path == "/api/replay/extend":
        await replay_extend(body)
    else:
        m = _TUNE_PATH.match(path)
        await replay_run_tune_backtest(int(m.group(1)), body)  # type: ignore[union-attr]


def _queue_run_status(run_id: int) -> str | None:
    from models import ReplayRun

    with session_factory()() as db:
        run = db.get(ReplayRun, int(run_id))
        return None if run is None else str(run.status)


def _start_backtest_queue() -> None:
    """The queue's loop (one per process, desk and backtest server); on the desk also the backtest server's wake-up."""
    global _backtest_queue_task, _backtest_wake_task
    if _backtest_queue_task is None or _backtest_queue_task.done():
        _backtest_queue_task = asyncio.create_task(
            backtest_queue.runner.run(_queue_start, lambda b: replays[b], _queue_run_status, hold=_backtests_elsewhere)
        )
    if server_role.is_desk() and server_role.backtest_url() and server_role.backtest_link_token():
        if _backtest_wake_task is None or _backtest_wake_task.done():
            _backtest_wake_task = asyncio.create_task(backtest_queue.wake_loop(scan_sync.http_fetch))


class QueueAdd(AutoArmStart):
    pass


class QueueReplay(ReplayStart):
    #: Replays play on bots 1-4 only (each has its own replay player).
    bot: int = Field(default=1, ge=1, le=4)
    #: Shown on the queue list, e.g. "again from run #12".
    note: str = Field(default="", max_length=60)


class QueueSchedule(BaseModel):
    on: bool | None = None
    at: str | None = None
    bots: list[int] | None = Field(default=None, max_length=4)
    #: The auto-arm form's choices (AutoArmStart without the days and the bot); checked like a start.
    template: dict | None = None


class QueuePause(BaseModel):
    paused: bool


@app.get("/api/backtest-queue")
async def backtest_queue_get():
    """The backtest queue and its daily schedule (backtest_queue.py). Practice money; nothing is ordered."""
    return await asyncio.to_thread(backtest_queue.view)


@app.post("/api/backtest-queue")
async def backtest_queue_add(body: QueueAdd):
    """Add one auto-arm backtest to the queue; it plays when no other replay is playing."""
    if server_role.is_scanner():
        raise HTTPException(409, "Backtests run on the main desk or the backtest server, not on the scanner.")
    try:
        parse_replay_range(body.date, body.end_date, allow_today=True)
        parse_start(body.first)
        parse_start(body.last)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    state = await asyncio.to_thread(backtest_queue.load)
    try:
        item = backtest_queue.add(state, body.model_dump(exclude={"speed"}))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await asyncio.to_thread(backtest_queue.save, state)
    return {"added": item.id, **backtest_queue.view(state)}


@app.post("/api/backtest-queue/replay")
async def backtest_queue_add_replay(body: QueueReplay):
    """Add one ordinary replay to the queue (the Backtests tab's Queue: a run's stocks and days again on its bot, with the
    bot's settings as they are when it starts). Plays when no other replay is playing, at full speed. Practice money."""
    if server_role.is_scanner():
        raise HTTPException(409, "Backtests run on the main desk or the backtest server, not on the scanner.")
    try:
        parse_replay_range(body.date, body.end_date, allow_today=True)
        parse_start(body.start)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not body.as_armed and not body.symbols:
        raise HTTPException(400, "Pick the stocks to replay.")
    state = await asyncio.to_thread(backtest_queue.load)
    try:
        item = backtest_queue.add(state, body.model_dump(exclude={"speed"}), kind="REPLAY")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await asyncio.to_thread(backtest_queue.save, state)
    return {"added": item.id, **backtest_queue.view(state)}


class QueueAny(BaseModel):
    """A backtest start queued from the "this bot is busy" prompt: the route it was pressed on and that route's body."""
    bot: int = Field(default=1, ge=1, le=4)
    label: str = Field(default="", max_length=120)
    path: str = Field(max_length=80)
    payload: dict = Field(default_factory=dict)


@app.post("/api/backtest-queue/any")
async def backtest_queue_add_any(body: QueueAny):
    """Queue any backtest start (replay, auto-arm, strong-trend / Most active / saved-scan picks, resume, best-settings
    test) instead of stopping the backtest the bot is playing. It plays through its own route, with every check, when
    no replay is playing. Practice money; nothing is ordered."""
    if server_role.is_scanner():
        raise HTTPException(409, "Backtests run on the main desk or the backtest server, not on the scanner.")
    try:
        _queue_route_body(body.path, body.payload, body.bot)
    except (ValueError, ValidationError) as exc:
        raise HTTPException(400, f"That backtest cannot be queued: {exc}") from exc
    state = await asyncio.to_thread(backtest_queue.load)
    try:
        item = backtest_queue.add(state, body.model_dump(), kind="ROUTE")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await asyncio.to_thread(backtest_queue.save, state)
    return {"added": item.id, **backtest_queue.view(state)}


@app.delete("/api/backtest-queue/{item_id}")
async def backtest_queue_remove(item_id: str):
    """Take a waiting backtest off the queue, or a finished one off the list. A playing one is stopped on its replay
    bar."""
    state = await asyncio.to_thread(backtest_queue.load)
    item = next((i for i in state.items if i.id == item_id), None)
    if item is None:
        raise HTTPException(404, "Not in the queue.")
    if item.status == "PLAYING":
        raise HTTPException(409, "It is playing: stop it on that bot's replay bar.")
    state.items = [i for i in state.items if i.id != item_id]
    await asyncio.to_thread(backtest_queue.save, state)
    return backtest_queue.view(state)


@app.post("/api/backtest-queue/clear")
async def backtest_queue_clear():
    """Remove the finished, failed and stopped items from the list (waiting and playing ones stay)."""
    state = await asyncio.to_thread(backtest_queue.load)
    state.items = [i for i in state.items if i.status in ("QUEUED", "PLAYING")]
    await asyncio.to_thread(backtest_queue.save, state)
    return backtest_queue.view(state)


@app.put("/api/backtest-queue/pause")
async def backtest_queue_pause(body: QueuePause):
    """Pause / resume the queue: a paused queue starts nothing new (a playing backtest carries on)."""
    state = await asyncio.to_thread(backtest_queue.load)
    state.paused = bool(body.paused)
    await asyncio.to_thread(backtest_queue.save, state)
    return backtest_queue.view(state)


@app.put("/api/backtest-queue/schedule")
async def backtest_queue_schedule(body: QueueSchedule):
    """The daily schedule: weekdays after `at` (15:31-23:59 IST), today's auto-arm backtest on each ticked bot."""
    state = await asyncio.to_thread(backtest_queue.load)
    s = state.schedule
    if body.at is not None:
        at = backtest_queue.hhmm(body.at)
        if at is None:
            raise HTTPException(422, "The daily run must be after the close: HH:MM between 15:31 and 23:59 IST.")
        s.at = at
    if body.bots is not None:
        bots = backtest_queue._bots(body.bots)
        if not bots:
            raise HTTPException(422, "Tick at least one bot (1-4).")
        s.bots = bots
    if body.template is not None:
        template = {k: v for k, v in body.template.items() if k not in backtest_queue.TEMPLATE_SKIP}
        try:
            checked = AutoArmStart(date=dt.date.today().isoformat(), **template)
            parse_start(checked.first)
            parse_start(checked.last)
        except (ValidationError, ValueError, TypeError) as exc:
            raise HTTPException(422, f"Those backtest settings are not valid: {exc}") from exc
        if checked.source in ("TREND", "BOTH", "READY") and not checked.universe:
            raise HTTPException(422, "Pick the stocks the Trend quality rule should read (the scan lists).")
        s.template = checked.model_dump(exclude={"date", "end_date", "bot", "speed"})
    if body.on is not None:
        if body.on and not s.template:
            raise HTTPException(422, "Save the backtest settings for the schedule first.")
        s.on = bool(body.on)
    await asyncio.to_thread(backtest_queue.save, state)
    return backtest_queue.view(state)


class ActivePickStart(BaseModel):
    date: str
    end_date: str | None = None
    universe: list[str]
    pick_time: str = "10:00"
    top_n: int = Field(default=10, ge=1, le=active_picks.MAX_TOP_N)
    rank: Literal["value", "rvol", "change", "vwap", "speed", "range"] = "rvol"
    bias: Literal["BOTH", "LONG", "SHORT", "ANY"] = "BOTH"
    min_value_cr: float = Field(default=5.0, ge=0, le=10000)
    #: Trade until this time each day ("HH:MM", 09:20-15:30; positions squared off there); None = 15:30.
    until: str | None = None
    bot: int = Field(default=1, ge=1, le=4)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    speed: int = 300
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: Where it was started (run_source.ORIGINS), saved on the run for the Backtests tab's source tag; display only.
    origin: str | None = Field(default=None, max_length=32)
    #: Last price (LTP) range in ₹ at the pick time; 0 = no bound (typed the wrong way round = swapped).
    price_min: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)
    price_max: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)


@app.post("/api/replay/active-picks")
async def replay_active_picks(body: ActivePickStart):
    """Backtest the Most active picks (active_picks.py): each past day, read every stock as the Most active card would
    have at the pick time from its 1-minute candles, rank them, take the top N and let the chosen bot trade only those
    from that minute to the square-off. Practice money; never sends an order, never changes a Trade list."""
    _refuse_desk_replay_in_market()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        pick_time, until = trend_picks.parse_window(body.pick_time, body.until)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if trend_compare.comparer().running or stock_rank.jobs().running:
        raise HTTPException(409, "A comparison or stock ranking is using the replay players. Stop it first or wait for it.")
    return await _start_trend_picks(
        body.bot, body.universe, day, end_day, pick_time, body.top_n, "BOTH", 5, body.speed,
        play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed, until=until, origin=body.origin,
        active={"rank": body.rank, "bias": body.bias, "min_value_cr": body.min_value_cr},
        price_min=body.price_min, price_max=body.price_max,
    )


class TrendPicksAuto(BaseModel):
    on: bool | None = None
    run_at: str | None = None
    pick_time: str | None = None
    direction: Literal["BULLISH", "BEARISH", "BOTH"] | None = None
    top_n: int | None = Field(default=None, ge=1, le=trend_picks.MAX_TOP_N)
    minutes: Literal[1, 3, 5, 10, 15] | None = None
    candles: Literal["NORMAL", "HA"] | None = None
    skip_candles: int | None = Field(default=None, ge=0, le=12)
    until: str | None = None
    bot: int | None = Field(default=None, ge=1, le=4)
    lists: list[Literal["armed", "fno", "nifty50", "nifty100", "niftybank"]] | None = Field(default=None, max_length=5)
    with_armed: bool | None = None
    play_handoffs: bool | None = None
    price_min: float | None = Field(default=None, ge=0, le=trend_picks.PRICE_LIMIT)
    price_max: float | None = Field(default=None, ge=0, le=trend_picks.PRICE_LIMIT)


@app.get("/api/trend-picks/auto")
async def trend_picks_auto_get():
    """The daily automatic strong-trend pick backtest (trend_picks.py): its settings and the last day it ran."""
    from dataclasses import asdict

    return asdict(trend_picks.load())


@app.put("/api/trend-picks/auto")
async def trend_picks_auto_put(body: TrendPicksAuto):
    from dataclasses import asdict

    try:
        return asdict(trend_picks.update(**body.model_dump()))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def _trend_picks_daily(s: trend_picks.AutoSettings, day: dt.date) -> tuple[int | None, str]:
    """The daily run (trend_picks.run): today's strong-trend picks backtested on the chosen bot, at full speed."""
    session = replays[s.bot]
    if session.status in ("LOADING", "PLAYING", "PAUSED"):
        return None, ""  # that bot's replay player is busy: try again on the next pass
    try:
        names = await _auto_symbols(False, s.lists)
        start, until = trend_picks.parse_window(s.pick_time, s.until)
        await _start_trend_picks(
            s.bot, names, day, day, start, s.top_n, s.direction, s.minutes, max(SPEEDS),
            play_handoffs=s.play_handoffs, with_armed=s.with_armed, candles=s.candles, until=until, skip_candles=s.skip_candles,
            origin="daily", price_min=s.price_min, price_max=s.price_max,
        )
    except HTTPException as exc:
        return None, f"not started: {exc.detail}"
    except Exception as exc:  # noqa: BLE001
        return None, f"not started: {exc}"
    which = {"BULLISH": "strong bullish", "BEARISH": "strong bearish"}.get(s.direction, "strong bullish and bearish")
    return session.run_id, f"backtested today's top {s.top_n} {which} picks at {s.pick_time} on Bot {s.bot}"


class TrendCompareStart(BaseModel):
    date: str
    end_date: str | None = None
    universe: list[str]
    #: 2-8 pick times (HH:MM, 09:20-14:30) to set side by side.
    times: list[str] = Field(min_length=trend_compare.MIN_TIMES, max_length=trend_compare.MAX_TIMES)
    top_n: int = Field(default=10, ge=1, le=trend_picks.MAX_TOP_N)
    direction: Literal["BULLISH", "BEARISH", "BOTH"] = "BOTH"
    minutes: Literal[1, 3, 5, 10, 15] = 5
    #: NORMAL = real candles, HA = the Trend quality read on Heikin Ashi candles (as the card's "Candles" menu).
    candles: Literal["NORMAL", "HA"] = "NORMAL"
    #: Today's first N candles left out of the trend read (the Trend quality card's "Skip today's first candles").
    skip_candles: int = Field(default=0, ge=0, le=chop_scan.MAX_SKIP_CANDLES)
    bot: int = Field(default=1, ge=1, le=4)
    lists: list[str] = Field(default_factory=list, max_length=5)
    #: Also trade the stocks on the bot's Trade list when the run starts, from 09:15 each day, next to the picked ones
    #: (replay.armed_part). False = only the picked ones.
    with_armed: bool = False
    play_handoffs: bool = True
    #: Stop each day at the bot's "Max trades / day", as live (replay.day_cap_part). Off = no such limit in this run.
    day_cap: bool = True
    #: A split or bonus inside the days: play today's price or the price then (split_adjust.py).
    price_basis: Literal["CURRENT", "OLD"] = "CURRENT"
    #: TREND (strong-trend picks, trend_picks.py) or ACTIVE (Most active picks, active_picks.py, with rank / bias /
    #: min_value_cr).
    source: Literal["TREND", "ACTIVE"] = "TREND"
    rank: Literal["value", "rvol", "change", "vwap", "speed", "range"] = "rvol"
    bias: Literal["BOTH", "LONG", "SHORT", "ANY"] = "BOTH"
    min_value_cr: float = Field(default=5.0, ge=0, le=10000)
    #: Trade until this time each day ("HH:MM", 09:20-15:30; positions squared off there); None = 15:30.
    until: str | None = None
    #: Last price (LTP) range in ₹ at the pick time; 0 = no bound (typed the wrong way round = swapped).
    price_min: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)
    price_max: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)


@app.post("/api/trend-picks/compare")
async def trend_compare_start(body: TrendCompareStart):
    """Compare pick times (trend_compare.py): the same strong-trend pick backtest once per time, one after another on
    the bot's replay player at full speed, then side by side. Practice money; never sends an order."""
    _refuse_desk_replay_in_market()
    comp = trend_compare.comparer()
    if comp.running:
        raise HTTPException(409, "A pick-time comparison is already running. Stop it first.")
    if stock_rank.jobs().running:
        raise HTTPException(409, "A stock ranking is running on the replay player. Stop it first or wait for it.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        times = trend_compare.clean_times(body.times)
        until = None
        for t in times:  # every time must come before 'Trade until'
            _, until = trend_picks.parse_window(t, body.until)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    eng = engine if body.bot == 1 else bot_engines.get(body.bot)
    if eng is None:
        raise HTTPException(404, f"No bot {body.bot}")
    cfg = eng.load_config()
    if (cfg.trading_mode or "PAPER").upper() == "LIVE":
        raise HTTPException(409, f"Switch {getattr(cfg, 'bot_name', None) or f'Bot {body.bot}'} to PAPER first.")
    names = [n for n in dict.fromkeys((s or "").strip().upper() for s in body.universe) if is_nse_symbol(n)]
    if not names:
        raise HTTPException(400, "Give at least one stock to pick from.")
    names = names[: trend_picks.MAX_UNIVERSE]
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the Settings page first.")
    item = trend_compare.new(
        day.isoformat(), end_day.isoformat(), times, body.top_n, body.direction, body.minutes, body.bot, len(names),
        lists=body.lists,
    )
    item["play_handoffs"] = body.play_handoffs
    item["candles"] = body.candles
    item["skip_candles"] = body.skip_candles
    item["until"] = until.strftime("%H:%M") if until else None
    lo, hi = trend_picks.price_range(body.price_min, body.price_max)
    item["price_min"], item["price_max"] = lo, hi
    active = (
        {"rank": body.rank, "bias": body.bias, "min_value_cr": body.min_value_cr} if body.source == "ACTIVE" else None
    )
    item["source"] = body.source
    if active:
        item["active"] = active
    trend_compare.put(item)
    session = replays[body.bot]

    async def start(at: str) -> int | None:
        h, m = at.split(":")
        await _start_trend_picks(
            body.bot, names, day, end_day, dt.time(int(h), int(m)), body.top_n, body.direction, body.minutes,
            max(SPEEDS), play_handoffs=body.play_handoffs, day_cap=body.day_cap, price_basis=body.price_basis, with_armed=body.with_armed, active=active, candles=body.candles,
            until=until, skip_candles=body.skip_candles, origin="pick_compare", price_min=lo, price_max=hi,
        )
        # The run id is known once the candles are in; wait for it (or for the load to fail).
        while session.run_id is None and session.status == "LOADING":
            await asyncio.sleep(1)
        if session.run_id is None:
            raise RuntimeError(session.error or f"the replay ended {session.status.lower()} before it started")
        return session.run_id

    def info() -> tuple[str, int | None]:
        return session.status, session.run_id

    async def stop() -> None:
        if session.status in trend_compare.BUSY:
            await session.stop("REPLAY_STOPPED")

    comp.start(item, start, info, stop)
    return item


def _compare_view(item: dict) -> dict:
    """A comparison with its side-by-side result (blocking: reads each run's trades)."""
    runs = {e["run_id"]: get_run(e["run_id"]) for e in item.get("runs") or [] if e.get("run_id") is not None}
    return {**item, "result": trend_compare.summarize(item, runs)}


@app.get("/api/trend-picks/compare")
async def trend_compare_list():
    """The saved pick-time comparisons, newest first (no results; open one for them)."""
    comp = trend_compare.comparer()
    items = list(reversed(trend_compare.load_all()))
    running_id = comp.current["id"] if comp.running and comp.current else None
    return {"running": running_id, "items": items}


@app.get("/api/trend-picks/compare/{cid}")
async def trend_compare_get(cid: int):
    comp = trend_compare.comparer()
    item = comp.current if comp.running and comp.current and comp.current["id"] == cid else trend_compare.get(cid)
    if item is None:
        raise HTTPException(404, "No such comparison")
    return await asyncio.to_thread(_compare_view, item)


@app.post("/api/trend-picks/compare/stop")
async def trend_compare_stop():
    """Stop the running comparison and its replay; the finished times stay."""
    comp = trend_compare.comparer()
    if not comp.running:
        return {"stopped": False}
    comp.stop()
    return {"stopped": True}


@app.delete("/api/trend-picks/compare/{cid}")
async def trend_compare_delete(cid: int):
    """Forget a comparison. Its runs stay in Backtests."""
    comp = trend_compare.comparer()
    if comp.running and comp.current and comp.current["id"] == cid:
        raise HTTPException(409, "Stop the comparison before deleting it.")
    if not trend_compare.delete(cid):
        raise HTTPException(404, "No such comparison")
    return {"deleted": cid}


class StockRankStart(BaseModel):
    date: str
    end_date: str | None = None
    #: The stocks to test (the card's scan lists), at most stock_rank.MAX_STOCKS.
    universe: list[str]
    bot: int = Field(default=1, ge=1, le=4)
    #: Stocks per backtest; the old 25-50 choices (a page loaded before) are cut to `stock_rank.MAX_BATCH`, a replay's
    #: 24-stock limit.
    batch: Literal[10, 15, 20, 24, 25, 30, 40, 50] = 24
    play_handoffs: bool = True
    lists: list[str] = Field(default_factory=list, max_length=5)
    #: A finished backtest of fixed stocks (at most stock_rank.MAX_BATCH): batch 1 is exactly its stocks, every batch
    #: plays that run's saved settings on its days, bot and start time, and batch 1's trades are matched against it.
    fixed_run: int | None = None
    #: Test only stocks whose last price (LTP) now is inside this ₹ range; 0 = no bound. The fixed run's stocks are
    #: always kept (batch 1 must replay them).
    price_min: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)
    price_max: float = Field(default=0.0, ge=0, le=trend_picks.PRICE_LIMIT)


async def _rank_prices(names: list[str]) -> dict[str, float]:
    """Last prices now for the stock ranking's price range: the bots' own, the desk's feed, else Groww's batched LTP
    (100 a call). Read-only."""
    from app.services import news_lists

    out: dict[str, float] = {}
    for i in range(0, len(names), 100):
        try:
            out.update(await news_lists.prices(names[i : i + 100]))
        except Exception:  # noqa: BLE001 - a stock without a price is left out and counted
            logging.getLogger("sma.stock_rank").exception("stock ranking: price read failed")
    return out


def _rank_reference(run_id: int) -> dict:
    """The fixed-stock backtest a ranking reproduces: its stocks, days, bot, start time and saved settings (blocking)."""
    run, saved, _pnl = _run_and_trades(run_id)
    if run is None:
        raise HTTPException(404, f"No backtest run #{run_id}")
    if isinstance(saved.get("scalp_pick"), dict):
        raise HTTPException(400, f"Run #{run_id} picked its stocks each day (a pick / auto-arm run). Pick a run of fixed stocks.")
    if (run.status or "").upper() != "FINISHED":
        raise HTTPException(400, f"Run #{run_id} did not finish ({(run.status or '').lower()}). Pick a finished run.")
    names = [x.upper() for x in (run.symbols or "").split(",") if x]
    if not names:
        raise HTTPException(400, f"Run #{run_id} has no stocks saved.")
    if len(names) > stock_rank.MAX_BATCH:
        raise HTTPException(400, f"Run #{run_id} has {len(names)} stocks; a batch holds at most {stock_rank.MAX_BATCH}.")
    return {"id": run_id, "symbols": names, "start_date": run.start_date, "end_date": run.end_date,
            "start_time": run.start_time or "09:15", "bot": int(saved.get("bot") or 1),
            "play_handoffs": bool(saved.get("play_handoffs")), "settings": saved}


@app.post("/api/stock-rank")
async def stock_rank_start(body: StockRankStart):
    """Stock ranking (stock_rank.py): backtest the bot's own strategy on many stocks, `batch` stocks per run, one run
    after another on its replay player at full speed, then rank the stocks. Practice money; never sends an order."""
    _refuse_desk_replay_in_market()
    jobs = stock_rank.jobs()
    if jobs.running:
        raise HTTPException(409, "A stock ranking is already running. Stop it first.")
    if trend_compare.comparer().running:
        raise HTTPException(409, "A pick-time comparison is running on the replay player. Stop it first or wait for it.")
    ref = await asyncio.to_thread(_rank_reference, body.fixed_run) if body.fixed_run else None
    if ref is not None:
        # The reference run decides the days, the bot and hand-offs, so batch 1 can play exactly what it played.
        body = body.model_copy(update={"date": ref["start_date"], "end_date": ref["end_date"], "bot": ref["bot"],
                                       "play_handoffs": ref["play_handoffs"]})
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    eng = engine if body.bot == 1 else bot_engines.get(body.bot)
    if eng is None:
        raise HTTPException(404, f"No bot {body.bot}")
    cfg = eng.load_config()
    if (cfg.trading_mode or "PAPER").upper() == "LIVE":
        raise HTTPException(409, f"Switch {getattr(cfg, 'bot_name', None) or f'Bot {body.bot}'} to PAPER first.")
    names = [n for n in dict.fromkeys((s or "").strip().upper() for s in body.universe) if is_nse_symbol(n)]
    if not names and ref is None:
        raise HTTPException(400, "Give at least one stock to test.")
    lo, hi = trend_picks.price_range(body.price_min, body.price_max)
    price_note = None
    if lo or hi:
        keep = set(ref["symbols"]) if ref else set()
        others = [n for n in names if n not in keep]
        got = await _rank_prices(others) if others else {}
        if others and not got:
            raise HTTPException(400, "Could not read the stocks' prices for the price range: log in to Groww on this "
                                     "server's Settings page, or clear the range.")
        inside = [n for n in others if trend_picks.price_ok(got.get(n), lo, hi)]
        no_price = sum(1 for n in others if n not in got)
        price_note = (f"{len(inside)} of {len(others)} stocks priced inside the range"
                      + (f" ({no_price} without a price left out)" if no_price else ""))
        names = [n for n in names if n in keep] + inside
        if not names:
            raise HTTPException(400, f"No stock is priced inside the range ({price_note}).")
    if ref is not None:
        names = ref["symbols"] + [n for n in names if n not in set(ref["symbols"])]
    names = names[: stock_rank.MAX_STOCKS]
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the Settings page first.")
    item = stock_rank.new(
        day.isoformat(), end_day.isoformat(), names, body.bot, body.batch, body.play_handoffs, lists=body.lists,
        fixed=ref["symbols"] if ref else None, ref_run=ref["id"] if ref else None,
        start_time=ref["start_time"] if ref else "09:15",
    )
    if lo or hi:
        item.update(price_min=lo, price_max=hi, price_note=price_note)
        stock_rank.put(item)
    _play_rank(item)
    return item


def _rank_batch_settings(item: dict, symbols: list[str], ref: dict) -> dict:
    """A ranking batch's settings when it reproduces a fixed-stock run: that run's saved settings unchanged (played as
    saved, like "Backtest these settings" with no change), tagged as the ranking's."""
    settings = miss_tune.tuned_settings(ref["settings"], {}, int(ref["id"]))
    settings["origin"] = "stock_rank"
    mine = [s.upper() for s in symbols] == [s.upper() for s in item.get("fixed") or []]
    settings["run_note"] = (f"Stock ranking #{item['id']}: " + ("your fixed stocks again" if mine else f"{len(symbols)} other stocks")
                            + f" with run #{ref['id']}'s settings")
    return settings


def _play_rank(item: dict) -> None:
    """Play a ranking job's WAITING batches one after another on its bot's replay player (new and resumed jobs)."""
    jobs = stock_rank.jobs()
    bot = int(item.get("bot") or 1)
    session = replays[bot]
    day, end_day = item["start_date"], item["end_date"]
    play_handoffs = bool(item.get("play_handoffs"))

    ref_run = item.get("ref_run")

    async def start(symbols: list[str]) -> int | None:
        if ref_run:
            # Every batch plays the fixed-stock run's own saved settings (not the bot's row, which may have changed
            # since), on its start time: batch 1 then reproduces that run, and every other stock meets the same strategy.
            ref = await asyncio.to_thread(_rank_reference, int(ref_run))
            settings = _rank_batch_settings(item, symbols, ref)
            cfg = (engine if bot == 1 else bot_engines[bot]).load_config()
            await session.begin(_history_broker(), symbols, dt.date.fromisoformat(day), parse_start(ref["start_time"]),
                                max(SPEEDS), end_day=dt.date.fromisoformat(end_day), settings=settings, bot=bot,
                                bot_name=getattr(cfg, "bot_name", None) or f"Bot {bot}")
        else:
            await replay_start(
                ReplayStart(
                    date=day, end_date=end_day, symbols=symbols, bot=bot,
                    speed=max(SPEEDS), play_handoffs=play_handoffs, origin="stock_rank",
                    day_cap=False,  # a batch of many stocks is measured stock by stock: a day limit would starve most
                )
            )
        while session.run_id is None and session.status == "LOADING":
            await asyncio.sleep(1)
        if session.run_id is None:
            raise RuntimeError(session.error or f"the replay ended {session.status.lower()} before it started")
        return session.run_id

    def info() -> tuple[str, int | None]:
        return session.status, session.run_id

    async def stop() -> None:
        if session.status in trend_compare.BUSY:
            await session.stop("REPLAY_STOPPED")

    jobs.start(item, start, info, stop, key="symbols", save=stock_rank.put)


@app.post("/api/stock-rank/{jid}/resume")
async def stock_rank_resume(jid: int):
    """Play the batches of a stopped or interrupted ranking that did not finish (each as a fresh run on the same days,
    bot and settings); the finished batches stay. Practice money; never sends an order."""
    _refuse_desk_replay_in_market()
    jobs = stock_rank.jobs()
    if jobs.running:
        raise HTTPException(409, "A stock ranking is already running. Stop it first.")
    if trend_compare.comparer().running:
        raise HTTPException(409, "A pick-time comparison is running on the replay player. Stop it first or wait for it.")
    item = stock_rank.get(jid)
    if item is None:
        raise HTTPException(404, "No such ranking")
    if not stock_rank.resumable(item):
        raise HTTPException(409, "This ranking has nothing left to play.")
    bot = int(item.get("bot") or 1)
    eng = engine if bot == 1 else bot_engines.get(bot)
    if eng is None or bot not in replays:
        raise HTTPException(404, f"No bot {bot}")
    cfg = eng.load_config()
    if (cfg.trading_mode or "PAPER").upper() == "LIVE":
        raise HTTPException(409, f"Switch {getattr(cfg, 'bot_name', None) or f'Bot {bot}'} to PAPER first.")
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the Settings page first.")
    item = stock_rank.for_resume(item)
    _play_rank(item)
    return item


@app.get("/api/stock-rank")
async def stock_rank_list():
    """The saved ranking jobs, newest first (no rankings; open one for it)."""
    jobs = stock_rank.jobs()
    running_id = jobs.current["id"] if jobs.running and jobs.current else None
    return {"running": running_id, "items": list(reversed(stock_rank.load_all()))}


@app.get("/api/stock-rank/{jid}")
async def stock_rank_get(jid: int, earlier_days: int = Query(0, ge=0, le=90)):
    """One job with its stock ranking; `earlier_days` also counts the bot's finished backtests of those last days."""
    jobs = stock_rank.jobs()
    item = jobs.current if jobs.running and jobs.current and jobs.current["id"] == jid else stock_rank.get(jid)
    if item is None:
        raise HTTPException(404, "No such ranking")
    return await asyncio.to_thread(stock_rank.view, item, earlier_days)


@app.post("/api/stock-rank/stop")
async def stock_rank_stop():
    jobs = stock_rank.jobs()
    if not jobs.running:
        return {"stopped": False}
    jobs.stop()
    return {"stopped": True}


@app.delete("/api/stock-rank/{jid}")
async def stock_rank_delete(jid: int):
    """Forget a ranking. Its runs stay in Backtests."""
    jobs = stock_rank.jobs()
    if jobs.running and jobs.current and jobs.current["id"] == jid:
        raise HTTPException(409, "Stop the ranking before deleting it.")
    if not stock_rank.delete(jid):
        raise HTTPException(404, "No such ranking")
    return {"deleted": jid}


@app.post("/api/replay/start")
async def replay_start(body: ReplayStart):
    """Practice on a past day's Groww candles with one bot's settings. Never sends an order."""
    _refuse_desk_replay_in_market()
    if body.bot == mcx_replay.BOT:
        return await _mcx_replay_start(body)
    eng = engine if body.bot == 1 else bot_engines.get(body.bot)
    if eng is None:
        raise HTTPException(404, f"No bot {body.bot}")
    cfg = backtest_settings.apply(eng.load_config(), body.bot)
    bot_label = getattr(cfg, "bot_name", None) or f"Bot {body.bot}"
    if (cfg.trading_mode or "PAPER").upper() == "LIVE":
        raise HTTPException(409, f"Switch {bot_label} to PAPER before replaying its settings.")
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(body.date, body.end_date, allow_today=_replay_today_ok())
        start = parse_start(body.start)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    cut = session_cut(day)
    if day == end_day and dt.datetime.combine(day, start, tzinfo=IST) >= cut:
        raise HTTPException(400, f"Today has closed candles only up to {cut:%H:%M} IST: pick an earlier start time.")
    if body.as_armed:
        symbols = []
        cid = arm_log.config_id_of(body.bot)
        day_at = day
        while day_at <= end_day:
            for name in arm_log.windows(cid, day_at):
                if name not in symbols:
                    symbols.append(name)
            day_at += dt.timedelta(days=1)
        if not symbols:
            raise HTTPException(400, f"{bot_label} had no stock armed on those days in the arm log.")
        symbols = symbols[:MAX_TRADE_SYMBOLS]
        start = parse_start("09:15")
    elif body.symbols:
        symbols = []
        for raw in body.symbols:
            name = (raw or "").strip().upper()
            if not is_nse_symbol(name):
                raise HTTPException(400, f"{raw!r} is not an NSE trading symbol.")
            if name not in symbols:
                symbols.append(name)
        if len(symbols) > MAX_TRADE_SYMBOLS:
            raise HTTPException(400, f"Replay at most {MAX_TRADE_SYMBOLS} stocks at once.")
    else:
        symbols = trade_names(cfg)
    if not symbols:
        raise HTTPException(400, "Arm at least one stock in the Stocks panel first.")
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the desk Settings page first.")
    session = _replay_for(body.bot)
    await session.begin(
        _history_broker(),
        symbols,
        day,
        start,
        body.speed,
        end_day=end_day,
        settings={
            **settings_snapshot(cfg),
            "stock_settings": stock_settings(cfg),
            "bot": body.bot,
            "bot_name": bot_label,
            **({"as_armed": True} if body.as_armed else {}),
            **({"play_handoffs": True} if body.play_handoffs else {}),
            **day_cap_part(cfg, body.day_cap),
            "price_basis": body.price_basis,
            **({"origin": run_source.clean(body.origin)} if run_source.clean(body.origin) else {}),
            **({"from_run": body.from_run} if body.from_run else {}),
            **({"run_note": body.run_note.strip()} if body.run_note and body.run_note.strip() else {}),
        },
        bot=body.bot,
        bot_name=bot_label,
    )
    return session.info()


async def _mcx_replay_start(body: ReplayStart) -> dict:
    """A backtest of MCX days on the MCX desk's settings (mcx_replay.py). Practice money; never sends an order.

    Candles: Groww's 1-minute candles of each commodity's contract when the desk's Groww session serves MCX, else
    simulated sessions (the run and the replay bar say which)."""
    ensure_mcx_config()
    cfg = mcx_engine.load_config()
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    try:
        day, end_day = parse_replay_range(
            body.date, body.end_date, allow_today=_replay_today_ok(), close=mcx_replay.close_time
        )
        start = mcx_replay.parse_start(body.start)
        symbols = mcx_replay.clean_symbols(body.symbols) if body.symbols else trade_names(cfg)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if start > mcx_replay.last_start(day):
        raise HTTPException(400, f"Start by {mcx_replay.last_start(day):%H:%M} IST: MCX closed at {mcx_replay.close_time(day):%H:%M} that day.")
    cut = session_cut(day, None, mcx_replay.close_time(day))
    if day == end_day and dt.datetime.combine(day, start, tzinfo=IST) >= cut:
        raise HTTPException(400, f"Today has closed candles only up to {cut:%H:%M} IST: pick an earlier start time.")
    if not symbols:
        raise HTTPException(400, "Arm at least one commodity on the MCX desk first.")
    mcx_replay.multiplier = mcx_engine.feed.multiplier
    session = _replay_for(mcx_replay.BOT)
    await session.begin(
        None,
        symbols,
        day,
        start,
        body.speed,
        end_day=end_day,
        settings={
            **settings_snapshot(cfg),
            "stock_settings": stock_settings(cfg),
            "bot": mcx_replay.BOT,
            "bot_name": mcx_replay.NAME,
            **day_cap_part(cfg, body.day_cap),
            **({"origin": run_source.clean(body.origin)} if run_source.clean(body.origin) else {}),
            **({"from_run": body.from_run} if body.from_run else {}),
            **({"run_note": body.run_note.strip()} if body.run_note and body.run_note.strip() else {}),
        },
        bot=mcx_replay.BOT,
        bot_name=mcx_replay.NAME,
    )
    return session.info()


class ReplayResume(BaseModel):
    run_id: int
    speed: int = 60


@app.get("/api/replay/resumable")
async def replay_resumable(bot: int = 1):
    """This bot's runs cut short (a restart, or Stop) with days left to play, newest first."""
    _replay_for(bot)
    return resumable_runs(bot)


@app.post("/api/replay/resume")
async def replay_resume(body: ReplayResume, bot: int = 1):
    """Carry on a cut-short run from the first day it had not finished, with its saved settings."""
    _refuse_desk_replay_in_market()
    runs = {r["id"]: r for r in resumable_runs(None)}
    found = runs.get(body.run_id)
    if found is None:
        raise HTTPException(404, f"Run #{body.run_id} cannot be resumed (finished, deleted, or a Scalp-page backtest started before it could be resumed).")
    run_bot = int(found["bot"])
    if run_bot != int(bot):
        whose = "the MCX desk" if run_bot == mcx_replay.BOT else f"Bot {run_bot}"
        raise HTTPException(409, f"Run #{body.run_id} belongs to {whose}. Resume it from that desk.")
    if run_bot == mcx_replay.BOT:
        if body.speed not in SPEEDS:
            raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
        if any(s.run_id == body.run_id and s.active for s in replays.values()):
            raise HTTPException(409, "That run is already playing.")
        session = _replay_for(run_bot)
        try:
            await session.resume(None, body.run_id, body.speed)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return session.info()
    eng = engine if run_bot == 1 else bot_engines.get(run_bot)
    if eng is None:
        raise HTTPException(404, f"No bot {run_bot}")
    cfg = eng.load_config()
    if (cfg.trading_mode or "PAPER").upper() == "LIVE":
        raise HTTPException(409, f"Switch {getattr(cfg, 'bot_name', None) or f'Bot {run_bot}'} to PAPER before replaying.")
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    if any(s.run_id == body.run_id and s.active for s in replays.values()):
        raise HTTPException(409, "That run is already playing.")
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the desk Settings page first.")
    session = _replay_for(run_bot)
    try:
        await session.resume(_history_broker(), body.run_id, body.speed)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return session.info()


@app.get("/api/replay/compare")
async def replay_compare(runs: str, base: int | None = None, basis: Literal["gross", "net"] = "gross"):
    """Compare 2-8 backtest runs (backtest_compare.py): on the days and stocks they all played, which run is best and
    how sure, by stock, by day, by exit reason, and the settings each run changed against the base. Read-only."""
    try:
        ids = [int(x) for x in runs.replace(" ", "").split(",") if x]
    except ValueError as exc:
        raise HTTPException(400, "runs must be run numbers separated by commas, e.g. 12,15,18") from exc
    try:
        return await asyncio.to_thread(backtest_compare.compare, ids, base, basis)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _leader_runs(book: str | None) -> list[dict]:
    return stock_leaders.live_runs(book) if book else stock_leaders.all_runs()


@app.get("/api/replay/stock-leaders/options")
async def replay_stock_leaders_options(book: Literal["LIVE", "PAPER", "RESEARCH"] | None = None):
    """Best stocks across backtests (stock_leaders.py): the filter choices (strategies, bots, sources, dates) and every
    run, light. `book` = the bots' own trades of that book instead of backtests. Read-only."""
    runs = await asyncio.to_thread(_leader_runs, book)
    return {**stock_leaders.options(runs), "runs": runs}


@app.get("/api/replay/stock-leaders")
async def replay_stock_leaders(
    start: str | None = None, end: str | None = None, bots: str = "", strategies: str = "", sources: str = "",
    runs: str = "", starred: bool = False, basis: Literal["gross", "net"] = "gross", min_days: int = Query(0, ge=0, le=60),
    book: Literal["LIVE", "PAPER", "RESEARCH"] | None = None,
):
    """Best stocks across backtests (or, with `book`, the bots' own trades): every saved backtest the filters keep, one row per stock (days, green days, P&L,
    in how many runs / strategies it made money, its day-by-day P&L, a verdict), best first. Read-only, no order."""
    try:
        first, last = stock_leaders.check_date(start), stock_leaders.check_date(end)
    except ValueError as exc:
        raise HTTPException(400, "Dates must be YYYY-MM-DD.") from exc
    if first and last and last < first:
        raise HTTPException(400, "The end date is before the start date.")
    every = await asyncio.to_thread(_leader_runs, book)
    picked = stock_leaders.pick_runs(
        every, start=first, end=last, bots=stock_leaders.parse_list(bots, int), strategies=stock_leaders.parse_list(strategies),
        sources=stock_leaders.parse_list(sources), run_ids=stock_leaders.parse_list(runs, int), starred=starred,
    )
    trades = (await asyncio.to_thread(stock_leaders.load_live_trades, book, picked) if book
              else await asyncio.to_thread(stock_leaders.load_trades, [r["id"] for r in picked]))
    result = await asyncio.to_thread(stock_leaders.analyze, picked, trades, start=first, end=last, basis=basis, min_days=min_days)
    return {**result, "runs": [r["id"] for r in picked]}


def _run_ids(runs: str) -> list[int]:
    try:
        return [int(x) for x in runs.replace(" ", "").split(",") if x]
    except ValueError as exc:
        raise HTTPException(400, "runs must be run numbers separated by commas, e.g. 12,15,18") from exc


@app.get("/api/replay/compare/trades")
async def replay_compare_trades(runs: str, base: int | None = None, basis: Literal["gross", "net"] = "gross"):
    """The comparison trade by trade (backtest_detail.py): each run's wins and losers, time in the trade, every
    trade with its entry / exit reason and the buyers % at its entry, how far the runs took the same trades, and
    plain-words takeaways. Read-only."""
    try:
        return await asyncio.to_thread(backtest_detail.detail, _run_ids(runs), base, basis)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/replay/compare/stock")
async def replay_compare_stock(runs: str, symbol: str, day: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$")):
    """One stock on one replayed day in each run: P&L minute by minute, its trades, and the buyers % reads. Read-only."""
    return await asyncio.to_thread(backtest_detail.stock_day, _run_ids(runs), symbol, day)


@app.get("/api/replay/compare/live-days")
async def replay_compare_live_days(bot: int = Query(1, ge=1, le=5), book: Literal["LIVE", "PAPER", "RESEARCH"] = "LIVE",
                                   limit: int = Query(60, ge=1, le=200)):
    """The recent days a bot's own book (NSE live, practice or the research desk) traded, each with the id the Compare
    page takes for it (live_book.py: negative), so a real day can be compared with a backtest of it. Read-only."""
    try:
        return await asyncio.to_thread(live_book.days_with_trades, bot, book, limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/replay/live-results")
async def replay_live_results(
    bot: int = Query(1, ge=0, le=5), book: Literal["LIVE", "PAPER", "RESEARCH"] = "LIVE",
    by: Literal["day", "week", "month", "range"] = "day",
    start: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"), end: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    limit: int = Query(30, ge=1, le=90),
):
    """The blotter's Live results tab (live_book.listing): a bot's real days (0 = all bots) per day, week, month or the
    picked dates, each row shaped like a backtest run with a negative id every run page takes. Read-only."""
    try:
        return await asyncio.to_thread(live_book.listing, bot, book, by, start, end, limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/replay/runs")
async def replay_runs(limit: int = 50):
    """Every replay run with its totals and the settings it used."""
    return await asyncio.to_thread(list_runs, max(1, min(limit, 500)))


@app.get("/api/replay/best-pairs")
async def replay_best_pairs(ids: str = Query(..., max_length=4000), basis: Literal["gross", "net"] = "gross"):
    """The Backtests list's "Best stop / target" column: each run's best day stop loss + target (its analysis page's
    "Best pair"), kept once worked out. `pending` = runs still to work out: ask again. Read-only (run_analysis.py)."""
    import run_analysis

    try:
        run_ids = [int(x) for x in ids.split(",") if x.strip()][:500]
    except ValueError:
        raise HTTPException(400, "ids are run numbers, separated by commas") from None
    return await asyncio.to_thread(run_analysis.best_pairs, run_ids, basis)


@app.get("/api/replay/runs/{run_id}")
async def replay_run(run_id: int):
    """One run: day-wise P&L and the settings it used."""
    run = get_run(run_id)
    if run is None:
        raise HTTPException(404, "No such replay run")
    return run


@app.get("/api/replay/runs/{run_id}/analysis")
async def replay_run_analysis(run_id: int, basis: Literal["gross", "net"] = "gross"):
    """One run looked at closely: day-wise and stock-wise P&L, each day's high / low, stocks that lost or made money on
    every day. Read-only (run_analysis.py)."""
    import run_analysis

    out = await asyncio.to_thread(run_analysis.analyze, run_id, basis)
    if out is None:
        raise HTTPException(404, "No such replay run")
    return out


@app.get("/api/replay/runs/{run_id}/skips")
async def replay_run_skips(run_id: int):
    """A run's missed entries (skip_log.py): every signal the bot did not take, with the reasons, added up by reason,
    stock, day and half hour, and what the price did afterwards. Read-only; nothing is replayed or ordered."""

    def read() -> dict | None:
        from models import TradeLog

        with session_factory()() as db:
            if live_book.find(db, run_id) is None:
                return None
            trades = db.query(TradeLog).filter(*live_book.trade_filter(run_id)).count()
        return {"run_id": run_id, **skip_log.analyze(_missed_of(run_id), trades)}

    out = await asyncio.to_thread(read)
    if out is None:
        raise HTTPException(404, "No such replay run")
    return out


def _missed_of(run_id: int) -> list[dict]:
    """A run's missed entries; for a bot's real days (a negative id, live_book.py) what the live desks kept, with
    today's so far."""
    if not live_book.is_live(run_id):
        return skip_log.for_run(run_id)
    _save_live_skips()
    return live_book.skips(run_id)


def _run_and_trades(run_id: int):
    from models import TradeLog
    from replay import _run_settings

    with session_factory()() as db:
        run = live_book.find(db, run_id)
        if run is None:
            return None, None, None
        rows = db.query(TradeLog.gross_pnl, TradeLog.net_pnl, TradeLog.exit_reason).filter(
            *live_book.trade_filter(run_id), TradeLog.exit_price.isnot(None)).all()
        pnl = {"gross": sum(float(r[0] or 0) for r in rows if r[2] != "REPLAY_STOPPED"),
               "net": sum(float(r[1] or 0) for r in rows if r[2] != "REPLAY_STOPPED"),
               "trades": sum(1 for r in rows if r[2] != "REPLAY_STOPPED")}
        settings = _run_settings(run)
        if live_book.is_live(run_id):
            settings = {**settings, **live_book.played_settings(db, run_id, STOCK_FIELDS)}
        return run, settings, pnl


def _run_trade_spans(run_id: int) -> list[dict]:
    """The run's closed trades as {id, symbol, day, entry_ts, exit_ts, gross, net} (miss_tune: one trade per stock at a
    time). Times are saved as IST wall time."""
    from models import TradeLog

    def ts(when):
        if when is None:
            return None
        return int((when if when.tzinfo else when.replace(tzinfo=IST)).timestamp())

    out = []
    with session_factory()() as db:
        q = db.query(TradeLog.id, TradeLog.symbol, TradeLog.entry_time, TradeLog.exit_time, TradeLog.gross_pnl,
                     TradeLog.net_pnl, TradeLog.exit_reason).filter(*live_book.trade_filter(run_id))
        for tid, symbol, entry, exit_, gross, net, why in q.all():
            if why == "REPLAY_STOPPED" or entry is None:
                continue
            start = ts(entry)
            out.append({"id": tid, "symbol": symbol, "day": dt.datetime.fromtimestamp(start, IST).date().isoformat(),
                        "entry_ts": start, "exit_ts": ts(exit_) or start, "gross": float(gross or 0),
                        "net": float(net or 0)})
    return out


@app.get("/api/replay/runs/{run_id}/skips/tune")
async def replay_run_skips_tune(run_id: int):
    """Find better settings from the run's missed entries (miss_tune.py): loosen the checks one change at a time and keep
    the combination whose let-through trades would have made the most, held to the day's end, after charges. An
    estimate; nothing is saved, replayed or ordered."""

    def work() -> dict | None:
        run, settings, pnl = _run_and_trades(run_id)
        if run is None:
            return None
        rows = skip_log.analyze(_missed_of(run_id), pnl["trades"])["rows"]
        miss_follow.follow_all(rows, settings)  # the run's stop / target / square-off on cached candles; no download
        return {"run_id": run_id, **miss_tune.tune(rows, settings, pnl, _run_trade_spans(run_id))}

    out = await asyncio.to_thread(work)
    if out is None:
        raise HTTPException(404, "No such replay run")
    return out


class TuneBacktest(BaseModel):
    changes: dict
    speed: int = 300
    #: A bot's real days (a negative run id): whose replay player plays them, 1-4 and in PAPER. Blank = its own, else
    #: the first free one.
    bot: int | None = Field(default=None, ge=1, le=4)


#: The fields "Backtest these settings" may change, and their types (miss_tune.KNOBS plus the RSI range).
_TUNE_FIELDS: dict[str, type] = {
    **{name: bool for k in miss_tune.KNOBS for name, v in k.off.items() if isinstance(v, bool)},
    **{k.level: float for k in miss_tune.KNOBS if k.level},
    **{f"rsi_{s}_{e}": float for s in ("long", "short") for e in ("min", "max")},
}


def _live_days_player(book: dict, want: int | None) -> tuple[int, ReplaySession]:
    """The replay player for a bot's real days. The days carry their own settings, so any PAPER bot's player can play
    them: a LIVE bot itself is never replayed."""

    def mode(n: int) -> str:
        eng = engine if n == 1 else bot_engines.get(n)
        return "" if eng is None else (eng.load_config().trading_mode or "PAPER").upper()

    def busy(n: int) -> bool:
        return _replay_for(n).status in ("LOADING", "PLAYING", "PAUSED")

    if want is not None:
        if mode(want) != "PAPER":
            raise HTTPException(409, f"Bot {want} trades LIVE, so its replay player cannot be used. Pick a bot in PAPER.")
        if busy(want):
            raise HTTPException(409, f"Bot {want} is already playing a backtest: stop it first, or pick another bot.")
        return want, _replay_for(want)
    order = [n for n in (book["bot"], 1, 2, 3, 4) if 1 <= n <= 4]
    free = [n for n in order if mode(n) == "PAPER"]
    if not free:
        raise HTTPException(409, "Bots 1-4 are all LIVE: a backtest needs one bot in PAPER to play on.")
    for n in free:
        if not busy(n):
            return n, _replay_for(n)
    raise HTTPException(409, "Every PAPER bot is already playing a backtest: stop one first.")


async def _replay_live_days(run_id: int, changes: dict, speed: int, want: int | None) -> dict:
    """Backtest a bot's real days (live_book.py) with the settings its trades were entered with, plus any changes: the
    stocks armed on that bot then, each while it was armed, at the quantities it traded. Nothing of the bot is read for
    the play or changed; practice money, never an order."""
    try:
        book = live_book.decode(run_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    if book["book"] != "RESEARCH" and not book["bot"]:
        raise HTTPException(400, "Pick one bot: all bots together did not trade one set of settings.")
    run, played, _pnl = await asyncio.to_thread(_run_and_trades, run_id)
    traded = [x for x in (run.symbols or "").split(",") if x] if run else []
    if not run or not run.days_total:
        raise HTTPException(400, "That bot closed no trade on those days.")
    strategy = {k: v for k, v in played.items() if k in SNAPSHOT_FIELDS}
    if len(strategy) < 5:
        raise HTTPException(400, "Those trades were saved before the app kept each trade's settings, so they cannot be played again.")
    days = [d for d in run.days.split(",") if d]
    try:
        day, end_day = parse_replay_range(days[0], days[-1], allow_today=_replay_today_ok())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    bot, session = _live_days_player(book, want)
    desk = live_book.desks(run_id)[0]
    sources: dict[str, str] = {}
    armed: list[str] = []
    cid = arm_log.config_id_of(desk)

    def arms() -> None:
        at = day
        while at <= end_day:
            armed.extend(s for s in arm_log.windows(cid, at) if s not in armed)
            sources.update({r["symbol"]: r["source"] for r in arm_log.rows(cid, at) if r.get("source")})
            at += dt.timedelta(days=1)

    await asyncio.to_thread(arms)
    if not armed:
        raise HTTPException(400, "The arm log has no stock armed on that bot on those days, so they cannot be played again.")
    own_bot = _desk_engine(desk)
    first = [s for s in traded if s in armed]
    symbols = [*first, *(s for s in armed if s not in first)][:MAX_TRADE_SYMBOLS]
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the desk Settings page first.")
    name = live_book.label(run_id)
    settings = miss_tune.tuned_settings({**strategy_defaults(), **strategy, "stock_settings": played.get("stock_settings") or {}}, changes, run_id)
    settings.pop("from_run", None)
    fills = await asyncio.to_thread(fill_model.snapshot, symbols)
    label = f"{live_book.BOOK_WORD['RESEARCH'].capitalize() if desk == 'research' else 'Bot ' + desk} real days"
    lines = ", ".join(f"{k} → {v}" for k, v in changes.items())
    settings.update({
        "bot": bot, "bot_name": label, "origin": "live_days", "as_armed": True, "armed_of": desk,
        "trade_sources": json.dumps(sources), "price_basis": split_adjust.CURRENT,
        "run_note": f"{name} played again" + (f" with {lines}" if lines else " with the settings it traded then"),
        **day_cap_part(own_bot.load_config(), True), **({"fill_model": fills} if fills else {}),
    })
    await session.begin(_history_broker(), symbols, day, parse_start("09:15"), speed, end_day=end_day,
                        settings=settings, bot=bot, bot_name=label)
    return {**session.info(), "bot": bot}


@app.post("/api/replay/runs/{run_id}/tune-backtest")
async def replay_run_tune_backtest(run_id: int, body: TuneBacktest):
    """Play the run's days again with its saved settings plus the changes found from its missed entries. Only this new
    run uses them: the bot's own settings are not touched. Practice money; never sends an order."""
    _refuse_desk_replay_in_market()
    changes: dict = {}
    for name, value in (body.changes or {}).items():
        if name == "pressure_entry":
            if str(value).upper() != "OFF":
                raise HTTPException(400, "pressure_entry can only be turned OFF here.")
            changes[name] = "OFF"
            continue
        kind = _TUNE_FIELDS.get(name)
        if kind is None:
            raise HTTPException(400, f"{name} cannot be changed from the missed entries.")
        if kind is bool:
            changes[name] = bool(value)
        else:
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise HTTPException(400, f"{name} must be a number.") from None
            if not 0 <= number <= 100:
                raise HTTPException(400, f"{name} must be between 0 and 100.")
            changes[name] = number
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    if live_book.is_live(run_id):
        return await _replay_live_days(run_id, changes, body.speed, body.bot)
    if not changes:
        raise HTTPException(400, "No change to test.")
    run, saved, _pnl = await asyncio.to_thread(_run_and_trades, run_id)
    if run is None:
        raise HTTPException(404, "No such replay run")
    bot = int(saved.get("bot") or 1)
    eng = engine if bot == 1 else bot_engines.get(bot)
    if eng is None:
        raise HTTPException(404, f"No bot {bot}")
    cfg = eng.load_config()
    bot_label = getattr(cfg, "bot_name", None) or f"Bot {bot}"
    if (cfg.trading_mode or "PAPER").upper() == "LIVE":
        raise HTTPException(409, f"Switch {bot_label} to PAPER before replaying its settings.")
    session = _replay_for(bot)
    if session.status in ("LOADING", "PLAYING", "PAUSED"):
        raise HTTPException(409, f"{bot_label} is already playing a backtest: stop it first.")
    days = [dt.date.fromisoformat(d) for d in (run.days or "").split(",") if d]
    if not days:
        raise HTTPException(400, f"Run #{run_id} has no days saved.")
    settings = miss_tune.tuned_settings(saved, changes, run_id)
    pick = settings.get("scalp_pick") if isinstance(settings.get("scalp_pick"), dict) else None
    rule = None
    symbols = [x for x in (run.symbols or "").split(",") if x]
    if pick is not None:
        from scalp_picks import resumable as pick_resumable, rule_from_dict

        if not pick_resumable(pick):
            raise HTTPException(400, f"Run #{run_id} did not save the stocks it picks from, so it cannot be played again.")
        symbols = [x for x in pick.get("universe_symbols") or [] if isinstance(x, str) and x]
        rule = rule_from_dict(pick, int(settings.get("sma_fast") or 9), int(settings.get("sma_slow") or 21))
    if not symbols:
        raise HTTPException(400, f"Run #{run_id} has no stocks saved.")
    if not engine.broker.token:
        engine.broker.adopt_saved_session()
    if not engine.broker.token:
        raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the desk Settings page first.")
    lines = [f"{k} → {v}" for k, v in changes.items()]
    settings["run_note"] = f"Best settings test from run #{run_id}: " + ", ".join(lines)
    start = parse_start(run.start_time or "09:15")
    await session.begin(_history_broker(), symbols, days[0], start, body.speed, end_day=days[-1], settings=settings,
                        rule=rule, bot=bot, bot_name=bot_label)
    return session.info()


class ReplayExtend(BaseModel):
    run_id: int
    end_date: str | None = None  # the last day to add; blank = the latest finished day
    speed: int = 300


def _latest_closed_day(close=None) -> dt.date:
    """The last weekday whose session has closed (today once past its close, as the replay's range check reads it)."""
    day = dt.datetime.now(IST).date()
    for _ in range(10):
        if day.weekday() < 5:
            try:
                parse_replay_day(day.isoformat(), None, False, close(day) if close else None)
                return day
            except ValueError:
                pass
        day -= dt.timedelta(days=1)
    return day


def _carry_wait_note(last_day: str, latest: dt.date, close=None) -> str:
    """Why nothing can be added yet, and when it can (a day is added only once its session has closed)."""
    now = dt.datetime.now(IST)
    nxt = dt.date.fromisoformat(last_day) + dt.timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += dt.timedelta(days=1)
    shut = close(nxt) if close else dt.time(15, 30)
    when = (f"today after the market closes at {shut:%H:%M} IST" if nxt == now.date()
            else f"after its market closes at {shut:%H:%M} IST")
    return (f"It already plays up to {dt.date.fromisoformat(last_day):%a %d %b}, the latest finished trading day. "
            f"The next day, {nxt:%a %d %b}, can be added {when}.")


@app.get("/api/replay/runs/{run_id}/extendable")
async def replay_run_extendable(run_id: int):
    """Can this run be carried on past its last day? Its last day, the next day it would play and the latest day."""
    found = await asyncio.to_thread(replay_extendable, run_id)
    if found is None:
        return {"ok": False, "why": "Only a run that has played all its days and is not playing can be carried on."}
    close = mcx_replay.close_time if found["bot"] == mcx_replay.BOT else None
    latest = _latest_closed_day(close)
    added = replay_extend_days([dt.date.fromisoformat(found["last_day"])], latest)
    return {**found, "ok": bool(added), "next_day": added[0].isoformat() if added else None,
            "latest": latest.isoformat(), "days_to_add": len(added),
            "why": None if added else _carry_wait_note(found["last_day"], latest, close)}


@app.post("/api/replay/extend")
async def replay_extend(body: ReplayExtend):
    """Carry a finished run on from the day after its last day (owner's request: a run to 30 Nov carried on from
    1 Dec, so one run covers 1 Nov to today), with the settings it was started with. Practice money; no order."""
    _refuse_desk_replay_in_market()
    found = await asyncio.to_thread(replay_extendable, body.run_id)
    if found is None:
        raise HTTPException(409, f"Run #{body.run_id} cannot be carried on: only a run that has played all its days and "
                                 "is not playing can (a run cut short: Resume it first).")
    run_bot = int(found["bot"])
    close = mcx_replay.close_time if run_bot == mcx_replay.BOT else None
    last = dt.date.fromisoformat(found["last_day"])
    try:
        if body.end_date and body.end_date.strip():
            until = dt.date.fromisoformat(body.end_date.strip())
            while until.weekday() >= 5 and until > last:
                until -= dt.timedelta(days=1)
            parse_replay_day(until.isoformat(), None, _replay_today_ok(), close(until) if close else None)
        else:
            until = _latest_closed_day(close)
    except ValueError as exc:
        raise HTTPException(400, str(exc) or "Pick the last day as YYYY-MM-DD.") from exc
    added = replay_extend_days([last], until)
    if not added:
        raise HTTPException(400, f"Run #{body.run_id}: " + _carry_wait_note(found["last_day"], until, close))
    if (added[-1] - added[0]).days > MAX_RANGE_DAYS:
        raise HTTPException(400, f"Carry it on at most {MAX_RANGE_DAYS} days at a time, then carry it on again.")
    if body.speed not in SPEEDS:
        raise HTTPException(400, f"Speed must be one of {', '.join(str(s) for s in SPEEDS)}.")
    if any(s.run_id == body.run_id and s.active for s in replays.values()):
        raise HTTPException(409, "That run is already playing.")
    session = _replay_for(run_bot)
    if session.status in ("LOADING", "PLAYING", "PAUSED"):
        raise HTTPException(409, "This desk is already playing a backtest: stop it first, or wait until it ends.")
    if run_bot != mcx_replay.BOT:
        eng = engine if run_bot == 1 else bot_engines.get(run_bot)
        if eng is None:
            raise HTTPException(404, f"No bot {run_bot}")
        cfg = eng.load_config()
        if (cfg.trading_mode or "PAPER").upper() == "LIVE":
            raise HTTPException(409, f"Switch {getattr(cfg, 'bot_name', None) or f'Bot {run_bot}'} to PAPER before replaying.")
        if not engine.broker.token:
            engine.broker.adopt_saved_session()
        if not engine.broker.token:
            raise HTTPException(400, "Replay needs Groww candles. Log in to Groww on the desk Settings page first.")
    notes: list[str] = []
    # The added days' own data, read the way the run's start read it, kept on the run before it plays.
    from models import ReplayRun

    with session_factory()() as db:
        row = db.get(ReplayRun, body.run_id)
        saved = json.loads(row.settings or "{}") if row is not None and row.settings else {}
    pick = saved.get("scalp_pick") if isinstance(saved.get("scalp_pick"), dict) else None
    kind = str((pick or {}).get("kind") or "").upper()
    if pick is not None and kind in ("AUTOARM", "SAVED", "CROSS", "ONESIDED", "TURN", "ONEWAY", "NEWS"):
        from scalp_picks import rule_from_dict

        pick = dict(pick)
        universe = [x for x in pick.get("universe_symbols") or [] if isinstance(x, str) and x]
        if kind == "AUTOARM" and str(pick.get("source") or "").upper() in ("ACTIVE", "BOTH"):
            rule = rule_from_dict(pick, int(saved.get("sma_fast") or 9), int(saved.get("sma_slow") or 21))
            hits_all = dict(pick.get("active_hits") or {})
            for d in added:
                hits, note = await _auto_arm_scans(d, rule)
                if hits:
                    hits_all[d.isoformat()] = [list(h) for h in hits]
                    universe += [h[1] for h in hits if h[1] not in universe]
                if note:
                    notes.append(note)
            pick["active_hits"] = hits_all
        elif kind == "SAVED":
            import saved_picks

            rule = saved_picks.rule_from_dict(pick)
            chosen = dict(pick.get("chosen") or {})
            day_notes = dict(pick.get("notes") or {})
            for d in added:
                picks, note = await _saved_scan_picks(d, rule)
                day_notes[d.isoformat()] = note
                if picks:
                    chosen[d.isoformat()] = picks
                    universe += [p["symbol"] for p in picks if p["symbol"] not in universe]
            pick["chosen"], pick["notes"] = chosen, day_notes
            notes += [f"{k}: {v}" for k, v in day_notes.items() if k in {d.isoformat() for d in added} and v]
        elif kind == "CROSS":
            rule = rule_from_dict(pick, int(saved.get("sma_fast") or 9), int(saved.get("sma_slow") or 21))
            for d in added:
                universe += [x for x in await _cross_scan_picks(d, rule) if x not in universe]
                notes.append(f"{d.isoformat()}: {rule.notes[d.isoformat()]}")
                if d.isoformat() not in rule.chosen and rule.source != "SAVED":
                    universe += [x for x in rule.scan_list if x not in universe]
            pick["chosen"], pick["notes"] = rule.chosen, rule.notes
        elif kind in ("TURN", "ONEWAY"):
            rule = rule_from_dict(pick, int(saved.get("sma_fast") or 9), int(saved.get("sma_slow") or 21))
            universe += [x for x in await _day_scan_picks(added, rule) if x not in universe]
            notes += [f"{d.isoformat()}: {rule.notes[d.isoformat()]}" for d in added]
            pick["chosen"], pick["notes"] = rule.chosen, rule.notes
        elif kind == "ONESIDED":
            rule = one_sided_picks.rule_from_dict(pick)
            for d in added:
                picks, note = await _one_sided_picks(d, rule)
                rule.notes[d.isoformat()] = note
                if picks:
                    rule.chosen[d.isoformat()] = picks
                    universe += [p["symbol"] for p in picks if p["symbol"] not in universe]
                notes.append(f"{d.isoformat()}: {note}")
            pick["chosen"], pick["notes"] = rule.chosen, rule.notes
        elif kind == "NEWS":
            rule = news_picks.rule_from_dict(pick)
            found = await _news_found(rule, added[0], added[-1])
            have = {(e["symbol"], e["at"], e["tag"]) for e in rule.events}
            new = [e for e in news_picks.keep_events(found.items, rule.tags) if (e["symbol"], e["at"], e["tag"]) not in have]
            pick["events"] = rule.events + new
            universe += [x for x in dict.fromkeys(e["symbol"] for e in new) if x not in universe]
            notes += _news_notes(rule, found)
        pick["universe_symbols"] = universe[: news_picks.MAX_UNIVERSE if kind == "NEWS" else auto_arm.MAX_UNIVERSE]
        await asyncio.to_thread(replay_add_to_run, body.run_id, pick=pick)
    elif found.get("as_armed"):
        # The stocks armed live on the added days join the run's list (each still traded only while it was armed).
        symbols = list(found["symbols"])
        cid = arm_log.config_id_of(run_bot)
        for d in added:
            for name in arm_log.windows(cid, d):
                if name not in symbols:
                    symbols.append(name)
        await asyncio.to_thread(replay_add_to_run, body.run_id, symbols=symbols[:MAX_TRADE_SYMBOLS])
    try:
        broker = None if run_bot == mcx_replay.BOT else _history_broker()
        await session.resume(broker, body.run_id, body.speed, extend_to=until)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {**session.info(), "notes": notes[:10], "added_days": len(added)}


@app.get("/api/replay/runs/{run_id}/square-off/best")
async def replay_run_square_off_best(run_id: int, basis: Literal["gross", "net"] = "gross"):
    """Auto calculate: every combination of day target, loss limit, profit safety net and time drawn from the run's own
    day highs / lows, ranked (holding up in both halves of the run first). Read-only, an estimate on the minute log."""
    import run_analysis

    out = await asyncio.to_thread(run_analysis.best_rules, run_id, basis)
    if out is None:
        raise HTTPException(404, "No such replay run")
    return out


@app.get("/api/replay/runs/{run_id}/square-off/grid")
async def replay_run_square_off_grid(
    run_id: int,
    basis: Literal["gross", "net"] = "gross",
    targets: str | None = Query(None, max_length=200),
    losses: str | None = Query(None, max_length=200),
):
    """Every pair of day target and day stop loss, the levels taken from the run's own day highs and lows (or typed,
    comma separated), each tried on the minute P&L log. Read-only; nothing is replayed or ordered."""
    import run_analysis

    def nums(text: str | None) -> list[float] | None:
        if not text:
            return None
        out = []
        for part in text.replace("₹", "").split(","):
            part = part.strip().replace(" ", "")
            if not part:
                continue
            try:
                out.append(float(part))
            except ValueError:
                raise HTTPException(400, f"'{part}' is not a number") from None
        return out or None

    out = await asyncio.to_thread(run_analysis.grid, run_id, basis, nums(targets), nums(losses))
    if out is None:
        raise HTTPException(404, "No such replay run")
    return out


@app.get("/api/replay/runs/{run_id}/square-off")
async def replay_run_square_off(
    run_id: int,
    basis: Literal["gross", "net"] = "gross",
    target: float = Query(0, ge=0, le=1e9),
    loss: float = Query(0, ge=0, le=1e9),
    at: str | None = Query(None, pattern=r"^\d{1,2}:\d{2}$"),
    net_start: float = Query(0, ge=0, le=1e9),
    net_keep: float = Query(70, ge=1, le=100),
    net_start2: float = Query(0, ge=0, le=1e9),
    net_keep2: float = Query(75, ge=1, le=100),
):
    """The auto square-off calculator: each day stopped at the first logged minute that reaches the day target, the
    loss limit or the time. An estimate on the minute P&L log; nothing is replayed or ordered."""
    import run_analysis

    out = await asyncio.to_thread(run_analysis.square_off, run_id, basis, target, loss, at, net_start, net_keep, net_start2, net_keep2)
    if out is None:
        raise HTTPException(404, "No such replay run")
    return out


@app.get("/api/replay/runs/{run_id}/trades")
async def replay_run_trades(run_id: int, symbol: str | None = None):
    """One run's trades with each one's best and worst move from entry (rupees per share)."""
    rows = await asyncio.to_thread(run_trades, run_id, symbol)
    if rows is None:
        raise HTTPException(404, "No such replay run")
    return rows


@app.get("/api/replay/runs/{run_id}/market-reads")
async def replay_run_market_reads(run_id: int):
    """Each trade's latest saved Most active read before its entry (volume vs usual, money traded, buyers %). Read-only."""
    reads = await asyncio.to_thread(run_market_reads, run_id)
    if reads is None:
        raise HTTPException(404, "No such replay run")
    return reads


@app.get("/api/replay/runs/{run_id}/trend-reads")
async def replay_run_trend_reads(run_id: int, symbol: str = "", day: str = "", work_out: bool = False):
    """The trend reading the backtest made at each candle close of its Trend quality stocks, and what the bot did
    (trend_log.py). A run saved before readings were kept has none: with `work_out`, one stock and day are read again
    from the cached 1-minute candles with the run's own settings (no positions, so only what the trend rule would have
    said). Read-only."""
    from replay import _run_settings

    def run_row():
        with session_factory()() as db:
            run = live_book.find(db, run_id)
            return None if run is None else (_run_settings(run), [d for d in (run.days or "").split(",") if d])

    found = await asyncio.to_thread(run_row)
    if found is None:
        raise HTTPException(404, "No such replay run")
    settings, days = found
    name = symbol.strip().upper()
    # Only one stock's rows at a time (a run of 100 stocks over days holds tens of thousands); without a stock just the picker.
    rows = await asyncio.to_thread(trend_log.for_run, run_id, name, day or None) if name else []
    stocks = await asyncio.to_thread(trend_log.summary, run_id)
    if rows or not work_out or not name:
        return {"run_id": run_id, "source": "saved" if rows else "none", "rows": rows, "stocks": stocks, "days": days}
    if not name or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        raise HTTPException(400, "Pick one stock and one day to work the readings out.")
    when = dt.date.fromisoformat(day)
    colour = str(settings.get("entry_mode") or "SMA").upper() in ("COLOUR", "PATTERN")
    minutes = int((settings.get("pattern_tf") if colour else settings.get("candle_minutes")) or (1 if colour else 1))
    fast, slow = int(settings.get("sma_fast") or 9), int(settings.get("sma_slow") or 21)
    cfg = types.SimpleNamespace(**{k: v for k, v in settings.items() if k.startswith("tq_")})

    async def fetch(sym, start, end):
        return await fetch_frame(_scan_broker(), sym, start, end)

    await groww_pressure.wait_for_bots()
    frame = await strategy_lab.load_tape(name, when - dt.timedelta(days=7), when, fetch)
    frame = await split_adjust.for_chart(settings, name, frame, when, when, fetch)  # the prices the run played
    if frame is None or frame.empty:
        raise HTTPException(404, f"No 1-minute candles for {name} on {day}.")
    out = await asyncio.to_thread(trend_log.work_out, frame, when, cfg, minutes, fast, slow)
    for row in out:
        row["symbol"] = name
    return {"run_id": run_id, "source": "after", "rows": out, "stocks": stocks, "days": days}


class RunNote(BaseModel):
    note: str = Field(default="", max_length=2000)


@app.put("/api/replay/runs/{run_id}/note")
async def replay_run_note(run_id: int, body: RunNote):
    """Save the person's notes on a backtest run (blank clears them). Display only; the run is not replayed."""
    out = await asyncio.to_thread(replay_set_run_note, run_id, body.note)
    if out is None:
        raise HTTPException(404, "No such replay run")
    return out


class RunFavorite(BaseModel):
    favorite: bool = True


@app.put("/api/replay/runs/{run_id}/favorite")
async def replay_run_favorite(run_id: int, body: RunFavorite):
    """Star or un-star a backtest run (Backtests list and P&L dashboard filters). Display only."""
    out = await asyncio.to_thread(replay_set_run_favorite, run_id, body.favorite)
    if out is None:
        raise HTTPException(404, "No such replay run")
    return out


@app.delete("/api/replay/runs/{run_id}")
async def replay_run_delete(run_id: int):
    if any(s.run_id == run_id and s.active for s in replays.values()):
        raise HTTPException(409, "Stop this replay before deleting it.")
    if not delete_run(run_id):
        raise HTTPException(404, "No such replay run")
    return {"deleted": run_id}


class RunApply(BaseModel):
    """Put the strategy a backtest run played with onto a bot (the run detail's "Use this strategy on")."""

    to_desk: Literal["1", "2", "3", "4", "5", "research"]
    # Settings the run did not save go back to their defaults first (else the bot keeps its own value).
    reset: bool = False
    # Use the run's per-stock settings too (replacing the bot's). With `reset` and this off, the bot's own
    # per-stock settings are cleared, so every stock follows the run's strategy.
    stock_settings: bool = True
    # The bot trades real money: the page asked first.
    confirm_live: bool = False
    # Which settings of the run: "run" = the replayed bot's strategy; "bot5" = the Bot 5 settings the run's
    # fast-mover hand-off played with (its `fast_bot` snapshot: Bot 5's strategy fields and per-stock settings).
    source: Literal["run", "bot5"] = "run"


def bot5_saved(saved: dict) -> dict | None:
    """A run's Bot 5 snapshot (fast_bot.replay_snapshot) in the shape `run_apply_data` reads, or None when the run
    did not play the fast-mover hand-off."""
    snap = saved.get("fast_bot")
    if not isinstance(snap, dict) or not isinstance(snap.get("bot5"), dict) or not snap["bot5"]:
        return None
    stocks = snap.get("bot5_stocks")
    return {**snap["bot5"], "stock_settings": stocks if isinstance(stocks, dict) else {}}


def run_apply_data(saved: dict, reset: bool, with_stocks: bool) -> tuple[dict, list[str]]:
    """The settings-file shape `_import_desk` takes, built from a run's saved settings.

    Only strategy fields (ConfigUpdate minus COPY_SKIP); a stock's own settings keep only STOCK_FIELDS (a field an
    older run saved that no longer exists is dropped and named in the notes).
    """
    allowed = set(ConfigUpdate.model_fields) - COPY_SKIP
    fields = {k: v for k, v in saved.items() if k in allowed}
    if reset:
        defaults = {k: v for k, v in strategy_defaults().items() if v is not None}
        fields = {**defaults, **fields}
    if isinstance(fields.get("review_check_minutes"), str):
        # Saved as CSV on the row; the update model takes a list.
        fields["review_check_minutes"] = [int(x) for x in fields["review_check_minutes"].split(",") if x.strip().isdigit()] or None
        if fields["review_check_minutes"] is None:
            fields.pop("review_check_minutes")
    notes: list[str] = []
    own: dict = {}
    if with_stocks:
        raw = saved.get("stock_settings")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw or "{}")
            except (TypeError, ValueError):
                raw = {}
        dropped: set[str] = set()
        for symbol, values in (raw or {}).items() if isinstance(raw, dict) else []:
            if not isinstance(values, dict):
                continue
            keep = {k: v for k, v in values.items() if k in STOCK_FIELDS}
            dropped.update(k for k in values if k not in STOCK_FIELDS)
            if keep:
                own[str(symbol).upper()] = keep
        if dropped:
            notes.append(f"Per-stock settings this version no longer has were left out: {', '.join(sorted(dropped)[:6])}")
    return {"settings": fields, "stock_settings": own}, notes


@app.post("/api/replay/runs/{run_id}/apply")
async def replay_run_apply(run_id: int, body: RunApply):
    """Write the strategy a backtest run played with onto a bot: the same fields, checked like Save. The Trade list,
    PAPER/LIVE switch and name stay. No order is placed."""
    # A bot's real days (a negative id, live_book.py): the settings its trades were entered with.
    _run, saved, _pnl = await asyncio.to_thread(_run_and_trades, int(run_id))
    if saved is None:
        raise HTTPException(404, "No such replay run")
    if body.source == "bot5":
        saved = bot5_saved(saved)
        if saved is None:
            raise HTTPException(400, f"Run #{run_id} did not play the fast-mover hand-off, so it kept no Bot 5 settings")
    if not any(k in saved for k in ConfigUpdate.model_fields):
        raise HTTPException(400, f"Run #{run_id} did not save its strategy settings")
    if body.to_desk != "research":
        if await _replay_status_of(int(body.to_desk)) in ("LOADING", "PLAYING", "PAUSED"):
            # A fresh multi-day run reads the bot's settings row each day: changing it now would change that run.
            raise HTTPException(409, f"Bot {body.to_desk}'s backtest is playing: stop it or let it finish first")
    eng = _desk_engine(body.to_desk)
    if (eng.load_config().trading_mode or "PAPER").upper() == "LIVE" and not body.confirm_live:
        raise HTTPException(409, f"{_desk_label(body.to_desk)} is LIVE: confirm before changing its settings")
    data, notes = run_apply_data(saved, body.reset, body.stock_settings)
    # Per-stock settings are written whenever they come from the run, or cleared by a reset.
    write = SettingsImport(file={}, stock_settings=body.stock_settings or body.reset, confirm_live=body.confirm_live)
    await asyncio.to_thread(_import_desk, body.to_desk, data, write, True)
    result = await asyncio.to_thread(_import_desk, body.to_desk, data, write)
    return {**result, "notes": notes + result.get("notes", []), "run_id": run_id}


@app.post("/api/replay/control")
async def replay_control(body: ReplayControl, bot: int = 1):
    session, _following = _replay_view(bot)
    if body.action == "stop":
        await session.stop()
        return session.info()
    try:
        session.control(body.action, body.speed, body.at)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return session.info()


@app.post("/api/replay/bot/review/{review_id}/{action}")
async def replay_answer_review(review_id: int, action: str, bot: int = 1):
    return await _answer_review(_replay_engine(bot), review_id, action)


@app.get("/api/replay/state")
async def replay_state(bot: int = 1):
    session, following = _replay_view(bot)
    if following and session.engine is not None:
        from replay import bot5_view

        return {**bot5_view(session.engine, session.engine.snapshot()), "replay": await replay_info(bot)}
    eng = _replay_engine(bot)
    return {**eng.snapshot(), "replay": _replay_for(bot).info()}


@app.get("/api/replay/chart")
async def replay_chart(limit: int = 240, symbol: str | None = None, bot: int = 1, interval: int | None = None):
    # Off the event loop: building the chart must not hold up /api/state.
    session, following = _replay_view(bot)
    if following and session.engine is not None:
        return await _chart(session.engine, limit, symbol, interval)
    return await _chart(_replay_engine(bot), limit, symbol, interval)


@app.post("/api/replay/bot/start")
async def replay_bot_start(bot: int = 1):
    eng = _replay_engine(bot)
    eng.release_manual_panic()
    eng.release_trade_cap()
    if eng.status in ("HALTED", "DAY_COMPLETED"):
        raise HTTPException(423, eng.halt_reason or "This replay day is finished")
    eng.hold_for_next_cross(eng.replay_symbols)
    eng.status = "RUNNING"
    eng.halt_reason = ""
    return {"bot_status": eng.status}


@app.post("/api/replay/bot/pause")
async def replay_bot_pause(bot: int = 1):
    eng = _replay_engine(bot)
    if eng.status == "RUNNING":
        eng.status = "PAUSED"
    return {"bot_status": eng.status}


@app.post("/api/replay/bot/force")
async def replay_bot_force(body: ForceOrder, bot: int = 1):
    eng = _replay_engine(bot)
    try:
        result = await eng.force_order(body.symbol)
    except ForceRefused as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"bot_status": eng.status, "last_signal": result}


@app.post("/api/replay/bot/close")
async def replay_bot_close(body: CloseOrder, bot: int = 1):
    eng = _replay_engine(bot)
    try:
        result = await eng.close_symbol(body.symbol)
    except ForceRefused as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"bot_status": eng.status, "last_signal": result}


@app.post("/api/replay/bot/kill")
async def replay_bot_kill(bot: int = 1):
    eng = _replay_engine(bot)
    await eng.kill("Manual PANIC SQUARE-OFF (replay)")
    return {"bot_status": eng.status, "halt_reason": eng.halt_reason}


def _scan_broker():
    """The Groww session the Scalp scans download with: the scans' own key when one is saved (Settings → Broker keys →
    "Groww (Scalp scans only)", scan_session.scan_key_session), else the bots' one, or on the backtest server its own
    login (scan_session.py), so a scan never shares the live bots' session. Candles only."""
    import scan_session

    own_key = scan_session.scan_key_session()
    if own_key is not None:
        return own_key
    if server_role.is_backtest():
        return scan_session.own_session()
    return engine.broker


def _history_broker():
    """The Groww session backtests read past candles with (replays, stock ranking, pick backtests, resumes, a chart's
    past days): the scans' own key when one is logged in, so a long backtest never uses up the live bots' and price
    feed's Groww limit on the main key (owner's case: "too many requests" while backtests downloaded). Candles only:
    replays fill locally and never order. Falls back to the main login like the scans."""
    if replay_worker.is_worker():
        # The worker never logs in: it re-reads the session the desk saved (the 06:05 login lands in the desk).
        global _worker_session_read
        if time.monotonic() - _worker_session_read > 60.0:
            _worker_session_read = time.monotonic()
            try:
                engine.broker.adopt_saved_session(force=True)
            except Exception:  # noqa: BLE001
                logging.getLogger("sma.replay_worker").warning("could not re-read the saved Groww session")
    broker = _scan_broker()
    if broker is not engine.broker and not getattr(broker, "token", ""):
        return engine.broker
    return broker


_worker_session_read = 0.0


def _scan_job(fn, sma_fast: int, sma_slow: int, minutes: int, extra: tuple = (), cached: bool = False):
    """Each stock's read in the scanner process (scan_worker.py), or None to read in-process.

    `cached`: the job keeps each stock's earlier days, so later scans today download only today."""
    if not scan_worker.enabled():
        return None
    now = dt.datetime.now(IST)
    runner = scan_worker.run_cached if cached else scan_worker.run

    async def job(symbol, start, end):
        return await runner(_scan_broker(), fn, symbol, start, end, sma_fast, sma_slow, minutes, now, *extra)

    return job


class CrossScanStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=CROSS_SCAN_MAX)
    minutes: Literal[1, 2, 3, 5, 10, 15, 30, 60] = 5
    # The SMA periods to read (owner's request: 20 / 50 or his own numbers); 0 / 0 = the main desk's.
    sma_fast: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    sma_slow: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    force: bool = False


def _scan_smas(fast: int = 0, slow: int = 0) -> tuple[int, int]:
    """The SMA periods a Scalp scan reads: the ones asked for, else the main desk's. ValueError in plain words."""
    cfg = engine.load_config()
    return cross_scan.pick_smas(fast, slow, int(cfg.sma_fast), int(cfg.sma_slow))


# Scalp page "Pause scans" (memory only: a restart resumes). Refuses new Cross / Trend quality
# scans and stops a running one; the desk has its own switch for its Scalp work.
# SCANS=off: this desk's scans moved to the scanner server, so they stay paused for good.
_scans_paused = not server_role.scans_enabled()
_PAUSED_TEXT = "Scans are paused. Resume them at the top of the Scalp page."


class ScanPause(BaseModel):
    paused: bool


@app.get("/api/scans/pause")
async def scans_pause_status():
    return {"paused": _scans_paused, "scans_off": not server_role.scans_enabled()}


@app.put("/api/scans/pause")
async def scans_pause(body: ScanPause):
    """Pause or resume the terminal's Scalp scans. Read-only: candles only, no order path."""
    global _scans_paused
    if not body.paused and not server_role.scans_enabled():
        raise HTTPException(409, server_role.SCANS_OFF_TEXT)
    _scans_paused = bool(body.paused)
    if _scans_paused:
        cross_scanner.stop("Stopped: scans are paused.")
        chop_scanner.stop("Stopped: scans are paused.")
        us_chop_scanner.stop("Stopped: scans are paused.")
        for one_way_pass in us_one_way.values():
            one_way_pass.stop("Stopped: scans are paused.")
        morning_scanner.stop("Stopped: scans are paused.")
        high52_scanner.stop("Stopped: scans are paused.")
        carry_scanner.stop("Stopped: scans are paused.")
        turn_scanner.stop("Stopped: scans are paused.")
        bot_scanner.stop("Stopped: scans are paused.")
        first_candle_scanner.stop("Stopped: scans are paused.")
        scan_checker.stop("Stopped: scans are paused.")
    return {"paused": _scans_paused}


@app.post("/api/scan-stop/{kind}")
async def scan_stop(kind: str):
    """Stop one running Scalp scan (its card's Stop button); the last finished rows stay. Read-only scans only."""
    scanners = {
        "cross": cross_scanner,
        "chop": chop_scanner,
        "chopus": us_chop_scanner,
        "onewayus": us_one_way["live"],
        "onewayuspast": us_one_way["past"],
        "morning": morning_scanner,
        "high52": high52_scanner,
        "carry": carry_scanner,
        "turn": turn_scanner,
        "first": first_candle_scanner,
    }
    scanner = scanners.get(kind)
    if scanner is None:
        raise HTTPException(404, f"No scan called {kind!r}.")
    was = bool(scanner.snapshot().get("running"))
    scanner.stop("Stopped by you. The last finished rows are still shown.")
    return {**scanner.snapshot(), "stopped": was}


def _refuse_when_paused() -> None:
    if not server_role.scans_enabled():
        raise HTTPException(409, server_role.SCANS_OFF_TEXT)
    if _scans_paused:
        raise HTTPException(409, _PAUSED_TEXT)


@app.post("/api/cross-scan/start")
async def cross_scan_start(body: CrossScanStart):
    """Start a cross scan (read-only: candles only, no order). Returns at once; poll GET /api/cross-scan.

    Uses the SMA periods asked for, else the main desk's. The same candle (and the same stocks) is
    not scanned twice, and a rescan waits a minute.
    """
    _refuse_when_paused()
    try:
        fast, slow = _scan_smas(body.sma_fast, body.sma_slow)
        return cross_scanner.start(
            body.symbols,
            lambda symbol, start, end: fetch_frame(_scan_broker(), symbol, start, end),
            minutes=body.minutes,
            sma_fast=fast,
            sma_slow=slow,
            force=body.force,
            job=_scan_job(scan_worker.cross_job, fast, slow, body.minutes, cached=True),
            meta={"stocks": len(body.symbols), "source": "manual"},
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/cross-scan")
async def cross_scan_status():
    return {**cross_scanner.snapshot(), "paused": _scans_paused}


class ChopScanStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=CROSS_SCAN_MAX)
    minutes: Literal[1, 2, 3, 5, 10, 15, 30, 60] = 5
    # The SMA periods to read (owner's request: 20 / 50 or his own numbers); 0 / 0 = the main desk's.
    sma_fast: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    sma_slow: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    # A third, longer SMA (0 = off): the rows then say whether the three lines are stacked and both gaps widening.
    sma_third: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    quiet_min: int = Field(default=chop_scan.QUIET_MIN_DEFAULT, ge=1, le=375)
    alert_on_quiet: bool = False
    # Quiet-runner alerts only for stocks priced inside this range (₹; 0 = no bound).
    price_min: float = Field(default=0.0, ge=0)
    price_max: float = Field(default=0.0, ge=0)
    # NORMAL = the real candles (SMA cross); COLOUR = the real candles read by colour; HA = Heikin Ashi candles
    # (read by colour too). Prices shown stay real.
    candles: Literal["NORMAL", "COLOUR", "HA"] = "NORMAL"
    # Today's first N candles of the chosen size left out of the trend read (0 = off; chop_scan.analyze `skip`).
    skip_candles: int = Field(default=0, ge=0, le=chop_scan.MAX_SKIP_CANDLES)
    force: bool = False


def _chop_alert(message: str) -> None:
    """Send a quiet-runner Telegram to its own channel (else the trade one). Never raises."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            from app.services.alert_notifier import alert_notifier

            await alert_notifier.send_quiet(message)
        except Exception:  # noqa: BLE001
            logging.getLogger("sma.alerts").exception("quiet-runner alert failed")

    loop.create_task(_send())


def _start_chop(
    symbols: list[str],
    *,
    minutes: int,
    quiet_min: int,
    alert_on_quiet: bool,
    price_min: float,
    price_max: float,
    force: bool,
    source: str = "manual",
    candles: str = chop_scan.NORMAL,
    skip_candles: int = 0,
    sma_fast: int = 0,
    sma_slow: int = 0,
    sma_third: int = 0,
):
    fast, slow = _scan_smas(sma_fast, sma_slow)
    if not sma_third and candles != getattr(chop_scan, "COLOUR", "COLOUR"):
        # The Trend quality auto-arm asks for the three-SMA stack: read it on every pass, so its condition can pass.
        alerts = scalp_alerts.load()
        if alerts.arm_strong_on and scalp_alerts.stack_needed(alerts) and alerts.arm_strong_third not in (fast, slow):
            sma_third = alerts.arm_strong_third
    try:
        third = chop_scan.pick_third(sma_third, slow, fast)
    except ValueError:
        if source == "manual":
            raise
        third = 0  # a saved third SMA that no longer fits the desk's own periods: the automatic scan runs without it
    return chop_scanner.start(
        symbols,
        lambda symbol, start, end: fetch_frame(_scan_broker(), symbol, start, end),
        minutes=minutes,
        sma_fast=fast,
        sma_slow=slow,
        quiet_min=quiet_min,
        alert_on_quiet=alert_on_quiet,
        alert_cb=_chop_alert if alert_on_quiet else None,
        force=force,
        price_min=price_min,
        price_max=price_max,
        job=_scan_job(scan_worker.chop_job, fast, slow, minutes, extra=(quiet_min, chop_scan.candle_kind(candles), chop_scan.skip_minutes(skip_candles, minutes), third), cached=True),
        candles=candles,
        skip_candles=skip_candles,
        sma_third=third,
        meta={
            "sma_third": third,
            "stocks": len(symbols),
            "source": source,
            "candles": candles,
            "skip_candles": skip_candles,
            "alert_on_quiet": alert_on_quiet,
            "price_min": price_min,
            "price_max": price_max,
        },
    )


@app.post("/api/chop-scan/start")
async def chop_scan_start(body: ChopScanStart):
    """Start a chop/trend scan (read-only: candles only, no order). Returns at once; poll GET /api/chop-scan.

    Counts today's SMA fast / slow crosses on the N-minute candle for each stock,
    with the main desk's SMA periods, and labels each one TRENDING / MIXED /
    CHOPPY. No bot setting is read or changed. With `alert_on_quiet` on, the
    first time a stock reads as a quiet runner during NSE hours gets a Telegram
    alert; a stock is alerted at most once per day.
    """
    _refuse_when_paused()
    try:
        out = _start_chop(
            body.symbols,
            minutes=body.minutes,
            quiet_min=body.quiet_min,
            alert_on_quiet=body.alert_on_quiet,
            price_min=body.price_min,
            price_max=body.price_max,
            force=body.force,
            candles=body.candles,
            skip_candles=body.skip_candles,
            sma_fast=body.sma_fast,
            sma_slow=body.sma_slow,
            sma_third=body.sma_third,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # A manual scan counts as a run: the next automatic one waits a full interval.
    chop_autos.note_run()
    return out


async def _auto_symbols(armed_only: bool, lists: list[str] | None = None) -> list[str]:
    """The stocks an automatic Trend quality scan reads: the card's ticked lists (armed stocks, F&O,
    Nifty 50 / 100 / Bank) joined, else every bot's Trade list or the F&O list."""
    if lists:
        names: list[str] = []
        if "armed" in lists:
            names.extend(await _auto_symbols(True))
        index = [k for k in lists if k != "armed"]
        if index:
            from app.api.routes_scalp import fno_universe

            out = await fno_universe(lists=",".join(index))
            if not out["symbols"] and not names:
                raise RuntimeError(out.get("error") or "The scan lists are empty, so there is nothing to scan.")
            names.extend(n for n in out["symbols"] if n not in names)
        return names[:CROSS_SCAN_MAX]
    if armed_only:
        if server_role.is_scanner():
            from app.api.routes_link import desk_armed

            body = await desk_armed()
            if body.get("error"):
                raise RuntimeError(body["error"])
        else:
            body = armed_lists()
        names = {str(s).upper() for b in body.get("bots", []) for s in (b.get("armed") or [])}
        names |= {str(s).upper() for s in (body.get("research") or [])}
        if not names:
            raise RuntimeError("No stocks are armed on any bot, so there is nothing to scan.")
        return sorted(names)
    from app.services.active_stocks import active_scanner

    names = active_scanner.universe_symbols()
    if not names:
        raise RuntimeError(active_scanner.error or "The F&O stock list is empty, so there is nothing to scan.")
    return list(names)[:CROSS_SCAN_MAX]


async def _chop_auto_start(s: chop_auto.AutoSettings) -> None:
    """One automatic Trend quality pass with the card's saved choices (read-only)."""
    if _scans_paused:
        raise RuntimeError("Scans are paused at the top of the Scalp page.")
    if chop_scanner.status.running:
        return
    symbols = await _auto_symbols(s.armed_only, s.lists)
    _start_chop(
        symbols,
        minutes=s.minutes,
        quiet_min=s.quiet_min,
        alert_on_quiet=s.alert_on_quiet,
        price_min=s.price_min,
        price_max=s.price_max,
        force=True,
        source="auto",
        candles=s.candles,
        skip_candles=s.skip_candles,
        sma_fast=s.sma_fast,
        sma_slow=s.sma_slow,
        sma_third=s.sma_third,
    )


class ChopAutoUpdate(BaseModel):
    on: bool | None = None
    every_min: Literal[1, 2, 3, 4, 5, 10, 15, 20, 30, 45, 60] | None = None
    minutes: Literal[1, 2, 3, 5, 10, 15, 30, 60] | None = None
    # The card's SMA periods; 0 / 0 = the main desk's. Sent together.
    sma_fast: int | None = Field(default=None, ge=0, le=cross_scan.SMA_MAX)
    sma_slow: int | None = Field(default=None, ge=0, le=cross_scan.SMA_MAX)
    sma_third: int | None = Field(default=None, ge=0, le=cross_scan.SMA_MAX)
    armed_only: bool | None = None
    quiet_min: int | None = Field(default=None, ge=1, le=375)
    alert_on_quiet: bool | None = None
    price_min: float | None = Field(default=None, ge=0)
    price_max: float | None = Field(default=None, ge=0)
    lists: list[Literal["armed", "fno", "nifty50", "nifty100", "niftybank"]] | None = None
    candles: Literal["NORMAL", "COLOUR", "HA"] | None = None
    skip_candles: int | None = Field(default=None, ge=0, le=chop_scan.MAX_SKIP_CANDLES)


@app.put("/api/chop-scan/auto")
async def chop_scan_auto(body: ChopAutoUpdate):
    """Turn the server's Trend quality re-scan on/off, set how often, and the choices it scans with."""
    if body.on and not server_role.scans_enabled():
        raise HTTPException(409, server_role.SCANS_OFF_TEXT)
    if body.sma_fast is not None or body.sma_slow is not None:
        try:
            cross_scan.pick_smas(body.sma_fast, body.sma_slow, 9, 21)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    chop_autos.update(**body.model_dump())
    return chop_autos.snapshot()


class UsChopScanStart(BaseModel):
    """The US Trend quality scan (read-only). Stocks: the ticked lists (`sp100`, `funds`, `desk`) plus typed tickers."""

    lists: list[Literal["sp100", "funds", "desk"]] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list, max_length=us_tape.MAX_STOCKS)
    minutes: Literal[1, 2, 3, 5, 10, 15, 30, 60] = 5
    sma_fast: int = Field(default=9, ge=cross_scan.SMA_MIN, le=cross_scan.SMA_MAX)
    sma_slow: int = Field(default=21, ge=cross_scan.SMA_MIN, le=cross_scan.SMA_MAX)
    sma_third: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    quiet_min: int = Field(default=chop_scan.QUIET_MIN_DEFAULT, ge=1, le=390)
    candles: Literal["NORMAL", "COLOUR", "HA"] = "NORMAL"
    skip_candles: int = Field(default=0, ge=0, le=chop_scan.MAX_SKIP_CANDLES)
    force: bool = False


def _us_chop_job(fast: int, slow: int, minutes: int, quiet_min: int, candles: str, skip: int, third: int):
    """One US stock's Trend quality row: its Alpaca tape (day cache) read with the New York session, in a thread."""

    async def job(symbol: str, start: dt.datetime, end: dt.datetime):
        # `end` is the pass's clock in New York time (the scanner's `now` without its zone).
        now = end.replace(tzinfo=session_clock.US.tz) if end.tzinfo is None else end.astimezone(session_clock.US.tz)
        tape = await us_tape.reader.tape(symbol, start.date(), now.date())

        def read():
            frame, wide = chop_scan.scan_frames(tape, minutes, slow, now)
            on_ha, by_colour = chop_scan.read_flags(candles)
            return chop_scan.analyze(
                frame, fast, slow, minutes, now, symbol=symbol, quiet_min=quiet_min,
                ha=on_ha, colour=by_colour, skip=skip, wide=wide, third=third,
            )

        with session_clock.use(session_clock.US):
            return await asyncio.to_thread(read)

    return job


async def _us_index_fetch(symbol: str, start: dt.datetime, end: dt.datetime):
    return await us_tape.reader.tape(symbol, start.date(), dt.datetime.now(session_clock.US.tz).date())


async def _us_desk_symbols() -> list[str]:
    try:
        from app.services.us_desk import parse_symbols, us_desk

        return parse_symbols((await us_desk.config()).symbols)
    except Exception:  # noqa: BLE001 - no desk in this process
        return []


@app.post("/api/chop-scan/us/start")
async def us_chop_scan_start(body: UsChopScanStart):
    """Start the US Trend quality scan (read-only: Alpaca's 1-minute bars, no order, no alert, no arm).

    The same reads as the NSE card on the New York session (09:30-16:00, early closes included). Poll
    GET /api/chop-scan/us."""
    _refuse_when_paused()
    names = us_tape.universe(body.lists, body.symbols, await _us_desk_symbols() if "desk" in body.lists else None)
    if not names:
        raise HTTPException(400, "Pick a US stock list or type some tickers (for example AAPL, MSFT).")
    try:
        fast, slow = cross_scan.pick_smas(body.sma_fast, body.sma_slow, 9, 21)
        third = chop_scan.pick_third(body.sma_third, slow, fast)
        await us_tape.reader.client()  # no key: say so at once, not once per stock
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except us_tape.NoKey as exc:
        raise HTTPException(409, str(exc)) from exc
    try:
        return us_chop_scanner.start(
            names,
            _us_index_fetch,
            minutes=body.minutes,
            sma_fast=fast,
            sma_slow=slow,
            quiet_min=body.quiet_min,
            force=body.force,
            job=_us_chop_job(fast, slow, body.minutes, body.quiet_min, body.candles,
                             chop_scan.skip_minutes(body.skip_candles, body.minutes), third),
            candles=body.candles,
            skip_candles=body.skip_candles,
            sma_third=third,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/chop-scan/us")
async def us_chop_scan_status():
    """The last US Trend quality pass, the US market's state and the stock lists the card can tick."""
    from app.services import us_market

    return {
        **us_chop_scanner.snapshot(),
        "paused": _scans_paused,
        "us_market": us_market.status(),
        "lists": {"sp100": len(us_tape.SP100), "funds": len(us_tape.INDEX_FUNDS), "desk": await _us_desk_symbols()},
        "feed_note": us_tape.reader.note(),
        "feed": us_tape.reader.current_feed(),
    }


class UsOneWayStart(BaseModel):
    """Read US prices for "Price moves one way" (one_way_us.py): the current session, or the last `days` finished ones."""

    kind: Literal["live", "past"] = "live"
    lists: list[Literal["sp100", "funds", "desk"]] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list, max_length=us_tape.MAX_STOCKS)
    days: int = Field(default=10, ge=1, le=one_way_us.MAX_DAYS)


async def _us_one_way_extra(kind: str) -> dict:
    from app.services import us_market

    return {**us_one_way[kind].snapshot(), "paused": _scans_paused, "us_market": us_market.status(),
            "market_open": us_market.is_open(), "feed_note": us_tape.reader.note()}


@app.post("/api/one-way/us/start")
async def us_one_way_start(body: UsOneWayStart):
    """Read-only: Alpaca's 1-minute candles, no order, nothing armed. Poll GET /api/one-way/us[/past]."""
    _refuse_when_paused()
    names = us_tape.universe(body.lists, body.symbols, await _us_desk_symbols() if "desk" in body.lists else None)
    if not names:
        raise HTTPException(400, "Pick a US stock list or type some tickers (for example AAPL, MSFT).")
    try:
        await us_tape.reader.client()  # no key: say so at once, not once per stock
    except us_tape.NoKey as exc:
        raise HTTPException(409, str(exc)) from exc
    return us_one_way[body.kind].start(names, body.days)


@app.get("/api/one-way/us")
async def us_one_way_live(min_move: float = Query(1.5, ge=0.1, le=20), max_back: float = Query(33, ge=0, le=100)):
    """US stocks whose price has gone one way so far in the session last read."""
    return {**await asyncio.to_thread(one_way_us.live, us_one_way["live"].result, min_move, max_back),
            **await _us_one_way_extra("live")}


@app.get("/api/one-way/us/past")
async def us_one_way_past(
    min_move: float = Query(1.5, ge=0.1, le=20),
    max_back: float = Query(33, ge=0, le=100),
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """US stocks whose price went one way all day on the past days last read, and the next trading day."""
    return {**await asyncio.to_thread(one_way_us.past, us_one_way["past"].result, min_move, max_back, day),
            **await _us_one_way_extra("past")}


@app.get("/api/chop-scan")
async def chop_scan_status():
    fast, slow = _scan_smas()  # "Bot 1's own": what a scan reads when no SMAs are picked, known before any scan
    return {**chop_scanner.snapshot(), "paused": _scans_paused, "auto": chop_autos.snapshot(),
            "desk_sma": {"fast": fast, "slow": slow}}


class TrendAlertUpdate(BaseModel):
    on: bool | None = None
    sizes: list[Literal[1, 2, 3, 5, 10, 15]] | None = None
    direction: Literal["UP", "DOWN", "SAME"] | None = None
    kind: Literal["SIDE", "STRONG"] | None = None
    top_n: int | None = Field(default=None, ge=1, le=trend_rank.MAX_TOP)
    max_age_min: int | None = Field(default=None, ge=0, le=24 * 60)
    min_gap_pct: float | None = Field(default=None, ge=0, le=5)
    skip_fading: bool | None = None
    telegram: bool | None = None
    call: bool | None = None


def _trend_alerts() -> dict:
    from dataclasses import asdict

    return {**asdict(trend_rank.load()), "recent": trend_rank.recent[:20]}


@app.get("/api/chop-scan/trend-alerts")
async def trend_alerts_get():
    """The trend-rank alert settings and the last alerts sent (trend_rank.py). Information only."""
    return _trend_alerts()


@app.put("/api/chop-scan/trend-alerts")
async def trend_alerts_put(body: TrendAlertUpdate):
    """Save the trend-rank alert: after each Trend quality pass in market hours, Telegram / call the top ranks."""
    data = body.model_dump(exclude_none=True)
    if data.get("on") and not (data.get("sizes") or trend_rank.load().sizes):
        raise HTTPException(400, "Tick at least one candle size under Trend on first")
    await asyncio.to_thread(trend_rank.save, data)
    return _trend_alerts()


class ScalpAlertUpdate(BaseModel):
    strong_on: bool | None = None
    strong_min_checks: int | None = Field(default=None, ge=5, le=7)
    strong_side: Literal["BOTH", "UP", "DOWN"] | None = None
    pressure_on: bool | None = None
    pressure_pct: float | None = Field(default=None, ge=50, le=95)
    pressure_side: Literal["BOTH", "BUY", "SELL"] | None = None
    pressure_min_value_cr: float | None = Field(default=None, ge=0, le=100000)
    pressure_min_rvol: float | None = Field(default=None, ge=0, le=100)
    # What "in control" reads: waiting orders, executed volume (the Most active row's flow_buy) or both.
    pressure_basis: Literal["WAITING", "EXECUTED", "BOTH"] | None = None
    pressure_flow_pct: float | None = Field(default=None, ge=50, le=95)
    # Auto-arm (auto_arm.py): PAPER bots unless arm_live is ticked (needs confirm_live).
    arm_strong_on: bool | None = None
    arm_strong_bot: int | None = Field(default=None, ge=1, le=5)
    arm_pressure_on: bool | None = None
    arm_pressure_bot: int | None = Field(default=None, ge=1, le=5)
    # Force order when armed: the bot enters at once on each auto-armed stock (its entry rule picks the side).
    arm_strong_force: bool | None = None
    arm_pressure_force: bool | None = None
    arm_max_day: int | None = Field(default=None, ge=1, le=50)
    #: Which stocks are armed first when more pass than fit: the strongest, or by name.
    arm_order: Literal["STRONG", "AZ"] | None = None
    # Auto-arm price range (₹, 0 = no bound).
    arm_price_min: float | None = Field(default=None, ge=0, le=1_000_000)
    arm_price_max: float | None = Field(default=None, ge=0, le=1_000_000)
    # Trend quality auto-arm: the three SMAs stacked the trend's way / both gaps widening N candles (third SMA).
    arm_strong_stack: bool | None = None
    arm_strong_widen: int | None = Field(default=None, ge=0, le=scalp_alerts.STACK_WIDEN_MAX)
    arm_strong_third: int | None = Field(default=None, ge=3, le=200)
    # Trend quality auto-arm: only stocks the bot would trade at once (its signal and every entry check).
    arm_strong_ready: bool | None = None
    # Auto-arm a LIVE bot too (real Groww orders on its next signal); turning it on needs confirm_live.
    arm_live: bool | None = None
    arm_live_max_day: int | None = Field(default=None, ge=1, le=10)
    # Backtest server: arm this server's own bots ("here") or the main desk's over the link ("desk").
    arm_on: Literal["here", "desk"] | None = None
    confirm_live: bool = False


@app.get("/api/scalp-alerts")
async def scalp_alerts_get():
    """The Scalp page's two Telegram alerts (scalp_alerts.py) and the last ones sent. Information only."""
    return await asyncio.to_thread(scalp_alerts.view)


@app.put("/api/scalp-alerts")
async def scalp_alerts_put(body: ScalpAlertUpdate):
    """Save the strong-trend and buyer / seller alerts and the auto-arm. Nothing is ordered. Ticking "Also arm a LIVE
    bot" needs confirm_live (409 without): auto-armed stocks on a LIVE bot are traded with real Groww orders."""
    raw = body.model_dump(exclude_none=True)
    confirm = bool(raw.pop("confirm_live", False))
    current = await asyncio.to_thread(scalp_alerts.load)
    if raw.get("arm_live") and not confirm and not current.arm_live:
        raise HTTPException(
            409,
            "Auto-arming a LIVE bot means real Groww orders on its next signal. Confirm it on the page "
            "(confirm_live) to turn it on.",
        )
    # With a LIVE bot allowed, "Force order when armed" sends a real Groww order the moment a stock is armed.
    live_after = bool(raw.get("arm_live", current.arm_live))
    force_new = any(raw.get(k) and not getattr(current, k) for k in ("arm_strong_force", "arm_pressure_force"))
    force_after = any(bool(raw.get(k, getattr(current, k))) for k in ("arm_strong_force", "arm_pressure_force"))
    if live_after and not confirm and (force_new or (force_after and raw.get("arm_live") and not current.arm_live)):
        raise HTTPException(
            409,
            "With \"Also arm a LIVE bot\" on, \"Force order when armed\" places a real Groww order the moment a stock "
            "is auto-armed. Confirm it on the page (confirm_live) to turn it on.",
        )
    third = raw.get("arm_strong_third")
    if third is not None:
        cfg = engine.load_config() if engine is not None else None
        fast, slow = (int(cfg.sma_fast), int(cfg.sma_slow)) if cfg is not None else (9, 21)
        if third in (fast, slow):
            raise HTTPException(400, f"The third SMA must be a different length from SMA {fast} and SMA {slow}.")
    await asyncio.to_thread(scalp_alerts.save, raw)
    return await asyncio.to_thread(scalp_alerts.view)


# ---- Scan & arm (scan_arm.py) -------------------------------------------------------------------
# A Trend quality pass, then the matching stocks go on one bot's Trade list (arming only, no order).
# On the desk the bots are armed in-process; on the scanner (and the backtest server with the link
# token) through the desk link, so the desk's own checks apply (LIVE needs confirm_live).

SCAN_ARM_WAIT_SEC = 30 * 60


def _scan_arm_can_scan() -> bool:
    return server_role.scans_enabled() and not _scans_paused


def _scan_arm_remote() -> bool:
    """True where the bots to arm are the desk's, reached over the link."""
    return server_role.is_scanner() or (server_role.is_backtest() and bool(server_role.link_token()))


async def _scan_arm_bots(remote: bool | None = None) -> dict[int, dict]:
    if _scan_arm_remote() if remote is None else remote:
        from app.api.routes_link import desk_armed

        body = await desk_armed()
        if body.get("error"):
            raise RuntimeError(body["error"])
    else:
        body = await asyncio.to_thread(armed_lists)
    return {int(b["bot"]): b for b in body.get("bots", []) if b.get("bot") in (1, *EXTRA_BOTS)}


async def _scan_arm_arm(bot: int, symbol: str, source: str, confirm_live: bool, remote: bool | None = None) -> str | None:
    """Put one stock on a bot's Trade list. None when armed, else why not."""
    if _scan_arm_remote() if remote is None else remote:
        from app.api import routes_link

        try:
            res = await routes_link._to_desk(
                "POST",
                routes_link.ARM_PATH,
                {"target": str(bot), "symbol": symbol, "source": source, "confirm_live": confirm_live},
            )
        except HTTPException as exc:
            return str(exc.detail)
        finally:
            routes_link._cache.pop("desk", None)
        if res.status_code == 200:
            return None
        try:
            detail = json.loads(res.body).get("detail")
        except (ValueError, AttributeError):
            detail = None
        return str(detail or f"the desk answered {res.status_code}")
    try:
        await _set_trade_symbol(_bot_engine_for(bot), TradeSymbolUpdate(symbol=symbol, armed=True, source=source))
    except HTTPException as exc:
        return str(exc.detail)
    return None


async def _scan_arm_scan(symbols: list[str], minutes: int, progress) -> dict:
    """One Trend quality pass of these stocks (waits for a pass already running), then its snapshot."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SCAN_ARM_WAIT_SEC
    while True:
        if not server_role.scans_enabled():
            raise RuntimeError(server_role.SCANS_OFF_TEXT)
        if _scans_paused:
            raise RuntimeError(_PAUSED_TEXT)
        if not chop_scanner.status.running:
            before, as_of = chop_scanner.passes, chop_scanner.status.as_of
            _start_chop(
                symbols, minutes=minutes, quiet_min=chop_scan.QUIET_MIN_DEFAULT, alert_on_quiet=False,
                price_min=0.0, price_max=0.0, force=True, source="scan-arm",
            )
            if chop_scanner.passes != before:
                break
            progress("Waiting a minute after the last scan")
        else:
            progress("Waiting for the Trend quality scan already running")
        if loop.time() > deadline:
            raise RuntimeError("The scan could not start in time.")
        await asyncio.sleep(3)
    while chop_scanner.status.running:
        st = chop_scanner.status
        progress(f"Scanning {st.done}/{st.total} stocks")
        if loop.time() > deadline:
            raise RuntimeError("The scan took too long.")
        await asyncio.sleep(2)
    snap = chop_scanner.snapshot()
    if snap.get("as_of") == as_of:
        raise RuntimeError(snap.get("error") or "The scan did not finish.")
    return snap


def _auto_arm_remote() -> bool:
    """Auto-arm (auto_arm.py) arms the bots of the server the scan ran on; the scanner has none, so the desk's. On
    the backtest server "Arm on: Main desk" (`arm_on = "desk"`, with the link token) arms the desk's bots too."""
    if server_role.is_scanner():
        return True
    return (server_role.is_backtest() and bool(server_role.link_token())
            and scalp_alerts.load().arm_on == "desk")


async def _auto_arm_bots() -> dict[int, dict]:
    return await _scan_arm_bots(remote=_auto_arm_remote())


async def _auto_arm_arm(bot: int, symbol: str, source: str, live: bool = False) -> str | None:
    # confirm_live only when auto_arm found the bot LIVE and "Also arm a LIVE bot" (arm_live, confirmed when it was
    # ticked) is on; the desk still checks one LIVE bot per stock.
    return await _scan_arm_arm(bot, symbol, source, live, remote=_auto_arm_remote())


async def _auto_arm_force(bot: int, symbol: str, live: bool = False) -> tuple[bool, str]:
    """Auto-arm's "Force order when armed": the bot enters at once on a stock it was just armed with (its entry rule
    picks the side: colour mode the last closed colour candle, else the SMA side). (placed, note)."""
    if _auto_arm_remote():
        from app.api import routes_link

        try:
            res = await routes_link._to_desk(
                "POST", routes_link.FORCE_PATH, {"target": str(bot), "symbol": symbol, "confirm_live": live}
            )
        except HTTPException as exc:
            return False, str(exc.detail)
        try:
            data = json.loads(res.body)
        except (ValueError, AttributeError):
            data = {}
        if res.status_code == 200:
            return True, str(data.get("last_signal") or "ordered")
        return False, str(data.get("detail") or f"the desk answered {res.status_code}")
    eng = _bot_engine_for(bot)
    try:
        result = await eng.force_order(symbol, auto=True)
    except ForceRefused as exc:
        return False, str(exc)
    # A check can still say no inside the order path (cap, loss lock, one LIVE bot per stock): placed = now held.
    return symbol.upper() in eng.positions, str(result)


async def arm_ready(bot: int, symbol: str, side: str) -> str | None:
    """Would `bot` trade `symbol` on `side` at once? None = yes, else why not (StrategyEngine.ready_refusal: its own
    entry signal and every ticked entry check on the stock's candles). Read-only, no order."""
    try:
        eng = _bot_engine_for(int(bot))
    except KeyError:
        return f"Bot {bot} was not found"
    return await eng.ready_refusal(symbol, side)


async def _auto_arm_ready(bot: int, symbol: str, side: str) -> str | None:
    """Auto-arm's "only when the bot would trade it now": asked on the server whose bots are armed (the desk's over
    the link from the scanner / a backtest server arming the desk)."""
    if _auto_arm_remote():
        from app.api import routes_link

        try:
            res = await routes_link._to_desk(
                "POST", routes_link.READY_PATH, {"target": str(bot), "symbol": symbol, "side": str(side or "UP")}
            )
        except HTTPException as exc:
            return f"the desk could not be asked ({exc.detail})"
        try:
            data = json.loads(res.body)
        except (ValueError, AttributeError):
            data = {}
        if res.status_code != 200:
            return f"the desk could not be asked ({data.get('detail') or res.status_code})"
        return data.get("why") or None
    return await arm_ready(bot, symbol, side)


async def _auto_arm_notify(message: str) -> None:
    from app.services.alert_notifier import alert_notifier

    await alert_notifier.send_quiet(message)


def pressure_note(snapshot: dict) -> int:
    """Keep a finished Most active pass's buyers' shares for the buyers / sellers fade exit (pressure_exit.py)."""
    try:
        return pressure_exit_mod.note_scan(snapshot)
    except Exception:  # noqa: BLE001
        logging.getLogger("sma.pressure_exit").exception("buyers / sellers reads not kept")
        return 0


async def auto_arm_after(kind: str, snapshot: dict) -> dict | None:
    """Auto-arm after a finished Trend quality pass (`strong`) or Most active scan (`pressure`). Never raises."""
    return await auto_arm.after_scan(
        kind, snapshot, bots=_auto_arm_bots, arm=_auto_arm_arm, notify=_auto_arm_notify, force=_auto_arm_force,
        ready=_auto_arm_ready,
    )


def _scan_arm_hooks() -> dict:
    return {
        "symbols": lambda lists: _auto_symbols(False, lists),
        "scan": _scan_arm_scan,
        "bots": _scan_arm_bots,
        "arm": _scan_arm_arm,
    }


async def _scan_arm_alert(message: str) -> None:
    from app.services.alert_notifier import alert_notifier

    await alert_notifier.send(message)


def _scan_arm_scheduled(p: scan_arm.Preset, at: str) -> None:
    """A preset's time came: run it (PAPER bots only) and send the result as a Telegram."""
    scan_arm_runner.start(p, trigger="schedule", at=at, notify=_scan_arm_alert, **_scan_arm_hooks())


class ScanArmPresetBody(BaseModel):
    id: str | None = Field(default=None, max_length=16)
    name: str | None = Field(default=None, max_length=40)
    bot: Literal[1, 2, 3, 4, 5] | None = None
    lists: list[Literal["armed", "fno", "nifty50", "nifty100", "niftybank"]] | None = None
    minutes: Literal[1, 2, 3, 5, 10, 15] | None = None
    sizes: list[Literal[1, 2, 3, 5, 10, 15]] | None = Field(default=None, max_length=6)
    direction: Literal["UP", "DOWN", "SAME"] | None = None
    kind: Literal["SIDE", "STRONG"] | None = None
    max_age_min: int | None = Field(default=None, ge=0, le=24 * 60)
    min_gap_pct: float | None = Field(default=None, ge=0, le=5)
    skip_fading: bool | None = None
    top_n: int | None = Field(default=None, ge=1, le=scan_arm.MAX_TOP)
    times: list[str] | None = Field(default=None, max_length=scan_arm.MAX_TIMES)
    on: bool | None = None


class ScanArmRunBody(BaseModel):
    preset_id: str | None = Field(default=None, max_length=16)
    # Or a one-off recipe, not saved.
    preset: ScanArmPresetBody | None = None
    # The person confirmed arming on a LIVE bot (terminal button only; MCP and the schedule never send it).
    confirm_live: bool = False
    source: Literal["manual", "mcp"] = "manual"


def _scan_arm_state() -> dict:
    return {
        "presets": [scan_arm.preset_dict(p) for p in scan_arm.load()],
        "running": {"name": scan_arm_runner.current, "stage": scan_arm_runner.stage} if scan_arm_runner.busy else None,
        "recent": scan_arm_runner.recent[:10],
        "scans_enabled": server_role.scans_enabled(),
        "paused": _scans_paused,
        "arms_desk": _scan_arm_remote(),
        "grace_min": scan_arm.GRACE_MIN,
    }


@app.get("/api/scan-arm")
async def scan_arm_get():
    """Scan & arm presets, the run in progress and the last runs (scan_arm.py)."""
    return await asyncio.to_thread(_scan_arm_state)


@app.put("/api/scan-arm/presets")
async def scan_arm_save(body: ScanArmPresetBody):
    """Add (no id) or change a Scan & arm preset. Times are IST "HH:MM" between 09:15 and 15:30."""
    data = body.model_dump(exclude_none=True)
    if body.sizes is not None and not body.sizes:
        raise HTTPException(400, "Tick at least one candle size")
    if body.times is not None:
        bad = [t for t in body.times if not scan_arm._clean_times([t])]
        if bad:
            raise HTTPException(400, f"Times are HH:MM between 09:15 and 15:30 IST (not {', '.join(bad[:3])})")
    if body.id and scan_arm.get(body.id) is None:
        raise HTTPException(404, "No such preset")
    try:
        p = await asyncio.to_thread(scan_arm.save, data)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return scan_arm.preset_dict(p)


@app.delete("/api/scan-arm/presets/{pid}")
async def scan_arm_delete(pid: str):
    if not await asyncio.to_thread(scan_arm.delete, pid):
        raise HTTPException(404, "No such preset")
    return {"deleted": pid}


@app.post("/api/scan-arm/run")
async def scan_arm_run(body: ScanArmRunBody):
    """Run a preset (or a one-off recipe) now, in the background: scan, then arm the matches.
    Poll GET /api/scan-arm. Arming only: no order. A LIVE bot needs confirm_live (never from MCP)."""
    if not server_role.scans_enabled():
        raise HTTPException(409, server_role.SCANS_OFF_TEXT)
    if _scans_paused:
        raise HTTPException(409, _PAUSED_TEXT)
    if scan_arm_runner.busy:
        raise HTTPException(409, "A Scan & arm run is already going; wait for it to finish.")
    if body.preset_id:
        p = await asyncio.to_thread(scan_arm.get, body.preset_id)
        if p is None:
            raise HTTPException(404, "No such preset")
    elif body.preset is not None:
        p = scan_arm.clean(body.preset.model_dump(exclude_none=True, exclude={"id", "times", "on"}))
        p.name = body.preset.name or "One-off scan"
    else:
        raise HTTPException(400, "Give a preset_id or a preset")
    confirm_live = body.confirm_live and body.source == "manual"
    try:
        bots_now = await _scan_arm_bots()
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
    bot = bots_now.get(p.bot)
    if bot is None:
        raise HTTPException(404, f"Bot {p.bot} was not found")
    if (bot.get("mode") or "PAPER").upper() == "LIVE" and not confirm_live:
        raise HTTPException(
            409,
            f"{bot.get('name') or f'Bot {p.bot}'} is LIVE: confirm the LIVE arm in the terminal"
            + (" (outside tools only arm PAPER bots)." if body.source == "mcp" else "."),
        )
    scan_arm_runner.start(p, trigger=body.source, confirm_live=confirm_live, **_scan_arm_hooks())
    return {"started": True, "preset": scan_arm.preset_dict(p)}


class FastMoveUpdate(BaseModel):
    on: bool | None = None
    pct: float | None = Field(default=None, ge=0.05, le=fast_move.MAX_PCT)
    minutes: int | None = Field(default=None, ge=1, le=fast_move.MAX_MINUTES)
    scan_on: bool | None = None
    scan_speed: float | None = Field(default=None, ge=0.01, le=fast_move.MAX_SPEED)
    cooldown_min: int | None = Field(default=None, ge=1, le=240)
    call: bool | None = None


def _fast_moves() -> dict:
    from dataclasses import asdict

    return {
        **asdict(fast_move.load()),
        "recent": fast_move.watcher.recent[:20],
        "watches_armed": not server_role.no_orders(),
        "scans_enabled": server_role.scans_enabled(),
    }


@app.get("/api/fast-moves")
async def fast_moves_get():
    """Fast-move alert settings and the last alerts (fast_move.py). Alerts only."""
    return await asyncio.to_thread(_fast_moves)


@app.put("/api/fast-moves")
async def fast_moves_put(body: FastMoveUpdate):
    """Save the fast-move alerts: armed / held stocks moving `pct` % within `minutes`, and fast movers in the scans."""
    await asyncio.to_thread(fast_move.save, body.model_dump(exclude_none=True))
    return await asyncio.to_thread(_fast_moves)


class PortfolioRiskUpdate(BaseModel):
    on: bool | None = None
    max_gross_rs: float | None = Field(default=None, ge=0, le=1e11)
    max_net_rs: float | None = Field(default=None, ge=0, le=1e11)
    max_positions: int | None = Field(default=None, ge=0, le=500)
    max_stock_rs: float | None = Field(default=None, ge=0, le=1e11)
    max_together: int | None = Field(default=None, ge=0, le=100)
    together_corr: float | None = Field(default=None, ge=0.3, le=0.99)
    max_sector_rs: float | None = Field(default=None, ge=0, le=1e11)
    max_sector_positions: int | None = Field(default=None, ge=0, le=500)
    risk_per_trade_rs: float | None = Field(default=None, ge=0, le=1e9)
    risk_max_x: float | None = Field(default=None, ge=1, le=20)
    vol_budget_rs: float | None = Field(default=None, ge=0, le=1e11)


@app.get("/api/portfolio-risk")
async def portfolio_risk_get():
    """Portfolio risk (portfolio_risk.py): the limits, what Bots 1-5 hold together now (per PAPER / LIVE book), the
    open trades that move together and the entries it refused. Read-only."""
    return await asyncio.to_thread(portfolio_risk.guard.snapshot)


@app.put("/api/portfolio-risk")
async def portfolio_risk_put(body: PortfolioRiskUpdate):
    """Save the portfolio limits. They only ever refuse a new entry: no trade is closed, changed or ordered."""
    await asyncio.to_thread(portfolio_risk.save, body.model_dump(exclude_none=True))
    return await asyncio.to_thread(portfolio_risk.guard.snapshot)


class MorningScanStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=CROSS_SCAN_MAX)
    force: bool = False


@app.post("/api/morning-scan/start")
async def morning_scan_start(body: MorningScanStart):
    """Start the 09:30 morning checklist (read-only: candles only, no order). Poll GET /api/morning-scan.

    Five checks on the three 09:15-09:30 five-minute candles per stock (morning_scan.py), with the
    main desk's SMA periods. No bot setting is read or changed.
    """
    _refuse_when_paused()
    cfg = engine.load_config()
    try:
        return morning_scanner.start(
            body.symbols,
            lambda symbol, start, end: fetch_frame(_scan_broker(), symbol, start, end),
            sma_fast=int(cfg.sma_fast),
            sma_slow=int(cfg.sma_slow),
            force=body.force,
            job=_scan_job(scan_worker.morning_job, int(cfg.sma_fast), int(cfg.sma_slow), morning_scan.CANDLE_MIN),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/morning-scan")
async def morning_scan_status():
    return {**morning_scanner.snapshot(), "paused": _scans_paused}


class FirstCandleStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=CROSS_SCAN_MAX)
    minutes: Literal[1, 3, 5, 10, 15] = 5
    candle_no: int = Field(default=2, ge=1, le=6)
    side_rule: Literal["NTH", "MAJORITY", "AGREE"] = "NTH"
    majority_by: Literal["COUNT", "SIZE"] = "COUNT"
    min_body_pct: float = Field(default=0.0, ge=0, le=5)
    dir_rule: Literal["COLOUR", "CLOSES", "BOTH"] = "COLOUR"
    ha: bool = False
    #: Also the last N closed candles before the read time (0 = off).
    last_n: int = Field(default=3, ge=0, le=first_candles.MAX_LAST)
    #: Read as of this time (ISO, e.g. a saved scan's time); empty = now. A future time reads now.
    at: str | None = Field(default=None, max_length=40)


@app.post("/api/first-candles/start")
async def first_candles_start(body: FirstCandleStart):
    """Read the day's first N candles of each stock (the Most active card's "First candles"; read-only, candles only,
    no order): their colours and the call by the Second candle rule (first_candles.py). Poll GET /api/first-candles."""
    _refuse_when_paused()
    rule = first_candles.Rule(body.minutes, body.candle_no, body.side_rule, body.majority_by, body.min_body_pct, body.dir_rule, body.ha, body.last_n)
    when = None
    if body.at:
        try:
            when = dt.datetime.fromisoformat(body.at)
        except ValueError as exc:
            raise HTTPException(400, "at must be an ISO date-time") from exc
        when = when.replace(tzinfo=IST) if when.tzinfo is None else when.astimezone(IST)
        if when >= dt.datetime.now(IST):
            when = None
    try:
        return first_candle_scanner.start(
            body.symbols, lambda symbol, start, end: fetch_frame(_scan_broker(), symbol, start, end), rule, now=when
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/first-candles")
async def first_candles_status():
    return {**first_candle_scanner.snapshot(), "paused": _scans_paused}


class CarryScanStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=CROSS_SCAN_MAX)
    minutes: Literal[1, 3, 5, 10, 15] = 5
    force: bool = False


@app.post("/api/carry-scan/start")
async def carry_scan_start(body: CarryScanStart):
    """Start the carry-over scan (read-only: candles only, no order). Poll GET /api/carry-scan.

    Per stock, on the picked candle: which way the SMA fast / slow pointed at yesterday's close, and today whether it
    continued or reversed, the gap at the open, the deviation from yesterday's closing SMA and the best / worst move
    (carry_scan.py), with the main desk's SMA periods. No bot setting is read or changed.
    """
    _refuse_when_paused()
    cfg = engine.load_config()
    try:
        return carry_scanner.start(
            body.symbols,
            lambda symbol, start, end: fetch_frame(_scan_broker(), symbol, start, end),
            minutes=body.minutes,
            sma_fast=int(cfg.sma_fast),
            sma_slow=int(cfg.sma_slow),
            force=body.force,
            job=_scan_job(scan_worker.carry_job, int(cfg.sma_fast), int(cfg.sma_slow), body.minutes),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/carry-scan")
async def carry_scan_status():
    return {**carry_scanner.snapshot(), "paused": _scans_paused}


class TurnScanStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=CROSS_SCAN_MAX)
    minutes: Literal[1, 3, 5, 10, 15] = 5
    count: int = Field(default=turn_scan.DEFAULT_COUNT, ge=1, le=turn_scan.MAX_COUNT)
    rule: Literal["COLOUR", "CLOSES", "BOTH"] = "COLOUR"
    need_fast: bool = True
    # What lists a stock: candles in a row, a sharp V on the fast SMA (each leg at least `v_min` ATRs a candle), or both.
    look: Literal["CANDLES", "V", "BOTH"] = "CANDLES"
    v_min: float = Field(default=turn_scan.DEFAULT_V_MIN, ge=turn_scan.V_MIN, le=turn_scan.V_MAX)
    # The scan's own SMA periods; 0 / 0 = the main desk's.
    sma_fast: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    sma_slow: int = Field(default=0, ge=0, le=cross_scan.SMA_MAX)
    alert: bool = False
    force: bool = False


def _start_turn(symbols: list[str], c, force: bool, source: str = "manual") -> dict:
    """One Turning pass with the choices on `c` (a TurnScanStart or the auto re-scan's settings). ValueError in plain words."""
    fast, slow = _scan_smas(c.sma_fast, c.sma_slow)
    if turn_scanner.status.running:
        return turn_scanner.snapshot()
    _turn_alert["on"] = bool(c.alert)
    return turn_scanner.start(
        symbols,
        lambda symbol, start, end: fetch_frame(_scan_broker(), symbol, start, end),
        minutes=c.minutes,
        count=c.count,
        rule=c.rule,
        need_fast=c.need_fast,
        look=c.look,
        v_min=c.v_min,
        sma_fast=fast,
        sma_slow=slow,
        force=force,
        job=_scan_job(
            scan_worker.turn_job, fast, slow, c.minutes,
            extra=(c.count, c.rule, c.need_fast, c.look, c.v_min),
        ),
        source=source,
    )


@app.post("/api/turn-scan/start")
async def turn_scan_start(body: TurnScanStart):
    """Start the Turning scan (read-only: candles only, no order). Poll GET /api/turn-scan.

    Per stock, on the picked candle: the SMA trend now and, when the last `count` closed candles in a row went the other
    way (and, with `need_fast`, closed beyond the fast SMA) and / or the fast SMA itself made a sharp V (`look`, `v_min`),
    how close the cross is (turn_scan.py), on the asked SMA periods, else the main desk's. `alert` sends the stocks newly
    turning by Telegram (quiet-runner channel) in market hours."""
    _refuse_when_paused()
    try:
        out = _start_turn(body.symbols, body, body.force)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # A manual scan counts as a run: the next automatic one waits a full interval.
    turn_autos.note_run()
    return out


async def _turn_auto_start(s: turn_auto.TurnAutoSettings) -> None:
    """One automatic Turning pass with the tab's saved choices (read-only)."""
    if _scans_paused:
        raise RuntimeError("Scans are paused at the top of the Scalp page.")
    if turn_scanner.status.running:
        return
    _start_turn(await _auto_symbols(False, s.lists), s, True, "auto")


class TurnAutoUpdate(BaseModel):
    on: bool | None = None
    every_min: Literal[5, 10, 15, 20, 30, 45, 60] | None = None
    minutes: Literal[1, 3, 5, 10, 15] | None = None
    count: int | None = Field(default=None, ge=1, le=turn_scan.MAX_COUNT)
    rule: Literal["COLOUR", "CLOSES", "BOTH"] | None = None
    need_fast: bool | None = None
    look: Literal["CANDLES", "V", "BOTH"] | None = None
    v_min: float | None = Field(default=None, ge=turn_scan.V_MIN, le=turn_scan.V_MAX)
    sma_fast: int | None = Field(default=None, ge=0, le=cross_scan.SMA_MAX)
    sma_slow: int | None = Field(default=None, ge=0, le=cross_scan.SMA_MAX)
    alert: bool | None = None
    lists: list[Literal["armed", "fno", "nifty50", "nifty100", "niftybank"]] | None = None


@app.put("/api/turn-scan/auto")
async def turn_scan_auto(body: TurnAutoUpdate):
    """Turn the server's Turning re-scan on/off, how often, and the choices it scans with. Read-only scans only."""
    if body.on and not server_role.scans_enabled():
        raise HTTPException(409, server_role.SCANS_OFF_TEXT)
    if body.sma_fast is not None or body.sma_slow is not None:
        try:
            cross_scan.pick_smas(body.sma_fast, body.sma_slow, 9, 21)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    turn_autos.update(**body.model_dump())
    return turn_autos.snapshot()


@app.get("/api/turn-scan")
async def turn_scan_status():
    fast, slow = _scan_smas()
    return {**turn_scanner.snapshot(), "alert": _turn_alert["on"], "paused": _scans_paused, "auto": turn_autos.snapshot(),
            "desk_sma": {"fast": fast, "slow": slow}}


# ---- Bot-ready scan (bot_scan.py): which stocks would this bot trade right now? -------------------------------
bot_scanner = bot_scan.BotScanner()
_bot_scan_last = {"started": 0.0}
_bot_scan_loop_task: asyncio.Task | None = None


def _bot_scan_reader(eng: StrategyEngine, cfg, hours: bool, cross_within: int = 0):
    """One stock's verdict for the Bot-ready scan: its 1-minute candles (a bot's own tape when one watches it, else
    the day cache plus today's download on the scans' Groww login, paced, after the bots), then the bot's own reading
    (StrategyEngine.ready_read). Read-only."""
    own = _cfg_for(cfg, "")
    need_days = candles_mod.history_need(
        int(getattr(own, "candle_minutes", 1) or 1),
        max(int(own.sma_slow or 21), stack_entry_mod.longest(own)),
    )[0]
    today = dt.datetime.now(IST).date()
    first = today - dt.timedelta(days=max(5, int(need_days)))

    async def fetch(symbol, start, end):
        await groww_pressure.wait_for_bots()
        try:
            return await fetch_frame(_scan_broker(), symbol, start, end)
        finally:
            await asyncio.sleep(scan_worker.MIN_GAP_SEC)

    async def read(symbol: str) -> dict:
        tape, ltp = _tape_for(symbol), None
        if tape is not None:
            for e in [engine, *bot_engines.values()]:
                ltp = getattr(e, "_ltps", {}).get(symbol) or ltp
        else:
            tape = await strategy_lab.load_tape(symbol, first, today, fetch)
        verdict = eng.ready_read(symbol, tape, ltp, None, cfg, hours, cross_within=cross_within)
        await asyncio.sleep(0)  # let the bots' own pass run between two stocks
        return verdict

    return read


async def _bot_scan_start(source: str = "manual", symbols: list[str] | None = None) -> dict:
    if server_role.is_scanner():
        raise HTTPException(400, "The Bot-ready scan reads a bot's own settings, so it runs where the bots are: open it on the desk.")
    _refuse_when_paused()
    s = await asyncio.to_thread(bot_scan.load)
    try:
        eng = _bot_engine_for(int(s.bot))
    except KeyError:
        raise HTTPException(400, f"Bot {s.bot} is not on this server.") from None
    cfg = eng.load_config()
    names = symbols or await _auto_symbols(False, s.lists)
    try:
        return bot_scanner.start(
            names, _bot_scan_reader(eng, cfg, market_is_open(), int(s.cross_within)), bot=int(s.bot),
            bot_name=(getattr(cfg, "bot_name", None) or f"Bot {s.bot}"),
            mode=(cfg.trading_mode or "PAPER").upper(), rules=bot_scan.rules(_cfg_for(cfg, ""), int(s.cross_within)), source=source,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


async def _bot_scan_arm(bot: int, symbol: str, source: str) -> str | None:
    return await _scan_arm_arm(bot, symbol, source, False, remote=False)


async def _bot_scan_enter(bot: int, symbol: str, cross_within: int = 0) -> tuple[bool, str]:
    """The Bot-ready scan's "Enter as soon as it is armed": the bot reads the stock once more and, still ready, enters
    at once (StrategyEngine.ready_order). PAPER bots only: a LIVE bot is never ordered from here."""
    if server_role.is_scanner():
        return False, "no bots on the scanner server"
    try:
        eng = _bot_engine_for(int(bot))
    except KeyError:
        return False, f"Bot {bot} is not on this server"
    if (eng.load_config().trading_mode or "PAPER").upper() != "PAPER":
        return False, "the bot is LIVE: the Bot-ready scan only enters on PAPER bots"
    try:
        result = await eng.ready_order(symbol, cross_within=cross_within)
    except ForceRefused as exc:
        return False, str(exc)
    return result.startswith(("opened", "reversed")), result


async def _bot_scan_done(rows: list[dict], bot: int) -> None:
    async def bots():
        return await _scan_arm_bots(remote=False)

    await bot_scan.after_scan(rows, bot, bots=bots, arm=_bot_scan_arm, notify=_auto_arm_notify, enter=_bot_scan_enter)


bot_scanner.on_done = _bot_scan_done


async def _bot_scan_loop() -> None:
    """The Bot-ready scan by itself every `every_min` minutes while NSE is open (settings: `auto`)."""
    while True:
        await asyncio.sleep(bot_scan.CHECK_SEC)
        try:
            if _scans_paused or not server_role.scans_enabled() or server_role.is_scanner() or not market_is_open():
                continue
            s = await asyncio.to_thread(bot_scan.load)
            if bot_scanner.running or not bot_scan.due(s, _bot_scan_last["started"], time.monotonic()):
                continue
            _bot_scan_last["started"] = time.monotonic()
            await _bot_scan_start("auto")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the loop never dies on one bad pass
            logging.getLogger("sma.bot_scan").exception("auto bot-ready scan failed")


def _start_bot_scan_loop() -> None:
    global _bot_scan_loop_task
    if _bot_scan_loop_task is None or _bot_scan_loop_task.done():
        _bot_scan_loop_task = asyncio.create_task(_bot_scan_loop())


class BotScanSettings(BaseModel):
    bot: int | None = Field(default=None, ge=1, le=5)
    lists: list[Literal["armed", "fno", "nifty50", "nifty100", "niftybank"]] | None = None
    side: Literal["BOTH", "LONG", "SHORT"] | None = None
    auto: bool | None = None
    every_min: Literal[1, 2, 3, 5, 10, 15, 30] | None = None
    arm: bool | None = None
    arm_max_day: int | None = Field(default=None, ge=1, le=bot_scan.MAX_DAY)
    enter: bool | None = None
    cross_within: int | None = Field(default=None, ge=0, le=bot_scan.CROSS_MAX)


def _bot_scan_view() -> dict:
    s = bot_scan.load()
    out = {**bot_scanner.snapshot(), "settings": dataclasses.asdict(s), "paused": _scans_paused,
           "every_choices": list(bot_scan.EVERY_CHOICES), "recent": bot_scan.recent[:10],
           "armed_today": list(bot_scan.armed_today(dt.datetime.now(IST)))}
    try:
        # What the picked bot asks for right now, even before the first scan.
        cfg = _bot_engine_for(int(s.bot)).load_config()
        out["bot_rules"] = bot_scan.rules(_cfg_for(cfg, ""), int(s.cross_within))
        out["bot_mode"] = (cfg.trading_mode or "PAPER").upper()
    except Exception:  # noqa: BLE001
        out["bot_rules"], out["bot_mode"] = None, None
    return out


@app.get("/api/bot-scan")
async def bot_scan_status():
    """The Bot-ready scan (bot_scan.py): the last pass's rows, its settings and what the picked bot asks for."""
    return await asyncio.to_thread(_bot_scan_view)


@app.put("/api/bot-scan/settings")
async def bot_scan_settings(body: BotScanSettings):
    """Save the Bot-ready scan's bot, stock lists, side, auto scan and auto-arm. Nothing is ordered."""
    await asyncio.to_thread(bot_scan.save, body.model_dump(exclude_none=True))
    return await asyncio.to_thread(_bot_scan_view)


class BotScanStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=CROSS_SCAN_MAX)


@app.post("/api/bot-scan/start")
async def bot_scan_start(body: BotScanStart):
    """Start one Bot-ready pass (read-only: candles and the bot's own checks, no order). Poll GET /api/bot-scan."""
    _bot_scan_last["started"] = time.monotonic()
    await _bot_scan_start("manual", [s for s in body.symbols if is_nse_symbol((s or "").strip().upper())] or None)
    return await asyncio.to_thread(_bot_scan_view)


@app.post("/api/bot-scan/stop")
async def bot_scan_stop():
    bot_scanner.stop("Stopped.")
    return await asyncio.to_thread(_bot_scan_view)


class High52ScanStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=CROSS_SCAN_MAX)
    force: bool = False


@app.post("/api/high52-scan/start")
async def high52_scan_start(body: High52ScanStart):
    """Start the 52-week high scan (read-only: Groww daily candles, no order). Poll GET /api/high52-scan.

    Each stock's distance from its 52-week high and low, whether it broke the high today, the day's and the
    year's move (high52.py). No bot setting is read or changed.
    """
    _refuse_when_paused()
    try:
        return high52_scanner.start(
            body.symbols,
            lambda symbol, start, end: high52.fetch_daily(_scan_broker(), symbol, start, end),
            force=body.force,
            job=_scan_job(scan_worker.high52_job, 0, 0, high52.DAILY_MINUTES),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/high52-scan")
async def high52_scan_status():
    return {**high52_scanner.snapshot(), "paused": _scans_paused}


# ---- open P&L log: each desk's "Open" figure, minute by minute (open_pnl_log.py)

OPEN_PNL_DESKS = ("1", "2", "3", "4", "5", "research")


def _open_pnl_desks() -> list[tuple[str, object]]:
    """Every live desk the log samples: the main desk (bot 1), bots 2-4 and the research desk."""
    out: list[tuple[str, object]] = [("1", engine)]
    out += [(str(n), eng) for n, eng in sorted(bot_engines.items())]
    out.append(("research", research_engine))
    return out


def _closed_by_stock(day: str, desk: str | None = None, modes: set[str] | None = None, run_id: int | None = None,
                     per_qty: int = 0):
    """The day's closed trades of one book as (symbol, exit "HH:MM", gross P&L), for the per-stock P&L log.

    `per_qty` > 0 restates each trade's gross P&L as if it had been that many shares (P&L dashboard's "Qty")."""
    from sqlalchemy import or_

    from models import TradeLog
    from strategy_engine import _mode_filter, bot_rows

    with session_factory()() as db:
        q = db.query(TradeLog.symbol, TradeLog.exit_time, TradeLog.gross_pnl, TradeLog.qty).filter(
            TradeLog.date == day, TradeLog.exit_time.isnot(None)
        )
        if run_id is not None:
            q = q.filter(TradeLog.run_id == run_id)
        elif desk == "research":
            q = q.filter(TradeLog.mode == "RESEARCH")
        else:
            q = q.filter(bot_rows(int(desk or 1)), or_(*[_mode_filter(m) for m in (modes or {"PAPER"})]))
        return [
            (str(sym).upper(), exit_at.strftime("%H:%M"), pnl_dashboard.per_qty(float(gross or 0.0), qty, per_qty))
            for sym, exit_at, gross, qty in q.all()
            if exit_at is not None
        ]


@app.get("/api/open-pnl")
async def open_pnl(
    desk: Literal["1", "2", "3", "4", "5", "research"] = "1",
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """One desk's open P&L through a day, one point a minute (the latest day when none is given). Read-only."""
    days = await asyncio.to_thread(open_pnl_log.days, desk)
    pick = day or (days[0]["day"] if days else None)
    series = await asyncio.to_thread(open_pnl_log.points, pick, desk) if pick else []
    modes = {str(p.get("mode") or "PAPER").upper() for p in series} or {"PAPER"}
    closed = await asyncio.to_thread(_closed_by_stock, pick, desk, modes) if pick else []
    return {
        "desk": desk,
        "day": pick,
        "days": days,
        "points": series,
        "by_stock": open_pnl_log.by_stock(series, closed),
        "summary": open_pnl_log.summary(series),
        "every_sec": open_pnl_log.EVERY_SEC,
        "keep_days": open_pnl_log.keep_days(),
    }


# ---- Missed entries of the live desks (skip_log.py; display only) ------------------------------------------------------
_skip_save_task: asyncio.Task | None = None


def _skip_desk_bot(desk: str, eng) -> int:
    return 1 if desk == "research" else int(desk)


def _save_live_why() -> None:
    """Every live desk's candle notes since the last save go to candle_why.db (the chart of a past live day reads them)."""
    for desk, eng in _open_pnl_desks():
        rows, eng.why_live = list(getattr(eng, "why_live", []) or []), []
        if rows:
            candle_why.save_live(candle_why.live_key(_skip_desk_bot(desk, eng), desk == "research"), rows)


def _save_live_skips() -> None:
    try:
        _save_live_why()
    except Exception:  # noqa: BLE001 - bookkeeping only
        logging.getLogger("sma.candlewhy").exception("saving the live candle notes failed")
    for desk, eng in _open_pnl_desks():
        book = getattr(eng, "skips", None)
        if book is not None and book.rows:
            skip_log.save_live(_skip_desk_bot(desk, eng), book, eng._tapes)  # noqa: SLF001


async def _skip_save_loop() -> None:
    """Every few minutes the live desks' missed entries go to skip_log.db, so a restart keeps the day's list."""
    while True:
        await asyncio.sleep(180)
        try:
            await asyncio.to_thread(_save_live_skips)
        except Exception:  # noqa: BLE001 - bookkeeping only
            logging.getLogger("sma.skiplog").exception("saving the live missed entries failed")


# ---- Candle notes kept small (candle_why.tidy) ---------------------------------------------------------------------------
_why_tidy_task: asyncio.Task | None = None
WHY_TIDY_FIRST_SEC = 300
WHY_TIDY_EVERY_SEC = 3600


async def _why_tidy_loop() -> None:
    """Once an hour while NSE is closed: the notes of older backtests go and old plain notes are compressed, so
    candle_why.db cannot fill the disk again. Stops by itself when the market opens or the app stops."""
    over = threading.Event()
    log_ = logging.getLogger("sma.candlewhy")
    try:
        await asyncio.sleep(WHY_TIDY_FIRST_SEC)
        while True:
            if not market_is_open():
                done = await asyncio.to_thread(candle_why.tidy, lambda: not over.is_set() and not market_is_open())
                if done["dropped"] or done["packed"]:
                    log_.info("candle notes tidied: %s", done)
            await asyncio.sleep(WHY_TIDY_EVERY_SEC)
    finally:
        over.set()


def _start_why_tidy_loop() -> None:
    global _why_tidy_task
    if _why_tidy_task is None or _why_tidy_task.done():
        _why_tidy_task = asyncio.create_task(_why_tidy_loop())


def _start_skip_save_loop() -> None:
    global _skip_save_task
    if _skip_save_task is None or _skip_save_task.done():
        _skip_save_task = asyncio.create_task(_skip_save_loop())


@app.get("/api/skips")
async def live_skips(
    desk: Literal["1", "2", "3", "4", "5", "research"] = "1",
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    mode: Literal["LIVE", "PAPER", "RESEARCH"] | None = None,
):
    """A live desk's missed entries on one IST day (today when none): every signal the bot did not take, with the
    reasons, added up like a backtest run's (skip_log.analyze). `mode` = which book (default the desk's mode now).
    Read-only: nothing is changed or ordered."""
    eng = _desk_engine(desk)
    pick = day or dt.datetime.now(IST).date().isoformat()
    if mode is None:
        mode = "RESEARCH" if desk == "research" else ((eng.load_config().trading_mode or "PAPER").upper())
        if mode not in skip_log.BOOKS:
            mode = "PAPER"
    bot = _skip_desk_bot(desk, eng)

    def read() -> dict:
        from models import TradeLog
        from strategy_engine import _mode_filter, bot_rows

        book = getattr(eng, "skips", None)
        if book is not None and book.rows and book.day == pick:
            skip_log.save_live(bot, book, eng._tapes)  # noqa: SLF001
        rows = skip_log.for_day(skip_log.live_key(bot, mode), pick)
        start = dt.datetime.fromisoformat(pick)
        with session_factory()() as db:
            q = db.query(TradeLog).filter(_mode_filter(mode), TradeLog.entry_time >= start,
                                          TradeLog.entry_time < start + dt.timedelta(days=1))
            if desk != "research":
                q = q.filter(bot_rows(bot))
            trades = q.count()
        days = skip_log.live_days(skip_log.live_key(bot, mode))
        return {**skip_log.analyze(rows, trades), "desk": desk, "day": pick, "mode": mode, "saved_days": days}

    return await asyncio.to_thread(read)


@app.get("/api/arm-log")
async def arm_log_day(
    desk: Literal["1", "2", "3", "4", "5", "research"] = "1",
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """When each stock was armed on / taken off a desk's Trade list on one IST day (today when none). Read-only."""
    pick = dt.date.fromisoformat(day) if day else dt.datetime.now(IST).date()
    cid = arm_log.config_id_of(desk)
    rows = await asyncio.to_thread(arm_log.rows, cid, pick)
    spans = await asyncio.to_thread(arm_log.windows, cid, pick)

    def clock(sec: int) -> str:
        return dt.datetime.fromtimestamp(sec, IST).strftime("%H:%M:%S")

    stocks = [
        {"symbol": name, "spans": [{"from": clock(a), "to": clock(b)} for a, b in sorted(parts)]}
        for name, parts in sorted(spans.items())
    ]
    return {"desk": desk, "day": pick.isoformat(), "rows": rows, "stocks": stocks}


@app.get("/api/handoffs")
async def handoffs(
    run_id: int | None = Query(None, ge=1),
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    mode: Literal["PAPER", "LIVE", "paper", "live"] | None = None,
    bot: int | None = Query(None, ge=1, le=5),
    limit: int = Query(500, ge=1, le=2000),
):
    """Stocks handed between the bots (recovery / V-turn → Bot 2, breakout → Bot 3, fast move ↔ Bot 5), newest first:
    a backtest run's (`run_id`), else a market day's (today when none). Bookkeeping only (handoff_log.py)."""
    pick = None if run_id is not None else (day or dt.datetime.now(IST).date().isoformat())
    rows = await asyncio.to_thread(handoff_log.rows, run_id=run_id, day=pick, mode=mode, bot=bot, limit=limit)
    return {"run_id": run_id, "day": pick, "rows": rows}


@app.get("/api/open-pnl/replays")
async def open_pnl_replays(bot: int = Query(1, ge=1, le=6)):
    """A bot's replay runs that have an open P&L log (newest first). Read-only."""
    return {"bot": bot, "runs": await asyncio.to_thread(open_pnl_log.replay_runs, bot)}


def _open_lock_days(desk: str, source: str, run: int | None, days: int) -> list[dict]:
    """Past days of one desk's open trades, minute by minute, for the open-profit lock's search
    (open_lock_best.day_from_points): its market days (the newest `days`), or one backtest run's days. A DB read."""
    out = []
    if source == "replay":
        for d in open_pnl_log.replay_days(int(run)):
            got = open_lock_best.day_from_points(d["day"], open_pnl_log.replay_points(int(run), d["day"]))
            if got:
                out.append(got)
        return out
    for d in reversed(open_pnl_log.days(desk, limit=days)):
        got = open_lock_best.day_from_points(d["day"], open_pnl_log.points(d["day"], desk))
        if got:
            out.append(got)
    return out


@app.get("/api/open-lock/best")
async def open_lock_find_best(
    desk: str = Query("1", pattern=r"^([1-5]|research)$"),
    source: Literal["market", "replay"] = "market",
    run: int | None = Query(None, ge=1, description="Backtest run id (source=replay)"),
    days: int = Query(30, ge=5, le=120, description="Market days to read (source=market)"),
    judge: Literal["MOST", "SAFEST", "BALANCED"] = "BALANCED",
):
    """Find the best numbers for a bot's open-profit lock (open_lock_best.best): many sets of the start, keep % and a
    second step played minute by minute on the bot's open trades of past days (its market days or one backtest run),
    against the days as they were played. Read-only: nothing is saved or ordered."""
    if source == "replay" and run is None:
        raise HTTPException(400, "Pick a backtest run.")
    got = await asyncio.to_thread(_open_lock_days, desk, source, run, days)
    out = await asyncio.to_thread(open_lock_best.best, got, judge)
    return {"source": source, "run": run, "desk": desk, **out}


@app.get("/api/open-pnl/replay/{run_id}")
async def open_pnl_replay(run_id: int, day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    """One replay run's open P&L through one of its days, one point per replayed minute. Read-only."""
    days = await asyncio.to_thread(open_pnl_log.replay_days, run_id)
    pick = day or (days[-1]["day"] if days else None)
    series = await asyncio.to_thread(open_pnl_log.replay_points, run_id, pick) if pick else []
    closed = await asyncio.to_thread(_closed_by_stock, pick, run_id=run_id) if pick else []
    return {
        "run_id": run_id,
        "day": pick,
        "days": days,
        "points": series,
        "by_stock": open_pnl_log.by_stock(series, closed),
        "summary": open_pnl_log.summary(series),
        "keep_days": open_pnl_log.keep_days(),
    }


# ---- P&L dashboard: when in the day is the P&L best? (pnl_dashboard.py, the desk's home page). Read-only.


def _dash_stocks(series: list[dict], closed) -> dict[str, list[float]]:
    return {
        name: pnl_dashboard.day_curve((r["t"], r["total"]) for r in rows)
        for name, rows in open_pnl_log.by_stock(series, closed).items()
    }


def _dash_replay_days(run_ids: list[int], basis: str, weekdays: set[int] | None, qty: int = 0) -> list[dict]:
    out = []
    for run_id in run_ids:
        for row in open_pnl_log.replay_days(run_id):
            day = row["day"]
            if weekdays is not None and dt.date.fromisoformat(day).weekday() not in weekdays:
                continue
            pts = pnl_dashboard.scale_points(open_pnl_log.replay_points(run_id, day), qty)
            sp = pnl_dashboard.span((p["t"], 0) for p in pts)
            if sp is None:
                continue
            stocks = _dash_stocks(pts, _closed_by_stock(day, run_id=run_id, per_qty=qty))
            curve = (pnl_dashboard.add_curves(list(stocks.values())) if qty
                     else pnl_dashboard.day_curve((p["t"], p[f"total_{basis}"]) for p in pts))
            label = f"R{run_id} · {day}" if len(run_ids) > 1 else day
            out.append(pnl_dashboard.build_day(f"{run_id}:{day}", label, curve, sp[0], sp[1], stocks))
    out.sort(key=lambda d: d["key"].split(":", 1)[1])
    return out[-pnl_dashboard.MAX_DAYS:]


def _dash_market_days(desks: list[str], start: str | None, end: str | None, basis: str, weekdays: set[int] | None,
                      qty: int = 0) -> list[dict]:
    picked = sorted(
        d["day"] for d in open_pnl_log.days(None, limit=400)
        if (not start or d["day"] >= start) and (not end or d["day"] <= end)
        and (weekdays is None or dt.date.fromisoformat(d["day"]).weekday() in weekdays)
    )[-pnl_dashboard.MAX_DAYS:]
    out = []
    for day in picked:
        curves, spans, stocks = [], [], {}
        for desk in desks:
            pts = pnl_dashboard.scale_points(open_pnl_log.points(day, desk), qty)
            sp = pnl_dashboard.span((p["t"], 0) for p in pts)
            if sp is None:
                continue
            spans.append(sp)
            modes = {str(p.get("mode") or "PAPER").upper() for p in pts} or {"PAPER"}
            desk_stocks = _dash_stocks(pts, _closed_by_stock(day, desk, modes, per_qty=qty))
            curves.append(pnl_dashboard.add_curves(list(desk_stocks.values())) if qty
                          else pnl_dashboard.day_curve((p["t"], p[f"total_{basis}"]) for p in pts))
            for name, c in desk_stocks.items():
                stocks[name] = pnl_dashboard.add_curves([stocks[name], c]) if name in stocks else c
        if not curves:
            continue
        first, last = min(s[0] for s in spans), max(s[1] for s in spans)
        out.append(pnl_dashboard.build_day(day, day, pnl_dashboard.add_curves(curves), first, last, stocks))
    return out


@app.get("/api/pnl-dashboard/options")
async def pnl_dashboard_options():
    """What the P&L dashboard can read: the backtest runs with a P&L log, and the market days per desk."""
    runs = await asyncio.to_thread(open_pnl_log.all_replay_runs)
    ids = [r["run_id"] for r in runs]

    def names() -> dict[int, dict]:
        from models import ReplayRun

        with session_factory()() as db:
            rows = db.query(ReplayRun).filter(ReplayRun.id.in_(ids)).all() if ids else []
            return {
                r.id: {"status": r.status, "start": r.start_date, "end": r.end_date,
                       "created_at": r.created_at.isoformat() if r.created_at else None}
                for r in rows
            }

    info = await asyncio.to_thread(names)
    stars = await asyncio.to_thread(replay_favorite_ids)
    market = await asyncio.to_thread(open_pnl_log.days, None, 400)
    return {
        "runs": [{**r, **info.get(r["run_id"], {}), "favorite": r["run_id"] in stars} for r in runs],
        "market_days": [d["day"] for d in market],
        "desks": list(OPEN_PNL_DESKS),
        "steps": list(pnl_dashboard.STEPS),
        "keep_days": open_pnl_log.keep_days(),
    }


@app.get("/api/pnl-dashboard")
async def pnl_dashboard_view(
    source: Literal["replay", "market"] = "replay",
    runs: str = Query("", description="Comma list of backtest run ids (source=replay)"),
    desks: str = Query("1", description="Comma list of desks 1-5, research (source=market)"),
    start: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    stocks: str = Query("", description="Comma list: only these stocks' P&L (before charges)"),
    basis: Literal["gross", "net"] = "gross",
    step: int = Query(5, ge=1, le=30),
    weekdays: str = Query("", description="Comma list 0-4 (Mon-Fri); empty = every day"),
    qty: int = Query(0, ge=0, le=1_000_000, description="Restate every trade as this many shares (0 = as traded)"),
):
    """Each day's P&L curve, high, low and close, the P&L by time of day across the days, the best time to close
    everything and the same per stock. Read-only."""
    days_of_week = {int(x) for x in weekdays.split(",") if x.strip().isdigit() and int(x) < 7} or None
    if source == "replay":
        ids = [int(x) for x in runs.split(",") if x.strip().isdigit()]
        if not ids:
            latest = await asyncio.to_thread(open_pnl_log.all_replay_runs, 1)
            ids = [latest[0]["run_id"]] if latest else []
        built = await asyncio.to_thread(_dash_replay_days, ids, basis, days_of_week, qty)
        picked = {"runs": ids}
    else:
        want = [d.strip() for d in desks.split(",") if d.strip() in OPEN_PNL_DESKS] or ["1"]
        built = await asyncio.to_thread(_dash_market_days, want, start, end, basis, days_of_week, qty)
        picked = {"desks": want, "start": start, "end": end}
    names = [s.strip().upper() for s in stocks.split(",") if s.strip()]
    out = await asyncio.to_thread(pnl_dashboard.analyze, built, step, names or None)
    all_stocks = sorted({s for d in built for s in d["stocks"]})
    return {"source": source, **picked, "basis": "gross" if names or qty else basis, "stocks_picked": names, "qty": qty,
            "all_stocks": all_stocks, **out}


# ---- scan history: every finished pass, kept (scan_history.py), and how it turned out (scan_accuracy.py)


@app.get("/api/scan-history")
async def scan_history_list(
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    kind: Literal["cross", "chop"] | None = None,
):
    """The days with saved scans, and one day's runs (the latest day when none is given). Read-only."""
    days = await asyncio.to_thread(scan_history.days)
    pick = day or (days[0]["day"] if days else None)
    runs = await asyncio.to_thread(scan_history.runs, pick, kind) if pick else []
    return {"days": days, "day": pick, "runs": runs, "keep_days": scan_history.keep_days(), "checking": scan_checker.snapshot()}


@app.get("/api/scan-history/across")
async def scan_history_across(
    days: str = Query(..., description="Comma-separated YYYY-MM-DD days, at most 10"),
    minutes: int | None = Query(None, ge=1, le=60),
    candles: Literal["NORMAL", "COLOUR", "HA"] | None = None,
):
    """Every saved Trend quality scan of one or more days with the rows the History tab's "Across days" filter
    reads (scan_history.chop_rows). Read-only."""
    picked = [d.strip() for d in days.split(",") if d.strip()]
    if not picked or any(not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) for d in picked):
        raise HTTPException(400, "days must be YYYY-MM-DD, comma-separated.")
    if len(set(picked)) > scan_history.MAX_ACROSS_DAYS:
        raise HTTPException(400, f"At most {scan_history.MAX_ACROSS_DAYS} days at a time.")
    runs = await asyncio.to_thread(scan_history.chop_rows, picked, minutes, candles)
    return {"days": sorted(set(picked)), "runs": runs}


@app.get("/api/scan-history/across-active")
async def scan_history_across_active(days: str = Query(..., description="Comma-separated YYYY-MM-DD days, at most 10")):
    """Every saved Most active scan of one or more days, each row a list in `cols` order (scan_history.active_rows):
    the Most active History's "Across days" view. Read-only."""
    picked = [d.strip() for d in days.split(",") if d.strip()]
    if not picked or any(not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) for d in picked):
        raise HTTPException(400, "days must be YYYY-MM-DD, comma-separated.")
    if len(set(picked)) > scan_history.MAX_ACROSS_DAYS:
        raise HTTPException(400, f"At most {scan_history.MAX_ACROSS_DAYS} days at a time.")
    runs = await asyncio.to_thread(scan_history.active_rows, picked)
    return {"days": sorted(set(picked)), "cols": list(scan_history.ACTIVE_KEEP), "runs": runs}


@app.get("/api/scan-history/{run_id}")
async def scan_history_run(run_id: int):
    """One saved scan with every row as the page got it, and its accuracy check when one was made."""
    run = await asyncio.to_thread(scan_history.get, run_id)
    if run is None:
        raise HTTPException(404, "No such saved scan.")
    run["can_check"] = scan_accuracy.day_closed(run["as_of"])
    run["checking"] = scan_checker.snapshot()
    return run


def _check_job():
    if not scan_worker.enabled():
        return None

    async def job(symbol, start, end, *args):
        return await scan_worker.run(_scan_broker(), scan_worker.check_job, symbol, start, end, *args)

    return job


@app.post("/api/scan-history/pull")
async def scan_history_pull(days: int = Query(14, ge=1, le=scan_sync.MAX_DAYS)):
    """Desk only: copy the backtest server's saved scans of the last `days` days that this desk lacks
    (scan_sync.py: BACKTEST_URL + BACKTEST_LINK_TOKEN). Read-only on both sides."""
    if not server_role.is_desk():
        raise HTTPException(409, "Only the main desk pulls scans from the backtest server.")
    if not server_role.backtest_url():
        raise HTTPException(409, "BACKTEST_URL is not set on this desk, so it cannot reach the backtest server.")
    if not server_role.backtest_link_token():
        raise HTTPException(409, "BACKTEST_LINK_TOKEN is not set on this desk.")
    try:
        return await asyncio.to_thread(scan_sync.pull, scan_sync.http_fetch, days)
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/scan-history/{run_id}/check")
async def scan_history_check(run_id: int):
    """Download that day's candles again and measure what each stock did after the scan. Read-only."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours the check runs only on the scanner server, so it never shares the bots' Groww limit.")
    run = await asyncio.to_thread(scan_history.get, run_id)
    if run is None:
        raise HTTPException(404, "No such saved scan.")
    try:
        return scan_checker.start(
            run,
            lambda symbol, start, end: fetch_frame(_scan_broker(), symbol, start, end),
            save=_save_check(run),
            job=_check_job(),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/scan-history/{run_id}/scores")
async def scan_history_scores(run_id: int):
    """Hold and reversal chances of one saved Trend quality scan and what happened after it (past_scores.py), or how
    far working them out is. Read-only."""
    return past_scores.scores().view(run_id)


@app.post("/api/scan-history/{run_id}/scores")
async def scan_history_scores_start(run_id: int):
    """Work those out in the background from past candles. In market hours the desk reads only the candles it already
    has, so it never shares the bots' Groww limit. No order, nothing armed."""
    run = await asyncio.to_thread(scan_history.get, run_id)
    if run is None:
        raise HTTPException(404, "No such saved scan.")
    if not scan_accuracy.day_closed(run["as_of"]):
        raise HTTPException(409, "What happened next is known after 15:30 on the scan's day.")

    async def fetch(name, start, end):
        return await fetch_frame(_history_broker(), name, start, end)

    download = not (server_role.is_desk() and market_is_open() and not desk_market_hours_free())
    try:
        return past_scores.scores().start(run, fetch, wait=groww_pressure.wait_for_bots, download=download)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/stall")
async def stall_status():
    """Has the event loop stalled since boot, and for how long (see stall_tracer.py). Read-only."""
    return {**stall_tracer.snapshot(), "groww": groww_pressure.snapshot()}


@app.get("/api/ticks")
async def ticks(symbol: str, start: int, end: int):
    """Recorded second-by-second prices of one stock, start <= ts < end (epoch seconds).

    Live market hours only: Groww's history has no seconds, so replays and days
    before recording started return an empty list.
    """
    name = _stock_name(symbol)
    if end <= start:
        raise HTTPException(400, "end must be after start")
    rows = await asyncio.to_thread(tick_store.between, name, int(start), int(end))
    return {"symbol": name, "start": int(start), "end": int(end), "ticks": rows}


class TickFeedIn(BaseModel):
    on: bool


def _tick_feed() -> dict:
    return {"on": tick_store.enabled()}


@app.get("/api/ticks/feed")
async def tick_feed():
    """The second-by-second switch: one batched Groww price call a second, and its record."""
    return _tick_feed()


@app.put("/api/ticks/feed")
async def set_tick_feed(body: TickFeedIn):
    """Turn the per-second Groww price fetch on or off for both desks.

    Off: each stock is quoted on the normal few-second interval, nothing is
    recorded, and "Check the fade every second" judges at that pace instead.
    """
    with session_factory()() as db:
        row = db.get(BotConfig, 1)
        if row is None:
            raise HTTPException(404, "settings not found")
        row.second_ticks = bool(body.on)
        db.commit()
    tick_store.set_enabled(body.on)
    return _tick_feed()


@app.get("/api/trades")
async def trades():
    ltps = {**mcx_engine._ltps, **research_engine._ltps}
    for eng in bot_engines.values():
        ltps.update(eng._ltps)
    ltps.update(engine._ltps)
    # engine.trades() reads 200 trades off SQLite. Run it off the event loop
    # so the bots' tick keeps up on a cold cache.
    rows = await asyncio.to_thread(engine.trades)
    return attach_market_prices(rows, ltps)


@app.get("/api/trades/book")
async def trades_book(mode: str = "PAPER", limit: int = BOOK_LIMIT, bot: int | None = None, run: int | None = None):
    """One book's newest trades, up to 20,000, for the blotter. `bot` keeps one SMA bot's PAPER/LIVE trades;
    `run` keeps one backtest run's trades (the Replay blotter's Run # filter), however old the run."""
    book = (mode or "PAPER").upper()
    if book not in BOOKS:
        raise HTTPException(status_code=422, detail=f"mode must be one of {', '.join(BOOKS)}")
    if bot is not None and bot not in (1, *EXTRA_BOTS):
        raise HTTPException(status_code=422, detail=f"bot must be 1 to {EXTRA_BOTS[-1]}")
    # Open research trades are priced and ranged by the research desk.
    src = research_engine if book == "RESEARCH" else mcx_engine if book == "MCX" else bot_engines.get(bot or 1, engine)
    ltps = dict(src._ltps)
    only = bot if book in ("PAPER", "LIVE") else None

    def build() -> tuple[bytes, dict[str, str]]:
        data = src.book(book, limit, only, run)
        rows, strategies = pack_strategies(attach_market_prices(src.with_open_extremes(data["rows"]), ltps))
        payload = json.dumps({"mode": book, "total": data["total"], "rows": rows, "strategies": strategies}).encode()
        # Compress in this same thread when it is worth it, so the gzip middleware
        # does not do it on the event loop; the middleware skips a response that
        # already carries Content-Encoding.
        if len(payload) >= 16384:
            payload = gzip.compress(payload, compresslevel=5)
            return payload, {"Content-Encoding": "gzip"}
        return payload, {}

    # Thousands of rows take a moment; build them off the event loop so the
    # bot keeps ticking, and skip FastAPI's per-value encoder (plain values only).
    body, headers = await asyncio.to_thread(build)
    return Response(body, media_type="application/json", headers=headers)


@app.get("/api/trades/curves")
async def trade_curves(ids: str = ""):
    """Each trade's P&L through its life, for the blotter's small line graphs (trade_curve.py; read-only, no order).

    `ids` = trade ids, comma separated (at most trade_curve.MAX_IDS). Each answer: {"pts": [["HH:MM", gross], ...],
    "src": "log" | "candles" | "ends" | "none", "open"}; before charges."""
    import trade_curve
    from models import TradeLog
    from strategy_engine import _ist_now

    wanted: list[int] = []
    for part in (ids or "").split(","):
        part = part.strip()
        if part.isdigit():
            wanted.append(int(part))
    wanted = list(dict.fromkeys(wanted))[: trade_curve.MAX_IDS]
    if not wanted:
        return {"curves": {}}

    def load() -> list:
        with session_factory()() as db:
            rows = db.query(TradeLog).filter(TradeLog.id.in_(wanted)).all()
            db.expunge_all()
        return rows

    rows = await asyncio.to_thread(load)
    # Today's trades with no P&L log minutes fall back to the bots' own 1-minute tapes: picked up here, on the loop
    # the bots run on, and handed to the worker thread as a plain dict.
    today = _ist_now().date()
    tapes: dict[tuple[str, str], object] = {}
    for t in rows:
        when = getattr(t, "entry_time", None)
        if when is None or when.date() != today or str(t.mode or "").upper() == "REPLAY":
            continue
        book = str(t.mode or "").upper()
        for eng in [research_engine] if book == "RESEARCH" else [mcx_engine] if book == "MCX" else [bot_engines.get(int(t.bot or 1), engine)]:
            tape = getattr(eng, "_tapes", {}).get(t.symbol)
            if tape is not None and len(tape):
                tapes[(t.symbol, str(t.mode or ""))] = tape

    out = await asyncio.to_thread(trade_curve.curves, rows, lambda sym, mode: tapes.get((sym, mode)))
    return {"curves": {str(k): v for k, v in out.items()}}


@app.get("/api/trades/counts")
async def trades_counts(bot: int | None = None):
    return engine.book_counts(bot)


@app.get("/api/trades.csv")
async def trades_csv(mode: str = ""):
    book = (mode or "").upper()
    data = engine.book(book if book in BOOKS else None)
    rows = attach_market_prices(data["rows"], {**mcx_engine._ltps, **research_engine._ltps, **engine._ltps})
    buffer = io.StringIO()
    fields = [
        "trade_ref",
        "id",
        "date",
        "symbol",
        "direction",
        "qty",
        "entry_time",
        "entry_price",
        "market_price",
        "mark_pnl",
        "ma_cross_price",
        "fill_lag_points",
        "atr_at_entry",
        "sl_trigger_price",
        "entry_reason",
        "trend_at_entry",
        "stop_log",
        "exit_time",
        "exit_price",
        "exit_reason",
        "max_high",
        "max_low",
        "points",
        "gross_pnl",
        "brokerage_and_taxes",
        "net_pnl",
        "mode",
    ]
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({**row, "trend_at_entry": handoff_log.trend_text(row.get("entry_regime"), row.get("direction"))})
    buffer.seek(0)
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=trade_log.csv"},
    )


@app.websocket("/ws/stream")
async def stream(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            await websocket.send_json(engine.snapshot())
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        return
    except Exception:
        return


# ---- bots 2-4 (bots.py): the same routes as the main desk, under /api/bots/{bot} ----------------


def _bot(bot: int) -> BotEngine:
    eng = bot_engines.get(int(bot))
    if eng is None:
        raise HTTPException(404, f"There is no bot {bot}. Bots 2 to {EXTRA_BOTS[-1]} are here; bot 1 is the main desk.")
    # Its settings row exists before any route reads or writes it.
    ensure_bot_config(eng.bot_id)
    return eng


def _bot_summary(eng: StrategyEngine) -> dict:
    cfg = eng.load_config()
    mode = (cfg.trading_mode or "PAPER").upper()
    kpis = eng._kpis(mode)
    return {
        "bot": eng.bot_id,
        "name": getattr(cfg, "bot_name", None) or f"Bot {eng.bot_id}",
        "mode": mode,
        "status": eng.status,
        "armed": trade_names(cfg),
        "held": sorted(eng.positions),
        "trades_today": eng.trades_today,
        "net_today": float(kpis["net"]),
        "gross_today": float(kpis["actual_gross"]),
    }


# ---- Backtest server link (backtest_server.py) ---------------------------------------------

#: Settings rows copied to the backtest server: bot 1, research, bots 2-4.
BACKTEST_CONFIG_IDS = (1, 2, 3, 4, 5, 6)


def _jsonable(value):
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return value


def export_bot_settings() -> dict:
    """Desk side: every bot's settings row as plain JSON (no secrets live in BotConfig)."""
    rows: dict[str, dict] = {}
    with session_factory()() as db:
        for config_id in BACKTEST_CONFIG_IDS:
            row = db.get(BotConfig, config_id)
            if row is not None:
                rows[str(config_id)] = {c.name: _jsonable(getattr(row, c.name)) for c in BotConfig.__table__.columns}
    from dataclasses import asdict

    # The fast-mover hand-off settings too, so the backtest server's replays play it the same.
    return {"rows": rows, "fast_bot": asdict(fast_bot.load())}


def _column_value(column, value):
    if value is None:
        return None
    try:
        kind = column.type.python_type
    except NotImplementedError:
        return value
    if kind is dt.datetime and isinstance(value, str):
        return dt.datetime.fromisoformat(value)
    if kind is dt.date and isinstance(value, str):
        return dt.date.fromisoformat(value)
    return value


def import_bot_settings(rows: dict, keep: dict[int, list[str]] | None = None) -> list[str]:
    """Backtest server side: write the desk's settings rows here, PAPER forced. Returns the ids copied.

    `keep` (config id -> stocks the scanner armed here, the start-up copy only): each one still armed
    here stays on the Trade list on top of the desk's, with its own source and per-stock settings; the
    ones kept are saved back as the new scanner list (backtest_server.set_scanner_armed)."""
    if not server_role.is_backtest():
        raise RuntimeError("Settings are copied only on the backtest server.")
    columns = {c.name: c for c in BotConfig.__table__.columns}
    done: list[str] = []
    kept: dict[int, list[str]] = {}
    with session_factory()() as db:
        for key, data in rows.items():
            try:
                config_id = int(key)
            except (TypeError, ValueError):
                continue
            if config_id not in BACKTEST_CONFIG_IDS or not isinstance(data, dict):
                continue
            row = db.get(BotConfig, config_id)
            if row is None:
                row = BotConfig(id=config_id)
                db.add(row)
            ours = _scanner_arms(row, (keep or {}).get(config_id, []))
            for name, value in data.items():
                if name == "id" or name not in columns:
                    continue
                setattr(row, name, _column_value(columns[name], value))
            row.trading_mode = "PAPER"
            if ours:
                _keep_scanner_arms(row, ours)
                kept[config_id] = list(ours)
            done.append(str(config_id))
        db.commit()
    if keep is not None:
        backtest_server.set_scanner_armed(kept)
    return done


def _json_dict(raw) -> dict:
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _scanner_arms(row: BotConfig, names: list[str]) -> dict[str, tuple[str | None, dict | None]]:
    """The scanner-armed stocks still on this row's Trade list: symbol -> (source, per-stock settings)."""
    if not names or row.id is None:
        return {}
    armed = trade_names(row)
    sources = trade_sources(row)
    stocks = _json_dict(row.stock_settings)
    return {s: (sources.get(s), stocks.get(s)) for s in names if s in armed}


def _keep_scanner_arms(row: BotConfig, ours: dict[str, tuple[str | None, dict | None]]) -> None:
    names = trade_names(row)
    for sym in ours:
        if sym not in names:
            names.append(sym)
    cap = MAX_RESEARCH_SYMBOLS if row.id == research_engine.config_id else MAX_TRADE_SYMBOLS
    row.trade_symbols = ",".join(names[:cap])
    sources = _json_dict(row.trade_sources)
    stocks = _json_dict(row.stock_settings)
    for sym, (source, settings) in ours.items():
        if source:
            sources[sym] = source
        if isinstance(settings, dict):
            stocks[sym] = settings
    row.trade_sources = json.dumps(sources)
    row.stock_settings = json.dumps(stocks)


def link_config_id(target: int | str) -> int:
    """The settings row a link target (bot 1-4 or "research") is saved in."""
    if target == "research":
        return research_engine.config_id
    return _bot_engine_for(int(target)).config_id


def armed_lists() -> dict:
    """Each bot's Trade list and the research desk's, for the scanner server's link (read-only)."""

    def one(eng: StrategyEngine) -> dict:
        cfg = eng.load_config()
        return {
            "bot": eng.bot_id,
            "name": getattr(cfg, "bot_name", None) or f"Bot {eng.bot_id}",
            "mode": (cfg.trading_mode or "PAPER").upper(),
            "armed": trade_names(cfg),
        }

    return {
        "bots": [one(engine), *(one(eng) for eng in bot_engines.values())],
        "research": trade_names(research_engine.load_config()),
    }


def news_prices(symbols: list[str]) -> dict[str, float]:
    """The SMA bots' own last prices for these stocks, for the desk's news page and alerts (read-only)."""
    wanted = {(s or "").upper() for s in symbols}
    out: dict[str, float] = {}
    for eng in [engine, *bot_engines.values(), research_engine]:
        for sym, ltp in list(getattr(eng, "_ltps", {}).items()):
            if sym in wanted and sym not in out and ltp:
                out[sym] = float(ltp)
    return out


NEWS_CANDLE_DAYS = 6  # calendar days back, so the previous session's close is in the download


def _day_rows(frame, day: dt.date) -> tuple[list[list[float]], float | None]:
    """[[ts, open, high, low, close], ...] of `day`'s session and the close of the session before it."""
    if frame is None or getattr(frame, "empty", True):
        return [], None
    start = int(dt.datetime.combine(day, dt.time(0, 0), tzinfo=IST).timestamp())
    stop = start + 86400
    ts = frame["ts"].astype("int64")
    today = frame[(ts >= start) & (ts < stop)]
    before = frame[ts < start]
    prev = float(before["close"].iloc[-1]) if not before.empty else None
    rows = [[int(r.ts), float(r.open), float(r.high), float(r.low), float(r.close)] for r in today.itertuples()]
    return rows, prev


@app.get("/api/tsl-calc")
async def tsl_calc(
    symbol: str,
    sizes: str = "1,3,5,15",
    atr_period: int = 14,
    stop_mult: float = tsl_calc_mod.DEFAULT_STOP,
    trail_mult: float = tsl_calc_mod.DEFAULT_TRAIL,
    target_mult: float = tsl_calc_mod.DEFAULT_TARGET,
):
    """Trailing stop / trail / target sized from the stock's own candles, per candle size (tsl_calc.py).

    Today's armed stocks are read from the bots' 1-minute tapes (no Groww call); any other stock is downloaded
    once on the scans' session. Read-only: nothing is saved and no order is placed."""
    name = _chart_symbol(symbol)
    if name is None:
        raise HTTPException(400, "Give a stock symbol.")
    picked = []
    for part in str(sizes).split(","):
        try:
            n = int(part)
        except ValueError:
            continue
        if n in tsl_calc_mod.SIZES and n not in picked:
            picked.append(n)
    if not picked:
        picked = [1, 3, 5, 15]
    if not 2 <= int(atr_period) <= 100:
        raise HTTPException(400, "atr_period must be 2 to 100.")
    for value in (stop_mult, trail_mult, target_mult):
        if not 0 <= float(value) <= 20:
            raise HTTPException(400, "Multiples must be 0 to 20.")
    tape = _tape_for(name)
    source = "bot tape"
    if tape is None:
        now = dt.datetime.now(IST)
        start = dt.datetime.combine(now.date() - dt.timedelta(days=7), dt.time(9, 15), tzinfo=IST)
        try:
            await groww_pressure.wait_for_bots()
            tape = await fetch_frame(_scan_broker(), name, start, now)
        except HistoryError as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Could not download {name}'s candles: {exc}") from exc
        source = "groww"
    out = await asyncio.to_thread(
        tsl_calc_mod.suggest, name, tape, picked, int(atr_period), float(stop_mult), float(trail_mult), float(target_mult)
    )
    out["source"] = source
    return out


@app.get("/api/tsl-calc/basket")
async def tsl_calc_basket(
    desk: str = "1",
    minutes: int = 0,
    atr_period: int = 14,
    stop_mult: float = tsl_calc_mod.DEFAULT_STOP,
    trail_mult: float = tsl_calc_mod.DEFAULT_TRAIL,
    target_mult: float = tsl_calc_mod.DEFAULT_TARGET,
):
    """One trailing stop / trail / target for every stock a bot has armed or holds (tsl_calc.basket): each stock's
    ATR on the bot's candle (`minutes` 0 = the bot's own), the multiples in ₹ and %, and a common % for all.

    The bot's own 1-minute tapes are read first (no Groww call); a stock without one is downloaded once on the
    scans' session. Read-only: nothing is saved and no order is placed."""
    if desk not in ("1", "2", "3", "4", "5", "research"):
        raise HTTPException(400, "desk must be 1-5 or research")
    if not 2 <= int(atr_period) <= 100:
        raise HTTPException(400, "atr_period must be 2 to 100.")
    for value in (stop_mult, trail_mult, target_mult):
        if not 0 <= float(value) <= 20:
            raise HTTPException(400, "Multiples must be 0 to 20.")
    if float(stop_mult) <= 0 or float(trail_mult) <= 0:
        raise HTTPException(400, "The stop and trail multiples must be above 0.")
    eng = _desk_engine(desk)
    cfg = eng.load_config()
    from candles import candle_minutes as _bot_candle
    size = int(minutes) or int(_bot_candle(cfg))
    if size not in tsl_calc_mod.SIZES:
        raise HTTPException(400, f"minutes must be one of {', '.join(map(str, tsl_calc_mod.SIZES))} (0 = the bot's own)")
    names = list(dict.fromkeys([*trade_names(cfg), *eng.positions.keys()]))[: MAX_TRADE_SYMBOLS + 10]
    tapes: dict = {}
    downloaded: list[str] = []
    failed: dict[str, str] = {}
    now = dt.datetime.now(IST)
    start = dt.datetime.combine(now.date() - dt.timedelta(days=7), dt.time(9, 15), tzinfo=IST)
    for name in names:
        tape = getattr(eng, "_tapes", {}).get(name)
        if tape is None or getattr(tape, "empty", True):
            tape = _tape_for(name)
        if tape is None:
            try:
                await groww_pressure.wait_for_bots()
                tape = await fetch_frame(_scan_broker(), name, start, now)
                downloaded.append(name)
            except Exception as exc:  # noqa: BLE001 - one stock's download must not stop the others
                failed[name] = str(exc)[:160]
                tape = None
        tapes[name] = tape
    out = await asyncio.to_thread(
        tsl_calc_mod.basket, tapes, size, int(atr_period), float(stop_mult), float(trail_mult), float(target_mult), cfg,
        eng._exit_minutes("", cfg),
    )
    out.update({
        "desk": desk,
        "bot_name": getattr(cfg, "bot_name", None) or (f"Bot {desk}" if desk != "research" else "Research"),
        "mode": (cfg.trading_mode or "PAPER").upper(),
        "bot_candle": int(_bot_candle(cfg)),
        "downloaded": downloaded,
        "failed": failed,
    })
    return out


class RegimeStudyStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=regime_study.MAX_STOCKS)
    days: int = Field(default=10, ge=regime_study.MIN_DAYS, le=regime_study.MAX_DAYS)
    minutes: int = 5
    window: int = 60
    sma_fast: int | None = Field(default=None, ge=2, le=200)
    sma_slow: int | None = Field(default=None, ge=3, le=400)


@app.get("/api/regime-study")
async def regime_study_get():
    """The Sideways test (regime_study.py): progress and the last report. Read-only."""
    return regime_study.study().view()


@app.post("/api/regime-study/start")
async def regime_study_start(body: RegimeStudyStart):
    """Start the Sideways test: past days of each stock's Groww 1-minute candles, read-only, no order.

    On the main desk in market hours it is refused unless the desk runs backtests at any hour (the bots' Groww limit);
    the backtest server runs it any time on its own login."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run the Sideways test on the backtest server, so it never shares the bots' Groww limit.")
    if body.minutes not in regime_study.SIZES:
        raise HTTPException(400, f"Candle size must be one of {', '.join(map(str, regime_study.SIZES))} minutes.")
    if body.window not in regime_study.WINDOWS:
        raise HTTPException(400, f"Window must be one of {', '.join(map(str, regime_study.WINDOWS))} minutes.")
    cfg = engine.load_config()
    fast = int(body.sma_fast or cfg.sma_fast)
    slow = int(body.sma_slow or cfg.sma_slow)
    if fast >= slow:
        raise HTTPException(400, "Fast SMA period must be shorter than the slow period.")

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    try:
        return regime_study.study().start(
            body.symbols, fetch, body.days, body.minutes, body.window, fast, slow, wait=groww_pressure.wait_for_bots
        )
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/regime-study/stop")
async def regime_study_stop():
    """Stop after the stock being read; the report covers the stocks read so far."""
    return regime_study.study().stop()


# ---------------------------------------------------------------------------
# Strategy lab (strategy_lab.py): which entry checks and exits make the strategy money, in seconds
# ---------------------------------------------------------------------------


class LabAutoArm(BaseModel):
    """The Trend quality auto-arm rule for the Strategy lab's picks; a value left None takes the live auto-arm's own
    (the Scalp alerts' settings), as `_auto_arm_rule` reads them."""

    first: str = "09:30"
    last: str = "14:30"
    every_min: Literal[1, 2, 3, 5, 10, 15, 30] = 5
    minutes: Literal[1, 3, 5, 10, 15] = 5
    candles: Literal["NORMAL", "HA"] = "NORMAL"
    skip_candles: int = Field(default=0, ge=0, le=chop_scan.MAX_SKIP_CANDLES)
    min_checks: int | None = Field(default=None, ge=1, le=7)
    side: Literal["BOTH", "UP", "DOWN"] | None = None
    stack: bool | None = None
    widen: int | None = Field(default=None, ge=0, le=scalp_alerts.STACK_WIDEN_MAX)
    third: int | None = Field(default=None, ge=3, le=200)
    max_day: int | None = Field(default=None, ge=1, le=auto_arm.MAX_DAY)
    order: Literal["STRONG", "AZ"] | None = None
    price_min: float | None = Field(default=None, ge=0, le=1_000_000)
    price_max: float | None = Field(default=None, ge=0, le=1_000_000)


class StrategyLabStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=strategy_lab.MAX_STOCKS)
    date: str
    end_date: str | None = None
    bot: int = Field(default=1, ge=1, le=4)
    label: str = ""
    # The candle to read every stock on (0 / None = the bot's own).
    minutes: Literal[0, 1, 2, 3, 5, 10, 15] | None = None
    # The Numbers panel: rule numbers for this read only (every stock, the bot's Settings untouched).
    numbers: dict[str, Any] | None = None
    #: Pick the stocks the way the Trend quality auto-arm would have (`symbols` = the stocks the rule reads): each day
    #: only the stocks it armed count, and only their trades after the arm minute, as live. None = every stock, all day.
    auto_arm: LabAutoArm | None = None
    #: NSE stocks (default) or US stocks: Alpaca's 1-minute bars on New York's clock, dollars, US charges. Read-only.
    market: Literal["NSE", "US"] = "NSE"
    #: A US read's money per trade: whole shares of this many dollars.
    dollars: float = Field(default=strategy_lab.US_DOLLARS, ge=10, le=10_000_000)
    #: A US read's lists (us_tape.universe: sp100, funds, desk), added to `symbols`.
    us_lists: list[str] = Field(default_factory=list, max_length=5)


def _lab_numbers(raw: dict | None) -> dict:
    """The Numbers panel's values, checked like Save (ConfigUpdate bounds); only strategy_lab.NUMBER_FIELDS."""
    raw = {k: v for k, v in (raw or {}).items() if v is not None and v != ""}
    bad = sorted(k for k in raw if k not in strategy_lab.NUMBER_NAMES)
    if bad:
        raise HTTPException(400, f"Not a lab number: {', '.join(bad)}")
    if not raw:
        return {}
    try:
        checked = ConfigUpdate(**raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise HTTPException(400, f"{'.'.join(str(x) for x in first.get('loc', []))}: {first.get('msg')}") from exc
    return {k: getattr(checked, k) for k in raw}


class StrategyLabChoice(BaseModel):
    entries: list[str] = Field(default_factory=list)
    exits: list[str] = Field(default_factory=list)
    stop: str = "ATR"
    targets: list[str] = Field(default_factory=list)
    entry_from: str = "09:20"
    entry_to: str = "15:30"
    qty: int = Field(default=0, ge=0, le=1_000_000)
    #: Only these stocks count (the Stocks tab's tick boxes); empty = every stock of the run.
    symbols: list[str] = Field(default_factory=list, max_length=strategy_lab.MAX_STOCKS)
    #: Intraday margin % of a trade's value, for the capital it needs (20 = Groww MIS 5x).
    margin_pct: float = Field(default=strategy_lab.DEFAULT_MARGIN_PCT, ge=1, le=100)
    #: What opens trades: CROSS (the SMA cross) or STACK (three SMAs stacked, both gaps widening, each gap at least
    #: `stack_gap` %, one of strategy_lab.STACK_GAPS).
    source: Literal["CROSS", "STACK"] = "CROSS"
    stack_gap: float = Field(default=0.05, ge=0, le=5)
    #: Both gaps widened this many candles in a row (one of strategy_lab.STACK_WIDENS); None = the bot's own count.
    stack_widen: int | None = Field(default=None, ge=1, le=10)
    #: Only a fresh line-up: the lines stacked at most this many candles before the entry (0 = not checked).
    stack_fresh: int = Field(default=0, ge=0, le=stack_entry_mod.FRESH_MAX)
    #: Loss limit per trade in ₹ (trade_loss.py): that trade closes once its open loss reaches it; 0 = off.
    trade_loss_rs: float = Field(default=0, ge=0, le=trade_loss_mod.MAX_RS)
    #: Wait for a Fibonacci pullback (fibonacci.py): trades enter at the level instead of the next open.
    fib_pull: bool = False
    #: Hold a buy for N trading days (delivery) instead of the same-day square-off (strategy_lab.HOLD_DAYS); 0 = intraday.
    hold_days: int = Field(default=0, ge=0, le=strategy_lab.HOLD_MAX)


def _lab_saved_or_404(job_id: str) -> dict:
    """The run, once it has trades (in memory or in its file); nothing is loaded."""
    lab = strategy_lab.lab()
    job = lab.job(job_id)
    if job is None:
        raise HTTPException(404, "No such Strategy lab run.")
    if not lab.loaded(job_id) and not strategy_lab.trades_path(job_id).is_file():
        raise HTTPException(409, "That run has no trades yet (still running, or its file is gone).")
    return job


async def _lab_job_or_404(job_id: str) -> tuple[dict, list[dict]]:
    """The run and its trades, read off the loop; a big run waits a little for memory (memory_guard.py), else 503."""
    job = _lab_saved_or_404(job_id)
    lab = strategy_lab.lab()
    if not lab.loaded(job_id):
        need = lab_rows.need_mb(strategy_lab.trades_path(job_id))
        if not memory_guard.has_room(need):
            lab.drop_trades(budget=0)
        try:
            await memory_guard.wait_for_room(need, "this Strategy lab run", 40.0)
        except memory_guard.NoRoom as exc:
            raise HTTPException(503, str(exc)) from None
    rows = await asyncio.to_thread(lab.trades_of, job_id)
    if rows is None:
        raise HTTPException(409, "That run has no trades yet (still running, or its file is gone).")
    return job, rows


@app.get("/api/strategy-lab")
async def strategy_lab_get():
    """The Strategy lab (strategy_lab.py): the run going now and the saved runs. Read-only."""
    return {**strategy_lab.lab().view(), "rules": _lab_rules()}


@app.get("/api/indicators")
async def indicators_get():
    """Groww's chart indicators this app can use as entry checks and exits (indicator_lib.py): what each one is and
    how it is read. Read-only."""
    return {"indicators": indicator_lib.catalog(), "max": indicator_lib.MAX_KEYS}


def _lab_rules() -> dict:
    return {
        # Groww's chart indicators (their rules are named "i_<key>" in entries / exits): what each is and how it reads.
        "indicators": indicator_lib.catalog(),
        "entries": [{"name": k, "label": v} for k, v in strategy_lab.ENTRY_CHECKS.items()],
        "exits": [{"name": k, "label": v} for k, v in strategy_lab.EXIT_RULES.items()],
        "stops": [{"name": k, "label": strategy_lab.STOP_LABELS[k]} for k in strategy_lab.STOPS],
        "targets": [{"name": k, "label": v} for k, v in strategy_lab.TARGETS.items()],
        "pulls": [{"name": k, "label": v} for k, v in strategy_lab.PULLS.items()],
        # Hold a buy for N trading days (delivery) instead of the same-day square-off; 0 = intraday.
        "holds": [{"name": str(k), "label": v} for k, v in strategy_lab.HOLD_LABELS.items()],
        "numbers": strategy_lab.NUMBER_FIELDS,
        "sources": [{"name": k, "label": v} for k, v in strategy_lab.ENTRY_SOURCES.items()],
        "stack_gaps": list(strategy_lab.STACK_GAPS),
        "stack_widens": list(strategy_lab.STACK_WIDENS),
    }


def _lab_not_played(cfg, symbols: list[str]) -> list[dict]:
    """The bot's settings in use (shared, and the picked stocks' own) that the Strategy lab does not play."""
    wanted = {str(s).strip().upper() for s in symbols}
    own = {name: fields for name, fields in stock_settings(cfg).items() if name.upper() in wanted}
    try:
        return strategy_lab.not_played_all(_strategy_fields(_config_dict(cfg)), own, strategy_defaults(), backtest_compare.in_use)
    except Exception:  # noqa: BLE001 - a note for the page; never stops a run
        logging.getLogger("sma.strategy_lab").exception("could not list the settings the lab does not play")
        return []


@app.post("/api/strategy-lab/start")
async def strategy_lab_start(body: StrategyLabStart):
    """Read the picked stocks' past days once (cached candles, read-only, no order) into a table of base trades.

    On the main desk in market hours it is refused unless the desk runs backtests at any hour (the bots' Groww
    limit); the backtest server runs it any time on its own login."""
    _refuse_when_paused()
    if body.market == "US":
        return await _strategy_lab_start_us(body)
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run the Strategy lab on the backtest server, so it never shares the bots' Groww limit.")
    try:
        first = dt.date.fromisoformat(body.date)
        last = dt.date.fromisoformat(body.end_date) if body.end_date else first
    except ValueError as exc:
        raise HTTPException(400, "Dates must be YYYY-MM-DD.") from exc
    now_ist = dt.datetime.now(IST)
    today_closed = now_ist.time() >= dt.time(15, 30)  # after the close today is a finished day too (not cached)
    if last > now_ist.date() or (last == now_ist.date() and not today_closed):
        raise HTTPException(400, "The lab reads finished days only: today counts once the market closes at 15:30.")
    bot_engine = _bots_by_number().get(body.bot)
    if bot_engine is None:
        raise HTTPException(400, "Bot must be 1-4.")
    cfg = bot_engine.load_config()
    numbers = _lab_numbers(body.numbers)

    def cfg_for(symbol: str):
        return strategy_lab.apply_numbers(_cfg_for(cfg, symbol), numbers)

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    rule = None
    if body.auto_arm is not None:
        try:
            arm_first = parse_start(body.auto_arm.first)
            arm_last = parse_start(body.auto_arm.last)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not (dt.time(9, 15) <= arm_first <= arm_last <= dt.time(15, 25)):
            raise HTTPException(400, "Arm between 09:15 and 15:25 IST, the first time before the last.")
        alerts = await asyncio.to_thread(scalp_alerts.load)
        rule = _auto_arm_rule(body.auto_arm, "TREND", arm_first, arm_last, None, alerts, engine.load_config())
    try:
        job = strategy_lab.lab().start(
            body.symbols, first, last, body.bot, cfg_for, fetch, wait=groww_pressure.wait_for_bots, label=body.label,
            minutes=body.minutes or None, pick_rule=rule, not_played=_lab_not_played(cfg, body.symbols),
            numbers=numbers, fields=strategy_lab.numbers_of(strategy_lab.apply_numbers(cfg, numbers)),
        )
        if body.auto_arm is not None:  # kept so the Numbers panel's re-read picks the stocks the same way
            job["arm_body"] = body.auto_arm.model_dump(mode="json")
        job["cfg_sig"] = _lab_sig(cfg, body.symbols)  # Resume checks the bot's settings are still these
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {**strategy_lab.lab().view(), "job": job, "rules": _lab_rules()}


def _lab_us_cfg_for(cfg, numbers: dict, dollars: float):
    """A US read's settings for each stock: the bot's strategy (its own per-stock settings are NSE names, so not read),
    the Numbers panel on top, and the money per trade."""

    def cfg_for(symbol: str):
        return strategy_lab._Over(strategy_lab.apply_numbers(cfg, numbers), us_dollars=dollars)

    return cfg_for


async def _strategy_lab_start_us(body: StrategyLabStart):
    """The Strategy lab on US stocks: the bot's strategy read on Alpaca's 1-minute bars (us_tape, the US Trend quality
    scan's reader and cache), New York's session, whole shares of `dollars`, US charges. Read-only: no order, nothing
    armed; a US run cannot be put on a bot or replayed (those are NSE bots)."""
    from app.services import us_market

    if body.auto_arm is not None:
        raise HTTPException(400, "Auto-armed picks are for NSE stocks only.")
    try:
        first = dt.date.fromisoformat(body.date)
        last = dt.date.fromisoformat(body.end_date) if body.end_date else first
    except ValueError as exc:
        raise HTTPException(400, "Dates must be YYYY-MM-DD.") from exc
    now_et = us_market.et_now()
    closed = now_et.time() >= us_market.close_time(now_et.date())
    if last > now_et.date() or (last == now_et.date() and not closed):
        raise HTTPException(400, "The lab reads finished days only: a US day counts once New York closes (16:00 New York time).")
    desk = await _us_desk_symbols() if "desk" in [x.lower() for x in body.us_lists] else None
    names = us_tape.universe(body.us_lists, body.symbols, desk)
    if not names:
        raise HTTPException(400, "Type some US tickers or pick a US list (for example AAPL, MSFT).")
    bot_engine = _bots_by_number().get(body.bot)
    if bot_engine is None:
        raise HTTPException(400, "Bot must be 1-4.")
    try:
        await us_tape.reader.client()  # no key: say so at once, not once per stock
    except us_tape.NoKey as exc:
        raise HTTPException(409, str(exc)) from exc
    cfg = bot_engine.load_config()
    numbers = _lab_numbers(body.numbers)
    try:
        job = strategy_lab.lab().start(
            names, first, last, body.bot, _lab_us_cfg_for(cfg, numbers, body.dollars), None, wait=None,
            label=body.label, minutes=body.minutes or None, not_played=_lab_not_played(cfg, []), numbers=numbers,
            fields=strategy_lab.numbers_of(strategy_lab.apply_numbers(cfg, numbers)), market="US",
            tape_of=us_tape.reader.tape,
        )
        job["us_dollars"] = body.dollars
        job["cfg_sig"] = _lab_sig(cfg, [])
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {**strategy_lab.lab().view(), "job": job, "rules": _lab_rules()}


def _lab_sig(cfg, symbols: list[str]) -> str:
    """A short fingerprint of the bot's strategy settings and the picked stocks' own, so a resumed read can tell
    whether the bot's settings changed since the run started (the stocks read then and now would differ)."""
    import hashlib

    wanted = {str(s).strip().upper() for s in symbols}
    own = {name: fields for name, fields in stock_settings(cfg).items() if name.upper() in wanted}
    raw = json.dumps([_strategy_fields(_config_dict(cfg)), own], sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


class StrategyLabResume(BaseModel):
    #: Carry on even though the bot's settings changed since the run started.
    force: bool = False


@app.post("/api/strategy-lab/{job_id}/resume")
async def strategy_lab_resume(job_id: str, body: StrategyLabResume | None = None):
    """Carry on a Strategy lab read that a deploy, a restart, Stop or a failure cut short: only the stocks not read
    yet are read (read-only, cached candles, no order). Same days, bot, candle and numbers as the run."""
    body = body or StrategyLabResume()
    _refuse_when_paused()
    lab = strategy_lab.lab()
    job = lab.job(job_id)
    if job is None:
        raise HTTPException(404, "No such run.")
    us = job.get("market") == "US"
    if not us and server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run the Strategy lab on the backtest server, so it never shares the bots' Groww limit.")
    bot_engine = _bots_by_number().get(int(job.get("bot") or 1))
    if bot_engine is None:
        raise HTTPException(400, "The run's bot is not here.")
    cfg = bot_engine.load_config()
    if job.get("read") and job.get("cfg_sig") and job["cfg_sig"] != _lab_sig(cfg, [] if us else job.get("symbols") or []) and not body.force:
        raise HTTPException(
            409,
            f"Bot {job.get('bot')}'s settings changed since this run started, so the stocks still to read would be read "
            "with different settings from the ones already read. Resume anyway, or start a fresh read.",
        )
    numbers = dict(job.get("numbers") or {})

    def cfg_for(symbol: str):
        return strategy_lab.apply_numbers(_cfg_for(cfg, symbol), numbers)

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    rule = None
    if job.get("pick") is not None and job.get("arm_body"):
        try:
            arm = LabAutoArm.model_validate(job["arm_body"])
            arm_first, arm_last = parse_start(arm.first), parse_start(arm.last)
        except (ValueError, ValidationError) as exc:
            raise HTTPException(400, f"The run's auto-arm rule cannot be read again: {exc}") from exc
        alerts = await asyncio.to_thread(scalp_alerts.load)
        rule = _auto_arm_rule(arm, "TREND", arm_first, arm_last, None, alerts, engine.load_config())
    try:
        if us:
            await us_tape.reader.client()
            job = lab.resume(job_id, _lab_us_cfg_for(cfg, numbers, float(job.get("us_dollars") or strategy_lab.US_DOLLARS)),
                             None, wait=None, tape_of=us_tape.reader.tape)
        else:
            job = lab.resume(job_id, cfg_for, fetch, wait=groww_pressure.wait_for_bots, pick_rule=rule)
    except us_tape.NoKey as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if body.force:
        job["cfg_sig"] = _lab_sig(cfg, job.get("symbols") or [])
    return {**lab.view(), "job": job, "rules": _lab_rules()}


@app.post("/api/strategy-lab/stop")
async def strategy_lab_stop():
    """Stop after the stock being read; the table keeps the stocks read so far."""
    return strategy_lab.lab().stop()


def _lab_not_played_now(job: dict) -> list[dict] | None:
    """What the run's bot has on NOW that the lab does not play (owner's case: the list saved when the days were read
    still showed settings the bot no longer had after a reset). None when the bot cannot be read."""
    try:
        cfg = _desk_engine(str(int(job.get("bot") or 1))).load_config()
    except Exception:  # noqa: BLE001 - fall back to the list saved with the run
        return None
    return _lab_not_played(cfg, list(job.get("symbols") or []))


@app.get("/api/strategy-lab/{job_id}")
async def strategy_lab_job(job_id: str):
    """One run: its settings, the bot's own switches as the starting choice, and that choice evaluated. `not_played`
    is worked out from the bot's settings now, not when the days were read."""
    job, rows = await _lab_job_or_404(job_id)
    choice = job.get("choice") or {}
    result = await asyncio.to_thread(strategy_lab.evaluate, rows, choice, job.get("settings"))
    now = await asyncio.to_thread(_lab_not_played_now, job)
    if now is not None:
        job = {**job, "not_played": now}
    return {"job": job, "result": result, "rules": _lab_rules()}


@app.get("/api/strategy-lab/{job_id}/not-played")
async def strategy_lab_not_played(job_id: str):
    """The bot's settings in use now that the lab does not play (after "Backtest this" or a reset). Read-only."""
    job = _lab_saved_or_404(job_id)
    now = await asyncio.to_thread(_lab_not_played_now, job)
    return {"not_played": now if now is not None else list(job.get("not_played") or [])}


@app.post("/api/strategy-lab/{job_id}/evaluate")
async def strategy_lab_evaluate(job_id: str, body: StrategyLabChoice):
    """Apply a choice of checks / exits / stop to the run's base trades: P&L, per stock, per day, by reason, trades."""
    job, rows = await _lab_job_or_404(job_id)
    return await asyncio.to_thread(strategy_lab.evaluate, rows, body.model_dump(), job.get("settings"))


class StrategyLabRecommend(StrategyLabChoice):
    #: NET = the most P&L after charges; ROC = the best return on capital (net ÷ the most margin in use at once).
    judge: Literal["NET", "ROC"] = "NET"


@app.post("/api/strategy-lab/{job_id}/recommend")
async def strategy_lab_recommend(job_id: str, body: StrategyLabRecommend):
    """What each rule adds on top of this choice, and the best combination a greedy search finds (judged by net P&L
    or by return on capital). Searched in its own process (lab_worker.py), so the bots and the pages keep answering."""
    job = strategy_lab.lab().job(job_id)
    path = strategy_lab.trades_path(job_id) if job is not None else None
    if path is not None and lab_worker.enabled() and path.is_file():
        try:
            return await lab_worker.recommend(path, body.model_dump(), job.get("settings"), body.judge)
        except lab_worker.SearchStopped as exc:
            raise HTTPException(503, str(exc)) from None
    job, rows = await _lab_job_or_404(job_id)
    return await asyncio.to_thread(strategy_lab.recommend, rows, body.model_dump(), job.get("settings"), body.judge)


class StrategyLabApply(StrategyLabChoice):
    #: Every other strategy setting back to its default first, then the lab's switches and numbers (the replay then
    #: trades only what the lab tested). Off = only the lab's switches change; everything else stays as the bot has it.
    reset: bool = False
    #: That bot's backtest is loading / playing / paused and the page asked to stop it first.
    stop_replay: bool = False
    confirm_live: bool = False
    #: The bot to put it on (1-5); none = the run's own bot ("Numbers from"). "Apply to bot" picks it.
    to_bot: int | None = Field(default=None, ge=1, le=5)


#: Fields "Reset the bot's other settings first" leaves as the bot has them: its own daily limits.
LAB_RESET_KEEPS = ("max_daily_loss", "max_trades_per_day")


@app.post("/api/strategy-lab/{job_id}/apply")
async def strategy_lab_apply(job_id: str, body: StrategyLabApply):
    """Put the lab's choice on a bot (the run's own, or `to_bot`; "Backtest this in the replay" and "Apply to bot"): the switches of `settings_for_choice`
    and, with `reset`, every other strategy field back at its default with the lab's numbers on top. One write, checked
    like Save (dry run first). The Trade list, PAPER/LIVE, name and per-stock settings stay. No order is placed."""
    job = _lab_saved_or_404(job_id)
    if job.get("market") == "US":
        raise HTTPException(400, "A US run is for reading only: the bots trade NSE stocks, so it cannot be put on a bot.")
    bot = int(body.to_bot or job.get("bot") or 1)
    desk = str(bot)
    # "Backtest this in the replay" (no to_bot) on a bot with a Backtest copy of its settings writes that copy, the
    # settings its backtest reads (backtest_settings.py); "Apply to bot" writes the live bot as before.
    to_copy = body.to_bot is None and backtest_settings.exists(bot)
    if to_copy:
        desk = f"bt{bot}"
    eng = _desk_engine(desk)
    if not to_copy and (eng.load_config().trading_mode or "PAPER").upper() == "LIVE" and not body.confirm_live:
        raise HTTPException(409, f"{_desk_label(desk)} is LIVE: confirm before changing its settings")
    if await _replay_status_of(bot) in ("LOADING", "PLAYING", "PAUSED"):
        if not body.stop_replay:
            raise HTTPException(409, f"Bot {bot}'s backtest is playing: stop it or let it finish first")
        await _replay_stop_of(bot)
    choice = strategy_lab.clean_choice(body.model_dump())
    settings = dict(job.get("settings") or {})
    if job.get("fields"):  # the bot's numbers as read (with the panel's changes), not the first stock's own
        settings["fields"] = job["fields"]
    # The Numbers panel's changes go with the switches, reset or not.
    fields = {**(job.get("numbers") or {}), **strategy_lab.settings_for_choice(choice, settings)}
    if body.reset:
        defaults = {k: v for k, v in strategy_defaults().items() if v is not None}
        fields = {**defaults, **strategy_lab.numbers_for_bot(settings, choice), **fields}
        # The bot's own daily limits stay: the lab tests no loss limit or day cap, so a reset to the defaults
        # (max loss ₹5,000) used to halt the replay that was meant to prove the lab's result.
        row = eng.load_config()
        for name in LAB_RESET_KEEPS:
            if getattr(row, name, None) is not None:
                fields[name] = getattr(row, name)
    allowed = set(ConfigUpdate.model_fields) - COPY_SKIP
    fields = {k: v for k, v in fields.items() if k in allowed}
    if isinstance(fields.get("review_check_minutes"), str):
        fields["review_check_minutes"] = [int(x) for x in fields["review_check_minutes"].split(",") if x.strip().isdigit()] or None
        if fields["review_check_minutes"] is None:
            fields.pop("review_check_minutes")
    data = {"settings": fields, "stock_settings": {}}
    write = SettingsImport(file={}, stock_settings=False, confirm_live=body.confirm_live)
    await asyncio.to_thread(_import_desk, desk, data, write, True)
    result = await asyncio.to_thread(_import_desk, desk, data, write)
    backtest_settings.touched(bot)
    return {**result, "bot": bot, "reset": body.reset, "backtest_settings": to_copy}


@app.delete("/api/strategy-lab/{job_id}")
async def strategy_lab_delete(job_id: str):
    if strategy_lab.lab().running and (strategy_lab.lab().current or {}).get("id") == job_id:
        raise HTTPException(409, "That run is still going. Stop it first.")
    if not strategy_lab.lab().delete(job_id):
        raise HTTPException(404, "No such Strategy lab run.")
    return strategy_lab.lab().view()


class MorningStudyStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=morning_study.MAX_STOCKS)
    days: int = Field(default=20, ge=morning_study.MIN_DAYS, le=morning_study.MAX_DAYS)
    at: Literal["10:00", "10:30", "11:00", "12:00"] = "10:30"
    minutes: Literal[1, 3, 5, 10, 15] = 5
    min_move: float = Field(default=morning_study.DEFAULT_MIN_MOVE, ge=0.1, le=5)
    delivery: bool = True


@app.get("/api/morning-study")
async def morning_study_get():
    """The Morning test (morning_study.py): progress and the last report. Read-only."""
    return morning_study.study().view()


@app.post("/api/morning-study/start")
async def morning_study_start(body: MorningStudyStart):
    """Start the Morning test: past days of each stock's Groww 1-minute candles (and NSE's delivery file), read-only.

    Same hours rule as the Sideways test: on the main desk in market hours only when the desk runs backtests at any
    hour; the backtest server runs it any time on its own login."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run the Morning test on the backtest server, so it never shares the bots' Groww limit.")
    cfg = engine.load_config()

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    try:
        return morning_study.study().start(
            body.symbols, fetch, body.days, body.at, body.minutes, int(cfg.sma_fast), int(cfg.sma_slow),
            min_move=body.min_move, with_delivery=body.delivery, wait=groww_pressure.wait_for_bots,
        )
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/morning-study/stop")
async def morning_study_stop():
    """Stop after the stock being read; the report covers the stocks read so far."""
    return morning_study.study().stop()


class SecondCandleStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=second_candle.MAX_STOCKS)
    days: int = Field(default=10, ge=second_candle.MIN_DAYS, le=second_candle.MAX_DAYS)
    minutes: Literal[1, 3, 5, 10, 15] = 5
    candle_no: int = Field(default=2, ge=1, le=second_candle.MAX_CANDLE_NO)
    #: Several candles in one run (each its own trade); empty = just candle_no.
    candle_nos: list[int] = Field(default_factory=list, max_length=second_candle.MAX_CANDLE_NO)
    top_n: int = Field(default=20, ge=0, le=250)
    target_points: float = Field(default=10.0, ge=0.05, le=500)
    square_off: str = "15:15"
    trails: list[float] = Field(default_factory=lambda: list(second_candle.DEFAULT_TRAILS), max_length=second_candle.MAX_TRAILS)
    min_body_pct: float = Field(default=0.0, ge=0, le=5)
    #: NTH = the Nth candle's colour, MAJORITY = most of candles 1..N, AGREE = the Nth candle only when most agree.
    side_rule: Literal["NTH", "MAJORITY", "AGREE"] = "NTH"
    majority_by: Literal["COUNT", "SIZE"] = "COUNT"
    #: What makes a candle up / down: COLOUR green / red, CLOSES close vs the previous close, BOTH.
    dir_rule: Literal["COLOUR", "CLOSES", "BOTH"] = "COLOUR"
    #: Read Heikin Ashi candles (colour / body / "most"); prices stay real.
    ha: bool = False


@app.get("/api/second-candle")
async def second_candle_get(rows: bool = True):
    """The Second candle test (second_candle.py): progress, the last report and its rows. Read-only.

    The rows are encoded off the event loop and cached (second_candle.SecondCandle.view_json)."""
    from fastapi.responses import Response

    return Response(content=await second_candle.test().view_json(with_rows=rows), media_type="application/json")


@app.post("/api/second-candle/start")
async def second_candle_start(body: SecondCandleStart):
    """Start the Second candle test on past days of the picked stocks (cached Groww 1-minute candles, read-only, no order).

    Same hours rule as the Sideways test: on the main desk in market hours only when the desk runs backtests at any
    hour; the backtest server runs it any time on its own login."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run the Second candle test on the backtest server, so it never shares the bots' Groww limit.")
    try:
        hh, mm = body.square_off.split(":")
        square_off = dt.time(int(hh), int(mm))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Square-off must be HH:MM.") from exc
    if not dt.time(9, 20) <= square_off <= dt.time(15, 30):
        raise HTTPException(400, "Square-off must be between 09:20 and 15:30.")
    rule = second_candle.Rule(
        minutes=body.minutes, candle_no=body.candle_no,
        candle_nos=tuple(n for n in body.candle_nos if 1 <= n <= second_candle.MAX_CANDLE_NO), top_n=body.top_n,
        target_points=body.target_points,
        square_off=square_off, trails=tuple(body.trails), min_body_pct=body.min_body_pct,
        side_rule=body.side_rule, majority_by=body.majority_by, dir_rule=body.dir_rule, ha=body.ha,
    )

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    try:
        return second_candle.test().start(body.symbols, fetch, body.days, rule, wait=groww_pressure.wait_for_bots)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/second-candle/stop")
async def second_candle_stop():
    """Stop after the stock being read; the report covers the stocks read so far."""
    return second_candle.test().stop()


class ScanTradeTest(BaseModel):
    #: A saved Most active scan (scan_history id): its time and stocks are what is traded.
    run_id: int
    pick: Literal["PRESSURE", "BIAS", "MOVE"] = "PRESSURE"
    pct: float = Field(default=75, ge=55, le=95)
    top_n: int = Field(default=20, ge=1, le=scan_trade_test.MAX_STOCKS)
    minutes: Literal[1, 3, 5, 10, 15] = 5
    square_off: str = "15:15"
    qty: int = Field(default=100, ge=1, le=100000)


@app.post("/api/scan-trade-test")
async def scan_trade_test_run(body: ScanTradeTest):
    """Trade one saved Most active scan on that day's real 1-minute candles (scan_trade_test.py): each picked stock from
    the scan's minute, out on the first candle of the other colour (normal and Heikin Ashi) or at the square-off.
    Arithmetic only: no order, nothing armed. Same hours rule as the Second candle test."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run this on the backtest server, so it never shares the bots' Groww limit.")
    try:
        hh, mm = body.square_off.split(":")
        square_off = dt.time(int(hh), int(mm))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Square-off must be HH:MM.") from exc
    if not dt.time(9, 20) <= square_off <= dt.time(15, 30):
        raise HTTPException(400, "Square-off must be between 09:20 and 15:30.")
    scan = await asyncio.to_thread(scan_history.get, body.run_id)
    if scan is None or scan.get("kind") != "active":
        raise HTTPException(404, "That saved Most active scan was not found on this server.")

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    async def load(name, day):
        await groww_pressure.wait_for_bots()
        return await strategy_lab.load_tape(name, day, day, fetch)

    return await scan_trade_test.run(scan, load, pick=body.pick, pct=body.pct, top_n=body.top_n, minutes=body.minutes,
                                     square_off=square_off, qty=body.qty)


class HoldRow(BaseModel):
    symbol: str = Field(min_length=1, max_length=40)
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    at: str = Field(default="09:15", pattern=r"^\d{1,2}:\d{2}$")
    side: Literal["BUY", "SELL", "LONG", "SHORT"]
    price: float = Field(gt=0)


class HoldTest(BaseModel):
    rows: list[HoldRow] = Field(min_length=1, max_length=hold_test.MAX_ROWS)
    days: int = Field(default=5, ge=1, le=hold_test.MAX_DAYS)
    target_pct: float = Field(default=1.0, ge=0.05, le=50)


@app.post("/api/hold-test")
async def hold_test_run(body: HoldTest):
    """Hold for N days (hold_test.py): for each stock / day / side / price, how many trading days its real 1-minute
    candles took to reach the profit %, the drawdown on the way, best and end move. Arithmetic only: no order, nothing
    armed. Same hours rule as the Second candle test."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run this on the backtest server, so it never shares the bots' Groww limit.")

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    async def load(name, first, last):
        await groww_pressure.wait_for_bots()
        return await strategy_lab.load_tape(name.upper(), first, last, fetch)

    rows = [r.model_dump() for r in body.rows]
    return await hold_test.run(rows, load, days=body.days, target_pct=body.target_pct)


class TrendHoldStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=trend_hold.MAX_STOCKS)
    date: str
    end_date: str | None = None
    #: The bot whose SMA periods (and, with minutes 0, candle size) the trend is read on; 0 qty = that bot's qty.
    bot: int = Field(default=1, ge=1, le=5)
    kind: Literal["TREND", "PHASE", "EITHER", "BOTH"] = "TREND"
    min_checks: int = Field(default=6, ge=1, le=7)
    strong_only: bool = True
    phase_min: int = Field(default=5, ge=1, le=60)
    side: Literal["BOTH", "UP", "DOWN"] = "BOTH"
    minutes: Literal[0, 1, 3, 5, 10, 15] = 0
    candles: Literal["NORMAL", "HA"] = "NORMAL"
    first: str = "10:00"
    last: str = "14:00"
    every_min: Literal[1, 2, 3, 5, 10, 15, 30] = 5
    square_off: str = "15:15"
    qty: int = Field(default=0, ge=0, le=1_000_000)
    price_min: float = Field(default=0, ge=0)
    price_max: float = Field(default=0, ge=0)
    max_day: int = Field(default=20, ge=1, le=trend_hold.MAX_DAY)


def _hhmm_time(text: str, what: str) -> dt.time:
    try:
        hh, mm = text.split(":")
        return dt.time(int(hh), int(mm))
    except (AttributeError, TypeError, ValueError) as exc:
        raise HTTPException(400, f"{what} must be HH:MM.") from exc


@app.get("/api/trend-hold")
async def trend_hold_get(rows: bool = True):
    """Trend hold test (trend_hold.py): progress, the last report and its picks. Read-only."""
    return trend_hold.test().view(with_rows=rows)


@app.post("/api/trend-hold/start")
async def trend_hold_start(body: TrendHoldStart):
    """Does a strong trend / strong phase keep going to the end of the day? Past days of the picked stocks on cached
    Groww 1-minute candles, read on a bot's SMA periods. Arithmetic only: no order, nothing armed. Same hours rule as
    the Second candle test."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run the Trend hold test on the backtest server, so it never shares the bots' Groww limit.")
    try:
        first_day, last_day = parse_replay_range(body.date, body.end_date)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    days = [first_day + dt.timedelta(days=i) for i in range((last_day - first_day).days + 1)]
    days = [d for d in days if d.weekday() < 5][: trend_hold.MAX_DAYS]
    times = {k: _hhmm_time(getattr(body, k), k.replace("_", " ").capitalize()) for k in ("first", "last", "square_off")}
    if not dt.time(9, 15) <= times["first"] <= dt.time(15, 25) or not dt.time(9, 15) <= times["last"] <= dt.time(15, 25):
        raise HTTPException(400, "Read times must be between 09:15 and 15:25.")
    if not dt.time(9, 20) <= times["square_off"] <= dt.time(15, 30):
        raise HTTPException(400, "Square-off must be between 09:20 and 15:30.")
    if min(times["first"], times["last"]) >= times["square_off"]:
        raise HTTPException(400, "The first read must be before the square-off.")
    eng = engine if body.bot == 1 else bot_engines.get(body.bot)
    if eng is None:
        raise HTTPException(404, f"No bot {body.bot}")
    cfg = eng.load_config()
    rule = trend_hold.Rule(
        kind=body.kind, min_checks=body.min_checks, strong_only=body.strong_only, phase_min=body.phase_min, side=body.side,
        minutes=body.minutes or int(cfg.candle_minutes or 5), sma_fast=int(cfg.sma_fast), sma_slow=int(cfg.sma_slow),
        candles=body.candles, first=times["first"], last=times["last"], every_min=body.every_min,
        square_off=times["square_off"], qty=body.qty or int(cfg.qty or 1), price_min=body.price_min,
        price_max=body.price_max, max_day=body.max_day, bot=body.bot,
    )

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    try:
        out = trend_hold.test().start(body.symbols, fetch, days, rule, wait=groww_pressure.wait_for_bots)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    out["params"]["bot_name"] = getattr(cfg, "bot_name", None) or f"Bot {body.bot}"
    return out


# ---- Tool score (tool_score.py): which picking tool finds the one-way stocks? Read-only research, nothing armed ----


class ToolScoreStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=1000)
    date: dt.date
    end_date: dt.date
    minutes: Literal[1, 3, 5, 10, 15] = 5
    #: Read NSE's past filings too (only days not read before are asked for).
    news: bool = True


@app.get("/api/tool-score")
async def tool_score_get():
    """How far the scoring has got, and what the last one covers. Read-only."""
    return tool_score.test().view()


@app.post("/api/tool-score/start")
async def tool_score_start(body: ToolScoreStart):
    """Score each picking tool on past days: its saved picks against what the stocks really did. Arithmetic only: no
    order, nothing armed. Same hours rule as the Trend hold test."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours score the tools on the backtest server, so it never shares the bots' Groww limit.")
    if body.end_date < body.date:
        raise HTTPException(400, "The last day must not be before the first.")

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    try:
        return tool_score.test().start(body.symbols, body.date, body.end_date, body.minutes, fetch,
                                       wait=groww_pressure.wait_for_bots, news=body.news)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/tool-score/stop")
async def tool_score_stop():
    return tool_score.test().stop()


@app.get("/api/tool-score/result")
async def tool_score_result(
    min_move: float = Query(1.5, ge=0.1, le=20), max_back: float = Query(33, ge=0, le=100),
    earliest: str = "09:20", latest: str = "15:00", top_n: int = Query(0, ge=0, le=100),
    side: Literal["BOTH", "UP", "DOWN"] = "BOTH", amount: float = Query(100_000, ge=1_000, le=100_000_000),
    stop: float = Query(0, ge=0, le=3), tool: str = "", day: str = "", result: Literal["ALL", "HIT", "MISS"] = "ALL", symbol: str = "",
):
    """The last scoring with these choices. Read-only arithmetic on what was read."""
    read = tool_score.test().result
    if read is None:
        raise HTTPException(404, "Nothing scored yet. Press Score the tools.")
    if stop and stop not in tool_score.STOPS:
        raise HTTPException(400, f"Stop must be 0 or one of {', '.join(f'{s:g}' for s in tool_score.STOPS)}.")
    a, b = _hhmm_time(earliest, "Picked from"), _hhmm_time(latest, "Picked by")
    return await asyncio.to_thread(tool_score.evaluate, read, min_move, max_back, b.hour * 60 + b.minute,
                                   a.hour * 60 + a.minute, top_n, side, amount, stop,
                                   {"tool": tool, "day": day, "result": result, "symbol": symbol})


class OneWayEntryStart(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=one_way_entry.MAX_STOCKS)
    date: dt.date
    end_date: dt.date
    minutes: Literal[1, 3, 5, 10, 15, 30] = 5
    #: Entry times (10:00) or candles after 09:15 (5, 10), mixed as typed.
    points: str = Field(default=one_way_entry.DEFAULT_POINTS, max_length=300)
    #: Candles after a moving average cross / Heikin Ashi colour change ("" = not tested).
    after: str = Field(default=one_way_entry.DEFAULT_AFTER, max_length=200)
    fast: int = Field(default=9, ge=1, le=198)
    slow: int = Field(default=21, ge=2, le=199)
    third: int = Field(default=50, ge=3, le=200)
    way_move: float = Field(default=1.0, ge=0.1, le=20)
    back: float = Field(default=33, ge=0, le=100)
    day_move: float = Field(default=1.5, ge=0.1, le=20)
    ha_count: int = Field(default=3, ge=1, le=6)
    stop_pct: float = Field(default=1.0, ge=0, le=20)
    trail: bool = False
    square_off: str = "15:15"


@app.get("/api/one-way-entry")
async def one_way_entry_get():
    """One-way entry test (one_way_entry.py): progress and what the last result covers. Read-only."""
    return one_way_entry.test().view()


@app.post("/api/one-way-entry/start")
async def one_way_entry_start(body: OneWayEntryStart):
    """When to enter a one-way day: every rule at every entry point on past days' cached 1-minute candles, each read
    only on the candles closed by then. Arithmetic only: no order, nothing armed. Same hours rule as the Trend hold test."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run the entry test on the backtest server, so it never shares the bots' Groww limit.")
    close = _hhmm_time(body.square_off, "Square-off")
    square_off = close.hour * 60 + close.minute

    async def fetch(name, start, end):
        return await fetch_frame(_history_broker(), name, start, end)

    try:
        spec = one_way_entry.check(one_way_entry.Spec(
            minutes=body.minutes, points=one_way_entry.parse_points(body.points, body.minutes, square_off),
            after=one_way_entry.parse_after(body.after), fast=body.fast, slow=body.slow, third=body.third,
            way_move=body.way_move, back=body.back, day_move=body.day_move, ha_count=body.ha_count, stop_pct=body.stop_pct,
            trail=body.trail, square_off=square_off))
        return one_way_entry.test().start(body.symbols, fetch, body.date, body.end_date, spec, wait=groww_pressure.wait_for_bots)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/one-way-entry/stop")
async def one_way_entry_stop():
    """Stop after the stock being read; the result covers the stocks read so far."""
    return one_way_entry.test().stop()


@app.get("/api/one-way-entry/result")
async def one_way_entry_result(
    top_n: int = Query(5, ge=1, le=one_way_entry.KEEP), side: Literal["BOTH", "UP", "DOWN"] = "BOTH",
    unit: Literal["RS", "QTY"] = "RS", amount: float = Query(100000, ge=1, le=1e9), slip: float = Query(0.05, ge=0, le=2),
    rule: str | None = None, point: int | None = None,
):
    """The last test in money: per rule and entry point, the unseen-days check, and one set-up's days and trades."""
    try:
        return await asyncio.to_thread(lambda: one_way_entry.test().evaluate(
            top_n=top_n, side=side, unit=unit, amount=amount, slip=slip, rule=rule, point=point))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


class WalkForwardParam(BaseModel):
    field: str = Field(min_length=1, max_length=64)
    values: list[bool | int | float | str] = Field(min_length=1, max_length=walk_forward.MAX_VALUES)


class WalkForwardSet(BaseModel):
    label: str = Field(default="", max_length=80)
    changes: dict[str, bool | int | float | str]


class WalkForwardStart(BaseModel):
    bot: int = Field(default=1, ge=1, le=4)
    symbols: list[str] = Field(default_factory=list, max_length=walk_forward.MAX_STOCKS)  # [] = the bot's armed stocks
    date: str
    end_date: str
    params: list[WalkForwardParam] = Field(default_factory=list, max_length=walk_forward.MAX_CLIMB_PARAMS)
    sets: list[WalkForwardSet] = Field(default_factory=list, max_length=walk_forward.MAX_CANDIDATES)
    train: int = Field(default=20, ge=3, le=100)
    test: int = Field(default=5, ge=1, le=60)
    mode: Literal["ROLLING", "ANCHORED"] = "ROLLING"
    judge: Literal["SHARPE", "NET"] = "SHARPE"
    step: Literal["EXACT", "FAST"] = "EXACT"
    search: Literal["GRID", "CLIMB"] = "GRID"  # CLIMB = "Find the best": each value alone, then combine the winners
    max_candidates: int = Field(default=walk_forward.DEFAULT_CANDIDATES, ge=2, le=walk_forward.MAX_CANDIDATES)
    workers: int = Field(default=0, ge=0, le=64)
    label: str = Field(default="", max_length=80)


def _wf_base(bot: int) -> dict:
    """A bot's settings row as plain values (never changed by a search)."""
    if bot in EXTRA_BOTS:
        ensure_bot_config(bot)
    # A walk-forward search is a backtest: it starts from the bot's Backtest copy when it has one.
    row = backtest_settings.overlay(bot, config_row(1 if bot == 1 else bot + 1))
    return json.loads(json.dumps(row, default=str))


def _wf_check(base: dict):
    """A candidate's changes as Save would take them, or None for a set Save would refuse."""
    allowed = set(ConfigUpdate.model_fields) - COPY_SKIP

    def check(changes: dict, alone: bool = False) -> dict | None:
        if any(k not in allowed for k in changes):
            return None
        try:
            checked = ConfigUpdate(**changes).model_dump(exclude_unset=True)
            for name in ("square_off_time", "entry_cutoff_time"):
                if name in checked:
                    _validate_hhmm(checked[name], name)
        except (ValidationError, HTTPException):
            return None
        if alone:
            return checked  # one value on its own: only the form's own bounds (the pair is judged per set)
        merged = {**base, **checked}
        try:
            if int(merged.get("sma_fast") or 0) >= int(merged.get("sma_slow") or 0):
                return None  # the fast line must be the shorter one
        except (TypeError, ValueError):
            return None
        return checked

    return check


def _wf_fetch():
    async def fetch(name, start, end):
        return await fetch_frame(_history_broker(), name, start, end)

    return fetch


def _wf_hours() -> None:
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run the walk-forward search on the backtest server, so it never shares the bots' Groww limit or CPU.")


@app.get("/api/walk-forward")
async def walk_forward_get(bot: int = 1):
    """Walk-forward optimiser (walk_forward.py): the searches saved, the settings it offers with the bot's values
    now, and the bot's armed stocks. Read-only."""
    if bot not in (1, *EXTRA_BOTS):
        raise HTTPException(404, f"No bot {bot}")
    out = walk_forward.runner().view()
    base = await asyncio.to_thread(_wf_base, bot)
    out["bot"] = bot
    out["now"] = {k["field"]: base.get(k["field"]) for k in walk_forward.KNOBS}
    out["armed"] = [s for s in (base.get("trade_symbols") or "").split(",") if s]
    return out


@app.post("/api/walk-forward/start")
async def walk_forward_start(body: WalkForwardStart):
    """Search a bot's settings over the real replay engine and judge the answer on days it was not tuned on. Every
    candidate is replayed on every day in worker processes with throw-away books; practice money, no order, nothing
    armed and no bot's settings changed. Same hours rule as the other research tests."""
    _wf_hours()
    try:
        first, last = dt.date.fromisoformat(body.date), dt.date.fromisoformat(body.end_date)
    except ValueError as exc:
        raise HTTPException(400, "Dates must be YYYY-MM-DD.") from exc
    if last >= dt.datetime.now(IST).date():
        raise HTTPException(400, "Only finished days can be searched: the last day must be before today.")
    base = await asyncio.to_thread(_wf_base, body.bot)
    symbols = [s.strip().upper() for s in body.symbols if (s or "").strip()]
    if not symbols:
        symbols = [s for s in (base.get("trade_symbols") or "").split(",") if s][: walk_forward.MAX_STOCKS]
    bad = [s for s in symbols if not is_nse_symbol(s)]
    if bad:
        raise HTTPException(400, f"{', '.join(bad[:5])} is not an NSE trading symbol")
    check = _wf_check(base)
    for p in body.params:
        if p.field not in set(ConfigUpdate.model_fields) - COPY_SKIP:
            raise HTTPException(400, f"{p.field} is not a strategy setting that can be searched.")
        for v in p.values:
            if check({p.field: v}, alone=True) is None:
                raise HTTPException(400, f"{p.field}: {v} is not a value the settings form takes.")
    labels = {k["field"]: k["label"] for k in walk_forward.KNOBS}
    try:
        job = walk_forward.new_job(
            bot=body.bot, base=base, symbols=symbols, first=first, last=last,
            params=[p.model_dump() for p in body.params], sets=[s.model_dump() for s in body.sets],
            train=body.train, test=body.test, mode=body.mode, judge=body.judge, step=body.step,
            max_candidates=body.max_candidates, workers=body.workers, label=body.label, labels=labels, check=check,
            search=body.search,
        )
        job["bot_name"] = base.get("bot_name") or f"Bot {body.bot}"
        walk_forward.runner().start(job, _wf_fetch(), check)
    except walk_forward.Refused as exc:
        raise HTTPException(409 if "already running" in str(exc) else 400, str(exc)) from exc
    return walk_forward.runner().brief(job)


@app.post("/api/walk-forward/stop")
async def walk_forward_stop():
    """Stop after the replays in flight; what is done is kept and Resume plays only the rest."""
    walk_forward.runner().stop()
    return {"ok": True}


@app.post("/api/walk-forward/{job_id}/resume")
async def walk_forward_resume(job_id: int):
    _wf_hours()
    try:
        saved = walk_forward.runner().find(job_id)
        check = _wf_check(saved["base"]) if saved and saved.get("base") else None
        job = walk_forward.runner().resume(job_id, _wf_fetch(), check)
    except walk_forward.Refused as exc:
        raise HTTPException(409, str(exc)) from exc
    return walk_forward.runner().brief(job)


@app.get("/api/walk-forward/{job_id}")
async def walk_forward_detail(job_id: int):
    out = await asyncio.to_thread(walk_forward.runner().detail, job_id)
    if out is None:
        raise HTTPException(404, "That search is not saved any more.")
    return out


@app.delete("/api/walk-forward/{job_id}")
async def walk_forward_delete(job_id: int):
    if not walk_forward.runner().delete(job_id):
        raise HTTPException(409, "That search is running or already gone.")
    return {"ok": True}


class WaitAgreeStart(BaseModel):
    days: int = Field(default=10, ge=1, le=wait_agree.MAX_DAYS)
    window: int = Field(default=15, ge=1, le=60)
    top: int = Field(default=40, ge=1, le=wait_agree.MAX_TOP)
    every_min: int = Field(default=15, ge=1, le=120)
    level: float = Field(default=60.0, ge=51, le=95)


@app.get("/api/wait-agree")
async def wait_agree_get(rows: bool = True):
    """Waiting vs executed test (wait_agree.py): progress, the last report and its readings. Read-only."""
    return wait_agree.test().view(with_rows=rows)


@app.post("/api/wait-agree/start")
async def wait_agree_start(body: WaitAgreeStart):
    """Do the executed buy / sell split from candles and the saved waiting orders point the same way? Saved Most active
    scans of the last finished days against cached Groww 1-minute candles. Arithmetic only: no order, nothing armed.
    Same hours rule as the Trend hold test."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours run this test on the backtest server, so it never shares the bots' Groww limit.")

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    rule = wait_agree.Rule(days=body.days, window=body.window, top=body.top, every_min=body.every_min, level=body.level)
    try:
        return wait_agree.test().start(rule, fetch, wait=groww_pressure.wait_for_bots)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/wait-agree/stop")
async def wait_agree_stop():
    """Stop after the stock being read; the report covers what was read so far."""
    return wait_agree.test().stop()


@app.post("/api/trend-hold/stop")
async def trend_hold_stop():
    """Stop after the stock being read; the report covers the stocks read so far."""
    return trend_hold.test().stop()


class OwnExitStart(BaseModel):
    bot: int = Field(default=1, ge=1, le=5)
    #: Empty = the stocks armed on the bot now.
    symbols: list[str] = Field(default_factory=list)
    days: int = Field(default=own_exit.DAYS_DEFAULT, ge=own_exit.DAYS_MIN, le=own_exit.DAYS_MAX)


def _own_exit_spec(eng: StrategyEngine, cfg, symbol: str) -> dict:
    """What the learner reads of the bot's settings for one stock (own_exit.Spec): the candle its exits read, its
    SMAs, its common counter-candle exit and its ATR stop."""
    own = _cfg_for(cfg, symbol)
    return {
        "minutes": int(eng._exit_minutes(symbol, own)), "fast": int(own.sma_fast or 9), "slow": int(own.sma_slow or 21),
        # The slow SMA exit replaces the counter-candle exit in the engine: the common baseline then has none.
        "counter_n": 0 if recovery_mod.slow_exit_on(own) else counter_candles.exit_count(own), "counter_rule": counter_candles.rule(own),
        "counter_need_fast": counter_candles.need_fast(own), "counter_min_body": counter_candles.min_body(own),
        "use_stop": bool(getattr(own, "use_stop", True)), "atr_mult": float(own.atr_multiplier or 1.5),
        "atr_period": int(own.atr_period or 14), "ha": heikin_ashi.on(own, "exit"),
    }


def _own_exit_view(with_rows: bool = True) -> dict:
    job = own_exit.learner()
    out = job.view(with_rows)
    bot = int(out["params"].get("bot") or 1)
    mode, held = "PAPER", {}
    try:
        cfg = _bot_engine_for(bot).load_config()
        mode = (cfg.trading_mode or "PAPER").upper()
        for name in stock_settings(cfg):
            # The merged settings, as the engine reads them (a stock's value equal to the shared one is not stored).
            own = _cfg_for(cfg, name)
            profile = own_exit.parse(own_exit.as_text(getattr(own, "own_exit_profile", ""))) if own_exit.on(own) else None
            if profile and profile["sym"] == name.upper():
                held[name.upper()] = profile["asof"]
    except KeyError:
        pass
    out["mode"] = mode
    out["rows"] = [{**row, "in_use_asof": held.get(row["symbol"])} for row in out["rows"]]
    return out


@app.get("/api/own-exit")
async def own_exit_view(rows: bool = True):
    """The last "each stock's own exit" learning job (own_exit.py): per stock, how its pullbacks usually end, its
    learned levels, the check on unseen days and the verdict. Read-only."""
    return await asyncio.to_thread(_own_exit_view, rows)


@app.post("/api/own-exit/start")
async def own_exit_start(body: OwnExitStart):
    """Learn each stock's own exit from its last `days` sessions of candles (the bot's armed stocks unless `symbols`
    are named). Read-only: it downloads candles and saves the evidence; nothing is changed on a bot and no order is
    placed. Poll GET /api/own-exit."""
    _refuse_when_paused()
    if server_role.is_desk() and market_is_open() and not desk_market_hours_free():
        raise HTTPException(409, "During market hours learn the exits on the backtest server, so it never shares the bots' Groww limit.")
    try:
        eng = _bot_engine_for(body.bot)
    except KeyError:
        raise HTTPException(404, f"No bot {body.bot}") from None
    cfg = eng.load_config()
    names = [s.strip().upper() for s in body.symbols if is_nse_symbol((s or "").strip().upper())] or [
        s.upper() for s in trade_names(cfg)]
    names = list(dict.fromkeys(names))
    if not names:
        raise HTTPException(400, f"Bot {body.bot} has no armed stocks. Arm some first, or name the stocks.")
    if len(names) > own_exit.MAX_STOCKS:
        raise HTTPException(400, f"At most {own_exit.MAX_STOCKS} stocks in one job; these are {len(names)}.")
    specs = {name: _own_exit_spec(eng, cfg, name) for name in names}

    async def fetch(name, start, end):
        return await fetch_frame(_scan_broker(), name, start, end)

    try:
        own_exit.learner().start(specs, fetch, body.days, body.bot,
                                 getattr(cfg, "bot_name", None) or f"Bot {body.bot}", wait=groww_pressure.wait_for_bots)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return await asyncio.to_thread(_own_exit_view, False)


@app.post("/api/own-exit/stop")
async def own_exit_stop():
    """Stop after the stock being read; the stocks read so far are still fitted."""
    own_exit.learner().stop()
    return await asyncio.to_thread(_own_exit_view, False)


class FillModelSwitch(BaseModel):
    on: bool


@app.get("/api/split-qty")
async def split_qty_view():
    """Stocks that had a split or bonus lately and the bots that have them armed (split_qty.py). Read-only."""
    armed: dict[str, list[int]] = {}
    for n, eng in [(1, engine), *bot_engines.items()]:
        for name in trade_names(eng.load_config()):
            armed.setdefault(name.upper(), []).append(n)
    return await asyncio.to_thread(split_qty_mod.view, dt.datetime.now(IST).date(), armed)


@app.get("/api/fill-model")
async def fill_model_get():
    """Realistic fills for backtests (fill_model.py): the learned per-stock costs and whether new backtests use
    them. Read-only."""
    return await asyncio.to_thread(fill_model.view)


@app.post("/api/fill-model/learn")
async def fill_model_learn():
    """Learn the costs again from this server's own records (recorded seconds, LIVE fills, saved Most active
    scans). Reads local files only: no Groww call, no order. Poll GET /api/fill-model."""
    fill_model.learner().start()
    return await asyncio.to_thread(fill_model.view)


@app.put("/api/fill-model")
async def fill_model_put(body: FillModelSwitch):
    """Use the learned costs in new backtests, or not. Backtests only: no live or practice order reads it."""
    try:
        return await asyncio.to_thread(fill_model.set_on, body.on)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/trend-hold/chart")
async def trend_hold_chart(symbol: str, day: str, start: str = "09:15", end: str = "15:30", seconds: bool = False):
    """One stock's price on one day, by minute (cached 1-minute candles) and, with `seconds`, by second where the bots
    recorded them (tick_store, last 10 days). Read-only."""
    try:
        d = dt.date.fromisoformat(day)
    except ValueError as exc:
        raise HTTPException(400, "day must be YYYY-MM-DD.") from exc
    _hhmm_time(start, "Start")
    _hhmm_time(end, "End")
    name = symbol.strip().upper()

    async def fetch(n, a, b):
        return await fetch_frame(_scan_broker(), n, a, b)

    await groww_pressure.wait_for_bots()
    try:
        tape = await strategy_lab.load_tape(name, d, d, fetch)
    except Exception as exc:  # noqa: BLE001 - no Groww login, a refused download: say so, never a bare 500
        raise HTTPException(409, f"Could not load {name}'s candles for {day}: {str(exc)[:200]}") from exc
    out = {"symbol": name, "day": day, "minutes": trend_hold.chart_points(tape, d, start, end), "seconds": []}
    if seconds:
        sh, sm = start.split(":")
        eh, em = end.split(":")
        lo = int(dt.datetime.combine(d, dt.time(int(sh), int(sm)), tzinfo=trend_hold.IST).timestamp())
        hi = int(dt.datetime.combine(d, dt.time(int(eh), int(em)), tzinfo=trend_hold.IST).timestamp())
        try:
            out["seconds"] = await asyncio.to_thread(tick_store.between, name, lo, hi)
        except Exception:  # noqa: BLE001 - seconds are a bonus
            out["seconds"] = []
    return out


def _tape_for(symbol: str):
    for eng in [engine, *bot_engines.values(), research_engine]:
        tape = getattr(eng, "_tapes", {}).get(symbol)
        if tape is not None and not getattr(tape, "empty", True):
            return tape
    return None


async def news_candles(symbols: list[str], day: dt.date, until: dt.date | None = None,
                       cache: dict | None = None) -> dict[str, dict]:
    """1-minute candles of `day` for the desk's news check (app/services/news_validation.py), read-only.

    symbol -> {"rows": [[ts, o, h, l, c], ...], "prev_close": x} or {"error": text}. Today's armed stocks come
    from the bots' own 1-minute tapes (no Groww call); the rest are downloaded one at a time, after the bots
    (groww_pressure.wait_for_bots), on the scans' Groww session. A date range passes `until` (its last day) and a
    `cache` dict: each stock is then downloaded once, from this day to `until`, and later days reuse it."""
    now = dt.datetime.now(IST)
    last = until if until and until > day else day
    start = dt.datetime.combine(day - dt.timedelta(days=NEWS_CANDLE_DAYS), dt.time(9, 15), tzinfo=IST)
    end = min(dt.datetime.combine(last, dt.time(15, 30), tzinfo=IST), now)
    out: dict[str, dict] = {}
    for symbol in dict.fromkeys(s.upper() for s in symbols if s):
        frame = _tape_for(symbol) if day == now.date() else None
        rows, prev = _day_rows(frame, day)
        if (not rows or prev is None) and cache is not None and symbol in cache:
            if isinstance(cache[symbol], str):
                out[symbol] = {"error": cache[symbol]}
                continue
            rows, prev = _day_rows(cache[symbol], day)
            if rows:
                out[symbol] = {"rows": rows, "prev_close": prev}
                continue
        if not rows or prev is None:
            try:
                await groww_pressure.wait_for_bots()
                frame = await fetch_frame(_scan_broker(), symbol, start, end)
                await asyncio.sleep(scan_worker.MIN_GAP_SEC)
            except Exception as exc:  # noqa: BLE001 - one stock's failure stays on its row
                out[symbol] = {"error": str(exc)[:200]}
                if cache is not None:
                    cache[symbol] = str(exc)[:200]
                continue
            if cache is not None:
                cache[symbol] = frame
            rows, prev = _day_rows(frame, day)
        out[symbol] = {"rows": rows, "prev_close": prev} if rows else {"error": "No candles for that day."}
    return out


def news_watch_list() -> dict:
    """Armed and held stocks of bots 1-5, for the desk's news alerts (read-only).

    symbol -> {"armed": [bot names], "held": [{bot, name, mode, side, qty}]}, held stocks first.
    """
    out: dict[str, dict] = {}
    for eng in [engine, *bot_engines.values()]:
        cfg = eng.load_config()
        name = getattr(cfg, "bot_name", None) or f"Bot {eng.bot_id}"
        mode = (cfg.trading_mode or "PAPER").upper()
        for sym in trade_names(cfg):
            out.setdefault(sym, {"armed": [], "held": []})["armed"].append(name)
        for sym, pos in list(eng.positions.items()):
            if pos is None:
                continue
            out.setdefault(sym, {"armed": [], "held": []})["held"].append(
                {"bot": eng.bot_id, "name": name, "mode": pos.mode or mode, "side": pos.direction, "qty": pos.qty}
            )
    return dict(sorted(out.items(), key=lambda kv: (not kv[1]["held"], kv[0])))


class WalletMoney(BaseModel):
    amount: float = Field(gt=0, le=paper_wallet.MAX_LOAD)


class WalletRepay(BaseModel):
    #: None repays as much of the loan as the free balance allows.
    amount: float | None = Field(default=None, gt=0)


class WalletMargin(BaseModel):
    margin_pct: float = Field(ge=1, le=100)


class WalletLock(BaseModel):
    locked: bool


class WalletFit(BaseModel):
    on: bool


class WalletAutoQty(BaseModel):
    on: bool
    pct: float | None = Field(default=None, ge=paper_wallet.MIN_AUTO_PCT, le=paper_wallet.MAX_AUTO_PCT)


def _wallet_call(fn, *args):
    try:
        return fn(*args)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/wallet")
async def wallet():
    """The practice wallet the PAPER bots trade from: loaded, loan, blocked margin, free balance."""
    return paper_wallet.summary()


@app.post("/api/wallet/add")
async def wallet_add(body: WalletMoney):
    return _wallet_call(paper_wallet.add, body.amount)


@app.post("/api/wallet/withdraw")
async def wallet_withdraw(body: WalletMoney):
    return _wallet_call(paper_wallet.withdraw, body.amount)


@app.post("/api/wallet/repay")
async def wallet_repay(body: WalletRepay):
    return _wallet_call(paper_wallet.repay, body.amount)


@app.post("/api/wallet/reset")
async def wallet_reset():
    return paper_wallet.reset()


@app.get("/api/wallet/statement")
async def wallet_statement(limit: int = 500):
    """Every wallet line, newest first: adds, withdrawals, loans, repayments, closes, margin changes."""
    return paper_wallet.statement(limit)


@app.get("/api/wallet/loans")
async def wallet_loans(limit: int = 500):
    """Every loan record, newest first, with what is repaid and what is still due."""
    return paper_wallet.loans(limit)


@app.put("/api/wallet/lock")
async def wallet_lock(body: WalletLock):
    """Lock: no more loans; a PAPER entry the free balance cannot cover is refused. Unlock: borrow again."""
    return _wallet_call(paper_wallet.set_lock, body.locked)


@app.put("/api/wallet/fit-qty")
async def wallet_fit_qty(body: WalletFit):
    """While locked: buy fewer shares when the free balance is short (on, the default) or refuse the entry."""
    return _wallet_call(paper_wallet.set_fit, body.on)


@app.put("/api/wallet/auto-qty")
async def wallet_auto_qty(body: WalletAutoQty):
    """Auto quantity on arming: a stock armed on a PAPER bot gets `pct` % of the free balance as its quantity."""
    return _wallet_call(paper_wallet.set_auto_qty, body.on, body.pct)


@app.get("/api/wallet/size")
async def wallet_size(symbols: str = "", pct: float | None = None):
    """What auto quantity would set for these stocks now (read-only; for the Arm dialogs)."""
    w = paper_wallet.summary()
    plan = {"free": w["available"], "pct": float(pct or w["auto_qty_pct"]), "margin_pct": w["margin_pct"]}
    names = [n for n in dict.fromkeys(x.strip().upper() for x in symbols.split(",")) if is_nse_symbol(n)][:50]
    rows = []
    for name in names:
        price = await _arm_price(name)
        rows.append({"symbol": name, "price": price, "qty": paper_wallet.qty_for(price, plan) if w["active"] else 0})
    return {"active": w["active"], "auto_qty": w["auto_qty"], "locked": w["locked"], **plan, "rows": rows}


@app.put("/api/wallet/margin")
async def wallet_margin(body: WalletMargin):
    return _wallet_call(paper_wallet.set_margin, body.margin_pct)


@app.get("/api/bots")
async def list_bots():
    """Every SMA bot: name, mode, status, armed and held stocks, today's net."""
    return [_bot_summary(engine), *(_bot_summary(eng) for eng in bot_engines.values())]


class AllBotsGuard(BaseModel):
    target: float = Field(ge=0, le=all_bots_guard.MAX_AMOUNT)
    stop: float = Field(ge=0, le=all_bots_guard.MAX_AMOUNT)
    # "HH:MM" IST between 09:15 and 15:30; empty = off. Left out = unchanged.
    squareoff: str | None = None
    # The profit safety net (all_bots_guard.trail_rule). Left out = unchanged.
    trail: bool | None = None
    trail_start: float | None = Field(default=None, ge=0, le=all_bots_guard.MAX_AMOUNT)
    trail_keep: float | None = Field(default=None, ge=1, le=99)
    trail_start2: float | None = Field(default=None, ge=0, le=all_bots_guard.MAX_AMOUNT)
    trail_keep2: float | None = Field(default=None, ge=1, le=99)
    # Save only the safety net (its own card): target / stop / square-off left as they are.
    trail_only: bool = False
    # Levels as % of the wallet's money (all_bots_guard.in_pct): "RS" / "PCT", and the % fields. Left out = unchanged.
    unit: Literal["RS", "PCT"] | None = None
    target_pct: float | None = Field(default=None, ge=0, le=1000)
    stop_pct: float | None = Field(default=None, ge=0, le=1000)
    trail_start_pct: float | None = Field(default=None, ge=0, le=1000)
    trail_start2_pct: float | None = Field(default=None, ge=0, le=1000)
    # "AUTO" = the safety net's numbers worked out from the bots' own recent days, "STEPS" = the ones typed.
    trail_mode: Literal["STEPS", "AUTO"] | None = None
    # The automatic loss quit (AUTO only): 4 × a usual good day.
    auto_loss: bool | None = None
    # The net's two options on the typed numbers (all_bots_guard.net_extra): "HH:MM" or "" (off). Left out = unchanged.
    trail_from: str | None = None
    trail_strong_at: str | None = None
    trail_strong_rs: float | None = Field(default=None, ge=0, le=all_bots_guard.MAX_AMOUNT)
    trail_strong_keep: float | None = Field(default=None, ge=1, le=99)


def _auto_view(info: dict) -> dict:
    """The automatic net's numbers now, for the Settings card (all_bots_guard.auto_rule)."""
    usual = info.get("usual")
    rule = all_bots_guard.auto_rule(usual)
    return {
        "usual": usual,
        "ready": rule is not None,
        "days": info.get("days") or [],
        "start": rule[0] if rule else None,
        "start2": rule[2] if rule else None,
        "keep2": all_bots_guard.AUTO_BIG_KEEP,
        "loss": round(all_bots_guard.AUTO_LOSS_X * usual, 2) if usual else None,
        "start_x": all_bots_guard.AUTO_START_X,
        "big_x": all_bots_guard.AUTO_BIG_X,
        "loss_x": all_bots_guard.AUTO_LOSS_X,
        "window": all_bots_guard.AUTO_DAYS,
        "need_days": all_bots_guard.AUTO_MIN_DAYS,
        "up_days": sum(1 for d in (info.get("days") or []) if d["best"] > 0),
    }


async def _guard_view() -> dict:
    bots = _all_bots()
    cfg = engine.load_config()
    cap = await asyncio.to_thread(all_bots_guard.capital)
    now = engine._now()
    info = await asyncio.to_thread(all_bots_guard.live_usual, now.date())
    auto = all_bots_guard.auto_mode(cfg)
    usual = info["usual"] if auto else None
    target, stop = all_bots_guard.limits(cfg, cap, usual)
    at = all_bots_guard.squareoff_at(cfg)
    closed = await asyncio.to_thread(all_bots_guard.closed_total, bots)
    amount = round(closed + all_bots_guard.open_total(bots), 2)
    halted = [eng.bot_id for eng in bots if all_bots_guard.is_guard_halt(eng)]
    rule = all_bots_guard.trail_rule(cfg, cap, usual)
    peak = all_bots_guard.peak_today(now.date())
    if peak is None:
        peak = await asyncio.to_thread(all_bots_guard.seed_peak, now.date())
    best = max(peak if peak is not None else amount, amount)
    extra = all_bots_guard.net_extra(cfg)
    if extra and extra["strong_at"]:
        await asyncio.to_thread(all_bots_guard.seed_early, now.date(), extra["strong_at"])
    floor = all_bots_guard.net_floor(best, rule, extra, now.time(), all_bots_guard.early_today(now.date()))
    trailing = all_bots_guard.tsl_rule(cfg, cap)
    tsl = all_bots_guard.tsl_level(best, trailing)
    return {
        # The ₹ fields as saved (the levels in force are under "effective": ₹ or % of capital).
        "target": all_bots_guard._amount(getattr(cfg, "all_bots_target", 0)),  # noqa: SLF001
        "stop": all_bots_guard._amount(getattr(cfg, "all_bots_stop", 0)),  # noqa: SLF001
        "squareoff": at.strftime("%H:%M") if at else "",
        "trail": bool(getattr(cfg, "all_bots_trail", False)),
        "trail_start": float(getattr(cfg, "all_bots_trail_start", None) or 5000.0),
        "trail_keep": float(getattr(cfg, "all_bots_trail_keep", None) or 70.0),
        "trail_start2": float(getattr(cfg, "all_bots_trail_start2", None) or 0.0),
        "trail_keep2": float(getattr(cfg, "all_bots_trail_keep2", None) or 75.0),
        # The net's two options (all_bots_guard.net_extra), as saved.
        "trail_from": all_bots_guard.parse_time(getattr(cfg, "all_bots_trail_from", None)) and str(cfg.all_bots_trail_from) or "",
        "trail_strong_at": all_bots_guard.parse_time(getattr(cfg, "all_bots_trail_strong_at", None)) and str(cfg.all_bots_trail_strong_at) or "",
        "trail_strong_rs": float(getattr(cfg, "all_bots_trail_strong_rs", None) or 0.0),
        "trail_strong_keep": float(getattr(cfg, "all_bots_trail_strong_keep", None) or 50.0),
        "strong_start_best": all_bots_guard.early_today(now.date()),
        # Capital (the wallet's money loaded) and the levels both ways: the ₹ each one is now, the % fields.
        "capital": round(cap, 2),
        "unit": "PCT" if all_bots_guard.in_pct(cfg) else "RS",
        "target_pct": float(getattr(cfg, "all_bots_target_pct", 0) or 0),
        "stop_pct": float(getattr(cfg, "all_bots_stop_pct", 0) or 0),
        "trail_start_pct": float(getattr(cfg, "all_bots_trail_start_pct", 0) or 0),
        "trail_start2_pct": float(getattr(cfg, "all_bots_trail_start2_pct", 0) or 0),
        "trail_mode": "AUTO" if auto else "STEPS",
        "auto_loss": all_bots_guard.auto_loss_on(cfg),
        "auto": _auto_view(info),
        "effective": {
            "target": target,
            "stop": stop,
            "auto_loss": all_bots_guard.auto_loss(cfg, usual),
            "trail_start": rule[0] if rule else all_bots_guard.level(cfg, "all_bots_trail_start", cap),
            "trail_start2": rule[2] if rule else all_bots_guard.level(cfg, "all_bots_trail_start2", cap),
            # The trailing stop's three numbers in ₹ now (null = off, or % with no capital loaded).
            "tsl": dict(zip(("sl", "step", "move"), trailing)) if trailing else None,
        },
        # Trailing stop on the day's P&L (all_bots_guard.tsl_rule): as saved, in its own unit.
        "tsl": bool(getattr(cfg, "all_bots_tsl", False)),
        "tsl_unit": all_bots_guard.tsl_unit(cfg),
        **{f"tsl_{name}": all_bots_guard._tsl_number(cfg, name) for name in ("sl", "step", "move")},  # noqa: SLF001
        "tsl_stop": tsl,
        "peak": round(best, 2),
        "floor": floor,
        "total": amount,
        "hit": all_bots_guard.verdict(amount, target, stop, now, at, floor, tsl),
        "halted_bots": halted,
        "reason": next((eng.halt_reason for eng in bots if all_bots_guard.is_guard_halt(eng)), ""),
    }


@app.get("/api/bots/guard")
async def all_bots_guard_get():
    """The all-bots day target / stop loss and today's combined P&L (before charges)."""
    return await _guard_view()


@app.put("/api/bots/guard")
async def all_bots_guard_put(body: AllBotsGuard):
    """Save the all-bots day target / stop loss (₹, 0 = off) on bot 1's settings row."""
    with session_factory()() as db:
        row = db.get(BotConfig, 1)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        if not body.trail_only:
            row.all_bots_target = float(body.target)
        row.all_bots_stop = float(body.stop)
        if body.trail is not None:
            row.all_bots_trail = bool(body.trail)
        for field in ("trail_start", "trail_keep", "trail_start2", "trail_keep2"):
            value = getattr(body, field)
            if value is not None:
                setattr(row, f"all_bots_{field}", float(value))
        if body.unit is not None:
            row.all_bots_unit = body.unit
        if body.trail_mode is not None:
            row.all_bots_trail_mode = body.trail_mode
        if body.auto_loss is not None:
            row.all_bots_auto_loss = bool(body.auto_loss)
        for field in ("trail_from", "trail_strong_at"):
            value = getattr(body, field)
            if value is not None:
                text = value.strip()
                if text and all_bots_guard.parse_time(text) is None:
                    raise HTTPException(422, "Times must be HH:MM between 09:15 and 15:30, or empty for off.")
                setattr(row, f"all_bots_{field}", text)
        for field in ("trail_strong_rs", "trail_strong_keep"):
            value = getattr(body, field)
            if value is not None:
                setattr(row, f"all_bots_{field}", float(value))
        for field in ("target_pct", "stop_pct", "trail_start_pct", "trail_start2_pct"):
            value = getattr(body, field)
            if value is not None:
                setattr(row, f"all_bots_{field}", float(value))
        if (body.trail_start2_pct or 0) and body.trail_start_pct is not None and body.trail_start2_pct <= body.trail_start_pct:
            raise HTTPException(422, "The second step must start above the first (or 0 for none).")
        if (body.trail_start2 or 0) and body.trail_start is not None and body.trail_start2 <= body.trail_start:
            raise HTTPException(422, "The second step must start above the first (or 0 for none).")
        if body.squareoff is not None and not body.trail_only:
            text = body.squareoff.strip()
            if text and all_bots_guard.parse_time(text) is None:
                raise HTTPException(422, "Square-off time must be HH:MM between 09:15 and 15:30, or empty for off.")
            row.all_bots_squareoff = text
        db.commit()
    engine.load_config()
    return await _guard_view()


class DayTsl(BaseModel):
    """Trailing stop on the day's combined P&L of Bots 1-4 (all_bots_guard.tsl_rule)."""

    on: bool
    unit: Literal["RS", "PCT"] = "RS"
    # ₹, or % of capital with unit "PCT". The stop starts `sl` under ₹0; each full `step` the day's best P&L gains
    # moves it up by `move` (0 = the step; never more than the step).
    sl: float = Field(ge=0, le=all_bots_guard.MAX_AMOUNT)
    step: float = Field(ge=0, le=all_bots_guard.MAX_AMOUNT)
    move: float = Field(0, ge=0, le=all_bots_guard.MAX_AMOUNT)


def _check_tsl(unit: str, sl: float, step: float, move: float) -> None:
    if sl <= 0:
        raise HTTPException(422, "Set how far under ₹0 the stop starts (above 0).")
    if step <= 0:
        raise HTTPException(422, "Set how much the day's best P&L must gain before the stop moves (above 0).")
    if move > step:
        raise HTTPException(422, "Move the stop by no more than the step, so it never sits above the day's best.")
    if unit == "PCT" and max(sl, step, move) > 1000:
        raise HTTPException(422, "A % of capital must be 1000 or less.")


@app.put("/api/bots/guard/tsl")
async def all_bots_guard_tsl_put(body: DayTsl):
    """Save the trailing stop on the day's P&L (bot 1's settings row). The other all-bots limits stay as they are."""
    if body.on:
        _check_tsl(body.unit, body.sl, body.step, body.move)
    with session_factory()() as db:
        row = db.get(BotConfig, 1)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        row.all_bots_tsl = bool(body.on)
        row.all_bots_tsl_unit = body.unit
        if body.sl > 0:
            row.all_bots_tsl_sl = float(body.sl)
        if body.step > 0:
            row.all_bots_tsl_step = float(body.step)
        row.all_bots_tsl_move = float(min(body.move, body.step) if body.step > 0 else body.move)
        db.commit()
    engine.load_config()
    return await _guard_view()


def _guard_try_days(source: str, run: int | None, days: int) -> list[dict]:
    """Past days' P&L curves for the guard's tests (one value per logged minute, closed + open, before charges): one
    backtest run's days, or the bots' market days (Bots 1-4 added up). A DB read: call it off the event loop."""
    if source == "replay":
        built = _dash_replay_days([run], "gross", None, 0)
    else:
        built = _dash_market_days(["1", "2", "3", "4"], None, None, "gross", None, 0)
        # The market days the log kept before it saved closed trades read only their open trades (the day "ends" at
        # ₹0 whatever it made): those days would test nothing real.
        kept = open_pnl_log.closed_days()
        built = [d for d in built if d["key"] in kept][-days:]
    curves = []
    for d in built:
        first, last = pnl_dashboard.GRID.index(d["first"]), pnl_dashboard.GRID.index(d["last"])
        curves.append({"day": d["key"].split(":", 1)[-1], "curve": d["curve"][first: last + 1],
                       "times": pnl_dashboard.GRID[first: last + 1]})
    return curves


@app.get("/api/bots/guard/tsl-try")
async def all_bots_guard_tsl_try(
    source: Literal["market", "replay"] = "market",
    run: int | None = Query(None, ge=1, description="Backtest run id (source=replay)"),
    days: int = Query(30, ge=1, le=pnl_dashboard.MAX_DAYS, description="Market days to read (source=market)"),
    unit: Literal["RS", "PCT"] = "RS",
    sl: float = Query(5000, ge=0, le=all_bots_guard.MAX_AMOUNT),
    step: float = Query(1000, ge=0, le=all_bots_guard.MAX_AMOUNT),
    move: float = Query(0, ge=0, le=all_bots_guard.MAX_AMOUNT),
    day: str | None = Query(None, description="The day to chart (YYYY-MM-DD); default the last one"),
):
    """The trailing stop on the day's P&L played on past days (all_bots_guard.try_tsl): each day's P&L minute by minute
    with the stop that follows its best, against holding to the close, plus one day's lines for the chart. The bots'
    market days (Bots 1-4 added up, today included once logged) or one backtest run. Read-only: nothing is saved."""
    if source == "replay" and run is None:
        raise HTTPException(400, "Pick a backtest run.")
    _check_tsl(unit, sl, step, move)
    if unit == "PCT":
        cap = await asyncio.to_thread(all_bots_guard.capital)
        if cap <= 0:
            raise HTTPException(400, "No money is loaded in the practice wallet: use ₹ amounts, or load the wallet.")
        sl, step, move = (round(v * cap / 100.0, 2) for v in (sl, step, move))
    rule = all_bots_guard.make_tsl(sl, step, move)
    curves = await asyncio.to_thread(_guard_try_days, source, run, days)
    out = await asyncio.to_thread(all_bots_guard.try_tsl, curves, rule, day)
    return {"source": source, "run": run, "rule": dict(zip(("sl", "step", "move"), rule)), **out}


@app.get("/api/bots/guard/tsl-best")
async def all_bots_guard_tsl_best(
    source: Literal["market", "replay"] = "market",
    run: int | None = Query(None, ge=1, description="Backtest run id (source=replay)"),
    days: int = Query(30, ge=1, le=pnl_dashboard.MAX_DAYS, description="Market days to read (source=market)"),
    judge: Literal["MOST", "SAFEST", "BALANCED"] = "MOST",
):
    """Find the best numbers for the trailing stop on the day's P&L (all_bots_guard.best_tsl): many sets of the start,
    step and move played on the same past days as its chart, ranked by the most P&L, the best worst day or a
    balanced pick that beats holding in both halves of the days. In ₹. Read-only: nothing is saved or ordered."""
    if source == "replay" and run is None:
        raise HTTPException(400, "Pick a backtest run.")
    curves = await asyncio.to_thread(_guard_try_days, source, run, days)
    out = await asyncio.to_thread(all_bots_guard.best_tsl, curves, judge)
    return {"source": source, "run": run, **out}


@app.get("/api/bots/guard/try")
async def all_bots_guard_try(
    source: Literal["market", "replay"] = "market",
    run: int | None = Query(None, ge=1, description="Backtest run id (source=replay)"),
    days: int = Query(30, ge=5, le=pnl_dashboard.MAX_DAYS, description="Market days to read (source=market)"),
    mode: Literal["AUTO", "STEPS"] = "AUTO",
    start: float = Query(0, ge=0, le=all_bots_guard.MAX_AMOUNT),
    keep: float = Query(70, ge=0, le=99),
    start2: float = Query(0, ge=0, le=all_bots_guard.MAX_AMOUNT),
    keep2: float = Query(75, ge=0, le=99),
    stop: float = Query(0, ge=0, le=all_bots_guard.MAX_AMOUNT),
    auto_loss: bool = True,
    from_: str = Query("", alias="from", description="STEPS: the net closes nothing before HH:MM"),
    strong_at: str = Query("", description="STEPS: strong-start time HH:MM"),
    strong_rs: float = Query(0, ge=0, le=all_bots_guard.MAX_AMOUNT),
    strong_keep: float = Query(50, ge=1, le=99),
):
    """The profit safety net played on past days (all_bots_guard.try_days): each day's P&L curve, minute by minute,
    with the automatic numbers (each day sized from the days before it) or the numbers given, against holding to the
    close. The bots' market days (Bots 1-4 added up) or one backtest run. Read-only: nothing is saved or ordered."""
    if source == "replay" and run is None:
        raise HTTPException(400, "Pick a backtest run.")
    curves = await asyncio.to_thread(_guard_try_days, source, run, days)
    steps = None
    if mode == "STEPS":
        if start <= 0:
            raise HTTPException(400, "Set the profit that switches the net on.")
        steps = (start, max(0.0, keep), start2 if start2 > start else 0.0, max(0.0, keep2))
    extra = all_bots_guard.extra_from(from_, strong_at, strong_rs, strong_keep) if mode == "STEPS" else None
    out = await asyncio.to_thread(all_bots_guard.try_days, curves, mode == "AUTO", steps, stop, auto_loss, extra)
    return {"source": source, "run": run, "mode": mode, **out}


@app.get("/api/bots/guard/try-best")
async def all_bots_guard_try_best(
    source: Literal["market", "replay"] = "market",
    run: int | None = Query(None, ge=1, description="Backtest run id (source=replay)"),
    days: int = Query(30, ge=5, le=pnl_dashboard.MAX_DAYS, description="Market days to read (source=market)"),
    judge: Literal["MOST", "SAFEST", "BALANCED"] = "MOST",
):
    """Find the best numbers for the profit safety net (all_bots_guard.best_numbers): many sets of loss quit, start,
    keep % and a second step played on the same past days as "Try it", ranked by the most P&L, the best worst day or
    a balanced pick that beats holding in both halves of the days. Read-only: nothing is saved or ordered."""
    if source == "replay" and run is None:
        raise HTTPException(400, "Pick a backtest run.")
    curves = await asyncio.to_thread(_guard_try_days, source, run, days)
    out = await asyncio.to_thread(all_bots_guard.best_numbers, curves, judge)
    return {"source": source, "run": run, **out}


def _stock_net_days(source: str, runs: list[int], days: int) -> dict[str, list[dict]]:
    """Each stock's own P&L curve per past day (stock_net.stock_days): the given backtest runs, or the bots' market
    days (Bots 1-4 added up). A DB read: call it off the event loop."""
    if source == "replay":
        built = _dash_replay_days(runs, "gross", None, 0)
    else:
        built = _dash_market_days(["1", "2", "3", "4"], None, None, "gross", None, 0)
        kept = open_pnl_log.closed_days()
        built = [d for d in built if d["key"] in kept][-days:]
    return stock_net.stock_days(built, pnl_dashboard.GRID)


class RouterRun(BaseModel):
    decide_at: str = Field(default="09:45", pattern=r"^(09|1[0-4]):[0-5][0-9]$")
    basis: Literal["gross", "net"] = "gross"
    start: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


_router_state: dict = {"status": "IDLE", "result": None, "error": None, "at": None}
_router_lock = asyncio.Lock()


def _today_kinds(bots: dict, symbols: set[str], decide_at: str) -> dict[str, str]:
    """Today's kind of day for each armed stock, from the bots' own 1-minute candles, once the decision time passed."""
    at = strategy_router._time(decide_at)
    now = dt.datetime.now(IST)
    if now.time() < at:
        return {}
    out: dict[str, str] = {}
    for sym in symbols:
        tape = None
        for eng in bots.values():
            got = (getattr(eng, "_tapes", {}) or {}).get(sym)
            if got is not None and not got.empty:
                tape = got
                break
        if tape is None or "ts" not in tape.columns:
            continue
        midnight = int(dt.datetime.combine(now.date(), dt.time(0, 0), tzinfo=IST).timestamp())
        today = tape[tape["ts"] >= midnight]
        before = tape[tape["ts"] < midnight]
        if today.empty:
            continue
        prev = float(before["close"].iloc[-1]) if not before.empty else None
        out[sym] = strategy_router.day_kind(today, prev, at)[0]
    return out


async def _router_work(body: RouterRun) -> None:
    bots = _bots_by_number()
    configs, modes, armed = {}, {}, {}
    for number, eng in bots.items():
        try:
            cfg = await asyncio.to_thread(eng.load_config)
        except Exception:  # noqa: BLE001
            continue
        configs[number] = settings_snapshot(cfg)
        modes[number] = (cfg.trading_mode or "PAPER").upper()
        for sym in trade_names(cfg):
            armed.setdefault(sym.upper(), []).append(number)
    today = _today_kinds(bots, set(armed), body.decide_at)
    try:
        result = await asyncio.to_thread(
            strategy_router.run, body.decide_at, body.basis, body.start, body.end, configs, modes, armed, today,
        )
        _router_state.update(status="DONE", result=result, error=None, at=time.time())
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("sma.router").exception("strategy router failed")
        _router_state.update(status="FAILED", error=str(exc) or type(exc).__name__, at=time.time())


@app.get("/api/router")
async def router_get():
    """Stock-to-strategy router (strategy_router.py): the last report (the walk-forward check, each strategy, where each
    armed stock should go). Read-only: nothing is armed, moved or ordered."""
    return _router_state


@app.post("/api/router/run")
async def router_run(body: RouterRun):
    """Work the router out again from every saved backtest (in the background; poll GET /api/router)."""
    if _router_lock.locked():
        raise HTTPException(409, "The router is already working it out.")

    async def go():
        async with _router_lock:
            await _router_work(body)

    _router_state.update(status="RUNNING", error=None)
    asyncio.create_task(go())
    return _router_state


@app.get("/api/stock-net/best")
async def stock_net_best(
    source: Literal["market", "replay"] = "replay",
    runs: str = Query("", description="Backtest run ids, comma separated (source=replay); blank = the bot's latest runs"),
    last: int = Query(5, ge=1, le=20, description="With no runs named: the bot's latest finished runs to read"),
    days: int = Query(30, ge=5, le=pnl_dashboard.MAX_DAYS, description="Market days to read (source=market)"),
    bot: int = Query(1, ge=1, le=5, description="The bot whose armed stocks (and latest runs) are read"),
    scope: Literal["ARMED", "ALL"] = "ARMED",
    judge: Literal["MOST", "SAFEST", "BALANCED"] = "BALANCED",
):
    """Stock-wise safety net (stock_net.py): for each stock, the best loss quit / net start / keep % / exit time found
    on its own past P&L, against holding to the close. `scope` ARMED = the stocks armed on `bot` now, ALL = every stock
    in the records. Read-only: nothing is saved, armed or ordered."""
    ids: list[int] = []
    if source == "replay":
        try:
            ids = [int(x) for x in runs.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(400, "Run ids must be numbers, separated by commas.") from None
        if any(i < 1 for i in ids) or len(ids) > 20:
            raise HTTPException(400, "Name 1 to 20 backtest runs.")
        if not ids:
            logged = await asyncio.to_thread(open_pnl_log.replay_runs, min(bot, 4), 200)
            ids = [int(r["run_id"]) for r in logged][:last]
        if not ids:
            raise HTTPException(400, f"Bot {bot} has no backtest run with a P&L log yet. Run a backtest first, or read the market days.")
    mode = "PAPER"
    try:
        cfg = _bot_engine_for(bot).load_config()
        armed = [s.upper() for s in trade_names(cfg)]
        mode = (cfg.trading_mode or "PAPER").upper()
    except KeyError:
        armed = []
    if scope == "ARMED" and not armed:
        raise HTTPException(400, f"Bot {bot} has no armed stocks. Arm some, or read every stock in the records.")
    by_stock = await asyncio.to_thread(_stock_net_days, source, ids, days)
    out = await asyncio.to_thread(stock_net.analyze, by_stock, judge, armed if scope == "ARMED" else None)
    for row in out["rows"]:
        row["armed"] = row["symbol"] in armed
    return {"source": source, "runs": ids, "bot": bot, "mode": mode, "scope": scope, **out}


class PnlAlertSettings(BaseModel):
    profit: float = Field(ge=0, le=pnl_alerts.MAX_AMOUNT)
    loss: float = Field(ge=0, le=pnl_alerts.MAX_AMOUNT)
    telegram: bool = True
    call: bool = True
    basis: Literal["GROSS", "NET"] = "GROSS"


async def _pnl_alert_view() -> dict:
    bots = _all_bots()
    conf = pnl_alerts.settings(engine.load_config())
    net = conf["basis"] == "NET"
    closed = await asyncio.to_thread(all_bots_guard.closed_total, bots, net)
    now = engine._now()
    return {
        **conf,
        "total": round(closed + all_bots_guard.open_total(bots, net), 2),
        "sent": pnl_alerts.alerts.sent_today(now.date()),
    }


@app.get("/api/bots/pnl-alerts")
async def pnl_alerts_get():
    """The all-bots P&L alert levels, today's total on their basis and the levels already alerted today."""
    return await _pnl_alert_view()


@app.put("/api/bots/pnl-alerts")
async def pnl_alerts_put(body: PnlAlertSettings):
    """Save the all-bots P&L alert levels (₹, 0 = off) on bot 1's settings row. Alerts only, no trading."""
    with session_factory()() as db:
        row = db.get(BotConfig, 1)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        row.pnl_alert_profit = float(body.profit)
        row.pnl_alert_loss = float(body.loss)
        row.pnl_alert_telegram = bool(body.telegram)
        row.pnl_alert_call = bool(body.call)
        row.pnl_alert_basis = body.basis
        db.commit()
    engine.load_config()
    return await _pnl_alert_view()


@app.post("/api/bots/pnl-alerts/test")
async def pnl_alerts_test():
    """Send a test message and make a test call (any time) through the alert channels."""
    from app.services.alert_notifier import alert_notifier

    conf = pnl_alerts.settings(engine.load_config())
    text = "PalTra P&L alert test: this is how a profit / loss level alert will reach you."
    out = {}
    if conf["telegram"]:
        res = await alert_notifier.send(text)
        out["telegram"] = "sent" if res.ok else (res.skipped_reason or res.error or "not sent")
    if conf["call"]:
        res = await alert_notifier.place_call(text, test=True)
        out["call"] = "ringing" if res.ok else (res.skipped_reason or res.error or "not made")
    if not out:
        raise HTTPException(409, "Tick Telegram or Phone call first.")
    return out


class NewsEntrySettings(BaseModel):
    bot: int = Field(ge=0, le=5)  # 0 = off
    impact: Literal["LOW", "MEDIUM", "HIGH"] = "HIGH"
    scope: Literal["FNO", "ARMED"] = "FNO"
    max_age_min: int = Field(default=15, ge=1, le=news_entry.MAX_AGE_MIN)
    max_day: int = Field(default=5, ge=1, le=news_entry.MAX_DAY)
    confirm_live: bool = False


def _news_entry_view() -> dict:
    conf = news_entry.settings(engine.load_config())
    bot = conf["bot"]
    mode = None
    if bot:
        mode = (_bot_engine_for(bot).load_config().trading_mode or "PAPER").upper()
    return {**conf, "mode": mode, "recent": news_entry.recent[:20]}


@app.get("/api/bots/news-entry")
async def news_entry_get():
    """News entries: which bot enters at once on fresh news, how strong, and the latest decisions."""
    return _news_entry_view()


@app.put("/api/bots/news-entry")
async def news_entry_put(body: NewsEntrySettings):
    """Save the news-entry settings on bot 1's row. A LIVE bot needs `confirm_live`. No order is placed here."""
    if body.bot:
        if body.bot in EXTRA_BOTS:
            ensure_bot_config(body.bot)
        live = (_bot_engine_for(body.bot).load_config().trading_mode or "PAPER").upper() == "LIVE"
        if live and not body.confirm_live:
            raise HTTPException(409, f"Bot {body.bot} is LIVE: news entries would place real Groww orders. Confirm first.")
    with session_factory()() as db:
        row = db.get(BotConfig, 1)
        if row is None:
            raise HTTPException(500, "BotConfig missing")
        row.news_entry_bot = int(body.bot)
        row.news_entry_impact = body.impact
        row.news_entry_scope = body.scope
        row.news_entry_max_age_min = int(body.max_age_min)
        row.news_entry_max_day = int(body.max_day)
        db.commit()
    engine.load_config()
    return _news_entry_view()


def news_entry_active() -> bool:
    """True while a bot takes news entries (the desk's news watcher then reads NSE every minute)."""
    return bool(news_entry.settings(engine.load_config())["bot"])


async def news_entry_consider(symbol: str, item: dict, now) -> str | None:
    """A fresh scored headline from the desk's news watcher: enter on it if the settings allow."""
    conf = news_entry.settings(engine.load_config())
    if not conf["bot"]:
        return None
    eng = _bot_engine_for(conf["bot"]) if conf["bot"] == 1 or conf["bot"] in bot_engines else None
    return await news_entry.consider(symbol, item, engine.load_config(), eng, now)


class FastBotSettings(BaseModel):
    on: bool | None = None
    rule: Literal["MOVE", "SPEED", "EITHER"] | None = None
    pct: float | None = Field(None, ge=0.05, le=fast_bot.MAX_PCT)
    minutes: int | None = Field(None, ge=1, le=fast_bot.MAX_MINUTES)
    speed: float | None = Field(None, ge=0.01, le=fast_bot.MAX_SPEED)
    speed_minutes: int | None = Field(None, ge=1, le=fast_bot.MAX_MINUTES)
    sources: list[Literal[1, 2, 3, 4]] | None = None
    max_day: int | None = Field(None, ge=1, le=100)
    min_profit_pct: float | None = Field(None, ge=0, le=fast_bot.MAX_PCT)
    bot5_trades: int | None = Field(None, ge=0, le=fast_bot.MAX_BOT5_TRADES)
    # Bot 5's own entry checks (VWAP, volume, density, RSI, ADX, EMA, …) are read before the hand-off.
    entry_checks: bool | None = None
    # Keep the source trade and let Bot 5 open its own order next to it (the stock is armed on both bots).
    keep_trade: bool | None = None
    # Practice bots watch, a LIVE Bot 5 trades: a PAPER source trade may hand off to a LIVE Bot 5.
    paper_to_live: bool | None = None
    flip: bool | None = None
    confirm_live: bool = False


def _fast_bot_view() -> dict:
    from dataclasses import asdict

    target = bot_engines.get(fast_bot.TARGET_BOT)
    cfg = target.load_config() if target is not None else None
    return {
        **asdict(fast_bot.load()),
        "target_bot": fast_bot.TARGET_BOT,
        "target_mode": (getattr(cfg, "trading_mode", None) or "PAPER").upper(),
        "target_status": getattr(target, "status", None),
        "target_qty": int(getattr(cfg, "qty", 0) or 0),
        **fast_bot.watcher.snapshot(),
    }


@app.get("/api/bots/fast-mover")
async def fast_bot_get():
    """Fast-mover hand-off to Bot 5: settings, Bot 5's mode and today's hand-offs (fast_bot.py)."""
    return _fast_bot_view()


@app.put("/api/bots/fast-mover")
async def fast_bot_put(body: FastBotSettings):
    """Save the fast-mover hand-off settings. Turning it on while Bot 5 is LIVE needs `confirm_live`.

    No order is placed here; hand-offs happen in the watcher while NSE is open."""
    if body.on or body.paper_to_live:
        ensure_bot_config(fast_bot.TARGET_BOT)
        target = bot_engines[fast_bot.TARGET_BOT].load_config()
        if (target.trading_mode or "PAPER").upper() == "LIVE" and not body.confirm_live:
            raise HTTPException(
                409,
                f"Bot {fast_bot.TARGET_BOT} is LIVE: fast movers would place real Groww orders at its size. Confirm first.",
            )
    fast_bot.save(body.model_dump(exclude={"confirm_live"}, exclude_none=True))
    return _fast_bot_view()


@app.post("/api/bots/kill-all")
async def kill_all_bots():
    """Panic on every SMA bot at once (main desk and bots 2-4). The research desk is practice only."""
    bots = (engine, *bot_engines.values())
    # Every bot squares off at the same time (each kill is its own chain of Groww calls), not one after another.
    await asyncio.gather(*(eng.kill("Manual PANIC SQUARE-OFF (all bots)") for eng in bots), return_exceptions=True)
    return [{"bot": eng.bot_id, "bot_status": eng.status} for eng in bots]


@app.get("/api/bots/{bot}/state")
async def bot_state(bot: int):
    return await _state(_bot(bot))


@app.get("/api/bots/{bot}/chart")
async def bot_chart(bot: int, limit: int = 240, symbol: str | None = None, interval: int | None = None):
    return await _chart(_bot(bot), limit, symbol, interval)


@app.get("/api/bots/{bot}/history")
async def bot_history(bot: int, symbol: str, start: str, end: str, interval: int = 1, run_id: int | None = None):
    return await _history(_bot(bot), symbol, start, end, interval, run_id)


@app.get("/api/bots/{bot}/config")
async def bot_get_config(bot: int):
    return await _get_config(_bot(bot))


@app.put("/api/bots/{bot}/config")
async def bot_put_config(bot: int, body: ConfigUpdate):
    return await _put_config(_bot(bot), body)


@app.post("/api/bots/{bot}/config/reset")
async def bot_reset_config(bot: int, body: ResetBody):
    return await _reset_config(_bot(bot), body)


@app.get("/api/bots/{bot}/config/stock/{symbol}")
async def bot_get_stock_config(bot: int, symbol: str):
    return await _get_stock_config(_bot(bot), symbol)


@app.put("/api/bots/{bot}/config/stock/{symbol}")
async def bot_put_stock_config(bot: int, symbol: str, body: StockConfigUpdate):
    return await _put_stock_config(_bot(bot), symbol, body)


@app.delete("/api/bots/{bot}/config/stock/{symbol}")
async def bot_reset_stock_config(bot: int, symbol: str):
    return await _reset_stock_config(_bot(bot), symbol)


@app.post("/api/bots/{bot}/trade-symbols")
async def bot_set_trade_symbol(bot: int, body: TradeSymbolUpdate):
    return await _set_trade_symbol(_bot(bot), body)


@app.post("/api/bots/{bot}/mode")
async def bot_set_mode(bot: int, body: ModeUpdate):
    """PAPER is the default. LIVE needs confirm_live, a Groww session and stocks no other LIVE bot owns."""
    return await _set_mode(_bot(bot), body)


@app.post("/api/bots/{bot}/bot/start")
async def bot_start(bot: int):
    return await _start_bot(_bot(bot))


@app.post("/api/bots/{bot}/bot/pause")
async def bot_pause(bot: int):
    return await _pause_bot(_bot(bot))


@app.post("/api/bots/{bot}/bot/force")
async def bot_force(bot: int, body: ForceOrder):
    return await _force_order(_bot(bot), body)


@app.post("/api/bots/{bot}/bot/review/{review_id}/{action}")
async def bot_answer_review(bot: int, review_id: int, action: str):
    return await _answer_review(_bot(bot), review_id, action)


@app.post("/api/bots/{bot}/bot/close")
async def bot_close(bot: int, body: CloseOrder):
    return await _close_position(_bot(bot), body)


@app.post("/api/bots/{bot}/bot/reset-trades")
async def bot_reset_trades(bot: int):
    return await _reset_trades(_bot(bot))


@app.post("/api/bots/{bot}/bot/kill")
async def bot_kill(bot: int):
    return await _kill_bot(_bot(bot))
