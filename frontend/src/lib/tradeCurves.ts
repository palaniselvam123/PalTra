import { useSyncExternalStore } from "react";
import { smaApi, type TradeCurve } from "./smaApi";

/**
 * Each trade's P&L line for the blotter's small graphs (display only). One store for every table on the page: a trade's
 * line is asked for once (an open trade again after `OPEN_REFRESH_MS`), many trades in one call, and each graph reads its
 * own line, so the memoized rows never re-draw when the lines arrive.
 */
const OPEN_REFRESH_MS = 60_000;
const RETRY_MS = 60_000;
const BATCH = 200;

type Entry = { curve: TradeCurve | null; at: number };

const cache = new Map<number, Entry>();
const listeners = new Set<() => void>();
const queued = new Set<number>();
const inFlight = new Set<number>();
let timer: ReturnType<typeof setTimeout> | null = null;

function emit() {
  listeners.forEach((fn) => fn());
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

async function flush() {
  timer = null;
  const ids = [...queued].filter((id) => !inFlight.has(id));
  queued.clear();
  for (let i = 0; i < ids.length; i += BATCH) {
    const part = ids.slice(i, i + BATCH);
    part.forEach((id) => inFlight.add(id));
    try {
      const { curves } = await smaApi.tradeCurves(part);
      const now = Date.now();
      for (const id of part) cache.set(id, { curve: curves[String(id)] ?? null, at: now });
    } catch {
      // Asked again after RETRY_MS; a graph already drawn keeps its line meanwhile, a new one shows "—".
      const now = Date.now();
      for (const id of part) cache.set(id, { curve: cache.get(id)?.curve ?? null, at: now });
    } finally {
      part.forEach((id) => inFlight.delete(id));
    }
    emit();
  }
}

/** Ask for the lines of these trades: ones never asked, and open ones not asked for a minute. */
export function requestCurves(trades: { id: number; open: boolean }[]) {
  const now = Date.now();
  let added = false;
  for (const { id, open } of trades) {
    const have = cache.get(id);
    const stale = !have || (open && now - have.at >= OPEN_REFRESH_MS) || (have.curve == null && now - have.at >= RETRY_MS);
    if (stale && !inFlight.has(id) && !queued.has(id)) {
      queued.add(id);
      added = true;
    }
  }
  if (added && !timer) timer = setTimeout(flush, 60);
}

/** The trade's line: undefined while it is being read, null when there is none. */
export function useTradeCurve(id: number): TradeCurve | null | undefined {
  return useSyncExternalStore(
    subscribe,
    () => cache.get(id)?.curve,
    () => undefined
  );
}
