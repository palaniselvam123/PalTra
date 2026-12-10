"use client";

import { useEffect, useMemo } from "react";
import { requestCurves, useTradeCurve } from "@/lib/tradeCurves";
import type { TradeCurve } from "@/lib/smaApi";

/** The blotter's small P&L line per trade (display only; backend trade_curve.py). */

const W = 96;
const H = 30;
const PAD = 3;

function minutes(label: string): number {
  const [h, m] = label.split(":").map(Number);
  return h * 60 + m;
}

function nowLabel(): string {
  return new Date().toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
}

function money(v: number): string {
  const sign = v > 0 ? "+" : v < 0 ? "−" : "";
  return `${sign}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}

const SOURCE: Record<TradeCurve["src"], string> = {
  log: "From the minute-by-minute P&L log",
  candles: "Worked out from the stock's 1-minute candles",
  ends: "Only the entry and the exit are known for this trade",
  none: "No minute-by-minute record yet",
};

/** Ask the store for the lines of the trades a table shows; open trades again every minute. */
export function useCurvesFor(trades: { id: number; exit_price: number | null }[]) {
  const key = trades.map((t) => `${t.id}${t.exit_price == null ? "o" : ""}`).join(",");
  useEffect(() => {
    const ask = () => requestCurves(trades.map((t) => ({ id: t.id, open: t.exit_price == null })));
    ask();
    if (!trades.some((t) => t.exit_price == null)) return;
    const every = setInterval(ask, 60_000);
    return () => clearInterval(every);
    // `key` holds the ids and which are open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
}

/** One trade's line: green when it ends in profit, red in a loss, a dashed zero line, the end marked. */
export function TradeSpark({ id, open, live, width = W }: { id: number; open: boolean; live?: number | null; width?: number }) {
  const curve = useTradeCurve(id);
  const pts = useMemo(() => {
    if (!curve) return [];
    const base = curve.pts.map(([t, v]) => [t, v] as [string, number]);
    if (open && live != null && Number.isFinite(live)) base.push([nowLabel(), live]);
    return base;
  }, [curve, open, live]);
  if (curve === undefined) {
    return <span aria-label="Reading the P&L line" className="block h-[30px] w-24 animate-pulse rounded bg-white/5" />;
  }
  if (!curve || pts.length < 2) {
    return (
      <span className="text-slate-500" title="No minute-by-minute record for this trade yet.">
        —
      </span>
    );
  }
  const xs = pts.map(([t]) => minutes(t));
  const vs = pts.map(([, v]) => v);
  const x0 = Math.min(...xs);
  const x1 = Math.max(...xs);
  const lo = Math.min(0, ...vs);
  const hi = Math.max(0, ...vs);
  const span = hi - lo || 1;
  const x = (m: number) => PAD + ((m - x0) / (x1 - x0 || 1)) * (width - 2 * PAD);
  const y = (v: number) => PAD + ((hi - v) / span) * (H - 2 * PAD);
  const line = pts.map(([t, v]) => `${x(minutes(t)).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const last = vs[vs.length - 1];
  const up = last >= 0;
  const stroke = up ? "rgb(52 211 153)" : "rgb(251 113 133)";
  const best = vs.indexOf(Math.max(...vs));
  const worst = vs.indexOf(Math.min(...vs));
  const words =
    `P&L path, before charges, ${pts[0][0]} to ${open ? "now" : pts[pts.length - 1][0]}: ` +
    `best ${money(vs[best])} at ${pts[best][0]}, worst ${money(vs[worst])} at ${pts[worst][0]}, ` +
    `${open ? "now" : "closed at"} ${money(last)}. ${SOURCE[curve.src]}.`;
  const ends = curve.src === "ends";
  return (
    <svg width={width} height={H} viewBox={`0 0 ${width} ${H}`} role="img" aria-label={words} className="block overflow-visible">
      <title>{words}</title>
      <line x1={PAD} x2={width - PAD} y1={y(0)} y2={y(0)} stroke="currentColor" strokeOpacity={0.25} strokeDasharray="2 2" className="text-slate-400" />
      <polyline
        points={line}
        fill="none"
        stroke={stroke}
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
        strokeDasharray={ends ? "3 3" : undefined}
        strokeOpacity={ends ? 0.6 : 1}
      />
      <circle cx={x(xs[xs.length - 1])} cy={y(last)} r={2.2} fill={stroke} className={open ? "animate-pulse" : undefined} />
    </svg>
  );
}
