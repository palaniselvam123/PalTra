"use client";

import clsx from "clsx";
import { FlaskConical, Loader2, Play, Sparkles } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { handToWalkForward, plainChanges } from "@/lib/walkForwardHandover";
import { backtestBasis } from "@/lib/pnlBasis";
import { smaApi, type ReplayRun, type RunTune, type TunePlan } from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { isLiveBook, paperPlayers, runName, runWords } from "@/lib/liveBook";

/**
 * Find better settings from a backtest's missed entries (backend/miss_tune.py): loosen the checks that held trades
 * back, one change at a time, and keep the combination whose let-through trades would have made the most. Then
 * "Backtest these settings" plays the same days with them (only that new run; the bot's settings are not touched)
 * and shows the real result next to this run. Practice money; no order.
 */
const rs = (v: number | null | undefined, sign = true) =>
  v == null ? "—" : `${sign && v > 0 ? "+" : ""}₹${Math.round(v).toLocaleString("en-IN")}`;

type Test = { runId: number | null; bot: number; status: string; error?: string; result?: ReplayRun };

export function BestSettings({ runId }: { runId: number }) {
  const [data, setData] = useState<RunTune | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tests, setTests] = useState<Record<string, Test>>({});
  const [base, setBase] = useState<ReplayRun | null>(null);
  const timers = useRef<ReturnType<typeof setTimeout>[]>([]);

  useEffect(() => () => timers.current.forEach(clearTimeout), []);

  const find = async () => {
    setBusy(true);
    setError(null);
    try {
      setData(await smaApi.replayRunTune(runId));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not work out better settings");
    } finally {
      setBusy(false);
    }
  };

  const follow = (key: string, bot: number, newRun: number | null) => {
    const tick = async () => {
      try {
        const info = await smaApi.replayInfoFor(bot);
        const id = newRun ?? info.run_id ?? null;
        if (info.status === "LOADING" || info.status === "PLAYING" || info.status === "PAUSED") {
          const day = info.days_total ? ` · day ${(info.day_index ?? 0) + 1} of ${info.days_total}` : "";
          setTests((t) => ({ ...t, [key]: { runId: id, bot, status: `Playing on ${info.bot_name ?? `Bot ${bot}`}${day}` } }));
          timers.current.push(setTimeout(() => void tick(), 4000));
          return;
        }
        if (id == null) {
          setTests((t) => ({ ...t, [key]: { runId: null, bot, status: "", error: info.error || "The backtest did not start." } }));
          return;
        }
        const [result, mine] = await Promise.all([smaApi.replayRun(id), base ? Promise.resolve(base) : smaApi.replayRun(runId)]);
        setBase(mine);
        setTests((t) => ({ ...t, [key]: { runId: id, bot, status: result.status, result } }));
      } catch (e) {
        setTests((t) => ({ ...t, [key]: { runId: newRun, bot, status: "", error: e instanceof Error ? e.message : "Lost the backtest" } }));
      }
    };
    void tick();
  };

  const test = async (key: string, plan: TunePlan) => {
    setTests((t) => ({ ...t, [key]: { runId: null, bot: 0, status: "Starting…" } }));
    try {
      const run = await smaApi.replayRun(runId).catch(() => null);
      let bot = Math.min(4, Math.max(1, Number(run?.settings?.bot ?? 1) || 1));
      if (isLiveBook(runId)) {
        // A bot's real days: played on a bot in PAPER (its own when it is), with the settings those trades had.
        const free = paperPlayers(runId, await smaApi.bots())[0];
        if (!free) throw new Error("Bots 1-4 are all LIVE: a backtest needs one bot in PAPER to play on.");
        bot = free;
      }
      const g = await gateBacktest(bot, {
        label: `best-settings test of ${runWords(runId)} (${Object.keys(plan.changes).length} change(s))`,
        queue: { path: `/api/replay/runs/${runId}/tune-backtest`, payload: { changes: plan.changes, speed: 300, ...(isLiveBook(runId) ? { bot } : {}) } },
      });
      if (g !== "go") {
        setTests((t) => ({ ...t, [key]: { runId: null, bot, status: gateNote(g, bot) ?? "" } }));
        return;
      }
      const info = await smaApi.replayRunTuneBacktest(runId, plan.changes, bot);
      follow(key, info.bot ?? 1, info.run_id ?? null);
    } catch (e) {
      setTests((t) => ({ ...t, [key]: { runId: null, bot: 0, status: "", error: e instanceof Error ? e.message : "Could not start the backtest" } }));
    }
  };

  const walkForward = async () => {
    if (!data?.best) return;
    const run = await smaApi.replayRun(runId).catch(() => null);
    const sets = [{ label: `Best found from ${runWords(runId)}`, changes: plainChanges(data.best.changes as Record<string, unknown>) }];
    if (data.safe && JSON.stringify(data.safe.changes) !== JSON.stringify(data.best.changes)) {
      sets.push({ label: `Safer pick from ${runWords(runId)}`, changes: plainChanges(data.safe.changes as Record<string, unknown>) });
    }
    handToWalkForward({
      from: `Find best settings on ${runWords(runId)}`,
      bot: Math.min(4, Math.max(1, Number(run?.settings?.bot ?? 1) || 1)),
      symbols: (run?.symbols ?? []).slice(0, 24),
      sets,
    });
  };

  const basis = backtestBasis() === "net" ? "after charges" : "before charges";

  return (
    <section className="rounded-xl border border-violet-400/30 bg-violet-400/[0.04] p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-3xl text-xs leading-relaxed text-slate-300">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <Sparkles size={15} className="text-violet-300" /> Find better settings from these missed entries <NewTag id="run-best-settings" /> <NewTag id="run-best-settings-likely" />
          </h3>
          <p className="mt-1">
            Tries looser levels for the checks that held trades back (order-flow %, executed volume, ADX, volume, RSI range, or a
            check off), one change at a time, and keeps the combination whose let-through trades would have made the most after
            charges, each traded as the bot would (its stop, target and square-off, one trade per stock at a time). Then <b>Backtest these settings</b> plays the same days with them so you see the real profit. Your bot&apos;s
            own settings are not changed.
          </p>
        </div>
        <button type="button" onClick={() => void find()} disabled={busy}
          className="inline-flex h-9 items-center gap-2 rounded-md bg-violet-500 px-3 text-sm font-medium text-white disabled:opacity-60">
          {busy ? <Loader2 size={15} className="animate-spin" /> : <FlaskConical size={15} />} Find best settings
        </button>
      </div>
      {error && <p className="mt-2 text-xs text-loss">{error}</p>}
      {data && (
        <div className="mt-3 space-y-3">
          <ul className="list-disc space-y-1 pl-5 text-xs text-slate-300">
            {data.answer.map((line) => <li key={line}>{line}</li>)}
          </ul>
          <p className="text-[11px] text-slate-500">
            Read from {data.measurable} of {data.misses} missed entries (the rest entered later anyway, or have no price after them).
            {data.basis === "likely"
              ? ` ${data.followed ?? 0} followed on the day's candles with this run's stop, target and square-off, one trade per stock at a time.`
              : " The candles of these days are not cached here, so each trade is held to the day's end (best case)."}
          </p>
          <div className="grid gap-3 lg:grid-cols-2">
            {([["best", "Best found", data.best], ["safe", "Safer pick (pays in both halves of the days)", data.safe]] as const).map(
              ([key, title, plan]) =>
                plan && !(key === "safe" && JSON.stringify(plan.changes) === JSON.stringify(data.best?.changes)) ? (
                  <PlanCard key={key} title={title} plan={plan} run={data.run} test={tests[key]} base={base} basis={basis}
                    onTest={() => void test(key, plan)} />
                ) : null
            )}
          </div>
          {data.best ? (
            <p className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
              <button type="button" onClick={() => void walkForward()}
                title="These settings were found on this run's own days, so they look good on them. Walk-forward replays them through the real bot next to the bot as it is now and judges only days the choice never saw. Opens the Walk-forward tab with them filled in; nothing starts until you press Start there."
                className="inline-flex h-8 items-center gap-1 rounded-md border border-slate-600 px-3 text-xs text-slate-200 hover:bg-slate-800">
                Test walk-forward <NewTag id="walk-forward" link={false} />
              </button>
              Are they luck? Judge them on days they were not found on.
            </p>
          ) : null}
          {data.singles.length > 0 && (
            <details className="rounded-lg border border-slate-800 p-3 text-xs">
              <summary className="cursor-pointer text-slate-300">Each change on its own ({data.singles.length})</summary>
              <div className="mt-2 max-h-80 overflow-auto">
                <table className="w-full">
                  <thead className="text-slate-400">
                    <tr>
                      <th className="px-2 py-1 text-left font-medium">Change</th>
                      <th className="px-2 py-1 text-right font-medium">Trades added</th>
                      <th className="px-2 py-1 text-right font-medium">Ended in profit</th>
                      <th className="px-2 py-1 text-right font-medium">Run trades dropped</th>
                      <th className="px-2 py-1 text-right font-medium">Likely (after charges)</th>
                      <th className="px-2 py-1 text-right font-medium">Held to close</th>
                      <th className="px-2 py-1 text-right font-medium">Both halves</th>
                      <th className="px-2 py-1" />
                    </tr>
                  </thead>
                  <tbody>
                    {data.singles.map((s) => {
                      const key = `one:${s.text}`;
                      return (
                        <tr key={s.text} className="border-t border-slate-800">
                          <td className="px-2 py-1">{s.text}</td>
                          <td className="px-2 py-1 text-right tabular-nums">{s.trades}</td>
                          <td className="px-2 py-1 text-right tabular-nums">{s.wins}</td>
                          <td className="px-2 py-1 text-right tabular-nums">{s.displaced ?? 0}</td>
                          <td className={clsx("px-2 py-1 text-right tabular-nums", s.net >= 0 ? "text-profit" : "text-loss")}>{rs(s.net)}</td>
                          <td className="px-2 py-1 text-right tabular-nums text-slate-400">{rs(s.close_net ?? s.net)}</td>
                          <td className="px-2 py-1 text-right">{s.holds ? "yes" : "no"}</td>
                          <td className="px-2 py-1 text-right">
                            <TestButton test={tests[key]} small onTest={() => void test(key, { changes: s.changes, lines: [s.text], holds: s.holds, added: s, steps: [] })} />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </div>
      )}
    </section>
  );
}

function TestButton({ test, onTest, small }: { test?: Test; onTest: () => void; small?: boolean }) {
  const running = !!test && !test.error && !test.result;
  return (
    <button type="button" onClick={onTest} disabled={running}
      className={clsx("inline-flex items-center gap-1 rounded-md border border-violet-400/40 text-violet-200 disabled:opacity-60",
        small ? "px-2 py-0.5 text-[11px]" : "h-8 px-3 text-xs")}>
      {running ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />} {small ? "Backtest" : "Backtest these settings"}
    </button>
  );
}

function PlanCard({ title, plan, run, test, base, basis, onTest }: {
  title: string; plan: TunePlan; run: RunTune["run"]; test?: Test; base: ReplayRun | null; basis: string; onTest: () => void;
}) {
  const result = test?.result;
  return (
    <div className="space-y-2 rounded-lg border border-slate-800 p-3 text-xs">
      <div className="flex items-center justify-between gap-2">
        <p className="font-semibold text-slate-100">{title}</p>
        {!plan.holds && <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] text-amber-300">may be luck</span>}
      </div>
      <table className="w-full">
        <thead className="text-slate-400">
          <tr>
            <th className="px-1 py-1 text-left font-medium">Change</th>
            <th className="px-1 py-1 text-right font-medium">Adds</th>
            <th className="px-1 py-1 text-right font-medium">Trades added so far</th>
          </tr>
        </thead>
        <tbody>
          {plan.steps.map((s) => (
            <tr key={s.text} className="border-t border-slate-800">
              <td className="px-1 py-1">{s.text}</td>
              <td className="px-1 py-1 text-right tabular-nums text-profit">{rs(s.gain)}</td>
              <td className="px-1 py-1 text-right tabular-nums">{s.trades}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {plan.added.basis === "likely" ? (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Stat label="This run (after charges)" value={rs(run.net, false)} sub={`${run.trades} trades`} />
          <Stat label="Likely extra" value={rs(plan.added.net)} cls={plan.added.net >= 0 ? "text-profit" : "text-loss"}
            sub={`${plan.added.trades} new trades (${plan.added.stopped ?? 0} stopped) · ${plan.added.displaced ?? 0} of the run's dropped`} />
          <Stat label="Likely total" value={rs(run.net + plan.added.net, false)} sub="with the stop, one trade per stock" />
          <Stat label="Best case total" value={rs(run.net + (plan.added.close_net ?? 0), false)} cls="text-slate-400"
            sub={`each of ${plan.added.close_trades ?? 0} trades held to the day's end`} />
        </div>
      ) : (
        <div className="grid grid-cols-3 gap-2">
          <Stat label="This run (after charges)" value={rs(run.net, false)} sub={`${run.trades} trades`} />
          <Stat label="Estimated extra" value={rs(plan.added.net)} sub={`${plan.added.trades} more trades`} cls="text-profit" />
          <Stat label="Estimated total" value={rs(run.net + plan.added.net, false)} sub="held to the day's end (best case)" />
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <TestButton test={test} onTest={onTest} />
        {test?.status && !test.result && <span className="text-slate-400">{test.status}</span>}
        {test?.error && <span className="text-loss">{test.error}</span>}
      </div>
      {result && base && (
        <div className="rounded-md border border-slate-700 bg-surface2 p-2">
          <p className="text-slate-300">
            Real backtest, run #{result.id} ({result.status.toLowerCase()}), {basis}:
          </p>
          <div className="mt-1 grid grid-cols-3 gap-2">
            <Stat label={isLiveBook(base.id) ? runName(base.id) : `Run #${base.id}`} value={rs(base.totals.net, false)} sub={`${base.totals.trades} trades · ${Math.round(base.totals.win_rate)}% win`} />
            <Stat label={`Run #${result.id}`} value={rs(result.totals.net, false)} sub={`${result.totals.trades} trades · ${Math.round(result.totals.win_rate)}% win`} />
            <Stat label="Difference" value={rs(result.totals.net - base.totals.net)}
              cls={result.totals.net >= base.totals.net ? "text-profit" : "text-loss"}
              sub={result.totals.net >= base.totals.net ? "better than now" : "worse than now"} />
          </div>
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, sub, cls }: { label: string; value: string; sub?: string; cls?: string }) {
  return (
    <div>
      <p className="text-[11px] text-slate-500">{label}</p>
      <p className={clsx("text-sm font-semibold tabular-nums text-slate-100", cls)}>{value}</p>
      {sub && <p className="text-[11px] text-slate-500">{sub}</p>}
    </div>
  );
}
