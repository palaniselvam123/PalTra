"""One-sided stocks (read-only; the Scalp page's "One-sided" tab, "Waiting orders"; the price half is `one_way.py`).

A one-sided market is one where nearly everyone wants the same side: buy orders waiting and almost no sell orders (or
the reverse). The extreme case is a stock locked at its upper or lower circuit, where only buy (or only sell) orders
are left in the book. This reads the Most active scan's rows, live (the scanner's last pass) and from the saved scans
(`scan_history`, kind `active`, from 2 Nov 2026), and sorts each stock into one group per side, strongest first:

* `LOCKED_UP` / `LOCKED_DOWN`: only buyers (sellers) waiting and the price at the upper (lower) circuit;
* `ONLY_BUYERS` / `ONLY_SELLERS`: only one side waiting, but the circuit price is not known (older saved scans) or the
  price is not at it;
* `NEAR_UP` / `NEAR_DOWN`: the price within `near` % of the upper (lower) circuit;
* `HEAVY_BUY` / `HEAVY_SELL`: one side holds at least `heavy` % of the waiting quantity.

Elsewhere a book with no orders on one side reads as "unknown" (`pressure_exit.usable_share`: often a bad quote); here
it is read from the saved quantities themselves (`buy_qty`, `sell_qty`), so a locked stock is found, not dropped. The
circuit prices come from Groww's quote when it gives them (`active_stocks.row_from_quote`); scans saved before that
have none, so they only show the order-book groups.

No Groww call, no order, nothing in the strategy reads it.
"""
from __future__ import annotations

import bisect
import threading

from active_study import CLOSE_FROM, MAX_DAYS, MIN_DAYS, _clock, _f

KINDS = ("LOCKED_UP", "ONLY_BUYERS", "NEAR_UP", "HEAVY_BUY", "LOCKED_DOWN", "ONLY_SELLERS", "NEAR_DOWN", "HEAVY_SELL")
SIDE_OF = {k: ("BUY" if k in ("LOCKED_UP", "ONLY_BUYERS", "NEAR_UP", "HEAVY_BUY") else "SELL") for k in KINDS}
# Strongest first per side (lower = stronger).
RANK = {"LOCKED_UP": 0, "ONLY_BUYERS": 1, "NEAR_UP": 2, "HEAVY_BUY": 3,
        "LOCKED_DOWN": 0, "ONLY_SELLERS": 1, "NEAR_DOWN": 2, "HEAVY_SELL": 3}
LABEL = {
    "LOCKED_UP": "Locked at upper circuit", "LOCKED_DOWN": "Locked at lower circuit",
    "ONLY_BUYERS": "Only buyers waiting", "ONLY_SELLERS": "Only sellers waiting",
    "NEAR_UP": "Near upper circuit", "NEAR_DOWN": "Near lower circuit",
    "HEAVY_BUY": "Buyers heavy", "HEAVY_SELL": "Sellers heavy",
}
DEFAULT_HEAVY = 90.0          # % of the waiting quantity on one side
DEFAULT_NEAR = 2.0            # % of the price from the circuit
AT_CIRCUIT = 0.0005           # within 0.05 % of the circuit price counts as at it (a tick or so)
HORIZONS = (30, 60)           # minutes after the first read
TOLERANCE_MIN = 6
SESSION_FROM, SESSION_TO = 9 * 60 + 15, 15 * 60 + 30
_lock = threading.Lock()
_cache: dict[tuple, dict] = {}


def raw_share(buy, sell) -> float | None:
    """Buyers' share of the waiting quantity, 0..1, one-sided books included (0 or 1). None when unknown."""
    b, s = _f(buy), _f(sell)
    if b is None or s is None or b < 0 or s < 0 or b + s <= 0:
        return None
    return b / (b + s)


def classify(row: dict, heavy: float = DEFAULT_HEAVY, near: float = DEFAULT_NEAR) -> str | None:
    """The strongest one-sided group of a Most active row (`KINDS`), or None."""
    ltp = _f(row.get("ltp"))
    share = raw_share(row.get("buy_qty"), row.get("sell_qty"))
    up, down = _f(row.get("upper_circuit")), _f(row.get("lower_circuit"))
    up = up if up and up > 0 else None
    down = down if down and down > 0 else None
    if share is not None and share >= 1.0:
        return "LOCKED_UP" if ltp and up and ltp >= up * (1 - AT_CIRCUIT) else "ONLY_BUYERS"
    if share is not None and share <= 0.0:
        return "LOCKED_DOWN" if ltp and down and ltp <= down * (1 + AT_CIRCUIT) else "ONLY_SELLERS"
    if ltp and up and (up - ltp) / ltp * 100 <= near:
        return "NEAR_UP"
    if ltp and down and (ltp - down) / ltp * 100 <= near:
        return "NEAR_DOWN"
    if share is not None and share * 100 >= heavy:
        return "HEAVY_BUY"
    if share is not None and (1 - share) * 100 >= heavy:
        return "HEAVY_SELL"
    return None


def circuit_gap(row: dict) -> tuple[float | None, float | None]:
    """% from the upper and the lower circuit (None when not known)."""
    ltp = _f(row.get("ltp"))
    up, down = _f(row.get("upper_circuit")), _f(row.get("lower_circuit"))
    to_up = round((up - ltp) / ltp * 100, 3) if ltp and up and up > 0 else None
    to_down = round((ltp - down) / ltp * 100, 3) if ltp and down and down > 0 else None
    return to_up, to_down


def live(rows: list[dict], heavy: float = DEFAULT_HEAVY, near: float = DEFAULT_NEAR) -> list[dict]:
    """The one-sided rows of one scan, strongest first, then by money traded."""
    out = []
    for row in rows:
        kind = classify(row, heavy, near)
        if kind is None:
            continue
        share = raw_share(row.get("buy_qty"), row.get("sell_qty"))
        to_up, to_down = circuit_gap(row)
        out.append({
            "symbol": row.get("symbol"), "kind": kind, "label": LABEL[kind], "side": SIDE_OF[kind],
            "ltp": _f(row.get("ltp")), "change_pct": _f(row.get("change_pct")), "value_cr": _f(row.get("value_cr")),
            "rvol": _f(row.get("rvol")), "buy_qty": row.get("buy_qty"), "sell_qty": row.get("sell_qty"),
            "buy_pct": round(share * 100, 1) if share is not None else None,
            "upper_circuit": _f(row.get("upper_circuit")), "lower_circuit": _f(row.get("lower_circuit")),
            "to_upper_pct": to_up, "to_lower_pct": to_down, "read_at": row.get("read_at"),
        })
    out.sort(key=lambda r: (RANK[r["kind"]], -(r["value_cr"] or 0)))
    return out


def _minute(t) -> int:
    return t.hour * 60 + t.minute


def _in_session(meta: dict) -> bool:
    t = _clock(meta.get("as_of"))
    return t is not None and SESSION_FROM <= _minute(t) < SESSION_TO


def _series(metas: list[dict], rows_of) -> dict[str, list[tuple[int, str, dict]]]:
    """Each stock's (minute, clock, row) over one day's in-session saved scans, in time order."""
    out: dict[str, list[tuple[int, str, dict]]] = {}
    for meta in sorted(metas, key=lambda m: m.get("as_of") or ""):
        start = _clock(meta.get("as_of"))
        if start is None or not _in_session(meta):
            continue
        for row in rows_of(meta):
            symbol = row.get("symbol")
            if not symbol or not _f(row.get("ltp")):
                continue
            read = _clock(row.get("read_at")) if row.get("read_at") else None
            t = read or start
            seq = out.setdefault(symbol, [])
            if seq and seq[-1][0] >= _minute(t):
                continue
            seq.append((_minute(t), t.strftime("%H:%M"), row))
    return out


def _frozen(series: dict) -> bool:
    """A day on which hardly any stock's price changed (`pressure_study.frozen`'s rule)."""
    from pressure_study import frozen  # noqa: PLC0415

    return frozen({k: (None, [_f(r.get("ltp")) for _, _, r in seq]) for k, seq in series.items()})


def _after(seq: list[tuple[int, str, dict]], i: int, minutes: int) -> float | None:
    times = [m for m, _, _ in seq]
    want = seq[i][0] + minutes
    j = bisect.bisect_left(times, want)
    best = None
    for k in (j - 1, j):
        if i < k < len(seq) and abs(times[k] - want) <= TOLERANCE_MIN:
            if best is None or abs(times[k] - want) < abs(times[best] - want):
                best = k
    return _f(seq[best][2].get("ltp")) if best is not None else None


def _pct(price, entry, sign) -> float | None:
    return round((price - entry) / entry * 100 * sign, 3) if price and entry else None


def day_rows(seq_by_symbol: dict, day: str, heavy: float, near: float) -> list[dict]:
    """Per stock and side: the first read in a one-sided group, the strongest group seen, how long it lasted and what
    the saved price did afterwards (signed the side's way: + = the way the orders pointed)."""
    rows = []
    for symbol, seq in seq_by_symbol.items():
        kinds = [classify(r, heavy, near) for _, _, r in seq]
        last_price = _f(seq[-1][2].get("ltp"))
        closed = seq[-1][0] >= CLOSE_FROM.hour * 60 + CLOSE_FROM.minute
        for side in ("BUY", "SELL"):
            hits = [i for i, k in enumerate(kinds) if k and SIDE_OF[k] == side]
            if not hits:
                continue
            i, sign = hits[0], (1 if side == "BUY" else -1)
            entry = _f(seq[i][2].get("ltp"))
            strongest = min((kinds[k] for k in hits), key=lambda k: RANK[k])
            prices = [_f(r.get("ltp")) for _, _, r in seq[i + 1:]]
            moves = [_pct(p, entry, sign) for p in prices if p]
            share = raw_share(seq[i][2].get("buy_qty"), seq[i][2].get("sell_qty"))
            rows.append({
                "day": day, "symbol": symbol, "side": side, "kind": strongest, "label": LABEL[strongest],
                "first_kind": kinds[i], "first_at": seq[i][1], "last_at": seq[hits[-1]][1],
                "minutes": seq[hits[-1]][0] - seq[i][0], "scans": len(hits), "price": entry,
                "buy_pct": round(share * 100, 1) if share is not None else None,
                "after_30": _pct(_after(seq, i, 30), entry, sign), "after_60": _pct(_after(seq, i, 60), entry, sign),
                "close_pct": _pct(last_price, entry, sign) if closed and len(seq) > i + 1 else None,
                "best_pct": max(moves) if moves else None, "worst_pct": min(moves) if moves else None,
                "last_price": last_price, "next_day_pct": None,
            })
    rows.sort(key=lambda r: (r["day"], RANK[r["kind"]], r["first_at"], r["symbol"]))
    return rows


def _summary(rows: list[dict]) -> list[dict]:
    out = []
    for kind in KINDS:
        mine = [r for r in rows if r["kind"] == kind]
        if not mine:
            continue
        judged = [r for r in mine if r["close_pct"] is not None]
        nxt = [r for r in mine if r["next_day_pct"] is not None]
        avg = lambda xs: round(sum(xs) / len(xs), 3) if xs else None  # noqa: E731
        out.append({
            "kind": kind, "label": LABEL[kind], "side": SIDE_OF[kind], "count": len(mine),
            "kept_going_pct": round(sum(1 for r in judged if r["close_pct"] > 0) / len(judged) * 100, 1) if judged else None,
            "avg_close_pct": avg([r["close_pct"] for r in judged]),
            "avg_after_60": avg([r["after_60"] for r in mine if r["after_60"] is not None]),
            "avg_next_day_pct": avg([r["next_day_pct"] for r in nxt]),
            "next_day_up_pct": round(sum(1 for r in nxt if r["next_day_pct"] > 0) / len(nxt) * 100, 1) if nxt else None,
        })
    return out


def past(days: int = 10, heavy: float = DEFAULT_HEAVY, near: float = DEFAULT_NEAR, day: str | None = None,
         history=None) -> dict:
    """Every stock that went one-sided in the saved Most active scans of the last `days` days (or one `day`), and what
    the price did after: 30 / 60 minutes, the day's last scan and the next saved day's last scan. Blocking."""
    if history is None:
        import scan_history as history  # noqa: PLC0415
    days = max(MIN_DAYS, min(MAX_DAYS, int(days)))
    heavy = max(55.0, min(100.0, float(heavy)))
    near = max(0.1, min(20.0, float(near)))
    listed = sorted(d["day"] for d in history.days("active", limit=(MAX_DAYS if day else days) + 1))
    wanted = [d for d in listed if day in (None, "", d)]
    if not day:
        wanted = wanted[-days:]
    newest = listed[-1] if listed else None
    key = (tuple(wanted), heavy, near, newest, len(history.runs(newest, "active")) if newest else 0)
    with _lock:
        if key in _cache:
            return _cache[key]

    def rows_of(meta: dict) -> list[dict]:
        return (history.get(meta["id"]) or {}).get("rows") or []

    series: dict[str, dict] = {}
    # The days after the last one too: the next day may itself be a holiday.
    after = [d for d in listed if wanted and d > wanted[-1]][:3]
    for d in wanted + after:
        series[d] = _series(history.runs(d, "active"), rows_of)
    # A holiday: the auto scan keeps saving Groww's leftover order books, which all look one-sided.
    closed = {d for d, s in series.items() if _frozen(s)}
    left_out = [{"day": d, "why": "the market was closed"} for d in wanted if d in closed]
    wanted = [d for d in wanted if d not in closed]

    rows: list[dict] = []
    used = []
    for d in wanted:
        got = day_rows(series.get(d) or {}, d, heavy, near)
        nxt_day = next((x for x in listed if x > d and x not in closed), None)
        nxt = series.get(nxt_day) or {}
        for r in got:
            seq = nxt.get(r["symbol"])
            if seq and r["price"]:
                r["next_day"] = nxt_day
                r["next_day_pct"] = _pct(_f(seq[-1][2].get("ltp")), r["price"], 1 if r["side"] == "BUY" else -1)
        used.append({"day": d, "stocks": len(got), "with_circuit": any(
            _f(row.get("upper_circuit")) for seq in (series.get(d) or {}).values() for _, _, row in seq[:1])})
        rows += got
    summary = _summary(rows)
    answer = []
    if not rows:
        answer.append("No stock went one-sided in the saved Most active scans of these days.")
    for s in summary:
        line = f"{s['label']}: {s['count']} time{'s' if s['count'] != 1 else ''}"
        if s["kept_going_pct"] is not None:
            way = "higher" if s["side"] == "BUY" else "lower"
            line += f"; the price ended the day {way} than at the first read {s['kept_going_pct']:g}% of the time"
        if s["next_day_up_pct"] is not None:
            line += f", and kept going the next day {s['next_day_up_pct']:g}% of the time"
        answer.append(line + ".")
    if used and not any(u["with_circuit"] for u in used):
        answer.append("These saved scans have no circuit prices (saved before they were read), so locked stocks show "
                      "as \"Only buyers / sellers waiting\" and nothing shows as near a circuit.")
    out = {"days": used, "left_out": left_out, "heavy": heavy, "near": near, "rows": rows, "summary": summary, "answer": answer}
    with _lock:
        if len(_cache) > 20:
            _cache.clear()
        _cache[key] = out
    return out
