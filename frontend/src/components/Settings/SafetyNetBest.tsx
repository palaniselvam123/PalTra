"use client";

import { useState } from "react";
import clsx from "clsx";
import { Loader2, Wand2 } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import type { ReactNode } from "react";
import { inr, smaApi, type BestNumbers, type BestSet, type DayTslRuleSet, type EmergencyQuit, type SafetyNetJudge, type SafetyNetRule } from "@/lib/smaApi";

const JUDGES: { key: SafetyNetJudge; title: string; text: string }[] = [
  { key: "MOST", title: "Most profit", text: "The most P&L over all the days." },
  { key: "SAFEST", title: "Smallest loss", text: "Loses the least on its worst day." },
  { key: "BALANCED", title: "Good and steady", text: "The most P&L of the sets that beat holding, in both halves of the days too, with no worse worst day." },
];

/** The numbers in plain words: "quit at -₹4,000 · from +₹5,000 keep 70 % · from +₹10,000 keep 75 %". */
export function ruleText(r: SafetyNetRule): string {
  const parts = [r.stop > 0 ? `quit at -${inr(r.stop)}` : "no loss quit", `from +${inr(r.start)} keep ${r.keep} %`];
  if (r.start2 > 0) parts.push(`from +${inr(r.start2)} keep ${r.keep2} %`);
  if (r.from) parts.push(`not before ${r.from}`);
  if (r.strong_at && (r.strong_rs ?? 0) > 0) parts.push(`best +${inr(r.strong_rs ?? 0)} by ${r.strong_at} → keep ${r.strong_keep ?? 50} %`);
  return parts.join(" · ");
}

/** The day trailing stop's numbers in plain words: "starts -₹5,000 · up ₹1,000 for each ₹1,000 the best gains". */
export function tslText(r: DayTslRuleSet): string {
  return `starts -${inr(r.sl)} · up ${inr(r.move)} for each ${inr(r.step)} the best gains`;
}

type Column<R> = { head: string; cell: (rule: R) => ReactNode };

/**
 * "Find the best numbers" for the profit safety net (all_bots_guard.best_numbers): loss quit, start, keep % and a
 * second step. "Use these" fills the form (and plays that set day by day); Save applies. Read-only.
 * The emergency loss quit (all_bots_guard.emergency_quit) is added to a picked set that has no loss quit while its
 * tick is on; `onLoss` puts just that amount in the form.
 */
export function SafetyNetBest({
  source,
  run,
  onUse,
  onLoss,
}: {
  source: "market" | "replay";
  run: number | null;
  onUse: (rule: SafetyNetRule) => void;
  onLoss: (stop: number) => void;
}) {
  const [addIt, setAddIt] = useState(true);
  return (
    <BestNumbersPanel<SafetyNetRule>
      tag="safety-net-best"
      what="the loss quit, the profit that starts the net, the % kept, a second step; then, on the best of those, a time before which it waits and its own % on strong-start days"
      ready={source === "market" || Boolean(run)}
      load={(judge) => smaApi.findProfitNet({ source, run: source === "replay" ? (run ?? undefined) : undefined, judge })}
      describe={ruleText}
      columns={[
        { head: "Loss quit", cell: (r) => (r.stop > 0 ? `-${inr(r.stop)}` : "none") },
        { head: "Net from", cell: (r) => inr(r.start) },
        { head: "Keep", cell: (r) => `${r.keep} %` },
        { head: "Then from", cell: (r) => (r.start2 > 0 ? inr(r.start2) : "—") },
        { head: "Keep", cell: (r) => (r.start2 > 0 ? `${r.keep2} %` : "—") },
        { head: "Not before", cell: (r) => r.from || "—" },
        {
          head: "Strong start",
          cell: (r) => (r.strong_at && (r.strong_rs ?? 0) > 0 ? `+${inr(r.strong_rs ?? 0)} by ${r.strong_at} → ${r.strong_keep} %` : "—"),
        },
      ]}
      optionColumns={[
        { head: "Close nothing before", cell: (r) => r.from || "any time" },
        { head: "Strong start: best by", cell: (r) => (r.strong_at && (r.strong_rs ?? 0) > 0 ? `+${inr(r.strong_rs ?? 0)} by ${r.strong_at}` : "off") },
        { head: "then keep", cell: (r) => (r.strong_at && (r.strong_rs ?? 0) > 0 ? `${r.strong_keep} %` : "—") },
      ]}
      extra={(best) => (best.emergency ? <EmergencyBox quit={best.emergency} addIt={addIt} onAddIt={setAddIt} onLoss={onLoss} /> : null)}
      onUse={(rule, best) => onUse(addIt && rule.stop <= 0 && best?.emergency ? { ...rule, stop: best.emergency.stop } : rule)}
    />
  );
}

/** The suggested emergency loss quit, and why the best sets have no tighter one. */
function EmergencyBox({
  quit,
  addIt,
  onAddIt,
  onLoss,
}: {
  quit: EmergencyQuit;
  addIt: boolean;
  onAddIt: (v: boolean) => void;
  onLoss: (stop: number) => void;
}) {
  return (
    <section aria-label="Emergency loss quit" className="mt-2 rounded-md border border-amber-400/40 bg-amber-500/10 p-2 text-xs">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="inline-flex items-center gap-1 text-sm font-semibold text-slate-100">
          Emergency loss quit: <span className="font-mono">-{inr(quit.stop, 0)}</span> <NewTag id="emergency-loss-quit" link={false} />
        </span>
        <button
          type="button"
          onClick={() => onLoss(quit.stop)}
          className="min-h-8 rounded-md px-2 font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10"
        >
          Put only this in the form
        </button>
      </div>
      <p className="mt-1 text-slate-300">
        The lowest any of these {quit.days} days went was <span className="font-mono">{inr(quit.deepest, 0)}</span>
        {quit.day ? ` (${quit.day})` : ""}. This sits beyond it, so it would have closed none of them and cost nothing; it only stops a day worse
        than any seen here. Sized for the quantity of these days: set it again if you trade bigger or smaller. A fast fall can close below it.
      </p>
      <label className="mt-1.5 flex items-center gap-1.5 text-slate-200">
        <input type="checkbox" checked={addIt} onChange={(e) => onAddIt(e.target.checked)} className="accent-violet-400" />
        Add it when I press &quot;Use these&quot; on a set with no loss quit
      </label>
      {quit.tighter.length > 0 ? (
        <details className="mt-1.5 text-slate-300">
          <summary className="cursor-pointer font-semibold">What would a tighter one have done?</summary>
          <ul className="mt-1 space-y-0.5">
            {quit.tighter.map((t) => (
              <li key={t.stop}>
                <span className="font-mono">-{inr(t.stop, 0)}</span>: closed {t.closed} day{t.closed === 1 ? "" : "s"} early,{" "}
                <span className={clsx("font-mono", t.diff > 0 ? "text-emerald-300" : t.diff < 0 ? "text-rose-300" : "")}>
                  {t.diff > 0 ? "+" : ""}
                  {inr(t.diff, 0)}
                </span>{" "}
                against holding
              </li>
            ))}
          </ul>
          <p className="mt-1 text-slate-400">The loss quit on its own, without the safety net.</p>
        </details>
      ) : null}
    </section>
  );
}

/**
 * "Find the best numbers" for the trailing stop on the day's P&L (all_bots_guard.best_tsl): the start under ₹0, the
 * step and the move, in ₹. "Use these" fills the form; its chart plays the set at once; Save applies. Read-only.
 */
export function DayTslBest({ source, run, days, onUse }: { source: "market" | "replay"; run: number | null; days: number; onUse: (rule: DayTslRuleSet) => void }) {
  return (
    <BestNumbersPanel<DayTslRuleSet>
      tag="day-tsl-best"
      what="where the stop starts under ₹0, how much the best must gain, and how far the stop moves up"
      ready={source === "market" || Boolean(run)}
      load={(judge) =>
        smaApi.findDayTsl({ source, run: source === "replay" ? (run ?? undefined) : undefined, days: source === "market" ? days : undefined, judge })
      }
      describe={tslText}
      columns={[
        { head: "Starts under ₹0", cell: (r) => `-${inr(r.sl)}` },
        { head: "Each time the best gains", cell: (r) => inr(r.step) },
        { head: "Move up by", cell: (r) => inr(r.move) },
      ]}
      onUse={onUse}
    />
  );
}

/** The shared panel: Best by, Work it out, the three picks and the best sets, with "Use these" on each. */
export function BestNumbersPanel<R>({
  tag,
  what,
  on = "the same days as above",
  against = "holding every trade to the close",
  useNote = " and shows that set day by day below, next to holding every trade to the close",
  ready,
  load,
  describe,
  columns,
  optionColumns,
  extra,
  onUse,
}: {
  tag: string;
  what: string;
  /** What the sets are played on, in words (default: "the same days as above"). */
  on?: string;
  /** What is compared with, in words (default: "holding every trade to the close"). */
  against?: string;
  /** What "Use these" does besides filling the form. */
  useNote?: string;
  ready: boolean;
  load: (judge: SafetyNetJudge) => Promise<BestNumbers<R>>;
  describe: (rule: R) => string;
  columns: Column<R>[];
  /** Columns for the options table (the safety net only). */
  optionColumns?: Column<R>[];
  /** Shown above the picks (the safety net's emergency loss quit). */
  extra?: (best: BestNumbers<R>) => ReactNode;
  onUse: (rule: R, best: BestNumbers<R> | null) => void;
}) {
  const [judge, setJudge] = useState<SafetyNetJudge>("BALANCED");
  const [best, setBest] = useState<BestNumbers<R> | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const find = async (j: SafetyNetJudge = judge) => {
    setBusy(true);
    setError(null);
    try {
      setBest(await load(j));
    } catch (err: unknown) {
      setBest(null);
      setError(err instanceof Error ? err.message : "Could not work it out");
    } finally {
      setBusy(false);
    }
  };

  const hold = best?.hold;
  const use = (rule: R) => onUse(rule, best);
  return (
    <div className="mt-3 rounded-md border border-emerald-500/30 bg-emerald-500/5 p-3">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="inline-flex items-center gap-1 text-sm font-semibold text-slate-100">
          Find the best numbers <NewTag id={tag} link={false} />
        </span>
        <label className="inline-flex items-center gap-1 text-slate-400">
          Best by
          <select
            value={judge}
            onChange={(e) => {
              const j = e.target.value as SafetyNetJudge;
              setJudge(j);
              if (best) void find(j);
            }}
            className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100"
          >
            {JUDGES.map((j) => (
              <option key={j.key} value={j.key}>
                {j.title}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          onClick={() => void find()}
          disabled={busy || !ready}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10 disabled:opacity-50"
        >
          {busy ? <Loader2 size={13} className="animate-spin" /> : <Wand2 size={13} />} {best ? "Work it out again" : "Work it out"}
        </button>
      </div>
      <p className="mt-1 text-xs text-slate-400">
        Tries many sets of the numbers ({what}) on {on},
        minute by minute, and shows the best. Sets that would never have switched on are left out: they are the same as holding. &quot;Use these&quot; fills the form{useNote};
        press Save to apply.
      </p>
      {error ? <p className="mt-2 text-xs text-rose-300">{error}</p> : null}
      {best?.note ? <p className="mt-2 text-xs text-amber-200">{best.note}</p> : null}
      {best && hold && !best.note ? (
        <>
          <p className="mt-2 text-sm text-slate-200">
            Tried {best.tried.toLocaleString("en-IN")} sets on {best.days} days. {against.charAt(0).toUpperCase() + against.slice(1)} made{" "}
            <b className="font-mono">{inr(hold.total)}</b> (worst day <span className="font-mono">{inr(hold.worst)}</span>, {hold.losing_days} losing day
            {hold.losing_days === 1 ? "" : "s"}).
          </p>
          {!best.beats_hold ? (
            <p className="mt-1 rounded-md border border-amber-400/40 bg-amber-500/10 px-2 py-1 text-xs text-amber-100">
              On these days no set of numbers made more than {against}: every set that closed a day early gave
              money back. The picks below still show which numbers cost the least, and &quot;Smallest loss&quot; how much would have been
              saved on the worst day.
            </p>
          ) : null}
          {extra?.(best)}
          <div className="mt-2 grid gap-2 md:grid-cols-3">
            {JUDGES.map((j) => {
              const p = best.picks[j.key];
              return (
                <div key={j.key} className={clsx("rounded-md border p-2 text-xs", j.key === judge ? "border-emerald-400/50 bg-emerald-500/10" : "border-white/10")}>
                  <div className="font-semibold text-slate-100">{j.title}</div>
                  <div className="text-[11px] text-slate-500">{j.text}</div>
                  {p ? (
                    <>
                      <div className="mt-1 text-slate-300">{describe(p.rule)}</div>
                      <div className="mt-1 font-mono text-slate-200">
                        {inr(p.with_net)}{" "}
                        <span className={clsx("font-semibold", p.diff > 0 ? "text-emerald-300" : p.diff < 0 ? "text-rose-300" : "text-slate-400")}>
                          ({p.diff >= 0 ? "+" : ""}
                          {inr(p.diff)})
                        </span>
                      </div>
                      <div className="text-slate-400">
                        worst day <span className="font-mono">{inr(p.worst)}</span> · {p.losing_days} losing · closed {p.closed_early} early
                      </div>
                      <button
                        type="button"
                        onClick={() => use(p.rule)}
                        className="mt-1.5 rounded-md px-2 py-1 font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10"
                      >
                        Use these
                      </button>
                    </>
                  ) : (
                    <div className="mt-1 text-slate-400">No set beat holding overall and in both halves of the days without a worse worst day.</div>
                  )}
                </div>
              );
            })}
          </div>
          {best.rows.length > 0 ? (
            <SetTable
              caption={`The best ${best.rows.length} sets by ${JUDGES.find((j) => j.key === best.judge)?.title.toLowerCase()}`}
              columns={columns}
              rows={best.rows}
              onUse={use}
            />
          ) : null}
          {best.options && optionColumns ? (
            <div className="mt-4">
              <h5 className="text-xs font-semibold text-slate-100">The options on the best set</h5>
              <p className="mt-0.5 text-xs text-slate-400">
                The best set above ({describe(best.options.base.rule)}) as it is, then {best.options.tried} combinations of
                &quot;close nothing before&quot; and strong-start played on it, best first. Each row is that set with only the options changed;
                compare its total and worst day with the first row.
              </p>
              <SetTable
                caption="The best set with each option combination"
                columns={optionColumns}
                rows={[best.options.base, ...best.options.rows]}
                first="as is"
                onUse={use}
              />
            </div>
          ) : null}
          <p className="mt-2 text-[11px] text-slate-500">
            Before charges, on the P&amp;L logged once a minute. The best set on past days is not a promise for the next ones: the &quot;Good and
            steady&quot; pick, which also wins in both halves of the days, is less likely to be luck.
          </p>
        </>
      ) : null}
    </div>
  );
}

/** One table of sets: the rule's columns, the result columns and "Use these". `first` labels the first row. */
function SetTable<R>({
  caption,
  columns,
  rows,
  first,
  onUse,
}: {
  caption: string;
  columns: Column<R>[];
  rows: BestSet<R>[];
  first?: string;
  onUse: (rule: R) => void;
}) {
  return (
    <div className="mt-3 overflow-x-auto">
      <table className="w-full min-w-[720px] text-left text-xs">
        <caption className="pb-1 text-left text-slate-400">{caption}</caption>
        <thead className="text-slate-400">
          <tr>
            {columns.map((c, i) => (
              <th key={i} className="py-1 pr-3 font-medium">
                {c.head}
              </th>
            ))}
            <th className="py-1 pr-3 font-medium">With these</th>
            <th className="py-1 pr-3 font-medium">vs holding</th>
            <th className="py-1 pr-3 font-medium">Worst day</th>
            <th className="py-1 pr-3 font-medium">Losing days</th>
            <th className="py-1 pr-3 font-medium">Both halves</th>
            <th className="py-1 pr-3 font-medium">
              <span className="sr-only">Use</span>
            </th>
          </tr>
        </thead>
        <tbody className="font-mono text-slate-200">
          {rows.map((r, i) => (
            <tr key={i} className={clsx("border-t border-white/5", first && i === 0 && "bg-white/5")}>
              {columns.map((c, k) => (
                <td key={k} className="py-1 pr-3">
                  {c.cell(r.rule)}
                  {first && i === 0 && k === 0 ? <span className="ml-1 font-sans text-slate-400">({first})</span> : null}
                </td>
              ))}
              <td className="py-1 pr-3">{inr(r.with_net)}</td>
              <td className={clsx("py-1 pr-3", r.diff > 0 ? "text-emerald-300" : r.diff < 0 ? "text-rose-300" : "")}>
                {r.diff >= 0 ? "+" : ""}
                {inr(r.diff)}
              </td>
              <td className="py-1 pr-3">{inr(r.worst)}</td>
              <td className="py-1 pr-3">{r.losing_days}</td>
              <td className="py-1 pr-3 font-sans">{r.holds ? "yes" : "no"}</td>
              <td className="py-1 pr-3 font-sans">
                <button type="button" onClick={() => onUse(r.rule)} className="text-emerald-300 hover:underline">
                  Use these
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
