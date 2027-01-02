"""Backtest settings, apart from the live ones (owner's request: a quantity, stop or strategy changed for a backtest and
forgotten on the live bot cost real money; Settings gets a Live tab and a Backtest tab for each bot, the same form, with
copy both ways).

Each bot 1-5 can have a **Backtest copy** of its settings: a `BotConfig` row of its own (`row_id`: 10 + the bot, so
11-15). It is made the first time the Backtest tab is opened, as a copy of the bot's live settings (`ensure`), so a
backtest plays the same as before until something is changed there.

While it exists every backtest of that bot reads it (`overlay`): the replay engine each pass (`ReplayEngine.
load_config`), the run's saved snapshot at the start (`apply`), the Bot 2 / Bot 3 / Bot 5 settings a hand-off plays, and
the walk-forward search's starting settings. Only the strategy fields and each stock's own settings come from it:
the Trade list, its sources, the chart stock, PAPER / LIVE, the name and the all-bots rows (`KEEP_LIVE`) always come
from the live row, so a backtest still plays the stocks armed on the bot, and a LIVE bot is still refused.

Nothing here touches the live bots: a live engine never reads rows 11-15, and no order path reads them. `remove` drops
the copy, after which backtests read the live settings again.
"""
from __future__ import annotations

import threading
import time

BASE = 10
BOTS = (1, 2, 3, 4, 5)
#: Read from the live row whatever the copy says (COPY_SKIP minus each stock's own settings; checked by a test).
KEEP_LIVE = frozenset({
    "id", "symbol", "trade_symbols", "trade_sources", "trading_mode", "bot_name",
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
#: A replay reads the copy on every pass; it is read again at most this often (a Save applies within it).
CACHE_SEC = 1.0

_cache: dict[tuple[str, int], tuple[float, dict | None]] = {}
_lock = threading.Lock()


def row_id(bot: int) -> int:
    return BASE + int(bot)


def live_id(bot: int) -> int:
    return 1 if int(bot) == 1 else int(bot) + 1


def is_bot(bot) -> bool:
    try:
        return int(bot) in BOTS
    except (TypeError, ValueError):
        return False


def _key(bot: int) -> tuple[str, int]:
    """Per database: a test (or a server moved to another file) never reads another database's copy."""
    import os

    return (os.environ.get("SMA_DATABASE_URL", ""), int(bot))


def _forget(bot: int) -> None:
    with _lock:
        _cache.pop(_key(bot), None)


def copy_row(bot: int) -> dict | None:
    """The Backtest copy as saved ({column: value}), or None when the bot has none. Cached CACHE_SEC."""
    if not is_bot(bot):
        return None
    bot = int(bot)
    now = time.monotonic()
    key = _key(bot)
    with _lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] < CACHE_SEC:
            return dict(hit[1]) if hit[1] is not None else None
    from strategy_engine import config_row

    try:
        data = config_row(row_id(bot))
    except RuntimeError:
        data = None
    with _lock:
        _cache[key] = (now, data)
    return dict(data) if data is not None else None


def exists(bot: int) -> bool:
    return copy_row(bot) is not None


def overlay(bot, live: dict) -> dict:
    """`live` (a live row's {column: value}) with the Backtest copy's strategy fields and stock settings on top. The
    live row unchanged when the bot has no copy."""
    data = copy_row(bot)
    if data is None:
        return live
    out = dict(live)
    for name, value in data.items():
        if name not in KEEP_LIVE and name in out:
            out[name] = value
    return out


def apply(cfg, bot):
    """A live BotConfig `cfg` turned into what a backtest of `bot` plays (a new object; `cfg` is not changed)."""
    if not is_bot(bot) or not exists(bot):
        return cfg
    from strategy_engine import config_from, config_values

    return config_from(overlay(bot, config_values(cfg)))


def ensure(bot: int) -> bool:
    """Make the Backtest copy from the live settings when there is none. True when it was made now."""
    if not is_bot(bot):
        raise ValueError(f"Bot {bot} has no backtest settings")
    from database import session_factory
    from models import BotConfig

    bot = int(bot)
    if bot != 1:
        from bots import ensure_bot_config

        ensure_bot_config(bot)
    with session_factory()() as db:
        if db.get(BotConfig, row_id(bot)) is not None:
            return False
        live = db.get(BotConfig, live_id(bot))
        if live is None:
            raise RuntimeError("BotConfig missing — init_db() was not called")
        data = {col.name: getattr(live, col.name) for col in BotConfig.__table__.columns if col.name != "id"}
        # Its own Trade list is never read (KEEP_LIVE); empty keeps the arm log and every armed-stock reader off it.
        data.update(id=row_id(bot), trading_mode="PAPER", trade_symbols="", trade_sources="{}", auto_start=False)
        db.add(BotConfig(**data))
        db.commit()
    _forget(bot)
    return True


def remove(bot: int) -> bool:
    """Drop the Backtest copy; backtests read the live settings again. True when there was one."""
    from database import session_factory
    from models import BotConfig

    if not is_bot(bot):
        return False
    with session_factory()() as db:
        row = db.get(BotConfig, row_id(int(bot)))
        if row is None:
            return False
        db.delete(row)
        db.commit()
    _forget(int(bot))
    return True


def touched(bot: int) -> None:
    """Call after the copy was saved through the ORM, so the next replay pass reads it at once."""
    _forget(int(bot))


def _values(data: dict | None) -> dict:
    return {k: v for k, v in (data or {}).items() if k not in KEEP_LIVE}


def differences(bot: int, fields: set[str]) -> dict:
    """What differs between the live settings and the Backtest copy: the shared `fields` and each stock's own
    settings. Empty lists when there is no copy."""
    import json

    from strategy_engine import config_row

    copy = copy_row(bot)
    if copy is None:
        return {"exists": False, "fields": [], "stocks": []}
    live = config_row(live_id(bot))
    out = []
    for name in sorted(fields):
        if name in KEEP_LIVE or name == "stock_settings" or name not in live or name not in copy:
            continue
        if live[name] != copy[name]:
            out.append({"field": name, "live": live[name], "backtest": copy[name]})

    def own(data):
        try:
            value = json.loads(data.get("stock_settings") or "{}")
        except (TypeError, ValueError):
            value = {}
        return value if isinstance(value, dict) else {}

    a, b = own(live), own(copy)
    stocks = []
    for symbol in sorted(set(a) | set(b)):
        sa, sb = a.get(symbol) or {}, b.get(symbol) or {}
        for name in sorted(set(sa) | set(sb)):
            if sa.get(name) != sb.get(name):
                stocks.append({"symbol": symbol, "field": name, "live": sa.get(name), "backtest": sb.get(name)})
    return {"exists": True, "fields": out, "stocks": stocks}
