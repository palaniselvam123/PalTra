/**
 * One check before any backtest starts, from any screen (owner's request): when that bot's replay player is already
 * busy (loading, playing or paused), ask whether to stop it and run this one, add this one to the backtest queue, or
 * cancel. The question is drawn by `components/Layout/BacktestBusyHost.tsx` (mounted once in the root layout).
 * Practice money only: a replay never orders.
 */
import { smaApi, type ReplayInfo } from "@/lib/smaApi";

export const BUSY_STATUSES = ["LOADING", "PLAYING", "PAUSED"] as const;
export const isBusy = (info: Pick<ReplayInfo, "status"> | null | undefined) =>
  Boolean(info && (BUSY_STATUSES as readonly string[]).includes(info.status));

export type BusyChoice = "terminate" | "queue" | "cancel";
export type BusyQuestion = {
  bot: number;
  /** What is playing now on that bot. */
  running: ReplayInfo;
  /** What the person pressed, in words. */
  label: string;
  /** Why "Add to the queue" is not offered (no queue for this kind of start); null = offered. */
  noQueue: string | null;
};

type Asker = (q: BusyQuestion) => Promise<BusyChoice>;
let asker: Asker | null = null;
/** Set by the host component; without one (no host mounted) the browser's own confirm is used. */
export function setBusyAsker(fn: Asker | null) {
  asker = fn;
}

async function ask(q: BusyQuestion): Promise<BusyChoice> {
  if (asker) return asker(q);
  return window.confirm(`${q.bot === 6 ? "The MCX desk" : `Bot ${q.bot}`} is already running a backtest. Stop it and run "${q.label}"?`) ? "terminate" : "cancel";
}

export type GateResult = "go" | "queued" | "cancelled";

export type GateOptions = {
  /** What is being started, e.g. "replay of 3 stocks, 2 Dec → 5 Dec". */
  label: string;
  /** How to queue the same start: the route it calls and its body. Leave out when it cannot be queued. */
  queue?: { path: string; payload: Record<string, unknown> };
  /** Shown instead of "Add to the queue" when `queue` is left out. */
  noQueue?: string;
};

/** Wait (up to `ms`) until the bot's player is no longer busy after a stop. */
async function waitIdle(bot: number, ms = 20000): Promise<void> {
  const until = Date.now() + ms;
  while (Date.now() < until) {
    const info = await smaApi.replayInfoFor(bot).catch(() => null);
    if (!isBusy(info)) return;
    await new Promise((r) => setTimeout(r, 700));
  }
  throw new Error(`Bot ${bot}'s backtest did not stop in time. Try again in a moment.`);
}

/**
 * Call just before starting a backtest on `bot`. "go" = start it now (the bot was free, or its backtest has been
 * stopped), "queued" = it was added to the backtest queue instead (do not start it), "cancelled" = do nothing.
 * Bots 1-4 have a replay player each; any other bot (Bot 5 follows another bot's replay) is not checked.
 */
export async function gateBacktest(bot: number, opts: GateOptions): Promise<GateResult> {
  if (!(bot >= 1 && bot <= 4)) return "go";
  const running = await smaApi.replayInfoFor(bot).catch(() => null);
  if (!running || !isBusy(running)) return "go";
  const choice = await ask({
    bot,
    running,
    label: opts.label,
    noQueue: opts.queue ? null : opts.noQueue ?? "This kind of backtest cannot wait in the queue.",
  });
  if (choice === "cancel") return "cancelled";
  if (choice === "queue" && opts.queue) {
    await smaApi.backtestQueueAny({ bot, label: opts.label, path: opts.queue.path, payload: opts.queue.payload });
    return "queued";
  }
  await smaApi.replayStopBot(bot);
  await waitIdle(bot);
  return "go";
}

/** The words for a gate result that did not start anything (for a status line), else null. */
export function gateNote(result: GateResult, bot: number): string | null {
  if (result === "queued") return `Added to the backtest queue: it plays when Bot ${bot}'s backtest (and any other playing) has finished.`;
  if (result === "cancelled") return "Not started: the backtest already running was left alone.";
  return null;
}
