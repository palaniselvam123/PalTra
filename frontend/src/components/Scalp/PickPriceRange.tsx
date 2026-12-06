"use client";

import { useEffect, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";

/** A pick backtest's last price (LTP) range in ₹: [from, to], 0 = no bound. */
export type PriceRange = [number, number];

const clamp = (v: string) => Math.max(0, Math.min(1_000_000, Number(v) || 0));

/** The range kept per browser under `key`, so each form remembers its own. */
export function usePriceRange(key: string): [PriceRange, (r: PriceRange) => void] {
  const [range, setRange] = useState<PriceRange>([0, 0]);
  useEffect(() => {
    try {
      const raw = JSON.parse(localStorage.getItem(key) || "null");
      if (Array.isArray(raw) && raw.length === 2) setRange([clamp(raw[0]), clamp(raw[1])]);
    } catch {
      /* nothing saved */
    }
  }, [key]);
  const set = (r: PriceRange) => {
    setRange(r);
    try {
      localStorage.setItem(key, JSON.stringify(r));
    } catch {
      /* private mode */
    }
  };
  return [range, set];
}

/** In words for a start note: "LTP ₹500 to ₹5,000", or "" when no range is set. */
export function priceRangeText([lo, hi]: PriceRange): string {
  if (!lo && !hi) return "";
  const r = (v: number) => (v ? `₹${v.toLocaleString("en-IN")}` : "any");
  return `LTP ${r(lo)} to ${r(hi)}`;
}

/** The two ₹ boxes ("LTP from" / "to"): stocks priced outside them at the pick time are never picked. */
export function PickPriceRange({
  value,
  onChange,
  what = "at the pick time",
  className = "rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200",
}: {
  value: PriceRange;
  onChange: (r: PriceRange) => void;
  what?: string;
  className?: string;
}) {
  const [lo, hi] = value;
  const help = `Only stocks whose last price (LTP) ${what} is inside this range. 0 = no bound.`;
  return (
    <>
      <label className="flex flex-col gap-1" title={help}>
        <span className="flex items-center gap-1.5">
          LTP from ₹ <NewTag id="pick-price-range" link={false} />
        </span>
        <input
          type="number"
          min={0}
          value={lo}
          onChange={(e) => onChange([clamp(e.target.value), hi])}
          className={`${className} w-24`}
          aria-label={`LTP from, rupees (${what}; 0 = no lower bound)`}
        />
      </label>
      <label className="flex flex-col gap-1" title={help}>
        LTP to ₹
        <input
          type="number"
          min={0}
          value={hi}
          onChange={(e) => onChange([lo, clamp(e.target.value)])}
          className={`${className} w-24`}
          aria-label={`LTP to, rupees (${what}; 0 = no upper bound)`}
        />
      </label>
    </>
  );
}
