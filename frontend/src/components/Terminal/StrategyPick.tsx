"use client";

/**
 * The Strategy filter of Best stocks across backtests, grouped: every backtest's settings make one strategy, and versions
 * with the same plain label (e.g. "SMA 9/21 cross · 5-min · no stop") sit under one line with a tick that takes them all.
 * Each group opens into its versions (runs, days, dates). Search, "hide versions with no finished day", a scroll box.
 * Display only: it only picks which strategies the table reads.
 */
import clsx from "clsx";
import { ChevronDown, ChevronRight, Search, Star } from "lucide-react";
import { useMemo, useState } from "react";
import type { StockLeadersStrategy } from "@/lib/smaApi";

type Group = { base: string; items: StockLeadersStrategy[]; runs: number; days: number; last: string | null };

const shortDay = (d?: string | null) => {
  if (!d) return "—";
  const t = new Date(`${d}T00:00:00`);
  return Number.isNaN(t.getTime()) ? d : t.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
};

function Tick({ state, onClick, label }: { state: "on" | "off" | "some"; onClick: () => void; label: string }) {
  return (
    <input
      type="checkbox"
      aria-label={label}
      checked={state === "on"}
      ref={(el) => {
        if (el) el.indeterminate = state === "some";
      }}
      onChange={onClick}
      className="h-4 w-4 shrink-0 accent-sky-500"
    />
  );
}

export function StrategyPick({ all, picked, onChange }: { all: StockLeadersStrategy[]; picked: string[]; onChange: (ids: string[]) => void }) {
  const [query, setQuery] = useState("");
  const [hideEmpty, setHideEmpty] = useState(true);
  const [sort, setSort] = useState<"days" | "runs" | "newest" | "name">("days");
  const [open, setOpen] = useState<Set<string>>(new Set());

  const empty = all.filter((s) => s.days === 0 && !picked.includes(s.id)).length;
  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const map = new Map<string, Group>();
    for (const s of all) {
      if (hideEmpty && s.days === 0 && !picked.includes(s.id)) continue;
      const base = s.base ?? s.label.replace(/ #\d+$/, "");
      const hay = `${s.label} ${(s.run_ids ?? []).map((r) => `#${r}`).join(" ")}`.toLowerCase();
      if (q && !hay.includes(q)) continue;
      const g = map.get(base) ?? { base, items: [], runs: 0, days: 0, last: null };
      g.items.push(s);
      g.runs += s.runs;
      g.days = Math.max(g.days, s.days);
      if (s.last_day && (!g.last || s.last_day > g.last)) g.last = s.last_day;
      map.set(base, g);
    }
    const out = [...map.values()];
    for (const g of out) g.items.sort((a, b) => b.days - a.days || b.runs - a.runs || (a.version ?? 0) - (b.version ?? 0));
    const by: Record<typeof sort, (a: Group, b: Group) => number> = {
      days: (a, b) => b.days - a.days || b.runs - a.runs,
      runs: (a, b) => b.runs - a.runs || b.days - a.days,
      newest: (a, b) => (b.last ?? "").localeCompare(a.last ?? ""),
      name: (a, b) => a.base.localeCompare(b.base),
    };
    return out.sort(by[sort]);
  }, [all, query, hideEmpty, sort, picked]);

  const set = (ids: string[], on: boolean) => {
    const keep = picked.filter((id) => !ids.includes(id));
    onChange(on ? [...keep, ...ids] : keep);
  };
  const flip = (base: string) =>
    setOpen((o) => {
      const n = new Set(o);
      if (n.has(base)) n.delete(base);
      else n.add(base);
      return n;
    });
  const shown = groups.reduce((n, g) => n + g.items.length, 0);

  return (
    <div className="rounded-lg border border-white/10">
      <div className="flex flex-wrap items-center gap-2 border-b border-white/10 px-3 py-2">
        <span className="text-xs font-semibold text-slate-300">Strategy</span>
        <span className="text-xs text-slate-500">
          {picked.length ? `${picked.length} ticked` : "none ticked = every strategy"} · {groups.length} kinds, {shown} versions
        </span>
        {picked.length ? (
          <button type="button" onClick={() => onChange([])} className="text-xs text-sky-300 underline">
            Clear
          </button>
        ) : null}
        <label className="ml-auto flex min-h-8 items-center gap-1 rounded-md border border-white/10 px-2">
          <Search size={13} className="text-slate-500" aria-hidden />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search: 5-min, TSL, #1845" aria-label="Search strategies" className="w-44 bg-transparent text-xs text-slate-100 outline-none" />
        </label>
        <select value={sort} onChange={(e) => setSort(e.target.value as typeof sort)} aria-label="Sort strategies" className="min-h-8 rounded-md border border-white/10 bg-surface px-2 text-xs text-slate-200">
          <option value="days">Most days first</option>
          <option value="runs">Most runs first</option>
          <option value="newest">Newest first</option>
          <option value="name">By name</option>
        </select>
        <label className="flex items-center gap-1 text-xs text-slate-400">
          <input type="checkbox" checked={hideEmpty} onChange={(e) => setHideEmpty(e.target.checked)} className="accent-sky-500" />
          Hide versions with no finished day{empty ? ` (${empty})` : ""}
        </label>
      </div>
      <div className="max-h-72 overflow-y-auto">
        {groups.length === 0 ? <p className="px-3 py-3 text-xs text-slate-500">No strategy matches.</p> : null}
        {groups.map((g) => {
          const ids = g.items.map((s) => s.id);
          const on = ids.filter((id) => picked.includes(id)).length;
          const state = on === 0 ? "off" : on === ids.length ? "on" : "some";
          const isOpen = open.has(g.base) || (query.trim() !== "" && g.items.length <= 5);
          const one = g.items.length === 1 ? g.items[0] : null;
          return (
            <div key={g.base} className="border-b border-white/5 last:border-b-0">
              <div className="flex items-center gap-2 px-3 py-1.5 hover:bg-white/5">
                <Tick state={state} onClick={() => set(ids, state !== "on")} label={`Tick every version of ${g.base}`} />
                <button type="button" onClick={() => (one ? set(ids, state !== "on") : flip(g.base))} className="flex min-h-7 flex-1 items-center gap-1 text-left text-xs" aria-expanded={one ? undefined : isOpen}>
                  {one ? <span className="w-3.5" /> : isOpen ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
                  <span className="text-slate-100">{g.base}</span>
                  <span className="text-slate-500">
                    · {one ? "1 version" : `${g.items.length} versions`}, {g.runs} run{g.runs === 1 ? "" : "s"}, up to {g.days} day{g.days === 1 ? "" : "s"}
                    {g.last ? `, last ${shortDay(g.last)}` : ""}
                    {one?.run_ids?.length ? ` · run ${one.run_ids.map((r) => `#${r}`).join(", ")}` : ""}
                  </span>
                  {g.items.some((s) => s.starred) ? <Star size={12} className="text-amber-300" aria-label="has a starred run" /> : null}
                </button>
              </div>
              {isOpen && !one ? (
                <table className="mb-1 ml-9 text-xs">
                  <thead>
                    <tr className="text-left text-slate-500">
                      <th className="w-6" />
                      <th className="pr-4 font-normal">Version</th>
                      <th className="pr-4 font-normal">Runs</th>
                      <th className="pr-4 font-normal">Days</th>
                      <th className="pr-4 font-normal">Dates</th>
                      <th className="pr-4 font-normal">Bot</th>
                    </tr>
                  </thead>
                  <tbody>
                    {g.items.map((s) => (
                      <tr key={s.id} className="cursor-pointer hover:bg-white/5" onClick={() => set([s.id], !picked.includes(s.id))}>
                        <td className="py-0.5">
                          <input type="checkbox" readOnly checked={picked.includes(s.id)} aria-label={`Tick ${s.label}`} className="accent-sky-500" />
                        </td>
                        <td className="pr-4 text-slate-200">
                          #{s.version ?? 1}
                          {s.starred ? <Star size={11} className="ml-1 inline text-amber-300" aria-label="starred run" /> : null}
                        </td>
                        <td className="pr-4 text-slate-300">
                          {(s.run_ids ?? []).map((r) => `#${r}`).join(", ")}
                          {s.runs > (s.run_ids ?? []).length ? ` +${s.runs - (s.run_ids ?? []).length}` : ""}
                        </td>
                        <td className={clsx("pr-4", s.days ? "text-slate-300" : "text-slate-500")}>{s.days}</td>
                        <td className="pr-4 text-slate-400">{s.first_day ? (s.first_day === s.last_day ? shortDay(s.first_day) : `${shortDay(s.first_day)} – ${shortDay(s.last_day)}`) : "—"}</td>
                        <td className="pr-4 text-slate-400">{(s.bots ?? []).join(", ") || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : null}
            </div>
          );
        })}
      </div>
      <p className="border-t border-white/10 px-3 py-1.5 text-[11px] text-slate-500">
        Backtests that played the same settings are one version. Versions with the same name differ in a setting the name does not show (an entry check, an exit, a number).
      </p>
    </div>
  );
}
