"""Two Telegram alerts for the Scalp page (information only: never trades, arms or changes a setting).

* **Strong trend** (`strong_on`): after every finished Trend quality pass in market hours, each stock the scan
  reads as a strong up / down trend (`trend_strength`: STRONG_BULLISH / STRONG_BEARISH) with at least
  `strong_min_checks` (6 or 7) of its seven checks passed goes out with its price and the checks that passed
  and missed. `strong_side` keeps BOTH / UP / DOWN.
* **Buyers or sellers in control** (`pressure_on`): after every finished Most active scan in market hours, each
  stock whose waiting buy orders are at least `pressure_pct` (50-95, default 70) % of the order book (buyers) or
  whose sell orders are (sellers) goes out with its price, the share, the day's move and volume vs usual.
  `pressure_side` keeps BOTH / BUY / SELL; `pressure_min_value_cr` drops thinly traded stocks.
  **Judged by** (`pressure_basis`, owner's request): `WAITING` (default, the waiting orders above), `EXECUTED` (the
  shares that actually traded: the Most active row's executed buy % `flow_buy`, at least `pressure_flow_pct` (50-95,
  default 60) % bought = buyers, sold = sellers) or `BOTH` (both, the same side). `control_side` judges a row; the
  auto-arm (auto_arm.py) and its replay read the same rule.

Each stock and side is sent at most once per IST day per alert (`_SENT`, memory only: a restart may send again),
at most `MAX_NAMES` per message, through the quiet-runner Telegram channel (the trade channel when that one is
not set). Settings in `scalp_alerts.json` next to the SMA DB (`SCALP_ALERTS_FILE`), both off by default.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from groww_client import IST, market_is_open
from pressure_exit import usable_share

log = logging.getLogger("sma.scalp_alerts")

SIDES = ("BOTH", "UP", "DOWN")
PRESSURE_SIDES = ("BOTH", "BUY", "SELL")
BASES = ("WAITING", "EXECUTED", "BOTH")
MAX_NAMES = 15
# Short names for the seven strong-trend checks (trend_strength.CHECKS / MORNING_CHECKS).
CHECK_WORDS = {
    "stack": "price and averages in order",
    "vwap": "right side of the day's average price",
    "slope": "averages sloping its way",
    "fan": "averages spreading apart",
    "hold": "closes holding its side",
    "structure": "higher highs / lower lows",
    "run": "no recent cross",
    "volume": "volume above usual",
    # Heikin Ashi read (ha_trend.py)
    "streak": "Heikin Ashi candles of one colour in a row",
    "nowick": "no wick against the trend",
    "body": "bodies not shrinking",
    "move": "moved at least 1 ATR",
    "clean": "no doji lately",
}
# {alert: {IST day: {(symbol, side): "HH:MM"}}}
_SENT: dict[str, dict[dt.date, dict[tuple[str, str], str]]] = {"strong": {}, "pressure": {}}
# The last alerts sent (newest first), for the card. Kept in `scalp_alerts_log.json` next to the settings with `last`,
# so a deploy or restart after the close does not hide what happened during the day.
recent: list[dict] = []
# {alert: what the last scan in market hours found and whether Telegram took it} (`_note`).
last: dict[str, dict] = {}
_log_loaded = False


@dataclass
class Settings:
    strong_on: bool = False
    # 7 = all seven checks (owner's choice, 2 Dec): a 6-of-7 pick often missed VWAP and waited for the bot's entry.
    strong_min_checks: int = 7
    strong_side: str = "BOTH"
    pressure_on: bool = False
    pressure_pct: float = 70.0
    pressure_side: str = "BOTH"
    pressure_min_value_cr: float = 0.0
    # Volume vs usual at least (× the same minutes of earlier sessions, the Most active row's `rvol`); 0 = any.
    pressure_min_rvol: float = 0.0
    # What "in control" reads: WAITING orders, EXECUTED volume (flow_buy) or BOTH agreeing; pressure_flow_pct for
    # the executed share.
    pressure_basis: str = "WAITING"
    pressure_flow_pct: float = 60.0
    # Auto-arm (auto_arm.py): arm the stocks these thresholds pick on a PAPER bot. Off by default.
    arm_strong_on: bool = False
    arm_strong_bot: int = 1
    arm_pressure_on: bool = False
    arm_pressure_bot: int = 1
    arm_max_day: int = 10
    # Force order when armed (owner's request; off by default, per source): right after the auto-arm puts a stock on
    # the bot, the bot enters at once (StrategyEngine.force_order(auto=True)): candle-colour mode on the last closed
    # colour candle's colour, any other mode on the SMA side. A bot that is not RUNNING places nothing.
    arm_strong_force: bool = False
    arm_pressure_force: bool = False
    # Auto-arm only stocks priced inside this range (₹, 0 = no bound), live and in the auto-arm replay.
    arm_price_min: float = 0.0
    arm_price_max: float = 0.0
    # Trend quality auto-arm only (owner's request): the three SMAs (fast / slow / arm_strong_third) must be stacked the
    # trend's way, and with arm_strong_widen N > 0 both gaps widening for at least N closed candles (chop_scan.three_read
    # on the scan's row; the auto-arm replay reads the same from the candles). The stack is on by default (owner's
    # choice, 2 Dec: stocks armed with the SMAs against the trend only waited); widening 0.
    arm_strong_stack: bool = True
    arm_strong_widen: int = 0
    arm_strong_third: int = 50
    # Trend quality auto-arm only (owner's request, 2 Dec): arm a strong stock only when the bot would trade it now, so
    # arming means trading: its own entry signal (the three-SMA stack when that entry is on, else the SMAs the trend's
    # way) and every entry check it has ticked (StrategyEngine.ready_refusal). A stock that fails is not armed and is
    # asked again at the next Trend quality pass. Off by default (owner, 2 Dec: he wanted a separate scan instead, the
    # Bot-ready scan, bot_scan.py; DEFAULTS_V 4 turns off the default-on it had for a few hours).
    arm_strong_ready: bool = False
    # Auto-arm a LIVE bot too (owner's request, to test with a small qty): off by default; turning it on needs
    # confirm_live (PUT /api/scalp-alerts, 409 without). On a LIVE bot at most arm_live_max_day stocks a day per source.
    arm_live: bool = False
    arm_live_max_day: int = 3
    # Backtest server only: whose bots auto-arm fills, "here" (this server's own PAPER bots, the old way) or "desk"
    # (the main desk's bots over the link, like Scan & arm; needs SCANNER_LINK_TOKEN). The scanner always arms the desk.
    arm_on: str = "here"
    # Fixed stocks (owner's request, 6 Dec: "my fixed stocks' P&L and the auto-armed run's must match exactly"): the
    # stocks the owner keeps armed by hand on their own bot. The auto-arm never picks them, so they never land on the
    # auto-arm's bot as well and their trades stay the fixed bot's alone. Upper-case NSE symbols, at most EXCLUDE_MAX.
    arm_exclude: list = field(default_factory=list)
    # Settings saved before DEFAULTS_V 2 (owner's 2 Dec defaults) take all seven checks and the three-SMA stack once;
    # before 3, "only when the bot would trade it now" once.
    defaults_v: int = 4


def settings_path() -> Path:
    """SCALP_ALERTS_FILE, else next to the SMA terminal's SQLite file (the Fly volume), else here."""
    explicit = os.environ.get("SCALP_ALERTS_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("scalp_alerts.json")
    return Path("scalp_alerts.json")


DEFAULTS_V = 4


def clean(raw: dict) -> Settings:
    s = Settings()
    if int(raw.get("defaults_v", 1) or 1) < 2:
        # Owner's request (2 Dec): every strong-trend alert / auto-arm now asks for all 7 checks and the three SMAs
        # stacked the trend's way. A file saved before it is moved to them once; later changes are kept.
        raw = {**raw, "strong_min_checks": 7, "arm_strong_stack": True}
    if int(raw.get("defaults_v", 1) or 1) < 4:
        # "Only when the bot would trade it now" was on by default for a few hours (v3); the owner wanted the separate
        # Bot-ready scan instead, so it is off unless ticked after this.
        raw = {**raw, "arm_strong_ready": False}
    s.strong_on = bool(raw.get("strong_on", s.strong_on))
    s.strong_min_checks = max(5, min(7, int(raw.get("strong_min_checks", s.strong_min_checks) or s.strong_min_checks)))
    s.strong_side = raw.get("strong_side") if raw.get("strong_side") in SIDES else s.strong_side
    s.pressure_on = bool(raw.get("pressure_on", s.pressure_on))
    s.pressure_pct = max(50.0, min(95.0, float(raw.get("pressure_pct", s.pressure_pct) or s.pressure_pct)))
    s.pressure_side = raw.get("pressure_side") if raw.get("pressure_side") in PRESSURE_SIDES else s.pressure_side
    s.pressure_min_value_cr = max(0.0, min(100000.0, float(raw.get("pressure_min_value_cr", 0) or 0)))
    s.pressure_min_rvol = max(0.0, min(MAX_RVOL, float(raw.get("pressure_min_rvol", 0) or 0)))
    s.pressure_basis = raw.get("pressure_basis") if raw.get("pressure_basis") in BASES else s.pressure_basis
    try:
        s.pressure_flow_pct = max(50.0, min(95.0, float(raw.get("pressure_flow_pct", s.pressure_flow_pct) or s.pressure_flow_pct)))
    except (TypeError, ValueError):
        pass
    s.arm_strong_on = bool(raw.get("arm_strong_on", s.arm_strong_on))
    s.arm_pressure_on = bool(raw.get("arm_pressure_on", s.arm_pressure_on))
    s.arm_strong_force = bool(raw.get("arm_strong_force", s.arm_strong_force))
    s.arm_pressure_force = bool(raw.get("arm_pressure_force", s.arm_pressure_force))
    s.arm_strong_bot = _bot(raw.get("arm_strong_bot"), s.arm_strong_bot)
    s.arm_pressure_bot = _bot(raw.get("arm_pressure_bot"), s.arm_pressure_bot)
    s.arm_live = bool(raw.get("arm_live", s.arm_live))
    s.arm_on = raw.get("arm_on") if raw.get("arm_on") in ("here", "desk") else s.arm_on
    try:
        s.arm_max_day = max(1, min(50, int(raw.get("arm_max_day", s.arm_max_day) or s.arm_max_day)))
        lo = max(0.0, min(1_000_000.0, float(raw.get("arm_price_min", s.arm_price_min) or 0.0)))
        hi = max(0.0, min(1_000_000.0, float(raw.get("arm_price_max", s.arm_price_max) or 0.0)))
        if hi and lo > hi:
            lo, hi = hi, lo
        s.arm_price_min, s.arm_price_max = lo, hi
        s.arm_live_max_day = max(1, min(10, int(raw.get("arm_live_max_day", s.arm_live_max_day) or s.arm_live_max_day)))
    except (TypeError, ValueError):
        pass
    s.arm_strong_stack = bool(raw.get("arm_strong_stack", s.arm_strong_stack))
    s.arm_strong_ready = bool(raw.get("arm_strong_ready", s.arm_strong_ready))
    try:
        s.arm_strong_widen = max(0, min(STACK_WIDEN_MAX, int(raw.get("arm_strong_widen", s.arm_strong_widen) or 0)))
        third = int(raw.get("arm_strong_third", s.arm_strong_third) or s.arm_strong_third)
        s.arm_strong_third = third if 3 <= third <= 200 else s.arm_strong_third
    except (TypeError, ValueError):
        pass
    s.arm_exclude = clean_symbols(raw.get("arm_exclude", s.arm_exclude))
    s.defaults_v = DEFAULTS_V
    return s


#: The most fixed stocks the auto-arm keeps away from.
EXCLUDE_MAX = 250


def clean_symbols(raw) -> list[str]:
    """Upper-case NSE symbols, no repeats, in order; a string is split on commas / spaces / new lines."""
    if isinstance(raw, str):
        raw = raw.replace(",", " ").split()
    out: list[str] = []
    for item in raw or []:
        name = str(item or "").strip().upper()
        if name and name.replace("-", "").replace("&", "").replace("_", "").isalnum() and name not in out:
            out.append(name)
    return out[:EXCLUDE_MAX]


#: The most widening candles a condition can ask for (chop_scan.WIDEN_MAX counts no further).
STACK_WIDEN_MAX = 30


def stack_needed(s: Settings) -> bool:
    """The Trend quality auto-arm asks for the three-SMA stack (or widening gaps)."""
    return bool(getattr(s, "arm_strong_stack", False) or int(getattr(s, "arm_strong_widen", 0) or 0) > 0)


def stack_refusal(row: dict, side: str, stack: bool, widen: int) -> str | None:
    """Why a strong-trend row fails the three-SMA condition, else None. `side` UP / DOWN (the trend's way).
    Widening N > 0 needs the stack too. A row with no three-SMA read (the scan had no third SMA, or it is not formed)
    never passes a set condition."""
    widen = int(widen or 0)
    if not stack and widen <= 0:
        return None
    if not row.get("sma_third"):
        return "the Trend quality scan had no third SMA"
    want = "BULLISH" if side == "UP" else "BEARISH"
    got = row.get("stack3")
    if got != want:
        if row.get("gap_slow_third_pct") is None:
            return f"SMA {row.get('sma_third')} not formed yet"
        return "the three SMAs are not stacked " + ("up" if side == "UP" else "down")
    have = int(row.get("widen_candles") or 0)
    if widen > 0 and have < widen:
        return f"gaps widening {have} candle(s), need {widen}"
    return None


def _bot(raw, default: int) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return default
    return n if 1 <= n <= 5 else default


def load() -> Settings:
    try:
        return clean(json.loads(settings_path().read_text()))
    except FileNotFoundError:
        return Settings()
    except Exception:  # noqa: BLE001
        log.exception("could not read the scalp alert settings")
        return Settings()


def save(raw: dict) -> Settings:
    s = clean({**asdict(load()), **{k: v for k, v in raw.items() if v is not None}})
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(s)))
    return s


def log_path() -> Path:
    return settings_path().with_name("scalp_alerts_log.json")


def _load_log() -> None:
    """Read the saved `recent` / `last` once (a restart keeps the day's story). Never raises."""
    global _log_loaded
    if _log_loaded:
        return
    _log_loaded = True
    try:
        data = json.loads(log_path().read_text())
        recent[:] = list(data.get("recent") or [])[:50] + [r for r in recent if r not in (data.get("recent") or [])]
        for kind, row in (data.get("last") or {}).items():
            last.setdefault(kind, row)
    except FileNotFoundError:
        return
    except Exception:  # noqa: BLE001
        log.exception("could not read the scalp alert log")


def _save_log() -> None:
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"recent": recent[:50], "last": last}, default=str))
    except Exception:  # noqa: BLE001
        log.exception("could not save the scalp alert log")


def _delivery(result) -> tuple[bool, str | None]:
    """(sent?, why not) from alert_notifier's DeliveryResult; anything without `ok` counts as sent (tests)."""
    ok = getattr(result, "ok", True)
    if ok:
        return True, None
    why = getattr(result, "skipped_reason", None) or getattr(result, "error", None) or "Telegram refused the message"
    return False, str(why)[:200]


def _note(kind: str, now: dt.datetime, **row) -> None:
    last[kind] = {"at": now.isoformat(timespec="seconds"), **row}
    _save_log()


def _sent(kind: str, now: dt.datetime) -> dict[tuple[str, str], str]:
    book = _SENT[kind]
    for day in [d for d in book if d != now.date()]:
        book.pop(day, None)
    return book.setdefault(now.date(), {})


def _mark(kind: str, picks: list[dict], now: dt.datetime, failed: str | None = None) -> None:
    """Note the picks in `recent`; only a message Telegram took counts as sent for the day (`_SENT`), so a failed
    one is tried again on the next scan."""
    book = _sent(kind, now)
    for p in picks:
        if failed is None:
            book[(p["symbol"], p["side"])] = now.strftime("%H:%M")
        recent.insert(0, {"at": now.isoformat(timespec="seconds"), "kind": kind, **p, **({"failed": failed} if failed else {})})
    del recent[50:]


def _num(value) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def strong_picks(rows: list[dict], s: Settings, now: dt.datetime, alerting: bool = True) -> list[dict]:
    """The strong-trend stocks to alert now: enough checks passed, the side wanted, not sent before today.
    `alerting=False` (auto_arm.py): every stock passing the thresholds, whether the alert is on or sent already."""
    if alerting and not s.strong_on:
        return []
    sent = _sent("strong", now) if alerting else {}
    out = []
    for r in rows:
        trend = r.get("trend")
        if trend not in ("STRONG_BULLISH", "STRONG_BEARISH"):
            continue
        side = "UP" if trend == "STRONG_BULLISH" else "DOWN"
        if s.strong_side != "BOTH" and s.strong_side != side:
            continue
        checks = r.get("trend_checks") or {}
        passed = [k for k, ok in checks.items() if ok]
        missed = [k for k, ok in checks.items() if not ok]
        if len(passed) < s.strong_min_checks or (r.get("symbol"), side) in sent:
            continue
        out.append({
            "symbol": r.get("symbol"), "side": side, "price": _num(r.get("ltp")), "passed": len(passed),
            "of": len(checks), "missed": missed, "minutes": r.get("minutes"), "move_pct": _num(r.get("day_move_pct")),
            # The three-SMA read the auto-arm's stack condition judges (auto_arm.candidates).
            "sma_third": r.get("sma_third"), "stack3": r.get("stack3"), "widen_candles": r.get("widen_candles"),
            "gap_slow_third_pct": r.get("gap_slow_third_pct"),
        })
    out.sort(key=lambda p: (-p["passed"], -abs(p["move_pct"] or 0.0)))
    return out[:MAX_NAMES] if alerting else out


def strong_text(picks: list[dict]) -> str:
    lines = [f"📈 Strong trend ({len(picks)} stock{'' if len(picks) == 1 else 's'}) — Scalp, Trend quality"]
    for p in picks:
        arrow = "▲ UP" if p["side"] == "UP" else "▼ DOWN"
        price = f"₹{p['price']:.2f}" if p["price"] is not None else "price n/a"
        move = f" · day {p['move_pct']:+.2f}%" if p["move_pct"] is not None else ""
        missed = ", ".join(CHECK_WORDS.get(k, k) for k in p["missed"]) or "none"
        lines.append(f"{p['symbol']} {arrow} · {price}{move} · {p['passed']} of {p['of']} checks · missed: {missed}")
    lines.append("Information only: no order was placed.")
    return "\n".join(lines)


MAX_RVOL = 100.0


def rvol_ok(rvol, need: float) -> bool:
    """Volume vs usual at least `need` (0 = any; an unknown volume vs usual never passes a set floor)."""
    if not need or need <= 0:
        return True
    value = _num(rvol)
    return value is not None and value >= need


def _flow(value) -> float | None:
    v = _num(value)
    return v if v is not None and 0.0 <= v <= 100.0 else None


def control_side(row: dict, basis: str, wait_pct: float, flow_pct: float) -> tuple[str, float | None, float | None] | None:
    """(BUY / SELL, waiting % on that side, executed % on that side) when the row's buyers or sellers are in control
    by `basis`: WAITING orders at least `wait_pct` %, EXECUTED volume (`flow_buy`) at least `flow_pct` %, or BOTH on
    the same side. None otherwise (an unknown read never passes)."""
    share = usable_share(row.get("buy_share"))
    flow = _flow(row.get("flow_buy"))
    wait_side = flow_side = None
    if share is not None:
        if share * 100.0 >= wait_pct:
            wait_side = "BUY"
        elif (1.0 - share) * 100.0 >= wait_pct:
            wait_side = "SELL"
    if flow is not None:
        if flow >= flow_pct:
            flow_side = "BUY"
        elif 100.0 - flow >= flow_pct:
            flow_side = "SELL"
    if basis == "EXECUTED":
        side = flow_side
    elif basis == "BOTH":
        side = wait_side if wait_side is not None and wait_side == flow_side else None
    else:
        side = wait_side
    if side is None:
        return None
    wait = None if share is None else round((share if side == "BUY" else 1.0 - share) * 100.0, 1)
    done = None if flow is None else round(flow if side == "BUY" else 100.0 - flow, 1)
    return side, wait, done


def basis_words(s) -> str:
    """The rule in a few words, for the alert's headline."""
    basis = getattr(s, "pressure_basis", "WAITING")
    if basis == "EXECUTED":
        return f"executed volume {s.pressure_flow_pct:g}% or more"
    if basis == "BOTH":
        return f"waiting orders {s.pressure_pct:g}% and executed volume {s.pressure_flow_pct:g}% or more"
    return f"{s.pressure_pct:g}% or more"


def pressure_picks(rows: list[dict], s: Settings, now: dt.datetime, alerting: bool = True) -> list[dict]:
    """The stocks whose buyers (or sellers) hold at least `pressure_pct` % of the waiting orders, not sent today.
    `alerting=False` (auto_arm.py): every stock passing the thresholds, whether the alert is on or sent already."""
    if alerting and not s.pressure_on:
        return []
    sent = _sent("pressure", now) if alerting else {}
    basis = s.pressure_basis
    out = []
    for r in rows:
        got = control_side(r, basis, s.pressure_pct, s.pressure_flow_pct)
        if got is None:
            continue
        side, wait, done = got
        if s.pressure_side != "BOTH" and s.pressure_side != side:
            continue
        if (_num(r.get("value_cr")) or 0.0) < s.pressure_min_value_cr or (r.get("symbol"), side) in sent:
            continue
        if not rvol_ok(r.get("rvol"), s.pressure_min_rvol):
            continue
        pct = done if basis == "EXECUTED" else wait
        out.append({
            "symbol": r.get("symbol"), "side": side, "pct": pct, "wait_pct": wait, "flow_pct": done,
            "price": _num(r.get("ltp")),
            "change_pct": _num(r.get("change_pct")), "rvol": _num(r.get("rvol")), "value_cr": _num(r.get("value_cr")),
        })
    out.sort(key=lambda p: -p["pct"])
    return out[:MAX_NAMES] if alerting else out


def pressure_text(picks: list[dict], s: Settings) -> str:
    floor = f", volume ≥ {s.pressure_min_rvol:g}× usual" if s.pressure_min_rvol > 0 else ""
    lines = [f"⚖️ Buyers / sellers in control, {basis_words(s)}{floor} ({len(picks)}) — Scalp, Most active"]
    for p in picks:
        who = "🟢 Buyers" if p["side"] == "BUY" else "🔴 Sellers"
        reads = []
        if p.get("wait_pct") is not None:
            # Waiting orders only (the old message): just the share; with an executed read, both named.
            reads.append(f"{p['wait_pct']:.0f}%" if p.get("flow_pct") is None else f"{p['wait_pct']:.0f}% waiting")
        if p.get("flow_pct") is not None:
            reads.append(f"{p['flow_pct']:.0f}% executed")
        who = f"{who} {' / '.join(reads)}" if reads else who
        price = f"₹{p['price']:.2f}" if p["price"] is not None else "price n/a"
        move = f" · day {p['change_pct']:+.2f}%" if p["change_pct"] is not None else ""
        rvol = f" · volume {p['rvol']:.1f}× usual" if p["rvol"] is not None else ""
        money = f" · ₹{p['value_cr']:.1f} cr traded" if p.get("value_cr") is not None else ""
        lines.append(f"{p['symbol']} · {who} · {price}{move}{rvol}{money}")
    lines.append("Waiting = share of the orders in the order book; executed = share of the shares traded at market "
                 "(estimated). Information only: no order was placed.")
    return "\n".join(lines)


async def after_trend_scan(snapshot: dict, send, now: dt.datetime | None = None) -> list[dict]:
    """Strong-trend alert for a finished Trend quality pass. Returns the stocks alerted. Never raises."""
    try:
        now = now or dt.datetime.now(IST)
        if not market_is_open(now):
            return []
        _load_log()
        s, rows = load(), snapshot.get("rows") or []
        matched = len(strong_picks(rows, s, now, alerting=False))
        picks = strong_picks(rows, s, now)
        sent, why = True, None
        if picks:
            sent, why = _delivery(await send(strong_text(picks)))
            _mark("strong", picks, now, failed=why)
        _note("strong", now, on=s.strong_on, rows=len(rows), matched=matched, new=len(picks), sent=bool(picks) and sent, error=why)
        return picks if sent else []
    except Exception:  # noqa: BLE001
        log.exception("strong-trend alert failed")
        return []


async def after_active_scan(snapshot: dict, send, now: dt.datetime | None = None) -> list[dict]:
    """Buyer / seller alert for a finished Most active scan. Returns the stocks alerted. Never raises."""
    try:
        now = now or dt.datetime.now(IST)
        if not market_is_open(now):
            return []
        _load_log()
        s, rows = load(), snapshot.get("rows") or []
        matched = len(pressure_picks(rows, s, now, alerting=False))
        picks = pressure_picks(rows, s, now)
        sent, why = True, None
        if picks:
            sent, why = _delivery(await send(pressure_text(picks, s)))
            _mark("pressure", picks, now, failed=why)
        _note("pressure", now, on=s.pressure_on, rows=len(rows), matched=matched, new=len(picks), sent=bool(picks) and sent, error=why)
        return picks if sent else []
    except Exception:  # noqa: BLE001
        log.exception("buyer / seller alert failed")
        return []


def view() -> dict:
    import auto_arm

    _load_log()
    import server_role

    # desk_link: this backtest server can arm the main desk's bots (the "Arm on" choice is shown).
    desk_link = server_role.is_backtest() and bool(server_role.link_token())
    return {**asdict(load()), "recent": recent[:20], "last": last, "max_names": MAX_NAMES, "auto_arm": auto_arm.view(),
            "desk_link": desk_link}
