/** The run analysis page's shared pieces: a titled card, a number tile and the profit / loss text colour. */

import clsx from "clsx";
import type { ReactNode } from "react";

export const tone = (v: number) => (v > 0 ? "text-profit" : v < 0 ? "text-loss" : "text-slate-300");

export function Card({ title, children, right, id }: { title: ReactNode; children: ReactNode; right?: ReactNode; id?: string }) {
  return (
    <section id={id} className="space-y-3 rounded-xl border border-border bg-surface p-3 shadow-card sm:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-slate-100">{title}</h2>
        {right}
      </div>
      {children}
    </section>
  );
}

export function Tile({ label, value, sub, cls }: { label: string; value: ReactNode; sub?: ReactNode; cls?: string }) {
  return (
    <div className="rounded-lg border border-border bg-black/10 px-3 py-2">
      <div className="text-[11px] uppercase tracking-wider text-slate-400">{label}</div>
      <div className={clsx("font-mono text-lg tabular-nums", cls)}>{value}</div>
      {sub ? <div className="text-xs text-slate-400">{sub}</div> : null}
    </div>
  );
}
