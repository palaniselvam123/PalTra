"use client";

import { NewTag } from "@/components/ui/NewTag";

/** "Also trade the bot's armed stocks" on a Scalp-page backtest form (backend replay.armed_part): the stocks on the
 * bot's Trade list when the backtest starts trade from 09:15 each day, next to the ones the scan picks. */
export default function WithArmedTick({ bot, on, onChange }: { bot: number; on: boolean; onChange: (on: boolean) => void }) {
  return (
    <label
      className="flex min-h-9 items-center gap-1.5 self-end text-xs text-slate-200"
      title={`The stocks on Bot ${bot}'s Trade list when this backtest starts also trade, from 09:15 on every day, with their own settings. The stocks the scan picks join them from the minute they are picked. It is today's list, not the list the bot had on those past days. All of them share the bot's Max trades / day and daily loss limit, so a day can stop sooner. Untick to trade only the picked stocks.`}
    >
      <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked)} className="accent-violet-400" />
      Also trade Bot {bot}&apos;s armed stocks <NewTag id="bt-with-armed" />
    </label>
  );
}
