"use client";

/**
 * Compare page: the stock-wise P&L of a day (or a week) picked on one of the line / bar charts above it. One row per
 * stock, one bar per run in that run's colour, gains to the right of ₹0 and losses to the left. Display only: the
 * numbers are the comparison's own (`day_stock_pnl`, on the common ground).
 */
import clsx from "clsx";
import { useMemo, useState } from "react";
import { C, money, short, ticks, useWidth } from "@/components/PnlDashboard/charts";
import { NewTag } from "@/components/ui/NewTag";
import { runName } from "@/lib/liveBook";
import type { BacktestCompare as Compare } from "@/lib/smaApi";

const MAX_RUNS = 8;
const colorOf = (i: number) => `var(--s${(i % MAX_RUNS) + 1})`;
type Side = 0 | 1;
type Sort = "total" | "best" | "worst" | "name";

/** What was picked on a chart: the days it covers and how to name it. */
export type DayPick = { days: string[]; label: string };

export function DayStockBars({ data, pick, onClose, basis }: {
  data: Compare;
  pick: DayPick;
  onClose: () => void;
  /** The page's basis picks the starting side (before / after charges). */
  basis: "gross" | "net";
}) {
  const [side, setSide] = useState<Side>(basis === "net" ? 1 : 0);
  const [sort, setSort] = useState<Sort>("total");
  const [only, setOnly] = useState<"all" | "up" | "down">("all");
  const [ref, w] = useWidth<HTMLDivElement>();
  const src = data.day_stock_pnl;
  const rows = useMemo(() => {
    if (!src) return [];
    const by = new Map<string, Map<number, number>>();
    for (const d of pick.days) {
      for (const [sym, cells] of Object.entries(src[d] ?? {})) {
        const m = by.get(sym) ?? new Map<number, number>();
        for (const [rid, pair] of Object.entries(cells)) m.set(Number(rid), (m.get(Number(rid)) ?? 0) + (pair?.[side] ?? 0));
        by.set(sym, m);
      }
    }
    const out = [...by.entries()].map(([symbol, m]) => {
      const vals = data.runs.map((r) => (m.has(r.id) ? m.get(r.id)! : null));
      const known = vals.filter((v): v is number => v != null);
      const total = known.reduce((a, v) => a + v, 0);
      return { symbol, vals, total, best: known.length ? Math.max(...known) : 0, worst: known.length ? Math.min(...known) : 0 };
    });
    const kept = out.filter((r) => (only === "up" ? r.total > 0 : only === "down" ? r.total < 0 : true));
    kept.sort((a, b) =>
      sort === "name" ? a.symbol.localeCompare(b.symbol) : sort === "best" ? b.best - a.best : sort === "worst" ? a.worst - b.worst : b.total - a.total,
    );
    return kept;
  }, [src, pick.days, side, sort, only, data.runs]);

  const totals = data.runs.map((r, i) => {
    let sum = 0;
    let any = false;
    for (const d of pick.days) {
      for (const cells of Object.values(src?.[d] ?? {})) {
        const pair = cells[String(r.id)];
        if (pair) {
          sum += pair[side];
          any = true;
        }
      }
    }
    return { run: r, i, sum, any };
  });

  if (!src) {
    return <p className="text-sm text-slate-400">This server does not send the stock-wise P&amp;L per day yet.</p>;
  }
  const nRuns = data.runs.length;
  const bar = nRuns > 4 ? 6 : 9;
  const rowH = nRuns * (bar + 1) + 8;
  const pad = { l: 104, r: 64, t: 22 };
  const all = rows.flatMap((r) => r.vals).filter((v): v is number => v != null);
  const ys = ticks(Math.min(0, ...all), Math.max(0, ...all));
  const lo = ys[0];
  const hi = ys[ys.length - 1];
  const iw = Math.max(10, w - pad.l - pad.r);
  const px = (v: number) => pad.l + ((v - lo) / (hi - lo || 1)) * iw;
  const height = pad.t + rows.length * rowH + 6;

  return (
    <div className="mt-3 rounded-lg border border-sky-500/30 bg-sky-500/5 p-3">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <NewTag id="cmp-day-stocks" />
        <h3 className="text-sm font-semibold text-slate-100">Stock-wise P&amp;L · {pick.label}</h3>
        <div className="ml-auto flex flex-wrap items-center gap-2 text-xs">
          <Pills value={side} onChange={setSide} label="Charges" options={[[0, "Before charges"], [1, "After charges"]]} />
          <Pills value={only} onChange={setOnly} label="Show" options={[["all", "All stocks"], ["up", "Made money"], ["down", "Lost money"]]} />
          <label className="inline-flex items-center gap-1 text-slate-300">
            Sort
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as Sort)}
              className="rounded border border-white/10 bg-slate-900 px-1.5 py-1 text-xs text-slate-200"
            >
              <option value="total">All runs added</option>
              <option value="best">Best run</option>
              <option value="worst">Worst run</option>
              <option value="name">Name</option>
            </select>
          </label>
          <button type="button" onClick={onClose} className="rounded border border-white/10 px-2 py-1 text-slate-300 hover:text-slate-100">
            Close
          </button>
        </div>
      </div>
      <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-300">
        {totals.map((t) => (
          <span key={t.run.id} className="inline-flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-sm" style={{ background: colorOf(t.i) }} />
            {runName(t.run.id)}:
            <span className={clsx("font-mono tabular-nums", t.sum > 0 ? "text-emerald-400" : t.sum < 0 ? "text-rose-400" : "")}>
              {t.any ? money(t.sum) : "no trade"}
            </span>
          </span>
        ))}
      </div>
      {rows.length ? (
        <div ref={ref} className="w-full min-w-0">
          <svg width={w} height={height} role="img" aria-label={`Each stock's P&L on ${pick.label}, one bar per run`} className="block select-none">
            {ys.map((v) => (
              <g key={v}>
                <line x1={px(v)} x2={px(v)} y1={pad.t - 4} y2={height - 4} stroke={C.grid} strokeWidth={v === 0 ? 1.5 : 1} />
                <text x={px(v)} y={12} textAnchor="middle" fontSize="11" fill={C.axis}>
                  {short(v)}
                </text>
              </g>
            ))}
            {rows.map((r, k) => {
              const y0 = pad.t + k * rowH + 4;
              return (
                <g key={r.symbol}>
                  <title>
                    {`${r.symbol}\n${data.runs.map((run, i) => `${runName(run.id)}: ${r.vals[i] == null ? "not traded" : money(r.vals[i]!)}`).join("\n")}`}
                  </title>
                  {k % 2 ? <rect x={0} y={y0 - 4} width={w} height={rowH} fill="rgb(var(--c-sky) / 0.04)" /> : null}
                  <text x={pad.l - 8} y={y0 + (rowH - 8) / 2 + 4} textAnchor="end" fontSize="11" fill="rgb(var(--c-body-text))">
                    {r.symbol}
                  </text>
                  {r.vals.map((v, i) => {
                    if (v == null) return null;
                    const a = px(Math.min(0, v));
                    const b = px(Math.max(0, v));
                    const y = y0 + i * (bar + 1);
                    return <rect key={i} x={a} y={y} width={Math.max(1, b - a)} height={bar} fill={colorOf(i)} fillOpacity={0.9} />;
                  })}
                  <text
                    x={w - pad.r + 6}
                    y={y0 + (rowH - 8) / 2 + 4}
                    fontSize="11"
                    className="font-mono"
                    fill={r.total > 0 ? "rgb(52 211 153)" : r.total < 0 ? "rgb(251 113 133)" : C.axis}
                  >
                    {short(r.total)}
                  </text>
                </g>
              );
            })}
          </svg>
          <p className="mt-1 text-[11px] text-slate-500">
            One bar per run (its colour), gains right of ₹0 and losses left. The number on the right is all the runs added.
            Hover a stock for each run&apos;s figure.
          </p>
        </div>
      ) : (
        <p className="text-sm text-slate-400">No stock traded {only === "all" ? "" : "that way "}on {pick.label}.</p>
      )}
    </div>
  );
}

function Pills<T extends string | number>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="inline-flex overflow-hidden rounded-md border border-white/10">
      {options.map(([v, text]) => (
        <button
          key={String(v)}
          type="button"
          aria-pressed={value === v}
          onClick={() => onChange(v)}
          className={clsx("px-2 py-1", value === v ? "bg-sky-500/20 text-slate-100" : "text-slate-400 hover:text-slate-200")}
        >
          {text}
        </button>
      ))}
    </div>
  );
}
