"use client";

/**
 * The "this bot is already running a backtest" question (lib/backtestGate.ts), mounted once in the root layout so any
 * screen's start button can ask it: stop the running backtest and run this one, add this one to the backtest queue,
 * or cancel. Display only: the choice goes back to the button that asked.
 */
import { useEffect, useRef, useState } from "react";
import { ListPlus, Square, X } from "lucide-react";
import { setBusyAsker, type BusyChoice, type BusyQuestion } from "@/lib/backtestGate";

const STATUS: Record<string, string> = { LOADING: "loading its candles", PLAYING: "playing", PAUSED: "paused" };

function when(q: BusyQuestion): string {
  const r = q.running;
  const days = r.end_date && r.end_date !== r.date ? `${r.date} → ${r.end_date}` : r.date ?? "";
  const clock = r.clock ? ` · at ${r.clock.slice(11, 16)}` : "";
  const run = r.run_id ? `run #${r.run_id} · ` : "";
  const stocks = r.symbols?.length ? ` · ${r.symbols.length} stock(s)` : "";
  return `${run}${days}${clock}${stocks}`;
}

export function BacktestBusyHost() {
  const [q, setQ] = useState<BusyQuestion | null>(null);
  const resolver = useRef<((c: BusyChoice) => void) | null>(null);
  const first = useRef<HTMLButtonElement | null>(null);
  const box = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setBusyAsker(
      (question) =>
        new Promise<BusyChoice>((resolve) => {
          resolver.current?.("cancel");
          resolver.current = resolve;
          setQ(question);
        }),
    );
    return () => setBusyAsker(null);
  }, []);

  useEffect(() => {
    if (q) first.current?.focus();
  }, [q]);

  const answer = (c: BusyChoice) => {
    resolver.current?.(c);
    resolver.current = null;
    setQ(null);
  };

  if (!q) return null;
  const status = STATUS[q.running.status] ?? q.running.status.toLowerCase();
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.preventDefault();
      answer("cancel");
    }
    if (e.key === "Tab" && box.current) {
      const items = Array.from(box.current.querySelectorAll<HTMLElement>("button:not([disabled])"));
      if (!items.length) return;
      const i = items.indexOf(document.activeElement as HTMLElement);
      if (e.shiftKey && i <= 0) {
        e.preventDefault();
        items[items.length - 1].focus();
      } else if (!e.shiftKey && i === items.length - 1) {
        e.preventDefault();
        items[0].focus();
      }
    }
  };
  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 p-4" onMouseDown={() => answer("cancel")}>
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-labelledby="bt-busy-title"
        aria-describedby="bt-busy-body"
        onMouseDown={(e) => e.stopPropagation()}
        onKeyDown={onKey}
        className="w-full max-w-lg rounded-xl border border-slate-700 bg-surface p-4 text-sm text-slate-200 shadow-card"
      >
        <div className="flex items-start gap-2">
          <h2 id="bt-busy-title" className="flex-1 text-base font-semibold text-slate-100">
            Bot {q.bot} is already running a backtest
          </h2>
          <button type="button" onClick={() => answer("cancel")} aria-label="Cancel" className="rounded-md p-1 text-slate-400 hover:bg-white/5">
            <X size={16} aria-hidden />
          </button>
        </div>
        <div id="bt-busy-body" className="mt-2 space-y-2">
          <p>
            <span className="text-slate-400">Running now ({status}):</span> {when(q) || "a backtest"}
          </p>
          <p>
            <span className="text-slate-400">You asked for:</span> {q.label}
          </p>
          <p className="text-slate-300">Do you want to stop it and run this backtest, add this one to the queue, or cancel?</p>
        </div>
        <div className="mt-4 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
          <button
            ref={first}
            type="button"
            onClick={() => answer("terminate")}
            className="inline-flex min-h-10 items-center justify-center gap-1.5 rounded-md bg-rose-600 px-3 font-semibold text-white hover:bg-rose-500"
          >
            <Square size={14} aria-hidden /> Stop it and run this one
          </button>
          <button
            type="button"
            disabled={Boolean(q.noQueue)}
            onClick={() => answer("queue")}
            title={q.noQueue ?? undefined}
            className="inline-flex min-h-10 items-center justify-center gap-1.5 rounded-md bg-accentSky px-3 font-semibold text-on-accent hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <ListPlus size={14} aria-hidden /> Add to the queue
          </button>
          <button
            type="button"
            onClick={() => answer("cancel")}
            className="inline-flex min-h-10 items-center justify-center rounded-md px-3 font-semibold text-slate-200 ring-1 ring-inset ring-slate-600 hover:bg-white/5"
          >
            Cancel
          </button>
        </div>
        <p className="mt-3 text-xs text-slate-400">
          {q.noQueue
            ? q.noQueue
            : "The queue plays one backtest at a time: this one starts, at the speed you picked, once the backtest now playing (and any other bot's) has finished. You can see and remove it under Scalp → Backtest → Backtest queue."}{" "}
          Stopping keeps the days it has finished in the Backtests tab.
        </p>
      </div>
    </div>
  );
}
