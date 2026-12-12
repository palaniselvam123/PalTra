"use client";

import clsx from "clsx";
import { Loader2, ShieldCheck } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { money } from "@/lib/format";
import type { LabWalkForward as Result } from "@/lib/smaApi";

/** "Is it real?" on the Strategy lab: the best-found search repeated on earlier days only and judged on the days after
 * (walk-forward), the chance the pick is overfit and a luck test (walk_forward.py). Display only. */

const VERDICT: Record<Result["verdict"], { text: string; tone: string }> = {
  REAL: { text: "Looks real", tone: "text-emerald-300 ring-emerald-400/40 bg-emerald-500/10" },
  LIKELY: { text: "Probably real", tone: "text-emerald-300 ring-emerald-400/30 bg-emerald-500/5" },
  UNCLEAR: { text: "Cannot tell", tone: "text-amber-300 ring-amber-400/40 bg-amber-500/10" },
  LUCK: { text: "Probably luck", tone: "text-rose-300 ring-rose-400/40 bg-rose-500/10" },
  FEW: { text: "Too few days", tone: "text-slate-300 ring-slate-500/40 bg-slate-500/10" },
};

const day = (d: string) => d.slice(5);
const signed = (v: number) => <b className={clsx("tabular-nums", v >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(v, true)}</b>;

export function LabWalkForward({
  res,
  stale,
  busy,
  onRun,
  onUse,
}: {
  res: Result | null;
  /** The ticks changed since it was worked out. */
  stale: boolean;
  busy: boolean;
  onRun: () => void;
  /** Put the changes that kept being picked on the ticks. */
  onUse: () => void;
}) {
  const v = res ? VERDICT[res.verdict] : null;
  return (
    <div id="lab-walk-forward" className="scroll-mt-24 space-y-2 rounded-lg border border-slate-700 bg-base/60 p-3 text-xs">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <span className="inline-flex items-center gap-1 font-semibold text-slate-200">
          <ShieldCheck size={13} /> Is it real, or luck? <NewTag id="lab-walk-forward" link={false} />
        </span>
        {v ? <span className={clsx("rounded px-2 py-0.5 font-semibold ring-1 ring-inset", v.tone)}>{v.text}</span> : null}
        {res && stale ? <span className="text-amber-300">The ticks changed: test again.</span> : null}
        <button
          type="button"
          onClick={onRun}
          disabled={busy}
          className="inline-flex items-center gap-1 rounded-md px-2 py-1 font-semibold text-accentSky ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : <ShieldCheck size={12} />} {busy ? "Testing (can take a few minutes)…" : res ? "Test again" : "Test it"}
        </button>
      </div>
      <p className="text-slate-400">
        The best found is picked using the same days it is then measured on, so it always looks good. This test picks the rules from
        the earlier days only, then measures them on the days after, which the search never saw, and repeats that through the run.
      </p>
      {res ? (
        <>
          <ul className="list-disc space-y-1 pl-4 text-slate-200">
            {res.answer.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          {res.walk.folds.length ? (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[640px] text-left">
                <thead className="text-slate-400">
                  <tr>
                    <th className="py-1 pr-3 font-medium">Picked from</th>
                    <th className="py-1 pr-3 font-medium">Tested on (unseen)</th>
                    <th className="py-1 pr-3 text-right font-medium">Picked rules</th>
                    <th className="py-1 pr-3 text-right font-medium">Rules as they are</th>
                    <th className="py-1 pr-3 text-right font-medium" title="The best found, picked using these same days: flattering.">With hindsight</th>
                    <th className="py-1 font-medium">What the search changed</th>
                  </tr>
                </thead>
                <tbody className="text-slate-300">
                  {res.walk.folds.map((f) => (
                    <tr key={f.test_from} className="border-t border-slate-800 align-top">
                      <td className="py-1 pr-3 tabular-nums">{day(f.train_from)} to {day(f.train_to)} ({f.train_days} d)</td>
                      <td className="py-1 pr-3 tabular-nums">{day(f.test_from)} to {day(f.test_to)} ({f.test_days} d)</td>
                      <td className="py-1 pr-3 text-right">{signed(f.picked)}</td>
                      <td className="py-1 pr-3 text-right">{signed(f.now)}</td>
                      <td className="py-1 pr-3 text-right">{f.hindsight == null ? "—" : signed(f.hindsight)}</td>
                      <td className="py-1 text-slate-400">{f.steps.length ? f.steps.map((s) => s.label).join(" · ") : "nothing (kept the rules)"}</td>
                    </tr>
                  ))}
                  <tr className="border-t border-slate-700 font-semibold text-slate-200">
                    <td className="py-1 pr-3" colSpan={2}>All {res.walk.tested_days} unseen days</td>
                    <td className="py-1 pr-3 text-right">{signed(res.walk.picked)}</td>
                    <td className="py-1 pr-3 text-right">{signed(res.walk.now)}</td>
                    <td className="py-1 pr-3 text-right">{res.walk.hindsight == null ? "—" : signed(res.walk.hindsight)}</td>
                    <td className="py-1 font-normal text-slate-400">After charges.</td>
                  </tr>
                </tbody>
              </table>
            </div>
          ) : null}
          <div className="flex flex-wrap gap-x-5 gap-y-1 text-slate-400">
            <span>{res.days} trading days · {res.sets_tried} rule sets compared</span>
            {res.overfit ? (
              <span title="The days are cut into blocks. For every way of splitting the blocks in two, the set that was best on one half is looked up on the other half. This is how often it landed in the bottom half there.">
                Chance the pick is overfit: <b className="text-slate-200">{Math.round(res.overfit.pbo * 100)}%</b> ({res.overfit.splits} splits)
              </span>
            ) : null}
            {res.luck ? (
              <span title="The days are reshuffled thousands of times with every set's edge taken away. This is how often the best of them still looked this good.">
                Luck test: <b className="text-slate-200">{Math.round(res.luck.p * 100)}%</b> by chance
              </span>
            ) : null}
            {res.walk.efficiency != null ? (
              <span title="P&L a day on the unseen days ÷ P&L a day on the days the rules were picked from. Near 1 = it carried over; near 0 = it did not.">
                Carried over: <b className="text-slate-200">{Math.round(res.walk.efficiency * 100)}%</b>
              </span>
            ) : null}
            {res.steady ? <span>Green days with the best found: {res.steady.green_days} of {res.steady.days}</span> : null}
          </div>
          {res.walk.stable.length ? (
            <p className="text-slate-400">
              Picked again and again: {res.walk.stable.slice(0, 6).map((s) => `${s.label} (${s.folds} of ${res.walk.folds.length})`).join(" · ")}
            </p>
          ) : null}
          {res.robust && !stale ? (
            <div className="flex flex-wrap items-center gap-2 text-slate-300">
              <span>
                Only the changes picked in more than half the stretches: {signed(res.robust.net)} on all days (rules now {money(res.now_net, true)}, best found {money(res.best.net, true)}).
              </span>
              <button type="button" onClick={onUse} className="rounded-md px-2 py-1 font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10">
                Use these
              </button>
            </div>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
