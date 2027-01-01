"use client";

/**
 * One backtest run looked at closely (`/terminal/run/?id=N`, opened from the Backtests tab): day-wise and stock-wise
 * P&L as line and bar charts, an auto square-off calculator (day target / loss limit / time), each day's highest and
 * lowest P&L, and the stocks that lost or made money on every day they were traded. Read-only (backend
 * run_analysis.py): nothing here replays, orders or changes the run.
 */

import clsx from "clsx";
import { ArrowLeft, Calculator, Download, Loader2, Sparkles } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { BacktestBasisSwitch, useBacktestBasis } from "@/components/ui/BacktestBasisSwitch";
import { NewTag } from "@/components/ui/NewTag";
import { Bars, C, DayRanges, DivergingBars, Legend, TimeChart, money, short, ticks, Tip, useWidth } from "@/components/PnlDashboard/charts";
import { saveFile } from "@/lib/chartTable";
import { useArming } from "@/components/Scalp/useArming";
import { MissedEntries } from "@/components/Terminal/MissedEntries";
import { daySplit, pctOf, pctText, useMarginPct } from "@/lib/runMoney";
import { smaApi, type ReplayRun, type RunAnalysis as Analysis, type RunSquareOff, type SquareOffBest, type SquareOffPick, type SquareOffGrid, type GridCell } from "@/lib/smaApi";

const LINE_COLOURS = ["rgb(var(--c-sky))", "rgb(var(--c-violet))", "rgb(var(--c-amber))", "rgb(var(--c-profit))", "rgb(var(--c-loss))", "rgb(148 163 184)", "#ec4899", "#14b8a6"];
const MAX_LINES = 8;
const TIMES = (() => {
  const out: string[] = [];
  for (let m = 9 * 60 + 30; m <= 15 * 60 + 25; m += 5) out.push(`${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`);
  return out;
})();
const HIT_WORDS: Record<string, string> = { TARGET: "Target hit", LOSS: "Loss limit hit", NET: "Profit safety net", TIME: "Time", END: "Ran to the end", NO_LOG: "No minute log" };

const day5 = (d: string) => d.slice(5);
const tone = (v: number) => (v > 0 ? "text-profit" : v < 0 ? "text-loss" : "text-slate-300");

function Card({ title, children, right, id }: { title: ReactNode; children: ReactNode; right?: ReactNode; id?: string }) {
  return (
    <section id={id} className="space-y-3 rounded-xl border border-border bg-surface p-3 shadow-card sm:p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-slate-100">{title}</h2>
        {right}
      </div>
      {children}
    </section>
  );
}

function Tile({ label, value, sub, cls }: { label: string; value: ReactNode; sub?: ReactNode; cls?: string }) {
  return (
    <div className="rounded-lg border border-border bg-black/10 px-3 py-2">
      <div className="text-[11px] uppercase tracking-wider text-slate-400">{label}</div>
      <div className={clsx("font-mono text-lg tabular-nums", cls)}>{value}</div>
      {sub ? <div className="text-xs text-slate-400">{sub}</div> : null}
    </div>
  );
}

/** Vertical bars around zero: green above, red below. */
function SignedBars({ items, height = 240 }: { items: { key: string; value: number; note?: string }[]; height?: number }) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  if (!items.length) return <div ref={ref} className="grid h-32 place-items-center text-sm text-slate-500">No data</div>;
  const ys = ticks(Math.min(...items.map((i) => i.value)), Math.max(...items.map((i) => i.value)));
  const lo = ys[0];
  const hi = ys[ys.length - 1];
  const pad = { l: 52, r: 14, t: 12, b: 26 };
  const iw = w - pad.l - pad.r;
  const ih = height - pad.t - pad.b;
  const slot = iw / items.length;
  const bw = Math.max(2, Math.min(36, slot - 3));
  const py = (v: number) => pad.t + ih - ((v - lo) / (hi - lo || 1)) * ih;
  const every = Math.max(1, Math.ceil(items.length / Math.max(2, Math.floor(iw / 52))));
  return (
    <div ref={ref} className="relative w-full min-w-0">
      <svg width={w} height={height} className="block select-none" onPointerLeave={() => setHover(null)} role="img">
        {ys.map((v) => (
          <g key={v}>
            <line x1={pad.l} x2={w - pad.r} y1={py(v)} y2={py(v)} stroke={C.grid} strokeWidth={v === 0 ? 1.5 : 1} />
            <text x={pad.l - 6} y={py(v) + 4} textAnchor="end" fontSize="11" fill={C.axis}>
              {short(v)}
            </text>
          </g>
        ))}
        {items.map((it, i) => {
          const x = pad.l + slot * i + (slot - bw) / 2;
          const top = py(Math.max(0, it.value));
          const h = Math.abs(py(it.value) - py(0));
          return (
            <g key={it.key} onPointerEnter={() => setHover(i)}>
              <rect x={pad.l + slot * i} y={pad.t} width={slot} height={ih} fill="transparent" />
              <rect x={x} y={top} width={bw} height={Math.max(1, h)} rx={Math.min(3, bw / 2)} fill={it.value >= 0 ? C.profit : C.loss} opacity={hover == null || hover === i ? 1 : 0.6} />
              {i % every === 0 ? (
                <text x={x + bw / 2} y={height - 8} textAnchor="middle" fontSize="11" fill={C.axis}>
                  {it.key}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
      {hover != null ? (
        <Tip x={pad.l + slot * (hover + 0.5)} w={w}>
          <div className="font-semibold text-slate-100">{items[hover].key}</div>
          <div className={clsx("font-mono tabular-nums", tone(items[hover].value))}>{money(items[hover].value)}</div>
          {items[hover].note ? <div className="text-slate-400">{items[hover].note}</div> : null}
        </Tip>
      ) : null}
    </div>
  );
}

function running(values: number[]): number[] {
  let sum = 0;
  return values.map((v) => (sum += v));
}

export function RunAnalysis() {
  const basis = useBacktestBasis();
  const [runId, setRunId] = useState<number | null>(null);
  const [data, setData] = useState<Analysis | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const id = Number(new URLSearchParams(window.location.search).get("id"));
    setRunId(Number.isFinite(id) && id > 0 ? id : null);
    if (!(id > 0)) setError("No run picked. Open this page from a run in the Backtests tab.");
  }, []);

  useEffect(() => {
    if (!runId) return;
    let stop = false;
    smaApi
      .replayRunAnalysis(runId, basis)
      .then((d) => {
        if (!stop) {
          setData(d);
          setError(null);
        }
      })
      .catch((e: unknown) => !stop && setError(e instanceof Error ? e.message : "Could not load the run"));
    return () => {
      stop = true;
    };
  }, [runId, basis]);

  useEffect(() => {
    if (runId) document.title = `Run #${runId} analysis · PalTra`;
  }, [runId]);

  return (
    <main className="mx-auto max-w-7xl space-y-4 px-4 py-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link href="/terminal/" className="inline-flex items-center gap-1 text-xs text-accentSky hover:underline">
            <ArrowLeft className="h-3.5 w-3.5" /> Back to the terminal
          </Link>
          <h1 className="mt-1 flex items-center gap-2 text-lg font-semibold text-slate-100">
            Run #{runId ?? "…"} · analysis <NewTag id="bt-run-analysis" />
          </h1>
          {data ? (
            <p className="text-xs text-slate-400">
              {data.run.start_date}
              {data.run.end_date !== data.run.start_date ? ` → ${data.run.end_date}` : ""} · {data.run.status.toLowerCase()} · practice money,
              read-only
            </p>
          ) : null}
        </div>
        <BacktestBasisSwitch />
      </div>
      {error ? <p className="rounded-md border border-loss/40 bg-loss/10 px-3 py-2 text-sm text-loss">{error}</p> : null}
      {!data && !error ? (
        <p className="flex items-center gap-2 text-sm text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin" /> Reading the run…
        </p>
      ) : null}
      {data && runId ? <Body data={data} runId={runId} /> : null}
    </main>
  );
}

function Body({ data, runId }: { data: Analysis; runId: number }) {
  const s = data.summary;
  const days = data.days;
  // The most money blocked at one moment, per day and over the run (the Backtests tab's Capital).
  const [capital, setCapital] = useState<ReplayRun["capital"] | null>(null);
  const marginPct = useMarginPct();
  useEffect(() => {
    let live = true;
    smaApi
      .replayRun(runId)
      .then((r) => live && setCapital(r.capital ?? null))
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, [runId]);
  const runCap = ((capital?.peak_value ?? 0) * marginPct) / 100;
  const capByDay = useMemo(() => new Map((capital?.days ?? []).map((d) => [d.date, (d.peak_value * marginPct) / 100])), [capital, marginPct]);
  const split = daySplit(days.map((d) => d.pnl));
  const of = (v: number) => (runCap > 0 ? ` · ${pctText(pctOf(v, runCap))} of capital` : "");
  const count = (n: number) => `${n} day${n === 1 ? "" : "s"}`;
  return (
    <>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
        <Tile label="Profit days, added up" value={money(split.profit)} cls="text-profit" sub={`${count(split.profitDays)}${of(split.profit)}`} />
        <Tile label="Loss days, added up" value={money(split.loss)} cls="text-loss" sub={`${count(split.lossDays)}${of(split.loss)}`} />
        <Tile label="Total P&L" value={money(s.total)} cls={tone(s.total)} sub={`profit days + loss days, ${data.basis === "net" ? "after charges" : "before charges"}`} />
        <Tile
          label="Return on capital"
          value={runCap > 0 ? pctText(pctOf(s.total, runCap)) : "—"}
          cls={runCap > 0 ? tone(s.total) : "text-slate-400"}
          sub={runCap > 0 ? `of ₹${Math.round(runCap).toLocaleString("en-IN")}, the most blocked at once (${marginPct}% margin)` : undefined}
        />
        <Tile label="Trades" value={s.trades} sub={`over ${count(s.days)}`} />
        <Tile label="Best day" value={s.best_day ? money(days.find((d) => d.day === s.best_day)?.pnl) : "—"} sub={s.best_day ?? ""} cls="text-profit" />
        <Tile label="Worst day" value={s.worst_day ? money(days.find((d) => d.day === s.worst_day)?.pnl) : "—"} sub={s.worst_day ?? ""} cls="text-loss" />
        <Tile label="Stocks" value={data.stocks.length} sub={`${data.stocks.filter((x) => x.pnl > 0).length} up · ${data.stocks.filter((x) => x.pnl < 0).length} down`} />
      </div>
      <DayCharts data={data} capByDay={capByDay} />
      <StockCharts data={data} />
      <MissedEntries runId={runId} />
      <nav aria-label="Day high, low, stop loss and target" className="flex flex-wrap gap-2 text-xs">
        <a href="#highlow" className="rounded-full border border-white/15 px-3 py-1 text-accentSky hover:bg-white/5">Day high and low</a>
        <a href="#grid" className="rounded-full border border-white/15 px-3 py-1 text-accentSky hover:bg-white/5">Daily stop loss &amp; target</a>
        <a href="#calc" className="rounded-full border border-white/15 px-3 py-1 text-accentSky hover:bg-white/5">Auto square-off calculator</a>
      </nav>
      <HighLow data={data} />
      <StopTargetGrid runId={runId} basis={data.basis} />
      <SquareOffCalc runId={runId} basis={data.basis} />
      <EveryDay data={data} />
    </>
  );
}

function DayCharts({ data, capByDay }: { data: Analysis; capByDay: Map<string, number> }) {
  const days = data.days;
  const x = days.map((d) => day5(d.day));
  return (
    <Card title="Day-wise P&L">
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-1">
          <Legend items={[{ name: "Running total", color: C.avg }, { name: "Each day", color: C.close, dash: true }]} />
          <TimeChart
            x={x}
            series={[
              { name: "Running total", color: C.avg, values: running(days.map((d) => d.pnl)) },
              { name: "Each day", color: C.close, values: days.map((d) => d.pnl), dash: "4 3", width: 1.5 },
            ]}
            height={260}
          />
        </div>
        <div className="space-y-1">
          <Legend items={[{ name: "Day P&L (green profit, red loss)", color: C.profit, box: true }]} />
          <SignedBars items={days.map((d) => ({ key: day5(d.day), value: d.pnl, note: `${d.trades} trades · ${d.wins} won${capByDay.get(d.day) ? ` · ${pctText(pctOf(d.pnl, capByDay.get(d.day)))} of ₹${Math.round(capByDay.get(d.day) ?? 0).toLocaleString("en-IN")}` : ""}` }))} height={260} />
        </div>
      </div>
    </Card>
  );
}

function StockCharts({ data }: { data: Analysis }) {
  const stocks = data.stocks;
  const defaults = useMemo(() => {
    const best = stocks.slice(0, 3).map((x) => x.symbol);
    const worst = stocks.slice(-3).map((x) => x.symbol);
    return Array.from(new Set([...best, ...worst]));
  }, [stocks]);
  const [picked, setPicked] = useState<string[] | null>(null);
  const lines = picked ?? defaults;
  const days = data.days.map((d) => d.day);
  const toggle = (sym: string) => {
    const cur = picked ?? defaults;
    setPicked(cur.includes(sym) ? cur.filter((s) => s !== sym) : cur.length >= MAX_LINES ? cur : [...cur, sym]);
  };
  // Tick stocks to arm them on a bot (the Scalp page's Arm ticked prompt) or take them off a bot's Trade list.
  const { armSeveral, armNote, dialogs, desks, loadDesks } = useArming();
  const [ticked, setTicked] = useState<string[]>([]);
  const [unarmFrom, setUnarmFrom] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  useEffect(() => loadDesks(), [loadDesks]);
  const tick = (sym: string) => setTicked((cur) => (cur.includes(sym) ? cur.filter((s) => s !== sym) : [...cur, sym]));
  /** Stock → short names of the desks it is armed on ("B1", "B3", "R"). */
  const tags = useMemo(() => {
    const out: Record<string, string> = {};
    for (const d of desks) {
      const short = d.target === "research" ? "R" : `B${d.target}`;
      for (const s of d.armed) out[s] = out[s] ? `${out[s]} ${short}` : short;
    }
    return out;
  }, [desks]);
  // Desks holding at least one ticked stock, for "Unarm from".
  const unarmDesks = desks
    .map((d) => ({ d, n: ticked.filter((s) => d.armed.includes(s.toUpperCase())).length }))
    .filter((x) => x.n > 0);
  const unarm = async () => {
    const pick = unarmDesks.find((x) => String(x.d.target) === unarmFrom) ?? unarmDesks[0];
    if (!pick) return;
    const names = ticked.filter((s) => pick.d.armed.includes(s.toUpperCase()));
    const live = pick.d.mode === "LIVE";
    if (
      !window.confirm(
        `Take ${names.length} stock${names.length === 1 ? "" : "s"} off ${pick.d.name}'s Trade list${live ? " (LIVE)" : ""}?\n\n${names.join(", ")}\n\nAn open position is not closed: the bot keeps managing it to its exit, then trades the stock no more.`
      )
    )
      return;
    setBusy(true);
    setNote(null);
    const failed: string[] = [];
    for (const s of names) {
      try {
        await smaApi.setTradeSymbolOn(pick.d.target, s, false);
      } catch (e: unknown) {
        failed.push(`${s}: ${e instanceof Error ? e.message : "failed"}`);
      }
    }
    setBusy(false);
    setNote(`Unarmed ${names.length - failed.length} on ${pick.d.name}.${failed.length ? ` Not unarmed: ${failed.join("; ")}` : ""}`);
    loadDesks();
  };
  const winners = stocks.filter((x) => x.pnl > 0).map((x) => x.symbol);
  const losers = stocks.filter((x) => x.pnl < 0).map((x) => x.symbol);
  return (
    <Card
      title="Stock-wise P&L"
      right={
        <span className="flex gap-2 text-xs">
          <button type="button" className="text-accentSky" onClick={() => setPicked(defaults)}>
            Best 3 + worst 3
          </button>
          <button type="button" className="text-accentSky" onClick={() => setPicked([])}>
            Clear lines
          </button>
        </span>
      }
    >
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="space-y-2">
          <p className="text-xs text-slate-400">Each stock&apos;s running total day by day. Click a stock on the right to add or remove its line (up to {MAX_LINES}).</p>
          <Legend items={lines.map((sym, i) => ({ name: sym, color: LINE_COLOURS[i % LINE_COLOURS.length] }))} />
          {lines.length ? (
            <TimeChart
              x={days.map(day5)}
              series={lines.map((sym, i) => {
                const by = stocks.find((x) => x.symbol === sym)?.by_day ?? {};
                return { name: sym, color: LINE_COLOURS[i % LINE_COLOURS.length], values: running(days.map((d) => by[d] ?? 0)) };
              })}
              height={300}
            />
          ) : (
            <p className="grid h-40 place-items-center text-sm text-slate-500">Pick stocks on the right to draw their lines.</p>
          )}
        </div>
        <div className="space-y-2">
          <p className="text-xs text-slate-400">
            Each stock&apos;s P&amp;L over the whole run (bar chart), best first. Tick stocks to arm or unarm them; a tag shows the
            bots a stock is armed on now.
          </p>
          <div className="flex flex-wrap items-center gap-1.5 text-xs" role="group" aria-label="Arm or unarm ticked stocks">
            <NewTag id="bt-analysis-arm" />
            <button type="button" className="rounded border border-white/10 px-2 py-1 text-slate-200 hover:bg-white/5" onClick={() => setTicked(stocks.map((x) => x.symbol))}>
              Tick all
            </button>
            <button type="button" className="rounded border border-white/10 px-2 py-1 text-slate-200 hover:bg-white/5" onClick={() => setTicked(winners)}>
              Winners ({winners.length})
            </button>
            <button type="button" className="rounded border border-white/10 px-2 py-1 text-slate-200 hover:bg-white/5" onClick={() => setTicked(losers)}>
              Losers ({losers.length})
            </button>
            {ticked.length ? (
              <button type="button" className="rounded border border-white/10 px-2 py-1 text-slate-300 hover:bg-white/5" onClick={() => setTicked([])}>
                Untick
              </button>
            ) : null}
            <span className="text-slate-400">{ticked.length} ticked</span>
            <button
              type="button"
              disabled={!ticked.length}
              onClick={() => armSeveral(ticked, "Backtest analysis")}
              className="rounded bg-accentSky px-2.5 py-1 font-semibold text-on-accent hover:opacity-90 disabled:opacity-50"
              title="Arm the ticked stocks on one bot, with one quantity / stop / target (asks which bot first)"
            >
              Arm ticked
            </button>
            {unarmDesks.length ? (
              <span className="flex items-center gap-1">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void unarm()}
                  className="inline-flex items-center gap-1 rounded border border-rose-400/50 px-2.5 py-1 font-semibold text-rose-200 hover:bg-rose-500/10 disabled:opacity-50"
                >
                  {busy ? <Loader2 size={12} aria-hidden className="animate-spin" /> : null}
                  Unarm ticked
                </button>
                <select
                  aria-label="Unarm from"
                  value={unarmFrom || String(unarmDesks[0].d.target)}
                  onChange={(e) => setUnarmFrom(e.target.value)}
                  className="min-h-7 rounded border border-white/15 bg-black/30 px-1 text-xs text-slate-100"
                >
                  {unarmDesks.map(({ d, n }) => (
                    <option key={String(d.target)} value={String(d.target)}>
                      from {d.name}
                      {d.mode === "LIVE" ? " (LIVE)" : ""} · {n}
                    </option>
                  ))}
                </select>
              </span>
            ) : ticked.length ? (
              <span className="text-slate-500">none of them is armed</span>
            ) : null}
          </div>
          {note || armNote ? (
            <p className="text-xs text-slate-300" aria-live="polite">
              {note ?? armNote}
            </p>
          ) : null}
          <div className="max-h-[340px] overflow-auto pr-1">
            <DivergingBars
              items={stocks.map((x) => ({ key: x.symbol, value: x.pnl, note: `${x.trades} trades · ${x.days} days (${x.days_up} up, ${x.days_down} down)` }))}
              onPick={toggle}
              picked={lines}
              ticked={ticked}
              onTick={tick}
              tags={tags}
            />
          </div>
          {dialogs}
        </div>
      </div>
    </Card>
  );
}

function SquareOffCalc({ runId, basis }: { runId: number; basis: "gross" | "net" }) {
  const [target, setTarget] = useState("");
  const [loss, setLoss] = useState("");
  const [at, setAt] = useState("");
  const [netStart, setNetStart] = useState("");
  const [netKeep, setNetKeep] = useState("70");
  const [netStart2, setNetStart2] = useState("");
  const [netKeep2, setNetKeep2] = useState("75");
  const [out, setOut] = useState<RunSquareOff | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const num = (v: string) => Math.max(0, Number(v.replace(/[,₹\s]/g, "")) || 0);
  type Vals = { target: string; loss: string; at: string; netStart: string; netKeep: string; netStart2: string; netKeep2: string };
  const calc = (v?: Vals) => {
    const f = v ?? { target, loss, at, netStart, netKeep, netStart2, netKeep2 };
    setBusy(true);
    smaApi
      .replayRunSquareOff(runId, basis, num(f.target), num(f.loss), f.at, {
        start: num(f.netStart),
        keep: Math.min(100, Math.max(1, num(f.netKeep) || 70)),
        start2: num(f.netStart2),
        keep2: Math.min(100, Math.max(1, num(f.netKeep2) || 75)),
      })
      .then((r) => {
        setOut(r);
        setError(null);
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "Could not work it out"))
      .finally(() => setBusy(false));
  };
  /** "Use it" on an auto-calculated pick: fill the form with its numbers and work it out. */
  const applyPick = (p: SquareOffPick) => {
    const v: Vals = {
      target: p.target ? String(p.target) : "",
      loss: p.loss ? String(p.loss) : "",
      at: p.at ?? "",
      netStart: p.net_start ? String(p.net_start) : "",
      netKeep: p.net_keep ? String(p.net_keep) : "70",
      netStart2: "",
      netKeep2: "75",
    };
    setTarget(v.target);
    setLoss(v.loss);
    setAt(v.at);
    setNetStart(v.netStart);
    setNetKeep(v.netKeep);
    setNetStart2("");
    setNetKeep2("75");
    calc(v);
    document.getElementById("calc")?.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  // A cell of the stop loss & target grid: just those two, every other rule off.
  useEffect(() => {
    const on = (e: Event) => {
      const d = (e as CustomEvent<{ target: number; loss: number }>).detail;
      if (!d) return;
      applyPick({ target: d.target, loss: d.loss, net_start: 0, net_keep: 0, at: null } as SquareOffPick);
    };
    window.addEventListener("paltra:calc-use", on);
    return () => window.removeEventListener("paltra:calc-use", on);
  });
  // A changed basis works it out again on the same numbers.
  useEffect(() => {
    if (out) calc();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [basis]);
  const box = "min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100 focus:border-sky-400 focus:outline-none";
  return (
    <Card
      id="calc"
      title={
        <span className="flex items-center gap-2">
          <Calculator className="h-4 w-4" /> Auto square-off calculator
        </span>
      }
    >
      <p className="text-xs text-slate-400">
        Close everything for the day once the day&apos;s P&amp;L (closed + open trades) reaches a profit target, falls to a loss limit, falls back to
        the profit safety net, or at a time, whichever comes first. Each day stops at that minute: you keep its P&amp;L, and trades the bot would have opened later are not taken. Leave a box
        empty to skip that rule. An estimate on the run&apos;s minute-by-minute P&amp;L log, not a new replay.
      </p>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          calc();
        }}
      >
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Day profit target ₹
          <input inputMode="decimal" value={target} onChange={(e) => setTarget(e.target.value)} placeholder="e.g. 5000" className={clsx(box, "w-32")} />
        </label>
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Day loss limit ₹
          <input inputMode="decimal" value={loss} onChange={(e) => setLoss(e.target.value)} placeholder="e.g. 3000" className={clsx(box, "w-32")} />
        </label>
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Square off at
          <select value={at} onChange={(e) => setAt(e.target.value)} className={clsx(box, "w-32")}>
            <option value="">No time</option>
            {TIMES.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </label>
        <fieldset className="flex flex-wrap items-end gap-3 rounded-lg border border-amber-500/30 px-3 pb-2 pt-1">
          <legend className="flex items-center gap-1 px-1 text-xs text-amber-300">
            Profit safety net <NewTag id="bt-calc-profit-net" />
          </legend>
          <label className="flex flex-col gap-1 text-xs text-slate-400" title="The net starts once the day's P&L has reached this. Empty = no net.">
            Starts at ₹
            <input inputMode="decimal" value={netStart} onChange={(e) => setNetStart(e.target.value)} placeholder="e.g. 5000" className={clsx(box, "w-28")} />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400" title="Then close everything if the day's P&L falls to this % of the day's best">
            Keep % of the best
            <input inputMode="decimal" value={netKeep} onChange={(e) => setNetKeep(e.target.value)} className={clsx(box, "w-20")} />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400" title="Optional second level: once the best reaches this, keep the % on the right instead">
            Then at ₹
            <input inputMode="decimal" value={netStart2} onChange={(e) => setNetStart2(e.target.value)} placeholder="optional" className={clsx(box, "w-28")} />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            keep %
            <input inputMode="decimal" value={netKeep2} onChange={(e) => setNetKeep2(e.target.value)} className={clsx(box, "w-20")} />
          </label>
        </fieldset>
        <button type="submit" disabled={busy} className="min-h-9 rounded-md bg-accentSky px-4 text-sm font-semibold text-on-accent disabled:opacity-60">
          {busy ? "Working it out…" : "Calculate"}
        </button>
      </form>
      {error ? <p className="text-sm text-loss">{error}</p> : null}
      <BestPicks runId={runId} basis={basis} onUse={applyPick} />
      {out ? (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Tile label="Final P&L" value={money(out.total)} cls={tone(out.total)} sub={`as run: ${money(out.actual)}`} />
            <Tile label="Change" value={money(out.change)} cls={tone(out.change)} sub={out.change > 0 ? "better than as run" : out.change < 0 ? "worse than as run" : "same"} />
            <Tile label="Trades" value={out.trades} sub={`as run: ${out.actual_trades}`} />
            <Tile label="Days" value={`${out.green} green · ${out.red} red`} sub={`target ${out.hits.TARGET} · loss ${out.hits.LOSS} · net ${out.hits.NET} · time ${out.hits.TIME} · to the end ${out.hits.END}`} />
          </div>
          {out.hits.NO_LOG ? <p className="text-xs text-amber-300">{out.hits.NO_LOG} day(s) have no minute log, so they are counted as they were run.</p> : null}
          <div className="max-h-80 overflow-auto">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-surface text-slate-400">
                <tr>
                  <th className="px-2 py-1 font-normal">Day</th>
                  <th className="px-2 py-1 font-normal">Stopped by</th>
                  <th className="px-2 py-1 font-normal">At</th>
                  <th className="px-2 py-1 text-right font-normal">P&amp;L</th>
                  <th className="px-2 py-1 text-right font-normal">As run</th>
                  <th className="px-2 py-1 text-right font-normal">Trades</th>
                </tr>
              </thead>
              <tbody>
                {out.days.map((d) => (
                  <tr key={d.day} className="border-t border-white/5">
                    <td className="px-2 py-1 font-mono">{d.day}</td>
                    <td
                      className={clsx("px-2 py-1", d.hit === "TARGET" ? "text-profit" : d.hit === "LOSS" ? "text-loss" : d.hit === "NET" ? "text-amber-300" : "text-slate-300")}
                      title={d.hit === "NET" && d.best != null ? `The day's best was ${money(d.best)} before it fell back to the net` : undefined}
                    >
                      {HIT_WORDS[d.hit]}
                      {d.hit === "NET" && d.best != null ? <span className="text-slate-500"> (best {money(d.best)})</span> : null}
                    </td>
                    <td className="px-2 py-1 font-mono">{d.at ?? "—"}</td>
                    <td className={clsx("px-2 py-1 text-right font-mono", tone(d.pnl))}>{money(d.pnl)}</td>
                    <td className={clsx("px-2 py-1 text-right font-mono", tone(d.actual))}>{money(d.actual)}</td>
                    <td className="px-2 py-1 text-right font-mono">
                      {d.trades}
                      {d.trades !== d.actual_trades ? <span className="text-slate-500"> / {d.actual_trades}</span> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </Card>
  );
}

function HighLow({ data }: { data: Analysis }) {
  const s = data.summary;
  const logged = data.days.filter((d) => d.logged && d.high != null && d.low != null);
  // Every half hour of the session, so the bars line up even when a half hour had no high / low.
  const halves = useMemo(() => {
    const by = new Map(s.by_half_hour.map((b) => [b.at, b]));
    const out: { at: string; high: number; low: number }[] = [];
    for (let m = 9 * 60; m <= 15 * 60; m += 30) {
      const at = `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
      out.push({ at, high: by.get(at)?.high ?? 0, low: by.get(at)?.low ?? 0 });
    }
    return out;
  }, [s.by_half_hour]);
  const csv = () => {
    const rows = [["day", "pnl", "high", "high_at", "low", "low_at", "given_back", "came_first", "trades"]];
    for (const d of data.days) rows.push([d.day, String(d.pnl), String(d.high ?? ""), d.high_at ?? "", String(d.low ?? ""), d.low_at ?? "", d.high != null ? String(Math.round((d.high - d.close) * 100) / 100) : "", d.first ?? "", String(d.trades)]);
    saveFile(`run-${data.run.id}-day-high-low.csv`, rows.map((r) => r.join(",")).join("\n"), "text/csv");
  };
  return (
    <Card
      id="highlow"
      title="Day high and low"
      right={
        <button type="button" onClick={csv} className="inline-flex items-center gap-1 text-xs text-accentSky">
          <Download className="h-3.5 w-3.5" /> CSV
        </button>
      }
    >
      {logged.length ? (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
            <Tile label="Average high" value={money(s.avg_high)} cls="text-profit" />
            <Tile label="Average low" value={money(s.avg_low)} cls="text-loss" />
            <Tile label="Average close" value={money(s.avg_close)} cls={tone(s.avg_close ?? 0)} />
            <Tile label="Given back from the high" value={money(s.avg_give_back)} sub="a day, on average" />
            <Tile label="High came first" value={`${s.high_first} of ${s.logged_days}`} sub="days (else the low did)" />
            <Tile label="Highest day high" value={money(s.highest)} cls="text-profit" sub={<>lowest day low <span className="text-loss">{money(s.lowest)}</span></>} />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <div className="space-y-1">
              <Legend items={[{ name: "High", color: C.profit }, { name: "Low", color: C.loss }, { name: "Close", color: C.close }]} />
              <DayRanges days={logged.map((d) => ({ label: d.day, high: d.high as number, high_at: d.high_at ?? "", low: d.low as number, low_at: d.low_at ?? "", close: d.close }))} />
            </div>
            <div className="space-y-3">
              <div>
                <p className="mb-1 text-xs text-slate-400">When the day&apos;s high came (days, per half hour)</p>
                <Bars items={halves.map((b) => ({ key: b.at, value: b.high }))} color={C.profit} height={140} />
              </div>
              <div>
                <p className="mb-1 text-xs text-slate-400">When the day&apos;s low came</p>
                <Bars items={halves.map((b) => ({ key: b.at, value: b.low }))} color={C.loss} height={140} />
              </div>
            </div>
          </div>
          <div className="max-h-72 overflow-auto">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-surface text-slate-400">
                <tr>
                  <th className="px-2 py-1 font-normal">Day</th>
                  <th className="px-2 py-1 text-right font-normal">High</th>
                  <th className="px-2 py-1 font-normal">at</th>
                  <th className="px-2 py-1 text-right font-normal">Low</th>
                  <th className="px-2 py-1 font-normal">at</th>
                  <th className="px-2 py-1 text-right font-normal">Close</th>
                  <th className="px-2 py-1 text-right font-normal">Given back</th>
                  <th className="px-2 py-1 font-normal">First</th>
                </tr>
              </thead>
              <tbody>
                {data.days.map((d) => (
                  <tr key={d.day} className="border-t border-white/5">
                    <td className="px-2 py-1 font-mono">{d.day}</td>
                    <td className="px-2 py-1 text-right font-mono text-profit">{money(d.high)}</td>
                    <td className="px-2 py-1 font-mono">{d.high_at ?? "—"}</td>
                    <td className="px-2 py-1 text-right font-mono text-loss">{money(d.low)}</td>
                    <td className="px-2 py-1 font-mono">{d.low_at ?? "—"}</td>
                    <td className={clsx("px-2 py-1 text-right font-mono", tone(d.close))}>{money(d.close)}</td>
                    <td className="px-2 py-1 text-right font-mono">{d.high != null ? money(d.high - d.close) : "—"}</td>
                    <td className="px-2 py-1">{d.first === "HIGH" ? "High" : d.first === "LOW" ? "Low" : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <p className="text-sm text-slate-500">This run has no minute-by-minute P&amp;L log (older runs were not logged), so the day&apos;s high and low are not known.</p>
      )}
    </Card>
  );
}

function EveryDay({ data }: { data: Analysis }) {
  const [minDays, setMinDays] = useState(2);
  const keep = data.stocks.filter((x) => x.days >= minDays);
  const losers = keep.filter((x) => x.always === "LOSS").sort((a, b) => a.pnl - b.pnl);
  const winners = keep.filter((x) => x.always === "PROFIT").sort((a, b) => b.pnl - a.pnl);
  const List = ({ rows, empty }: { rows: typeof keep; empty: string }) =>
    rows.length ? (
      <table className="w-full text-left text-xs">
        <thead className="text-slate-400">
          <tr>
            <th className="px-2 py-1 font-normal">Stock</th>
            <th className="px-2 py-1 text-right font-normal">Days</th>
            <th className="px-2 py-1 text-right font-normal">Trades</th>
            <th className="px-2 py-1 text-right font-normal">P&amp;L</th>
            <th className="px-2 py-1 font-normal">Each day</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((x) => (
            <tr key={x.symbol} className="border-t border-white/5 align-top">
              <td className="px-2 py-1 font-semibold text-slate-200">{x.symbol}</td>
              <td className="px-2 py-1 text-right font-mono">{x.days}</td>
              <td className="px-2 py-1 text-right font-mono">{x.trades}</td>
              <td className={clsx("whitespace-nowrap px-2 py-1 text-right font-mono", tone(x.pnl))}>{money(x.pnl)}</td>
              <td className="min-w-[12rem] px-2 py-1 text-slate-400">
                {Object.entries(x.by_day)
                  .map(([d, v]) => `${day5(d)} ${money(v)}`)
                  .join(" · ")}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    ) : (
      <p className="text-sm text-slate-500">{empty}</p>
    );
  return (
    <Card
      title="Stocks that lost or made money every day"
      right={
        <label className="flex items-center gap-2 text-xs text-slate-400">
          Traded on at least
          <select value={minDays} onChange={(e) => setMinDays(Number(e.target.value))} className="rounded border border-white/15 bg-black/30 px-1.5 py-1 text-xs text-slate-100">
            {[1, 2, 3, 5, 10].map((n) => (
              <option key={n} value={n}>
                {n} day{n === 1 ? "" : "s"}
              </option>
            ))}
          </select>
        </label>
      }
    >
      <p className="text-xs text-slate-400">A stock counts when every day it was traded in this run ended in a loss (or every day in a profit). Days it was not traded do not count.</p>
      <div className="grid gap-4 xl:grid-cols-2">
        <div className="overflow-x-auto">
          <h3 className="mb-1 text-xs font-semibold text-loss">Lost every day ({losers.length})</h3>
          <List rows={losers} empty="No stock lost on every day it was traded." />
        </div>
        <div className="overflow-x-auto">
          <h3 className="mb-1 text-xs font-semibold text-profit">Made money every day ({winners.length})</h3>
          <List rows={winners} empty="No stock made money on every day it was traded." />
        </div>
      </div>
    </Card>
  );
}


const pickWords = (p: SquareOffPick) =>
  [
    p.target ? `target ${money(p.target).replace("+", "")}` : null,
    p.loss ? `loss ${money(p.loss).replace("+", "")}` : null,
    p.net_start ? `net from ${money(p.net_start).replace("+", "")} keep ${p.net_keep}%` : null,
    p.at ? `square off ${p.at}` : null,
  ]
    .filter(Boolean)
    .join(" · ") || "no rule";

/**
 * Auto calculate: every combination of a day target, a loss limit, the profit safety net and a time, with numbers drawn
 * from this run's own day highs and lows, tried on the minute log and ranked: the ones that helped in both halves of
 * the run first (not one lucky stretch), then by P&L. "Use it" fills the calculator. Read-only.
 */
function BestPicks({ runId, basis, onUse }: { runId: number; basis: "gross" | "net"; onUse: (p: SquareOffPick) => void }) {
  const [best, setBest] = useState<SquareOffBest | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<"best" | "safest" | "alone">("best");
  const run = () => {
    setBusy(true);
    smaApi
      .replayRunSquareOffBest(runId, basis)
      .then((b) => {
        setBest(b);
        setError(null);
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "Could not work it out"))
      .finally(() => setBusy(false));
  };
  useEffect(() => {
    if (best) run();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [basis]);
  const rows: SquareOffPick[] = best
    ? view === "best"
      ? best.best
      : view === "safest"
        ? best.safest
        : (["target", "loss", "net", "time"] as const).map((k) => best.singles[k]).filter((x): x is SquareOffPick => Boolean(x))
    : [];
  const base = best?.baseline;
  return (
    <div className="space-y-3 rounded-lg border border-sky-500/30 bg-sky-500/[0.04] p-3">
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={run}
          disabled={busy}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-md border border-sky-400/50 px-3 text-sm font-semibold text-sky-200 hover:bg-sky-500/10 disabled:opacity-60"
        >
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
          {best ? "Work it out again" : "Auto calculate the best numbers"}
        </button>
        <NewTag id="bt-calc-best" />
        <span className="text-xs text-slate-400">
          Tries day targets and loss limits from this run&apos;s own day highs and lows, the profit safety net and square-off times, all together.
        </span>
      </div>
      {error ? <p className="text-sm text-loss">{error}</p> : null}
      {best ? (
        <>
          <ul className="list-disc space-y-0.5 pl-5 text-sm text-slate-200">
            {best.answer.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <p className="text-xs text-slate-400">
            {best.tried.toLocaleString("en-IN")} combinations tried on {best.logged_days} of {best.days} days. Numbers tried — targets:{" "}
            {best.levels.targets.map((v) => short(v)).join(", ") || "none"}; loss limits: {best.levels.losses.map((v) => short(v)).join(", ") || "none"}; net
            starts: {best.levels.net_starts.map((v) => short(v)).join(", ") || "none"} keeping {best.levels.net_keeps.join(" / ")}%; times:{" "}
            {best.levels.times.join(", ")}. &ldquo;Holds up&rdquo; = better than as run in both the first and the second half of the days; a pick that
            does not is more likely luck.
          </p>
          <div className="flex flex-wrap gap-1 text-xs">
            {(
              [
                ["best", "Best P&L (holding up first)"],
                ["safest", "Smallest worst day"],
                ["alone", "Each rule on its own"],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                aria-pressed={view === k}
                onClick={() => setView(k)}
                className={clsx("min-h-8 rounded-md px-2.5", view === k ? "bg-accentSky/20 font-semibold text-accentSky" : "text-slate-300 hover:bg-white/5")}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-400">
                <tr>
                  <th className="px-2 py-1 font-normal">Rules</th>
                  <th className="px-2 py-1 text-right font-normal">P&amp;L</th>
                  <th className="px-2 py-1 text-right font-normal">vs as run</th>
                  <th className="px-2 py-1 text-right font-normal">Trades</th>
                  <th className="px-2 py-1 text-right font-normal">Green / red</th>
                  <th className="px-2 py-1 text-right font-normal">Worst day</th>
                  <th className="px-2 py-1 text-right font-normal">1st half</th>
                  <th className="px-2 py-1 text-right font-normal">2nd half</th>
                  <th className="px-2 py-1 font-normal">Holds up</th>
                  <th className="px-2 py-1" />
                </tr>
              </thead>
              <tbody>
                {base ? (
                  <tr className="border-t border-white/5 text-slate-400">
                    <td className="px-2 py-1">As run (no rule)</td>
                    <td className={clsx("whitespace-nowrap px-2 py-1 text-right font-mono", tone(base.total))}>{money(base.total)}</td>
                    <td className="px-2 py-1 text-right">—</td>
                    <td className="px-2 py-1 text-right font-mono">{base.trades}</td>
                    <td className="px-2 py-1 text-right font-mono">
                      {base.green} / {base.red}
                    </td>
                    <td className={clsx("whitespace-nowrap px-2 py-1 text-right font-mono", tone(base.worst))}>{money(base.worst)}</td>
                    <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{money(base.first_half)}</td>
                    <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{money(base.second_half)}</td>
                    <td className="px-2 py-1" />
                    <td className="px-2 py-1" />
                  </tr>
                ) : null}
                {rows.map((p, i) => (
                  <tr key={`${view}-${i}`} className="border-t border-white/5">
                    <td className="px-2 py-1 text-slate-200">{pickWords(p)}</td>
                    <td className={clsx("whitespace-nowrap px-2 py-1 text-right font-mono", tone(p.total))}>{money(p.total)}</td>
                    <td className={clsx("whitespace-nowrap px-2 py-1 text-right font-mono", tone(p.gain))}>{money(p.gain)}</td>
                    <td className="px-2 py-1 text-right font-mono">{p.trades}</td>
                    <td className="px-2 py-1 text-right font-mono">
                      {p.green} / {p.red}
                    </td>
                    <td className={clsx("whitespace-nowrap px-2 py-1 text-right font-mono", tone(p.worst))}>{money(p.worst)}</td>
                    <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{money(p.first_half)}</td>
                    <td className="whitespace-nowrap px-2 py-1 text-right font-mono">{money(p.second_half)}</td>
                    <td className={clsx("px-2 py-1", p.holds ? "text-profit" : "text-amber-300")}>{p.holds ? "✓ both halves" : "one half only"}</td>
                    <td className="px-2 py-1">
                      <button type="button" onClick={() => onUse(p)} className="min-h-8 rounded border border-sky-400/50 px-2 text-sky-200 hover:bg-sky-500/10">
                        Use it
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-xs text-slate-500">
            These numbers fit this run&apos;s past days; try the pick on another run or more days before putting it on a bot (Settings → Bots → All bots: day
            target, loss quit and profit safety net).
          </p>
        </>
      ) : null}
    </div>
  );
}

/** Ask the square-off calculator to try a pair (the grid's cells and picks). */
function sendToCalculator(target: number, loss: number) {
  window.dispatchEvent(new CustomEvent("paltra:calc-use", { detail: { target, loss } }));
}

/**
 * Daily stop loss and target worked out from the day highs and lows: every pair of a day target and a day stop loss
 * (levels from the run's own day highs / lows, or typed), each tried on the run's minute P&L log
 * (run_analysis.grid). Read-only; a cell or a pick fills the calculator above.
 */
function StopTargetGrid({ runId, basis }: { runId: number; basis: "gross" | "net" }) {
  const [targets, setTargets] = useState("");
  const [losses, setLosses] = useState("");
  const [out, setOut] = useState<SquareOffGrid | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<"total" | "gain" | "worst" | "green">("total");
  const load = (t = targets, l = losses) => {
    setBusy(true);
    smaApi
      .replayRunSquareOffGrid(runId, basis, t, l)
      .then((r) => {
        setOut(r);
        setError(null);
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "Could not work it out"))
      .finally(() => setBusy(false));
  };
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, basis]);
  // Opened from the Backtests list's Best stop / target cell (…#grid): show this card once its numbers are in.
  const ready = out != null;
  useEffect(() => {
    if (ready && window.location.hash === "#grid") document.getElementById("grid")?.scrollIntoView({ block: "start" });
  }, [ready]);
  const cell = (t: number, l: number) => out?.cells.find((c) => c.target === t && c.loss === l);
  const value = (c: GridCell) => (view === "total" ? c.total : view === "gain" ? c.gain : view === "worst" ? c.worst : c.green);
  const shown = out ? out.cells.map(value) : [];
  const top = Math.max(1, ...shown.map((v) => Math.abs(v)));
  const shade = (c: GridCell) => {
    const v = view === "total" || view === "worst" ? value(c) - (view === "total" ? out!.baseline.total : out!.baseline.worst) : view === "gain" ? c.gain : c.green - out!.baseline.green;
    const span = view === "green" ? Math.max(1, out!.logged_days) : top;
    const a = Math.min(0.55, (Math.abs(v) / span) * 0.55 + (v ? 0.06 : 0));
    return v > 0 ? `rgba(38,166,154,${a})` : v < 0 ? `rgba(239,83,80,${a})` : undefined;
  };
  const show = (c: GridCell) => (view === "green" ? `${c.green} / ${c.red}` : money(value(c)));
  const isBest = (c: GridCell) => out?.best && c.target === out.best.target && c.loss === out.best.loss;
  const rs = (v: number) => `₹${Math.round(Math.abs(v)).toLocaleString("en-IN")}`;
  const label = (v: number, kind: "t" | "l") => (v ? (kind === "l" ? `−${rs(v)}` : rs(v)) : "None");
  const csv = () => {
    if (!out) return;
    const rows = [["target", "stop_loss", "total", "against_as_run", "green", "red", "worst_day", "target_days", "stop_days", "trades", "first_half", "second_half", "holds"]];
    for (const c of out.cells)
      rows.push([c.target, c.loss, c.total, c.gain, c.green, c.red, c.worst, c.target_days, c.stop_days, c.trades, c.first_half, c.second_half, c.holds ? "yes" : "no"].map(String));
    saveFile(`run-${runId}-stop-target-grid.csv`, rows.map((r) => r.join(",")).join("\n"), "text/csv");
  };
  const box = "min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100 focus:border-sky-400 focus:outline-none";
  const rowTotals = out ? [0, ...out.targets].map((t) => ({ key: label(t, "t"), value: cell(t, 0)?.total ?? 0 })) : [];
  const colTotals = out ? [0, ...out.losses].map((l) => ({ key: label(l, "l"), value: cell(0, l)?.total ?? 0 })) : [];
  return (
    <Card
      id="grid"
      title={
        <span className="flex items-center gap-2">
          Daily stop loss &amp; target from the highs and lows <NewTag id="bt-stop-target-grid" />
        </span>
      }
      right={
        out ? (
          <button type="button" onClick={csv} className="inline-flex items-center gap-1 text-xs text-accentSky">
            <Download className="h-3.5 w-3.5" /> CSV
          </button>
        ) : null
      }
    >
      <p className="text-xs text-slate-400">
        Each day closes everything at the first minute its P&amp;L (closed + open trades) reaches <b>+target</b> or falls to <b>−stop loss</b>,
        keeping that minute&apos;s P&amp;L; trades the bot would have opened later are not taken. The levels come from this run&apos;s own day
        highs and lows (10th to 90th percentile), or type your own. When both are reached in the same minute the stop counts. An estimate on
        the minute log, not a new replay. Click a cell to put it in the calculator above.
      </p>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          load();
        }}
      >
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Targets to try ₹ (comma separated)
          <input value={targets} onChange={(e) => setTargets(e.target.value)} placeholder="from the day highs" className={clsx(box, "w-56")} />
        </label>
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Stop losses to try ₹
          <input value={losses} onChange={(e) => setLosses(e.target.value)} placeholder="from the day lows" className={clsx(box, "w-56")} />
        </label>
        <button type="submit" disabled={busy} className="min-h-9 rounded-md bg-accentSky px-4 text-sm font-semibold text-on-accent disabled:opacity-60">
          {busy ? "Working it out…" : "Work it out"}
        </button>
        {targets || losses ? (
          <button
            type="button"
            onClick={() => {
              setTargets("");
              setLosses("");
              load("", "");
            }}
            className="min-h-9 rounded-md border border-white/15 px-3 text-sm text-slate-300"
          >
            Back to the highs and lows
          </button>
        ) : null}
      </form>
      {error ? <p className="text-sm text-loss">{error}</p> : null}
      {busy && !out ? (
        <p className="flex items-center gap-2 text-sm text-slate-400">
          <Loader2 className="h-4 w-4 animate-spin" /> Trying every pair…
        </p>
      ) : null}
      {out && !out.logged_days ? <p className="text-sm text-slate-500">{out.answer[0]}</p> : null}
      {out && out.logged_days ? (
        <div className="space-y-4">
          <ul className="list-disc space-y-1 pl-5 text-sm text-slate-200">
            {out.answer.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Tile label="As run" value={money(out.baseline.total)} cls={tone(out.baseline.total)} sub={`worst day ${money(out.baseline.worst)}`} />
            {out.best ? (
              <Tile
                label="Best pair"
                value={money(out.best.total)}
                cls={tone(out.best.total)}
                sub={
                  <>
                    target {label(out.best.target, "t")} · stop {label(out.best.loss, "l")}{" "}
                    <button type="button" className="text-accentSky underline" onClick={() => sendToCalculator(out.best!.target, out.best!.loss)}>
                      Use it
                    </button>
                  </>
                }
              />
            ) : null}
            {out.safest ? (
              <Tile
                label="Smallest worst day"
                value={money(out.safest.worst)}
                cls={tone(out.safest.worst)}
                sub={
                  <>
                    target {label(out.safest.target, "t")} · stop {label(out.safest.loss, "l")} · total {money(out.safest.total)}{" "}
                    <button type="button" className="text-accentSky underline" onClick={() => sendToCalculator(out.safest!.target, out.safest!.loss)}>
                      Use it
                    </button>
                  </>
                }
              />
            ) : null}
            <Tile label="Days with a minute log" value={`${out.logged_days} of ${out.days}`} sub={out.typed ? "your own levels" : "levels from the highs and lows"} />
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <div>
              <h3 className="mb-1 text-xs font-semibold text-slate-300">How high and low the days went</h3>
              <table className="w-full text-left text-xs">
                <thead className="text-slate-400">
                  <tr>
                    <th className="px-2 py-1 font-normal">Days</th>
                    <th className="px-2 py-1 text-right font-normal">Best P&amp;L reached at least</th>
                    <th className="px-2 py-1 text-right font-normal">Worst P&amp;L fell to at least</th>
                  </tr>
                </thead>
                <tbody>
                  {[...out.spread].reverse().map((s) => (
                    <tr key={s.pct} className="border-t border-white/5">
                      <td className="px-2 py-1">{100 - s.pct}% of days</td>
                      <td className="px-2 py-1 text-right font-mono text-profit">{money(s.high)}</td>
                      <td className="px-2 py-1 text-right font-mono text-loss">{money(s.low)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="mt-1 text-[11px] text-slate-500">Read: on that share of days the P&amp;L got at least this high (or this low) at some minute.</p>
            </div>
            <div>
              <h3 className="mb-1 text-xs font-semibold text-slate-300">How often each level was reached</h3>
              <table className="w-full text-left text-xs">
                <thead className="text-slate-400">
                  <tr>
                    <th className="px-2 py-1 text-right font-normal">Target</th>
                    <th className="px-2 py-1 text-right font-normal">Reached on</th>
                    <th className="px-2 py-1 text-right font-normal">Stop loss</th>
                    <th className="px-2 py-1 text-right font-normal">Reached on</th>
                  </tr>
                </thead>
                <tbody>
                  {Array.from({ length: Math.max(out.reach.targets.length, out.reach.losses.length) }, (_, i) => {
                    const t = out.reach.targets[i];
                    const l = out.reach.losses[i];
                    return (
                      <tr key={i} className="border-t border-white/5">
                        <td className="px-2 py-1 text-right font-mono text-profit">{t ? label(t.level, "t") : ""}</td>
                        <td className="px-2 py-1 text-right font-mono">{t ? `${t.days} days (${t.pct}%)` : ""}</td>
                        <td className="px-2 py-1 text-right font-mono text-loss">{l ? label(l.level, "l") : ""}</td>
                        <td className="px-2 py-1 text-right font-mono">{l ? `${l.days} days (${l.pct}%)` : ""}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          <div>
            <div className="mb-1 flex flex-wrap items-center gap-2 text-xs text-slate-400">
              <span className="font-semibold text-slate-300">Every pair</span>
              <span>Show</span>
              <select value={view} onChange={(e) => setView(e.target.value as typeof view)} className={clsx(box, "min-h-8 text-xs")} aria-label="What each cell shows">
                <option value="total">Total P&amp;L</option>
                <option value="gain">Against as run</option>
                <option value="worst">Worst day</option>
                <option value="green">Green / red days</option>
              </select>
              <span>Green = better than as run, red = worse. Boxed = best pair.</span>
            </div>
            <div className="overflow-x-auto">
              <table className="text-xs" data-no-resize>
                <thead>
                  <tr>
                    <th className="sticky left-0 bg-surface px-2 py-1 text-left font-normal text-slate-400">Stop loss ↓ · Target →</th>
                    {[0, ...out.targets].map((t) => (
                      <th key={t} className="px-2 py-1 text-right font-mono font-normal text-profit">
                        {label(t, "t")}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {[0, ...out.losses].map((l) => (
                    <tr key={l}>
                      <th className="sticky left-0 bg-surface px-2 py-1 text-left font-mono font-normal text-loss">{label(l, "l")}</th>
                      {[0, ...out.targets].map((t) => {
                        const c = cell(t, l);
                        if (!c) return <td key={t} />;
                        return (
                          <td key={t} className="p-0.5">
                            <button
                              type="button"
                              onClick={() => sendToCalculator(c.target, c.loss)}
                              style={{ background: shade(c) }}
                              className={clsx(
                                "w-full min-w-[5.5rem] rounded px-2 py-1 text-right font-mono text-slate-100 hover:ring-1 hover:ring-sky-400",
                                isBest(c) && "ring-2 ring-amber-300"
                              )}
                              title={`Target ${label(c.target, "t")}, stop ${label(c.loss, "l")}: total ${money(c.total)} (${money(c.gain)} against as run), ${c.green} green / ${c.red} red, worst day ${money(c.worst)}, target hit ${c.target_days} days, stop hit ${c.stop_days} days, first half ${money(c.first_half)}, second half ${money(c.second_half)}${c.holds ? " — better in both halves" : ""}. Click to put it in the calculator.`}
                            >
                              {show(c)}
                            </button>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <div>
              <p className="mb-1 text-xs text-slate-400">Target only (no stop loss): total P&amp;L per target</p>
              <SignedBars items={rowTotals} height={180} />
            </div>
            <div>
              <p className="mb-1 text-xs text-slate-400">Stop loss only (no target): total P&amp;L per stop loss</p>
              <SignedBars items={colTotals} height={180} />
            </div>
          </div>
        </div>
      ) : null}
    </Card>
  );
}
