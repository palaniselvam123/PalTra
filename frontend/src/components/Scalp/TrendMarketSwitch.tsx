"use client";

import { useEffect, useState, type ReactNode } from "react";
import clsx from "clsx";
import { NewTag } from "@/components/ui/NewTag";

const STORE = "scalp.trend.market";
type Market = "NSE" | "US";

/** Trend quality for NSE stocks (the usual card) or US stocks (the same read on Alpaca's prices, New York session).
 * Both cards stay mounted, so a scan running on one keeps its result when you switch. */
export function TrendMarketSwitch({ nse, us }: { nse: ReactNode; us: ReactNode }) {
  const [market, setMarket] = useState<Market>("NSE");
  useEffect(() => {
    try {
      if (localStorage.getItem(STORE) === "US") setMarket("US");
    } catch {
      /* private mode */
    }
  }, []);
  const pick = (m: Market) => {
    setMarket(m);
    try {
      localStorage.setItem(STORE, m);
    } catch {
      /* private mode */
    }
  };
  return (
    <>
      <div className="mb-2 flex flex-wrap items-center gap-2" role="radiogroup" aria-label="Market to read">
        <span className="text-xs text-slate-400">Market</span>
        {(["NSE", "US"] as const).map((m) => (
          <button
            key={m}
            type="button"
            role="radio"
            aria-checked={market === m}
            onClick={() => pick(m)}
            className={clsx(
              "min-h-9 rounded-md px-3 text-xs font-semibold ring-1 ring-inset",
              market === m ? "bg-accentSky text-on-accent ring-accentSky" : "text-slate-300 ring-slate-600 hover:bg-slate-800"
            )}
          >
            {m === "NSE" ? "NSE stocks" : "US stocks"}
          </button>
        ))}
        <NewTag id="tq-us-stocks" />
      </div>
      <div hidden={market !== "NSE"}>{nse}</div>
      <div hidden={market !== "US"}>{us}</div>
    </>
  );
}
