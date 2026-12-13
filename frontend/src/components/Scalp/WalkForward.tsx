"use client";

import clsx from "clsx";
import { Loader2, Play, RotateCcw, ShieldCheck, Square, Trash2, Trophy } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { settingLabel } from "@/lib/settingLabels";
import {
  smaApi,
  type WfBrief,
  type WfCandidate,
  type WfJob,
  type WfKnob,
  type WfStart,
  type WfValue,
  type WfView,
} from "@/lib/smaApi";
import { takeHandover, type WfHandover } from "@/lib/walkForwardHandover";
import { GuideBar } from "./GuideBar";
import { TRADE_LIST_MAX } from "@/lib/limits";

/**
 * Walk-forward optimiser (backend walk_forward.py, wf_stats.py): a search over the bot's settings on the real replay
 * engine, judged only on days the settings were not chosen on, with the chance the answer is luck. Practice money;
 * nothing is ordered or armed; a bot's settings change only when "Use on the bot" is pressed.
 */
const POLL_MS = 3000;
const BOTS = [1, 2, 3, 4] as const;
type Bot = (typeof BOTS)[number];

function lastWeekdays(n: number): [string, string] {
  const out: string[] = [];
  const d = new Date(Date.now() + 5.5 * 3600e3);
  while (out.length < n) {
    d.setUTCDate(d.getUTCDate() - 1);
    if (d.getUTCDay() !== 0 && d.getUTCDay() !== 6) out.push(d.toISOString().slice(0, 10));
  }
  return [out[out.length - 1], out[0]];
}
function countWeekdays(a: string, b: string): number {
  if (!a || !b || b < a) return 0;
  let n = 0;
  const d = new Date(`${a}T00:00:00Z`);
  const end = new Date(`${b}T00:00:00Z`);
  while (d <= end && n < 400) {
    if (d.getUTCDay() !== 0 && d.getUTCDay() !== 6) n += 1;
    d.setUTCDate(d.getUTCDate() + 1);
  }
  return n;
}
const rs = (v: number | null | undefined) => (v == null ? "—" : `${v < 0 ? "−" : ""}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`);
const tone = (v: number | null | undefined) => (v == null ? "text-slate-400" : v > 0 ? "text-emerald-300" : v < 0 ? "text-rose-300" : "text-slate-300");
const show = (v: WfValue | null | undefined) => (v == null ? "—" : typeof v === "boolean" ? (v ? "on" : "off") : String(v));
const dur = (sec: number | null | undefined) => {
  if (sec == null) return "";
  if (sec < 90) return `${Math.max(1, Math.round(sec))} s`;
  if (sec < 5400) return `${Math.round(sec / 60)} min`;
  return `${(sec / 3600).toFixed(1)} h`;
};
const shortDay = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short" });

/** "1, 5, 15" / "on, off" / "ATR, TSL" → values of the kind the setting takes. */
function parseValues(text: string, like: WfValue | null | undefined, sample: WfValue[]): WfValue[] {
  const kind = typeof (like ?? sample[0]);
  const out: WfValue[] = [];
  for (const raw of text.split(",").map((t) => t.trim()).filter(Boolean)) {
    let v: WfValue;
    if (kind === "boolean") {
      if (/^(on|true|yes|1)$/i.test(raw)) v = true;
      else if (/^(off|false|no|0)$/i.test(raw)) v = false;
      else continue;
    } else if (kind === "number") {
      const n = Number(raw);
      if (!Number.isFinite(n)) continue;
      v = n;
    } else v = raw;
    if (!out.some((o) => o === v)) out.push(v);
  }
  return out;
}

const VERDICT: Record<string, { title: string; box: string; text: string }> = {
  LIKELY: { title: "Likely to hold up next month", box: "border-emerald-500/40 bg-emerald-500/10", text: "text-emerald-200" },
  UNSURE: { title: "Not proven either way", box: "border-amber-500/40 bg-amber-500/10", text: "text-amber-200" },
  LUCK: { title: "Probably luck: do not trust these settings", box: "border-rose-500/40 bg-rose-500/10", text: "text-rose-200" },
  FEW: { title: "Too few days to say", box: "border-slate-600 bg-slate-800/40", text: "text-slate-200" },
};

function Tile({ label, value, hint, className }: { label: string; value: string; hint?: string; className?: string }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-base/60 p-3">
      <p className="text-[11px] uppercase tracking-wide text-slate-400">{label}</p>
      <p className={clsx("mt-1 text-lg font-semibold tabular-nums", className ?? "text-slate-100")}>{value}</p>
      {hint ? <p className="mt-0.5 text-[11px] leading-snug text-slate-400">{hint}</p> : null}
    </div>
  );
}

/** Running total on the unseen days: the tuned settings against the settings as they are. */
function UnseenChart({ job }: { job: WfJob }) {
  const oos = job.report?.walk.oos ?? [];
  const base = job.net?.[0] ?? [];
  const pts: { day: string; tuned: number; asIs: number }[] = [];
  let a = 0;
  let b = 0;
  oos.forEach((v, i) => {
    if (v == null) return;
    a += v;
    b += base[i] ?? 0;
    pts.push({ day: job.days[i], tuned: a, asIs: b });
  });
  const [hover, setHover] = useState<number | null>(null);
  if (pts.length < 2) return null;
  const W = 900, H = 240, L = 70, R = 14, T = 12, B = 26;
  const ys = [0, ...pts.map((p) => p.tuned), ...pts.map((p) => p.asIs)];
  let y0 = Math.min(...ys), y1 = Math.max(...ys);
  if (y0 === y1) { y0 -= 1; y1 += 1; }
  const pad = (y1 - y0) * 0.08;
  y0 -= pad; y1 += pad;
  const sx = (i: number) => L + (i / (pts.length - 1)) * (W - L - R);
  const sy = (y: number) => T + (1 - (y - y0) / (y1 - y0)) * (H - T - B);
  const path = (key: "tuned" | "asIs") => pts.map((p, i) => `${i ? "L" : "M"}${sx(i).toFixed(1)},${sy(p[key]).toFixed(1)}`).join(" ");
  const h = hover == null ? null : pts[hover];
  return (
    <figure className="rounded-lg border border-slate-800 bg-base/60 p-3">
      <figcaption className="mb-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-300">
        <span className="font-semibold text-slate-100">Running total on the unseen days (after charges)</span>
        <span className="inline-flex items-center gap-1"><span className="inline-block h-0.5 w-5 bg-sky-400" /> Tuned settings</span>
        <span className="inline-flex items-center gap-1"><span className="inline-block h-0.5 w-5 border-t-2 border-dashed border-slate-400" /> Settings as they are</span>
        {h ? <span className="tabular-nums text-slate-200">{shortDay(h.day)}: tuned {rs(h.tuned)} · as it is {rs(h.asIs)}</span> : null}
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Running total of the tuned settings and of the settings as they are on the unseen days"
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const box = e.currentTarget.getBoundingClientRect();
          const x = ((e.clientX - box.left) / box.width) * W;
          setHover(Math.max(0, Math.min(pts.length - 1, Math.round(((x - L) / (W - L - R)) * (pts.length - 1)))));
        }}>
        <line x1={L} x2={W - R} y1={sy(0)} y2={sy(0)} stroke="currentColor" className="text-slate-600" strokeDasharray="3 4" />
        {[y0 + pad, (y0 + y1) / 2, y1 - pad].map((y, i) => (
          <text key={i} x={L - 6} y={sy(y) + 4} textAnchor="end" className="fill-slate-400 text-[11px]">{rs(y)}</text>
        ))}
        <text x={L} y={H - 6} className="fill-slate-400 text-[11px]">{shortDay(pts[0].day)}</text>
        <text x={W - R} y={H - 6} textAnchor="end" className="fill-slate-400 text-[11px]">{shortDay(pts[pts.length - 1].day)}</text>
        <path d={path("asIs")} fill="none" stroke="currentColor" className="text-slate-400" strokeWidth={1.5} strokeDasharray="5 4" />
        <path d={path("tuned")} fill="none" stroke="currentColor" className="text-sky-400" strokeWidth={2} />
        {hover != null ? <line x1={sx(hover)} x2={sx(hover)} y1={T} y2={H - B} stroke="currentColor" className="text-slate-500" /> : null}
      </svg>
    </figure>
  );
}

/**
 * Best picks (like the Strategy lab's best found): the settings that did best on all the days, by money, by
 * steadiness, by the smallest drop and by green days, plus the "Find the best" climb step by step. These totals
 * include the days each was chosen on, so the verdict above says whether to trust them.
 */
function BestPicks({ job, mode, busy, onUse }: {
  job: WfJob; mode: "PAPER" | "LIVE" | null; busy: number | null; onUse: (c: WfCandidate, index: number) => void;
}) {
  const list = job.candidates.map((c, i) => ({ ...c, index: c.index ?? i }));
  const base = list[0];
  if (!base || list.length < 2) return null;
  const top = (score: (c: WfCandidate) => number, keep: (c: WfCandidate) => boolean = () => true) =>
    list.filter(keep).reduce<(typeof list)[number] | null>((best, c) => (best == null || score(c) > score(best) ? c : best), null);
  const picks = [
    { title: "Most profit", why: "the most P&L after charges on all the days", c: top((c) => c.total ?? -Infinity) },
    { title: "Steadiest profit", why: "the best average day for how much the days swing (Sharpe)", c: top((c) => c.sharpe ?? -Infinity) },
    { title: "Smallest drop in profit", why: "of the ones that made money, the smallest fall from a high", c: top((c) => -(c.drawdown ?? Infinity), (c) => (c.total ?? 0) > 0) },
    { title: "Most green days", why: "the most days that ended in profit", c: top((c) => (c.green_pct ?? -1) * 1e9 + (c.total ?? 0)) },
  ].filter((p): p is { title: string; why: string; c: (typeof list)[number] } => p.c != null);
  const path = job.climb?.path ?? [];
  return (
    <div className="rounded-xl border border-violet-500/40 bg-violet-500/5 p-4">
      <h4 className="flex flex-wrap items-center gap-2 text-sm font-semibold text-slate-100">
        <Trophy size={16} className="text-amber-300" aria-hidden /> Best picks <NewTag id="walk-forward-best" />
        <span className="font-normal text-xs text-slate-400">of the {list.length} settings tried, on all {job.days.length} days, against the bot as it is ({rs(base.total)})</span>
      </h4>
      {job.search === "CLIMB" && path.length ? (
        <div className="mt-3 rounded-lg border border-slate-800 bg-base/60 p-3 text-xs">
          <p className="font-semibold text-slate-200">Find the best: how it climbed</p>
          <ol className="mt-1.5 space-y-1">
            {path.map((i, n) => {
              const c = list[i];
              const prev = n ? list[path[n - 1]] : null;
              const added = prev ? Object.entries(c.changes).filter(([k]) => !(k in prev.changes)) : [];
              return (
                <li key={i} className="flex flex-wrap items-center gap-2 text-slate-300">
                  <span className="tabular-nums text-slate-500">{n === 0 ? "Start" : `Step ${n}`}</span>
                  <span className="text-slate-100">{n === 0 ? "the bot as it is" : `+ ${added.map(([k, v]) => `${settingLabel(k)} ${show(v)}`).join(", ") || c.label}`}</span>
                  <span className={clsx("tabular-nums", tone(c.total))}>{rs(c.total)}</span>
                  {prev ? <span className={clsx("tabular-nums", tone((c.total ?? 0) - (prev.total ?? 0)))}>({(c.total ?? 0) >= (prev.total ?? 0) ? "+" : ""}{rs((c.total ?? 0) - (prev.total ?? 0))})</span> : null}
                  <span className="text-slate-500">Sharpe {c.sharpe?.toFixed(2) ?? "—"}</span>
                </li>
              );
            })}
          </ol>
          <p className="mt-1.5 text-slate-400">
            Each value was tried on its own first; the ones that helped (or did nothing alone) were then added one at a time on top of the best so far.
            {job.climb?.stopped ? ` It stopped: ${job.climb.stopped}.` : ""}
          </p>
          {path.length > 1 && mode !== "LIVE" ? (
            <button type="button" disabled={busy != null} onClick={() => onUse(list[path[path.length - 1]], path[path.length - 1])}
              className="mt-2 inline-flex items-center gap-1.5 rounded-lg bg-violet-600 px-3 py-1.5 font-semibold text-white hover:bg-violet-500 disabled:opacity-50">
              {busy === path[path.length - 1] ? <Loader2 size={14} className="animate-spin" /> : null} Use the best found on Bot {job.bot}
            </button>
          ) : null}
        </div>
      ) : null}
      <div className="mt-3 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {picks.map((p) => (
          <div key={p.title} className="flex flex-col rounded-lg border border-slate-800 bg-base/60 p-3 text-xs">
            <p className="text-[11px] uppercase tracking-wide text-slate-400" title={p.why}>{p.title}</p>
            <p className="mt-1 font-medium text-slate-100">{p.c.index === 0 ? "The bot as it is now" : p.c.label}</p>
            <p className="mt-1 tabular-nums text-slate-300">
              <span className={tone(p.c.total)}>{rs(p.c.total)}</span>
              {p.c.index !== 0 ? <span className={tone((p.c.total ?? 0) - (base.total ?? 0))}> ({(p.c.total ?? 0) >= (base.total ?? 0) ? "+" : ""}{rs((p.c.total ?? 0) - (base.total ?? 0))} vs now)</span> : null}
            </p>
            <p className="text-slate-400">Sharpe {p.c.sharpe?.toFixed(2) ?? "—"} · drop {rs(p.c.drawdown)} · {p.c.green_pct?.toFixed(0) ?? "—"}% green · {p.c.trades ?? "—"} trades</p>
            <div className="mt-auto pt-2">
              {p.c.index === 0 ? (
                <span className="text-slate-400">Nothing tried beat the bot as it is.</span>
              ) : mode !== "LIVE" ? (
                <button type="button" disabled={busy != null} onClick={() => onUse(p.c, p.c.index)}
                  className="rounded border border-slate-600 px-2 py-0.5 text-[11px] text-slate-200 hover:border-violet-400 disabled:opacity-50">
                  {busy === p.c.index ? "Saving…" : `Use on Bot ${job.bot}`}
                </button>
              ) : null}
            </div>
          </div>
        ))}
      </div>
      <p className="mt-2 text-[11px] leading-snug text-slate-400">
        These are judged on every day, including the days they were picked on, so they always look good. The verdict above (unseen days, chance of luck) says how far to trust them.
      </p>
    </div>
  );
}

type SortKey = "index" | "total" | "per_day" | "sharpe" | "drawdown" | "green_pct" | "trades" | "picked";

function Result({ job, mode, onUsed }: { job: WfJob; mode: "PAPER" | "LIVE" | null; onUsed: (text: string) => void }) {
  const report = job.report;
  const [sort, setSort] = useState<{ key: SortKey; dir: 1 | -1 }>({ key: "total", dir: -1 });
  const [busy, setBusy] = useState<number | null>(null);
  const rows = useMemo(() => {
    const list = job.candidates.map((c, i) => ({ ...c, index: c.index ?? i }));
    return list.sort((a, b) => ((Number(a[sort.key] ?? 0) - Number(b[sort.key] ?? 0)) || a.index - b.index) * sort.dir);
  }, [job.candidates, sort]);
  if (!report) return null;
  const v = VERDICT[report.verdict];
  const walk = report.walk;
  const next = job.candidates[walk.next];

  const use = async (c: WfCandidate, index: number) => {
    const names = Object.entries(c.changes).map(([k, val]) => `${settingLabel(k)}: ${show(val)}`).join("\n");
    const warn = report.verdict === "LIKELY" ? "" : `\n\nThe search did not find these likely to hold up (${v.title.toLowerCase()}).`;
    if (!window.confirm(`Save these on Bot ${job.bot}?\n\n${names}${warn}\n\nNo order is placed. The bot uses them from its next signal. A stock with its own value for one of these keeps its own. The old settings stay in Settings → Strategy → Saved strategies & history.`)) return;
    setBusy(index);
    try {
      await smaApi.saveConfigOn(job.bot as Bot, c.changes as never);
      onUsed(`Saved on Bot ${job.bot}: ${c.label}`);
    } catch (e) {
      onUsed(e instanceof Error ? e.message : "Could not save the settings");
    } finally {
      setBusy(null);
    }
  };

  const Th = ({ k, children, title }: { k: SortKey; children: React.ReactNode; title?: string }) => (
    <th className="px-2 py-1.5 text-right" title={title} aria-sort={sort.key === k ? (sort.dir === 1 ? "ascending" : "descending") : "none"}>
      <button type="button" className="font-medium hover:text-slate-100" onClick={() => setSort((s) => ({ key: k, dir: s.key === k ? (s.dir === 1 ? -1 : 1) : -1 }))}>
        {children}{sort.key === k ? (sort.dir === 1 ? " ▲" : " ▼") : ""}
      </button>
    </th>
  );

  return (
    <div className="mt-4 space-y-4">
      <div className={clsx("rounded-xl border p-4", v.box)}>
        <h4 className={clsx("flex items-center gap-2 text-base font-semibold", v.text)}>
          <ShieldCheck size={18} aria-hidden /> {v.title}
        </h4>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm leading-relaxed text-slate-200">
          {(job.answer ?? []).slice(1).map((line, i) => <li key={i}>{line}</li>)}
        </ul>
        {next && walk.next !== 0 ? (
          <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
            {mode === "LIVE" ? (
              <span className="text-amber-200">Bot {job.bot} is LIVE: change a LIVE bot&apos;s settings by hand in Settings → Strategy.</span>
            ) : (
              <button type="button" disabled={busy != null} onClick={() => void use(next, walk.next)}
                className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 font-semibold text-white hover:bg-sky-500 disabled:opacity-50">
                {busy === walk.next ? <Loader2 size={14} className="animate-spin" /> : null} Use on Bot {job.bot}: {next.label}
              </button>
            )}
          </div>
        ) : null}
      </div>

      <BestPicks job={job} mode={mode} busy={busy} onUse={(c, i) => void use(c, i)} />

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Tile label="Unseen days, tuned" value={rs(walk.total)} className={tone(walk.total)}
          hint={`${walk.tested_days} days it was not tuned on · ${rs(walk.per_day)} a day · ${walk.green_pct.toFixed(0)}% green`} />
        <Tile label="Same days, as it is now" value={rs(walk.base_total)} className={tone(walk.base_total)}
          hint={`Tuning ${walk.total >= walk.base_total ? "added" : "cost"} ${rs(Math.abs(walk.total - walk.base_total))}`} />
        <Tile label="Chance the choice is luck" value={report.pbo ? `${(report.pbo.pbo * 100).toFixed(0)}%` : "—"}
          className={report.pbo ? (report.pbo.pbo <= 0.3 ? "text-emerald-300" : report.pbo.pbo >= 0.5 ? "text-rose-300" : "text-amber-300") : undefined}
          hint={report.pbo ? `Probability of overfitting, ${report.pbo.splits} splits of the days. 50% = a coin toss.` : "Needs 2+ settings and 8+ days."} />
        <Tile label="Best one better than luck" value={report.deflated?.dsr != null ? `${(report.deflated.dsr * 100).toFixed(0)}%` : "—"}
          hint={report.deflated ? `Sharpe ${report.deflated.sharpe.toFixed(2)} a day; ${report.deflated.tries} tries by luck alone show about ${report.deflated.luck_sharpe.toFixed(2)}.` : undefined} />
        <Tile label="Months ending in profit" value={report.bootstrap ? `${report.bootstrap.profit_pct.toFixed(0)}%` : "—"}
          hint={report.bootstrap ? `${report.bootstrap.paths.toLocaleString("en-IN")} months of ${report.bootstrap.horizon} days drawn from the unseen days` : "Needs 5+ unseen days."} />
        <Tile label="A usual month" value={report.bootstrap ? rs(report.bootstrap.total_p50) : "—"} className={tone(report.bootstrap?.total_p50)}
          hint={report.bootstrap ? `Bad month ${rs(report.bootstrap.total_p5)} · good month ${rs(report.bootstrap.total_p95)}` : undefined} />
        <Tile label="Biggest drop in a month" value={report.bootstrap ? rs(report.bootstrap.drawdown_p50) : rs(walk.drawdown)}
          hint={report.bootstrap ? `In a bad month ${rs(report.bootstrap.drawdown_p95)} · on the unseen days as they came ${rs(walk.drawdown)}` : undefined} />
        <Tile label="Unseen days kept" value={walk.efficiency != null ? `${(walk.efficiency * 100).toFixed(0)}%` : "—"}
          hint={`of the ${rs(walk.tuned_per_day)} a day the picks made on the days they were tuned on`} />
      </div>

      <UnseenChart job={job} />

      <div className="overflow-x-auto rounded-lg border border-slate-800">
        <table className="w-full min-w-[720px] text-xs">
          <caption className="px-3 py-2 text-left text-xs font-semibold text-slate-200">Each step: tuned on, then traded on</caption>
          <thead className="bg-slate-900/60 text-slate-400">
            <tr>
              <th className="px-2 py-1.5 text-left">Tuned on</th>
              <th className="px-2 py-1.5 text-left">Picked</th>
              <th className="px-2 py-1.5 text-right" title="What the pick made a day on the days it was tuned on">A day while tuning</th>
              <th className="px-2 py-1.5 text-left">Then traded</th>
              <th className="px-2 py-1.5 text-right">Made there</th>
              <th className="px-2 py-1.5 text-right">As it is now</th>
              <th className="px-2 py-1.5 text-right" title="Where the pick landed among all the settings on those unseen days (1 = best)">Place there</th>
            </tr>
          </thead>
          <tbody>
            {walk.folds.map((f, i) => (
              <tr key={i} className="border-t border-slate-800">
                <td className="px-2 py-1.5 text-slate-300">{shortDay(job.days[f.train[0]])} – {shortDay(job.days[f.train[1]])}</td>
                <td className="px-2 py-1.5 text-slate-100">{job.candidates[f.pick]?.label ?? f.pick}</td>
                <td className={clsx("px-2 py-1.5 text-right tabular-nums", tone(f.train_per_day))}>{rs(f.train_per_day)}</td>
                <td className="px-2 py-1.5 text-slate-300">{shortDay(job.days[f.test[0]])} – {shortDay(job.days[f.test[1]])}</td>
                <td className={clsx("px-2 py-1.5 text-right tabular-nums", tone(f.test_total))}>{rs(f.test_total)}</td>
                <td className={clsx("px-2 py-1.5 text-right tabular-nums", tone(f.base_total))}>{rs(f.base_total)}</td>
                <td className="px-2 py-1.5 text-right tabular-nums text-slate-300">{f.test_rank} of {f.of}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="overflow-x-auto rounded-lg border border-slate-800">
        <table className="w-full min-w-[820px] text-xs">
          <caption className="px-3 py-2 text-left text-xs text-slate-400">
            <span className="font-semibold text-slate-200">Every setting tried, on all {job.days.length} days.</span> These totals include the days each was chosen on, so the top one always looks good: that is the trap the numbers above measure.
          </caption>
          <thead className="bg-slate-900/60 text-slate-400">
            <tr>
              <th className="px-2 py-1.5 text-left">Settings</th>
              <Th k="total">P&amp;L after charges</Th>
              <Th k="per_day">A day</Th>
              <Th k="sharpe" title="Average day ÷ how much the days swing">Sharpe</Th>
              <Th k="drawdown">Biggest drop</Th>
              <Th k="green_pct">Green days</Th>
              <Th k="trades">Trades</Th>
              <Th k="picked" title="In how many steps this one was the pick">Picked</Th>
              <th className="px-2 py-1.5" />
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => (
              <tr key={c.index} className={clsx("border-t border-slate-800", c.index === walk.next && "bg-sky-500/10")}>
                <td className="px-2 py-1.5 text-slate-100">
                  {c.label}
                  {c.index === walk.next ? <span className="ml-2 rounded bg-sky-500/20 px-1.5 py-0.5 text-[10px] text-sky-200">best on the latest days</span> : null}
                </td>
                <td className={clsx("px-2 py-1.5 text-right tabular-nums", tone(c.total))}>{rs(c.total)}</td>
                <td className={clsx("px-2 py-1.5 text-right tabular-nums", tone(c.per_day))}>{rs(c.per_day)}</td>
                <td className="px-2 py-1.5 text-right tabular-nums text-slate-300">{c.sharpe?.toFixed(2) ?? "—"}</td>
                <td className="px-2 py-1.5 text-right tabular-nums text-slate-300">{rs(c.drawdown)}</td>
                <td className="px-2 py-1.5 text-right tabular-nums text-slate-300">{c.green_pct != null ? `${c.green_pct.toFixed(0)}%` : "—"}</td>
                <td className="px-2 py-1.5 text-right tabular-nums text-slate-300">{c.trades ?? "—"}</td>
                <td className="px-2 py-1.5 text-right tabular-nums text-slate-300">{c.picked || ""}</td>
                <td className="px-2 py-1.5 text-right">
                  {c.index !== 0 && mode !== "LIVE" ? (
                    <button type="button" disabled={busy != null} onClick={() => void use(c, c.index)}
                      className="rounded border border-slate-600 px-2 py-0.5 text-[11px] text-slate-200 hover:border-sky-400 disabled:opacity-50">
                      {busy === c.index ? "Saving…" : "Use on the bot"}
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {job.skipped?.length ? <p className="text-xs text-amber-300">Left out: {job.skipped.join("; ")}</p> : null}
      {job.failed?.length ? <p className="text-xs text-amber-300">{job.failed.length} replay(s) failed and count as ₹0: {job.failed[0]}</p> : null}
    </div>
  );
}

export function WalkForward() {
  const [bot, setBot] = useState<Bot>(1);
  const [view, setView] = useState<WfView | null>(null);
  const [mode, setMode] = useState<"PAPER" | "LIVE" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);
  const [job, setJob] = useState<WfJob | null>(null);
  const [hand, setHand] = useState<WfHandover | null>(null);

  const [range, setRange] = useState<[string, string]>(() => lastWeekdays(40));
  const [stocksOwn, setStocksOwn] = useState(false);
  const [stocksText, setStocksText] = useState("");
  const [train, setTrain] = useState(20);
  const [test, setTest] = useState(5);
  const [anchored, setAnchored] = useState(false);
  const [judge, setJudge] = useState<"SHARPE" | "NET">("SHARPE");
  const [step, setStep] = useState<"EXACT" | "FAST">("FAST");
  const [maxCands, setMaxCands] = useState(40);
  const [workers, setWorkers] = useState(0);
  const [label, setLabel] = useState("");
  const [picked, setPicked] = useState<Record<string, string>>({});
  const [search, setSearch] = useState<"GRID" | "CLIMB">("GRID");

  const load = useCallback(async () => {
    try {
      const got = await smaApi.walkForward(bot);
      setView(got);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not reach the server");
    }
  }, [bot]);

  useEffect(() => {
    void load();
    smaApi.bots().then((list) => setMode(list.find((b) => b.bot === bot)?.mode ?? null)).catch(() => setMode(null));
  }, [load, bot]);
  useEffect(() => {
    if (!view?.running) return;
    const t = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(t);
  }, [view?.running, load]);

  // Settings handed over by the Strategy lab or "Find best settings".
  useEffect(() => {
    const read = () => {
      const got = takeHandover();
      if (!got) return;
      setHand(got);
      if (got.bot && (BOTS as readonly number[]).includes(got.bot)) setBot(got.bot as Bot);
      if (got.date && got.end_date) setRange([got.date, got.end_date]);
      if (got.symbols?.length) {
        setStocksOwn(true);
        setStocksText(got.symbols.slice(0, TRADE_LIST_MAX).join(", "));
      }
    };
    read();
    window.addEventListener("hashchange", read);
    window.addEventListener("focus", read);
    return () => {
      window.removeEventListener("hashchange", read);
      window.removeEventListener("focus", read);
    };
  }, []);

  // The search shown: the one clicked, else the newest.
  const shownId = openId ?? view?.jobs[0]?.id ?? null;
  const shownBrief = view?.jobs.find((j) => j.id === shownId) ?? null;
  const shownStatus = shownBrief?.status;
  useEffect(() => {
    if (shownId == null || shownStatus === "RUNNING") {
      setJob(null);
      return;
    }
    let live = true;
    smaApi.walkForwardJob(shownId).then((j) => live && setJob(j)).catch(() => live && setJob(null));
    return () => {
      live = false;
    };
  }, [shownId, shownStatus]);

  const knobs = view?.knobs ?? [];
  const groups = useMemo(() => {
    const out: Record<string, WfKnob[]> = {};
    for (const k of knobs) (out[k.group] ??= []).push(k);
    return out;
  }, [knobs]);

  const params = useMemo(() => {
    const out: { field: string; values: WfValue[] }[] = [];
    for (const k of knobs) {
      const text = picked[k.field];
      if (text == null) continue;
      const values = parseValues(text, view?.now[k.field], k.values);
      if (values.length) out.push({ field: k.field, values });
    }
    return out;
  }, [knobs, picked, view?.now]);

  const days = countWeekdays(range[0], range[1]);
  const grid = params.reduce((n, p) => n * p.values.length, 1);
  const climbing = search === "CLIMB";
  // "Find the best", round 1: the bot as it is, the handed-over sets and every value that differs from now, alone.
  const alone = 1 + (hand?.sets.length ?? 0) + params.reduce((n, p) => n + p.values.filter((v) => show(v) !== show(view?.now[p.field])).length, 0);
  const tries = climbing ? maxCands : Math.min(maxCands, (params.length ? grid : 1) + (hand?.sets.length ?? 0));
  const tickAll = () => {
    const next: Record<string, string> = {};
    for (const k of knobs) next[k.field] = k.values.map(show).join(", ");
    setPicked(next);
    setSearch("CLIMB");
    const need = 1 + (hand?.sets.length ?? 0) + knobs.reduce((n, k) => n + k.values.filter((v) => show(v) !== show(view?.now[k.field])).length, 0);
    setMaxCands(Math.min(view?.limits.candidates ?? 200, Math.max(maxCands, need + 30)));
  };
  const symbols = stocksOwn ? stocksText.split(/[\s,;]+/).map((s) => s.trim().toUpperCase()).filter(Boolean) : view?.armed ?? [];
  const replays = tries * days;
  const pace = view?.jobs.find((j) => j.per_replay_sec && j.symbols.length)?.per_replay_sec ?? null;
  const paceStocks = view?.jobs.find((j) => j.per_replay_sec && j.symbols.length)?.symbols.length ?? 1;
  const useWorkers = workers || view?.workers || 1;
  const eta = pace ? (replays * pace * (symbols.length / paceStocks)) / useWorkers : null;
  const folds = days > train ? Math.ceil((days - train) / test) : 0;
  const problems: string[] = [];
  if (!symbols.length) problems.push(stocksOwn ? "Type at least one stock." : `Bot ${bot} has no armed stocks: type the stocks instead.`);
  if (symbols.length > (view?.limits.stocks ?? TRADE_LIST_MAX)) problems.push(`At most ${view?.limits.stocks ?? TRADE_LIST_MAX} stocks.`);
  if ((climbing ? alone : tries) < 2) problems.push("Tick at least one setting with a value the bot does not have now.");
  if (!climbing && params.length > (view?.limits.params ?? 6)) problems.push(`At most ${view?.limits.params ?? 6} settings when every combination is tried: pick "Find the best" to search them all.`);
  if (climbing && alone > maxCands) problems.push(`Trying each value on its own takes ${alone} settings: raise "Most settings to try" to at least ${alone + 1} (about ${Math.min(view?.limits.candidates ?? 200, alone + 30)} leaves room to combine the winners).`);
  if (days < train + test) problems.push(`${days} trading days is fewer than ${train} to tune on + ${test} to test on.`);
  if (view && replays > view.limits.replays) problems.push(`${replays.toLocaleString("en-IN")} replays is more than the ${view.limits.replays.toLocaleString("en-IN")} one search may run: fewer values or days.`);

  const start = async () => {
    setBusy(true);
    setNote(null);
    const body: WfStart = {
      bot, symbols: stocksOwn ? symbols : [], date: range[0], end_date: range[1], params, sets: hand?.sets ?? [],
      train, test, mode: anchored ? "ANCHORED" : "ROLLING", judge, step, max_candidates: maxCands, workers, label, search,
    };
    try {
      const got = await smaApi.walkForwardStart(body);
      setOpenId(got.id);
      await load();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "Could not start");
    } finally {
      setBusy(false);
    }
  };
  const act = async (fn: () => Promise<unknown>) => {
    setNote(null);
    try {
      await fn();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "That did not work");
    }
    await load();
  };

  const running = Boolean(view?.running);
  const field = "rounded border border-slate-700 bg-base px-2 py-1 text-xs text-slate-200";

  return (
    <section id="walkforward-card" className="rounded-xl border border-slate-800 bg-panel p-4">
      <h3 className="flex flex-wrap items-center gap-2 text-base font-semibold text-slate-100">
        <ShieldCheck size={18} className="text-sky-300" aria-hidden /> Walk-forward: will this setting work next month? <NewTag id="walk-forward" />
      </h3>
      <p className="mt-1 max-w-4xl text-xs leading-relaxed text-slate-300">
        The Strategy lab, &quot;Find best settings&quot; and &quot;Find the best numbers&quot; pick the best result on the same days they are judged on, so their answer always
        looks good. This one picks the best settings on one stretch of days, trades the <em>next</em> stretch with them, moves forward and repeats. Only the days the
        choice never saw count. Every try is a real backtest of the bot (the same engine as the Backtests tab), played side by side on this server&apos;s CPUs.
        Practice money; nothing is ordered, armed or changed on the bot.
      </p>
      <GuideBar terms={["walk_forward", "overfitting", "sharpe", "bootstrap", "drawdown", "backtest", "green_days"]} className="mt-2" />

      {error ? <p className="mt-3 rounded border border-rose-500/40 bg-rose-500/10 p-2 text-xs text-rose-200">{error}</p> : null}

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <div className="space-y-3 rounded-lg border border-slate-800 p-3">
          <p className="text-xs font-semibold text-slate-200">1. Which bot, stocks and days</p>
          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
            <label className="inline-flex items-center gap-1.5">Bot
              <select value={bot} disabled={running} onChange={(e) => setBot(Number(e.target.value) as Bot)} className={field}>
                {BOTS.map((b) => <option key={b} value={b}>Bot {b}</option>)}
              </select>
            </label>
            <label className="inline-flex items-center gap-1.5">From
              <input type="date" value={range[0]} disabled={running} onChange={(e) => setRange([e.target.value, range[1]])} className={field} />
            </label>
            <label className="inline-flex items-center gap-1.5">To
              <input type="date" value={range[1]} disabled={running} onChange={(e) => setRange([range[0], e.target.value])} className={field} />
            </label>
            <span className="inline-flex gap-1">
              {[30, 40, 60].map((n) => (
                <button key={n} type="button" disabled={running} onClick={() => setRange(lastWeekdays(n))} className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300 hover:border-slate-500">
                  Last {n} days
                </button>
              ))}
            </span>
          </div>
          <fieldset className="space-y-1.5 text-xs text-slate-300">
            <legend className="sr-only">Stocks</legend>
            <label className="flex items-center gap-2">
              <input type="radio" name="wf-stocks" checked={!stocksOwn} disabled={running} onChange={() => setStocksOwn(false)} />
              Bot {bot}&apos;s armed stocks now ({view?.armed.length ?? 0}{view?.armed.length ? `: ${view.armed.slice(0, 6).join(", ")}${view.armed.length > 6 ? "…" : ""}` : ""})
            </label>
            <label className="flex items-center gap-2">
              <input type="radio" name="wf-stocks" checked={stocksOwn} disabled={running} onChange={() => setStocksOwn(true)} />
              These stocks (up to {view?.limits.stocks ?? TRADE_LIST_MAX})
            </label>
            {stocksOwn ? (
              <textarea value={stocksText} disabled={running} onChange={(e) => setStocksText(e.target.value)} rows={2} aria-label="Stocks to search on"
                placeholder="RELIANCE, TCS, SBIN" className={clsx(field, "w-full font-mono")} />
            ) : null}
          </fieldset>
          <p className="text-[11px] leading-snug text-slate-400">
            All the stocks trade together in each backtest, as on the bot. Time grows with stocks × days × settings tried, so start with 5-10 stocks.
          </p>
        </div>

        <div className="space-y-3 rounded-lg border border-slate-800 p-3">
          <p className="text-xs font-semibold text-slate-200">2. How it is judged</p>
          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
            <label className="inline-flex items-center gap-1.5">Tune on
              <input type="number" min={3} max={100} value={train} disabled={running} onChange={(e) => setTrain(Number(e.target.value) || 20)} className={clsx(field, "w-16")} /> days
            </label>
            <label className="inline-flex items-center gap-1.5">then trade the next
              <input type="number" min={1} max={60} value={test} disabled={running} onChange={(e) => setTest(Number(e.target.value) || 5)} className={clsx(field, "w-16")} /> days
            </label>
            <label className="inline-flex items-center gap-1.5" title="Off: each step tunes on the latest days only (what works now). On: each step tunes on every day from the first (steadier, slower to notice a change).">
              <input type="checkbox" checked={anchored} disabled={running} onChange={(e) => setAnchored(e.target.checked)} /> Tune on every day so far
            </label>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
            <label className="inline-flex items-center gap-1.5">Best means
              <select value={judge} disabled={running} onChange={(e) => setJudge(e.target.value as "SHARPE" | "NET")} className={field}>
                <option value="SHARPE">The steadiest profit (Sharpe ratio)</option>
                <option value="NET">The most P&amp;L after charges</option>
              </select>
            </label>
            <label className="inline-flex items-center gap-1.5">Each day is walked
              <select value={step} disabled={running} onChange={(e) => setStep(e.target.value as "EXACT" | "FAST")} className={field}
                title="Faster: 20-second steps while a trade is open or an order waits (each minute's open, high and low are still walked, so every stop and target is seen) and whole minutes while nothing is held. Exactly as a backtest: its own 10-second steps, the same trades as the Backtests tab, about 2-3 times slower.">
                <option value="FAST">Faster (about 2-3×)</option>
                <option value="EXACT">Exactly as a backtest</option>
              </select>
            </label>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
            <label className="inline-flex items-center gap-1.5">Most settings to try
              <input type="number" min={2} max={view?.limits.candidates ?? 200} value={maxCands} disabled={running} onChange={(e) => setMaxCands(Number(e.target.value) || 40)} className={clsx(field, "w-20")} />
            </label>
            <label className="inline-flex items-center gap-1.5" title="How many backtests run side by side. 0 = by itself: every CPU but one.">CPUs to use
              <select value={workers} disabled={running} onChange={(e) => setWorkers(Number(e.target.value))} className={field}>
                <option value={0}>By itself ({view?.workers ?? 1})</option>
                {Array.from({ length: view?.cpus ?? 1 }, (_, i) => i + 1).map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </label>
            <label className="inline-flex items-center gap-1.5">Name
              <input value={label} disabled={running} onChange={(e) => setLabel(e.target.value)} maxLength={80} placeholder="optional" className={clsx(field, "w-40")} />
            </label>
          </div>
          <p className="text-[11px] leading-snug text-slate-400">
            Fewer settings tried = a more trustworthy answer: every extra try is another chance for luck to win. The first try is always the bot as it is now.
          </p>
        </div>
      </div>

      <div className="mt-4 rounded-lg border border-slate-800 p-3">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <p className="text-xs font-semibold text-slate-200">3. Settings to search</p>
          <fieldset className="flex flex-wrap items-center gap-3 text-xs text-slate-300" disabled={running}>
            <legend className="sr-only">How to search</legend>
            <label className="inline-flex items-center gap-1.5">
              <input type="radio" name="wf-search" checked={!climbing} onChange={() => setSearch("GRID")} />
              Every combination (up to {view?.limits.params ?? 6} settings)
            </label>
            <label className="inline-flex items-center gap-1.5" title="Like the Strategy lab's best found: each value is tried on its own, then the ones that helped are added one at a time on top of the best so far, until nothing adds more.">
              <input type="radio" name="wf-search" checked={climbing} onChange={() => setSearch("CLIMB")} />
              Find the best (any number of settings) <NewTag id="walk-forward-best" />
            </label>
          </fieldset>
          <span className="inline-flex gap-1">
            <button type="button" disabled={running} onClick={tickAll}
              className="rounded border border-violet-500/50 px-2 py-1 text-[11px] text-violet-200 hover:bg-violet-500/10 disabled:opacity-50">
              Tick all and find the best
            </button>
            <button type="button" disabled={running} onClick={() => setPicked({})}
              className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300 hover:border-slate-500 disabled:opacity-50">
              Untick all
            </button>
          </span>
        </div>
        <p className="mt-1 text-[11px] leading-snug text-slate-400">
          {climbing
            ? `Find the best: each value ticked is backtested on its own first (${alone} settings), then the ones that helped are combined one at a time on top of the best so far (up to ${view?.limits.climb_steps ?? 8} steps), until nothing adds more or "Most settings to try" is used up.`
            : "Every combination of the values ticked is tried, a random sample when there are too many."}
        </p>
        {hand ? (
          <p className="mt-2 flex flex-wrap items-center gap-2 rounded border border-sky-500/30 bg-sky-500/10 p-2 text-xs text-sky-100">
            {hand.sets.length} set(s) handed over from {hand.from}: {hand.sets.map((s) => s.label).join("; ")}. They are tried whole, next to the bot as it is now.
            <button type="button" onClick={() => setHand(null)} className="rounded border border-sky-400/40 px-2 py-0.5 text-[11px] hover:bg-sky-500/20">Remove</button>
          </p>
        ) : null}
        <div className="mt-2 grid gap-x-6 gap-y-3 md:grid-cols-2 xl:grid-cols-3">
          {Object.entries(groups).map(([group, list]) => (
            <fieldset key={group} className="space-y-1.5">
              <legend className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">{group}</legend>
              {list.map((k) => {
                const on = picked[k.field] != null;
                return (
                  <div key={k.field} className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
                    <label className="inline-flex items-center gap-1.5">
                      <input type="checkbox" checked={on} disabled={running}
                        onChange={(e) => setPicked((p) => {
                          const next = { ...p };
                          if (e.target.checked) next[k.field] = k.values.map(show).join(", ");
                          else delete next[k.field];
                          return next;
                        })} />
                      {k.label}
                    </label>
                    <span className="text-[11px] text-slate-500">now {show(view?.now[k.field])}</span>
                    {on ? (
                      <input value={picked[k.field]} disabled={running} aria-label={`Values to try for ${k.label}`}
                        onChange={(e) => setPicked((p) => ({ ...p, [k.field]: e.target.value }))} className={clsx(field, "w-44 font-mono")} />
                    ) : null}
                  </div>
                );
              })}
            </fieldset>
          ))}
        </div>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-3">
        {running ? (
          <button type="button" onClick={() => void act(() => smaApi.walkForwardStop())}
            className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3 py-2 text-sm font-semibold text-white hover:bg-rose-500">
            <Square size={15} /> Stop
          </button>
        ) : (
          <button type="button" disabled={busy || problems.length > 0} onClick={() => void start()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-2 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50">
            {busy ? <Loader2 size={15} className="animate-spin" /> : <Play size={15} />} Start the search
          </button>
        )}
        <p className="text-xs text-slate-300">
          {climbing ? <>up to </> : null}{tries} setting(s) × {days} trading days = <span className="font-semibold text-slate-100">{replays.toLocaleString("en-IN")} backtest days</span> of {symbols.length} stock(s) on {useWorkers} CPU(s)
          {eta ? <> · about <span className="font-semibold text-slate-100">{dur(eta)}</span> (from the last search&apos;s pace)</> : null}
          {folds ? <> · {folds} step(s), {Math.max(0, days - train)} unseen days</> : null}
          {climbing ? <> · {alone} on their own first, the rest for combining</> : null}
          {!climbing && params.length && grid > maxCands ? <> · the {grid.toLocaleString("en-IN")} combinations are sampled down to {maxCands}</> : null}
        </p>
      </div>
      {!running && problems.length ? <p className="mt-2 text-xs text-amber-300">{problems[0]}</p> : null}
      {note ? <p className="mt-2 rounded border border-slate-700 bg-base/60 p-2 text-xs text-slate-200" role="status">{note}</p> : null}

      {view?.jobs.length ? (
        <div className="mt-5 overflow-x-auto rounded-lg border border-slate-800">
          <table className="w-full min-w-[760px] text-xs">
            <caption className="px-3 py-2 text-left text-xs font-semibold text-slate-200">Searches (the last {view.jobs.length})</caption>
            <thead className="bg-slate-900/60 text-slate-400">
              <tr>
                <th className="px-2 py-1.5 text-left">Search</th>
                <th className="px-2 py-1.5 text-left">Bot · stocks · days</th>
                <th className="px-2 py-1.5 text-left">Progress</th>
                <th className="px-2 py-1.5 text-left">Answer</th>
                <th className="px-2 py-1.5" />
              </tr>
            </thead>
            <tbody>
              {view.jobs.map((j: WfBrief) => {
                const pct = j.total ? Math.round((100 * j.done) / j.total) : 0;
                const vv = j.verdict ? VERDICT[j.verdict] : null;
                return (
                  <tr key={j.id} className={clsx("border-t border-slate-800", j.id === shownId && "bg-sky-500/10")}>
                    <td className="px-2 py-1.5">
                      <button type="button" onClick={() => setOpenId(j.id)} className="text-left font-medium text-sky-300 hover:underline">
                        #{j.id}{j.label ? ` ${j.label}` : ""}
                      </button>
                      <p className="text-[11px] text-slate-500">{j.created.slice(0, 16).replace("T", " ")}</p>
                    </td>
                    <td className="px-2 py-1.5 text-slate-300">Bot {j.bot} · {j.symbols.length} stock(s) · {j.days.length || "?"} days · {j.candidates} settings{j.search === "CLIMB" ? " (find the best)" : ""} · tune {j.train} / test {j.test}</td>
                    <td className="px-2 py-1.5 text-slate-300">
                      {j.status === "RUNNING" ? (
                        <>
                          <div className="h-1.5 w-40 overflow-hidden rounded bg-slate-800" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={`Search ${j.id} progress`}>
                            <div className="h-full bg-sky-500" style={{ width: `${pct}%` }} />
                          </div>
                          <p className="mt-1 text-[11px]">{j.note || "Starting…"}{j.eta_sec != null ? ` · about ${dur(j.eta_sec)} left` : ""}</p>
                        </>
                      ) : (
                        <>
                          <span className={clsx(j.status === "DONE" ? "text-emerald-300" : j.status === "FAILED" ? "text-rose-300" : "text-amber-300")}>
                            {j.status === "DONE" ? "Finished" : j.status === "FAILED" ? "Failed" : j.status === "STOPPED" ? "Stopped" : "Interrupted"}
                          </span>
                          {j.status !== "DONE" ? <span className="text-[11px]"> · {j.done} of {j.total}</span> : null}
                          {j.note ? <p className="text-[11px] text-slate-400">{j.note}</p> : null}
                        </>
                      )}
                    </td>
                    <td className={clsx("px-2 py-1.5", vv?.text ?? "text-slate-400")}>{vv?.title ?? "—"}</td>
                    <td className="whitespace-nowrap px-2 py-1.5 text-right">
                      {["STOPPED", "INTERRUPTED", "FAILED"].includes(j.status) && j.done < j.total ? (
                        <button type="button" disabled={running} onClick={() => void act(() => smaApi.walkForwardResume(j.id))}
                          className="mr-1 inline-flex items-center gap-1 rounded border border-slate-600 px-2 py-0.5 text-[11px] text-slate-200 hover:border-sky-400 disabled:opacity-50">
                          <RotateCcw size={12} /> Resume
                        </button>
                      ) : null}
                      {j.status !== "RUNNING" ? (
                        <button type="button" aria-label={`Delete search ${j.id}`} onClick={() => { if (window.confirm(`Delete search #${j.id}?`)) void act(() => smaApi.walkForwardDelete(j.id)); }}
                          className="inline-flex items-center rounded border border-slate-700 p-1 text-slate-400 hover:border-rose-400 hover:text-rose-300">
                          <Trash2 size={12} />
                        </button>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}

      {job && job.id === shownId && job.report ? <Result job={job} mode={job.bot === bot ? mode : null} onUsed={setNote} /> : null}

      <details className="mt-4 text-xs text-slate-400">
        <summary className="cursor-pointer text-slate-300">What a backtest here does not play</summary>
        <ul className="mt-2 list-disc space-y-1 pl-5 leading-relaxed">
          <li>One bot on its own: the hand-offs to other bots, the fast-mover hand-off to Bot 5 and the all-bots day target, loss quit and safety net are not played. The bot&apos;s own daily loss limit is.</li>
          <li>The practice wallet is not used (every trade gets its full quantity).</li>
          <li>The 52-week-high check needs Groww and is not read; a bot using it takes no trades here.</li>
          <li>The executed buy / sell split is read from each candle&apos;s shape, as on any day older than ten days.</li>
          <li>&quot;Find the best numbers&quot; for the all-bots safety net judges every bot together and is not searched here.</li>
        </ul>
      </details>
    </section>
  );
}
