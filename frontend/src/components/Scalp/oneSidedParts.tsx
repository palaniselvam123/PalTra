"use client";

import clsx from "clsx";

/** Pieces the One-sided tab's two halves share (waiting orders: OneSided.tsx, price: OneWay.tsx). */

export const pct = (v: number | null | undefined, d = 2) => (v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}%`);
export const tone = (v: number | null | undefined) => (v == null || v === 0 ? "text-slate-300" : v > 0 ? "text-profit" : "text-loss");
export const clock = (iso: string | null | undefined) => {
  if (!iso) return null;
  const m = /T(\d{2}:\d{2})/.exec(iso) ?? /^(\d{2}:\d{2})/.exec(iso);
  return m ? m[1] : iso;
};


export function ArmCell({ symbol, armedOn, arming, onArm }: { symbol: string; armedOn: string[]; arming: boolean; onArm: () => void }) {
  return (
    <td className="py-1.5 text-right">
      <span className="inline-flex items-center justify-end gap-1.5">
        {armedOn.length ? (
          <span className="text-[11px] font-semibold text-profit" title={`Armed on ${armedOn.join(", ")}`}>
            {armedOn.join(" · ")}
          </span>
        ) : null}
        <button
          type="button"
          disabled={arming}
          onClick={onArm}
          aria-label={`Arm ${symbol} on a bot`}
          title="Arm on a bot (asks which)"
          className="min-h-9 rounded-md px-2.5 text-xs font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10 disabled:opacity-50"
        >
          {arming ? "…" : "Arm"}
        </button>
      </span>
    </td>
  );
}

export function csv(name: string, head: string[], rows: (string | number | null | undefined)[][]) {
  const cell = (v: string | number | null | undefined) => {
    const t = v == null ? "" : String(v);
    return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
  };
  const text = [head, ...rows].map((r) => r.map(cell).join(",")).join("\n");
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}
