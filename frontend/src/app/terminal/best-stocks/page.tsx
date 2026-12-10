"use client";

import { BestStocks } from "@/components/Terminal/BestStocks";

/** Best stocks across backtests, opened from the terminal's Backtests tab (`?runs=12,15` = only those runs). Read-only. */
export default function BestStocksPage() {
  return <BestStocks />;
}
