"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import clsx from "clsx";
import { Loader2, Play, Square } from "lucide-react";
import { smaApi, type WaitAgreeRule, type WaitAgreeVerdict, type WaitAgreeView } from "@/lib/smaApi";
import { NewTag } from "@/components/ui/NewTag";

/**
 * Waiting vs executed (backend/wait_agree.py): on the days with saved Most active scans, does the executed buy / sell
 * split worked out from candles point the same way as the waiting orders? If it does, it can stand in for the waiting
 * orders on days before 2 Nov, when no scans were saved. Read-only: saved scans and cached candles, no order.
 */
const VERDICT: Record<WaitAgreeVerdict, { text: string; tone: string }> = {
  strong: { text: "Good stand-in", tone: "bg-emerald-500/15 text-emerald-300" },
  some: { text: "Rough stand-in", tone: "bg-amber-500/15 text-amber-300" },
  weak: { text: "Not a stand-in", tone: "bg-rose-500/15 text-rose-300" },
  few: { text: "Too few readings", tone: "bg-slate-500/20 text-slate-300" },
};

const pct = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(1)}%`);

export function WaitAgreement() {
  const [rule, setRule] = useState<WaitAgreeRule>({ days: 10, window: 15, top: 40, every_min: 15, level: 60 });
  const [view, setView] = useState<WaitAgreeView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(async (rows: boolean) => {
    try {
      const v = await smaApi.waitAgree(rows);
      setView((old) => (rows || !old ? v : { ...v, rows: old.rows }));
      return v;
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not read the test");
      return null;
    }
  }, []);

  const poll = useCallback(async () => {
    const v = await load(false);
    if (v?.status === "RUNNING") timer.current = setTimeout(() => void poll(), 2000);
    else if (v) await load(true);
  }, [load]);

  useEffect(() => {
    void poll();
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, [poll]);

  const start = async () => {
    setStarting(true);
    setError(null);
    try {
      await smaApi.waitAgreeStart(rule);
      void poll();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not start the test");
    } finally {
      setStarting(false);
    }
  };

  const running = view?.status === "RUNNING";
  const rep = view?.report;
  const field = "h-9 w-20 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-200";
  const th = "px-2 py-1.5 text-right font-medium";
  const td = "px-2 py-1.5 text-right tabular-nums";
  const num = (key: keyof WaitAgreeRule, label: string, min: number, max: number, unit = "") => (
    <label className="flex flex-col gap-1">
      {label}
      <span className="flex items-center gap-1">
        <input
          type="number"
          min={min}
          max={max}
          value={rule[key]}
          disabled={running}
          onChange={(e) => setRule((r) => ({ ...r, [key]: Math.min(max, Math.max(min, Number(e.target.value) || min)) }))}
          className={field}
        />
        {unit}
      </span>
    </label>
  );

  return (
    <div className="space-y-3 rounded-lg border border-slate-800 p-3">
      <div className="text-xs leading-relaxed text-slate-300">
        <p className="flex items-center gap-2 text-sm font-semibold text-slate-100">
          Waiting orders vs executed volume: can one stand in for the other? <NewTag id="ma-wait-agree" />
        </p>
        <p className="mt-1">
          Groww keeps no history of the waiting orders, so days before the first saved Most active scan (2 Nov) have no buyers /
          sellers reading and a backtest of them cannot use that check. The executed split (who traded at market) can be worked
          out from the candles of any day. This sets the two side by side on the days that <b>do</b> have saved scans: each
          saved reading of the busiest stocks against the executed buyers % of the minutes of candles just before it.
        </p>
        <p className="mt-1">
          <b>How to read it:</b> if they point the same way most of the time (70% or more), the executed volume check is a fair
          stand-in on the older days. Near 50% they tell different stories, and the older days can only be tested without the
          waiting check (the backtest switch &quot;not checked when no read is saved&quot;).
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
        {num("days", "Days of saved scans", 1, 30)}
        {num("top", "Busiest stocks a day", 1, 150)}
        {num("every_min", "One reading every", 1, 120, "min")}
        {num("window", "Candles before each reading", 1, 60, "min")}
        {num("level", "Strong side at least", 51, 95, "%")}
        {running ? (
          <button type="button" onClick={() => void smaApi.waitAgreeStop().then(() => poll())} className="inline-flex h-9 items-center gap-1 rounded-md border border-slate-700 px-3 text-sm text-slate-200">
            <Square className="h-4 w-4" /> Stop
          </button>
        ) : (
          <button type="button" onClick={() => void start()} disabled={starting} className="inline-flex h-9 items-center gap-1 rounded-md bg-accentSky px-3 text-sm font-medium text-on-accent disabled:opacity-60">
            {starting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />} Run the comparison
          </button>
        )}
      </div>
      {running && (
        <p className="flex items-center gap-2 text-xs text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin" /> Reading {view?.done ?? 0} of {view?.total || "…"} stock-days
        </p>
      )}
      {error && <p className="text-xs text-rose-300">{error}</p>}
      {view?.status === "FAILED" && <p className="text-xs text-rose-300">The test failed: {view.errors.at(-1)?.error}</p>}
      {rep && !running && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
            <span className={clsx("rounded px-2 py-0.5 text-sm font-medium", VERDICT[rep.verdict].tone)}>{VERDICT[rep.verdict].text}</span>
            <span>Same way {pct(rep.agree_pct)} of {rep.sided} readings</span>
            {rep.corr != null && <span>· correlation {rep.corr >= 0 ? "+" : ""}{rep.corr.toFixed(2)}</span>}
            {view?.params.day_list?.length ? <span>· {view.params.day_list[0]} to {view.params.day_list.at(-1)}</span> : null}
            {rep.stopped && <span className="text-amber-300">· stopped early</span>}
          </div>
          <ul className="list-disc space-y-1 pl-5 text-xs text-slate-300">
            {rep.answer.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <div className="grid gap-3 lg:grid-cols-2">
            <table className="w-full text-xs">
              <caption className="pb-1 text-left text-slate-400">When one side held the waiting orders</caption>
              <thead className="text-slate-400">
                <tr>
                  <th className="px-2 py-1.5 text-left font-medium">Waiting orders</th>
                  <th className={th}>Readings</th>
                  <th className={th}>Executed same side</th>
                  <th className={th}>Executed at the level too</th>
                </tr>
              </thead>
              <tbody>
                {rep.strong.map((s) => (
                  <tr key={s.side} className="border-t border-slate-800">
                    <td className="px-2 py-1.5">{s.side === "buyers" ? `Buyers ≥ ${view?.params.level ?? rule.level}%` : `Sellers ≥ ${view?.params.level ?? rule.level}%`}</td>
                    <td className={td}>{s.reads}</td>
                    <td className={td}>{pct(s.agree_pct)}</td>
                    <td className={td}>{pct(s.also_level_pct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <table className="w-full text-xs">
              <caption className="pb-1 text-left text-slate-400">Waiting buyers % against the executed buyers %</caption>
              <thead className="text-slate-400">
                <tr>
                  <th className="px-2 py-1.5 text-left font-medium">Waiting buyers</th>
                  <th className={th}>Readings</th>
                  <th className={th}>Average executed buyers</th>
                  <th className={th}>Executed mostly buying</th>
                </tr>
              </thead>
              <tbody>
                {rep.buckets.map((b) => (
                  <tr key={b.range} className="border-t border-slate-800">
                    <td className="px-2 py-1.5">{b.range}</td>
                    <td className={td}>{b.reads}</td>
                    <td className={td}>{pct(b.avg_exec)}</td>
                    <td className={td}>{pct(b.exec_buy_pct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <table className="w-full text-xs">
              <caption className="pb-1 text-left text-slate-400">Day by day</caption>
              <thead className="text-slate-400">
                <tr>
                  <th className="px-2 py-1.5 text-left font-medium">Day</th>
                  <th className={th}>Readings</th>
                  <th className={th}>Same way</th>
                </tr>
              </thead>
              <tbody>
                {rep.by_day.map((d) => (
                  <tr key={d.day} className="border-t border-slate-800">
                    <td className="px-2 py-1.5">{d.day}</td>
                    <td className={td}>{d.reads}</td>
                    <td className={td}>{pct(d.agree_pct)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="max-h-80 overflow-auto">
              <table className="w-full text-xs">
                <caption className="pb-1 text-left text-slate-400">Stock by stock (most readings first)</caption>
                <thead className="text-slate-400">
                  <tr>
                    <th className="px-2 py-1.5 text-left font-medium">Stock</th>
                    <th className={th}>Readings</th>
                    <th className={th}>Same way</th>
                  </tr>
                </thead>
                <tbody>
                  {rep.by_stock.map((s) => (
                    <tr key={s.symbol} className="border-t border-slate-800">
                      <td className="px-2 py-1.5">{s.symbol}</td>
                      <td className={td}>{s.reads}</td>
                      <td className={td}>{pct(s.agree_pct)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
          {view && view.errors.length > 0 && (
            <p className="text-xs text-amber-300">{view.errors.length} stock-day(s) could not be read, e.g. {view.errors[0].symbol}: {view.errors[0].error}</p>
          )}
        </div>
      )}
    </div>
  );
}
