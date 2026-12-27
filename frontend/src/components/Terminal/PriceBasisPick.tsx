"use client";

import { NewTag } from "@/components/ui/NewTag";
import { PRICE_WORDS, setPriceBasis, usePriceBasis, type PriceBasis } from "@/lib/priceBasis";

/** "After a split, use: Current price / Old price" on a backtest start form (lib/priceBasis.ts, backend split_adjust.py). */
export default function PriceBasisPick() {
  const basis = usePriceBasis();
  return (
    <span className="flex min-h-9 items-center gap-1.5 self-end text-xs text-slate-200">
      <label
        className="flex items-center gap-1.5"
        title="Only for stocks that had a split or bonus. Current price: older days are changed to today's price (Bosch before 23 Dec: ₹56,520 becomes ₹2,826). Old price: each day uses the price it really traded at. Neither shows a false crash on the split day. The same quantity is worth much more at the old price, so limits in rupees are reached sooner."
      >
        After a split, use
        <select
          value={basis}
          onChange={(e) => setPriceBasis(e.target.value as PriceBasis)}
          className="min-h-9 rounded-md border border-slate-700 bg-slate-900 px-2 text-xs text-slate-100"
        >
          {(Object.keys(PRICE_WORDS) as PriceBasis[]).map((k) => (
            <option key={k} value={k}>
              {PRICE_WORDS[k]}
            </option>
          ))}
        </select>
      </label>
      <NewTag id="bt-price-basis" />
    </span>
  );
}
