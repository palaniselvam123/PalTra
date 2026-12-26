from __future__ import annotations

import asyncio
import datetime as dt
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import state
from app.api import (
    routes_ai,
    routes_auth,
    routes_bot,
    routes_chat,
    routes_chart,
    routes_course,
    routes_instruments,
    routes_manual,
    routes_marketdata,
    routes_mcp,
    routes_news,
    routes_results,
    routes_watchlist,
    routes_orders,
    routes_reports,
    routes_scanner,
    routes_movers,
    routes_link,
    routes_mcx,
    routes_options,
    routes_us,
    routes_scalp,
    routes_research,
    routes_scanner_engine,
    routes_ws,
)
from app.core.config import get_settings
from app.core.desk_lock import install_desk_lock
from app.core.market_clock import ist_now
from app.models.database import init_db
from app.services.broadcaster import broadcaster
from app.services.candle_store import candle_store
from app.services import manual_desk
from app.services.market_data import market_data
from app.services.scanner_worker import scanner_worker
from app.services.strategy_runner import strategy_runner
from app.services.trade_ledger import close_and_settle, restore_open_positions
from app.services import watchlist

settings = get_settings()


async def _tick_feed_loop() -> None:
    """Supervises whichever market data source is active. A source switch
    bumps `market_data.generation`, which breaks the inner loop so the new
    feed is picked up without restarting the server.
    """
    while True:
        feed = market_data.active_feed()
        generation = market_data.generation
        # Captured alongside `generation`, for the same reason: flipping the
        # data source sets market_data.source immediately, but this loop keeps
        # yielding from the OLD feed until the generation check breaks it. A
        # tick read from the simulated generator must never be filed as live
        # data — that mislabels a synthetic price as a real one.
        feed_source = market_data.source.value
        try:
            async for tick in feed.stream():
                state.latest_quotes[tick.symbol] = {
                    "ltp": tick.ltp,
                    "bid": tick.bid,
                    "ask": tick.ask,
                    "volume": tick.volume,
                }
                market_data.note_tick(tick)
                await broadcaster.publish("tick", tick.__dict__)

                # Bracket enforcement runs on every tick, bot on or off.
                await strategy_runner.monitor_tick(tick.symbol, tick.ltp)
                # Tick-driven entry for the gainers strategy; self-throttled,
                # so this is a cheap comparison on most ticks.
                await strategy_runner.maybe_scan_gainers()
                await manual_desk.monitor_tick(tick.symbol, tick.ltp)

                # Chart history is kept separately from the strategy's single
                # configured interval, and is fed whether or not the bot runs.
                candle_store.on_tick(tick.symbol, tick.ltp, tick.volume, feed_source)

                completed = strategy_runner.candles.on_tick(tick.symbol, tick.ltp, tick.volume)
                if completed is not None:
                    await strategy_runner.on_candle_close(completed)

                if market_data.generation != generation:
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            market_data.error = str(exc)
            await broadcaster.publish("log", {"level": "ERROR", "message": f"Market data feed error: {exc}"})
            await asyncio.sleep(3)


async def _feed_health_loop() -> None:
    while True:
        await broadcaster.publish("feed_health", _health_payload())
        await asyncio.sleep(5)


def _health_payload() -> dict:
    h = market_data.health()
    return {
        "source": h.source,
        "session": h.session,
        "market_open": h.market_open,
        "connected": h.connected,
        "stale": h.stale,
        "error": h.error,
        "symbols": h.symbols,
        "poll_interval_sec": h.poll_interval_sec,
        "last_tick_at": h.last_tick_at.isoformat() if h.last_tick_at else None,
    }


async def _square_off_scheduler_loop() -> None:
    """Polls every 15s; at/after the configured cut-off (default 15:30 IST,
    the NSE close) it force-closes every open paper position and blocks new
    entries for the rest of the day via the risk manager's own time check.

    The poll is deliberately tighter than the old once-a-minute: with the
    cut-off sitting on the closing bell, a 60s sleep could square off a full
    minute after the market had already stopped ticking.
    """
    already_squared_off_date: dt.date | None = None
    while True:
        # Always IST: the risk manager's own cut-off check uses IST, and a host
        # running in another timezone must not square off at a different hour
        # than the gate that blocks new entries.
        now = ist_now()
        cutoff = state.risk_manager.config.square_off_time_ist
        if now.time() >= cutoff and already_squared_off_date != now.date():
            for symbol in list(state.paper_engine.positions.keys()):
                await close_and_settle(symbol, f"{cutoff.strftime('%H:%M')} IST HARD CUT-OFF")
            for symbol in list(state.manual_engine.positions.keys()):
                await close_and_settle(
                    symbol, f"{cutoff.strftime('%H:%M')} IST HARD CUT-OFF", account=state.ACCOUNT_MANUAL
                )
            if strategy_runner.enabled:
                await strategy_runner.stop()
            already_squared_off_date = now.date()
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()

    from app.services.risk_store import load_into_manager

    if await load_into_manager():
        cap = state.risk_manager.config.account_capital
        await broadcaster.publish(
            "log",
            {
                "level": "INFO",
                "message": (
                    f"Restored saved risk settings — virtual capital ₹{cap:,.0f}, "
                    f"daily loss {state.risk_manager.config.daily_max_loss_pct:g}%, "
                    f"max {state.risk_manager.config.max_trades_per_day} trades/day."
                ),
            },
        )

    # A stored Groww token is good until end of day, so a restart should not
    # cost the user their live session.
    try:
        restored = await routes_auth.restore_broker_sessions()
    except Exception as exc:  # noqa: BLE001
        restored = []
        await broadcaster.publish(
            "log", {"level": "WARN", "message": f"Could not restore broker session: {exc}"}
        )
    if restored:
        await broadcaster.publish(
            "log",
            {
                "level": "INFO",
                "message": f"Restored saved {', '.join(restored)} session from its stored token — "
                "switch the data source to LIVE NSE to use it.",
            },
        )

    # Open positions must come back with their brackets, or a restart leaves
    # unprotected risk on the book and an OPEN row nothing can ever close.
    reopened, voided = await restore_open_positions()
    if reopened:
        await broadcaster.publish(
            "log",
            {
                "level": "WARN",
                "message": f"Restored {len(reopened)} open position(s) from the ledger: "
                f"{', '.join(reopened)}. Stop-loss and target are being enforced again.",
            },
        )
    if voided:
        await broadcaster.publish(
            "log",
            {
                "level": "WARN",
                "message": f"Voided {len(voided)} position(s) opened against a price series that did "
                f"not survive the restart ({', '.join(voided)}). They are marked CANCELLED at zero P&L "
                "rather than closed against unrelated prices.",
            },
        )

    # Symbols the user searched for and added beyond the bot's fixed 20-name
    # universe. Restored before the tick loop starts so the feed is streaming
    # the full watchlist from its first tick, not just the core symbols.
    watchlist_restored = await watchlist.restore()
    if watchlist_restored:
        await broadcaster.publish(
            "log",
            {
                "level": "INFO",
                "message": f"Restored {len(watchlist_restored)} watchlist symbol(s): "
                f"{', '.join(watchlist_restored)}.",
            },
        )

    # The recorder copies the minute bars the tick loop already produces onto
    # disk. Started with the app because a morning that was not recorded cannot
    # be recovered later — there is no backfill for "what was it at 11:00".
    from app.services.market_recorder import market_recorder
    import server_role

    if not server_role.is_backtest():
        await market_recorder.start()

    # Warm the instrument master in the background so the first search doesn't
    # hit the 7 s CSV download + parse on the event loop.
    import asyncio as _asyncio
    from app.services.instruments import instrument_master
    _asyncio.create_task(_asyncio.to_thread(instrument_master.ensure_loaded))

    sma_task = None
    try:
        from app.sma_host import boot_terminal, rewrite_terminal_bundle

        rewrite_terminal_bundle()
        sma_task = boot_terminal()
    except Exception as exc:  # noqa: BLE001
        print("sma terminal unavailable", exc)

    # A restart used to boot the simulator, then refuse NSE because the open
    # WIPRO practice position was still on the book. That position was filled
    # on NSE prices, so the desk should come back on NSE when Groww is connected.
    if "groww" in restored:
        from app.services.groww_funds import groww_client
        from app.services.market_data import switch_is_safe

        client = groww_client()
        if client is not None:
            try:
                feeds = await routes_marketdata._open_position_feeds()
                if all(switch_is_safe(feed, "live") for feed in feeds.values()):
                    await market_data.use_live(client)
                    await broadcaster.publish(
                        "log",
                        {
                            "level": "INFO",
                            "message": "Market data source → LIVE Groww quotes. "
                            "Orders stay on the practice book until you confirm Send orders to Groww.",
                        },
                    )
            except Exception as exc:  # noqa: BLE001
                await broadcaster.publish(
                    "log",
                    {"level": "WARN", "message": f"Could not resume NSE quotes after restart: {exc}"},
                )

    # The backtest server runs replays only: no ORB price feed, bot or square-off loops there.
    loops = [] if server_role.is_backtest() else [
        asyncio.create_task(_tick_feed_loop()),
        asyncio.create_task(_square_off_scheduler_loop()),
        asyncio.create_task(_feed_health_loop()),
    ]
    # Most-active scan: one Groww quote per F&O stock every few minutes while
    # the market is open and Groww is connected. Market data only.
    from app.core.market_clock import is_market_open
    from app.services.active_stocks import active_scanner
    from app.services.groww_funds import scan_client as _groww_session

    import server_role
    from app.api.routes_scalp import keep_active_scan

    # Every finished pass goes to the scan history (the card's History view).
    active_scanner.on_done = keep_active_scan
    if server_role.scans_enabled():
        # The auto scan (on by default on the desk and scanner, off on the backtest server; the card's switch).
        active_scanner.start_background(_groww_session)
        if server_role.is_backtest():
            import backtest_server

            # While the auto scan is on in market hours, the backtest machine stays awake for it.
            backtest_server.add_busy_check(
                lambda: active_scanner.auto_settings.on and not active_scanner.paused and is_market_open()
            )
    else:
        # SCANS=off: the Scalp scans run on the scanner server; this desk keeps them paused.
        active_scanner.paused = True
    # Groww's token ends at 06:00 IST: log in again by itself each morning with the saved keys (every server, each
    # with its own keys; never orders).
    from app.services.auto_login import auto_login

    auto_login.start()
    # What's new: the features of this build that this server had not seen go live with this start (display only).
    try:
        from pathlib import Path as _Path

        import server_role as _role
        from app.services import deploy_log

        deploy_log.note_boot(
            [_Path("/app/static"), _Path(__file__).resolve().parent.parent / "static"], _role.app_version()
        )
    except Exception:  # noqa: BLE001 - a note only
        import logging as _logging

        _logging.getLogger(__name__).exception("deploy log failed")
    # News alerts for the bots' armed and held stocks (information only, never trades).
    from app.services.news_impact import news_watcher

    if server_role.is_desk():
        news_watcher.start()
    # US practice desk (practice fills only; Alpaca prices or the simulator). Desk only.
    from app.services.us_desk import us_desk

    if server_role.is_desk():
        us_desk.start()
    # MCX practice desk (practice fills only; Groww's MCX prices or the simulator). Desk only.
    from app.services.mcx_desk import mcx_desk

    if server_role.is_desk():
        mcx_desk.start()
    await broadcaster.publish("log", {"level": "INFO", "message": "Backend started in PAPER TRADING mode."})
    yield
    if scanner_worker.running:
        await scanner_worker.stop()
    # The scanner and backtest servers have no live bots to report: their deploys must not ring the owner.
    if server_role.is_desk():
        try:
            from sma_terminal_main import announce_shutdown_all

            await announce_shutdown_all()
        except Exception:  # noqa: BLE001
            pass
    try:
        from app.sma_host import stop_terminal

        stop_terminal()
    except Exception:  # noqa: BLE001
        pass
    if sma_task is not None:
        sma_task.cancel()
    active_scanner.stop_background()
    news_watcher.stop()
    us_desk.stop()
    mcx_desk.stop()
    for task in loops:
        task.cancel()


app = FastAPI(title="Intraday ORB Trading Bot", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.frontend_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(routes_auth.router)
app.include_router(routes_orders.router)
app.include_router(routes_bot.router)
app.include_router(routes_marketdata.router)
app.include_router(routes_scanner.router)
app.include_router(routes_reports.router)
app.include_router(routes_ai.router)
app.include_router(routes_chat.router)
app.include_router(routes_manual.router)
app.include_router(routes_instruments.router)
app.include_router(routes_watchlist.router)
app.include_router(routes_chart.router)
app.include_router(routes_course.router)
app.include_router(routes_scanner_engine.router)
app.include_router(routes_movers.router)
app.include_router(routes_scalp.router)
app.include_router(routes_options.router)
app.include_router(routes_news.router)
app.include_router(routes_results.router)
app.include_router(routes_us.router)
app.include_router(routes_mcx.router)
app.include_router(routes_link.router)
app.include_router(routes_mcp.router)
# Optional routers that are not in this repository. Skipping a missing module
# keeps a run working.
for _extra in ("routes_volatility", "routes_order_book"):
    try:
        _mod = __import__(f"app.api.{_extra}", fromlist=["router"])
        app.include_router(_mod.router)
    except Exception as exc:  # noqa: BLE001
        print(_extra, "skipped", exc)
app.include_router(routes_research.router)
app.include_router(routes_ws.router)
install_desk_lock(app)




async def _backtest_activity(request, call_next):
    """Backtest server only: a page request keeps it from stopping itself (backtest_server.py)."""
    from backtest_server import note_request

    note_request(request.url.path)
    return await call_next(request)


def _install_backtest_activity() -> None:
    import server_role

    if server_role.is_backtest():
        app.middleware("http")(_backtest_activity)


_install_backtest_activity()

try:
    from app.sma_host import mount_terminal

    mount_terminal(app)
except Exception as exc:  # noqa: BLE001
    print("sma mount skipped", exc)


@app.get("/api/health")
async def health():
    return {"status": "ok", "mode": state.mode}


@app.get("/api/health/deep")
async def health_deep():
    """For an outside watcher: 200 when the loop is beating and every bot has ticked lately, else 503.

    Public (no sign-in) and read-only: it reports no money, stocks or mode.
    """
    from fastapi.responses import JSONResponse

    from app.sma_host import load_terminal

    mod = load_terminal()
    if mod is None or not hasattr(mod, "deep_health"):
        body = {"ok": False, "reasons": ["The SMA terminal is not loaded."], "bots": []}
        return JSONResponse(body, status_code=503)
    body, ok = mod.deep_health()
    return JSONResponse(body, status_code=200 if ok else 503)


def _mount_exported_ui() -> None:
    """Serve the Next.js static export at `/` when the image includes it.

    Registered last so `/api/*` and `/sma` keep their own routes. `html=True`
    serves each folder's `index.html`.
    """
    from pathlib import Path

    from fastapi.staticfiles import StaticFiles

    class NoStoreStatic(StaticFiles):
        async def get_response(self, path: str, scope):
            response = await super().get_response(path, scope)
            response.headers["Cache-Control"] = "no-store"
            return response

    candidates = (
        Path("/app/static"),
        Path(__file__).resolve().parent.parent / "static",
    )
    for directory in candidates:
        if (directory / "index.html").is_file():
            app.mount("/", NoStoreStatic(directory=str(directory), html=True), name="ui")
            return


_mount_exported_ui()
