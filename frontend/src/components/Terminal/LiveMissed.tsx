"use client";

/**
 * A live desk's missed entries for one day (backend skip_log.py, GET /api/skips): every signal the bot did not turn
 * into a trade, with the reasons, as the same charts and tables as a backtest run's Analysis page. Read-only.
 */

import { useCallback, useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Loader2, RefreshCw, X } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { MissedView } from "@/components/Terminal/MissedEntries";
import { smaApi, type LiveSkips } from "@/lib/smaApi";

const todayIst = () => new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
const REFRESH_MS = 60_000;

export function LiveMissed({ desk, deskName, onClose }: { desk: string; deskName?: string; onClose: () => void }) {
  const [day, setDay] = useState(todayIst);
  const [mode, setMode] = useState<"" | "LIVE" | "PAPER">("");
  const [data, setData] = useState<LiveSkips | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    smaApi
      .liveSkips(desk, day, mode || undefined)
      .then((got) => {
        setData(got);
        setError(null);
      })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Missed entries did not load"))
      .finally(() => setLoading(false));
  }, [desk, day, mode]);

  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    // Today's list grows as the bot runs: read it again every minute while the window is open.
    if (day !== todayIst()) return;
    const id = setInterval(load, REFRESH_MS);
    return () => clearInterval(id);
  }, [day, load]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const field = "h-8 rounded-md border border-border bg-surface px-1.5 text-xs text-slate-200 [color-scheme:dark]";
  return createPortal(
    <div
      className="terminal-dark fixed inset-0 z-[100] flex items-center justify-center bg-black/50 p-2 sm:p-4"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Missed entries"
        className="max-h-[94vh] w-full max-w-6xl overflow-y-auto rounded-xl border border-border bg-surface p-4 text-sm shadow-xl"
      >
        <div className="mb-1 flex items-center gap-2">
          <h2 className="mr-auto flex items-center gap-2 font-semibold text-slate-100">
            Missed entries{deskName ? <span className="font-normal text-slate-400"> · {deskName}</span> : null}
            <NewTag id="live-missed-entries" />
          </h2>
          <button type="button" aria-label="Refresh" onClick={load} className="rounded p-1 text-slate-400 hover:bg-white/5">
            {loading ? <Loader2 size={16} className="animate-spin" /> : <RefreshCw size={16} />}
          </button>
          <button type="button" aria-label="Close" onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-white/5">
            <X size={16} />
          </button>
        </div>
        <p className="mb-3 max-w-4xl text-xs text-slate-400">
          Every time this bot was asked to enter a trade and did not, with the reasons: an entry check (VWAP, RSI, cumulative
          delta, ADX…), the wallet, the cut-off, a trade cap. A signal refused again on the next candles for the same reasons
          counts once. &quot;To day end&quot; is the price move since the miss (so far, while the market is open).
        </p>
        <div className="mb-3 flex flex-wrap items-end gap-3 text-xs text-slate-400">
          <label className="flex items-center gap-2">
            Day
            <input type="date" value={day} onChange={(e) => e.target.value && setDay(e.target.value)} className={`${field} font-mono`} />
          </label>
          {data?.saved_days.length ? (
            <label className="flex items-center gap-2">
              Saved days
              <select className={field} value={data.saved_days.includes(day) ? day : ""} onChange={(e) => e.target.value && setDay(e.target.value)}>
                <option value="">Pick…</option>
                {data.saved_days.map((d) => (
                  <option key={d} value={d}>
                    {d}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          {desk !== "research" ? (
            <label className="flex items-center gap-2">
              Book
              <select className={field} value={mode} onChange={(e) => setMode(e.target.value as typeof mode)}>
                <option value="">The bot&apos;s mode now{data ? ` (${data.mode})` : ""}</option>
                <option value="PAPER">PAPER</option>
                <option value="LIVE">LIVE</option>
              </select>
            </label>
          ) : null}
        </div>
        {error && <p className="mb-2 text-xs text-rose-300">{error}</p>}
        {data ? (
          <MissedView data={data} title="Missed entries" csvName={`bot-${desk}-${day}-${data.mode.toLowerCase()}-missed-entries.csv`} framed={false} />
        ) : (
          <p className="flex items-center gap-2 text-xs text-slate-400">
            <Loader2 size={13} className="animate-spin" /> Reading…
          </p>
        )}
      </div>
    </div>,
    document.body
  );
}
