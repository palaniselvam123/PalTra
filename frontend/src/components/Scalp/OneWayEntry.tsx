"use client";

import clsx from "clsx";
import { Clock, Download, Loader2, Play, Square } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { ScanListPicker, resolveScanSymbols, useScanLists, type ScanList } from "@/components/Scalp/ScanLists";
import type { OnScanStatus } from "@/components/Scalp/scanStatus";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { Explain } from "@/components/ui/Explain";
import { GrowwLink } from "@/components/ui/growwLink";
import { NewTag } from "@/components/ui/NewTag";
import { Pager, usePaged } from "@/components/ui/pagination";
import { FilterRow, NumberFilter, SelectFilter } from "@/components/ui/tableTools";
import { smaApi, type EntryCell, type EntryResult, type EntryRule, type EntryTestView, type EntryTrade } from "@/lib/smaApi";
import { GuideBar } from "./GuideBar";
import { csv, tone } from "./oneSidedParts";

/**
 * One-way entry test (backend one_way_entry.py): which entry time, or how many candles, on the price, the averages or
 * Heikin Ashi candles, catches the stocks that go one way, and what it earns. Past days, each entry read only on the
 * candles closed by then. Read-only research: no order, nothing armed.
 */
const POLL_MS = 2000;
const FORM = "scalp.onewayentry.form.v1";
const SHOW = "scalp.onewayentry.show.v1";
const SIZES = [1, 3, 5, 10, 15, 30];
const SPANS = [30, 60, 90, 119];
const TIME_RULES: EntryRule[] = ["MOVE", "WAY", "MA2", "MA3", "HA", "ALL"];
const AFTER_RULES: EntryRule[] = ["CROSS", "FLIP"];

type Form = {
  from: string; to: string; minutes: number; points: string; after: string; fast: number; slow: number; third: number;
  way_move: number; back: number; day_move: number; ha_count: number; stop_pct: number; trail: boolean; square_off: string;
};
type Show = { top_n: number; side: "BOTH" | "UP" | "DOWN"; unit: "RS" | "QTY"; rupees: number; shares: number; slip: number };
type Metric = "avg" | "later_avg" | "one_way_pct" | "win_pct" | "total";
const METRICS: { value: Metric; label: string }[] = [
  { value: "avg", label: "Profit a trade" },
  { value: "later_avg", label: "Profit a trade, unseen days" },
  { value: "one_way_pct", label: "Day finished one way %" },
  { value: "win_pct", label: "Trades in profit %" },
  { value: "total", label: "Total profit" },
];

const dayBack = (n: number) => new Date(Date.now() + 5.5 * 3600e3 - n * 86400e3).toISOString().slice(0, 10);
const START: Form = {
  from: dayBack(90), to: dayBack(1), minutes: 5, points: "3, 6, 9, 12, 15, 18, 21, 27, 33, 39, 45", after: "0, 1, 2, 3, 5, 10, 15, 20",
  fast: 9, slow: 21, third: 50, way_move: 1, back: 33, day_move: 1.5, ha_count: 3, stop_pct: 1, trail: false, square_off: "15:15",
};
const START_SHOW: Show = { top_n: 5, side: "BOTH", unit: "RS", rupees: 100000, shares: 100, slip: 0.05 };
const rs = (v: number | null | undefined) => (v == null ? "—" : `${v < 0 ? "−" : ""}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`);
const share = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(0)}%`);
const isPct = (m: Metric) => m === "one_way_pct" || m === "win_pct";
const isAfter = (r: EntryRule) => AFTER_RULES.includes(r);
const input = "min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100";

function saved<T extends object>(key: string, base: T): T {
  try {
    const got = JSON.parse(localStorage.getItem(key) || "null");
    if (!got || typeof got !== "object") return base;
    return Object.fromEntries(Object.entries(base).map(([k, v]) => [k, typeof got[k] === typeof v ? got[k] : v])) as T;
  } catch {
    return base;
  }
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="flex flex-col gap-1">
      {label}
      {children}
    </label>
  );
}

/** A number box that lets the text be empty while typing. */
function Num({ value, onChange, min, max, step = 1, className = "w-20", disabled }: {
  value: number; onChange: (v: number) => void; min: number; max: number; step?: number; className?: string; disabled?: boolean;
}) {
  const [text, setText] = useState(String(value));
  useEffect(() => setText((t) => (Number(t) === value && t !== "" ? t : String(value))), [value]);
  return (
    <input
      type="number" inputMode="decimal" min={min} max={max} step={step} value={text} disabled={disabled} className={clsx(input, className)}
      onChange={(e) => {
        setText(e.target.value);
        const n = Number(e.target.value);
        if (e.target.value !== "" && Number.isFinite(n) && n >= min && n <= max) onChange(n);
      }}
      onBlur={() => setText(String(value))}
    />
  );
}

/** The running total by day; the unseen half shaded. */
function TotalLine({ days }: { days: EntryResult["detail"] extends infer D ? (D extends { days: infer X } ? X : never) : never }) {
  const [at, setAt] = useState<number | null>(null);
  const W = 900, H = 200, L = 70, R = 10, T = 12, B = 22;
  const ys = [0, ...days.map((d) => d.total)];
  const lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
  const x = (i: number) => L + (i / Math.max(1, days.length - 1)) * (W - L - R);
  const y = (v: number) => T + (1 - (v - lo) / span) * (H - T - B);
  const split = days.findIndex((d) => d.unseen);
  const d = at == null ? null : days[at];
  return (
    <div>
      <p className="mb-1 min-h-4 text-xs text-slate-400" aria-live="polite">
        {d ? `${d.day}: ${d.trades} trades, ${d.one_way} of them on one-way days, ${rs(d.net)} · total ${rs(d.total)}` : "Move over the line for a day. The shaded part is the unseen days."}
      </p>
      <svg
        viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label={`Running total over ${days.length} days, ending at ${rs(days.at(-1)?.total)}`}
        onMouseMove={(e) => {
          const box = e.currentTarget.getBoundingClientRect();
          const px = ((e.clientX - box.left) / box.width) * W;
          setAt(Math.max(0, Math.min(days.length - 1, Math.round(((px - L) / (W - L - R)) * (days.length - 1)))));
        }}
        onMouseLeave={() => setAt(null)}
      >
        {split > 0 ? <rect x={x(split)} y={T} width={W - R - x(split)} height={H - T - B} fill="currentColor" className="text-accentSky/10" /> : null}
        {[lo, 0, hi].filter((v, i, a) => a.indexOf(v) === i).map((v) => (
          <g key={v}>
            <line x1={L} x2={W - R} y1={y(v)} y2={y(v)} stroke="currentColor" strokeWidth={v === 0 ? 1 : 0.5} className="text-slate-600" />
            <text x={L - 6} y={y(v) + 4} textAnchor="end" fontSize={11} fill="currentColor" className="text-slate-400">{rs(v)}</text>
          </g>
        ))}
        <polyline fill="none" stroke="currentColor" strokeWidth={2} className="text-accentSky" points={days.map((v, i) => `${x(i).toFixed(1)},${y(v.total).toFixed(1)}`).join(" ")} />
        {at != null ? <line x1={x(at)} x2={x(at)} y1={T} y2={H - B} stroke="currentColor" strokeWidth={0.7} className="text-slate-400" /> : null}
        <text x={L} y={H - 5} fontSize={11} fill="currentColor" className="text-slate-400">{days[0]?.day}</text>
        <text x={W - R} y={H - 5} textAnchor="end" fontSize={11} fill="currentColor" className="text-slate-400">{days.at(-1)?.day}</text>
      </svg>
    </div>
  );
}

type TradeKey = "day" | "symbol" | "side" | "at" | "entry" | "exit" | "move" | "way" | "qty" | "net";

export function OneWayEntry({ armed, onStatus }: { armed: Map<string, string[]>; onStatus?: OnScanStatus }) {
  const [lists, setLists] = useScanLists("sma.onewayentry.lists", ["fno"]);
  const [form, setForm] = useState<Form>(START);
  const [show, setShow] = useState<Show>(START_SHOW);
  const [ready, setReady] = useState(false);
  const [view, setView] = useState<EntryTestView | null>(null);
  const [result, setResult] = useState<EntryResult | null>(null);
  const [metric, setMetric] = useState<Metric>("avg");
  const [pick, setPick] = useState<{ rule: EntryRule; point: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const set = <K extends keyof Form>(k: K, v: Form[K]) => setForm((f) => ({ ...f, [k]: v }));
  const see = <K extends keyof Show>(k: K, v: Show[K]) => setShow((s) => ({ ...s, [k]: v }));

  useEffect(() => {
    // The days always start from today; the rest is remembered.
    setForm((f) => ({ ...saved(FORM, f), from: f.from, to: f.to }));
    setShow((s) => saved(SHOW, s));
    setReady(true);
  }, []);
  useEffect(() => {
    if (!ready) return;
    try {
      localStorage.setItem(FORM, JSON.stringify(form));
      localStorage.setItem(SHOW, JSON.stringify(show));
    } catch {
      /* private mode */
    }
  }, [ready, form, show]);

  const load = useCallback(async () => {
    try {
      const v = await smaApi.entryTest();
      setView(v);
      onStatus?.({ when: v.finished_at, running: v.status === "RUNNING" });
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    }
  }, [onStatus]);
  const running = view?.status === "RUNNING";
  useEffect(() => {
    void load();
    if (!running) return;
    const id = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(id);
  }, [load, running]);

  const done = view?.result ? view.finished_at : null;
  useEffect(() => {
    if (!ready || !done) return;
    let live = true;
    setLoading(true);
    smaApi
      .entryResult({ top_n: show.top_n, side: show.side, unit: show.unit, amount: show.unit === "RS" ? show.rupees : show.shares, slip: show.slip, ...(pick ?? {}) })
      .then((r) => {
        if (live) {
          setResult(r);
          setMsg(null);
        }
      })
      .catch((e: unknown) => live && setMsg(e instanceof Error ? e.message : String(e)))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [ready, done, show, pick]);

  const run = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const symbols = await resolveScanSymbols(lists as ScanList[], armed.keys());
      if (!symbols.length) {
        setMsg("No stocks in the picked lists.");
        return;
      }
      const { from, to, ...rest } = form;
      setView(await smaApi.entryTestStart({ symbols: symbols.slice(0, 250), date: from, end_date: to, ...rest }));
      setPick(null);
      if (symbols.length > 250) setMsg(`Only the first 250 of ${symbols.length} stocks are read.`);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const cells = useMemo(() => result?.cells ?? [], [result]);
  const detail = result?.detail ?? null;
  const params = view?.result?.params;
  const size = params?.minutes ?? 5;
  const names = result?.names;
  const nameOf = (r: EntryRule) => names?.[r] ?? r;
  const chosen = detail ? cells.filter((c) => c.rule === detail.rule) : [];
  const isBest = (c: EntryCell) => !!result?.best && result.best.rule === c.rule && result.best.point === c.point;
  const isPicked = (c: EntryCell) => !!detail && detail.rule === c.rule && detail.point === c.point;
  const amountText = show.unit === "RS" ? `${rs(show.rupees)} in each trade` : `${show.shares.toLocaleString("en-IN")} shares a trade`;

  const { sorted: trades, sort, onSort } = useSort<EntryTrade, TradeKey>(detail?.trades ?? [], (t, k) => {
    switch (k) {
      case "way": return t.one_way ? 1 : 0;
      case "day": return `${t.day} ${t.at}`;
      default: return t[k];
    }
  });
  const paged = usePaged(trades, "scalp.onewayentry.pageSize");

  const grid = (rules: EntryRule[], corner: string) => {
    const mine = cells.filter((c) => rules.includes(c.rule));
    if (!mine.length) return null;
    const points = [...new Set(mine.map((c) => c.point))].sort((a, b) => a - b);
    const top = Math.max(1, ...mine.map((c) => Math.abs(c[metric] ?? 0)));
    return (
      <div className="overflow-x-auto">
        <table className="w-full text-sm" data-no-resize>
          <thead className="whitespace-nowrap text-xs text-slate-400">
            <tr>
              <th className="px-2 pb-1 text-left font-medium">{corner}</th>
              {points.map((p) => {
                const c = mine.find((q) => q.point === p)!;
                return (
                  <th key={p} className="px-1 pb-1 text-right font-medium">
                    {isAfter(c.rule) ? c.label : (
                      <>
                        {c.label}
                        <span className="block text-[11px] font-normal text-slate-500">{Number.isInteger((p - 555) / size) ? `${(p - 555) / size} candles` : ""}</span>
                      </>
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {rules.filter((r) => mine.some((c) => c.rule === r)).map((r) => (
              <tr key={r} className="border-t border-slate-800/70">
                <th scope="row" className="whitespace-nowrap px-2 py-1 text-left text-xs font-medium text-slate-200">{nameOf(r)}</th>
                {points.map((p) => {
                  const c = mine.find((q) => q.rule === r && q.point === p);
                  const v = c?.[metric] ?? null;
                  const strength = v == null ? 0 : Math.round((Math.abs(v) / (isPct(metric) ? 100 : top)) * 28);
                  const colour = isPct(metric) ? "var(--entry-pct)" : v != null && v < 0 ? "#EF5350" : "#26A69A";
                  return (
                    <td key={p} className="p-0.5 text-right">
                      {c ? (
                        <button
                          type="button"
                          onClick={() => setPick({ rule: r, point: p })}
                          aria-pressed={isPicked(c)}
                          title={`${nameOf(r)} · ${c.label}: ${c.trades} trades, ${rs(c.avg)} a trade, one way ${share(c.one_way_pct)}${c.days < 10 ? " (few days)" : ""}`}
                          style={{ background: `color-mix(in srgb, ${colour} ${strength}%, transparent)`, ["--entry-pct" as string]: "#3b82f6" }}
                          className={clsx(
                            "min-h-9 w-full min-w-16 rounded px-1.5 text-right text-xs tabular-nums text-slate-100 ring-inset hover:ring-1 hover:ring-slate-500",
                            isPicked(c) ? "ring-2 ring-accentSky" : isBest(c) && "ring-1 ring-amber-400"
                          )}
                        >
                          {isPct(metric) ? share(v) : rs(v)}
                        </button>
                      ) : <span className="px-1.5 text-xs text-slate-500">—</span>}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  };

  const downloadGrid = () =>
    csv("entry-test.csv",
      ["rule", "entry", "trades", "days", "day_one_way_pct", "in_profit_pct", "avg_rs", "avg_first_half", "avg_unseen_half", "total_rs", "green_days_pct", "worst_day", "best_day", "best_3_days"],
      cells.map((c) => [nameOf(c.rule), c.label, c.trades, c.days, c.one_way_pct, c.win_pct, c.avg, c.first_avg, c.later_avg, c.total, c.green_pct, c.worst_day, c.best_day, c.best3]));
  const downloadTrades = () =>
    detail && csv(`entry-test-${detail.rule}-${detail.point}.csv`,
      ["day", "stock", "side", "in", "out", "entry", "exit", "move_before_pct", "day_one_way", "stopped", "qty", "net_rs"],
      trades.map((t) => [t.day, t.symbol, t.side, t.at, t.out, t.entry, t.exit, t.move, t.one_way ? "yes" : "no", t.stopped ? "yes" : "no", t.qty, t.net]));

  const small = "inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50";
  const th = "px-2 pb-1 text-right font-medium";
  const td = "px-2 py-1.5 text-right tabular-nums";
  return (
    <section className="space-y-3 rounded-xl border border-slate-800 bg-card p-4">
      <h2 className="flex items-center gap-2 text-sm font-semibold">
        <Clock size={15} className="text-accentSky" /> Entry time: when should I enter a one-way day?
        <NewTag id="scalp-entry-time" />
      </h2>
      <GuideBar lesson="scalp-backtest" terms={["one_way", "unseen_days", "slippage", "sma", "candle"]} />
      <Explain lead="Tests every entry time, or number of candles, with the price, moving averages and Heikin Ashi candles on all the picked stocks' past days. Each entry sees only the candles closed by then. No order is placed.">
        At each entry time a rule decides buy, sell or nothing from the candles closed so far; the trade enters at the next minute and
        runs to its stop or the square-off. The rules: any move (the side the price is on, to compare with); price one way so far; two or
        three moving averages in order; the last Heikin Ashi candles of one colour; and the last three agreeing. The second table enters
        N candles after a moving average cross or a Heikin Ashi colour change, while it still holds. Each day only the strongest stocks at
        that moment are traded (the first ones of the day in the second table). &quot;Day finished one way&quot; is how often the stock really
        ended the day moving that way without giving much back. The first half of the days picks the best set-up; the second half, the
        unseen days, shows whether it still worked. Past days never promise the next one.
      </Explain>

      <fieldset disabled={running} className="space-y-3 text-xs text-slate-400">
        <ScanListPicker value={lists} onChange={setLists} disabled={running} />
        <div className="flex flex-wrap items-end gap-3">
          <Field label="From"><input type="date" value={form.from} max={form.to} onChange={(e) => set("from", e.target.value)} className={input} /></Field>
          <Field label="To"><input type="date" value={form.to} max={dayBack(1)} onChange={(e) => set("to", e.target.value)} className={input} /></Field>
          <div className="flex gap-1" role="group" aria-label="Days">
            {SPANS.map((n) => (
              <button key={n} type="button" onClick={() => setForm((f) => ({ ...f, from: dayBack(n), to: dayBack(1) }))} className={small}>Last {n === 119 ? 120 : n} days</button>
            ))}
          </div>
          <Field label="Candle">
            <select value={form.minutes} onChange={(e) => set("minutes", Number(e.target.value))} className={input}>
              {SIZES.map((s) => <option key={s} value={s}>{s} min</option>)}
            </select>
          </Field>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Enter at: candles after 09:15 (5, 10) or times (10:00)">
            <input value={form.points} onChange={(e) => set("points", e.target.value)} className={clsx(input, "w-80 max-w-full")} />
          </Field>
          <Field label="Candles after a cross or colour change">
            <input value={form.after} onChange={(e) => set("after", e.target.value)} placeholder="empty = skip" className={clsx(input, "w-60 max-w-full")} />
          </Field>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Averages: fast"><Num value={form.fast} min={1} max={198} onChange={(v) => set("fast", v)} /></Field>
          <Field label="Slow"><Num value={form.slow} min={2} max={199} onChange={(v) => set("slow", v)} /></Field>
          <Field label="Third"><Num value={form.third} min={3} max={200} onChange={(v) => set("third", v)} /></Field>
          <Field label="Heikin Ashi candles in a row"><Num value={form.ha_count} min={1} max={6} onChange={(v) => set("ha_count", v)} /></Field>
          <Field label="Moved so far at least %"><Num value={form.way_move} min={0.1} max={20} step={0.1} onChange={(v) => set("way_move", v)} /></Field>
          <Field label="Gave back at most % of it"><Num value={form.back} min={0} max={100} onChange={(v) => set("back", v)} /></Field>
          <Field label="One-way day: at least %"><Num value={form.day_move} min={0.1} max={20} step={0.1} onChange={(v) => set("day_move", v)} /></Field>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Stop % (0 = none)"><Num value={form.stop_pct} min={0} max={20} step={0.1} onChange={(v) => set("stop_pct", v)} /></Field>
          <label className="flex min-h-9 items-center gap-1.5">
            <input type="checkbox" checked={form.trail} disabled={!form.stop_pct || running} onChange={(e) => set("trail", e.target.checked)} /> Stop follows the best price
          </label>
          <Field label="Square off at"><input type="time" value={form.square_off} min="09:45" max="15:30" onChange={(e) => set("square_off", e.target.value)} className={input} /></Field>
        </div>
      </fieldset>
      <div className="flex flex-wrap items-center gap-3 text-xs">
        {running ? (
          <button type="button" onClick={() => void smaApi.entryTestStop().then(setView).catch((e: unknown) => setMsg(String(e)))} className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-rose-600 px-3 font-semibold text-white">
            <Square size={13} /> Stop
          </button>
        ) : (
          <button type="button" onClick={() => void run()} disabled={busy} className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky px-3 font-semibold text-on-accent disabled:opacity-50">
            {busy ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />} Run the test
          </button>
        )}
        <span aria-live="polite" className="text-slate-300">
          {running ? <><Loader2 size={12} className="mr-1 inline animate-spin" />Read {view?.done} of {view?.total} stocks. You can leave this page.</> : null}
        </span>
      </div>
      {msg ? <p role="alert" className="text-xs text-loss">{msg}</p> : null}
      {view?.note ? <p className="text-xs text-amber-300">{view.note}</p> : null}
      {view?.failed ? <p className="text-xs text-slate-500">{view.failed} stocks not read: {view.errors.slice(0, 5).map((e) => `${e.symbol} (${e.error})`).join("; ")}{view.failed > 5 ? "…" : ""}</p> : null}

      {view?.result && params ? (
        <div className="space-y-3 border-t border-slate-800 pt-3">
          <p className="text-xs text-slate-400">
            Result: {view.result.stocks} stocks over {view.result.days} trading days, {view.result.first_day} to {view.result.last_day} · {params.minutes}-min candles ·
            averages {params.fast}/{params.slow}/{params.third} · {params.stop_pct ? `${params.stop_pct}% ${params.trail ? "following " : ""}stop` : "no stop"} · out by {params.square_off}
          </p>
          <FilterRow status={null}>
            <NumberFilter label="Stocks a day" value={show.top_n} onChange={(v) => see("top_n", Math.max(1, Math.min(15, Math.round(v))))} step={1} min={1} max={15} className="w-32" />
            <SelectFilter label="Direction" value={show.side} onChange={(v) => see("side", v as Show["side"])} options={[{ value: "BOTH", label: "Buy and sell" }, { value: "UP", label: "Buy only" }, { value: "DOWN", label: "Sell only" }]} className="w-36" />
            <SelectFilter label="Size" value={show.unit} onChange={(v) => see("unit", v as Show["unit"])} options={[{ value: "RS", label: "₹ in each trade" }, { value: "QTY", label: "Shares a trade" }]} className="w-40" />
            {show.unit === "RS" ? (
              <NumberFilter key="rs" label="Amount" value={show.rupees} onChange={(v) => see("rupees", Math.max(1000, v))} prefix="₹" step={10000} min={1000} max={1000000} className="w-40" />
            ) : (
              <NumberFilter key="qty" label="Quantity" value={show.shares} onChange={(v) => see("shares", Math.max(1, Math.round(v)))} step={10} min={1} max={5000} className="w-40" />
            )}
            <NumberFilter label="Slippage each way" value={show.slip} onChange={(v) => see("slip", Math.max(0, Math.min(2, v)))} suffix="%" step={0.01} min={0} max={0.5} className="w-40" />
          </FilterRow>
          {result ? (
            <>
              <div className={clsx("rounded-lg border px-3 py-2", result.verdict === "PROMISING" ? "border-profit/40 bg-profit/10" : result.verdict === "NO" ? "border-loss/40 bg-loss/10" : "border-amber-500/30 bg-amber-500/10")}>
                <p className="text-sm font-semibold text-slate-100">
                  {{ PROMISING: "Promising: it still worked on the unseen days. Paper trade it next.", WEAK: "Weak: a little left on the unseen days, not enough to trust.", NO: "Did not hold: the best set-up lost money on the unseen days.", FEW: "Too few days to judge.", NONE: "No trades." }[result.verdict]}
                </p>
                <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-slate-300">
                  {result.answer.map((a) => <li key={a}>{a}</li>)}
                  <li>All figures: {amountText}, after charges and {show.slip}% slippage each way.</li>
                </ul>
              </div>
              <div className="flex flex-wrap items-end gap-3">
                <SelectFilter label="Show in the tables" value={metric} onChange={(v) => setMetric(v as Metric)} options={METRICS} className="w-60" />
                <span className="pb-2 text-xs text-slate-500">Press a box for its details. {result.best ? "Amber = best on the first half of the days." : ""} {loading ? <Loader2 size={12} className="inline animate-spin" /> : null}</span>
                <button type="button" onClick={downloadGrid} disabled={!cells.length} className={clsx(small, "ml-auto")}><Download size={14} /> CSV</button>
              </div>
              {grid(TIME_RULES, "Enter at")}
              {grid(AFTER_RULES, "Enter after (candles)")}

              {detail ? (
                <div className="space-y-2 border-t border-slate-800 pt-3">
                  <h3 className="text-sm font-semibold">{nameOf(detail.rule)}: result by {isAfter(detail.rule) ? "candles waited" : "entry time"}</h3>
                  <div className="overflow-x-auto">
                    <table className="w-full whitespace-nowrap text-sm">
                      <thead className="text-xs text-slate-500">
                        <tr>
                          <th className="px-2 pb-1 text-left font-medium">Entry</th>
                          <th className={th}>Trades</th>
                          <th className={th} title="The stock ended the day moving that way without giving much back">Day finished one way</th>
                          <th className={th}>In profit</th>
                          <th className={th}>Profit a trade</th>
                          <th className={th}>First half</th>
                          <th className={th}>Unseen half</th>
                          <th className={th}>Total</th>
                          <th className={th}>Green days</th>
                          <th className={th}>Worst day</th>
                        </tr>
                      </thead>
                      <tbody>
                        {chosen.map((c) => (
                          <tr key={c.point} className={clsx("border-t border-slate-800/70", isPicked(c) && "bg-accentSky/10")}>
                            <td className="px-2">
                              <button type="button" onClick={() => setPick({ rule: c.rule, point: c.point })} aria-pressed={isPicked(c)} className="min-h-9 font-semibold text-accentSky hover:underline">
                                {isAfter(c.rule) ? `${c.label} candles` : `${c.label}${Number.isInteger((c.point - 555) / size) ? ` · ${(c.point - 555) / size} candles` : ""}`}
                              </button>
                            </td>
                            <td className={td}>{c.trades}</td>
                            <td className={td}>{share(c.one_way_pct)}</td>
                            <td className={td}>{share(c.win_pct)}</td>
                            <td className={clsx(td, "font-semibold", tone(c.avg))}>{rs(c.avg)}</td>
                            <td className={clsx(td, tone(c.first_avg))}>{rs(c.first_avg)}</td>
                            <td className={clsx(td, tone(c.later_avg))}>{rs(c.later_avg)}</td>
                            <td className={clsx(td, tone(c.total))}>{rs(c.total)}</td>
                            <td className={td}>{share(c.green_pct)}</td>
                            <td className={clsx(td, tone(c.worst_day))}>{rs(c.worst_day)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <h3 className="pt-1 text-sm font-semibold">
                    {nameOf(detail.rule)}, {isAfter(detail.rule) ? `${detail.point} candles after` : `entering at ${chosen.find((c) => c.point === detail.point)?.label}`}: running total
                  </h3>
                  <TotalLine days={detail.days} />
                  <div className="flex flex-wrap items-center gap-2" ref={paged.anchor}>
                    <Pager p={paged} />
                    <button type="button" onClick={downloadTrades} className={clsx(small, "ml-auto")}><Download size={14} /> Trades CSV</button>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm">
                      <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-2">
                        <tr>
                          <SortTh label="Day" k="day" sort={sort} onSort={onSort} text />
                          <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                          <SortTh label="Side" k="side" sort={sort} onSort={onSort} text />
                          <SortTh label="In → out" k="at" sort={sort} onSort={onSort} text />
                          <SortTh label="Entry" k="entry" sort={sort} onSort={onSort} num />
                          <SortTh label="Exit" k="exit" sort={sort} onSort={onSort} num />
                          <SortTh label="Moved before" k="move" sort={sort} onSort={onSort} num title="The day's move so far at the entry" />
                          <SortTh label="One-way day" k="way" sort={sort} onSort={onSort} text />
                          <SortTh label="Qty" k="qty" sort={sort} onSort={onSort} num />
                          <SortTh label="Profit" k="net" sort={sort} onSort={onSort} num />
                        </tr>
                      </thead>
                      <tbody>
                        {paged.shown.map((t, i) => (
                          <tr key={`${t.day}-${t.symbol}-${t.at}-${i}`} className="whitespace-nowrap border-t border-slate-800/70 [&>td]:px-2 [&>td]:py-1.5">
                            <td className="text-slate-400">{t.day}</td>
                            <td className="font-semibold text-slate-100"><GrowwLink symbol={t.symbol} /></td>
                            <td className={t.side === "BUY" ? "text-profit" : "text-loss"}>{t.side === "BUY" ? "Buy" : "Sell"}</td>
                            <td className="tabular-nums">{t.at} → {t.out}{t.stopped ? <span className="ml-1 text-[11px] text-slate-500">stop</span> : null}</td>
                            <td className="text-right tabular-nums">{t.entry.toFixed(2)}</td>
                            <td className="text-right tabular-nums">{t.exit.toFixed(2)}</td>
                            <td className="text-right tabular-nums">{t.move.toFixed(2)}%</td>
                            <td>{t.one_way ? "Yes" : "No"}</td>
                            <td className="text-right tabular-nums">{t.qty.toLocaleString("en-IN")}</td>
                            <td className={clsx("text-right font-semibold tabular-nums", tone(t.net))}>{rs(t.net)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ) : null}
            </>
          ) : loading ? <p className="text-xs text-slate-400"><Loader2 size={12} className="inline animate-spin" /> Working out the result…</p> : null}
        </div>
      ) : null}
    </section>
  );
}
