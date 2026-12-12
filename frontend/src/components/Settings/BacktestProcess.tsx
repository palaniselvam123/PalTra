"use client";

import { useCallback, useEffect, useState } from "react";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { smaApi, type ReplayWorkerStatus } from "@/lib/smaApi";
import { NewTag } from "@/components/ui/NewTag";

const STATE_WORDS: Record<string, string> = {
  off: "Off: the desk plays backtests itself.",
  starting: "Starting the backtest process…",
  ready: "On: backtests play in their own process.",
  down: "The backtest process stopped; starting it again…",
  failed: "The backtest process could not be kept running, so the desk plays backtests itself again.",
};

/**
 * Backtests in their own process (replay_worker.py). The desk, the bots and the backtests used to share one process, so
 * a backtest only got a share of one CPU. With this on, the desk starts a second process that plays the backtests on its
 * own CPU and never orders; the desk passes the backtest pages through to it. Practice money either way.
 */
export function BacktestProcess() {
  const [view, setView] = useState<ReplayWorkerStatus | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    smaApi
      .replayWorker()
      .then(setView)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    load();
    const poll = setInterval(load, 5000);
    return () => clearInterval(poll);
  }, [load]);

  const save = async (on: boolean) => {
    setBusy(true);
    setNote(null);
    try {
      setView(await smaApi.replayWorkerSave(on));
      setNote(on ? "Saved. It takes a few seconds to start." : "Saved: the desk plays backtests itself again.");
    } catch (err) {
      setNote(err instanceof Error ? err.message : "Could not save");
    } finally {
      setBusy(false);
    }
  };

  if (view && !view.available) return null;
  return (
    <SettingsCard
      id="backtest-process"
      title={
        <>
          Backtests in their own process <NewTag id="backtest-process" />
        </>
      }
      tier="advanced"
      status={view ? { on: Boolean(view.on) } : null}
      summary="Play backtests in a second process next to the desk, so they run faster and the live bots keep a CPU to themselves. Practice money only; that process never sends an order."
      help={
        <>
          The desk, every bot and the backtests normally share one process, so a backtest is only given a share of one CPU
          and its work sits between the bots&apos; passes. With this on the desk starts a second process that plays the
          backtests, the backtest queue, the stock ranking and the pick-time comparisons at full speed on its own CPU; at
          the top speed a run plays as fast as that CPU allows, not held to 300×. The trades are the same either way. The
          switch can only change while no backtest is playing. If the process cannot be kept running, the desk takes the
          backtests back by itself. It never orders and it cannot switch a bot to LIVE.
        </>
      }
    >
      <div className="mt-3 flex flex-wrap items-center gap-3 text-sm text-slate-200">
        <label className="flex min-h-9 items-center gap-2">
          <input
            type="checkbox"
            checked={Boolean(view?.on)}
            disabled={!view || busy || view.forced != null}
            onChange={(e) => void save(e.target.checked)}
            className="accent-emerald-400"
          />
          Play backtests in their own process
        </label>
        {view ? <span className="text-xs text-slate-400">{STATE_WORDS[view.state] ?? view.state}</span> : null}
      </div>
      {view?.forced != null ? (
        <p className="mt-2 text-xs text-slate-400">
          The REPLAY_WORKER secret on this server is set to {view.forced}, so this switch cannot change it.
        </p>
      ) : null}
      {view?.error ? <p className="mt-2 text-xs text-amber-300">{view.error}</p> : null}
      {note ? (
        <p className="mt-2 text-xs text-slate-300" role="status">
          {note}
        </p>
      ) : null}
    </SettingsCard>
  );
}
