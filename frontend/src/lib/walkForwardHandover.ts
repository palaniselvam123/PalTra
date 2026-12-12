/**
 * Hand settings found by another tool (the Strategy lab's result, "Find best settings" on a backtest) to the
 * walk-forward search, so they are judged on days they were not chosen on. Kept in the browser until the page reads it.
 */
import type { WfValue } from "@/lib/smaApi";

export type WfHandover = {
  from: string;
  bot?: number;
  symbols?: string[];
  date?: string;
  end_date?: string;
  sets: { label: string; changes: Record<string, WfValue> }[];
};

const KEY = "wf.handover";

/** Only plain values survive (a setting is a tick, a number or a word). */
export function plainChanges(raw: Record<string, unknown>): Record<string, WfValue> {
  const out: Record<string, WfValue> = {};
  for (const [k, v] of Object.entries(raw)) {
    if (typeof v === "boolean" || typeof v === "number" || typeof v === "string") out[k] = v;
  }
  return out;
}

export function handToWalkForward(h: WfHandover): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(h));
  } catch {
    /* private mode: the page opens without the hand-over */
  }
  window.open("/scalp/#walkforward", "_blank");
}

export function takeHandover(): WfHandover | null {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return null;
    localStorage.removeItem(KEY);
    const got = JSON.parse(raw) as WfHandover;
    return got && Array.isArray(got.sets) ? got : null;
  } catch {
    return null;
  }
}
