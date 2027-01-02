"use client";

/**
 * "Backtest these days again" on a bot's real days (backend main._replay_live_days): the same stocks, each while it was
 * armed, with the settings and quantities those trades had, played on a bot in PAPER. So a LIVE bot's day can be checked
 * without touching the bot. Practice money: a replay never orders, and no bot's settings are read or changed.
 */
import clsx from "clsx";
import { Loader2, Play } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { decodeLiveBook, paperPlayers, runWords } from "@/lib/liveBook";
import { backtestBasis, basisWords } from "@/lib/pnlBasis";
import { smaApi, type BotSummary, type ReplayRun } from "@/lib/smaApi";
import { pnlTone } from "./ui";

const rs = (v: number) => `${v < 0 ? "−" : v > 0 ? "+" : ""}₹${Math.round(Math.abs(v)).toLocaleString("en-IN")}`;

export function ReplayLiveDays({ id, live, onDone }: { id: number; live?: ReplayRun["totals"]; onDone?: (runId: number) => void }) {
  const [bots, setBots] = useState<BotSummary[] | null>(null);
  const [pick, setPick] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<ReplayRun | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    smaApi.bots().then((b) => alive.current && setBots(b)).catch(() => alive.current && setBots([]));
    return () => {
      alive.current = false;
    };
  }, []);

  const players = paperPlayers(id, bots ?? []);
  const bot = pick ?? players[0] ?? null;
  const own = decodeLiveBook(id);
  const oneDay = own?.start === own?.end;
  const name = (n: number) => bots?.find((b) => b.bot === n)?.name ?? `Bot ${n}`;

  const start = async () => {
    if (!bot) return;
    setBusy(true);
    setError(null);
    setDone(null);
    setNote("Starting the backtest…");
    try {
      const g = await gateBacktest(bot, {
        label: `${runWords(id)} again`,
        queue: { path: `/api/replay/runs/${id}/tune-backtest`, payload: { changes: {}, speed: 300, bot } },
      });
      if (g !== "go") {
        setNote(gateNote(g, bot) ?? null);
        return;
      }
      await smaApi.replayRunTuneBacktest(id, {}, bot);
      while (alive.current) {
        await new Promise((r) => setTimeout(r, 4000));
        const info = await smaApi.replayInfoFor(bot).catch(() => null);
        if (!info) continue;
        if (info.status === "LOADING" || info.status === "PLAYING" || info.status === "PAUSED") {
          const day = info.days_total ? ` day ${(info.day_index ?? 0) + 1} of ${info.days_total}` : "";
          setNote(info.status === "LOADING" ? `Loading candles ${info.loaded}/${info.total}…` : `Playing${day} ${info.clock ? info.clock.slice(11, 16) : ""}…`);
          continue;
        }
        if (info.run_id == null || info.status === "ERROR") throw new Error(info.error || "The backtest stopped.");
        const run = await smaApi.replayRun(info.run_id);
        if (!alive.current) return;
        setDone(run);
        setNote(run.status === "FINISHED" ? null : `The backtest ended ${run.status.toLowerCase()}.`);
        onDone?.(run.id);
        return;
      }
    } catch (e) {
      if (alive.current) {
        setNote(null);
        setError(e instanceof Error ? e.message : "The backtest did not start");
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  };

  return (
    <div className="mb-3 rounded-lg border border-sky-400/30 bg-sky-500/5 px-3 py-2 text-xs text-slate-300">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void start()}
          disabled={busy || !bot}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky px-3 font-semibold text-on-accent hover:opacity-90 disabled:opacity-50"
        >
          {busy ? <Loader2 size={13} aria-hidden className="animate-spin" /> : <Play size={13} aria-hidden />} Backtest {oneDay ? "this day" : "these days"} again
        </button>
        <NewTag id="live-replay-days" />
        {players.length > 1 ? (
          <label className="inline-flex items-center gap-1 text-slate-400">
            play on
            <select value={bot ?? ""} disabled={busy} onChange={(e) => setPick(Number(e.target.value))} className="min-h-9 rounded-md border border-slate-600 bg-surface px-1.5 text-slate-100">
              {players.map((n) => (
                <option key={n} value={n}>
                  {name(n)}
                </option>
              ))}
            </select>
          </label>
        ) : bot ? (
          <span className="text-slate-400">played on {name(bot)}</span>
        ) : bots ? (
          <span className="text-amber-300">Bots 1-4 are all LIVE: a backtest needs one bot in PAPER to play on.</span>
        ) : null}
        {note ? <span role="status">{note}</span> : null}
        {error ? <span role="alert" className="text-rose-300">{error}</span> : null}
      </div>
      <p className="mt-1 text-slate-400">
        Same stocks, settings and quantities as these trades had, to see how far the real fills were from a backtest. Practice money: no
        order is sent and no bot&apos;s settings change.
      </p>
      {done ? (
        <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
          <span>
            Backtest #{done.id}: <b className={clsx("font-mono", pnlTone(done.totals.net))}>{rs(done.totals.net)}</b> from {done.totals.trades} trades
          </span>
          {live ? (
            <span>
              Really made: <b className={clsx("font-mono", pnlTone(live.net))}>{rs(live.net)}</b> from {live.trades} trades ({basisWords(backtestBasis())})
            </span>
          ) : null}
          <a href={`/terminal/compare/?runs=${id},${done.id}`} target="_blank" rel="noopener" className="font-semibold text-sky-300 underline">
            Compare them trade by trade
          </a>
        </p>
      ) : null}
    </div>
  );
}
