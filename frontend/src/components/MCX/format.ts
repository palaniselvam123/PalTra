/** Number and time words for the MCX desk (Indian digit grouping, India time). */

export function inr(v: number | null | undefined, digits?: number): string {
  if (v == null || Number.isNaN(v)) return "—";
  const d = digits ?? (Math.abs(v) >= 1000 ? 0 : 2);
  return v.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
}

/** ₹ with a sign: +₹1,250 / −₹480. */
export function rupees(v: number | null | undefined, sign = false): string {
  if (v == null || Number.isNaN(v)) return "—";
  const s = sign ? (v > 0 ? "+" : v < 0 ? "−" : "") : v < 0 ? "−" : "";
  return `${s}₹${inr(Math.abs(v), Math.abs(v) >= 1000 ? 0 : 2)}`;
}

/** "₹1.2 L" / "₹4.5 Cr" for big amounts (lot values, margin). */
export function lakh(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  const a = Math.abs(v);
  if (a >= 1e7) return `₹${(v / 1e7).toFixed(2)} Cr`;
  if (a >= 1e5) return `₹${(v / 1e5).toFixed(2)} L`;
  return `₹${inr(v, 0)}`;
}

export function istTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
}

/** India wall-clock seconds (as the desk sends chart times) → "HH:MM". */
export function wallTime(t: number): string {
  const d = new Date(t * 1000);
  return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
}

export function wallDay(t: number): string {
  return new Date(t * 1000).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });
}

export const REASON_WORDS: Record<string, string> = {
  TARGET: "Target",
  STOP_LOSS: "Stop loss",
  BREAKEVEN_STOP: "Breakeven stop",
  TRAIL_STOP: "Trailing stop",
  OPPOSITE_SIGNAL: "Opposite signal",
  SQUARE_OFF: "Square-off",
  DAY_END: "Day end",
  DAY_LOSS_LIMIT: "Day loss limit",
  DAY_TARGET: "Day profit target",
  MANUAL_EXIT: "Closed by hand",
  KILL_SWITCH: "Close all",
  FEED_CHANGE: "Feed changed",
  RESTART: "Desk restarted",
  END_OF_TEST: "End of test",
};

export const STAGE_WORDS: Record<string, string> = { INITIAL: "first stop", BREAKEVEN: "at breakeven", TRAIL: "trailing" };

export const GUARD_WORDS: Record<string, string> = {
  news: "News guard",
  hours: "Outside entry hours",
  pause: "Paused after losses",
  day_limit: "Day limit reached",
  caps: "Trade caps",
  size: "Size / margin",
  atr: "ATR not ready",
  other: "Other",
};

export const CHECK_WORDS: Record<string, string> = {
  trend: "Trend EMA",
  adx: "ADX strength",
  vwap: "VWAP side",
  st: "Supertrend",
  htf: "Higher timeframe",
};
