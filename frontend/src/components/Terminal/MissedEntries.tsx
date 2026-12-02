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
import { Bars, C } from "@/components/PnlDashboard/charts";
import { saveFile } from "@/lib/chartTable";
import { entryReasonShort } from "@/lib/entryReason";
import { smaApi, type RunSkips, type SkipReason, type SkipRow, type SkipSplit } from "@/lib/smaApi";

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
function Pie({ items }: { items: { label: string; value: number; color: string }[] }) {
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
      <svg width={size} height={size} role="img" aria-label="Share of each reason among the missed entries" className="shrink-0">
        {arcs.map((a) => (
          <path key={a.label} d={a.d} fill={a.color} stroke="rgb(var(--c-surface))" strokeWidth={1.5}>
            <title>{`${a.label}: ${a.value} (${a.share.toFixed(0)}%)`}</title>
          </path>
        ))}
        <text x={cx} y={cx - 2} textAnchor="middle" fill="currentColor" className="text-lg font-semibold text-slate-100">{total}</text>
        <text x={cx} y={cx + 14} textAnchor="middle" fill="currentColor" className="text-[10px] text-slate-400">reasons</text>
      </svg>
      <ul className="min-w-0 flex-1 space-y-1 text-xs">
        {arcs.map((a) => (
          <li key={a.label} className="flex items-center gap-2">
            <span className="h-2.5 w-3.5 shrink-0 rounded-sm" style={{ background: a.color }} aria-hidden />
            <span className="truncate text-slate-200">{a.label}</span>
            <span className="ml-auto tabular-nums text-slate-400">{a.value} · {a.share.toFixed(0)}%</span>
          </li>
        ))}
      </ul>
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
  return <MissedView data={data} title={title} csvName={`run-${runId}-missed-entries.csv`} />;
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
    const head = ["day", "time", "stock", "side", "asked_by", "price", "reasons", "details", "tries", "last_try", "entered_later_at", "move_to_day_end_pct", "best_pct", "worst_pct"];
    const cell = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const lines = rows.map((r: SkipRow) =>
      [r.day, r.at, r.symbol, r.side === "LONG" ? "BUY" : "SELL", r.why, r.price, r.reasons.map((x) => x.label).join(" + "),
        r.reasons.map((x) => x.detail).join(" | "), r.asks, r.last_at, r.entered_at ?? "", r.after?.end_pct ?? "", r.after?.best_pct ?? "", r.after?.worst_pct ?? ""].map(cell).join(",")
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
