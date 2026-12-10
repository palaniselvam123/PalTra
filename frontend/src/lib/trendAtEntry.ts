import { parseClock } from "./format";

/** Choppy or trending when a trade opened (backend handoff_log.trend_label / trend_text; display only). */
export type TradeRegime = {
  phase: "BULL" | "BEAR" | "CHOP" | null;
  score: "TRENDING" | "MIXED" | "CHOPPY" | null;
  crosses: number | null;
  phase_since: string | null;
  phase_move_pct: number | null;
  minutes: number | null;
  /** The Trend quality card's SMA gap read at entry (stock_regime; missing on trades saved before it was kept). */
  sma_side?: "BULLISH" | "BEARISH" | null;
  /** Signed (SMA fast − slow) / slow % now. */
  gap_pct?: number | null;
  /** The widest |gap| % today since the SMAs went that way (the Trend quality card's today-only run). */
  gap_peak_pct?: number | null;
  /** Today's candles in the run, and its start (09:15 when `run_carried`: the side was already on at the open). */
  run_candles?: number | null;
  run_since_ts?: number | null;
  run_carried?: boolean | null;
  /** The gap is under half its widest (the card's "⚠ fading"). */
  fading?: boolean | null;
};

export type TrendGroup = "UP_WITH" | "DOWN_WITH" | "UP_AGAINST" | "DOWN_AGAINST" | "CHOPPY" | "UNKNOWN";

export const TREND_GROUP_WORDS: Record<TrendGroup, string> = {
  UP_WITH: "Up trend, traded with it",
  DOWN_WITH: "Down trend, traded with it",
  UP_AGAINST: "Up trend, traded against it",
  DOWN_AGAINST: "Down trend, traded against it",
  CHOPPY: "Choppy",
  UNKNOWN: "Not read",
};

/** The filter's choices: with / against a trend, choppy, not read. */
export type TrendFilter = "ALL" | "WITH" | "AGAINST" | "CHOPPY" | "UNKNOWN";

export function trendGroup(regime: TradeRegime | null | undefined, direction: string | null | undefined): TrendGroup {
  if (!regime || !regime.phase) return "UNKNOWN";
  if (regime.phase === "CHOP") return "CHOPPY";
  const long = (direction || "").toUpperCase() === "LONG" || (direction || "").toUpperCase() === "BUY";
  const up = regime.phase === "BULL";
  return `${up ? "UP" : "DOWN"}_${up === long ? "WITH" : "AGAINST"}` as TrendGroup;
}

export function matchesTrend(filter: TrendFilter, group: TrendGroup): boolean {
  if (filter === "ALL") return true;
  if (filter === "WITH") return group.endsWith("_WITH");
  if (filter === "AGAINST") return group.endsWith("_AGAINST");
  return group === filter;
}

/** A short chip label, e.g. "Up ↑ with", "Down ↓ against", "Choppy". */
export function trendShort(regime: TradeRegime | null | undefined, direction: string | null | undefined): string | null {
  const g = trendGroup(regime, direction);
  if (g === "UNKNOWN") return null;
  if (g === "CHOPPY") return "Choppy";
  return `${g.startsWith("UP") ? "Up ↑" : "Down ↓"} ${g.endsWith("WITH") ? "with" : "against"}`;
}

/** The full sentence for a tooltip or CSV / PDF cell. */
export function trendText(regime: TradeRegime | null | undefined, direction: string | null | undefined): string {
  if (!regime || !regime.phase) return "";
  const g = trendGroup(regime, direction);
  const phase = regime.phase === "BULL" ? "Up" : regime.phase === "BEAR" ? "Down" : "Choppy";
  const since = regime.phase_since ? ` since ${regime.phase_since}` : "";
  const move =
    regime.phase_move_pct != null && g !== "CHOPPY" ? ` (${regime.phase_move_pct > 0 ? "+" : ""}${regime.phase_move_pct.toFixed(2)}%)` : "";
  const side = g.endsWith("_WITH") ? ", with it" : g.endsWith("_AGAINST") ? ", against it" : "";
  const crosses = regime.crosses ?? 0;
  const score = (regime.score || "").toLowerCase();
  const candle = regime.minutes ? ` on ${regime.minutes}-min candles` : "";
  return `${phase}${since}${move}${side} · ${score}, ${crosses} cross${crosses === 1 ? "" : "es"} today${candle}`;
}

/** Chip colour: sky = with a trend, violet = against, amber = choppy (the terminal's palette). */
export function trendColor(group: TrendGroup): "sky" | "violet" | "amber" | "slate" {
  if (group.endsWith("_WITH")) return "sky";
  if (group.endsWith("_AGAINST")) return "violet";
  return group === "CHOPPY" ? "amber" : "slate";
}

/**
 * Trending or fading at entry: the Trend quality card's SMA gap rule (backend handoff_log.gap_label). Fading = the gap
 * between SMA fast and slow had shrunk under half its widest today since the SMAs went that way; WITH / AGAINST = whether
 * SMA fast was on the trade's side. UNKNOWN for trades saved before this was kept.
 */
export type GapGroup = "TRENDING_WITH" | "FADING_WITH" | "TRENDING_AGAINST" | "FADING_AGAINST" | "UNKNOWN";

export const GAP_GROUP_WORDS: Record<GapGroup, string> = {
  TRENDING_WITH: "Trending, with the trade",
  FADING_WITH: "Fading, with the trade",
  TRENDING_AGAINST: "Trending, against the trade",
  FADING_AGAINST: "Fading, against the trade",
  UNKNOWN: "Not read",
};

export type GapFilter = "ALL" | "TRENDING" | "FADING" | "AGAINST" | "UNKNOWN";

export function gapGroup(regime: TradeRegime | null | undefined, direction: string | null | undefined): GapGroup {
  if (!regime || (regime.sma_side !== "BULLISH" && regime.sma_side !== "BEARISH") || regime.fading == null) return "UNKNOWN";
  const long = (direction || "").toUpperCase() === "LONG" || (direction || "").toUpperCase() === "BUY";
  const withIt = (regime.sma_side === "BULLISH") === long;
  return `${regime.fading ? "FADING" : "TRENDING"}_${withIt ? "WITH" : "AGAINST"}` as GapGroup;
}

export function matchesGap(filter: GapFilter, group: GapGroup): boolean {
  if (filter === "ALL") return true;
  if (filter === "TRENDING") return group === "TRENDING_WITH";
  if (filter === "FADING") return group === "FADING_WITH";
  if (filter === "AGAINST") return group.endsWith("_AGAINST");
  return group === "UNKNOWN";
}

/** Chip label, e.g. "Trending ▼", "Fading ▲ · against". */
export function gapShort(regime: TradeRegime | null | undefined, direction: string | null | undefined): string | null {
  const g = gapGroup(regime, direction);
  if (g === "UNKNOWN" || !regime) return null;
  const arrow = regime.sma_side === "BULLISH" ? "▲" : "▼";
  return `${g.startsWith("FADING") ? "Fading" : "Trending"} ${arrow}${g.endsWith("_AGAINST") ? " · against" : ""}`;
}

/** The numbers under the chip: "gap 0.25% · widest 0.60%". */
export function gapNumbers(regime: TradeRegime | null | undefined): string | null {
  if (!regime || regime.gap_pct == null) return null;
  const now = Math.abs(regime.gap_pct).toFixed(2);
  return regime.gap_peak_pct != null ? `gap ${now}% · widest ${regime.gap_peak_pct.toFixed(2)}%` : `gap ${now}%`;
}

function sinceText(ts: number | null | undefined, entry: string | null | undefined): string {
  if (!ts) return "";
  const fmt = (opts: Intl.DateTimeFormatOptions) => new Date(ts * 1000).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", ...opts });
  const day = fmt({ year: "numeric", month: "2-digit", day: "2-digit" });
  const entryDay = entry ? parseClock(entry) : null;
  const sameDay = entryDay
    ? entryDay.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }) === day
    : false;
  const clock = fmt({ hour: "2-digit", minute: "2-digit", hour12: false });
  return sameDay ? ` since ${clock}` : ` since ${fmt({ day: "numeric", month: "short" })} ${clock}`;
}

/** The full sentence for a tooltip or CSV cell. */
export function gapText(regime: TradeRegime | null | undefined, direction: string | null | undefined, entryTime?: string | null): string {
  const g = gapGroup(regime, direction);
  if (g === "UNKNOWN" || !regime) return "";
  const side = regime.sma_side === "BULLISH" ? "SMA fast above slow (up)" : "SMA fast below slow (down)";
  const gap = Math.abs(regime.gap_pct ?? 0).toFixed(2);
  const peak = regime.gap_peak_pct != null ? regime.gap_peak_pct.toFixed(2) : null;
  const half = regime.gap_peak_pct != null ? (regime.gap_peak_pct / 2).toFixed(2) : null;
  const verdict = regime.fading
    ? `fading: the gap ${gap}% was under half its widest ${peak}% (${half}%)`
    : `trending: the gap ${gap}% was at least half its widest ${peak}%${half ? ` (${half}%)` : ""}`;
  const since = regime.run_carried ? " since the open (already that way at 09:15)" : sinceText(regime.run_since_ts, entryTime);
  const run =
    regime.run_candles && regime.minutes ? `, ${regime.run_candles} candle${regime.run_candles === 1 ? "" : "s"} today${since}` : "";
  const candle = regime.minutes ? ` on ${regime.minutes}-min candles` : "";
  return `${side}${run}${candle} · ${verdict} · ${g.endsWith("_WITH") ? "with the trade" : "against the trade"}`;
}

/** Chip colour: blue = still trending, amber = fading, violet = the SMAs pointed against the trade. */
export function gapColor(group: GapGroup): "blue" | "amber" | "violet" | "slate" {
  if (group.endsWith("_AGAINST")) return "violet";
  if (group === "TRENDING_WITH") return "blue";
  return group === "FADING_WITH" ? "amber" : "slate";
}
