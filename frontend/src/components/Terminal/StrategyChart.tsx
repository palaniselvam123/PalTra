"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import { BarChartHorizontal, ChevronDown, ChevronUp, Eye, EyeOff, GripHorizontal, History, Layers, Loader2, Maximize2, Minimize2, Newspaper, Pin, PinOff, Radio, Ruler, Scissors, SlidersHorizontal, Table2, TrendingUp, X } from "lucide-react";
import clsx from "clsx";
import {
  ColorType,
  LineStyle,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesPrimitive,
  type ISeriesPrimitivePaneView,
  type SeriesAttachedParameter,
  type Time,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import { parseClock } from "@/lib/format";
import { VALUE_AREA_SHARE, volumeProfile, type VolumeProfile } from "@/lib/volumeProfile";
import { Skeleton } from "./ui";
import { ChartDataTable } from "./ChartDataTable";
import { REASON_SHORT } from "./TradeHistoryTable";
import { entryReasonShort } from "@/lib/entryReason";
import { currentDesk, inr, px, smaApi, type BlockedCross, type Candle, type ChartFilters, type ChartPayload, type SmaState, type TradeRow } from "@/lib/smaApi";
import { type FlowPoint, type FlowRead, adxReads, adxValues, cvdValues, emaValues, macdValues, flowReads, heikinAshi, pressureReads, pressureValues, shown, smoothFlows, useChartStyle } from "@/lib/chartStyle";
import { slopeZones, zoneWords, type Zone } from "@/lib/slopeZone";
import { ChartIndicators } from "./ChartIndicators";
import { NewTag } from "@/components/ui/NewTag";
import { type ColourBodyRead, bodyText, colourBodyRead, colourBodyTip } from "@/lib/colourBody";
import { trendReadText, type TrendRead } from "@/lib/trendReads";
import { latestNote, notesFor } from "@/lib/candleNotes";
import { SteadyHeight } from "./SteadyHeight";
import { CandleWhy } from "./CandleWhy";
import { ChartDelivery, istDay as istDateKey } from "./ChartDelivery";
import { PinToggle } from "@/components/ui/PinToggle";
import { usePinned } from "@/lib/usePinned";
import { StockNewsPanel } from "./StockNewsPanel";
import { DrillAsk, DrillPanel, drillSizes, withSlopes, type Drill, type DrillAskAt } from "./ChartDrill";
import { qtyShort } from "@/lib/qtyShort";
import { cutChart, cutTrades, orderAfter, orderBefore } from "@/lib/chartCut";

type Props = {
  chart: ChartPayload | null;
  state: SmaState | null;
  /** Trade rows already loaded for the blotter. Used only to mark exits. */
  trades?: TradeRow[];
  /** Every loaded trade (all books); a past day picks its own from these for the high/low lines. */
  allTrades?: TradeRow[];
  closing: boolean;
  /** Closes the chart stock's position. Left out on a read-only chart (no Close button). */
  onClose?: () => void;
  /** Closes the chart stock's position and opens it the other way at once (asks first). Left out on a read-only chart. */
  onReverse?: () => void;
  /** Asks the page for this many 1-minute bars on the live chart (bigger candles need more). */
  /** How many candles the live chart needs, and the candle size to ask the server for (null: the bot's own, merged up here). */
  onLiveBars?: (count: number, interval?: number | null) => void;
  /**
   * Set by the page when a replay starts or ends. `date` holds the chart on that
   * past day (with `runId`'s trades) until the user changes it; null goes live.
   * A new `seq` applies it again.
   */
  pin?: { seq: number; date: string | null; runId: number | null; symbol: string | null } | null;
  /** Told when "Hold view" turns on or off, with the stock on screen, so the page can keep that stock. */
  onHoldChange?: (held: boolean, symbol: string) => void;
  /** Open in the full-window layout (the chart page's "full screen" view): the chart fills the screen, no page scroll. */
  startFull?: boolean;
  /** Where "exit full screen" goes when the chart was opened full (a page link); none = back to the normal layout. */
  exitHref?: string;
  /**
   * One chart of many on one screen (/terminal/charts): it fills its box, its toolbar folds to one row ("Tools" opens
   * the rest) and what it hides or picks stays its own, so the other charts are not changed.
   */
  cell?: ChartCellOptions;
};

export type ChartCellOptions = {
  /** Names this box (element ids). */
  id: string;
  /** Shown in the toolbar instead of the stock's name (the box's stock picker). */
  title: ReactNode;
  /** The candle size of this box; 0 = the bot's own. */
  bar: number;
  onBar: (minutes: number) => void;
};

export const BAR_MINUTES = [1, 3, 5, 15, 30, 60, 240] as const;
export type BarMinutes = (typeof BAR_MINUTES)[number];
const BAR_KEY = "sma.chart.interval";
/** Where the candles sit in the pane (the strips share the band under them). */
const CANDLE_MARGINS = { top: 0.06, bottom: 0.28 };
const DRILL_KEY = "sma.chart.drill";

/** 1-minute bars the live chart needs so SMA 21 is formed on the bigger candles.
 * 1-minute asks for a whole session (375 minutes) so the volume profile covers the day. */
export function liveBarsFor(bar: number): number {
  return bar <= 1 ? 400 : Math.min(2500, bar * 120);
}

function barLabel(bar: number): string {
  return bar === 240 ? "4h" : bar === 60 ? "1h" : `${bar}m`;
}

/** "5-minute", "1-hour", "4-hour". */
function barWords(bar: number): string {
  return bar === 240 ? "4-hour" : bar === 60 ? "1-hour" : `${bar}-minute`;
}

const SESSION_OPEN_MIN = 9 * 60 + 15;
const SESSION_CLOSE_MIN = 15 * 60 + 30;

function istMinutes(sec: number): number {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(sec * 1000));
  const hh = Number(parts.find((p) => p.type === "hour")?.value ?? 0);
  const mm = Number(parts.find((p) => p.type === "minute")?.value ?? 0);
  return hh * 60 + mm;
}

/** Drop bars outside 09:15–15:30 IST that carry no SMA. They are the practice
tape after the close and only squash the real session on screen. */
function sessionCandles(rows: Candle[]): Candle[] {
  return rows.filter((c) => {
    if (c.sma9 != null || c.sma21 != null) return true;
    const m = istMinutes(c.time);
    return m >= SESSION_OPEN_MIN && m <= SESSION_CLOSE_MIN;
  });
}

/** Start of the `bar`-minute candle holding `sec`, counted from the 09:15 IST open. */
function bucketStart(sec: number, bar: number): number {
  const minute = sec - (sec % 60);
  if (bar <= 1) return minute;
  const ist = Math.floor(((minute + 19_800) % 86_400) / 60);
  const offset = (((ist - SESSION_OPEN_MIN) % bar) + bar) % bar;
  return minute - offset * 60;
}

function resampleCandles(rows: Candle[], bar: number): Candle[] {
  const out: Candle[] = [];
  for (const c of rows) {
    const t = bucketStart(c.time, bar);
    const last = out[out.length - 1];
    if (last && last.time === t) {
      last.high = Math.max(last.high, c.high);
      last.low = Math.min(last.low, c.low);
      last.close = c.close;
      if (c.volume != null) last.volume = (last.volume ?? 0) + c.volume;
      // The filters read 1-minute values; the bar shows them as of its last minute.
      if (c.vwap != null) last.vwap = c.vwap;
      if (c.rsi14 != null) last.rsi14 = c.rsi14;
    } else {
      out.push({
        time: t,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
        sma9: null,
        sma21: null,
        atr14: null,
        vwap: c.vwap ?? null,
        rsi14: c.rsi14 ?? null,
        volume: c.volume ?? null,
      });
    }
  }
  return out;
}

/**
 * The chart's candles with the drilled ones (ChartDrill.tsx) swapped for their smaller candles. Each smaller run keeps
 * the bot-size candle's own lines on its last candle (same close), so the SMA lines stay continuous; the rest untouched.
 */
function mergeDrill(base: Candle[], drill: Drill | null, bar: number): Candle[] {
  if (!drill || drill.bar !== bar || !drill.rows.length) return base;
  const starts = new Set(drill.starts);
  const out: Candle[] = [];
  for (const c of base) {
    const subs = starts.has(c.time) ? drill.rows.filter((r) => r.time >= c.time && r.time < c.time + bar * 60) : [];
    if (!subs.length) {
      out.push(c);
      continue;
    }
    subs.forEach((r, i) => {
      const last = i === subs.length - 1;
      out.push({
        ...(last ? c : {}),
        time: r.time,
        open: r.open,
        high: r.high,
        low: r.low,
        close: r.close,
        volume: r.volume ?? null,
        sma9: last ? c.sma9 : null,
        sma21: last ? c.sma21 : null,
        atr14: last ? c.atr14 : null,
      });
    });
  }
  return out;
}

/** SMA 9, SMA 21 and Wilder ATR 14, the same maths as the backend's enrich(). */
function withIndicators(rows: Candle[], formingLast: boolean): Candle[] {
  const sma = (i: number, n: number) => {
    if (i + 1 < n) return null;
    let sum = 0;
    for (let k = i - n + 1; k <= i; k += 1) sum += rows[k].close;
    return sum / n;
  };
  let atr: number | null = null;
  const out = rows.map((c, i) => {
    const prev = i > 0 ? rows[i - 1].close : null;
    const tr = prev == null ? c.high - c.low : Math.max(c.high - c.low, Math.abs(c.high - prev), Math.abs(c.low - prev));
    atr = atr == null ? tr : atr + (tr - atr) / 14;
    return { ...c, sma9: sma(i, 9), sma21: sma(i, 21), atr14: i >= 13 ? atr : null };
  });
  // The forming candle's lines would repaint, so they stop on the last closed one.
  if (formingLast && out.length) {
    const last = out[out.length - 1];
    out[out.length - 1] = { ...last, sma9: null, sma21: null, atr14: null, vwap: null, rsi14: null, emaFast: null, emaSlow: null, stUp: null, stDown: null };
  }
  return out;
}

type Ohlc = { time: number; open: number; high: number; low: number; close: number; prevClose: number | null };

function ohlcAt(rows: Candle[], index: number): Ohlc | null {
  const c = rows[index];
  if (!c) return null;
  return { time: c.time, open: c.open, high: c.high, low: c.low, close: c.close, prevClose: index > 0 ? rows[index - 1].close : null };
}

/** One end of a measurement: a candle time and a price on it. */
type MeasurePoint = { time: number; price: number };
type Measure = { a: MeasurePoint | null; b: MeasurePoint | null };
const NO_MEASURE: Measure = { a: null, b: null };

function spanText(seconds: number): string {
  const total = Math.round(Math.abs(seconds) / 60);
  const d = Math.floor(total / 1440);
  const h = Math.floor((total % 1440) / 60);
  const m = total % 60;
  return [d ? `${d}d` : "", h ? `${h}h` : "", `${m}m`].filter(Boolean).join(" ");
}

/** One order on the chart: a small box at the bar and fill price. */
type TradeBox = {
  time: number;
  price: number;
  kind: "ENTRY" | "EXIT";
  direction: string;
  text: string;
  color: string;
  /** What the hover card shows for this order's trade. */
  tip: TradeTip;
};

/** One trade as the hover card on its B / S / X label shows it. */
type TradeTip = {
  ref: string | null;
  direction: string;
  flipped: boolean;
  qty: number | null;
  entryPrice: number | null;
  entryTime: number | null;
  exitPrice: number | null;
  exitTime: number | null;
  reason: string | null;
  /** Why it opened (entry_reason); null on older trades. */
  entryReason: string | null;
  open: boolean;
  /** Points in the trade's favour (exit, or the latest price while open, against the entry). */
  points: number | null;
  gross: number | null;
  net: number | null;
  /** Brokerage and taxes of a closed trade (shown on their own, not taken off the P&L). */
  charges: number | null;
  /** SMA fast vs slow gap % on the entry / exit candle: (fast − slow) ÷ slow × 100. */
  gapEntry: number | null;
  gapExit: number | null;
  /** What the bot read when the trade opened: executed buy % over the minutes before it, the latest waiting-orders read. */
  entryFlow: { buy?: number; src?: string; from?: number; to?: number; wait_buy?: number; read_at?: number } | null;
  exitFlow: { buy?: number; src?: string; from?: number; to?: number; wait_buy?: number; read_at?: number } | null;
};

/** Green for a trade that made money, red for a loss, grey while it is open or unknown. */
const BOX_OPEN_COLOR = "#64748B";

function resultColor(net: number | null | undefined): string {
  return net == null ? BOX_OPEN_COLOR : net >= 0 ? "#059669" : "#E11D48";
}

/** The closed trade a marker belongs to: same stock, side, fill price and bar. */
function entryResult(
  m: { time: number; direction: string; price: number; net_pnl?: number | null; gross_pnl?: number | null },
  lookup: TradeRow[],
  symbol: string,
  snap: (sec: number) => number
): number | null {
  // Coloured by P&L before charges (the screens' basis); older servers send only the net.
  if (m.gross_pnl != null) return m.gross_pnl;
  if (m.net_pnl != null && lookup.length === 0) return m.net_pnl;
  const bar = snap(m.time);
  for (const t of lookup) {
    if (t.exit_price == null || t.symbol.toUpperCase() !== symbol || t.direction !== m.direction) continue;
    if (Math.abs(t.entry_price - m.price) > 1e-6) continue;
    const when = t.entry_time ? parseClock(t.entry_time) : null;
    if (!when || snap(Math.floor(when.getTime() / 1000)) !== bar) continue;
    return t.net_pnl ?? t.gross_pnl ?? null;
  }
  return m.net_pnl ?? null;
}

/** The number part of a trade id ("P-12" -> "12", "R7-3" -> "3"). */
function refNumber(ref: string | null | undefined): string {
  if (!ref) return "";
  const dash = ref.lastIndexOf("-");
  return dash >= 0 ? ref.slice(dash + 1) : ref.replace(/^#/, "");
}

/** Entry and exit boxes: "B 12" / "S 12" where the order filled, "X 12" where it closed,
 * white text on green (profit), red (loss) or grey (still open). */
class TradeBoxes implements ISeriesPrimitive<Time> {
  private boxes: TradeBox[] = [];
  /** Where each label was last drawn (pane pixels), for the hover card. */
  private drawn: { left: number; top: number; right: number; bottom: number; box: TradeBox }[] = [];
  private host: SeriesAttachedParameter<Time> | null = null;
  private readonly views: ISeriesPrimitivePaneView[];

  constructor() {
    this.views = [{ zOrder: () => "top", renderer: () => ({ draw: (target) => this.draw(target) }) }];
  }

  /** The label (or its fill dot) under a pane point, the top-most one first. */
  hit(x: number, y: number): TradeBox | null {
    const pad = 3;
    for (let i = this.drawn.length - 1; i >= 0; i -= 1) {
      const d = this.drawn[i];
      if (x >= d.left - pad && x <= d.right + pad && y >= d.top - pad && y <= d.bottom + pad) return d.box;
    }
    return null;
  }

  attached(param: SeriesAttachedParameter<Time>): void {
    this.host = param;
  }

  detached(): void {
    this.host = null;
  }

  paneViews(): readonly ISeriesPrimitivePaneView[] {
    return this.views;
  }

  set(boxes: TradeBox[]): void {
    this.boxes = boxes;
    this.host?.requestUpdate();
  }

  private draw(target: CanvasRenderingTarget2D): void {
    const host = this.host;
    this.drawn = [];
    if (!host || this.boxes.length === 0) return;
    const scale = host.chart.timeScale();
    target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
      ctx.font = "600 10px ui-sans-serif, system-ui, sans-serif";
      ctx.textBaseline = "middle";
      ctx.textAlign = "center";
      const h = 14;
      const gap = 7;
      // Labels already placed: a stop-and-reverse closes one trade and opens the next on the same candle at the same
      // price (a buy's "X" and the new short's "S" both sit above it), so a label that would cover another is stacked
      // one row further out instead of being hidden under it.
      const placed: { l: number; t: number; r: number; b: number }[] = [];
      for (const b of this.boxes) {
        const x = scale.timeToCoordinate(b.time as Time);
        const y = host.series.priceToCoordinate(b.price);
        if (x == null || y == null || x < -40 || x > mediaSize.width + 40) continue;
        const w = Math.ceil(ctx.measureText(b.text).width) + 8;
        // A buy entry sits under its fill and a sell entry above it; the exit goes the other way.
        const below = (b.direction === "LONG") === (b.kind === "ENTRY");
        let top = below ? y + gap : y - gap - h;
        const hits = (t: number) => placed.some((p) => x - w / 2 < p.r + 2 && x + w / 2 > p.l - 2 && t < p.b + 2 && t + h > p.t - 2);
        for (let k = 0; k < 6 && hits(top); k += 1) top += below ? h + 3 : -(h + 3);
        placed.push({ l: x - w / 2, t: top, r: x + w / 2, b: top + h });
        ctx.strokeStyle = b.color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(x, below ? top : top + h);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(x, y, 2, 0, Math.PI * 2);
        ctx.fillStyle = b.color;
        ctx.fill();
        ctx.beginPath();
        ctx.roundRect(x - w / 2, top, w, h, 3);
        ctx.fill();
        ctx.fillStyle = "#FFFFFF";
        ctx.fillText(b.text, x, top + h / 2 + 0.5);
        this.drawn.push({ left: x - w / 2, top: Math.min(top, y - 3), right: x + w / 2, bottom: Math.max(top + h, y + 3), box: b });
      }
    });
  }
}

const VWAP_COLOR = "#22D3EE";
const EMA_FAST_COLOR = "#F59E0B";
const EMA_SLOW_COLOR = "#26A69A";
const ST_UP_COLOR = "#16A34A";
const ST_DOWN_COLOR = "#DC2626";
const RSI_COLOR = "#F472B6";


const BB_COLOR = "#C4B5FD";

/** Bollinger Bands on the candles as drawn (population SD, like the bot's
 * filter). The forming candle is left out on the live chart so the bands do
 * not repaint. */
function bollingerRows(
  rows: Candle[],
  period: number,
  k: number,
  formingLast: boolean
): { time: number; upper: number; mid: number; lower: number }[] {
  const closed = formingLast ? rows.slice(0, -1) : rows;
  const out: { time: number; upper: number; mid: number; lower: number }[] = [];
  const n = Math.max(2, Math.round(period));
  for (let i = n - 1; i < closed.length; i += 1) {
    let sum = 0;
    for (let j = i - n + 1; j <= i; j += 1) sum += closed[j].close;
    const mid = sum / n;
    let sq = 0;
    for (let j = i - n + 1; j <= i; j += 1) sq += (closed[j].close - mid) ** 2;
    const sd = Math.sqrt(sq / n);
    out.push({ time: closed[i].time, mid, upper: mid + k * sd, lower: mid - k * sd });
  }
  return out;
}

const PROFILE_KEY = "sma.chart.profile";
const CHART_HIDDEN_KEY = "sma.chart.hidden";
const TABLE_KEY = "sma.chart.table";
const SLOPE_KEY = "sma.chart.slope";
const DETAILS_KEY = "sma.chart.details";

/** SMA 9 slope in % per candle over `back` candles: the number the SMA 9 slope exit reads (slope_exit.py). */
function slopeAt(rows: ReadonlyArray<{ sma9?: number | null }>, i: number, back: number): number | null {
  if (i - back < 0) return null;
  const now = rows[i]?.sma9;
  const then = rows[i - back]?.sma9;
  if (now == null || then == null || then === 0) return null;
  return ((now - then) / then) * 100 / back;
}
/** The slope in plain words against the bot's levels: flat under the turn level, steep at the V-turn's run level. */
function slopeWords(v: number | null, filters?: ChartFilters): { tag: string; cls: string } {
  if (v == null) return { tag: "", cls: "text-slate-400" };
  const turn = filters?.slope_turn_pct ?? 0.02;
  const steep = filters?.vturn_move_pct ?? 0.02;
  const a = Math.abs(v);
  if (a >= steep) return { tag: v > 0 ? "steep ↑" : "steep ↓", cls: v > 0 ? "text-emerald-300" : "text-rose-300" };
  if (a < turn) return { tag: "flat", cls: "text-slate-400" };
  return v > 0 ? { tag: "rising", cls: "text-emerald-300" } : { tag: "falling", cls: "text-rose-300" };
}

/** The slope's arithmetic with this candle's own numbers, for the Slope reading's tooltip. */
function slopeHelp(rows: Candle[], at: number, back: number, bar: number, filters?: ChartFilters): string {
  const now = rows[at]?.sma9;
  const then = rows[at - back]?.sma9;
  const v = slopeAt(rows, at, back);
  const turn = filters?.slope_turn_pct ?? 0.02;
  const steep = filters?.vturn_move_pct ?? 0.02;
  const turnBack = filters?.vturn_turn_pct ?? 0.015;
  const within = filters?.vturn_within ?? 6;
  const minutes = filters?.slope_minutes || 0;
  const lines = [
    `SMA 9 slope = (SMA 9 now − SMA 9 ${back} candle${back === 1 ? "" : "s"} ago) ÷ SMA 9 then × 100 ÷ ${back}, in % per candle.`,
    now != null && then != null && v != null
      ? `Here: (${px(now)} − ${px(then)}) ÷ ${px(then)} × 100 ÷ ${back} = ${v >= 0 ? "+" : ""}${v.toFixed(3)}% per candle.`
      : `Not enough candles yet (needs ${back + 1}).`,
    minutes && minutes !== bar
      ? `The bot reads it on ${minutes}-minute candles (slope candle); this chart's candle is ${bar} min, so its reading can differ.`
      : `Read on the bot's own ${bar}-minute candle.`,
    `Flat: under ±${turn}%. Turn (exit): ${turn}% against the trade. Steep (V-turn): at least ±${steep}% within ${within} candles, then ±${turnBack}% back the other way.`,
  ];
  return lines.join("\n");
}

function hhmmToMinutes(s?: string): number | null {
  const m = /^(\d{1,2}):(\d{2})$/.exec(s ?? "");
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
}

/**
 * Why the bot took no trade on this candle, in plain words: in a trade already, a cross the
 * filters refused (the bot's own reason), a cross outside entry hours, or simply no cross,
 * with how long the SMAs have been on this side and what the ticked checks would say.
 */
/** The "why" line in candle-colour mode: the colour candle, when the bot reads it and orders, and why none followed. */
function colourWhy(c: Candle, next: Candle | undefined, markers: ChartPayload["markers"], filters: ChartFilters, bar: number): string {
  const tf = filters.pattern_tf ?? 1;
  const count = Math.max(1, filters.colour_count ?? 1);
  const floor = filters.colour_min_body ?? 0;
  const end = c.time + bar * 60;
  const body = c.close ? (Math.abs(c.close - c.open) / c.close) * 100 : 0;
  const colour = c.close > c.open ? "green" : c.close < c.open ? "red" : "flat (a doji)";
  const small = floor > 0 && body < floor;
  const closeMins = istMinutes(end);
  const cutoffText = filters.entry_cutoff_time ?? "15:00";
  const cutoff = hhmmToMinutes(cutoffText) ?? 15 * 60;
  const parts: string[] = [];
  if (bar !== tf) parts.push(`The bot reads ${tf}-min colour candles (set the chart to ${tf} min to see the ones it reads).`);
  parts.push(
    `Candle colour mode: this candle closed ${colour} at ${istClock(end)} (body ${body.toFixed(2)}%)` +
      (small ? `, under the ${floor}% smallest body, so it counts as no colour` : "") +
      `. The bot reads a candle only once it has closed and orders at the start of the next one (never before 09:20)` +
      (count > 1 ? `, and it needs ${count} candles of one colour in a row` : "") +
      ".",
  );
  const filledNext = next && markers.some((m) => m.kind === "ENTRY" && m.time >= next.time && m.time < next.time + bar * 60);
  if (filledNext) parts.push("The entry on the next candle came from it.");
  else if (closeMins >= cutoff) parts.push(`No order: it closed after the entry cut-off (${cutoffText}).`);
  else if (colour.startsWith("flat") || small) parts.push("No order: no colour to follow.");
  else
    parts.push(
      `No order followed it: ${count > 1 ? `the run of ${count} was not complete, ` : ""}an entry check said no (the bot's signal line says which), the stock was not armed yet, or the bot was not running.`,
    );
  return parts.join(" ");
}

/** Buyers' % of the executed volume over [start, end) from the per-minute points, as the bot's flow_exit.split
 * (null with no volume, or under half the window's minutes with volume). */
function flowSplit(points: FlowPoint[] | null, start: number, end: number): number | null {
  if (!points?.length) return null;
  let buy = 0;
  let sell = 0;
  let minutes = 0;
  for (const pt of points) {
    if (pt.time < start || pt.time >= end || pt.buy + pt.sell <= 0) continue;
    buy += pt.buy;
    sell += pt.sell;
    minutes += 1;
  }
  const need = Math.max(1, Math.floor((end - start) / 60 / 2));
  if (minutes === 0 || minutes < need || buy + sell <= 0) return null;
  return (100 * buy) / (buy + sell);
}

/** The minutes an executed-volume read covers when a candle closes at `end`: the last `win` 1-minute candles, or with
 * 0 the closed candle of the bot's size ending there (flow_exit.entry_span). */
function flowSpan(end: number, win: number, botBar: number): [number, number] {
  return win > 0 ? [end - win * 60, end] : [end - botBar * 60, end];
}

/** "Enter on: Executed volume only" (flow_exit.only_mode): the bot never trades a cross; at each candle close it reads
 * the executed buy / sell split and buys / sells when one side did the set %. Says what it read on this candle. */
type FlowDecision = NonNullable<ChartPayload["flow_decisions"]>[number];

function flowWhy(
  c: Candle,
  next: Candle | undefined,
  markers: ChartPayload["markers"],
  filters: ChartFilters,
  bar: number,
  botBar: number,
  points: FlowPoint[] | null,
  decisions: FlowDecision[] | null,
): string {
  const end = c.time + bar * 60;
  // What the bot itself noted for the windows ending inside this candle (flow_decisions), the latest one first.
  const noted = (decisions ?? []).filter((d) => d.end > c.time && d.end <= end).sort((a, b) => b.end - a.end);
  const botNote = noted.length
    ? `The bot's note at ${istClock(noted[0].end)}: ${noted[0].text}${
        noted[0].buy != null ? ` (it read buyers ${Math.round(noted[0].buy)}% · sellers ${Math.round(100 - noted[0].buy)}%${noted[0].src ? `, ${noted[0].src}` : ""})` : ""
      }.`
    : null;
  const level = filters.flow_trigger_pct ?? 60;
  const win = filters.flow_trigger_window ?? 0;
  const closeMins = istMinutes(end);
  const cutoffText = filters.entry_cutoff_time ?? "15:00";
  const cutoff = hhmmToMinutes(cutoffText) ?? 15 * 60;
  const parts: string[] = [];
  const winWords = win > 0 ? `the last ${win} minute${win === 1 ? "" : "s"}` : `the ${botBar}-min candle`;
  if (win === 0 && bar !== botBar) parts.push(`The bot reads ${botBar}-min candles (set the chart to ${botBar} min to see the ones it reads).`);
  const [s0, s1] = flowSpan(end, win, botBar);
  const buy = flowSplit(points, s0, s1);
  const span = `${istClock(s0)}–${istClock(s1)}`;
  if (buy == null) {
    parts.push(`Executed volume only: at ${istClock(end)} the bot reads who did the trading over ${winWords} (${span}); too little volume known to read it here.`);
  } else {
    const side = buy >= level ? "buy" : 100 - buy >= level ? "sell" : null;
    parts.push(
      `Executed volume only (no SMA cross): at ${istClock(end)} the bot read ${winWords} (${span}): buyers ${Math.round(buy)}% · sellers ${Math.round(
        100 - buy,
      )}%. It needs ${level}% one way${side ? `, so this asks for a ${side}` : ", so no order"}.`,
    );
    if (side) {
      const filledNext = next && markers.some((m) => m.kind === "ENTRY" && m.time >= next.time && m.time < next.time + bar * 60);
      const entered = filledNext || markers.some((m) => m.kind === "ENTRY" && m.time >= end && m.time < end + 90);
      if (entered) parts.push("The entry at the start of the next candle came from it.");
      else if (botNote) parts.push(botNote);
      else if (closeMins < 9 * 60 + 20) parts.push("No order: before 09:20 the bot takes no entries.");
      else if (closeMins >= cutoff) parts.push(`No order: it closed after the entry cut-off (${cutoffText}).`);
      else {
        const reasons: string[] = [];
        if (filters.flow_entry) {
          const ew = filters.flow_entry_window ?? 3;
          const [e0, e1] = flowSpan(end, ew, botBar);
          const eb = flowSplit(points, e0, e1);
          const own = eb == null ? null : side === "buy" ? eb : 100 - eb;
          const need = filters.flow_entry_pct ?? 55;
          reasons.push(
            own == null
              ? `the executed volume entry check (${ew > 0 ? `last ${ew} min` : "same candle"}, ${need}%) had too little volume to read`
              : own < need
                ? `the executed volume entry check said no: ${side === "buy" ? "buyers" : "sellers"} did ${Math.round(own)}% over ${istClock(e0)}–${istClock(
                    e1,
                  )}, needs ${need}%`
                : `the executed volume entry check passed (${Math.round(own)}% over ${istClock(e0)}–${istClock(e1)})`,
          );
        }
        if ((filters.reentry_wait_candles ?? 0) > 0) reasons.push(`it may still be waiting ${filters.reentry_wait_candles} candle(s) after its last exit`);
        if ((filters.max_trades_per_stock ?? 0) > 0) reasons.push(`it may have had its ${filters.max_trades_per_stock} trades today`);
        reasons.push("the stock was not armed then, or the bot was not running");
        parts.push(`No order followed (the bot recorded no decision for this candle): ${reasons.join("; ")}.`);
      }
    } else if (botNote) parts.push(botNote);
  }
  if (buy == null && botNote) parts.push(botNote);
  return parts.join(" ");
}

type GateNote = NonNullable<ChartPayload["gate_notes"]>[number];

/** What the simple order-flow check (order_gate.py) read on this candle, in words: an entry refused / allowed at a
 * signal, or while in a trade why the candle did / did not close it. In a trade with nothing judged on this candle, the
 * latest reading since the entry (the check judges each candle once it has closed). */
function gateWhy(p: { c: Candle; bar: number; notes: GateNote[] | null; filters?: ChartFilters; heldSince: number | null }): string {
  const { c, bar, notes, filters, heldSince } = p;
  const list = notes ?? [];
  const end = c.time + bar * 60;
  const here = list.filter((n) => n.end > c.time && n.end <= end).sort((a, b) => b.end - a.end);
  const say = (n: GateNote) => `Order-flow check at ${istClock(n.end)}: ${n.text}.`;
  if (heldSince != null) {
    const exitOn = Boolean(filters?.og_exit_exec || filters?.og_exit_wait);
    if (!exitOn) return "";
    const exitNote = here.find((n) => n.kind === "exit");
    if (exitNote) {
      return exitNote.ok
        ? `${say(exitNote)} So the order-flow exit did not close the trade on this candle.`
        : say(exitNote);
    }
    const before = list.filter((n) => n.kind === "exit" && n.end > heldSince && n.end <= end).sort((a, b) => b.end - a.end)[0];
    const need = [filters?.og_exit_exec ? `executed ≤ ${filters.og_exit_exec_pct ?? 45}%` : "", filters?.og_exit_wait ? `waiting ≤ ${filters.og_exit_wait_pct ?? 45}%` : ""]
      .filter(Boolean)
      .join(" and ");
    if (before) return `${say(before)} (Judged once each candle closes; it closes the trade only at ${need}.)`;
    return `Order-flow exit: nothing judged yet — it reads each whole candle after the entry once it closes, and closes the trade at ${need}.`;
  }
  const entryNote = here.find((n) => n.kind === "entry");
  return entryNote ? say(entryNote) : "";
}

function whyNoTrade(p: Parameters<typeof baseWhy>[0] & { gateNotes?: GateNote[] | null; trendReads?: TrendRead[] | null }): string {
  const withTrend = (text: string) => {
    // The trend reading the bot made when this candle closed (trend_log.py): score, phase and what it did.
    const c0 = p.rows[p.i];
    if (!c0 || p.forming || !p.trendReads?.length) return text;
    const end0 = c0.time + p.bar * 60;
    const r = p.trendReads.filter((x) => x.ts > c0.time && x.ts <= end0).sort((a, b) => b.ts - a.ts)[0];
    return r ? `${text ? `${text} ` : ""}${trendReadText(r)}` : text;
  };
  return withTrend(whyNoTradeBase(p));
}

function whyNoTradeBase(p: Parameters<typeof baseWhy>[0] & { gateNotes?: GateNote[] | null }): string {
  const base = baseWhy(p);
  const c = p.rows[p.i];
  if (!c || p.forming) return base;
  // Held at this candle? The latest entry before the candle's end with no exit before the candle's start.
  const end = c.time + p.bar * 60;
  const entry = p.markers.filter((m) => m.kind === "ENTRY" && m.time < end).sort((a, b) => b.time - a.time)[0];
  const exit = entry ? p.markers.find((m) => m.kind === "EXIT" && m.trade_ref === entry.trade_ref && m.time >= entry.time) : undefined;
  const held = entry && (!exit || exit.time >= c.time) ? entry.time : null;
  const gate = gateWhy({ c, bar: p.bar, notes: p.gateNotes ?? null, filters: p.filters, heldSince: held });
  if (!gate || base.includes(gate)) return base;
  // A refused cross already quotes the check's words: keep the line short.
  if (held == null && base.includes("order-flow check:")) return base;
  return base ? `${base} ${gate}` : gate;
}

function baseWhy(p: {
  rows: Candle[];
  i: number;
  forming: boolean;
  blocked: BlockedCross[];
  markers: ChartPayload["markers"];
  filters?: ChartFilters;
  bar: number;
  /** The bot's own candle size (the turn entry reads it). */
  botBar: number;
  /** Executed buy / sell per 1-minute candle (the "Executed volume only" entry reads it). */
  flow?: FlowPoint[] | null;
  /** What the bot's executed volume entry decided at each window end (flow_decisions). */
  flowDecisions?: FlowDecision[] | null;
}): string {
  const { rows, i, blocked, markers, filters, bar, botBar } = p;
  const c = rows[i];
  if (!c) return "";
  const t = c.time;
  const end = t + bar * 60;
  const within = (x: number) => x >= t && x < end;
  const reasonWords = (r: string | null | undefined) => (r ? REASON_SHORT[r] ?? r.replace(/_/g, " ").toLowerCase() : "");
  const entryHere = markers.find((m) => m.kind === "ENTRY" && within(m.time));
  const exitHere = markers.find((m) => m.kind === "EXIT" && within(m.time));
  if (entryHere || exitHere) {
    const parts: string[] = [];
    if (entryHere) parts.push(`Entered ${entryHere.direction === "LONG" ? "a buy" : "a short"} on this candle${entryHere.trade_ref ? ` (${entryHere.trade_ref})` : ""}.`);
    if (exitHere) parts.push(`Closed here${exitHere.reason ? `: ${reasonWords(exitHere.reason)}` : ""}.`);
    return parts.join(" ");
  }
  const latestEntry = markers.filter((m) => m.kind === "ENTRY" && m.time < t).sort((a, b) => b.time - a.time)[0];
  if (latestEntry) {
    const exit = markers.find((m) => m.kind === "EXIT" && m.trade_ref === latestEntry.trade_ref && m.time >= latestEntry.time);
    if (!exit || exit.time > t) {
      // Where the slope exits would fire on the next candle, with this candle's numbers (the last closed one
      // while this candle is still forming: a forming candle has no SMA yet).
      const at = p.forming && i > 0 ? i - 1 : i;
      const zone = zoneWords(slopeZones({ rows, i: at, filters, bar, botBar, held: { direction: latestEntry.direction, entryTime: latestEntry.time } }), px);
      return `In a ${latestEntry.direction === "LONG" ? "buy" : "short"} trade since ${istClock(latestEntry.time)}${
        latestEntry.trade_ref ? ` (${latestEntry.trade_ref})` : ""
      }: no new entry on this stock while one is held.${zone ? ` Slope exit: ${zone}.` : ""}`;
    }
  }
  const refused = blocked.find((b) => within(b.time));
  if (refused) return `${refused.direction === "LONG" ? "Buy" : "Sell"} cross here, refused: ${refused.reason}.`;
  if (p.forming) return "This candle is still forming: the bot judges it only when it closes.";
  if (filters?.entry_mode === "COLOUR") return colourWhy(c, rows[i + 1], markers, filters, bar);
  if (filters?.entry_mode === "FLOW") return flowWhy(c, rows[i + 1], markers, filters, bar, botBar, p.flow ?? null, p.flowDecisions ?? null);
  const sideOf = (r?: Candle) => (r && r.sma9 != null && r.sma21 != null ? Math.sign(r.sma9 - r.sma21) : 0);
  const side = sideOf(c);
  const prevSide = sideOf(rows[i - 1]);
  const mins = istMinutes(t);
  const cutoffText = filters?.entry_cutoff_time ?? "15:00";
  const cutoff = hhmmToMinutes(cutoffText) ?? 15 * 60;
  const squareOff = hhmmToMinutes(filters?.square_off_time) ?? 15 * 60 + 15;
  const timing =
    mins < 9 * 60 + 20
      ? "before 09:20 the bot takes no entries"
      : mins >= squareOff
        ? "it is after the square-off"
        : mins >= cutoff
          ? `after the entry cut-off (${cutoffText}) no new trade opens`
          : null;
  if (side !== 0 && prevSide !== 0 && side !== prevSide) {
    const dir = side > 0 ? "buy" : "sell";
    const next = rows[i + 1];
    const filledNext = next && markers.some((m) => m.kind === "ENTRY" && m.time >= next.time && m.time < next.time + bar * 60);
    if (filledNext) return `SMA 9 crossed ${side > 0 ? "above" : "below"} SMA 21 here: a ${dir} signal, filled at the start of the next candle.`;
    if (timing) return `A ${dir} cross here, but ${timing}.`;
    if (filters?.entry_mode && filters.entry_mode !== "SMA") {
      return `A ${dir} cross here, but the entry mode is ${filters.entry_mode === "PATTERN" ? "candle patterns" : filters.entry_mode === "NTH_CANDLE" ? "the second candle" : filters.entry_mode === "FLOW" ? "executed volume only" : "candle colour"}, which does not trade SMA crosses.`;
    }
    if (filters?.use_gap_mode) return `A ${dir} cross here. Gap mode is on, so the cross only arms the trade: the order waits for the SMA gap to reach its entry level.`;
    return `A ${dir} cross here the bot did not take: it was not running, the stock was not armed, or the trade cap / loss limit was already hit.`;
  }
  if (side === 0) return "No SMA reading on this candle yet: the averages need more candles.";
  let since = i;
  while (since > 0 && sideOf(rows[since - 1]) === side) since -= 1;
  const n = i - since + 1;
  const gap = c.sma21 ? ((c.sma9! - c.sma21) / c.sma21) * 100 : 0;
  const hints: string[] = [];
  if (filters?.use_vwap && c.vwap != null) hints.push(`price is ${c.close >= c.vwap ? "above" : "below"} VWAP (buys need above, sells below)`);
  if (filters?.use_rsi && c.rsi14 != null) {
    hints.push(`RSI ${c.rsi14.toFixed(1)} (buys need ${filters.rsi_long_min}–${filters.rsi_long_max}, sells ${filters.rsi_short_min}–${filters.rsi_short_max})`);
  }
  const always = Boolean(filters?.always_in) && !filters?.use_gap_mode && (filters?.entry_mode ?? "SMA") === "SMA";
  const base = always
    ? `Always in a trade: SMA 9 has been ${side > 0 ? "above" : "below"} SMA 21 for ${n} candle${n === 1 ? "" : "s"} (since ${istClock(
        rows[since].time
      )}), so while flat the bot ${side > 0 ? "buys" : "sells"} at once${
        filters?.always_in_reverse ? " (or goes the opposite way of a trade that just closed at a loss)" : ""
      }, if the entry checks agree.`
    : `No signal: SMA 9 has been ${side > 0 ? "above" : "below"} SMA 21 for ${n} candle${n === 1 ? "" : "s"} (since ${istClock(
        rows[since].time
      )}), gap ${gap >= 0 ? "+" : ""}${gap.toFixed(3)}%. The bot enters on a fresh cross${filters?.use_gap_mode ? ", then at the gap entry level" : ""}.`;
  const turnZone = filters?.turn_entry && !timing ? zoneWords(slopeZones({ rows, i: p.forming && i > 0 ? i - 1 : i, filters, bar, botBar, held: null }), px) : "";
  return [base, timing ? `Also, ${timing}.` : null, hints.length ? `${always ? "Entry checks now" : "If it crossed now"}: ${hints.join("; ")}.` : null, turnZone ? `Turn entry: ${turnZone}.` : null]
    .filter(Boolean)
    .join(" ");
}

const NO_MARKERS: ChartPayload["markers"] = [];
const NO_TRADES: TradeRow[] = [];
const BOX_SMALL_KEY = "sma.chart.posbox.small";
const BOX_POS_KEY = "sma.chart.posbox.pos";
const POC_COLOR = "#FACC15";
const VALUE_AREA_COLOR = "#38BDF8";

/** Today's volume profile: a sideways histogram on the right of the price
 * pane, drawn under the candles. Value-area rows are blue, the POC row yellow. */
class VolumeProfileBars implements ISeriesPrimitive<Time> {
  private profile: VolumeProfile | null = null;
  private host: SeriesAttachedParameter<Time> | null = null;
  private readonly views: ISeriesPrimitivePaneView[];

  constructor() {
    this.views = [{ zOrder: () => "bottom", renderer: () => ({ draw: (target) => this.draw(target) }) }];
  }

  attached(param: SeriesAttachedParameter<Time>): void {
    this.host = param;
  }

  detached(): void {
    this.host = null;
  }

  paneViews(): readonly ISeriesPrimitivePaneView[] {
    return this.views;
  }

  set(profile: VolumeProfile | null): void {
    this.profile = profile;
    this.host?.requestUpdate();
  }

  private draw(target: CanvasRenderingTarget2D): void {
    const host = this.host;
    const profile = this.profile;
    if (!host || !profile || profile.rows.length === 0) return;
    const max = Math.max(...profile.rows.map((r) => r.volume));
    if (max <= 0) return;
    target.useBitmapCoordinateSpace(({ context: ctx, bitmapSize, horizontalPixelRatio: hr, verticalPixelRatio: vr }) => {
      // At most a quarter of the pane, so the latest candles stay readable.
      const room = Math.min(bitmapSize.width * 0.25, 220 * hr);
      const right = bitmapSize.width;
      for (const row of profile.rows) {
        if (row.volume <= 0) continue;
        const yTop = host.series.priceToCoordinate(row.high);
        const yBottom = host.series.priceToCoordinate(row.low);
        if (yTop == null || yBottom == null) continue;
        const top = Math.round(Math.min(yTop, yBottom) * vr);
        const height = Math.max(1, Math.round(Math.abs(yBottom - yTop) * vr) - Math.round(vr));
        const width = Math.max(1, Math.round((row.volume / max) * room));
        const isPoc = profile.poc >= row.low && profile.poc <= row.high;
        const inValue = row.low >= profile.val - 1e-9 && row.high <= profile.vah + 1e-9;
        ctx.fillStyle = isPoc
          ? "rgba(250, 204, 21, 0.5)"
          : inValue
            ? "rgba(56, 189, 248, 0.28)"
            : "rgba(148, 163, 184, 0.16)";
        ctx.fillRect(right - width, top, width, height);
      }
    });
  }
}

/** Shaded zones where the next candle's close would fire an SMA 9 slope exit (amber) or a turn
 * entry (green = buys, red = sells): a band from the level to the pane's edge, a dashed line at the
 * level and a label. The nearest exit zone is filled; the others only get their line. */
class ZoneBands implements ISeriesPrimitive<Time> {
  private zones: Zone[] = [];
  private lastClose: number | null = null;
  private host: SeriesAttachedParameter<Time> | null = null;
  private readonly views: ISeriesPrimitivePaneView[];

  constructor() {
    this.views = [{ zOrder: () => "bottom", renderer: () => ({ draw: (target) => this.draw(target) }) }];
  }

  attached(param: SeriesAttachedParameter<Time>): void {
    this.host = param;
  }

  detached(): void {
    this.host = null;
  }

  paneViews(): readonly ISeriesPrimitivePaneView[] {
    return this.views;
  }

  set(zones: Zone[], lastClose: number | null): void {
    this.zones = zones;
    this.lastClose = lastClose;
    this.host?.requestUpdate();
  }

  private draw(target: CanvasRenderingTarget2D): void {
    const host = this.host;
    if (!host || this.zones.length === 0) return;
    target.useBitmapCoordinateSpace(({ context: ctx, bitmapSize, horizontalPixelRatio: hr, verticalPixelRatio: vr }) => {
      let filledExit = false;
      this.zones.forEach((z) => {
        const y = host.series.priceToCoordinate(z.level);
        if (y == null) return;
        const yb = Math.round(y * vr);
        const rgb = z.rule === "entry" ? (z.direction === "LONG" ? "16, 185, 129" : "244, 63, 94") : "245, 158, 11";
        const fill = z.rule === "entry" || !filledExit;
        if (z.rule !== "entry") filledExit = true;
        if (fill) {
          ctx.fillStyle = `rgba(${rgb}, 0.09)`;
          if (z.above) ctx.fillRect(0, 0, bitmapSize.width, Math.max(0, yb));
          else ctx.fillRect(0, yb, bitmapSize.width, Math.max(0, bitmapSize.height - yb));
        }
        ctx.strokeStyle = `rgba(${rgb}, ${fill ? 0.9 : 0.45})`;
        ctx.lineWidth = Math.max(1, Math.round(vr));
        ctx.setLineDash([6 * hr, 4 * hr]);
        ctx.beginPath();
        ctx.moveTo(0, yb + 0.5);
        ctx.lineTo(bitmapSize.width, yb + 0.5);
        ctx.stroke();
        ctx.setLineDash([]);
        const head = z.rule === "entry" ? (z.direction === "LONG" ? "Buy zone" : "Sell zone") : "Exit zone";
        const inside = this.lastClose != null && (z.above ? this.lastClose >= z.level : this.lastClose <= z.level);
        const text = `${head}${inside ? " (price already inside)" : ""} · next close ${z.above ? "≥" : "≤"} ${z.level.toFixed(2)} · ${z.text}`;
        ctx.font = `${Math.round(11 * hr)}px ui-sans-serif, system-ui, sans-serif`;
        ctx.textBaseline = "alphabetic";
        const ty = z.above ? yb - 5 * vr : yb + 14 * vr;
        const w = ctx.measureText(text).width;
        ctx.fillStyle = `rgba(${rgb}, ${fill ? 0.92 : 0.6})`;
        ctx.fillRect(6 * hr, ty - 11 * vr, w + 8 * hr, 15 * vr);
        ctx.fillStyle = "#111827";
        ctx.fillText(text, 10 * hr, ty);
      });
    });
  }
}

function tradeBoxes(
  chart: ChartPayload,
  rows: Candle[],
  symbol: string,
  bar = 1,
  lookup: TradeRow[] = []
): TradeBox[] {
  if (rows.length === 0) return [];
  const first = rows[0].time;
  const last = rows[rows.length - 1].time;
  const times = new Set(rows.map((c) => c.time));
  const snap = (sec: number) => bucketStart(sec, bar);
  const orders = chart.markers.filter((m) => m.kind === "ENTRY" || m.kind === "EXIT");
  const out: TradeBox[] = orders
    .filter((m) => times.has(snap(m.time)) || (m.time >= first && m.time < last + bar * 60))
    .map((m): TradeBox => {
      const n = refNumber(m.trade_ref);
      const entry = m.kind === "ENTRY";
      const net = m.open ? null : entryResult(m, lookup, symbol, snap);
      const letter = entry ? (m.direction === "LONG" ? "B" : "S") : "X";
      return {
        time: snap(m.time),
        price: m.price,
        kind: entry ? "ENTRY" : "EXIT",
        direction: m.direction,
        text: n ? `${letter} ${n}` : letter,
        color: resultColor(net),
        tip: tradeTip(m, orders, rows, lookup, symbol, snap, rows[rows.length - 1]?.close ?? null),
      };
    });
  return out.sort((a, b) => a.time - b.time);
}

/** SMA fast vs slow gap % on the candle at `sec`, or null before the SMAs exist. */
function gapAt(rows: Candle[], sec: number | null, snap: (sec: number) => number): number | null {
  if (sec == null) return null;
  const t = snap(sec);
  const row = rows.find((c) => c.time === t);
  if (!row || row.sma9 == null || row.sma21 == null || !row.sma21) return null;
  return ((row.sma9 - row.sma21) / row.sma21) * 100;
}

/** The trade behind one entry or exit label: its other half, the blotter row, and the SMA gap at each end. */
function tradeTip(
  m: ChartPayload["markers"][number],
  orders: ChartPayload["markers"],
  rows: Candle[],
  lookup: TradeRow[],
  symbol: string,
  snap: (sec: number) => number,
  lastPrice: number | null
): TradeTip {
  const entry = m.kind === "ENTRY";
  const other = m.trade_ref
    ? orders.find((o) => o !== m && o.trade_ref === m.trade_ref && o.kind === (entry ? "EXIT" : "ENTRY"))
    : undefined;
  const en = entry ? m : other;
  const ex = entry ? other : m;
  const row =
    lookup.find((t) => m.trade_ref && t.trade_ref === m.trade_ref && t.symbol.toUpperCase() === symbol) ??
    (en
      ? lookup.find((t) => {
          if (t.symbol.toUpperCase() !== symbol || t.direction !== en.direction) return false;
          if (Math.abs(t.entry_price - en.price) > 1e-6) return false;
          const when = t.entry_time ? parseClock(t.entry_time) : null;
          return !!when && snap(Math.floor(when.getTime() / 1000)) === snap(en.time);
        })
      : undefined);
  const clock = (text: string | null | undefined) => {
    const when = text ? parseClock(text) : null;
    return when ? Math.floor(when.getTime() / 1000) : null;
  };
  const entryPrice = en?.price ?? row?.entry_price ?? null;
  const entryTime = en?.time ?? clock(row?.entry_time);
  const exitPrice = ex?.price ?? row?.exit_price ?? null;
  const exitTime = ex?.time ?? clock(row?.exit_time);
  const open = Boolean(m.open) || (exitPrice == null && (row == null || row.exit_time == null));
  const mark = open ? row?.market_price ?? lastPrice : exitPrice;
  const points =
    entryPrice != null && mark != null ? (m.direction === "SHORT" ? entryPrice - mark : mark - entryPrice) : null;
  const qty = row?.qty ?? m.qty ?? other?.qty ?? null;
  // Charges are booked at the exit, so an open trade has no net P&L yet.
  const net = open ? null : row?.net_pnl ?? ex?.net_pnl ?? en?.net_pnl ?? null;
  const byPoints = points != null && qty ? points * qty : null;
  return {
    ref: m.trade_ref ?? row?.trade_ref ?? null,
    direction: m.direction,
    flipped: Boolean(row?.flipped ?? m.flipped),
    qty,
    entryPrice,
    entryTime,
    exitPrice: open ? null : exitPrice,
    exitTime: open ? null : exitTime,
    reason: ex?.reason ?? row?.exit_reason ?? null,
    entryReason: entryReasonShort(row?.entry_reason ?? m.entry_reason ?? other?.entry_reason),
    open,
    points,
    gross: open ? row?.mark_pnl ?? byPoints : row?.gross_pnl ?? m.gross_pnl ?? other?.gross_pnl ?? byPoints,
    charges: open ? null : row?.brokerage_and_taxes ?? m.charges ?? other?.charges ?? null,
    net,
    gapEntry: gapAt(rows, entryTime, snap),
    entryFlow: row?.entry_flow ?? null,
    exitFlow: open ? null : row?.exit_flow ?? null,
    gapExit: open ? gapAt(rows, rows[rows.length - 1]?.time ?? null, snap) : gapAt(rows, exitTime, snap),
  };
}

/** Chart canvas colours per page theme (the canvas cannot read CSS). */
const CHART_LOOK = {
  dark: { background: "#131722", text: "#b2b5be", grid: "#1f2430", edge: "#2a2e39", cross: "#758696", tag: "#363a45" },
  light: { background: "#ffffff", text: "#434651", grid: "#f0f3fa", edge: "#e0e3eb", cross: "#9598a1", tag: "#131722" },
} as const;

function pageTheme(): "dark" | "light" {
  if (typeof document === "undefined") return "dark";
  return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
}

/** The page theme, following the switch on <html data-theme> as it changes. */
function usePageTheme(): "dark" | "light" {
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  useEffect(() => {
    setTheme(pageTheme());
    const watch = new MutationObserver(() => setTheme(pageTheme()));
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => watch.disconnect();
  }, []);
  return theme;
}

/** The third (medium) SMA line in three-line mode. */
const MID_LINE_COLOR = "#F59E0B";

type SmaHover = { sma9: number | null; sma21: number | null; smaMid?: number | null };

function latestSma(rows: Candle[]): SmaHover {
  let sma9: number | null = null;
  let sma21: number | null = null;
  let smaMid: number | null = null;
  for (let i = rows.length - 1; i >= 0; i -= 1) {
    if (sma9 == null && rows[i].sma9 != null) sma9 = rows[i].sma9;
    if (sma21 == null && rows[i].sma21 != null) sma21 = rows[i].sma21;
    if (smaMid == null && rows[i].smaMid != null) smaMid = rows[i].smaMid ?? null;
    if (sma9 != null && sma21 != null) break;
  }
  return { sma9, sma21, smaMid };
}

function istClock(time: unknown): string {
  const sec = typeof time === "number" ? time : 0;
  if (!sec) return "";
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(sec * 1000));
}

function istStamp(time: unknown): string {
  const sec = typeof time === "number" ? time : 0;
  if (!sec) return "";
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(sec * 1000));
}

function istDay(time: unknown): string {
  const sec = typeof time === "number" ? time : 0;
  if (!sec) return "";
  return new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" }).format(
    new Date(sec * 1000)
  );
}

/** IST wall clock as the value a datetime-local input takes: YYYY-MM-DDTHH:MM. */
function istInput(date: Date): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "00";
  return `${get("year")}-${get("month")}-${get("day")}T${get("hour")}:${get("minute")}`;
}

/** From = 09:15 IST `daysBack` calendar days ago, To = now. */
function presetRange(daysBack: number): { from: string; to: string } {
  const now = new Date();
  const day = istInput(new Date(now.getTime() - daysBack * 86_400_000)).slice(0, 10);
  return { from: `${day}T09:15`, to: istInput(now) };
}

const MAX_RANGE_DAYS = 30;

function rangeProblem(from: string, to: string): string | null {
  if (!from || !to) return "Pick both From and To.";
  const a = Date.parse(`${from}:00+05:30`);
  const b = Date.parse(`${to}:00+05:30`);
  if (Number.isNaN(a) || Number.isNaN(b)) return "Pick both From and To.";
  if (a >= b) return "From must be before To.";
  if (b - a > MAX_RANGE_DAYS * 86_400_000) return `Pick ${MAX_RANGE_DAYS} days or less.`;
  return null;
}

function rangeLabel(from: string, to: string): string {
  const show = (v: string) => istStamp(Math.floor(Date.parse(`${v.replace(" ", "T")}:00+05:30`) / 1000));
  return `${show(from)} → ${show(to)} IST`;
}

function lineValue(row: unknown): number | null {
  if (row && typeof row === "object" && "value" in row && typeof row.value === "number") return row.value;
  return null;
}

function entryLook(gross: number | null): { title: string; color: string } {
  // The line stays (colour = open P&L sign); its text is left off the chart.
  if (gross == null) return { title: "", color: "#94a3b8" };
  return {
    title: "",
    color: gross >= 0 ? "#26A69A" : "#EF5350",
  };
}

/** ₹ the open position makes (+) or loses (−) if it closes at `level`. */
function pnlAt(direction: "LONG" | "SHORT", entry: number, qty: number, level: number): number {
  return (direction === "LONG" ? level - entry : entry - level) * qty;
}

function signedInr(value: number): string {
  return `${value >= 0 ? "+" : "−"}${inr(Math.abs(value))}`;
}

function livePnl(state: SmaState | null): { gross: number; pct: number; points: number } | null {
  const pos = state?.position;
  if (!pos || !state || state.ltp <= 0 || pos.entry_price <= 0) return null;
  const points = pos.direction === "LONG" ? state.ltp - pos.entry_price : pos.entry_price - state.ltp;
  return {
    points,
    gross: points * pos.qty,
    pct: (points / pos.entry_price) * 100,
  };
}

export function StrategyChart({ chart: liveChart, state, trades: liveTrades = NO_TRADES, allTrades: liveAllTrades, closing, onClose, onReverse, onLiveBars, pin, onHoldChange, startFull = false, exitHref, cell }: Props) {
  const rootRef = useRef<HTMLDivElement>(null);
  const apiRef = useRef<IChartApi | null>(null);
  const candleRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const profileBarsRef = useRef<VolumeProfileBars | null>(null);
  const zoneBandsRef = useRef<ZoneBands | null>(null);
  const tradeBoxesRef = useRef<TradeBoxes | null>(null);
  const theme = usePageTheme();
  useEffect(() => {
    const look = CHART_LOOK[theme];
    apiRef.current?.applyOptions({
      layout: { background: { type: ColorType.Solid, color: look.background }, textColor: look.text },
      grid: { vertLines: { color: look.grid }, horzLines: { color: look.grid } },
      rightPriceScale: { borderColor: look.edge },
      timeScale: { borderColor: look.edge },
      crosshair: {
        vertLine: { color: look.cross, labelBackgroundColor: look.tag },
        horzLine: { color: look.cross, labelBackgroundColor: look.tag },
      },
    });
  }, [theme]);
  const profileLines = useRef<IPriceLine[]>([]);
  const smaFastRef = useRef<ISeriesApi<"Line"> | null>(null);
  // The third (medium) SMA in three-line mode (sma_medium set): drawn only while the chart rows carry it.
  const smaMidRef = useRef<ISeriesApi<"Line"> | null>(null);
  const smaSlowRef = useRef<ISeriesApi<"Line"> | null>(null);
  const atrRef = useRef<ISeriesApi<"Line"> | null>(null);
  const drillSmaRef = useRef<ISeriesApi<"Line"> | null>(null);
  const vwapRef = useRef<ISeriesApi<"Line"> | null>(null);
  const rsiRef = useRef<ISeriesApi<"Line"> | null>(null);
  // Cumulative delta strip (cum_delta.py), worked out in the browser from the candles' volume.
  const cvdRef = useRef<ISeriesApi<"Line"> | null>(null);
  // ADX 14 and MACD (line, signal, histogram), each on its own strip under the candles.
  const adxRef = useRef<ISeriesApi<"Line"> | null>(null);
  const adxBarsRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const adxLevel = useRef<IPriceLine | null>(null);
  const macdRefs = useRef<{ line: ISeriesApi<"Line">; signal: ISeriesApi<"Line">; hist: ISeriesApi<"Histogram"> } | null>(null);
  const bbRefs = useRef<ISeriesApi<"Line">[]>([]);
  // EMA cross lines (ema_filter.py): fast, slow. Drawn only while the EMA check or exit is on.
  const emaRefs = useRef<ISeriesApi<"Line">[]>([]);
  // Supertrend (supertrend.py): up run (green), down run (red). Drawn only while its check or exit is on.
  const stRefs = useRef<ISeriesApi<"Line">[]>([]);
  const slopeRef = useRef<ISeriesApi<"Histogram"> | null>(null);
  const slopeLines = useRef<IPriceLine[]>([]);
  const rsiBands = useRef<IPriceLine[]>([]);
  const pressureRef = useRef<ISeriesApi<"Line"> | null>(null);
  const pressureLines = useRef<[ISeriesApi<"Line">, IPriceLine][]>([]);
  // Executed buy % (estimated, trade_flow.py), on the buyers / sellers strip.
  const flowRef = useRef<ISeriesApi<"Line"> | null>(null);
  // The mirrors on the same strip: sellers waiting (100 − buyers waiting) and sellers executed (100 − buyers executed).
  const pressureSellRef = useRef<ISeriesApi<"Line"> | null>(null);
  const flowSellRef = useRef<ISeriesApi<"Line"> | null>(null);
  const slLine = useRef<IPriceLine | null>(null);
  const entryLine = useRef<IPriceLine | null>(null);
  const targetLine = useRef<IPriceLine | null>(null);
  // The trailing stop's next step (dotted): the price at which the stop moves again.
  const trailLine = useRef<IPriceLine | null>(null);
  // Each stop / target line glides to its new level (about 450 ms) instead of jumping, like a broker's TSL bracket.
  const glides = useRef(new Map<object, { shown: number; raf: number }>());
  const pivotLines = useRef<IPriceLine[]>([]);
  const pnlGrossRef = useRef<number | null>(null);
  // Entry, stop and target of the open position, kept in view by autoscale.
  const levelsRef = useRef<number[]>([]);
  const stopOn = state?.position ? state.position.stop_active !== false : state?.stop_enabled !== false;
  const [hover, setHover] = useState<SmaHover | null>(null);
  const [hoverOhlc, setHoverOhlc] = useState<Ohlc | null>(null);
  const [tradeTipAt, setTradeTipAt] = useState<{ box: TradeBox; x: number; y: number } | null>(null);
  const rowsRef = useRef<Candle[]>([]);
  const sectionRef = useRef<HTMLElement>(null);
  // Hide the chart (header stays) and the open-position box's place and size.
  const [chartHidden, setChartHidden] = useState(false);
  // The candles as a table under the chart (sort, filter, columns, CSV / PDF).
  const [showTable, setShowTable] = useState(false);
  // The SMA 9 slope strip under the candles (always on while the slope exit is).
  const [showSlope, setShowSlope] = useState(false);
  // The legend and the reading lines (OHLC, "why no trade", last skipped cross) can be hidden to save room,
  // and the chart's head (toolbar, legend, readings) can be frozen at the top while the page scrolls.
  const [detailsHidden, setDetailsHidden] = useState(false);
  const [headPinned, setHeadPinned] = usePinned("chart-head", false);
  // Which lines show and how they look (Groww-style indicator settings), kept in this browser.
  const [look, setLook, resetLook] = useChartStyle();
  const [showLook, setShowLook] = useState(false);
  const [showNews, setShowNews] = useState(false);
  const [boxSmall, setBoxSmall] = useState(cell != null);
  const [boxPos, setBoxPos] = useState<{ x: number; y: number } | null>(null);
  const boxDrag = useRef<{ dx: number; dy: number } | null>(null);
  const plotRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const inCell = cell != null;
  useEffect(() => {
    if (inCell) return; // one of many charts: it starts plain, whatever the single chart hides or shows
    try {
      if (localStorage.getItem(CHART_HIDDEN_KEY) === "1") setChartHidden(true);
      if (localStorage.getItem(TABLE_KEY) === "1") setShowTable(true);
      if (localStorage.getItem(SLOPE_KEY) === "1") setShowSlope(true);
      if (localStorage.getItem(DETAILS_KEY) === "0") setDetailsHidden(true);
      const small = localStorage.getItem(BOX_SMALL_KEY);
      // Phones start with the compact box so it does not cover the candles.
      setBoxSmall(small == null ? window.matchMedia("(max-width: 639px)").matches : small === "1");
      const saved = JSON.parse(localStorage.getItem(BOX_POS_KEY) || "null");
      if (saved && Number.isFinite(saved.x) && Number.isFinite(saved.y)) setBoxPos(saved);
    } catch {
      /* private mode */
    }
  }, [inCell]);
  const remember = (key: string, value: string) => {
    if (inCell) return;
    try {
      localStorage.setItem(key, value);
    } catch {
      /* private mode */
    }
  };
  const toggleChart = () => {
    setChartHidden((on) => {
      remember(CHART_HIDDEN_KEY, on ? "0" : "1");
      return !on;
    });
  };
  const toggleDetails = () => {
    setDetailsHidden((on) => {
      remember(DETAILS_KEY, on ? "1" : "0");
      return !on;
    });
  };
  const toggleSlope = () => {
    setShowSlope((on) => {
      remember(SLOPE_KEY, on ? "0" : "1");
      return !on;
    });
  };
  const toggleTable = () => {
    setShowTable((on) => {
      remember(TABLE_KEY, on ? "0" : "1");
      return !on;
    });
  };
  const toggleBox = () => {
    setBoxSmall((on) => {
      remember(BOX_SMALL_KEY, on ? "0" : "1");
      return !on;
    });
  };
  /** Keep the box inside the chart, so a resize or rotate never loses it. */
  const clampBox = (x: number, y: number) => {
    const plot = plotRef.current?.getBoundingClientRect();
    const box = boxRef.current?.getBoundingClientRect();
    if (!plot || !box) return { x, y };
    return {
      x: Math.min(Math.max(0, x), Math.max(0, plot.width - box.width)),
      y: Math.min(Math.max(0, y), Math.max(0, plot.height - box.height)),
    };
  };
  const startBoxDrag = (e: ReactPointerEvent) => {
    const plot = plotRef.current?.getBoundingClientRect();
    const box = boxRef.current?.getBoundingClientRect();
    if (!plot || !box) return;
    e.preventDefault();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    boxDrag.current = { dx: e.clientX - box.left, dy: e.clientY - box.top };
  };
  const moveBox = (e: ReactPointerEvent) => {
    const drag = boxDrag.current;
    const plot = plotRef.current?.getBoundingClientRect();
    if (!drag || !plot) return;
    setBoxPos(clampBox(e.clientX - plot.left - drag.dx, e.clientY - plot.top - drag.dy));
  };
  const endBoxDrag = () => {
    if (!boxDrag.current) return;
    boxDrag.current = null;
    setBoxPos((pos) => {
      if (pos) remember(BOX_POS_KEY, JSON.stringify(pos));
      return pos;
    });
  };
  const [full, setFull] = useState(startFull);
  // Phones: the toolbar folds to one row in full screen; "Tools" opens the rest.
  const [toolsOpen, setToolsOpen] = useState(false);
  // 0 = nothing picked yet: the chart opens on the bot's own candle.
  const [pickedBar, setBar] = useState<number>(cell?.bar ?? 0);
  const cellBar = cell?.bar;
  useEffect(() => {
    if (cellBar != null) setBar(cellBar);
  }, [cellBar]);
  // The size of the candles in the payload, and the bot's own candle. Live candles
  // come at the bot's size and bigger sizes are merged from them here; a smaller size
  // (1 or 3 minutes for a 5-minute bot) or one the bot's candle does not divide into
  // is asked of the server, which draws it from the 1-minute tape.
  const liveSource = Math.max(1, Number(liveChart?.candle_minutes) || 1);
  const botCandle = Math.max(1, Number(state?.candle_minutes) || liveSource);
  const barChoices: number[] = Array.from(new Set<number>([...BAR_MINUTES, botCandle])).sort((a, b) => a - b);
  const bar: number = barChoices.includes(pickedBar) ? pickedBar : botCandle;
  // "Hide what came after" (lib/chartCut.ts, display only): the start of the last candle shown; everything later
  // (candles, lines, markers, readings, the trades' exits) is cut, so a finished day reads as the bot saw it then.
  const [cutAt, setCutAt] = useState<number | null>(null);
  const [cutPick, setCutPick] = useState(false);
  const cutPickRef = useRef(false);
  cutPickRef.current = cutPick;
  const cutEnd = cutAt == null ? null : cutAt + bar * 60;
  const chart = useMemo(() => cutChart(liveChart, cutEnd), [liveChart, cutEnd]);
  const trades = useMemo(() => cutTrades(liveTrades, cutEnd), [liveTrades, cutEnd]);
  const allTrades = useMemo(() => (liveAllTrades ? cutTrades(liveAllTrades, cutEnd) : undefined), [liveAllTrades, cutEnd]);
  const serverInterval = bar !== botCandle && !(bar > botCandle && bar % botCandle === 0) ? bar : null;
  const measureLineRef = useRef<ISeriesApi<"Line"> | null>(null);
  const [measuring, setMeasuring] = useState(false);
  const measuringRef = useRef(false);
  measuringRef.current = measuring;
  const [snapClose, setSnapClose] = useState(false);
  const snapCloseRef = useRef(false);
  snapCloseRef.current = snapClose;
  const [measure, setMeasure] = useState<Measure>(NO_MEASURE);
  useEffect(() => {
    if (inCell) return;
    try {
      const saved = Number(localStorage.getItem(BAR_KEY));
      if ((BAR_MINUTES as readonly number[]).includes(saved)) setBar(saved);
    } catch {
      /* private mode */
    }
  }, [inCell]);
  useEffect(() => {
    onLiveBars?.(liveBarsFor(bar), serverInterval);
  }, [bar, serverInterval, onLiveBars]);
  const symbol = (state?.symbol ?? "").toUpperCase();
  // "Hold view": new candles keep coming, but the zoom and scroll stay where
  // the user left them (a replay otherwise drags the chart along every bar).
  const [hold, setHold] = useState(false);
  const holdRef = useRef(false);
  holdRef.current = hold;
  // The stock / candle size / range the screen was last fitted to once its candles had loaded. A chart (a replay's
  // above all) often opens before its candles arrive: the fit then ran on an empty chart and the candles came in
  // later at the default width, squeezed against the right edge with empty space to the left.
  const fittedFor = useRef("");
  const [range, setRange] = useState(() => presetRange(0));
  const [pastRaw, setPast] = useState<(ChartPayload & { symbol: string; from: string; to: string; interval?: number }) | null>(null);
  const past = useMemo(() => cutChart(pastRaw, cutEnd), [pastRaw, cutEnd]);
  const [loadingPast, setLoadingPast] = useState(false);
  const [pastError, setPastError] = useState<string | null>(null);
  const pastSeq = useRef(0);
  // A different chart stock leaves the past view; its candles belong to the old stock.
  // A blank symbol (the page reloading its state) is not a change of stock.
  const pastSymbolRef = useRef<string | null>(null);
  // Set when a replay pins the chart: the page then reloads its live state, and
  // that first symbol it reports is not the user picking another stock.
  const pinHoldRef = useRef(false);
  useEffect(() => {
    if (!symbol || pastSymbolRef.current === symbol) return;
    if (pinHoldRef.current) {
      pinHoldRef.current = false;
      return;
    }
    pastSymbolRef.current = null;
    pastSeq.current += 1;
    setPast(null);
    setPastError(null);
    setLoadingPast(false);
  }, [symbol]);
  const view = past ?? chart;
  // The uncut candle starts at the size on screen, for the cut's step buttons; another stock, size or range ends the cut.
  const cutTimes = useMemo(() => {
    const raw = pastRaw ?? liveChart;
    if (!raw) return [];
    return Array.from(new Set(sessionCandles(raw.candles).map((c) => bucketStart(c.time, bar)))).sort((a, b) => a - b);
  }, [pastRaw, liveChart, bar]);
  useEffect(() => {
    setCutAt(null);
    setCutPick(false);
  }, [symbol, bar, pastRaw?.symbol, pastRaw?.from, pastRaw?.to]);
  const cutStep = (by: number) => {
    if (!cutTimes.length) return;
    const at = cutAt == null ? cutTimes.length - 1 : cutTimes.findIndex((t) => t >= cutAt);
    const next = (at < 0 ? cutTimes.length - 1 : at) + by;
    if (next >= cutTimes.length - 1 && by > 0) setCutAt(null); // the last candle: nothing left to hide
    else setCutAt(cutTimes[Math.max(0, Math.min(cutTimes.length - 1, next))]);
  };
  // Stop on the last candle that closed before an order, so the order itself is the next thing revealed.
  const cutBeforeOrder = (order: ChartPayload["markers"][number] | null) => {
    if (!order) return;
    const before = cutTimes.filter((t) => t + bar * 60 <= order.time);
    setCutAt(before.length ? before[before.length - 1] : cutTimes[0] ?? null);
  };
  const cutNextOrder = orderAfter(pastRaw ?? liveChart, cutEnd);
  const cutPrevOrder = orderBefore(pastRaw ?? liveChart, cutAt == null ? null : cutAt);

  // Candles as drawn: live bars (the bot's candle interval, 1 minute by
  // default) merged into the chosen size, or the past range Groww already built
  // at that size. A size the live candles cannot make shows them as they are.
  const baseRows = useMemo(() => {
    if (!view) return [];
    const base = sessionCandles(view.candles);
    const source = past ? past.interval ?? 1 : liveSource;
    if (bar === source) return base;
    if (bar > source && bar % source === 0) return withIndicators(resampleCandles(base, bar), !past);
    return base;
  }, [view, past, bar]);
  // Drill-down (ChartDrill.tsx): the clicked candle (and the one before) drawn as smaller candles; the rest unchanged.
  const [drill, setDrill] = useState<Drill | null>(null);
  const [drillAsk, setDrillAsk] = useState<DrillAskAt | null>(null);
  const [drillBefore, setDrillBefore] = useState(true);
  const [drillLoading, setDrillLoading] = useState(false);
  const [drillError, setDrillError] = useState<string | null>(null);
  const [drillOn, setDrillOn] = useState(cell == null);
  const drillOnRef = useRef(true);
  drillOnRef.current = drillOn && drillSizes(bar).length > 0;
  const drillSeq = useRef(0);
  useEffect(() => {
    if (inCell) return;
    try {
      if (localStorage.getItem(DRILL_KEY) === "off") setDrillOn(false);
    } catch {
      /* private mode */
    }
  }, [inCell]);
  const clearDrill = useCallback(() => {
    drillSeq.current += 1;
    setDrill(null);
    setDrillAsk(null);
    setDrillError(null);
    setDrillLoading(false);
  }, []);
  // Another stock, candle size or range: the drilled candles belong to the old view.
  useEffect(() => {
    clearDrill();
  }, [symbol, bar, past?.from, past?.to, clearDrill]);
  const rows = useMemo(() => mergeDrill(baseRows, drill, bar), [baseRows, drill, bar]);
  rowsRef.current = rows;
  const snapToBar = useCallback((sec: number) => bucketStart(sec, bar), [bar]);
  // The bot-size candle a clicked time belongs to (null when it is not on screen), read by the chart's click handler.
  const drillStartRef = useRef<(sec: number) => number | null>(() => null);
  drillStartRef.current = (sec: number) => {
    const start = bucketStart(sec, bar);
    return baseRows.some((c) => c.time === start) ? start : null;
  };
  const pickDrill = async (size: number) => {
    const at = drillAsk;
    setDrillAsk(null);
    if (!at) return;
    const starts = drillBefore && baseRows.some((c) => c.time === at.time - bar * 60) ? [at.time - bar * 60, at.time] : [at.time];
    const seq = (drillSeq.current += 1);
    setDrillLoading(true);
    setDrillError(null);
    setDrill({ starts, size, bar, rows: [] });
    try {
      let minute: Candle[];
      if (past) {
        // Enough earlier minutes for SMA 21 and ATR 14 of the smaller size.
        const from = istInput(new Date((starts[0] - 40 * size * 60) * 1000));
        const to = istInput(new Date((at.time + bar * 60) * 1000));
        const got = await smaApi.history(past.symbol || symbol, from, to, 1, pastRunRef.current);
        minute = got.candles;
      } else {
        const got = await smaApi.chart(2500, symbol || null, 1);
        minute = got.candles;
      }
      if (seq !== drillSeq.current) return;
      const built = withSlopes(withIndicators(resampleCandles(sessionCandles(minute), size), false));
      const end = at.time + bar * 60;
      setDrill({ starts, size, bar, rows: built.filter((r) => r.time >= starts[0] && r.time < end) });
    } catch (e) {
      if (seq !== drillSeq.current) return;
      setDrillError(e instanceof Error ? e.message : String(e));
    } finally {
      if (seq === drillSeq.current) setDrillLoading(false);
    }
  };
  const toggleDrillOn = () => {
    setDrillOn((on) => {
      remember(DRILL_KEY, on ? "off" : "on");
      if (on) setDrillAsk(null);
      return !on;
    });
  };

  // Volume profile of the latest session on screen, from the candles as sent
  // (1-minute live; the chosen size on a past range).
  const [showProfile, setShowProfile] = useState(cell == null);
  useEffect(() => {
    if (inCell) return;
    try {
      if (localStorage.getItem(PROFILE_KEY) === "off") setShowProfile(false);
    } catch {
      /* private mode */
    }
  }, [inCell]);
  const toggleProfile = () => {
    setShowProfile((on) => {
      remember(PROFILE_KEY, on ? "off" : "on");
      return !on;
    });
  };
  const profile = useMemo(
    () => (showProfile && view ? volumeProfile(sessionCandles(view.candles)) : null),
    [view, showProfile]
  );
  useEffect(() => {
    profileBarsRef.current?.set(profile);
    const series = candleRef.current;
    if (!series) return;
    for (const line of profileLines.current) series.removePriceLine(line);
    profileLines.current = [];
    if (!profile) return;
    // Lines only, no labels: the POC and value-area figures are in the header.
    const line = (price: number, color: string, style: LineStyle) =>
      series.createPriceLine({ price, color, lineWidth: 1, lineStyle: style, axisLabelVisible: false, title: "" });
    profileLines.current = [
      line(profile.poc, POC_COLOR, LineStyle.Solid),
      line(profile.vah, VALUE_AREA_COLOR, LineStyle.Dotted),
      line(profile.val, VALUE_AREA_COLOR, LineStyle.Dotted),
    ];
  }, [profile]);

  // The replay run whose trades the past view marks; null = the default book.
  const pastRunRef = useRef<number | null>(null);
  const loadPast = (
    next: { from: string; to: string },
    size: number = bar,
    runId: number | null = null,
    stock: string = symbol
  ) => {
    pastRunRef.current = runId;
    setRange(next);
    const problem = rangeProblem(next.from, next.to);
    if (problem) {
      setPastError(problem);
      return;
    }
    if (!stock) {
      setPastError("Pick a stock first.");
      return;
    }
    const seq = ++pastSeq.current;
    setLoadingPast(true);
    setPastError(null);
    smaApi
      .history(stock, next.from, next.to, size, runId)
      .then((payload) => {
        if (seq !== pastSeq.current) return;
        if (payload.candles.length === 0) {
          setPastError("Groww has no candles in that range. Markets may have been closed.");
          return;
        }
        pastSymbolRef.current = stock.toUpperCase();
        setPast(payload);
      })
      .catch((err: unknown) => {
        if (seq !== pastSeq.current) return;
        setPastError(err instanceof Error ? err.message : "Past candles did not load.");
      })
      .finally(() => {
        if (seq === pastSeq.current) setLoadingPast(false);
      });
  };
  // Candle times change with the size, range or stock, so an old measurement no longer fits.
  useEffect(() => {
    setMeasure(NO_MEASURE);
  }, [bar, pastRaw, symbol]);
  useEffect(() => {
    const line = measureLineRef.current;
    if (!line) return;
    const pts = [measure.a, measure.b].filter((p): p is MeasurePoint => p != null);
    const byTime = new Map(pts.map((p) => [p.time, p]));
    const data = Array.from(byTime.values()).sort((x, y) => x.time - y.time);
    const up = measure.a && measure.b ? measure.b.price >= measure.a.price : true;
    line.applyOptions({ color: up ? "#34D399" : "#FB7185" });
    line.setData(data.map((p) => ({ time: p.time as never, value: p.price })));
  }, [measure]);
  useEffect(() => {
    if (!measuring) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMeasure(NO_MEASURE);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [measuring]);
  useEffect(() => {
    const series = drillSmaRef.current;
    if (!series) return;
    const points = (drill?.rows ?? []).filter((r) => r.sma9 != null).map((r) => ({ time: r.time as never, value: r.sma9 as number }));
    series.setData(points);
  }, [drill]);
  const toggleMeasure = () => {
    setMeasuring((on) => !on);
    setMeasure(NO_MEASURE);
  };

  const pickBar = (next: number) => {
    setBar(next);
    cell?.onBar(next);
    remember(BAR_KEY, String(next));
    if (past) loadPast({ from: past.from.replace(" ", "T"), to: past.to.replace(" ", "T") }, next, pastRunRef.current);
  };

  const toggleFull = () => {
    if (full && exitHref) {
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      window.location.href = exitHref;
      return;
    }
    if (full) {
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      setFull(false);
      return;
    }
    setFull(true);
    // Phones without the Fullscreen API still get the chart filling the window.
    sectionRef.current?.requestFullscreen?.().catch(() => {});
  };
  useEffect(() => {
    if (!full) return;
    // The page behind a full-window chart must not scroll (iOS scrolls the body under a fixed layer).
    const root = document.documentElement;
    const before = root.style.overflow;
    root.style.overflow = "hidden";
    const onChange = () => {
      if (!document.fullscreenElement && !startFull) setFull(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !startFull) setFull(false);
    };
    document.addEventListener("fullscreenchange", onChange);
    document.addEventListener("keydown", onKey);
    return () => {
      root.style.overflow = before;
      document.removeEventListener("fullscreenchange", onChange);
      document.removeEventListener("keydown", onKey);
    };
  }, [full, startFull]);
  // Normal view sized like full screen (owner's request): the candles fill the window below the toolbar instead of a
  // fixed 460-560 px box whose date axis and volume strip ran past the bottom of the screen. A chart near the top of
  // the page fits from where it stands (no scroll); one further down fits once scrolled to its own toolbar.
  const [fitH, setFitH] = useState<number | null>(null);
  useEffect(() => {
    if (full || inCell) return;
    const fit = () => {
      const plot = plotRef.current;
      const sec = sectionRef.current;
      if (!plot || !sec) return;
      const vh = window.visualViewport?.height ?? window.innerHeight;
      const plotTop = plot.getBoundingClientRect().top + window.scrollY;
      const inSection = plot.getBoundingClientRect().top - sec.getBoundingClientRect().top;
      // A toolbar taller than 40% of the screen (phones) scrolls away: the chart then fills the screen on its own.
      const above = plotTop < vh * 0.6 ? plotTop : inSection < vh * 0.4 ? inSection : 0;
      const min = Math.max(300, Math.round(vh * 0.5));
      const next = Math.max(min, Math.round(vh - above - 12));
      setFitH((h) => (h != null && Math.abs(h - next) < 4 ? h : next));
    };
    fit();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(fit) : null;
    const head = sectionRef.current?.firstElementChild;
    if (ro && head) ro.observe(head);
    window.addEventListener("resize", fit);
    window.addEventListener("orientationchange", fit);
    return () => {
      ro?.disconnect();
      window.removeEventListener("resize", fit);
      window.removeEventListener("orientationchange", fit);
    };
  }, [full, inCell, measuring, chartHidden]);
  // The chart redraws to its new box when the layout switches (the ResizeObserver catches most cases; this covers
  // a phone rotating while the box keeps its CSS size for a frame).
  useEffect(() => {
    const fit = () => {
      if (rootRef.current) apiRef.current?.applyOptions({ width: rootRef.current.clientWidth, height: rootRef.current.clientHeight });
    };
    const id = requestAnimationFrame(fit);
    window.addEventListener("orientationchange", fit);
    return () => {
      cancelAnimationFrame(id);
      window.removeEventListener("orientationchange", fit);
    };
  }, [full, toolsOpen]);

  const backToLive = () => {
    pastSeq.current += 1;
    pastRunRef.current = null;
    pastSymbolRef.current = null;
    setPast(null);
    setPastError(null);
    setLoadingPast(false);
  };

  // A replay that ends (finished, stopped, or gone after a server restart)
  // leaves the chart on the day it was playing, not today. A new replay
  // shows its own chart again.
  const pinSeq = pin?.seq;
  useEffect(() => {
    if (pinSeq == null || !pin) return;
    if (pin.date && (pin.symbol || symbol)) {
      pinHoldRef.current = true;
      // An MCX day runs into the evening (to 23:30 / 23:55); a stock day to 15:30.
      loadPast({ from: `${pin.date}T${currentDesk() === "mcx" ? "09:00" : "09:15"}`, to: `${pin.date}T${currentDesk() === "mcx" ? "23:59" : "15:30"}` }, bar, pin.runId, (pin.symbol || symbol).toUpperCase());
    }
    else backToLive();
    // Only a new pin applies; later chart changes are the user's.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pinSeq]);

  // A past range is drawn in the size it was asked for. The bot's own candle size can arrive
  // after the range was asked (the first load sees 1 minute, then the state says 5), and merging
  // 1-minute candles here would rebuild SMA 21 from that one day only, so it would start late.
  // Ask the server again at the size on screen: it adds the days before and draws every line.
  // `loadingPast` is a dependency too: the size usually arrives while the first range is still
  // loading, and the load's candles and its "done" land in two renders, so without it the check
  // ran only while loading and never once the load had finished (owner's BLUESTARCO case: a past
  // day on 5-minute candles with no SMA lines or "SMA gap at entry" for the first hour or so).
  // Each range and size is asked once, so a failed reload is not asked again in a loop.
  const resizedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!past || loadingPast) return;
    if (bar === (past.interval ?? 1)) {
      resizedRef.current = null; // drawn at the right size: a later mismatch may ask again
      return;
    }
    const key = `${past.symbol}|${past.from}|${past.to}|${bar}`;
    if (resizedRef.current === key) return;
    resizedRef.current = key;
    loadPast({ from: past.from.replace(" ", "T"), to: past.to.replace(" ", "T") }, bar, pastRunRef.current, past.symbol);
    // Only a size change (or the end of a load) reloads; loadPast reads the current refs and state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bar, past, loadingPast]);

  useEffect(() => {
    if (!rootRef.current) return;
    // Phones: smaller axis text, and line names stay in the legend instead of
    // widening every price tag on the axis over the candles.
    const narrow = window.matchMedia("(max-width: 639px)").matches;
    // No line names on the chart: SMA, VWAP and RSI readings live in the header line.
    const tag = (_name: string) => "";
    const look = CHART_LOOK[pageTheme()];
    const instance = createChart(rootRef.current, {
      layout: {
        background: { type: ColorType.Solid, color: look.background },
        textColor: look.text,
        fontSize: narrow ? 10 : 12,
      },
      grid: {
        vertLines: { color: look.grid },
        horzLines: { color: look.grid },
      },
      rightPriceScale: { borderColor: look.edge },
      timeScale: {
        borderColor: look.edge,
        timeVisible: true,
        secondsVisible: false,
        // 0 year, 1 month, 2 day: a new day starts here, so show the date.
        tickMarkFormatter: (time: unknown, kind: number) => (kind <= 2 ? istDay(time) : istClock(time)),
      },
      localization: {
        timeFormatter: (time: unknown) => {
          const stamp = istStamp(time);
          return stamp ? `${stamp} IST` : "";
        },
      },
      // Free crosshair, as on Groww: the price label follows the mouse instead of snapping to each candle's close.
      crosshair: {
        mode: 0,
        vertLine: { color: look.cross, style: 3, width: 1, labelBackgroundColor: look.tag },
        horzLine: { color: look.cross, style: 3, width: 1, labelBackgroundColor: look.tag },
      },
      autoSize: true,
    });
    const candles = instance.addCandlestickSeries({
      upColor: "#26A69A",
      downColor: "#EF5350",
      borderUpColor: "#26A69A",
      borderDownColor: "#EF5350",
      wickUpColor: "#26A69A",
      wickDownColor: "#EF5350",
    });
    candles.priceScale().applyOptions({ scaleMargins: CANDLE_MARGINS });
    const profileBars = new VolumeProfileBars();
    candles.attachPrimitive(profileBars);
    profileBarsRef.current = profileBars;
    const boxes = new TradeBoxes();
    candles.attachPrimitive(boxes);
    tradeBoxesRef.current = boxes;
    const bands = new ZoneBands();
    candles.attachPrimitive(bands);
    zoneBandsRef.current = bands;
    // Stretch the price scale so the open position's entry, stop and target
    // lines stay on screen instead of being cut off above or below the candles.
    candles.applyOptions({
      autoscaleInfoProvider: (original: () => { priceRange: { minValue: number; maxValue: number } } | null) => {
        const res = original();
        const levels = levelsRef.current;
        if (!res || levels.length === 0) return res;
        return {
          ...res,
          priceRange: {
            minValue: Math.min(res.priceRange.minValue, ...levels),
            maxValue: Math.max(res.priceRange.maxValue, ...levels),
          },
        };
      },
    });
    const fast = instance.addLineSeries({
      color: "#EF5350",
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("SMA 9"),
    });
    const slow = instance.addLineSeries({
      color: "#3B82F6",
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("SMA 21"),
    });
    const mid = instance.addLineSeries({
      color: MID_LINE_COLOR,
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: false,
      visible: false,
    });
    const atr = instance.addLineSeries({
      color: "#A78BFA",
      lineWidth: 2,
      priceScaleId: "atr",
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("ATR 14"),
    });
    instance.priceScale("atr").applyOptions({ scaleMargins: { top: 0.75, bottom: 0.02 } });
    // VWAP sits on the price scale; RSI gets its own 0–100 strip at the bottom.
    const vwap = instance.addLineSeries({
      color: VWAP_COLOR,
      lineWidth: 2,
      lineStyle: LineStyle.Dotted,
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("VWAP"),
      visible: false,
    });
    const rsi = instance.addLineSeries({
      color: RSI_COLOR,
      lineWidth: 2,
      priceScaleId: "rsi",
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("RSI 14"),
      visible: false,
      autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
    });
    instance.priceScale("rsi").applyOptions({ scaleMargins: { top: 0.75, bottom: 0.02 } });
    vwapRef.current = vwap;
    rsiRef.current = rsi;
    const cvd = instance.addLineSeries({
      color: "#2DD4BF",
      lineWidth: 2,
      priceScaleId: "cvd",
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("Cum. delta"),
      visible: false,
    });
    instance.priceScale("cvd").applyOptions({ scaleMargins: { top: 0.75, bottom: 0.02 } });
    cvdRef.current = cvd;
    const adx = instance.addLineSeries({
      color: "#FBBF24",
      lineWidth: 2,
      priceScaleId: "adx",
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("ADX 14"),
      visible: false,
      autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 60 } }),
    });
    instance.priceScale("adx").applyOptions({ scaleMargins: { top: 0.75, bottom: 0.02 } });
    adxRef.current = adx;
    // ADX bars under the line: green while +DI is above −DI (trend up), red while below (down), faint under the
    // ADX check's level (no trend strong enough).
    adxBarsRef.current = instance.addHistogramSeries({
      priceScaleId: "adx",
      priceLineVisible: false,
      lastValueVisible: false,
      visible: false,
      base: 0,
      autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 60 } }),
    });
    // MACD: histogram bars (green above zero, red below) with the MACD and signal lines on top.
    const macdHist = instance.addHistogramSeries({
      priceScaleId: "macd",
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("MACD hist"),
      visible: false,
    });
    const macdLine = instance.addLineSeries({
      color: "#38BDF8",
      lineWidth: 2,
      priceScaleId: "macd",
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("MACD"),
      visible: false,
    });
    const macdSignal = instance.addLineSeries({
      color: "#F97316",
      lineWidth: 1,
      priceScaleId: "macd",
      priceLineVisible: false,
      lastValueVisible: false,
      title: tag("Signal"),
      visible: false,
    });
    instance.priceScale("macd").applyOptions({ scaleMargins: { top: 0.75, bottom: 0.02 } });
    macdRefs.current = { line: macdLine, signal: macdSignal, hist: macdHist };
    // Buyers' share of the waiting orders (Most active scans), 0–100 on its own strip; sellers % = 100 − it.
    const pressure = instance.addLineSeries({
      color: "#FB923C",
      lineWidth: 2,
      lineType: 1,
      priceScaleId: "pressure",
      priceLineVisible: false,
      lastValueVisible: true,
      title: tag("Buyers waiting %"),
      visible: false,
      priceFormat: { type: "custom", minMove: 1, formatter: (v: number) => `${v.toFixed(0)}%` },
      autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
    });
    instance.priceScale("pressure").applyOptions({ scaleMargins: { top: 0.75, bottom: 0.02 } });
    pressureRef.current = pressure;
    // The other three lines of the same 0–100 strip: sellers waiting, and the executed buy / sell % of each candle
    // (shares bought / sold at market, estimated).
    const stripLine = (title: string, color: string, dashed: boolean, step: boolean) =>
      instance.addLineSeries({
        color,
        lineWidth: 2,
        lineStyle: dashed ? LineStyle.Dashed : LineStyle.Solid,
        lineType: step ? 1 : 0,
        priceScaleId: "pressure",
        priceLineVisible: false,
        lastValueVisible: true,
        title: tag(title),
        visible: false,
        priceFormat: { type: "custom", minMove: 1, formatter: (v: number) => `${v.toFixed(0)}%` },
        autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
      });
    pressureSellRef.current = stripLine("Sellers waiting %", "#EF5350", false, true);
    flowRef.current = stripLine("Buyers executed %", "#6EE7B7", true, false);
    flowSellRef.current = stripLine("Sellers executed %", "#FDA4AF", true, false);
    // SMA 9 slope (%/candle): green bars while the line rises, red while it falls.
    const slopeBars = instance.addHistogramSeries({
      priceScaleId: "slope",
      priceLineVisible: false,
      lastValueVisible: false,
      visible: false,
      base: 0,
    });
    instance.priceScale("slope").applyOptions({ scaleMargins: { top: 0.84, bottom: 0.0 } });
    slopeRef.current = slopeBars;
    stRefs.current = [ST_UP_COLOR, ST_DOWN_COLOR].map((color) =>
      instance.addLineSeries({
        color,
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
        visible: false,
      })
    );
    emaRefs.current = [EMA_FAST_COLOR, EMA_SLOW_COLOR].map((color) =>
      instance.addLineSeries({
        color,
        lineWidth: 2,
        lineStyle: LineStyle.Dotted,
        priceLineVisible: false,
        lastValueVisible: false,
        visible: false,
      })
    );
    // Bollinger: upper and lower dashed, middle faint. Drawn only when the filter is on.
    bbRefs.current = [
      { color: BB_COLOR, style: LineStyle.Dashed, width: 1 },
      { color: "rgba(196, 181, 253, 0.45)", style: LineStyle.Dotted, width: 1 },
      { color: BB_COLOR, style: LineStyle.Dashed, width: 1 },
    ].map((look) =>
      instance.addLineSeries({
        color: look.color,
        lineWidth: look.width as 1,
        lineStyle: look.style,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
        visible: false,
      })
    );

    // The drilled candles' own SMA 9 (smaller size), dotted; empty until a drill-down.
    drillSmaRef.current = instance.addLineSeries({
      color: "#F9A8D4",
      lineWidth: 1,
      lineStyle: LineStyle.Dotted,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });
    apiRef.current = instance;
    candleRef.current = candles;
    smaFastRef.current = fast;
    smaSlowRef.current = slow;
    smaMidRef.current = mid;
    atrRef.current = atr;
    const measureLine = instance.addLineSeries({
      color: "#FBBF24",
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
      pointMarkersVisible: true,
      pointMarkersRadius: 4,
    });
    measureLineRef.current = measureLine;

    // Measure: first click is the start, second the end, a third starts again.
    const onClick = (param: { time?: unknown; point?: { x: number; y: number } }) => {
      if (cutPickRef.current && typeof param.time === "number") {
        // "Hide what came after": this candle becomes the last one shown.
        setCutAt(drillStartRef.current(param.time) ?? param.time);
        setCutPick(false);
        return;
      }
      if (!measuringRef.current && drillOnRef.current && typeof param.time === "number" && param.point) {
        // Drill-down: ask which smaller size to split this candle into (a drilled candle maps back to its own).
        const t = drillStartRef.current(param.time);
        if (t != null) setDrillAsk({ time: t, x: param.point.x, y: param.point.y });
        return;
      }
      if (!measuringRef.current || typeof param.time !== "number" || !param.point) return;
      const t = param.time;
      const candle = rowsRef.current.find((c) => c.time === t);
      if (!candle) return;
      let price: number | null;
      if (snapCloseRef.current) {
        price = candle.close;
      } else {
        // The exact price where you clicked: on the body, a wick, or anywhere in that candle's column.
        price = candles.coordinateToPrice(param.point.y);
      }
      if (price == null || !Number.isFinite(price)) return;
      const pt = { time: t, price: Math.round(price * 100) / 100 };
      setMeasure((cur) => (cur.a && !cur.b ? { a: cur.a, b: pt } : { a: pt, b: null }));
    };
    instance.subscribeClick(onClick);

    const onCrosshair = (param: { time?: unknown; point?: { x: number; y: number }; seriesData: Map<unknown, unknown> }) => {
      const label = param.point ? tradeBoxesRef.current?.hit(param.point.x, param.point.y) ?? null : null;
      setTradeTipAt(label && param.point ? { box: label, x: param.point.x, y: param.point.y } : null);
      if (param.time == null) {
        setHover(null);
        setHoverOhlc(null);
        return;
      }
      const list = rowsRef.current;
      const at = list.findIndex((c) => c.time === param.time);
      setHoverOhlc(at >= 0 ? ohlcAt(list, at) : null);
      setHover({
        sma9: lineValue(param.seriesData.get(fast)),
        sma21: lineValue(param.seriesData.get(slow)),
        smaMid: lineValue(param.seriesData.get(mid)),
      });
    };
    instance.subscribeCrosshairMove(onCrosshair);

    const observer = new ResizeObserver(() => {
      if (rootRef.current) instance.applyOptions({ width: rootRef.current.clientWidth, height: rootRef.current.clientHeight });
    });
    observer.observe(rootRef.current);
    return () => {
      instance.unsubscribeCrosshairMove(onCrosshair);
      instance.unsubscribeClick(onClick);
      observer.disconnect();
      profileBarsRef.current = null;
      profileLines.current = [];
      instance.remove();
      apiRef.current = null;
    };
  }, []);

  // Colours, thickness and line patterns from the indicator settings.
  useEffect(() => {
    if (!candleRef.current) return;
    candleRef.current.applyOptions({
      upColor: look.candleUp,
      downColor: look.candleDown,
      borderUpColor: look.candleUp,
      borderDownColor: look.candleDown,
      wickUpColor: look.candleUp,
      wickDownColor: look.candleDown,
    });
    const paint = (series: ISeriesApi<"Line"> | null | undefined, l: typeof look.sma9, color = l.color, width = l.width, style = l.style) =>
      series?.applyOptions({ color, lineWidth: width as 1, lineStyle: style as LineStyle });
    paint(smaFastRef.current, look.sma9);
    paint(smaSlowRef.current, look.sma21);
    paint(vwapRef.current, look.vwap);
    paint(atrRef.current, look.atr);
    paint(rsiRef.current, look.rsi);
    paint(cvdRef.current, look.cvd);
    paint(adxRef.current, look.adx);
    paint(macdRefs.current?.line, look.macd);
    paint(macdRefs.current?.signal, look.macd, look.macd.color2);
    paint(pressureRef.current, look.pressure);
    paint(flowRef.current, look.flow);
    paint(pressureSellRef.current, look.pressureSell);
    paint(flowSellRef.current, look.flowSell);
    paint(emaRefs.current[0], look.ema);
    paint(emaRefs.current[1], look.ema, look.ema.color2);
    paint(stRefs.current[0], look.st);
    paint(stRefs.current[1], look.st, look.st.color2);
    // Bollinger: upper and lower in the pattern chosen, the middle line faint and dotted.
    paint(bbRefs.current[0], look.bb);
    paint(bbRefs.current[1], look.bb, `${look.bb.color}73`, 1, LineStyle.Dotted);
    paint(bbRefs.current[2], look.bb);
  }, [look]);

  useEffect(() => {
    const chart = view;
    if (!chart || !candleRef.current || !smaFastRef.current || !smaSlowRef.current || !atrRef.current) return;
    // Held: remember the time span on screen and put it back after the new data.
    const kept = holdRef.current ? apiRef.current?.timeScale().getVisibleRange() ?? null : null;
    candleRef.current.setData(
      (look.heikinAshi ? heikinAshi(rows) : rows).map((c) => ({
        time: c.time as never,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    );
    smaFastRef.current.setData(
      rows.filter((c) => c.sma9 != null).map((c) => ({ time: c.time as never, value: c.sma9 as number }))
    );
    smaSlowRef.current.setData(
      rows.filter((c) => c.sma21 != null).map((c) => ({ time: c.time as never, value: c.sma21 as number }))
    );
    // Three-line mode: the medium SMA between them (the trend filter's middle line).
    const midRows = rows.filter((c) => c.smaMid != null);
    smaMidRef.current?.setData(midRows.map((c) => ({ time: c.time as never, value: c.smaMid as number })));
    smaMidRef.current?.applyOptions({ visible: midRows.length > 0 && look.sma21.show !== "off" });
    atrRef.current.setData(
      rows.filter((c) => c.atr14 != null).map((c) => ({ time: c.time as never, value: c.atr14 as number }))
    );
    // Each line shows only when its setting is in use. An older server sends no
    // filters block: keep ATR as before and hide the rest.
    const filters = chart.filters;
    const showAtr = shown(look.atr, filters ? filters.atr_stop : true);
    const showVwap = shown(look.vwap, Boolean(filters?.use_vwap));
    const showRsi = shown(look.rsi, Boolean(filters?.use_rsi));
    const showCvd = shown(look.cvd, Boolean(filters?.use_cvd || filters?.cvd_div_exit));
    const showAdx = shown(look.adx, Boolean(filters?.use_adx));
    const showMacd = shown(look.macd, Boolean(filters?.use_macd || filters?.macd_exit || filters?.use_macd_grow || filters?.macd_shrink_exit));
    smaFastRef.current.applyOptions({ visible: look.sma9.show !== "off" });
    smaSlowRef.current.applyOptions({ visible: look.sma21.show !== "off" });
    const showSlopeBars = showSlope || Boolean(filters?.slope_exit);
    atrRef.current.applyOptions({ visible: showAtr });
    // Both strips at once share the bottom: ATR above, RSI below; the slope strip, when on, sits under both.
    const lift = showSlopeBars ? 0.17 : 0;
    // The strips on show share the bottom band in equal slices (one alone keeps the old 0.75–0.98).
    // The buyers / sellers strip, four lines (each on / off in Indicators): buyers and sellers waiting (the Most
    // active reads of the order book) and buyers and sellers executed (what traded in each candle, estimated).
    const buyers = pressureValues(rows, chart.pressure);
    const anyWaiting = buyers.some((v) => v != null);
    const showBuyerLine = shown(look.pressure, anyWaiting);
    const showSellerLine = shown(look.pressureSell, anyWaiting);
    const flows = smoothFlows(flowReads(rows, chart.flow, bar), look.flowSmooth);
    const anyFlow = flows.some((v) => v != null);
    // Auto: the executed lines go with the waiting lines (they read best together).
    const showFlow = shown(look.flow, (showBuyerLine || showSellerLine) && anyFlow);
    const showFlowSell = shown(look.flowSell, (showBuyerLine || showSellerLine) && anyFlow);
    const showPressure = showBuyerLine || showSellerLine || showFlow || showFlowSell;
    const fill = (series: ISeriesApi<"Line"> | null, on: boolean, values: (number | null)[]) => {
      if (!series) return;
      series.applyOptions({ visible: on });
      series.setData(on ? rows.flatMap((c, i) => (values[i] == null ? [] : [{ time: c.time as never, value: values[i] as number }])) : []);
    };
    fill(pressureSellRef.current, showSellerLine, buyers.map((v) => (v == null ? null : 100 - v)));
    fill(flowRef.current, showFlow, flows.map((f) => (f == null ? null : f.buyPct)));
    fill(flowSellRef.current, showFlowSell, flows.map((f) => (f == null ? null : 100 - f.buyPct)));
    // Over the candles (Indicators → "Draw the buyers / sellers lines over the candles"): the 0-100 scale spans the
    // candle area like the SMA lines, and the strips below no longer make room for it.
    const pressureOver = look.pressureOver;
    const strips = ([["atr", showAtr], ["rsi", showRsi], ["adx", showAdx], ["macd", showMacd], ["cvd", showCvd], ["pressure", showPressure && !pressureOver]] as const)
      .filter(([, on]) => on)
      .map(([id]) => id);
    const sliceOf = (id: string) => {
      const i = strips.indexOf(id as (typeof strips)[number]);
      if (strips.length <= 1 || i < 0) return { top: 0.75 - lift, bottom: 0.02 + lift };
      const start = 0.72 - lift;
      const h = 0.27 / strips.length;
      return { top: start + i * h + 0.01, bottom: Math.max(0, 1 - (start + (i + 1) * h) + 0.005) };
    };
    apiRef.current?.priceScale("atr").applyOptions({ scaleMargins: sliceOf("atr") });
    apiRef.current?.priceScale("rsi").applyOptions({ scaleMargins: sliceOf("rsi") });
    apiRef.current?.priceScale("cvd").applyOptions({ scaleMargins: sliceOf("cvd") });
    apiRef.current?.priceScale("adx").applyOptions({ scaleMargins: sliceOf("adx") });
    apiRef.current?.priceScale("macd").applyOptions({ scaleMargins: sliceOf("macd") });
    apiRef.current?.priceScale("pressure").applyOptions({
      scaleMargins: pressureOver ? { top: CANDLE_MARGINS.top, bottom: CANDLE_MARGINS.bottom } : sliceOf("pressure"),
    });
    if (pressureRef.current) {
      fill(pressureRef.current, showBuyerLine, buyers);
      // The 50 line and the fade exit's levels go on a line that is on (a hidden series hides its levels too).
      for (const [owner, line] of pressureLines.current) owner.removePriceLine(line);
      pressureLines.current = [];
      const series = (
        [
          [pressureRef.current, showBuyerLine],
          [pressureSellRef.current, showSellerLine],
          [flowRef.current, showFlow],
          [flowSellRef.current, showFlowSell],
        ] as const
      ).find(([ref, on]) => ref && on)?.[0];
      if (showPressure && series) {
        const level = (price: number, color: string, title: string): [ISeriesApi<"Line">, IPriceLine] => [
          series,
          series.createPriceLine({ price, color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title }),
        ];
        pressureLines.current = [level(50, "rgba(148, 163, 184, 0.5)", "")];
        // The fade exit's levels: a buy closes at buyers ≤ N %, a sell at sellers ≤ N % (buyers ≥ 100 − N).
        if (filters?.pressure_exit && filters.pressure_exit_pct != null) {
          const pct = filters.pressure_exit_pct;
          pressureLines.current.push(
            level(pct, "rgba(52, 211, 153, 0.7)", `buy exit ≤${pct}`),
            level(100 - pct, "rgba(251, 113, 133, 0.7)", `sell exit ≥${100 - pct}`)
          );
        }
      }
    }
    // What the bot read at each entry and exit (its own window, saved on the trade), as dots on the strip: the lines keep
    // each candle's own numbers, the dots say what the order was decided on.
    for (const ref of [pressureRef.current, pressureSellRef.current, flowRef.current, flowSellRef.current]) ref?.setMarkers([]);
    const host = (
      [
        [flowRef.current, showFlow],
        [flowSellRef.current, showFlowSell],
        [pressureRef.current, showBuyerLine],
        [pressureSellRef.current, showSellerLine],
      ] as const
    ).find(([ref, on]) => ref && on)?.[0];
    if (host && look.tradeReads && rows.length) {
      const sym = (past?.symbol ?? symbol ?? "").toUpperCase();
      const shown = host === flowRef.current ? flows.map((f) => f != null) : host === flowSellRef.current ? flows.map((f) => f != null) : buyers.map((v) => v != null);
      const first = rows[0].time;
      // A moment after the last candle on screen (another day or run of the same stock) gets no dot: it used to be
      // pinned to the last candle, so every later trade piled up at the right edge.
      const last = rows[rows.length - 1].time + bar * 60;
      // The candle a moment falls in that has a point on the host line (else the nearest earlier one with a point).
      const at = (sec: number) => {
        let pick: number | null = null;
        for (let i = 0; i < rows.length && rows[i].time <= sec; i += 1) if (shown[i]) pick = rows[i].time;
        return pick;
      };
      const marks: { time: never; position: "aboveBar" | "belowBar"; color: string; shape: "circle"; text: string }[] = [];
      const hhmm = (sec?: number) =>
        sec == null ? "" : new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(sec * 1000));
      const sec = (text?: string | null) => {
        const when = text ? parseClock(text) : null;
        return when ? Math.floor(when.getTime() / 1000) : null;
      };
      // This book's trades only (the run being replayed, or the desk's mode), never every book the desk keeps.
      for (const t of trades) {
        if ((t.symbol ?? "").toUpperCase() !== sym) continue;
        for (const [read, time, word, color, pos] of [
          [t.entry_flow, sec(t.entry_time), "in", "#38BDF8", "belowBar"],
          [t.exit_flow, sec(t.exit_time), "out", "#F59E0B", "aboveBar"],
        ] as const) {
          if (time == null || time < first || time >= last || read?.buy == null) continue;
          const c = at(time);
          if (c == null) continue;
          const span = read.from != null && read.to != null ? ` ${hhmm(read.from)}-${hhmm(read.to)}` : "";
          marks.push({ time: c as never, position: pos, color, shape: "circle", text: `${word} B${read.buy.toFixed(0)} S${(100 - read.buy).toFixed(0)}${span}` });
        }
      }
      marks.sort((a, b) => (a.time as number) - (b.time as number));
      host.setMarkers(marks);
    }
    if (adxRef.current) {
      const series = adxRef.current;
      series.applyOptions({ visible: showAdx });
      // The bot's own ADX when the server sent it for every candle; else worked out here (merged candles).
      const fromServer = rows.length > 0 && rows.every((c) => c.adx14 !== undefined);
      const reads = showAdx ? adxReads(rows) : [];
      const values = !showAdx ? [] : fromServer ? rows.map((c) => c.adx14 ?? null) : reads.map((r) => (r ? r.adx : null));
      series.setData(rows.flatMap((c, i) => (values[i] == null ? [] : [{ time: c.time as never, value: values[i] as number }])));
      const level = filters?.adx_threshold ?? 20;
      adxBarsRef.current?.applyOptions({ visible: showAdx });
      adxBarsRef.current?.setData(
        rows.flatMap((c, i) => {
          const v = values[i];
          const r = reads[i];
          if (v == null || !r) return [];
          const strong = v >= level;
          const up = r.pdi >= r.mdi;
          const color = up ? (strong ? "rgba(16, 185, 129, 0.7)" : "rgba(16, 185, 129, 0.25)") : strong ? "rgba(244, 63, 94, 0.7)" : "rgba(244, 63, 94, 0.25)";
          return [{ time: c.time as never, value: v, color }];
        })
      );
      if (adxLevel.current) series.removePriceLine(adxLevel.current);
      adxLevel.current =
        showAdx && filters?.use_adx
          ? series.createPriceLine({
              price: filters.adx_threshold ?? 20,
              color: "rgba(251, 191, 36, 0.6)",
              lineWidth: 1,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: false,
              title: "",
            })
          : null;
    }
    if (macdRefs.current) {
      const { line, signal, hist } = macdRefs.current;
      for (const series of [line, signal, hist]) series.applyOptions({ visible: showMacd });
      const reads = showMacd
        ? macdValues(rows.map((c) => c.close), filters?.macd_fast ?? 12, filters?.macd_slow ?? 26, filters?.macd_signal ?? 9)
        : [];
      // The forming candle (the last one, its SMA left blank) would repaint, so the strip stops on the last closed one.
      const forming = rows.length > 0 && rows[rows.length - 1].sma9 == null ? rows.length - 1 : -1;
      const at = (i: number) => (i === forming ? null : reads[i] ?? null);
      line.setData(rows.flatMap((c, i) => (at(i) ? [{ time: c.time as never, value: at(i)!.line }] : [])));
      signal.setData(rows.flatMap((c, i) => (at(i) ? [{ time: c.time as never, value: at(i)!.signal }] : [])));
      hist.setData(
        rows.flatMap((c, i) => {
          const r = at(i);
          if (!r) return [];
          const prev = i > 0 ? at(i - 1) : null;
          // Bright while the bars grow, faint while they shrink (momentum fading), green above zero, red below.
          const growing = !prev || Math.abs(r.hist) >= Math.abs(prev.hist);
          const color = r.hist >= 0 ? (growing ? "rgba(16, 185, 129, 0.85)" : "rgba(16, 185, 129, 0.4)") : growing ? "rgba(244, 63, 94, 0.85)" : "rgba(244, 63, 94, 0.4)";
          return [{ time: c.time as never, value: r.hist, color }];
        })
      );
    }
    if (cvdRef.current) {
      cvdRef.current.applyOptions({ visible: showCvd });
      const values = showCvd ? cvdValues(rows) : [];
      cvdRef.current.setData(values.map((v, i) => ({ time: rows[i].time as never, value: v })));
    }
    if (slopeRef.current) {
      const series = slopeRef.current;
      const back = filters?.slope_lookback ?? 2;
      series.applyOptions({ visible: showSlopeBars });
      const bars: { time: never; value: number; color: string }[] = [];
      if (showSlopeBars) {
        rows.forEach((c, i) => {
          const v = slopeAt(rows, i, back);
          if (v != null) bars.push({ time: c.time as never, value: v, color: v >= 0 ? "rgba(52, 211, 153, 0.75)" : "rgba(251, 113, 133, 0.75)" });
        });
      }
      series.setData(bars);
      for (const line of slopeLines.current) series.removePriceLine(line);
      slopeLines.current = [];
      if (showSlopeBars) {
        // Labelled levels, so the strip reads itself: "turn" is the slope exit's level, "steep" the V-turn's run level.
        const turn = filters?.slope_turn_pct ?? 0.02;
        const steep = filters?.vturn_exit ? filters.vturn_move_pct ?? 0.02 : 0;
        const guide = (price: number, color: string, title = "") =>
          series.createPriceLine({ price, color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title });
        slopeLines.current = [
          guide(0, "rgba(148, 163, 184, 0.5)"),
          ...(turn > 0 ? [guide(turn, "rgba(52, 211, 153, 0.45)", `turn ${turn}`), guide(-turn, "rgba(251, 113, 133, 0.45)", `turn −${turn}`)] : []),
          ...(steep > 0 && steep !== turn
            ? [guide(steep, "rgba(52, 211, 153, 0.7)", `steep ${steep}`), guide(-steep, "rgba(251, 113, 133, 0.7)", `steep −${steep}`)]
            : []),
        ];
      }
    }
    if (vwapRef.current) {
      vwapRef.current.applyOptions({ visible: showVwap });
      vwapRef.current.setData(
        showVwap ? rows.filter((c) => c.vwap != null).map((c) => ({ time: c.time as never, value: c.vwap as number })) : []
      );
    }
    // EMA lines come from the server on the bot's own candle; a merged-up size has none.
    // Shown by hand while the strategy has no EMA: worked out here from the candles on screen.
    const showEma = shown(look.ema, Boolean(filters?.ema_lines));
    emaRefs.current.forEach((series, i) => {
      const key = i === 0 ? "emaFast" : "emaSlow";
      const length = (i === 0 ? filters?.ema_fast : filters?.ema_slow) ?? (i === 0 ? 9 : 200);
      series.applyOptions({ visible: showEma, title: showEma && length ? `EMA ${length}` : "" });
      let points: { time: never; value: number }[] = [];
      if (showEma) {
        points = rows.filter((c) => c[key] != null).map((c) => ({ time: c.time as never, value: c[key] as number }));
        if (!points.length) {
          const values = emaValues(rows.map((c) => c.close), length);
          if (!past && values.length) values[values.length - 1] = null; // the forming candle would repaint
          points = rows.flatMap((c, j) => (values[j] == null ? [] : [{ time: c.time as never, value: values[j] as number }]));
        }
      }
      series.setData(points);
    });
    // Supertrend: one series per side, with gaps where the other side runs (no line across a flip).
    const showSt = shown(look.st, Boolean(filters?.st_line));
    stRefs.current.forEach((series, i) => {
      const key = i === 0 ? "stUp" : "stDown";
      series.applyOptions({ visible: showSt, title: showSt && i === 0 ? `ST ${filters?.st_period ?? 10},${filters?.st_mult ?? 3}` : "" });
      series.setData(
        showSt
          ? rows
              .filter((c) => c.stUp != null || c.stDown != null)
              .map((c) => (c[key] != null ? { time: c.time as never, value: c[key] as number } : { time: c.time as never }))
          : []
      );
    });
    const showBb = shown(look.bb, Boolean(filters?.use_bollinger) || (filters?.bb_exit ?? "OFF") !== "OFF");
    const bands = showBb ? bollingerRows(rows, filters?.bb_period ?? 20, filters?.bb_std ?? 2, !past) : null;
    bbRefs.current.forEach((series, i) => {
      series.applyOptions({ visible: showBb });
      series.setData(
        bands ? bands.map((b) => ({ time: b.time as never, value: [b.upper, b.mid, b.lower][i] })) : []
      );
    });
    if (rsiRef.current) {
      const series = rsiRef.current;
      series.applyOptions({ visible: showRsi });
      series.setData(
        showRsi ? rows.filter((c) => c.rsi14 != null).map((c) => ({ time: c.time as never, value: c.rsi14 as number })) : []
      );
      for (const line of rsiBands.current) series.removePriceLine(line);
      rsiBands.current = [];
      if (showRsi && filters) {
        const band = (price: number, color: string) =>
          series.createPriceLine({ price, color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: false, title: "" });
        rsiBands.current = [
          band(filters.rsi_long_min, "rgba(52, 211, 153, 0.6)"),
          band(filters.rsi_long_max, "rgba(52, 211, 153, 0.6)"),
          band(filters.rsi_short_min, "rgba(251, 113, 133, 0.6)"),
          band(filters.rsi_short_max, "rgba(251, 113, 133, 0.6)"),
        ];
      }
    }
    candleRef.current.setMarkers([]);
    tradeBoxesRef.current?.set(tradeBoxes(chart, rows, (past?.symbol ?? symbol).toUpperCase(), bar, trades));

    if (entryLine.current) {
      candleRef.current.removePriceLine(entryLine.current);
      entryLine.current = null;
    }
    if (!past && chart.entry_price) {
      const look = entryLook(pnlGrossRef.current);
      entryLine.current = candleRef.current.createPriceLine({
        price: chart.entry_price,
        color: look.color,
        lineWidth: 1,
        lineStyle: LineStyle.Dashed,
        title: look.title,
      });
    }
    if (kept) {
      try {
        apiRef.current?.timeScale().setVisibleRange(kept);
      } catch {
        /* the held span is no longer in the data (another stock or size) */
      }
    } else if (rows.length > 0) {
      // Fit once when the first candles of this stock / size / range arrive; later updates keep the zoom and scroll.
      const fitKey = `${(past?.symbol ?? symbol ?? "").toUpperCase()}|${bar}|${past ? `${past.from}-${past.to}` : "live"}`;
      const api = apiRef.current;
      if (api && fittedFor.current !== fitKey) {
        fittedFor.current = fitKey;
        if (past || rows.length <= 150) api.timeScale().fitContent();
        else api.timeScale().scrollToRealTime();
      }
    }
  }, [view, rows, bar, past, trades, allTrades, symbol, showSlope, look]);

  // A new past range opens fitted to the screen; going back to live jumps to the latest bar.
  useEffect(() => {
    const api = apiRef.current;
    if (!api || holdRef.current) return;
    // A short live series (few big candles) fills the width instead of hugging the right edge.
    if (past || rowsRef.current.length <= 150) api.timeScale().fitContent();
    else api.timeScale().scrollToRealTime();
    // The loaded range, not its cut copy: hiding later candles must not re-fit the zoom.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pastRaw, bar]);

  const pnl = livePnl(state);
  const pos = state?.position;
  const pnlGross = pnl?.gross ?? null;
  pnlGrossRef.current = pnlGross;
  useEffect(() => {
    if (!entryLine.current) return;
    entryLine.current.applyOptions(entryLook(pnlGross));
  }, [pnlGross]);

  // Stop and target follow the live position (about every second), so a
  // trailing stop slides on the chart as it moves. The chart payload only
  // refreshes every 15 s, so it is the fallback.
  const slLevel = past || !pos || !stopOn ? null : (pos.sl_trigger ?? chart?.sl_trigger ?? null);
  const targetLevel = past || !pos ? null : (pos.target ?? chart?.target ?? null);
  // ₹-step trailing stop: the stop moves a step once the price is a step past its best since entry.
  const trailNext =
    past || !pos || !stopOn || !pos.tsl_step || pos.tsl_best == null
      ? null
      : pos.direction === "LONG"
        ? pos.tsl_best + pos.tsl_step
        : pos.tsl_best - pos.tsl_step;
  const slCash = pos && slLevel != null ? pnlAt(pos.direction, pos.entry_price, pos.qty, slLevel) : null;
  const targetCash = pos && targetLevel != null ? pnlAt(pos.direction, pos.entry_price, pos.qty, targetLevel) : null;
  levelsRef.current =
    past || !pos ? [] : [pos.entry_price, slLevel, targetLevel].filter((v): v is number => v != null && v > 0);

  useEffect(() => {
    const series = candleRef.current;
    if (!series) return;
    const glideTo = (ref: { current: IPriceLine | null }, price: number) => {
      const line = ref.current;
      if (!line) return;
      const g = glides.current.get(ref) ?? { shown: line.options().price, raf: 0 };
      if (g.raf) cancelAnimationFrame(g.raf);
      const from = g.shown;
      const start = performance.now();
      const ms = 450;
      const step = (now: number) => {
        const t = Math.min(1, (now - start) / ms);
        const eased = 1 - Math.pow(1 - t, 3);
        g.shown = from + (price - from) * eased;
        line.applyOptions({ price: g.shown });
        g.raf = t < 1 ? requestAnimationFrame(step) : 0;
      };
      g.raf = requestAnimationFrame(step);
      glides.current.set(ref, g);
    };
    const place = (
      ref: { current: IPriceLine | null },
      price: number | null,
      color: string,
      style: LineStyle = LineStyle.Dashed
    ) => {
      if (price == null || price <= 0) {
        const g = glides.current.get(ref);
        if (g?.raf) cancelAnimationFrame(g.raf);
        glides.current.delete(ref);
        if (ref.current) series.removePriceLine(ref.current);
        ref.current = null;
        return;
      }
      // Lines only: no text on the chart (the position box names them). A line that already exists glides.
      if (ref.current) glideTo(ref, price);
      else ref.current = series.createPriceLine({ price, color, lineWidth: 1, lineStyle: style, title: "" });
    };
    place(slLine, slLevel, "#F59E0B");
    place(targetLine, targetLevel, "#34D399");
    place(trailLine, trailNext, "rgba(245, 158, 11, 0.55)", LineStyle.Dotted);
  }, [slLevel, targetLevel, trailNext]);

  // Classic daily pivots from the previous session (pivots.py): P, R1 / S1, R2 / S2 as labelled lines.
  const pv = view?.pivots ?? null;
  const pivotsOn = shown(look.pivots, (view?.pivot_target ?? "OFF") !== "OFF");
  const pivotKey = pivotsOn && pv ? [pv.p, pv.r1, pv.r2, pv.s1, pv.s2, pv.cpr_high, pv.cpr_low, pv.pdh, pv.pdl].join(",") : "";
  useEffect(() => {
    const series = candleRef.current;
    if (!series) return;
    for (const line of pivotLines.current) series.removePriceLine(line);
    pivotLines.current = [];
    if (!pivotKey || !pv) return;
    const lines: [string, number, string][] = [
      ["R2", pv.r2, look.pivots.color],
      ["R1", pv.r1, look.pivots.color],
      ["P", pv.p, look.pivots.color2 ?? look.pivots.color],
      ["S1", pv.s1, look.pivots.color],
      ["S2", pv.s2, look.pivots.color],
    ];
    // The Central Pivot Range (its two lines around P) and yesterday's high / low, when the server sends them.
    const mid = look.pivots.color2 ?? look.pivots.color;
    if (pv.cpr_high != null && pv.cpr_low != null) lines.push(["CPR top", pv.cpr_high, mid], ["CPR bottom", pv.cpr_low, mid]);
    if (pv.pdh != null && pv.pdl != null) lines.push(["Yest. high", pv.pdh, look.pivots.color], ["Yest. low", pv.pdl, look.pivots.color]);
    pivotLines.current = lines.map(([title, price, color]) =>
      series.createPriceLine({
        price,
        color,
        lineWidth: look.pivots.width as 1,
        lineStyle: look.pivots.style as LineStyle,
        axisLabelVisible: true,
        title,
      })
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pivotKey, look.pivots.color, look.pivots.color2, look.pivots.width, look.pivots.style]);

  const latest = latestSma(rows);
  const filters = view?.filters;
  const blocked = view?.blocked ?? [];
  // The exit zone of the trade held now (or the turn entry's buy / sell zones while flat), read on the
  // last closed candle: where the next close would fire the SMA 9 slope rules (slopeZone.ts). Not on a
  // past day: the bands say what the next candle would do, and a finished day has none.
  const zoneRead = useMemo(() => {
    if (past || rows.length < 2) return { zones: [] as Zone[], note: null as string | null };
    const markers = view?.markers ?? NO_MARKERS;
    const open = markers.filter((m) => m.kind === "ENTRY" && m.open).sort((a, b) => b.time - a.time)[0] ?? null;
    const pos = state?.position;
    const held = open
      ? { direction: open.direction, entryTime: open.time }
      : pos && (pos.direction === "LONG" || pos.direction === "SHORT") && (state?.symbol ?? "").toUpperCase() === (chart?.symbol ?? "").toUpperCase()
        ? { direction: pos.direction, entryTime: 0 }
        : null;
    return slopeZones({ rows, i: rows.length - 2, filters, bar, botBar: botCandle, held });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, filters, view?.markers, state?.position?.direction, state?.symbol, chart?.symbol, bar, botCandle, past]);
  useEffect(() => {
    zoneBandsRef.current?.set(zoneRead.zones, rows.length ? rows[rows.length - 1].close : null);
  }, [zoneRead, rows]);
  const lastBlocked = blocked.length ? blocked[blocked.length - 1] : null;
  const hoverRow = hoverOhlc ? rows.find((c) => c.time === hoverOhlc.time) ?? null : null;
  const lastOf = (key: "vwap" | "rsi14" | "atr14") => {
    for (let i = rows.length - 1; i >= 0; i -= 1) if (rows[i][key] != null) return rows[i][key] as number;
    return null;
  };
  const shownVwap = hoverRow ? hoverRow.vwap ?? null : lastOf("vwap");
  const shownRsi = hoverRow ? hoverRow.rsi14 ?? null : lastOf("rsi14");
  // ADX / MACD on the reading line while their strip is on (the candle under the mouse, else the last one).
  const readAt = hoverRow ? rows.indexOf(hoverRow) : rows.length - 1;
  const adxOn = shown(look.adx, Boolean(filters?.use_adx));
  const macdOn = shown(look.macd, Boolean(filters?.use_macd || filters?.macd_exit || filters?.use_macd_grow || filters?.macd_shrink_exit));
  const shownAdx = !adxOn || readAt < 0
    ? undefined
    : rows[readAt]?.adx14 !== undefined
      ? rows[readAt].adx14 ?? null
      : adxValues(rows.slice(0, readAt + 1))[readAt] ?? null;
  // +DI / −DI of that candle (the ADX bars' colour: which way the trend is).
  const shownDi = !adxOn || readAt < 0 ? null : adxReads(rows.slice(0, readAt + 1))[readAt] ?? null;
  const shownMacd = !macdOn || readAt < 0
    ? undefined
    : macdValues(rows.slice(0, readAt + 1).map((c) => c.close), filters?.macd_fast ?? 12, filters?.macd_slow ?? 26, filters?.macd_signal ?? 9)[readAt] ?? null;
  // The candle's own ATR 14 (the forming candle has none yet: the last closed one's), as the breakout rule reads it.
  const shownAtr = hoverRow?.atr14 ?? lastOf("atr14");
  const slopeBack = filters?.slope_lookback ?? 2;
  const shownIndex = hoverRow ? rows.indexOf(hoverRow) : rows.length - 1;
  // Buyers' share of the waiting orders on this candle (the latest Most active read before it closed).
  const buyerReads = useMemo(() => pressureReads(rows, view?.pressure), [rows, view?.pressure]);
  const anyWaitRead = buyerReads.some((v) => v != null);
  const showBuyWait = shown(look.pressure, anyWaitRead);
  const showSellWait = shown(look.pressureSell, anyWaitRead);
  const showBuyers = showBuyWait || showSellWait;
  const shownRead = (() => {
    for (let i = shownIndex; i >= 0; i -= 1) if (buyerReads[i] != null) return i === shownIndex || !hoverRow ? buyerReads[i] : null;
    return null;
  })();
  const shownBuyers = shownRead ? shownRead.buy_pct : null;
  // The executed buy / sell split of this candle (estimated): what traded, next to what is waiting.
  const flowRows = useMemo(() => smoothFlows(flowReads(rows, view?.flow, bar), look.flowSmooth), [rows, view?.flow, bar, look.flowSmooth]);
  const anyFlowRead = flowRows.some((v) => v != null);
  const showFlowBuy = shown(look.flow, showBuyers && anyFlowRead);
  const showFlowSell = shown(look.flowSell, showBuyers && anyFlowRead);
  const showFlowRead = showFlowBuy || showFlowSell;
  const shownFlow = showFlowRead ? flowRows[shownIndex] ?? null : undefined;
  const slopeRead = (() => {
    // The forming candle has no SMA: read the last closed one.
    for (let i = shownIndex; i >= 0 && i >= shownIndex - 1; i -= 1) {
      const v = slopeAt(rows, i, slopeBack);
      if (v != null) return { value: v, at: i };
    }
    return { value: null, at: shownIndex };
  })();
  const shownSlope = slopeRead.value;
  // Candle colour mode: this candle's body against the colour rules' floors (display only, lib/colourBody.ts).
  const colourRead = shownIndex >= 0 && rows.length ? colourBodyRead(rows, shownIndex, filters, bar, shownAtr) : null;
  const slopeTip = rows.length ? slopeHelp(rows, slopeRead.at, slopeBack, bar, filters) : "";
  // Why the bot took no trade on the candle under the mouse (or the latest one).
  const whyLine =
    shownIndex >= 0 && rows.length
      ? whyNoTrade({
          rows,
          i: shownIndex,
          forming: !past && shownIndex === rows.length - 1,
          blocked,
          markers: view?.markers ?? NO_MARKERS,
          filters,
          bar,
          botBar: botCandle,
          flow: view?.flow ?? null,
          flowDecisions: view?.flow_decisions ?? null,
          gateNotes: view?.gate_notes ?? null,
          trendReads: view?.trend_reads ?? null,
        })
      : "";
  // The bot's own note for that candle (candle_why.py): read first; the guess above only when there is none.
  const candleNotes = view?.candle_notes ?? null;
  const shownForming = !past && shownIndex === rows.length - 1;
  const notesHere =
    shownIndex >= 0 && rows.length && candleNotes?.length
      ? shownForming
        ? (() => {
            const n = latestNote(candleNotes, rows[shownIndex].time);
            return n ? [n] : [];
          })()
        : notesFor(candleNotes, rows[shownIndex].time, bar)
      : [];
  const ohlc = hoverOhlc ?? ohlcAt(rows, rows.length - 1);
  const sma9 = hover ? hover.sma9 : latest.sma9;
  const sma21 = hover ? hover.sma21 : latest.sma21;
  const smaMid = hover ? hover.smaMid ?? null : latest.smaMid ?? null;
  // (SMA 9 − SMA 21) ÷ SMA 21 × 100, the gap the gap filter and gap mode read.
  const smaGap = sma9 != null && sma21 != null && sma21 !== 0 ? ((sma9 - sma21) / sma21) * 100 : null;
  // The stock whose candles are drawn: a past range keeps its own stock.
  const shownSymbol = (past?.symbol ?? chart?.symbol ?? state?.symbol ?? "").toUpperCase();
  const toggleHold = () => {
    const next = !hold;
    setHold(next);
    onHoldChange?.(next, shownSymbol);
    if (!next) {
      const api = apiRef.current;
      if (api) {
        if (past || rowsRef.current.length <= 150) api.timeScale().fitContent();
        else api.timeScale().scrollToRealTime();
      }
    }
  };

  // A box of the many-charts page fills its box; folded, only its first toolbar row and the candles show.
  const boxed = inCell && !full;
  const folded = boxed && !toolsOpen;
  const fills = full || boxed;
  const bodyId = cell ? `sma-chart-body-${cell.id}` : "sma-chart-body";

  return (
    <section
      ref={sectionRef}
      aria-label={cell ? `${shownSymbol || "Empty"} price chart` : "Price chart"}
      className={clsx(
        "min-w-0 max-w-full overflow-hidden border-white/5 bg-[#1E222D]",
        full ? "chart-full fixed inset-0 z-[60] flex h-[100dvh] flex-col overflow-hidden" : boxed ? "chart-cell flex h-full flex-col rounded border" : "rounded-xl border"
      )}
      data-tools={fills ? (toolsOpen ? "open" : "closed") : undefined}
    >
      <div
        className={clsx(
          "flex flex-col gap-1.5",
          boxed ? "max-h-[55%] shrink-0 overflow-y-auto px-1.5 py-1" : "px-3 py-2 sm:px-4",
          headPinned && !fills && "sticky top-0 z-20 bg-[#1E222D]",
          full && "chart-full-head max-h-[45dvh] shrink-0 overflow-y-auto"
        )}
      >
        <h2 className="chart-toolbar flex flex-wrap items-center gap-x-2 gap-y-1.5 text-sm font-semibold text-slate-100">
          {boxed ? null : (
            <span className="chart-full-spare contents">
              <PinToggle pinned={headPinned} onChange={setHeadPinned} what="the chart's toolbar and readings" />
            </span>
          )}
          {cell ? <span className="chart-cell-keep min-w-0">{cell.title}</span> : shownSymbol ? <span className="text-amber-300">{shownSymbol}</span> : null}
          <span className="chart-full-spare font-normal text-slate-300">{barWords(bar)}</span>
          <select
            aria-label={cell ? `${shownSymbol} candle size` : "Candle size"}
            title="Candle size. The bot still trades on its own candle."
            value={bar}
            disabled={loadingPast}
            onChange={(e) => pickBar(Number(e.target.value))}
            className="chart-cell-keep ml-1 min-h-10 rounded-md border border-white/15 bg-black/30 px-2 font-mono text-xs font-semibold text-sky-100 disabled:opacity-50 sm:min-h-9"
          >
            {barChoices.map((m) => (
              <option key={m} value={m}>
                {barLabel(m)}
                {m === botCandle ? " · bot" : ""}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={toggleFull}
            aria-label={full ? "Exit full screen" : "Full screen"}
            title={full ? "Exit full screen (Esc)" : cell ? "Only this chart, full screen" : "Full screen"}
            className="chart-cell-keep flex min-h-10 min-w-10 items-center justify-center rounded-md text-slate-300 ring-1 ring-inset ring-white/10 hover:bg-white/5"
          >
            {full ? <Minimize2 size={15} aria-hidden /> : <Maximize2 size={15} aria-hidden />}
          </button>
          {fills ? (
            <button
              type="button"
              onClick={() => setToolsOpen((on) => !on)}
              aria-expanded={toolsOpen}
              className="chart-cell-keep chart-tools-toggle min-h-10 items-center gap-1 rounded-md px-2.5 text-xs font-medium text-slate-300 ring-1 ring-inset ring-white/10 hover:bg-white/5"
            >
              {toolsOpen ? <ChevronUp size={14} aria-hidden /> : <ChevronDown size={14} aria-hidden />}
              {toolsOpen ? "Less" : "Tools"}
            </button>
          ) : null}
          <button
            type="button"
            onClick={toggleHold}
            aria-pressed={hold}
            title={
              hold
                ? "Holding this view: new candles still arrive, but the zoom, scroll and stock stay put. Press to follow the latest candle again."
                : "Hold this view: keep the zoom, scroll and stock you are looking at while the replay or market moves on"
            }
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset",
              hold ? "bg-violet-400/20 font-semibold text-violet-100 ring-violet-400/50" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            {hold ? <PinOff size={14} aria-hidden /> : <Pin size={14} aria-hidden />}
            {hold ? "Holding" : "Hold view"}
          </button>
          <button
            type="button"
            onClick={() => {
              if (cutAt != null || cutPick) {
                setCutAt(null);
                setCutPick(false);
              } else setCutPick(true);
            }}
            aria-pressed={cutAt != null || cutPick}
            title="Hide the candles and lines after a candle you click, so a finished day reads as the bot saw it at that moment. Then reveal it one candle or one order at a time."
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset",
              cutAt != null || cutPick ? "bg-amber-400/20 font-semibold text-amber-100 ring-amber-400/50" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            <Scissors size={14} aria-hidden />
            {cutAt != null ? "Show all" : cutPick ? "Click a candle…" : "Hide what came after"}
            <NewTag id="term-chart-hide-after" link={false} />
          </button>
          <button
            type="button"
            onClick={toggleDrillOn}
            aria-pressed={drillOn}
            disabled={!drillSizes(bar).length}
            title={
              drillSizes(bar).length
                ? "Drill down: click a candle to see it as smaller candles (with SMA 9 slope)"
                : "1-minute candles cannot be split further"
            }
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset disabled:opacity-40",
              drillOn ? "bg-sky-400/15 font-semibold text-accentSky ring-sky-400/40" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            <Layers size={14} aria-hidden />
            Drill down
          </button>
          <button
            type="button"
            onClick={toggleMeasure}
            aria-pressed={measuring}
            title="Measure profit or loss between two candles"
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset",
              measuring ? "bg-amber-400/20 font-semibold text-amber-100 ring-amber-400/50" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            <Ruler size={14} aria-hidden />
            Measure
          </button>
          <button
            type="button"
            onClick={toggleProfile}
            aria-pressed={showProfile}
            title="Volume profile: how many shares traded at each price today"
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset",
              showProfile ? "bg-sky-400/15 font-semibold text-accentSky ring-sky-400/40" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            <BarChartHorizontal size={14} aria-hidden />
            Profile
          </button>
          <button
            type="button"
            onClick={toggleChart}
            aria-pressed={chartHidden}
            aria-controls={bodyId}
            title={chartHidden ? "Show the chart" : "Hide the chart (the header stays)"}
            className="flex min-h-9 items-center gap-1 rounded-md px-2 text-xs text-slate-300 ring-1 ring-inset ring-white/10 hover:bg-white/5"
          >
            {chartHidden ? <Eye size={14} aria-hidden /> : <EyeOff size={14} aria-hidden />}
            {chartHidden ? "Show chart" : "Hide chart"}
          </button>
          <button
            type="button"
            onClick={toggleDetails}
            aria-pressed={detailsHidden}
            title={detailsHidden ? "Show the legend and the reading lines (OHLC, why no trade, last skipped cross)" : "Hide the legend and the reading lines under the toolbar to save room"}
            className="flex min-h-9 items-center gap-1 rounded-md px-2 text-xs text-slate-300 ring-1 ring-inset ring-white/10 hover:bg-white/5"
          >
            {detailsHidden ? <Eye size={14} aria-hidden /> : <EyeOff size={14} aria-hidden />}
            {detailsHidden ? "Show readings" : "Hide readings"}
          </button>
          <button
            type="button"
            onClick={toggleTable}
            aria-pressed={showTable}
            title={showTable ? "Hide the data table" : "Show these candles as a table: prices, SMA gap, VWAP, RSI, candle names and trade P&L"}
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset",
              showTable ? "bg-sky-400/15 font-semibold text-accentSky ring-sky-400/40" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            <Table2 size={14} aria-hidden />
            Table
          </button>
          <button
            type="button"
            onClick={toggleSlope}
            aria-pressed={showSlope}
            title="SMA 9 slope strip under the candles: green bars while the line rises, red while it falls, in % per candle. Always shown while the SMA 9 slope exit is on."
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset",
              showSlope ? "bg-sky-400/15 font-semibold text-accentSky ring-sky-400/40" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            <TrendingUp size={14} aria-hidden />
            Slope
          </button>
          <button
            type="button"
            onClick={() => setShowLook((v) => !v)}
            aria-pressed={showLook}
            aria-expanded={showLook}
            aria-haspopup="dialog"
            data-indicators-toggle=""
            title="Indicators: show or hide SMA, VWAP, EMA, Bollinger, Supertrend, ATR and RSI, and pick their colours, thickness and line pattern"
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset",
              showLook ? "bg-sky-400/15 font-semibold text-accentSky ring-sky-400/40" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            <SlidersHorizontal size={14} aria-hidden />
            Indicators
          </button>
          <button
            type="button"
            onClick={() => setShowNews((v) => !v)}
            aria-pressed={showNews}
            aria-expanded={showNews}
            disabled={!shownSymbol}
            title="News for this stock: NSE company announcements and Google News headlines"
            className={clsx(
              "flex min-h-9 items-center gap-1 rounded-md px-2 text-xs ring-1 ring-inset disabled:opacity-50",
              showNews ? "bg-sky-400/15 font-semibold text-accentSky ring-sky-400/40" : "text-slate-300 ring-white/10 hover:bg-white/5"
            )}
          >
            <Newspaper size={14} aria-hidden />
            News
          </button>
          {past ? (
            <span className="rounded-md bg-violet-500/15 px-1.5 py-0.5 text-xs font-semibold uppercase tracking-wide text-violet-200 ring-1 ring-inset ring-violet-400/35">
              Past
            </span>
          ) : null}
        </h2>
        <ul aria-label="Chart legend" className={clsx("flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-300", (chartHidden || detailsHidden || folded) && "hidden")}>
          {showProfile ? (
            profile ? (
              <>
                <LegendItem swatch={<span className="block h-2.5 w-4 rounded-sm bg-[#FACC15]/70" />}>
                  POC <span className="font-mono text-slate-100">{px(profile.poc)}</span>
                </LegendItem>
                <LegendItem swatch={<span className="block h-2.5 w-4 rounded-sm bg-[#38BDF8]/50" />}>
                  Value area {Math.round(VALUE_AREA_SHARE * 100)}%{" "}
                  <span className="font-mono text-slate-100">
                    {px(profile.val)}–{px(profile.vah)}
                  </span>
                </LegendItem>
              </>
            ) : (
              <LegendItem swatch={<span className="block h-2.5 w-4 rounded-sm bg-slate-500/40" />}>
                Volume profile: no volume yet
              </LegendItem>
            )
          ) : null}
          {past ? null : (
            <LegendItem swatch={<span className="block w-5 border-t-2 border-dashed border-amber-400" />}>
              {!stopOn ? (
                <span className="font-semibold text-amber-300">Stop OFF</span>
              ) : chart?.trailing ? (
                "Moving stop · target"
              ) : chart?.tsl_step ? (
                `Trailing stop · every ₹${chart.tsl_step}`
              ) : (state?.stop_type ?? "ATR") === "TSL" && !chart?.sl_trigger ? (
                "Trailing stop"
              ) : (
                `${chart?.atr_multiplier ?? state?.atr_multiplier ?? 1.5}× ATR stop`
              )}
            </LegendItem>
          )}
          {(
            [
              [showBuyWait, look.pressure.color, false, "Buyers waiting %", "Buyers' share of the orders waiting in the book (buy quantity ÷ buy + sell quantity), from the Most active scans (live and the day's saved scans), 0–100. Each candle carries the latest read taken before it closed; a candle before the day's first read of this stock has none."],
              [showSellWait, look.pressureSell.color, false, "Sellers waiting %", "Sellers' share of the orders waiting in the book = 100 − buyers waiting, from the same Most active reads."],
              [showFlowBuy, look.flow.color, true, "Buyers executed %", "Shares bought at market in each candle ÷ all traded in it, estimated from the per-second prices the bots record (else the candle's shape). What actually traded, next to what is waiting."],
              [showFlowSell, look.flowSell.color, true, "Sellers executed %", "Shares sold at market in each candle = 100 − buyers executed, estimated the same way."],
            ] as const
          ).map(([on, color, dashed, name, help], i) =>
            on ? (
              <LegendItem key={name} swatch={<span className={clsx("block w-5 border-t-2", dashed && "border-dashed")} style={{ borderColor: color }} />}>
                <span className="cursor-help" title={`${help} The 50 line is drawn on the strip, and while the buyers / sellers fade exit is on, its exit levels.`}>
                  {name}
                  {i === 0 && filters?.pressure_exit && filters.pressure_exit_pct != null ? ` · fade exit ${filters.pressure_exit_pct}%` : ""}
                </span>{" "}
                <NewTag id="chart-four-lines" link={false} />
              </LegendItem>
            ) : null
          )}
          {shown(look.bb, Boolean(filters?.use_bollinger) || (filters?.bb_exit ?? "OFF") !== "OFF") ? (
            <LegendItem swatch={<span className="block w-5 border-t-2 border-dashed" style={{ borderColor: look.bb.color }} />}>
              Bollinger {filters?.bb_period ?? 20}/{filters?.bb_std ?? 2}σ
            </LegendItem>
          ) : null}
          {zoneRead.zones.length || zoneRead.note ? (
            <LegendItem swatch={<span className="block h-2.5 w-4 rounded-sm bg-amber-400/40 ring-1 ring-inset ring-amber-400/70" />}>
              <span
                className="cursor-help"
                title={`${zoneWords(zoneRead, px) || "No zone"}. Each level is where the NEXT candle's close would make the SMA 9 slope reach the bot's level (every setting is a minimum, "at least"), worked out from this candle's SMA 9 and the close that drops out of its window. The bot's own reading decides.`}
              >
                {zoneRead.zones.length
                  ? zoneRead.zones[0].rule === "entry"
                    ? "Turn entry zones"
                    : `Exit zone · next close ${zoneRead.zones[0].above ? "≥" : "≤"} ${px(zoneRead.zones[0].level)}`
                  : "Slope zone"}
              </span>
            </LegendItem>
          ) : null}
          {showSlope || filters?.slope_exit ? (
            <LegendItem
              swatch={
                <span className="flex items-end gap-px" aria-hidden>
                  <span className="block h-1.5 w-1 bg-emerald-400/80" />
                  <span className="block h-2.5 w-1 bg-emerald-400/80" />
                  <span className="block h-1 w-1 bg-rose-400/80" />
                </span>
              }
            >
              <span
                className="cursor-help"
                title={`Each bar is the SMA 9 slope: how far the SMA 9 moved over the last ${filters?.slope_lookback ?? 2} candles, in % per candle (green up, red down). Dashed lines: "turn" ±${filters?.slope_turn_pct ?? 0.02}% is the slope exit's level${
                  filters?.vturn_exit ? `; "steep" ±${filters.vturn_move_pct ?? 0.02}% is the V-turn's run level` : ""
                }. Hover the Slope reading above for the arithmetic.`}
              >
                SMA 9 slope strip · turn ±{filters?.slope_turn_pct ?? 0.02}%
                {filters?.vturn_exit ? ` · steep ±${filters.vturn_move_pct ?? 0.02}%` : ""}
                {filters?.slope_minutes ? ` · bot reads ${filters.slope_minutes}-min candles` : ""}
              </span>
            </LegendItem>
          ) : null}
        </ul>
      {detailsHidden || folded ? null : (
      <div className="-mx-3 sm:-mx-4">
      <SteadyHeight resetKey={`${shownSymbol}|${bar}|${past ? "past" : "live"}`}>
      <OhlcLine
        ohlc={ohlc}
        hovering={hoverOhlc != null}
        sma9={sma9}
        sma21={sma21}
        smaMid={smaMid}
        smaNames={{ fast: filters?.sma_fast ?? 9, mid: filters?.sma_medium ?? null, slow: filters?.sma_slow ?? 21 }}
        gap={smaGap}
        vwap={shownVwap}
        rsi={shownRsi}
        adx={shownAdx}
        adxDi={shownDi ? { pdi: shownDi.pdi, mdi: shownDi.mdi } : null}
        adxLevel={filters?.use_adx ? filters.adx_threshold ?? 20 : null}
        macd={shownMacd}
        atr={shownAtr}
        breakoutMult={filters?.breakout_handoff ? filters.breakout_atr_mult ?? 1.8 : null}
        colourRead={colourRead}
        colourWrongSize={filters?.entry_mode === "COLOUR" && Number(filters.pattern_tf ?? 0) !== bar ? Number(filters.pattern_tf ?? 0) : null}
        slope={shownSlope}
        slopeBack={slopeBack}
        slopeTip={slopeTip}
        slopeTag={slopeWords(shownSlope, filters)}
        buyers={showBuyers ? shownBuyers : undefined}
        buyersAt={showBuyers && shownRead ? shownRead.time : null}
        rvol={showBuyers ? shownRead?.rvol ?? null : null}
        valueCr={showBuyers ? shownRead?.value_cr ?? null : null}
        waitQty={showBuyers && shownRead?.buy_qty != null && shownRead?.sell_qty != null ? { buy: shownRead.buy_qty, sell: shownRead.sell_qty } : null}
        flow={shownFlow}
        waitOn={{ buy: showBuyWait, sell: showSellWait }}
        flowOn={{ buy: showFlowBuy, sell: showFlowSell }}
        colors={{
          sma9: look.sma9.color,
          sma21: look.sma21.color,
          vwap: look.vwap.color,
          rsi: look.rsi.color,
          adx: look.adx.color,
          macd: look.macd.color,
          buyers: look.pressure.color,
          sellers: look.pressureSell.color,
          flowBuy: look.flow.color,
          flowSell: look.flowSell.color,
        }}
      />
      {currentDesk() === "mcx" ? null : <ChartDelivery symbol={shownSymbol} hoverDay={istDateKey(ohlc ? Number(ohlc.time) : null)} />}
      {notesHere.length && ohlc ? (
        <CandleWhy notes={notesHere} hovered={Boolean(hoverOhlc) && !shownForming} at={hoverOhlc ? Number(ohlc.time) : null} />
      ) : whyLine && ohlc ? (
        <p className="px-3 pb-1.5 text-xs text-slate-300 sm:px-4" aria-live="off" title="Why the bot took no trade on this candle. Move the mouse over any candle to read it there.">
          <span className="font-semibold text-slate-200">{hoverOhlc ? `At ${istClock(ohlc.time)}` : "Now"}:</span>{" "}
          <span className="text-slate-500">
            ({candleNotes?.length ? "no note from the bot for this candle" : "the bot kept no notes for these candles (an earlier day, or an older backtest: only the newest 50 and starred runs keep them)"}, so this is worked out by the chart and may be incomplete)
          </span>{" "}
          {whyLine}
          {filters?.entry_mode === "FLOW" ? <> <NewTag id="chart-flow-decisions" link={false} /></> : null}
        </p>
      ) : null}
      {lastBlocked ? (
        <p className="px-3 pb-2 text-xs text-slate-300 sm:px-4" role="status">
          <span className="font-semibold text-slate-200">
            Last skipped cross · {istClock(lastBlocked.time)} {lastBlocked.direction === "LONG" ? "BUY" : "SELL"}:
          </span>{" "}
          {lastBlocked.reason}
        </p>
      ) : null}
      </SteadyHeight>
      </div>
      )}
      </div>
      {showNews && shownSymbol ? <StockNewsPanel symbol={shownSymbol} onClose={() => setShowNews(false)} /> : null}
      {showLook && chartHidden ? (
        // The chart is hidden, so there is nothing to float over: a plain block instead.
        <ChartIndicators
          style={look}
          onChange={setLook}
          onReset={resetLook}
          onClose={() => setShowLook(false)}
          stAvailable={Boolean(filters?.st_line)}
          floating={false}
        />
      ) : null}
      <div id={bodyId} className={clsx(chartHidden && "hidden", fills && !chartHidden && "flex min-h-0 flex-1 flex-col")}>
      {measuring ? (
        <MeasureBar
          measure={measure}
          rows={rows}
          snapClose={snapClose}
          defaultQty={state?.position?.qty ?? 1}
          onSnap={setSnapClose}
          onClear={() => setMeasure(NO_MEASURE)}
          onClose={toggleMeasure}
        />
      ) : null}
      <div ref={plotRef} className={clsx("relative", full && "min-h-[200px] flex-1", boxed && "min-h-[80px] flex-1")}>
        {showLook && !chartHidden ? (
          // Floats over the candles (a bottom sheet on phones), so the chart and its dates never move.
          <ChartIndicators
            style={look}
            onChange={setLook}
            onReset={resetLook}
            onClose={() => setShowLook(false)}
            stAvailable={Boolean(filters?.st_line)}
          />
        ) : null}
        <div
          ref={rootRef}
          // On a movable board the chart panel's bottom edge sets this height (see Layout/Board).
          data-panel-sized={fills ? undefined : ""}
          className={clsx("w-full", fills ? "absolute inset-0" : "h-[62svh] min-h-[300px] sm:h-[460px] lg:h-[520px]", measuring && "cursor-crosshair")}
          style={fills || fitH == null ? undefined : { height: fitH }}
        />
        {drillAsk ? (
          <DrillAsk
            at={drillAsk}
            bar={bar}
            before={drillBefore}
            onBefore={setDrillBefore}
            onPick={(size) => void pickDrill(size)}
            onClose={() => setDrillAsk(null)}
          />
        ) : null}
        {tradeTipAt ? (
          <TradeTipCard at={tradeTipAt} width={rootRef.current?.clientWidth ?? 0} height={rootRef.current?.clientHeight ?? 0} />
        ) : null}
        {folded && hoverOhlc && ohlc ? (
          // The folded box hides the reading lines: the candle under the mouse is read here instead.
          <div className="pointer-events-none absolute left-1 top-0 z-[6] rounded bg-[#131722]/85 px-1.5 py-0.5 font-mono text-[11px] text-slate-200">
            {istClock(ohlc.time)} O {px(ohlc.open)} H {px(ohlc.high)} L {px(ohlc.low)} C{" "}
            <span className={ohlc.close >= ohlc.open ? "text-emerald-300" : "text-rose-300"}>{px(ohlc.close)}</span>
            {sma9 != null ? ` · SMA ${filters?.sma_fast ?? 9} ${px(sma9)}` : ""}
            {sma21 != null ? ` · SMA ${filters?.sma_slow ?? 21} ${px(sma21)}` : ""}
          </div>
        ) : null}
        {!view && (
          <div aria-busy="true" aria-label="Loading chart" className="absolute inset-0 z-[5] flex flex-col justify-end gap-2 bg-[#1E222D] p-4">
            <Skeleton className="h-2/3 w-full opacity-60" />
            <Skeleton className="h-1/6 w-full opacity-40" />
          </div>
        )}
        {pos && pnl && !past && (
          <div
            ref={boxRef}
            style={boxPos ? { left: boxPos.x, top: boxPos.y } : undefined}
            className={clsx(
              "pointer-events-none absolute z-10 rounded-lg border border-white/10 bg-[#131722]/90 shadow-lg",
              !boxPos && "left-2 top-2 sm:left-3 sm:top-3",
              boxSmall ? "max-w-[170px] p-1.5" : "max-w-[200px] p-2 sm:max-w-[240px] sm:p-2.5"
            )}
          >
            {/* Drag here to move the box off the candles; the arrow folds it to one line. */}
            <div className="pointer-events-auto flex items-center gap-1">
              <div
                role="button"
                tabIndex={-1}
                aria-label="Drag to move the position box"
                title="Drag to move"
                onPointerDown={startBoxDrag}
                onPointerMove={moveBox}
                onPointerUp={endBoxDrag}
                onPointerCancel={endBoxDrag}
                onDoubleClick={() => {
                  setBoxPos(null);
                  remember(BOX_POS_KEY, "null");
                }}
                className="flex min-w-0 flex-1 cursor-move touch-none select-none items-center gap-1 text-xs uppercase tracking-wider text-slate-400 sm:text-xs"
              >
                <GripHorizontal size={12} aria-hidden className="shrink-0 text-slate-500" />
                <span className="truncate">
                  {pos.direction} {pos.qty.toLocaleString("en-IN")} · entry {px(pos.entry_price)}
                </span>
              </div>
              {boxSmall && onClose ? (
                <button
                  type="button"
                  onClick={onClose}
                  disabled={closing}
                  aria-label="Close position"
                  title="Close this position (asks first)"
                  className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-rose-300 ring-1 ring-inset ring-rose-400/40 hover:bg-rose-500/20 disabled:opacity-50"
                >
                  {closing ? <Loader2 size={12} aria-hidden className="animate-spin" /> : <X size={13} aria-hidden />}
                </button>
              ) : null}
              <button
                type="button"
                onClick={toggleBox}
                aria-label={boxSmall ? "Show stop, target and close" : "Fold the position box"}
                className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-slate-400 hover:bg-white/10 hover:text-slate-100"
              >
                {boxSmall ? <ChevronDown size={14} aria-hidden /> : <ChevronUp size={14} aria-hidden />}
              </button>
            </div>
            <div
              className={clsx(
                "font-mono font-semibold",
                boxSmall ? "text-sm" : "mt-1 text-base leading-6 sm:text-xl",
                pnl.gross >= 0 ? "text-[#26A69A]" : "text-[#EF5350]"
              )}
            >
              {pnl.gross >= 0 ? "+" : ""}
              {inr(pnl.gross)}
            </div>
            {boxSmall ? null : (
            <>
            <div className="font-mono text-xs text-slate-400">
              {pnl.points >= 0 ? "+" : ""}
              {pnl.points.toFixed(2)} pts · {pnl.pct >= 0 ? "+" : ""}
              {pnl.pct.toFixed(2)}%
            </div>
            <dl className="mt-2 space-y-0.5 border-t border-white/10 pt-1.5 font-mono text-xs">
              <div className="flex justify-between gap-3">
                <dt className="font-sans text-amber-300">{pos.tsl_step ? "Trailing stop" : pos.trailing ? "Moving stop" : "Stop"}</dt>
                <dd className="text-right text-slate-200">
                  {slLevel == null ? (
                    <span className="font-sans font-semibold text-amber-300">OFF</span>
                  ) : (
                    <>
                      {px(slLevel)}
                      {slCash != null ? (
                        <span className={slCash >= 0 ? "text-[#26A69A]" : "text-[#EF5350]"}> {signedInr(slCash)}</span>
                      ) : null}
                    </>
                  )}
                </dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="font-sans text-emerald-300">Target</dt>
                <dd className="text-right text-slate-200">
                  {targetLevel == null ? (
                    <span className="font-sans text-slate-400">none</span>
                  ) : (
                    <>
                      {px(targetLevel)}
                      {targetCash != null ? <span className="text-[#26A69A]"> {signedInr(targetCash)}</span> : null}
                    </>
                  )}
                </dd>
              </div>
              {trailNext != null && slLevel != null && pos.tsl_step ? (
                <div className="flex justify-between gap-3" title="The ₹-step trailing stop moves one step once the price is a step past its best since entry">
                  <dt className="whitespace-nowrap font-sans text-amber-300/80">Next trail</dt>
                  <dd className="whitespace-nowrap text-right text-slate-300">
                    {px(trailNext)} → {px(pos.direction === "LONG" ? slLevel + pos.tsl_step : slLevel - pos.tsl_step)}
                  </dd>
                </div>
              ) : null}
            </dl>
            {slLevel != null && pos.tsl_step && state && state.ltp > 0 ? (
              <TrailBar direction={pos.direction} stop={slLevel} ltp={state.ltp} target={targetLevel} next={trailNext} />
            ) : null}
            {onClose || onReverse ? (
              <div className="pointer-events-auto mt-2 flex gap-2">
                {onClose ? (
                  <button
                    type="button"
                    disabled={closing}
                    onClick={onClose}
                    className="min-h-11 flex-1 rounded-md border border-rose-400/50 bg-rose-500/15 px-2 text-sm font-semibold text-rose-200 hover:bg-rose-500/25 disabled:opacity-50 sm:min-h-9"
                  >
                    {closing ? "Working…" : "Close position"}
                  </button>
                ) : null}
                {onReverse ? (
                  <button
                    type="button"
                    disabled={closing}
                    onClick={onReverse}
                    title={`Close this ${pos.direction === "LONG" ? "buy" : "short"} and open a ${pos.direction === "LONG" ? "short" : "buy"} at once (asks first)`}
                    className="min-h-11 flex-1 rounded-md border border-sky-400/50 bg-sky-500/15 px-2 text-sm font-semibold text-sky-200 hover:bg-sky-500/25 disabled:opacity-50 sm:min-h-9"
                  >
                    Reverse
                  </button>
                ) : null}
              </div>
            ) : null}
            </>
            )}
          </div>
        )}
      </div>
      {cutAt != null || cutPick ? (
        <div className="flex flex-wrap items-center gap-2 border-t border-white/5 px-3 py-2 text-xs text-slate-300 sm:px-4">
          {cutAt == null ? (
            <span className="text-amber-200">Click the last candle you want to see. Everything after it will be hidden.</span>
          ) : (
            <>
              <span className="font-semibold text-amber-200">
                Hidden after the {istClock(cutAt)} candle ({istDay(cutAt)})
              </span>
              <button type="button" onClick={() => cutStep(-1)} className="min-h-9 rounded-md px-2 ring-1 ring-inset ring-white/10 hover:bg-white/5" title="Hide one more candle">
                ‹ Candle
              </button>
              <button type="button" onClick={() => cutStep(1)} className="min-h-9 rounded-md px-2 ring-1 ring-inset ring-white/10 hover:bg-white/5" title="Reveal the next candle">
                Candle ›
              </button>
              <button
                type="button"
                disabled={!cutPrevOrder}
                onClick={() => cutBeforeOrder(cutPrevOrder)}
                className="min-h-9 rounded-md px-2 ring-1 ring-inset ring-white/10 hover:bg-white/5 disabled:opacity-40"
                title="Go back to just before the previous entry or exit"
              >
                ‹ Before previous order
              </button>
              <button
                type="button"
                disabled={!cutNextOrder}
                onClick={() => cutBeforeOrder(cutNextOrder)}
                className="min-h-9 rounded-md px-2 ring-1 ring-inset ring-white/10 hover:bg-white/5 disabled:opacity-40"
                title="Jump to the last candle that closed before the next entry or exit: what the bot had seen when it decided"
              >
                Before next order ›
              </button>
              <button type="button" onClick={() => setCutPick(true)} className="min-h-9 rounded-md px-2 ring-1 ring-inset ring-white/10 hover:bg-white/5">
                Pick another candle
              </button>
              <span className="text-slate-400">
                {cutNextOrder
                  ? `Next hidden order: ${cutNextOrder.kind === "ENTRY" ? (cutNextOrder.direction === "LONG" ? "buy" : "sell") : "exit"} at ${istClock(cutNextOrder.time)}. Press Candle › to reveal it.`
                  : "No more orders after this point."}
              </span>
            </>
          )}
        </div>
      ) : null}
      <DrillPanel drill={drill} loading={drillLoading} error={drillError} onClear={clearDrill} />
      {/* Under the dates, like Groww's range buttons. */}
      {folded ? (
        pastError ? <p role="status" className="shrink-0 px-1.5 py-0.5 text-xs text-amber-200">{pastError}</p> : null
      ) : (
      <RangeBar
        range={range}
        past={past}
        loading={loadingPast}
        error={pastError}
        onChange={setRange}
        onLoad={loadPast}
        onLive={backToLive}
      />
      )}
      </div>
      {showTable ? (
        <div className={clsx(boxed ? "max-h-[45%] shrink-0 overflow-auto" : full && "max-h-[40dvh] shrink-0 overflow-auto")}>
        <ChartDataTable
          candles={rows}
          markers={view?.markers ?? NO_MARKERS}
          trades={allTrades ?? trades}
          snap={snapToBar}
          symbol={(past?.symbol ?? state?.symbol ?? "").toUpperCase()}
          barLabel={barWords(bar)}
          barSeconds={bar * 60}
          pressure={view?.pressure}
          source={past ? "Past view" : state?.mode === "REPLAY" ? "Replay" : state?.mode === "LIVE" ? "Live" : "Paper"}
        />
        </div>
      ) : null}
    </section>
  );
}

const PRESETS: { label: string; days: number }[] = [
  { label: "Today", days: 0 },
  { label: "5 days", days: 4 },
  { label: "30 days", days: 29 },
];

function RangeBar({
  range,
  past,
  loading,
  error,
  onChange,
  onLoad,
  onLive,
}: {
  range: { from: string; to: string };
  past: { from: string; to: string; candles: Candle[] } | null;
  loading: boolean;
  error: string | null;
  onChange: (next: { from: string; to: string }) => void;
  onLoad: (next: { from: string; to: string }) => void;
  onLive: () => void;
}) {
  const [custom, setCustom] = useState(false);
  const max = istInput(new Date());
  const submit = (e: FormEvent) => {
    e.preventDefault();
    onLoad(range);
  };
  const chip = (active: boolean) =>
    clsx(
      "min-h-9 rounded-md px-2.5 text-xs font-semibold ring-1 ring-inset disabled:opacity-50",
      active ? "bg-sky-400/15 text-accentSky ring-sky-400/40" : "text-slate-300 ring-white/10 hover:bg-white/5"
    );
  return (
    <div className="border-t border-white/5 px-3 py-2 sm:px-4">
      {/* One row under the dates, like Groww's range buttons: live, the quick ranges, and your own dates. */}
      <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Chart range">
        <button type="button" onClick={onLive} disabled={!past} aria-pressed={!past} className={chip(!past)} title="Follow the live candles">
          <span className="flex items-center gap-1">
            <Radio size={13} aria-hidden />
            Live
          </span>
        </button>
        {PRESETS.map((p) => (
          <button key={p.label} type="button" disabled={loading} onClick={() => onLoad(presetRange(p.days))} className={chip(false)}>
            {p.label}
          </button>
        ))}
        <button
          type="button"
          onClick={() => setCustom((v) => !v)}
          aria-expanded={custom}
          aria-controls="sma-chart-dates"
          className={chip(custom)}
          title="Pick your own from and to dates (IST)"
        >
          <span className="flex items-center gap-1">
            <History size={13} aria-hidden />
            Dates…
          </span>
        </button>
        {loading ? <Loader2 size={14} aria-hidden className="animate-spin text-slate-400" /> : null}
        {past ? (
          <span className="ml-auto text-xs text-slate-400">
            {past.candles.length.toLocaleString("en-IN")} candles · {rangeLabel(past.from, past.to)} · live paused
          </span>
        ) : null}
      </div>
      {custom ? (
        <form id="sma-chart-dates" onSubmit={submit} aria-label="Past candles" className="mt-2 flex flex-wrap items-end gap-2">
          <label className="flex min-w-0 basis-full flex-col gap-0.5 text-xs font-medium uppercase tracking-wider text-slate-400 sm:basis-auto">
            From (IST)
            <input
              type="datetime-local"
              value={range.from}
              max={max}
              onChange={(e) => onChange({ ...range, from: e.target.value })}
              className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 font-mono text-sm normal-case tracking-normal text-slate-100 [color-scheme:dark]"
            />
          </label>
          <label className="flex min-w-0 basis-full flex-col gap-0.5 text-xs font-medium uppercase tracking-wider text-slate-400 sm:basis-auto">
            To (IST)
            <input
              type="datetime-local"
              value={range.to}
              max={max}
              onChange={(e) => onChange({ ...range, to: e.target.value })}
              className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 font-mono text-sm normal-case tracking-normal text-slate-100 [color-scheme:dark]"
            />
          </label>
          <button
            type="submit"
            disabled={loading}
            className="flex min-h-9 items-center gap-1.5 rounded-md bg-violet-500/20 px-3 text-sm font-semibold text-violet-100 ring-1 ring-inset ring-violet-400/40 hover:bg-violet-500/30 disabled:opacity-50"
          >
            {loading ? <Loader2 size={14} aria-hidden className="animate-spin" /> : <History size={14} aria-hidden />}
            {loading ? "Loading…" : "Show candles"}
          </button>
        </form>
      ) : null}
      {error ? (
        <p role="alert" className="mt-1.5 text-xs text-rose-300">
          {error}
        </p>
      ) : null}
    </div>
  );
}

function MeasureBar({
  measure,
  rows,
  snapClose,
  defaultQty,
  onSnap,
  onClear,
  onClose,
}: {
  measure: Measure;
  rows: Candle[];
  snapClose: boolean;
  defaultQty: number;
  onSnap: (on: boolean) => void;
  onClear: () => void;
  onClose: () => void;
}) {
  const [qtyText, setQtyText] = useState(String(defaultQty || 1));
  const qty = Math.max(0, Math.floor(Number(qtyText) || 0));
  const { a, b } = measure;
  let body: ReactNode;
  if (!a) {
    body = <span className="text-amber-200">Click the start candle on the chart.</span>;
  } else if (!b) {
    body = (
      <span>
        <span className="text-slate-400">Start</span> {istStamp(a.time)} · <span className="text-slate-100">{px(a.price)}</span>
        <span className="text-amber-200"> — now click the end candle.</span>
      </span>
    );
  } else {
    const points = b.price - a.price;
    const pct = a.price ? (points / a.price) * 100 : 0;
    const ia = rows.findIndex((c) => c.time === a.time);
    const ib = rows.findIndex((c) => c.time === b.time);
    const bars = ia >= 0 && ib >= 0 ? Math.abs(ib - ia) : null;
    const long = points * qty;
    const short = -points * qty;
    const tone = (v: number) => (v > 0 ? "text-emerald-300" : v < 0 ? "text-rose-300" : "text-slate-200");
    const sign = (v: number) => (v > 0 ? "+" : "");
    body = (
      <>
        <span className="whitespace-nowrap">
          <span className="text-slate-400">Start</span> {istStamp(a.time)} · <span className="text-slate-100">{px(a.price)}</span>
        </span>
        <span className="whitespace-nowrap">
          <span className="text-slate-400">End</span> {istStamp(b.time)} · <span className="text-slate-100">{px(b.price)}</span>
        </span>
        <span className={clsx("whitespace-nowrap font-semibold", tone(points))}>
          {sign(points)}
          {points.toFixed(2)} pts ({sign(pct)}
          {pct.toFixed(2)}%)
        </span>
        <span className="whitespace-nowrap text-slate-300">
          {bars != null ? `${bars} bar${bars === 1 ? "" : "s"} · ` : ""}
          {spanText(b.time - a.time)}
        </span>
        <span className="whitespace-nowrap">
          <span className="text-slate-400">Long</span> <span className={clsx("font-semibold", tone(long))}>{sign(long)}{inr(long)}</span>
        </span>
        <span className="whitespace-nowrap">
          <span className="text-slate-400">Short</span> <span className={clsx("font-semibold", tone(short))}>{sign(short)}{inr(short)}</span>
        </span>
        <span className="whitespace-nowrap text-xs text-slate-400">gross, before charges</span>
      </>
    );
  }
  return (
    <div
      role="region"
      aria-label="Measure"
      className="flex flex-wrap items-center gap-x-3 gap-y-1.5 border-t border-amber-400/20 bg-amber-400/[0.04] px-3 py-2 font-mono text-xs sm:px-4"
    >
      <span className="flex items-center gap-1 font-sans font-semibold text-amber-200">
        <Ruler size={13} aria-hidden /> Measure
      </span>
      {body}
      <span className="ml-auto flex flex-wrap items-center gap-2 font-sans">
        <label className="flex items-center gap-1 text-slate-400">
          Qty
          <input
            inputMode="numeric"
            value={qtyText}
            onChange={(e) => setQtyText(e.target.value.replace(/[^0-9]/g, ""))}
            className="min-h-9 w-16 rounded-md border border-white/15 bg-black/30 px-2 font-mono text-slate-100"
            aria-label="Quantity for the P&L"
          />
        </label>
        <label
          className="flex items-center gap-1 text-slate-300"
          title="Off: the exact price where you click. On: the clicked candle's close."
        >
          <input type="checkbox" checked={snapClose} onChange={(e) => onSnap(e.target.checked)} className="accent-amber-400" />
          Snap to close
        </label>
        <button
          type="button"
          onClick={onClear}
          disabled={!a}
          className="min-h-9 rounded-md px-2 text-slate-300 ring-1 ring-inset ring-white/10 hover:bg-white/5 disabled:opacity-40"
        >
          Clear
        </button>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close measure"
          className="flex min-h-9 min-w-8 items-center justify-center rounded-md text-slate-300 ring-1 ring-inset ring-white/10 hover:bg-white/5"
        >
          <X size={14} aria-hidden />
        </button>
      </span>
    </div>
  );
}

/** The candle under the mouse (else the latest): OHLC, change, and the SMA 9 / SMA 21
 *  readings with their gap % — the number the gap filter and gap mode read. */
function OhlcLine({
  ohlc,
  hovering,
  sma9,
  sma21,
  smaMid,
  smaNames,
  gap,
  vwap,
  rsi,
  adx,
  adxDi,
  adxLevel,
  macd,
  atr,
  breakoutMult,
  colourRead,
  colourWrongSize,
  slope,
  slopeBack,
  slopeTip,
  slopeTag,
  buyers,
  buyersAt,
  rvol,
  valueCr,
  waitQty,
  flow,
  waitOn,
  flowOn,
  colors,
}: {
  ohlc: Ohlc | null;
  hovering: boolean;
  sma9: number | null;
  sma21: number | null;
  /** The medium SMA in three-line mode (null = no third line). */
  smaMid?: number | null;
  /** The SMA lengths, so the lines are named by what they are (9 / 21 / 50). */
  smaNames?: { fast: number; mid: number | null; slow: number };
  gap: number | null;
  vwap: number | null;
  rsi: number | null;
  /** ADX 14 / MACD of this candle while their strip is on (undefined = strip off: not shown). */
  adx?: number | null;
  /** +DI / −DI of this candle (which way the trend is) while the ADX strip is on. */
  adxDi?: { pdi: number; mdi: number } | null;
  /** The ADX check's level while it is on. */
  adxLevel?: number | null;
  macd?: { line: number; signal: number; hist: number } | null;
  /** ATR 14 of this candle (else the last closed one). */
  atr: number | null;
  /** The breakout hand-off's height rule in ATRs while it is on (null = off). */
  breakoutMult: number | null;
  /** Candle colour mode: this candle's body against the colour rules' floors (null = not colour mode / other size). */
  colourRead: ColourBodyRead | null;
  /** The colour candle size when the chart shows another size (the body reading needs that size). */
  colourWrongSize: number | null;
  slope: number | null;
  slopeBack: number;
  /** The slope's arithmetic with this candle's numbers (tooltip). */
  slopeTip: string;
  /** The slope in a word against the bot's levels: flat / rising / falling / steep. */
  slopeTag: { tag: string; cls: string };
  /** Buyers' share of the waiting orders on this candle (undefined = the strip is off). */
  buyers?: number | null;
  /** When that buyers % was read (epoch seconds): which Most active scan it came from. */
  buyersAt?: number | null;
  /** Volume vs usual (×) and money traded (₹ crore) from that same Most active read. */
  rvol?: number | null;
  valueCr?: number | null;
  /** Total quantity waiting to buy / sell at that read (Groww's bid / ask total). */
  waitQty?: { buy: number; sell: number } | null;
  /** This candle's executed buy / sell split, estimated (undefined = not shown). */
  flow?: FlowRead | null;
  /** Which of the four strip lines are on (waiting buyers / sellers, executed buyers / sellers). */
  waitOn?: { buy: boolean; sell: boolean };
  flowOn?: { buy: boolean; sell: boolean };
  colors: { sma9: string; sma21: string; vwap: string; rsi: string; adx?: string; macd?: string; buyers: string; sellers: string; flowBuy: string; flowSell: string };
}) {
  if (!ohlc) return null;
  const change = ohlc.prevClose != null ? ohlc.close - ohlc.prevClose : ohlc.close - ohlc.open;
  const base = ohlc.prevClose ?? ohlc.open;
  const pct = base ? (change / base) * 100 : 0;
  const tone = ohlc.close >= ohlc.open ? "text-emerald-300" : "text-rose-300";
  const cell = (label: string, value: number) => (
    <span className="whitespace-nowrap">
      <span className="text-slate-400">{label}</span> <span className={tone}>{px(value)}</span>
    </span>
  );
  return (
    <div
      aria-live="off"
      className="flex flex-wrap items-center gap-x-3 gap-y-0.5 border-t border-white/5 px-3 py-1.5 font-mono text-xs sm:px-4"
    >
      <span className="whitespace-nowrap text-slate-300">
        {istStamp(ohlc.time)}
        {hovering ? "" : " · latest"}
      </span>
      {cell("O", ohlc.open)}
      {cell("H", ohlc.high)}
      {cell("L", ohlc.low)}
      {cell("C", ohlc.close)}
      <span className={clsx("whitespace-nowrap", change >= 0 ? "text-emerald-300" : "text-rose-300")}>
        {change >= 0 ? "+" : ""}
        {change.toFixed(2)} ({pct >= 0 ? "+" : ""}
        {pct.toFixed(2)}%)
      </span>
      <span className="whitespace-nowrap">
        <LineKey color={colors.sma9}>SMA {smaNames?.fast ?? 9}</LineKey> <span className="text-slate-100">{px(sma9)}</span>
      </span>
      {smaNames?.mid ? (
        <span className="whitespace-nowrap">
          <LineKey color={MID_LINE_COLOR}>SMA {smaNames.mid}</LineKey> <span className="text-slate-100">{px(smaMid ?? null)}</span>
        </span>
      ) : null}
      <span className="whitespace-nowrap">
        <LineKey color={colors.sma21}>SMA {smaNames?.slow ?? 21}</LineKey> <span className="text-slate-100">{px(sma21)}</span>
      </span>
      <span className="whitespace-nowrap">
        <span className="text-slate-400">Gap</span>{" "}
        <span className={clsx(gap == null ? "text-slate-400" : gap >= 0 ? "text-emerald-300" : "text-rose-300")}>
          {gap == null ? "—" : `${gap >= 0 ? "+" : ""}${gap.toFixed(3)}%`}
        </span>
      </span>
      <span className="whitespace-nowrap">
        <LineKey color={colors.vwap}>VWAP</LineKey> <span className="text-slate-100">{px(vwap)}</span>
      </span>
      <span className="whitespace-nowrap">
        <LineKey color={colors.rsi}>RSI</LineKey>{" "}
        <span className="text-slate-100">{rsi == null ? "—" : rsi.toFixed(1)}</span>
      </span>
      {adx !== undefined ? (
        <span className="whitespace-nowrap" title={adxLevel != null ? `The ADX check needs at least ${adxLevel} to enter` : "ADX 14: how strong the trend is (not its way)"}>
          <LineKey color={colors.adx ?? "#FBBF24"}>ADX</LineKey>{" "}
          <span className={clsx(adx == null ? "text-slate-400" : adxLevel != null ? (adx >= adxLevel ? "text-emerald-300" : "text-rose-300") : "text-slate-100")}>
            {adx == null ? "—" : adx.toFixed(1)}
          </span>
          {adxLevel != null ? <span className="text-slate-400"> / {adxLevel}</span> : null}
          {adxDi ? (
            <span className={adxDi.pdi >= adxDi.mdi ? "text-emerald-300" : "text-rose-300"} title="+DI above −DI: the trend is up (green bars); below: down (red bars)">
              {" "}
              +DI {adxDi.pdi.toFixed(1)} −DI {adxDi.mdi.toFixed(1)}
            </span>
          ) : null}
        </span>
      ) : null}
      {macd !== undefined ? (
        <span className="whitespace-nowrap" title="MACD line − its signal line = the histogram. Above zero: buys pass the MACD check; below: sells.">
          <LineKey color={colors.macd ?? "#38BDF8"}>MACD</LineKey>{" "}
          {macd == null ? (
            <span className="text-slate-400">— (not ready)</span>
          ) : (
            <>
              <span className="text-slate-100">{macd.line.toFixed(2)}</span>
              <span className="text-slate-400"> sig {macd.signal.toFixed(2)} hist </span>
              <span className={macd.hist >= 0 ? "text-emerald-300" : "text-rose-300"}>
                {macd.hist >= 0 ? "+" : ""}
                {macd.hist.toFixed(2)}
              </span>
            </>
          )}
        </span>
      ) : null}
      {(() => {
        const height = ohlc.high - ohlc.low;
        const times = atr != null && atr > 0 ? height / atr : null;
        const tall = breakoutMult != null && times != null && times >= breakoutMult;
        const tip =
          atr == null
            ? "ATR 14 is not formed yet"
            : `ATR 14 = ${atr.toFixed(2)}: the average candle range (Wilder, 14 candles). This candle is ${height.toFixed(2)} high to low = ${times?.toFixed(2)}× ATR.` +
              (breakoutMult != null
                ? ` The breakout hand-off needs at least ${breakoutMult}× ATR${tall ? " (tall enough; it also needs the SMA gap or the volume)" : " (not tall enough)"}.`
                : "");
        return (
          <span className="cursor-help whitespace-nowrap" title={tip}>
            <span className="text-slate-400">ATR</span> <span className="text-slate-100">{atr == null ? "—" : atr.toFixed(2)}</span>{" "}
            <span className="text-slate-400">Size</span>{" "}
            <span className={clsx(tall ? "font-semibold text-amber-300" : "text-slate-100")}>
              {height.toFixed(2)}
              {times == null ? "" : ` = ${times.toFixed(2)}× ATR`}
            </span>
            {breakoutMult != null ? <span className="ml-1 font-sans text-[11px] text-slate-400">(breakout ≥ {breakoutMult}×)</span> : null}
          </span>
        );
      })()}
      {colourRead ? (
        <span className="cursor-help whitespace-nowrap" title={colourBodyTip(colourRead)}>
          <span className="text-slate-400">{colourRead.ha ? "HA body" : "Body"}</span>{" "}
          <span className={colourRead.colour === "green" ? "text-emerald-300" : colourRead.colour === "red" ? "text-rose-300" : "text-slate-100"}>
            {bodyText(colourRead.rs, colourRead.pct, colourRead.atr)}
          </span>{" "}
          <span className="text-slate-400">{colourRead.closeByExitRule ? "· exit needs" : "· close needs"}</span>{" "}
          {colourRead.close.rs > 0 ? (
            <span className={colourRead.close.ok ? "text-emerald-300" : "font-semibold text-amber-300"}>
              ≥ {bodyText(colourRead.close.rs, colourRead.close.pct, colourRead.close.atr)} {colourRead.close.ok ? "✓" : "✗ too small"}
            </span>
          ) : (
            <span className="text-slate-300">any body</span>
          )}
          {colourRead.entry && colourRead.entry.rs > 0 ? (
            <>
              {" "}
              <span className="text-slate-400">· entry needs</span>{" "}
              <span className={colourRead.entry.ok ? "text-emerald-300" : "text-slate-300"}>
                ≥ {bodyText(colourRead.entry.rs, colourRead.entry.pct, colourRead.entry.atr)} {colourRead.entry.ok ? "✓" : "✗"}
              </span>
            </>
          ) : null}{" "}
          <NewTag id="chart-colour-body" link={false} />
        </span>
      ) : colourWrongSize ? (
        <span className="whitespace-nowrap font-sans text-[11px] text-slate-400" title="The candle colour rules read their own candle size; switch the chart to it to see each candle's body against the bot's floors.">
          Colour body: switch the chart to {colourWrongSize}-min candles
        </span>
      ) : null}
      <span className="cursor-help whitespace-nowrap" title={slopeTip || `SMA 9 slope: its move over the last ${slopeBack} candles, in % per candle`}>
        <span className="text-slate-400">Slope</span>{" "}
        <span className={clsx(slope == null ? "text-slate-400" : slope >= 0 ? "text-emerald-300" : "text-rose-300")}>
          {slope == null ? "—" : `${slope >= 0 ? "+" : ""}${slope.toFixed(3)}%/c`}
        </span>
        {slopeTag.tag ? <span className={clsx("ml-1 font-sans text-[11px]", slopeTag.cls)}>{slopeTag.tag}</span> : null}
      </span>
      {buyers !== undefined ? (
        <span
          className="cursor-help whitespace-nowrap"
          title="Buyers' share of the waiting orders (buy quantity ÷ buy + sell quantity) from the latest Most active scan read before this candle closed. Sellers % = 100 − buyers %. The scan reads the order book every few minutes, so it steps."
        >
          {waitOn?.buy !== false ? (
            <>
              <LineKey color={colors.buyers}>Buyers waiting</LineKey>{" "}
              <span className={clsx(buyers == null ? "text-slate-400" : buyers >= 50 ? "text-emerald-300" : "text-slate-100")}>
                {buyers == null ? "—" : `${buyers.toFixed(0)}%`}
              </span>{" "}
            </>
          ) : null}
          {waitOn?.sell !== false ? (
            <>
              <LineKey color={colors.sellers}>Sellers waiting</LineKey>{" "}
              <span className={clsx(buyers == null ? "text-slate-400" : buyers < 50 ? "text-rose-300" : "text-slate-100")}>
                {buyers == null ? "—" : `${(100 - buyers).toFixed(0)}%`}
              </span>
            </>
          ) : null}
          {buyers == null ? <span className="font-sans text-[11px] text-slate-400"> (no Most active read of this stock before this candle closed)</span> : null}
          {buyers != null && waitQty ? (
            <span className="text-slate-300" title={`Waiting to buy ${waitQty.buy.toLocaleString("en-IN")} shares · waiting to sell ${waitQty.sell.toLocaleString("en-IN")} shares (Groww's bid / ask total)`}>
              {" "}
              (buy <span className="text-emerald-300">{qtyShort(waitQty.buy)}</span> · sell <span className="text-rose-300">{qtyShort(waitQty.sell)}</span>){" "}
              <NewTag id="waiting-qty" link={false} />
            </span>
          ) : null}
          {buyers != null && buyersAt ? (
            <span className="text-slate-400">
              {" "}
              (read {readClock(buyersAt)}) <NewTag id="chart-buyers-read-time" link={false} />
            </span>
          ) : null}
        </span>
      ) : null}
      {buyers !== undefined && buyers != null && (rvol != null || valueCr != null) ? (
        <span
          className="cursor-help whitespace-nowrap"
          title="From the same Most active read: today's volume so far against the usual volume by that time on earlier sessions (2× = twice the usual), and the money traded in the stock today so far."
        >
          <span className="text-slate-400">Vol vs usual</span>{" "}
          <span className={clsx(rvol == null ? "text-slate-400" : rvol >= 2 ? "text-amber-300" : "text-slate-100")}>
            {rvol == null ? "—" : `${rvol.toFixed(1)}×`}
          </span>{" "}
          <span className="text-slate-400">Money</span>{" "}
          <span className="text-slate-100">{valueCr == null ? "—" : `₹${valueCr >= 100 ? valueCr.toFixed(0) : valueCr.toFixed(1)} cr`}</span>{" "}
          <NewTag id="chart-rvol-money" link={false} />
        </span>
      ) : null}
      {flow !== undefined ? (
        <span
          className="cursor-help whitespace-nowrap"
          title="Shares bought vs sold at market in this candle, estimated: Groww gives no trade-by-trade list, so each minute's volume is split by how often the price ticked up vs down in the seconds the bots recorded ('ticks'), else by the candle's shape ('candles'). Buyers % above is the orders still waiting; this is what traded."
        >
          {flowOn?.buy !== false ? (
            <>
              <LineKey color={colors.flowBuy}>Buyers executed</LineKey>{" "}
              <span className={clsx(flow == null ? "text-slate-400" : flow.buyPct >= 50 ? "text-emerald-300" : "text-slate-100")}>
                {flow == null ? "—" : `${flow.buyPct.toFixed(0)}%`}
              </span>{" "}
            </>
          ) : null}
          {flowOn?.sell !== false ? (
            <>
              <LineKey color={colors.flowSell}>Sellers executed</LineKey>{" "}
              <span className={clsx(flow == null ? "text-slate-400" : flow.buyPct < 50 ? "text-rose-300" : "text-slate-100")}>
                {flow == null ? "—" : `${(100 - flow.buyPct).toFixed(0)}%`}
              </span>{" "}
            </>
          ) : null}
          <span className="text-slate-400">{flow == null ? "(no volume known in this candle)" : `(${flow.src})`}</span>{" "}
          <NewTag id="chart-executed-flow" link={false} />
        </span>
      ) : null}
    </div>
  );
}

function LegendItem({ swatch, children }: { swatch: ReactNode; children: ReactNode }) {
  return (
    <li className="flex items-center gap-1.5 whitespace-nowrap">
      <span aria-hidden className="flex w-5 items-center justify-center">
        {swatch}
      </span>
      {children}
    </li>
  );
}

/** The hover card on a B / S / X label: entry and exit price and time, SMA gap %, and P&L. */
function TradeTipCard({ at, width, height }: { at: { box: TradeBox; x: number; y: number }; width: number; height: number }) {
  const t = at.box.tip;
  const cardW = 236;
  const cardH = 240 + (t.entryFlow ? 60 : 0) + (t.exitFlow ? 40 : 0);
  const hhmm = (sec?: number) =>
    sec == null ? "—" : new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(sec * 1000));
  // Beside the pointer, flipped to the other side near the right or bottom edge, and kept inside the chart.
  const left = at.x + 14 + cardW > width ? Math.max(4, at.x - 14 - cardW) : at.x + 14;
  const below = at.y + 14 + cardH <= height;
  const top = Math.max(4, Math.min(below ? at.y + 14 : at.y - 14 - cardH, height - cardH - 4));
  const money = (v: number | null) => (v == null ? "—" : `${v >= 0 ? "+" : "−"}${inr(Math.abs(v))}`);
  const tone = (v: number | null) => (v == null ? "text-slate-300" : v >= 0 ? "text-emerald-300" : "text-rose-300");
  const pct = (v: number | null) => (v == null ? "—" : `${v >= 0 ? "+" : ""}${v.toFixed(3)}%`);
  const when = (sec: number | null) =>
    sec == null
      ? ""
      : new Intl.DateTimeFormat("en-IN", {
          timeZone: "Asia/Kolkata",
          day: "2-digit",
          month: "short",
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false,
        }).format(new Date(sec * 1000));
  const side = t.direction === "SHORT" ? "Short" : "Buy";
  const reason = t.reason ? REASON_SHORT[t.reason] ?? t.reason.replace(/_/g, " ").toLowerCase() : null;
  const pctMove = t.points != null && t.entryPrice ? (t.points / t.entryPrice) * 100 : null;
  const row = (label: ReactNode, value: ReactNode, cls = "text-slate-100") => (
    <div className="flex items-baseline justify-between gap-3">
      <span className="text-slate-400">{label}</span>
      <span className={clsx("text-right font-mono tabular-nums", cls)}>{value}</span>
    </div>
  );
  return (
    <div
      role="tooltip"
      className="pointer-events-none absolute z-20 space-y-1 rounded-lg border border-white/10 bg-[#1E222D] p-2.5 text-xs shadow-xl"
      style={{ left, top, width: cardW }}
    >
      <div className="flex items-center justify-between gap-2 text-xs font-semibold text-slate-100">
        <span>
          {side} {t.ref ?? ""}
          {t.flipped ? <span className="ml-1 text-xs font-normal text-amber-300">flipped</span> : null}
        </span>
        <span className={clsx("rounded px-1.5 py-0.5 text-xs font-semibold", t.open ? "bg-slate-500/30 text-slate-200" : "bg-white/10 text-slate-300")}>
          {t.open ? "Open" : "Closed"}
        </span>
      </div>
      {row("Entry", t.entryPrice == null ? "—" : px(t.entryPrice))}
      {t.entryTime != null ? row("", `${when(t.entryTime)}${t.entryReason ? ` · ${t.entryReason}` : ""}`, "text-slate-400") : null}
      {t.open ? row("Exit", "still open", "text-slate-400") : row("Exit", t.exitPrice == null ? "—" : px(t.exitPrice))}
      {!t.open && t.exitTime != null ? row("", `${when(t.exitTime)}${reason ? ` · ${reason}` : ""}`, "text-slate-400") : null}
      {t.qty ? row("Qty", String(t.qty)) : null}
      {row("SMA gap at entry", pct(t.gapEntry), tone(t.gapEntry))}
      {t.entryFlow?.buy != null ? (
        <>
          {row(<>Executed at entry <NewTag id="trade-entry-reads" link={false} /></>, `B ${t.entryFlow.buy.toFixed(0)}% · S ${(100 - t.entryFlow.buy).toFixed(0)}%`, "text-sky-200")}
          {row("", `${hhmm(t.entryFlow.from)}–${hhmm(t.entryFlow.to)} before the order${t.entryFlow.src ? ` · ${t.entryFlow.src}` : ""}`, "text-slate-400")}
        </>
      ) : null}
      {t.entryFlow?.wait_buy != null
        ? row("Waiting at entry", `B ${t.entryFlow.wait_buy.toFixed(0)}% · S ${(100 - t.entryFlow.wait_buy).toFixed(0)}% (read ${hhmm(t.entryFlow.read_at)})`, "text-amber-200")
        : null}
      {t.exitFlow?.buy != null ? (
        <>
          {row("Executed at exit", `B ${t.exitFlow.buy.toFixed(0)}% · S ${(100 - t.exitFlow.buy).toFixed(0)}%`, "text-sky-200")}
          {row("", `${hhmm(t.exitFlow.from)}–${hhmm(t.exitFlow.to)} before the exit${t.exitFlow.src ? ` · ${t.exitFlow.src}` : ""}`, "text-slate-400")}
        </>
      ) : null}
      {row(t.open ? "SMA gap now" : "SMA gap at exit", pct(t.gapExit), tone(t.gapExit))}
      {row(
        "Points",
        t.points == null ? "—" : `${t.points >= 0 ? "+" : ""}${t.points.toFixed(2)}${pctMove != null ? ` (${pctMove >= 0 ? "+" : ""}${pctMove.toFixed(2)}%)` : ""}`,
        tone(t.points)
      )}
      {t.open ? (
        row("P&L now (before charges)", money(t.gross), clsx("font-semibold", tone(t.gross)))
      ) : (
        <>
          {row("P&L (before charges)", money(t.gross ?? t.net), clsx("font-semibold", tone(t.gross ?? t.net)))}
          {t.charges != null ? row("Charges (not taken off)", inr(t.charges), "text-amber-300") : null}
        </>
      )}
    </div>
  );
}

/** The trailing stop's window in one line: the stop at the left, the target (else twice the stop distance) at the
 * right, the price between them and a tick where the next trail step fires. Moves with every state refresh. */
function TrailBar({ direction, stop, ltp, target, next }: { direction: "LONG" | "SHORT"; stop: number; ltp: number; target: number | null; next: number | null }) {
  const far = target ?? stop + (ltp - stop) * 2;
  const span = Math.abs(far - stop) || 1;
  const at = Math.min(100, Math.max(0, (Math.abs(ltp - stop) / span) * 100));
  const nextAt = next != null ? Math.min(100, Math.max(0, (Math.abs(next - stop) / span) * 100)) : null;
  const room = (ltp - stop) * (direction === "LONG" ? 1 : -1);
  return (
    <div className="mt-1.5" title={`Stop ${px(stop)} · price ${px(ltp)}${target != null ? ` · target ${px(target)}` : ""}${next != null ? ` · next trail at ${px(next)}` : ""}`}>
      <div className="relative h-1.5 rounded-full bg-slate-700/70">
        <div className="absolute inset-y-0 left-0 rounded-full bg-amber-400/60 transition-[width] duration-500" style={{ width: `${at}%` }} />
        {nextAt != null ? <div className="absolute -top-0.5 h-2.5 w-0.5 bg-amber-300/80 transition-[left] duration-500" style={{ left: `${nextAt}%` }} /> : null}
        <div className="absolute -top-[3px] h-3 w-[3px] rounded bg-sky-300 transition-[left] duration-500" style={{ left: `calc(${at}% - 1px)` }} />
      </div>
      <div className="mt-0.5 flex justify-between font-mono text-[10px] text-slate-400">
        <span>{room >= 0 ? `+₹${room.toFixed(2)} from the stop` : `₹${Math.abs(room).toFixed(2)} through it`}</span>
        <span>{target != null ? `${px(target)} target` : "no target"}</span>
      </div>
    </div>
  );
}

/** A legend label: the line's own colour as a short bar (the user picks it, and a pale one is unreadable as text on
 *  white), the name in the ordinary label colour. */
function LineKey({ color, children }: { color: string; children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1 text-slate-300">
      <span aria-hidden className="inline-block h-0.5 w-3 rounded-full" style={{ backgroundColor: color }} />
      {children}
    </span>
  );
}

/** "09:52" IST from epoch seconds: when a Most active scan read the stock's order book. */
function readClock(epoch: number): string {
  return new Date(epoch * 1000).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
}
