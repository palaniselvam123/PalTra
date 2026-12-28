import type { UsScanList } from "@/lib/smaApi";

/** The US stock lists the Scalp page's US scans can tick (backend us_tape.universe). */
export const US_LISTS: readonly [UsScanList, string][] = [
  ["sp100", "S&P 100 (large US stocks)"],
  ["funds", "Index funds (SPY, QQQ, DIA, IWM)"],
  ["desk", "US desk's stocks"],
];
/** Minutes between two scans the page starts by itself while it is open (0 = off). */
export const US_EVERY = [0, 5, 10, 15, 30] as const;
/** Typed tickers ("aapl, msft") as clean upper-case ones, repeats dropped. */
export const parseTickers = (text: string) =>
  Array.from(new Set(text.toUpperCase().split(/[\s,;]+/).map((x) => x.trim()).filter((x) => /^[A-Z][A-Z0-9.\-]{0,9}$/.test(x))));
