/**
 * "Use this trade's strategy": hand the settings a trade entered with (TradeLog.strategy) to the Settings page,
 * which puts them in a bot's form like "Saved strategies & history → Load". Nothing is saved until Save is pressed
 * there, with every check and LIVE question Save already has. Kept in the browser until the page reads it.
 */
import type { Desk, SmaConfig } from "@/lib/smaApi";

export type TradeStrategyHandover = { desk: Desk; note: string; settings: Partial<SmaConfig>; at: number };

const KEY = "settings.tradeStrategy";
// A hand-over not picked up within this long (the Settings tab was never opened) is dropped.
const KEEP_MS = 10 * 60 * 1000;

/** The trade's saved values in the shape the form holds (the row keeps a few lists as text). */
export function formValues(saved: Record<string, unknown>): Partial<SmaConfig> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(saved)) {
    if (value === undefined) continue;
    if (key === "review_check_minutes" && typeof value === "string") {
      const list = value.split(",").map((x) => Number(x.trim())).filter((x) => Number.isInteger(x) && x > 0);
      if (list.length) out[key] = list;
      continue;
    }
    out[key] = value;
  }
  return out as Partial<SmaConfig>;
}

export function deskForBot(bot: number): Desk {
  return bot >= 2 && bot <= 5 ? (`bot${bot}` as Desk) : "live";
}

export function handToSettings(h: Omit<TradeStrategyHandover, "at">): void {
  try {
    localStorage.setItem(KEY, JSON.stringify({ ...h, at: Date.now() }));
  } catch {
    /* private mode: Settings opens without it */
  }
  const url = h.desk === "live" ? "/settings/#sma-strategy" : `/settings/?desk=${h.desk}#sma-strategy`;
  window.open(url, "_blank");
}

/** The hand-over for this desk, taken once (another desk's is left for its own tab). */
export function takeTradeStrategy(desk: Desk): TradeStrategyHandover | null {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return null;
    const got = JSON.parse(raw) as TradeStrategyHandover;
    if (!got || typeof got.settings !== "object" || Date.now() - Number(got.at || 0) > KEEP_MS) {
      localStorage.removeItem(KEY);
      return null;
    }
    if (got.desk !== desk) return null;
    localStorage.removeItem(KEY);
    return got;
  } catch {
    return null;
  }
}
