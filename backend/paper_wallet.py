"""Practice wallet for the PAPER SMA bots (bots 1-4), like one Groww account.

Money is loaded (Add money, Rs 1 to Rs 100 crore a time). Each PAPER entry
blocks a share of its value as intraday margin (``margin_pct``, default
20% = 5x: 100 shares at Rs 10 block Rs 200). When the trade closes the
margin comes back with its P&L before charges (the owner's choice). When the
free balance is short of an entry's margin the order still goes: the wallet
takes a loan for the shortfall, and the screens say how much is owed until
it is repaid from the free balance.

Everything is on record (``WalletEntry``): each add, withdrawal, loan,
repayment, close and margin change, with the free balance and the loan owed
after it. Each LOAN line is that loan's record (bot, stock, qty, price,
margin needed, borrowed, repaid, due); repayments clear the oldest loan
first. No interest is charged.

**Locked** (``locked``, off by default): no more loans. A PAPER entry whose
margin the free balance cannot cover is refused (``WalletLocked``, the bot's
signal line says why) and no order is placed. Replays too (the owner's choice):
a backtest then shows what the money could really trade, so its trades depend
on the balance it starts with (the run notes ``wallet_locked``).

**Buy fewer shares instead** (``fit_qty``, on by default; owner's request: with Rs 1 lakh free and 1,000 shares at
Rs 600 the entry was simply skipped): while locked, an entry the free balance cannot cover is cut to the most whole
shares it can (``fit_qty``: free / (price x margin %), e.g. Rs 1,00,000 / (600 x 20 %) = 833 shares) and placed at
that size. Only when not even one share fits is it refused. An unlocked wallet still borrows the shortfall at the
full quantity. Replays too.

**Auto quantity** (``auto_qty``, off by default; ``auto_qty_pct`` % of the
free balance per stock, 10 by default): arming a stock on a PAPER bot sets
that stock's own quantity so its margin is that share of the free balance
(``qty_for``: free x pct / 100 / margin % / price, whole shares). Set in the
terminal's arm route, so every arm path (Arm, Arm ticked, the Stocks box,
auto-arm, Scan & arm, the scanner's link) follows it. LIVE bots and the
Research desk are never sized by it.

The balance itself is never stored as a running number:

    free = loaded + borrowed + P&L of PAPER trades opened since the start
           and closed - margin of every open PAPER trade

so it always matches the trade book, restarts included. Replays use the
same wallet (the owner's choice): a REPLAY trade of a run started since the
start blocks its margin and returns its P&L like a PAPER one, so a backtest
shows what money it needs. Deleting a run takes its P&L back off. With no
money loaded the wallet is off and PAPER trades exactly as before. LIVE and
the Research desk never touch it.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select

from database import session_factory
from models import PaperWallet, ReplayRun, TradeLog, WalletEntry

IST = ZoneInfo("Asia/Kolkata")
MIN_LOAD = 1.0
MAX_LOAD = 1_000_000_000.0  # Rs 100 crore per load
DEFAULT_MARGIN_PCT = 20.0
DEFAULT_AUTO_PCT = 10.0
MIN_AUTO_PCT = 0.1
MAX_AUTO_PCT = 100.0


class WalletLocked(ValueError):
    """A locked wallet refused an entry it could only pay for with a loan."""

#: The latest loan taken this process, for the screens to pop up once (by its "at").
LAST_LOAN: dict | None = None


def _now() -> dt.datetime:
    return dt.datetime.now(IST).replace(tzinfo=None)


def _row(db) -> PaperWallet | None:
    return db.get(PaperWallet, 1)


def _money(v: float) -> str:
    return f"₹{v:,.2f}"


def margin_for(price: float, qty: int, margin_pct: float) -> float:
    return abs(float(price) * int(qty)) * float(margin_pct) / 100.0


def _counted(since: dt.datetime):
    """The trades the wallet counts: PAPER ones opened since the start, and
    REPLAY ones of runs started since then (a replayed trade's own times are
    the past day it replays, so the run's start decides)."""
    # Runs copied in from another server (merge_backtests.py, `copied_from` in their settings) never used this wallet,
    # and neither did MCX replays (mcx_replay.py: futures margins, `"market": "MCX"` in their settings).
    runs = select(ReplayRun.id).where(
        ReplayRun.created_at >= since,
        ReplayRun.settings.notlike('%"copied_from"%'),
        ReplayRun.settings.notlike('%"market": "MCX"%'),
    )
    return or_(
        and_(TradeLog.mode == "PAPER", TradeLog.entry_time >= since),
        and_(TradeLog.mode == "REPLAY", TradeLog.run_id.in_(runs)),
    )


def _figures(db, row: PaperWallet | None) -> dict:
    if row is None or row.funds <= 0:
        return {"realized": 0.0, "blocked": 0.0, "available": 0.0, "open": []}
    realized = db.execute(
        select(func.coalesce(func.sum(TradeLog.gross_pnl), 0.0)).where(
            and_(_counted(row.since), TradeLog.exit_time.is_not(None))
        )
    ).scalar_one()
    open_rows = db.execute(
        select(TradeLog.symbol, TradeLog.bot, TradeLog.direction, TradeLog.qty, TradeLog.entry_price, TradeLog.mode).where(
            and_(
                or_(TradeLog.mode == "PAPER", _counted(row.since)),
                TradeLog.exit_time.is_(None),
            )
        )
    ).all()
    opened = [
        {
            "symbol": r.symbol, "bot": int(r.bot or 1), "direction": r.direction, "qty": int(r.qty),
            "entry_price": float(r.entry_price), "replay": r.mode == "REPLAY",
            "margin": round(margin_for(r.entry_price, r.qty, row.margin_pct), 2),
        }
        for r in open_rows
    ]
    blocked = sum(o["margin"] for o in opened)
    return {
        "realized": round(float(realized), 2),
        "blocked": round(blocked, 2),
        "available": round(row.funds + float(realized) - blocked, 2),
        "open": opened,
    }


def _record(db, kind: str, amount: float, **extra) -> WalletEntry:
    """Add a statement line with the balance and loan as they stand after it."""
    db.flush()
    row = _row(db)
    figures = _figures(db, row)
    entry = WalletEntry(
        at=_now(), kind=kind, amount=round(float(amount), 2),
        balance_after=figures["available"] if row is not None and row.funds > 0 else 0.0,
        loan_after=round(row.loan or 0.0, 2) if row is not None else 0.0,
        **extra,
    )
    db.add(entry)
    return entry


def summary() -> dict:
    """The wallet as the screens show it; ``active`` is False until money is loaded."""
    with session_factory()() as db:
        row = _row(db)
        if row is None or row.funds <= 0:
            margin = row.margin_pct if row is not None else DEFAULT_MARGIN_PCT
            return {"active": False, "funds": 0.0, "loan": 0.0, "realized": 0.0, "blocked": 0.0,
                    "available": 0.0, "margin_pct": margin, "since": None, "open": [], "last_loan": None,
                    "open_loans": 0, **_switches(row)}
        figures = _figures(db, row)
        open_loans = db.execute(
            select(func.count()).select_from(WalletEntry).where(
                and_(WalletEntry.kind == "LOAN", WalletEntry.repaid < WalletEntry.amount - 0.005)
            )
        ).scalar_one()
        return {
            "active": True,
            "funds": round(row.funds, 2),
            "loan": round(row.loan or 0.0, 2),
            **figures,
            "margin_pct": row.margin_pct,
            "since": row.since.isoformat(),
            "last_loan": LAST_LOAN,
            "open_loans": int(open_loans),
            **_switches(row),
        }


def _switches(row: PaperWallet | None) -> dict:
    return {
        "locked": bool(getattr(row, "locked", False)) if row is not None else False,
        "fit_qty": fit_on(row),
        "auto_qty": bool(getattr(row, "auto_qty", False)) if row is not None else False,
        "auto_qty_pct": float(getattr(row, "auto_qty_pct", None) or DEFAULT_AUTO_PCT) if row is not None else DEFAULT_AUTO_PCT,
    }


def _entry_dict(e: WalletEntry) -> dict:
    out = {
        "id": e.id, "at": e.at.isoformat(), "kind": e.kind, "amount": e.amount,
        "balance_after": e.balance_after, "loan_after": e.loan_after, "note": e.note,
        "bot": e.bot, "symbol": e.symbol, "qty": e.qty, "price": e.price, "need": e.need,
    }
    if e.kind == "LOAN":
        due = round(max(0.0, e.amount - (e.repaid or 0.0)), 2)
        out.update(repaid=round(e.repaid or 0.0, 2), due=due, status="REPAID" if due <= 0.005 else "OPEN")
    return out


def statement(limit: int = 500) -> list[dict]:
    """Every wallet line, newest first."""
    with session_factory()() as db:
        rows = db.query(WalletEntry).order_by(WalletEntry.id.desc()).limit(max(1, min(int(limit), 5000))).all()
        return [_entry_dict(e) for e in rows]


def loans(limit: int = 500) -> list[dict]:
    """Every loan record, newest first, with what is repaid and what is still due."""
    with session_factory()() as db:
        rows = (
            db.query(WalletEntry).filter(WalletEntry.kind == "LOAN")
            .order_by(WalletEntry.id.desc()).limit(max(1, min(int(limit), 5000))).all()
        )
        return [_entry_dict(e) for e in rows]


def fits(qty: int, price: float) -> tuple[int, str | None]:
    """(shares to order, why it was cut or None) for an entry of ``qty`` at ``price`` on a locked wallet.

    Unchanged when the wallet is off, unlocked, set not to cut (``fit_qty`` off) or the free balance covers it;
    else the most whole shares the free balance covers (0 = not even one). Reads only; ``cover`` blocks the margin.
    """
    qty = int(qty)
    with session_factory()() as db:
        row = _row(db)
        if row is None or row.funds <= 0 or not getattr(row, "locked", False) or not fit_on(row):
            return qty, None
        per_share = margin_for(price, 1, row.margin_pct)
        if per_share <= 0 or qty <= 0:
            return qty, None
        free = max(_figures(db, row)["available"], 0.0)
        need = round(per_share * qty, 2)
        if need - free <= 0.005:
            return qty, None
        can = int((free + 0.005) // per_share)
        can = max(0, min(qty, can))
        why = (
            f"wallet locked: {_money(free)} free covers {can} of {qty} share(s) "
            f"({_money(per_share)} margin each at {row.margin_pct:g}%)"
        )
        return can, why


def fit_on(row: PaperWallet | None) -> bool:
    value = getattr(row, "fit_qty", True) if row is not None else True
    return True if value is None else bool(value)


def cover(symbol: str, qty: int, price: float, bot: int = 1, replay: bool = False) -> dict | None:
    """Make sure a PAPER entry's margin is there; borrow the shortfall when it is not.

    Returns None when the wallet is off or the free balance covers it, else
    the loan just taken (and the total now owed), for the screens to show.
    A locked wallet takes no loan: it raises ``WalletLocked`` instead (replays too).
    """
    global LAST_LOAN
    with session_factory()() as db:
        row = _row(db)
        if row is None or row.funds <= 0:
            return None
        figures = _figures(db, row)
        need = round(margin_for(price, qty, row.margin_pct), 2)
        free = figures["available"]
        short = round(need - max(free, 0.0), 2)
        if short <= 0.005:
            return None
        if getattr(row, "locked", False):
            raise WalletLocked(
                f"Wallet is locked: {symbol.upper()} x{int(qty)} needs {_money(need)} margin and only "
                f"{_money(max(free, 0.0))} is free. No loan taken, so no order was placed."
            )
        row.funds += short
        row.loan = round((row.loan or 0.0) + short, 2)
        row.updated_at = _now()
        owed = row.loan
        text = (
            f"Balance was low: {symbol.upper()} x{int(qty)} needed {_money(need)} margin "
            f"({row.margin_pct:g}% of {_money(abs(price * qty))}) and {_money(max(free, 0.0))} was free. "
            f"Borrowed {_money(short)} to place it. Loan to pay back: {_money(owed)}."
        )
        entry = _record(
            db, "LOAN", short, bot=int(bot), symbol=symbol.upper(), qty=int(qty), price=round(float(price), 2),
            need=need, repaid=0.0,
            note=f"Bot {int(bot)} {'replay ' if replay else ''}entry, {_money(max(free, 0.0))} free",
        )
        db.commit()
        LAST_LOAN = {
            "id": entry.id,
            "bot": int(bot),
            "replay": bool(replay),
            "symbol": symbol.upper(),
            "qty": int(qty),
            "price": round(float(price), 2),
            "need": need,
            "available": free,
            "borrowed": short,
            "loan": owed,
            "at": entry.at.isoformat(),
            "text": text,
        }
    return LAST_LOAN


def repay(amount: float | None = None) -> dict:
    """Pay the loan back from the free balance (all that is owed and free when no amount is given).

    The payment clears the oldest open loan first, and is on the statement.
    """
    w = summary()
    if not w["active"] or w["loan"] <= 0:
        raise ValueError("There is no loan to repay.")
    free = max(w["available"], 0.0)
    pay = min(w["loan"], free) if amount is None else float(amount)
    if pay <= 0 or pay > free + 1e-6:
        raise ValueError(f"Only the free balance ({_money(free)}) can repay the loan. Add money or wait for trades to close.")
    pay = round(min(pay, w["loan"]), 2)
    with session_factory()() as db:
        row = _row(db)
        row.funds -= pay
        row.loan = round(max(0.0, (row.loan or 0.0) - pay), 2)
        row.updated_at = _now()
        left = pay
        cleared: list[str] = []
        for loan in (
            db.query(WalletEntry)
            .filter(WalletEntry.kind == "LOAN", WalletEntry.repaid < WalletEntry.amount - 0.005)
            .order_by(WalletEntry.id)
            .all()
        ):
            if left <= 0.005:
                break
            part = min(left, loan.amount - (loan.repaid or 0.0))
            loan.repaid = round((loan.repaid or 0.0) + part, 2)
            left -= part
            cleared.append(f"L{loan.id} {loan.symbol or ''} {_money(part)}".strip())
        _record(db, "REPAY", pay, note="Paid: " + ", ".join(cleared) if cleared else "")
        db.commit()
    return summary()


def add(amount: float) -> dict:
    amount = float(amount)
    if not MIN_LOAD <= amount <= MAX_LOAD:
        raise ValueError("Load between ₹1 and ₹100,00,00,000 (100 crore) at a time.")
    with session_factory()() as db:
        row = _row(db)
        now = _now()
        if row is None:
            row = PaperWallet(id=1, funds=0.0, loan=0.0, margin_pct=DEFAULT_MARGIN_PCT, since=now, updated_at=now)
            db.add(row)
        fresh = row.funds <= 0
        if fresh:
            # A fresh (or closed) account starts counting closed trades from now.
            row.since = now
            row.funds = 0.0
            row.loan = 0.0
        row.funds += amount
        row.updated_at = now
        _record(db, "ADD", amount, note="Wallet opened" if fresh else "")
        db.commit()
    return summary()


def withdraw(amount: float) -> dict:
    amount = float(amount)
    w = summary()
    if not w["active"]:
        raise ValueError("No money is loaded.")
    if amount <= 0 or amount > w["available"] + 1e-6:
        raise ValueError(f"You can withdraw up to {_money(max(w['available'], 0.0))}, the money not blocked in trades.")
    with session_factory()() as db:
        row = _row(db)
        row.funds -= amount
        row.updated_at = _now()
        _record(db, "WITHDRAW", amount)
        db.commit()
    return summary()


def reset() -> dict:
    """Close the account: no money loaded, so PAPER trades without a wallet again. Open loans are written off."""
    with session_factory()() as db:
        row = _row(db)
        if row is not None:
            owed = row.loan or 0.0
            row.funds = 0.0
            row.loan = 0.0
            row.since = _now()
            row.updated_at = _now()
            _record(db, "RESET", 0.0, note=f"Wallet closed; {_money(owed)} loan written off" if owed > 0 else "Wallet closed")
            db.commit()
    return summary()


def set_margin(margin_pct: float) -> dict:
    margin_pct = float(margin_pct)
    if not 1.0 <= margin_pct <= 100.0:
        raise ValueError("Margin is 1% to 100% of the trade value (100% = no leverage).")
    with session_factory()() as db:
        row = _row(db)
        now = _now()
        if row is None:
            row = PaperWallet(id=1, funds=0.0, loan=0.0, margin_pct=margin_pct, since=now, updated_at=now)
            db.add(row)
        before = row.margin_pct
        row.margin_pct = margin_pct
        row.updated_at = now
        _record(db, "MARGIN", 0.0, note=f"Margin {before:g}% -> {margin_pct:g}%")
        db.commit()
    return summary()


def _ensure_row(db) -> PaperWallet:
    row = _row(db)
    if row is None:
        now = _now()
        row = PaperWallet(id=1, funds=0.0, loan=0.0, margin_pct=DEFAULT_MARGIN_PCT, since=now, updated_at=now)
        db.add(row)
    return row


def set_lock(locked: bool) -> dict:
    """Lock (no more loans: an entry the free balance cannot cover is refused) or unlock the wallet."""
    with session_factory()() as db:
        row = _ensure_row(db)
        if bool(row.locked) != bool(locked):
            row.locked = bool(locked)
            row.updated_at = _now()
            _record(db, "LOCK" if locked else "UNLOCK", 0.0,
                    note="Locked: no more loans, an entry the free balance cannot cover is refused" if locked
                    else "Unlocked: a short balance borrows again")
        db.commit()
    return summary()


def set_fit(on: bool) -> dict:
    """While locked: buy fewer shares when the free balance is short (on) or refuse the entry (off)."""
    with session_factory()() as db:
        row = _ensure_row(db)
        if fit_on(row) != bool(on):
            row.fit_qty = bool(on)
            row.updated_at = _now()
            _record(db, "FIT_ON" if on else "FIT_OFF", 0.0,
                    note="Locked and short: buy as many shares as the free balance covers" if on
                    else "Locked and short: refuse the entry")
        db.commit()
    return summary()


def set_auto_qty(on: bool, pct: float | None = None) -> dict:
    """Turn auto quantity on arming on or off, and set the share of the free balance per stock."""
    with session_factory()() as db:
        row = _ensure_row(db)
        if pct is not None:
            pct = float(pct)
            if not MIN_AUTO_PCT <= pct <= MAX_AUTO_PCT:
                raise ValueError(f"Use {MIN_AUTO_PCT:g}% to {MAX_AUTO_PCT:g}% of the free balance per stock.")
        before = (bool(row.auto_qty), float(row.auto_qty_pct or DEFAULT_AUTO_PCT))
        row.auto_qty = bool(on)
        if pct is not None:
            row.auto_qty_pct = pct
        after = (bool(row.auto_qty), float(row.auto_qty_pct or DEFAULT_AUTO_PCT))
        if after != before:
            row.updated_at = _now()
            _record(db, "AUTO_QTY", 0.0,
                    note=f"Auto quantity on arming {'on' if after[0] else 'off'}, {after[1]:g}% of the free balance per stock")
        db.commit()
    return summary()


def auto_plan() -> dict | None:
    """What auto quantity sizes from now (free balance, % per stock, margin %), or None when it is off."""
    w = summary()
    if not w["active"] or not w.get("auto_qty"):
        return None
    return {"free": w["available"], "pct": w["auto_qty_pct"], "margin_pct": w["margin_pct"]}


def qty_for(price: float | None, plan: dict | None) -> int:
    """Whole shares whose margin is plan["pct"] % of the free balance at this price; 0 when none fit."""
    if not plan or not price or price <= 0:
        return 0
    budget = max(float(plan["free"]), 0.0) * float(plan["pct"]) / 100.0
    value = budget * 100.0 / float(plan["margin_pct"] or 100.0)
    return max(int(value // float(price)), 0)
