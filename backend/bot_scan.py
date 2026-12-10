"""Bot-ready scan: which stocks would this bot trade right now? (owner's request)

The other scans have their own conditions. This one has none: it takes the picked bot's own settings as they are saved
now (its entry signal and every entry check it has ticked) and asks, stock by stock, "would this bot enter this stock
at once?" (`StrategyEngine.ready_read`: the same reading the bot does before an order). A bot on the three-SMA entry
with widening gaps, VWAP, RSI and cumulative delta ticked is scanned for exactly that; change a tick on the bot and
the next pass follows it. Nothing is picked on this page.

* **Scan** (`BotScanner`, one pass at a time): each stock's 1-minute candles (the bots' own tape when a bot already
  watches it, else the day cache plus one download of today on the scans' Groww login, paced, after the bots), then
  the verdict: side (the bot's signal's), ready or why not (the first check that says no).
* **Auto scan** (`Settings.auto`, `every_min`): the server runs it by itself in market hours.
* **Auto-arm** (`Settings.arm`, off by default): after a finished pass in market hours every ready stock is put on that
  bot's Trade list (source chip "Bot-ready scan"), each stock once a day, at most `arm_max_day` a day; a stock already
  armed is left alone, nothing is unarmed. PAPER bots only: a LIVE bot is never auto-armed here.

Read-only apart from that arming: no order is placed, changed or closed by anything here.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger("sma.bot_scan")

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SOURCE_CHIP = "Bot-ready scan"
EVERY_CHOICES = (1, 2, 3, 5, 10, 15, 30)
SIDES = ("BOTH", "LONG", "SHORT")
LISTS = ("armed", "fno", "nifty50", "nifty100", "niftybank")
MAX_STOCKS = 250
MAX_DAY = 50
CHECK_SEC = 15
FAIL_LIMIT = 8  # downloads failing in a row before any success: stop and say why


@dataclass
class Settings:
    bot: int = 1
    lists: list[str] = field(default_factory=lambda: ["fno"])
    side: str = "BOTH"
    auto: bool = False
    every_min: int = 5
    arm: bool = False
    arm_max_day: int = 10


def settings_path() -> Path:
    """BOT_SCAN_FILE, else next to the SMA terminal's SQLite file (the Fly volume), else here."""
    explicit = os.environ.get("BOT_SCAN_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("bot_scan.json")
    return Path("bot_scan.json")


def clean(raw: dict) -> Settings:
    s = Settings()
    try:
        bot = int(raw.get("bot", s.bot))
    except (TypeError, ValueError):
        bot = s.bot
    s.bot = bot if 1 <= bot <= 5 else 1
    lists = [str(x) for x in (raw.get("lists") or []) if str(x) in LISTS]
    s.lists = list(dict.fromkeys(lists)) or ["fno"]
    s.side = raw.get("side") if raw.get("side") in SIDES else s.side
    s.auto = bool(raw.get("auto", s.auto))
    try:
        every = int(raw.get("every_min", s.every_min))
    except (TypeError, ValueError):
        every = s.every_min
    s.every_min = every if every in EVERY_CHOICES else 5
    s.arm = bool(raw.get("arm", s.arm))
    try:
        s.arm_max_day = max(1, min(MAX_DAY, int(raw.get("arm_max_day", s.arm_max_day))))
    except (TypeError, ValueError):
        pass
    return s


def load() -> Settings:
    try:
        return clean(json.loads(settings_path().read_text()))
    except (OSError, ValueError):
        return Settings()


def save(patch: dict) -> Settings:
    s = clean({**asdict(load()), **{k: v for k, v in patch.items() if v is not None}})
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(s), indent=1))
    return s


def side_ok(row: dict, side: str) -> bool:
    return side == "BOTH" or row.get("side") == side


# The entry checks a bot can have ticked, in plain words (the page's "What this bot needs" line).
_CHECKS = (
    ("use_adx_filter", lambda c: f"ADX at least {float(getattr(c, 'adx_threshold', 0) or 0):g}"),
    ("use_vwap", lambda c: "price on the trade's side of VWAP"),
    ("use_volume", lambda c: f"volume at least {float(getattr(c, 'volume_min_ratio', 0) or 0):g}x usual"),
    ("use_density", lambda c: "candle density"),
    ("use_rsi", lambda c: "RSI in range"),
    ("use_bollinger", lambda c: "Bollinger width"),
    ("use_gap_long", lambda c: "SMA gap range (buys)"),
    ("use_gap_short", lambda c: "SMA gap range (sells)"),
    ("use_candle_dir", lambda c: "candle direction"),
    ("use_ema", lambda c: "EMA side"),
    ("use_macd", lambda c: "MACD side"),
    ("use_macd_grow", lambda c: "MACD histogram growing"),
    ("use_cvd", lambda c: "cumulative delta"),
    ("use_supertrend", lambda c: "Supertrend side"),
    ("use_level", lambda c: "price level"),
    ("use_high52", lambda c: "52-week high / low"),
    ("use_fresh", lambda c: "fresh trend"),
    ("use_sideways", lambda c: "not sideways"),
    ("use_room", lambda c: "room and reward"),
    ("use_fib", lambda c: "Fibonacci zone"),
    ("use_index", lambda c: "Nifty direction"),
    ("use_or_volume", lambda c: "opening-range volume"),
    ("use_or_vwap", lambda c: "opening-range VWAP"),
    ("use_or_spread", lambda c: "opening-range SMA gap"),
    ("use_or_break", lambda c: "opening-range break"),
    ("sc_entry", lambda c: "smaller candles' colour"),
    ("pc_entry", lambda c: "candle pattern"),
    ("flow_entry", lambda c: f"executed volume at least {float(getattr(c, 'flow_entry_pct', 0) or 0):g}%"),
    ("og_entry_exec", lambda c: f"executed orders at least {float(getattr(c, 'og_entry_exec_pct', 0) or 0):g}%"),
    ("og_entry_wait", lambda c: f"waiting orders at least {float(getattr(c, 'og_entry_wait_pct', 0) or 0):g}%"),
    ("live_sma_check", lambda c: "SMAs agree on the live price"),
)


def rules(cfg) -> dict:
    """What the bot's saved settings ask for, in plain words: {"signal", "checks": [...], "candle"}."""
    import stack_entry

    fast, slow = int(getattr(cfg, "sma_fast", 9) or 9), int(getattr(cfg, "sma_slow", 21) or 21)
    if stack_entry.enabled(cfg):
        lines = " / ".join(str(n) for n in (stack_entry.periods(cfg) or (fast, slow, getattr(cfg, "stack_third", 50))))
        gap = stack_entry.min_gap(cfg)
        signal = (f"three SMAs {lines} stacked, both gaps widening {stack_entry.widen_need(cfg)} candle(s)"
                  + (f", each gap at least {gap:g}%" if gap > 0 else ""))
    else:
        signal = f"SMA {fast} on the trade's side of SMA {slow}"
    checks = []
    for name, words in _CHECKS:
        if getattr(cfg, name, False):
            try:
                checks.append(words(cfg))
            except Exception:  # noqa: BLE001 - a label never fails the scan
                checks.append(name)
    return {"signal": signal, "checks": checks, "candle": int(getattr(cfg, "candle_minutes", 1) or 1)}


Read = Callable[[str], Awaitable[dict]]


class BotScanner:
    """One pass at a time; the last finished rows stay until the next pass ends."""

    def __init__(self) -> None:
        self.running = False
        self.done = 0
        self.total = 0
        self.failed = 0
        self.error: str | None = None
        self.bot = 1
        self.bot_name = "Bot 1"
        self.mode = "PAPER"
        self.rules: dict = {}
        self.rows: list[dict] = []
        self.as_of: str | None = None
        self.finished_at: str | None = None
        self.source = "manual"
        self.passes = 0
        self._task: asyncio.Task | None = None
        self._started = 0.0
        # Called with (rows, bot) once a pass finishes (auto-arm); never fails the scan.
        self.on_done: Callable[[list[dict], int], Awaitable[None]] | None = None

    def snapshot(self) -> dict:
        return {
            "running": self.running, "done": self.done, "total": self.total, "failed": self.failed,
            "error": self.error, "bot": self.bot, "bot_name": self.bot_name, "mode": self.mode, "rules": self.rules,
            "as_of": self.as_of, "finished_at": self.finished_at, "source": self.source, "rows": self.rows,
            "ready": sum(1 for r in self.rows if r.get("ready")),
        }

    def stop(self, reason: str) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        if self.running:
            self.running = False
            self.error = reason

    def start(self, symbols: list[str], read: Read, *, bot: int, bot_name: str, mode: str, rules: dict,
              source: str = "manual") -> dict:
        names = [s for s in dict.fromkeys((x or "").strip().upper() for x in symbols) if s][:MAX_STOCKS]
        if not names:
            raise ValueError("No stocks to scan")
        if self.running:
            return self.snapshot()
        self.running, self.done, self.total, self.failed, self.error = True, 0, len(names), 0, None
        self.bot, self.bot_name, self.mode, self.rules, self.source = bot, bot_name, mode, rules, source
        self._started = time.monotonic()
        self._task = asyncio.create_task(self._run(names, read, bot))
        return self.snapshot()

    async def _run(self, names: list[str], read: Read, bot: int) -> None:
        started = dt.datetime.now(IST)
        rows: list[dict] = []
        streak, any_ok = 0, False
        try:
            for name in names:
                try:
                    row = await read(name)
                    any_ok, streak = True, 0
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - one stock's failure stays on its row
                    self.failed += 1
                    streak += 1
                    row = {"side": None, "ready": False, "price": None, "signal": None,
                           "why": f"could not be read ({str(exc).strip() or type(exc).__name__})"[:200], "failed": True}
                    if not any_ok and streak >= FAIL_LIMIT:
                        self.error = f"Stopped: the first {streak} stocks could not be read. {row['why']}"
                        break
                rows.append({"symbol": name, **row})
                self.done += 1
            else:
                self.error = None
            # Ready first, then by name.
            rows.sort(key=lambda r: (not r.get("ready"), r["symbol"]))
            self.rows = rows
            self.as_of = started.isoformat(timespec="seconds")
            self.finished_at = dt.datetime.now(IST).isoformat(timespec="seconds")
            self.passes += 1
        except asyncio.CancelledError:
            raise
        finally:
            self.running = False
        if self.on_done is not None and rows and self.error is None:
            try:
                await self.on_done(rows, bot)
            except Exception:  # noqa: BLE001
                log.exception("bot-ready scan: after-scan step failed")


# ---- auto-arm --------------------------------------------------------------------------------------------------
# {IST day: [symbols armed by this scan today]}; memory only.
_ARMED: dict[dt.date, list[str]] = {}
recent: list[dict] = []


def armed_today(now: dt.datetime) -> list[str]:
    for day in [d for d in _ARMED if d != now.date()]:
        _ARMED.pop(day, None)
    return _ARMED.setdefault(now.date(), [])


async def after_scan(rows: list[dict], bot: int, *, bots, arm, notify=None, now: dt.datetime | None = None,
                     check_market: bool = True) -> dict | None:
    """Arm the stocks a finished pass found ready on `bot` (settings: `arm`, `side`, `arm_max_day`). `bots()` →
    {bot: {"mode", "armed", "name"}}, `arm(bot, symbol, source)` → None when armed else why not. PAPER bots only.
    Returns the run's record, or None when nothing was to be done. Never raises."""
    from groww_client import market_is_open

    try:
        now = now or dt.datetime.now(IST)
        s = load()
        if not s.arm or int(s.bot) != int(bot) or (check_market and not market_is_open(now)):
            return None
        done = armed_today(now)
        fresh = [r for r in rows if r.get("ready") and side_ok(r, s.side) and r["symbol"] not in done]
        if not fresh:
            return None
        record: dict = {"at": now.isoformat(timespec="seconds"), "bot": bot, "ready": len(fresh), "armed": [],
                        "already": [], "skipped": [], "error": None}
        try:
            info = (await bots()).get(bot)
            if info is None:
                raise RuntimeError(f"Bot {bot} was not found.")
            record["bot_name"] = info.get("name") or f"Bot {bot}"
            if (info.get("mode") or "PAPER").upper() == "LIVE":
                raise RuntimeError(f"{record['bot_name']} is LIVE. The Bot-ready scan only auto-arms PAPER bots; "
                                   "arm a LIVE bot by hand from the table.")
            on_list = {str(x).upper() for x in info.get("armed") or []}
            room = max(0, int(s.arm_max_day) - len(done))
            for r in fresh:
                sym = r["symbol"]
                if sym in on_list:
                    record["already"].append(sym)
                    done.append(sym)
                    continue
                if room <= 0:
                    record["skipped"].append({"symbol": sym, "why": f"today's limit of {s.arm_max_day} reached"})
                    continue
                why = await arm(bot, sym, SOURCE_CHIP)
                if why is None:
                    record["armed"].append(sym)
                    done.append(sym)
                    on_list.add(sym)
                    room -= 1
                else:
                    record["skipped"].append({"symbol": sym, "why": str(why)[:200]})
        except Exception as exc:  # noqa: BLE001
            record["error"] = (str(exc).strip() or type(exc).__name__)[:300]
        if not (record["armed"] or record["error"] or record["skipped"]):
            return record
        recent.insert(0, record)
        del recent[20:]
        if notify is not None and record["armed"]:
            try:
                await notify(f"Bot-ready scan armed on {record.get('bot_name', f'Bot {bot}')}: "
                             f"{', '.join(record['armed'])}. Arming only: the bot places its own orders.")
            except Exception:  # noqa: BLE001
                log.exception("bot-ready scan message failed")
        return record
    except Exception:  # noqa: BLE001
        log.exception("bot-ready scan auto-arm failed")
        return None


def due(s: Settings, last_started: float, now_mono: float) -> bool:
    return bool(s.auto) and (last_started <= 0 or now_mono - last_started >= s.every_min * 60)
