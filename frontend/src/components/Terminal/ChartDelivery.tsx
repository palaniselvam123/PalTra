"use client";

import clsx from "clsx";
import { useEffect, useState } from "react";
import { api, type DeliveryRow } from "@/lib/api";
import { NewTag } from "@/components/ui/NewTag";

const KEY = "sma.chart.delivery";
const fmtDay = (d: string) => new Date(`${d}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
const shares = (n: number | null | undefined) => (n == null ? "—" : n.toLocaleString("en-IN"));

/** The IST day ("YYYY-MM-DD") a candle (unix seconds) belongs to. */
export function istDay(ts: number | null | undefined): string | null {
  if (ts == null || !Number.isFinite(ts)) return null;
  return new Date((ts + 19_800) * 1000).toISOString().slice(0, 10);
}

/** Day-wise delivery % of the chart's stock (NSE's end-of-day file; display only). Each day's share of the traded
 * shares that were taken for delivery, oldest first, the hovered candle's day ringed. Today's comes about 6 pm. */
export function ChartDelivery({ symbol, hoverDay }: { symbol: string; hoverDay: string | null }) {
  const [on, setOn] = useState(true);
  const [row, setRow] = useState<DeliveryRow | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    try {
      setOn(localStorage.getItem(KEY) !== "off");
    } catch {
      /* private mode */
    }
  }, []);
  useEffect(() => {
    if (!symbol || !on) return;
    let live = true;
    setRow(null);
    setError(null);
    api
      .scalpDelivery([symbol], 10)
      .then((r) => {
        if (!live) return;
        const got = r.rows[symbol] ?? null;
        setRow(got);
        if (!got) setError(r.errors.join("; ") || "NSE has no delivery figure for this stock");
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "Could not load delivery %"));
    return () => {
      live = false;
    };
  }, [symbol, on]);
  const toggle = () => {
    setOn((v) => {
      try {
        localStorage.setItem(KEY, v ? "off" : "on");
      } catch {
        /* private mode */
      }
      return !v;
    });
  };
  if (!symbol) return null;
  const days = [...(row?.history ?? [])].sort((a, b) => a.day.localeCompare(b.day));
  return (
    <div className="flex flex-wrap items-center gap-1.5 px-3 pb-1.5 text-xs sm:px-4">
      <button
        type="button"
        onClick={toggle}
        aria-pressed={on}
        className="font-semibold text-slate-200 hover:text-accentSky"
        title="Share of each day's traded shares taken as delivery (held), from NSE's end-of-day file. The rest was squared off the same day. Click to hide or show."
      >
        Delivery % {on ? "▾" : "▸"}
      </button>
      <NewTag id="chart-delivery" link={false} />
      {!on ? null : error ? (
        <span className="text-amber-400">{error}</span>
      ) : !row ? (
        <span className="text-slate-500">loading…</span>
      ) : (
        <>
          {days.map((d) => {
            const hi = d.pct != null && row.avg_pct != null && d.pct >= row.avg_pct * 1.2;
            const lo = d.pct != null && row.avg_pct != null && d.pct <= row.avg_pct * 0.8;
            return (
              <span
                key={d.day}
                className={clsx(
                  "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono",
                  d.day === hoverDay ? "border-accentSky" : "border-slate-700",
                  hi ? "text-accentSky" : lo ? "text-amber-400" : "text-slate-300"
                )}
                title={`${fmtDay(d.day)}: ${d.pct == null ? "no figure" : `${d.pct.toFixed(1)}% of traded shares taken as delivery`}${
                  row.avg_pct != null ? ` (usual ${row.avg_pct.toFixed(1)}%)` : ""
                }`}
              >
                <span className="text-slate-500">{fmtDay(d.day)}</span>
                <span className="inline-block h-2 w-8 overflow-hidden rounded-sm bg-slate-800" aria-hidden>
                  <span className="block h-full bg-current" style={{ width: `${Math.min(100, Math.max(0, d.pct ?? 0))}%` }} />
                </span>
                {d.pct == null ? "—" : `${d.pct.toFixed(1)}%`}
              </span>
            );
          })}
          <span className="text-slate-500" title="The latest day NSE has published">
            latest: delivered {shares(row.delivered)} of {shares(row.traded)}
            {row.avg_pct != null ? ` · usual ${row.avg_pct.toFixed(1)}%` : ""} · today's comes about 6 pm
          </span>
        </>
      )}
    </div>
  );
}
