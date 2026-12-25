"use client";

import clsx from "clsx";
import { Loader2, Wand2 } from "lucide-react";
import { useMemo, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { pct } from "@/lib/format";
import { labMoney as money } from "@/lib/labCurrency";
import type { ChartIndicator, LabIndicatorRow, LabIndicators as LabIndicatorsResult } from "@/lib/smaApi";

/** The lab's rule name of an indicator (backend indicator_lib.PREFIX). */
export const IND = "i_";
export const isIndicatorRule = (name: string) => name.startsWith(IND);

const tone = (v: number) => (v > 0 ? "text-emerald-300" : v < 0 ? "text-rose-300" : "text-slate-300");

/** Groww's chart indicators in the Strategy lab (backend indicator_lib.py): tick any as an entry check or an exit,
 * read what each one is for, and let the lab try them alone and together ("Try every indicator"). */
export function LabIndicators({
  catalog,
  entries,
  exits,
  missing,
  onToggle,
  onUse,
  onClear,
  rec,
  stale,
  busy,
  onFind,
}: {
  catalog: ChartIndicator[];
  entries: string[];
  exits: string[];
  missing: Set<string>;
  onToggle: (kind: "entries" | "exits", name: string) => void;
  /** Replace the ticked entry checks with this set (the lab's other checks are already in it). */
  onUse: (entries: string[]) => void;
  onClear: () => void;
  rec: LabIndicatorsResult | null;
  stale: boolean;
  busy: boolean;
  onFind: () => void;
}) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const out = new Map<string, ChartIndicator[]>();
    for (const ind of catalog) {
      if (q && !`${ind.label} ${ind.about} ${ind.key}`.toLowerCase().includes(q)) continue;
      out.set(ind.group_label, [...(out.get(ind.group_label) ?? []), ind]);
    }
    return [...out.entries()];
  }, [catalog, query]);
  const tickedIn = entries.filter(isIndicatorRule).length;
  const tickedOut = exits.filter(isIndicatorRule).length;
  const unread = catalog.length > 0 && catalog.every((i) => missing.has(`entry:${IND}${i.key}`));
  if (!catalog.length) return null;

  return (
    <div id="lab-indicators" className="scroll-mt-24 space-y-3 rounded-lg border border-sky-500/30 bg-sky-500/5 p-3 text-xs">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <span className="inline-flex items-center gap-1 font-semibold text-slate-200">
          Groww chart indicators <NewTag id="lab-indicators" link={false} />
        </span>
        <span className="text-slate-400">
          {catalog.length} indicators · {tickedIn} ticked as entry checks · {tickedOut} as exits
        </span>
        <button
          type="button"
          onClick={onFind}
          disabled={busy || unread}
          className="inline-flex min-h-8 items-center gap-1 rounded-md bg-accentSky px-3 font-semibold text-on-accent hover:opacity-90 disabled:opacity-50"
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : <Wand2 size={12} />} Try every indicator
        </button>
        {tickedIn + tickedOut > 0 ? (
          <button type="button" onClick={onClear} className="text-accentSky hover:underline">
            Untick all indicators
          </button>
        ) : null}
      </div>
      <p className="text-slate-400">
        Each indicator is read the same simple way: it is <b className="text-slate-300">bullish</b>, <b className="text-slate-300">bearish</b> or has no view. As an{" "}
        <b className="text-slate-300">entry check</b> a trade is taken only when it agrees with the trade&apos;s side at the signal candle. As an{" "}
        <b className="text-slate-300">exit</b> the trade closes on the first candle it turns against the trade. &quot;Try every indicator&quot; tests each one alone and the
        best ones in pairs and threes, on top of the rules ticked below, and shows the P&amp;L each would have made on these days.
      </p>
      {unread ? (
        <p className="rounded-md bg-amber-500/10 px-3 py-2 text-amber-200 ring-1 ring-inset ring-amber-400/30">
          This run was read before the indicators were added. Press &quot;Read the days&quot; again with the same stocks and days (the candles are cached, so it is quick).
        </p>
      ) : null}

      {rec ? <Results rec={rec} stale={stale} onUse={onUse} /> : null}

      <details className="rounded-md bg-base/60 p-2 ring-1 ring-inset ring-slate-800" open={showAll} onToggle={(e) => setShowAll((e.target as HTMLDetailsElement).open)}>
        <summary className="cursor-pointer select-none font-semibold text-slate-200">Pick indicators by hand, and what each one is for</summary>
        <div className="mt-2 space-y-3">
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search (name or what it does)…"
            aria-label="Search indicators"
            className="w-full max-w-sm rounded border border-slate-700 bg-base px-2 py-1 text-xs text-slate-200"
          />
          {groups.map(([group, list]) => (
            <div key={group}>
              <div className="mb-1 font-semibold text-slate-300">{group}</div>
              <div className="overflow-x-auto">
                <table data-no-resize className="w-full min-w-[34rem] table-fixed text-left">
                  <thead className="text-slate-500">
                    <tr>
                      <th className="w-[32%] py-1 pr-2 font-normal">Indicator</th>
                      <th className="w-24 px-2 py-1 font-normal">Entry check</th>
                      <th className="w-16 px-2 py-1 font-normal">Exit</th>
                      <th className="py-1 pl-2 font-normal">How it is read</th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.map((ind) => {
                      const name = `${IND}${ind.key}`;
                      const gone = missing.has(`entry:${name}`);
                      return (
                        <tr key={ind.key} className="border-t border-slate-800/70 align-top">
                          <td className="py-1 pr-2">
                            <button type="button" onClick={() => setOpen(open === ind.key ? null : ind.key)} aria-expanded={open === ind.key} className="text-left text-slate-200 hover:underline">
                              {ind.label}
                            </button>
                            {open === ind.key ? <p className="mt-1 max-w-md text-slate-400">{ind.about}</p> : null}
                          </td>
                          <td className="px-2 py-1">
                            <input type="checkbox" aria-label={`${ind.label}: entry check`} checked={entries.includes(name)} disabled={gone && !entries.includes(name)} onChange={() => onToggle("entries", name)} />
                          </td>
                          <td className="px-2 py-1">
                            {ind.exits ? (
                              <input type="checkbox" aria-label={`${ind.label}: exit`} checked={exits.includes(name)} disabled={gone && !exits.includes(name)} onChange={() => onToggle("exits", name)} />
                            ) : (
                              <span className="text-slate-600" title="It has no direction, so it cannot close a trade.">
                                —
                              </span>
                            )}
                          </td>
                          <td className="py-1 pl-2 text-slate-400">{ind.reads}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          ))}
          {!groups.length ? <p className="text-slate-500">No indicator matches that search.</p> : null}
        </div>
      </details>
    </div>
  );
}

function Results({ rec, stale, onUse }: { rec: LabIndicatorsResult; stale: boolean; onUse: (entries: string[]) => void }) {
  const [every, setEvery] = useState(false);
  const best = rec.best;
  const singles = every ? rec.singles : rec.singles.slice(0, 10);
  return (
    <div className="space-y-3">
      {stale ? <p className="text-amber-300">The ticks changed since this was worked out: press &quot;Try every indicator&quot; again.</p> : null}
      <div className="rounded-md bg-base/60 p-2 ring-1 ring-inset ring-slate-800">
        {best ? (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="text-slate-300">
              Best found: <b className="text-slate-100">{best.labels.join(" + ")}</b> →{" "}
              <b className={clsx("tabular-nums", tone(best.net))}>{money(best.net, true)}</b> after charges on {best.trades} trades (
              <span className={clsx("tabular-nums", tone(best.delta_net))}>{money(best.delta_net, true)}</span> against {money(rec.base.net, true)} without indicators).
            </span>
            {!stale ? (
              <button type="button" onClick={() => onUse(best.entries)} className="rounded-md px-2 py-1 font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10">
                Use it
              </button>
            ) : null}
          </div>
        ) : (
          <p className="text-slate-300">
            No indicator, alone or combined, beat your rules without indicators ({money(rec.base.net, true)} after charges, {rec.base.trades} trades) on these days.
          </p>
        )}
        <p className="mt-1 text-slate-500">
          {rec.tried} sets tried.{" "}
          {best
            ? rec.best_holds
              ? "It was better in both halves of the days, which makes luck less likely."
              : "Careful: it was not better in both halves of the days, so it may be luck."
            : ""}{" "}
          These are estimates from past candles, not a promise: press &quot;Backtest this in the replay&quot; to let the bot prove it, and test on more days before trusting it.
        </p>
      </div>
      {rec.combos.length ? <RowTable title="Best combinations (pairs and threes of the best single indicators)" rows={rec.combos} rec={rec} stale={stale} onUse={onUse} /> : null}
      <RowTable title="Each indicator alone" rows={singles} rec={rec} stale={stale} onUse={onUse} />
      {rec.singles.length > 10 ? (
        <button type="button" onClick={() => setEvery(!every)} className="text-accentSky hover:underline">
          {every ? "Show the best 10 only" : `Show all ${rec.singles.length}`}
        </button>
      ) : null}
    </div>
  );
}

function RowTable({ title, rows, rec, stale, onUse }: { title: string; rows: LabIndicatorRow[]; rec: LabIndicatorsResult; stale: boolean; onUse: (entries: string[]) => void }) {
  return (
    <div>
      <div className="mb-1 font-semibold text-slate-300">{title}</div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[46rem] text-left tabular-nums">
          <thead className="text-slate-500">
            <tr>
              <th className="py-1 pr-2 font-normal">Indicators (entry checks)</th>
              <th className="px-2 py-1 text-right font-normal">P&amp;L after charges</th>
              <th className="px-2 py-1 text-right font-normal">vs without</th>
              <th className="px-2 py-1 text-right font-normal">Trades</th>
              <th className="px-2 py-1 text-right font-normal">Win %</th>
              <th className="px-2 py-1 text-right font-normal">Return on margin</th>
              <th className="px-2 py-1 font-normal" title={rec.split ? `First half: days before ${rec.split}. Second half: from ${rec.split}.` : undefined}>
                Both halves?
              </th>
              <th className="py-1 pl-2 font-normal">
                <span className="sr-only">Use</span>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr className="border-t border-slate-800/70 text-slate-400">
              <td className="py-1 pr-2">Without indicators</td>
              <td className={clsx("px-2 py-1 text-right", tone(rec.base.net))}>{money(rec.base.net, true)}</td>
              <td className="px-2 py-1 text-right">—</td>
              <td className="px-2 py-1 text-right">{rec.base.trades}</td>
              <td className="px-2 py-1 text-right">{pct(rec.base.win_pct)}</td>
              <td className="px-2 py-1 text-right">{rec.base.roc == null ? "—" : pct(rec.base.roc)}</td>
              <td className="px-2 py-1" />
              <td className="py-1 pl-2" />
            </tr>
            {rows.map((r) => (
              <tr key={r.keys.join("+")} className={clsx("border-t border-slate-800/70", r.few ? "text-slate-500" : "text-slate-200")}>
                <td className="py-1 pr-2">{r.labels.join(" + ")}</td>
                <td className={clsx("px-2 py-1 text-right", tone(r.net))}>{money(r.net, true)}</td>
                <td className={clsx("px-2 py-1 text-right", tone(r.delta_net))}>{money(r.delta_net, true)}</td>
                <td className="px-2 py-1 text-right">{r.trades}</td>
                <td className="px-2 py-1 text-right">{pct(r.win_pct)}</td>
                <td className="px-2 py-1 text-right">{r.roc == null ? "—" : pct(r.roc)}</td>
                <td className="px-2 py-1" title={`First half ${money(r.halves[0], true)}, second half ${money(r.halves[1], true)}`}>
                  {r.few ? "too few trades" : r.holds ? <span className="text-emerald-300">Yes</span> : <span className="text-amber-300">No</span>}
                </td>
                <td className="py-1 pl-2">
                  {!stale && !r.few ? (
                    <button type="button" onClick={() => onUse(r.entries)} className="text-accentSky hover:underline" aria-label={`Use ${r.labels.join(" + ")}`}>
                      Use
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
