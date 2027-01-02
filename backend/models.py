"""SQLite tables for the SMA + ATR intraday terminal."""
from __future__ import annotations

import datetime as dt

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class TradeLog(Base):
    __tablename__ = "trade_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    date: Mapped[str] = mapped_column(String, index=True)  # IST session date YYYY-MM-DD
    symbol: Mapped[str] = mapped_column(String)
    direction: Mapped[str] = mapped_column(String)  # LONG | SHORT
    qty: Mapped[int] = mapped_column(Integer)
    entry_time: Mapped[dt.datetime] = mapped_column(DateTime)
    entry_price: Mapped[float] = mapped_column(Float)
    ma_cross_price: Mapped[float] = mapped_column(Float)
    atr_at_entry: Mapped[float] = mapped_column(Float)
    sl_trigger_price: Mapped[float] = mapped_column(Float)
    exit_time: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # MA_CROSS | MA_APPROACH | USER_REVIEW_EXIT | ATR_SL_HIT | GAP_SL_HIT | TARGET_HIT | BB_TARGET | BB_MIDDLE | GAP_FADE | COUNTER_CANDLES | EMA_CROSS | MACD_CROSS | MACD_SHRINK | CVD_DIVERGENCE | SUPERTREND | EOD_SQUARE_OFF | KILL_SWITCH | NOT_ON_GROWW | MANUAL_CLOSE | SL_REJECTED
    exit_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    gross_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    brokerage_and_taxes: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    mode: Mapped[str] = mapped_column(String, default="PAPER")  # PAPER | LIVE
    # False when the trade was entered with no stop (use_stop off). The
    # sl_trigger_price on such a row is only the level a stop would have used.
    stop_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Flip strategy: the order went against the signal (a buy signal sold).
    flipped: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Why the trade opened (strategy_engine.ENTRY_REASONS), e.g. SMA_CROSS, GAP_MODE,
    # "JOIN_TREND:EXTREME_LIMIT"; NULL on older rows.
    entry_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    # Staged stop plan moves on this trade, e.g. "11:42 stop → breakeven (+1.5R) at 1672.10"; NULL if none.
    stop_log: Mapped[str | None] = mapped_column(String, nullable=True)
    # Choppy or trending when the trade opened (stock_regime.py, JSON: phase, score, crosses, since,
    # move, candle minutes); display only, NULL on older rows.
    entry_regime: Mapped[str | None] = mapped_column(String, nullable=True)
    # What the stock showed when the trade opened (display only, JSON): executed buy % over the window before it and the
    # latest waiting-orders read (flow_exit.entry_reads).
    entry_flow: Mapped[str | None] = mapped_column(String, nullable=True)
    exit_flow: Mapped[str | None] = mapped_column(String, nullable=True)
    # Recovery hold (recovery.py): loss per share at the adverse cross and that candle's start.
    recovery_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    recovery_bar: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Which SMA bot placed it: 1 is the main desk (NULL on older rows), 2-4 the
    # extra bots (bots.py). Each bot has its own book, P&L and caps.
    bot: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    # The replay run (ReplayRun.id) a REPLAY trade belongs to. None otherwise.
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # JSON copy of the strategy settings at entry (strategy_engine.SNAPSHOT_FIELDS).
    # None on trades booked before this was recorded.
    strategy: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Highest / lowest price while the trade was open (ticks, entry, exit).
    # Written at the close; None on trades booked before this was recorded.
    max_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Trade number inside its own book: PAPER and LIVE count separately, and
    # each replay / backtest run counts from 1. See trade_ref().
    book_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # LIVE: the id of the exchange stop now working for this trade ("" / NULL = none known). Kept so a restart
    # can still cancel it before the bot sends its own exit; without it the old stop stayed working on Groww.
    sl_order_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # LIVE: shares a part-filled exit already closed while the trade stayed open, and their value (qty × price).
    exit_part_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exit_part_value: Mapped[float | None] = mapped_column(Float, nullable=True)


BOOK_PREFIX = {"LIVE": "N", "PAPER": "P", "RESEARCH": "Q"}


def trade_ref(
    mode: str | None, run_id: int | None, seq: int | None, fallback: int | None = None, bot: int | None = None
) -> str:
    """The trade id shown to people, unique within its book.

    NSE live: N-12 · Simulation (PAPER): P-12 · Research desk: Q-12 ·
    a replay / backtest run 7: R7-12. Bots 2-4 add their number: N2-12, P3-4.
    """
    book = (mode or "PAPER").upper()
    if seq is None:
        return f"#{fallback}" if fallback is not None else "—"
    if book == "REPLAY":
        return f"R{run_id}-{seq}" if run_id is not None else f"R-{seq}"
    tag = f"{bot}" if bot is not None and int(bot) > 1 and book in ("PAPER", "LIVE") else ""
    return f"{BOOK_PREFIX.get(book, book[:1])}{tag}-{seq}"


class PriceTick(Base):
    """A watched stock's last traded price, about once a second while the market
    is open (tick_store.py). Live Groww prices only; kept for TICK_KEEP_DAYS."""

    __tablename__ = "price_ticks"
    __table_args__ = (Index("ix_price_ticks_symbol_ts", "symbol", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String)
    ts: Mapped[int] = mapped_column(Integer)  # epoch seconds
    price: Mapped[float] = mapped_column(Float)


class PaperWallet(Base):
    """The practice account the PAPER bots trade from (one row, id 1), like one Groww account.

    Only the money loaded, the margin rate and when the account started are
    stored. What is free is worked out from the PAPER trades themselves
    (paper_wallet.summary), so it can never drift from the trade book.
    """

    __tablename__ = "paper_wallet"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    funds: Mapped[float] = mapped_column(Float, default=0.0)  # money loaded and borrowed, net of withdrawals
    loan: Mapped[float] = mapped_column(Float, default=0.0)  # borrowed to cover margin, still to pay back
    margin_pct: Mapped[float] = mapped_column(Float, default=20.0)  # share of the trade value blocked (20 = 5x)
    # Locked: no more loans. A PAPER entry the free balance cannot cover is refused instead.
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    # While locked, an entry the free balance cannot cover buys as many shares as it covers (off = refused).
    fit_qty: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # Auto quantity: arming a stock on a PAPER bot sets its quantity to auto_qty_pct % of the free balance.
    auto_qty: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_qty_pct: Mapped[float] = mapped_column(Float, default=10.0)
    since: Mapped[dt.datetime] = mapped_column(DateTime)  # closed trades count from here
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime)


class WalletEntry(Base):
    """One line of the practice wallet's statement (paper_wallet).

    ADD, WITHDRAW, LOAN, REPAY, RESET and MARGIN, with the free balance and
    the loan owed right after it. A LOAN row is also that loan's record: the
    entry it paid for (bot, stock, qty, price, margin needed) and how much of
    it is repaid; repayments clear the oldest open loan first.
    """

    __tablename__ = "wallet_entry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime, index=True)
    kind: Mapped[str] = mapped_column(String)  # ADD | WITHDRAW | LOAN | REPAY | RESET | MARGIN
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    balance_after: Mapped[float | None] = mapped_column(Float, nullable=True)  # free balance after it
    loan_after: Mapped[float | None] = mapped_column(Float, nullable=True)  # total owed after it
    bot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    symbol: Mapped[str | None] = mapped_column(String, nullable=True)
    qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    need: Mapped[float | None] = mapped_column(Float, nullable=True)  # LOAN: margin the entry needed
    repaid: Mapped[float] = mapped_column(Float, default=0.0)  # LOAN: paid back so far
    note: Mapped[str] = mapped_column(String, default="")


class ReplayRun(Base):
    """One replay over one or more past days, with the settings it used."""

    __tablename__ = "replay_run"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime)
    start_date: Mapped[str] = mapped_column(String)  # YYYY-MM-DD
    end_date: Mapped[str] = mapped_column(String)
    start_time: Mapped[str] = mapped_column(String, default="09:15")
    symbols: Mapped[str] = mapped_column(String, default="")  # comma-separated
    settings: Mapped[str] = mapped_column(Text, default="{}")  # JSON snapshot of BotConfig
    status: Mapped[str] = mapped_column(String, default="RUNNING")  # RUNNING | FINISHED | STOPPED
    days_total: Mapped[int] = mapped_column(Integer, default=0)
    days_done: Mapped[int] = mapped_column(Integer, default=0)
    days: Mapped[str] = mapped_column(String, default="")  # comma-separated trading days played


class ReviewLog(Base):
    """One 1-minute human review of an uncertain SMA position (review.py).

    Written when the review is raised, with the evidence shown, then updated
    once with the person's answer. No answer leaves the trade alone.
    """

    __tablename__ = "review_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime)  # engine clock (the replayed time in a replay)
    bot: Mapped[int] = mapped_column(Integer, default=1)
    mode: Mapped[str] = mapped_column(String, default="PAPER")  # PAPER | LIVE | REPLAY | RESEARCH
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    trade_id: Mapped[int] = mapped_column(Integer, index=True)
    symbol: Mapped[str] = mapped_column(String)
    direction: Mapped[str] = mapped_column(String)
    candle_minutes: Mapped[int] = mapped_column(Integer, default=5)
    # JSON: the bot's candle (gap, SMAs) and the 1-minute read-out shown.
    five_min: Mapped[str] = mapped_column(Text, default="{}")
    one_min: Mapped[str] = mapped_column(Text, default="{}")
    message: Mapped[str] = mapped_column(Text, default="")
    # PENDING | USER_REVIEW_EXIT | USER_REVIEW_WAIT | NO_RESPONSE | ALREADY_CLOSED
    status: Mapped[str] = mapped_column(String, default="PENDING", index=True)
    action_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str] = mapped_column(String, default="")


class HandoffLog(Base):
    """One hand-off of a stock between SMA bots (handoff_log.py): recovery / V-turn to Bot 2, breakout to Bot 3,
    fast move to Bot 5 and back. Written whether or not it went through. Bookkeeping only."""

    __tablename__ = "handoff_log"
    __table_args__ = (Index("ix_handoff_log_at", "at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime)  # engine clock, IST naive (the replayed time in a replay)
    day: Mapped[str] = mapped_column(String, index=True)  # IST session date YYYY-MM-DD
    mode: Mapped[str] = mapped_column(String, default="PAPER")  # PAPER | LIVE | REPLAY
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    from_bot: Mapped[int] = mapped_column(Integer)
    to_bot: Mapped[int] = mapped_column(Integer)
    symbol: Mapped[str] = mapped_column(String)
    #: RECOVERY | VTURN_LOSS | BREAKOUT | FAST_MOVE | FAST_BACK
    kind: Mapped[str] = mapped_column(String)
    why: Mapped[str | None] = mapped_column(String, nullable=True)
    result: Mapped[str | None] = mapped_column(String, nullable=True)
    moved: Mapped[bool] = mapped_column(Boolean, default=False)
    #: The source bot's trade that closed just before it (if any).
    trade_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: stock_regime JSON at that moment (choppy / trending).
    regime: Mapped[str | None] = mapped_column(String, nullable=True)


class ArmLog(Base):
    """One stock armed on or taken off a desk's Trade list (arm_log.py). Bookkeeping only."""

    __tablename__ = "arm_log"
    __table_args__ = (Index("ix_arm_log_desk_at", "config_id", "at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime)  # IST, naive
    #: BotConfig row: 1 = bot 1, 2 = research, 3-5 = bots 2-4.
    config_id: Mapped[int] = mapped_column(Integer)
    symbol: Mapped[str] = mapped_column(String)
    #: ARM / UNARM (a change), or ARMED (already armed when the app started, arm_log.baseline).
    action: Mapped[str] = mapped_column(String)
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    mode: Mapped[str | None] = mapped_column(String, nullable=True)


class BotConfig(Base):
    __tablename__ = "bot_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, default="KIRLOSFER")
    # Comma-separated NSE names the bot may order. The symbol above is only
    # the chart on screen, so a Trade button can stay armed on another page.
    trade_symbols: Mapped[str] = mapped_column(String, default="")
    # Where each armed stock came from, as a JSON map {SYMBOL: source string}.
    # Information only (shown next to the stock on the Stocks panel). An entry
    # vanishes when a stock is disarmed and is copied when the stock is bulk-
    # copied to another bot. Older stocks have no entry and read as "—".
    trade_sources: Mapped[str] = mapped_column(String, default="{}")
    exchange: Mapped[str] = mapped_column(String, default="NSE")
    qty: Mapped[int] = mapped_column(Integer, default=1000)
    sma_fast: Mapped[int] = mapped_column(Integer, default=9)
    # Optional third SMA between fast and slow. When set, a signal requires all
    # three to be aligned (fast > medium > slow for a buy, fast < medium < slow
    # for a sell). NULL disables it; the two-SMA system applies unchanged.
    sma_medium: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sma_slow: Mapped[int] = mapped_column(Integer, default=21)
    atr_period: Mapped[int] = mapped_column(Integer, default=14)
    atr_multiplier: Mapped[float] = mapped_column(Float, default=1.5)
    # ATR = fixed stop at atr_multiplier × ATR (default). SMA_GAP = moving
    # stop and target from the SMA 9/21 gap %, PAPER only (gap_trail.py).
    # TSL = trailing stop in ₹ steps, PAPER and LIVE (tsl.py).
    stop_type: Mapped[str] = mapped_column(String, default="ATR")
    gap_sl_mult: Mapped[float] = mapped_column(Float, default=1.0)
    gap_tp_mult: Mapped[float] = mapped_column(Float, default=2.0)
    gap_min_pct: Mapped[float] = mapped_column(Float, default=0.2)
    # TSL = Groww-style trailing stop (tsl.py): stop ₹ from entry, moved ₹ step
    # by step as price gains; optional ₹ target (0 = none).
    tsl_sl_points: Mapped[float] = mapped_column(Float, default=20.0)
    tsl_trail_points: Mapped[float] = mapped_column(Float, default=10.0)
    tsl_target_points: Mapped[float] = mapped_column(Float, default=0.0)
    # Units for TSL (tsl.py): POINTS (rupee, today's default) or PERCENT (of entry price).
    # The percent fields are read when tsl_mode is PERCENT; otherwise the points fields win.
    tsl_mode: Mapped[str | None] = mapped_column(String, nullable=True, default="POINTS")
    tsl_sl_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.0)
    tsl_trail_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.5)
    tsl_target_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # ATR multiples, read when tsl_mode is ATR: the stop / trail / target sized from the stock's own ATR at entry.
    tsl_sl_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    tsl_trail_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.5)
    tsl_target_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=3.0)
    # VWAP + ATR buffer stop (stop_type VWAP, vwap_stop.py): stop = VWAP ∓ this × ATR, moved each closed candle.
    vwap_stop_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.5)
    # Smart stop (stop_type SMART, smart_stop.py): each stock's own room from its own dips; these are the advanced
    # numbers (the percentile of the dips, sessions read, smallest / largest room in %, closer as profit grows).
    smart_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=85.0)
    smart_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    smart_min_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.3)
    smart_max_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=2.0)
    smart_follow: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # Smart stop: work each held stock's room out again after every closed candle of the trade (on by default).
    smart_live: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # ATR target (atr_target.py): target = entry ± this × ATR with an ATR / Supertrend / VWAP stop. 0 = off.
    atr_target_mult: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    use_adx_filter: Mapped[bool] = mapped_column(Boolean, default=False)
    # When false, entries are sent without an exchange stop. Square-off, the
    # panic button, and an opposite crossover still close the position.
    use_stop: Mapped[bool] = mapped_column(Boolean, default=True)
    adx_threshold: Mapped[float] = mapped_column(Float, default=20.0)
    # Optional entry checks. Unchecked means the order ignores that reading.
    use_vwap: Mapped[bool] = mapped_column(Boolean, default=False)
    use_volume: Mapped[bool] = mapped_column(Boolean, default=False)
    volume_min_ratio: Mapped[float] = mapped_column(Float, default=1.0)
    use_density: Mapped[bool] = mapped_column(Boolean, default=False)
    density_min_pct: Mapped[float] = mapped_column(Float, default=50.0)
    use_rsi: Mapped[bool] = mapped_column(Boolean, default=False)
    rsi_long_min: Mapped[float] = mapped_column(Float, default=40.0)
    rsi_long_max: Mapped[float] = mapped_column(Float, default=70.0)
    rsi_short_min: Mapped[float] = mapped_column(Float, default=30.0)
    rsi_short_max: Mapped[float] = mapped_column(Float, default=60.0)
    # Bollinger entry filter: skip a stretched cross (closed outside the band
    # on its own side) and a squeeze (bands narrower than bb_min_width_pct).
    use_bollinger: Mapped[bool] = mapped_column(Boolean, default=False)
    bb_period: Mapped[int] = mapped_column(Integer, default=20)
    bb_std: Mapped[float] = mapped_column(Float, default=2.0)
    bb_min_width_pct: Mapped[float] = mapped_column(Float, default=0.15)
    # Bollinger exit (PAPER and LIVE): OFF | BAND (take profit on a close at
    # the far band) | MIDDLE (close back across the middle band) | BOTH.
    # Uses bb_period / bb_std. Exits are BB_TARGET / BB_MIDDLE.
    bb_exit: Mapped[str] = mapped_column(String, default="OFF")
    # SMA gap range entry filter: (SMA fast - SMA slow) / SMA slow x 100 on the
    # closed cross candle, signed. Buys and sells are switched on separately;
    # an unticked side is not checked.
    use_gap_long: Mapped[bool] = mapped_column(Boolean, default=False)
    gap_long_min: Mapped[float] = mapped_column(Float, default=0.02)
    gap_long_max: Mapped[float] = mapped_column(Float, default=0.5)
    use_gap_short: Mapped[bool] = mapped_column(Boolean, default=False)
    gap_short_min: Mapped[float] = mapped_column(Float, default=-0.5)
    gap_short_max: Mapped[float] = mapped_column(Float, default=-0.02)
    # Candle direction entry filter: the last candle_dir_count closed candles
    # move the trade's way. CLOSES: each close beyond the one before (up for a
    # buy, down for a sell); COLOUR: each candle green / red; BOTH.
    # "Reset today's trade count": trades up to this TradeLog id on that day no
    # longer count toward max_trades_per_day (kept so a restart remembers it).
    trade_count_reset_id: Mapped[int] = mapped_column(Integer, default=0)
    trade_count_reset_date: Mapped[str | None] = mapped_column(String, nullable=True)
    use_candle_dir: Mapped[bool] = mapped_column(Boolean, default=False)
    candle_dir_count: Mapped[int] = mapped_column(Integer, default=2)
    candle_dir_rule: Mapped[str] = mapped_column(String, default="CLOSES")
    # SMA gap mode (gap_mode.py): a cross arms the trade and the signed gap %
    # fires it (>= gap_entry_long / <= gap_entry_short), optionally after
    # gap_entry_delay_min more minutes and within gap_entry_window_min of the
    # cross (0 = until the next cross). The trade closes when the gap fades
    # back to gap_exit_long / gap_exit_short, or gives back gap_giveback_pct
    # of its widest (0 = off). Exit reason GAP_FADE.
    use_gap_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    gap_entry_long: Mapped[float] = mapped_column(Float, default=0.05)
    gap_exit_long: Mapped[float] = mapped_column(Float, default=0.02)
    gap_entry_short: Mapped[float] = mapped_column(Float, default=-0.05)
    gap_exit_short: Mapped[float] = mapped_column(Float, default=-0.02)
    gap_giveback_pct: Mapped[float] = mapped_column(Float, default=0.0)
    # Fade exit confirmations (gap_mode.fade_confirmed): close beyond the slow
    # SMA, and/or the gap narrowing on N candles in a row (0 = off).
    gap_fade_confirm_sma: Mapped[bool] = mapped_column(Boolean, default=False)
    gap_fade_min_candles: Mapped[int] = mapped_column(Integer, default=0)
    # Judge the fade on the live price about once a second, as if that second
    # closed the candle, instead of only on closed candles.
    gap_fade_intrabar: Mapped[bool] = mapped_column(Boolean, default=False)
    # Judge the gap fade on each closed 1-minute candle inside a longer bot candle (works in replays too).
    gap_fade_minute: Mapped[bool] = mapped_column(Boolean, default=False)
    # App-wide (read from row 1): fetch every watched stock's price from Groww
    # once a second and record it (tick_store). Off: quotes every few seconds.
    second_ticks: Mapped[bool] = mapped_column(Boolean, default=True)
    # Name of an SMA bot (rows 1 and 3-5; bots.py), e.g. "Scalper".
    bot_name: Mapped[str | None] = mapped_column(String, nullable=True)
    # Flip strategy: a buy signal places a sell order and a sell signal a buy.
    # Every condition stays the same; signal exits follow the signal.
    flip_orders: Mapped[bool] = mapped_column(Boolean, default=False)
    # SMA cross exit (on by default): an opposite cross closes the open trade
    # (and reverses it; in gap mode it closes and the reverse waits for its gap).
    # Off: crosses only open trades while flat; the stop / target, gap fade,
    # Bollinger exit, candle end or the square-off close them.
    cross_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # Late entry (late_entry.py): minutes a filter-refused cross stays armed,
    # entering on the first later candle the filters pass (0 = off).
    late_entry_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    # Mixed candles (exit_candle.py): the SMA cross exit read on candles of this size instead of
    # the bot's own (0 = off). Entries stay on candle_minutes.
    exit_candle_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    # Watch smaller candles while in a trade (small_candles.py): CSV of sizes ("1,3,5"; "" = off), which conditions
    # count (cross / slope / N counter candles), only when the trade is this % under water (0 = any), sizes that must agree.
    small_exit_minutes: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    small_exit_cross: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    small_exit_slope: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    small_exit_counter: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    small_exit_loss_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    small_exit_agree: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    # Look only in trouble (loss / giving back profit) and bigger candles too (small_candles.py).
    small_exit_when: Mapped[str | None] = mapped_column(String(8), nullable=True, default="ALWAYS")
    small_exit_giveback: Mapped[float | None] = mapped_column(Float, nullable=True, default=30.0)
    small_exit_upper: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    small_exit_upper_must: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Smaller-candle colours (small_colour.py): entry check and colour-turn confirm, off by default.
    sc_minutes: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    sc_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    sc_join: Mapped[str | None] = mapped_column(String(8), nullable=True, default="ALL")
    sc_need: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    sc_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    sc_confirm: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    slope_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    # Join the morning trend (join_trend.py): once a day, join_after_min after 09:15,
    # enter the side a stock is already trending on when its cross was missed.
    join_trend: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    join_after_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=15)
    # Always in a trade (always_in.py): a flat armed stock is entered at once on the SMAs' side, again after every exit.
    always_in: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # With always_in: after a trade closed at a loss, the next entry goes the other way (always_in.py).
    always_in_reverse: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Counter candles (counter_candles.py): exit after N closed candles against the trade
    # (0 = off), and an early reversal entry on such a run before the SMAs cross.
    counter_exit_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    counter_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    counter_rule: Mapped[str | None] = mapped_column(String, nullable=True, default="COLOUR")
    counter_need_fast: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # Smallest counter-candle body for the exit, × that candle's ATR (0 = any size).
    counter_min_body: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Re-enter after a counter-candle exit when a later candle breaks the exit candle the trade's way,
    # at most counter_reenter_max times per SMA run (counter_candles.py).
    counter_reenter: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    counter_reenter_max: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    # EMA cross check (ema_filter.py): entry only on the EMA fast/slow side, exit on an EMA cross against the trade.
    use_ema: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    ema_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    ema_fast: Mapped[int | None] = mapped_column(Integer, nullable=True, default=9)
    ema_slow: Mapped[int | None] = mapped_column(Integer, nullable=True, default=200)
    # MACD check (macd.py): entry only on the MACD / signal side, exit on a MACD cross against the trade.
    use_macd: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    macd_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    macd_fast: Mapped[int | None] = mapped_column(Integer, nullable=True, default=12)
    macd_slow: Mapped[int | None] = mapped_column(Integer, nullable=True, default=26)
    macd_signal: Mapped[int | None] = mapped_column(Integer, nullable=True, default=9)
    # MACD histogram (macd.py): entry only while it moves the trade's way N candles in a row, exit once it moves
    # against the trade N candles in a row.
    use_macd_grow: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    macd_grow_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    macd_shrink_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    macd_shrink_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    # Candle patterns as an entry check and an exit (pattern_check.py): the patterns of the "Candle pattern" entry
    # mode, read on pattern candles of pc_minutes (0 = the bot's exit candle), STRONG or ALL.
    pc_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Groww's chart indicators as entry checks and exits (indicator_lib.py): CSVs of its keys, "" = off.
    ind_entry: Mapped[str | None] = mapped_column(String(200), nullable=True, default="")
    ind_exit: Mapped[str | None] = mapped_column(String(200), nullable=True, default="")
    pc_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    pc_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    pc_set: Mapped[str | None] = mapped_column(String(8), nullable=True, default="STRONG")
    pc_within: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    # Three-line mode (sma_medium set): close on the fast / medium SMA cross against the trade (triple_exit.py).
    triple_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Cumulative delta (cum_delta.py): entry only while it moves the trade's way, exit on a price / delta divergence.
    use_cvd: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    cvd_lookback: Mapped[int | None] = mapped_column(Integer, nullable=True, default=5)
    cvd_div_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    cvd_div_lookback: Mapped[int | None] = mapped_column(Integer, nullable=True, default=10)
    # Reverse instead of only closing (reverse_exit.py): CSV of VTURN / TURN / CANDLES, "" = off.
    reverse_on_exit: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    reverse_colour_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Reversed trades' own entry checks / exits / stop (reverse_exit.py), JSON; "" = the bot's own.
    reverse_settings: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    # How exits combine (exit_join.py): OR = any one closes; AND = the ticked group must agree.
    exit_join: Mapped[str | None] = mapped_column(String, nullable=True, default="OR")
    exit_group: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    exit_need: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    exit_within: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    # Heikin Ashi colours (heikin_ashi.py): every candle-colour rule reads Heikin Ashi candles.
    ha_colours: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Which rules read them: BOTH (default) | ENTRY (entries only, exits on real candles) | EXIT (the other way round).
    ha_scope: Mapped[str | None] = mapped_column(String, nullable=True, default="BOTH")
    # Supertrend (supertrend.py): entry only on its side, exit when it flips against the trade.
    use_supertrend: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Price level check (level_check.py): enter only beyond a Bollinger band or a pivot level.
    use_level: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Fresh trend entry check (fresh_entry.py): a new SMA cross with price and fast SMA beyond VWAP, the gap
    # widening and volume at least fresh_rvol x the usual (0 = volume not checked).
    use_fresh: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    fresh_rvol: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    # Skip sideways candles (sideways_check.py): no entry while the last sideways_candles closed candles went nowhere
    # (efficiency under sideways_eff or a net move under sideways_atr ATRs).
    use_sideways: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    sideways_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=6)
    sideways_eff: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.5)
    sideways_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.0)
    # Room and reward check (room_check.py): enough room (ATRs) to the nearest floor / ceiling of room_levels and a
    # reward : risk of room_min_rr against the stop; a refused cross waits room_wait_min for a break or a retest.
    use_room: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    room_min_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.0)
    room_min_rr: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    room_levels: Mapped[str | None] = mapped_column(String, nullable=True, default="TODAY,SWING,PREV,PIVOT")
    room_swing_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=6)
    room_wait_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=30)
    # Fibonacci (fibonacci.py), on the last swing of fib_lookback closed candles (at least fib_min_swing_pct %):
    # entry check (close inside fib_zone_from..fib_zone_to % pullback), a pullback order at fib_pull_level % for
    # fib_pull_candles candles, and a target at the fib_target_ext % extension.
    use_fib: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    fib_zone_from: Mapped[float | None] = mapped_column(Float, nullable=True, default=38.2)
    fib_zone_to: Mapped[float | None] = mapped_column(Float, nullable=True, default=61.8)
    fib_lookback: Mapped[int | None] = mapped_column(Integer, nullable=True, default=20)
    fib_min_swing_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.3)
    fib_pull: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    fib_pull_level: Mapped[float | None] = mapped_column(Float, nullable=True, default=50.0)
    fib_pull_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    fib_target: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    fib_target_ext: Mapped[float | None] = mapped_column(Float, nullable=True, default=161.8)
    # 52-week high entry check (high52.py): side LONG / SHORT / BOTH, and how far from the level still counts (%).
    use_high52: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    high52_side: Mapped[str | None] = mapped_column(String, nullable=True, default="LONG")
    high52_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    level_line: Mapped[str | None] = mapped_column(String, nullable=True, default="BB_MIDDLE")
    # Nifty direction check (index_check.py): entries only while Nifty goes the trade's way. SMA | DAY | BOTH.
    use_index: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    index_rule: Mapped[str | None] = mapped_column(String, nullable=True, default="SMA")
    st_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    st_period: Mapped[int | None] = mapped_column(Integer, nullable=True, default=10)
    st_mult: Mapped[float | None] = mapped_column(Float, nullable=True, default=3.0)
    # Tall-candle pullback entry (tall_pullback.py): wait for a pullback after a tall signal candle.
    tall_pullback: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    tall_atr_mult: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    tall_expiry_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    # Candle-extreme limit entry (extreme_entry.py): wait at the signal candle's low (buy) / high (sell).
    extreme_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    extreme_anchor: Mapped[str | None] = mapped_column(String, nullable=True, default="CANDLE_EXTREME")
    extreme_invalid_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.05)
    extreme_expiry_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    extreme_cancel_on_cross: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # Entry-candle colour check (entry_candle.py): the order waits until its own forming candle is moving the
    # trade's way (price entry_candle_pct % past its open), for up to entry_candle_max candles.
    entry_candle_confirm: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    entry_candle_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.05)
    entry_candle_max: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    # Hand-off orders to this bot wait for the forming candle: OFF / WAIT (its way) / FOLLOW (its colour) (handoff_candle.py).
    handoff_candle: Mapped[str | None] = mapped_column(String(8), nullable=True, default="OFF")
    # SMA 9 slope exit (slope_exit.py): close when the fast SMA bends or turns against the trade.
    slope_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    slope_lookback: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    slope_bend_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=60.0)
    slope_turn: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    slope_turn_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.02)
    # SMA 9 V-turn exit (slope_exit.judge_vturn): a steep slope with the trade, then a steep one against it.
    vturn_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    turn_alert: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    turn_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    uturn_on: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Turn entry (turn_entry.py): only turns toward the 9/21 cross open trades; a turn closes a trade on a candle
    # of the other colour only.
    turn_toward_cross: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    turn_exit_candle: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # A trade opened by a turn closes on the first candle of the other colour (turn_entry.py).
    turn_colour_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    uturn_run: Mapped[int | None] = mapped_column(Integer, nullable=True, default=5)
    # Turn entry gap range (turn_entry.py): a turn opens a trade only while the signed SMA 9 / 21 gap % is inside the
    # range for its side; off by default.
    turn_gap_on: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    turn_gap_long_min: Mapped[float | None] = mapped_column(Float, nullable=True, default=-0.2)
    turn_gap_long_max: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.2)
    turn_gap_short_min: Mapped[float | None] = mapped_column(Float, nullable=True, default=-0.2)
    turn_gap_short_max: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.2)
    # Live SMA re-check at execution (live_sma.py): off by default; minimum gap % on the trade's side.
    live_sma_check: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    live_sma_min_gap: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Day high / low target (day_target.py): off by default; level at least min % beyond the entry; close early %.
    day_target: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    day_target_min_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.2)
    day_target_early_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    day_target_skip_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    # Safety net after the pivot / day target (target_net.py): off by default.
    target_net: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    target_net_keep: Mapped[float | None] = mapped_column(Float, nullable=True, default=70.0)
    target_net_keep2: Mapped[float | None] = mapped_column(Float, nullable=True, default=75.0)
    target_net_at2: Mapped[float | None] = mapped_column(Float, nullable=True, default=2.0)
    # Where the profit safety net starts (target_net.py): PCT | RS | ATR profit on any trade (an old TARGET reads as PCT).
    target_net_start: Mapped[str | None] = mapped_column(String(6), nullable=True, default="PCT")
    target_net_start_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.25)
    target_net_start_rs: Mapped[float | None] = mapped_column(Float, nullable=True, default=500.0)
    target_net_start_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.0)
    # Loss limit per trade in ₹ (trade_loss.py): 0 = off.
    trade_loss_rs: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Per-stock day net and day loss (stock_day_net.py): close the stock and stop it for the day.
    stock_day_net: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    stock_day_net_start: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    stock_day_net_keep: Mapped[float | None] = mapped_column(Float, nullable=True, default=70.0)
    stock_day_net_start2: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    stock_day_net_keep2: Mapped[float | None] = mapped_column(Float, nullable=True, default=75.0)
    stock_day_loss: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    uturn_min_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.005)
    day_extreme_guard: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    day_extreme_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.15)
    day_extreme_pull_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.15)
    day_extreme_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    vturn_move_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.02)
    vturn_turn_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.015)
    vturn_within: Mapped[int | None] = mapped_column(Integer, nullable=True, default=6)
    # After a V-turn exit at a loss, move the stock to Bot 2 like a recovery (slope_exit.vturn_handoff_on).
    vturn_handoff: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # After a stop-loss exit, move the stock: OFF | BACK (to the bot it came from) | BOT2 | BOT3 (stop_handoff.py).
    stop_handoff: Mapped[str | None] = mapped_column(String, nullable=True, default="OFF")
    # ... only when that stop closed at a loss (before charges).
    stop_handoff_loss: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # After a hand-off to Bot 2, Bot 2 orders at once the opposite way of the closed trade (recovery.order_now).
    handoff_now: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Press Start by itself for this bot while it is STOPPED in PAPER and NSE is open (auto_start.py).
    auto_start: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Book the profit at a daily pivot level: OFF | R1 (R1 / S1, else R2 / S2) | R2 (pivots.py).
    pivot_target: Mapped[str | None] = mapped_column(String(3), nullable=True, default="OFF")
    # Most active stocks: close once the buyers / sellers fade to pressure_exit_pct % (pressure_exit.py); per bot and per stock.
    pressure_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    pressure_exit_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=55.0)
    # The buyers / sellers reading overrules the counter-candle exit while the trade's side still holds (pressure_exit.py).
    pressure_over_counter: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # The fade exit watches from the entry: closes once the trade's side is at or below the level even if it was never
    # above it (pressure_exit.from_entry; owner's BSE case).
    pressure_exit_any: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # The fade exit runs on every armed stock, not only Most active ones (pressure_exit.every_stock).
    pressure_exit_all: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # The fade exit also needs the other side to have done this % of the shares traded over pressure_exit_flow_window
    # minutes (0 = the exit candle just closed; trade_flow.py); 0 % = not checked.
    pressure_exit_flow: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    pressure_exit_flow_window: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    # Most active stocks: OFF | CHECK (entries need their side still >= pressure_entry_pct) | AT_ARM (also enter at once).
    pressure_entry: Mapped[str | None] = mapped_column(String(8), nullable=True, default="OFF")
    pressure_entry_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=65.0)
    # Candle-colour mode, Most active stocks: buyers / sellers at pressure_flip_pct % or more overrule the colour.
    pressure_flip: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    pressure_flip_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=65.0)
    # ... and the other side's share of the colour candle's executed volume (trade_flow.py), 0 = not checked.
    pressure_flip_flow: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Executed volume exit (flow_exit.py): close once the other side did flow_exit_pct % of the shares traded at
    # market over the last flow_exit_window minutes (0 = the exit candle); optionally only while losing, and only when
    # the waiting orders agree. Per bot and per stock.
    flow_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    flow_exit_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=60.0)
    flow_exit_window: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    flow_exit_loss: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Readings in a row the executed volume exit needs (flow_exit.streak); 1 = one reading.
    flow_exit_streak: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    flow_exit_book: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # EXIT = the executed volume closes the trade itself; CONFIRM = it only lets the other signal exits close (flow_exit.py).
    flow_exit_mode: Mapped[str | None] = mapped_column(String(10), nullable=True, default="EXIT")
    # Simple order-flow check (order_gate.py): tick executed and / or waiting for the entry and the exit, each with a
    # typed %. Entry: every ticked number at least its %. Exit: close once every ticked number is at or under its %.
    og_entry_exec: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    og_entry_exec_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=60.0)
    og_entry_wait: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    og_entry_wait_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=60.0)
    # Backtests only: no saved Most active read near the signal lets the entry through (order_gate.wait_missing_pass).
    og_entry_wait_missing_pass: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    og_exit_exec: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    og_exit_exec_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=45.0)
    og_exit_wait: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    og_exit_wait_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=45.0)
    # Executed volume entry check (flow_exit.py): the order's own side did flow_entry_pct % of the shares traded over the
    # last flow_entry_window minutes (0 = one exit candle's length). Per bot and per stock.
    flow_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    flow_entry_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=55.0)
    flow_entry_window: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    # Executed volume starts the trade (flow_exit.trigger_*): buyers / sellers did flow_trigger_pct % of the shares traded
    # over flow_trigger_window minutes, and the order's side holds flow_trigger_book % of the waiting orders (0 = no check).
    flow_trigger: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    flow_trigger_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=60.0)
    flow_trigger_window: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    flow_trigger_book: Mapped[float | None] = mapped_column(Float, nullable=True, default=55.0)
    # Staged stop plan (stop_plan.py): breakeven at +plan_be_r R, Supertrend trail from +plan_trail_r R.
    stop_plan: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    plan_be_r: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    plan_trail_r: Mapped[float | None] = mapped_column(Float, nullable=True, default=2.0)
    # SMA 9 deceleration guard (decel_guard.py): exit on the bend, slope in ATR per candle.
    decel_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    decel_lookback: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    decel_arm_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.10)
    decel_drop_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=50.0)
    decel_min_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.02)
    decel_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    decel_confirm: Mapped[str | None] = mapped_column(String(5), nullable=True, default="CLOSE")
    decel_pierce_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    decel_peak_from: Mapped[str | None] = mapped_column(String(5), nullable=True, default="ENTRY")
    # Structural exit, recovery hold and the Bot 2 handoff (recovery.py).
    slow_sma_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    recovery_hold: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    recovery_tolerance_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.15)
    recovery_emergency_mult: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    recovery_atr_mult: Mapped[float | None] = mapped_column(Float, nullable=True, default=2.5)
    recovery_max_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=6)
    recovery_handoff: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    recovery_sma_target: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # Open-profit lock, per bot (open_lock.py): keep a % of the best open profit, close the open trades below it.
    open_lock: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    open_lock_start: Mapped[float | None] = mapped_column(Float, nullable=True, default=5000.0)
    open_lock_keep: Mapped[float | None] = mapped_column(Float, nullable=True, default=70.0)
    open_lock_start2: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    open_lock_keep2: Mapped[float | None] = mapped_column(Float, nullable=True, default=75.0)
    # Day loss for a group of stocks, per bot (group_loss.py): the listed stocks' day P&L at -₹ stops them for the day.
    group_loss: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    group_loss_symbols: Mapped[str | None] = mapped_column(String(1200), nullable=True, default="")
    group_loss_rs: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # All-bots day target / stop loss in ₹ (all_bots_guard.py), read from row 1 only; 0 = off.
    all_bots_target: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    all_bots_stop: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    all_bots_squareoff: Mapped[str | None] = mapped_column(String(5), nullable=True, default="")
    # All-bots profit safety net (all_bots_guard.trail_floor), row 1 only: once today's combined P&L has reached
    # `all_bots_trail_start` ₹, close every bot when it falls back to `all_bots_trail_keep` % of the day's best;
    # from `all_bots_trail_start2` ₹ (0 = no second step) keep `all_bots_trail_keep2` % instead. Off by default.
    all_bots_trail: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    all_bots_trail_start: Mapped[float | None] = mapped_column(Float, nullable=True, default=5000.0)
    all_bots_trail_keep: Mapped[float | None] = mapped_column(Float, nullable=True, default=70.0)
    all_bots_trail_start2: Mapped[float | None] = mapped_column(Float, nullable=True, default=10000.0)
    all_bots_trail_keep2: Mapped[float | None] = mapped_column(Float, nullable=True, default=75.0)
    # Its two options on the typed numbers (all_bots_guard.net_extra): the net closes nothing before
    # `all_bots_trail_from` ("HH:MM", "" = any time); on a day whose best reached `all_bots_trail_strong_rs` ₹ (0 = off)
    # by `all_bots_trail_strong_at` ("HH:MM", "" = off) it keeps `all_bots_trail_strong_keep` % of the best instead.
    all_bots_trail_from: Mapped[str | None] = mapped_column(String(5), nullable=True, default="")
    all_bots_trail_strong_at: Mapped[str | None] = mapped_column(String(5), nullable=True, default="")
    all_bots_trail_strong_rs: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    all_bots_trail_strong_keep: Mapped[float | None] = mapped_column(Float, nullable=True, default=50.0)
    # Enter the all-bots levels as % of the practice wallet's money (all_bots_guard.capital) instead of ₹:
    # `all_bots_unit` "RS" (default, the ₹ fields above) | "PCT" (the *_pct fields below; the keep % stay as they are).
    all_bots_unit: Mapped[str | None] = mapped_column(String(3), nullable=True, default="RS")
    all_bots_target_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    all_bots_stop_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    all_bots_trail_start_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    all_bots_trail_start2_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # The safety net's numbers: "STEPS" = the ones typed above (default) | "AUTO" = worked out from the bots' own
    # recent days (all_bots_guard.auto_rule); `all_bots_auto_loss` adds the automatic loss quit (AUTO only).
    all_bots_trail_mode: Mapped[str | None] = mapped_column(String(5), nullable=True, default="STEPS")
    all_bots_auto_loss: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    # Trailing stop on the day's combined P&L (all_bots_guard.tsl_rule), row 1 only, off by default: the stop starts
    # `all_bots_tsl_sl` under ₹0 and moves `all_bots_tsl_move` up for each full `all_bots_tsl_step` the day's best gains.
    # `all_bots_tsl_unit` "RS" = the numbers are ₹, "PCT" = % of the practice wallet's money.
    all_bots_tsl: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    all_bots_tsl_unit: Mapped[str | None] = mapped_column(String(3), nullable=True, default="RS")
    all_bots_tsl_sl: Mapped[float | None] = mapped_column(Float, nullable=True, default=5000.0)
    all_bots_tsl_step: Mapped[float | None] = mapped_column(Float, nullable=True, default=1000.0)
    all_bots_tsl_move: Mapped[float | None] = mapped_column(Float, nullable=True, default=1000.0)
    # All-bots P&L alerts (pnl_alerts.py), read from row 1 only: ₹ levels (0 = off), how, which P&L.
    pnl_alert_profit: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    pnl_alert_loss: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    pnl_alert_telegram: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    pnl_alert_call: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    pnl_alert_basis: Mapped[str | None] = mapped_column(String(5), nullable=True, default="GROSS")
    # News entries (news_entry.py), read from row 1 only: the bot (0 = off), weakest impact, scope, age, per-day cap.
    news_entry_bot: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    news_entry_impact: Mapped[str | None] = mapped_column(String(6), nullable=True, default="HIGH")
    news_entry_scope: Mapped[str | None] = mapped_column(String(5), nullable=True, default="FNO")
    news_entry_max_age_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=15)
    news_entry_max_day: Mapped[int | None] = mapped_column(Integer, nullable=True, default=5)
    # Trend breakout handoff back to Bot 3 (breakout.py).
    breakout_handoff: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    breakout_atr_mult: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.8)
    breakout_gap_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.20)
    breakout_volume_mult: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    # What counts as a breakout (CANDLE: one tall candle; STRONG: the 7-check strong trend), and whether an open trade
    # against it is cut at once (off by default: it runs to its own exits, then the stock moves).
    breakout_rule: Mapped[str | None] = mapped_column(String(8), nullable=True, default="CANDLE")
    breakout_cut: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # The strong-trend rule's checks ("stack:must,vwap:use,run:off,…"; "" = the Scalp page's default) and how many must pass.
    breakout_trend_checks: Mapped[str | None] = mapped_column(String(160), nullable=True, default="")
    breakout_trend_need: Mapped[int | None] = mapped_column(Integer, nullable=True, default=6)
    # When a breakout moves the stock: ANY (as before) or IN_PROFIT (only while this bot holds a trade on the trend's side
    # that is in profit; the trade is kept and the target bot opens the same side at once, breakout.py).
    breakout_when: Mapped[str | None] = mapped_column(String(12), nullable=True, default="ANY")
    # With IN_PROFIT: the smallest profit before the stock moves, in % of the entry and in ₹ a share (0 = any profit).
    breakout_min_profit_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    breakout_min_profit_rs: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Move a stock to Bot 2 after this many losing trades on it today on this bot (0 = off, recovery.py).
    chop_losses: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    # Un-arm a stock once its trend fades (fade_unarm.py): on/off, what counts as faded, minutes in a row.
    fade_unarm: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    fade_unarm_rule: Mapped[str | None] = mapped_column(String(8), nullable=True, default="PHASE")
    fade_unarm_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=30)
    # Trade on the trend reading (trend_trade.py): enter on the trend score / phase, close when it fades.
    tq_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    tq_entry_score: Mapped[int | None] = mapped_column(Integer, nullable=True, default=70)
    tq_entry_phase: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    tq_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    tq_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    tq_exit_score: Mapped[int | None] = mapped_column(Integer, nullable=True, default=40)
    tq_exit_phase: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    tq_all: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    tq_skip_doji: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    tq_doji_pct: Mapped[int | None] = mapped_column(Integer, nullable=True, default=10)
    # Three SMAs stacked with widening gaps as an entry (stack_entry.py): candles in a row both gaps must have
    # widened, the third (longest) SMA, the smallest gap in %, and "only this opens trades".
    stack_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    stack_widen: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    stack_third: Mapped[int | None] = mapped_column(Integer, nullable=True, default=50)
    stack_min_gap: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.05)
    stack_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Only a fresh line-up: the three lines stacked no more than stack_fresh_candles closed candles ago (stack_entry).
    stack_fresh: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    stack_fresh_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=6)
    # Which gaps the three-SMA entry's widening and smallest-gap checks read: BOTH | FAST (fast / middle only).
    stack_pairs: Mapped[str | None] = mapped_column(String(8), nullable=True, default="BOTH")
    # Enter when the Trend quality auto-arm arms a stock (arm_entry.py): the arm is the signal; asked each closed
    # candle for arm_entry_wait_min minutes (0 = until the cut-off), every entry check applies.
    arm_entry: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    arm_entry_wait_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=30)
    # Technical setups as entries (setups.py): a CSV of ORB / VWAP_PULL / SQUEEZE / BREAKOUT / INSIDE ("" = off), only
    # these open trades, the side kept, the with-the-day's-trend (VWAP) and volume confirmations, and each setup's number.
    setup_entry: Mapped[str | None] = mapped_column(String(80), nullable=True, default="")
    setup_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    setup_side: Mapped[str | None] = mapped_column(String(8), nullable=True, default="BOTH")
    setup_trend: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    setup_vol_mult: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    setup_orb_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=15)
    setup_break_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=20)
    setup_squeeze_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=30)
    # Loss guards (loss_guard.py): the time stop (candles since the entry, 0 = off; the move in ATRs a trade must have
    # made by then) and the pause after losing trades in a row (0 = off; minutes, 0 = the rest of the day; per bot).
    time_stop_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    time_stop_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.5)
    # Each stock's own exit, learned from its candles (own_exit.py): off by default; while a stock's learned profile is
    # usable its fixed counter-candle and SMA 9 turn exits are skipped (own_exit_replace); the profile is canonical
    # JSON saved as the stock's own setting ("" = none).
    own_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    own_exit_replace: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=True)
    own_exit_profile: Mapped[str | None] = mapped_column(String(600), nullable=True, default="")
    # Whipsaw and give-back guards (whipsaw_guard.py), all off by default: don't chase a stretched entry, close a
    # setup that failed in its first candles, and tighten the profit lock on signs of a peak.
    use_stretch: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    stretch_line: Mapped[str | None] = mapped_column(String(8), nullable=True, default="FAST")
    stretch_max_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    fail_exit: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    fail_level: Mapped[str | None] = mapped_column(String(8), nullable=True, default="SIGNAL")
    fail_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    fail_buffer_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    peak_guard: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    peak_min_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    peak_climax_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=2.0)
    peak_stretch_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=2.5)
    peak_keep: Mapped[float | None] = mapped_column(Float, nullable=True, default=85.0)
    loss_streak_max: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    loss_streak_pause_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=30)
    # Special quantity for stocks that had a split or bonus (split_qty.py): OFF | TIMES | OWN; the bot's own.
    split_qty: Mapped[str | None] = mapped_column(String(8), nullable=True, default="OFF")
    split_qty_own: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    split_qty_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=90)
    # Stocks whose own quantity was typed in the quantity list (stock_qty.py), comma-separated; the numbers are in
    # stock_settings. The wallet's auto quantity leaves these alone.
    qty_list: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    # Opening range (opening_range.py): four checks on 09:15–09:30, each its own tick box.
    use_or_volume: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    use_or_vwap: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    use_or_spread: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    use_or_break: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    or_volume_ratio: Mapped[float | None] = mapped_column(Float, nullable=True, default=2.0)
    or_spread_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.10)
    # Entry: "SMA" (cross, the default) or "PATTERN" (candle_patterns.py): buy a
    # bullish / short a bearish pattern at the start of the next pattern_tf
    # candle and close at its end; or "COLOUR" (candle_patterns.colour_call): ride
    # the pattern_tf candle colour, reversing on the first candle of the other colour.
    entry_mode: Mapped[str | None] = mapped_column(String, nullable=True, default="SMA")
    pattern_tf: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    # Candle interval in minutes (candles.py: 1, 2, 3, 5, 10, 15). The 1-minute
    # tape is grouped into candles of this length before the strategy reads it.
    candle_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    pattern_trend: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    pattern_set: Mapped[str | None] = mapped_column(String, nullable=True, default="STRONG")
    pattern_min_edge: Mapped[float | None] = mapped_column(Float, nullable=True, default=1.5)
    # Candle colour (entry_mode COLOUR): candles of one colour in a row needed to enter or turn
    # (1-5), and the smallest body in % of the close that counts as a colour (0 = any).
    colour_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    colour_min_body: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Smallest body: "PCT" (% of price; per colour candle size in colour_body_by_tf "5:0.05,15:0.15", else
    # colour_min_body) or "ATR" (colour_body_atr × the Wilder ATR 14 of the colour candles).
    colour_body_unit: Mapped[str | None] = mapped_column(String, nullable=True, default="PCT")
    colour_body_by_tf: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    colour_body_atr: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Each candle of the colour run's own smallest body, oldest first, in the unit above ("0.1,0.5"; "" = off).
    colour_body_seq: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    # Inside candles (candle_patterns.inside_colour): when every candle of this size (1/2/3/5/10, 0 = off) inside the
    # newest colour candle is its colour, that candle alone is enough, with its own smallest body in % (0 = any).
    colour_inside_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    colour_inside_body: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Candle colour: a separate rule for closing a trade (colour_exit.py); entries keep the rules above.
    colour_exit_on: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    colour_exit_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    colour_exit_body: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.2)
    colour_exit_inside: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Candle colour: Force order follows the last closed colour candle instead of the SMAs (colour_force.py).
    colour_force: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Candle-colour entries wait for a pullback (colour_pull.py): OFF | HALF | LOW | SMA9.
    colour_pull: Mapped[str | None] = mapped_column(String(8), nullable=True, default="OFF")
    colour_pull_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    colour_pull_market: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Second candle (entry_mode NTH_CANDLE, nth_candle.py): which candle of the day (1-6), its size in
    # minutes (1/3/5/10/15; the bot's own candle in this mode), the smallest body in % of the close
    # (0 = any) and the least volume vs usual at its close (0 = off).
    nth_candle_no: Mapped[int | None] = mapped_column(Integer, nullable=True, default=2)
    nth_candle_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=5)
    nth_min_body_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    nth_min_rvol: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.0)
    # Which way (NTH that candle / MAJORITY most of candles 1..N / AGREE that candle when most agree), how "most" is
    # counted (COUNT green vs red / SIZE bodies added up), and whether to enter at once without the entry checks.
    nth_side_rule: Mapped[str | None] = mapped_column(String, nullable=True, default="NTH")
    nth_majority_by: Mapped[str | None] = mapped_column(String, nullable=True, default="COUNT")
    nth_skip_checks: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    nth_dir_rule: Mapped[str | None] = mapped_column(String(8), nullable=True, default="COLOUR")
    gap_entry_delay_min: Mapped[int] = mapped_column(Integer, default=0)
    gap_entry_window_min: Mapped[int] = mapped_column(Integer, default=0)
    max_daily_loss: Mapped[float] = mapped_column(Float, default=5000.0)
    max_trades_per_day: Mapped[int] = mapped_column(Integer, default=40)
    # Entries one stock may take per IST day on this bot (0 = no cap); per bot and per stock (stock_settings).
    max_trades_per_stock: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    # Candles a stock waits after any exit before its next entry (0 = off, max 10; reentry_wait.py); per bot and per stock.
    reentry_wait_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    # 1 after the one-time raise from the old default of 15. A later edit to
    # 15 is kept.
    max_trades_bumped: Mapped[int] = mapped_column(Integer, default=1)
    square_off_time: Mapped[str] = mapped_column(String, default="15:15")
    # No new position from this time. Open ones still close on a cross,
    # the stop, or the square-off.
    entry_cutoff_time: Mapped[str] = mapped_column(String, default="15:00")
    trading_mode: Mapped[str] = mapped_column(String, default="PAPER")
    # Per-stock strategy overrides as JSON: {"TCS": {"qty": 50, "stop_type": "TSL"}}.
    # Only STOCK_FIELDS (strategy_engine.py) are read from it; the account-wide
    # risk limits, cut-off, square-off and mode always come from this row.
    stock_settings: Mapped[str] = mapped_column(String, default="{}")
    # 1-minute human review (review.py), off by default: when an open trade's
    # SMA gap narrows to within review_gap_pct % around a cross on the bot's
    # candle, show the closed 1-minute candles and ask EXIT or WAIT. No answer
    # changes nothing. At most one review per uncertain stretch, and none
    # within review_cooldown_min minutes of the last one on that trade.
    review_on: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    review_gap_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.03)
    review_cooldown_min: Mapped[int | None] = mapped_column(Integer, nullable=True, default=15)
    # Smart review (review.py): once the bot's own candle is uncertain, read a
    # shorter check candle (1/2/3/5/10/15 min, built from the 1-minute tape) and
    # prompt only when it reads against or not-with the trade. If nobody answers,
    # review_default_answer decides: PROMPT (default: today's behaviour, keeps
    # the trade), EXIT (close at once, reason AUTO_REVIEW_EXIT) or CONTINUE
    # (no prompt sent, just a record). No answer never trades on its own.
    # Comma-separated list of check candle sizes (e.g. "1,15") so the smart review can
    # cross-check several timeframes at once. Legacy integer values (just "5") still read fine.
    review_check_minutes: Mapped[str | None] = mapped_column(String, nullable=True, default="1")
    review_check_mode: Mapped[str | None] = mapped_column(String, nullable=True, default="ALWAYS")
    review_default_answer: Mapped[str | None] = mapped_column(String, nullable=True, default="PROMPT")
    # What counts as uncertain (review.py): CSV of GAP / SLOPE / STEEP, joined OR / AND; the fast SMA's slope over
    # review_slope_candles closed candles, flat at or under review_slope_flat %/candle with the trade, steep at
    # review_steep_pct %/candle against it.
    review_conditions: Mapped[str | None] = mapped_column(String, nullable=True, default="GAP")
    review_join: Mapped[str | None] = mapped_column(String, nullable=True, default="OR")
    review_slope_candles: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)
    review_slope_flat: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.01)
    review_steep_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=0.03)
