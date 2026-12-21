"use client";

import { NewTag } from "@/components/ui/NewTag";

/** "Follow the bot's max trades a day" on a backtest start form (backend replay.day_cap_part): each replayed day stops
 * at the bot's own number, as live. On by default; off plays the day without that limit. */
export default function DayCapTick({ on, onChange, className }: { on: boolean; onChange: (on: boolean) => void; className?: string }) {
  return (
    <label
      className={className ?? "flex min-h-9 items-center gap-1.5 self-end text-xs text-slate-200"}
      title="Each day of this backtest stops at the bot's own Max trades / day (Settings → 6. Size, daily limits and times), as the bot does live: no new trades after that, open ones keep their stop, target and square-off. The number is the one saved on the bot when the backtest starts. Untick to play the day without this limit."
    >
      <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked)} className="accent-violet-400" />
      Follow max trades a day <NewTag id="bt-day-cap" />
    </label>
  );
}
