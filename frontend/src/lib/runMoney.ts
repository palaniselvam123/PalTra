"use client";

/**
 * Profit days and loss days added up apart, and P&L as % of the capital used (owner's request; display only).
 *
 * "Capital" is the money the trades blocked: a trade's value (qty × entry price) × the practice wallet's margin %
 * (20 % = 5× intraday leverage). A trade is measured against its own margin; a day or a run against the most it had
 * blocked at one moment (trades open together add up, one that closed frees its money first).
 */

import { useEffect, useState } from "react";
import { smaApi, type TradeRow } from "@/lib/smaApi";

export const DEFAULT_MARGIN_PCT = 20;

/** The full amount a trade would have cost bought outright: qty x entry price. */
export function tradeValue(trade: Pick<TradeRow, "qty" | "entry_price">): number | null {
  const entry = trade.entry_price;
  if (entry == null || !Number.isFinite(entry) || !trade.qty) return null;
  return Math.abs(Number(trade.qty) * entry);
}

/**
 * The most margin blocked at the same moment across the trades: each trade blocks `marginPct` % of its value from
 * its entry to its exit, and the trades that overlap in time add up (an open trade counts to the end).
 */
export function peakMargin(trades: TradeRow[], marginPct: number): { peak: number; count: number; at: string | null } {
  const events: { at: number; delta: number; open: boolean; stamp: string }[] = [];
  for (const r of trades) {
    const value = tradeValue(r);
    const start = r.entry_time ? Date.parse(r.entry_time) : NaN;
    if (value == null || !Number.isFinite(start)) continue;
    const end = r.exit_time ? Date.parse(r.exit_time) : Number.POSITIVE_INFINITY;
    const margin = (value * marginPct) / 100;
    events.push({ at: start, delta: margin, open: true, stamp: r.entry_time ?? "" });
    events.push({ at: end, delta: -margin, open: false, stamp: r.exit_time || "" });
  }
  // Exits before entries at the same instant, so a reverse does not double count.
  events.sort((a, b) => a.at - b.at || Number(a.open) - Number(b.open));
  let now = 0;
  let count = 0;
  let peak = 0;
  let peakCount = 0;
  let at: string | null = null;
  for (const e of events) {
    now += e.delta;
    count += e.open ? 1 : -1;
    if (now > peak + 1e-9) {
      peak = now;
      peakCount = count;
      at = e.stamp;
    }
  }
  return { peak, count: peakCount, at };
}

/** The days that ended in profit and the days that ended in a loss, each added up on its own. */
export function daySplit(pnls: number[]): { profit: number; loss: number; profitDays: number; lossDays: number } {
  const out = { profit: 0, loss: 0, profitDays: 0, lossDays: 0 };
  for (const v of pnls) {
    if (v > 0) {
      out.profit += v;
      out.profitDays += 1;
    } else if (v < 0) {
      out.loss += v;
      out.lossDays += 1;
    }
  }
  return out;
}

/** `pnl` as % of `capital`; null when either is unknown. */
export function pctOf(pnl: number | null | undefined, capital: number | null | undefined): number | null {
  if (pnl == null || capital == null || !(capital > 0) || !Number.isFinite(pnl)) return null;
  return (pnl / capital) * 100;
}

/** A trade's P&L as % of the margin it blocked. */
export function tradePct(trade: Pick<TradeRow, "qty" | "entry_price">, pnl: number | null | undefined, marginPct: number): number | null {
  const value = tradeValue(trade);
  return pctOf(pnl, value == null ? null : (value * marginPct) / 100);
}

/** "+2.41%", "-0.80%", "—" when unknown. */
export function pctText(v: number | null, digits = 2, none = "—"): string {
  if (v == null) return none;
  const shown = Number(v.toFixed(digits));
  return `${shown > 0 ? "+" : ""}${shown.toFixed(digits)}%`;
}

/** The practice wallet's margin % (20 until it is read). */
export function useMarginPct(): number {
  const [pct, setPct] = useState(DEFAULT_MARGIN_PCT);
  useEffect(() => {
    let live = true;
    smaApi
      .wallet()
      .then((w) => live && setPct(w?.margin_pct || DEFAULT_MARGIN_PCT))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  return pct;
}
