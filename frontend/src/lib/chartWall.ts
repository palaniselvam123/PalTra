import type { ChartPayload } from "@/lib/smaApi";

/** The many-charts page (/terminal/charts): which stock sits in which box, and small helpers. Display only. */

/** How many charts fit on one screen (the page's "Charts" menu). */
export const WALL_COUNTS = [1, 2, 3, 4, 6, 8, 9, 12, 16] as const;

/** Columns for `count` charts on a screen `width` px wide. */
export function wallColumns(count: number, width: number): number {
  const wide = count <= 3 ? count : count === 4 ? 2 : count === 6 || count === 9 ? 3 : 4;
  if (width < 768) return 1;
  if (width < 1100) return Math.min(2, wide);
  return wide;
}

/**
 * Every box, page after page: the desk's stocks in order, each once. A stock picked by hand swaps places with the one
 * that sat in that box (a stock not on the list sends it to the end), so the other boxes stay as they are. `null` is
 * an empty box. Always whole pages of `count` boxes, at least one.
 */
export function wallSlots(stocks: string[], picks: Record<number, string>, count: number): (string | null)[] {
  const out: (string | null)[] = Array.from(new Set(stocks));
  for (const [key, symbol] of Object.entries(picks)) {
    const slot = Number(key);
    while (out.length <= slot) out.push(null);
    const from = out.indexOf(symbol);
    const before = out[slot];
    out[slot] = symbol;
    if (from >= 0 && from !== slot) out[from] = before;
    else if (from < 0 && before) out.push(before);
  }
  while (out.length > 0 && out[out.length - 1] == null) out.pop();
  const total = Math.max(1, Math.ceil(out.length / count)) * count;
  while (out.length < total) out.push(null);
  return out;
}

/** The forming candle with the latest price put in, between two chart downloads. The same payload when nothing changed. */
export function withLastPrice(chart: ChartPayload | null, ltp: number | null | undefined, nowSec: number): ChartPayload | null {
  const last = chart?.candles[chart.candles.length - 1];
  if (!chart || !last || !ltp || ltp <= 0 || last.close === ltp) return chart;
  if (nowSec >= last.time + Math.max(1, Number(chart.candle_minutes) || 1) * 60 || nowSec < last.time) return chart;
  const candles = chart.candles.slice(0, -1);
  candles.push({ ...last, close: ltp, high: Math.max(last.high, ltp), low: Math.min(last.low, ltp) });
  return { ...chart, candles };
}

/** The address of the many-charts page. */
export function wallHref(opts: { desk?: string; date?: string | null; runId?: number | null; symbols?: string[] } = {}): string {
  const q = new URLSearchParams();
  if (opts.desk) q.set("desk", opts.desk);
  if (opts.date) q.set("date", opts.date);
  if (opts.date && opts.runId != null) q.set("run", String(opts.runId));
  if (opts.symbols?.length) q.set("symbols", opts.symbols.join(","));
  const text = q.toString();
  return `/terminal/charts/${text ? `?${text}` : ""}`;
}
