"use client";

import clsx from "clsx";
import { FlaskConical, LineChart, RefreshCw, ScanSearch } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { inr, lakh } from "@/components/MCX/format";
import { Explain } from "@/components/ui/Explain";
import { NewTag } from "@/components/ui/NewTag";
import { smaApi, type McxScanRow, type McxScanView } from "@/lib/smaApi";

const GROUPS = [
  ["ALL", "All"],
  ["BULLION", "Gold & silver"],
  ["ENERGY", "Crude & gas"],
  ["BASE", "Base metals"],
] as const;
const SHOWS = [
  ["all", "Everything"],
  ["strong", "Strong trend"],
  ["up", "Strong trend up"],
  ["down", "Strong trend down"],
  ["trending", "Trending (few crosses)"],
  ["notchoppy", "Not choppy"],
  ["cross", "About to cross / just crossed"],
  ["armed", "Armed on the MCX desk"],
] as const;
type Show = (typeof SHOWS)[number][0];
type SortKey = "symbol" | "ltp" | "day" | "trend" | "crosses" | "gap" | "cross" | "speed" | "atr" | "atrlot" | "margin";
const AUTO = [0, 1, 2, 5, 10] as const;
const KEY = "mcx.scan.choices.v1";
const CHECK_WORDS: Record<string, string> = {
  stack: "price beyond both averages",
  vwap: "beyond today's average price (VWAP)",
  slope: "both averages moving with it",
  fan: "averages wide apart",
  hold: "closes stayed on its side",
  structure: "higher lows / lower highs",
  run: "no cross lately",
  volume: "busier than usual",
};

function pct(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(digits)}%`;
}

function tone(v: number | null | undefined): string {
  return v == null || v === 0 ? "text-slate-300" : v > 0 ? "text-profit" : "text-loss";
}

function passes(row: McxScanRow, show: Show, armed: Set<string>): boolean {
  switch (show) {
    case "strong":
      return Boolean(row.trend);
    case "up":
      return row.trend === "STRONG_BULLISH";
    case "down":
      return row.trend === "STRONG_BEARISH";
    case "trending":
      return row.score === "TRENDING";
    case "notchoppy":
      return row.ready && row.score !== "CHOPPY";
    case "cross":
      return Boolean(row.cross);
    case "armed":
      return armed.has(row.symbol);
    default:
      return true;
  }
}

function sortValue(row: McxScanRow, key: SortKey): number | string {
  switch (key) {
    case "symbol":
      return row.symbol;
    case "ltp":
      return row.ltp ?? -1;
    case "day":
      return row.day_move_pct ?? -999;
    case "trend":
      return (row.trend ? 1000 : 0) + (row.trend_score ?? 0);
    case "crosses":
      return row.crosses_today ?? 999;
    case "gap":
      return Math.abs(row.sma_gap_pct ?? 0);
    case "cross":
      return row.cross ? (row.cross.minutes_to_cross ?? -1) : 1e9;
    case "speed":
      return Math.abs(row.speed_pct_per_min ?? 0);
    case "atr":
      return row.atr_pct ?? -1;
    case "atrlot":
      return row.atr_lot ?? -1;
    case "margin":
      return row.margin_lot ?? -1;
  }
}

function TrendCell({ row }: { row: McxScanRow }) {
  if (!row.ready) return <span className="text-slate-400">Not enough candles yet</span>;
  const checks = row.trend_checks ?? {};
  const passed = Object.values(checks).filter(Boolean).length;
  const total = Object.keys(checks).length;
  const missed = Object.entries(checks)
    .filter(([, ok]) => !ok)
    .map(([k]) => CHECK_WORDS[k] ?? k);
  const title = total ? `${passed} of ${total} trend checks passed${missed.length ? `. Missing: ${missed.join("; ")}` : ""}` : undefined;
  return (
    <span className="flex flex-wrap items-center gap-1" title={title}>
      {row.trend ? (
        <span
          className={clsx(
            "rounded px-1.5 py-0.5 text-xs font-semibold ring-1 ring-inset",
            row.trend === "STRONG_BULLISH" ? "text-profit ring-profit/40" : "text-loss ring-loss/40"
          )}
        >
          Strong {row.trend === "STRONG_BULLISH" ? "↑ up" : "↓ down"}
        </span>
      ) : (
        <span className="text-xs text-slate-300">{row.side === "BULLISH" ? "Up side" : row.side === "BEARISH" ? "Down side" : "—"}</span>
      )}
      {total ? (
        <span className="text-xs text-slate-400">
          {passed}/{total}
        </span>
      ) : null}
      {row.fresh ? <span className="rounded bg-accentSky/15 px-1 text-[11px] font-semibold text-accentSky">Fresh {row.fresh === "BULLISH" ? "↑" : "↓"}</span> : null}
    </span>
  );
}

function ScoreChip({ score }: { score?: string }) {
  if (!score) return <span className="text-slate-400">—</span>;
  const cls = score === "TRENDING" ? "text-profit ring-profit/40" : score === "CHOPPY" ? "text-amber-300 ring-amber-400/40" : "text-slate-300 ring-white/20";
  const word = score === "TRENDING" ? "Trending" : score === "CHOPPY" ? "Choppy" : "Mixed";
  return <span className={clsx("rounded px-1.5 py-0.5 text-xs font-semibold ring-1 ring-inset", cls)}>{word}</span>;
}

function phaseWord(row: McxScanRow): string {
  if (!row.ready) return "—";
  if (row.phase_early) return "Too early";
  const since = row.phase_since_ts
    ? new Date(row.phase_since_ts * 1000).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false })
    : null;
  const word = row.phase === "BULL" ? "Up" : row.phase === "BEAR" ? "Down" : "Sideways";
  return since ? `${word} since ${since}` : word;
}

function crossWord(row: McxScanRow): { text: string; cls: string } {
  const c = row.cross;
  if (!c) return { text: "—", cls: "text-slate-400" };
  const way = c.side === "BULLISH" ? "up" : "down";
  if (c.state === "CROSSED") return { text: `Crossed ${way}${c.crossed_candles_ago ? " (1 candle ago)" : " (last candle)"}`, cls: c.side === "BULLISH" ? "text-profit" : "text-loss" };
  const m = c.minutes_to_cross;
  return { text: `Cross ${way} in ~${m == null ? "?" : m < 90 ? `${Math.round(m)} min` : `${(m / 60).toFixed(1)} h`}`, cls: "text-amber-300" };
}

/** MCX scanner: every commodity's trend, crosses and what a move costs, on the MCX desk's own candles. Read-only. */
export function McxScanner() {
  const [view, setView] = useState<McxScanView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [minutes, setMinutes] = useState(5);
  const [group, setGroup] = useState<(typeof GROUPS)[number][0]>("ALL");
  const [show, setShow] = useState<Show>("all");
  const [auto, setAuto] = useState<number>(0);
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean } | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const loaded = useRef(false);

  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(KEY) ?? "null") as { minutes?: number; auto?: number; group?: string; show?: string } | null;
      if (saved?.minutes) setMinutes(saved.minutes);
      if (saved?.auto != null && (AUTO as readonly number[]).includes(saved.auto)) setAuto(saved.auto);
      if (saved?.group && GROUPS.some(([g]) => g === saved.group)) setGroup(saved.group as (typeof GROUPS)[number][0]);
      if (saved?.show && SHOWS.some(([s]) => s === saved.show)) setShow(saved.show as Show);
    } catch {
      /* private window */
    }
    loaded.current = true;
  }, []);
  useEffect(() => {
    if (!loaded.current) return;
    try {
      localStorage.setItem(KEY, JSON.stringify({ minutes, auto, group, show }));
    } catch {
      /* private window */
    }
  }, [minutes, auto, group, show]);

  const pull = useCallback(async () => {
    try {
      setView(await smaApi.mcxScan());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  const scan = useCallback(
    async (force = true) => {
      try {
        setView(await smaApi.mcxScanStart(minutes, undefined, undefined, force));
        setError(null);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      }
    },
    [minutes]
  );

  // The last result at once; a first scan when there is none yet.
  useEffect(() => {
    smaApi
      .mcxScan()
      .then((v) => {
        setView(v);
        if (v.state === "IDLE" && !v.rows.length) void scan(false);
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const running = view?.state === "RUNNING";
  useEffect(() => {
    const id = window.setInterval(() => document.visibilityState === "visible" && void pull(), running ? 1500 : 10_000);
    return () => window.clearInterval(id);
  }, [pull, running]);
  useEffect(() => {
    if (!auto) return;
    const id = window.setInterval(() => document.visibilityState === "visible" && void scan(true), auto * 60_000);
    return () => window.clearInterval(id);
  }, [auto, scan]);

  const armed = useMemo(() => new Set(view?.armed ?? []), [view?.armed]);
  const held = useMemo(() => new Set(view?.held ?? []), [view?.held]);
  const rows = useMemo(() => {
    const kept = (view?.rows ?? []).filter((r) => (group === "ALL" || r.group === group) && passes(r, show, armed));
    if (!sort) return kept;
    const dir = sort.desc ? -1 : 1;
    return [...kept].sort((a, b) => {
      const x = sortValue(a, sort.key);
      const y = sortValue(b, sort.key);
      return (x < y ? -1 : x > y ? 1 : 0) * dir;
    });
  }, [view?.rows, group, show, armed, sort]);

  const arm = async (row: McxScanRow, on: boolean) => {
    setBusy(row.symbol);
    try {
      await smaApi.mcxArm(row.symbol, on);
      setNote(on ? `${row.name} (${row.symbol}) is armed on the MCX desk. The bot trades it on its next signal while it is running.` : `${row.symbol} taken off the MCX desk's Trade list.`);
      await pull();
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const th = (key: SortKey, label: string, title?: string, right = true) => (
    <th scope="col" className={clsx("whitespace-nowrap px-2 py-2 font-medium", right && "text-right")} aria-sort={sort?.key === key ? (sort.desc ? "descending" : "ascending") : "none"}>
      <button
        type="button"
        title={title ? `${title}. Press to sort.` : "Press to sort"}
        onClick={() => setSort((s) => (s?.key === key ? (s.desc ? { key, desc: false } : null) : { key, desc: true }))}
        className="inline-flex items-center gap-1 hover:text-slate-100"
      >
        {label}
        {sort?.key === key ? <span aria-hidden>{sort.desc ? "▼" : "▲"}</span> : null}
      </button>
    </th>
  );

  const m = view?.market;
  const finished = view?.finished_at
    ? new Date(view.finished_at * 1000).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false })
    : null;
  const SELECT = "min-h-10 rounded-md border border-slate-700 bg-slate-900 px-2 text-sm text-slate-100";

  return (
    <section className="space-y-4" aria-labelledby="mcx-scan-title">
      <header className="space-y-1">
        <h1 id="mcx-scan-title" className="flex items-center gap-2 text-xl font-semibold">
          <ScanSearch size={20} className="text-amber-400" aria-hidden />
          MCX scanner
          <NewTag id="mcx-scanner" />
        </h1>
        <Explain lead="Which commodity is trending, which is sideways, which is about to turn, and what a move costs for one lot.">
          Every MCX commodity is read on the candle size you pick, with the MCX desk&apos;s own moving averages: the day&apos;s
          move, the strong-trend read (7 checks, the same as the Scalp page&apos;s Trend quality), today&apos;s crosses and
          whether the averages are about to cross, the speed over the last 10 minutes, and the ATR (the usual size of
          one candle) in rupees for one lot. Arm puts a commodity on the MCX desk&apos;s Trade list; the bot there then
          trades it by its own settings with practice money.
        </Explain>
      </header>

      <p className="flex items-start gap-2 rounded-lg border border-accentSky/30 bg-accentSky/10 px-4 py-2 text-sm text-accentSky">
        <FlaskConical size={16} className="mt-0.5 shrink-0" aria-hidden />
        <span>
          Read-only: candles and prices. Nothing here places an order. Prices:{" "}
          {view ? (view.feed.kind === "GROWW" ? "Groww's MCX feed" : "simulated (log in to Groww on the desk for real MCX prices)") : "…"}
          {view?.feed.error ? ` — ${view.feed.error}` : ""}
          {m ? ` · MCX is ${m.open ? "open" : "closed"} (today ${m.open_ist} to ${m.close_ist} IST${m.open ? "" : `, next open ${m.next_open_ist}`})` : ""}
        </span>
      </p>

      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Candle size
          <select className={SELECT} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
            {(view?.sizes ?? [1, 3, 5, 10, 15, 30, 60]).map((s) => (
              <option key={s} value={s}>
                {s === 60 ? "1 hour" : `${s} min`}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Commodities
          <select className={SELECT} value={group} onChange={(e) => setGroup(e.target.value as typeof group)}>
            {GROUPS.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Show
          <select className={SELECT} value={show} onChange={(e) => setShow(e.target.value as Show)}>
            {SHOWS.map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Scan again by itself
          <select className={SELECT} value={auto} onChange={(e) => setAuto(Number(e.target.value))}>
            {AUTO.map((a) => (
              <option key={a} value={a}>
                {a === 0 ? "Off" : `Every ${a} min (while this page is open)`}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          onClick={() => void scan(true)}
          disabled={running}
          className="flex min-h-10 items-center gap-1.5 rounded-md bg-accentSky px-4 text-sm font-semibold text-on-accent disabled:opacity-50"
        >
          <RefreshCw size={15} className={running ? "animate-spin" : undefined} aria-hidden />
          {running ? `Scanning ${view?.done ?? 0} of ${view?.total ?? 0}…` : "Scan now"}
        </button>
        <a href="/terminal/?desk=mcx" className="flex min-h-10 items-center gap-1.5 rounded-md px-3 text-sm font-semibold text-slate-200 ring-1 ring-inset ring-white/20 hover:bg-white/5">
          <LineChart size={15} aria-hidden /> Open the MCX desk
        </a>
        <span className="text-xs text-slate-400" role="status">
          {view && view.rows.length
            ? `${rows.length} of ${view.rows.length} shown · ${view.minutes === 60 ? "1-hour" : `${view.minutes}-minute`} candles, SMA ${view.sma_fast} / ${view.sma_slow}${finished ? ` · read at ${finished}` : ""}`
            : null}
        </span>
      </div>

      {error ? (
        <p role="alert" className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-sm text-rose-200">
          {error}
        </p>
      ) : null}
      {view?.error ? (
        <p role="status" className="rounded-md border border-amber-400/40 bg-amber-500/10 px-3 py-2 text-sm text-amber-200">
          {view.state === "FAILED" ? "The scan could not read the commodities: " : "Not read: "}
          {view.error}
        </p>
      ) : null}
      {note ? (
        <p role="status" className="rounded-md border border-white/15 bg-white/5 px-3 py-2 text-sm text-slate-200">
          {note}
        </p>
      ) : null}

      <div className="overflow-x-auto rounded-xl border border-slate-800">
        <table className="w-full min-w-[1180px] text-sm" data-table-id="mcx-scan">
          <caption className="sr-only">MCX commodities: price, trend, crosses and the cost of a move for one lot</caption>
          <thead className="bg-slate-900/60 text-xs text-slate-400">
            <tr>
              {th("symbol", "Commodity", "The commodity and the contract quoted for it", false)}
              {th("ltp", "Price", "Last price of the contract")}
              {th("day", "Day move", "Change from today's first price")}
              {th("trend", "Trend", "Strong trend = at least 6 of 7 checks pass for the side of the averages", false)}
              <th scope="col" className="whitespace-nowrap px-2 py-2 font-medium">Now</th>
              {th("crosses", "Crosses today", "How many times the averages crossed today: few = trending, many = choppy")}
              {th("gap", "SMA gap", "Distance between the fast and slow average, in % of the slow one")}
              {th("cross", "Next cross", "Averages closing on each other: about how long until they cross", false)}
              {th("speed", "Speed", "Price change per minute over the last 10 minutes")}
              {th("atr", "ATR", "The usual size of one candle, in rupees and % of the price")}
              {th("atrlot", "1 ATR, 1 lot", "What one usual candle is worth in rupees for one lot")}
              {th("margin", "1 lot", "Value of one lot and a rough margin for it (an estimate, Groww's can differ)")}
              <th scope="col" className="px-2 py-2 text-right font-medium">MCX desk</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800">
            {rows.map((r) => {
              const c = crossWord(r);
              const on = armed.has(r.symbol);
              return (
                <tr key={r.symbol} className="align-top hover:bg-white/[0.03]">
                  <th scope="row" className="px-2 py-2 text-left font-normal">
                    <a href={`/terminal/chart/?symbol=${r.symbol}&desk=mcx`} target="_blank" rel="noreferrer" className="font-semibold text-amber-300 underline-offset-2 hover:underline" title={`Open ${r.name}'s chart on the MCX desk`}>
                      {r.symbol}
                    </a>
                    <span className="block text-xs text-slate-400">
                      {r.name} · 1 lot = {r.lot_text}
                    </span>
                    <span className="block text-xs text-slate-500">
                      {r.trading_symbol ? `${r.trading_symbol}${r.days_left != null ? ` · expires in ${r.days_left} day${r.days_left === 1 ? "" : "s"}` : ""}` : "simulated contract"}
                    </span>
                  </th>
                  <td className="px-2 py-2 text-right tabular-nums">
                    {r.ltp == null ? "—" : `₹${inr(r.ltp)}`}
                    <span className="block text-xs text-slate-500">per {r.unit}</span>
                  </td>
                  <td className={clsx("px-2 py-2 text-right tabular-nums", tone(r.day_move_pct))}>
                    {pct(r.day_move_pct)}
                    <span className="block text-xs text-slate-500">range {r.day_range_pct == null ? "—" : `${r.day_range_pct.toFixed(2)}%`}</span>
                  </td>
                  <td className="px-2 py-2">
                    <TrendCell row={r} />
                  </td>
                  <td className="px-2 py-2">
                    <ScoreChip score={r.score} />
                    <span className="mt-0.5 block text-xs text-slate-400">{phaseWord(r)}</span>
                  </td>
                  <td className="px-2 py-2 text-right tabular-nums">
                    {r.crosses_today ?? "—"}
                    <span className="block text-xs text-slate-500">
                      {r.minutes_since_last_cross == null ? "none today" : `last ${Math.round(r.minutes_since_last_cross)} min ago`}
                    </span>
                  </td>
                  <td className={clsx("px-2 py-2 text-right tabular-nums", tone(r.sma_gap_pct))}>{pct(r.sma_gap_pct, 3)}</td>
                  <td className={clsx("px-2 py-2 text-xs", c.cls)}>{c.text}</td>
                  <td className={clsx("px-2 py-2 text-right tabular-nums", tone(r.speed_pct_per_min))}>
                    {r.speed_pct_per_min == null ? "—" : `${pct(r.speed_pct_per_min, 3)}/min`}
                  </td>
                  <td className="px-2 py-2 text-right tabular-nums">
                    {r.atr == null ? "—" : `₹${inr(r.atr)}`}
                    <span className="block text-xs text-slate-500">{r.atr_pct == null ? "" : `${r.atr_pct.toFixed(2)}%`}</span>
                  </td>
                  <td className="px-2 py-2 text-right tabular-nums">{r.atr_lot == null ? "—" : `₹${inr(r.atr_lot, 0)}`}</td>
                  <td className="px-2 py-2 text-right tabular-nums">
                    {lakh(r.lot_value)}
                    <span className="block text-xs text-slate-500">margin ~{lakh(r.margin_lot)}</span>
                  </td>
                  <td className="px-2 py-2 text-right">
                    {held.has(r.symbol) ? (
                      <span className="text-xs font-semibold text-amber-300">In a trade</span>
                    ) : (
                      <button
                        type="button"
                        disabled={busy === r.symbol}
                        onClick={() => void arm(r, !on)}
                        aria-label={on ? `Take ${r.symbol} off the MCX desk's Trade list` : `Arm ${r.symbol} on the MCX desk`}
                        className={clsx(
                          "min-h-9 rounded-md px-3 text-xs font-semibold ring-1 ring-inset disabled:opacity-50",
                          on ? "text-profit ring-profit/40 hover:bg-white/5" : "text-slate-200 ring-white/25 hover:bg-white/5"
                        )}
                      >
                        {on ? "Armed ✓" : "Arm"}
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
            {view && !rows.length ? (
              <tr>
                <td colSpan={13} className="px-3 py-6 text-center text-sm text-slate-400">
                  {view.rows.length ? "No commodity matches these filters." : running ? "Reading the commodities…" : "No scan yet. Press Scan now."}
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-slate-400">
        Margins are estimates. 30-minute and 1-hour candles count from 09:15 like the bot&apos;s own. The trend read uses
        only closed candles, so the candle still forming is never counted.
      </p>
    </section>
  );
}
