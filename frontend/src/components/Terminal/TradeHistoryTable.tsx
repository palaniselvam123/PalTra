"use client";

import { usePinned } from "@/lib/usePinned";
import { PinToggle } from "@/components/ui/PinToggle";
import { Fragment, memo, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { ArrowDown, ArrowUp, ArrowUpDown, FileDown, LineChart, Loader2, Sigma } from "lucide-react";
import clsx from "clsx";
import dynamic from "next/dynamic";
import { istStamp, parseClock } from "@/lib/format";
import { inr, pnlAtPrice, px, smaApi, type SmaState, type TradeBook, type TradeRow } from "@/lib/smaApi";
import { Badge, Skeleton, pnlTone } from "./ui";
import { chartHref } from "./StockTabs";
import { LiveResults } from "./LiveResults";
import { BacktestRuns, RunDetail, filtersShort, stopShort, strategyLabel, type Settings } from "./BacktestRuns";
import { strategiesUsed, summarizeBook } from "@/lib/bookSummary";
import { pctOf, pctText, peakMargin, tradePct, tradeValue, useMarginPct } from "@/lib/runMoney";
import { entryPlayedAs, entryReasonLong, entryReasonShort } from "@/lib/entryReason";
import { NewTag } from "@/components/ui/NewTag";
import {
  gapColor,
  gapGroup,
  gapNumbers,
  gapShort,
  gapText,
  matchesGap,
  matchesTrend,
  trendColor,
  trendGroup,
  trendShort,
  trendText,
  type GapFilter,
  type TrendFilter,
} from "@/lib/trendAtEntry";
import { TextFilter, matchesText } from "@/components/ui/tableTools";
import { ColumnHint, inOrder, useColumnOrder } from "@/components/ui/columnOrder";
import { TradeSpark, useCurvesFor } from "./TradeSpark";

const REASON: Record<string, string> = {
  MA_CROSS: "MA CROSS",
  MA_APPROACH: "SOLD BEFORE CROSS",
  ATR_SL_HIT: "ATR SL HIT",
  GAP_SL_HIT: "MOVING SL HIT",
  TSL_HIT: "TRAILING SL HIT",
  ST_SL_HIT: "SUPERTREND SL HIT",
  NET_SL_HIT: "PROFIT SAFETY NET",
  VWAP_SL_HIT: "VWAP SL HIT",
  SMART_SL_HIT: "SMART SL HIT",
  TARGET_HIT: "TARGET HIT",
  BB_TARGET: "BB BAND TARGET",
  BB_MIDDLE: "BB MIDDLE EXIT",
  COUNTER_CANDLES: "COUNTER CANDLES",
  SMALL_CANDLE_EXIT: "SMALL CANDLES TURNED",
  CANDLE_END: "CANDLE END",
  COLOUR_TURN: "COLOUR TURNED",
  EMA_CROSS: "EMA CROSS",
  MACD_CROSS: "MACD CROSS",
  MACD_SHRINK: "MACD HIST",
  PATTERN_EXIT: "PATTERN",
  INDICATOR_EXIT: "INDICATOR",
  FAST_MEDIUM_CROSS: "FAST/MED",
  TIME_STOP: "TIME STOP",
  NEWS_HOLD_OVER: "NEWS HOLD TIME OVER",
  OWN_EXIT: "OWN EXIT",
  SETUP_FAILED: "SETUP FAILED",
  PEAK_GUARD: "PEAK GUARD",
  CVD_DIVERGENCE: "CVD DIVERGENCE",
  SUPERTREND: "SUPERTREND",
  SMA9_BEND: "SMA 9 BENT",
  SMA9_TURN: "SMA 9 TURNED",
  SMA9_VTURN: "SMA 9 V-TURN",
  SMA9_DECEL: "SMA 9 DECEL",
  FAST_MOVE_HANDOFF: "TO BOT 5",
  SMA9_TURN_AGAINST: "SMA 9 TURNED AGAINST",
  PIVOT_TARGET: "PIVOT TARGET",
  DAY_LEVEL_TARGET: "DAY HIGH / LOW TARGET",
  FIB_TARGET: "FIBONACCI TARGET",
  TARGET_NET: "SAFETY NET",
  OPEN_PROFIT_LOCK: "OPEN LOCK",
  GROUP_DAY_LOSS: "GROUP DAY LOSS",
  TRADE_LOSS_LIMIT: "LOSS LIMIT / TRADE",
  STOCK_DAY_NET: "STOCK DAY NET",
  STOCK_DAY_LOSS: "STOCK DAY LOSS",
  PRESSURE_FADE: "BUYERS / SELLERS FADED",
  TREND_FADE: "TREND FADED",
  FLOW_EXIT: "EXECUTED VOLUME",
  ORDER_FLOW_EXIT: "ORDER-FLOW CHECK",
  SLOW_SMA_BREACH: "SLOW SMA BREACH",
  PROFITABLE_TREND_EXHAUSTION: "TREND EXHAUSTED (PROFIT)",
  RECOVERY_TARGET_HIT: "RECOVERY TARGET",
  EMERGENCY_RECOVERY_ABORT: "EMERGENCY RECOVERY EXIT",
  SQUARE_OFF_CUTOFF: "RECOVERY CUT-OFF",
  BREAKOUT_STOP: "BREAKOUT STOP",
  GAP_FADE: "GAP FADE",
  REPLAY_STOPPED: "REPLAY STOPPED",
  EOD_SQUARE_OFF: "EOD SQUARE-OFF",
  KILL_SWITCH: "KILL SWITCH",
  NOT_ON_GROWW: "NOT ON GROWW",
  STOP_LOST: "STOP LOST",
  PLAN_SL_HIT: "PLAN SL HIT",
  PLAN_STOP: "PLAN STOP",
  SOLD_ON_GROWW: "SOLD ON GROWW",
  SL_REJECTED: "STOP REFUSED",
  MANUAL_CLOSE: "MANUAL CLOSE",
  MANUAL_REVERSE: "REVERSED",
  USER_REVIEW_EXIT: "EXIT ON 1-MIN REVIEW",
  AUTO_REVIEW_EXIT: "AUTO EXIT ON REVIEW",
  AUTO_REVIEW_REVERSE: "REVERSED ON REVIEW",
};

type Book = "PAPER" | "LIVE" | "REPLAY" | "RESEARCH" | "MCX";

const BOOKS: { id: Book; title: string; note: string }[] = [
  {
    id: "PAPER",
    title: "Simulation",
    note: "Paper fills only. After the close this tape walks forward from the last NSE price. Buy and sell both wait for the next SMA cross.",
  },
  {
    id: "LIVE",
    title: "NSE live",
    note: "Fills that were sent to Groww on the NSE tape.",
  },
  {
    id: "RESEARCH",
    title: "Research",
    note: "The research desk: a paper-only second bot on today's live prices, with its own settings. Never sent to Groww.",
  },
  {
    id: "MCX",
    title: "MCX",
    note: "The MCX commodities desk: practice trades on MCX futures (gold, silver, crude oil…). Qty is lots × the lot size. Never sent to Groww.",
  },
  {
    id: "REPLAY",
    title: "Replay",
    note: "Practice trades on a replayed past day (Groww candles). No order was ever sent; dates are the replayed day.",
  },
];

/** The trade's id inside its book: N-12 (NSE live), P-12 (simulation), R7-12 (replay run 7). */
function tradeId(trade: TradeRow): string {
  return trade.trade_ref || `#${trade.id}`;
}

function bookOf(trade: TradeRow): Book {
  const mode = (trade.mode || "PAPER").toUpperCase();
  return mode === "LIVE" ? "LIVE" : mode === "REPLAY" ? "REPLAY" : mode === "RESEARCH" ? "RESEARCH" : mode === "MCX" ? "MCX" : "PAPER";
}

type PnlSide = "all" | "profit" | "loss" | "open";
type SideFilter = "ALL" | "LONG" | "SHORT";

/** What a row is sorted on. `null` keeps the API order (newest first). */
type SortKey =
  | "id"
  | "stock"
  | "side"
  | "entry_time"
  | "entry"
  | "entry_reason"
  | "trend"
  | "bot"
  | "exit_time"
  | "exit"
  | "high"
  | "low"
  | "points"
  | "reason"
  | "strategy"
  | "charges"
  | "net"
  | "pct";
type Sort = { key: SortKey; dir: "asc" | "desc" } | null;

const SORT_CHOICES: { key: SortKey; label: string }[] = [
  { key: "entry_time", label: "Entry time" },
  { key: "exit_time", label: "Exit time" },
  { key: "net", label: "P&L" },
  { key: "pct", label: "% of capital" },
  { key: "points", label: "Points" },
  { key: "charges", label: "Charges" },
  { key: "stock", label: "Stock" },
  { key: "side", label: "Side" },
  { key: "reason", label: "Exit reason" },
  { key: "entry_reason", label: "Entry reason" },
  { key: "trend", label: "Trend at entry" },
  { key: "bot", label: "Bot" },
  { key: "strategy", label: "Strategy" },
  { key: "entry", label: "Entry price" },
  { key: "exit", label: "Exit price" },
  { key: "high", label: "Max high" },
  { key: "low", label: "Max low" },
  { key: "id", label: "Trade #" },
];

/** Sorts that keep a day's trades together, so day subtotals still make sense. */
const BY_TIME: (SortKey | undefined)[] = [undefined, "id", "entry_time", "exit_time"];

const NOT_RECORDED = "__none__";

/** Which bot a trade belongs to: its book's bot (`bot`, NULL = 1) and, in a backtest, the bot it was played as after a
 * hand-off ("…@B2" entry reason) or a fast move (FAST_MOVE entry = Bot 5's settings). */
function botOf(trade: TradeRow): { book: number; as: number | null } {
  const book = Number(trade.bot ?? 1) || 1;
  const reason = trade.entry_reason || "";
  const played = entryPlayedAs(reason) ?? (reason.startsWith("FAST_MOVE") ? 5 : null);
  return { book, as: played != null && played !== book ? played : null };
}

function botLabel(trade: TradeRow): string {
  const { book, as } = botOf(trade);
  return as ? `Bot ${book} → ${as}` : `Bot ${book}`;
}

type RunSettings = Map<number, Settings>;

/** Settings the trade ran with: its own record, else its replay run's snapshot. */
function settingsOf(trade: TradeRow, runs: RunSettings): Settings | null {
  if (trade.strategy && Object.keys(trade.strategy).length) return trade.strategy;
  if (trade.run_id != null) return runs.get(trade.run_id) ?? null;
  return null;
}

// Thousands of rows share a few settings objects; build each label once.
const LABELS = new WeakMap<Settings, string>();

function strategyOf(trade: TradeRow, runs: RunSettings): string | null {
  const settings = settingsOf(trade, runs);
  if (!settings) return null;
  let label = LABELS.get(settings);
  if (label === undefined) {
    label = strategyLabel(settings);
    LABELS.set(settings, label);
  }
  return label;
}

function epoch(value: string | null | undefined): number | null {
  if (!value) return null;
  const date = parseClock(value);
  return date ? date.getTime() : null;
}

function sortValue(trade: TradeRow, key: SortKey, state: SmaState | null, runs: RunSettings): number | string | null {
  switch (key) {
    case "id":
      return trade.id;
    case "stock":
      return trade.symbol.toUpperCase();
    case "side":
      return trade.direction;
    case "entry_time":
      return epoch(trade.entry_time);
    case "entry":
      return trade.entry_price;
    case "entry_reason":
      return entryReasonShort(trade.entry_reason) ?? "";
    case "trend":
      return `${trendShort(trade.entry_regime, trade.direction) ?? ""} ${gapShort(trade.entry_regime, trade.direction) ?? ""}`.trim();
    case "bot": {
      const { book, as } = botOf(trade);
      return (as ?? book) * 10 + (as ? book : 0);
    }
    case "exit_time":
      return epoch(trade.exit_time);
    case "exit":
      return marketPrice(trade, state);
    case "high":
      return pnlAtPrice(trade, trade.max_high);
    case "low":
      return pnlAtPrice(trade, trade.max_low);
    case "points":
      return rowFigures(trade, state).points;
    case "reason":
      return trade.exit_price == null ? "Open" : REASON_SHORT[trade.exit_reason || ""] ?? (trade.exit_reason || "");
    case "strategy":
      return strategyOf(trade, runs);
    case "charges":
      return trade.brokerage_and_taxes;
    case "net":
      return rowFigures(trade, state).net;
    case "pct":
      return tradePct(trade, rowFigures(trade, state).net, 100); // the margin % is the same for every row
  }
}

/** Sorted copy; rows without a value always go last. */
function sortRows(rows: TradeRow[], sort: Sort, state: SmaState | null, runs: RunSettings): TradeRow[] {
  if (!sort) return rows;
  const sign = sort.dir === "asc" ? 1 : -1;
  return rows
    .map((trade, i) => ({ trade, i, v: sortValue(trade, sort.key, state, runs) }))
    .sort((a, b) => {
      if (a.v == null || b.v == null) return a.v == null ? (b.v == null ? a.i - b.i : 1) : -1;
      const diff = typeof a.v === "number" && typeof b.v === "number" ? a.v - b.v : String(a.v).localeCompare(String(b.v));
      return diff === 0 ? a.i - b.i : sign * diff;
    })
    .map((row) => row.trade);
}

/** How often the whole book is read again; live changes come from the page's poll meanwhile. */
const BOOK_REFRESH_MS = 60_000;

/**
 * The selected book in full (up to 20,000 trades), with the page's newest-200
 * poll laid over it so open trades and fresh fills show without a reload.
 */
function useTradeBook(book: Book, polled: TradeRow[], active: boolean, run: number | null = null) {
  // Keyed by book and, for the Replay book's Run # filter, the run: that run's trades come from the server,
  // however old the run (the whole book loads only its newest 20,000).
  const key = run != null ? `${book}:${run}` : book;
  const [books, setBooks] = useState<Record<string, TradeBook>>({});
  const [counts, setCounts] = useState<Partial<Record<Book, number>>>({});
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!active) return;
    let live = true;
    const load = () => {
      setLoading(true);
      Promise.allSettled([smaApi.tradeBook(book, run), smaApi.tradeCounts()])
        .then(([full, perBook]) => {
          if (!live) return;
          if (full.status === "fulfilled") setBooks((prev) => ({ ...prev, [key]: full.value }));
          if (perBook.status === "fulfilled") setCounts(perBook.value);
        })
        .finally(() => {
          if (live) setLoading(false);
        });
    };
    load();
    const timer = setInterval(load, BOOK_REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [book, active, run, key]);

  const loaded = books[key];
  const rows = useMemo(() => {
    const fresh = polled.filter((trade) => bookOf(trade) === book && (run == null || trade.run_id === run));
    if (!loaded) return fresh;
    const byId = new Map(loaded.rows.map((trade) => [trade.id, trade]));
    let added = 0;
    for (const trade of fresh) {
      if (!byId.has(trade.id)) added += 1;
      byId.set(trade.id, trade);
    }
    const merged = Array.from(byId.values());
    if (added) merged.sort((a, b) => b.id - a.id);
    return merged;
  }, [loaded, polled, book, run]);
  const total = loaded ? Math.max(rows.length, loaded.total + (rows.length - loaded.rows.length)) : rows.length;
  const countOf = (id: Book) =>
    Math.max(id === book && run == null ? total : counts[id] ?? 0, polled.filter((trade) => bookOf(trade) === id).length);
  return { rows, total, countOf, loading: loading && !loaded };
}

/** The backtest runs for the Replay blotter's Run # box (newest first): number and a short label. */
function useRunChoices(active: boolean): { id: number; label: string }[] {
  const [choices, setChoices] = useState<{ id: number; label: string }[]>([]);
  useEffect(() => {
    if (!active) return;
    let live = true;
    smaApi
      .replayRuns(500)
      .then((rows) => {
        if (!live) return;
        setChoices(
          rows
            .map((run) => ({
              id: run.id,
              label: `${run.start_date}${run.end_date && run.end_date !== run.start_date ? ` → ${run.end_date}` : ""}${
                run.note ? ` · ${run.note.slice(0, 40)}` : ""
              }`,
            }))
            .sort((a, b) => b.id - a.id)
        );
      })
      .catch(() => {
        /* the box still takes a typed number */
      });
    return () => {
      live = false;
    };
  }, [active]);
  return choices;
}

/** Replay-run settings for the run ids in this list, fetched once per new run. */
function useRunSettings(trades: TradeRow[]): RunSettings {
  const [runs, setRuns] = useState<RunSettings>(() => new Map());
  const wanted = Array.from(
    new Set(trades.filter((t) => t.run_id != null && !t.strategy).map((t) => t.run_id as number))
  )
    .sort((a, b) => a - b)
    .join(",");
  useEffect(() => {
    if (!wanted) return;
    const missing = wanted.split(",").some((id) => !runs.has(Number(id)));
    if (!missing) return;
    let live = true;
    smaApi
      .replayRuns()
      .then((rows) => {
        if (live) setRuns(new Map(rows.map((run) => [run.id, run.settings])));
      })
      .catch(() => {
        /* the column shows "—" until the next try */
      });
    return () => {
      live = false;
    };
    // `runs` is read only to skip a fetch we do not need.
  }, [wanted]);
  return runs;
}

function tradeDay(trade: TradeRow): string {
  if (trade.date && /^\d{4}-\d{2}-\d{2}/.test(trade.date)) return trade.date.slice(0, 10);
  if (!trade.entry_time) return "";
  const date = parseClock(trade.entry_time);
  if (!date) return "";
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
}

function shownPnl(trade: TradeRow, state: SmaState | null): number | null {
  if (trade.exit_price == null) {
    const live = markPnl(trade, marketPrice(trade, state));
    return live ? live.pnl : null;
  }
  return trade.gross_pnl;
}

export function TradeHistoryTable({
  trades,
  state,
  closingSymbol,
  onClose,
  loading = false,
}: {
  loading?: boolean;
  trades: TradeRow[];
  state: SmaState | null;
  closingSymbol: string | null;
  onClose: (trade: TradeRow) => void;
}) {
  const [book, setBook] = useState<Book>("PAPER");
  // On tablets and up the top bar pins under the page's sticky header, or at the top of its own
  // scroll box when the blotter sits in a resized panel or a floating window (there the header
  // offset would leave it floating over the rows). On a phone its buttons stack too tall to pin.
  const barRef = useRef<HTMLDivElement>(null);
  const [boxed, setBoxed] = useState(false);
  const [barPinned, setBarPinned] = usePinned("blotter-bar");
  useEffect(() => {
    let el = barRef.current?.parentElement?.parentElement ?? null;
    let inBox = false;
    while (el && el !== document.body) {
      const overflow = getComputedStyle(el).overflowY;
      if (overflow === "auto" || overflow === "scroll") {
        inBox = true;
        break;
      }
      el = el.parentElement;
    }
    if (inBox !== boxed) setBoxed(inBox);
  });
  // The bar's height, so the Backtests tab can pin its Compare bar right under it (BacktestRuns).
  const [barH, setBarH] = useState(0);
  useEffect(() => {
    const el = barRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setBarH(Math.round(el.getBoundingClientRect().height)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  // The Backtests tab shows replay runs instead of a trade book.
  // Its "Live results" neighbour shows the bots' own days with the same tools.
  const [panel, setPanel] = useState<"backtests" | "live" | null>(null);
  const [picked, setPicked] = useState(false);
  // Stock search (comma = several) and the stocks picked from the dropdown (several at once).
  const [query, setQuery] = useState("");
  const [stocks, setStocks] = useState<Set<string>>(new Set());
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [pnlSide, setPnlSide] = useState<PnlSide>("all");
  const [minPnl, setMinPnl] = useState("");
  const [maxPnl, setMaxPnl] = useState("");
  const [side, setSide] = useState<SideFilter>("ALL");
  const [trendPick, setTrendPick] = useState<TrendFilter>("ALL");
  const [gapPick, setGapPick] = useState<GapFilter>("ALL");
  // "ALL" or a bot number: the trade's own book bot or the bot it was played as (a hand-off / fast move in a backtest).
  const [botPick, setBotPick] = useState("ALL");
  const [reason, setReason] = useState("ALL");
  const [strategy, setStrategy] = useState("ALL");
  // Replay book only: one backtest run's trades (its number from the Backtests tab).
  const [runPick, setRunPick] = useState("");
  const runId = book === "REPLAY" && /^\d+$/.test(runPick.trim()) ? Number(runPick.trim()) : null;
  const runChoices = useRunChoices(book === "REPLAY" && !panel);
  const [sort, setSort] = useState<Sort>(null);
  const full = useTradeBook(book, trades, !panel, runId);
  const runs = useRunSettings(full.rows);
  const [closedFolded, setClosedFolded] = useState(false);
  useEffect(() => {
    try {
      setClosedFolded(localStorage.getItem("sma.blotter.closed") === "1");
    } catch {
      /* private mode */
    }
  }, []);
  const toggleClosed = () => {
    setClosedFolded((current) => {
      const next = !current;
      try {
        localStorage.setItem("sma.blotter.closed", next ? "1" : "0");
      } catch {
        /* private mode */
      }
      return next;
    });
  };
  useEffect(() => {
    if (picked || !state?.mode) return;
    setBook(state.mode === "LIVE" ? "LIVE" : state.mode === "REPLAY" ? "REPLAY" : state.mode === "RESEARCH" ? "RESEARCH" : state.mode === "MCX" ? "MCX" : "PAPER");
  }, [picked, state?.mode]);
  const inBook = full.rows;
  // The lists below cover the whole book (up to 20,000 trades), so they are
  // rebuilt only when the book changes, not on every price tick.
  const { closedInBook, openInBook, symbols, reasons, strategies, botsInBook } = useMemo(() => {
    const closed: TradeRow[] = [];
    const open: TradeRow[] = [];
    const names = new Set<string>();
    const botSet = new Set<number>();
    const why = new Set<string>();
    const labels = new Set<string>();
    for (const trade of inBook) {
      (trade.exit_price == null ? open : closed).push(trade);
      names.add(trade.symbol.toUpperCase());
      if (trade.exit_price != null) why.add(trade.exit_reason || "");
      labels.add(strategyOf(trade, runs) ?? NOT_RECORDED);
      const who = botOf(trade);
      botSet.add(who.book);
      if (who.as) botSet.add(who.as);
    }
    return {
      botsInBook: Array.from(botSet).sort((a, b) => a - b),
      closedInBook: closed,
      openInBook: open,
      symbols: Array.from(names).sort(),
      reasons: Array.from(why).sort((a, b) => (REASON_SHORT[a] ?? a).localeCompare(REASON_SHORT[b] ?? b)),
      strategies: Array.from(labels).sort((a, b) =>
        a === NOT_RECORDED ? 1 : b === NOT_RECORDED ? -1 : a.localeCompare(b)
      ),
    };
  }, [inBook, runs]);
  const stockFilter = Array.from(stocks).filter((name) => symbols.includes(name)).sort().join(",");
  const pickedList = stockFilter ? stockFilter.split(",") : [];
  const reasonFilter = reasons.includes(reason) ? reason : "ALL";
  const strategyFilter = strategies.includes(strategy) ? strategy : "ALL";
  const botFilter = botsInBook.includes(Number(botPick)) ? botPick : "ALL";
  const min = minPnl.trim() === "" ? null : Number(minPnl);
  const max = maxPnl.trim() === "" ? null : Number(maxPnl);
  const keep = (trade: TradeRow, pnl: number | null): boolean => {
    if (runId != null && trade.run_id !== runId) return false;
    if (pickedList.length && !pickedList.includes(trade.symbol.toUpperCase())) return false;
    if (!matchesText(query, trade.symbol)) return false;
    if (side !== "ALL" && trade.direction !== side) return false;
    if (!matchesTrend(trendPick, trendGroup(trade.entry_regime, trade.direction))) return false;
    if (!matchesGap(gapPick, gapGroup(trade.entry_regime, trade.direction))) return false;
    if (botFilter !== "ALL") {
      const who = botOf(trade);
      if (who.book !== Number(botFilter) && who.as !== Number(botFilter)) return false;
    }
    if (reasonFilter !== "ALL" && (trade.exit_price == null || (trade.exit_reason || "") !== reasonFilter)) return false;
    if (strategyFilter !== "ALL" && (strategyOf(trade, runs) ?? NOT_RECORDED) !== strategyFilter) return false;
    const day = tradeDay(trade);
    if (from && (!day || day < from)) return false;
    if (to && (!day || day > to)) return false;
    const open = trade.exit_price == null;
    if (pnlSide === "open" && !open) return false;
    if (pnlSide === "profit" && !(pnl != null && pnl > 0)) return false;
    if (pnlSide === "loss" && !(pnl != null && pnl < 0)) return false;
    if (min != null && Number.isFinite(min) && (pnl == null || pnl < min)) return false;
    if (max != null && Number.isFinite(max) && (pnl == null || pnl > max)) return false;
    return true;
  };
  // Closed trades do not move with the price: filter and sort them once per change.
  const completedRows = useMemo(
    () => sortRows(closedInBook.filter((trade) => keep(trade, trade.gross_pnl)), sort, null, runs),
    // `keep` reads exactly these values.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [closedInBook, runs, sort, runId, stockFilter, query, side, trendPick, gapPick, botFilter, reasonFilter, strategyFilter, from, to, pnlSide, min, max]
  );
  // Open trades are few and are marked at the live price on every tick.
  const openRows = sortRows(
    openInBook.filter((trade) => keep(trade, shownPnl(trade, state))),
    sort,
    state,
    runs
  );
  const rows = openRows.length ? [...openRows, ...completedRows] : completedRows;
  // Click a header: high to low first for numbers, A to Z for words; a third click resets.
  const sortBy = (key: SortKey) => {
    const first: "asc" | "desc" = ["stock", "side", "reason", "strategy"].includes(key) ? "asc" : "desc";
    setSort((current) =>
      current?.key !== key ? { key, dir: first } : current.dir === first ? { key, dir: first === "asc" ? "desc" : "asc" } : null
    );
  };
  const closedTotals = useMemo(() => {
    let gross = 0;
    let net = 0;
    for (const trade of completedRows) {
      gross += trade.gross_pnl ?? 0;
      net += trade.net_pnl ?? 0;
    }
    return { gross, net };
  }, [completedRows]);
  const filteredPnl = openRows.reduce((sum, trade) => {
    const pnl = shownPnl(trade, state);
    return pnl == null ? sum : sum + pnl;
  }, closedTotals.gross);
  const filteredNet = openRows.reduce((sum, trade) => (trade.net_pnl == null ? sum : sum + trade.net_pnl), closedTotals.net);
  // Closed trades split into winners and losers by gross P&L, e.g. +₹15 and −₹20 → −₹5.
  const summary = useMemo(() => completedRows.reduce(
    (acc, trade) => {
      const gross = trade.gross_pnl ?? 0;
      if (gross > 0) {
        acc.wins += 1;
        acc.profit += gross;
      } else if (gross < 0) {
        acc.losses += 1;
        acc.loss += gross;
      } else {
        acc.flat += 1;
      }
      acc.charges += trade.brokerage_and_taxes ?? 0;
      acc.net += trade.net_pnl ?? gross;
      return acc;
    },
    { wins: 0, losses: 0, flat: 0, profit: 0, loss: 0, charges: 0, net: 0 }
  ), [completedRows]);
  const filtersOn =
    runId != null ||
    stockFilter !== "" ||
    query.trim() !== "" ||
    side !== "ALL" ||
    trendPick !== "ALL" ||
    gapPick !== "ALL" ||
    reasonFilter !== "ALL" ||
    strategyFilter !== "ALL" ||
    from !== "" ||
    to !== "" ||
    pnlSide !== "all" ||
    minPnl !== "" ||
    maxPnl !== "";
  const selected = BOOKS.find((item) => item.id === book) ?? BOOKS[0];
  const resetKey = [book, runId, stockFilter, query, side, trendPick, gapPick, reasonFilter, strategyFilter, from, to, pnlSide, minPnl, maxPnl, sort?.key, sort?.dir].join("|");
  const simulation = book === "PAPER";

  const clearFilters = () => {
    setStocks(new Set());
    setQuery("");
    setSide("ALL");
    setTrendPick("ALL");
    setGapPick("ALL");
    setReason("ALL");
    setStrategy("ALL");
    setRunPick("");
    setFrom("");
    setTo("");
    setPnlSide("all");
    setMinPnl("");
    setMaxPnl("");
  };

  // Backtest-style summary of the closed trades the filters show, and its PDF.
  const [summaryOpen, setSummaryOpen] = useState(false);
  const [printing, setPrinting] = useState(false);
  const [pdfError, setPdfError] = useState<string | null>(null);
  const bookSummary = useMemo(() => (summaryOpen ? summarizeBook(completedRows) : null), [summaryOpen, completedRows]);
  const usedStrategies = useMemo(
    () => (summaryOpen ? strategiesUsed(completedRows, (s) => strategyLabel(s as Settings)) : []),
    [summaryOpen, completedRows]
  );
  const filterWords = (): string => {
    const words: string[] = [];
    if (runId != null) words.push(`run #${runId}`);
    if (pickedList.length) words.push(pickedList.join(", "));
    if (query.trim()) words.push(`search "${query.trim()}"`);
    if (side !== "ALL") words.push(side === "LONG" ? "long only" : "short only");
    if (trendPick !== "ALL") words.push(`trend at entry: ${TREND_PICK_WORDS[trendPick]}`);
    if (gapPick !== "ALL") words.push(`trending / fading at entry: ${GAP_PICK_WORDS[gapPick]}`);
    if (reasonFilter !== "ALL") words.push(`exit: ${REASON_SHORT[reasonFilter] ?? reasonFilter}`);
    if (strategyFilter !== "ALL") words.push(`strategy: ${strategyFilter}`);
    if (from || to) words.push(`dates ${from || "start"} to ${to || "today"}`);
    if (pnlSide === "profit") words.push("profit only");
    if (pnlSide === "loss") words.push("loss only");
    if (minPnl !== "") words.push(`P&L >= ${minPnl}`);
    if (maxPnl !== "") words.push(`P&L <= ${maxPnl}`);
    return words.length ? words.join(", ") : "all closed trades";
  };
  const summaryTitle = `${selected.title} summary`;
  const downloadSummaryPdf = async () => {
    setPrinting(true);
    setPdfError(null);
    try {
      const run = summarizeBook(completedRows);
      const range = run.start_date ? (run.end_date !== run.start_date ? `${run.start_date} to ${run.end_date}` : run.start_date) : "no trades";
      const [{ downloadBacktestPdf }, wallet] = await Promise.all([import("@/lib/backtestPdf"), smaApi.wallet().catch(() => null)]);
      await downloadBacktestPdf({
        run,
        trades: completedRows,
        marginPct: wallet?.margin_pct ?? 20,
        strategy: `Filters: ${filterWords()}`,
        settings: strategiesUsed(completedRows, (st) => strategyLabel(st as Settings)),
        settingsHead: ["Strategy used", "Trades"],
        reasons: REASON_SHORT,
        title: summaryTitle,
        subtitle: `${range} · ${run.symbols.length} stock${run.symbols.length === 1 ? "" : "s"}: ${run.symbols.join(", ") || "-"} · ${run.days_total} trading day${run.days_total === 1 ? "" : "s"}`,
        note:
          book === "LIVE"
            ? "Real orders sent to Groww (NSE live book). Net is after estimated Groww charges; check your Groww contract notes for the exact figures."
            : book === "REPLAY"
              ? "Practice replays on Groww 1-minute candles. No order was sent."
              : "Practice fills (Simulation book). No order was sent.",
        fileName: `${book === "LIVE" ? "nse-live" : book === "REPLAY" ? "replay" : "simulation"}-summary-${run.start_date || "empty"}${
          run.end_date && run.end_date !== run.start_date ? `_to_${run.end_date}` : ""
        }.pdf`,
      });
    } catch (err) {
      setPdfError(err instanceof Error ? `PDF failed: ${err.message}` : "PDF failed");
    } finally {
      setPrinting(false);
    }
  };

  const marginPct = useMarginPct();
  const downloadFiltered = () => {
    const fields = [
      "id",
      "date",
      "symbol",
      "direction",
      "qty",
      "entry_time",
      "entry_price",
      "entry_reason",
      "stop_log",
      "exit_time",
      "exit_price",
      "exit_reason",
      "max_high",
      "max_low",
      "gross_pnl",
      "brokerage_and_taxes",
      "net_pnl",
      "mode",
    ] as const;
    const lines = [[...fields, "pnl_at_max_high", "pnl_at_max_low", "strategy", "trend_at_entry", "trending_or_fading_at_entry", "capital_margin", "pnl_pct_of_capital"].join(",")];
    const amount = (trade: TradeRow, price: number | null | undefined) => {
      const value = pnlAtPrice(trade, price);
      return value == null ? "" : value.toFixed(2);
    };
    for (const trade of [...openRows, ...completedRows]) {
      lines.push(
        [
          ...fields.map((key) => csvCell(trade[key])),
          amount(trade, trade.max_high),
          amount(trade, trade.max_low),
          csvCell(strategyOf(trade, runs)),
          csvCell(trendText(trade.entry_regime, trade.direction)),
          csvCell(gapText(trade.entry_regime, trade.direction, trade.entry_time)),
          tradeValue(trade) == null ? "" : (((tradeValue(trade) ?? 0) * marginPct) / 100).toFixed(2),
          tradePct(trade, rowFigures(trade, state).net, marginPct)?.toFixed(3) ?? "",
        ].join(",")
      );
    }
    const blob = new Blob([lines.join("\n")], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${book.toLowerCase()}-blotter.csv`;
    link.click();
    URL.revokeObjectURL(url);
  };

  return (
    <section
      className={clsx(
        "min-w-0 max-w-full rounded-xl border bg-[#1E222D]",
        simulation ? "border-[#F59E0B]/40" : book === "REPLAY" ? "border-violet-400/40" : "border-[#EF5350]/40"
      )}
      style={
        {
          "--blotter-pin-top": `calc(${boxed ? "0px" : "var(--sma-header-bottom, 0px)"} + ${barPinned ? barH : 0}px)`,
        } as CSSProperties
      }
    >
      {/* Pinned under the terminal's sticky header while the blotter scrolls by. */}
      <div
        ref={barRef}
        className={clsx(
          "z-20 flex flex-wrap items-center justify-between gap-3 rounded-t-xl border-b border-white/10 bg-[#1E222D] px-4 py-3",
          barPinned && "md:sticky"
        )}
        style={{ top: boxed ? 0 : "var(--sma-header-bottom, 0px)" }}
      >
        <div>
          <div className="flex items-center gap-2 text-xs uppercase tracking-[0.16em] text-slate-400">
            Trade blotter
            <PinToggle pinned={barPinned} onChange={setBarPinned} what="the blotter bar" className="hidden md:flex" />
          </div>
          <h2
            className={clsx(
              "text-sm font-medium",
              simulation ? "text-[#F59E0B]" : book === "REPLAY" ? "text-violet-300" : "text-[#EF5350]"
            )}
          >
            {panel === "backtests" ? "Backtests" : panel === "live" ? "Live results" : selected.title}
          </h2>
        </div>
        <div className="grid w-full grid-cols-2 gap-2 sm:flex sm:w-auto sm:items-center">
          {BOOKS.map((item) => {
            const count = full.countOf(item.id);
            const on = !panel && item.id === book;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setPicked(true);
                  setBook(item.id);
                  setPanel(null);
                }}
                className={clsx(
                  "min-h-11 whitespace-nowrap rounded-md px-3 text-xs font-semibold sm:min-h-9",
                  on && item.id === "PAPER" && "bg-[#F59E0B] text-[#1a1203]",
                  on && item.id === "LIVE" && "bg-[#EF5350] text-white",
                  on && item.id === "REPLAY" && "bg-violet-500 text-white",
                  !on && "border border-white/10 text-slate-300 hover:bg-white/5"
                )}
              >
                {item.title} · {count.toLocaleString("en-IN")}
              </button>
            );
          })}
          <button
            type="button"
            aria-pressed={panel === "live"}
            onClick={() => setPanel((v) => (v === "live" ? null : "live"))}
            title="The bots' real days with the backtest tools: analysis, compare, best stop loss and target, PDF"
            className={clsx(
              "min-h-11 whitespace-nowrap rounded-md px-3 text-xs font-semibold sm:min-h-9",
              panel === "live" ? "bg-sky-500 text-white" : "border border-white/10 text-slate-300 hover:bg-white/5"
            )}
          >
            Live results <NewTag id="live-results" link={false} />
          </button>
          <button
            type="button"
            aria-pressed={panel === "backtests"}
            onClick={() => setPanel((v) => (v === "backtests" ? null : "backtests"))}
            className={clsx(
              "min-h-11 whitespace-nowrap rounded-md px-3 text-xs font-semibold sm:min-h-9",
              panel === "backtests" ? "bg-sky-500 text-white" : "border border-white/10 text-slate-300 hover:bg-white/5"
            )}
          >
            Backtests
          </button>
          {panel ? null : (
          <>
          <button
            type="button"
            onClick={toggleClosed}
            className="min-h-11 whitespace-nowrap rounded-md border border-white/15 px-3 text-xs font-semibold text-slate-200 hover:bg-white/5 sm:min-h-9"
          >
            {closedFolded ? `Show closed · ${completedRows.length}` : "Hide closed"}
          </button>
          <button
            type="button"
            onClick={downloadFiltered}
            className="min-h-11 whitespace-nowrap rounded-md border border-white/15 px-3 text-xs text-slate-200 hover:bg-white/5 sm:min-h-9"
          >
            Download CSV
          </button>
          <button
            type="button"
            aria-pressed={summaryOpen}
            onClick={() => setSummaryOpen((v) => !v)}
            title="Day-wise P&L, by stock and totals of the closed trades shown, like a backtest"
            className={clsx(
              "inline-flex min-h-11 items-center justify-center gap-1 whitespace-nowrap rounded-md px-3 text-xs font-semibold sm:min-h-9",
              summaryOpen ? "bg-sky-500 text-white" : "border border-sky-500/40 text-sky-300 hover:bg-sky-500/10"
            )}
          >
            <Sigma size={13} aria-hidden /> Summary
          </button>
          <button
            type="button"
            onClick={() => void downloadSummaryPdf()}
            disabled={printing}
            title="PDF of the summary and every closed trade shown"
            className="inline-flex min-h-11 items-center justify-center gap-1 whitespace-nowrap rounded-md border border-sky-500/40 px-3 text-xs font-semibold text-sky-300 hover:bg-sky-500/10 disabled:opacity-60 sm:min-h-9"
          >
            {printing ? <Loader2 size={13} aria-hidden className="animate-spin" /> : <FileDown size={13} aria-hidden />} PDF
          </button>
          </>
          )}
        </div>
      </div>
      {panel === "backtests" ? (
        <BacktestRuns />
      ) : panel === "live" ? (
        <LiveResults startBook={picked && (book === "PAPER" || book === "RESEARCH") ? book : "LIVE"} />
      ) : (
      <>
      {pickedList.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 px-4 pb-2 text-xs">
          <span className="text-slate-400">Showing</span>
          {pickedList.map((name) => (
            <button
              key={name}
              type="button"
              onClick={() => setStocks((prev) => { const next = new Set(prev); next.delete(name); return next; })}
              title={`Remove ${name} from the filter`}
              className="rounded-full bg-amber-500/15 px-2 py-0.5 font-semibold text-amber-200 ring-1 ring-inset ring-amber-400/40 hover:bg-amber-500/25"
            >
              {name} ×
            </button>
          ))}
          <button type="button" onClick={() => setStocks(new Set())} className="text-slate-400 underline-offset-2 hover:text-slate-200 hover:underline">
            all stocks
          </button>
        </div>
      )}
      <div className="flex flex-wrap items-end gap-2 px-4 pb-3">
        <TextFilter value={query} onChange={setQuery} label="Find a stock" placeholder="Symbol · A, B for several" className="w-44 text-slate-400" />
        <label className="flex min-w-[8.5rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          Stocks
          <select
            value=""
            aria-label="Add a stock to the filter"
            onChange={(e) => {
              const name = e.target.value;
              if (name) setStocks((prev) => new Set(prev).add(name));
            }}
            className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9"
          >
            <option value="">{pickedList.length ? `${pickedList.length} picked · add…` : "All stocks · pick…"}</option>
            {symbols
              .filter((name) => !stocks.has(name))
              .map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
          </select>
        </label>
        <label className="flex min-w-[6.5rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          Side
          <select value={side} onChange={(e) => setSide(e.target.value as SideFilter)} className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9">
            <option value="ALL">Both</option>
            <option value="LONG">Long (buy)</option>
            <option value="SHORT">Short (sell)</option>
          </select>
        </label>
        <label
          className="flex min-w-[7rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400"
          title="The bot whose book the trade is in, or (in a backtest) the bot it was played as after a hand-off or fast move"
        >
          <span className="flex items-center gap-1">
            Bot <NewTag id="blotter-bot" link={false} />
          </span>
          <select value={botFilter} onChange={(e) => setBotPick(e.target.value)} className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9">
            <option value="ALL">All bots</option>
            {botsInBook.map((n) => (
              <option key={n} value={String(n)}>
                Bot {n}
              </option>
            ))}
          </select>
        </label>
        <label
          className="flex min-w-[8.5rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400"
          title="Choppy or trending when the trade opened (on the bot's own candle). Saved for trades opened after this was added."
        >
          Trend at entry
          <select value={trendPick} onChange={(e) => setTrendPick(e.target.value as TrendFilter)} className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9">
            {(Object.keys(TREND_PICK_WORDS) as TrendFilter[]).map((k) => (
              <option key={k} value={k}>
                {TREND_PICK_WORDS[k]}
              </option>
            ))}
          </select>
        </label>
        <label
          className="flex min-w-[8.5rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400"
          title="The Trend quality card's SMA gap rule when the trade opened (on the bot's own candle): fading = the gap between SMA fast and slow had shrunk under half its widest today since the SMAs went that way. Saved for trades opened after this was added."
        >
          <span>
            Trending / fading <NewTag id="blotter-trend-fading" link={false} />
          </span>
          <select value={gapPick} onChange={(e) => setGapPick(e.target.value as GapFilter)} className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9">
            {(Object.keys(GAP_PICK_WORDS) as GapFilter[]).map((k) => (
              <option key={k} value={k}>
                {GAP_PICK_WORDS[k]}
              </option>
            ))}
          </select>
        </label>
        <label className="flex min-w-[8.5rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          Exit reason
          <select value={reasonFilter} onChange={(e) => setReason(e.target.value)} className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9">
            <option value="ALL">Any reason</option>
            {reasons.map((code) => (
              <option key={code} value={code}>
                {REASON_SHORT[code] ?? (code || "Closed")}
              </option>
            ))}
          </select>
        </label>
        {book === "REPLAY" ? (
          <label className="flex w-[8.5rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
            <span className="flex items-center gap-1.5">
              Run # <NewTag id="blotter-run-filter" link={false} />
            </span>
            <input
              type="text"
              inputMode="numeric"
              list="blotter-run-choices"
              value={runPick}
              onChange={(e) => setRunPick(e.target.value.replace(/[^\d]/g, ""))}
              placeholder="Any run"
              title="Show only this backtest run's trades (its number on the Backtests tab), however old the run"
              className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9"
            />
            <datalist id="blotter-run-choices">
              {runChoices.map((run) => (
                <option key={run.id} value={String(run.id)}>
                  {run.label}
                </option>
              ))}
            </datalist>
          </label>
        ) : null}
        <label className="flex min-w-[9rem] max-w-[16rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          Strategy
          <select value={strategyFilter} onChange={(e) => setStrategy(e.target.value)} className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9">
            <option value="ALL">Any strategy</option>
            {strategies.map((label) => (
              <option key={label} value={label}>
                {label === NOT_RECORDED ? "Not recorded" : label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          From
          <input
            type="date"
            value={from}
            onChange={(e) => setFrom(e.target.value)}
            className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9"
          />
        </label>
        <label className="flex flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          To
          <input
            type="date"
            value={to}
            onChange={(e) => setTo(e.target.value)}
            className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9"
          />
        </label>
        <label className="flex min-w-[7.5rem] flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          P&L
          <select
            value={pnlSide}
            onChange={(e) => setPnlSide(e.target.value as PnlSide)}
            className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9"
          >
            <option value="all">Any</option>
            <option value="profit">Profit</option>
            <option value="loss">Loss</option>
            <option value="open">Open only</option>
          </select>
        </label>
        <label className="flex w-24 flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          Min ₹
          <input
            inputMode="decimal"
            value={minPnl}
            onChange={(e) => setMinPnl(e.target.value)}
            placeholder="−500"
            className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9"
          />
        </label>
        <label className="flex w-24 flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          Max ₹
          <input
            inputMode="decimal"
            value={maxPnl}
            onChange={(e) => setMaxPnl(e.target.value)}
            placeholder="500"
            className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9"
          />
        </label>
        <div className="flex flex-col gap-1 text-xs uppercase tracking-wider text-slate-400">
          <label htmlFor="blotter-sort">Sort</label>
          <div className="flex gap-1">
            <select
              id="blotter-sort"
              value={sort?.key ?? ""}
              onChange={(e) => setSort(e.target.value ? { key: e.target.value as SortKey, dir: sort?.dir ?? "desc" } : null)}
              className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-sm normal-case tracking-normal text-slate-100 sm:min-h-9"
            >
              <option value="">Newest first</option>
              {SORT_CHOICES.map((choice) => (
                <option key={choice.key} value={choice.key}>
                  {choice.label}
                </option>
              ))}
            </select>
            {sort ? (
              <button
                type="button"
                aria-label={sort.dir === "asc" ? "Ascending, switch to descending" : "Descending, switch to ascending"}
                onClick={() => setSort({ key: sort.key, dir: sort.dir === "asc" ? "desc" : "asc" })}
                className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-md border border-white/15 text-slate-200 hover:bg-white/5 sm:min-h-9 sm:min-w-9"
              >
                {sort.dir === "asc" ? <ArrowUp size={14} aria-hidden /> : <ArrowDown size={14} aria-hidden />}
              </button>
            ) : null}
          </div>
        </div>
        {filtersOn && (
          <button
            type="button"
            onClick={clearFilters}
            className="min-h-11 rounded-md border border-white/15 px-3 text-xs text-slate-200 hover:bg-white/5 sm:min-h-9"
          >
            Clear
          </button>
        )}
        <p className="pb-1 text-xs text-slate-400">
          {rows.length.toLocaleString("en-IN")} of {full.total.toLocaleString("en-IN")}
          {full.total > inBook.length ? ` (newest ${inBook.length.toLocaleString("en-IN")} loaded)` : ""}
          {rows.length > 0 && (
            <>
              {" "}
              · P&L {inr(filteredPnl)} · net {inr(filteredNet)}
            </>
          )}
        </p>
      </div>
      <p className="px-4 pb-3 text-xs text-slate-400">{selected.note}</p>
      {pdfError ? (
        <p role="alert" className="px-4 pb-2 text-xs text-rose-300">
          {pdfError}
        </p>
      ) : null}
      {summaryOpen && bookSummary ? (
        <div className="mx-2 mb-3 rounded-lg border border-sky-500/30 bg-sky-500/[0.03] sm:mx-4">
          <RunDetail
            run={bookSummary}
            heading={`${summaryTitle} · day-wise P&L`}
            subheading={`${filterWords()}${full.total > inBook.length ? ` · newest ${inBook.length.toLocaleString("en-IN")} trades loaded` : ""}`}
            settingsTitle="Strategies used"
            settingsRows={usedStrategies}
          />
        </div>
      ) : null}
      <BookSummary
        closed={completedRows.length}
        open={openRows.length}
        {...summary}
        filtered={filtersOn}
      />
      {loading || full.loading ? (
        <div aria-busy="true" aria-label="Loading trades" className="space-y-2 border-t border-white/10 p-4">
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-9 w-full" />
          ))}
        </div>
      ) : (
      <>
      <OrderTable
        title="Open"
        rows={openRows}
        state={state}
        closingSymbol={closingSymbol}
        onClose={onClose}
        sort={sort}
        onSort={sortBy}
        runs={runs}
        resetKey={resetKey}
        empty={
          inBook.length === 0
            ? simulation
              ? "No simulated trades yet. Start the bot and wait for the next SMA cross."
              : book === "REPLAY"
                ? "No replay trades yet. Use “Replay a past day” above."
                : "No NSE live trades on this page."
            : "No open orders."
        }
      />
      {inBook.length > 0 && !closedFolded && (
        <OrderTable
          title="Completed"
          subtotals
          rows={completedRows}
          closingSymbol={null}
          onClose={onClose}
          sort={sort}
          onSort={sortBy}
          runs={runs}
          resetKey={resetKey}
          state={null}
          empty={rows.length === 0 ? "No trades match these filters." : "No completed orders."}
        />
      )}
      </>
      )}
      </>
      )}
    </section>
  );
}

type Col = { key: SortKey | "action" | "curve"; label: string; num?: boolean };
type ColKey = Col["key"];
const COLUMN_KEYS: ColKey[] = ["id", "stock", "side", "entry_time", "entry", "entry_reason", "trend", "bot", "exit_time", "exit", "high", "low", "points", "reason", "strategy", "charges", "net", "pct", "curve", "action"];
const COLUMNS: Col[] = [
  { key: "id", label: "Trade ID" },
  { key: "stock", label: "Stock" },
  { key: "side", label: "Side" },
  { key: "entry_time", label: "Entry time" },
  { key: "entry", label: "Entry", num: true },
  { key: "entry_reason", label: "Entry reason" },
  { key: "trend", label: "Trend at entry" },
  { key: "bot", label: "Bot" },
  { key: "exit_time", label: "Exit time" },
  { key: "exit", label: "Exit", num: true },
  { key: "high", label: "Max high", num: true },
  { key: "low", label: "Max low", num: true },
  { key: "points", label: "Points", num: true },
  { key: "reason", label: "Exit reason" },
  { key: "strategy", label: "Strategy" },
  { key: "charges", label: "Charges", num: true },
  { key: "net", label: "P&L", num: true },
  { key: "pct", label: "% of capital", num: true },
  { key: "curve", label: "P&L path" },
  { key: "action", label: "" },
];

const REASON_COLOR: Record<string, "sky" | "amber" | "violet" | "red" | "blue" | "slate"> = {
  MA_CROSS: "sky",
  MA_APPROACH: "sky",
  ATR_SL_HIT: "amber",
  GAP_SL_HIT: "amber",
  TSL_HIT: "amber",
  ST_SL_HIT: "amber",
  NET_SL_HIT: "sky",
  TARGET_HIT: "sky",
  BB_TARGET: "sky",
  BB_MIDDLE: "sky",
  COUNTER_CANDLES: "sky",
  SMALL_CANDLE_EXIT: "sky",
  CANDLE_END: "sky",
  COLOUR_TURN: "sky",
  EMA_CROSS: "sky",
  MACD_CROSS: "sky",
  MACD_SHRINK: "sky",
  PATTERN_EXIT: "sky",
  INDICATOR_EXIT: "sky",
  FAST_MEDIUM_CROSS: "sky",
  TIME_STOP: "sky",
  NEWS_HOLD_OVER: "sky",
  OWN_EXIT: "sky",
  SETUP_FAILED: "red",
  PEAK_GUARD: "blue",
  CVD_DIVERGENCE: "sky",
  SUPERTREND: "sky",
  VWAP_SL_HIT: "red",
  SMART_SL_HIT: "red",
  SMA9_BEND: "sky",
  SMA9_TURN: "sky",
  SMA9_VTURN: "sky",
  SMA9_DECEL: "sky",
  FAST_MOVE_HANDOFF: "violet",
  SMA9_TURN_AGAINST: "sky",
  PIVOT_TARGET: "sky",
  DAY_LEVEL_TARGET: "sky",
  FIB_TARGET: "sky",
  TARGET_NET: "sky",
  OPEN_PROFIT_LOCK: "sky",
  GROUP_DAY_LOSS: "red",
  TRADE_LOSS_LIMIT: "red",
  STOCK_DAY_NET: "sky",
  STOCK_DAY_LOSS: "red",
  PRESSURE_FADE: "sky",
  TREND_FADE: "sky",
  FLOW_EXIT: "sky",
  ORDER_FLOW_EXIT: "sky",
  SLOW_SMA_BREACH: "sky",
  PROFITABLE_TREND_EXHAUSTION: "sky",
  RECOVERY_TARGET_HIT: "sky",
  EMERGENCY_RECOVERY_ABORT: "red",
  SQUARE_OFF_CUTOFF: "violet",
  BREAKOUT_STOP: "red",
  GAP_FADE: "sky",
  EOD_SQUARE_OFF: "violet",
  KILL_SWITCH: "red",
  SL_REJECTED: "red",
  MANUAL_CLOSE: "blue",
  MANUAL_REVERSE: "blue",
  USER_REVIEW_EXIT: "violet",
  AUTO_REVIEW_EXIT: "violet",
  AUTO_REVIEW_REVERSE: "violet",
  NOT_ON_GROWW: "slate",
  STOP_LOST: "red",
  PLAN_SL_HIT: "amber",
  PLAN_STOP: "amber",
  SOLD_ON_GROWW: "amber",
};

export const REASON_SHORT: Record<string, string> = {
  MA_CROSS: "MA cross",
  MA_APPROACH: "Before cross",
  ATR_SL_HIT: "ATR SL",
  GAP_SL_HIT: "Moving SL",
  TSL_HIT: "Trailing SL",
  ST_SL_HIT: "Supertrend SL",
  NET_SL_HIT: "Profit safety net",
  TARGET_HIT: "Target",
  BB_TARGET: "BB target",
  BB_MIDDLE: "BB middle",
  COUNTER_CANDLES: "Counter candles",
  CANDLE_END: "Candle end",
  COLOUR_TURN: "Colour turned",
  EMA_CROSS: "EMA cross",
  MACD_CROSS: "MACD cross against the trade",
  MACD_SHRINK: "MACD histogram moved against the trade",
  PATTERN_EXIT: "A candle pattern against the trade",
  INDICATOR_EXIT: "A chart indicator turned against the trade",
  FAST_MEDIUM_CROSS: "Three lines: the fast SMA crossed the medium SMA against the trade",
  SETUP_FAILED: "Setup failed: a candle closed back beyond the signal candle (or the middle SMA) soon after the entry, so the trade was closed early",
  PEAK_GUARD: "Peak guard: after a sign of a peak the trade kept the set share of its best profit and closed when the price fell back to it",
  NEWS_HOLD_OVER: "News backtest: the set number of minutes after the entry was over",
  TIME_STOP: "Time stop: the trade had gone nowhere for the set number of candles, so it was closed early",
  OWN_EXIT: "Own exit: the pullback went beyond what this stock usually recovers from (longer, deeper, or a sharp / slow SMA 9 turn)",
  CVD_DIVERGENCE: "Price made a new high / low but the cumulative delta did not follow",
  SUPERTREND: "Supertrend",
  VWAP_SL_HIT: "VWAP stop: the price came back through VWAP ∓ the ATR buffer",
  SMART_SL_HIT: "Smart stop: the price came back more than this stock's usual dip from its best since the entry",
  SMA9_BEND: "SMA 9 bent",
  SMA9_TURN: "SMA 9 turned",
  SMA9_VTURN: "SMA 9 V-turn",
  SMA9_DECEL: "SMA 9 deceleration guard: the line bent before turning",
  FAST_MOVE_HANDOFF: "Fast mover: closed here and moved to Bot 5, which opened the same side at its own size",
  SMA9_TURN_AGAINST: "SMA 9 turned against",
  PIVOT_TARGET: "Pivot target",
  DAY_LEVEL_TARGET: "Day high / low target: today's (before the entry) or yesterday's high / low, whichever came first",
  FIB_TARGET: "Fibonacci target: the chosen extension (e.g. 161.8 %) of the last swing before the entry was reached",
  GROUP_DAY_LOSS: "Group day loss: the listed stocks together were down the ₹ limit set for them today, so this bot closed them and traded none of them again that day",
  OPEN_PROFIT_LOCK: "Open-profit lock: the bot's open trades together fell back to the kept share of their best open profit, so all of them were closed (the bot kept trading)",
  TARGET_NET: "Profit safety net: the trade reached its start profit, ran on and fell back to the kept share of its best profit (older trades: after the pivot / day target)",
  TRADE_LOSS_LIMIT: "Loss limit per trade: this trade's open loss before charges reached the ₹ limit set for one trade",
  STOCK_DAY_NET: "Stock's day net: the stock's day P&L (closed today + this trade) fell back to the share of its best day it keeps; closed and done for the day",
  STOCK_DAY_LOSS: "Stock's day loss: the stock's day P&L reached its day loss; closed and done for the day",
  PRESSURE_FADE: "Most active: the buyers (a buy) / sellers (a sell) faded to the set %",
  TREND_FADE: "Trend quality exit: the phase turned choppy or the other way, or the trend score fell under the set level",
  FLOW_EXIT: "Executed volume exit: the other side did the set % of the shares traded at market over the window (estimated)",
  ORDER_FLOW_EXIT: "Simple order-flow check: the trade's own side fell to or under the typed % (executed in the candle and / or waiting orders)",
  SLOW_SMA_BREACH: "Slow SMA",
  PROFITABLE_TREND_EXHAUSTION: "Trend exhausted",
  RECOVERY_TARGET_HIT: "Recovered",
  EMERGENCY_RECOVERY_ABORT: "Recovery abort",
  SQUARE_OFF_CUTOFF: "Recovery cut-off",
  BREAKOUT_STOP: "Breakout stop",
  GAP_FADE: "Gap fade",
  EOD_SQUARE_OFF: "EOD",
  KILL_SWITCH: "Kill switch",
  SL_REJECTED: "Stop refused",
  MANUAL_CLOSE: "Manual",
  MANUAL_REVERSE: "Reversed by hand (Reverse button)",
  USER_REVIEW_EXIT: "Review",
  AUTO_REVIEW_EXIT: "1-minute review: no answer needed, closed at once (default answer Exit)",
  AUTO_REVIEW_REVERSE: "1-minute review: closed and the other side opened at once (default answer Exit and reverse)",
  NOT_ON_GROWW: "Not on Groww",
  STOP_LOST: "Groww dropped the stop; closed at the market",
  PLAN_SL_HIT: "Staged stop plan: the moved stop (breakeven or the Supertrend line) was hit",
  PLAN_STOP: "Staged stop plan: the price was already back through the new stop, so the bot closed it",
  SOLD_ON_GROWW: "Closed on Groww outside the bot (its square-off or the app); booked at Groww's price",
};

function BookSummary({
  closed,
  open,
  wins,
  losses,
  flat,
  profit,
  loss,
  charges,
  filtered,
}: {
  closed: number;
  open: number;
  wins: number;
  losses: number;
  flat: number;
  profit: number;
  loss: number;
  charges: number;
  /** Kept for callers; the summary shows P&L before charges (profit + loss). */
  net?: number;
  filtered: boolean;
}) {
  const gross = profit + loss;
  const signed = (v: number) => `${v > 0 ? "+" : ""}${inr(v)}`;
  const tile = "min-w-0 rounded-lg bg-black/25 px-3 py-2 ring-1 ring-inset ring-white/10";
  const label = "text-xs uppercase tracking-wider text-slate-400";
  return (
    <section aria-label="Closed trades summary" className="border-t border-white/10 px-4 py-3">
      <div className="mb-2 text-xs text-slate-400">
        Closed trades{filtered ? " matching the filters" : " in this book"}
        {open ? ` · ${open} still open (not counted)` : ""}
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
        <div className={tile}>
          <div className={label}>Trades</div>
          <div className="font-mono text-[16px] font-semibold text-slate-100">{closed}</div>
          <div className="text-xs text-slate-400">
            {wins} W · {losses} L{flat ? ` · ${flat} flat` : ""}
          </div>
        </div>
        <div className={tile}>
          <div className={label}>Total profit</div>
          <div className="font-mono text-[16px] font-semibold text-emerald-300">{signed(profit)}</div>
          <div className="text-xs text-slate-400">from {wins} winning</div>
        </div>
        <div className={tile}>
          <div className={label}>Total loss</div>
          <div className="font-mono text-[16px] font-semibold text-rose-300">{signed(loss)}</div>
          <div className="text-xs text-slate-400">from {losses} losing</div>
        </div>
        <div className={tile}>
          <div className={label}>P&amp;L</div>
          <div className={clsx("font-mono text-[16px] font-semibold", pnlTone(gross))}>{signed(gross)}</div>
          <div className="text-xs text-slate-400">profit + loss, before charges</div>
        </div>
        <div className={tile}>
          <div className={label}>Charges</div>
          <div className="font-mono text-[16px] font-semibold text-amber-300">{inr(charges)}</div>
          <div className="text-xs text-slate-400">brokerage &amp; taxes · not taken off</div>
        </div>
      </div>
    </section>
  );
}

const TREND_PICK_WORDS: Record<TrendFilter, string> = {
  ALL: "Any",
  WITH: "With a trend",
  AGAINST: "Against a trend",
  CHOPPY: "Choppy",
  UNKNOWN: "Not read",
};

const GAP_PICK_WORDS: Record<GapFilter, string> = {
  ALL: "Any",
  TRENDING: "Trending (with the trade)",
  FADING: "Fading (with the trade)",
  AGAINST: "SMAs against the trade",
  UNKNOWN: "Not read",
};

function TrendAtEntryBadge({ trade }: { trade: TradeRow }) {
  const label = trendShort(trade.entry_regime, trade.direction);
  const gap = gapShort(trade.entry_regime, trade.direction);
  if (!label && !gap) {
    return (
      <span className="text-slate-500" title="Saved for trades opened after this was added, once the stock had enough candles.">
        —
      </span>
    );
  }
  const numbers = gapNumbers(trade.entry_regime);
  return (
    <div className="flex flex-col items-start gap-1">
      {label ? (
        <Badge color={trendColor(trendGroup(trade.entry_regime, trade.direction))} title={`At entry: ${trendText(trade.entry_regime, trade.direction)}`}>
          {label}
        </Badge>
      ) : null}
      {gap ? (
        <span className="flex flex-col items-start gap-0.5" title={`SMA gap at entry: ${gapText(trade.entry_regime, trade.direction, trade.entry_time)}`}>
          <Badge color={gapColor(gapGroup(trade.entry_regime, trade.direction))}>{gap}</Badge>
          {numbers ? <span className="font-mono text-[11px] leading-4 text-slate-400">{numbers}</span> : null}
        </span>
      ) : (
        <span className="text-[11px] leading-4 text-slate-500" title="Trending / fading is saved for trades opened after it was added. Run the backtest again to see it.">
          gap not read
        </span>
      )}
    </div>
  );
}

function EntryReasonBadge({ trade }: { trade: TradeRow }) {
  const label = entryReasonShort(trade.entry_reason);
  if (!label) {
    return (
      <span className="text-slate-500" title="Saved for trades opened after this was added.">
        —
      </span>
    );
  }
  return (
    <Badge color="slate" title={`Entry: ${entryReasonLong(trade.entry_reason)}`}>
      {label}
    </Badge>
  );
}

/** The trade's chart for its day in a new tab: a replayed trade with that run's trades marked (same link as the
 * Backtests tab), an NSE live / simulation / research trade with that bot's trades of the same book that day. */
function TradeChartLink({ trade }: { trade: TradeRow }) {
  const date = (trade.entry_time ?? "").slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return null;
  const bot = Number(trade.bot ?? 1) || 1;
  const mode = (trade.mode ?? "PAPER").toUpperCase();
  const book = mode === "LIVE" || mode === "PAPER" || mode === "RESEARCH" ? mode : null;
  if (trade.run_id == null && book == null) return null;
  const desk = book === "RESEARCH" ? "research" : bot === 1 ? "live" : bot === 6 ? "mcx" : `bot${bot}`; // 6 = the MCX desk's backtests
  const what = trade.run_id != null ? "this run's trades" : `the ${book === "LIVE" ? "NSE live" : book === "RESEARCH" ? "research" : "simulation"} trades`;
  return (
    <a
      href={chartHref(trade.symbol, { date, runId: trade.run_id ?? null, desk, book: trade.run_id == null ? book ?? undefined : undefined })}
      target="_blank"
      rel="noreferrer"
      title={`Chart of ${trade.symbol} on ${date} with ${what}`}
      aria-label={`Chart of ${trade.symbol} on ${date}`}
      className="ml-1.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10"
    >
      <LineChart size={13} aria-hidden />
    </a>
  );
}

function ReasonBadge({ trade }: { trade: TradeRow }) {
  if (trade.exit_price == null) return <Badge color="green">Open</Badge>;
  const reason = trade.exit_reason || "";
  return (
    <Badge color={REASON_COLOR[reason] ?? "slate"} title={REASON[reason] ?? reason}>
      {REASON_SHORT[reason] ?? (reason || "Closed")}
    </Badge>
  );
}

/** Long in sky, Short in violet; the result (open, profit, loss) is in the title and the P&L column. */
function ResultSideBadge({ trade, net }: { trade: TradeRow; net: number | null }) {
  const word = trade.direction === "LONG" ? "Long" : trade.direction === "SHORT" ? "Short" : "Flat";
  const open = trade.exit_price == null;
  const color = trade.direction === "LONG" ? "sky" : trade.direction === "SHORT" ? "violet" : "slate";
  const result = open ? "open" : net == null || net === 0 ? "flat" : net > 0 ? "profit" : "loss";
  return (
    <Badge
      color={color}
      title={`${trade.direction === "LONG" ? "Bought" : "Sold"} first · ${result}${
        trade.flipped ? ` · flip strategy: the signal was a ${trade.direction === "LONG" ? "sell" : "buy"}` : ""
      }`}
    >
      {word}
      {trade.flipped ? " ⇄" : ""}
    </Badge>
  );
}

/**
 * The trade's highest or lowest price, with its distance from the entry in
 * points: green when it was in the trade's favour (high for a long, low for a
 * short), red when against it.
 */
function Extreme({ trade, which, left }: { trade: TradeRow; which: "high" | "low"; left?: boolean }) {
  const price = which === "high" ? trade.max_high : trade.max_low;
  if (price == null) {
    return (
      <span className="font-mono text-slate-500" title="Recorded for trades closed after this was added.">
        —
      </span>
    );
  }
  const move = price - trade.entry_price;
  const amount = pnlAtPrice(trade, price) ?? 0;
  const tone = amount > 0 ? "text-emerald-300" : amount < 0 ? "text-rose-300" : "text-slate-400";
  const label =
    amount > 0
      ? `best moment: ${signedInr(amount)} if closed there`
      : amount < 0
        ? `worst moment: ${signedInr(amount)} if closed there`
        : "never moved past the entry";
  return (
    <span
      className={clsx("inline-flex flex-col leading-tight", left ? "items-start" : "items-end")}
      title={`${which === "high" ? "Highest" : "Lowest"} price while open (${label}, before charges)`}
    >
      <span className="font-mono">{px(price)}</span>
      <span className={clsx("font-mono text-xs", tone)}>
        {move > 0 ? "+" : ""}
        {move.toFixed(2)} pts
      </span>
      <span className={clsx("font-mono text-xs font-semibold", tone)}>{signedInr(amount)}</span>
    </span>
  );
}

const TradeStrategy = dynamic(() => import("./TradeStrategy").then((m) => m.TradeStrategy), { ssr: false });

/** The short strategy line; a click opens every setting the trade entered with and "Use it on a bot" (TradeStrategy). */
function StrategyCell({ settings, trade }: { settings: Settings | null; trade: TradeRow }) {
  const [open, setOpen] = useState(false);
  if (!settings) {
    return (
      <span className="text-slate-500" title="This trade was booked before the strategy was recorded on each trade.">
        —
      </span>
    );
  }
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`Strategy: ${strategyLabel(settings)}. Show every setting and use it on a bot`}
        title={`${strategyLabel(settings)} — click to see every setting and use it on a bot`}
        className="block min-w-0 max-w-full rounded text-left leading-tight hover:bg-white/5"
      >
        <span className="block truncate text-xs text-sky-300 underline decoration-dotted underline-offset-2">
          SMA {settings.sma_fast ?? 9}/{settings.sma_slow ?? 21} · {stopShort(settings)}
        </span>
        <span className="block truncate text-xs text-slate-400">{filtersShort(settings)}</span>
      </button>
      {open ? <TradeStrategy trade={trade} settings={settings as Record<string, unknown>} onClose={() => setOpen(false)} /> : null}
    </>
  );
}

/** One row's numbers. An open row is marked at the live price and says so. */
function rowFigures(t: TradeRow, state: SmaState | null) {
  const open = t.exit_price == null;
  const market = marketPrice(t, state);
  const mark = open ? markPnl(t, market) : null;
  const points = open ? mark?.points ?? null : t.points;
  const net = open ? mark?.pnl ?? null : t.net_pnl;
  return { open, market, points, net };
}

/** `count`, `charges` and `net` cover the whole day, even when a page shows part of it. */
type DayGroup = { day: string; rows: TradeRow[]; count: number; charges: number; net: number };

/** Each day's P&L as % of the most margin its trades had blocked at one moment. None for a day that mixes backtest
 * runs: their trades never shared one account. */
function dayPcts(groups: DayGroup[], marginPct: number): Map<string, number> {
  const out = new Map<string, number>();
  for (const g of groups) {
    if (new Set(g.rows.map((r) => r.run_id ?? null)).size > 1) continue;
    const pct = pctOf(g.net, peakMargin(g.rows, marginPct).peak);
    if (pct != null) out.set(g.day, pct);
  }
  return out;
}

function byDay(rows: TradeRow[]): DayGroup[] {
  const groups: DayGroup[] = [];
  for (const row of rows) {
    const day = tradeDay(row) || "—";
    let group = groups[groups.length - 1];
    if (!group || group.day !== day) {
      group = { day, rows: [], count: 0, charges: 0, net: 0 };
      groups.push(group);
    }
    group.rows.push(row);
    group.count += 1;
    group.charges += row.brokerage_and_taxes ?? 0;
    group.net += row.net_pnl ?? 0;
  }
  return groups;
}

const PAGE_SIZES = [100, 250, 500];

function dayLabel(day: string): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return day;
  const [y, m, d] = day.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-IN", {
    timeZone: "UTC",
    weekday: "short",
    day: "2-digit",
    month: "short",
  });
}

function OrderTable({
  title,
  rows,
  state,
  empty,
  closingSymbol,
  onClose,
  subtotals,
  sort,
  onSort,
  runs,
  resetKey,
}: {
  title: string;
  rows: TradeRow[];
  state: SmaState | null;
  empty: string;
  closingSymbol: string | null;
  onClose: (trade: TradeRow) => void;
  subtotals?: boolean;
  sort: Sort;
  onSort: (key: SortKey) => void;
  runs: RunSettings;
  /** Changes when the book, filters or sort change: back to page 1. */
  resetKey: string;
}) {
  const cols = useColumnOrder<ColKey>("blotter.cols", COLUMN_KEYS);
  // Thousands of rows are drawn a page at a time; totals still cover them all.
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(PAGE_SIZES[0]);
  useEffect(() => setPage(0), [resetKey, pageSize]);
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const current = Math.min(page, pages - 1);
  const pageRows = rows.length > pageSize ? rows.slice(current * pageSize, (current + 1) * pageSize) : rows;
  // The small P&L line of each trade on this page (the P&L path column and the phone cards).
  useCurvesFor(pageRows);
  // Day subtotals only while the rows stay in date order.
  const byTime = BY_TIME.includes(sort?.key);
  const allDays = useMemo(() => (byTime ? byDay(rows) : []), [byTime, rows]);
  const groups: DayGroup[] = byTime
    ? byDay(pageRows).map((group) => {
        const whole = allDays.find((day) => day.day === group.day);
        return whole ? { ...group, count: whole.count, charges: whole.charges, net: whole.net } : group;
      })
    : [{ day: "all", rows: pageRows, count: pageRows.length, charges: 0, net: 0 }];
  const showSubtotals = Boolean(subtotals) && byTime && allDays.length > 1;
  const marginPct = useMarginPct();
  const pcts = useMemo(() => (showSubtotals ? dayPcts(allDays, marginPct) : new Map<string, number>()), [showSubtotals, allDays, marginPct]);
  const pager =
    rows.length > PAGE_SIZES[0] ? (
      <Pager
        page={current}
        pages={pages}
        size={pageSize}
        total={rows.length}
        onPage={setPage}
        onSize={setPageSize}
      />
    ) : null;
  return (
    <div className="border-t border-white/10">
      <h3 className="flex items-baseline gap-2 px-4 pt-3 text-xs font-semibold uppercase tracking-wider text-slate-300">
        {title}
        <span className="font-normal text-slate-400">{rows.length.toLocaleString("en-IN")}</span>
      </h3>
      {pager}

      {/* Phone: one stacked card per trade. */}
      <ul className="space-y-2 p-3 md:hidden">
        {rows.length === 0 && <li className="py-4 text-center text-sm text-slate-400">{empty}</li>}
        {groups.map((group, i) => (
          // A day can come back later in the list (rows are grouped as they run), so the key carries its place.
          <li key={`${group.day}-${i}`} className="space-y-2">
            {group.rows.map((trade) => (
              <TradeCard
                key={trade.id}
                trade={trade}
                runs={runs}
                state={state}
                marginPct={marginPct}
                closing={closingSymbol === trade.symbol.toUpperCase()}
                onClose={onClose}
              />
            ))}
            {showSubtotals && <DaySubtotal group={group} as="card" pct={pcts.get(group.day) ?? null} />}
          </li>
        ))}
      </ul>

      {/* Tablet and desktop: a table with a sticky header. */}
      <div className="hidden md:block">
        <ColumnHint moved={cols.moved} onReset={cols.reset} cols={cols} labels={{ action: "Close button" }} />
      </div>
      <div className="hidden max-h-[70vh] overflow-auto md:block">
        <table className="w-full text-left text-sm tabular-nums">
          <thead className="sticky top-0 z-20 bg-[#1b2130] text-xs uppercase tracking-wider text-slate-300 shadow-[0_1px_0_rgba(255,255,255,0.1)]">
            <tr>
              {cols.order.map((orderKey) => {
                const col = COLUMNS.find((c) => c.key === orderKey)!;
                const drag = cols.dragProps(col.key);
                if (col.key === "action") return <th key={col.key} scope="col" {...drag} className={clsx("px-3 py-2", drag.className)} />;
                if (col.key === "curve")
                  return (
                    <th
                      key={col.key}
                      scope="col"
                      {...drag}
                      title="Each trade's P&L from its entry to its exit (open trades: to now), before charges. Green ends in profit, red in a loss; the dashed line is ₹0."
                      className={clsx("whitespace-nowrap px-3 py-1 font-medium text-slate-300", drag.className)}
                    >
                      {col.label} <NewTag id="blotter-pnl-path" link={false} />
                    </th>
                  );
                // Trade ID and Stock stay in view while the table scrolls sideways (only while they are the first two columns).
                const first = cols.order[0] === "id" && cols.order[1] === "stock";
                const pin = first && col.key === "id" ? "blotter-sticky left-0 w-24 min-w-24" : first && col.key === "stock" ? "blotter-sticky blotter-sticky-edge left-24" : null;
                const key = col.key;
                const on = sort?.key === key;
                const Icon = !on ? ArrowUpDown : sort.dir === "asc" ? ArrowUp : ArrowDown;
                return (
                  <th
                    key={key}
                    scope="col"
                    aria-sort={on ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}
                    {...drag}
                    className={clsx("whitespace-nowrap px-1.5 py-1 font-medium", col.num && "text-right", pin, drag.className)}
                  >
                    <button
                      type="button"
                      onClick={() => onSort(key)}
                      title={`Sort by ${col.label === "#" ? "trade number" : col.label.toLowerCase()}`}
                      className={clsx(
                        "inline-flex min-h-9 items-center gap-1 rounded px-1.5 uppercase tracking-wider hover:bg-white/5 hover:text-white",
                        col.num && "flex-row-reverse",
                        on ? "text-white" : "text-slate-300"
                      )}
                    >
                      {col.label}
                      <Icon size={12} aria-hidden className={on ? "text-sky-300" : "text-slate-500"} />
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr>
                <td colSpan={COLUMNS.length} className="px-3 py-6 text-center text-slate-400">
                  {empty}
                </td>
              </tr>
            )}
            {groups.map((group, i) => (
              <Fragment key={`${group.day}-${i}`}>
                {group.rows.map((trade) => (
                  <OrderRow
                    key={trade.id}
                    trade={trade}
                    runs={runs}
                    state={state}
                    marginPct={marginPct}
                    closing={closingSymbol === trade.symbol.toUpperCase()}
                    onClose={onClose}
                    order={cols.order}
                    pinned={cols.order[0] === "id" && cols.order[1] === "stock"}
                  />
                ))}
                {showSubtotals && <DaySubtotal group={group} as="row" pct={pcts.get(group.day) ?? null} />}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
      {pager}
    </div>
  );
}

function Pager({
  page,
  pages,
  size,
  total,
  onPage,
  onSize,
}: {
  page: number;
  pages: number;
  size: number;
  total: number;
  onPage: (page: number) => void;
  onSize: (size: number) => void;
}) {
  const first = page * size + 1;
  const last = Math.min(total, (page + 1) * size);
  const button =
    "inline-flex min-h-11 min-w-11 items-center justify-center rounded-md border border-white/15 px-2 text-xs text-slate-200 hover:bg-white/5 disabled:opacity-40 sm:min-h-9 sm:min-w-8";
  return (
    <nav aria-label="Pages" className="flex flex-wrap items-center gap-2 px-4 py-2 text-xs text-slate-400">
      <span>
        {first.toLocaleString("en-IN")}–{last.toLocaleString("en-IN")} of {total.toLocaleString("en-IN")}
      </span>
      <span className="flex items-center gap-1">
        <button type="button" className={button} disabled={page === 0} onClick={() => onPage(0)} aria-label="First page">
          «
        </button>
        <button type="button" className={button} disabled={page === 0} onClick={() => onPage(page - 1)} aria-label="Previous page">
          ‹
        </button>
        <span className="px-1 text-slate-300">
          Page {page + 1} of {pages}
        </span>
        <button type="button" className={button} disabled={page >= pages - 1} onClick={() => onPage(page + 1)} aria-label="Next page">
          ›
        </button>
        <button type="button" className={button} disabled={page >= pages - 1} onClick={() => onPage(pages - 1)} aria-label="Last page">
          »
        </button>
      </span>
      <label className="ml-auto flex items-center gap-1.5">
        Rows per page
        <select
          value={size}
          onChange={(e) => onSize(Number(e.target.value))}
          className="min-h-11 rounded-md border border-white/15 bg-black/40 px-2 text-xs text-slate-100 sm:min-h-9"
        >
          {PAGE_SIZES.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </label>
    </nav>
  );
}

function DaySubtotal({ group, as, pct }: { group: DayGroup; as: "row" | "card"; pct: number | null }) {
  const n = group.count;
  const label = `${dayLabel(group.day)} · ${n} trade${n === 1 ? "" : "s"}`;
  if (as === "card") {
    return (
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-lg bg-white/[0.06] px-3 py-2 text-sm">
        <span className="font-semibold text-slate-200">Subtotal · {label}</span>
        <span className="font-mono">
          <span className="text-amber-300">{inr(group.charges)}</span>
          <span className={clsx("ml-3 font-semibold", pnlTone(group.net))}>{signedInr(group.net)}</span>
          {pct != null ? <span className="ml-2 text-xs text-slate-400">{pctText(pct)} of capital</span> : null}
        </span>
      </div>
    );
  }
  return (
    <tr className="border-y border-white/15 bg-white/[0.06] font-semibold">
      <td colSpan={COLUMNS.length} className="px-3 py-2 text-slate-200">
        <span className="flex flex-wrap items-center justify-between gap-x-4">
          <span>Subtotal · {label}</span>
          <span className="font-mono">
            <span className="text-slate-400">charges </span>
            <span className="text-amber-300">{inr(group.charges)}</span>
            <span className="ml-3 text-slate-400">P&amp;L </span>
            <span className={pnlTone(group.net)}>{signedInr(group.net)}</span>
            {pct != null ? (
              <span className="ml-3 font-normal text-slate-300" title={`The day's P&L ÷ the most money these trades had blocked at one moment`}>
                {pctText(pct)} of capital
              </span>
            ) : null}
          </span>
        </span>
      </td>
    </tr>
  );
}

function signedInr(value: number | null | undefined): string {
  if (value == null) return "—";
  return `${value > 0 ? "+" : ""}${inr(value)}`;
}

function signedPts(value: number | null | undefined): string {
  if (value == null) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}`;
}

function CloseButton({ trade, closing, onClose }: { trade: TradeRow; closing: boolean; onClose: (t: TradeRow) => void }) {
  return (
    <button
      type="button"
      disabled={closing}
      onClick={() => onClose(trade)}
      className="min-h-11 rounded-md px-3 text-xs font-semibold text-rose-200 ring-1 ring-inset ring-rose-400/50 hover:bg-rose-500/15 disabled:opacity-50 md:min-h-9"
    >
      {closing ? "Closing…" : "Close"}
    </button>
  );
}

const OrderRow = memo(OrderRowView, sameRow);
const TradeCard = memo(TradeCardView, sameRow);

type RowProps = {
  trade: TradeRow;
  runs: RunSettings;
  state: SmaState | null;
  marginPct: number;
  closing: boolean;
  onClose: (trade: TradeRow) => void;

  order?: ColKey[];
  pinned?: boolean;
};

/** A closed row only changes with its own data; the page passes it no live state. */
function sameRow(a: RowProps, b: RowProps): boolean {
  return a.trade === b.trade && a.runs === b.runs && a.state === b.state && a.closing === b.closing && a.marginPct === b.marginPct && a.order === b.order && a.pinned === b.pinned;
}

function OrderRowView({
  trade: t,
  runs,
  state,
  marginPct,
  closing,
  onClose,
  order,
  pinned,
}: {
  trade: TradeRow;
  runs: RunSettings;
  state: SmaState | null;
  marginPct: number;
  closing: boolean;
  onClose: (trade: TradeRow) => void;
  /** The column order the table shows (columnOrder.tsx). */
  order: ColKey[];
  /** Trade ID and Stock are the first two columns, so they stay pinned while scrolling sideways. */
  pinned: boolean;
}) {
  const { open, market, points, net } = rowFigures(t, state);
  return (
    <tr className="border-b border-white/5 text-slate-200 odd:bg-white/[0.025] hover:bg-white/[0.05]">
{inOrder(order ?? COLUMN_KEYS, {
id: <td className={clsx(pinned && "blotter-sticky left-0 w-24 min-w-24", "whitespace-nowrap px-3 py-2 font-mono text-slate-400")} title={`Row #${t.id}`}>{tradeId(t)}</td>,
stock: <td className={clsx(pinned && "blotter-sticky blotter-sticky-edge left-24", "whitespace-nowrap px-3 py-2 font-semibold text-amber-300")}>{t.symbol}</td>,
side: <td className="whitespace-nowrap px-3 py-2">
        <ResultSideBadge trade={t} net={net} />
        <span className="ml-1.5 font-mono text-xs text-slate-400">{t.qty}</span>
      </td>,
entry_time: <td className="whitespace-nowrap px-3 py-2 font-mono text-xs text-slate-300">{istStamp(t.entry_time)}</td>,
entry: <td className="whitespace-nowrap px-3 py-2 text-right font-mono">{px(t.entry_price)}</td>,
entry_reason: <td className="px-3 py-2">
        <EntryReasonBadge trade={t} />
      </td>,
trend: <td className="px-3 py-2">
        <TrendAtEntryBadge trade={t} />
      </td>,
bot: <td
        className="whitespace-nowrap px-3 py-2 text-xs text-slate-300"
        title={botOf(t).as ? `In Bot ${botOf(t).book}'s book, played with Bot ${botOf(t).as}'s settings` : undefined}
      >
        {botLabel(t)}
      </td>,
exit_time: <td className="whitespace-nowrap px-3 py-2 font-mono text-xs text-slate-300">{open ? "—" : istStamp(t.exit_time)}</td>,
exit: <td className="whitespace-nowrap px-3 py-2 text-right font-mono">
        {open ? <span className="text-slate-400" title="Live price">{market == null ? "—" : `${px(market)}`}</span> : px(t.exit_price)}
      </td>,
high: <td className="px-3 py-2 text-right">
        <Extreme trade={t} which="high" />
      </td>,
low: <td className="px-3 py-2 text-right">
        <Extreme trade={t} which="low" />
      </td>,
points: <td className={clsx("whitespace-nowrap px-3 py-2 text-right font-mono", pnlTone(points))}>{signedPts(points)}</td>,
reason: <td className="px-3 py-2">
        <span className="inline-flex items-center">
          <ReasonBadge trade={t} />
          <TradeChartLink trade={t} />
        </span>
        {t.stop_log ? (
          <div className="mt-1 max-w-[16rem] text-[11px] leading-snug text-slate-400" title={`Stop moves: ${t.stop_log}`}>
            {t.stop_log.split("; ").map((line) => (
              <div key={line}>{line}</div>
            ))}
          </div>
        ) : null}
      </td>,
strategy: <td className="max-w-[13rem] px-3 py-2">
        <StrategyCell settings={settingsOf(t, runs)} trade={t} />
      </td>,
charges: <td className="whitespace-nowrap px-3 py-2 text-right font-mono text-amber-300">
        {t.brokerage_and_taxes == null ? "—" : inr(t.brokerage_and_taxes)}
      </td>,
net: <td className={clsx("whitespace-nowrap px-3 py-2 text-right font-mono font-semibold", pnlTone(net))} title={open ? "Open: marked at the live price, before charges" : undefined}>
        {signedInr(net)}
      </td>,
pct: <PctCell trade={t} net={net} marginPct={marginPct} />,
curve: <td className="px-3 py-1.5">
        <TradeSpark id={t.id} open={open} live={open ? net : null} />
      </td>,
action: <td className="px-3 py-1.5 text-right">{open ? <CloseButton trade={t} closing={closing} onClose={onClose} /> : null}</td>
})}
</tr>
  );
}

/** The trade's P&L as % of the money it blocked (its value × the wallet's margin %). */
function PctCell({ trade, net, marginPct }: { trade: TradeRow; net: number | null; marginPct: number }) {
  const pct = tradePct(trade, net, marginPct);
  const value = tradeValue(trade);
  return (
    <td
      className={clsx("whitespace-nowrap px-3 py-2 text-right font-mono", pct == null ? "text-slate-500" : pnlTone(net))}
      title={pct == null || value == null ? undefined : `${signedInr(net)} ÷ ${inr((value * marginPct) / 100)} blocked (${marginPct} % margin of ${inr(value)} of shares). Of the full value it is ${pctText(pctOf(net, value))}.`}
    >
      {pctText(pct)}
    </td>
  );
}

function TradeCardView({
  trade: t,
  runs,
  state,
  marginPct,
  closing,
  onClose,
}: {
  trade: TradeRow;
  runs: RunSettings;
  state: SmaState | null;
  marginPct: number;
  closing: boolean;
  onClose: (trade: TradeRow) => void;
}) {
  const { open, market, points, net } = rowFigures(t, state);
  return (
    <article className="rounded-lg bg-white/[0.03] p-3 ring-1 ring-inset ring-white/10">
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate font-semibold text-amber-300">{t.symbol}</span>
          <ResultSideBadge trade={t} net={net} />
          <span className="font-mono text-xs text-slate-400">{t.qty}</span>
        </div>
        <span className={clsx("shrink-0 text-right font-mono text-base font-semibold", pnlTone(net))}>
          {signedInr(net)}
          <span className="block text-xs font-normal">{pctText(tradePct(t, net, marginPct))} of capital</span>
        </span>
      </div>
      <div className="mt-1 flex items-center gap-2 text-xs text-slate-400">
        <span className="uppercase tracking-wider">P&amp;L path</span>
        <TradeSpark id={t.id} open={open} live={open ? net : null} width={160} />
      </div>
      <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs">
        <Field k="Entry" v={px(t.entry_price)} sub={istStamp(t.entry_time)} />
        <Field k={open ? "Live price" : "Exit"} v={open ? px(market) : px(t.exit_price)} sub={open ? "open" : istStamp(t.exit_time)} />
        <Field k="Points" v={signedPts(points)} tone={pnlTone(points)} />
        <Field k="Charges" v={t.brokerage_and_taxes == null ? "—" : inr(t.brokerage_and_taxes)} tone="text-amber-300" />
        <div className="min-w-0">
          <dt className="text-xs uppercase tracking-wider text-slate-400">Max high</dt>
          <dd className="text-sm text-slate-200">
            <Extreme trade={t} which="high" left />
          </dd>
        </div>
        <div className="min-w-0">
          <dt className="text-xs uppercase tracking-wider text-slate-400">Max low</dt>
          <dd className="text-sm text-slate-200">
            <Extreme trade={t} which="low" left />
          </dd>
        </div>
      </dl>
      <div className="mt-2 text-xs">
        <div className="text-xs uppercase tracking-wider text-slate-400">Strategy</div>
        <StrategyCell settings={settingsOf(t, runs)} trade={t} />
      </div>
      <div className="mt-2 flex items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-xs text-slate-400">
          {tradeId(t)} <EntryReasonBadge trade={t} /> <ReasonBadge trade={t} />
        </span>
        {open ? <CloseButton trade={t} closing={closing} onClose={onClose} /> : null}
      </div>
    </article>
  );
}

function Field({ k, v, sub, tone: color }: { k: string; v: string; sub?: string; tone?: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs uppercase tracking-wider text-slate-400">{k}</dt>
      <dd className={clsx("truncate font-mono text-sm text-slate-200", color)}>{v}</dd>
      {sub ? <dd className="truncate font-mono text-xs text-slate-400">{sub}</dd> : null}
    </div>
  );
}

function csvCell(value: string | number | null | undefined): string {
  if (value == null) return "";
  const text = String(value);
  return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function marketPrice(trade: TradeRow, state: SmaState | null): number | null {
  if (trade.exit_price != null && trade.exit_price > 0) return trade.exit_price;
  const symbol = trade.symbol?.toUpperCase();
  const book = state?.books?.find((row) => row.symbol.toUpperCase() === symbol);
  if (book?.ltp != null && book.ltp > 0) return book.ltp;
  if (state && state.symbol?.toUpperCase() === symbol && state.ltp > 0) return state.ltp;
  if (trade.market_price != null && trade.market_price > 0) return trade.market_price;
  return null;
}

/** Long P&L is market minus the fill. Short P&L is the fill minus market. */
export function markPnl(trade: TradeRow, market: number | null): { points: number; pnl: number } | null {
  if (market == null || !Number.isFinite(market) || !Number.isFinite(trade.entry_price)) return null;
  const points = trade.direction === "LONG" ? market - trade.entry_price : trade.entry_price - market;
  return { points, pnl: points * trade.qty };
}

