"""Missed entries of a backtest: every signal the bot did not turn into a trade, and why (owner's request).

With many entry checks ticked most signals are refused, and nothing kept the refusals: the owner could not see how many
trades the VWAP check, the RSI range, the cumulative delta or a short wallet cost him. Each time `apply_signal` refuses
an entry the engine notes it here (`Book.note`): the stock, the side, what asked for the trade, the price and every
reason, sorted into plain groups (`reasons_of`). A signal that is asked again on the next candles for the same reasons
is one missed entry, not many (`asks` counts the tries); when the bot does enter that stock on that side later the same
day, the miss is marked "entered later" (`Book.entered`), so a delay is told apart from a trade never taken.

A replay saves its day's misses with the run (`save`, `skip_log.db` next to the SMA DB, `SKIP_LOG_FILE`) together with
what the price did afterwards (`outcome`: the move to the day's end and the best / worst on the way, signed the trade's
way), and `analyze` adds them up by reason, stock, day and hour for the run's Analysis page.

Display only: nothing in the strategy reads it, and it never places, changes or holds back an order.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import sqlite3
import threading
from pathlib import Path

log = logging.getLogger("sma.skiplog")
_lock = threading.Lock()

#: Episodes one engine keeps (a day of a backtest, or a live day).
KEEP = 4000
#: A refusal this long after the last one of the same stock, side and reasons is a new missed entry.
GAP_SEC = 45 * 60

#: (code, label, group, pattern at the start of a reason). Read in order; the first match names the reason.
_RULES: tuple[tuple[str, str, str, str], ...] = (
    ("cutoff", "After the entry cut-off time", "limit", r"no new entries after"),
    ("wallet", "Wallet balance not enough", "limit", r"wallet"),
    ("trade_cap", "Day's trade cap reached", "limit", r"trade cap|max_trades_per_day"),
    ("stock_cap", "Per-stock trade cap reached", "limit", r".*per-stock cap"),
    ("loss_pause", "Paused after losses in a row", "limit", r".*loss(es)? in a row|.*losing trades"),
    ("wait_after_exit", "Waiting N candles after an exit", "limit", r".*waits? \d+ (more )?candle"),
    ("recovery_block", "Stock blocked after an emergency exit", "limit", r"no new trade in this stock today"),
    ("only_rule", "Another rule owns the entries (only the stack / setups / trend / news)", "limit", r"only the "),
    ("adx", "ADX too low", "check", r"ADX"),
    ("vwap", "VWAP", "check", r"VWAP"),
    ("volume", "Volume", "check", r"Volume"),
    ("density", "Candle density", "check", r"Density|Candle density|Tick density"),
    ("rsi", "RSI range", "check", r"RSI"),
    ("bollinger", "Bollinger", "check", r"Bollinger|BB "),
    ("gap", "SMA gap range", "check", r"SMA gap|Gap"),
    ("candle_dir", "Candle direction", "check", r"Candle direction|Candles?:|last \d+ candle"),
    ("ema", "EMA", "check", r"EMA"),
    ("macd", "MACD", "check", r"MACD"),
    ("cvd", "Cumulative delta", "check", r"Cumulative delta|CVD"),
    ("supertrend", "Supertrend", "check", r"Supertrend"),
    ("level", "Price level", "check", r"Price level"),
    ("fresh", "Fresh trend", "check", r"Fresh trend"),
    ("sideways", "Sideways candles", "check", r"Sideways"),
    ("stretch", "Don't chase (stretched)", "check", r"Stretch"),
    ("room", "Room and reward", "check", r"Room"),
    ("fib", "Fibonacci zone", "check", r"Fibonacci"),
    ("high52", "52-week high", "check", r"52-week"),
    ("opening", "Opening range", "check", r"opening "),
    ("small_candles", "Smaller candles' colour", "check", r"smaller candles"),
    ("pattern", "Candle pattern", "check", r"candle pattern"),
    ("indicators", "Chart indicators", "check", r"Indicators:"),
    ("index", "Nifty direction", "check", r"NIFTY|Nifty"),
    ("flow", "Executed volume", "check", r"executed volume"),
    ("order_flow", "Order-flow check (waiting / executed)", "check", r"order-flow check"),
    ("live_sma", "Live SMA re-check", "check", r"live SMA|Live SMA"),
    ("most_active", "Most active waiting orders", "check", r".*Most active entry check|no Most active read"),
    ("not_ready", "Indicators not ready", "other", r"filters need more candles|ATR not ready|.*is not ready|.*not loaded yet"),
    ("broker", "Order refused", "other", r"Groww|order"),
)
_COMPILED = tuple((code, label, group, re.compile(rf"^(?:{pat})", re.I)) for code, label, group, pat in _RULES)
_FRESH_PART = re.compile(r"^(no SMA cross|VWAP not known|price .* are not both|SMA gap .* is not wider|volume (vs usual|[\d.]+× usual))", re.I)
LABELS = {code: label for code, label, _g, _p in _RULES} | {"other": "Other"}
GROUPS = {code: group for code, _l, group, _p in _RULES} | {"other": "other"}


def reasons_of(text: str) -> list[dict]:
    """The reasons in one refusal text, each {code, label, detail}. Reasons are joined with "; "; a part that names no
    known reason belongs to the one before it (some reasons use "; " inside)."""
    out: list[dict] = []
    for part in [p.strip() for p in str(text or "").split(";") if p.strip()]:
        if out and out[-1]["code"] == "fresh" and _FRESH_PART.match(part):
            out[-1]["detail"] += f"; {part}"  # the fresh-trend check lists its own parts with "; "
            continue
        hit = next(((c, lab) for c, lab, _g, rx in _COMPILED if rx.match(part)), None)
        if hit is None and out:
            out[-1]["detail"] += f"; {part}"
            continue
        code, label = hit or ("other", "Other")
        if any(r["code"] == code for r in out):
            next(r for r in out if r["code"] == code)["detail"] += f"; {part}"
            continue
        out.append({"code": code, "label": label, "detail": part})
    return out


def refusal(signal: str, result: str) -> tuple[str, bool] | None:
    """(the reason text, an open trade was closed first) when `result` says the entry was not taken, else None."""
    text = str(result or "")
    for head, closed in ((f"{signal} ignored — ", False), (f"closed on {signal} — ", True),
                         ("closed on cross — ", True), ("entry blocked — ", False), ("blocked — ", False),
                         ("skipped — ", False)):
        if text.startswith(head):
            return text[len(head):], closed
    return None



# ---- received vs needed ------------------------------------------------------------------------------------------------
_N = r"([+-]?\d[\d,]*(?:\.\d+)?)"


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _m(name: str, got, need=None, unit: str = "", need_text: str = "", got_text: str = "") -> dict:
    """One number a check read: what it got and what it needed (owner's request: the list showed only the needed one)."""
    got_v = None if got is None else round(float(got), 4)
    need_v = None if need is None else round(float(need), 4)
    if not got_text:
        got_text = "no reading" if got_v is None else f"{got_v:g}{unit}"
    if not need_text and need_v is not None:
        need_text = f"{need_v:g}{unit}"
    return {"name": name, "got": got_v, "need": need_v, "unit": unit, "got_text": got_text, "need_text": need_text}


def measures(code: str, detail: str) -> list[dict]:
    """The numbers in one refusal's words: each {name, got, need, unit, got_text, need_text}; got None = no reading.

    Read from the saved text, so runs saved before this also show them. A reason with no number in its words gives []."""
    d = str(detail or "")
    out: list[dict] = []
    try:
        if code == "order_flow":
            for part in re.split(r";\s*", d):
                need = re.search(r"needs\s+" + _N + r"%", part)
                needv = _num(need.group(1)) if need else None
                kind = "executed" if "executed" in part else "waiting" if "waiting" in part else None
                if kind is None:
                    continue
                got = re.search(r"(?:executed|waiting) (?:buyers|sellers) " + _N + r"%", part)
                out.append(_m(f"{kind.capitalize()} share", _num(got.group(1)) if got else None, needv, "%",
                              need_text=f"≥ {needv:g}%" if needv is not None else ""))
            return out
        if code == "most_active":
            got = re.search(r"(?:buyers|sellers) " + _N + r"% at \S+, under " + _N + "%", d)
            if got:
                return [_m("Waiting share", _num(got.group(1)), _num(got.group(2)), "%", need_text=f"≥ {_num(got.group(2)):g}%")]
            if "no Most active read" in d:
                return [_m("Waiting share", None)]
            return []
        if code == "flow":
            got = re.search(r"did only " + _N + r"% .*\(need " + _N + r"%\)", d)
            if got:
                return [_m("Executed share", _num(got.group(1)), _num(got.group(2)), "%", need_text=f"≥ {_num(got.group(2)):g}%")]
            if "too little volume" in d:
                return [_m("Executed share", None)]
            return []
        if code == "density":
            got = re.search(r"density " + _N + r"% is below " + _N + "%", d, re.I)
            return [_m("Density", _num(got.group(1)), _num(got.group(2)), "%", need_text=f"≥ {_num(got.group(2)):g}%")] if got else []
        if code == "adx":
            got = re.search(r"ADX " + _N + r" (?:is )?below " + _N, d)
            if got:
                return [_m("ADX", _num(got.group(1)), _num(got.group(2)), need_text=f"≥ {_num(got.group(2)):g}")]
            return [_m("ADX", None)] if "not" in d else []
        if code == "rsi":
            got = re.search(r"RSI " + _N + r" is outside " + _N + r"[–-]" + _N, d)
            if got:
                return [_m("RSI", _num(got.group(1)), None, need_text=f"{_num(got.group(2)):g}–{_num(got.group(3)):g}")]
            return []
        if code == "vwap":
            got = re.search(r"VWAP: " + _N + r" is (below|above) " + _N, d)
            if got:
                px, vw = _num(got.group(1)), _num(got.group(3))
                gap = (px - vw) / vw * 100 if vw else 0.0
                want = "above" if got.group(2) == "below" else "below"
                return [_m("Price vs VWAP", gap, 0.0, "%", got_text=f"{gap:+.2f}% ({px:g} vs {vw:g})",
                           need_text=f"{want} VWAP")]
            return [_m("Price vs VWAP", None)] if "not ready" in d else []
        if code == "volume":
            got = re.search(r"volume " + _N + r" is below " + _N + r"× the \d+-candle average " + _N, d, re.I)
            if got:
                cur, ratio, avg = _num(got.group(1)), _num(got.group(2)), _num(got.group(3))
                return [_m("Volume vs average", cur / avg if avg else 0.0, ratio, "×", need_text=f"≥ {ratio:g}×")]
            return []
        if code == "gap":
            got = re.search(r"SMA gap " + _N + r"% is outside the \w+ range " + _N + r"% to " + _N + "%", d)
            if got:
                return [_m("SMA gap", _num(got.group(1)), None, "%", need_text=f"{_num(got.group(2)):g}% to {_num(got.group(3)):g}%")]
            return []
        if code == "cvd":
            got = re.search(r"has not (risen|fallen) since .*\(" + _N + r"\)\s*$", d)
            if got:
                v = _num(got.group(2))
                return [_m("Delta change", v, 0.0, got_text=f"{v:+,.0f}", need_text="above 0" if got.group(1) == "risen" else "below 0")]
            return []
        if code == "ema":
            got = re.search(r"EMA \d+ " + _N + r" is not (above|below) EMA \d+ " + _N, d)
            if got:
                a, b = _num(got.group(1)), _num(got.group(3))
                gap = (a - b) / b * 100 if b else 0.0
                return [_m("EMA fast vs slow", gap, 0.0, "%", got_text=f"{gap:+.2f}%", need_text=f"{got.group(2)} 0%")]
            return []
        # Anything else that says "X … below / under / above Y" or "needs Y".
        got = re.search(_N + r"\s*(%|×)?\s+(?:is\s+)?(?:below|under|above|over)\s+" + _N + r"\s*(%|×)?", d)
        if got:
            unit = got.group(2) or got.group(4) or ""
            return [_m("Value", _num(got.group(1)), _num(got.group(3)), unit)]
    except Exception:  # noqa: BLE001 - the numbers are a help, never a reason to fail the page
        return []
    return out

class Book:
    """One engine's missed entries (memory): refusals grouped into episodes."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self._open: dict[tuple[str, str], dict] = {}
        self.day: str | None = None

    def note(self, symbol: str, side: str, why: str, price: float | None, ts: float, text: str, closed: bool = False,
             mode: str = "PAPER") -> None:
        try:
            symbol, ts = (symbol or "").upper(), int(ts)
            day = _day_of(ts)
            if day != self.day:
                # A live bot runs for days: each IST day starts a fresh list (the earlier one is saved, save_live).
                self.rows, self._open, self.day = [], {}, day
            reasons = reasons_of(text)
            if not symbol or not reasons:
                return
            codes = sorted(r["code"] for r in reasons)
            last = self._open.get((symbol, side))
            if last is not None and last["codes"] == codes and 0 <= ts - last["last_ts"] <= GAP_SEC and not last.get("entered_ts"):
                last["asks"] += 1
                last["last_ts"] = ts
                last["reasons"] = reasons
                return
            if len(self.rows) >= KEEP:
                return
            row = {"symbol": symbol, "side": side, "why": why or "", "ts": ts, "last_ts": ts, "asks": 1,
                   "price": round(float(price), 2) if price else None, "codes": codes, "reasons": reasons,
                   "closed": bool(closed), "entered_ts": None, "mode": (mode or "PAPER").upper()}
            self.rows.append(row)
            self._open[(symbol, side)] = row
        except Exception:  # noqa: BLE001 - the log must never hurt the bot
            log.exception("could not note a missed entry")

    def entered(self, symbol: str, side: str, ts: float) -> None:
        """A trade opened: the stock's waiting miss on that side was only a delay."""
        row = self._open.pop(((symbol or "").upper(), side), None)
        if row is not None and not row.get("entered_ts"):
            row["entered_ts"] = int(ts)

    def clear(self) -> None:
        self.rows, self._open, self.day = [], {}, None


# ---- live bots ---------------------------------------------------------------------------------------------------------
#: A live desk's book is kept under a negative "run id": -(bot × 10 + book), book 1 LIVE / 2 PAPER / 3 RESEARCH.
BOOKS = {"LIVE": 1, "PAPER": 2, "RESEARCH": 3}


def live_key(bot: int, mode: str) -> int:
    return -(int(bot) * 10 + BOOKS.get((mode or "PAPER").upper(), 2))


def save_live(bot: int, book: "Book", tapes: dict | None = None) -> int:
    """Store a live desk's misses so far (replacing what was saved before), each with the price move since then."""
    groups: dict[str, list[dict]] = {}
    for r in list(book.rows):
        row = dict(r)
        row["after"] = outcome(r, (tapes or {}).get(r["symbol"]))
        groups.setdefault(row.get("mode") or "PAPER", []).append(row)
    return sum(save(live_key(bot, mode), bot, rows) for mode, rows in groups.items())


def live_days(key: int, limit: int = 30) -> list[str]:
    """The days a live book has missed entries saved, newest first."""
    try:
        with _lock, _connect() as con:
            got = con.execute("SELECT DISTINCT day FROM skips WHERE run_id = ? ORDER BY day DESC LIMIT ?",
                              (int(key), int(limit))).fetchall()
        return [r["day"] for r in got]
    except Exception:  # noqa: BLE001
        return []


def for_day(key: int, day: str) -> list[dict]:
    return [r for r in for_run(key) if r.get("day") == day]


def outcome(row: dict, tape) -> dict | None:
    """What the price did after a miss, from the stock's 1-minute candles of that day: the move to the day's last
    candle and the best / worst on the way, in % of the price then, signed the trade's way (+ = it would have paid)."""
    try:
        price = float(row.get("price") or 0)
        if price <= 0 or tape is None or getattr(tape, "empty", True):
            return None
        ts = tape["ts"].astype("int64")
        day_end = (int(row["ts"]) // 86400 + 1) * 86400 + 86400  # generous: cut by the day below
        after = tape[(ts > int(row["ts"])) & (ts < day_end)]
        if after.empty:
            return None
        from groww_client import IST

        day = dt.datetime.fromtimestamp(int(row["ts"]), IST).date()
        same = [dt.datetime.fromtimestamp(int(t), IST).date() == day for t in after["ts"]]
        after = after[same]
        if after.empty:
            return None
        sign = 1.0 if row["side"] == "LONG" else -1.0
        hi, lo, end = float(after["high"].max()), float(after["low"].min()), float(after["close"].iloc[-1])
        best = (hi - price) if sign > 0 else (price - lo)
        worst = (lo - price) if sign > 0 else (price - hi)
        return {"end_pct": round(sign * (end - price) / price * 100, 3), "best_pct": round(best / price * 100, 3),
                "worst_pct": round(worst / price * 100, 3)}
    except Exception:  # noqa: BLE001
        return None


# ---- storage ---------------------------------------------------------------------------------------------------------
def path() -> Path:
    """SKIP_LOG_FILE, else next to the SMA terminal's SQLite file (the Fly volume), else here."""
    explicit = os.environ.get("SKIP_LOG_FILE", "").strip()
    if explicit:
        return Path(explicit)
    try:
        from database import database_url

        url = database_url()
    except Exception:  # noqa: BLE001
        url = ""
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):]).with_name("skip_log.db")
    return Path("skip_log.db")


def _connect() -> sqlite3.Connection:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(file, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS skips (
            run_id INTEGER NOT NULL,
            bot INTEGER,
            day TEXT NOT NULL,
            ts INTEGER NOT NULL,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL,
            data TEXT NOT NULL,
            PRIMARY KEY (run_id, symbol, ts, side)
        );
        CREATE INDEX IF NOT EXISTS skips_day ON skips (run_id, day);
        """
    )
    return con


def _day_of(ts: int) -> str:
    from groww_client import IST

    return dt.datetime.fromtimestamp(int(ts), IST).date().isoformat()


def save(run_id: int, bot: int, rows: list[dict]) -> int:
    """Store (or replace) a run's missed entries. Never raises."""
    data = [(int(run_id), int(bot), _day_of(r["ts"]), int(r["ts"]), r["symbol"], r["side"],
             json.dumps({k: v for k, v in r.items() if k != "codes"}, separators=(",", ":"))) for r in rows]
    if not data:
        return 0
    try:
        with _lock, _connect() as con:
            con.executemany(
                "INSERT OR REPLACE INTO skips (run_id, bot, day, ts, symbol, side, data) VALUES (?, ?, ?, ?, ?, ?, ?)", data
            )
        return len(data)
    except Exception:  # noqa: BLE001
        log.exception("could not save run %s's missed entries", run_id)
        return 0


def delete_run(run_id: int, days: list[str] | None = None) -> int:
    try:
        with _lock, _connect() as con:
            if days is None:
                cur = con.execute("DELETE FROM skips WHERE run_id = ?", (int(run_id),))
            else:
                cur = con.executemany("DELETE FROM skips WHERE run_id = ? AND day = ?", [(int(run_id), d) for d in days])
            return int(cur.rowcount or 0)
    except Exception:  # noqa: BLE001
        log.exception("could not drop run %s's missed entries", run_id)
        return 0


def for_run(run_id: int) -> list[dict]:
    try:
        with _lock, _connect() as con:
            got = con.execute("SELECT day, data FROM skips WHERE run_id = ? ORDER BY ts, symbol", (int(run_id),)).fetchall()
    except Exception:  # noqa: BLE001
        log.exception("could not read run %s's missed entries", run_id)
        return []
    out = []
    for r in got:
        try:
            row = json.loads(r["data"])
        except ValueError:
            continue
        row["day"] = r["day"]
        out.append(row)
    return out


# ---- analysis --------------------------------------------------------------------------------------------------------
def _clock(ts: int | None) -> str | None:
    if not ts:
        return None
    from groww_client import IST

    return dt.datetime.fromtimestamp(int(ts), IST).strftime("%H:%M")


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 3) if values else None


def _tally(rows: list[dict]) -> dict:
    ends = [r["after"]["end_pct"] for r in rows if r.get("after")]
    bests = [r["after"]["best_pct"] for r in rows if r.get("after")]
    return {"missed": len(rows), "never": sum(1 for r in rows if not r.get("entered_ts")),
            "later": sum(1 for r in rows if r.get("entered_ts")), "asks": sum(int(r.get("asks") or 1) for r in rows),
            "measured": len(ends), "paid": sum(1 for v in ends if v > 0),
            "paid_pct": round(sum(1 for v in ends if v > 0) / len(ends) * 100, 1) if ends else None,
            "avg_end_pct": _avg(ends), "avg_best_pct": _avg(bests)}


def analyze(rows: list[dict], trades: int = 0) -> dict:
    """A run's missed entries added up: totals, by reason (every reason a miss names, and the misses it alone caused),
    by reason group, stock, day and half hour, plus plain-words lines."""
    for r in rows:
        r["at"], r["last_at"], r["entered_at"] = _clock(r.get("ts")), _clock(r.get("last_ts")), _clock(r.get("entered_ts"))
        r["codes"] = [x["code"] for x in r.get("reasons") or []]
        for x in r.get("reasons") or []:
            x["measures"] = measures(x.get("code", ""), x.get("detail", ""))
    never = [r for r in rows if not r.get("entered_ts")]
    by_reason: dict[str, list[dict]] = {}
    for r in rows:
        for code in r["codes"]:
            by_reason.setdefault(code, []).append(r)
    reasons = []
    for code, got in by_reason.items():
        alone = [r for r in got if len(r["codes"]) == 1]
        t = _tally(got)
        reasons.append({"code": code, "label": LABELS.get(code, code), "group": GROUPS.get(code, "other"), **t,
                        "alone": len(alone), "alone_never": sum(1 for r in alone if not r.get("entered_ts")),
                        "share_pct": round(len(got) / len(rows) * 100, 1) if rows else 0.0})
    reasons.sort(key=lambda x: (-x["missed"], x["label"]))

    def split(key) -> list[dict]:
        box: dict[str, list[dict]] = {}
        for r in rows:
            box.setdefault(key(r), []).append(r)
        out = []
        for name, got in box.items():
            top: dict[str, int] = {}
            for r in got:
                for code in r["codes"]:
                    top[code] = top.get(code, 0) + 1
            first = max(top.items(), key=lambda kv: kv[1])[0] if top else None
            out.append({"name": name, **_tally(got), "top_reason": LABELS.get(first, first) if first else None})
        return out

    stocks = sorted(split(lambda r: r["symbol"]), key=lambda x: (-x["missed"], x["name"]))
    days = sorted(split(lambda r: r["day"]), key=lambda x: x["name"])
    hours = sorted(split(lambda r: f"{(r['at'] or '00:00')[:2]}:{'00' if int((r['at'] or '00:00')[3:]) < 30 else '30'}"),
                   key=lambda x: x["name"])
    groups = sorted(split(lambda r: "limit" if any(GROUPS.get(c) == "limit" for c in r["codes"]) else
                          ("check" if any(GROUPS.get(c) == "check" for c in r["codes"]) else "other")),
                    key=lambda x: -x["missed"])
    total = _tally(rows)
    lines: list[str] = []
    if not rows:
        lines.append("No missed entries were recorded for this run. Runs played before this log existed have none: run it again to see them.")
    else:
        signals = len(rows) + int(trades or 0)
        lines.append(
            f"The bot was asked to enter about {signals} times: {int(trades or 0)} became trades, {total['later']} were "
            f"refused at first and entered later the same day, and {total['never']} were never taken."
        )
        if reasons:
            top = reasons[0]
            lines.append(
                f"The reason met most often is {top['label']}: it was part of {top['missed']} missed entries "
                f"({top['share_pct']:g}%), and the only reason on {top['alone']} of them."
            )
        solo = sorted((r for r in reasons if r["alone_never"]), key=lambda x: -x["alone_never"])[:3]
        if solo:
            lines.append("Turned off alone, these would have let the most trades through: " + ", ".join(
                f"{r['label']} ({r['alone_never']})" for r in solo) + ". Every other miss had two or more reasons at once.")
        judged = [r for r in reasons if r["measured"] >= 5 and r["paid_pct"] is not None]
        if judged:
            good = max(judged, key=lambda x: x["paid_pct"])
            bad = min(judged, key=lambda x: x["paid_pct"])
            lines.append(
                f"Was the check right? After a miss for {bad['label']} the price went the trade's way to the day's end "
                f"only {bad['paid_pct']:g}% of the time (the check saved you); after {good['label']} it did "
                f"{good['paid_pct']:g}% of the time (average {good['avg_end_pct']:+g}%)."
                if good["code"] != bad["code"] else
                f"After a miss for {good['label']} the price went the trade's way to the day's end {good['paid_pct']:g}% "
                f"of the time (average {good['avg_end_pct']:+g}%)."
            )
        lines.append("The move after a miss is the plain price move to the end of that day, before charges and with no stop: a hint, not a backtest.")
    return {"total": {**total, "trades": int(trades or 0)}, "reasons": reasons, "groups": groups, "stocks": stocks,
            "days": days, "hours": hours, "rows": rows, "answer": lines}
