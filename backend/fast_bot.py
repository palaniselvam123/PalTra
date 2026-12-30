"""Fast-mover hand-off (fast_bot.py): a held stock that starts running moves to Bot 5 with a bigger size.

Off by default (`on`), PAPER and LIVE. Bots 1-4 trade many stocks with a small quantity; when one of
the stocks a source bot holds moves fast **in that trade's favour**, the watcher (`FastBot.run`,
started in `boot_engine` on the desk only, every `POLL_SEC` 5 s while NSE is open):

1. checks Bot 5 can take it (`ready`: RUNNING, market hours, before its entry cut-off and square-off,
   under its trade cap, not already holding the stock, and both in the same mode: a LIVE Bot 5 never takes
   a practice trade (unless `paper_to_live` is on: practice bots watch, a LIVE Bot 5 places the real order),
   and a LIVE trade is never cut for a PAPER Bot 5);
2. closes the source bot's trade (`close_symbol`, exit reason `FAST_MOVE_HANDOFF`; a LIVE stop is
   cancelled first), and in LIVE waits until Groww shows no shares (`FLAT_WAIT_SEC`);
3. moves the stock off the source bot's Trade list onto Bot 5's (`recovery.handoff(to_bot=5)`, source
   chip "Handoff from Bot N"; the one-LIVE-bot-per-stock rule applies);
4. has Bot 5 enter the same side at once (`StrategyEngine.direct_order`, entry reason `FAST_MOVE`):
   no SMA cross, VWAP / RSI or other entry check is read; Bot 5's own quantity, stop and exits run
   the trade. With `flip` (off by default) Bot 5 opens the OTHER side instead (`bot5_side`: a fast-rising
   long → Bot 5 sells, a fast-falling short → Bot 5 buys), and its entry checks are read for that side;
   replays play it the same way.
5. after `bot5_trades` (1) Bot 5 trades on the stock (0 = no limit: it stays on Bot 5 for the day), Bot 5
   takes no more entries on it (`gate`, `StrategyEngine.entry_gate`) and, once Bot 5 is flat on it, the
   stock goes back to the bot it came from (`give_back` → `recovery.handoff(5, to_bot=source)`), which trades
   it on its own settings and waits for its next cross. It is not moved again that day. Memory only: after
   a restart a moved stock stays on Bot 5.

What counts as fast (`rule`), on the bots' own last prices (no extra Groww call):

* `MOVE`: the price went at least `pct` % the trade's way within `minutes` (from the lowest price in
  that window for a long, the highest for a short);
* `SPEED`: over the last `speed_minutes` the price moved at least `speed` % per minute the trade's way;
* `EITHER`: whichever comes first.

and only while the trade is already at least `min_profit_pct` (0.3) % in profit from its entry (`in_profit`; 0 =
any trade), so a losing trade that only bounced off its low is never moved.

At most `max_day` hand-offs per IST day. **Replays too** (`replay_snapshot` / `bot5_overrides`, played by
`replay.ReplayEngine._fast_replay`): a replay of a source bot with this switch on cuts a held stock that moves
fast its way (`FAST_MOVE_HANDOFF`) and, in the same run, opens the same side at once with Bot 5's settings
(its quantity, stop and exits, until its `bot5_trades` are done, then the replayed bot's own settings again;
entry reason `FAST_MOVE`), so the idea can be
checked on past days. The run keeps a copy of these settings and Bot 5's, so Resume plays the same. Settings in `fast_bot.json` next to the SMA DB
(`FAST_BOT_FILE`). Bot 5 is never a source. Replays and research never hand off.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from groww_client import IST, market_is_open

log = logging.getLogger("sma.fastbot")

TARGET_BOT = 5
SOURCE_BOTS = (1, 2, 3, 4)
RULES = ("MOVE", "SPEED", "EITHER")
LOG_REPEAT_SEC = 600  # the same hand-off result is kept in the trail at most once per 10 minutes
POLL_SEC = 5
FLAT_WAIT_SEC = 6
EXIT_REASON = "FAST_MOVE_HANDOFF"
ENTRY_REASON = "FAST_MOVE"
MAX_PCT = 10.0
MAX_MINUTES = 30
MAX_SPEED = 2.0
MAX_BOT5_TRADES = 20


@dataclass
class Settings:
    on: bool = False
    rule: str = "MOVE"
    pct: float = 0.5
    minutes: int = 3
    speed: float = 0.15
    speed_minutes: int = 5
    sources: list[int] = field(default_factory=lambda: list(SOURCE_BOTS))
    max_day: int = 10
    # Only a trade already this much in profit moves (% of its entry price, before charges); 0 = any trade.
    min_profit_pct: float = 0.3
    # Bot 5 trades on a moved stock before it goes back to its own bot; 0 = it stays on Bot 5 all day.
    bot5_trades: int = 1
    # Bot 5's own entry checks (the ticked filters in its strategy settings: VWAP, volume, density, RSI, ADX,
    # EMA, Supertrend, level, opening range, gap, candle direction) are read on the stock's candles before the
    # source trade is cut; a refusal leaves the trade where it is. Off = Bot 5 enters whatever they say.
    entry_checks: bool = True
    # Keep the source trade: it is not cut; Bot 5 opens its own order on the same side next to it and the
    # stock is armed on both bots (the source keeps trading it as before). Off = the trade is cut (the old
    # behaviour). In LIVE both bots cannot hold one stock, so a LIVE pair is left alone (not moved).
    keep_trade: bool = False
    # Practice bots watch, LIVE Bot 5 trades: a PAPER source trade that moves fast may hand off to a LIVE Bot 5,
    # which then places a real Groww order at its own size. Off (default) = same mode only. Turning it on while
    # Bot 5 is LIVE needs `confirm_live` (main.fast_bot_put). A LIVE trade is still never cut for a PAPER Bot 5.
    paper_to_live: bool = False
    # Flip: Bot 5 opens the OTHER side of the source trade (a fast-rising long → Bot 5 sells; a fast-falling short →
    # Bot 5 buys), betting the spike fades. Its entry checks are read for that side. Off (default) = the same side.
    flip: bool = False


def bot5_side(direction: str, s: Settings) -> str:
    """The side Bot 5 opens for a source trade on `direction` (the other side with `flip`)."""
    if not s.flip:
        return direction
    return "SHORT" if direction == "LONG" else "LONG"


def settings_path() -> Path:
    explicit = os.environ.get("FAST_BOT_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("fast_bot.json")
    return Path("fast_bot.json")


def clean(raw: dict) -> Settings:
    s = Settings()

    def num(key, cast, low, high):
        value = raw.get(key)
        if value is None:
            return getattr(s, key)
        try:
            return max(low, min(high, cast(value)))
        except (TypeError, ValueError):
            return getattr(s, key)

    s.on = bool(raw.get("on", s.on))
    rule = str(raw.get("rule") or s.rule).upper()
    s.rule = rule if rule in RULES else s.rule
    s.pct = num("pct", float, 0.05, MAX_PCT)
    s.minutes = num("minutes", int, 1, MAX_MINUTES)
    s.speed = num("speed", float, 0.01, MAX_SPEED)
    s.speed_minutes = num("speed_minutes", int, 1, MAX_MINUTES)
    s.max_day = num("max_day", int, 1, 100)
    s.min_profit_pct = num("min_profit_pct", float, 0.0, MAX_PCT)
    s.bot5_trades = num("bot5_trades", int, 0, MAX_BOT5_TRADES)
    s.entry_checks = bool(raw.get("entry_checks", s.entry_checks))
    s.keep_trade = bool(raw.get("keep_trade", s.keep_trade))
    s.paper_to_live = bool(raw.get("paper_to_live", s.paper_to_live))
    s.flip = bool(raw.get("flip", s.flip))
    sources = raw.get("sources")
    if isinstance(sources, list):
        picked = []
        for b in sources:
            try:
                n = int(b)
            except (TypeError, ValueError):
                continue
            if n in SOURCE_BOTS and n not in picked:
                picked.append(n)
        s.sources = sorted(picked)
    return s


def load() -> Settings:
    try:
        return clean(json.loads(settings_path().read_text()))
    except FileNotFoundError:
        return Settings()
    except Exception:  # noqa: BLE001
        log.exception("could not read the fast-mover hand-off settings")
        return Settings()


def save(raw: dict) -> Settings:
    s = clean({**asdict(load()), **{k: v for k, v in raw.items() if v is not None}})
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(s)))
    return s


def _move_hit(hist, direction: str, now: float, s: Settings) -> str | None:
    """MOVE: at least `pct` % the trade's way within `minutes`, from the window's extreme."""
    window = [p for t, p in hist if now - t <= s.minutes * 60]
    if len(window) < 2:
        return None
    price = window[-1]
    if direction == "LONG":
        low = min(window)
        move = (price / low - 1) * 100 if low > 0 else 0.0
    else:
        high = max(window)
        move = (1 - price / high) * 100 if high > 0 else 0.0
    if move >= s.pct:
        return f"{move:+.2f}% its way within {s.minutes} min"
    return None


def _speed_hit(hist, direction: str, now: float, s: Settings) -> str | None:
    """SPEED: over the last `speed_minutes`, at least `speed` % per minute the trade's way."""
    span = s.speed_minutes * 60
    start = None
    for t, p in hist:
        if now - t <= span:
            start = (t, p)
            break
    if start is None:
        return None
    t0, p0 = start
    elapsed = now - t0
    if elapsed < 60 or p0 <= 0:
        return None
    price = hist[-1][1]
    speed = (price / p0 - 1) * 100 / (elapsed / 60)
    if direction == "SHORT":
        speed = -speed
    if speed >= s.speed:
        return f"{speed:.3f}%/min its way over {int(round(elapsed / 60))} min"
    return None


def profit_pct(direction: str, entry: float | None, price: float) -> float | None:
    """The open trade's move from its entry, in % of the entry price, signed with the trade (+ = in profit)."""
    if not entry or entry <= 0 or not price:
        return None
    move = (price - entry) / entry * 100
    return move if direction == "LONG" else -move


def in_profit(pos, price: float, s: Settings) -> bool:
    """The trade is at least `min_profit_pct` in profit (any trade when it is 0). A losing trade never moves."""
    if s.min_profit_pct <= 0:
        return True
    gain = profit_pct(pos.direction, getattr(pos, "entry_price", None), price)
    return gain is not None and gain >= s.min_profit_pct


def fast(hist, direction: str, now: float, s: Settings) -> str | None:
    """The reason the stock counts as a fast mover the trade's way, or None."""
    if direction not in ("LONG", "SHORT") or not hist:
        return None
    if s.rule in ("MOVE", "EITHER"):
        hit = _move_hit(hist, direction, now, s)
        if hit:
            return hit
    if s.rule in ("SPEED", "EITHER"):
        return _speed_hit(hist, direction, now, s)
    return None


def entry_refusal(frame, cfg, direction: str, price: float | None = None) -> str | None:
    """What Bot 5's ticked entry checks say about entering `direction` on this stock now, else None.

    `frame` is the stock's enriched candle frame (the last row forming, as apply_signal reads it) and
    `cfg` Bot 5's settings for the stock. The ADX gate and the checked entry filters are read exactly as
    a cross would read them; nothing else (no cross, pattern, pullback or candle wait).
    """
    import strategy_engine

    if frame is None or getattr(frame, "empty", True) or len(frame) < 2:
        return None  # no candles to read: nothing to refuse on
    curr = frame.iloc[-2]
    if bool(getattr(cfg, "use_adx_filter", False)):
        adx = strategy_engine._finite(curr.get("adx_14"))  # noqa: SLF001
        threshold = float(getattr(cfg, "adx_threshold", 0) or 0)
        if adx is None or adx < threshold:
            return f"ADX {adx:.1f} below {threshold:g}" if adx is not None else f"ADX not formed (needs {threshold:g})"
    return strategy_engine._entry_block(frame, direction, cfg, price=price)  # noqa: SLF001


def _target_cfg(target, symbol: str):
    """Bot 5's settings for this stock (its shared row with the stock's own overrides on top)."""
    import copy

    cfg = target.load_config()
    try:
        from strategy_engine import _cfg_for

        return _cfg_for(cfg, symbol)
    except Exception:  # noqa: BLE001 - a plain settings object (tests): read it as it is
        own = copy.copy(cfg)
        try:
            own.symbol = symbol
        except Exception:  # noqa: BLE001
            pass
        return own


def ready(target, symbol: str, source_live: bool, paper_to_live: bool = False, source_bot: int | None = None) -> str | None:
    """Why Bot 5 cannot take the stock now, or None when it can (checked before the source trade is cut)."""
    from strategy_engine import MAX_TRADE_SYMBOLS, _entry_cutoff, _parse_hhmm, trade_names

    if target is None:
        return f"Bot {TARGET_BOT} is not running"
    if target.status != "RUNNING":
        return f"Bot {TARGET_BOT} is {target.status}, not RUNNING"
    if symbol in target.positions:
        return f"Bot {TARGET_BOT} already holds {symbol}"
    cfg = target.load_config()
    clock = target._now()  # noqa: SLF001
    if not market_is_open(clock):
        return "market is closed"
    if clock.time() >= _parse_hhmm(cfg.square_off_time) or clock.time() >= _entry_cutoff(cfg):
        return f"past Bot {TARGET_BOT}'s entry cut-off"
    if target.trades_today >= int(cfg.max_trades_per_day):
        return f"Bot {TARGET_BOT}'s trade cap is reached"
    target_live = (cfg.trading_mode or "PAPER").upper() == "LIVE"
    if target_live and not source_live and not paper_to_live:
        return f"Bot {TARGET_BOT} is LIVE and this trade was practice money (tick \"practice bots watch, LIVE Bot {TARGET_BOT} trades\" to allow it)"
    if source_live and not target_live:
        # Never close a real trade only to open a practice one in its place.
        return f"this trade is LIVE and Bot {TARGET_BOT} is PAPER (switch Bot {TARGET_BOT} to LIVE, or the source bot to PAPER)"
    # The hand-off itself would refuse these after the source trade was already cut: check them first.
    try:
        names = trade_names(cfg)
    except Exception:  # noqa: BLE001 - a plain settings object (tests)
        names = []
    if symbol not in names and len(names) >= MAX_TRADE_SYMBOLS:
        return f"Bot {TARGET_BOT}'s Trade list is full ({MAX_TRADE_SYMBOLS})"
    if target_live:
        clash = _live_clash(symbol, source_bot)
        if clash:
            return clash
    return None


def _live_clash(symbol: str, source_bot: int | None) -> str | None:
    """A LIVE bot other than the source (which gives the stock up) and Bot 5 that already owns the stock."""
    try:
        import bots

        for other in bots.ALL_BOTS:
            if other in (TARGET_BOT, source_bot):
                continue
            if symbol.upper() in bots.live_claims(other):
                return f"{symbol} is already traded LIVE by {bots.bot_name(other)}"
    except Exception:  # noqa: BLE001 - no bot registry (tests): nothing to clash with
        return None
    return None


class FastBot:
    """Price history of the held stocks and the day's hand-offs (memory only)."""

    def __init__(self) -> None:
        self.hist: dict[str, deque] = {}
        self.busy: set[str] = set()
        self.day: str | None = None
        self.moved_today: list[str] = []
        self.recent: list[dict] = []
        # Stocks on Bot 5 by a hand-off: {symbol: {"from": bot, "live": bool, "opened": Bot 5 entries}}.
        self.handed: dict[str, dict] = {}
        self._task: asyncio.Task | None = None

    def _roll(self, now: float) -> None:
        today = dt.datetime.fromtimestamp(now, IST).date().isoformat()
        if self.day != today:
            self.day = today
            self.moved_today = []
            for h in self.handed.values():
                # Yesterday's hand-off ends: the stock goes back at the first pass with Bot 5 flat on it.
                h["due"] = True

    def gate(self, engine, symbol: str) -> str | None:
        """Bot 5's last check before an entry (`StrategyEngine.entry_gate`): a moved stock takes at most
        `bot5_trades` Bot 5 entries; each one let through is counted."""
        if int(getattr(engine, "bot_id", 0)) != TARGET_BOT:
            return None
        h = self.handed.get((symbol or "").upper())
        if h is None:
            return None
        limit = load().bot5_trades
        if h.get("due") or (limit and h["opened"] >= limit):
            return f"Bot {TARGET_BOT} has made its {limit} trade(s) on {symbol}: it goes back to Bot {h['from']}"
        h["opened"] += 1
        return None

    def give_back(self, target, s: Settings, now: float) -> list[str]:
        """Moved stocks whose Bot 5 trades are done (and Bot 5 is flat on them) go back to their own bot."""
        import recovery

        done = []
        for name, h in list(self.handed.items()):
            if not (h.get("due") or (s.bot5_trades and h["opened"] >= s.bot5_trades)):
                continue
            if target is not None and target.positions.get(name) is not None:
                continue
            if h.get("keep"):
                # The source bot kept the stock all along: Bot 5 just lets go of it.
                back = recovery.unarm(TARGET_BOT, name)
                result = f"Bot {TARGET_BOT} done with it after {h['opened']} trade(s) (Bot {h['from']} kept it): {back}"
                gone = back.startswith("off Bot")
            else:
                back = recovery.handoff(TARGET_BOT, name, h["live"], to_bot=h["from"], chop=False)
                result = f"back to Bot {h['from']} after {h['opened']} Bot {TARGET_BOT} trade(s): {back}"
                gone = back.startswith(("moved to", "armed on", "already on"))
            if gone:
                del self.handed[name]
            else:
                # Refused (the source bot's list is full, a LIVE clash): the stock stays on Bot 5, still gated, and
                # is tried again on a later pass. Forgetting it here let Bot 5 trade it on every cross, for good.
                h["due"] = True
                if h.get("refused") == back:
                    continue  # already said once
                h["refused"] = back
            self._record(now, symbol=name, from_bot=TARGET_BOT, to_bot=h["from"], live=h["live"], why="trades done", result=result)
            if target is not None:
                target._signals[name] = f"{name} {result}"  # noqa: SLF001
                target._alert(f"{name} {result}")  # noqa: SLF001
            done.append(f"{name} {result}")
        return done

    def note(self, symbol: str, price: float, now: float, s: Settings) -> deque:
        keep = max(s.minutes, s.speed_minutes) * 60 + POLL_SEC * 2
        q = self.hist.setdefault(symbol, deque())
        q.append((now, float(price)))
        while q and now - q[0][0] > keep:
            q.popleft()
        return q

    def _record(self, now: float, **row) -> None:
        stamp = dt.datetime.fromtimestamp(now, IST).isoformat(timespec="seconds")
        self.recent.insert(0, {"at": stamp, **row})
        del self.recent[50:]
        # The hand-off trail for the blotter (handoff_log.py; bookkeeping only).
        import handoff_log

        source = int(row.get("from_bot") or 0)
        back = source == TARGET_BOT
        key = (str(row.get("symbol") or ""), str(row.get("result") or ""))
        logged = getattr(self, "_logged", None)
        if logged is None:
            logged = self._logged = {}
        if now - logged.get(key, -1e18) < LOG_REPEAT_SEC:
            return  # the same refusal again a few seconds later: one row is enough
        logged[key] = now
        if len(logged) > 500:
            logged.clear()
        handoff_log.record(
            at=dt.datetime.fromtimestamp(now, IST),
            mode="LIVE" if row.get("live") else "PAPER",
            run_id=None,
            from_bot=source,
            to_bot=int(row.get("to_bot") or 0) if back else TARGET_BOT,
            symbol=str(row.get("symbol") or ""),
            kind="FAST_BACK" if back else "FAST_MOVE",
            why=row.get("why"),
            result=str(row.get("result") or ""),
        )

    def candidates(self, engines: dict[int, object], s: Settings, now: float) -> list[tuple[object, str, object, str]]:
        """(source engine, stock, position, why) for each held stock moving fast its trade's way."""
        out = []
        seen: set[str] = set()
        for bot in s.sources:
            eng = engines.get(bot)
            if eng is None or bot == TARGET_BOT:
                continue
            for name, pos in list(eng.positions.items()):
                if pos is None:
                    continue
                price = eng._ltps.get(name)  # noqa: SLF001
                if not price:
                    continue
                seen.add(name)
                q = self.note(name, price, now, s)
                if name in self.busy or name in self.moved_today or not in_profit(pos, price, s):
                    continue
                why = fast(q, pos.direction, now, s)
                if why:
                    out.append((eng, name, pos, why))
        for gone in [k for k in self.hist if k not in seen]:
            self.hist.pop(gone, None)
        return out

    async def move(self, src, symbol: str, pos, why: str, target, s: Settings, now: float) -> str:
        """Cut the source trade and have Bot 5 open the same side at once. Returns what happened."""
        import recovery
        from strategy_engine import ForceRefused

        source_bot = int(getattr(src, "bot_id", 1))
        source_live = (pos.mode or "PAPER").upper() == "LIVE"
        direction = pos.direction
        side = bot5_side(direction, s)  # the side Bot 5 opens (flip = the other side)
        head = f"{symbol} fast move on Bot {source_bot} ({why})"
        reason = ready(target, symbol, source_live, s.paper_to_live, source_bot)
        if reason is None and len(self.moved_today) >= s.max_day:
            reason = f"{s.max_day} hand-offs today already"
        if reason is None and source_live and pos.stop_active and not pos.sl_order_id:
            reason = "the LIVE position was restored without its stop id; left to that stop"
        if reason is None and s.entry_checks:
            # Bot 5's own entry checks on the stock's candles, before the source trade is touched.
            try:
                refused = entry_refusal(
                    getattr(src, "_frames", {}).get(symbol),
                    _target_cfg(target, symbol),
                    side,
                    getattr(src, "_ltps", {}).get(symbol),
                )
            except Exception as exc:  # noqa: BLE001 - a broken check must not cut the trade
                log.exception("fast-mover entry check failed for %s", symbol)
                refused = f"entry check failed ({exc})"
            if refused:
                reason = f"Bot {TARGET_BOT}'s entry check says no: {refused}"
        if reason is not None:
            self._record(now, symbol=symbol, from_bot=source_bot, live=source_live, why=why, result=f"not moved: {reason}")
            return f"{head}: not moved — {reason}"
        if s.keep_trade and source_live:
            # Two LIVE bots never hold one stock (one LIVE bot per stock); the trade is left where it is.
            reason = "keep mode: a LIVE trade cannot be held by two LIVE bots, so it is left alone"
            self._record(now, symbol=symbol, from_bot=source_bot, live=source_live, why=why, result=f"not moved: {reason}")
            return f"{head}: not moved — {reason}"
        self.busy.add(symbol)
        try:
            if s.keep_trade:
                closed = f"Bot {source_bot} trade kept"
            else:
                try:
                    closed = await src.close_symbol(symbol, reason=EXIT_REASON)
                except ForceRefused as exc:
                    result = f"not moved: Bot {source_bot}'s trade could not be closed ({exc})"
                    self._record(now, symbol=symbol, from_bot=source_bot, live=source_live, why=why, result=result)
                    return f"{head}: {result}"
            if source_live and not s.keep_trade:
                flat = False
                for _ in range(FLAT_WAIT_SEC):
                    if await src._groww_net(symbol) == 0:  # noqa: SLF001
                        flat = True
                        break
                    await asyncio.sleep(1)
                if not flat:
                    result = f"{closed}; not moved: Groww still shows shares"
                    self._record(now, symbol=symbol, from_bot=source_bot, live=source_live, why=why, result=result)
                    src._alert(f"{head}: {result}")  # noqa: SLF001
                    return f"{head}: {result}"
            moved = recovery.handoff(
                source_bot,
                symbol,
                source_live,
                to_bot=TARGET_BOT,
                keep_source=s.keep_trade,
                allow_paper_source=s.paper_to_live,
            )
            self.moved_today.append(symbol)
            if moved.startswith("moved") or moved.startswith("armed"):
                self.handed[symbol] = {"from": source_bot, "live": source_live, "opened": 0, "keep": s.keep_trade}
            else:
                result = f"{closed}; {moved}"
                self._record(now, symbol=symbol, from_bot=source_bot, live=source_live, why=why, result=result)
                src._alert(f"{head}: {result}")  # noqa: SLF001
                return f"{head}: {result}"
            signal = "BULLISH" if side == "LONG" else "BEARISH"
            word = ("buys" if side == "LONG" else "sells") + (" (flip)" if s.flip else "")
            try:
                opened = await target.direct_order(
                    symbol, signal, why=ENTRY_REASON, note=f"fast mover from Bot {source_bot}: {why}" + (" (flip)" if s.flip else "")
                )
            except ForceRefused as exc:
                opened = f"not ordered: {exc}"
            except Exception as exc:  # noqa: BLE001 - the stock stays armed on Bot 5 for its next cross
                log.exception("fast-mover order failed for %s", symbol)
                opened = f"not ordered: {exc}"
            result = f"{closed if s.keep_trade else f'Bot {source_bot} trade cut'}; Bot {TARGET_BOT} {word} at once — {opened}"
            self._record(now, symbol=symbol, from_bot=source_bot, live=source_live, why=why, side=side, result=result)
            text = f"{head}: {result}"
            target._signals[symbol] = text  # noqa: SLF001
            target._alert(text)  # noqa: SLF001
            return text
        finally:
            self.busy.discard(symbol)

    async def pass_once(self, engines: dict[int, object], now: float | None = None) -> list[str]:
        now = time.time() if now is None else now
        self._roll(now)
        s = load()
        target = engines.get(TARGET_BOT)
        if not s.on:
            self.hist.clear()
            if not self.handed:
                return []
            # Switched off with stocks still on Bot 5: give them back (once Bot 5 is flat on them) instead of
            # leaving them armed there and refused by the gate, untraded on any bot.
            for h in self.handed.values():
                h["due"] = True
            return self.give_back(target, s, now)
        if target is not None and getattr(target, "entry_gate", None) is None:
            target.entry_gate = self.gate
        done = self.give_back(target, s, now)
        for src, name, pos, why in self.candidates(engines, s, now):
            done.append(await self.move(src, name, pos, why, target, s, now))
        return done

    async def run(self, engines: Callable[[], dict[int, object]]) -> None:
        while True:
            try:
                if market_is_open(dt.datetime.now(IST)):
                    await self.pass_once(engines())
                else:
                    self.hist.clear()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - never let the loop die
                log.exception("fast-mover hand-off pass")
            await asyncio.sleep(POLL_SEC)

    def start(self, engines: Callable[[], dict[int, object]]) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self.run(engines))

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def snapshot(self) -> dict:
        return {
            "day": self.day,
            "moved_today": list(self.moved_today),
            "recent": list(self.recent),
            "on_bot5": {k: {"from_bot": v["from"], "trades": v["opened"], "kept": bool(v.get("keep"))} for k, v in self.handed.items()},
        }


watcher = FastBot()


# ---- replays ------------------------------------------------------------------------------


def _bot5_row():
    from bots import config_id_for
    from database import session_factory
    from models import BotConfig

    import backtest_settings
    from strategy_engine import config_from, config_row

    # Only replays read this: Bot 5's Backtest copy when it has one (backtest_settings.py).
    try:
        return config_from(backtest_settings.overlay(TARGET_BOT, config_row(config_id_for(TARGET_BOT))))
    except RuntimeError:
        return None


def _column_default(name: str):
    from models import BotConfig

    column = BotConfig.__table__.columns.get(name)
    default = getattr(column, "default", None) if column is not None else None
    arg = getattr(default, "arg", None)
    return None if callable(arg) else arg


def replay_snapshot(bot: int) -> dict | None:
    """What a new replay of `bot` needs to play the hand-off: these settings and Bot 5's strategy
    settings. None when the switch is off, `bot` is not a source, or Bot 5 has no settings yet."""
    from strategy_engine import STOCK_FIELDS, stock_settings

    s = load()
    if not s.on or int(bot) not in s.sources or int(bot) == TARGET_BOT:
        return None
    row = _bot5_row()
    if row is None:
        return None
    fields = {}
    for name in STOCK_FIELDS:
        value = getattr(row, name, None)
        if value is None:
            # A setting Bot 5 never saved reads as its default live; carry that default, so the replayed bot's
            # own value (say its pivot target) never leaks into Bot 5's trade.
            value = _column_default(name)
        if value is not None:
            fields[name] = value
    return {"settings": asdict(s), "bot5": fields, "bot5_stocks": stock_settings(row)}


def bot5_overrides(snapshot: dict | None, symbol: str) -> dict:
    """Bot 5's settings for one stock (its own per-stock settings on top), as a replay's stock override."""
    from strategy_engine import STOCK_FIELDS

    if not snapshot:
        return {}
    name = (symbol or "").upper()
    merged = {**(snapshot.get("bot5") or {}), **((snapshot.get("bot5_stocks") or {}).get(name) or {})}
    return {k: v for k, v in merged.items() if k in STOCK_FIELDS and v is not None}
