"use client";

import { useSyncExternalStore } from "react";

/** A split or bonus inside a backtest's days (backend split_adjust.py): play every day in today's price, or each day at
 * the price it traded at then. One choice for every backtest form, kept per browser. */
export type PriceBasis = "CURRENT" | "OLD";

const KEY = "sma.backtest.price";
const EVENT = "paltra:price-basis";

export const PRICE_WORDS: Record<PriceBasis, string> = { CURRENT: "Current price", OLD: "Old price" };

export function priceBasis(): PriceBasis {
  try {
    return window.localStorage.getItem(KEY) === "OLD" ? "OLD" : "CURRENT";
  } catch {
    return "CURRENT";
  }
}

export function setPriceBasis(value: PriceBasis) {
  try {
    window.localStorage.setItem(KEY, value);
  } catch {
    // private window: the choice stays at the default
  }
  window.dispatchEvent(new Event(EVENT));
}

function subscribe(cb: () => void) {
  window.addEventListener(EVENT, cb);
  window.addEventListener("storage", cb);
  return () => {
    window.removeEventListener(EVENT, cb);
    window.removeEventListener("storage", cb);
  };
}

export function usePriceBasis(): PriceBasis {
  return useSyncExternalStore(subscribe, priceBasis, () => "CURRENT");
}
