"""MCX desk: the SMA engine on MCX commodity futures, practice money only.

The owner's request: commodities with the same strategies, screens and charts as the equity bots. So this is the
same `StrategyEngine` (every entry mode, check, exit, stop and target of the SMA terminal), run on MCX futures the
way the research desk runs it on NSE stocks:

* its own settings row (`BotConfig` id 7, `MCX_CONFIG_ID`; created with the column defaults, one lot, entries until
  23:00 and square-off at 23:15), its own book (`MCX`, ids `M-n`), P&L, caps and panic;
* prices come from `McxFeed`: Groww's MCX 1-minute candles and last prices on the desk's own Groww session
  (read-only), else a simulator when no session is logged in. The nearest contract with more than `ROLL_DAYS` to
  expiry is quoted for each commodity (`mcx_contracts.pick`), so the Trade list holds plain names (GOLDM, CRUDEOIL);
* fills are local (`McxBroker`, built on `replay.LocalFills`). **There is no Groww order path here**: nothing in
  this file can place, change or cancel an order;
* the saved quantity is in **lots**; an entry orders lots × the contract's lot size (`_order_qty`), so P&L, stops in
  ₹ and the blotter are in the contract's own units (1 lot of Gold mini = 10, of Crude oil = 100);
* charges are MCX's (`mcx_charges`: flat ₹20 an order, CTT on the sell side, MCX's exchange charge);
* the session is MCX's (`mcx_market`: 09:00 to 23:30 IST, 23:55 in US winter time, Mon-Fri). The first 20 minutes
  are a warm-up like the equity bots' 09:15-09:20 buffer: entries start at 09:20, and candles count from 09:15 like
  every other chart (the 09:00-09:15 candles are on the tape and feed the averages). 30-minute and 1-hour candles
  therefore open at :15 / :45.

It never touches the practice wallet (its margins are futures margins, not 5× equity) and records no per-second
prices. Alerts carry "[MCX]" and never ring.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import time

import pandas as pd

import tick_sizes
from app.services import mcx_market
from app.services.mcx_contracts import SPECS, SUPPORTED, Contract, pick
from database import session_factory
from models import BotConfig
from replay import LocalFills
from strategy_engine import StrategyEngine, trade_names

MCX_CONFIG_ID = 7
BOOK = "MCX"
DEFAULT_SYMBOL = "GOLDM"
ROLL_DAYS = 5  # trade the next contract from this many days before expiry (bullion's delivery period)
HISTORY_DAYS = 6  # calendar days of 1-minute candles read at first (a weekend inside still leaves 4 sessions)
MAX_TAPE = 5000  # 1-minute bars kept per commodity (about 5 MCX sessions)
CANDLE_SEC = 30.0  # Groww's candles are read again this often per watched commodity while MCX is open
CLOSED_SEC = 600.0  # … and this often while it is closed
LTP_SEC = 3.0  # one batched last-price call for every watched commodity
WANT_SEC = 90.0  # a commodity nobody asked for this long leaves the batched price call
RETRY_SEC = 20.0
TICK_SECONDS = 1.0
IDLE_SECONDS = 3.0
CLOSED_SECONDS = 5.0
IST_OFFSET = 19_800

# MCX's own charges (the MCX practice desk's rates, mcx_strategy.py).
BROKERAGE_PER_ORDER = 20.0
CTT_SELL = 0.0001
EXCHANGE_RATE = 0.000021
SEBI_RATE = 0.000001
STAMP_BUY = 0.00002
GST = 0.18

for _spec in SPECS.values():
    # From a tenth of the usual price up: an NSE name that happens to match keeps its own tick.
    tick_sizes.set_extra(_spec.symbol, _spec.tick, _spec.sim_price * 0.1)


def mcx_charges(buy_price: float, sell_price: float, qty: int) -> dict:
    """One round trip of a commodity future, in the shape of `charges.calculate_charges` (`stt` holds the CTT)."""
    qty = int(qty)
    buy_turnover = float(buy_price) * qty
    sell_turnover = float(sell_price) * qty
    total_turnover = buy_turnover + sell_turnover
    brokerage_buy = BROKERAGE_PER_ORDER if buy_turnover > 0 else 0.0
    brokerage_sell = BROKERAGE_PER_ORDER if sell_turnover > 0 else 0.0
    brokerage = brokerage_buy + brokerage_sell
    stt = CTT_SELL * sell_turnover
    exchange_charge = EXCHANGE_RATE * total_turnover
    sebi_fee = SEBI_RATE * total_turnover
    stamp_duty = STAMP_BUY * buy_turnover
    gst = GST * (brokerage + exchange_charge + sebi_fee)
    total_charges = brokerage + stt + exchange_charge + sebi_fee + stamp_duty + gst
    gross_pnl = (float(sell_price) - float(buy_price)) * qty
    return {
        "buy_turnover": buy_turnover,
        "sell_turnover": sell_turnover,
        "total_turnover": total_turnover,
        "brokerage_buy": brokerage_buy,
        "brokerage_sell": brokerage_sell,
        "brokerage": brokerage,
        "stt": stt,
        "exchange_charge": exchange_charge,
        "sebi_fee": sebi_fee,
        "stamp_duty": stamp_duty,
        "gst": gst,
        "total_charges": total_charges,
        "gross_pnl": gross_pnl,
        "net_pnl": gross_pnl - total_charges,
    }


def is_commodity(name: str | None) -> bool:
    return (name or "").upper() in SPECS


def session_bars(frame: pd.DataFrame) -> pd.DataFrame:
    """Only the 1-minute bars inside MCX's session (Mon-Fri, 09:00 to that day's close), volume as a running total
    per IST day (how Groww's candles carry it, and how the engine reads it)."""
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    local = frame["ts"].astype("int64") + IST_OFFSET
    day = local // 86_400
    minute = (local % 86_400) // 60
    weekday = (day + 3) % 7  # 1970-01-01 was a Thursday: Monday = 0
    close = pd.Series(
        [_close_minute(int(d)) for d in day.unique()], index=day.unique()
    ).reindex(day).to_numpy()
    keep = (weekday < 5) & (minute >= 9 * 60) & (minute < close)
    out = frame[keep].copy()
    out["volume"] = pd.to_numeric(out["volume"], errors="coerce").fillna(0.0).groupby(day[keep]).cumsum()
    return out.reset_index(drop=True)


def _close_minute(ist_day: int) -> int:
    t = mcx_market.close_time(dt.date(1970, 1, 1) + dt.timedelta(days=ist_day))
    return t.hour * 60 + t.minute


class McxFeed:
    """1-minute tapes and last prices of MCX commodities. Read-only: candles and prices, never an order."""

    def __init__(self, sim_seed: int | None = None):
        self._sim = None
        self._sim_seed = sim_seed
        self._tapes: dict[str, pd.DataFrame] = {}  # closed minutes (Groww's download, or the simulator's)
        self._tape_at: dict[str, float] = {}
        self._tape_kind: dict[str, str] = {}
        self._forming: dict[str, dict] = {}
        self._retry: dict[str, float] = {}
        self._ltp: dict[str, float] = {}
        self._ltp_at = 0.0
        self._want: dict[str, float] = {}
        self._contracts: dict[str, Contract] = {}
        self._contract_day: dt.date | None = None
        self._groww_ok = False
        self.kind = "SIMULATOR"
        self.error = ""
        #: Set by the engine: true while it holds a trade, so the feed never changes kind under an open position.
        self.busy = lambda: False

    # ---- which feed ------------------------------------------------------------------------

    def _sdk(self):
        if os.environ.get("MCX_FEED", "").lower() in ("sim", "simulator"):
            return None
        try:
            from app.services.mcx_desk import _groww_sdk

            return _groww_sdk()
        except Exception:  # noqa: BLE001 - the terminal on its own, or no session
            return None

    def contract(self, symbol: str) -> Contract:
        """The contract quoted for a commodity today (the spec table's numbers until Groww's list is read)."""
        symbol = symbol.upper()
        found = self._contracts.get(symbol)
        return found if found is not None else pick(symbol, mcx_market.ist_now().date(), ROLL_DAYS, None)

    def multiplier(self, symbol: str) -> int:
        return int(self.contract(symbol).multiplier or SPECS[symbol.upper()].multiplier)

    async def _contract(self, symbol: str) -> Contract:
        today = mcx_market.ist_now().date()
        if self._contract_day != today:
            self._contracts.clear()
            self._contract_day = today
        if symbol not in self._contracts:
            from app.services.mcx_desk import _mcx_rows

            rows = (await asyncio.to_thread(_mcx_rows, [symbol])).get(symbol)
            self._contracts[symbol] = pick(symbol, today, ROLL_DAYS, rows or None)
        return self._contracts[symbol]

    # ---- one commodity ---------------------------------------------------------------------

    async def quote(self, symbol: str) -> tuple[float, pd.DataFrame, str]:
        """(last price, 1-minute candles with the forming one last, where they came from)."""
        symbol = (symbol or "").upper()
        if symbol not in SPECS:
            raise RuntimeError(f"{symbol} is not an MCX commodity this desk knows")
        now = time.time()
        self._want[symbol] = now
        sdk = self._sdk()
        on_sim = self._tape_kind.get(symbol) == "SIMULATOR"
        if sdk is not None and not (on_sim and self.busy()):
            try:
                out = await self._groww_quote(sdk, symbol, now)
            except Exception as exc:  # noqa: BLE001
                from app.services.mcx_desk import _why

                self.error = _why(exc)
                tape = self._tapes.get(symbol)
                if self._tape_kind.get(symbol) == "GROWW" and tape is not None and len(tape):
                    self.kind = "GROWW"
                    return float(tape["close"].iloc[-1]), tape, "LAST CLOSE"
                if self._groww_ok:
                    raise RuntimeError(self.error) from exc
                # Groww has never answered (no commodity segment, no login that works): the simulator, and say why.
            else:
                self._groww_ok = True
                self.kind = "GROWW"
                self.error = ""
                return out
        self.kind = "SIMULATOR"
        return self._sim_quote(symbol, now)

    async def _groww_quote(self, sdk, symbol: str, now: float) -> tuple[float, pd.DataFrame, str]:
        import groww_pressure
        from app.services.mcx_desk import groww_candles

        contract = await self._contract(symbol)
        if not contract.trading_symbol:
            raise RuntimeError(contract.note or f"Groww's instrument list has no live {symbol} future")
        if self._tape_kind.get(symbol) != "GROWW":
            self._tapes.pop(symbol, None)
            self._forming.pop(symbol, None)
        tape = self._tapes.get(symbol)
        open_now = mcx_market.is_open()
        every = CANDLE_SEC if open_now else CLOSED_SEC
        due = tape is None or now - self._tape_at.get(symbol, 0.0) >= every
        if due and now >= self._retry.get(symbol, 0.0) and (tape is None or not groww_pressure.bots_under_pressure()):
            start = now - (HISTORY_DAYS * 86_400 if tape is None else 30 * 60)
            try:
                part = await asyncio.to_thread(groww_candles, sdk, contract.trading_symbol, start, now)
            except Exception:
                self._retry[symbol] = now + RETRY_SEC
                if tape is None:
                    raise
            else:
                self._tape_at[symbol] = now
                if len(part):
                    joined = part if tape is None else pd.concat([tape, part], ignore_index=True)
                    joined = joined.drop_duplicates("ts", keep="last").sort_values("ts")
                    self._tapes[symbol] = joined.tail(MAX_TAPE).reset_index(drop=True)
                    self._tape_kind[symbol] = "GROWW"
        tape = self._tapes.get(symbol)
        if tape is None or tape.empty:
            raise RuntimeError(f"Groww sent no MCX candles for {contract.trading_symbol}")
        if not open_now:
            return float(tape["close"].iloc[-1]), tape, "LAST CLOSE"
        await self._read_ltps(sdk, now)
        price = self._ltp.get(symbol) or float(tape["close"].iloc[-1])
        return price, self._live_frame(symbol, price, now), "GROWW"

    async def _read_ltps(self, sdk, now: float) -> None:
        """One batched last-price call for every commodity asked for lately."""
        if now - self._ltp_at < LTP_SEC:
            return
        import groww_pressure
        from app.services.mcx_desk import groww_ltp

        self._ltp_at = now
        if groww_pressure.bots_under_pressure():
            return
        names = {s: self._contracts[s].trading_symbol for s, at in self._want.items()
                 if now - at <= WANT_SEC and s in self._contracts and self._contracts[s].trading_symbol}
        if not names:
            return
        try:
            got = await asyncio.to_thread(groww_ltp, sdk, list(names.values()))
        except Exception:  # noqa: BLE001 - the last candle's close stands in until the next call
            return
        for symbol, trading_symbol in names.items():
            if got.get(trading_symbol):
                self._ltp[symbol] = float(got[trading_symbol])

    def _sim_quote(self, symbol: str, now: float) -> tuple[float, pd.DataFrame, str]:
        if self._sim is None:
            from app.services.mcx_desk import SimFeed

            self._sim = SimFeed(seed=self._sim_seed)
        self._sim.tick([symbol], now)
        minute = int(now // 60)
        if self._tape_kind.get(symbol) != "SIMULATOR" or self._tape_at.get(symbol) != minute:
            closed = self._sim.frame(symbol)
            closed = closed[closed["ts"] < minute * 60]
            self._tapes[symbol] = session_bars(closed).tail(MAX_TAPE).reset_index(drop=True)
            if self._tape_kind.get(symbol) != "SIMULATOR":
                self._forming.pop(symbol, None)
            self._tape_kind[symbol] = "SIMULATOR"
            self._tape_at[symbol] = minute
        tape = self._tapes[symbol]
        if not mcx_market.is_open():
            last = float(tape["close"].iloc[-1]) if len(tape) else SPECS[symbol].sim_price
            return last, tape, "SIMULATOR"
        price = float(self._sim.price(symbol) or SPECS[symbol].sim_price)
        return price, self._live_frame(symbol, price, now), "SIMULATOR"

    def _live_frame(self, symbol: str, price: float, now: float) -> pd.DataFrame:
        """The closed minutes plus the forming one, built from every price seen in it."""
        minute = int(now // 60) * 60
        tape = self._tapes[symbol]
        bar = self._forming.get(symbol)
        if bar is None or bar["ts"] != minute:
            if bar is not None and bar["ts"] < minute and not (tape["ts"] == bar["ts"]).any():
                # The minute just ended and Groww's download has not brought it yet: keep what was seen of it.
                tape = pd.concat([tape, pd.DataFrame([bar])], ignore_index=True).sort_values("ts").reset_index(drop=True)
                self._tapes[symbol] = tape
            bar = {"ts": minute, "open": price, "high": price, "low": price, "close": price, "volume": 0.0}
            self._forming[symbol] = bar
        else:
            bar.update(close=price, high=max(bar["high"], price), low=min(bar["low"], price))
        base = tape[tape["ts"] < minute]
        same_day = len(base) and (int(base["ts"].iloc[-1]) + IST_OFFSET) // 86_400 == (minute + IST_OFFSET) // 86_400
        bar["volume"] = float(base["volume"].iloc[-1]) if same_day else 0.0  # the day's running total, carried
        return pd.concat([base, pd.DataFrame([bar])], ignore_index=True)

    def view(self) -> dict:
        return {"kind": self.kind, "error": self.error or None}


class McxBroker(LocalFills):
    """MCX prices from the feed, local fills. No Groww order path."""

    ORDER_PREFIX = "MCX"

    def __init__(self, feed: McxFeed):
        super().__init__()
        self._feed = feed
        self.data_source = "SIMULATOR"

    async def refresh(self, symbol: str) -> tuple[float, pd.DataFrame, str]:
        try:
            ltp, frame, source = await self._feed.quote(symbol)
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:240]
            raise
        self.data_source = source
        self.last_error = self._feed.error if source == "SIMULATOR" else ""
        return ltp, frame, source


def ensure_mcx_config() -> None:
    """Create the MCX desk's settings row: the defaults, one lot, MCX's evening times, nothing armed."""
    with session_factory()() as db:
        if db.get(BotConfig, MCX_CONFIG_ID) is not None:
            return
        db.add(BotConfig(
            id=MCX_CONFIG_ID, symbol=DEFAULT_SYMBOL, trading_mode="PAPER", trade_symbols="", qty=1,
            entry_cutoff_time="23:00", square_off_time="23:15", bot_name="MCX", stock_settings="{}", exchange="MCX",
        ))
        db.commit()


class McxEngine(StrategyEngine):
    """The SMA bot on MCX commodity futures, practice money only, with its own book."""

    config_id = MCX_CONFIG_ID
    uses_wallet = False  # futures margins, not the equity wallet's 5×
    records_ticks = False
    asks_history = False

    def __init__(self, feed: McxFeed | None = None):
        self.feed = feed or McxFeed()
        super().__init__(broker=McxBroker(self.feed))
        self.feed.busy = lambda: any(pos is not None for pos in self.positions.values())

    def _market_open(self, now: dt.datetime | None = None) -> bool:
        return mcx_market.is_open(now)

    def _charges(self, buy_price: float, sell_price: float, qty: int) -> dict:
        return mcx_charges(buy_price, sell_price, qty)

    def _order_qty(self, cfg: BotConfig) -> int:
        """The saved quantity is lots: an entry orders lots × the contract's lot size."""
        symbol = (cfg.symbol or "").upper()
        lots = max(1, int(cfg.qty))
        return lots * (self.feed.multiplier(symbol) if symbol in SPECS else 1)

    def _alert(self, message: str, critical: bool = False, call: bool = False, kind: str = "trade") -> None:  # noqa: ARG002
        super()._alert(f"[MCX] {message}", critical=critical, call=False, kind=kind)

    def _restores(self, mode: str) -> bool:
        return mode == BOOK

    def load_config(self) -> BotConfig:
        ensure_mcx_config()
        row = super().load_config()
        # Detached: the book tag never reaches the stored row.
        row.trading_mode = BOOK
        row.trade_symbols = ",".join(name for name in trade_names(row) if name in SPECS)
        if (row.symbol or "").upper() not in SPECS:
            row.symbol = DEFAULT_SYMBOL
        self._cfg_cache = row
        return row

    def _refresh_tick_sizes(self) -> None:
        return None  # MCX ticks come from the contract table (tick_sizes.set_extra above)

    async def run(self) -> None:
        while not self._stop:
            try:
                await self.tick(self._now())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
            self.last_tick_at = time.monotonic()
            if not self._market_open(self._now()) and self.status != "RUNNING":
                pause = CLOSED_SECONDS
            elif self.status != "RUNNING" and not self.positions:
                pause = IDLE_SECONDS
            else:
                pause = TICK_SECONDS
            await self._sleep(pause)

    def contracts(self, symbols: list[str]) -> list[dict]:
        out = []
        for symbol in symbols:
            if symbol not in SPECS:
                continue
            spec = SPECS[symbol]
            c = self.feed.contract(symbol)
            price = self._ltps.get(symbol)
            out.append({
                "symbol": symbol, "name": spec.name, "group": spec.group, "unit": spec.unit, "lot_text": spec.lot_text,
                "multiplier": c.multiplier, "tick": c.tick, "trading_symbol": c.trading_symbol, "expiry": c.expiry,
                "days_left": c.days_left, "margin_pct": spec.margin_pct,
                "margin_lot": round(price * c.multiplier * spec.margin_pct / 100.0, 2) if price else None,
            })
        return out

    def snapshot(self) -> dict:
        snap = super().snapshot()
        cfg = self._cfg_cache
        names = trade_names(cfg) if cfg is not None else []
        watch = list(dict.fromkeys([*names, *[s for s, p in self.positions.items() if p is not None],
                                    (cfg.symbol if cfg is not None else DEFAULT_SYMBOL)]))
        snap["desk"] = "mcx"
        snap["mcx"] = {
            "feed": self.feed.view(),
            "market": mcx_market.status(),
            "supported": [{"symbol": s.symbol, "name": s.name, "group": s.group, "lot_text": s.lot_text,
                           "multiplier": s.multiplier} for s in SPECS.values()],
            "contracts": self.contracts(watch),
        }
        snap["max_trade_symbols"] = len(SUPPORTED)
        return snap
