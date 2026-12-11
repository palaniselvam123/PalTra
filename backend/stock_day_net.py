"""Per-stock day net and day loss (owner's request: the stock-wise safety net card measured a stock's whole day, while
"Use on this stock" saved per-trade settings, so the bot closed one trade and then traded the stock again).

Per bot and per stock, PAPER and LIVE, replays too; off by default. A stock's day P&L = its trades closed today in
this book plus its open trade, before charges (the card's arithmetic, `stock_net.py` / `all_bots_guard.try_days`).

* **Day net** (`stock_day_net` on, `stock_day_net_start` ₹, `stock_day_net_keep` %, optional second step
  `stock_day_net_start2` ₹ / `stock_day_net_keep2` %): once the stock's day P&L has reached the start, the net is the
  keep % of its best day P&L since (`all_bots_guard.trail_floor`, the same rule); the day P&L at or under the net
  closes the stock (`STOCK_DAY_NET`).
* **Day loss** (`stock_day_loss` ₹, 0 = off): the day P&L at or under −that closes the stock (`STOCK_DAY_LOSS`).

Either way the stock takes **no new entry for the rest of the day** on that bot (`StrategyEngine._stock_day_hit`, next to
the per-stock trade cap). Judged on every price for a held stock (`StrategyEngine._watch_stock_day`, LIVE stop
cancelled first through `_exit_now`) and on the closed total before each entry. The best is kept in memory per day; a
restart starts it again from the closed trades.
"""
from __future__ import annotations

from all_bots_guard import trail_floor

NET_REASON = "STOCK_DAY_NET"
LOSS_REASON = "STOCK_DAY_LOSS"
MAX_RS = 10_000_000.0


def _rs(value) -> float:
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return min(MAX_RS, v) if v > 0 else 0.0


def _pct(value, default: float) -> float:
    try:
        v = float(value if value is not None else default)
    except (TypeError, ValueError):
        return default
    return min(100.0, max(1.0, v))


def rule(cfg) -> tuple[float, float, float, float] | None:
    """(start, keep %, start2, keep2 %) of the day net, or None when it is off."""
    if not bool(getattr(cfg, "stock_day_net", False)):
        return None
    start = _rs(getattr(cfg, "stock_day_net_start", 0))
    if start <= 0:
        return None
    start2 = _rs(getattr(cfg, "stock_day_net_start2", 0))
    return (start, _pct(getattr(cfg, "stock_day_net_keep", 70), 70.0),
            start2 if start2 > start else 0.0, _pct(getattr(cfg, "stock_day_net_keep2", 75), 75.0))


def loss(cfg) -> float:
    """The stock's day loss in ₹ that stops it for the day; 0 = off."""
    return _rs(getattr(cfg, "stock_day_loss", 0))


def on(cfg) -> bool:
    return rule(cfg) is not None or loss(cfg) > 0


def verdict(day_pnl: float, best: float, cfg) -> tuple[str, float] | None:
    """(reason, level) when the stock's day P&L `day_pnl` (best so far `best`) closes it for the day, else None."""
    limit = loss(cfg)
    if limit > 0 and day_pnl <= -limit:
        return LOSS_REASON, -limit
    floor = trail_floor(best, rule(cfg))
    if floor is not None and day_pnl <= floor:
        return NET_REASON, floor
    return None


def words(symbol: str, reason: str, day_pnl: float, best: float, level: float) -> str:
    if reason == LOSS_REASON:
        return f"{symbol} day loss ₹{-day_pnl:,.0f} reached its limit ₹{-level:,.0f}: done for today"
    return (f"{symbol} day P&L fell to ₹{day_pnl:,.0f} from its best ₹{best:,.0f} (net ₹{level:,.0f}): "
            "profit kept, done for today")
