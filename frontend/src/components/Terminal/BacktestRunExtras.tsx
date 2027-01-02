"use client";

import { useEffect, useRef, useState } from "react";
import clsx from "clsx";
import { smaApi, type ReplayRun, type RunBestPair } from "@/lib/smaApi";
import { pnlTone } from "./ui";

/** What a run looked like when its pair was asked for: a changed run (carried on, finished) is asked for again. */
const stampOf = (run: ReplayRun) => `${run.status}|${run.days_done}|${run.totals.trades}`;
const RETRY_MS = 15_000;

/**
 * Each listed run's best day stop loss + target (backend run_analysis.best_pairs). The server keeps every answer and
 * works the missing ones out a few at a time, so the list is asked for again until none is pending. Display only.
 */
export function useBestPairs(runs: ReplayRun[], basis: "gross" | "net", on: boolean): Record<number, RunBestPair | undefined> {
  const [got, setGot] = useState<Record<string, RunBestPair>>({});
  const [retry, setRetry] = useState(0);
  const known = useRef(got);
  known.current = got;
  const keyOf = (run: ReplayRun) => `${basis}|${run.id}|${stampOf(run)}`;
  const asked = on ? runs.filter((r) => r.status !== "RUNNING" && r.totals.trades > 0) : [];
  const list = asked.map((r) => `${r.id}=${keyOf(r)}`).join(",");

  useEffect(() => {
    const keys = new Map(list ? list.split(",").map((x) => [Number(x.slice(0, x.indexOf("="))), x.slice(x.indexOf("=") + 1)] as const) : []);
    let left = [...keys.keys()].filter((id) => !known.current[keys.get(id)!]);
    if (!left.length) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ask = () => {
      smaApi
        .replayBestPairs(left, basis)
        .then((out) => {
          if (stop) return;
          setGot((cur) => {
            const next = { ...cur };
            for (const [id, pair] of Object.entries(out.pairs)) next[keys.get(Number(id)) ?? id] = pair;
            return next;
          });
          left = out.pending;
          if (left.length) timer = setTimeout(ask, 300);
        })
        .catch(() => {
          if (!stop) timer = setTimeout(() => setRetry((n) => n + 1), RETRY_MS);
        });
    };
    ask();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [list, basis, retry]);

  return Object.fromEntries(asked.map((r) => [r.id, got[keyOf(r)]]));
}

const rs = (v: number) => `₹${Math.round(Math.abs(v)).toLocaleString("en-IN")}`;
const signedRs = (v: number) => `${v < 0 ? "−" : "+"}${rs(v)}`;
/** Quantities written out before the rest is folded into "+N more" (the tooltip lists them all). */
const QTY_SHOWN = 6;

/** The shares per trade: one number, or the different ones separated by commas. */
export function QtyCell({ run }: { run: ReplayRun }) {
  const all = run.quantities ?? [];
  const n = String; // no thousands comma: commas separate the quantities here
  const more = all.length - QTY_SHOWN;
  return (
    <td
      className="max-w-[9rem] whitespace-normal px-2 py-2 text-right align-top font-mono text-slate-200"
      title={all.length ? all.map((q) => `${n(q.qty)} shares: ${q.trades} trade${q.trades === 1 ? "" : "s"}`).join("\n") : "No trades"}
    >
      {all.length ? all.slice(0, QTY_SHOWN).map((q) => n(q.qty)).join(", ") : "—"}
      {more > 0 ? <span className="whitespace-nowrap font-sans text-[11px] text-slate-400"> +{more} more</span> : null}
    </td>
  );
}

/** The day stop loss + target that would have made the run the most, and its P&L with them; opens the analysis page. */
export function BestPairCell({ run, pair }: { run: ReplayRun; pair: RunBestPair | undefined }) {
  const cls = "px-2 py-2 text-right align-top font-mono";
  const empty = (text: string, title: string) => (
    <td className={clsx(cls, "text-slate-400")} title={title}>
      {text}
    </td>
  );
  if (run.status === "RUNNING") return empty("—", run.id < 0 ? "Worked out after the market closes" : "Worked out once the run has finished");
  if (!run.totals.trades) return empty("—", "No trades");
  if (!pair) return empty("…", "Working it out");
  const best = pair.best;
  if (!best) return empty("—", run.id < 0 ? "These days have no minute-by-minute P&L log (it is kept for 90 days), so a stop loss and target cannot be tried on them" : "This run has no minute-by-minute P&L log, so a stop loss and target cannot be tried on it");
  const helps = best.gain > 0;
  const few = pair.days < 15;
  const note = !helps ? null : few ? `only ${pair.days} day${pair.days === 1 ? "" : "s"}` : !best.holds ? "helped in one half only" : null;
  const title = helps
    ? `Day stop loss ${best.loss ? rs(best.loss) : "none"}, day target ${best.target ? rs(best.target) : "none"}: ${signedRs(best.total)} instead of ${signedRs(pair.as_run)}.\n` +
      `Target reached on ${best.target_days} of ${pair.days} days, stop on ${best.stop_days}. Worst day ${signedRs(best.worst)}.\n` +
      (few
        ? "Too few days to trust: look at more days first."
        : best.holds
          ? "It helped in both halves of the days."
          : "It helped in only one half of the days, so it may be luck.") +
      "\nFound on the same days it is measured on: an estimate, not a promise. Click for the full table."
    : `No day stop loss or target tried did better than leaving it alone (${signedRs(pair.as_run)}).`;
  return (
    <td className={cls}>
      <a
        href={`/terminal/run/?id=${run.id}#grid`}
        target="_blank"
        rel="noopener"
        title={title}
        onClick={(e) => e.stopPropagation()}
        className="inline-block rounded hover:underline"
      >
        {helps ? (
          <>
            <span className="block text-slate-200">
              <span className="font-sans text-[11px] text-slate-400">Stop </span>
              {best.loss ? rs(best.loss) : "none"}
            </span>
            <span className="block text-slate-200">
              <span className="font-sans text-[11px] text-slate-400">Target </span>
              {best.target ? rs(best.target) : "none"}
            </span>
            <span className={clsx("block text-[11px]", pnlTone(best.total))}>P&amp;L {signedRs(best.total)}</span>
          </>
        ) : (
          <span className="block font-sans text-slate-400">None helps</span>
        )}
        {note ? <span className="block font-sans text-[11px] text-amber-300">{note}</span> : null}
      </a>
    </td>
  );
}
