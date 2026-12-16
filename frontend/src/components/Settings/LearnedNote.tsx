"use client";

import { useEffect, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { currentDesk, smaApi, type StockNetLearned, type StockNetLearnedRow } from "@/lib/smaApi";

/** Fields saved by the stock-wise safety net card, old and new: a stock with any of them and no note says "not recorded". */
const NET_KEYS = ["stock_day_net", "stock_day_net_start", "stock_day_loss", "target_net", "target_net_start_rs", "trade_loss_rs"];

/** Bot number of the desk the Settings page edits now (1-5), else null (research / MCX have no notes). */
function deskBot(): number | null {
  const d = currentDesk();
  if (d === "live") return 1;
  const m = /^bot([2-5])$/.exec(d);
  return m ? Number(m[1]) : null;
}

/**
 * Where each stock's own safety-net numbers on this bot were learned from (backend stock_net_learned.py), read once
 * per open of the Settings form and after a change. Display only.
 */
export function useStockNetLearned(refresh: unknown): StockNetLearned | null {
  const [data, setData] = useState<StockNetLearned | null>(null);
  useEffect(() => {
    const bot = deskBot();
    if (bot === null) {
      setData(null);
      return;
    }
    let live = true;
    smaApi
      .stockNetLearned(bot)
      .then((d) => live && setData(d))
      .catch(() => live && setData(null));
    return () => {
      live = false;
    };
  }, [refresh]);
  return data;
}

function shortDay(day: string): string {
  const d = new Date(`${day.slice(0, 10)}T00:00:00`);
  return Number.isNaN(d.getTime()) ? day : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

/** True when the stock's values differ from what "Use on this stock" saved (changed by hand since). A value equal to
 * the shared one is not kept as the stock's own, so a missing own value reads the shared setting. */
function changedSince(row: StockNetLearnedRow, own: Record<string, unknown>, shared: Record<string, unknown>): boolean {
  return Object.entries(row.values ?? {}).some(([k, v]) => {
    const now = k in own ? own[k] : shared[k];
    if (now === undefined) return true;
    if (typeof v === "number") return Math.abs(Number(now) - v) > 1e-6;
    return Boolean(now) !== v;
  });
}

/**
 * "learned 12 Nov – 10 Dec (18 days, runs #212, #215) · saved 15 Dec", amber with "N days old, learn again" once the
 * last day read is more than the stale limit ago. Nothing for a stock whose own settings hold no safety-net numbers.
 */
export function LearnedNote({
  symbol,
  own,
  shared,
  data,
  tag = false,
  prefix = "",
}: {
  symbol: string;
  own: Record<string, unknown> | undefined;
  /** The bot's shared settings: what a stock follows where it has no own value. */
  shared: Record<string, unknown> | null | undefined;
  data: StockNetLearned | null;
  tag?: boolean;
  /** Put before the note when there is one (e.g. "; " inside a list). */
  prefix?: string;
}) {
  if (!data) return null;
  const mine = own ?? {};
  const row = data.rows[symbol.toUpperCase()];
  if (!row) {
    if (!NET_KEYS.some((k) => k in mine)) return null;
    return (
      <span className="text-slate-400" title="These safety-net numbers were saved before the learned-from days were kept. Use on this stock again to note them.">
        {prefix}learned: not recorded{tag ? <NewTag id="stock-net-learned" /> : null}
      </span>
    );
  }
  const from = row.source === "market" ? "the bots' market days" : row.runs.length ? `run${row.runs.length === 1 ? "" : "s"} ${row.runs.map((r) => `#${r}`).join(", ")}` : "backtests";
  const days = `${row.days} day${row.days === 1 ? "" : "s"}`;
  const changed = changedSince(row, mine, shared ?? {});
  const title = `Learned on ${days} from ${from}, ${row.first} to ${row.last}; saved ${row.saved_at.slice(0, 16).replace("T", " ")}. ${row.stale ? `The last day read is ${row.age_days} days old (over ${data.stale_days}): read the days again in Settings → Bots → Stock-wise safety net.` : `Counts as old after ${data.stale_days} days.`}${changed ? " Changed by hand since." : ""}`;
  return (
    <span className={row.stale ? "text-amber-300" : "text-slate-400"} title={title}>
      {prefix}learned {shortDay(row.first)} – {shortDay(row.last)} ({days}, {from}) · saved {shortDay(row.saved_at)}
      {changed ? " · changed by hand since" : ""}
      {row.stale ? (
        <>
          {" · "}
          <a href="/settings/#stock-safety-net" className="font-semibold underline underline-offset-2">
            {row.age_days} days old, learn again
          </a>
        </>
      ) : null}
      {tag ? <NewTag id="stock-net-learned" /> : null}
    </span>
  );
}
