"use client";

/**
 * The bot's own note for the candle under the mouse (backend candle_why.py; display only): one plain sentence on what
 * happened and why, then each exit's reading while in a trade, and the entry checks with ✓ / ✗ while flat.
 */
import { NewTag } from "@/components/ui/NewTag";
import { noteSpan, type CandleNote, type CandleNoteLine } from "@/lib/candleNotes";
import { istClock } from "@/lib/trendReads";

const STATE: Record<CandleNote["state"], { word: string; cls: string }> = {
  ENTERED: { word: "Entered", cls: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300" },
  HELD: { word: "In a trade", cls: "border-sky-500/40 bg-sky-500/10 text-sky-300" },
  EXITED: { word: "Closed", cls: "border-amber-500/40 bg-amber-500/10 text-amber-300" },
  FLAT: { word: "No order", cls: "border-slate-600 bg-slate-800/60 text-slate-300" },
  OFF: { word: "Bot not running", cls: "border-slate-600 bg-slate-800/60 text-slate-400" },
};

function Mark({ ok }: { ok: boolean | null }) {
  if (ok === true) return <span className="text-emerald-400" aria-label="passes">✓</span>;
  if (ok === false) return <span className="text-rose-400" aria-label="says no">✗</span>;
  return <span className="text-slate-500" aria-hidden>•</span>;
}

function Lines({ items }: { items: CandleNoteLine[] }) {
  return (
    <ul className="mt-1 space-y-0.5">
      {items.map((x, i) => (
        <li key={i} className="flex gap-1.5 leading-snug">
          <Mark ok={x.ok} />
          <span className={x.ok === false ? "text-rose-200" : "text-slate-300"}>{x.text}</span>
        </li>
      ))}
    </ul>
  );
}

function checksTitle(n: CandleNote): string {
  const side = (s?: string) => (s === "LONG" ? "buy" : "sell");
  if (n.state === "ENTERED") return `Entry checks for the ${side(n.side)}:`;
  if (n.side) return `Entry checks for the ${side(n.side)} signal:`;
  if (n.checks_side) return `No signal, so these did not decide anything. If a ${side(n.checks_side)} signal came now, the checks would say:`;
  return "Entry checks:";
}

export function CandleWhy({ notes, hovered, at }: { notes: CandleNote[]; hovered: boolean; at: number | null }) {
  if (!notes.length) return null;
  const n = notes[notes.length - 1];
  const earlier = notes.slice(0, -1);
  const st = STATE[n.state] ?? STATE.FLAT;
  const signalNew = n.signal && !n.head.includes(n.signal.replace(/^\S+\s/, "").slice(0, 40));
  return (
    <div className="px-3 pb-2 text-xs sm:px-4" aria-live="off">
      <p className="leading-snug">
        <span className="font-semibold text-slate-200">
          {hovered && at != null ? `At ${istClock(at)}` : "Last closed candle"}
        </span>{" "}
        <span className="text-slate-500">(the bot&apos;s note · its {n.minutes}-min candle {noteSpan(n)})</span>{" "}
        <NewTag id="chart-candle-notes" link={false} />{" "}
        <span className={`ml-1 rounded border px-1.5 py-0.5 text-[11px] font-semibold ${st.cls}`}>{st.word}</span>{" "}
        <span className="text-slate-200">{n.head}</span>
      </p>
      {n.lines.length ? <Lines items={n.lines} /> : null}
      {n.checks.length ? (
        <div className="mt-1">
          <p className="text-slate-400">{checksTitle(n)}</p>
          <Lines items={n.checks} />
        </div>
      ) : null}
      {signalNew ? <p className="mt-1 text-slate-500">Bot&apos;s signal line then: {n.signal}</p> : null}
      {earlier.length ? (
        <details className="mt-1">
          <summary className="cursor-pointer text-slate-400">
            {earlier.length} earlier bot candle{earlier.length === 1 ? "" : "s"} inside this chart candle
          </summary>
          <ul className="mt-1 space-y-0.5">
            {earlier.map((e) => (
              <li key={e.start} className="text-slate-300">
                <span className="font-semibold text-slate-200">{istClock(e.start)}</span> {e.head}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}
