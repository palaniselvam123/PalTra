"use client";

import clsx from "clsx";
import { memo, useEffect, useMemo, useState } from "react";
import { StrategyChart } from "@/components/Terminal/StrategyChart";
import { api, type InstrumentResult } from "@/lib/api";
import { withLastPrice } from "@/lib/chartWall";
import { inr, px, stateForSymbol, type ChartPayload, type SmaState, type TradeRow } from "@/lib/smaApi";

const TYPE_ONE = "__type__";

/** The box's stock: pick one of the desk's stocks, or type any NSE stock. */
export function StockPick({
  symbol,
  stocks,
  canType,
  slot,
  onPick,
}: {
  symbol: string | null;
  stocks: string[];
  /** False on the MCX desk: only its own commodities have candles. */
  canType: boolean;
  slot: number;
  onPick: (symbol: string | null) => void;
}) {
  const [typing, setTyping] = useState(false);
  const [text, setText] = useState("");
  const [found, setFound] = useState<InstrumentResult[]>([]);
  useEffect(() => {
    const q = text.trim();
    if (!typing || q.length < 2) {
      setFound([]);
      return;
    }
    let stop = false;
    const id = setTimeout(() => {
      api
        .searchInstruments(q, 10)
        .then((rows) => !stop && setFound(rows))
        .catch(() => undefined);
    }, 250);
    return () => {
      stop = true;
      clearTimeout(id);
    };
  }, [text, typing]);

  if (typing) {
    const done = (value: string) => {
      const name = value.trim().toUpperCase().replace(/[^A-Z0-9&_-]/g, "");
      setTyping(false);
      setText("");
      if (name) onPick(name);
    };
    return (
      <form
        className="flex min-w-0 items-center gap-1"
        onSubmit={(e) => {
          e.preventDefault();
          done(text);
        }}
      >
        <input
          autoFocus
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => e.key === "Escape" && setTyping(false)}
          list={`wall-found-${slot}`}
          aria-label={`Stock for chart ${slot + 1}`}
          placeholder="Type a stock, Enter"
          className="h-7 w-36 min-w-0 rounded border border-white/15 bg-black/30 px-2 text-xs font-normal text-slate-100"
        />
        <datalist id={`wall-found-${slot}`}>
          {found.map((f) => (
            <option key={f.symbol} value={f.symbol}>
              {f.name}
            </option>
          ))}
        </datalist>
      </form>
    );
  }
  const options = symbol && !stocks.includes(symbol) ? [symbol, ...stocks] : stocks;
  return (
    <select
      aria-label={`Stock for chart ${slot + 1}`}
      title="Change this box's stock"
      value={symbol ?? ""}
      onChange={(e) => (e.target.value === TYPE_ONE ? setTyping(true) : onPick(e.target.value || null))}
      className="h-7 min-w-0 max-w-[9.5rem] rounded border border-white/15 bg-black/30 px-1.5 text-xs font-semibold text-amber-300"
    >
      <option value="">{symbol ? "Automatic" : "Pick a stock"}</option>
      {options.map((s) => (
        <option key={s} value={s}>
          {s}
        </option>
      ))}
      {canType ? <option value={TYPE_ONE}>Type another stock…</option> : null}
    </select>
  );
}

export type WallPin = { seq: number; date: string | null; runId: number | null; symbol: string | null };

/** One box of the many-charts page: the terminal's own chart, with its stock picker, last price and open P&L. */
export const ChartWallCell = memo(function ChartWallCell({
  slot,
  symbol,
  stocks,
  canType,
  chart,
  state,
  trades,
  pin,
  botCandle,
  bar,
  live,
  outside,
  problem,
  onPick,
  onBar,
  onLiveBars,
}: {
  slot: number;
  symbol: string;
  stocks: string[];
  canType: boolean;
  chart: ChartPayload | null;
  state: SmaState | null;
  trades: TradeRow[];
  pin: WallPin | null;
  /** The candle the bot trades this stock on. */
  botCandle: number | null;
  bar: number;
  /** Following today's prices (not a backtest, not a past day): the last price moves the forming candle. */
  live: boolean;
  /** Not one of the desk's stocks: candles come from Groww's history, once a minute. */
  outside: boolean;
  /** Why this stock has no candles yet; null = nothing wrong. */
  problem: string | null;
  onPick: (slot: number, symbol: string | null) => void;
  onBar: (symbol: string, minutes: number) => void;
  onLiveBars: (symbol: string, count: number, interval: number | null) => void;
}) {
  const book = state?.books?.find((b) => b.symbol.toUpperCase() === symbol) ?? null;
  const ltp = pin ? null : book?.ltp ?? chart?.candles[chart.candles.length - 1]?.close ?? null;
  const shown = useMemo(
    () => (live ? withLastPrice(chart, book?.ltp, Date.now() / 1000) : chart),
    [chart, book?.ltp, live]
  );
  const own = useMemo(() => {
    const base = pin ? null : stateForSymbol(state, symbol);
    return { ...(base ?? { symbol }), symbol, candle_minutes: botCandle ?? base?.candle_minutes ?? 1 } as SmaState;
  }, [state, symbol, botCandle, pin]);
  const mine = useMemo(() => trades.filter((t) => t.symbol.toUpperCase() === symbol), [trades, symbol]);
  const askBars = useMemo(
    () => (count: number, interval?: number | null) => onLiveBars(symbol, count, interval ?? null),
    [onLiveBars, symbol]
  );
  const held = !pin && book && book.direction !== "FLAT" ? book : null;
  const pnl = held?.open_gross ?? null;
  return (
    <div className="relative h-full">
    <StrategyChart
      chart={pin ? null : shown}
      state={own}
      trades={mine}
      allTrades={mine}
      pin={pin}
      closing={false}
      onLiveBars={askBars}
      cell={{
        id: String(slot),
        bar,
        onBar: (minutes) => onBar(symbol, minutes),
        title: (
          <span className="flex min-w-0 items-center gap-1.5">
            <StockPick symbol={symbol} stocks={stocks} canType={canType} slot={slot} onPick={(s) => onPick(slot, s)} />
            {ltp ? <span className="font-mono text-xs text-slate-200">{px(ltp)}</span> : null}
            {held ? (
              <span
                title={`${held.direction === "LONG" ? "Bought" : "Sold"} ${held.qty} at ${px(held.entry_price)}. P&L before charges.`}
                className={clsx("whitespace-nowrap font-mono text-xs", (pnl ?? 0) >= 0 ? "text-emerald-300" : "text-rose-300")}
              >
                {held.direction === "LONG" ? "B" : "S"} {pnl == null ? "" : `${pnl > 0 ? "+" : ""}${inr(pnl)}`}
              </span>
            ) : null}
            {outside && !pin ? (
              <span className="hidden whitespace-nowrap text-[11px] font-normal text-slate-400 xl:inline" title="This stock is not on the bot's list, so its candles come from Groww once a minute.">
                every minute
              </span>
            ) : null}
          </span>
        ),
      }}
    />
    {problem && !chart && !pin ? (
      <p role="status" className="absolute inset-x-3 top-1/2 z-10 -translate-y-1/2 rounded border border-amber-500/40 bg-[#131722] px-3 py-2 text-center text-xs text-amber-200">
        {symbol}: {problem}
      </p>
    ) : null}
    </div>
  );
});
