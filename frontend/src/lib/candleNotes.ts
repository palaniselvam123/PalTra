/**
 * The bot's own note on each closed candle (backend candle_why.py; display only): what its entry signal read and why
 * it did / did not order while flat, or each exit's reading and why none closed the trade while in one. The chart's
 * hover line shows these instead of guessing from the candles.
 */
import { istClock } from "@/lib/trendReads";

export type CandleNoteLine = { ok: boolean | null; text: string };
export type CandleNoteEvent = { t: number; kind: "entry" | "exit"; side: "LONG" | "SHORT"; price: number | null; reason: string; gross?: number | null; detail?: string };

export type CandleNote = {
  /** The candle's start and end (unix seconds) and its size in minutes (the bot's own candle). */
  start: number;
  end: number;
  minutes: number;
  /** FLAT (no order), ENTERED (this candle's close placed an order), HELD (in a trade, nothing closed it),
   * EXITED (a trade closed here, flat after), OFF (the bot was not running). */
  state: "FLAT" | "ENTERED" | "HELD" | "EXITED" | "OFF";
  head: string;
  /** In a trade: the stop, target and each exit that is on, read on this candle. */
  lines: CandleNoteLine[];
  /** The entry checks for the signal's side (or, with no signal, the side the SMAs lean: `checks_side`). */
  checks: CandleNoteLine[];
  checks_side?: "LONG" | "SHORT";
  side?: "LONG" | "SHORT";
  read?: string;
  refused?: string;
  /** When the refused entry was asked for (epoch seconds). */
  refused_at?: number;
  /** The bot's signal line, when this candle changed it. */
  signal?: string;
  events: CandleNoteEvent[];
  close?: number | null;
};

/** The notes for a chart candle starting at `time` of `bar` minutes: every bot candle inside it, or the bot candle
 * holding it when the chart's candle is smaller than the bot's. Oldest first. */
export function notesFor(notes: CandleNote[] | null | undefined, time: number, bar: number): CandleNote[] {
  if (!notes?.length) return [];
  const end = time + bar * 60;
  const inside = notes.filter((n) => n.start >= time && n.start < end);
  if (inside.length) return inside.sort((a, b) => a.start - b.start);
  const holding = notes.find((n) => n.start <= time && time < n.end);
  return holding ? [holding] : [];
}

/** The latest note at or before `time` (for a forming candle: the last one closed). */
export function latestNote(notes: CandleNote[] | null | undefined, time: number): CandleNote | null {
  if (!notes?.length) return null;
  let best: CandleNote | null = null;
  for (const n of notes) if (n.end <= time + 1 && (!best || n.start > best.start)) best = n;
  return best;
}

export const noteSpan = (n: CandleNote) => `${istClock(n.start)}–${istClock(n.end)}`;
