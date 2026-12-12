"use client";

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { smaApi, type ChartIndicator } from "@/lib/smaApi";

let cached: { indicators: ChartIndicator[]; max: number } | null = null;

/** Groww's chart indicators (backend indicator_lib.py), read once per page. */
export function useChartIndicators() {
  const [got, setGot] = useState(cached);
  useEffect(() => {
    if (cached) return;
    let alive = true;
    smaApi
      .indicators()
      .then((r) => {
        cached = r;
        if (alive) setGot(r);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);
  return got;
}

const keysOf = (csv: unknown) =>
  String(csv ?? "")
    .split(",")
    .map((k) => k.trim().toLowerCase())
    .filter(Boolean);

/** The ticked indicators' names, for "What's switched on" and the summaries. */
export function indicatorNames(csv: unknown, list: ChartIndicator[] | undefined): string {
  const keys = keysOf(csv);
  return keys.map((k) => list?.find((i) => i.key === k)?.label ?? k).join(", ");
}

/** Tick chart indicators as entry checks (`ind_entry`) or exits (`ind_exit`). Form-fill only: Save applies it. */
export function ChartIndicatorPicker({
  kind,
  value,
  onChange,
  own,
}: {
  kind: "entry" | "exit";
  value: unknown;
  onChange: (csv: string) => void;
  own?: ReactNode;
}) {
  const got = useChartIndicators();
  const [query, setQuery] = useState("");
  const picked = useMemo(() => new Set(keysOf(value)), [value]);
  const list = useMemo(() => (got?.indicators ?? []).filter((i) => kind === "entry" || i.exits), [got, kind]);
  const max = got?.max ?? 12;
  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const out = new Map<string, ChartIndicator[]>();
    for (const ind of list) {
      if (q && !`${ind.label} ${ind.about}`.toLowerCase().includes(q)) continue;
      out.set(ind.group_label, [...(out.get(ind.group_label) ?? []), ind]);
    }
    return [...out.entries()];
  }, [list, query]);
  const toggle = (key: string) => {
    const next = new Set(picked);
    if (next.has(key)) next.delete(key);
    else if (next.size < max) next.add(key);
    onChange(list.map((i) => i.key).filter((k) => next.has(k)).join(","));
  };
  const entry = kind === "entry";
  return (
    <div id={entry ? "sma-indicators" : "sma-indicator-exit"} className="mt-4 scroll-mt-24 rounded-md p-2 text-sm text-slate-300 ring-1 ring-inset ring-white/10">
      <div className="flex flex-wrap items-center gap-1">
        {own}
        {entry ? "Chart indicators must agree (Groww's indicators)" : "Close when a chart indicator turns against the trade"} <NewTag id="chart-indicators" />
        <span className="text-xs text-slate-500">
          {picked.size ? `${picked.size} on: ${indicatorNames(value, list)}` : "none ticked (off)"}
        </span>
        {picked.size ? (
          <button type="button" onClick={() => onChange("")} className="text-xs text-accentSky hover:underline">
            Untick all
          </button>
        ) : null}
      </div>
      <p className="mt-1 text-xs text-slate-500">
        {entry
          ? "Each ticked indicator must be bullish for a buy or bearish for a sell on the closed signal candle, else the entry is refused like the other checks. Every tick skips more trades: start with one or two."
          : "The trade closes on the first closed candle on which a ticked indicator turns bearish under a buy, or bullish under a sell. Stops and the other exits stay on."}{" "}
        Not sure which help? Scalp → Strategy lab → &quot;Try every indicator&quot; tests them all on your stocks&apos; past days.
      </p>
      <details className="mt-2">
        <summary className="cursor-pointer select-none text-xs font-semibold text-slate-200">Choose indicators</summary>
        {!got ? (
          <p className="mt-2 text-xs text-slate-500">Loading the list…</p>
        ) : (
          <div className="mt-2 space-y-2">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search…"
              aria-label={`Search chart indicators (${kind})`}
              className="w-full max-w-xs rounded-md border border-white/15 bg-black/30 px-2 py-1 text-xs text-slate-100"
            />
            {picked.size >= max ? <p className="text-xs text-amber-300">At most {max} at a time.</p> : null}
            {groups.map(([group, rows]) => (
              <div key={group}>
                <div className="text-xs font-semibold text-slate-400">{group}</div>
                <div className="grid gap-x-4 sm:grid-cols-2">
                  {rows.map((ind) => (
                    <label key={ind.key} className="flex items-start gap-2 py-0.5 text-xs text-slate-300" title={ind.about}>
                      <input type="checkbox" className="mt-0.5 accent-[#10B981]" checked={picked.has(ind.key)} disabled={!picked.has(ind.key) && picked.size >= max} onChange={() => toggle(ind.key)} />
                      <span>
                        {ind.label}
                        <span className="block text-slate-500">{ind.reads}</span>
                      </span>
                    </label>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </details>
    </div>
  );
}
