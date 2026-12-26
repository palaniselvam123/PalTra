"""Scalp monitor API: rank the streaming stocks for scalping, and optionally
send a Telegram when one becomes scalp-ready.

Watch only. Nothing in this module places, changes or cancels an order.
"""
from __future__ import annotations

import asyncio
import datetime as dt

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

import groww_pressure
import server_role
from app import state
from app.core.market_clock import IST, ist_now, is_market_open
from app.services import delivery, index_lists
from app.services.active_stocks import SORTS, active_scanner
from app.services.alert_notifier import alert_notifier
from app.services.backfill import ensure_backfilled
from app.services.candle_store import candle_store
from app.services.market_data import DataSource, market_data
from app.services.scalp_monitor import (
    DEFAULT_MAX_SPREAD_PCT,
    DEFAULT_MIN_ATR_PCT,
    DEFAULT_MIN_VALUE_CR,
    ScalpRow,
    alert_text,
    score_row,
)

router = APIRouter(prefix="/api/scalp", tags=["scalp"])

BARS = 240                  # four hours of 1-minute candles is plenty for ATR / VWAP
BACKFILL_RETRY_SEC = 600    # one Groww history call per stock per 10 minutes at most
ALERT_EVERY_SEC = 60


class _Monitor:
    """Backfill throttle and the optional alert loop. Memory only: alerts are
    off again after a restart, which is the safe default for a new process."""

    def __init__(self) -> None:
        self.backfill_tried: dict[str, dt.datetime] = {}
        self.notes: dict[str, str] = {}
        self._backfill_task: asyncio.Task | None = None
        self.alerts_enabled = False
        self.alert_min_score = 60.0
        self.alert_cooldown_min = 30
        self.last_sent: dict[str, dt.datetime] = {}
        self.last_alert_run: str | None = None
        self.last_alert_error: str | None = None
        self._alert_task: asyncio.Task | None = None

    def rows(
        self,
        min_atr_pct: float = DEFAULT_MIN_ATR_PCT,
        max_spread_pct: float = DEFAULT_MAX_SPREAD_PCT,
        min_value_cr: float = DEFAULT_MIN_VALUE_CR,
    ) -> list[ScalpRow]:
        source = market_data.source.value
        out = []
        for symbol in list(market_data.symbols):
            bars = candle_store.get(symbol, "1m", source, limit=BARS)
            out.append(
                score_row(
                    symbol,
                    bars,
                    state.latest_quotes.get(symbol),
                    min_atr_pct=min_atr_pct,
                    max_spread_pct=max_spread_pct,
                    min_value_cr=min_value_cr,
                )
            )
        out.sort(key=lambda r: (r.ready, r.score), reverse=True)
        return out

    def backfill_soon(self) -> None:
        """Fill thin 1-minute history from Groww in the background (LIVE only).

        Never awaited by a request: a page refresh must not wait on dozens of
        broker calls.
        """
        if market_data.source is not DataSource.LIVE:
            return
        if self._backfill_task is not None and not self._backfill_task.done():
            return
        now = ist_now()
        due = [
            s
            for s in list(market_data.symbols)
            if (now - self.backfill_tried.get(s, now - dt.timedelta(days=1))).total_seconds() >= BACKFILL_RETRY_SEC
        ]
        if not due:
            return

        async def _run() -> None:
            for symbol in due:
                self.backfill_tried[symbol] = ist_now()
                await groww_pressure.wait_for_bots()  # bots first on Groww's rate limit
                note = await ensure_backfilled(symbol, "1m")
                if note:
                    self.notes[symbol] = note
                else:
                    self.notes.pop(symbol, None)
                await asyncio.sleep(0.2)  # gentle on Groww's rate limits

        self._backfill_task = asyncio.create_task(_run())

    # ---- alerts ---------------------------------------------------------

    def due_alerts(self, rows: list[ScalpRow]) -> list[ScalpRow]:
        now = ist_now()
        out = []
        for row in rows:
            if not row.ready or row.score < self.alert_min_score:
                continue
            last = self.last_sent.get(row.symbol)
            if last is not None and (now - last).total_seconds() < self.alert_cooldown_min * 60:
                continue
            out.append(row)
        return out

    async def alert_once(self) -> list[str]:
        self.last_alert_run = ist_now().isoformat()
        # Simulated prices are invented, and a closed market is frozen: neither
        # is worth a phone buzz.
        if market_data.source is not DataSource.LIVE or not is_market_open() or scans_paused():
            return []
        sent = []
        for row in self.due_alerts(self.rows()):
            result = await alert_notifier.send(alert_text(row))
            if result.ok:
                self.last_sent[row.symbol] = ist_now()
                sent.append(row.symbol)
                self.last_alert_error = None
            else:
                self.last_alert_error = result.error or result.skipped_reason or "not delivered"
                # Still back off, so a broken channel is not retried every minute.
                self.last_sent[row.symbol] = ist_now()
        return sent

    def set_alerts(self, enabled: bool, min_score: float, cooldown_min: int) -> None:
        self.alert_min_score = min_score
        self.alert_cooldown_min = cooldown_min
        self.alerts_enabled = enabled
        if enabled and (self._alert_task is None or self._alert_task.done()):
            self._alert_task = asyncio.create_task(self._alert_loop())
        if not enabled and self._alert_task is not None:
            self._alert_task.cancel()
            self._alert_task = None

    async def _alert_loop(self) -> None:
        while self.alerts_enabled:
            try:
                await self.alert_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_alert_error = f"{type(exc).__name__}: {exc}"
            await asyncio.sleep(ALERT_EVERY_SEC)

    def alert_status(self) -> dict:
        return {
            "enabled": self.alerts_enabled,
            "min_score": self.alert_min_score,
            "cooldown_minutes": self.alert_cooldown_min,
            "last_run": self.last_alert_run,
            "last_error": self.last_alert_error,
            "sent_today": sorted(
                s for s, t in self.last_sent.items() if t.date() == ist_now().date()
            ),
        }


monitor = _Monitor()


@router.get("/monitor")
async def scalp_monitor(
    min_atr_pct: float = Query(DEFAULT_MIN_ATR_PCT, ge=0, le=5),
    max_spread_pct: float = Query(DEFAULT_MAX_SPREAD_PCT, ge=0, le=5),
    min_value_cr: float = Query(DEFAULT_MIN_VALUE_CR, ge=0, le=100000),
    only_ready: bool = Query(False),
    top: int = Query(50, ge=1, le=500),
):
    if scans_paused():
        # Paused from the Scalp page: no scoring and no Groww history calls.
        health = market_data.health()
        return {
            "as_of": ist_now().isoformat(),
            "source": market_data.source.value,
            "market_open": health.market_open,
            "universe": 0,
            "ready": 0,
            "settings": {"min_atr_pct": min_atr_pct, "max_spread_pct": max_spread_pct, "min_value_cr": min_value_cr},
            "rows": [],
            "notes": [],
            "alerts": monitor.alert_status(),
            "paused": True,
        }
    monitor.backfill_soon()
    rows = monitor.rows(min_atr_pct, max_spread_pct, min_value_cr)
    shown = [r for r in rows if r.ready] if only_ready else rows
    health = market_data.health()
    return {
        "as_of": ist_now().isoformat(),
        "source": market_data.source.value,
        "market_open": health.market_open,
        "universe": len(rows),
        "ready": sum(1 for r in rows if r.ready),
        "settings": {
            "min_atr_pct": min_atr_pct,
            "max_spread_pct": max_spread_pct,
            "min_value_cr": min_value_cr,
        },
        "rows": [r.as_dict() for r in shown[:top]],
        "notes": sorted(set(monitor.notes.values()))[:4],
        "alerts": monitor.alert_status(),
        "paused": False,
    }


class AlertSettings(BaseModel):
    enabled: bool
    min_score: float = Field(60.0, ge=0, le=100)
    cooldown_minutes: int = Field(30, ge=1, le=600)


@router.post("/alerts")
async def scalp_alerts(body: AlertSettings):
    """Turn the Telegram scalp watch on or off. Watch only, never orders."""
    monitor.set_alerts(body.enabled, body.min_score, body.cooldown_minutes)
    return monitor.alert_status()


@router.get("/alerts/preview")
async def scalp_alerts_preview():
    """The messages the next alert pass would send, without sending them."""
    rows = monitor.due_alerts(monitor.rows())
    return {"messages": [{"symbol": r.symbol, "message": alert_text(r)} for r in rows]}


# ---- most active stocks on NSE ----------------------------------------------


def _groww_session():
    from app.services.groww_funds import scan_client

    return scan_client()


_history_tasks: set = set()


def _save_active(snap: dict) -> None:
    """Keep a most-active pass here, and on the backtest server also in the desk's history (worker thread)."""
    import backtest_server
    import scan_history

    scan_history.save("active", snap, {"source": "scan"})
    backtest_server.push_scan("active", snap, {"source": "scan"})


def keep_active_scan(snapshot: dict) -> None:
    """Save a finished most-active pass to the scan history, off the event loop. Never raises."""
    import scan_history

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    snap = {**snapshot, "total": snapshot.get("universe"), "finished_at": snapshot.get("as_of")}
    task = loop.create_task(asyncio.to_thread(_save_active, snap))
    _history_tasks.add(task)
    task.add_done_callback(_history_tasks.discard)
    task = loop.create_task(_pressure_alert(snapshot))
    _history_tasks.add(task)
    task.add_done_callback(_history_tasks.discard)


async def _pressure_alert(snapshot: dict) -> None:
    """Buyer / seller Telegram for a finished most-active pass (scalp_alerts.py). Alerts only; never raises."""
    try:
        import scalp_alerts
        from app.services.alert_notifier import alert_notifier

        await scalp_alerts.after_active_scan(snapshot, alert_notifier.send_quiet)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("scalp").exception("buyer / seller alert failed")
    try:
        # Auto-arm (auto_arm.py) on the same thresholds; PAPER bots only.
        from app.sma_host import load_terminal

        mod = load_terminal()
        if mod is not None and hasattr(mod, "pressure_note"):
            # The bots' buyers / sellers fade exit reads these shares (pressure_exit.py).
            mod.pressure_note(snapshot)
        if mod is not None and hasattr(mod, "auto_arm_after"):
            await mod.auto_arm_after("pressure", snapshot)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("scalp").exception("auto-arm after the most-active scan failed")


@router.get("/active/history")
async def most_active_history(day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    """The days with saved most-active scans, and one day's scans (the latest day when none is given). Read-only."""
    import scan_history

    days = await asyncio.to_thread(scan_history.days, "active")
    pick = day or (days[0]["day"] if days else None)
    runs = await asyncio.to_thread(scan_history.runs, pick, "active") if pick else []
    return {"days": days, "day": pick, "runs": runs, "keep_days": scan_history.keep_days()}


@router.get("/active/study")
async def most_active_study(
    days: int = Query(20, ge=1, le=60),
    times: str = Query("10:00,11:00,12:00,13:00,14:00"),
    top: int = Query(10, ge=3, le=50),
):
    """Which Most active column finds the trend (active_study.py): from the saved scans of the last `days` days, at each
    check time, each column's strongest `top` bullish / bearish stocks against the rest, an hour later and at the close.
    Read-only: the saved scans only, no Groww call."""
    import active_study

    try:
        picked = active_study.clean_times(times.split(","))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return await asyncio.to_thread(active_study.run, days, picked, top)


@router.get("/active/pressure-test")
async def most_active_pressure_test(
    days: int = Query(20, ge=1, le=60),
    pct: float = Query(75, ge=55, le=95),
    gap_min: int = Query(30, ge=5, le=240),
):
    """Buyers / sellers test (pressure_study.py): each time buyers or sellers reached `pct` % of the waiting orders in a
    saved Most active scan, what the real price did 5 / 15 / 30 / 60 minutes later and at the close, against what any
    stock does anyway. Read-only: the saved scans only, no Groww call."""
    import pressure_study

    return await asyncio.to_thread(pressure_study.run, days, pct, gap_min)


@router.get("/active/pressure-day")
async def most_active_pressure_day(
    days: int = Query(20, ge=1, le=60),
    pct: float = Query(75, ge=50, le=99),
    move_pct: float = Query(0.5, ge=0.05, le=20),
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """Every stock that reached `pct` % buyers / sellers in a day's saved Most active scans (pressure_study.reached):
    when it first did, and whether the real price then moved `move_pct` % its way. One `day`, or the last `days`.
    Read-only: the saved scans only, no Groww call."""
    import pressure_study

    return await asyncio.to_thread(pressure_study.reached, days, pct, move_pct, day)


@router.get("/one-sided")
async def one_sided_live(
    heavy: float = Query(90, ge=55, le=100),
    near: float = Query(2, ge=0.1, le=20),
):
    """One-sided stocks now (one_sided.py): from the Most active scan's last pass, the stocks locked at or near a
    circuit, with only buyers / sellers waiting, or with one side holding at least `heavy` % of the waiting
    quantity. Read-only: no Groww call of its own, no order."""
    import one_sided
    import one_way

    rows = [r.as_dict() for r in active_scanner.rows]
    scan_day = active_scanner.as_of.astimezone(IST).date().isoformat() if active_scanner.as_of else None
    closed = bool(scan_day and await asyncio.to_thread(one_way.is_holiday, scan_day))
    return {
        "closed_day": closed,  # a holiday's leftover order books all look one-sided: nothing to show
        "as_of": active_scanner.as_of.astimezone(IST).isoformat() if active_scanner.as_of else None,
        "scanned": len(rows),
        "running": active_scanner.running,
        "error": active_scanner.error,
        "with_circuit": sum(1 for r in rows if r.get("upper_circuit")),
        "rows": [] if closed else one_sided.live(rows, heavy, near),
        "connected": _groww_session() is not None,
        "paused": scans_paused(),
        "market_open": is_market_open(),
        "auto": active_scanner.auto_view(),
    }


@router.get("/one-sided/past")
async def one_sided_past(
    days: int = Query(10, ge=1, le=60),
    heavy: float = Query(90, ge=55, le=100),
    near: float = Query(2, ge=0.1, le=20),
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """Past one-sided stocks (one_sided.past): from the saved Most active scans, when each stock went one-sided, the
    strongest group, how long, and what the price did after (30 / 60 minutes, the day's close, the next day).
    Read-only: the saved scans only, no Groww call."""
    import one_sided

    return await asyncio.to_thread(one_sided.past, days, heavy, near, day)


@router.get("/one-way")
async def one_way_live(
    min_move: float = Query(1.5, ge=0.1, le=20),
    max_back: float = Query(33, ge=0, le=100),
):
    """Stocks whose price has gone one way so far today (one_way.live), from today's saved Most active scans.
    Read-only: no Groww call, no order."""
    import one_way

    out = await asyncio.to_thread(one_way.live, None, min_move, max_back)
    return {**out, "running": active_scanner.running, "error": active_scanner.error,
            "connected": _groww_session() is not None, "market_open": is_market_open(),
            "auto": active_scanner.auto_view()}


@router.get("/one-way/past")
async def one_way_past(
    days: int = Query(10, ge=1, le=60),
    min_move: float = Query(1.5, ge=0.1, le=20),
    max_back: float = Query(33, ge=0, le=100),
    day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    """Stocks whose price went one way all day on past days (one_way.past), and the next day. Read-only."""
    import one_way

    return await asyncio.to_thread(one_way.past, days, min_move, max_back, day)


@router.get("/active/history/{run_id}")
async def most_active_history_run(run_id: int):
    """One saved most-active scan with every row as it was ranked then. Read-only."""
    import scan_history

    run = await asyncio.to_thread(scan_history.get, run_id)
    if run is None or run.get("kind") != "active":
        raise HTTPException(404, "No such saved scan.")
    return run


@router.get("/active")
async def most_active(
    sort: str = Query("value"),
    top: int = Query(40, ge=1, le=250),
    bias: str | None = Query(None),
    min_value_cr: float = Query(0.0, ge=0, le=100000),
):
    """The F&O stocks ranked by where traders are: ₹ traded, volume vs usual,
    buy/sell quantity. From the last scan; market data only."""
    if sort not in SORTS:
        raise HTTPException(400, f"sort must be one of {', '.join(SORTS)}")
    out = active_scanner.snapshot(sort=sort, top=top, bias=(bias or "").upper() or None, min_value_cr=min_value_cr)
    out["connected"] = _groww_session() is not None
    out["paused"] = scans_paused()
    out["market_open"] = is_market_open()
    out["auto"] = active_scanner.auto_view()
    return out


class ActiveAutoBody(BaseModel):
    on: bool | None = None
    every_min: int | None = None
    # Executed buy % (active_stocks.flow_read): on/off, the window in minutes (0 = since 09:15), how many stocks.
    flow_on: bool | None = None
    flow_minutes: int | None = None
    flow_top: int | None = Field(default=None, ge=10, le=250)


@router.put("/active/auto")
async def most_active_auto(body: ActiveAutoBody):
    """The auto scan's switch and interval, saved on the server (no browser needed). Market data only."""
    try:
        active_scanner.set_auto(on=body.on, every_min=body.every_min, flow_on=body.flow_on,
                                flow_minutes=body.flow_minutes, flow_top=body.flow_top)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, f"Could not save the auto scan setting: {exc}") from exc
    return active_scanner.auto_view()


UNIVERSE_LISTS = ("fno", *index_lists.INDEXES)


@router.get("/universe")
async def fno_universe(lists: str = Query("fno", description="Comma list: fno, nifty50, nifty100, niftybank")):
    """The stock names for scans on the SMA terminal (it downloads the candles itself).

    `lists` picks the lists to join: the F&O stocks (the most-active scan's list, the default)
    and / or NSE index constituents. Each list's count and error are given; `error` is set
    only when nothing could be loaded."""
    picked = [k.strip().lower() for k in lists.split(",") if k.strip()] or ["fno"]
    unknown = [k for k in picked if k not in UNIVERSE_LISTS]
    if unknown:
        raise HTTPException(400, f"Unknown list(s): {', '.join(unknown)}. Use {', '.join(UNIVERSE_LISTS)}.")
    symbols: list[str] = []
    counts: dict[str, int] = {}
    errors: dict[str, str] = {}
    for key in dict.fromkeys(picked):
        if key == "fno":
            names = active_scanner.universe_symbols()
            if not names:
                errors[key] = active_scanner.error or "The F&O stock list is empty."
        else:
            try:
                names = await asyncio.to_thread(index_lists.members, key)
            except Exception as exc:  # noqa: BLE001 - one list failing leaves the others
                names = []
                errors[key] = str(exc)
        counts[key] = len(names)
        symbols.extend(n for n in names if n not in symbols)
    error = "; ".join(errors.values()) if not symbols else None
    return {"symbols": symbols, "error": error, "counts": counts, "errors": errors}


@router.get("/delivery")
async def delivery_report(
    symbols: str = Query("", description="Comma list of NSE symbols; blank = every EQ stock in the file"),
    days: int = Query(5, ge=1, le=delivery.MAX_DAYS),
):
    """Delivery % per stock from NSE's end-of-day file (the latest published session) and its average over the
    sessions before it. Read-only; one download per day, kept next to the desk's database."""
    names = [s.strip().upper() for s in symbols.split(",") if s.strip()][:1000]
    return await asyncio.to_thread(delivery.report, names or None, days)


@router.post("/active/scan")
async def most_active_scan():
    """Start a scan now (at most once a minute). Returns at once; the page polls."""
    if scans_paused():
        raise HTTPException(409, "Scans are paused. Resume them at the top of the Scalp page.")
    client = _groww_session()
    if client is None:
        raise HTTPException(428, "Connect Groww in Settings (Connect Live Data) to scan NSE.")
    if not active_scanner.can_scan_now():
        raise HTTPException(429, "A scan ran less than a minute ago or is still running.")
    # Kept on the scanner so the task is not garbage-collected mid-scan.
    active_scanner.manual_task = asyncio.create_task(active_scanner.scan(client))
    return {"started": True}


# ---- after-close orders (close_orders.py) ------------------------------------------------------------------


class CloseScanBody(BaseModel):
    symbols: list[str] = Field(..., min_length=1, max_length=250)


def _keep_close_scan(view: dict) -> None:
    """Save a finished after-close pass to the scan history (kind closebook), off the event loop. Never raises."""
    import scan_history

    snap = {**view, "total": view.get("total"), "finished_at": view.get("as_of")}
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(asyncio.to_thread(scan_history.save, "closebook", snap, {"source": "scan", "day": view.get("day")}))
    _history_tasks.add(task)
    task.add_done_callback(_history_tasks.discard)


def _close_scanner():
    from app.services.close_orders import close_scanner

    if close_scanner.on_done is None:
        close_scanner.on_done = _keep_close_scan
    return close_scanner


@router.get("/close-orders")
async def close_orders():
    """The last after-close orders pass (close_orders.py): orders waiting, the last hour, delivery, F&O open interest
    and short selling per stock, with a verdict (real demand / short sellers buying back / mixed / quiet). Read-only."""
    return _close_scanner().view()


@router.post("/close-orders/scan")
async def close_orders_scan(body: CloseScanBody):
    """Start an after-close orders pass on these stocks (at most 250). Returns at once; the page polls. Read-only."""
    scanner = _close_scanner()
    if scans_paused():
        raise HTTPException(409, "Scans are paused. Resume them at the top of the Scalp page.")
    if scanner.running:
        raise HTTPException(429, "A pass is still running.")
    client = _groww_session()
    if client is None:
        raise HTTPException(428, "Connect Groww in Settings (Connect Live Data) to read the order book.")
    try:
        from app.services.instruments import instrument_master

        fno = set(instrument_master.fno_stocks())
    except Exception:  # noqa: BLE001 - only the F&O label is lost
        fno = set()
    scanner.task = asyncio.create_task(scanner.scan(client, body.symbols, fno))
    return {"started": True, "stocks": min(len(body.symbols), 250)}


@router.post("/close-orders/stop")
async def close_orders_stop():
    return {"stopped": _close_scanner().stop()}


@router.get("/close-orders/history")
async def close_orders_history(day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    """The days with saved after-close passes, and one day's passes (the latest day when none is given)."""
    import scan_history

    days = await asyncio.to_thread(scan_history.days, "closebook")
    pick = day or (days[0]["day"] if days else None)
    runs = await asyncio.to_thread(scan_history.runs, pick, "closebook") if pick else []
    return {"days": days, "day": pick, "runs": runs}


@router.get("/close-orders/history/{run_id}")
async def close_orders_saved(run_id: int):
    import scan_history

    run = await asyncio.to_thread(scan_history.get, run_id)
    if not run or run.get("kind") != "closebook":
        raise HTTPException(404, "No such saved pass.")
    return run


@router.post("/active/stop")
async def stop_active_scan():
    """Stop the Most active pass that is running (the card's Stop). The last finished scan stays."""
    return {"stopped": active_scanner.stop_pass()}


# ---- pause every Scalp scan ------------------------------------------------------------------


def scans_paused() -> bool:
    # SCANS=off (the scans moved to the scanner server) keeps them paused for good.
    return active_scanner.paused or not server_role.scans_enabled()


class PauseBody(BaseModel):
    paused: bool


@router.get("/pause")
async def scan_pause_status():
    return {"paused": scans_paused(), "scans_off": not server_role.scans_enabled()}


@router.post("/pause")
async def scan_pause(body: PauseBody):
    """Pause (or resume) the desk's Scalp page work: the monitor's scoring and Groww history
    fill, its alerts, and the most-active scan (background and manual). Memory only: a restart
    resumes. The SMA terminal's Cross / Trend quality scans have their own switch
    (`PUT /api/scans/pause` on the terminal); the page sets both. Read-only, no order path."""
    if not body.paused and not server_role.scans_enabled():
        raise HTTPException(409, server_role.SCANS_OFF_TEXT)
    active_scanner.paused = bool(body.paused)
    if body.paused:
        for task in (active_scanner.manual_task, monitor._backfill_task):  # noqa: SLF001
            if task is not None and not task.done():
                task.cancel()
    return {"paused": scans_paused()}
