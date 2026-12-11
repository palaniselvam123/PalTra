"""Backtest of the MCX desk's rules on past 1-minute candles (Groww's, or simulated ones without a Groww login).
Arithmetic only: nothing is ordered or armed.

It uses the live desk's own functions (`mcx_strategy`): candles of `candle_minutes`, the rules at each candle's close
(`decide`), the guards (`guard`: entry hours, the news guard, the loss-streak pause, the trade caps), the size
(`lots_for` within the capital limit), the stop and target on every 1-minute bar (`hit`, then `advance`, so a stop moved
inside a minute counts from the next minute), the square-off before the close and the day's loss limit / profit target.
An entry fills at the open of the first minute after its signal candle closed (the live desk fills at the price just
after the close).

What it cannot know: real fills (slippage), Groww's real margin and charges (both estimates here), and the contract
months: it reads the contract the desk trades today, so before that contract's roll its prices were the next month's
(thinner trading).
"""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.services import mcx_strategy as ms
from app.services.mcx_market import IST

MAX_DAYS = 30
WARMUP_DAYS = 4
MAX_TRADES_OUT = 500


def snapshot(cfg) -> SimpleNamespace:
    """A plain copy of the settings (safe to read in a worker thread)."""
    from app.services.mcx_desk import CONFIG_FIELDS

    return SimpleNamespace(**{k: getattr(cfg, k) for k in CONFIG_FIELDS})


def _guard_kind(text: str) -> str:
    low = text.lower()
    if low.startswith("news guard"):
        return "news"
    if "entries start" in low or "no new trades after" in low:
        return "hours"
    if "in a row" in low:
        return "pause"
    if "stopped for the day" in low:
        return "day_limit"
    if "trades today" in low or "trades on" in low or "trades open" in low:
        return "caps"
    if "margin" in low or "risks" in low or "lot" in low:
        return "size"
    if "atr" in low:
        return "atr"
    return "other"


def run(cfg, tapes: dict[str, pd.DataFrame], specs: dict[str, tuple[int, float, float]], *, start_ts: float) -> dict:
    """Play the rules over `tapes` (1-minute bars per commodity). `specs`: symbol → (lot multiplier, tick, margin %).
    Candles before `start_ts` only warm the indicators up."""
    minutes = cfg.candle_minutes if cfg.candle_minutes in ms.CANDLE_MINUTES else 15
    books: dict[str, dict] = {}
    for s, tape in tapes.items():
        if tape is None or tape.empty or s not in specs:
            continue
        candles = ms.resample(tape, minutes)
        last_end = int(tape["ts"].iloc[-1]) + 60
        candles = candles[candles["ts"] + minutes * 60 <= last_end].reset_index(drop=True)
        c = ms.Cols(ms.enrich(candles, cfg, base=tape))
        books[s] = {
            "ts": tape["ts"].to_numpy(dtype="int64"), "o": tape["open"].to_numpy(dtype="float64"),
            "h": tape["high"].to_numpy(dtype="float64"), "l": tape["low"].to_numpy(dtype="float64"),
            "c": tape["close"].to_numpy(dtype="float64"), "j": 0, "cols": c,
            "ends": (c.ts + minutes * 60).astype("int64") if c.n else np.array([], dtype="int64"), "k": 0,
            "pending": None, "pos": None, "day": None, "last": None,
        }
    trades: list[dict] = []
    refused_checks: dict[str, int] = {}
    refused_guards: dict[str, int] = {}
    signals = 0
    day_state: dict = {"day": None, "closed": [], "count": 0, "per_symbol": {}, "halted": None}
    timeline = np.unique(np.concatenate([b["ts"] for b in books.values()])) if books else np.array([], dtype="int64")

    def close(s: str, price: float, reason: str, t: int) -> None:
        b = books[s]
        pos = b["pos"]
        if pos is None:
            return
        multiplier, tick, _ = specs[s]
        price = ms.round_tick(price, tick)
        units = multiplier * pos["lots"]
        sign = 1 if pos["direction"] == "LONG" else -1
        pnl = round(sign * (price - pos["entry_price"]) * units, 2)
        charges = ms.charges(pos["direction"], pos["entry_price"], price, units)
        trade = {
            "symbol": s, "direction": pos["direction"], "lots": pos["lots"], "entry_price": pos["entry_price"],
            "exit_price": price, "entry_at": pos["at"], "exit_at": int(t), "reason": reason, "entry_reason": pos["why"],
            "pnl": pnl, "charges": charges, "net": round(pnl - charges, 2),
            "r": ms.r_multiple(pos["direction"], pos["entry_price"], price, pos["risk"]),
            "day": dt.datetime.fromtimestamp(int(t), IST).date().isoformat(),
            "stop_stage": pos["stop_stage"],
        }
        trades.append(trade)
        day_state["closed"].append((dt.datetime.fromtimestamp(int(t), IST), trade["net"]))
        b["pos"] = None

    def margin_used() -> float:
        return sum(b["pos"]["margin"] for b in books.values() if b["pos"] is not None)

    def evaluate(s: str, k: int, fill: float, t: int, when: dt.datetime) -> None:
        nonlocal signals
        b = books[s]
        c = b["cols"]
        pos = b["pos"]
        out = ms.decide(c, k, cfg, pos["direction"] if pos else None, b["pending"])
        b["pending"] = out["pending"]
        if out["signal"]:
            signals += 1
        if out["signal"] and not out["side"]:  # a fresh signal the checks refused
            for x in out["checks"]:
                if not x["ok"]:
                    refused_checks[x["key"]] = refused_checks.get(x["key"], 0) + 1
        if out["close"] and pos is not None:
            close(s, fill, "OPPOSITE_SIGNAL", t)
        if not out["side"] or b["pos"] is not None:
            return
        multiplier, tick, margin_pct = specs[s]
        block = ms.guard(
            cfg, s, when, session=True, trades_today=day_state["count"],
            symbol_trades=day_state["per_symbol"].get(s, 0),
            open_count=sum(1 for x in books.values() if x["pos"] is not None),
            halted=day_state["halted"], paused_until=ms.pause_until(cfg, day_state["closed"]),
        )
        levels = None
        lots, lots_note = 0, None
        price = ms.round_tick(fill, tick)
        if block is None:
            atr = c.atr[k]
            levels = ms.initial_levels(out["side"], price, None if np.isnan(atr) else float(atr), cfg, tick)
            if levels is None:
                block = "the ATR is not formed yet"
        if block is None:
            free = cfg.capital * cfg.max_margin_pct / 100.0 - margin_used()
            lots, lots_note = ms.lots_for(cfg, price, levels[2], multiplier, margin_pct, free)
            if lots < 1:
                block = lots_note or "no lots"
        if block is not None:
            refused_guards[_guard_kind(block)] = refused_guards.get(_guard_kind(block), 0) + 1
            b["pending"] = out["if_blocked"]
            return
        stop, target, risk = levels
        units = multiplier * lots
        b["pos"] = {
            "direction": out["side"], "entry_price": price, "stop_price": stop, "target_price": target,
            "stop_stage": "INITIAL", "risk": risk, "atr": float(c.atr[k]), "best_price": price, "lots": lots,
            "cost_unit": ms.charges(out["side"], price, price, units) / units,
            "margin": ms.margin_for(price, multiplier, lots, margin_pct), "at": int(t),
            "why": ("LATE_" if out.get("late") else "") + cfg.entry_rule,
        }
        day_state["count"] += 1
        day_state["per_symbol"][s] = day_state["per_symbol"].get(s, 0) + 1

    for t in timeline:
        t = int(t)
        when = dt.datetime.fromtimestamp(t, IST)
        day = when.date()
        if day_state["day"] != day:
            day_state.update(day=day, closed=[], count=0, per_symbol={}, halted=None)
        square = ms.square_off_at(day, cfg)
        for s, b in books.items():
            j = b["j"]
            if j >= len(b["ts"]) or b["ts"][j] != t:
                continue
            b["j"] = j + 1
            o, h, low, cl = b["o"][j], b["h"][j], b["l"][j], b["c"][j]
            if b["day"] != day:
                b["pending"] = None
                if b["pos"] is not None and b["last"] is not None:
                    close(s, b["last"][1], "DAY_END", b["last"][0])
                b["day"] = day
            if b["pos"] is not None and when >= square:
                close(s, o, "SQUARE_OFF", t)
            c = b["cols"]
            while b["k"] < c.n and b["ends"][b["k"]] <= t:
                k = b["k"]
                b["k"] = k + 1
                if c.ts[k] >= start_ts and when < square:
                    evaluate(s, k, o, t, when)
            pos = b["pos"]
            if pos is not None:
                got = ms.hit(pos, o, h, low)
                if got:
                    close(s, got[1], got[0], t)
                else:
                    ms.advance(pos, h, low, cfg, specs[s][1])
            b["last"] = (t, cl)
        if not day_state["halted"] and (cfg.daily_loss_limit or cfg.daily_profit_target):
            open_pnl = 0.0
            for s, b in books.items():
                pos = b["pos"]
                if pos is not None and b["last"] is not None:
                    sign = 1 if pos["direction"] == "LONG" else -1
                    open_pnl += sign * (b["last"][1] - pos["entry_price"]) * specs[s][0] * pos["lots"]
            net = sum(n for _, n in day_state["closed"]) + open_pnl
            reason = None
            if cfg.daily_loss_limit and net <= -abs(cfg.daily_loss_limit):
                reason = "DAY_LOSS_LIMIT"
            elif cfg.daily_profit_target and net >= cfg.daily_profit_target:
                reason = "DAY_TARGET"
            if reason:
                for s, b in books.items():
                    if b["pos"] is not None and b["last"] is not None:
                        close(s, b["last"][1], reason, t)
                day_state["halted"] = "Stopped for the day: " + ("loss limit" if reason == "DAY_LOSS_LIMIT" else "profit target")
    for s, b in books.items():
        if b["pos"] is not None and b["last"] is not None:
            close(s, b["last"][1], "END_OF_TEST", b["last"][0])
    return summarize(trades, signals, refused_checks, refused_guards, minutes, list(books))


def summarize(trades: list[dict], signals: int, refused_checks: dict, refused_guards: dict, minutes: int,
              symbols: list[str]) -> dict:
    trades = sorted(trades, key=lambda x: x["exit_at"])
    nets = [t["net"] for t in trades]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n <= 0]
    rs = [t["r"] for t in trades if t["r"] is not None]
    equity, peak, drop, running = [], 0.0, 0.0, 0.0
    for t in trades:
        running += t["net"]
        peak = max(peak, running)
        drop = max(drop, peak - running)
        equity.append({"time": t["exit_at"] + ms.IST_OFFSET, "net": round(running, 2)})
    by_day: dict[str, dict] = {}
    by_symbol: dict[str, dict] = {}
    by_reason: dict[str, dict] = {}
    for t in trades:
        for key, table in ((t["day"], by_day), (t["symbol"], by_symbol), (t["reason"], by_reason)):
            row = table.setdefault(key, {"trades": 0, "wins": 0, "net": 0.0, "r": []})
            row["trades"] += 1
            row["wins"] += 1 if t["net"] > 0 else 0
            row["net"] += t["net"]
            if t["r"] is not None:
                row["r"].append(t["r"])

    def rows(table: dict, name: str) -> list[dict]:
        return [
            {name: k, "trades": v["trades"], "wins": v["wins"], "win_rate": round(100 * v["wins"] / v["trades"], 1),
             "net": round(v["net"], 2), "avg_r": round(sum(v["r"]) / len(v["r"]), 2) if v["r"] else None}
            for k, v in table.items()
        ]

    days = rows(by_day, "day")
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    return {
        "candle_minutes": minutes,
        "symbols": symbols,
        "totals": {
            "trades": len(trades),
            "signals": signals,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(100 * len(wins) / len(trades), 1) if trades else None,
            "gross": round(sum(t["pnl"] for t in trades), 2),
            "charges": round(sum(t["charges"] for t in trades), 2),
            "net": round(sum(nets), 2),
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
            "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
            "avg_win": round(gross_win / len(wins), 2) if wins else None,
            "avg_loss": round(-gross_loss / len(losses), 2) if losses else None,
            "best": max(nets) if nets else None,
            "worst": min(nets) if nets else None,
            "max_drawdown": round(drop, 2),
            "days_traded": len(days),
            "green_days": sum(1 for d in days if d["net"] > 0),
            "red_days": sum(1 for d in days if d["net"] < 0),
        },
        "by_day": sorted(days, key=lambda d: d["day"]),
        "by_symbol": sorted(rows(by_symbol, "symbol"), key=lambda d: -d["net"]),
        "by_reason": sorted(rows(by_reason, "reason"), key=lambda d: -d["trades"]),
        "refused": {"checks": refused_checks, "guards": refused_guards},
        "equity": equity,
        "trades": [{**t, "entry_at": t["entry_at"] + ms.IST_OFFSET, "exit_at": t["exit_at"] + ms.IST_OFFSET}
                   for t in trades[-MAX_TRADES_OUT:]],
    }


def weekdays_back(today: dt.date, n: int) -> list[dt.date]:
    """The last `n` weekdays up to and including `today` (a weekend `today` is not one)."""
    out: list[dt.date] = []
    day = today
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day -= dt.timedelta(days=1)
    return sorted(out)
