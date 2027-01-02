"use client";

/**
 * A backtest run's missed entries (backend skip_log.py): every signal the bot did not turn into a trade, with the
 * reasons, as a bar chart and a pie chart by reason, by stock, by time of day, and the full list. Read-only: nothing
 * here replays, orders or changes a setting.
 */

import clsx from "clsx";
import { Download, Loader2 } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { BestSettings } from "@/components/Terminal/BestSettings";
import { isAllBots } from "@/lib/liveBook";
import { Bars, C } from "@/components/PnlDashboard/charts";
import { saveFile } from "@/lib/chartTable";
import { entryReasonShort } from "@/lib/entryReason";
import { smaApi, type RunSkips, type SkipMeasure, type SkipReason, type SkipRow, type SkipSplit } from "@/lib/smaApi";

/** One colour per reason, in the order of the list (the biggest first); the rest share the last one. */
const SLICE = [
  "rgb(var(--c-sky))", "rgb(var(--c-amber))", "rgb(var(--c-violet))", "rgb(var(--c-loss))", "rgb(var(--c-profit))",
  "#ec4899", "#14b8a6", "#f97316", "rgb(148 163 184)",
];
const MAX_SLICES = 8;
const PAGE = 100;
const GROUP_WORDS: Record<string, string> = { check: "An entry check said no", limit: "A limit stopped it", other: "Other" };

const pct = (v: number | null | undefined, sign = false) => (v == null ? "—" : `${sign && v > 0 ? "+" : ""}${v.toFixed(2)}%`);
const tone = (v: number | null | undefined) => (v == null ? "text-slate-400" : v > 0 ? "text-profit" : v < 0 ? "text-loss" : "text-slate-300");

/** The reason's own words without the label said twice ("VWAP: VWAP: …"). */
function plainDetail(label: string, detail: string): string {
  const cut = detail.toLowerCase().startsWith(`${label.toLowerCase()}:`) ? detail.slice(label.length + 1).trim() : detail;
  return cut.replace(/^[a-z-]+ check:\s*/i, "");
}

function Card({ title, children, right }: { title: ReactNode; children: ReactNode; right?: ReactNode }) {
  return (
    <section id="missed" className="space-y-3 rounded-xl border border-border bg-surface p-3 shadow-card sm:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-slate-100">{title}</h2>
        {right}
      </div>
      {children}
    </section>
  );
}

/** The same layout without the card frame (inside a dialog that has its own). */
function Bare({ title, children, right }: { title: ReactNode; children: ReactNode; right?: ReactNode }) {
  return (
    <div className="space-y-3">
      {right ? <div className="flex justify-end">{right}</div> : null}
      <span className="sr-only">{title}</span>
      {children}
    </div>
  );
}

function Tile({ label, value, sub, cls }: { label: string; value: ReactNode; sub?: ReactNode; cls?: string }) {
  return (
    <div className="rounded-lg border border-border bg-base/40 p-2.5">
      <div className="text-[11px] uppercase tracking-wide text-slate-400">{label}</div>
      <div className={clsx("mt-0.5 text-lg font-semibold tabular-nums", cls ?? "text-slate-100")}>{value}</div>
      {sub ? <div className="text-[11px] text-slate-400">{sub}</div> : null}
    </div>
  );
}

/** Horizontal bars: one row per reason; the solid part = misses where it was the only reason. */
function ReasonBars({ items, picked, onPick }: { items: (SkipReason & { color: string })[]; picked: string; onPick: (code: string) => void }) {
  const top = Math.max(1, ...items.map((i) => i.missed));
  return (
    <div className="space-y-1.5">
      {items.map((r) => (
        <button
          key={r.code}
          type="button"
          onClick={() => onPick(picked === r.code ? "" : r.code)}
          aria-pressed={picked === r.code}
          title={`${r.label}: part of ${r.missed} missed entries, the only reason on ${r.alone}. Click to list them.`}
          className={clsx(
            "grid w-full grid-cols-[minmax(110px,34%)_1fr_auto] items-center gap-2 rounded px-1 py-0.5 text-left text-xs hover:bg-slate-800/60",
            picked === r.code && "bg-slate-800/80"
          )}
        >
          <span className="truncate text-slate-200">{r.label}</span>
          <span className="relative block h-4 rounded bg-base">
            <span className="absolute inset-y-0 left-0 rounded opacity-40" style={{ width: `${(r.missed / top) * 100}%`, background: r.color }} />
            <span className="absolute inset-y-0 left-0 rounded" style={{ width: `${(r.alone / top) * 100}%`, background: r.color }} />
          </span>
          <span className="tabular-nums text-slate-300">
            {r.missed} <span className="text-slate-500">({r.share_pct.toFixed(0)}%)</span>
          </span>
        </button>
      ))}
    </div>
  );
}

/** A pie (donut) of the reasons' shares. A miss with two reasons counts in both, so the slices are shares of reasons. */
function Pie({ items, word = "reasons" }: { items: { label: string; value: number; color: string }[]; word?: string }) {
  const total = items.reduce((t, i) => t + i.value, 0);
  const size = 180;
  const r = 70;
  const cx = size / 2;
  let angle = -Math.PI / 2;
  const arcs = items.map((it) => {
    const span = total ? (it.value / total) * Math.PI * 2 : 0;
    const from = angle;
    angle += span;
    const to = angle;
    const big = span > Math.PI ? 1 : 0;
    const p = (a: number, rad: number) => `${cx + rad * Math.cos(a)} ${cx + rad * Math.sin(a)}`;
    // A single full slice cannot be drawn as one arc: draw it as a ring.
    const d = span >= Math.PI * 2 - 1e-6
      ? `M ${cx} ${cx - r} A ${r} ${r} 0 1 1 ${cx - 0.01} ${cx - r} L ${cx - 0.01} ${cx - 40} A 40 40 0 1 0 ${cx} ${cx - 40} Z`
      : `M ${p(from, r)} A ${r} ${r} 0 ${big} 1 ${p(to, r)} L ${p(to, 40)} A 40 40 0 ${big} 0 ${p(from, 40)} Z`;
    return { ...it, d, share: total ? (it.value / total) * 100 : 0 };
  });
  return (
    <div className="flex flex-wrap items-center gap-4">
      <svg width={size} height={size} role="img" aria-label={`Share of each ${word === "reasons" ? "reason" : "range"}`} className="shrink-0">
        {arcs.map((a) => (
          <path key={a.label} d={a.d} fill={a.color} stroke="rgb(var(--c-surface))" strokeWidth={1.5}>
            <title>{`${a.label}: ${a.value} (${a.share.toFixed(0)}%)`}</title>
          </path>
        ))}
        <text x={cx} y={cx - 2} textAnchor="middle" fill="currentColor" className="text-lg font-semibold text-slate-100">{total}</text>
        <text x={cx} y={cx + 14} textAnchor="middle" fill="currentColor" className="text-[10px] text-slate-400">{word}</text>
      </svg>
      <ul className="min-w-0 flex-1 space-y-1 text-xs">
        {arcs.map((a) => (
          <li key={a.label} className="flex items-center gap-2">
            <span className="h-2.5 w-3.5 shrink-0 rounded-sm" style={{ background: a.color }} aria-hidden />
            <span className="min-w-0 break-words text-slate-200">{a.label}</span>
            <span className="ml-auto tabular-nums text-slate-400">{a.value} · {a.share.toFixed(0)}%</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** "got 27% · needs ≥ 30%" under a reason in the list. */
function GotNeed({ m }: { m: SkipMeasure }) {
  return (
    <div className="text-[11px] text-slate-400">
      {m.name}: got <b className={m.got == null ? "text-loss" : "text-amber-300"}>{m.got_text}</b>
      {m.need_text ? <> · needs <b className="text-slate-200">{m.need_text}</b></> : null}
    </div>
  );
}

/** A round step near `raw` (1, 2, 2.5 or 5 × a power of ten). */
function niceStep(raw: number): number {
  if (!(raw > 0)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}

const fmtNum = (v: number) => (Math.abs(v) >= 1000 ? Math.round(v).toLocaleString("en-IN") : String(Number(v.toFixed(2))));
const RANGE_COLORS = ["#14b8a6", "rgb(var(--c-sky))", "rgb(var(--c-violet))", "rgb(var(--c-amber))", "#f97316", "#ec4899", "rgb(var(--c-profit))", "rgb(148 163 184)"];

/** One miss's reading: what the check got, whether it was the only reason, and the price move to the day's end the
 * trade's way had it been taken (skip_log.outcome, null when not known). */
type Reading = { got: number | null; alone: boolean; end: number | null };
type Tally = { value: number; alone: number; win: number; loss: number; aloneWin: number };
type Pair = { key: string; code: string; label: string; name: string; unit: string; need: number | null; needText: string; vals: Reading[] };
type Bucket = Tally & { label: string; color: string; edge?: number; none?: boolean };
type Plan = {
  kind: "min" | "wrong" | "plain";
  axis: string; // what the bars count along
  line: string; // the threshold line's words
  buckets: Bucket[];
  whatIf: { level: string; pass: number; alone: number; win: number; loss: number; aloneWin: number }[];
};

const MAX_BUCKETS = 10;

function tally(list: { alone: boolean; end: number | null }[]): Tally {
  return {
    value: list.length,
    alone: list.filter((v) => v.alone).length,
    win: list.filter((v) => v.end != null && v.end > 0).length,
    loss: list.filter((v) => v.end != null && v.end <= 0).length,
    aloneWin: list.filter((v) => v.alone && v.end != null && v.end > 0).length,
  };
}

function addUp(list: Tally[]): Omit<Tally, "value"> & { pass: number } {
  const sum = (k: keyof Tally) => list.reduce((t, x) => t + x[k], 0);
  return { pass: sum("value"), alone: sum("alone"), win: sum("win"), loss: sum("loss"), aloneWin: sum("aloneWin") };
}
/** A check whose passing side depends on buy / sell, worded for both when a chart holds both. */
const BOTH_WAYS: Record<string, string> = {
  vwap: "the trade's side of VWAP (above to buy, below to sell)",
  cvd: "the trade's way (rising to buy, falling to sell)",
  ema: "the trade's way (fast above slow to buy, below to sell)",
};
const NONE_COLOR = "rgb(148 163 184)";
const NEAR = "rgb(var(--c-amber))";
const FAR = "rgb(var(--c-sky))";

/** Two numbers in "40–70" / "0.05% to 1%" (a range the check wanted), else null. */
function rangeOf(text: string): [number, number] | null {
  const m = text.match(/(-?\d+(?:\.\d+)?)%?\s*(?:–|-|to)\s*(-?\d+(?:\.\d+)?)/);
  return m ? [Number(m[1]), Number(m[2])] : null;
}

/** How the misses of one check are put into ranges. "min" (needs at least a level, e.g. waiting orders ≥ 60%): ranges
 * counted down from the level (55–60, 50–55 …) with the level drawn as a line. "wrong" (VWAP, cumulative delta, EMA, a
 * range like RSI): how far each reading was on the wrong side, ranges counted up from 0 (where it would pass). */
function planFor(p: Pair): Plan {
  const got = p.vals.filter((v): v is Reading & { got: number } => v.got != null);
  const none = p.vals.filter((v) => v.got == null);
  const noneBucket: Bucket[] = none.length
    ? [{ label: "No reading", ...tally(none), color: NONE_COLOR, none: true }]
    : [];
  const u = p.unit;
  const fill = (n: number, i: number) => (i >= n - 2 ? NEAR : FAR);
  if (p.needText.startsWith("≥") && p.need != null && got.length) {
    const need = p.need;
    const low = Math.min(...got.map((v) => v.got));
    const step = niceStep((need - low) / 8 || need / 10 || 1);
    const count = Math.min(MAX_BUCKETS, Math.max(1, Math.ceil((need - low) / step - 1e-9)));
    const bs: Bucket[] = [];
    for (let k = count - 1; k >= 0; k--) {
      const hi = need - k * step;
      const lo = need - (k + 1) * step;
      const last = k === count - 1;
      const inIt = got.filter((v) => v.got < hi && (last ? true : v.got >= lo));
      bs.push({ label: last && low < lo ? `under ${fmtNum(hi)}${u}` : `${fmtNum(lo)}–${fmtNum(hi)}${u}`, ...tally(inIt), color: "", edge: lo });
    }
    bs.forEach((b, i) => (b.color = fill(bs.length, i)));
    const whatIf = [...bs].reverse().map((b, i, arr) => {
      const upto = arr.slice(0, i + 1);
      return { level: `≥ ${fmtNum(b.edge!)}${u}`, ...addUp(upto) };
    });
    return { kind: "min", axis: `${p.name} received`, line: `needs ${p.needText}`, buckets: [...noneBucket, ...bs], whatIf };
  }
  const range = rangeOf(p.needText);
  if ((p.need != null || range) && got.length) {
    const dist = got.map((v) => ({
      d: range ? (v.got < Math.min(...range) ? Math.min(...range) - v.got : Math.max(0, v.got - Math.max(...range))) : Math.abs(v.got - (p.need ?? 0)),
      alone: v.alone,
      end: v.end,
    }));
    const high = Math.max(...dist.map((x) => x.d));
    const step = niceStep(high / 8 || 1);
    const count = Math.min(MAX_BUCKETS, Math.max(1, Math.ceil(high / step + 1e-9)));
    const bs: Bucket[] = [];
    for (let k = 0; k < count; k++) {
      const lo = k * step;
      const hi = (k + 1) * step;
      const last = k === count - 1;
      const inIt = dist.filter((x) => x.d >= lo && (last ? true : x.d < hi));
      bs.push({ label: last && high > hi ? `${fmtNum(lo)}${u} or more` : `${fmtNum(lo)}–${fmtNum(hi)}${u}`, ...tally(inIt), color: k < 2 ? NEAR : FAR, edge: hi });
    }
    const whatIf = bs.map((b, i) => {
      const upto = bs.slice(0, i + 1);
      return { level: `within ${fmtNum(b.edge!)}${u}`, ...addUp(upto) };
    });
    const wanted = range ? `inside ${p.needText}` : p.needText;
    return { kind: "wrong", axis: `how far on the wrong side (${wanted} passes)`, line: `passes (${wanted})`, buckets: [...noneBucket, ...bs], whatIf };
  }
  const bs: Bucket[] = [];
  if (got.length) {
    const lo = Math.min(...got.map((v) => v.got));
    const hi = Math.max(...got.map((v) => v.got));
    const step = niceStep((hi - lo) / 6 || 1);
    const start = Math.floor(lo / step) * step;
    for (let a = start, i = 0; a <= hi && i < MAX_BUCKETS; a += step, i++) {
      const inIt = got.filter((v) => v.got >= a && v.got < a + step);
      if (inIt.length) bs.push({ label: `${fmtNum(a)}–${fmtNum(a + step)}${u}`, ...tally(inIt), color: FAR });
    }
  }
  return { kind: "plain", axis: `${p.name} received`, line: "", buckets: [...noneBucket, ...bs], whatIf: [] };
}

/** Bars with the threshold drawn as a dashed line: on the right for "needs at least", on the left (0 = passes) for
 * "how far on the wrong side". Solid = it was the only reason; faint = other reasons said no too. */
const WIN = "rgb(var(--c-profit))";
const LOSS = "rgb(var(--c-loss))";
const UNKNOWN = "rgb(148 163 184)";
type Split = "result" | "alone";

/** What "No reading" means for each kind of number. */
const NO_READING: Record<string, string> = {
  "Waiting share": "no Most active scan had read this stock in the 20 minutes before the signal (on a backtest: no scan was saved on this server at that time, or the stock was not in it), so the check had no number and said no",
  "Executed share": "too little volume traded in the window to tell buyers from sellers, so the check said no",
  ADX: "ADX was not formed yet (too few candles)",
  "Price vs VWAP": "VWAP was not known yet",
};

function RangeBars({ plan, split }: { plan: Plan; split: Split }) {
  const bars = plan.buckets;
  const W = 560;
  const H = 210;
  const padL = 30;
  const padR = plan.kind === "min" ? 70 : 14;
  const padT = 18;
  const padB = 46;
  const left = plan.kind === "wrong" ? padL + 56 : padL;
  const top = Math.max(1, ...bars.map((b) => b.value));
  const slot = (W - left - padR) / Math.max(1, bars.length);
  const bw = Math.min(56, slot * 0.72);
  const y = (v: number) => padT + (H - padT - padB) * (1 - v / top);
  const real = bars.filter((b) => !b.none);
  const firstReal = bars.findIndex((b) => !b.none);
  const lineX = plan.kind === "min" ? left + slot * bars.length + 4 : plan.kind === "wrong" ? left + slot * firstReal - 4 : null;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label={`Misses by ${plan.axis}`}>
      <line x1={padL} x2={W - 4} y1={H - padB} y2={H - padB} stroke="rgb(var(--c-border))" />
      {[0, 0.5, 1].map((f) => (
        <text key={f} x={padL - 4} y={y(top * f) + 3} textAnchor="end" fill="currentColor" className="text-slate-500 text-[9px]">{Math.round(top * f)}</text>
      ))}
      {bars.map((b, i) => {
        const x = left + slot * i + (slot - bw) / 2;
        return (
          <g key={b.label}>
            {split === "alone" ? (
              <>
                <rect x={x} y={y(b.value)} width={bw} height={H - padB - y(b.value)} fill={b.color} opacity={0.35} rx={2} />
                <rect x={x} y={y(b.alone)} width={bw} height={H - padB - y(b.alone)} fill={b.color} rx={2} />
              </>
            ) : (
              <>
                {/* Stacked from the axis up: would have made money, would have lost, move not known. */}
                <rect x={x} y={y(b.value)} width={bw} height={H - padB - y(b.value)} fill={UNKNOWN} opacity={0.35} rx={2} />
                <rect x={x} y={y(b.win + b.loss)} width={bw} height={H - padB - y(b.win + b.loss)} fill={LOSS} opacity={0.8} rx={2} />
                <rect x={x} y={y(b.win)} width={bw} height={H - padB - y(b.win)} fill={WIN} rx={2} />
                {b.win ? (
                  <text x={x + bw / 2} y={H - padB - 4} textAnchor="middle" fill="white" className="text-[9px] font-semibold">{b.win}</text>
                ) : null}
              </>
            )}
            <text x={x + bw / 2} y={y(b.value) - 4} textAnchor="middle" fill="currentColor" className="text-slate-100 text-[10px] font-semibold">{b.value}</text>
            <text x={x + bw / 2} y={H - padB + 13} textAnchor="middle" fill="currentColor" className="text-slate-400 text-[9px]">{b.label}</text>
            <title>{`${b.label}: ${b.value} misses · ${b.win} would have made money, ${b.loss} would have lost, ${b.value - b.win - b.loss} not known · ${b.alone} with no other reason (${b.aloneWin} of them would have made money)`}</title>
          </g>
        );
      })}
      {lineX != null && real.length ? (
        <g>
          <line x1={lineX} x2={lineX} y1={padT - 8} y2={H - padB + 4} stroke="rgb(var(--c-loss))" strokeWidth={2} strokeDasharray="5 3" />
          <text x={plan.kind === "min" ? lineX + 4 : lineX - 4} y={padT} textAnchor={plan.kind === "min" ? "start" : "end"} fill="currentColor" className="text-loss text-[10px] font-semibold">
            {plan.kind === "min" ? "threshold" : "passes"}
          </text>
          <text x={plan.kind === "min" ? lineX + 4 : lineX - 4} y={padT + 12} textAnchor={plan.kind === "min" ? "start" : "end"} fill="currentColor" className="text-slate-400 text-[9px]">
            {plan.kind === "min" ? plan.line.replace("needs ", "") : "at 0"}
          </text>
        </g>
      ) : null}
      <text x={(left + W - padR) / 2} y={H - 8} textAnchor="middle" fill="currentColor" className="text-slate-400 text-[10px]">{plan.axis}</text>
    </svg>
  );
}

function CheckRanges({ pair }: { pair: Pair }) {
  const plan = planFor(pair);
  const [split, setSplit] = useState<Split>("result");
  const known = pair.vals.filter((v) => v.end != null);
  const wins = known.filter((v) => (v.end ?? 0) > 0).length;
  const pctOf = (a: number, b: number) => (b ? `${Math.round((a / b) * 100)}%` : "—");
  const missing = pair.vals.filter((v) => v.got == null).length;
  const got = pair.vals.length - missing;
  return (
    <div className="space-y-2 rounded-lg border border-border p-3">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h4 className="text-xs font-semibold text-slate-100">{pair.label}{pair.name !== pair.label ? ` · ${pair.name}` : ""}</h4>
        <span className="text-[11px] text-slate-400">{pair.vals.length} misses · needed <b className="text-slate-200">{pair.needText || "—"}</b></span>
      </div>
      {missing && got ? (
        <p className="text-[11px] text-slate-400">
          <b className="text-slate-300">No reading</b> ({missing}): {NO_READING[pair.name] ?? "the check had no number to judge at that minute, so it said no"}. Lowering the level does not help these.
        </p>
      ) : null}
      {missing && !got ? (
        <p className="text-[11px] text-amber-300">
          No number was received on any of these misses, so the check said no every time. For waiting orders that means no Most active scan was saved for those days on this server: this check can never pass in this backtest, whatever the level.
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2 text-[11px]">
        <span className="text-slate-400">Split each bar by <NewTag id="run-missed-profit" /></span>
        {(["result", "alone"] as const).map((k) => (
          <button
            key={k}
            type="button"
            onClick={() => setSplit(k)}
            aria-pressed={split === k}
            className={clsx("rounded border px-2 py-0.5", split === k ? "border-accentSky text-accentSky" : "border-border text-slate-300")}
          >
            {k === "result" ? "Would it have made money?" : "Was it the only reason?"}
          </button>
        ))}
        {split === "result" ? (
          <span className="flex flex-wrap items-center gap-2 text-slate-400">
            <span className="inline-flex items-center gap-1"><span className="h-2.5 w-3 rounded-sm" style={{ background: WIN }} /> made money</span>
            <span className="inline-flex items-center gap-1"><span className="h-2.5 w-3 rounded-sm" style={{ background: LOSS, opacity: 0.8 }} /> lost</span>
            <span className="inline-flex items-center gap-1"><span className="h-2.5 w-3 rounded-sm" style={{ background: UNKNOWN, opacity: 0.35 }} /> not known</span>
            <span>· overall {wins} of {known.length} ({pctOf(wins, known.length)}) would have made money</span>
          </span>
        ) : (
          <span className="text-slate-400">solid = no other reason said no · faint = other reasons said no too</span>
        )}
      </div>
      <div className="grid gap-3 xl:grid-cols-[3fr_2fr]">
        <RangeBars plan={plan} split={split} />
        <Pie items={plan.buckets.filter((b) => b.value).map((b, i) => ({ label: b.label, value: b.value, color: b.none ? NONE_COLOR : RANGE_COLORS[i % (RANGE_COLORS.length - 1)] }))} word="misses" />
      </div>
      {plan.whatIf.length ? (
        <details open className="text-xs">
          <summary className="cursor-pointer text-slate-300">
            {plan.kind === "min" ? "If you lower the level" : "How close they came"}
          </summary>
          <table className="mt-1 w-full max-w-3xl text-xs">
            <thead className="text-left text-slate-400">
              <tr className="[&>th]:px-2 [&>th]:py-1">
                <th>{plan.kind === "min" ? "Level" : "Reading on the wrong side"}</th>
                <th className="text-right">Would pass this check</th>
                <th className="text-right" title="Of those with a known move: the price went the trade's way by the day's end">…would have made money</th>
                <th className="text-right" title="Of those, the misses where this check was the only reason: they would have become trades">…and no other reason said no</th>
                <th className="text-right" title="Of the misses no other reason refused: how many would have made money by the day's end">…of those, made money</th>
              </tr>
            </thead>
            <tbody>
              {plan.whatIf.map((w) => (
                <tr key={w.level} className="border-t border-border/60 [&>td]:px-2 [&>td]:py-1">
                  <td className="text-slate-200">{w.level}</td>
                  <td className="text-right tabular-nums">{w.pass}</td>
                  <td className="text-right tabular-nums">
                    <span className="text-profit">{w.win}</span>
                    <span className="text-slate-500"> of {w.win + w.loss} ({pctOf(w.win, w.win + w.loss)})</span>
                  </td>
                  <td className="text-right font-semibold tabular-nums text-slate-100">{w.alone}</td>
                  <td className="text-right tabular-nums text-profit">{w.aloneWin}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-1 text-[11px] text-slate-500">
            "Made money" = the price ended the day the trade's way from the price at the miss, before charges and with no stop or other exit: a hint of what the trade could have done, not a backtest.
          </p>
        </details>
      ) : null}
    </div>
  );
}

/** What each check received across its misses, one chart per check (owner's request: ranges up to the threshold, the
 * threshold drawn, for the waiting orders, VWAP, cumulative delta and the rest). Display only. */
function ReceivedRanges({ rows, reasons, picked }: { rows: SkipRow[]; reasons: (SkipReason & { color: string })[]; picked: string }) {
  const pairs = useMemo(() => {
    const box = new Map<string, Pair>();
    for (const r of rows)
      for (const x of r.reasons)
        for (const m of x.measures ?? []) {
          const key = `${x.code}|${m.name}`;
          let b = box.get(key);
          if (!b) {
            b = { key, code: x.code, label: x.label, name: m.name, unit: m.unit, need: m.need, needText: m.need_text, vals: [] };
            box.set(key, b);
          }
          b.vals.push({ got: m.got, alone: r.reasons.length === 1, end: r.after?.end_pct ?? null });
          if (m.need_text && b.needText !== m.need_text && !b.needText.startsWith("≥")) b.needText = BOTH_WAYS[x.code] ?? "the trade's way";
        }
    const order = new Map(reasons.map((r, i) => [r.code, i]));
    return [...box.values()].sort((a, b) => (order.get(a.code) ?? 99) - (order.get(b.code) ?? 99));
  }, [rows, reasons]);
  const shown = picked ? pairs.filter((p) => p.code === picked) : pairs;
  if (!shown.length) return null;
  return (
    <div className="space-y-3">
      <h3 className="text-xs font-semibold text-slate-200">
        What each check received <NewTag id="run-missed-got-need" />
      </h3>
      <p className="text-[11px] text-slate-400">
        One chart per check. A check that needs at least a level (waiting / executed orders, density, ADX, volume) counts the misses in ranges up to its threshold, drawn as the red dashed line. VWAP, cumulative delta, EMA and range checks (RSI, SMA gap) count how far each reading was on the wrong side, from 0 (where it would pass). Amber = closest to passing. {picked ? "Showing the reason picked above; click it again to see every check." : "Click a reason above to see only its chart."}
      </p>
      {shown.map((p) => (
        <CheckRanges key={p.key} pair={p} />
      ))}
    </div>
  );
}

function SplitTable({ title, rows, name }: { title: string; rows: SkipSplit[]; name: string }) {
  if (!rows.length) return null;
  return (
    <details className="rounded-lg border border-border">
      <summary className="cursor-pointer px-3 py-2 text-xs font-semibold text-slate-200">{title} ({rows.length})</summary>
      <div className="max-h-80 overflow-auto">
        <table className="w-full text-xs">
          <thead className="sticky top-0 bg-surface text-left text-slate-400">
            <tr className="[&>th]:px-2 [&>th]:py-1.5">
              <th>{name}</th>
              <th className="text-right">Missed</th>
              <th className="text-right">Never taken</th>
              <th className="text-right">Entered later</th>
              <th>Main reason</th>
              <th className="text-right">Went its way</th>
              <th className="text-right">Avg move to day end</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.name} className="border-t border-border/60 [&>td]:px-2 [&>td]:py-1">
                <td className="font-semibold text-slate-100">{r.name}</td>
                <td className="text-right tabular-nums">{r.missed}</td>
                <td className="text-right tabular-nums">{r.never}</td>
                <td className="text-right tabular-nums">{r.later}</td>
                <td className="text-slate-300">{r.top_reason ?? "—"}</td>
                <td className="text-right tabular-nums">{r.paid_pct == null ? "—" : `${r.paid_pct.toFixed(0)}%`}</td>
                <td className={clsx("text-right tabular-nums", tone(r.avg_end_pct))}>{pct(r.avg_end_pct, true)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

export function MissedEntries({ runId }: { runId: number }) {
  const [data, setData] = useState<RunSkips | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setData(null);
    setError(null);
    smaApi
      .replayRunSkips(runId)
      .then((d) => alive && setData(d))
      .catch((e: unknown) => alive && setError(e instanceof Error ? e.message : "Could not read the missed entries"));
    return () => {
      alive = false;
    };
  }, [runId]);

  const title = (
    <>
      Missed entries: trades the bot did not take, and why <NewTag id="run-missed-entries" />
    </>
  );
  if (error) return <Card title={title}><p className="text-xs text-loss">{error}</p></Card>;
  if (!data)
    return (
      <Card title={title}>
        <p className="flex items-center gap-2 text-xs text-slate-400"><Loader2 size={13} className="animate-spin" /> Reading…</p>
      </Card>
    );
  return (
    <>
      {isAllBots(runId) ? null : <BestSettings runId={runId} />}
      <MissedView data={data} title={title} csvName={`run-${runId}-missed-entries.csv`} />
    </>
  );
}

/** The missed entries of a backtest run or of a live desk's day, as tiles, charts, tables and the list. */
export function MissedView({ data, title, csvName, framed = true }: { data: RunSkips; title: ReactNode; csvName: string; framed?: boolean }) {
  const [reason, setReason] = useState("");
  const [show, setShow] = useState<"ALL" | "NEVER" | "LATER">("ALL");
  const [query, setQuery] = useState("");
  const [shown, setShown] = useState(PAGE);
  const Frame = framed ? Card : Bare;

  const reasons = useMemo(
    () => (data?.reasons ?? []).map((r, i) => ({ ...r, color: SLICE[Math.min(i, SLICE.length - 1)] })),
    [data]
  );
  const slices = useMemo(() => {
    const head = reasons.slice(0, MAX_SLICES).map((r) => ({ label: r.label, value: r.missed, color: r.color }));
    const rest = reasons.slice(MAX_SLICES).reduce((t, r) => t + r.missed, 0);
    return rest ? [...head, { label: "All other reasons", value: rest, color: SLICE[SLICE.length - 1] }] : head;
  }, [reasons]);
  const rows = useMemo(() => {
    const q = query.trim().toUpperCase();
    return (data?.rows ?? []).filter(
      (r) =>
        (!reason || r.codes.includes(reason)) &&
        (show === "ALL" || (show === "NEVER" ? !r.entered_ts : !!r.entered_ts)) &&
        (!q || r.symbol.includes(q))
    );
  }, [data, reason, show, query]);
  useEffect(() => setShown(PAGE), [reason, show, query]);

  const csv = () => {
    const head = ["day", "time", "stock", "side", "asked_by", "price", "reasons", "details", "tries", "last_try", "entered_later_at", "move_to_day_end_pct", "best_pct", "worst_pct", "received", "needed"];
    const cell = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const lines = rows.map((r: SkipRow) =>
      [r.day, r.at, r.symbol, r.side === "LONG" ? "BUY" : "SELL", r.why, r.price, r.reasons.map((x) => x.label).join(" + "),
        r.reasons.map((x) => x.detail).join(" | "), r.asks, r.last_at, r.entered_at ?? "", r.after?.end_pct ?? "", r.after?.best_pct ?? "", r.after?.worst_pct ?? "",
        r.reasons.flatMap((x) => (x.measures ?? []).map((m) => `${m.name} ${m.got_text}`)).join(" | "),
        r.reasons.flatMap((x) => (x.measures ?? []).map((m) => `${m.name} ${m.need_text}`)).join(" | ")].map(cell).join(",")
    );
    saveFile(csvName, [head.join(","), ...lines].join("\n"), "text/csv");
  };

  const t = data.total;
  if (!t.missed)
    return (
      <Frame title={title}>
        <p className="text-xs text-slate-300">{data.answer[0]}</p>
      </Frame>
    );
  const select = "min-h-8 rounded-md border border-slate-700 bg-black/30 px-2 text-xs text-slate-100";
  return (
    <Frame
      title={title}
      right={
        <button type="button" onClick={csv} className="inline-flex items-center gap-1 text-xs text-accentSky">
          <Download size={13} /> CSV
        </button>
      }
    >
      <ul className="max-w-5xl list-disc space-y-1 pl-5 text-xs text-slate-300">
        {data.answer.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Tile label="Times asked to enter" value={t.missed + t.trades} sub="trades + missed entries" />
        <Tile label="Became trades" value={t.trades} cls="text-profit" />
        <Tile label="Refused, entered later" value={t.later} sub="a delay, not a lost trade" cls="text-amber-300" />
        <Tile label="Never taken" value={t.never} sub={t.paid_pct == null ? undefined : `${t.paid_pct.toFixed(0)}% of all misses went the trade's way`} cls="text-loss" />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div>
          <h3 className="mb-2 text-xs font-semibold text-slate-200">By reason (bar chart)</h3>
          <ReasonBars items={reasons} picked={reason} onPick={setReason} />
          <p className="mt-2 text-[11px] text-slate-400">
            Solid = it was the only reason (loosen that one check and those trades go through). Faint = other reasons said no too. A miss with two reasons is counted in both bars. Click a bar to list its misses below.
          </p>
        </div>
        <div>
          <h3 className="mb-2 text-xs font-semibold text-slate-200">Share of each reason (pie chart)</h3>
          <Pie items={slices} />
          <div className="mt-3 flex flex-wrap gap-2 text-[11px] text-slate-400">
            {data.groups.map((g) => (
              <span key={g.name} className="rounded border border-border px-2 py-0.5">
                {GROUP_WORDS[g.name] ?? g.name}: <b className="text-slate-200">{g.missed}</b>
              </span>
            ))}
          </div>
        </div>
      </div>
      <div className="overflow-auto rounded-lg border border-border">
        <table className="w-full text-xs">
          <thead className="bg-surface text-left text-slate-400">
            <tr className="[&>th]:px-2 [&>th]:py-1.5">
              <th>Reason</th>
              <th className="text-right" title="Missed entries this reason was part of">Missed</th>
              <th className="text-right" title="Misses where it was the only reason">Only reason</th>
              <th className="text-right" title="Only-reason misses that were never taken that day: loosening this check alone would have let these trade">Only reason, never taken</th>
              <th className="text-right">Entered later</th>
              <th className="text-right" title="Of the misses with a known later price: how often the price ended the day the trade's way">Went its way</th>
              <th className="text-right" title="Average price move from the miss to the end of that day, signed the trade's way, before charges, no stop">Avg move to day end</th>
              <th className="text-right" title="Average of the best move the trade's way after the miss">Avg best move</th>
            </tr>
          </thead>
          <tbody>
            {reasons.map((r) => (
              <tr key={r.code} className={clsx("border-t border-border/60 [&>td]:px-2 [&>td]:py-1", reason === r.code && "bg-slate-800/60")}>
                <td>
                  <button type="button" onClick={() => setReason(reason === r.code ? "" : r.code)} className="inline-flex items-center gap-2 text-left text-slate-100 hover:underline">
                    <span className="h-2.5 w-2.5 shrink-0 rounded-sm" style={{ background: r.color }} aria-hidden />
                    {r.label}
                  </button>
                </td>
                <td className="text-right tabular-nums">{r.missed}</td>
                <td className="text-right tabular-nums">{r.alone}</td>
                <td className="text-right font-semibold tabular-nums text-slate-100">{r.alone_never}</td>
                <td className="text-right tabular-nums">{r.later}</td>
                <td className="text-right tabular-nums">{r.paid_pct == null ? "—" : `${r.paid_pct.toFixed(0)}% of ${r.measured}`}</td>
                <td className={clsx("text-right tabular-nums", tone(r.avg_end_pct))}>{pct(r.avg_end_pct, true)}</td>
                <td className="text-right tabular-nums">{pct(r.avg_best_pct, true)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ReceivedRanges rows={rows} reasons={reasons} picked={reason} />
      <div className="grid gap-4 lg:grid-cols-2">
        <div>
          <h3 className="mb-1 text-xs font-semibold text-slate-200">By time of day (half hours)</h3>
          <Bars items={data.hours.map((h) => ({ key: h.name, value: h.missed }))} color={C.avg} height={170} />
        </div>
        <div>
          <h3 className="mb-1 text-xs font-semibold text-slate-200">Stocks with the most misses</h3>
          <Bars items={data.stocks.slice(0, 15).map((s) => ({ key: s.name, value: s.missed }))} color={C.close} height={170} />
        </div>
      </div>
      <SplitTable title="By stock" rows={data.stocks} name="Stock" />
      <SplitTable title="By day" rows={data.days} name="Day" />

      <div className="flex flex-wrap items-end gap-3 border-t border-border pt-3 text-xs">
        <label className="flex flex-col gap-1 text-slate-400">
          Reason
          <select className={select} value={reason} onChange={(e) => setReason(e.target.value)}>
            <option value="">All reasons</option>
            {reasons.map((r) => (
              <option key={r.code} value={r.code}>
                {r.label} ({r.missed})
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-slate-400">
          Show
          <select className={select} value={show} onChange={(e) => setShow(e.target.value as typeof show)}>
            <option value="ALL">All missed entries</option>
            <option value="NEVER">Never taken</option>
            <option value="LATER">Entered later</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-slate-400">
          Stock
          <input className={select} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Symbol" />
        </label>
        <span className="pb-1.5 text-slate-400">{rows.length} of {data.rows.length}</span>
      </div>
      <div className="max-h-[32rem] overflow-auto rounded-lg border border-border">
        <table className="w-full text-xs">
          <thead className="sticky top-0 bg-surface text-left text-slate-400">
            <tr className="[&>th]:px-2 [&>th]:py-1.5">
              <th>Day</th>
              <th>Time</th>
              <th>Stock</th>
              <th>Side</th>
              <th>Asked by</th>
              <th className="text-right">Price</th>
              <th>Why not</th>
              <th className="text-right" title="How many candles in a row it was asked and refused for the same reasons">Tries</th>
              <th>What happened</th>
              <th className="text-right" title="Price move from the miss to the end of that day, signed the trade's way">To day end</th>
              <th className="text-right">Best / worst</th>
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, shown).map((r) => (
              <tr key={`${r.day}-${r.ts}-${r.symbol}-${r.side}`} className="border-t border-border/60 align-top [&>td]:px-2 [&>td]:py-1">
                <td className="whitespace-nowrap text-slate-400">{r.day.slice(5)}</td>
                <td className="whitespace-nowrap tabular-nums">{r.at}</td>
                <td className="font-semibold text-slate-100">{r.symbol}</td>
                <td className={r.side === "LONG" ? "text-profit" : "text-loss"}>{r.side === "LONG" ? "Buy" : "Sell"}</td>
                <td className="whitespace-nowrap text-slate-300">{entryReasonShort(r.why) ?? r.why}</td>
                <td className="text-right tabular-nums">{r.price?.toFixed(2) ?? "—"}</td>
                <td className="min-w-[16rem] text-slate-300">
                  {r.reasons.map((x) => (
                    <div key={x.code}>
                      <b className="text-slate-100">{x.label}:</b> {plainDetail(x.label, x.detail)}
                      {(x.measures ?? []).map((m) => (
                        <GotNeed key={m.name} m={m} />
                      ))}
                    </div>
                  ))}
                </td>
                <td className="text-right tabular-nums">{r.asks}{r.asks > 1 && r.last_at ? <span className="text-slate-500"> (to {r.last_at})</span> : null}</td>
                <td className="whitespace-nowrap">
                  {r.entered_at ? <span className="text-amber-300">entered at {r.entered_at}</span> : <span className="text-loss">never taken</span>}
                  {r.closed ? <span className="text-slate-500"> · closed the open trade</span> : null}
                </td>
                <td className={clsx("text-right tabular-nums", tone(r.after?.end_pct))}>{pct(r.after?.end_pct, true)}</td>
                <td className="whitespace-nowrap text-right tabular-nums text-slate-400">
                  {r.after ? `${pct(r.after.best_pct, true)} / ${pct(r.after.worst_pct, true)}` : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > shown ? (
        <button type="button" onClick={() => setShown((n) => n + PAGE)} className="text-xs text-accentSky">
          Show {Math.min(PAGE, rows.length - shown)} more
        </button>
      ) : null}
    </Frame>
  );
}
