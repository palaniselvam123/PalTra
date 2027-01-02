"use client";

import { ByGap, ByTrend, HandoffSection } from "./HandoffTrail";
import { NewsRun, newsTagsText } from "./NewsRun";
import { TrendReadings } from "./TrendReadings";
import { Fragment, type MouseEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight, FastForward, FileDown, LineChart, ListPlus, Loader2, Play, RotateCcw, Star, Trash2 } from "lucide-react";
import { BacktestQueuePanel } from "@/components/Scalp/BacktestQueue";
import clsx from "clsx";
import { readReverse } from "@/components/Terminal/ReverseOwnSettings";
import { MCX_REPLAY_BOT, replayBotName, inr, replayStartBody, smaApi, type DaySwing, type ReplayCapitalPeak, type ReplayDayRow, type ReplayOrigin, type ReplayRun, type ReplayRunPart, type ReplayRunSource, type ReplayStockRow, type ScalpPick, type ScalpPickRule } from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { SortTh, useSort } from "./sortable";
import { ColumnHint, inOrder, useColumnOrder } from "@/components/ui/columnOrder";
import { Badge, Skeleton, pnlTone } from "./ui";
import { REASON_SHORT } from "./TradeHistoryTable";
import { chartHref } from "./StockTabs";
import { decodeLiveBook, isAllBots, isLiveBook, isSavedRun, runName, runWords } from "@/lib/liveBook";
import { PRICE_WORDS, type PriceBasis } from "@/lib/priceBasis";
import { NewTag } from "@/components/ui/NewTag";
import { BacktestBasisSwitch, useBacktestBasis } from "@/components/ui/BacktestBasisSwitch";
import type { BacktestBasis } from "@/lib/pnlBasis";
import { backtestBasis as backtestBasisNow, basisWords, tradesOnBasis } from "@/lib/pnlBasis";
import { ApplyRunStrategy } from "./ApplyRunStrategy";
import { ReplayLiveDays } from "./ReplayLiveDays";
import { QtyCell, BestPairCell, useBestPairs } from "./BacktestRunExtras";
import { daySplit, pctOf, pctText, useMarginPct } from "@/lib/runMoney";

// The runs list and the open run's detail are re-read this often (they were every 5 s; owner's case: replays slowed).
const RUNS_REFRESH_MS = 15_000;

/** Opens one stock's chart for one day of a finished (or playing) run, in a new tab. */
function RunChartLink({ run, symbol, date }: { run: ReplayRun; symbol: string; date: string }) {
  const bot = Number(run.settings.bot ?? 1) || 1;
  const live = decodeLiveBook(run.id);
  if (isAllBots(run.id)) return null; // a chart shows one bot's trades
  return (
    <a
      href={
        live
          ? chartHref(symbol, { date, book: live.book, desk: live.book === "RESEARCH" ? "research" : live.bot === 1 ? "live" : `bot${live.bot}` })
          : chartHref(symbol, { date, runId: run.id, desk: bot === 1 ? "live" : bot === MCX_REPLAY_BOT ? "mcx" : `bot${bot}` })
      }
      target="_blank"
      rel="noreferrer"
      title={`Chart of ${symbol} on ${date} with this run's trades`}
      aria-label={`Chart of ${symbol} on ${date}`}
      onClick={(e) => e.stopPropagation()}
      className="ml-1.5 inline-flex h-7 w-7 items-center justify-center rounded-md text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10"
    >
      <LineChart size={13} aria-hidden />
    </a>
  );
}

export type Settings = ReplayRun["settings"];

export function signed(v: number): string {
  return `${v > 0 ? "+" : ""}${inr(v)}`;
}

export function shortDate(iso: string): string {
  const d = new Date(`${iso}T00:00:00+05:30`);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short" }).format(d);
}

function dayLabel(iso: string): string {
  const d = new Date(`${iso}T00:00:00+05:30`);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    day: "2-digit",
    month: "short",
    year: "numeric",
  }).format(d);
}

type ScalpPickInfo = ScalpPickRule & { universe?: number; candles?: string; skip_candles?: number; until?: string | null; picks?: Record<string, ScalpPick[]> };

/** The pick rule and picks a run recorded (scalp, strong-trend or Most active picks), or null for a plain replay. */
export function scalpPickOf(s: Settings): ScalpPickInfo | null {
  const raw = (s as Record<string, unknown>).scalp_pick;
  return raw && typeof raw === "object" ? (raw as ScalpPickInfo) : null;
}

/** The bot's armed stocks a Scalp-page backtest traded next to its picks (backend replay.armed_part). */
export function armedTooOf(s: Settings): string[] {
  return Object.keys((s as { armed_too?: Record<string, string> }).armed_too ?? {});
}

/** Where a run came from (backend run_source.describe); runs listed before the server knew it read as a replay. */
export function runSourceOf(run: ReplayRun): ReplayRunSource {
  return run.source ?? { code: "REPLAY", label: "Replay", via: null };
}

/** The source tag's words in one line: "Auto-arm · Most active (Backtest queue)". */
export function runSourceText(run: ReplayRun): string {
  const s = runSourceOf(run);
  return s.via ? `${s.label} (${s.via})` : s.label;
}

/** One colour per family of sources: auto-arm, Trend quality picks, Most active, Strategy lab, the rest. */
function sourceColor(code: string): "violet" | "sky" | "amber" | "green" | "slate" {
  if (code.startsWith("AUTOARM")) return "violet";
  if (code === "TREND_PICKS" || code === "CROSS_SCAN") return "sky";
  if (code === "ACTIVE_PICKS" || code === "SAVED_SCAN" || code === "SCAN_TRADE") return "amber";
  if (code === "STRATEGY_LAB") return "green";
  if (code === "NEWS") return "amber";
  return "slate";
}

/** The run's source as a tag (Backtests list and run detail). */
export function RunSourceTag({ run }: { run: ReplayRun }) {
  const s = runSourceOf(run);
  return (
    <Badge color={sourceColor(s.code)} className="normal-case tracking-normal" title={isLiveBook(run.id) ? runSourceText(run) : `Started from: ${runSourceText(run)}`}>
      {s.label}
      {s.via ? <span className="font-normal opacity-80">· {s.via}</span> : null}
    </Badge>
  );
}

/** "from run #N": the completed run this one was started from (Run again / Queue again). Clicking opens that run. */
function FromRunTag({ run, onOpen }: { run: ReplayRun; onOpen?: (id: number) => void }) {
  if (!run.from_run) return null;
  const id = run.from_run;
  const text = `from run #${id}`;
  return onOpen ? (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        onOpen(id);
      }}
      className="ml-1 rounded border border-slate-600 px-1 text-[11px] text-slate-300 hover:border-sky-400 hover:text-sky-300"
      title={`Started from backtest run #${id}: open it`}
    >
      {text}
    </button>
  ) : (
    <span className="ml-1 rounded border border-slate-600 px-1 text-[11px] text-slate-300" title={`Started from backtest run #${id}`}>
      {text}
    </span>
  );
}

/** "carried on to …": the run was carried on past its first last day ("Carry on", /api/replay/extend). Display only. */
function CarriedOnTag({ run }: { run: ReplayRun }) {
  const ext = Array.isArray(run.settings.extended) ? (run.settings.extended as { at?: string; to?: string; from_day?: number }[]) : [];
  if (!ext.length) return null;
  const lines = ext.map((e) => `${e.at ?? ""}: carried on from day ${e.from_day ?? "?"} to ${e.to ?? "?"}`).join("\n");
  return (
    <span
      className="ml-1 rounded border border-amber-500/50 px-1 text-[11px] text-amber-300"
      title={`Carried on with the run's own saved settings:\n${lines}`}
    >
      carried on{ext.length > 1 ? ` ×${ext.length}` : ""}
    </span>
  );
}

/** The person's own notes on a run: typed, saved with Save (blank clears). Display only; nothing replays differently. */
/** The run's ★: click to add it to (or take it off) the favourites. Display only. */
export function FavoriteStar({ run, onChange }: { run: ReplayRun; onChange?: () => void }) {
  const [on, setOn] = useState(Boolean(run.favorite));
  const [busy, setBusy] = useState(false);
  useEffect(() => setOn(Boolean(run.favorite)), [run.favorite]);
  const flip = (e: MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation();
    const next = !on;
    setOn(next);
    setBusy(true);
    smaApi
      .replayRunFavorite(run.id, next)
      .then(() => onChange?.())
      .catch(() => setOn(!next))
      .finally(() => setBusy(false));
  };
  return (
    <button
      type="button"
      onClick={flip}
      disabled={busy}
      aria-pressed={on}
      aria-label={on ? `Remove ${runWords(run.id)} from favourites` : `Add ${runWords(run.id)} to favourites`}
      title={on ? "Favourite: click to remove" : "Add to favourites"}
      className={clsx("rounded p-0.5", on ? "text-amber-400" : "text-slate-500 hover:text-amber-300")}
    >
      <Star className="h-4 w-4" fill={on ? "currentColor" : "none"} />
    </button>
  );
}

function RunNotes({ run }: { run: ReplayRun }) {
  const [saved, setSaved] = useState(run.note ?? "");
  const [text, setText] = useState(run.note ?? "");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  useEffect(() => {
    setSaved(run.note ?? "");
    setText(run.note ?? "");
    setMsg(null);
  }, [run.id, run.note]);
  const changed = text.trim() !== saved.trim();
  const save = () => {
    setBusy(true);
    smaApi
      .replayRunNote(run.id, text)
      .then((r) => {
        setSaved(r.note);
        setText(r.note);
        setMsg("Saved");
      })
      .catch((err: unknown) => setMsg(err instanceof Error ? err.message : "Could not save"))
      .finally(() => setBusy(false));
  };
  return (
    <div className="mb-3 rounded-lg border border-slate-700 bg-slate-900/40 px-3 py-2 text-xs">
      <label htmlFor={`run-note-${run.id}`} className="mb-1 flex items-center gap-2 font-semibold text-slate-200">
        Notes <NewTag id="bt-run-notes" />
        {run.from_run ? <span className="font-normal text-slate-400">· started from run #{run.from_run}</span> : null}
      </label>
      <textarea
        id={`run-note-${run.id}`}
        value={text}
        maxLength={2000}
        rows={2}
        onChange={(e) => {
          setText(e.target.value);
          setMsg(null);
        }}
        placeholder={
          isLiveBook(run.id)
            ? "What you noticed on these days, e.g. late fills, stopped out on news, changed the stop at 11:00"
            : "What you changed or noticed in this run, e.g. tighter stop, 5-minute candles, VWAP check on"
        }
        className="w-full resize-y rounded border border-slate-700 bg-base px-2 py-1 text-slate-200"
      />
      <div className="mt-1 flex items-center gap-2">
        <button
          type="button"
          onClick={save}
          disabled={busy || !changed}
          className="rounded bg-sky-600 px-2 py-0.5 text-white disabled:opacity-40"
        >
          {busy ? "Saving…" : "Save notes"}
        </button>
        {changed ? (
          <button type="button" onClick={() => setText(saved)} className="text-slate-400 hover:text-slate-200">
            Undo
          </button>
        ) : null}
        {msg ? <span className="text-slate-400">{msg}</span> : null}
      </div>
    </div>
  );
}

/** A run as a PDF: its settings, totals, day-wise P&L and every trade. A bot's real days (a negative id) the same way. */
export async function downloadRunPdf(run: ReplayRun): Promise<void> {
  const live = decodeLiveBook(run.id);
  // The practice wallet's margin share (20% = 5x) sizes the "margin" amounts; without a wallet 20% is assumed.
  const [full, book, wallet, marketReads] = await Promise.all([
    smaApi.replayRun(run.id),
    live ? smaApi.reportBook(live.book) : smaApi.tradeBook("REPLAY"),
    smaApi.wallet().catch(() => null),
    // Volume vs usual / money traded at each entry from the saved Most active scans (none = "-" in the PDF).
    smaApi.replayRunMarketReads(run.id).catch(() => ({})),
  ]);
  const mine = live
    ? book.rows.filter(
        (t) => t.exit_price != null && t.date >= live.start && t.date <= live.end && (live.book === "RESEARCH" || !live.bot || (t.bot ?? 1) === live.bot)
      )
    : book.rows.filter((t) => t.run_id === run.id);
  const { downloadBacktestPdf } = await import("@/lib/backtestPdf");
  await downloadBacktestPdf({
    run: full,
    trades: tradesOnBasis(mine),
    basis: backtestBasisNow(),
    marginPct: wallet?.margin_pct ?? 20,
    strategy: strategyLabel(full.settings),
    ...(live
      ? {
          title: runName(run.id),
          note: live.book === "LIVE" ? "Real trades filled on Groww (NSE)." : live.book === "PAPER" ? "Practice fills (Simulation book). No order was sent." : "Research desk: practice fills. No order was sent.",
          fileName: `${runName(run.id).toLowerCase().replace(/[^a-z0-9]+/g, "-")}.pdf`,
        }
      : {}),
    settings: [
      [live ? "Book" : "Started from", runSourceText(full)] as [string, string],
      ...(full.not_loaded
        ? [["Stocks left out", `${full.not_loaded.count}${full.not_loaded.of ? ` of ${full.not_loaded.of}` : ""}: Groww did not send their candles`] as [string, string]]
        : []),
      ...(full.from_run ? [["From run", `#${full.from_run}`] as [string, string]] : []),
      ...(full.note ? [["Notes", full.note] as [string, string]] : []),
      ...SETTING_ROWS.map(([label, value]) => [label, value(full.settings)] as [string, string]),
      ...bot5Rows(full.settings),
    ],
    reasons: REASON_SHORT,
    pickRule: pickRuleRows(full),
    pickLog: pickLogRows(full.settings),
    marketReads,
  });
}

/** Which backtest made the picks, in words. */
const SAVED_COLUMN_LABEL: Record<string, string> = {
  rvol: "Vol vs usual", value: "Money traded", buyers: "Buyers % (waiting)", sellers: "Sellers % (waiting)",
  imbalance: "Buyer/seller imbalance", exec_buyers: "Executed buy %", exec_sellers: "Executed sell %",
  move: "Day move (either way)", up: "Day move up", down: "Day move down", speed: "Speed", vwap: "Distance from average price",
  range: "Day range",
};

const ONE_SIDED_GROUP: Record<string, string> = {
  LOCKED_UP: "locked at upper circuit", LOCKED_DOWN: "locked at lower circuit", ONLY_BUYERS: "only buyers waiting",
  ONLY_SELLERS: "only sellers waiting", NEAR_UP: "near upper circuit", NEAR_DOWN: "near lower circuit",
  HEAVY_BUY: "buyers heavy", HEAVY_SELL: "sellers heavy",
};

function pickKindLabel(pick: ScalpPickRule): string {
  if (pick.kind === "TREND") return "Strong-trend";
  if (pick.kind === "ACTIVE") return "Most active";
  if (pick.kind === "AUTOARM") return "Auto-arm";
  if (pick.kind === "SAVED") return "Saved Most active scan";
  if (pick.kind === "CROSS") return "Cross scan";
  if (pick.kind === "ONESIDED") return "One-sided";
  if (pick.kind === "TURN") return "Turning";
  if (pick.kind === "ONEWAY") return "One-way price";
  if (pick.kind === "NEWS") return "News";
  return "Scalp";
}

/** One short line for a pick run: "Auto-arm (Trend quality + Most active) 09:30-14:30" or "Strong-trend top 5 @ 10:00". */
function pickHeadline(pick: ScalpPickInfo): string {
  if (pick.kind === "AUTOARM") {
    const r = pick as unknown as Record<string, unknown>;
    if (r.source === "READY") return `Bot-ready scan ${String(r.first ?? pick.pick_time)}-${String(r.last ?? "")}`;
    const src = r.source === "TREND" ? "Trend quality" : r.source === "ACTIVE" ? "Most active" : "Trend quality + Most active";
    return `Auto-arm (${src}) ${String(r.first ?? pick.pick_time)}-${String(r.last ?? "")}`;
  }
  if (pick.kind === "NEWS") return `News (${newsTagsText((pick as unknown as { tags?: string[] }).tags)})`;
  if (pick.kind === "ONESIDED") return `One-sided stocks ${pick.pick_time}-${String((pick as unknown as Record<string, unknown>).last ?? "")}, up to ${pick.top_n} a day`;
  if (pick.kind === "TURN" || pick.kind === "ONEWAY") return `${pickKindLabel(pick)} stocks ${pick.pick_time}-${String((pick as unknown as Record<string, unknown>).last ?? "")}, up to ${pick.top_n} a day`;
  if (pick.kind === "CROSS") return `Cross scan ${pick.pick_time}-${String((pick as unknown as Record<string, unknown>).last ?? "")}, up to ${pick.top_n} a day`;
  return `${pickKindLabel(pick)} top ${pick.top_n} @ ${pick.pick_time}`;
}

/** The pick rule a Scalp-pick run recorded, as Setting / Value rows for the end of its PDF (backtestPdf pickRule). */
export function pickRuleRows(run: { settings: Settings; days_total?: number; start_date?: string; end_date?: string }): [string, string][] {
  const pick = scalpPickOf(run.settings);
  if (!pick) return [];
  const r = pick as unknown as Record<string, unknown>;
  const n = (k: string) => (typeof r[k] === "number" ? (r[k] as number) : null);
  const s = (k: string) => (r[k] == null || r[k] === "" ? null : String(r[k]));
  const rupee = (v: number | null) => (v ? `Rs ${v}` : "any");
  const rows: [string, string][] = [
    ["Backtest", `${pickKindLabel(pick)} picks`],
    ["Days", `${run.days_total ?? Object.keys(pick.picks ?? {}).length} trading day(s)${run.start_date ? `, ${run.start_date} to ${run.end_date ?? run.start_date}` : ""}`],
  ];
  if (n("universe") != null) rows.push(["Stocks read", String(n("universe"))]);
  const armedToo = armedTooOf(run.settings);
  if (armedToo.length) rows.push(["Also traded from 09:15 each day", `the bot's ${armedToo.length} armed stock${armedToo.length === 1 ? "" : "s"}: ${armedToo.join(", ")}`]);
  if (pick.kind === "AUTOARM") {
    const src = s("source");
    if (src === "READY") {
      const left = r.not_ready && typeof r.not_ready === "object"
        ? Object.values(r.not_ready as Record<string, unknown[]>).reduce((t, v) => t + (Array.isArray(v) ? v.length : 0), 0)
        : 0;
      const more = r.not_ready_more && typeof r.not_ready_more === "object"
        ? Object.values(r.not_ready_more as Record<string, number>).reduce((t, v) => t + (Number(v) || 0), 0)
        : 0;
      rows.push(["Stocks found by", "Bot-ready scan: no scan rule of its own; a stock was armed the first time the bot's own entry signal and every ticked entry check agreed"]);
      rows.push(["Asked between", `${s("first") ?? "-"} and ${s("last") ?? "-"} IST, every ${n("every_min") ?? 5} min`]);
      rows.push(["Side", s("side") === "UP" ? "buys only" : s("side") === "DOWN" ? "sells only" : "buys and sells"]);
      if (s("until")) rows.push(["Trade until", `${s("until")} IST (squared off there)`]);
      rows.push(["At most", `${n("max_day") ?? 10} stocks a day`]);
      if (left + more) rows.push(["Never ready", `${left + more} stock-day(s) the bot would not have traded`]);
      return rows;
    }
    rows.push(["Stocks found by", src === "TREND" ? "Trend quality" : src === "ACTIVE" ? "Most active" : "Trend quality and Most active"]);
    rows.push(["Arm between", `${s("first") ?? "-"} and ${s("last") ?? "-"} IST`]);
    if (src !== "ACTIVE") {
      rows.push(["Trend read every", `${n("every_min") ?? "-"} min`]);
      rows.push(["Trend candle", `${n("minutes") ?? "-"} min${s("candles") === "HA" ? ", Heikin Ashi" : ""}`]);
      if (n("skip_candles")) rows.push(["Skip today's first candles", `${n("skip_candles")}`]);
      if (n("sma_fast") && n("sma_slow")) rows.push(["Trend read on", `SMA ${n("sma_fast")} / ${n("sma_slow")}`]);
      rows.push(["Strong trend", `${n("min_checks") ?? 6} of 7 checks or more, ${s("side") === "UP" ? "up only" : s("side") === "DOWN" ? "down only" : "up or down"}`]);
      if (r.stack || n("widen")) {
        const lines = [n("sma_fast"), n("sma_slow"), n("third")].filter((v): v is number => !!v).sort((a, b) => a - b);
        rows.push(["Three SMAs stacked", `SMA ${lines.join(" / ")} in order the trend's way${n("widen") ? `, both gaps widening ${n("widen")}+ candles` : ""}`]);
      }
    }
    if (src !== "TREND") {
      const who = s("pressure_side") === "BUY" ? "buyers" : s("pressure_side") === "SELL" ? "sellers" : "buyers or sellers";
      const basis = s("basis");
      const wait = `${n("pct") ?? 70}% or more of the waiting orders`;
      const done = `${n("flow_pct") ?? 60}% or more of the shares traded (executed)`;
      rows.push(["Buyers / sellers", `${who} at ${basis === "EXECUTED" ? done : basis === "BOTH" ? `${wait} and ${done}` : wait}`]);
      rows.push(["Money traded at least", n("min_value_cr") ? `Rs ${n("min_value_cr")} cr` : "any"]);
      const days = Array.isArray(r.active_days) ? (r.active_days as string[]).length : 0;
      rows.push(["Days with saved Most active scans", String(days)]);
    }
    if (s("until")) rows.push(["Trade until", `${s("until")} IST (squared off there)`]);
    rows.push(["Price range", n("price_min") || n("price_max") ? `${rupee(n("price_min"))} to ${rupee(n("price_max"))}` : "any"]);
    rows.push(["At most", `${n("max_day") ?? 10} stocks a day, ${s("order") === "STRONG" ? "strongest first" : "A to Z when several passed in the same minute"}`]);
    if (r.force_strong || r.force_pressure) {
      const which = r.force_strong && r.force_pressure ? "every armed stock" : r.force_strong ? "Trend quality stocks" : "Most active stocks";
      rows.push(["Force order when armed", `on (${which}): entered at once at the arm minute, side from the bot's entry rule`]);
    }
    if (r.source === "READY") {
      rows.push(["Signal", n("ready_cross") ? `the bot's own; a plain SMA signal needs a cross within ${n("ready_cross")} closed candle(s)` : "the bot's own entry signal and every entry check ticked on it"]);
      rows.push(["When armed", r.ready_enter ? "entered at once, on the side the bot's own reading gave" : "waits for the bot's own next signal"]);
    }
    if (r.ready_strong) {
      const missed = r.not_ready && typeof r.not_ready === "object"
        ? Object.values(r.not_ready as Record<string, unknown[]>).reduce((n, v) => n + (Array.isArray(v) ? v.length : 0), 0)
        : 0;
      rows.push(["Arm only when the bot would trade it", `on: a Trend quality pick was armed once the bot's signal and entry checks agreed${missed ? ` (${missed} strong pick(s) never got there)` : ""}`]);
    }
    return rows;
  }
  if (pick.kind === "SAVED") {
    rows.push(["Scan time", `the first saved Most active scan at or after ${pick.pick_time} IST each day`]);
    const by = Array.isArray(r.rank_by) ? (r.rank_by as string[]).map((k) => SAVED_COLUMN_LABEL[k] ?? k).join(" + ") : "-";
    rows.push(["Ranked by", by]);
    rows.push(["Top", String(pick.top_n)]);
    rows.push(["Quantity", n("qty") ? `${n("qty")} shares a stock` : "the bot's own"]);
    rows.push(["Which", s("side") === "BUYERS" ? "buyers lead the waiting orders" : s("side") === "SELLERS" ? "sellers lead the waiting orders" : "any"]);
    rows.push(["Money traded at least", n("min_value_cr") ? `Rs ${n("min_value_cr")} cr` : "any"]);
    if (n("min_rvol")) rows.push(["Vol vs usual at least", `${n("min_rvol")}x`]);
    if (n("price_min") || n("price_max")) rows.push(["Price range", `${rupee(n("price_min"))} to ${rupee(n("price_max"))}`]);
    if (pick.until) rows.push(["Trade until", `${pick.until} IST (squared off there)`]);
    const notes = r.notes && typeof r.notes === "object" ? (r.notes as Record<string, string>) : {};
    for (const d of Object.keys(notes).sort()) rows.push([`Scan used ${d}`, notes[d]]);
    return rows;
  }
  if (pick.kind === "NEWS") {
    const yes = (k: string) => r[k] === true;
    rows.push(["News traded", newsTagsText(r.tags as string[])]);
    rows.push(["News read from", yes("google") ? "NSE filings and newspaper headlines" : "NSE filings"]);
    rows.push(["When it came out", [yes("overnight") ? "before the open (traded at 09:20)" : "", yes("session") ? `during the day, up to ${s("last") ?? "-"} IST` : ""].filter(Boolean).join("; ")]);
    rows.push(["Entry", s("enter") === "WAIT" ? "armed; the bot waits for its own signal" : `at once, ${s("enter") === "AGAINST" ? "against the news" : "the news' way"}, ${n("delay") ?? 0} min after the next whole minute`]);
    if (n("hold_min")) rows.push(["Close after", `${n("hold_min")} min`]);
    if (s("enter") !== "WAIT") rows.push(["Other trades on these stocks", yes("only") ? "none: only the news opens trades" : "the bot's own signals too"]);
    if (n("max_against")) rows.push(["Skip when the price was going the other way", `${n("max_against")} % or more in the 15 minutes before the order`]);
    if (n("max_move")) rows.push(["Skip when already moved over", `${n("max_move")} %`]);
    rows.push(["Stocks a day at most", String(pick.top_n)]);
    rows.push(["Quantity", n("qty") ? `${n("qty")} shares a stock` : "the bot's own"]);
    if (n("price_min") || n("price_max")) rows.push(["Price range", `${rupee(n("price_min"))} to ${rupee(n("price_max"))}`]);
    if (pick.until) rows.push(["Trade until", `${pick.until} IST (squared off there)`]);
    const said = r.notes && typeof r.notes === "object" ? (r.notes as Record<string, string>).news : null;
    if (said) rows.push(["News found", said]);
    return rows;
  }
  if (pick.kind === "ONESIDED") {
    const groups = Array.isArray(r.groups) ? (r.groups as string[]) : [];
    rows.push(["Scans read", `saved Most active scans, ${pick.pick_time} to ${s("last") ?? "-"} IST`]);
    rows.push(["Groups", groups.length ? groups.map((g) => ONE_SIDED_GROUP[g] ?? g).join(", ") : "all"]);
    rows.push(["Side", s("side") === "BUY" ? "buyers only" : s("side") === "SELL" ? "sellers only" : "buyers or sellers"]);
    rows.push(["One side heavy at", `${n("heavy") ?? "-"} %`]);
    rows.push(["Near a circuit within", `${n("near") ?? "-"} %`]);
    rows.push(["Entry", s("enter") === "WITH" ? "at once, the orders' way" : s("enter") === "AGAINST" ? "at once, against the orders" : "armed; the bot waits for its own signal"]);
    rows.push(["Stocks a day at most", String(pick.top_n)]);
    rows.push(["Quantity", n("qty") ? `${n("qty")} shares a stock` : "the bot's own"]);
    if (n("min_value_cr")) rows.push(["Money traded at least", `₹${n("min_value_cr")} cr`]);
    if (n("price_min") || n("price_max")) rows.push(["Price range", `${rupee(n("price_min"))} to ${rupee(n("price_max"))}`]);
    if (pick.until) rows.push(["Trade until", `${pick.until} IST (squared off there)`]);
    const notes = r.notes && typeof r.notes === "object" ? (r.notes as Record<string, string>) : {};
    for (const d of Object.keys(notes).sort()) rows.push([`Scans ${d}`, notes[d]]);
    return rows;
  }
  if (pick.kind === "TURN" || pick.kind === "ONEWAY") {
    const src = s("source");
    const turn = pick.kind === "TURN";
    const scans = turn ? "saved Turning scans" : "saved Most active scans";
    rows.push(["Days read from", src === "SAVED" ? `${scans} only` : src === "BOTH" ? `${scans}, else the candles` : "each day's candles"]);
    rows.push(["Read times", `${pick.pick_time} to ${s("last") ?? "-"} IST${src === "SAVED" ? "" : `, every ${n("every_min") ?? "-"} min`}`]);
    if (turn) {
      const candles = `${n("count") ?? "-"} candles in a row${r.need_fast ? ", last close beyond the fast average" : ""}`;
      const v = `a V of at least ${n("v_min") ?? "-"} on the fast average`;
      rows.push(["Candle and averages", `${pick.minutes ?? "-"} min, SMA ${n("sma_fast") ?? "-"} / ${n("sma_slow") ?? "-"}`]);
      rows.push(["What counts as a turn", s("look") === "V" ? v : s("look") === "BOTH" ? `${candles}, and ${v}` : candles]);
      if (n("min_trend")) rows.push(["Trend before it at least", `${n("min_trend")} candles`]);
      if (n("within_min")) rows.push(["Averages cross within", `${n("within_min")} min`]);
    } else {
      rows.push(["Moved since the open at least", `${n("min_move") ?? "-"} %`]);
      rows.push(["Gave back at most", `${n("max_back") ?? "-"} % of the move`]);
      if ((n("max_turn") ?? 100) < 100) rows.push(["Reversal chance at most", `${n("max_turn")} %`]);
    }
    rows.push(["Direction", s("side") === "LONG" || s("side") === "UP" ? "up only" : s("side") === "SHORT" || s("side") === "DOWN" ? "down only" : "both"]);
    rows.push(["Entry", s("enter") === "WITH" ? "at once, the way it was going" : s("enter") === "AGAINST" ? "at once, the other way" : "armed; the bot waits for its own signal"]);
    rows.push(["Stocks a day at most", String(pick.top_n)]);
    rows.push(["Quantity", n("qty") ? `${n("qty")} shares a stock` : "the bot's own"]);
    if (n("price_min") || n("price_max")) rows.push(["Price range", `${rupee(n("price_min"))} to ${rupee(n("price_max"))}`]);
    const notes = r.notes && typeof r.notes === "object" ? (r.notes as Record<string, string>) : {};
    if (src !== "CANDLES") for (const d of Object.keys(notes).sort()) rows.push([`Day ${d}`, notes[d]]);
    return rows;
  }
  if (pick.kind === "CROSS") {
    const src = s("source");
    rows.push(["Scans used", src === "SAVED" ? "saved Cross scans only" : src === "CANDLES" ? "worked out from the candles every day" : "saved Cross scans, else worked out from the candles"]);
    rows.push(["Scan times", `${pick.pick_time} to ${s("last") ?? "-"} IST${src === "SAVED" ? "" : `, every ${n("every_min") ?? "-"} min when worked out`}`]);
    rows.push(["Scan candle", `${pick.minutes ?? "-"} min, SMA ${n("sma_fast") ?? "-"} / ${n("sma_slow") ?? "-"}`]);
    rows.push(["Stocks", s("state") === "CROSSED" ? "just crossed" : s("state") === "ANY" ? "about to cross or just crossed" : "about to cross"]);
    rows.push(["Direction", (s("side") ?? "BOTH").toLowerCase()]);
    if (n("within_min")) rows.push(["Crossing within", `${n("within_min")} min`]);
    rows.push(["Stocks a day at most", String(pick.top_n)]);
    rows.push(["Quantity", n("qty") ? `${n("qty")} shares a stock` : "the bot's own"]);
    if (n("price_min") || n("price_max")) rows.push(["Price range", `${rupee(n("price_min"))} to ${rupee(n("price_max"))}`]);
    const notes = r.notes && typeof r.notes === "object" ? (r.notes as Record<string, string>) : {};
    for (const d of Object.keys(notes).sort()) rows.push([`Scan used ${d}`, notes[d]]);
    return rows;
  }
  rows.push(["Pick time", `${pick.pick_time} IST`]);
  if (pick.until) rows.push(["Trade until", `${pick.until} IST (squared off there)`]);
  rows.push(["Top", String(pick.top_n)]);
  if (pick.kind === "TREND") {
    rows.push(["Direction", String(pick.direction ?? "BOTH").toLowerCase()]);
    rows.push(["Trend candle", `${pick.minutes ?? "-"} min${String(pick.candles ?? "") === "HA" ? ", Heikin Ashi" : ""}`]);
    if (Number(pick.skip_candles)) rows.push(["Skip today's first candles", String(pick.skip_candles)]);
  } else if (pick.kind === "ACTIVE") {
    rows.push(["Ranked by", ACTIVE_RANK_LABEL[String(pick.rank ?? "rvol")] ?? String(pick.rank ?? "-")]);
    rows.push(["Bias", String(pick.bias ?? "BOTH").toLowerCase()]);
    rows.push(["Money traded at least", pick.min_value_cr ? `Rs ${pick.min_value_cr} cr` : "any"]);
  } else {
    if (pick.min_atr_pct != null) rows.push(["Smallest ATR %", String(pick.min_atr_pct)]);
    if (pick.min_value_cr != null) rows.push(["Money traded at least", `Rs ${pick.min_value_cr} cr`]);
    rows.push(["Needs a bias", pick.require_bias ? "yes" : "no"]);
  }
  if (n("price_min") || n("price_max")) rows.push(["Price range", `${rupee(n("price_min"))} to ${rupee(n("price_max"))}`]);
  return rows;
}

/** Each day's picked stocks for the end of the PDF (backtestPdf pickLog): the minute armed (auto-arm) or the pick time. */
export function pickLogRows(settings: Settings): { day: string; time: string; symbol: string; source: string; side: string; why: string }[] {
  const pick = scalpPickOf(settings);
  if (!pick) return [];
  const out: { day: string; time: string; symbol: string; source: string; side: string; why: string }[] = [];
  for (const d of Object.keys(pick.picks ?? {}).sort()) {
    for (const p of pick.picks?.[d] ?? []) {
      const why =
        p.why ??
        (p.trend ? `${p.trend.replace("STRONG_", "strong ").toLowerCase()}${p.trend_score != null ? `, score ${p.trend_score}` : ""}` : null) ??
        (p.rvol != null ? `volume ${p.rvol.toFixed(1)}x usual` : null) ??
        (p.score != null ? `score ${p.score}` : "");
      const side = p.side ?? (p.bias && p.bias !== "NONE" ? p.bias : null);
      out.push({
        day: d,
        time: p.at ?? pick.pick_time,
        symbol: p.symbol,
        source: p.source ?? pickKindLabel(pick),
        side: side === "LONG" ? "Long" : side === "SHORT" ? "Short" : "-",
        why: why ?? "",
      });
    }
  }
  return out.sort((a, b) => (a.day + a.time).localeCompare(b.day + b.time));
}

const ACTIVE_RANK_LABEL: Record<string, string> = {
  rvol: "volume vs usual",
  value: "money traded",
  change: "biggest move",
  vwap: "furthest from average price",
  speed: "fastest move now",
  range: "widest day range",
};

/** A number with `digits` decimals, or a dash when the run did not record it. */
function numOr(v: number | null | undefined, digits: number, suffix = ""): string {
  return typeof v === "number" && Number.isFinite(v) ? `${v.toFixed(digits)}${suffix}` : "—";
}

/** One line naming the strategy a run used. */
/**
 * "Add a real day" in the Compare bar: a bot's own book (NSE live, practice, research desk) on a day it traded, added
 * to the ticked runs like a backtest (live_book.py: a negative id), so the Compare page sets what really happened
 * next to a backtest of the same day.
 */
function LiveDayPicker({ picked, full, onAdd }: { picked: number[]; full: boolean; onAdd: (id: number) => void }) {
  const [open, setOpen] = useState(false);
  const [bot, setBot] = useState(1);
  const [book, setBook] = useState<"LIVE" | "PAPER" | "RESEARCH">("LIVE");
  const [days, setDays] = useState<{ day: string; id: number; trades: number; gross: number }[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let stop = false;
    setDays(null);
    setError(null);
    smaApi
      .replayCompareLiveDays(bot, book)
      .then((d) => !stop && setDays(d))
      .catch((err: unknown) => !stop && setError(err instanceof Error ? err.message : "Could not read the trade book"));
    return () => {
      stop = true;
    };
  }, [open, bot, book]);

  return (
    <span className="relative">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex min-h-9 items-center gap-1 rounded-md border border-rose-400/40 bg-rose-500/10 px-2 font-semibold text-slate-100 hover:bg-rose-500/20"
        title="Add the trades a bot really made on a day (NSE live or practice) to compare with a backtest of it"
      >
        + Add a real day <NewTag id="term-compare-live" link={false} />
      </button>
      {open ? (
        <div className="absolute left-0 top-full z-30 mt-1 w-[min(92vw,360px)] rounded-lg border border-white/10 bg-[#1b2130] p-3 shadow-card">
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-1 text-slate-400">
              Book
              <select
                value={book}
                onChange={(e) => setBook(e.target.value as typeof book)}
                className="min-h-8 rounded-md border border-white/10 bg-surface px-1.5 text-slate-100"
              >
                <option value="LIVE">NSE live (real orders)</option>
                <option value="PAPER">Practice (paper)</option>
                <option value="RESEARCH">Research desk</option>
              </select>
            </label>
            {book !== "RESEARCH" ? (
              <label className="flex items-center gap-1 text-slate-400">
                Bot
                <select
                  value={bot}
                  onChange={(e) => setBot(Number(e.target.value))}
                  className="min-h-8 rounded-md border border-white/10 bg-surface px-1.5 text-slate-100"
                >
                  {[1, 2, 3, 4, 5].map((b) => (
                    <option key={b} value={b}>
                      Bot {b}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
            <button type="button" onClick={() => setOpen(false)} className="ml-auto text-slate-400 hover:text-slate-200" aria-label="Close">
              ×
            </button>
          </div>
          {error ? <p role="alert" className="mt-2 text-rose-300">{error}</p> : null}
          {days === null && !error ? <p className="mt-2 text-slate-400">Reading the trade book…</p> : null}
          {days?.length === 0 ? <p className="mt-2 text-slate-400">No closed trades in this book yet.</p> : null}
          {days?.length ? (
            <ul className="mt-2 max-h-64 space-y-1 overflow-y-auto pr-1">
              {days.map((d) => {
                const on = picked.includes(d.id);
                return (
                  <li key={d.id}>
                    <button
                      type="button"
                      disabled={on || full}
                      onClick={() => onAdd(d.id)}
                      className="flex w-full items-center justify-between gap-2 rounded-md border border-white/10 px-2 py-1.5 text-left hover:bg-white/5 disabled:opacity-50"
                    >
                      <span className="font-semibold text-slate-100">
                        {new Date(`${d.day}T00:00:00`).toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })}
                      </span>
                      <span className="text-slate-400">{d.trades} trades</span>
                      <span className={clsx("font-mono", d.gross > 0 ? "text-emerald-400" : d.gross < 0 ? "text-rose-400" : "text-slate-300")}>
                        {d.gross > 0 ? "+" : d.gross < 0 ? "−" : ""}₹{Math.abs(d.gross).toLocaleString("en-IN", { maximumFractionDigits: 0 })}
                      </span>
                      <span className="text-sky-300">{on ? "added" : "add"}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : null}
          <p className="mt-2 text-[11px] text-slate-400">
            Tick the backtest of the same day too (or press &quot;Backtest the same days&quot; on the Compare page). P&amp;L before
            charges.
          </p>
        </div>
      ) : null}
    </span>
  );
}

export function strategyLabel(s: Settings): string {
  const pick = scalpPickOf(s);
  const parts: string[] = pick ? [pickHeadline(pick)] : [];
  // Runs of bots 2-4 name the bot whose settings they played.
  if (Number(s.bot ?? 1) > 1) parts.push(`${String(s.bot_name ?? `Bot ${s.bot}`)}'s settings`);
  if (String(s.entry_mode ?? "SMA") === "PATTERN") {
    parts.push(
      `Candle patterns ${s.pattern_tf ?? 1}m (${String(s.pattern_set ?? "STRONG") === "ALL" ? "all" : "strong"}${
        s.pattern_trend ? ", with SMA trend" : ""
      })`
    );
  } else if (String(s.entry_mode ?? "SMA") === "FLOW") {
    parts.push(`Executed volume only: ${s.flow_trigger_pct ?? 60}% one way over ${Number(s.flow_trigger_window ?? 3) === 0 ? "the last candle" : `${s.flow_trigger_window ?? 3} min`}`);
  } else if (String(s.entry_mode ?? "SMA") === "NTH_CANDLE") {
    const n = Number(s.nth_candle_no ?? 2);
    parts.push(
      `Second candle: the ${n === 1 ? "1st" : n === 2 ? "2nd" : n === 3 ? "3rd" : `${n}th`} ${s.nth_candle_minutes ?? 5}m candle${
        Number(s.nth_min_body_pct ?? 0) > 0 ? `, body ≥ ${s.nth_min_body_pct}%` : ""
      }${Number(s.nth_min_rvol ?? 0) > 0 ? `, volume ≥ ${s.nth_min_rvol}× usual` : ""}${s.nth_side_rule === "MAJORITY" ? `, way = most of candles 1-${s.nth_candle_no ?? 2} (${s.nth_majority_by === "SIZE" ? "sizes" : "count"})` : s.nth_side_rule === "AGREE" ? ", only when most agree" : ""}${s.nth_dir_rule === "CLOSES" ? ", up / down by closes" : s.nth_dir_rule === "BOTH" ? ", up / down by colour and closes" : ""}${s.nth_skip_checks ? ", no entry checks" : ""}`
    );
  } else if (String(s.entry_mode ?? "SMA") === "COLOUR") {
    parts.push(
      `Candle colour ${s.pattern_tf ?? 1}m (hold while the colour holds${
        Number(s.colour_count ?? 1) > 1 ? `, ${s.colour_count} in a row to turn` : ""
      }${
        String(s.colour_body_unit ?? "PCT") === "ATR"
          ? Number(s.colour_body_atr ?? 0) > 0
            ? `, bodies ≥ ${s.colour_body_atr}× ATR`
            : ""
          : String(s.colour_body_by_tf ?? "")
            ? `, bodies ≥ ${s.colour_body_by_tf} (min:%)`
            : Number(s.colour_min_body ?? 0) > 0
              ? `, bodies ≥ ${s.colour_min_body}%`
              : ""
      }${String(s.colour_body_seq ?? "") ? `, each candle ≥ ${s.colour_body_seq}${String(s.colour_body_unit ?? "PCT") === "ATR" ? "× ATR" : "%"}` : ""})`
    );
  } else {
    parts.push(`SMA ${s.sma_fast ?? 9}/${s.sma_slow ?? 21}`);
    if (s.cross_exit === false) parts.push("no cross exit");
    if (s.cross_exit !== false && Number(s.exit_candle_minutes ?? 0) > 0 && Number(s.exit_candle_minutes) !== Number(s.candle_minutes ?? 1))
      parts.push(`exit on ${s.exit_candle_minutes}m candle`);
    if (Number(s.late_entry_min ?? 0) > 0) parts.push(`late entry ${s.late_entry_min}m`);
    if (s.always_in) parts.push(s.always_in_reverse ? "always in a trade, reverse after a loss" : "always in a trade");
    if (s.join_trend) parts.push(`join morning trend from 09:15+${s.join_after_min ?? 15}m`);
    if (Number(s.counter_exit_count ?? 0) > 0) parts.push(`exit on ${s.counter_exit_count} counter candles`);
    if (s.counter_entry) parts.push("early reversal entry");
    if (s.turn_entry) parts.push("SMA 9 turn entry");
    if (Number(s.counter_exit_count ?? 0) > 0 && s.counter_reenter) parts.push(`re-enter up to ${s.counter_reenter_max ?? 3}×`);
    if (s.use_ema) parts.push(`EMA ${s.ema_fast ?? 9}/${s.ema_slow ?? 200} entry`);
    if (s.ema_exit) parts.push(`EMA ${s.ema_fast ?? 9}/${s.ema_slow ?? 200} exit`);
    if (s.use_macd) parts.push(`MACD ${s.macd_fast ?? 12}/${s.macd_slow ?? 26}/${s.macd_signal ?? 9} entry`);
    if (s.macd_exit) parts.push(`MACD ${s.macd_fast ?? 12}/${s.macd_slow ?? 26}/${s.macd_signal ?? 9} exit`);
    if (s.use_macd_grow) parts.push(`MACD histogram growing ${s.macd_grow_candles ?? 2} entry`);
    if (s.macd_shrink_exit) parts.push(`MACD histogram ${s.macd_shrink_candles ?? 2} exit`);
    if (s.ind_entry) parts.push(`indicators ${String(s.ind_entry).toUpperCase().replace(/,/g, " + ")} entry`);
    if (s.ind_exit) parts.push(`indicators ${String(s.ind_exit).toUpperCase().replace(/,/g, " / ")} exit`);
    if (s.pc_entry) parts.push("candle-pattern check");
    if (s.use_index) parts.push("Nifty check");
    if (s.pc_exit) parts.push("candle-pattern exit");
    if (s.triple_exit && s.sma_medium) parts.push(`SMA ${s.sma_fast ?? 9}/${s.sma_medium} exit`);
    if (s.use_cvd) parts.push(`Cum. delta ${s.cvd_lookback ?? 5} entry`);
    if (s.cvd_div_exit) parts.push(`Cum. delta divergence ${s.cvd_div_lookback ?? 10} exit`);
    if (s.reverse_on_exit) parts.push(`Reverse on ${String(s.reverse_on_exit).toLowerCase().replace(/,/g, " / ")} exit`);
    if (s.ha_colours) parts.push(s.ha_scope === "ENTRY" ? "Heikin Ashi entries" : s.ha_scope === "EXIT" ? "Heikin Ashi exits" : "Heikin Ashi colours");
    if (s.use_sideways) parts.push(`skip sideways ${s.sideways_candles ?? 6} candles`);
    if (s.use_fib) parts.push(`Fibonacci ${s.fib_zone_from ?? 38.2}-${s.fib_zone_to ?? 61.8}%`);
    if (s.fib_pull) parts.push(`Fibonacci ${s.fib_pull_level ?? 50}% pullback entry`);
    if (s.fib_target) parts.push(`Fibonacci ${s.fib_target_ext ?? 161.8}% target`);
    if (s.use_room) parts.push(`room ${s.room_min_atr ?? 1} ATR${Number(s.room_min_rr ?? 1.5) > 0 ? ` / ${s.room_min_rr ?? 1.5}× stop` : ""}`);
    if (s.use_fresh) parts.push(`fresh trend${Number(s.fresh_rvol ?? 1.5) > 0 ? ` vol ${s.fresh_rvol ?? 1.5}×` : ""}`);
    if (s.use_level) parts.push(`level ${s.level_line ?? "BB_MIDDLE"}`);
    if (s.use_high52) parts.push(`52w high ${s.high52_side ?? "LONG"}${Number(s.high52_pct ?? 0) > 0 ? ` ±${s.high52_pct}%` : ""}`);
    if (s.use_supertrend) parts.push(`Supertrend ${s.st_period ?? 10}×${s.st_mult ?? 3} entry`);
    if (s.st_exit) parts.push(`Supertrend ${s.st_period ?? 10}×${s.st_mult ?? 3} exit`);
    if (s.slope_exit) parts.push(`SMA 9 slope exit (bend ${s.slope_bend_pct ?? 60}%, over ${s.slope_lookback ?? 2})`);
    if ((s.slope_exit || s.vturn_exit) && Number(s.slope_minutes ?? 0) > 0) parts.push(`slope on ${s.slope_minutes}m candle`);
    if (s.vturn_exit) parts.push("SMA 9 V-turn exit");
    if (s.as_armed) parts.push("as armed live");
    if (s.play_handoffs) parts.push("hand-offs played as Bot 2 / Bot 3");
    // Runs saved before the setting, and ones with it unticked, played without the bot's day limit.
    if (!s.book) parts.push(Number(s.day_trade_cap ?? 0) > 0 ? `max ${s.day_trade_cap} trades a day` : "no max trades a day");
    if (s.wallet_locked) parts.push(`wallet locked (₹${Math.round(Number(s.wallet_free ?? 0)).toLocaleString("en-IN")} free at start)`);
    if (s.slow_sma_exit) parts.push("slow SMA exit");
    if (s.recovery_hold) parts.push(`recovery hold (${s.recovery_tolerance_pct ?? 0.15}%, ${s.recovery_max_candles ?? 6} candles)`);
    if (s.breakout_handoff) parts.push(`breakout hand-off to Bot 3 (${s.breakout_atr_mult ?? 1.8}× ATR)`);
    if (s.tall_pullback) parts.push(`tall-candle pullback (${s.tall_atr_mult ?? 1.5}× ATR, ${s.tall_expiry_candles ?? 2} candles)`);
    if (s.day_extreme_guard) parts.push(`day high/low guard (${s.day_extreme_pct ?? 0.15}%, pull ${s.day_extreme_pull_pct ?? 0.15}%)`);
    if (s.entry_candle_confirm) parts.push(`entry candle ${s.entry_candle_pct ?? 0.05}% past open`);
    if (s.extreme_entry) parts.push(`limit at candle ${s.extreme_anchor === "SMA_9" ? "extreme / fast SMA" : "extreme"} (${s.extreme_expiry_candles ?? 2} candles)`);
    const orChecks = [s.use_or_volume && "volume", s.use_or_vwap && "VWAP", s.use_or_spread && "SMA spread", s.use_or_break && "break"].filter(Boolean);
    if (orChecks.length) parts.push(`opening range: ${orChecks.join(", ")}`);
  }
  if (s.flip_orders) parts.push("FLIPPED (buy signals sell)");
  if (s.use_stop === false) parts.push("no stop");
  else if (s.stop_type === "SMA_GAP") parts.push(`SMA-gap stop ×${s.gap_sl_mult} · target ×${s.gap_tp_mult} · min ${s.gap_min_pct}%`);
  else if (s.stop_type === "TSL") parts.push(tslText(s));
  else if (s.stop_type === "SUPERTREND") parts.push(`Supertrend stop (${s.st_period ?? 10}, ×${s.st_mult ?? 3})`);
  else if (s.stop_type === "VWAP") parts.push(`VWAP ∓ ${s.vwap_stop_atr ?? 0.5}× ATR stop`);
  else if (s.stop_type === "SMART") parts.push(`Smart stop (${s.smart_pct ?? 85}th dip, ${s.smart_min_pct ?? 0.3}-${s.smart_max_pct ?? 2}%)`);
  else parts.push(`${s.atr_multiplier ?? 1.5}× ATR stop`);
  if (bbExitText(s)) parts.push(`BB exit: ${bbExitText(s)}`);
  if (gapModeText(s)) parts.push(`Gap mode ${gapModeText(s)}`);
  const filters: string[] = [];
  if (s.use_vwap) filters.push("VWAP");
  if (s.use_volume) filters.push(`Vol ≥${s.volume_min_ratio}×`);
  if (s.use_density) filters.push(`Density ≥${s.density_min_pct}%`);
  if (s.use_rsi) filters.push(`RSI ${s.rsi_long_min}–${s.rsi_long_max}/${s.rsi_short_min}–${s.rsi_short_max}`);
  if (s.use_bollinger) filters.push(`BB ${s.bb_period ?? 20}/${s.bb_std ?? 2}σ`);
  if (gapText(s)) filters.push(`Gap ${gapText(s)}`);
  if (s.use_candle_dir) filters.push(`Candles ${s.candle_dir_count ?? 2} ${String(s.candle_dir_rule ?? "CLOSES").toLowerCase()}`);
  if (s.use_adx_filter) filters.push(`ADX ≥${s.adx_threshold}`);
  parts.push(filters.length ? filters.join(", ") : "no filters");
  if (s.qty != null) parts.push(`qty ${s.qty}`);
  return parts.join(" · ");
}

/** A trailing stop's numbers in its own unit: ₹ points, or % of the entry price. */
function tslText(s: Settings): string {
  if (s.tsl_mode === "PERCENT") {
    const target = Number(s.tsl_target_pct ?? 0) > 0 ? ` · target ${s.tsl_target_pct}%` : "";
    return `TSL ${s.tsl_sl_pct ?? 1}% · trail ${s.tsl_trail_pct ?? 0.5}%${target}`;
  }
  const target = Number(s.tsl_target_points ?? 0) > 0 ? ` · target ₹${s.tsl_target_points}` : "";
  return `TSL ₹${s.tsl_sl_points ?? 20} · trail ₹${s.tsl_trail_points ?? 10}${target}`;
}

/** The stop part of a strategy in a few words, e.g. "1.5× ATR" or "TSL ₹20 / ₹10". */
export function stopShort(s: Settings): string {
  if (s.use_stop === false) return "No stop";
  if (s.stop_type === "SMA_GAP") return `SMA-gap ×${s.gap_sl_mult}/×${s.gap_tp_mult}`;
  if (s.stop_type === "TSL") {
    if (s.tsl_mode === "PERCENT") {
      const target = Number(s.tsl_target_pct ?? 0) > 0 ? ` · T ${s.tsl_target_pct}%` : "";
      return `TSL ${s.tsl_sl_pct ?? 1}% / ${s.tsl_trail_pct ?? 0.5}%${target}`;
    }
    const target = Number(s.tsl_target_points ?? 0) > 0 ? ` · T ₹${s.tsl_target_points}` : "";
    return `TSL ₹${s.tsl_sl_points ?? 20} / ₹${s.tsl_trail_points ?? 10}${target}`;
  }
  if (s.stop_type === "SUPERTREND") return `Supertrend ${s.st_period ?? 10}/×${s.st_mult ?? 3}`;
  if (s.stop_type === "VWAP") return `VWAP ∓ ${s.vwap_stop_atr ?? 0.5} ATR`;
  if (s.stop_type === "SMART") return "Smart stop";
  return `${s.atr_multiplier ?? 1.5}× ATR`;
}

/** The SMA gap ranges that were ticked, e.g. "buy 0.02–0.5% · sell -0.5–-0.02%", or "". */
export function gapText(s: Settings): string {
  const parts: string[] = [];
  if (s.use_gap_long) parts.push(`buy ${s.gap_long_min ?? 0.02}–${s.gap_long_max ?? 0.5}%`);
  if (s.use_gap_short) parts.push(`sell ${s.gap_short_min ?? -0.5}–${s.gap_short_max ?? -0.02}%`);
  return parts.join(" · ");
}

/** Gap mode in a few words, e.g. "in ≥0.05/≤-0.05 · out 0.02/-0.02 · wait 2m", or "". */
export function gapModeText(s: Settings): string {
  if (!s.use_gap_mode) return "";
  const parts = [
    `in ≥${s.gap_entry_long ?? 0.05}/≤${s.gap_entry_short ?? -0.05}%`,
    `out ${s.gap_exit_long ?? 0.02}/${s.gap_exit_short ?? -0.02}%`,
  ];
  if (Number(s.gap_giveback_pct ?? 0) > 0) parts.push(`give back ${s.gap_giveback_pct}%`);
  if (s.gap_fade_confirm_sma) parts.push("exit on close past SMA");
  if (Number(s.gap_fade_min_candles ?? 0) > 0) parts.push(`fade ${s.gap_fade_min_candles} candles`);
  if (s.gap_fade_intrabar) parts.push("fade checked each second");
  if (s.gap_fade_minute) parts.push("fade checked each minute");
  if (Number(s.gap_entry_delay_min ?? 0) > 0) parts.push(`wait ${s.gap_entry_delay_min}m`);
  if (Number(s.gap_entry_window_min ?? 0) > 0) parts.push(`within ${s.gap_entry_window_min}m`);
  return parts.join(" · ");
}

const BB_EXIT_TEXT: Record<string, string> = { BAND: "band target", MIDDLE: "middle band", BOTH: "band + middle" };
type RunFilters = {
  text: string;
  bot: string;
  result: string;
  status: string;
  from: string;
  to: string;
  /** P&L range in ₹ (on the switch's basis, before / after charges), "" = no bound. */
  pnlMin: string;
  pnlMax: string;
  /** Fewest closed trades a run needs, "" = any. */
  minTrades: string;
  /** NEW = newest first (the server's order), BEST / WORST = by P&L, PER_TRADE = best P&L per trade. */
  order: string;
  /** Where the run came from (its source tag's label), "ALL" = any. */
  source: string;
  /** FAV = only starred runs, "ALL" = any. */
  fav: string;
  /** Keep only the best N runs (of those the other filters pass), "" = all. */
  best: string;
  /** What "best" means: NET = P&L, PER_TRADE = P&L per trade, ROC = return on the capital used, WIN = win %. */
  bestBy: string;
  /** Return on capital range in % (the run's P&L ÷ its capital: peak open value × the wallet's margin %), "" = no bound. */
  rocMin: string;
  rocMax: string;
  /** Capital range in ₹ (peak open value × the wallet's margin %), "" = no bound. */
  capMin: string;
  capMax: string;
};
const NO_FILTERS: RunFilters = {
  text: "", bot: "ALL", result: "ALL", status: "ALL", from: "", to: "", pnlMin: "", pnlMax: "", minTrades: "", order: "NEW",
  source: "ALL", fav: "ALL", best: "", bestBy: "NET", rocMin: "", rocMax: "", capMin: "", capMax: "",
};

/** Is the value inside a typed from / to range? Blank bounds are open; a swapped range is read the right way round. */
function inRange(value: number, rawLo: string | undefined, rawHi: string | undefined): boolean {
  const lo = boxNumber(rawLo ?? "");
  const hi = boxNumber(rawHi ?? "");
  if (lo == null && hi == null) return true;
  const [a, b] = lo != null && hi != null && lo > hi ? [hi, lo] : [lo, hi];
  if (a != null && value < a) return false;
  if (b != null && value > b) return false;
  return true;
}

/** The number the "Best runs" filter ranks by (higher is better), null for a run without trades. */
function bestScore(run: ReplayRun, by: string, capital: (r: ReplayRun) => number): number | null {
  const t = run.totals;
  if (!t.trades) return null;
  if (by === "PER_TRADE") return t.net / t.trades;
  if (by === "WIN") return t.win_rate;
  if (by === "ROC") {
    const cap = capital(run);
    return cap > 0 ? t.net / cap : null;
  }
  return t.net;
}

/** The best N runs by that score (the list's order is kept; ties go to the newer run). */
function keepBest(runs: ReplayRun[], f: RunFilters, capital: (r: ReplayRun) => number): ReplayRun[] {
  const n = Number(f.best);
  if (!n) return runs;
  const top = runs
    .map((r) => ({ r, v: bestScore(r, f.bestBy, capital) }))
    .filter((x): x is { r: ReplayRun; v: number } => x.v != null)
    .sort((a, b) => b.v - a.v || b.r.id - a.r.id)
    .slice(0, n);
  const keep = new Set(top.map((x) => x.r.id));
  return runs.filter((r) => keep.has(r.id));
}

/** A typed ₹ / count box as a number, or null when blank or not a number. */
function boxNumber(raw: string): number | null {
  const text = raw.replace(/[,₹\s]/g, "");
  if (!text || text === "-") return null;
  const n = Number(text);
  return Number.isFinite(n) ? n : null;
}

/** The runs in the order the Backtests "Order" menu asks for (a clicked column header still sorts on top). */
function orderRuns(runs: ReplayRun[], order: string): ReplayRun[] {
  if (order === "NEW") return runs;
  const perTrade = (r: ReplayRun) => (r.totals.trades ? r.totals.net / r.totals.trades : null);
  const key = (r: ReplayRun) => (order === "PER_TRADE" ? perTrade(r) : r.totals.trades ? r.totals.net : null);
  const sign = order === "WORST" ? 1 : -1;
  return [...runs].sort((a, b) => {
    const x = key(a);
    const y = key(b);
    if (x == null && y == null) return b.id - a.id;
    if (x == null) return 1; // runs without trades last either way
    if (y == null) return -1;
    return (x - y) * sign || b.id - a.id;
  });
}

/** Does a run pass the Backtests filters? Stock / run # search, bot, result, status, replayed dates, P&L range and
 * fewest trades. */
function runMatches(run: ReplayRun, f: RunFilters, capital: (r: ReplayRun) => number): boolean {
  const text = f.text.trim().toUpperCase();
  if (text) {
    const hay = [`#${run.id}`, String(run.id), ...run.symbols].join(" ").toUpperCase();
    if (!text.split(/[\s,]+/).filter(Boolean).every((part) => hay.includes(part))) return false;
  }
  if (f.bot !== "ALL" && String(Number(run.settings.bot ?? 1) || 1) !== f.bot) return false;
  if (f.source && f.source !== "ALL" && runSourceOf(run).label !== f.source) return false;
  if (f.fav === "FAV" && !run.favorite) return false;
  const t = run.totals;
  if (f.result === "PROFIT" && !(t.trades > 0 && t.net > 0)) return false;
  if (f.result === "LOSS" && !(t.trades > 0 && t.net < 0)) return false;
  if (f.result === "NONE" && t.trades > 0) return false;
  if (f.status !== "ALL" && run.status !== f.status) return false;
  if (f.from && run.end_date < f.from) return false;
  if (f.to && run.start_date > f.to) return false;
  const lo = boxNumber(f.pnlMin);
  const hi = boxNumber(f.pnlMax);
  if (lo != null || hi != null) {
    // A swapped range (min above max) is read the right way round.
    const [a, b] = lo != null && hi != null && lo > hi ? [hi, lo] : [lo, hi];
    if (a != null && t.net < a) return false;
    if (b != null && t.net > b) return false;
  }
  const fewest = boxNumber(f.minTrades);
  if (fewest != null && t.trades < fewest) return false;
  const capSet = boxNumber(f.capMin ?? "") != null || boxNumber(f.capMax ?? "") != null;
  const rocSet = boxNumber(f.rocMin ?? "") != null || boxNumber(f.rocMax ?? "") != null;
  if (capSet || rocSet) {
    // A run without a capital figure (no trades, or saved before the capital was kept) has no return to judge.
    const cap = capital(run);
    if (!(cap > 0)) return false;
    if (!inRange(cap, f.capMin, f.capMax)) return false;
    if (!inRange((t.net / cap) * 100, f.rocMin, f.rocMax)) return false;
  }
  return true;
}

// The runs list asks for the newest RUNS_PAGE runs, then RUNS_PAGE more per "Show older runs" (server cap 500).
const RUNS_PAGE = 50;
/** Runs one comparison takes (backend backtest_compare.MAX_RUNS: one colour each). */
export const COMPARE_MAX = 8;
const RUNS_MAX = 500;

/** The Bollinger exit in a few words, or "" when it was off. */
export function bbExitText(s: Settings): string {
  return BB_EXIT_TEXT[String(s.bb_exit ?? "OFF").toUpperCase()] ?? "";
}

/** The entry filters that were on, e.g. "VWAP, RSI", or "no filters". */
export function filtersShort(s: Settings): string {
  const on: string[] = [];
  if (s.use_vwap) on.push("VWAP");
  if (s.use_volume) on.push("Vol");
  if (s.use_density) on.push("Density");
  if (s.use_rsi) on.push("RSI");
  if (s.use_bollinger) on.push("BB");
  if (s.use_gap_long || s.use_gap_short) on.push("Gap");
  if (s.use_candle_dir) on.push("Candles");
  if (s.use_adx_filter) on.push("ADX");
  return on.length ? on.join(", ") : "no filters";
}

// Column keys of the three Backtests tables; their order is dragged and kept per browser (columnOrder.tsx).
type RunColKey = "run" | "days" | "strategy" | "trades" | "win" | "profit" | "loss" | "net" | "dd" | "qty" | "best" | "actions";
const RUN_COLS: RunColKey[] = ["run", "days", "strategy", "trades", "qty", "win", "profit", "loss", "net", "dd", "best", "actions"];
type DayColKey = "date" | "trades" | "wl" | "profit" | "loss" | "gross" | "charges" | "net" | "roc" | "cumulative" | "swing" | "capital";
const DAY_COLS: DayColKey[] = ["date", "trades", "wl", "profit", "loss", "gross", "charges", "net", "roc", "cumulative", "swing", "capital"];

/** One day's capital: the most it had blocked at one moment (open trades' value × the wallet's margin %), when and how
 * many positions. The day's P&L as % of it has its own column. */
function DayCapital({ peak, marginPct }: { peak?: ReplayCapitalPeak; marginPct: number }) {
  if (!peak || !(peak.peak_value > 0)) return <span className="text-slate-500">—</span>;
  const cap = (peak.peak_value * marginPct) / 100;
  const at = peak.peak_at ? peak.peak_at.slice(11, 16) : null;
  return (
    <span
      className="whitespace-nowrap"
      title={`Most in open trades at once: ${inr(peak.peak_value)} of shares (${peak.peak_positions} position${peak.peak_positions === 1 ? "" : "s"}${at ? ` at ${at}` : ""}) × ${marginPct} % margin = ${inr(cap)}.`}
    >
      {inr(cap)}
      <span className="text-slate-500">
        {at ? ` @${at}` : ""} · {peak.peak_positions} pos
      </span>
    </span>
  );
}

/** A day's or the run's P&L as % of its capital (the most blocked at one moment). */
function RocCell({ pnl, capital, what, bold = false }: { pnl: number; capital: number; what: string; bold?: boolean }) {
  const pct = pctOf(pnl, capital);
  return (
    <td
      className={clsx("px-2 text-right", bold ? "py-2 font-semibold" : "py-1.5", pct == null ? "text-slate-500" : pnlTone(pnl))}
      title={pct == null ? "No capital figure for these trades" : `${signed(pnl)} ÷ ${inr(capital)}, the most ${what} had blocked at one moment`}
    >
      {pctText(pct)}
    </td>
  );
}

/** Profit days and loss days each added up on its own, the total, and what they are of the capital used. */
function MoneyStrip({ days, net, capital, marginPct, basis }: { days: ReplayDayRow[]; net: number; capital: number; marginPct: number; basis: "gross" | "net" }) {
  const s = daySplit(days.map((d) => d.net));
  const flat = days.length - s.profitDays - s.lossDays;
  const tile = "rounded-lg border border-white/10 bg-white/[0.03] px-3 py-2";
  const label = "text-[11px] uppercase tracking-wider text-slate-400";
  const big = "font-mono text-base font-semibold tabular-nums";
  const of = (v: number) => (capital > 0 ? `${pctText(pctOf(v, capital))} of capital` : null);
  const count = (n: number) => `${n} day${n === 1 ? "" : "s"}`;
  const items: { label: string; value: string; cls: string; subs: (string | null)[]; title?: string }[] = [
    { label: "Profit days, added up", value: signed(s.profit), cls: "text-emerald-300", subs: [count(s.profitDays), of(s.profit)] },
    { label: "Loss days, added up", value: signed(s.loss), cls: "text-rose-300", subs: [count(s.lossDays), of(s.loss)] },
    { label: "Total P&L", value: signed(net), cls: pnlTone(net), subs: [`profit days + loss days, ${basisWords(basis)}`, flat ? `${count(flat)} at ₹0` : null] },
    {
      label: "Return on capital",
      value: capital > 0 ? pctText(pctOf(net, capital)) : "—",
      cls: capital > 0 ? pnlTone(net) : "text-slate-500",
      subs: [capital > 0 ? `of ${inr(capital)}, the whole run` : "no capital figure"],
      title: `Capital = the most money the run had blocked at one moment: open trades' value × ${marginPct} % margin (the wallet's setting)`,
    },
    {
      label: "Average day",
      value: days.length ? signed(net / days.length) : "—",
      cls: days.length ? pnlTone(net) : "text-slate-500",
      subs: [days.length ? of(net / days.length) : null, `over ${count(days.length)}`],
    },
  ];
  return (
    <div className="mb-3 px-2">
      <div className="mb-1 text-xs text-slate-400">
        Money made, money lost and what it is of the capital used <NewTag id="bt-day-split" />
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
        {items.map((i) => (
          <div key={i.label} className={tile} title={i.title}>
            <div className={label}>{i.label}</div>
            <div className={clsx(big, i.cls)}>{i.value}</div>
            {i.subs.filter(Boolean).map((x) => (
              <div key={x} className="text-xs text-slate-400">
                {x}
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

/** A day's highest and lowest P&L with times and which came first (display only; on the backtest basis switch). */
function SwingText({ s: raw, compact = false }: { s?: DaySwing | null; compact?: boolean }) {
  const basis = useBacktestBasis();
  if (!raw) return <span className="text-slate-500">—</span>;
  const s =
    basis === "net"
      ? { ...raw, high: raw.high_net, high_at: raw.high_net_at, low: raw.low_net, low_at: raw.low_net_at, first: raw.first_net }
      : raw;
  const first = s.first === "HIGH" ? "high first" : s.first === "LOW" ? "low first" : null;
  return (
    <span
      className="whitespace-nowrap font-mono"
      title={`Day's P&L (closed + open trades, ${basisWords(basis)}) at each replayed minute. Highest ${signed(s.high)} at ${s.high_at}, lowest ${signed(s.low)} at ${s.low_at}${first ? `; the ${first.replace(" first", "")} came first` : ""}.${basis === "gross" ? ` Ended ${signed(s.last)} at ${s.last_at}.` : ""}`}
    >
      <span className="text-slate-500">{compact ? "Hi " : "High "}</span>
      <span className={pnlTone(s.high)}>{signed(s.high)}</span>
      <span className="text-slate-500"> @{s.high_at}</span>
      <span className="text-slate-600"> · </span>
      <span className="text-slate-500">{compact ? "Lo " : "Low "}</span>
      <span className={pnlTone(s.low)}>{signed(s.low)}</span>
      <span className="text-slate-500"> @{s.low_at}</span>
      {first ? (
        <span className={clsx("ml-1.5 rounded px-1 text-[10px] font-sans font-semibold", s.first === "HIGH" ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300")}>
          {first}
        </span>
      ) : null}
    </span>
  );
}
type StockColKey = "symbol" | "trades" | "wl" | "win" | "profit" | "loss" | "gross" | "charges" | "net" | "dd";
const STOCK_COLS: StockColKey[] = ["symbol", "trades", "wl", "win", "profit", "loss", "gross", "charges", "net", "dd"];

export const SETTING_ROWS: [string, (s: Settings) => string][] = [
  ["SMA", (s) => `${s.sma_fast} / ${s.sma_slow}`],
  [
    "Stop",
    (s) =>
      s.use_stop === false
        ? "Off"
        : s.stop_type === "SMA_GAP"
          ? `SMA gap: stop ×${s.gap_sl_mult}, target ×${s.gap_tp_mult}, min gap ${s.gap_min_pct}%`
          : s.stop_type === "TSL"
            ? `Trailing: ${tslText(s)}`
          : s.stop_type === "SUPERTREND"
            ? `Supertrend line (${s.st_period ?? 10} candles, ×${s.st_mult ?? 3}), moved each candle`
          : s.stop_type === "VWAP"
            ? `VWAP ∓ ${s.vwap_stop_atr ?? 0.5} × ATR, moved each candle (tighter only)`
          : s.stop_type === "SMART"
            ? `Smart: each stock's ${s.smart_pct ?? 85}th-percentile recovered dip (${s.smart_days ?? 3} days), ${s.smart_min_pct ?? 0.3}-${s.smart_max_pct ?? 2}% of price, trails the best price`
          : `${s.atr_multiplier}× ATR (${s.atr_period})`,
  ],
  [
    "SMA cross exit",
    (s) =>
      s.cross_exit === false
        ? "Off (a cross does not close the trade)"
        : Number(s.exit_candle_minutes ?? 0) > 0 && Number(s.exit_candle_minutes) !== Number(s.candle_minutes ?? 1)
          ? `On, read on ${s.exit_candle_minutes}-min candles (no reverse)`
          : "On",
  ],
  ["Always in a trade", (s) => (s.always_in ? (s.always_in_reverse ? "On, reverse after a loss" : "On") : "Off")],
  ["Join morning trend", (s) => (s.join_trend ? `On, from ${s.join_after_min ?? 15} min after 09:15` : "Off")],
  ["Counter-candle exit", (s) => (Number(s.counter_exit_count ?? 0) > 0 ? `${s.counter_exit_count} candles against (${s.counter_rule ?? "COLOUR"}${s.counter_need_fast === false ? "" : ", past fast SMA"}${Number(s.counter_min_body ?? 0) > 0 ? `, body ≥ ${s.counter_min_body} × ATR` : ""})` : "Off")],
  ["Early reversal entry", (s) => (s.counter_entry ? "On" : "Off")],
  ["SMA 9 turn entry", (s) => (s.turn_entry ? `On (V-turn numbers below${s.uturn_on ? `; rounded U after ${s.uturn_run ?? 5} candles, ${s.uturn_min_pct ?? 0.005}%/candle` : ""}${s.turn_toward_cross ? "; only toward the 9/21 cross" : ""}${s.turn_gap_on ? `; gap range buy ${s.turn_gap_long_min ?? -0.2}…${s.turn_gap_long_max ?? 0.2}%, sell ${s.turn_gap_short_min ?? -0.2}…${s.turn_gap_short_max ?? 0.2}%` : ""}${s.turn_exit_candle ? "; closes on a candle of the other colour" : ""}${s.turn_colour_exit ? "; turn trades exit on the other colour" : ""})` : "Off")],
  ["Re-enter after counter exit", (s) => (Number(s.counter_exit_count ?? 0) > 0 && s.counter_reenter ? `Up to ${s.counter_reenter_max ?? 3} per SMA run` : "Off")],
  ["EMA entry", (s) => (s.use_ema ? `On (EMA ${s.ema_fast ?? 9} vs ${s.ema_slow ?? 200})` : "Off")],
  ["EMA cross exit", (s) => (s.ema_exit ? `On (EMA ${s.ema_fast ?? 9} vs ${s.ema_slow ?? 200})` : "Off")],
  ["MACD entry", (s) => (s.use_macd ? `On (${s.macd_fast ?? 12}/${s.macd_slow ?? 26}/${s.macd_signal ?? 9})` : "Off")],
  ["MACD cross exit", (s) => (s.macd_exit ? `On (${s.macd_fast ?? 12}/${s.macd_slow ?? 26}/${s.macd_signal ?? 9})` : "Off")],
  ["MACD histogram growing entry", (s) => (s.use_macd_grow ? `On (${s.macd_grow_candles ?? 2} candles)` : "Off")],
  ["MACD histogram exit", (s) => (s.macd_shrink_exit ? `On (${s.macd_shrink_candles ?? 2} candles against)` : "Off")],
  ["Technical setups", (s) => (String(s.setup_entry ?? "") ? `${String(s.setup_entry).split(",").join(", ")}${Number(s.setup_vol_mult ?? 1.5) > 0 ? `, volume at least ${s.setup_vol_mult ?? 1.5}×` : ""}${s.setup_trend !== false ? ", with the day's trend" : ""}${s.setup_only ? ", only these open trades" : ""}` : "Off")],
  ["Each stock's own exit", (s) => (s.own_exit ? `On${s.own_exit_replace === false ? ", next to the counter-candle and SMA 9 turn exits" : ", instead of the counter-candle and SMA 9 turn exits"} (only for stocks with a learned exit)` : "Off")],
  ["Time stop", (s) => (Number(s.time_stop_candles ?? 0) > 0 ? `After ${s.time_stop_candles} candle(s) unless ${s.time_stop_atr ?? 0.5}× ATR in profit` : "Off")],
  ["Don't chase", (s) => (s.use_stretch ? `No entry over ${s.stretch_max_atr ?? 1.5}× ATR beyond SMA ${s.stretch_line === "SLOW" ? "slow" : "fast"}` : "Off")],
  ["Setup failed exit", (s) => (s.fail_exit ? `Close back beyond ${s.fail_level === "MEDIUM" ? "the middle SMA" : "the signal candle"}${Number(s.fail_candles ?? 3) > 0 ? ` in ${s.fail_candles ?? 3} candle(s)` : ""}` : "Off")],
  ["Peak guard", (s) => (s.peak_guard ? `From ${s.peak_min_atr ?? 1.5}× ATR profit, keep ${s.peak_keep ?? 85}% after a peak sign` : "Off")],
  ["Quantity after a split", (s) => (s.split_qty === "TIMES" ? `Usual quantity × the split, for ${s.split_qty_days ?? 90} days` : s.split_qty === "OWN" ? `${s.split_qty_own ?? 0} shares, for ${s.split_qty_days ?? 90} days` : "Usual")],
  ["Pause after losses in a row", (s) => (Number(s.loss_streak_max ?? 0) > 0 ? `After ${s.loss_streak_max} (${Number(s.loss_streak_pause_min ?? 30) > 0 ? `${s.loss_streak_pause_min ?? 30} min` : "rest of the day"})` : "Off")],
  ["Enter on the Trend quality arm", (s) => (s.arm_entry ? `On (entry checks asked for ${Number(s.arm_entry_wait_min ?? 30) > 0 ? `${s.arm_entry_wait_min ?? 30} min` : "the rest of the day"})` : "Off")],
  ["Three-SMA entry (gaps widening)", (s) => (s.stack_entry ? `On (third SMA ${s.stack_third ?? 50}, widening ${s.stack_widen ?? 2} candle(s), each gap at least ${s.stack_min_gap ?? 0.05}%${s.stack_pairs === "FAST" ? ", gaps read on the fast / middle pair only" : ""}${s.stack_fresh ? `, lined up within ${s.stack_fresh_candles ?? 6} candle(s)` : ""}${s.stack_only ? ", only this opens trades" : ""})` : "Off")],
  ["Nifty direction check", (s) => (s.use_index ? `On (${{ SMA: "Nifty's averages", DAY: "Nifty up / down on the day", BOTH: "averages and the day" }[String(s.index_rule ?? "SMA")] ?? s.index_rule})` : "Off")],
  ["Candle-pattern check", (s) => (s.pc_entry ? `On (${String(s.pc_set ?? "STRONG").toUpperCase() === "ALL" ? "any" : "strong"} patterns, last ${s.pc_within ?? 1} candle(s), ${Number(s.pc_minutes ?? 0) || "bot's own"} min)` : "Off")],
  ["Candle-pattern exit", (s) => (s.pc_exit ? "On" : "Off")],
  ["Chart indicators (entry checks)", (s) => (s.ind_entry ? String(s.ind_entry).toUpperCase().replace(/,/g, ", ") : "Off")],
  ["Chart indicators (exits)", (s) => (s.ind_exit ? String(s.ind_exit).toUpperCase().replace(/,/g, ", ") : "Off")],
  ["Fast / medium SMA exit", (s) => (s.triple_exit && s.sma_medium ? `On (${s.sma_fast ?? 9} / ${s.sma_medium})` : "Off")],
  ["Cumulative delta entry", (s) => (s.use_cvd ? `On (${s.cvd_lookback ?? 5} candles)` : "Off")],
  ["Cumulative delta divergence exit", (s) => (s.cvd_div_exit ? `On (${s.cvd_div_lookback ?? 10} candles)` : "Off")],
  ["Reverse instead of only closing", (s) => (s.reverse_on_exit ? String(s.reverse_on_exit) : "Off")],
  [
    "How exits combine",
    (s) =>
      String(s.exit_join ?? "OR").toUpperCase() === "AND" && String(s.exit_group ?? "").includes(",")
        ? `AND: ${String(s.exit_group).toLowerCase().replace(/,/g, " + ")}${Number(s.exit_need ?? 0) > 0 ? `, any ${s.exit_need}` : ", all"} within ${s.exit_within ?? 3} candles`
        : "OR (any one closes)",
  ],
  ["Reversed trade: close on the other colour", (s) => (s.reverse_colour_exit ? "On" : "Off")],
  [
    "Reversed trades' own settings",
    (s) => {
      const own = readReverse(s.reverse_settings);
      const parts = Object.entries(own).map(([k, v]) => `${k} ${typeof v === "boolean" ? (v ? "on" : "off") : v}`);
      return parts.length ? parts.join(", ") : "Same as the bot";
    },
  ],
  ["Heikin Ashi colours", (s) => (s.ha_colours ? (s.ha_scope === "ENTRY" ? "Entries only" : s.ha_scope === "EXIT" ? "Exits only" : "On") : "Off")],
  ["Room and reward check", (s) => (s.use_room ? `On (${s.room_min_atr ?? 1} ATR to ${String(s.room_levels ?? "TODAY,SWING,PREV,PIVOT").toLowerCase().replace(/,/g, " / ")}${Number(s.room_min_rr ?? 1.5) > 0 ? `, reward ${s.room_min_rr ?? 1.5}× the stop` : ""}${Number(s.room_wait_min ?? 30) > 0 ? `, waits ${s.room_wait_min ?? 30} min` : ", no wait"})` : "Off")],
  ["Skip sideways candles", (s) => (s.use_sideways ? `On (last ${s.sideways_candles ?? 6} candles, efficiency ${s.sideways_eff ?? 0.5}, ${Number(s.sideways_atr ?? 1) > 0 ? `${s.sideways_atr ?? 1} ATR` : "any move"})` : "Off")],
  ["Fresh trend entry", (s) => (s.use_fresh ? `On (volume ${s.fresh_rvol ?? 1.5}× usual)` : "Off")],
  ["Price level entry", (s) => (s.use_level ? `On (${{ BB_MIDDLE: "Bollinger middle", BB_UPPER: "outer Bollinger band", PIVOT_P: "pivot P", PIVOT_R1: "R1 / S1", CPR: "CPR top / bottom", PREV_DAY: "yesterday's high / low" }[String(s.level_line ?? "BB_MIDDLE")] ?? s.level_line})` : "Off")],
  ["52-week high entry", (s) => (s.use_high52 ? `On (${{ LONG: "buys at the 52-week high only", SHORT: "sells at the 52-week low only", BOTH: "buys at the high, sells at the low" }[String(s.high52_side ?? "LONG")] ?? s.high52_side}${Number(s.high52_pct ?? 0) > 0 ? `, within ${s.high52_pct}%` : ", a close at the level"})` : "Off")],
  ["Supertrend entry", (s) => (s.use_supertrend ? `On (${s.st_period ?? 10}, ${s.st_mult ?? 3})` : "Off")],
  ["Supertrend exit", (s) => (s.st_exit ? `On (${s.st_period ?? 10}, ${s.st_mult ?? 3})` : "Off")],
  ["Slow SMA exit", (s) => (s.slow_sma_exit ? "On" : "Off")],
  [
    "After a stop-loss exit",
    (s) =>
      s.stop_handoff === "BACK" || s.stop_handoff === "BOT2" || s.stop_handoff === "BOT3"
        ? `Stock moves ${s.stop_handoff === "BACK" ? "back to the bot it came from" : s.stop_handoff === "BOT2" ? "to Bot 2" : "to Bot 3"}${s.stop_handoff_loss === false ? "" : " (only at a loss)"}`
        : "Stays",
  ],
  ["SMA 9 V-turn exit", (s) => (s.vturn_exit ? `On (run ${s.vturn_move_pct ?? 0.02}%, turn ${s.vturn_turn_pct ?? 0.015}%/candle within ${s.vturn_within ?? 6})${s.vturn_handoff ? "; a loss moves the stock to Bot 2" : ""}` : "Off")],
  ["SMA 9 slope exit", (s) => (s.slope_exit ? `On (over ${s.slope_lookback ?? 2} candles, bend ${s.slope_bend_pct ?? 60}%${s.slope_turn === false ? "" : `, turn ${s.slope_turn_pct ?? 0.02}%/candle`})` : "Off")],
  ["SMA 9 deceleration guard", (s) => (s.decel_exit ? `On (${s.decel_drop_pct ?? 50}% off peak, arms ${s.decel_arm_atr ?? 0.1} ATR, ${s.decel_confirm === "OFF" ? "no close check" : "close through SMA 9"}${s.decel_peak_from === "RUN" ? ", peak from run start" : ""})` : "Off")],
  ["Staged stop plan", (s) => (s.stop_plan ? `Breakeven at +${s.plan_be_r ?? 1.5}R, Supertrend trail from +${s.plan_trail_r ?? 2}R` : "Off")],
  ["SMA 9 slope candle", (s) => (Number(s.slope_minutes ?? 0) > 0 ? `${s.slope_minutes}-min candles` : "Bot's own candle")],
  ["Recovery hold", (s) => (s.recovery_hold ? `On (target ${s.recovery_tolerance_pct ?? 0.15}%, floor ${s.recovery_emergency_mult ?? 1.5}× / ${s.recovery_atr_mult ?? 2.5}× ATR, ${s.recovery_max_candles ?? 6} candles${s.recovery_sma_target === false ? ", slow SMA touch ignored" : ""}${s.recovery_handoff === false ? "" : ", hand-off to Bot 2"})` : "Off")],
  ["Breakout hand-off", (s) => (s.breakout_handoff ? `On (candle ${s.breakout_atr_mult ?? 1.8}× ATR + gap ${s.breakout_gap_pct ?? 0.2}% or volume ${s.breakout_volume_mult ?? 1.5}×, to Bot 3)` : "Off")],
  ["Tall-candle pullback", (s) => (s.tall_pullback ? `On (${s.tall_atr_mult ?? 1.5}× ATR, wait ${s.tall_expiry_candles ?? 2} candles)` : "Off")],
  ["Day high/low guard", (s) => (s.day_extreme_guard ? `On (within ${s.day_extreme_pct ?? 0.15}%, wait ${s.day_extreme_pull_pct ?? 0.15}% back or the fast SMA, ${s.day_extreme_candles ?? 3} candles)` : "Off")],
  ["Entry candle must go the trade's way", (s) => (s.entry_candle_confirm ? `On (${s.entry_candle_pct ?? 0.05}% past its open, wait ${s.entry_candle_max ?? 2} candles)` : "Off")],
  ["Fibonacci", (s) => {
    const on = [
      s.use_fib ? `zone check ${s.fib_zone_from ?? 38.2}-${s.fib_zone_to ?? 61.8}%` : "",
      s.fib_pull ? `wait for the ${s.fib_pull_level ?? 50}% pullback (${s.fib_pull_candles ?? 3} candles)` : "",
      s.fib_target ? `target at the ${s.fib_target_ext ?? 161.8}% extension` : "",
    ].filter(Boolean);
    return on.length ? `On (${on.join("; ")}; swing over ${s.fib_lookback ?? 20} candles, at least ${s.fib_min_swing_pct ?? 0.3}%)` : "Off";
  }],
  ["Day high / low target", (s) => (s.day_target ? `On (today's or yesterday's, whichever first; at least ${s.day_target_min_pct ?? 0.2}% from the entry${Number(s.day_target_skip_min ?? 0) > 0 ? `, today's from 09:15 + ${s.day_target_skip_min} min` : ""}${Number(s.day_target_early_pct ?? 0) > 0 ? `, ${s.day_target_early_pct}% early` : ""})` : "Off")],
  ["Loss limit per trade", (s) => (Number(s.trade_loss_rs ?? 0) > 0 ? `₹${Number(s.trade_loss_rs).toLocaleString("en-IN")} (that trade closes)` : "Off")],
  ["Stock's day net", (s) => (s.stock_day_net && Number(s.stock_day_net_start ?? 0) > 0 ? `From ₹${Number(s.stock_day_net_start).toLocaleString("en-IN")} day profit, keep ${s.stock_day_net_keep ?? 70}%${Number(s.stock_day_net_start2 ?? 0) > 0 ? `, ${s.stock_day_net_keep2 ?? 75}% from ₹${Number(s.stock_day_net_start2).toLocaleString("en-IN")}` : ""}; then done for the day` : "Off")],
  ["Group day loss", (s) => (s.group_loss && Number(s.group_loss_rs ?? 0) > 0 && String(s.group_loss_symbols ?? "") ? `₹${Number(s.group_loss_rs).toLocaleString("en-IN")} for ${String(s.group_loss_symbols).split(",").join(", ")} together (done for the day)` : "Off")],
  ["Stock's day loss", (s) => (Number(s.stock_day_loss ?? 0) > 0 ? `₹${Number(s.stock_day_loss).toLocaleString("en-IN")} (done for the day)` : "Off")],
  ["Safety net starts", (s) => (!s.target_net ? "Off" : s.target_net_start === "RS" ? `Any trade at ₹${s.target_net_start_rs ?? 500} profit` : s.target_net_start === "ATR" ? `Any trade at ${s.target_net_start_atr ?? 1}× ATR profit` : s.target_net_start === "PCT" || !s.target_net_start ? `Any trade at ${s.target_net_start_pct ?? 0.25}% profit` : "At the pivot / day target (old runs)")],
  ["Profit safety net", (s) => (s.target_net ? `On (keep ${s.target_net_keep ?? 70}% of the best profit${Number(s.target_net_at2 ?? 2) > 0 ? `, ${s.target_net_keep2 ?? 75}% from ${s.target_net_at2 ?? 2}× the start distance` : ""})` : "Off")],
  ["Live SMA re-check at the order", (s) => (s.live_sma_check ? `On${Number(s.live_sma_min_gap ?? 0) > 0 ? ` (SMA 9 at least ${s.live_sma_min_gap}% beyond SMA 21)` : ""}` : "Off")],
  ["Candle-extreme limit", (s) => (s.extreme_entry ? `On (${s.extreme_anchor === "SMA_9" ? "low/high or fast SMA" : "low/high"}, cancel beyond ${s.extreme_invalid_pct ?? 0.05}%, wait ${s.extreme_expiry_candles ?? 2} candles${s.extreme_cancel_on_cross === false ? "" : ", cancel on a cross against"})` : "Off")],
  ["Late entry", (s) => (Number(s.late_entry_min ?? 0) > 0 ? `${s.late_entry_min} min after a refused cross` : "Off")],
  ["Quantity", (s) => (s.qty == null ? "As each trade had" : String(s.qty))],
  ["VWAP filter", (s) => (s.use_vwap ? "On" : "Off")],
  ["Volume filter", (s) => (s.use_volume ? `≥ ${s.volume_min_ratio}× avg of 20` : "Off")],
  ["Density filter", (s) => (s.use_density ? `≥ ${s.density_min_pct}%` : "Off")],
  [
    "RSI filter",
    (s) => (s.use_rsi ? `buy ${s.rsi_long_min}–${s.rsi_long_max}, sell ${s.rsi_short_min}–${s.rsi_short_max}` : "Off"),
  ],
  [
    "Bollinger filter",
    (s) =>
      s.use_bollinger
        ? `${s.bb_period ?? 20} / ${s.bb_std ?? 2}σ · squeeze < ${s.bb_min_width_pct ?? 0.15}%`
        : "Off",
  ],
  ["SMA gap filter", (s) => gapText(s) || "Off"],
  [
    "Candle direction",
    (s) => (s.use_candle_dir ? `last ${s.candle_dir_count ?? 2} · ${String(s.candle_dir_rule ?? "CLOSES").toLowerCase()}` : "Off"),
  ],
  ["SMA gap mode", (s) => gapModeText(s) || "Off"],
  [
    "Bollinger exit",
    (s) => (bbExitText(s) ? `${bbExitText(s)} · ${s.bb_period ?? 20} / ${s.bb_std ?? 2}σ` : "Off"),
  ],
  ["ADX filter", (s) => (s.use_adx_filter ? `≥ ${s.adx_threshold}` : "Off")],
  ["Daily loss limit", (s) => inr(Number(s.max_daily_loss ?? 0))],
  ["No new entries after", (s) => String(s.entry_cutoff_time ?? "15:00")],
  ["Square-off", (s) => String(s.square_off_time ?? "15:15")],
];

/** The fast-mover hand-off's snapshot a run keeps (replay.py `fast_bot`): its settings and Bot 5's strategy fields. */
type FastBotSnapshot = { settings?: Record<string, unknown>; bot5?: Record<string, unknown> };

function fastBotOf(settings: Settings): FastBotSnapshot | null {
  const raw = (settings as Record<string, unknown>).fast_bot;
  return raw && typeof raw === "object" ? (raw as FastBotSnapshot) : null;
}

/**
 * Bot 5's part of a run's settings, for the run detail and the PDF: how a stock is handed to Bot 5
 * and the strategy Bot 5 then trades it with. Empty when the run played without the hand-off.
 */
export function bot5Rows(settings: Settings): [string, string][] {
  const snap = fastBotOf(settings);
  if (!snap) return [];
  const fb = snap.settings ?? {};
  const rule = String(fb.rule ?? "MOVE");
  const move = `${fb.pct ?? 0.5}% within ${fb.minutes ?? 3} min`;
  const speed = `${fb.speed ?? 0.15}%/min over ${fb.speed_minutes ?? 5} min`;
  const rows: [string, string][] = [
    ["Fast movers → Bot 5", fb.on === false ? "Off" : `On (from Bot${Array.isArray(fb.sources) && fb.sources.length > 1 ? "s" : ""} ${Array.isArray(fb.sources) ? fb.sources.join(", ") : "1-4"})`],
    ["Bot 5 · fast move", rule === "EITHER" ? `${move} or ${speed}` : rule === "SPEED" ? speed : move],
    ["Bot 5 · only in profit", Number(fb.min_profit_pct ?? 0) > 0 ? `≥ ${fb.min_profit_pct}% from entry` : "Any trade"],
    ["Bot 5 · trades per stock", Number(fb.bot5_trades ?? 1) > 0 ? `${fb.bot5_trades ?? 1}, then back to its bot` : "All day"],
    ["Bot 5 · entry checks first", fb.entry_checks === false ? "Off (enters whatever they say)" : "On"],
    ["Bot 5 · side", fb.flip ? "Flip: the other side of the trade that moved" : "Same side as the trade that moved"],
    ["Bot 5 · hand-offs per day", String(fb.max_day ?? 10)],
  ];
  if (snap.bot5 && typeof snap.bot5 === "object") {
    const b5 = snap.bot5 as Settings;
    for (const [label, fmt] of SETTING_ROWS) {
      try {
        rows.push([`Bot 5 · ${label}`, fmt(b5)]);
      } catch {
        // A field the snapshot lacks: skip the row rather than fail the PDF.
      }
    }
  }
  return rows;
}

/** Replay runs side by side, and one run's day-wise P&L. */
export function BacktestRuns() {
  // Before / after charges for every figure here (BacktestBasisSwitch); a change reloads the runs on that basis.
  const basis = useBacktestBasis();
  // The practice wallet's margin share (20 % = 5x): a run's capital = the most money it had in open trades × that.
  const [marginPct, setMarginPct] = useState(20);
  useEffect(() => {
    smaApi
      .wallet()
      .then((w) => setMarginPct(w?.margin_pct || 20))
      .catch(() => undefined);
  }, []);
  const capitalOf = (run: ReplayRun) => ((run.capital?.peak_value ?? 0) * marginPct) / 100;
  const [runs, setRuns] = useState<ReplayRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);
  const [detail, setDetail] = useState<ReplayRun | null>(null);
  const [printing, setPrinting] = useState<number | null>(null);
  const [filters, setFilters] = useState<RunFilters>(NO_FILTERS);
  const [starting, setStarting] = useState<number | null>(null);
  // Runs ticked for Compare, in the order ticked: the first is the base of the comparison.
  const [picked, setPicked] = useState<number[]>([]);
  const togglePick = (id: number) =>
    setPicked((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : cur.length >= COMPARE_MAX ? cur : [...cur, id]));

  /** Replay the same stocks and days again on the run's bot, with that bot's settings as they are now. */
  /** Carry a finished run on past its last day with its own saved settings (one run covers both stretches). */
  const carryOn = async (run: ReplayRun) => {
    const bot = Number(run.settings.bot ?? 1) || 1;
    setStarting(run.id);
    try {
      const can = await smaApi.replayExtendable(run.id);
      if (!can.ok || !can.next_day) {
        setError(can.why || `Run #${run.id} cannot be carried on.`);
        return;
      }
      const ask =
        `Carry run #${run.id} on from ${can.next_day}?\n\n` +
        `It plays the days after ${can.last_day} with the run's own saved settings (not ${replayBotName(bot)}'s settings now), ` +
        `so the run then covers ${run.start_date} to the day you pick. The days already played keep their results. ` +
        `Holidays are skipped. Practice money only.\n\nPlay up to which day? (YYYY-MM-DD; ${can.latest} = the latest finished day)`;
      const until = window.prompt(ask, can.latest ?? "");
      if (until === null) return;
      const endDate = until.trim() || null;
      const g = await gateBacktest(bot, {
        label: `carry run #${run.id} on from ${can.next_day}`,
        queue: { path: "/api/replay/extend", payload: { run_id: run.id, end_date: endDate, speed: 300 } },
      });
      if (g !== "go") {
        setQueueNote(gateNote(g, bot));
        if (g === "queued") setQueueKey((k) => k + 1);
        return;
      }
      const info = await smaApi.replayExtend(run.id, endDate, 300);
      setError(info.notes && info.notes.length ? info.notes.join(" · ") : null);
      load();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Carry on failed");
    } finally {
      setStarting(null);
    }
  };

  const runAgain = (run: ReplayRun, basis: PriceBasis = run.settings.price_basis === "OLD" ? "OLD" : "CURRENT") => {
    const bot = Number(run.settings.bot ?? 1) || 1;
    const days = run.end_date !== run.start_date ? `${run.start_date} → ${run.end_date}` : run.start_date;
    const ask =
      `Run ${days} again on ${replayBotName(bot)} with ${run.symbols.join(", ")}?\n\n` +
      `It uses its settings as they are now (not run #${run.id}'s), so you can compare the two runs. ` +
      `If ${replayBotName(bot)} is already playing a backtest, you are asked whether to stop it or queue this one. Practice money only.\n\n` +
      `The new run is tagged "from run #${run.id}". Notes for it (optional, e.g. what you changed):`;
    const note = window.prompt(ask, "");
    if (note === null) return;
    setStarting(run.id);
    const args = [
      run.start_date,
      run.start_time || "09:15",
      300,
      run.end_date,
      run.symbols,
      bot,
      Boolean(run.settings.as_armed),
      Boolean(run.settings.play_handoffs),
      // Run again keeps where the run came from (its source tag).
      (typeof run.settings.origin === "string" ? run.settings.origin : "replay") as ReplayOrigin,
      { from_run: run.id, run_note: note, day_cap: run.settings.day_trade_cap !== 0, price_basis: basis },
    ] as const;
    gateBacktest(bot, {
      label: `run #${run.id} again (${days})`,
      queue: bot <= 4 ? { path: "/api/replay/start", payload: replayStartBody(...args) } : undefined,
    })
      .then(async (g) => {
        if (g !== "go") {
          setQueueNote(gateNote(g, bot));
          if (g === "queued") setQueueKey((k) => k + 1);
          return;
        }
        await smaApi.replayStart(...args);
        setError(null);
        load();
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Run again failed"))
      .finally(() => setStarting(null));
  };

  const canRunAgain = (run: ReplayRun) =>
    run.status !== "RUNNING" && !scalpPickOf(run.settings) && run.symbols.length > 0;
  const otherPrice = (run: ReplayRun) => (canRunAgain(run) ? (basis: PriceBasis) => runAgain(run, basis) : undefined);

  // The backtest queue (backtest_queue.py): runs queued again play one after another, never next to another replay.
  const [queueKey, setQueueKey] = useState(0);
  const [queueing, setQueueing] = useState<string | null>(null);
  const [queueNote, setQueueNote] = useState<string | null>(null);
  const queueable = (run: ReplayRun) =>
    // An MCX run is not queued: the queue plays the stock bots' backtests (Run again starts it at once instead).
    run.id > 0 && Number(run.settings.bot ?? 1) !== MCX_REPLAY_BOT && !scalpPickOf(run.settings) && (run.symbols.length > 0 || Boolean(run.settings.as_armed));
  /** Queue runs again: each run's stocks and days on its bot, with the bot's settings as they are when it starts. */
  const queueRuns = async (list: ReplayRun[], key: string) => {
    const ok = list.filter(queueable);
    if (!ok.length) {
      setError("None of these runs can be queued again (pick runs and live days are not replays of a stock list).");
      return;
    }
    setQueueing(key);
    setQueueNote(null);
    let done = 0;
    try {
      for (const run of ok) {
        await smaApi.backtestQueueAddReplay({
          date: run.start_date,
          end_date: run.end_date,
          start: run.start_time || "09:15",
          symbols: run.symbols,
          bot: Math.min(4, Number(run.settings.bot ?? 1) || 1),
          as_armed: Boolean(run.settings.as_armed),
          play_handoffs: run.settings.play_handoffs == null ? true : Boolean(run.settings.play_handoffs),
          day_cap: run.settings.day_trade_cap !== 0,
          price_basis: run.settings.price_basis === "OLD" ? "OLD" : "CURRENT",
          note: `again from run #${run.id}`,
          from_run: run.id,
        });
        done += 1;
      }
      setError(null);
      const skipped = list.length - ok.length;
      setQueueNote(
        `Queued ${done} run${done === 1 ? "" : "s"}${skipped ? ` (${skipped} skipped: not a stock-list replay)` : ""}. ` +
          "They play one after another at full speed, each with its bot's settings as they are when it starts.",
      );
    } catch (err: unknown) {
      setError(`${done ? `Queued ${done}, then: ` : ""}${err instanceof Error ? err.message : "Could not queue it"}`);
    } finally {
      setQueueing(null);
      setQueueKey((k) => k + 1);
    }
  };

  const downloadPdf = useCallback(async (run: ReplayRun) => {
    setPrinting(run.id);
    try {
      await downloadRunPdf(run);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? `PDF for run #${run.id} failed: ${err.message}` : "PDF failed");
    } finally {
      setPrinting(null);
    }
  }, []);

  // The newest run opens by itself once, so its day-wise P&L shows without a click.
  const autoOpened = useRef(false);
  // How many of the newest runs to list; "Show older runs" raises it (the server keeps every run).
  const [limit, setLimit] = useState(RUNS_PAGE);
  const load = useCallback(() => {
    smaApi
      .replayRuns(limit)
      .then((rows) => {
        setRuns(rows);
        setError(null);
        if (!autoOpened.current && rows.length > 0) {
          autoOpened.current = true;
          setOpenId(rows[0].id);
        }
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Runs did not load"));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [limit, basis]);

  useEffect(() => {
    load();
    // Every 15 s and only while the tab is shown: each read costs the backtest server time a playing replay needs.
    const poll = setInterval(() => {
      if (typeof document === "undefined" || !document.hidden) load();
    }, RUNS_REFRESH_MS);
    return () => clearInterval(poll);
  }, [load]);

  useEffect(() => {
    if (openId == null) {
      setDetail(null);
      return;
    }
    let stop = false;
    const fetchOne = () =>
      smaApi
        .replayRun(openId)
        .then((run) => {
          if (!stop) setDetail(run);
        })
        .catch(() => {});
    fetchOne();
    const poll = setInterval(() => {
      if (typeof document === "undefined" || !document.hidden) fetchOne();
    }, RUNS_REFRESH_MS);
    return () => {
      stop = true;
      clearInterval(poll);
    };
  }, [openId, basis]);

  type RunKey = "id" | "days" | "strategy" | "trades" | "win" | "profit" | "loss" | "net" | "dd" | "qty" | "best";
  const shownRuns = useMemo(
    () => orderRuns(keepBest((runs ?? []).filter((run) => runMatches(run, filters, capitalOf)), filters, capitalOf), filters.order),
    // capitalOf follows the wallet's margin %.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [runs, filters, marginPct]
  );
  const filtering = JSON.stringify(filters) !== JSON.stringify(NO_FILTERS);
  const runCols = useColumnOrder<RunColKey>("backtests.cols.runs", RUN_COLS);
  const bestPairs = useBestPairs(shownRuns, basis, runCols.order.includes("best"));
  const { sorted: sortedRuns, sort: runSort, onSort: onRunSort } = useSort<ReplayRun, RunKey>(shownRuns, (r, k) =>
    k === "id"
      ? r.id
      : k === "days"
        ? r.start_date
        : k === "strategy"
          ? strategyLabel(r.settings)
          : k === "trades"
            ? r.totals.trades
            : k === "win"
              ? r.totals.trades
                ? r.totals.win_rate
                : null
              : k === "profit"
                ? r.totals.profit
                : k === "loss"
                  ? r.totals.loss
                  : k === "net"
                    ? r.totals.net
                    : k === "qty"
                      ? (r.quantities?.[r.quantities.length - 1]?.qty ?? null)
                      : k === "best"
                        ? (bestPairs[r.id]?.best?.total ?? null)
                        : capitalOf(r)
  );

  // "Select to delete": its own ticks (not the Compare ones, which stop at 8), deleted one after another.
  const [delMode, setDelMode] = useState(false);
  const [doomed, setDoomed] = useState<number[]>([]);
  const [delNote, setDelNote] = useState<string | null>(null);
  const [delBusy, setDelBusy] = useState(false);
  const toggleDoomed = (id: number) => setDoomed((cur) => (cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]));
  const removeMany = async () => {
    const ids = [...doomed];
    if (!ids.length) return;
    const list = ids.length > 12 ? `${ids.slice(0, 12).map((id) => `#${id}`).join(", ")} and ${ids.length - 12} more` : ids.map((id) => `#${id}`).join(", ");
    if (!window.confirm(`Delete ${ids.length} run${ids.length === 1 ? "" : "s"} (${list}) and their replay trades? This cannot be undone.`)) return;
    setDelBusy(true);
    setDelNote(null);
    let done = 0;
    const failed: string[] = [];
    for (const id of ids) {
      try {
        await smaApi.deleteReplayRun(id);
        done += 1;
      } catch (err: unknown) {
        failed.push(`#${id}: ${err instanceof Error ? err.message : "failed"}`);
      }
    }
    setDelBusy(false);
    setDoomed(ids.filter((id) => failed.some((f) => f.startsWith(`#${id}:`))));
    setPicked((cur) => cur.filter((id) => !ids.includes(id) || failed.some((f) => f.startsWith(`#${id}:`))));
    if (openId != null && ids.includes(openId)) setOpenId(null);
    setDelNote(`Deleted ${done} run${done === 1 ? "" : "s"}.${failed.length ? ` Not deleted: ${failed.join("; ")}` : ""}`);
    if (!failed.length) setDelMode(false);
    load();
  };

  const remove = (run: ReplayRun) => {
    if (!window.confirm(`Delete run #${run.id} (${run.start_date} → ${run.end_date}) and its replay trades?`)) return;
    smaApi
      .deleteReplayRun(run.id)
      .then(() => {
        if (openId === run.id) setOpenId(null);
        load();
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Delete failed"));
  };

  if (runs == null) {
    return (
      <div aria-busy="true" className="space-y-2 border-t border-white/10 p-4">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-10 w-full" />
        ))}
      </div>
    );
  }

  const best = runs.filter((r) => r.totals.trades > 0).reduce<ReplayRun | null>(
    (top, r) => (top == null || r.totals.net > top.totals.net ? r : top),
    null
  );

  return (
    <div className="border-t border-white/10">
      <p className="px-4 pt-3 text-xs text-slate-400">
        Each replay run with the strategy settings it used. Run the same days again with other settings to compare. P&amp;L
        is practice money on Groww&apos;s past candles, shown {basisWords(basis)}.{" "}
        <BacktestBasisSwitch className="ml-1 align-middle" /> <NewTag id="bt-charges-switch" />
      </p>
      {error ? (
        <p role="alert" className="px-4 pt-2 text-xs text-rose-300">
          {error}
        </p>
      ) : null}
      {queueNote ? <p className="px-4 pt-2 text-xs text-emerald-300">{queueNote}</p> : null}
      <div className="px-4">
        <BacktestQueuePanel bot={1} refreshKey={queueKey} />
      </div>
      {runs.length === 0 ? (
        <p className="px-4 py-6 text-sm text-slate-400">
          No runs yet. Use “Replay past days” above: pick a From and To date and press Start.
        </p>
      ) : (
        <>
        <RunFilterBar
          filters={filters}
          onChange={setFilters}
          shown={shownRuns.length}
          total={runs.length}
          sources={Array.from(new Set(runs.map((r) => runSourceOf(r).label))).sort()}
          marginPct={marginPct}
        />
        {/* Pinned under the blotter bar, so runs far down the list can be ticked and compared without scrolling back. */}
        <div
          className="z-10 flex flex-wrap items-center gap-2 border-b border-white/10 bg-[#1E222D] px-4 py-2 text-xs md:sticky"
          style={{ top: "var(--blotter-pin-top, 0px)" }}
        >
          {picked.length ? (
            <>
              {picked.length >= 2 ? (
                <a
                  href={`/terminal/compare/?runs=${picked.join(",")}`}
                  target="_blank"
                  rel="noopener"
                  className="inline-flex min-h-9 items-center gap-1 rounded-md bg-accentSky px-3 font-semibold text-on-accent hover:opacity-90"
                  title="Opens a new page: which strategy did best, on which stocks and which days"
                >
                  Compare {picked.length} runs <NewTag id="term-compare-detail" link={false} />
                </a>
              ) : (
                <span className="text-slate-300">Tick at least one more run.</span>
              )}
              <span className="flex flex-wrap items-center gap-1">
                {picked.map((id, i) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => togglePick(id)}
                    title={`Untick ${runName(id)}`}
                    className="inline-flex min-h-8 items-center gap-1 rounded-md border border-sky-400/40 bg-sky-500/10 px-2 font-semibold text-slate-100 hover:bg-sky-500/20"
                  >
                    {runName(id)}
                    {i === 0 && picked.length >= 2 ? <span className="font-normal text-slate-400">base</span> : null}
                    <span aria-hidden className="text-slate-400">×</span>
                    <span className="sr-only">untick</span>
                  </button>
                ))}
              </span>
              <button
                type="button"
                disabled={queueing !== null}
                onClick={() => void queueRuns(picked.map((id) => runs.find((x) => x.id === id)).filter((x): x is ReplayRun => Boolean(x)), "ticked")}
                title="Add the ticked runs to the backtest queue: each run's stocks and days again on its bot, one after another"
                className="inline-flex min-h-9 items-center gap-1 rounded-md border border-sky-400/50 px-2 font-semibold text-sky-200 hover:bg-sky-500/10 disabled:opacity-60"
              >
                {queueing === "ticked" ? <Loader2 size={13} aria-hidden className="animate-spin" /> : <ListPlus size={13} aria-hidden />}
                Queue ticked <NewTag id="bt-queue-runs" link={false} />
              </button>
              <button
                type="button"
                onClick={() => setPicked([])}
                className="min-h-9 rounded-md border border-white/10 px-2 text-slate-300 hover:bg-white/5"
              >
                Clear ticks
              </button>
            </>
          ) : (
            <span className="text-slate-400">
              Tick 2 to {COMPARE_MAX} runs to compare them on one page: which strategy is best, on which stocks and which days.
              This bar stays in view while you scroll. <NewTag id="term-compare-detail" />
            </span>
          )}
          <a
            href={`/terminal/best-stocks/${picked.length ? `?runs=${picked.join(",")}` : ""}`}
            target="_blank"
            rel="noopener"
            className="ml-auto inline-flex min-h-9 items-center gap-1 rounded-md border border-emerald-400/40 px-2 font-semibold text-emerald-300 hover:bg-emerald-500/10"
            title="Opens a new page: across every backtest (or only the ticked runs), which stocks made money on most days and in every run"
          >
            Best stocks across backtests <NewTag id="bt-best-stocks" link={false} />
          </a>
          <button
            type="button"
            onClick={() => {
              setDelMode((on) => !on);
              setDoomed([]);
              setDelNote(null);
            }}
            aria-pressed={delMode}
            className={clsx(
              "ml-auto inline-flex min-h-9 items-center gap-1 rounded-md border px-2 font-semibold",
              delMode ? "border-rose-400/60 bg-rose-500/10 text-rose-200" : "border-white/10 text-slate-300 hover:bg-white/5"
            )}
            title="Tick several runs and delete them together"
          >
            <Trash2 size={13} aria-hidden />
            {delMode ? "Done selecting" : "Select to delete"} <NewTag id="bt-bulk-delete" link={false} />
          </button>
          {delMode ? (
            <span className="flex w-full flex-wrap items-center gap-2 rounded-md border border-rose-400/30 bg-rose-500/[0.06] px-2 py-1.5">
              <span className="text-rose-100">
                {doomed.length ? `${doomed.length} run${doomed.length === 1 ? "" : "s"} ticked to delete` : "Tick the red boxes of the runs to delete."}
              </span>
              <button
                type="button"
                onClick={() => setDoomed(Array.from(new Set([...doomed, ...shownRuns.map((r) => r.id)])))}
                className="min-h-8 rounded-md border border-white/10 px-2 text-slate-200 hover:bg-white/5"
                title="Tick every run the filters show now"
              >
                Tick all shown ({shownRuns.length})
              </button>
              {doomed.length ? (
                <button type="button" onClick={() => setDoomed([])} className="min-h-8 rounded-md border border-white/10 px-2 text-slate-300 hover:bg-white/5">
                  Untick all
                </button>
              ) : null}
              <button
                type="button"
                disabled={!doomed.length || delBusy}
                onClick={() => void removeMany()}
                className="inline-flex min-h-8 items-center gap-1 rounded-md bg-rose-600 px-3 font-semibold text-white hover:bg-rose-500 disabled:opacity-50"
              >
                {delBusy ? <Loader2 size={13} aria-hidden className="animate-spin" /> : <Trash2 size={13} aria-hidden />}
                Delete {doomed.length || ""} run{doomed.length === 1 ? "" : "s"}
              </button>
            </span>
          ) : null}
          {delNote ? (
            <span className="w-full text-slate-300" aria-live="polite">
              {delNote}
            </span>
          ) : null}
          <LiveDayPicker
            full={picked.length >= COMPARE_MAX}
            picked={picked}
            onAdd={(id) => setPicked((now) => (now.includes(id) || now.length >= COMPARE_MAX ? now : [...now, id]))}
          />
        </div>
        {filtering && shownRuns.length === 0 ? (
          <p className="px-4 py-4 text-sm text-slate-400">No runs match these filters.</p>
        ) : null}
        <div className="overflow-x-auto px-2 py-3 sm:px-4">
          <ColumnHint moved={runCols.moved} onReset={runCols.reset} cols={runCols} />
          <table className="w-full min-w-[860px] whitespace-nowrap text-left text-xs">
            <thead className="text-xs uppercase tracking-wider text-slate-400">
              <tr>
                {inOrder(runCols.order, {
                  run: <SortTh label="Run" k="id" sort={runSort} onSort={onRunSort} drag={runCols.dragProps("run")} />,
                  days: <SortTh label="Days" k="days" text sort={runSort} onSort={onRunSort} drag={runCols.dragProps("days")} />,
                  strategy: <SortTh label="Strategy" k="strategy" text sort={runSort} onSort={onRunSort} drag={runCols.dragProps("strategy")} />,
                  trades: <SortTh label="Trades" k="trades" num sort={runSort} onSort={onRunSort} drag={runCols.dragProps("trades")} />,
                  qty: (
                    <SortTh
                      label={<>Qty <NewTag id="bt-runs-qty" link={false} /></>}
                      k="qty"
                      num
                      title="Shares per trade. Different quantities are separated by commas, smallest first (sorts by the largest)"
                      sort={runSort}
                      onSort={onRunSort}
                      drag={runCols.dragProps("qty")}
                    />
                  ),
                  win: <SortTh label="Win %" k="win" num sort={runSort} onSort={onRunSort} drag={runCols.dragProps("win")} />,
                  profit: <SortTh label="Profit" k="profit" num sort={runSort} onSort={onRunSort} drag={runCols.dragProps("profit")} />,
                  loss: <SortTh label="Loss" k="loss" num sort={runSort} onSort={onRunSort} drag={runCols.dragProps("loss")} />,
                  net: <SortTh label="P&L" k="net" num title={`Profit + loss, ${basisWords(basis)}`} sort={runSort} onSort={onRunSort} drag={runCols.dragProps("net")} />,
                  dd: (
                    <SortTh
                      label="Capital"
                      k="dd"
                      num
                      title={`Wallet money the run used: the most it had blocked at one moment (open trades' value × ${marginPct} % margin), with its P&L as % of it`}
                      sort={runSort}
                      onSort={onRunSort}
                      drag={runCols.dragProps("dd")}
                    />
                  ),
                  best: (
                    <SortTh
                      label={<>Best stop / target <NewTag id="bt-runs-best-pair" link={false} /></>}
                      k="best"
                      num
                      title={`The day stop loss and day target that would have made this run the most, and the run's P&L with them (${basisWords(basis)}): the Best pair on its Analysis page. Sorts by that P&L`}
                      sort={runSort}
                      onSort={onRunSort}
                      drag={runCols.dragProps("best")}
                    />
                  ),
                  actions: <th {...runCols.dragProps("actions")} className={clsx("px-2 py-2", runCols.dragProps("actions").className)} />,
                })}
              </tr>
            </thead>
            <tbody className="divide-y divide-white/5">
              {sortedRuns.map((run) => {
                const t = run.totals;
                const on = openId === run.id;
                return (
                  <Fragment key={run.id}>
                    <tr
                      className={clsx("cursor-pointer hover:bg-white/[0.03]", on && "bg-sky-500/[0.07]")}
                      onClick={() => setOpenId(on ? null : run.id)}
                    >
{inOrder(runCols.order, {
run: <td className="px-2 py-2 align-top">
                        <div className="flex items-center gap-1.5 font-semibold text-slate-100">
                          {delMode ? (
                            <input
                              type="checkbox"
                              aria-label={`Tick run ${run.id} to delete`}
                              title="Tick to delete"
                              checked={doomed.includes(run.id)}
                              onClick={(e) => e.stopPropagation()}
                              onChange={() => toggleDoomed(run.id)}
                              className="h-4 w-4 accent-rose-500"
                            />
                          ) : null}
                          <input
                            type="checkbox"
                            aria-label={`Tick run ${run.id} to compare`}
                            checked={picked.includes(run.id)}
                            disabled={!picked.includes(run.id) && picked.length >= COMPARE_MAX}
                            title={
                              !picked.includes(run.id) && picked.length >= COMPARE_MAX
                                ? `Up to ${COMPARE_MAX} runs in one comparison`
                                : "Tick to compare (the first ticked is the base)"
                            }
                            onClick={(e) => e.stopPropagation()}
                            onChange={() => togglePick(run.id)}
                            className="h-4 w-4 accent-sky-500"
                          />
                          <FavoriteStar run={run} onChange={load} />
                          #{run.id}
                          {best?.id === run.id && runs.length > 1 ? <Badge color="green">Best net</Badge> : null}
                          {run.status === "RUNNING" ? <Badge color="violet">Playing</Badge> : null}
                          {run.status === "STOPPED" ? <Badge color="slate">Stopped</Badge> : null}
                          {run.status === "INTERRUPTED" ? <Badge color="amber">Cut short</Badge> : null}
                        </div>
                        <div className="mt-0.5">
                          <RunSourceTag run={run} />
                          <FromRunTag run={run} onOpen={setOpenId} />
                          <CarriedOnTag run={run} />
                        </div>
                        {run.note ? (
                          <div className="mt-0.5 max-w-[14rem] truncate text-slate-300" title={run.note}>
                            📝 {run.note}
                          </div>
                        ) : null}
                        <div className="text-slate-400">
                          {shortDate(run.start_date)}
                          {run.end_date !== run.start_date ? ` → ${shortDate(run.end_date)}` : ""}
                        </div>
                        {run.parts && run.parts.length > 1 ? (
                          <div className="text-[11px] text-amber-300/90" title="The run's stretches: the days it was started on, then each Carry on">
                            {run.parts.map((p) => `${p.part === 1 ? "" : "+ "}${shortDate(p.first_day)} → ${shortDate(p.last_day)}`).join(" ")}
                          </div>
                        ) : null}
                        {run.created_at ? (
                          <div className="text-slate-500" title="When this backtest was started (IST)">
                            run {runAt(run.created_at)}
                          </div>
                        ) : null}
                        <button
                          type="button"
                          aria-expanded={on}
                          aria-controls={`run-${run.id}-days`}
                          onClick={(e) => {
                            e.stopPropagation();
                            setOpenId(on ? null : run.id);
                          }}
                          className="mt-1 inline-flex min-h-9 items-center gap-1 rounded-md border border-sky-500/40 px-2 text-xs font-semibold text-sky-300 hover:bg-sky-500/10"
                        >
                          {on ? <ChevronDown size={12} aria-hidden /> : <ChevronRight size={12} aria-hidden />}
                          Day-wise P&amp;L
                        </button>
                      </td>,
days: <td className="px-2 py-2 align-top font-mono text-slate-200">
                        {run.days_done}/{run.days_total}
                        <div className="font-sans text-xs text-slate-400">
                          {t.green_days}↑ {t.red_days}↓
                        </div>
                      </td>,
strategy: <td className="max-w-[22rem] px-2 py-2 align-top text-slate-300">
                        <div className="truncate" title={strategyLabel(run.settings)}>
                          {strategyLabel(run.settings)}
                        </div>
                        <div className="truncate text-xs text-slate-400" title={run.symbols.join(", ")}>
                          {run.symbols.join(", ")}
                        </div>
                      </td>,
trades: <td className="px-2 py-2 text-right align-top font-mono text-slate-200">{t.trades}</td>,
qty: <QtyCell run={run} />,
best: <BestPairCell run={run} pair={bestPairs[run.id]} />,
win: <td className="px-2 py-2 text-right align-top font-mono text-slate-200">{t.win_rate.toFixed(1)}%</td>,
profit: <td className="px-2 py-2 text-right align-top font-mono text-emerald-300" title="Top: the winning trades added up. Below: the days that ended in profit added up.">
                        {signed(t.profit)}
                        {t.day_profit != null ? <div className="whitespace-nowrap text-[11px] text-slate-400">days {signed(t.day_profit)}</div> : null}
                      </td>,
loss: <td className="px-2 py-2 text-right align-top font-mono text-rose-300" title="Top: the losing trades added up. Below: the days that ended in a loss added up.">
                        {signed(t.loss)}
                        {t.day_loss != null ? <div className="whitespace-nowrap text-[11px] text-slate-400">days {signed(t.day_loss)}</div> : null}
                      </td>,
net: <td className={clsx("px-2 py-2 text-right align-top font-mono font-semibold", pnlTone(t.net))}>
                        {signed(t.net)}
                      </td>,
dd: (() => {
                        const cap = capitalOf(run);
                        return (
                          <td
                            className="px-2 py-2 text-right align-top font-mono"
                            title={`Most in open trades at once: ${inr(run.capital?.peak_value ?? 0)} of shares (${run.capital?.peak_positions ?? 0} positions) × ${marginPct} % margin = ${inr(cap)}. Max drawdown ${signed(t.max_drawdown)}${cap > 0 ? ` (${((t.max_drawdown / cap) * 100).toFixed(1)} %)` : ""}.`}
                          >
                            <div className="text-slate-200">{cap > 0 ? inr(cap) : "—"}</div>
                            {cap > 0 ? <div className={clsx("text-[11px]", pnlTone(t.net))}>{`${t.net >= 0 ? "+" : ""}${((t.net / cap) * 100).toFixed(1)} %`}</div> : null}
                          </td>
                        );
                      })(),
actions: <td className="min-w-[11rem] whitespace-normal px-2 py-2 text-right align-top [&>*]:mb-1 [&>*]:whitespace-nowrap">
                        {(run.status === "INTERRUPTED" || run.status === "STOPPED") &&
                        run.days_done < run.days_total &&
                        (!scalpPickOf(run.settings) || scalpPickOf(run.settings)?.resumable) ? (
                          <button
                            type="button"
                            aria-label={`Resume run ${run.id}`}
                            title={`Carry on from day ${run.days_done + 1} of ${run.days_total}: finished days keep their results, the unfinished day plays again with the run's saved settings`}
                            onClick={(e) => {
                              e.stopPropagation();
                              const bot = Number(run.settings.bot ?? 1) || 1;
                              smaApi
                                .replayResume(run.id, 300, bot)
                                .then(() => {
                                  setError(null);
                                  load();
                                })
                                .catch((err: unknown) => setError(err instanceof Error ? err.message : "Resume failed"));
                            }}
                            className="mr-1 inline-flex min-h-9 items-center gap-1 rounded-md border border-violet-400/50 px-2 text-xs font-semibold text-violet-200 hover:bg-violet-500/10"
                          >
                            <Play size={12} aria-hidden /> Resume
                          </button>
                        ) : null}
                        {(run.status === "FINISHED" || run.status === "INTERRUPTED" || run.status === "STOPPED") &&
                        run.days_total > 0 &&
                        run.days_done >= run.days_total &&
                        (!scalpPickOf(run.settings) || scalpPickOf(run.settings)?.resumable) ? (
                          <button
                            type="button"
                            aria-label={`Carry on run ${run.id}`}
                            title={`Carry on: play the days after ${run.end_date} up to the day you pick, with this run's own saved settings, so the same run covers ${run.start_date} to then`}
                            disabled={starting === run.id}
                            onClick={(e) => {
                              e.stopPropagation();
                              void carryOn(run);
                            }}
                            className="mr-1 inline-flex min-h-9 min-w-9 items-center justify-center gap-1 rounded-md border border-amber-500/40 px-2 text-xs font-semibold text-amber-300 hover:bg-amber-500/10 disabled:opacity-60"
                          >
                            {starting === run.id ? (
                              <Loader2 size={13} aria-hidden className="animate-spin" />
                            ) : (
                              <FastForward size={13} aria-hidden />
                            )}
                            <span className="hidden lg:inline">Carry on</span>
                            <NewTag id="backtest-carry-on" link={false} />
                          </button>
                        ) : null}
                        <a
                          href={`/terminal/run/?id=${run.id}`}
                          target="_blank"
                          rel="noopener"
                          onClick={(e) => e.stopPropagation()}
                          aria-label={`Open run ${run.id} analysis in a new page`}
                          title="Analysis (new page): day-wise and stock-wise P&L charts, an auto square-off calculator, day high / low, stocks that lost or won every day"
                          className="mr-1 inline-flex min-h-9 min-w-9 items-center justify-center gap-1 rounded-md border border-sky-500/40 px-2 text-xs font-semibold text-sky-300 hover:bg-sky-500/10"
                        >
                          <LineChart size={13} aria-hidden />
                          <span className="hidden lg:inline">Analysis</span>
                        </a>
                        {canRunAgain(run) ? (
                          <button
                            type="button"
                            aria-label={`Run ${run.id} again`}
                            title="Run again: the same stocks and days on the same bot, with the bot's settings as they are now"
                            disabled={starting === run.id}
                            onClick={(e) => {
                              e.stopPropagation();
                              runAgain(run);
                            }}
                            className="mr-1 inline-flex min-h-9 min-w-9 items-center justify-center gap-1 rounded-md border border-emerald-500/40 px-2 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/10 disabled:opacity-60"
                          >
                            {starting === run.id ? (
                              <Loader2 size={13} aria-hidden className="animate-spin" />
                            ) : (
                              <RotateCcw size={13} aria-hidden />
                            )}
                            <span className="hidden lg:inline">Run again</span>
                          </button>
                        ) : null}
                        {queueable(run) ? (
                          <button
                            type="button"
                            aria-label={`Queue run ${run.id} again`}
                            title="Queue: the same stocks and days on the same bot, played when no other replay is playing (bot's settings as they are then)"
                            disabled={queueing !== null}
                            onClick={(e) => {
                              e.stopPropagation();
                              void queueRuns([run], `run-${run.id}`);
                            }}
                            className="mr-1 inline-flex min-h-9 min-w-9 items-center justify-center gap-1 rounded-md border border-sky-400/40 px-2 text-xs font-semibold text-sky-200 hover:bg-sky-500/10 disabled:opacity-60"
                          >
                            {queueing === `run-${run.id}` ? (
                              <Loader2 size={13} aria-hidden className="animate-spin" />
                            ) : (
                              <ListPlus size={13} aria-hidden />
                            )}
                            <span className="hidden lg:inline">Queue</span>
                          </button>
                        ) : null}
                        <button
                          type="button"
                          aria-label={`Download run ${run.id} as PDF`}
                          title="Download PDF: settings, totals, day-wise P&L and every trade"
                          disabled={printing === run.id}
                          onClick={(e) => {
                            e.stopPropagation();
                            void downloadPdf(run);
                          }}
                          className="mr-1 inline-flex min-h-9 items-center gap-1 rounded-md border border-sky-500/40 px-2 text-xs font-semibold text-sky-300 hover:bg-sky-500/10 disabled:opacity-60"
                        >
                          {printing === run.id ? (
                            <Loader2 size={13} aria-hidden className="animate-spin" />
                          ) : (
                            <FileDown size={13} aria-hidden />
                          )}
                          PDF
                        </button>
                        <button
                          type="button"
                          aria-label={`Delete run ${run.id}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            remove(run);
                          }}
                          className="inline-flex min-h-9 min-w-8 items-center justify-center rounded-md text-slate-400 hover:bg-white/5 hover:text-rose-300"
                        >
                          <Trash2 size={14} aria-hidden />
                        </button>
                      </td>
})}
</tr>
                    {on ? (
                      <tr id={`run-${run.id}-days`} className="hidden bg-white/[0.015] sm:table-row">
                        <td colSpan={runCols.order.length} className="p-0 whitespace-normal">
                          <RunDetail
                            run={detail?.id === run.id ? detail : null}
                            onOtherPrice={otherPrice(run)}
                          />
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
          {runs.length >= limit && limit < RUNS_MAX ? (
            <button
              type="button"
              className="mt-3 rounded-md border border-white/10 px-3 py-1.5 text-xs text-sky-300 hover:bg-white/5"
              onClick={() => setLimit((n) => Math.min(RUNS_MAX, n + RUNS_PAGE))}
            >
              Show older runs
            </button>
          ) : null}
        </div>
        </>
      )}
      {/* Phones: the runs table scrolls sideways, so the breakup sits below it at full width.
          Scrolls into view on open so the user doesn't have to swipe past the runs list. */}
      {openId != null ? (
        <MobileRunDetail runId={openId} detail={detail} onOtherPrice={detail ? otherPrice(detail) : undefined} />
      ) : null}
    </div>
  );
}

function RunFilterBar({
  filters,
  onChange,
  shown,
  total,
  sources,
  marginPct,
}: {
  filters: RunFilters;
  onChange: (next: RunFilters) => void;
  shown: number;
  total: number;
  /** The practice wallet's margin %, for the capital filters' help text. */
  marginPct: number;
  /** The source tags of the runs listed, for the "Started from" menu. */
  sources: string[];
}) {
  const set = (key: keyof RunFilters, value: string) => onChange({ ...filters, [key]: value });
  const box =
    "min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100 focus:border-sky-400 focus:outline-none";
  const changed = JSON.stringify(filters) !== JSON.stringify(NO_FILTERS);
  return (
    <div className="flex flex-wrap items-end gap-2 px-2 pt-3 sm:px-4" role="search" aria-label="Filter backtest runs">
      <label className="flex min-w-[10rem] flex-1 flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400 sm:flex-none">
        Stock or run #
        <input
          type="search"
          value={filters.text}
          onChange={(e) => set("text", e.target.value)}
          placeholder="e.g. SBIN or 42"
          className={clsx(box, "normal-case tracking-normal")}
        />
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        Bot
        <select value={filters.bot} onChange={(e) => set("bot", e.target.value)} className={box}>
          <option value="ALL">All</option>
          {[1, 2, 3, 4, 5].map((n) => (
            <option key={n} value={String(n)}>
              Bot {n}
            </option>
          ))}
          <option value={String(MCX_REPLAY_BOT)}>MCX desk</option>
        </select>
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        <span className="flex items-center gap-1">
          Started from <NewTag id="bt-run-source" />
        </span>
        <select value={filters.source ?? "ALL"} onChange={(e) => set("source", e.target.value)} className={box}>
          <option value="ALL">Anywhere</option>
          {sources.map((label) => (
            <option key={label} value={label}>
              {label}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        <span className="flex items-center gap-1">
          Favourites <NewTag id="bt-run-favorites" />
        </span>
        <select value={filters.fav ?? "ALL"} onChange={(e) => set("fav", e.target.value)} className={box}>
          <option value="ALL">All runs</option>
          <option value="FAV">★ Favourites only</option>
        </select>
      </label>
      <label
        className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400"
        title="Keep only the best runs of those the other filters show. Runs without trades never count."
      >
        <span className="flex items-center gap-1">
          Best runs <NewTag id="bt-best-runs" />
        </span>
        <span className="flex gap-1">
          <select value={filters.best ?? ""} onChange={(e) => set("best", e.target.value)} className={box}>
            <option value="">All</option>
            {[1, 3, 5, 10, 20].map((n) => (
              <option key={n} value={String(n)}>
                Best {n}
              </option>
            ))}
          </select>
          <select
            value={filters.bestBy ?? "NET"}
            onChange={(e) => set("bestBy", e.target.value)}
            className={box}
            aria-label="Best by"
            disabled={!filters.best}
          >
            <option value="NET">by P&amp;L</option>
            <option value="PER_TRADE">by P&amp;L per trade</option>
            <option value="ROC">by return on capital</option>
            <option value="WIN">by win %</option>
          </select>
        </span>
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        Result
        <select value={filters.result} onChange={(e) => set("result", e.target.value)} className={box}>
          <option value="ALL">All</option>
          <option value="PROFIT">In profit</option>
          <option value="LOSS">In loss</option>
          <option value="NONE">No trades</option>
        </select>
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        Status
        <select value={filters.status} onChange={(e) => set("status", e.target.value)} className={box}>
          <option value="ALL">All</option>
          <option value="FINISHED">Finished</option>
          <option value="RUNNING">Playing</option>
          <option value="INTERRUPTED">Cut short</option>
          <option value="STOPPED">Stopped</option>
        </select>
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        <span className="flex items-center gap-1">
          Order <NewTag id="bt-runs-pnl-filters" />
        </span>
        <select value={filters.order} onChange={(e) => set("order", e.target.value)} className={box}>
          <option value="NEW">Newest first</option>
          <option value="BEST">Best P&amp;L first</option>
          <option value="WORST">Worst P&amp;L first</option>
          <option value="PER_TRADE">Best P&amp;L per trade</option>
        </select>
      </label>
      <label
        className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400"
        title="The run's P&L in ₹, before or after charges as the switch above says. A minus sign for a loss, e.g. -5000."
      >
        P&amp;L from ₹
        <input
          inputMode="decimal"
          value={filters.pnlMin}
          onChange={(e) => set("pnlMin", e.target.value)}
          placeholder="e.g. -5000"
          className={clsx(box, "w-24")}
        />
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        to ₹
        <input
          inputMode="decimal"
          value={filters.pnlMax}
          onChange={(e) => set("pnlMax", e.target.value)}
          placeholder="e.g. 20000"
          className={clsx(box, "w-24")}
        />
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400" title="Hide runs with fewer closed trades">
        Trades at least
        <input
          type="number"
          min={0}
          inputMode="numeric"
          value={filters.minTrades}
          onChange={(e) => set("minTrades", e.target.value)}
          placeholder="any"
          className={clsx(box, "w-20")}
        />
      </label>
      <label
        className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400"
        title={`The Capital column's %: the run's P&L ÷ its capital (most in open trades at once × ${marginPct} % margin). A minus sign for a loss, e.g. -5. Runs without a capital figure are hidden while a bound is set.`}
      >
        <span className="flex items-center gap-1">
          Return on capital % <NewTag id="bt-capital-filter" />
        </span>
        <span className="flex items-center gap-1">
          <input
            inputMode="decimal"
            value={filters.rocMin ?? ""}
            onChange={(e) => set("rocMin", e.target.value)}
            placeholder="from"
            aria-label="Return on capital from %"
            className={clsx(box, "w-16")}
          />
          <span aria-hidden>–</span>
          <input
            inputMode="decimal"
            value={filters.rocMax ?? ""}
            onChange={(e) => set("rocMax", e.target.value)}
            placeholder="to"
            aria-label="Return on capital to %"
            className={clsx(box, "w-16")}
          />
        </span>
      </label>
      <label
        className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400"
        title={`The Capital column's ₹: the most the run had in open trades at once × ${marginPct} % margin.`}
      >
        Capital ₹
        <span className="flex items-center gap-1">
          <input
            inputMode="decimal"
            value={filters.capMin ?? ""}
            onChange={(e) => set("capMin", e.target.value)}
            placeholder="from"
            aria-label="Capital from ₹"
            className={clsx(box, "w-24")}
          />
          <span aria-hidden>–</span>
          <input
            inputMode="decimal"
            value={filters.capMax ?? ""}
            onChange={(e) => set("capMax", e.target.value)}
            placeholder="to"
            aria-label="Capital to ₹"
            className={clsx(box, "w-24")}
          />
        </span>
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        Days from
        <input type="date" value={filters.from} onChange={(e) => set("from", e.target.value)} className={box} />
      </label>
      <label className="flex flex-col gap-1 text-[11px] uppercase tracking-wider text-slate-400">
        to
        <input type="date" value={filters.to} onChange={(e) => set("to", e.target.value)} className={box} />
      </label>
      {changed ? (
        <button
          type="button"
          onClick={() => onChange(NO_FILTERS)}
          className="min-h-9 rounded-md border border-white/10 px-2 text-xs text-sky-300 hover:bg-white/5"
        >
          Clear
        </button>
      ) : null}
      <span className="pb-2 text-xs text-slate-400" aria-live="polite">
        {changed ? `${shown} of ${total} runs` : `${total} runs`}
      </span>
    </div>
  );
}

function MobileRunDetail({
  runId,
  detail,
  onOtherPrice,
}: {
  runId: number;
  detail: ReplayRun | null;
  onOtherPrice?: (basis: PriceBasis) => void;
}) {
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (typeof window === "undefined") return;
    // Only on phones (the inline <tr> handles sm+ already); let the DOM paint, then scroll.
    if (window.matchMedia("(min-width: 640px)").matches) return;
    const id = window.setTimeout(() => ref.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 0);
    return () => window.clearTimeout(id);
  }, [runId]);
  return (
    <div ref={ref} className="scroll-mt-16 sm:hidden">
      <RunDetail run={detail?.id === runId ? detail : null} onOtherPrice={onOtherPrice} />
    </div>
  );
}

/** One run's breakup. A trade-book summary passes its own heading and settings. */
export function RunDetail({
  run,
  onOtherPrice,
  heading,
  subheading,
  settingsTitle = "Settings used",
  settingsRows,
}: {
  run: ReplayRun | null;
  /** Play the same days again at the other price (a stock had a split); left out where a run cannot be run again. */
  onOtherPrice?: (basis: PriceBasis) => void;
  heading?: string;
  subheading?: string;
  settingsTitle?: string;
  settingsRows?: [string, string][];
}) {
  if (!run) {
    return (
      <div aria-busy="true" className="border-t border-white/10 p-4">
        <Skeleton className="h-24 w-full" />
      </div>
    );
  }
  const t = run.totals;
  const days = run.days ?? [];
  return <RunDetailBody onOtherPrice={onOtherPrice} run={run} t={t} days={days} heading={heading} subheading={subheading} settingsTitle={settingsTitle} settingsRows={settingsRows} />;
}

function partTitle(p: ReplayRunPart): string {
  return p.kind === "START" ? "Part 1 · as started" : `Part ${p.part} · carried on`;
}

/** The table row each carried-on stretch starts on: its first day with a closed trade (a day without trades has no row). */
function partStarts(parts: ReplayRunPart[] | undefined, days: ReplayDayRow[]): Map<string, ReplayRunPart> {
  const out = new Map<string, ReplayRunPart>();
  if (!parts || parts.length < 2) return out;
  const dates = days.map((d) => d.date).sort();
  for (const p of parts) {
    if (p.part === 1) continue;
    const first = dates.find((d) => d >= p.first_day && d <= p.last_day);
    if (first) out.set(first, p);
  }
  return out;
}

/** A carried-on run's stretches side by side, with the run's total going on from one to the next. Display only. */
function RunParts({ parts, basis }: { parts: ReplayRunPart[]; basis: BacktestBasis }) {
  const net = basis === "net";
  const pnl = (p: ReplayRunPart) => (net ? p.net : p.gross);
  const total = (p: ReplayRunPart) => (net ? p.run_net : p.run_gross);
  return (
    <div className="mb-3 overflow-x-auto rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2">
      <p className="mb-1 text-xs font-semibold text-amber-200">
        This run was carried on {parts.length - 1} time{parts.length === 2 ? "" : "s"}: each stretch on its own, and the run&apos;s
        total going on from one to the next ({net ? "after" : "before"} charges).
      </p>
      <table className="w-full text-xs" data-table-id="run-parts">
        <thead>
          <tr className="text-left text-slate-400">
            <th className="px-2 py-1 font-medium">Stretch</th>
            <th className="px-2 py-1 font-medium">Days</th>
            <th className="px-2 py-1 font-medium">Played</th>
            <th className="px-2 py-1 text-right font-medium">Trades</th>
            <th className="px-2 py-1 text-right font-medium">Green days</th>
            <th className="px-2 py-1 text-right font-medium">P&amp;L of the stretch</th>
            <th className="px-2 py-1 text-right font-medium">Run total by its end</th>
          </tr>
        </thead>
        <tbody className="font-mono">
          {parts.map((p) => (
            <tr key={p.part} className="border-t border-white/5">
              <td className="px-2 py-1 font-sans text-slate-200">{partTitle(p)}</td>
              <td className="px-2 py-1 font-sans text-slate-300">
                {dayLabel(p.first_day)} → {dayLabel(p.last_day)} ({p.days_done < p.days ? `${p.days_done} of ` : ""}
                {p.days} day{p.days === 1 ? "" : "s"})
              </td>
              <td className="px-2 py-1 font-sans text-slate-400">{p.played_at ? `${p.played_at} IST` : "—"}</td>
              <td className="px-2 py-1 text-right text-slate-200">{p.trades}</td>
              <td className="px-2 py-1 text-right text-slate-200">{net ? p.green_days : p.green_days_gross}</td>
              <td className={clsx("px-2 py-1 text-right font-semibold", pnlTone(pnl(p)))}>{signed(pnl(p))}</td>
              <td className={clsx("px-2 py-1 text-right", pnlTone(total(p)))}>{signed(total(p))}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Each stock's result on one day of the run, best first. */
function stocksOnDay(stocks: ReplayStockRow[], date: string): { symbol: string; day: ReplayDayRow }[] {
  const out: { symbol: string; day: ReplayDayRow }[] = [];
  for (const s of stocks) {
    const day = s.days.find((d) => d.date === date);
    if (day && day.trades > 0) out.push({ symbol: s.symbol, day });
  }
  return out.sort((a, b) => b.day.net - a.day.net);
}

function RunDetailBody({
  run,
  onOtherPrice,
  t,
  days,
  heading,
  subheading,
  settingsTitle,
  settingsRows,
}: {
  run: ReplayRun;
  /** Play the same days again at the other price (a stock had a split); left out where a run cannot be run again. */
  onOtherPrice?: (basis: PriceBasis) => void;
  t: ReplayRun["totals"];
  days: ReplayDayRow[];
  heading?: string;
  subheading?: string;
  settingsTitle: string;
  settingsRows?: [string, string][];
}) {
  // A day opens to show how each stock did that day (the stock table below opens the other way).
  const [openDay, setOpenDay] = useState<string | null>(null);
  const basis = useBacktestBasis();
  const stocks = run.stocks ?? [];
  type DayKey = "date" | "trades" | "wins" | "profit" | "loss" | "gross" | "charges" | "net" | "roc" | "cumulative";
  const dayCols = useColumnOrder<DayColKey>("backtests.cols.days", DAY_COLS);
  // The practice wallet's margin share (20 % = 5x), for each day's capital.
  const marginPct = useMarginPct();
  const capByDay = useMemo(() => new Map((run.capital?.days ?? []).map((c) => [c.date, c])), [run.capital]);
  const capOf = (date: string) => ((capByDay.get(date)?.peak_value ?? 0) * marginPct) / 100;
  const runCap = ((run.capital?.peak_value ?? 0) * marginPct) / 100;
  const partStartAt = useMemo(() => partStarts(run.parts, days), [run.parts, days]);
  const { sorted: sortedDays, sort: daySort, onSort: onDaySort } = useSort<ReplayDayRow, DayKey>(days, (d, k) => (k === "roc" ? pctOf(d.net, capOf(d.date)) : d[k]));
  return (
    <section aria-label={heading ?? `${runWords(run.id)} day-wise P&L`} className="border-t border-white/10 px-2 py-3 sm:px-4">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2 px-2">
        <h3 className="text-sm font-semibold text-slate-100">
          {heading ?? `${isLiveBook(run.id) ? runName(run.id) : `Run #${run.id}`} · day-wise P&L`}
          <span className="ml-2 font-normal text-slate-400">
            {subheading ??
              (run.start_date
                ? `${dayLabel(run.start_date)}${run.end_date !== run.start_date ? ` → ${dayLabel(run.end_date)}` : ""}${isLiveBook(run.id) ? "" : ` · start ${run.start_time}`}${run.created_at ? ` · run ${runAt(run.created_at)} IST` : ""}`
                : "")}
          </span>
        </h3>
        <span className="flex items-center gap-2">
          {isSavedRun(run.id) && !heading ? (
            <a
              href={`/terminal/run/?id=${run.id}`}
              target="_blank"
              rel="noopener"
              className="inline-flex min-h-8 items-center gap-1 rounded-md border border-sky-500/40 px-2 text-xs font-semibold text-sky-300 hover:bg-sky-500/10"
              title="Opens a new page: day-wise and stock-wise P&L charts, an auto square-off calculator, day high / low, stocks that lost or won every day"
            >
              <LineChart size={13} aria-hidden /> Open analysis <NewTag id="bt-run-analysis" link={false} />
            </a>
          ) : null}
          {isSavedRun(run.id) ? <RunSourceTag run={run} /> : null}
          {run.id > 0 ? <FromRunTag run={run} /> : null}
          <span className={clsx("font-mono text-sm font-semibold", pnlTone(t.net))}>P&amp;L {signed(t.net)}</span>
        </span>
      </div>
      {isSavedRun(run.id) ? <RunNotes run={run} /> : null}
      {isLiveBook(run.id) && isSavedRun(run.id) && !isAllBots(run.id) ? <ReplayLiveDays id={run.id} live={run.totals} /> : null}
      {days.length ? <MoneyStrip days={days} net={t.net} capital={runCap} marginPct={marginPct} basis={basis} /> : null}
      {run.parts && run.parts.length > 1 ? <RunParts parts={run.parts} basis={basis} /> : null}
      {armedTooOf(run.settings).length ? (
        <p className="text-xs text-slate-400">
          <b className="text-slate-200">Also traded from 09:15 each day:</b> the bot&apos;s {armedTooOf(run.settings).length} armed
          stock{armedTooOf(run.settings).length === 1 ? "" : "s"} when the run started ({armedTooOf(run.settings).join(", ")}).
        </p>
      ) : null}
      {run.news ? <NewsRun news={run.news} /> : null}
      {scalpPickOf(run.settings) && !run.news ? <PickList pick={scalpPickOf(run.settings)!} stocks={stocks} swings={run.day_swings} /> : null}
      {run.fast_move ? (
        <p className="mb-2 rounded-lg border border-violet-400/30 bg-violet-500/10 px-3 py-2 text-xs text-violet-100">
          <span className="font-semibold">Fast movers → Bot 5:</span> {run.fast_move.cut} trade
          {run.fast_move.cut === 1 ? "" : "s"} cut here ({signed(run.fast_move.cut_gross)}), then {run.fast_move.trades} trade
          {run.fast_move.trades === 1 ? "" : "s"} with Bot 5&apos;s size and settings: {run.fast_move.wins} won,{" "}
          <span className={clsx("font-mono font-semibold", pnlTone(run.fast_move.gross))}>{signed(run.fast_move.gross)}</span>{" "}
          before charges. Both are part of the totals; the blotter shows them as &quot;TO BOT 5&quot; and &quot;Fast mover&quot;.
        </p>
      ) : null}
      {run.not_loaded ? (
        <div className="mb-2 rounded-lg border border-amber-400/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-100">
          <p>
            <span className="font-semibold">
              {run.not_loaded.count}
              {run.not_loaded.of ? ` of ${run.not_loaded.of}` : ""} stock{run.not_loaded.count === 1 ? " was" : "s were"} left out:
            </span>{" "}
            Groww did not send {run.not_loaded.count === 1 ? "its" : "their"} candles, so this run could never pick or trade
            {run.not_loaded.count === 1 ? " it" : " them"}.
            {run.not_loaded.of && run.not_loaded.count > run.not_loaded.of * 0.1 ? " Do not trust this result: run it again." : ""}{" "}
            <NewTag id="bt-missing-stocks" />
          </p>
          <details className="mt-1">
            <summary className="cursor-pointer">Which ones</summary>
            <p className="mt-1">{run.not_loaded.stocks.join(", ")}</p>
            {run.not_loaded.why ? <p className="mt-1">Groww&apos;s answer: {run.not_loaded.why}</p> : null}
          </details>
        </div>
      ) : null}
      {run.prices ? (
        <div className="mb-2 rounded-lg border border-sky-400/30 bg-sky-500/10 px-3 py-2 text-xs text-sky-100">
          {run.prices.splits.length ? (
            <p>
              <span className="font-semibold">{PRICE_WORDS[run.prices.basis]} used for:</span>{" "}
              {run.prices.splits
                .map((s) => `${s.symbol} (${s.ex}: 1 share became ${Number(s.factor.toFixed(4))}, ${s.text})`)
                .join("; ")}
              .{" "}
              {run.prices.basis === "CURRENT"
                ? "Days before it were changed to today's price."
                : "Each day was played at the price it really traded at."}{" "}
              <NewTag id="bt-price-basis" />
            </p>
          ) : null}
          {run.prices.note ? <p className="text-amber-200">{run.prices.note}</p> : null}
          {run.prices.splits.length && onOtherPrice ? (
            <button
              type="button"
              onClick={() => onOtherPrice(run.prices?.basis === "OLD" ? "CURRENT" : "OLD")}
              className="mt-1 min-h-9 rounded-md border border-sky-400/40 px-2 font-semibold text-sky-200 hover:bg-sky-500/10"
            >
              Run again at the {PRICE_WORDS[run.prices.basis === "OLD" ? "CURRENT" : "OLD"].toLowerCase()}
            </button>
          ) : null}
        </div>
      ) : null}
      {run.fills ? (
        <p className="mb-2 rounded-lg border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-100">
          <span className="font-semibold">Realistic fills:</span> this run paid the learned spread, size and stop costs on{" "}
          {run.fills.fills} order{run.fills.fills === 1 ? "" : "s"}:{" "}
          <span className="font-mono font-semibold">{signed(-run.fills.cost)}</span> against plain fills
          {(["entry", "exit", "stop"] as const)
            .filter((k) => run.fills?.by?.[k])
            .map((k) => ` · ${k === "entry" ? "entries" : k === "exit" ? "exits" : "stops"} ${signed(-(run.fills?.by?.[k]?.cost ?? 0))}`)
            .join("")}
          . It is already in the P&amp;L. A plus on stops means they filled nearer their trigger than the plain price.{" "}
          <NewTag id="fill-model" />
        </p>
      ) : null}
      {run.handoffs?.length ? (
        <p className="mb-2 rounded-lg border border-sky-400/30 bg-sky-500/10 px-3 py-2 text-xs text-sky-100">
          <span className="font-semibold">Hand-offs played:</span>{" "}
          {run.handoffs.map((h, i) => (
            <span key={h.bot}>
              {i ? "; " : ""}as Bot {h.bot}: {h.trades} trade{h.trades === 1 ? "" : "s"} on {h.stocks} stock
              {h.stocks === 1 ? "" : "s"}, {h.wins} won,{" "}
              <span className={clsx("font-mono font-semibold", pnlTone(h.gross))}>{signed(h.gross)}</span>
            </span>
          ))}{" "}
          before charges. Part of the totals; the blotter&apos;s Entry reason says &quot;as Bot 2&quot; / &quot;as Bot 3&quot;.
        </p>
      ) : null}
      {(run.stocks ?? []).length > 1 ? <ByStock stocks={run.stocks ?? []} settings={run.settings} /> : null}
      {(run.by_regime ?? []).length ? <ByTrend groups={run.by_regime ?? []} /> : null}
      {(run.by_gap ?? []).length ? <ByGap groups={run.by_gap ?? []} /> : null}
      {isAllBots(run.id) ? null : <TrendReadings runId={run.id} symbols={run.symbols ?? []} />}
      {(run.handoff_trail ?? []).length ? (
        <HandoffSection rows={[...(run.handoff_trail ?? [])].reverse()} showDay={run.start_date !== run.end_date} basis={basis} />
      ) : null}
      <div className="overflow-x-auto">
        <ColumnHint moved={dayCols.moved} onReset={dayCols.reset} cols={dayCols} />
        <table className="w-full min-w-[720px] whitespace-nowrap text-left text-xs">
          <thead className="text-xs uppercase tracking-wider text-slate-400">
            <tr>
              {inOrder(dayCols.order, {
                date: <SortTh label="Day" k="date" text sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("date")} />,
                trades: <SortTh label="Trades" k="trades" num sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("trades")} />,
                wl: <SortTh label="W / L" k="wins" num title="Sort by wins" sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("wl")} />,
                profit: <SortTh label="Profit" k="profit" num sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("profit")} />,
                loss: <SortTh label="Loss" k="loss" num sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("loss")} />,
                gross: <SortTh label="Gross" k="gross" num sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("gross")} />,
                charges: <SortTh label="Charges" k="charges" num sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("charges")} />,
                net: <SortTh label="P&L" k="net" num title={`Profit + loss, ${basisWords(basis)}`} sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("net")} />,
                roc: <SortTh label="% of capital" k="roc" num title="The day's P&L ÷ its capital: the most money it had blocked at one moment (the Capital column)" sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("roc")} />,
                cumulative: <SortTh label="Running total" k="cumulative" num sort={daySort} onSort={onDaySort} drag={dayCols.dragProps("cumulative")} />,
                swing: (
                  <th {...dayCols.dragProps("swing")} className="px-2 py-1.5 text-left font-medium" title={`The day's highest and lowest P&L (closed + open, ${basisWords(basis)}), when, and which came first`}>
                    Day high / low <NewTag id="bt-day-swing" />
                  </th>
                ),
                capital: (
                  <th {...dayCols.dragProps("capital")} className="px-2 py-1.5 text-left font-medium" title={`Wallet money the day used: the most it had blocked at one moment (open trades' value × ${marginPct} % margin), when and how many positions. The day's P&L as % of it is in the % of capital column`}>
                    Capital <NewTag id="bt-day-capital" />
                  </th>
                ),
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5 font-mono">
            {days.length === 0 ? (
              <tr>
                <td colSpan={dayCols.order.length} className="px-2 py-4 font-sans text-slate-400">
                  {heading ? "No closed trades match these filters." : "No closed trades in this run yet."}
                </td>
              </tr>
            ) : (
              sortedDays.map((d) => {
                const isOpen = openDay === d.date;
                const perStock = stocks.length ? stocksOnDay(stocks, d.date) : [];
                const startsPart = !daySort || daySort.key === "date" ? partStartAt.get(d.date) ?? null : null;
                return (
                <Fragment key={d.date}>
                {startsPart ? (
                  <tr className="bg-amber-500/10">
                    <td colSpan={dayCols.order.length} className="px-2 py-1 font-sans text-[11px] font-semibold text-amber-200">
                      {partTitle(startsPart)} · {dayLabel(startsPart.first_day)} → {dayLabel(startsPart.last_day)}
                      {startsPart.played_at ? ` · played ${startsPart.played_at} IST` : ""} · the running total carries on from the stretch before
                    </td>
                  </tr>
                ) : null}
                <tr>
{inOrder(dayCols.order, {
date: <td className="px-2 py-1.5 font-sans text-slate-200">
                    {perStock.length ? (
                      <button
                        type="button"
                        onClick={() => setOpenDay(isOpen ? null : d.date)}
                        aria-expanded={isOpen}
                        title="Show each stock on this day"
                        className="inline-flex items-center gap-1 hover:text-white"
                      >
                        {isOpen ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />}
                        {dayLabel(d.date)}
                      </button>
                    ) : (
                      dayLabel(d.date)
                    )}
                    {/* A real run (not a trade-book summary) with one stock: its chart for that day. */}
                    {!heading && isSavedRun(run.id) && run.symbols.length === 1 ? (
                      <RunChartLink run={run} symbol={run.symbols[0]} date={d.date} />
                    ) : null}
                  </td>,
trades: <td className="px-2 py-1.5 text-right text-slate-200">{d.trades}</td>,
wl: <td className="px-2 py-1.5 text-right text-slate-300">
                    {d.wins} / {d.losses}
                  </td>,
profit: <td className="px-2 py-1.5 text-right text-emerald-300">{signed(d.profit)}</td>,
loss: <td className="px-2 py-1.5 text-right text-rose-300">{signed(d.loss)}</td>,
gross: <td className={clsx("px-2 py-1.5 text-right", pnlTone(d.gross))}>{signed(d.gross)}</td>,
charges: <td className="px-2 py-1.5 text-right text-amber-300">{inr(d.charges)}</td>,
net: <td className={clsx("px-2 py-1.5 text-right font-semibold", pnlTone(d.net))}>{signed(d.net)}</td>,
roc: <RocCell pnl={d.net} capital={capOf(d.date)} what="the day" />,
cumulative: <td className={clsx("px-2 py-1.5 text-right", pnlTone(d.cumulative))}>{signed(d.cumulative)}</td>,
swing: <td className="px-2 py-1.5 text-xs">{heading ? <span className="text-slate-500">—</span> : <SwingText s={run.day_swings?.[d.date]} compact />}</td>,
capital: <td className="px-2 py-1.5 text-xs"><DayCapital peak={capByDay.get(d.date)} marginPct={marginPct} /></td>
})}
</tr>
                {isOpen
                  ? perStock.map(({ symbol, day: sd }) => (
                      <tr key={`${d.date}-${symbol}`} className="bg-white/[0.02] text-slate-300">
{inOrder(dayCols.order, {
date: <td className="px-2 py-1 pl-8 font-sans font-semibold text-amber-300">
                          {symbol}
                          {!heading && isSavedRun(run.id) ? <RunChartLink run={run} symbol={symbol} date={d.date} /> : null}
                        </td>,
trades: <td className="px-2 py-1 text-right">{sd.trades}</td>,
wl: <td className="px-2 py-1 text-right">
                          {sd.wins} / {sd.losses}
                        </td>,
profit: <td className="px-2 py-1 text-right text-emerald-300">{signed(sd.profit)}</td>,
loss: <td className="px-2 py-1 text-right text-rose-300">{signed(sd.loss)}</td>,
gross: <td className={clsx("px-2 py-1 text-right", pnlTone(sd.gross))}>{signed(sd.gross)}</td>,
charges: <td className="px-2 py-1 text-right text-amber-300">{inr(sd.charges)}</td>,
net: <td className={clsx("px-2 py-1 text-right", pnlTone(sd.net))}>{signed(sd.net)}</td>,
roc: <td className="px-2 py-1" />,
cumulative: <td className="px-2 py-1 text-right text-slate-500" title="Share of the day's P&L">
                          {d.net !== 0 ? `${Math.round((sd.net / Math.abs(d.net)) * 100)}% of day` : "—"}
                        </td>,
swing: <td className="px-2 py-1" />,
capital: <td className="px-2 py-1" />
})}
</tr>
                    ))
                  : null}
                </Fragment>
                );
              })
            )}
          </tbody>
          {days.length > 0 ? (
            <tfoot className="border-t border-white/15 font-mono text-slate-100">
              <tr>
{inOrder(dayCols.order, {
date: <td className="px-2 py-2 font-sans font-semibold">Total · {days.length} days</td>,
trades: <td className="px-2 py-2 text-right">{t.trades}</td>,
wl: <td className="px-2 py-2 text-right">
                  {t.wins} / {t.losses}
                </td>,
profit: <td className="px-2 py-2 text-right text-emerald-300">{signed(t.profit)}</td>,
loss: <td className="px-2 py-2 text-right text-rose-300">{signed(t.loss)}</td>,
gross: <td className={clsx("px-2 py-2 text-right", pnlTone(t.gross))}>{signed(t.gross)}</td>,
charges: <td className="px-2 py-2 text-right text-amber-300">{inr(t.charges)}</td>,
net: <td className={clsx("px-2 py-2 text-right font-semibold", pnlTone(t.net))}>{signed(t.net)}</td>,
roc: <RocCell pnl={t.net} capital={runCap} what="the run" bold />,
cumulative: <td className="px-2 py-2 text-right text-slate-400">max DD {signed(t.max_drawdown)}</td>,
swing: <td className="px-2 py-2" />,
capital: <td className="px-2 py-2 text-xs">{run.capital?.peak_value ? <DayCapital peak={run.capital} marginPct={marginPct} /> : null}</td>
})}
</tr>
            </tfoot>
          ) : null}
        </table>
      </div>
      <div className="mt-3 px-2">
        <div className="mb-1 text-xs uppercase tracking-wider text-slate-400">{settingsTitle}</div>
        <dl className="grid grid-cols-1 gap-x-6 gap-y-1 text-xs sm:grid-cols-2 lg:grid-cols-3">
          {(settingsRows ?? [...SETTING_ROWS.map(([label, fmt]) => [label, fmt(run.settings)] as [string, string]), ...bot5Rows(run.settings)]).map(
            ([label, value]) => (
              <div key={label} className="flex justify-between gap-3 border-b border-white/5 py-1">
                <dt className="text-slate-400">{label}</dt>
                <dd className="text-right text-slate-200">{value}</dd>
              </div>
            )
          )}
          <div className="flex justify-between gap-3 border-b border-white/5 py-1">
            <dt className="text-slate-400">Stocks</dt>
            <dd className="text-right text-slate-200">{run.symbols.join(", ")}</dd>
          </div>
        </dl>
        {/* A backtest run, or one bot's real days (the settings its trades were entered with). */}
        {isSavedRun(run.id) && !isAllBots(run.id) && !settingsRows && Number(run.settings.bot ?? 1) !== MCX_REPLAY_BOT ? <ApplyRunStrategy runId={run.id} runBot={Number(run.settings.bot ?? 1) || 1} hasBot5={Boolean(fastBotOf(run.settings)?.bot5)} /> : null}
      </div>
    </section>
  );
}

/** The run split by stock. Each row opens that stock's own day-wise P&L. */
function ByStock({ stocks, settings }: { stocks: ReplayStockRow[]; settings: Settings }) {
  const basis = useBacktestBasis();
  const [open, setOpen] = useState<string | null>(null);
  // The whole section folds like a day row; folded by default (owner's request), remembered per browser.
  const [shown, setShown] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("backtests.byStock.open") === "1";
    } catch {
      return false;
    }
  });
  const toggle = () =>
    setShown((v) => {
      try {
        window.localStorage.setItem("backtests.byStock.open", v ? "0" : "1");
      } catch {
        /* per-browser convenience only */
      }
      return !v;
    });
  const base = strategyLabel(settings);
  type StockKey = "symbol" | "trades" | "wins" | "win" | "profit" | "loss" | "gross" | "charges" | "net" | "dd";
  const stockCols = useColumnOrder<StockColKey>("backtests.cols.stocks", STOCK_COLS);
  const { sorted, sort, onSort } = useSort<ReplayStockRow, StockKey>(stocks, (r, k) =>
    k === "symbol"
      ? r.symbol
      : k === "win"
        ? r.totals.trades
          ? r.totals.win_rate
          : null
        : k === "dd"
          ? r.totals.max_drawdown
          : r.totals[k]
  );
  return (
    <div className="mb-4">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={shown}
        className="mb-1 flex min-h-8 items-center gap-1 rounded px-2 text-xs uppercase tracking-wider text-slate-400 hover:text-slate-200"
      >
        {shown ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
        By stock ({stocks.length}){shown ? "" : " — show"}
      </button>
      {shown ? <ColumnHint moved={stockCols.moved} onReset={stockCols.reset} cols={stockCols} /> : null}
      <div className={clsx("overflow-x-auto", !shown && "hidden")}>
        <table className="w-full min-w-[760px] whitespace-nowrap text-left text-xs">
          <thead className="text-xs uppercase tracking-wider text-slate-400">
            <tr>
              {inOrder(stockCols.order, {
                symbol: <SortTh label="Stock" k="symbol" text sort={sort} onSort={onSort} drag={stockCols.dragProps("symbol")} />,
                trades: <SortTh label="Trades" k="trades" num sort={sort} onSort={onSort} drag={stockCols.dragProps("trades")} />,
                wl: <SortTh label="W / L" k="wins" num title="Sort by wins" sort={sort} onSort={onSort} drag={stockCols.dragProps("wl")} />,
                win: <SortTh label="Win %" k="win" num sort={sort} onSort={onSort} drag={stockCols.dragProps("win")} />,
                profit: <SortTh label="Profit" k="profit" num sort={sort} onSort={onSort} drag={stockCols.dragProps("profit")} />,
                loss: <SortTh label="Loss" k="loss" num sort={sort} onSort={onSort} drag={stockCols.dragProps("loss")} />,
                gross: <SortTh label="Gross" k="gross" num sort={sort} onSort={onSort} drag={stockCols.dragProps("gross")} />,
                charges: <SortTh label="Charges" k="charges" num sort={sort} onSort={onSort} drag={stockCols.dragProps("charges")} />,
                net: <SortTh label="P&L" k="net" num title={`Profit + loss, ${basisWords(basis)}`} sort={sort} onSort={onSort} drag={stockCols.dragProps("net")} />,
                dd: <SortTh label="Max DD" k="dd" num sort={sort} onSort={onSort} drag={stockCols.dragProps("dd")} />,
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5 font-mono">
            {sorted.map((s) => {
              const t = s.totals;
              const own = s.strategy ? strategyLabel({ ...settings, ...s.strategy }) : null;
              const isOpen = open === s.symbol;
              return (
                <Fragment key={s.symbol}>
                  <tr>
{inOrder(stockCols.order, {
symbol: <td className="px-2 py-1.5 font-sans">
                      <button
                        type="button"
                        disabled={s.days.length === 0}
                        onClick={() => setOpen(isOpen ? null : s.symbol)}
                        aria-expanded={isOpen}
                        className="inline-flex items-center gap-1 font-semibold text-amber-300 disabled:cursor-default"
                      >
                        {s.days.length > 0 ? (
                          isOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />
                        ) : (
                          <span className="w-[13px]" />
                        )}
                        {s.symbol}
                      </button>
                      {/* A stock with its own settings gets a small chip; the full strategy is in its tooltip, not repeated per row. */}
                      {own && own !== base ? (
                        <span
                          className="ml-1.5 rounded-full border border-violet-400/40 px-1.5 py-0.5 text-[10px] font-medium text-violet-300"
                          title={`Own settings: ${own}`}
                        >
                          Own
                        </span>
                      ) : null}
                    </td>,
trades: <td className="px-2 py-1.5 text-right text-slate-200">{t.trades}</td>,
wl: <td className="px-2 py-1.5 text-right text-slate-300">
                      {t.wins} / {t.losses}
                    </td>,
win: <td className="px-2 py-1.5 text-right text-slate-300">{t.trades ? `${t.win_rate.toFixed(1)}%` : "—"}</td>,
profit: <td className="px-2 py-1.5 text-right text-emerald-300">{signed(t.profit)}</td>,
loss: <td className="px-2 py-1.5 text-right text-rose-300">{signed(t.loss)}</td>,
gross: <td className={clsx("px-2 py-1.5 text-right", pnlTone(t.gross))}>{signed(t.gross)}</td>,
charges: <td className="px-2 py-1.5 text-right text-amber-300">{inr(t.charges)}</td>,
net: <td className={clsx("px-2 py-1.5 text-right font-semibold", pnlTone(t.net))}>{signed(t.net)}</td>,
dd: <td className="px-2 py-1.5 text-right text-slate-400">{signed(t.max_drawdown)}</td>
})}
</tr>
                  {isOpen
                    ? s.days.map((d) => (
                        <tr key={`${s.symbol}-${d.date}`} className="bg-white/[0.02] text-slate-300">
{inOrder(stockCols.order, {
symbol: <td className="px-2 py-1 pl-8 font-sans text-slate-400">{dayLabel(d.date)}</td>,
trades: <td className="px-2 py-1 text-right">{d.trades}</td>,
wl: <td className="px-2 py-1 text-right">
                            {d.wins} / {d.losses}
                          </td>,
win: <td className="px-2 py-1 text-right">—</td>,
profit: <td className="px-2 py-1 text-right text-emerald-300">{signed(d.profit)}</td>,
loss: <td className="px-2 py-1 text-right text-rose-300">{signed(d.loss)}</td>,
gross: <td className={clsx("px-2 py-1 text-right", pnlTone(d.gross))}>{signed(d.gross)}</td>,
charges: <td className="px-2 py-1 text-right text-amber-300">{inr(d.charges)}</td>,
net: <td className={clsx("px-2 py-1 text-right", pnlTone(d.net))}>{signed(d.net)}</td>,
dd: <td className={clsx("px-2 py-1 text-right", pnlTone(d.cumulative))} title="Running total for this stock">
                            {signed(d.cumulative)}
                          </td>
})}
</tr>
                      ))
                    : null}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** A pick run: which stocks each day picked at the pick time, and why. Each kind of pick backtest records its own
 * fields (scalp score / strong-trend score / volume vs usual), so every number is read by kind and a missing one shows
 * as a dash: an older run or another kind's rows must never break the Backtests tab. */
function PickList({ pick, stocks, swings }: { pick: ScalpPickInfo; stocks: ReplayStockRow[]; swings?: Record<string, DaySwing> }) {
  const days = Object.keys(pick.picks ?? {}).sort();
  const kind = pick.kind;
  const [show, setShow] = useState<"all" | "traded" | "won" | "lost" | "idle">("all");
  const [open, setOpen] = useState<Set<string>>(() => new Set(days.slice(0, 1)));
  const rule =
    kind === "TREND"
      ? ` · ${pick.direction === "BULLISH" ? "bullish" : pick.direction === "BEARISH" ? "bearish" : "bullish or bearish"} on ${pick.minutes ?? 5}-min candles`
      : kind === "ACTIVE"
        ? ` · by ${ACTIVE_RANK_LABEL[String(pick.rank)] ?? String(pick.rank ?? "volume vs usual")} · ≥ ₹${pick.min_value_cr ?? 0} cr · bias ${String(pick.bias ?? "BOTH").toLowerCase()}`
        : kind === "AUTOARM" || kind === "CROSS" || kind === "ONESIDED" || kind === "TURN" || kind === "ONEWAY" || kind === "NEWS"
          ? ""
          : ` · ATR ≥ ${pick.min_atr_pct ?? 0}%/min · ≥ ₹${pick.min_value_cr ?? 0} cr${pick.require_bias ? " · with a bias" : ""} · spread not checked`;
  const sideOf = (p: ScalpPick): string => {
    const side = p.side ?? p.bias ?? null;
    return side === "LONG" || side === "SHORT" ? side : "";
  };
  // Each stock's own result on each day of the run (run.stocks), so every armed stock carries its P&L.
  const result = useMemo(() => {
    const m = new Map<string, ReplayDayRow>();
    for (const st of stocks) for (const d of st.days) m.set(`${d.date}|${st.symbol}`, d);
    return m;
  }, [stocks]);
  type Row = { p: ScalpPick; side: string; at: string; day: ReplayDayRow | null };
  const perDay = days.map((d) => {
    const rows: Row[] = (pick.picks?.[d] ?? [])
      .map((p) => {
        const day = result.get(`${d}|${p.symbol}`) ?? null;
        return { p, side: sideOf(p), at: p.at ?? pick.pick_time ?? "", day: day && day.trades > 0 ? day : null };
      })
      .sort((a, b) => a.at.localeCompare(b.at) || a.p.symbol.localeCompare(b.p.symbol));
    const traded = rows.filter((r) => r.day);
    return {
      date: d,
      rows,
      traded: traded.length,
      won: traded.filter((r) => r.day!.net > 0).length,
      lost: traded.filter((r) => r.day!.net < 0).length,
      pnl: traded.reduce((a, r) => a + r.day!.net, 0),
    };
  });
  const keep = (r: Row) =>
    show === "all" || (show === "traded" && r.day) || (show === "idle" && !r.day) || (show === "won" && r.day && r.day.net > 0) || (show === "lost" && r.day && r.day.net < 0);
  const armedTotal = perDay.reduce((a, d) => a + d.rows.length, 0);
  const tradedTotal = perDay.reduce((a, d) => a + d.traded, 0);
  const pnlTotal = perDay.reduce((a, d) => a + d.pnl, 0);
  const toggle = (d: string) =>
    setOpen((cur) => {
      const next = new Set(cur);
      if (next.has(d)) next.delete(d);
      else next.add(d);
      return next;
    });
  return (
    <div className="mb-4 px-2">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs uppercase tracking-wider text-slate-400">
          Armed log <NewTag id="bt-armed-log" /> ·{" "}
          {pick.kind === "AUTOARM" || pick.kind === "CROSS" || pick.kind === "ONESIDED" || pick.kind === "TURN" || pick.kind === "ONEWAY" || pick.kind === "NEWS" ? pickHeadline(pick) : `${pickKindLabel(pick)} picks · top ${pick.top_n} at ${pick.pick_time}`}
          {pick.universe ? ` from ${pick.universe} stocks` : ""}
          {rule}
        </div>
        {days.length > 0 ? (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-slate-400">
              {armedTotal} armed · {tradedTotal} traded ·{" "}
              <span className={clsx("font-mono font-semibold", pnlTone(pnlTotal))}>{signed(pnlTotal)}</span>
            </span>
            <label className="flex items-center gap-1 text-slate-400">
              Show
              <select
                value={show}
                onChange={(e) => setShow(e.target.value as typeof show)}
                className="rounded border border-white/10 bg-white/5 px-1.5 py-0.5 text-slate-200"
              >
                <option value="all">every armed stock</option>
                <option value="traded">traded only</option>
                <option value="won">in profit</option>
                <option value="lost">at a loss</option>
                <option value="idle">armed, not traded</option>
              </select>
            </label>
            <button
              type="button"
              onClick={() => setOpen(open.size === days.length ? new Set() : new Set(days))}
              className="rounded border border-white/10 px-2 py-0.5 text-slate-300 hover:bg-white/5"
            >
              {open.size === days.length ? "Close all days" : "Open all days"}
            </button>
          </div>
        ) : null}
      </div>
      {days.length === 0 ? (
        <p className="text-xs text-slate-400">No day has been picked yet.</p>
      ) : (
        <div className="space-y-1 text-xs">
          {perDay.map((d) => {
            const isOpen = open.has(d.date);
            const rows = d.rows.filter(keep);
            return (
              <div key={d.date} className="rounded-md border border-white/5">
                <button
                  type="button"
                  aria-expanded={isOpen}
                  onClick={() => toggle(d.date)}
                  className="flex w-full flex-wrap items-center gap-x-3 gap-y-0.5 px-2 py-1.5 text-left hover:bg-white/5"
                >
                  {isOpen ? <ChevronDown className="h-3.5 w-3.5 text-slate-400" /> : <ChevronRight className="h-3.5 w-3.5 text-slate-400" />}
                  <span className="w-28 shrink-0 text-slate-300">{dayLabel(d.date)}</span>
                  {d.rows.length === 0 ? (
                    <span className="text-slate-500">nothing armed — no trades</span>
                  ) : (
                    <>
                      <span className="text-slate-400">
                        {d.rows.length} armed · {d.traded} traded · {d.won} won · {d.lost} lost
                      </span>
                      {swings?.[d.date] ? (
                        <span className="text-[11px]">
                          <SwingText s={swings[d.date]} />
                        </span>
                      ) : null}
                      <span className={clsx("ml-auto font-mono font-semibold", pnlTone(d.pnl))}>{signed(d.pnl)}</span>
                    </>
                  )}
                </button>
                {isOpen && d.rows.length > 0 ? (
                  rows.length === 0 ? (
                    <p className="px-8 pb-2 text-slate-500">No stock that day matches “Show”.</p>
                  ) : (
                    <div className="overflow-x-auto px-2 pb-2">
                      <table className="w-full min-w-[760px] text-left">
                        <thead className="text-[11px] uppercase tracking-wider text-slate-500">
                          <tr>
                            <th className="px-2 py-1 font-medium">Armed at</th>
                            <th className="px-2 py-1 font-medium">Stock</th>
                            <th className="px-2 py-1 font-medium">Side</th>
                            <th className="px-2 py-1 font-medium">Found by</th>
                            <th className="px-2 py-1 font-medium">
                              Why <NewTag id="autoarm-why" />
                            </th>
                            <th className="px-2 py-1 text-right font-medium">Trades</th>
                            <th className="px-2 py-1 text-right font-medium">Won / lost</th>
                            <th className="px-2 py-1 text-right font-medium">P&amp;L</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((r) => (
                            <tr key={r.p.symbol} className="border-t border-white/5" title={r.p.why ?? undefined}>
                              <td className="px-2 py-1 font-mono text-slate-400">{r.at || "—"}</td>
                              <td className="px-2 py-1 font-mono font-semibold text-amber-300">{r.p.symbol}</td>
                              <td className={clsx("px-2 py-1 font-mono", r.side === "LONG" ? "text-sky-300" : r.side === "SHORT" ? "text-violet-300" : "text-slate-500")}>
                                {r.side || "—"}
                              </td>
                              <td className="px-2 py-1 text-slate-400">{r.p.source ?? pickKindLabel(pick)}</td>
                              <td className="max-w-md px-2 py-1 text-xs text-slate-400">{r.p.why || "—"}</td>
                              <td className="px-2 py-1 text-right font-mono text-slate-300">{r.day ? r.day.trades : 0}</td>
                              <td className="px-2 py-1 text-right font-mono text-slate-400">{r.day ? `${r.day.wins} / ${r.day.losses}` : "—"}</td>
                              <td className={clsx("px-2 py-1 text-right font-mono font-semibold", r.day ? pnlTone(r.day.net) : "text-slate-500")}>
                                {r.day ? signed(r.day.net) : "not traded"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )
                ) : null}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** When a backtest was started: the server saves it in IST without a zone ("2026-11-10T18:02:11"). */
function runAt(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(iso);
  if (!m) return iso;
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${Number(m[3])} ${months[Number(m[2]) - 1] ?? m[2]}, ${m[4]}:${m[5]}`;
}
