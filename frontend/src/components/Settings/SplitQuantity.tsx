"use client";

import { useEffect, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { smaApi } from "@/lib/smaApi";

export type SplitQtyMode = "OFF" | "TIMES" | "OWN";
type Key = "split_qty" | "split_qty_own" | "split_qty_days";
type View = Awaited<ReturnType<typeof smaApi.splitQty>>;

const CHOICES: { value: SplitQtyMode; label: string }[] = [
  { value: "OFF", label: "Off: the usual quantity" },
  { value: "TIMES", label: "Usual quantity × the split" },
  { value: "OWN", label: "My own number" },
];
const box = "mt-1 min-h-9 w-full rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100";
const daysAgo = (day: string) => Math.floor((Date.now() + 5.5 * 3600e3 - Date.parse(`${day}T00:00:00Z`)) / 86400e3);

/** Special quantity for stocks that had a split or bonus (backend split_qty.py): form fields only, Save applies them. */
export function SplitQuantity({
  mode,
  own,
  days,
  qty,
  onChange,
}: {
  mode: SplitQtyMode;
  own: string;
  days: string;
  qty: number;
  onChange: (key: Key, value: string) => void;
}) {
  const [view, setView] = useState<View | null>(null);
  useEffect(() => {
    let on = true;
    smaApi.splitQty().then((v) => on && setView(v)).catch(() => undefined);
    return () => {
      on = false;
    };
  }, []);
  const rows = (view?.rows ?? [])
    .map((r) => ({
      ...r,
      ex: r.splits[r.splits.length - 1].ex,
      times: r.splits.filter((s) => daysAgo(s.ex) < (Number(days) || 90)).reduce((n, s) => n * s.factor, 1),
    }))
    .filter((r) => r.bots.length && Math.abs(r.times - 1) > 1e-9);
  const shares = (times: number) =>
    mode === "TIMES" ? Math.max(1, Math.round(qty * times)) : mode === "OWN" && times > 1 && Number(own) > 0 ? Number(own) : qty;
  return (
    <div id="sma-split-qty" className="mt-3 rounded-lg border border-white/10 p-3 text-sm text-slate-300">
      <p className="font-medium text-slate-200">
        Stocks that split <NewTag id="set-split-qty" />
      </p>
      <p className="mt-1 text-xs text-slate-400">
        A share is cheaper after a split or bonus, so the usual quantity makes a smaller trade. New trades on those stocks
        can use a special quantity, from the day after the split.
      </p>
      <div className="mt-2 grid grid-cols-2 items-end gap-2">
        <label className="text-xs text-slate-400">
          Quantity for them
          <select value={mode} onChange={(e) => onChange("split_qty", e.target.value)} className={box}>
            {CHOICES.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
        </label>
        {mode === "OWN" ? (
          <label className="text-xs text-slate-400">
            Shares a trade
            <input inputMode="numeric" value={own} onChange={(e) => onChange("split_qty_own", e.target.value)} className={box} />
          </label>
        ) : null}
        {mode !== "OFF" ? (
          <label className="text-xs text-slate-400">
            For how many days after the split (1–180)
            <input inputMode="numeric" value={days} onChange={(e) => onChange("split_qty_days", e.target.value)} className={box} />
          </label>
        ) : null}
      </div>
      {mode === "OWN" && !(Number(own) > 0) ? (
        <p className="mt-2 text-xs text-amber-300">Type the shares a trade; at 0 the usual quantity is used.</p>
      ) : null}
      {rows.length ? (
        <ul className="mt-2 space-y-1 text-xs">
          {rows.map((r) => (
            <li key={r.symbol}>
              <b className="text-slate-200">{r.symbol}</b> (armed on Bot {r.bots.join(", ")}): 1 share became {Number(r.times.toFixed(2))} on{" "}
              {r.ex}.{" "}
              {mode === "OFF" ? `A trade on this bot is ${qty} shares.` : `A trade on this bot becomes ${shares(r.times).toLocaleString("en-IN")} shares instead of ${qty.toLocaleString("en-IN")}.`}
            </li>
          ))}
        </ul>
      ) : view ? (
        <p className="mt-2 text-xs text-slate-400">None of the bots&apos; armed stocks split in these days.</p>
      ) : null}
      {mode !== "OFF" ? (
        <p className="mt-2 text-xs text-slate-400">
          A stock with a quantity of its own keeps that one. The money used grows with the quantity; the wallet, Groww&apos;s
          margin and your rupee limits still apply.
        </p>
      ) : null}
    </div>
  );
}
