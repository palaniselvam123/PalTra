"use client";

import { useState } from "react";
import clsx from "clsx";
import { Loader2, Wand2 } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { inr, smaApi, type SafetyNetBest as Best, type SafetyNetJudge, type SafetyNetSet } from "@/lib/smaApi";

type Rule = SafetyNetSet["rule"];

const JUDGES: { key: SafetyNetJudge; title: string; text: string }[] = [
  { key: "MOST", title: "Most profit", text: "The most P&L over all the days." },
  { key: "SAFEST", title: "Smallest loss", text: "Loses the least on its worst day." },
  { key: "BALANCED", title: "Good and steady", text: "The most P&L of the sets that beat holding, in both halves of the days too, with no worse worst day." },
];

/** The numbers in plain words: "quit at -₹4,000 · from +₹5,000 keep 70 % · from +₹10,000 keep 75 %". */
export function ruleText(r: Rule): string {
  const parts = [r.stop > 0 ? `quit at -${inr(r.stop)}` : "no loss quit", `from +${inr(r.start)} keep ${r.keep} %`];
  if (r.start2 > 0) parts.push(`from +${inr(r.start2)} keep ${r.keep2} %`);
  return parts.join(" · ");
}

/**
 * "Find the best numbers" (backend all_bots_guard.best_numbers): many sets of loss quit, start, keep % and a second
 * step played on the same past days as "Try it", with three picks (most profit, smallest loss, good and steady) and
 * the best sets by the chosen judge. "Use these" only fills the form; Save applies them. Read-only.
 */
export function SafetyNetBest({ source, run, onUse }: { source: "market" | "replay"; run: number | null; onUse: (rule: Rule) => void }) {
  const [judge, setJudge] = useState<SafetyNetJudge>("BALANCED");
  const [best, setBest] = useState<Best | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const find = async (j: SafetyNetJudge = judge) => {
    setBusy(true);
    setError(null);
    try {
      setBest(await smaApi.findProfitNet({ source, run: source === "replay" ? (run ?? undefined) : undefined, judge: j }));
    } catch (err: unknown) {
      setBest(null);
      setError(err instanceof Error ? err.message : "Could not work it out");
    } finally {
      setBusy(false);
    }
  };

  const hold = best?.hold;
  return (
    <div className="mt-3 rounded-md border border-emerald-500/30 bg-emerald-500/5 p-3">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="inline-flex items-center gap-1 text-sm font-semibold text-slate-100">
          Find the best numbers <NewTag id="safety-net-best" link={false} />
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
          disabled={busy || (source === "replay" && !run)}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10 disabled:opacity-50"
        >
          {busy ? <Loader2 size={13} className="animate-spin" /> : <Wand2 size={13} />} {best ? "Work it out again" : "Work it out"}
        </button>
      </div>
      <p className="mt-1 text-xs text-slate-400">
        Tries many sets of the numbers (loss quit, the profit that starts the net, the % kept, a second step or none) on the same days as above,
        minute by minute, and shows the best. Sets that would never have switched on are left out: they are the same as holding. &quot;Use these&quot; fills the form; press Save to apply.
      </p>
      {error ? <p className="mt-2 text-xs text-rose-300">{error}</p> : null}
      {best?.note ? <p className="mt-2 text-xs text-amber-200">{best.note}</p> : null}
      {best && hold && !best.note ? (
        <>
          <p className="mt-2 text-sm text-slate-200">
            Tried {best.tried.toLocaleString("en-IN")} sets on {best.days} days. Holding every trade to the close made{" "}
            <b className="font-mono">{inr(hold.total)}</b> (worst day <span className="font-mono">{inr(hold.worst)}</span>, {hold.losing_days} losing day
            {hold.losing_days === 1 ? "" : "s"}).
          </p>
          {!best.beats_hold ? (
            <p className="mt-1 rounded-md border border-amber-400/40 bg-amber-500/10 px-2 py-1 text-xs text-amber-100">
              On these days no safety net made more than holding every trade to the close: every set that closed a day early gave money
              back. The picks below still show which numbers cost the least, and &quot;Smallest loss&quot; how much a loss quit would have
              saved on the worst day.
            </p>
          ) : null}
          <div className="mt-2 grid gap-2 md:grid-cols-3">
            {JUDGES.map((j) => {
              const p = best.picks[j.key];
              return (
                <div key={j.key} className={clsx("rounded-md border p-2 text-xs", j.key === judge ? "border-emerald-400/50 bg-emerald-500/10" : "border-white/10")}>
                  <div className="font-semibold text-slate-100">{j.title}</div>
                  <div className="text-[11px] text-slate-500">{j.text}</div>
                  {p ? (
                    <>
                      <div className="mt-1 text-slate-300">{ruleText(p.rule)}</div>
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
                        onClick={() => onUse(p.rule)}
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
            <div className="mt-3 overflow-x-auto">
              <table className="w-full min-w-[720px] text-left text-xs">
                <caption className="pb-1 text-left text-slate-400">The best {best.rows.length} sets by {JUDGES.find((j) => j.key === best.judge)?.title.toLowerCase()}</caption>
                <thead className="text-slate-400">
                  <tr>
                    <th className="py-1 pr-3 font-medium">Loss quit</th>
                    <th className="py-1 pr-3 font-medium">Net from</th>
                    <th className="py-1 pr-3 font-medium">Keep</th>
                    <th className="py-1 pr-3 font-medium">Then from</th>
                    <th className="py-1 pr-3 font-medium">Keep</th>
                    <th className="py-1 pr-3 font-medium">With the net</th>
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
                  {best.rows.map((r, i) => (
                    <tr key={i} className="border-t border-white/5">
                      <td className="py-1 pr-3">{r.rule.stop > 0 ? `-${inr(r.rule.stop)}` : "none"}</td>
                      <td className="py-1 pr-3">{inr(r.rule.start)}</td>
                      <td className="py-1 pr-3">{r.rule.keep} %</td>
                      <td className="py-1 pr-3">{r.rule.start2 > 0 ? inr(r.rule.start2) : "—"}</td>
                      <td className="py-1 pr-3">{r.rule.start2 > 0 ? `${r.rule.keep2} %` : "—"}</td>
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
