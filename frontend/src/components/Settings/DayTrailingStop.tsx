"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import clsx from "clsx";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { NewTag } from "@/components/ui/NewTag";
import { DayTslBest, tslText } from "@/components/Settings/SafetyNetBest";
import { UnitSwitch, type LevelUnit } from "@/components/Settings/CapitalLevel";
import { C, Legend, TimeChart, money } from "@/components/PnlDashboard/charts";
import { inr, smaApi, type AllBotsGuard as Guard, type DayTslTry, type PnlDashRun, type DayTslRuleSet } from "@/lib/smaApi";

const box = "min-h-9 w-32 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100 disabled:opacity-50";
const num = (v: string) => Math.max(0, Number(v) || 0);
const toPct = (rs: number, cap: number) => Math.round(((rs / cap) * 100) * 1000) / 1000;
const toRs = (pct: number, cap: number) => Math.round((pct * cap) / 100);

/** The stop for the day's best P&L: `sl` under ₹0, `move` higher for each full `step` (all_bots_guard.tsl_level). */
export function stopFor(best: number, sl: number, step: number, move: number): number {
  const m = move > 0 ? Math.min(move, step) : step;
  const steps = step > 0 ? Math.floor(Math.max(0, best) / step + 1e-9) : 0;
  return -sl + m * steps;
}

/**
 * All bots: a trailing stop on the day's P&L (all_bots_guard.tsl_rule), like the trailing stop on one trade. The stop
 * starts a set amount under ₹0 and moves up each time the day's best P&L (closed + open, Bots 1-4, before charges) gains
 * a full step, never down; when the P&L falls to it every bot is panic squared off for the day. The chart below plays
 * the numbers in the form (not saved) on the bots' market days or a backtest run: one day minute by minute with its
 * stop line, and the running total held to the close against with the stop. Read-only apart from Save.
 */
export function DayTrailingStop() {
  const [guard, setGuard] = useState<Guard | null>(null);
  const [on, setOn] = useState(false);
  const [unit, setUnit] = useState<LevelUnit>("RS");
  const [sl, setSl] = useState("5000");
  const [step, setStep] = useState("1000");
  const [move, setMove] = useState("1000");
  const [note, setNote] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback((fill: boolean) => {
    smaApi
      .allBotsGuard()
      .then((g) => {
        setGuard(g);
        if (fill) {
          setOn(Boolean(g.tsl));
          setUnit(g.tsl_unit ?? "RS");
          setSl(String(g.tsl_sl ?? 5000));
          setStep(String(g.tsl_step ?? 1000));
          setMove(String(g.tsl_move || g.tsl_step || 1000));
        }
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    load(true);
    const poll = setInterval(() => load(false), 10000);
    return () => clearInterval(poll);
  }, [load]);

  const cap = guard?.capital ?? 0;
  const switchUnit = (u: LevelUnit) => {
    if (u === unit) return;
    if (cap > 0) {
      // Keep the same levels: ₹ ↔ % of the capital loaded.
      const conv = (v: string) => String(u === "PCT" ? toPct(num(v), cap) : toRs(num(v), cap));
      setSl(conv(sl));
      setStep(conv(step));
      setMove(conv(move));
    }
    setUnit(u);
  };

  const problem =
    num(sl) <= 0
      ? "Set how far under ₹0 the stop starts."
      : num(step) <= 0
        ? "Set how much the day's best P&L must gain before the stop moves."
        : num(move) > num(step)
          ? "Move the stop by no more than the step, so it never sits above the day's best."
          : unit === "PCT" && cap <= 0
            ? "Load money in the practice wallet first, or enter ₹ amounts."
            : null;
  // The three numbers in ₹ now.
  const rs = (v: string) => (unit === "PCT" ? (num(v) * cap) / 100 : num(v));
  const slRs = rs(sl);
  const stepRs = rs(step);
  const moveRs = Math.min(rs(move) || stepRs, stepRs);

  const save = async () => {
    if (on && problem) return setNote(problem);
    const live = on ? await smaApi.bots().then((x) => x.some((bot) => bot.mode === "LIVE")).catch(() => false) : false;
    if (live && !window.confirm("A bot is LIVE. When the trailing stop is hit, every bot's real Groww positions are squared off. Save?"))
      return;
    setSaving(true);
    try {
      const g = await smaApi.saveDayTsl({ on, unit, sl: num(sl), step: num(step), move: num(move) });
      setGuard(g);
      setNote(on ? "Saved. Watched every 5 s while NSE is open; backtests use it too." : "Saved: trailing stop off.");
    } catch (err: unknown) {
      setNote(err instanceof Error ? err.message : "Could not save");
    } finally {
      setSaving(false);
    }
  };

  const total = guard?.total ?? 0;
  const stopNow = guard?.tsl ? (guard.tsl_stop ?? null) : null;
  const breakevenAt = !problem && moveRs > 0 ? stepRs * Math.ceil(slRs / moveRs - 1e-9) : null;
  const unitWord = unit === "PCT" ? "% of capital" : "₹";
  const other = (v: string) =>
    unit === "PCT" ? (cap > 0 && num(v) > 0 ? `= ${inr((num(v) * cap) / 100, 0)}` : "") : cap > 0 && num(v) > 0 ? `= ${toPct(num(v), cap)} % of capital` : "";

  return (
    <SettingsCard
      id="all-bots-day-tsl"
      title={
        <>
          All bots: trailing stop on the day&apos;s P&amp;L <NewTag id="day-pnl-tsl" />
        </>
      }
      status={guard ? { on: Boolean(guard.tsl && guard.effective?.tsl), text: guard.tsl && !guard.effective?.tsl ? "On · no capital" : undefined } : null}
      summary="Like the trailing stop on a trade, but on all bots' day P&L together: it starts a set amount under ₹0 and moves up each time the day's best P&L gains a step, never down. When the P&L falls to it, every bot closes for the day."
      help={
        <>
          The day&apos;s P&amp;L is today&apos;s closed trades plus the open trades of Bots 1-4, before charges (the same figure as the
          day target). The stop starts the first amount under ₹0, so it is a loss quit too. Each time the day&apos;s best P&amp;L gains
          one full step, the stop moves up by the move amount (never more than the step); it never moves down.
          <br />
          <br />
          Example with ₹5,000 / ₹1,000 / ₹1,000: the stop starts at −₹5,000. Once the day was up ₹3,500 it is at −₹2,000. From a
          best of ₹5,000 it sits at ₹0, so the day can no longer end in a loss. At a best of ₹12,000 it is at +₹7,000.
          <br />
          <br />
          When the P&amp;L falls to the stop, every bot is panic squared off (LIVE stops cancelled first) and stays stopped today,
          like the day target. It works next to the day stop loss and the profit safety net: whichever is hit first closes. The
          day&apos;s best is kept across a restart (read from the P&amp;L log). Backtests use it too: each replayed day follows its own
          best. % of capital reads the practice wallet&apos;s money loaded.
        </>
      }
    >
      <label className="mt-3 flex min-h-9 items-center gap-2 text-sm font-semibold text-slate-100">
        <input type="checkbox" checked={on} onChange={(e) => setOn(e.target.checked)} className="h-4 w-4 accent-violet-400" />
        Trailing stop on
      </label>
      <UnitSwitch unit={unit} onChange={switchUnit} capital={cap} />
      <div className="mt-3 flex flex-wrap items-end gap-3">
        <NumberBox label={`Stop starts under ₹0 by (${unitWord})`} value={sl} onChange={setSl} hint={other(sl)} />
        <NumberBox label={`Each time the day's best gains (${unitWord})`} value={step} onChange={setStep} hint={other(step)} />
        <NumberBox label={`Move the stop up by (${unitWord})`} value={move} onChange={setMove} hint={other(move) || "at most the step"} />
        <button
          type="button"
          onClick={() => {
            setUnit("RS");
            setSl("5000");
            setStep("1000");
            setMove("1000");
          }}
          className="min-h-9 rounded-md px-3 text-xs text-slate-300 ring-1 ring-inset ring-white/15 hover:bg-white/5"
        >
          Use ₹5,000 / ₹1,000 / ₹1,000
        </button>
      </div>
      {!problem ? (
        <p className="mt-2 text-xs text-slate-400">
          Best ₹0 → stop {money(-slRs)} · best {inr(stepRs * 3.5, 0)} → stop {money(stopFor(stepRs * 3.5, slRs, stepRs, moveRs))} · best{" "}
          {inr(slRs + stepRs * 7, 0)} → stop {money(stopFor(slRs + stepRs * 7, slRs, stepRs, moveRs))}
          {breakevenAt != null ? <> · from a best of {inr(breakevenAt, 0)} the day can no longer end in a loss</> : null}
        </p>
      ) : (
        <p className="mt-2 text-xs text-amber-300">{problem}</p>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button
          type="button"
          disabled={saving}
          onClick={save}
          className="min-h-9 rounded-md px-4 text-xs font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
        >
          Save
        </button>
        {note ? (
          <p role="status" className="text-xs text-slate-400">
            {note}
          </p>
        ) : null}
      </div>

      {guard ? (
        <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-sm text-slate-300">
          <span>
            Live P&amp;L now:{" "}
            <span className={clsx("font-mono font-semibold", total > 0 ? "text-emerald-300" : total < 0 ? "text-rose-300" : "text-slate-200")}>
              {inr(total)}
            </span>
          </span>
          <span>
            Best today: <span className="font-mono">{inr(guard.peak ?? 0)}</span>
          </span>
          <span>
            Trailing stop now: <span className="font-mono font-semibold text-amber-200">{stopNow != null ? money(stopNow) : "off"}</span>
          </span>
          {stopNow != null ? (
            <span>
              Room to the stop: <span className="font-mono">{inr(total - stopNow)}</span>
            </span>
          ) : null}
        </div>
      ) : null}
      {guard && guard.halted_bots.length > 0 && guard.hit === "tsl" ? (
        <p role="status" className="mt-2 rounded-md border border-amber-400/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-100">
          {guard.reason} (Bots {guard.halted_bots.join(", ")}).
        </p>
      ) : null}

      <TslChart
        loaded={guard != null}
        unit={unit}
        sl={num(sl)}
        step={num(step)}
        move={num(move)}
        problem={problem}
        onUse={(r) => {
          setOn(true);
          // Found in ₹: shown in % of capital when that is picked (and there is capital), else in ₹.
          const pct = unit === "PCT" && cap > 0;
          const put = (v: number) => String(pct ? toPct(v, cap) : v);
          if (!pct) setUnit("RS");
          setSl(put(r.sl));
          setStep(put(r.step));
          setMove(put(r.move));
          setNote(`Filled in: ${tslText(r)}. The chart below plays it; press Save to apply.`);
        }}
      />
    </SettingsCard>
  );
}

function NumberBox({ label, value, onChange, hint }: { label: string; value: string; onChange: (v: string) => void; hint?: string }) {
  return (
    <label className="flex flex-col gap-1 text-xs text-slate-400">
      {label}
      <input inputMode="decimal" value={value} onChange={(e) => onChange(e.target.value)} className={box} />
      <span className="min-h-[1em] font-mono text-[11px] text-slate-500">{hint}</span>
    </label>
  );
}

type Source = "market" | "replay";

/**
 * The trailing stop played on past days (read-only): the bots' market days (today included once logged) or one
 * backtest run. One day's P&L minute by minute with the stop under it, and the running total across the days.
 */
function TslChart({
  loaded,
  unit,
  sl,
  step,
  move,
  problem,
  onUse,
}: {
  loaded: boolean;
  unit: LevelUnit;
  sl: number;
  step: number;
  move: number;
  problem: string | null;
  onUse: (rule: DayTslRuleSet) => void;
}) {
  const [source, setSource] = useState<Source>("market");
  const [runs, setRuns] = useState<PnlDashRun[]>([]);
  const [run, setRun] = useState<number | null>(null);
  const [days, setDays] = useState(30);
  const [result, setResult] = useState<DayTslTry | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [everyDay, setEveryDay] = useState(false);
  const seq = useRef(0);
  const dayRef = useRef<string | null>(null);
  const started = useRef(false);
  const resultRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    smaApi
      .pnlDashOptions()
      .then((o) => {
        setRuns(o.runs);
        setRun((cur) => cur ?? o.runs.find((r) => r.favorite)?.run_id ?? o.runs[0]?.run_id ?? null);
      })
      .catch(() => undefined);
  }, []);

  const go = useCallback(
    async (day: string | null) => {
      if (problem) {
        setError(problem);
        return;
      }
      if (source === "replay" && !run) {
        setError("Pick a backtest run.");
        return;
      }
      const id = ++seq.current;
      setBusy(true);
      setError(null);
      try {
        const out = await smaApi.tryDayTsl({
          source,
          run: source === "replay" ? (run ?? undefined) : undefined,
          days: source === "market" ? days : undefined,
          unit,
          sl,
          step,
          move,
          day: day ?? undefined,
        });
        if (id !== seq.current) return;
        setResult(out);
        dayRef.current = out.chart?.day ?? null;
      } catch (err: unknown) {
        if (id !== seq.current) return;
        setResult(null);
        setError(err instanceof Error ? err.message : "Could not play it");
      } finally {
        if (id === seq.current) setBusy(false);
      }
    },
    [source, run, days, unit, sl, step, move, problem],
  );

  // Play it once the saved numbers are in the form, then again a moment after any change (the same day stays on).
  useEffect(() => {
    if (!loaded) return;
    const t = setTimeout(() => void go(dayRef.current), started.current ? 700 : 0);
    started.current = true;
    return () => clearTimeout(t);
  }, [go, loaded]);

  const pickDay = (day: string) => {
    dayRef.current = day;
    void go(day);
  };
  const pickSource = (s: Source) => {
    dayRef.current = null;
    setSource(s);
  };

  const rows = result?.rows ?? [];
  const chart = result?.chart ?? null;
  const at = chart ? rows.findIndex((r) => r.day === chart.day) : -1;
  const t = result?.totals;
  const shown = everyDay ? rows : rows.filter((r) => r.kind);

  const day = useMemo(() => {
    if (!chart) return null;
    let best = 0;
    const bestSoFar = chart.pnl.map((v) => (best = Math.max(best, v)));
    const hit = chart.hit;
    const withStop = chart.pnl.map((_, i) => (hit == null || i < hit ? null : chart.pnl[hit]));
    return { bestSoFar, withStop, hit };
  }, [chart]);

  const running = useMemo(() => {
    let hold = 0;
    let withTsl = 0;
    return rows.map((r) => {
      hold += r.close;
      withTsl += r.result;
      return { hold: Math.round(hold), withTsl: Math.round(withTsl) };
    });
  }, [rows]);

  const sourceLabel = source === "market" ? "your bots' days" : `backtest #${run ?? "?"}`;
  return (
    <section aria-labelledby="day-tsl-chart-title" className="mt-4 rounded-lg border border-white/10 p-3">
      <h3 id="day-tsl-chart-title" className="text-sm font-semibold text-slate-100">
        See it on a chart
      </h3>
      <p className="mt-0.5 text-xs text-slate-400">
        Plays the numbers above (not saved) on each day, minute by minute: the day&apos;s P&amp;L, the stop that follows its best,
        and where the stop would have closed every bot. Nothing is saved or ordered.
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-slate-300">
        <label className="flex items-center gap-1.5">
          <input type="radio" name="day-tsl-source" checked={source === "market"} onChange={() => pickSource("market")} className="accent-violet-400" />
          Your bots&apos; days (Bots 1-4, today included)
        </label>
        <select
          aria-label="How many market days"
          value={days}
          onChange={(e) => {
            setDays(Number(e.target.value));
            pickSource("market");
          }}
          className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100"
        >
          {[10, 30, 60, 120].map((n) => (
            <option key={n} value={n}>
              last {n} days
            </option>
          ))}
        </select>
        <label className="ml-2 flex items-center gap-1.5">
          <input type="radio" name="day-tsl-source" checked={source === "replay"} onChange={() => pickSource("replay")} className="accent-violet-400" />
          A backtest run
        </label>
        <select
          aria-label="Backtest run"
          value={run ?? ""}
          onChange={(e) => {
            setRun(Number(e.target.value) || null);
            pickSource("replay");
          }}
          className="min-h-9 max-w-xs rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100"
        >
          {runs.length === 0 ? <option value="">No backtest with a P&amp;L log</option> : null}
          {runs.map((r) => (
            <option key={r.run_id} value={r.run_id}>
              {r.favorite ? "★ " : ""}#{r.run_id} · Bot {r.bot} · {r.first} to {r.last} · {r.days} day{r.days === 1 ? "" : "s"}
            </option>
          ))}
        </select>
        <button
          type="button"
          onClick={() => void go(dayRef.current)}
          disabled={busy || Boolean(problem) || (source === "replay" && !run)}
          className="min-h-9 rounded-md px-3 font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
        >
          {busy ? "Playing…" : "Play it"}
        </button>
      </div>
      {error ? <p className="mt-2 text-xs text-rose-300">{error}</p> : null}
      <DayTslBest
        source={source}
        run={run}
        days={days}
        onUse={(r) => {
          dayRef.current = null;
          setEveryDay(true);
          onUse(r);
          setTimeout(() => resultRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 900);
        }}
      />

      {result && t ? (
        <div className="mt-3 scroll-mt-24" aria-busy={busy} ref={resultRef}>
          {rows.length === 0 ? (
            <p className="text-sm text-slate-300">
              No day with P&amp;L to play on {sourceLabel}.{" "}
              {source === "market" ? "The P&L log fills once the bots trade; pick a backtest run meanwhile." : "This run has no P&L log."}
            </p>
          ) : (
            <>
              <p className="text-sm text-slate-200">
                On {t.days} day{t.days === 1 ? "" : "s"}, holding every trade to the close made <b className="font-mono">{inr(t.hold, 0)}</b>; with
                this trailing stop <b className="font-mono">{inr(t.with_tsl, 0)}</b>{" "}
                <span className={clsx("font-mono font-semibold", t.diff > 0 ? "text-emerald-300" : t.diff < 0 ? "text-rose-300" : "text-slate-300")}>
                  ({money(t.diff)})
                </span>
                . It closed {t.closed_early} day{t.closed_early === 1 ? "" : "s"} early: {t.better} for more, {t.worse} for less; the other days
                ran to the close.
              </p>

              {chart && day ? (
                <div className="mt-3">
                  <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300">
                    <span className="font-semibold text-slate-100">One day:</span>
                    <button
                      type="button"
                      aria-label="Previous day"
                      disabled={busy || at <= 0}
                      onClick={() => pickDay(rows[at - 1].day)}
                      className="min-h-8 min-w-8 rounded-md ring-1 ring-inset ring-white/15 hover:bg-white/5 disabled:opacity-40"
                    >
                      ‹
                    </button>
                    <select
                      aria-label="Day to chart"
                      value={chart.day}
                      onChange={(e) => pickDay(e.target.value)}
                      className="min-h-8 rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100"
                    >
                      {rows.map((r) => (
                        <option key={r.day} value={r.day}>
                          {r.day} · {r.kind ? `stop ${r.closed_at} · ${money(r.result)}` : `held · ${money(r.close)}`}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      aria-label="Next day"
                      disabled={busy || at < 0 || at >= rows.length - 1}
                      onClick={() => pickDay(rows[at + 1].day)}
                      className="min-h-8 min-w-8 rounded-md ring-1 ring-inset ring-white/15 hover:bg-white/5 disabled:opacity-40"
                    >
                      ›
                    </button>
                    <span className="text-slate-400">
                      {day.hit != null
                        ? `The stop closed every bot at ${chart.times[day.hit]} at ${money(chart.pnl[day.hit])}; held to the close it was ${money(chart.pnl[chart.pnl.length - 1])}.`
                        : `The stop was never hit: the day ran to the close at ${money(chart.pnl[chart.pnl.length - 1])}.`}
                    </span>
                  </div>
                  <div className="mt-2">
                    <Legend
                      items={[
                        { name: "Day P&L (closed + open)", color: C.avg },
                        { name: "Trailing stop", color: C.close },
                        ...(day.hit != null ? [{ name: "With the stop (bots closed)", color: C.median, dash: true }] : []),
                      ]}
                    />
                  </div>
                  <TimeChart
                    x={chart.times}
                    height={260}
                    series={[
                      { name: "Day P&L", color: C.avg, values: chart.pnl },
                      { name: "Trailing stop", color: C.close, values: chart.stop },
                      ...(day.hit != null ? [{ name: "With the stop", color: C.median, values: day.withStop, dash: "5 4" }] : []),
                    ]}
                    markX={day.hit != null ? { at: chart.times[day.hit], label: `stop hit ${chart.times[day.hit]}`, color: C.loss } : undefined}
                    tip={(i) => (
                      <>
                        <TipRow color={C.avg} name="Day P&L" value={money(chart.pnl[i])} />
                        <TipRow color={C.faint} name="Best so far" value={money(day.bestSoFar[i])} />
                        <TipRow color={C.close} name="Trailing stop" value={chart.stop[i] != null ? money(chart.stop[i]) : "bots closed"} />
                        {day.withStop[i] != null ? <TipRow color={C.median} name="With the stop" value={money(day.withStop[i])} /> : null}
                      </>
                    )}
                  />
                </div>
              ) : null}

              {rows.length > 1 ? (
                <div className="mt-4">
                  <p className="text-xs font-semibold text-slate-100">Running total across the days (click a day to chart it)</p>
                  <div className="mt-1">
                    <Legend
                      items={[
                        { name: "Held to the close", color: C.avg },
                        { name: "With the trailing stop", color: C.close },
                      ]}
                    />
                  </div>
                  <TimeChart
                    x={rows.map((r) => r.day.slice(5))}
                    height={220}
                    series={[
                      { name: "Held to the close", color: C.avg, values: running.map((p) => p.hold) },
                      { name: "With the trailing stop", color: C.close, values: running.map((p) => p.withTsl) },
                    ]}
                    markX={at >= 0 ? { at: rows[at].day.slice(5), label: "charted", color: C.axis } : undefined}
                    onPick={(i) => pickDay(rows[i].day)}
                    tip={(i) => (
                      <>
                        <div className="mb-1 text-slate-400">{rows[i].day}</div>
                        <TipRow color={C.avg} name="Held, running" value={money(running[i].hold)} />
                        <TipRow color={C.close} name="With stop, running" value={money(running[i].withTsl)} />
                        <TipRow
                          color={C.faint}
                          name="That day"
                          value={rows[i].kind ? `${money(rows[i].result)} (stop ${rows[i].closed_at})` : `${money(rows[i].close)} (held)`}
                        />
                      </>
                    )}
                  />
                </div>
              ) : null}

              <label className="mt-3 flex items-center gap-1.5 text-xs text-slate-400">
                <input type="checkbox" checked={everyDay} onChange={(e) => setEveryDay(e.target.checked)} className="accent-violet-400" />
                Show every day (else only the days the stop closed)
              </label>
              {shown.length > 0 ? (
                <div className="mt-2 overflow-x-auto">
                  <table className="w-full min-w-[640px] text-left text-xs">
                    <thead className="text-slate-400">
                      <tr>
                        <th className="py-1 pr-3 font-medium">Day</th>
                        <th className="py-1 pr-3 font-medium">Best</th>
                        <th className="py-1 pr-3 font-medium">Worst</th>
                        <th className="py-1 pr-3 font-medium">Held to the close</th>
                        <th className="py-1 pr-3 font-medium">With the stop</th>
                        <th className="py-1 pr-3 font-medium">Closed at</th>
                      </tr>
                    </thead>
                    <tbody className="font-mono text-slate-200">
                      {shown.map((r) => {
                        const diff = r.result - r.close;
                        return (
                          <tr key={r.day} className={clsx("border-t border-white/5", chart?.day === r.day && "bg-white/5")}>
                            <td className="py-1 pr-3">
                              <button type="button" onClick={() => pickDay(r.day)} className="text-sky-300 underline-offset-2 hover:underline">
                                {r.day}
                              </button>
                            </td>
                            <td className="py-1 pr-3">{money(r.best)}</td>
                            <td className="py-1 pr-3">{money(r.low)}</td>
                            <td className="py-1 pr-3">{money(r.close)}</td>
                            <td className={clsx("py-1 pr-3", diff > 0.5 ? "text-emerald-300" : diff < -0.5 ? "text-rose-300" : "")}>{money(r.result)}</td>
                            <td className="py-1 pr-3 font-sans text-slate-400">
                              {r.kind ? `${r.closed_at} · stop ${money(r.stop)}` : `held · stop at close ${r.stop_at_close != null ? money(r.stop_at_close) : "—"}`}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="mt-2 text-xs text-slate-400">The stop closed no day: every day ran to the close.</p>
              )}
              <p className="mt-2 text-[11px] text-slate-500">
                Before charges. Played on the P&amp;L logged once a minute; the live guard looks every 5 s, so a fast fall can close a
                little lower than shown. Only the trailing stop is played here, not the day target, stop loss or profit safety net.
              </p>
            </>
          )}
        </div>
      ) : null}
    </section>
  );
}

function TipRow({ color, name, value }: { color: string; name: string; value: ReactNode }) {
  return (
    <div className="flex justify-between gap-3">
      <span className="inline-flex items-center gap-1.5">
        <span className="h-2 w-2 rounded-full" style={{ background: color }} />
        {name}
      </span>
      <span className="font-mono tabular-nums">{value}</span>
    </div>
  );
}
