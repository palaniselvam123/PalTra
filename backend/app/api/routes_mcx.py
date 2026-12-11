"""MCX practice desk routes (`/api/mcx/*`). Practice fills only: nothing here reaches Groww's or any broker's order API."""
from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.models.database import McxDeskConfig, McxPaperTrade, async_session
from app.services import mcx_desk as desk_mod
from app.services import mcx_market
from app.services import mcx_strategy as ms
from app.services.mcx_contracts import SPECS, parse_symbols
from app.services.mcx_desk import mcx_desk, trade_out

router = APIRouter(prefix="/api/mcx", tags=["mcx"])


@router.get("/state")
async def state():
    return await mcx_desk.snapshot()


@router.get("/chart")
async def chart(symbol: str):
    found = parse_symbols(symbol)
    if not found:
        raise HTTPException(400, f"Unknown commodity. Pick one of {', '.join(SPECS)}")
    return await mcx_desk.chart(found[0])


class ConfigBody(BaseModel):
    symbols: list[str] | str | None = None
    feed_pref: Literal["AUTO", "SIMULATED"] | None = None
    sim_any_hour: bool | None = None
    candle_minutes: int | None = None
    entry_rule: Literal["MA_CROSS", "SUPERTREND", "BREAKOUT"] | None = None
    ma_type: Literal["EMA", "SMA"] | None = None
    ma_fast: int | None = Field(None, ge=2, le=200)
    ma_slow: int | None = Field(None, ge=3, le=400)
    breakout_candles: int | None = Field(None, ge=5, le=200)
    st_period: int | None = Field(None, ge=2, le=100)
    st_mult: float | None = Field(None, ge=0.5, le=10)
    late_entry_candles: int | None = Field(None, ge=0, le=10)
    use_trend: bool | None = None
    trend_ma: int | None = Field(None, ge=5, le=400)
    use_adx: bool | None = None
    adx_min: float | None = Field(None, ge=5, le=60)
    use_vwap: bool | None = None
    use_st: bool | None = None
    use_htf: bool | None = None
    htf_minutes: int | None = None
    htf_ma: int | None = Field(None, ge=5, le=200)
    use_news_guard: bool | None = None
    news_guard_min: int | None = Field(None, ge=0, le=120)
    news_times: str | None = Field(None, max_length=60)
    allow_short: bool | None = None
    atr_period: int | None = Field(None, ge=2, le=100)
    atr_mult: float | None = Field(None, gt=0, le=10)
    target_r: float | None = Field(None, ge=0, le=20)
    breakeven_r: float | None = Field(None, ge=0, le=10)
    trail_start_r: float | None = Field(None, ge=0, le=20)
    trail_atr: float | None = Field(None, gt=0, le=10)
    exit_on_opposite: bool | None = None
    reverse_on_signal: bool | None = None
    size_mode: Literal["RISK", "FIXED"] | None = None
    risk_per_trade: float | None = Field(None, ge=100, le=10_000_000)
    fixed_lots: int | None = Field(None, ge=1, le=100)
    max_lots: int | None = Field(None, ge=1, le=500)
    capital: float | None = Field(None, ge=10_000, le=1_000_000_000)
    max_margin_pct: float | None = Field(None, ge=1, le=100)
    max_positions: int | None = Field(None, ge=1, le=20)
    max_trades_per_day: int | None = Field(None, ge=0, le=200)
    max_trades_per_symbol: int | None = Field(None, ge=0, le=100)
    daily_loss_limit: float | None = Field(None, ge=0, le=100_000_000)
    daily_profit_target: float | None = Field(None, ge=0, le=100_000_000)
    loss_streak_max: int | None = Field(None, ge=0, le=20)
    loss_streak_pause_min: int | None = Field(None, ge=0, le=600)
    entry_start: str | None = Field(None, pattern=r"^\d{2}:\d{2}$")
    entry_stop_before_min: int | None = Field(None, ge=0, le=600)
    square_off_before_min: int | None = Field(None, ge=0, le=120)
    roll_days: int | None = Field(None, ge=0, le=20)


def _check(cfg: McxDeskConfig) -> None:
    if cfg.candle_minutes not in ms.CANDLE_MINUTES:
        raise HTTPException(422, f"Candle size must be one of {ms.CANDLE_MINUTES} minutes")
    if cfg.ma_fast >= cfg.ma_slow:
        raise HTTPException(422, "The fast average must be shorter than the slow one")
    if cfg.htf_minutes not in ms.HTF_MINUTES:
        raise HTTPException(422, f"The higher timeframe must be one of {ms.HTF_MINUTES} minutes")
    if cfg.use_htf and (cfg.htf_minutes <= cfg.candle_minutes or cfg.htf_minutes % cfg.candle_minutes):
        raise HTTPException(422, "The higher-timeframe candle must be bigger than the trading candle and a whole number of them")
    start = mcx_market.parse_hhmm(cfg.entry_start, None)  # type: ignore[arg-type]
    if start is None or not (dt.time(9, 0) <= start <= dt.time(22, 0)):
        raise HTTPException(422, "Entries can start between 09:00 and 22:00 IST")
    if cfg.square_off_before_min > cfg.entry_stop_before_min:
        raise HTTPException(422, "New trades must stop before the square-off (stop entries at least as early as the square-off)")
    if cfg.breakeven_r and cfg.trail_start_r and cfg.trail_start_r < cfg.breakeven_r:
        raise HTTPException(422, "The trailing stop should start at or after the breakeven move")


@router.put("/config")
async def save_config(body: ConfigBody):
    patch = body.model_dump(exclude_none=True)
    if "symbols" in patch:
        names = parse_symbols(patch["symbols"])
        if not names:
            raise HTTPException(422, f"Pick at least one commodity: {', '.join(SPECS)}")
        patch["symbols"] = ",".join(names)
    if "news_times" in patch:
        times = set()
        for part in patch["news_times"].replace(";", ",").replace(" ", ",").split(","):
            if not part.strip():
                continue
            t = mcx_market.parse_hhmm(part.strip(), None)  # type: ignore[arg-type]
            if t is None:
                raise HTTPException(422, f"{part.strip()!r} is not a time: type New York times like 08:30, 10:00")
            times.add(t.strftime("%H:%M"))
        patch["news_times"] = ",".join(sorted(times)[:6])
    async with async_session() as session:
        cfg = await session.get(McxDeskConfig, 1) or McxDeskConfig(id=1)
        session.add(cfg)
        await session.flush()
        for key, value in patch.items():
            setattr(cfg, key, value)
        _check(cfg)
        await session.commit()
        await session.refresh(cfg)
        return desk_mod.config_out(cfg)


class RunBody(BaseModel):
    running: bool


@router.post("/run")
async def run(body: RunBody):
    async with async_session() as session:
        cfg = await session.get(McxDeskConfig, 1) or McxDeskConfig(id=1)
        session.add(cfg)
        cfg.running = body.running
        await session.commit()
    mcx_desk.note("Desk started (practice money)" if body.running
                  else "Desk stopped: no new entries; open trades keep their stop, target and square-off")
    return {"running": body.running}


@router.post("/trades/{trade_id}/close")
async def close_trade(trade_id: int):
    try:
        row = await mcx_desk.close_trade(trade_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if row is None:
        raise HTTPException(404, "No open trade with that id")
    return trade_out(row)


@router.post("/close-all")
async def close_all():
    """Stop the desk and close every open practice trade at the last price."""
    async with async_session() as session:
        cfg = await session.get(McxDeskConfig, 1)
        if cfg is not None:
            cfg.running = False
            await session.commit()
    closed = await mcx_desk.close_all("KILL_SWITCH")
    mcx_desk.note(f"Close all: desk stopped, {closed} trade(s) closed", "WARN")
    return {"closed": closed}


@router.get("/trades")
async def trades(limit: int = 300):
    async with async_session() as session:
        rows = list((await session.scalars(
            select(McxPaperTrade).order_by(McxPaperTrade.id.desc()).limit(max(1, min(limit, 2000)))
        )).all())
    return {"trades": [trade_out(r) for r in rows]}


class BacktestBody(BaseModel):
    days: int = Field(10, ge=1, le=30)
    symbols: list[str] | None = None


@router.post("/backtest")
async def backtest(body: BacktestBody):
    """The saved settings played over past days. Read-only: candles are read, nothing is ordered."""
    try:
        return await mcx_desk.backtest(body.days, body.symbols)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(504, "Groww took too long to send the past candles. Try fewer days.") from exc
