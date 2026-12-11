from __future__ import annotations

import datetime as dt

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Boolean, Text, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


class BrokerCredential(Base):
    __tablename__ = "broker_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    broker: Mapped[str] = mapped_column(String, unique=True)  # groww | zerodha | angelone
    api_key_encrypted: Mapped[str] = mapped_column(String)
    api_secret_encrypted: Mapped[str] = mapped_column(String)
    totp_secret_encrypted: Mapped[str] = mapped_column(String)
    access_token_encrypted: Mapped[str | None] = mapped_column(String, nullable=True)
    token_expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class AiCredential(Base):
    """LLM provider key, encrypted at rest with the same Fernet vault the
    broker credentials use. Kept in its own table rather than alongside the
    broker rows because this key buys analysis, not market access — sharing a
    table would imply the AI key can reach the broker, which it never does.
    """

    __tablename__ = "ai_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String, unique=True)  # openai
    api_key_encrypted: Mapped[str] = mapped_column(String)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class AiConfig(Base):
    """Singleton row (id=1) describing how the expert is used. Separate from
    the credential so deleting the key does not silently reset the gate.
    """

    __tablename__ = "ai_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model: Mapped[str] = mapped_column(String, default="gpt-5")
    web_search_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    gate_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    min_conviction: Mapped[int] = mapped_column(Integer, default=60)
    require_agreement: Mapped[bool] = mapped_column(Boolean, default=True)
    cache_ttl_sec: Mapped[int] = mapped_column(Integer, default=900)


class AiAnalysis(Base):
    """Every expert view is persisted — on-demand ones and the ones the bot
    gate consulted alike. Without this the gate is unauditable: you could see
    that an entry was skipped but never why.
    """

    __tablename__ = "ai_analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String)
    stance: Mapped[str] = mapped_column(String)  # BULLISH | BEARISH | NEUTRAL
    conviction: Mapped[int] = mapped_column(Integer, default=0)
    sentiment_label: Mapped[str] = mapped_column(String, default="NEUTRAL")
    sentiment_score: Mapped[float] = mapped_column(Float, default=0.0)
    thesis: Mapped[str] = mapped_column(Text, default="")
    catalysts: Mapped[str] = mapped_column(Text, default="[]")  # JSON array
    risks: Mapped[str] = mapped_column(Text, default="[]")  # JSON array
    invalidation: Mapped[str] = mapped_column(Text, default="")
    sources: Mapped[str] = mapped_column(Text, default="[]")  # JSON array of {title,url}
    recency_note: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String, default="")
    web_search_used: Mapped[bool] = mapped_column(Boolean, default=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    requested_by: Mapped[str] = mapped_column(String, default="USER")  # USER | BOT_GATE | PREFETCH
    gate_side: Mapped[str | None] = mapped_column(String, nullable=True)  # side the bot wanted
    gate_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    gate_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    trade_id: Mapped[int | None] = mapped_column(ForeignKey("trades.id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class RiskSettings(Base):
    __tablename__ = "risk_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_capital: Mapped[float] = mapped_column(Float, default=100_000.0)
    risk_per_trade_pct: Mapped[float] = mapped_column(Float, default=1.0)
    daily_max_loss_pct: Mapped[float] = mapped_column(Float, default=2.0)
    max_trades_per_day: Mapped[int] = mapped_column(Integer, default=5)
    max_spread_pct: Mapped[float] = mapped_column(Float, default=0.15)
    daily_profit_target_pct: Mapped[float] = mapped_column(Float, default=0.0)
    max_leverage: Mapped[float] = mapped_column(Float, default=5.0)
    min_edge_multiple: Mapped[float] = mapped_column(Float, default=1.5)
    square_off_time_ist: Mapped[str] = mapped_column(String, default="15:30")


class DailyRiskRecord(Base):
    __tablename__ = "daily_risk_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_date: Mapped[str] = mapped_column(String, unique=True)
    trades_taken: Mapped[int] = mapped_column(Integer, default=0)
    realized_pnl: Mapped[float] = mapped_column(Float, default=0.0)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    lock_reason: Mapped[str] = mapped_column(String, default="")


class Trade(Base):
    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mode: Mapped[str] = mapped_column(String)  # paper | live
    symbol: Mapped[str] = mapped_column(String)
    side: Mapped[str] = mapped_column(String)  # BUY | SELL
    quantity: Mapped[int] = mapped_column(Integer)
    entry_price: Mapped[float] = mapped_column(Float)
    stop_loss: Mapped[float] = mapped_column(Float)
    target: Mapped[float] = mapped_column(Float)
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String, default="OPEN")  # OPEN | CLOSED | CANCELLED
    pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    strategy: Mapped[str] = mapped_column(String, default="ORB")
    # Reporting columns. Rows written before this schema read back as the
    # defaults below, so the reports layer must not present them as measured.
    source: Mapped[str] = mapped_column(String, default="MANUAL")  # MANUAL | BOT
    # Which virtual wallet this trade belongs to. AUTO is the original
    # dashboard/bot account; MANUAL is the separate discretionary desk,
    # which has its own capital, balance and reports.
    account: Mapped[str] = mapped_column(String, default="AUTO")  # AUTO | MANUAL
    # Which price series this position references. A simulated series does
    # not survive a restart, so a position opened against one cannot be
    # honestly closed against the next run's prices.
    feed_source: Mapped[str] = mapped_column(String, default="unknown")  # simulated | live | unknown
    # Groww's own id when this row was accepted by the broker. Empty for a
    # practice fill. Restoring an open row uses this so a later exit can be
    # sent to Groww, and a practice row is never mistaken for one.
    broker_order_id: Mapped[str | None] = mapped_column(String, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    entry_charges: Mapped[float] = mapped_column(Float, default=0.0)
    exit_charges: Mapped[float] = mapped_column(Float, default=0.0)
    opened_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    closed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)


class StrategyLog(Base):
    __tablename__ = "strategy_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    level: Mapped[str] = mapped_column(String, default="INFO")
    message: Mapped[str] = mapped_column(String)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class WatchlistSymbol(Base):
    """A symbol the user searched for and added to live streaming, beyond the
    bot's fixed 20-name strategy universe. Persisted so an added symbol is
    still there after a restart — otherwise every search would have to be
    redone each session.
    """

    __tablename__ = "watchlist_symbols"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, unique=True)
    added_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)



class ScannerConfig(Base):
    """Singleton (id=1) holding the scanner's strategy parameters.

    Separate from the ORB bot's StrategyConfig on purpose: the scanner only
    watches and alerts, it never places an order, so sharing a config would
    imply a coupling that must not exist.
    """

    __tablename__ = "scanner_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    timeframe: Mapped[str] = mapped_column(String, default="5m")
    fast_period: Mapped[int] = mapped_column(Integer, default=9)
    fast_type: Mapped[str] = mapped_column(String, default="EMA")   # EMA | SMA
    slow_period: Mapped[int] = mapped_column(Integer, default=21)
    slow_type: Mapped[str] = mapped_column(String, default="EMA")
    signal_type: Mapped[str] = mapped_column(String, default="BOTH")  # GOLDEN_CROSS | DEATH_CROSS | BOTH
    trend_filter: Mapped[bool] = mapped_column(Boolean, default=True)
    trend_period: Mapped[int] = mapped_column(Integer, default=50)
    volume_filter: Mapped[bool] = mapped_column(Boolean, default=True)
    volume_multiplier: Mapped[float] = mapped_column(Float, default=1.5)
    volume_lookback: Mapped[int] = mapped_column(Integer, default=20)
    # Require a supporting candlestick pattern on the signal bar. A crossover
    # alone is a line-cross; a crossover confirmed by a reversal candle is a
    # line-cross the bar itself agrees with.
    pattern_filter: Mapped[bool] = mapped_column(Boolean, default=False)
    # How many recent bars may supply the confirming candle. Requiring it on
    # the signal bar exactly rejected ~96% of crossovers on real data —
    # technically correct, practically useless. Traders mean "a reversal
    # candle showed up recently", which is what a small window expresses.
    pattern_lookback: Mapped[int] = mapped_column(Integer, default=3)
    # Price band, in rupees. 0 means no limit on that side. A 1 lakh account
    # cannot meaningfully trade a 13,000-rupee stock, so scanning it only
    # produces alerts that cannot be acted on.
    # Trend-strength gate. A moving-average crossover is a trend-following
    # signal; in a range it sells the dip and buys the bounce (whipsaw).
    # ADX below the threshold means there is no trend to follow.
    adx_filter: Mapped[bool] = mapped_column(Boolean, default=True)
    adx_threshold: Mapped[float] = mapped_column(Float, default=20.0)
    rsi_filter: Mapped[bool] = mapped_column(Boolean, default=True)
    rsi_overbought: Mapped[float] = mapped_column(Float, default=70.0)
    min_price: Mapped[float] = mapped_column(Float, default=0.0)
    max_price: Mapped[float] = mapped_column(Float, default=0.0)
    # Judge the FORMING bar instead of waiting for it to close. Fires the
    # moment a cross happens, at the cost that a signal can vanish if price
    # crosses back before the bar completes.
    intrabar: Mapped[bool] = mapped_column(Boolean, default=False)
    cooldown_minutes: Mapped[int] = mapped_column(Integer, default=60)
    once_per_session: Mapped[bool] = mapped_column(Boolean, default=True)
    universe: Mapped[str] = mapped_column(String, default="GAINERS")  # WATCHLIST | CORE | CUSTOM | GAINERS
    custom_symbols: Mapped[str] = mapped_column(Text, default="")       # comma-separated when CUSTOM


class ScannerSignal(Base):
    """Every signal the engine fires, with the numbers behind it and what
    happened to the alert. Persisted so a failed send is visible rather than
    vanishing, and so the log survives a restart.
    """

    __tablename__ = "scanner_signals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, index=True)
    timeframe: Mapped[str] = mapped_column(String)
    side: Mapped[str] = mapped_column(String)  # BUY | SELL
    price: Mapped[float] = mapped_column(Float)
    fast_label: Mapped[str] = mapped_column(String, default="")
    slow_label: Mapped[str] = mapped_column(String, default="")
    fast_value: Mapped[float] = mapped_column(Float, default=0.0)
    slow_value: Mapped[float] = mapped_column(Float, default=0.0)
    volume_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    reasons: Mapped[str] = mapped_column(Text, default="[]")  # JSON array
    pattern: Mapped[str | None] = mapped_column(String, nullable=True)          # the CONFIRMING pattern, if the filter was on
    candle_pattern: Mapped[str | None] = mapped_column(String, nullable=True)  # named pattern on the signal bar, if any
    candle_desc: Mapped[str] = mapped_column(String, default="")               # plain shape description, always present
    # The signal bar's own OHLC, so the log can draw the ACTUAL candle. A
    # generic icon per pattern name would show a textbook shape rather than
    # the bar that really fired.
    candle_open: Mapped[float] = mapped_column(Float, default=0.0)
    candle_high: Mapped[float] = mapped_column(Float, default=0.0)
    candle_low: Mapped[float] = mapped_column(Float, default=0.0)
    candle_close: Mapped[float] = mapped_column(Float, default=0.0)
    plain_english: Mapped[str] = mapped_column(Text, default="[]")            # JSON array of jargon-free lines
    candle_ts: Mapped[int] = mapped_column(Integer)
    # PENDING -> SENT | FAILED | SKIPPED (deduped/cooldown/no channel configured)
    alert_status: Mapped[str] = mapped_column(String, default="PENDING")
    alert_error: Mapped[str | None] = mapped_column(String, nullable=True)
    alert_provider: Mapped[str | None] = mapped_column(String, nullable=True)
    feed_source: Mapped[str] = mapped_column(String, default="unknown")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class AlertChannel(Base):
    """WhatsApp delivery credentials, Fernet-encrypted like every other secret
    here. One row per provider so switching providers does not destroy the
    other's settings.
    """

    __tablename__ = "alert_channels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String, unique=True)  # callmebot | twilio | telegram
    # "trade" = all trade alerts (fills, closes, warnings); "critical" = bot-down / app-hung only.
    channel_type: Mapped[str] = mapped_column(String, default="trade")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # callmebot: phone + apikey. twilio: account_sid + auth_token + from/to.
    target_encrypted: Mapped[str] = mapped_column(String, default="")
    secret_encrypted: Mapped[str] = mapped_column(String, default="")
    extra_encrypted: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class AlertPrefs(Base):
    """Owner's alert switches (one row, id 1). No secrets here.

    When the app stops (a deploy or restart) outside market hours
    (09:00-15:45 IST, Mon-Fri): ring the phone-call channel, and send the
    stop message to Telegram / WhatsApp. In market hours both always happen.
    """

    __tablename__ = "alert_prefs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    after_hours_stop_call: Mapped[bool] = mapped_column(Boolean, default=True)
    after_hours_stop_message: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class OptionPaperTrade(Base):
    """A practice option position on the Options page. Never sent to Groww.

    `feed` is the price feed it was filled on (groww | simulated); it is marked and
    closed on that feed only, so simulated and real prices never mix in one trade.
    """

    __tablename__ = "option_paper_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    underlying: Mapped[str] = mapped_column(String)
    expiry: Mapped[str] = mapped_column(String)  # YYYY-MM-DD
    strike: Mapped[float] = mapped_column(Float)
    option_type: Mapped[str] = mapped_column(String)  # CE | PE
    trading_symbol: Mapped[str] = mapped_column(String)
    side: Mapped[str] = mapped_column(String)  # BUY | SELL
    lots: Mapped[int] = mapped_column(Integer)
    lot_size: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    entry_price: Mapped[float] = mapped_column(Float)
    entry_spot: Mapped[float | None] = mapped_column(Float, nullable=True)
    feed: Mapped[str] = mapped_column(String, default="simulated")
    status: Mapped[str] = mapped_column(String, default="OPEN")  # OPEN | CLOSED
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String, nullable=True)  # MANUAL_EXIT | EXPIRED
    pnl: Mapped[float | None] = mapped_column(Float, nullable=True)  # before charges
    charges: Mapped[float | None] = mapped_column(Float, nullable=True)
    opened_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    closed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)


class NewsWatchSettings(Base):
    """News alerts for armed / held stocks (one row, id 1). See app/services/news_impact.py."""

    __tablename__ = "news_watch_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    every_min: Mapped[int] = mapped_column(Integer, default=15)
    min_impact: Mapped[str] = mapped_column(String, default="MEDIUM")  # LOW | MEDIUM | HIGH
    use_ai: Mapped[bool] = mapped_column(Boolean, default=True)  # only when an OpenAI key is saved
    popup: Mapped[bool] = mapped_column(Boolean, default=True)
    telegram: Mapped[bool] = mapped_column(Boolean, default=True)
    call_critical: Mapped[bool] = mapped_column(Boolean, default=True)
    extra_symbols: Mapped[str] = mapped_column(String, default="")  # comma-separated
    # Every F&O stock's NSE filings too (one market-wide request a pass): a pop-up for HIGH / critical
    # news; Telegram for them only with fno_telegram. The armed / held stocks keep the full read above.
    all_fno: Mapped[bool] = mapped_column(Boolean, default=True)
    fno_telegram: Mapped[bool] = mapped_column(Boolean, default=False)


class NewsAlert(Base):
    """One news alert (or, with `grouped`, a headline sent inside another alert). `key` is the headline's id."""

    __tablename__ = "news_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, index=True)
    key: Mapped[str] = mapped_column(String, index=True)
    sentiment: Mapped[str] = mapped_column(String)
    impact: Mapped[str] = mapped_column(String)
    critical: Mapped[bool] = mapped_column(Boolean, default=False)
    action: Mapped[str] = mapped_column(String, default="NO_ACTION")
    title: Mapped[str] = mapped_column(String)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON: text, items, action, overall
    popup: Mapped[bool] = mapped_column(Boolean, default=True)
    grouped: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)



class NewsWatchList(Base):
    """A named list of stocks whose news is watched (the News page). See app/services/news_lists.py."""

    __tablename__ = "news_watch_lists"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    symbols: Mapped[str] = mapped_column(Text, default="")  # comma-separated, in the order added
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class UsCredential(Base):
    """Alpaca market-data key pair for the US practice desk, encrypted with the desk's vault. Read-only use."""

    __tablename__ = "us_credentials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String, unique=True)  # alpaca
    key_id_encrypted: Mapped[str] = mapped_column(String)
    secret_encrypted: Mapped[str] = mapped_column(String)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


class UsDeskConfig(Base):
    """US practice desk settings (one row, id 1). See app/services/us_desk.py. Times are New York time."""

    __tablename__ = "us_desk_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    running: Mapped[bool] = mapped_column(Boolean, default=False)
    symbols: Mapped[str] = mapped_column(String, default="AAPL,MSFT,NVDA,TSLA,AMZN")  # armed, comma-separated
    candle_minutes: Mapped[int] = mapped_column(Integer, default=5)
    sma_fast: Mapped[int] = mapped_column(Integer, default=9)
    sma_slow: Mapped[int] = mapped_column(Integer, default=21)
    atr_period: Mapped[int] = mapped_column(Integer, default=14)
    stop_on: Mapped[bool] = mapped_column(Boolean, default=True)
    atr_mult: Mapped[float] = mapped_column(Float, default=1.5)
    allow_short: Mapped[bool] = mapped_column(Boolean, default=True)
    dollars_per_trade: Mapped[float] = mapped_column(Float, default=1000.0)
    max_trades_per_day: Mapped[int] = mapped_column(Integer, default=20)
    daily_loss_limit: Mapped[float] = mapped_column(Float, default=200.0)  # $ before charges; 0 = off
    entry_start: Mapped[str] = mapped_column(String, default="09:35")
    entry_cutoff: Mapped[str] = mapped_column(String, default="15:30")
    square_off: Mapped[str] = mapped_column(String, default="15:50")
    # The Groww US check (read-only): the last answer of Groww's API for a US price.
    groww_check_symbol: Mapped[str] = mapped_column(String, default="AAPL")
    groww_checked_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    groww_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    groww_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    groww_alerted: Mapped[bool] = mapped_column(Boolean, default=False)


class UsPaperTrade(Base):
    """A US practice trade. Filled locally on the desk's US feed; never sent to any broker."""

    __tablename__ = "us_paper_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, index=True)
    direction: Mapped[str] = mapped_column(String)  # LONG | SHORT
    qty: Mapped[int] = mapped_column(Integer)
    entry_price: Mapped[float] = mapped_column(Float)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    entry_reason: Mapped[str] = mapped_column(String, default="SMA_CROSS")
    feed: Mapped[str] = mapped_column(String, default="simulated")  # alpaca | simulated
    status: Mapped[str] = mapped_column(String, default="OPEN")  # OPEN | CLOSED
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    pnl: Mapped[float | None] = mapped_column(Float, nullable=True)  # $ before charges
    charges: Mapped[float | None] = mapped_column(Float, nullable=True)  # $ estimate (SEC + FINRA TAF on the sell)
    trade_day: Mapped[str] = mapped_column(String, index=True)  # New York date, YYYY-MM-DD
    opened_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)  # UTC
    closed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)  # UTC


class McxDeskConfig(Base):
    """MCX practice desk settings (one row, id 1). See app/services/mcx_desk.py. Times are IST."""

    __tablename__ = "mcx_desk_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    running: Mapped[bool] = mapped_column(Boolean, default=False)
    symbols: Mapped[str] = mapped_column(String, default="GOLDM,SILVERM,CRUDEOIL")  # MCX underlyings, comma-separated
    feed_pref: Mapped[str] = mapped_column(String, default="AUTO")  # AUTO (Groww when logged in) | SIMULATED
    sim_any_hour: Mapped[bool] = mapped_column(Boolean, default=True)  # the simulated feed ignores the MCX session
    candle_minutes: Mapped[int] = mapped_column(Integer, default=15)
    entry_rule: Mapped[str] = mapped_column(String, default="MA_CROSS")  # MA_CROSS | SUPERTREND | BREAKOUT
    ma_type: Mapped[str] = mapped_column(String, default="EMA")  # EMA | SMA
    ma_fast: Mapped[int] = mapped_column(Integer, default=9)
    ma_slow: Mapped[int] = mapped_column(Integer, default=21)
    breakout_candles: Mapped[int] = mapped_column(Integer, default=20)
    st_period: Mapped[int] = mapped_column(Integer, default=10)
    st_mult: Mapped[float] = mapped_column(Float, default=3.0)
    late_entry_candles: Mapped[int] = mapped_column(Integer, default=2)  # a refused signal may still enter this many candles later
    # Checks before an entry.
    use_trend: Mapped[bool] = mapped_column(Boolean, default=True)
    trend_ma: Mapped[int] = mapped_column(Integer, default=50)
    use_adx: Mapped[bool] = mapped_column(Boolean, default=True)
    adx_min: Mapped[float] = mapped_column(Float, default=20.0)
    use_vwap: Mapped[bool] = mapped_column(Boolean, default=True)
    use_st: Mapped[bool] = mapped_column(Boolean, default=False)
    use_htf: Mapped[bool] = mapped_column(Boolean, default=False)
    htf_minutes: Mapped[int] = mapped_column(Integer, default=60)
    htf_ma: Mapped[int] = mapped_column(Integer, default=21)
    use_news_guard: Mapped[bool] = mapped_column(Boolean, default=True)
    news_guard_min: Mapped[int] = mapped_column(Integer, default=15)
    news_times: Mapped[str] = mapped_column(String, default="08:30")  # New York times, every weekday
    allow_short: Mapped[bool] = mapped_column(Boolean, default=True)
    # Exits.
    atr_period: Mapped[int] = mapped_column(Integer, default=14)
    atr_mult: Mapped[float] = mapped_column(Float, default=1.5)
    target_r: Mapped[float] = mapped_column(Float, default=2.0)  # 0 = no target
    breakeven_r: Mapped[float] = mapped_column(Float, default=1.0)  # 0 = off
    trail_start_r: Mapped[float] = mapped_column(Float, default=1.5)  # 0 = off
    trail_atr: Mapped[float] = mapped_column(Float, default=1.5)
    exit_on_opposite: Mapped[bool] = mapped_column(Boolean, default=True)
    reverse_on_signal: Mapped[bool] = mapped_column(Boolean, default=True)
    # Size and the day's limits.
    size_mode: Mapped[str] = mapped_column(String, default="RISK")  # RISK | FIXED
    risk_per_trade: Mapped[float] = mapped_column(Float, default=10_000.0)  # ₹
    fixed_lots: Mapped[int] = mapped_column(Integer, default=1)
    max_lots: Mapped[int] = mapped_column(Integer, default=5)
    capital: Mapped[float] = mapped_column(Float, default=1_000_000.0)  # ₹ practice capital
    max_margin_pct: Mapped[float] = mapped_column(Float, default=60.0)
    max_positions: Mapped[int] = mapped_column(Integer, default=3)
    max_trades_per_day: Mapped[int] = mapped_column(Integer, default=10)
    max_trades_per_symbol: Mapped[int] = mapped_column(Integer, default=3)
    daily_loss_limit: Mapped[float] = mapped_column(Float, default=25_000.0)  # ₹ after charges; 0 = off
    daily_profit_target: Mapped[float] = mapped_column(Float, default=0.0)  # ₹ after charges; 0 = off
    loss_streak_max: Mapped[int] = mapped_column(Integer, default=3)  # 0 = off
    loss_streak_pause_min: Mapped[int] = mapped_column(Integer, default=60)
    # Session (IST).
    entry_start: Mapped[str] = mapped_column(String, default="09:15")
    entry_stop_before_min: Mapped[int] = mapped_column(Integer, default=30)
    square_off_before_min: Mapped[int] = mapped_column(Integer, default=10)
    roll_days: Mapped[int] = mapped_column(Integer, default=5)


class McxPaperTrade(Base):
    """An MCX practice trade. Filled locally on the desk's feed; never sent to Groww, MCX or any broker."""

    __tablename__ = "mcx_paper_trades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String, index=True)  # underlying, e.g. GOLDM
    contract: Mapped[str | None] = mapped_column(String, nullable=True)  # Groww trading symbol; None on the simulator
    expiry: Mapped[str | None] = mapped_column(String, nullable=True)
    multiplier: Mapped[int] = mapped_column(Integer)  # ₹ per ₹1 move for one lot
    lots: Mapped[int] = mapped_column(Integer)
    direction: Mapped[str] = mapped_column(String)  # LONG | SHORT
    entry_price: Mapped[float] = mapped_column(Float)
    stop_price: Mapped[float | None] = mapped_column(Float, nullable=True)  # the stop now
    initial_stop: Mapped[float | None] = mapped_column(Float, nullable=True)
    target_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    risk: Mapped[float | None] = mapped_column(Float, nullable=True)  # ₹ per unit between the fill and the first stop
    atr: Mapped[float | None] = mapped_column(Float, nullable=True)  # ATR at the entry
    best_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_stage: Mapped[str] = mapped_column(String, default="INITIAL")  # INITIAL | BREAKEVEN | TRAIL
    stop_log: Mapped[str | None] = mapped_column(Text, nullable=True)
    margin: Mapped[float | None] = mapped_column(Float, nullable=True)  # ₹ estimate at the entry
    entry_reason: Mapped[str] = mapped_column(String, default="MA_CROSS")
    entry_note: Mapped[str | None] = mapped_column(Text, nullable=True)  # the signal and checks at the entry
    feed: Mapped[str] = mapped_column(String, default="simulated")  # groww | simulated
    status: Mapped[str] = mapped_column(String, default="OPEN")  # OPEN | CLOSED
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    pnl: Mapped[float | None] = mapped_column(Float, nullable=True)  # ₹ before charges
    charges: Mapped[float | None] = mapped_column(Float, nullable=True)  # ₹ estimate (Groww commodity charges)
    r_multiple: Mapped[float | None] = mapped_column(Float, nullable=True)
    trade_day: Mapped[str] = mapped_column(String, index=True)  # IST date, YYYY-MM-DD
    opened_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)  # UTC
    closed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)  # UTC

_engine =create_async_engine(get_settings().database_url, echo=False)
async_session = async_sessionmaker(_engine, expire_on_commit=False)


# `create_all` creates missing TABLES but never adds a column to a table that
# already exists, so an upgraded install would keep its old `trades` table and
# every query naming a new column would fail. SQLite's ADD COLUMN is cheap and
# non-destructive, which is enough for this app's forward-only schema.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "scanner_config": {
        "pattern_filter": "BOOLEAN DEFAULT 0",
        "pattern_lookback": "INTEGER DEFAULT 3",
        "adx_filter": "BOOLEAN DEFAULT 1",
        "adx_threshold": "FLOAT DEFAULT 20",
        "rsi_filter": "BOOLEAN DEFAULT 1",
        "rsi_overbought": "FLOAT DEFAULT 70",
        "min_price": "FLOAT DEFAULT 0",
        "max_price": "FLOAT DEFAULT 0",
        "intrabar": "BOOLEAN DEFAULT 0",
    },
    "scanner_signals": {
        "pattern": "TEXT",
        "candle_pattern": "TEXT",
        "candle_desc": "TEXT DEFAULT ''",
        "candle_open": "FLOAT DEFAULT 0",
        "candle_high": "FLOAT DEFAULT 0",
        "candle_low": "FLOAT DEFAULT 0",
        "candle_close": "FLOAT DEFAULT 0",
        "plain_english": "TEXT DEFAULT '[]'",
    },
    "trades": {
        "source": "TEXT DEFAULT 'MANUAL'",
        "exit_reason": "TEXT",
        "entry_charges": "FLOAT DEFAULT 0.0",
        "exit_charges": "FLOAT DEFAULT 0.0",
        "account": "TEXT DEFAULT 'AUTO'",
        "feed_source": "TEXT DEFAULT 'unknown'",
        "broker_order_id": "TEXT",
    },
    "risk_settings": {
        "daily_profit_target_pct": "FLOAT DEFAULT 0.0",
        "max_leverage": "FLOAT DEFAULT 5.0",
        "min_edge_multiple": "FLOAT DEFAULT 1.5",
    },
    "alert_channels": {
        "channel_type": "TEXT DEFAULT 'trade'",
    },
    "news_watch_settings": {
        "all_fno": "BOOLEAN DEFAULT 1",
        "fno_telegram": "BOOLEAN DEFAULT 0",
    },
}


async def _apply_additive_migrations(conn) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        rows = (await conn.exec_driver_sql(f"PRAGMA table_info({table})")).fetchall()
        existing = {row[1] for row in rows}
        if not existing:
            continue  # table does not exist yet; create_all below makes it complete
        for name, ddl in columns.items():
            if name not in existing:
                await conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


async def init_db() -> None:
    async with _engine.begin() as conn:
        await _apply_additive_migrations(conn)
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text(
                "INSERT OR IGNORE INTO ai_config "
                "(id, model, web_search_enabled, gate_enabled, min_conviction, "
                "require_agreement, cache_ttl_sec) "
                "VALUES (1, 'gpt-5', 1, 0, 60, 1, 900)"
            )
        )
        # No raw seed for scanner_config: its defaults live on the ORM model,
        # not in the DDL, so an id-only INSERT violates NOT NULL and OR IGNORE
        # swallows it — a seed that silently does nothing. ScannerWorker
        # .load_config() creates the row through the ORM instead, which is the
        # one place those defaults are defined.


async def get_session() -> AsyncSession:
    async with async_session() as session:
        yield session
