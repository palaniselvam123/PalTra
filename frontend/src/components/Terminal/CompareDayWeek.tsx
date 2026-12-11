"use client";

/**
 * Compare page: each run's P&L day by day or week by week, as lines (one per run) or stacked bars (the runs stacked in
 * each day / week, gains up and losses down), before charges, after charges or both. Display only: the numbers are
 * the comparison's own (`day_pnl`, on the common ground), worked into weeks in the browser.
 */
import clsx from "clsx";
import { useMemo, useState, type ReactNode } from "react";
import { C, money, short, ticks, Tip, useWidth } from "@/components/PnlDashboard/charts";
import { NewTag } from "@/components/ui/NewTag";
import { runName } from "@/lib/liveBook";
import type { BacktestCompare as Compare } from "@/lib/smaApi";
import { DayStockBars } from "./CompareDayStocks";

type Run = Compare["runs"][number];
type Period = "day" | "week";
type Kind = "line" | "bars";
type Show = "gross" | "net" | "both";
type Pair = [number, number];

const MAX_RUNS = 8;
const colorOf = (i: number) => `var(--s${(i % MAX_RUNS) + 1})`;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** The Monday of a day's week (ISO weeks), as YYYY-MM-DD. */
export function weekOf(iso: string): string {
  const d = new Date(`${iso}T00:00:00Z`);
  const back = (d.getUTCDay() + 6) % 7;
  d.setUTCDate(d.getUTCDate() - back);
  return d.toISOString().slice(0, 10);
}

function label(iso: string, period: Period): string {
  const d = new Date(`${iso}T00:00:00Z`);
  const s = `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`;
  return period === "week" ? `Wk ${s}` : s;
}

/** Each run's [before, after] charges per bucket (day or week); null = the run played no day in it. */
export function buckets(
  days: string[],
  runs: Record<string, (Pair | null)[]>,
  ids: number[],
  period: Period,
): { keys: string[]; values: Map<number, (Pair | null)[]>; daysIn: number[] } {
  const keys: string[] = [];
  const at = new Map<string, number>();
  const daysIn: number[] = [];
  const pos = days.map((d) => {
    const k = period === "week" ? weekOf(d) : d;
    if (!at.has(k)) {
      at.set(k, keys.length);
      keys.push(k);
      daysIn.push(0);
    }
    const i = at.get(k)!;
    daysIn[i] += 1;
    return i;
  });
  const values = new Map<number, (Pair | null)[]>();
  for (const id of ids) {
    const raw = runs[String(id)] ?? [];
    const out: (Pair | null)[] = keys.map(() => null);
    raw.forEach((v, k) => {
      if (!v) return;
      const i = pos[k];
      const cur = out[i] ?? [0, 0];
      out[i] = [cur[0] + v[0], cur[1] + v[1]];
    });
    values.set(id, out);
  }
  return { keys, values, daysIn };
}

function Pills<T extends string>({ label: name, value, options, onChange }: {
  label: string;
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <div role="group" aria-label={name} className="inline-flex overflow-hidden rounded-md border border-white/10 text-xs">
      {options.map(([v, text]) => (
        <button
          key={v}
          type="button"
          aria-pressed={value === v}
          onClick={() => onChange(v)}
          className={clsx("min-h-9 px-2.5", value === v ? "bg-white/10 font-semibold text-slate-100" : "text-slate-400 hover:bg-white/5")}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

export function DayWeekCharts({ data, tag }: { data: Compare; tag: (run: Run, i: number) => ReactNode }) {
  const [period, setPeriod] = useState<Period>("day");
  const [kind, setKind] = useState<Kind>("bars");
  const [show, setShow] = useState<Show>("both");
  const [running, setRunning] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);
  const src = data.day_pnl;
  const ids = useMemo(() => data.runs.map((r) => r.id), [data.runs]);
  const b = useMemo(() => (src ? buckets(src.days, src.runs, ids, period) : null), [src, ids, period]);
  if (!src || !b) {
    return <p className="text-sm text-slate-400">This server does not send the day / week figures yet.</p>;
  }
  if (!b.keys.length) return <p className="text-sm text-slate-400">No finished day to draw yet.</p>;
  const sides: (0 | 1)[] = show === "both" ? [0, 1] : show === "net" ? [1] : [0];
  // The picked day / week: kept as a key of the current period (a week key is its Monday).
  const pickedKey = picked != null && b.keys.includes(picked) ? picked : null;
  const pick = (k: number) => setPicked((p) => (p === b.keys[k] ? null : b.keys[k]));
  const run = kind === "line" && running;
  // The values drawn: per run, per side, per bucket (a running total keeps its level on a bucket the run missed).
  const series = data.runs.map((r, i) => {
    const vals = b.values.get(r.id) ?? [];
    const per = sides.map((s) => {
      let last = 0;
      return vals.map((v) => {
        if (!run) return v ? v[s] : null;
        if (v) last += v[s];
        return last;
      });
    });
    return { run: r, i, per };
  });
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <NewTag id="cmp-day-week" />
        <Pills label="Day or week" value={period} onChange={setPeriod} options={[["day", "Day-wise"], ["week", "Week-wise"]]} />
        <Pills label="Chart" value={kind} onChange={setKind} options={[["bars", "Stacked bars"], ["line", "Lines"]]} />
        <Pills
          label="Charges"
          value={show}
          onChange={setShow}
          options={[["gross", "Before charges"], ["net", "After charges"], ["both", "Both"]]}
        />
        {kind === "line" ? (
          <label className="inline-flex min-h-9 items-center gap-1.5 text-xs text-slate-300">
            <input type="checkbox" checked={running} onChange={(e) => setRunning(e.target.checked)} />
            Running total
          </label>
        ) : null}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-400">
        {data.runs.map((r, i) => (
          <span key={r.id}>{tag(r, i)}</span>
        ))}
        {show === "both" ? (
          <span>
            {kind === "line" ? "solid = before charges, dashed = after charges" : "left bar = before charges, right bar (lighter) = after charges"}
          </span>
        ) : null}
      </div>
      {kind === "line" ? (
        <LineChart keys={b.keys} period={period} series={series} sides={sides} running={run} picked={pickedKey} onPick={pick} />
      ) : (
        <StackedBars keys={b.keys} period={period} series={series} sides={sides} picked={pickedKey} onPick={pick} />
      )}
      {pickedKey != null ? (
        <DayStockBars
          key={`${period}-${pickedKey}`}
          data={data}
          basis={show === "net" ? "net" : data.basis === "net" ? "net" : "gross"}
          pick={{
            days: period === "week" ? src.days.filter((d) => weekOf(d) === pickedKey) : [pickedKey],
            label: period === "week" ? `week of ${label(pickedKey, "day")}` : label(pickedKey, "day"),
          }}
          onClose={() => setPicked(null)}
        />
      ) : (
        <p className="text-[11px] text-slate-500">Click a {period === "week" ? "week" : "day"} on the chart to see each stock&apos;s P&amp;L in it.</p>
      )}
    </div>
  );
}

type Series = { run: Run; i: number; per: (number | null)[][] };
const SIDE_WORD = ["before", "after"];

function Hover({ k, keys, period, series, sides, w, x, total }: {
  k: number;
  keys: string[];
  period: Period;
  series: Series[];
  sides: (0 | 1)[];
  w: number;
  x: number;
  total: boolean;
}) {
  return (
    <Tip x={x} w={w}>
      <div className="mb-0.5 font-semibold text-slate-100">{period === "week" ? `Week of ${label(keys[k], "day")}` : label(keys[k], "day")}</div>
      <table className="w-full">
        <thead>
          <tr className="text-[10px] uppercase text-slate-500">
            <th />
            {sides.map((s) => (
              <th key={s} className="pl-3 text-right font-normal">{SIDE_WORD[s]} charges</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {series.map((s) => (
            <tr key={s.run.id}>
              <td>
                <span className="inline-flex items-center gap-1.5">
                  <span className="h-2 w-2 rounded-sm" style={{ background: colorOf(s.i) }} />
                  {runName(s.run.id)}
                </span>
              </td>
              {s.per.map((vals, j) => (
                <td key={j} className="pl-3 text-right font-mono tabular-nums">{vals[k] == null ? "—" : money(vals[k]!)}</td>
              ))}
            </tr>
          ))}
          {total ? (
            <tr className="border-t border-white/10 font-semibold">
              <td>All runs</td>
              {sides.map((_, j) => (
                <td key={j} className="pl-3 text-right font-mono tabular-nums">
                  {money(series.reduce((a, s) => a + (s.per[j][k] ?? 0), 0))}
                </td>
              ))}
            </tr>
          ) : null}
        </tbody>
      </table>
      <div className="mt-1 text-[10px] text-slate-500">Click for the stock-wise P&amp;L</div>
    </Tip>
  );
}

function frame(n: number, lo: number, hi: number, w: number) {
  const pad = { l: 56, r: 16, t: 14, b: 28 };
  const height = 300;
  const iw = Math.max(10, w - pad.l - pad.r);
  const ih = height - pad.t - pad.b;
  const py = (v: number) => pad.t + ih - ((v - lo) / (hi - lo || 1)) * ih;
  const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(iw / 70))));
  return { pad, height, iw, ih, py, every };
}

function Axes({ ys, keys, period, f, w, px, edges = false }: {
  ys: number[];
  keys: string[];
  period: Period;
  f: ReturnType<typeof frame>;
  w: number;
  px: (k: number) => number;
  /** Points sit on the chart's edges (lines): the first and last labels are kept inside. */
  edges?: boolean;
}) {
  const n = keys.length;
  const anchor = (k: number) => (edges && n > 1 ? (k === 0 ? "start" : k === n - 1 ? "end" : "middle") : "middle");
  return (
    <>
      {ys.map((v) => (
        <g key={v}>
          <line x1={f.pad.l} x2={w - f.pad.r} y1={f.py(v)} y2={f.py(v)} stroke={C.grid} strokeWidth={v === 0 ? 1.5 : 1} />
          <text x={f.pad.l - 6} y={f.py(v) + 4} textAnchor="end" fontSize="11" fill={C.axis}>
            {short(v)}
          </text>
        </g>
      ))}
      {keys.map((d, k) =>
        (k % f.every === 0 && n - 1 - k >= f.every * 0.6) || k === n - 1 ? (
          <text key={d} x={px(k)} y={f.height - 8} textAnchor={anchor(k)} fontSize="11" fill={C.axis}>
            {label(d, period)}
          </text>
        ) : null,
      )}
    </>
  );
}

function LineChart({ keys, period, series, sides, running, picked, onPick }: {
  keys: string[];
  period: Period;
  series: Series[];
  sides: (0 | 1)[];
  running: boolean;
  picked: string | null;
  onPick: (k: number) => void;
}) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const n = keys.length;
  const all = series.flatMap((s) => s.per.flat()).filter((v): v is number => v != null);
  const ys = ticks(Math.min(0, ...all), Math.max(0, ...all));
  const f = frame(n, ys[0], ys[ys.length - 1], w);
  const px = (k: number) => f.pad.l + (n === 1 ? f.iw / 2 : (k / (n - 1)) * f.iw);
  // A gap where a run did not play (not on a running total, which holds its level).
  const path = (vals: (number | null)[]) => {
    let out = "";
    let pen = false;
    vals.forEach((v, k) => {
      if (v == null) {
        pen = false;
        return;
      }
      out += `${pen ? "L" : "M"}${px(k).toFixed(1)},${f.py(v).toFixed(1)}`;
      pen = true;
    });
    return out;
  };
  const move = (e: React.PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const rel = ((e.clientX - box.left) / box.width) * w - f.pad.l;
    setHover(Math.max(0, Math.min(n - 1, Math.round((rel / f.iw) * (n - 1)))));
  };
  const at = (e: React.MouseEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const rel = ((e.clientX - box.left) / box.width) * w - f.pad.l;
    return Math.max(0, Math.min(n - 1, Math.round((rel / f.iw) * (n - 1))));
  };
  const pk = picked != null ? keys.indexOf(picked) : -1;
  return (
    <div ref={ref} className="relative w-full min-w-0">
      <svg
        width={w}
        height={f.height}
        role="img"
        aria-label={`Each run's P&L ${period === "week" ? "week" : "day"} by ${period === "week" ? "week" : "day"}${running ? ", running total" : ""}, as lines`}
        className="block cursor-pointer touch-none select-none"
        onPointerMove={move}
        onPointerLeave={() => setHover(null)}
        onClick={(e) => onPick(at(e))}
      >
        <Axes ys={ys} keys={keys} period={period} f={f} w={w} px={px} edges />
        {pk >= 0 ? (
          <line x1={px(pk)} x2={px(pk)} y1={f.pad.t} y2={f.pad.t + f.ih} stroke="rgb(var(--c-sky))" strokeWidth={2} strokeDasharray="4 3" />
        ) : null}
        {series.map((s) =>
          s.per.map((vals, j) => (
            <g key={`${s.run.id}-${j}`}>
              <path
                d={path(vals)}
                fill="none"
                stroke={colorOf(s.i)}
                strokeWidth={2}
                strokeDasharray={sides[j] === 1 && sides.length > 1 ? "5 4" : undefined}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
              {vals.map((v, k) =>
                v != null && (n <= 40 || k === hover) ? (
                  <circle key={k} cx={px(k)} cy={f.py(v)} r={k === hover ? 4 : 2.5} fill={colorOf(s.i)} stroke="rgb(var(--c-surface))" strokeWidth={1.5} />
                ) : null,
              )}
            </g>
          )),
        )}
        {hover != null ? <line x1={px(hover)} x2={px(hover)} y1={f.pad.t} y2={f.pad.t + f.ih} stroke={C.axis} strokeWidth={1} /> : null}
      </svg>
      {hover != null ? <Hover k={hover} keys={keys} period={period} series={series} sides={sides} w={w} x={px(hover)} total={!running} /> : null}
    </div>
  );
}

function StackedBars({ keys, period, series, sides, picked, onPick }: {
  keys: string[];
  period: Period;
  series: Series[];
  sides: (0 | 1)[];
  picked: string | null;
  onPick: (k: number) => void;
}) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const n = keys.length;
  // Gains stack up from ₹0 and losses down, run by run in the page's order; the scale holds the tallest stacks.
  let top = 0;
  let bottom = 0;
  for (let k = 0; k < n; k++) {
    for (let j = 0; j < sides.length; j++) {
      let up = 0;
      let down = 0;
      for (const s of series) {
        const v = s.per[j][k] ?? 0;
        if (v > 0) up += v;
        else down += v;
      }
      top = Math.max(top, up);
      bottom = Math.min(bottom, down);
    }
  }
  const ys = ticks(bottom, top);
  const f = frame(n, ys[0], ys[ys.length - 1], w);
  const slot = f.iw / n;
  const px = (k: number) => f.pad.l + slot * (k + 0.5);
  const gap = Math.min(6, slot * 0.2);
  const bw = Math.max(1, (slot - gap) / sides.length - (sides.length > 1 ? 1 : 0));
  const move = (e: React.PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const rel = ((e.clientX - box.left) / box.width) * w - f.pad.l;
    setHover(Math.max(0, Math.min(n - 1, Math.floor(rel / slot))));
  };
  const pk = picked != null ? keys.indexOf(picked) : -1;
  return (
    <div ref={ref} className="relative w-full min-w-0">
      <svg
        width={w}
        height={f.height}
        role="img"
        aria-label={`Each run's P&L ${period === "week" ? "week" : "day"} by ${period === "week" ? "week" : "day"}, stacked bars`}
        className="block cursor-pointer touch-none select-none"
        onPointerMove={move}
        onPointerLeave={() => setHover(null)}
        onClick={(e) => {
          const box = e.currentTarget.getBoundingClientRect();
          const rel = ((e.clientX - box.left) / box.width) * w - f.pad.l;
          onPick(Math.max(0, Math.min(n - 1, Math.floor(rel / slot))));
        }}
      >
        {pk >= 0 ? (
          <rect x={f.pad.l + slot * pk} y={f.pad.t} width={slot} height={f.ih} fill="rgb(var(--c-sky) / 0.16)" stroke="rgb(var(--c-sky))" strokeDasharray="4 3" />
        ) : null}
        {hover != null ? (
          <rect x={f.pad.l + slot * hover} y={f.pad.t} width={slot} height={f.ih} fill="rgb(var(--c-sky) / 0.08)" />
        ) : null}
        <Axes ys={ys} keys={keys} period={period} f={f} w={w} px={px} />
        {keys.map((key, k) =>
          sides.map((side, j) => {
            const x = f.pad.l + slot * k + gap / 2 + j * (bw + 1);
            let up = 0;
            let down = 0;
            let sum = 0;
            const rects = series.map((s) => {
              const v = s.per[j][k];
              if (v == null || v === 0) return null;
              sum += v;
              const from = v > 0 ? up : down;
              const to = from + v;
              if (v > 0) up = to;
              else down = to;
              const y1 = f.py(Math.max(from, to));
              const y2 = f.py(Math.min(from, to));
              return (
                <rect
                  key={s.run.id}
                  x={x}
                  y={y1}
                  width={bw}
                  height={Math.max(0.5, y2 - y1)}
                  fill={colorOf(s.i)}
                  fillOpacity={side === 1 && sides.length > 1 ? 0.5 : 0.9}
                />
              );
            });
            return (
              <g key={`${key}-${side}`}>
                {rects}
                {/* The day's / week's total of every run: a short bar across the stack. */}
                {sum !== 0 && series.length > 1 ? (
                  <line x1={x - 1} x2={x + bw + 1} y1={f.py(sum)} y2={f.py(sum)} stroke="rgb(var(--c-body-text))" strokeWidth={2} />
                ) : null}
              </g>
            );
          }),
        )}
      </svg>
      {hover != null ? <Hover k={hover} keys={keys} period={period} series={series} sides={sides} w={w} x={px(hover)} total /> : null}
      {series.length > 1 ? (
        <p className="mt-1 text-[11px] text-slate-500">
          Each bar stacks the runs: gains above ₹0, losses below. The short dark line is all the runs added together.
        </p>
      ) : null}
    </div>
  );
}
