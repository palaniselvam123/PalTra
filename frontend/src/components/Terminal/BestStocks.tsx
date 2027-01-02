"use client";

/**
 * Best stocks across backtests (backend stock_leaders.py, `/terminal/best-stocks/`; read-only): every saved backtest the
 * filters keep (dates, bots, strategies, where it came from, starred, picked runs), one row per stock: green days, P&L,
 * in how many runs / strategies it made money, its day-by-day strip, a verdict. Tick the good ones and Arm them.
 */
import clsx from "clsx";
import { ArrowLeft, Download, Loader2, Star } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { TickBar, TickCell, TickHead, useTicks } from "@/components/Scalp/TickArm";
import { useArming } from "@/components/Scalp/useArming";
import { GrowwLink } from "@/components/ui/growwLink";
import { NewTag } from "@/components/ui/NewTag";
import { money } from "@/lib/format";
import { backtestBasis, setBacktestBasis } from "@/lib/pnlBasis";
import { smaApi, type StockLeaderRow, type StockLeadersOptions, type StockLeadersResult, type LiveBookName, type StockRankVerdict } from "@/lib/smaApi";
import { useTitle } from "@/lib/useTitle";
import { ThemeToggle } from "./Header";
import { StrategyPick } from "./StrategyPick";
import { SortTh, useSort } from "./sortable";

const VERDICT: Record<StockRankVerdict, { text: string; cls: string; hint: string }> = {
  STRONG: { text: "Strong", cls: "bg-emerald-500/15 text-emerald-300 ring-emerald-400/40", hint: "Made money, profit factor 1.5+ and green on 55 %+ of its days" },
  GOOD: { text: "Good", cls: "bg-sky-500/15 text-sky-300 ring-sky-400/40", hint: "Made money, profit factor 1.2+" },
  WEAK: { text: "Weak", cls: "bg-amber-500/15 text-amber-200 ring-amber-400/40", hint: "Made a little; losses nearly as big as the wins" },
  AVOID: { text: "Lost", cls: "bg-rose-500/15 text-rose-300 ring-rose-400/40", hint: "Lost money over these backtests" },
  FEW: { text: "Too few", cls: "bg-slate-500/15 text-slate-300 ring-slate-400/30", hint: "Under 5 trades or 3 days: not enough to judge" },
};
const BOOK_WORD: Record<LiveBookName, string> = { LIVE: "NSE live", PAPER: "simulation", RESEARCH: "research desk" };
type Show = "all" | "good" | "steady" | "lost";
type Key = "rank" | "symbol" | "days" | "green_pct" | "trades" | "win_rate" | "pnl" | "per_day" | "avg_return_pct" | "profit_factor" | "worst_day" | "red_streak" | "runs_green";

const input = "min-h-9 rounded-md border border-white/10 bg-surface px-2 text-sm text-slate-100";
const chip = (on: boolean) =>
  clsx("min-h-8 rounded-md border px-2 text-xs", on ? "border-sky-400/50 bg-sky-500/15 font-semibold text-slate-100" : "border-white/10 text-slate-400 hover:bg-white/5");
const pct = (v: number | null | undefined, d = 1) => (v == null ? "—" : `${v.toFixed(d)}%`);
const tone = (v: number) => (v > 0 ? "text-emerald-300" : v < 0 ? "text-rose-300" : "text-slate-300");

function toggle<T>(list: T[], v: T): T[] {
  return list.includes(v) ? list.filter((x) => x !== v) : [...list, v];
}

/** One square per day the stock was played: green made money, red lost, faint near zero. */
function DayStrip({ daily }: { daily: [string, number][] }) {
  const big = Math.max(1, ...daily.map(([, v]) => Math.abs(v)));
  return (
    <span className="inline-flex max-w-[220px] flex-wrap gap-[2px]" aria-label={`${daily.filter(([, v]) => v > 0).length} green of ${daily.length} days`}>
      {daily.map(([d, v]) => (
        <span
          key={d}
          title={`${d}: ${money(v, true)}`}
          className={clsx("inline-block h-3 w-2 rounded-[2px]", v > 0 ? "bg-emerald-500" : v < 0 ? "bg-rose-500" : "bg-slate-500")}
          style={{ opacity: 0.35 + 0.65 * (Math.abs(v) / big) }}
        />
      ))}
    </span>
  );
}

export function BestStocks() {
  // `?book=` = the bots' own trades (NSE live, practice, research) instead of backtests.
  const [book, setBook] = useState<LiveBookName | null | undefined>(undefined);
  const title = book ? `Best stocks of the bots' ${BOOK_WORD[book]} trades` : "Best stocks across backtests";
  useTitle(`${title} · PalTra`);
  const [opts, setOpts] = useState<StockLeadersOptions | null>(null);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [bots, setBots] = useState<number[]>([]);
  const [strategies, setStrategies] = useState<string[]>([]);
  const [sources, setSources] = useState<string[]>([]);
  const [runs, setRuns] = useState<number[]>([]);
  const [starred, setStarred] = useState(false);
  const [minDays, setMinDays] = useState(3);
  const [basis, setBasis] = useState<"gross" | "net">("gross");
  const [show, setShow] = useState<Show>("good");
  const [search, setSearch] = useState("");
  const [data, setData] = useState<StockLeadersResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ticks = useTicks();
  const { armed, arming, armNote, arm, armSeveral, dialogs } = useArming();

  useEffect(() => {
    setBasis(backtestBasis());
    const q = new URLSearchParams(window.location.search);
    const picked = (q.get("runs") ?? "").split(",").map(Number).filter((n) => Number.isInteger(n) && n > 0);
    if (picked.length) setRuns(picked);
    const asked = (q.get("book") ?? "").toUpperCase();
    setBook(asked === "LIVE" || asked === "PAPER" || asked === "RESEARCH" ? asked : null);
  }, []);

  useEffect(() => {
    if (book === undefined) return;
    let alive = true;
    setOpts(null);
    setData(null);
    smaApi
      .stockLeadersOptions(book)
      .then((o) => alive && setOpts(o))
      .catch((e: unknown) => alive && setError(e instanceof Error ? e.message : "Could not read the backtests"));
    return () => {
      alive = false;
    };
  }, [book]);

  const pickBook = (next: LiveBookName | null) => {
    setBots([]);
    setStrategies([]);
    setSources([]);
    setRuns([]);
    setStarred(false);
    setBook(next);
  };

  useEffect(() => {
    if (!opts) return;
    let alive = true;
    setLoading(true);
    const id = window.setTimeout(() => {
      smaApi
        .stockLeaders({ book, start: start || undefined, end: end || undefined, bots, strategies, sources, runs, starred, min_days: minDays, basis })
        .then((v) => alive && (setData(v), setError(null)))
        .catch((e: unknown) => alive && setError(e instanceof Error ? e.message : "Could not read the backtests"))
        .finally(() => alive && setLoading(false));
    }, 250);
    return () => {
      alive = false;
      window.clearTimeout(id);
    };
    // `book` comes with its own `opts`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opts, start, end, bots, strategies, sources, runs, starred, minDays, basis]);

  const rows = useMemo(() => {
    const q = search.trim().toUpperCase();
    return (data?.rows ?? []).filter((r) => {
      if (q && !r.symbol.includes(q)) return false;
      if (!ticks.shows(r.symbol)) return false;
      if (show === "good") return r.verdict === "STRONG" || r.verdict === "GOOD";
      if (show === "steady") return r.steady;
      if (show === "lost") return r.verdict === "AVOID";
      return true;
    });
  }, [data, search, show, ticks]);
  const { sorted, sort, onSort } = useSort<StockLeaderRow, Key>(rows, (r, k) =>
    k === "runs_green" ? (r.runs ? r.runs_green / r.runs : 0) : (r[k] as number | string | null)
  );
  const runCount = (opts?.runs ?? []).length;
  const stratLabel = useMemo(() => new Map((opts?.strategies ?? []).map((s) => [s.id, s.label])), [opts]);

  const csv = () => {
    const head = ["rank", "symbol", "verdict", "steady", "days", "green_days", "green_pct", "trades", "win_rate", "pnl", "per_day", "avg_return_pct", "profit_factor", "best_day", "worst_day", "red_streak", "runs", "runs_green", "strategies", "strategies_green"];
    const lines = [head.join(",")].concat(
      sorted.map((r) => head.map((k) => String((r as unknown as Record<string, unknown>)[k] ?? "")).join(","))
    );
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" }));
    a.download = `best-stocks-${start || opts?.first || ""}-${end || opts?.last || ""}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  return (
    <main className="mx-auto max-w-[1500px] space-y-4 px-3 py-4 sm:px-6">
      {dialogs}
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-sky-500/30 p-3">
        <a href="/terminal/" className="inline-flex min-h-9 items-center gap-1 rounded-md border border-white/10 px-2 text-sm text-slate-300 hover:bg-white/5">
          <ArrowLeft size={14} aria-hidden /> Terminal
        </a>
        <div>
          <h1 className="text-lg font-semibold text-slate-100">
            {title} <NewTag id={book ? "live-best-stocks" : "bt-best-stocks"} />
          </h1>
          <p className="text-xs text-slate-400">
            {book
              ? "The bots' own trades, stock by stock: which ones made money on most days and on every bot."
              : "Every saved backtest you pick, stock by stock: which ones made money on most days and in every run. Practice results;"}{" "}
            Nothing here changes a setting or places an order.
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          {loading ? <Loader2 size={16} aria-label="Loading" className="animate-spin text-slate-400" /> : null}
          <ThemeToggle />
        </div>
      </header>

      {/* Filters */}
      <section className="space-y-3 rounded-xl border border-white/10 p-3 text-sm">
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            <span>Read <NewTag id="live-best-stocks" link={false} /></span>
            <select value={book ?? ""} onChange={(e) => pickBook((e.target.value || null) as LiveBookName | null)} className={input}>
              <option value="">Backtests</option>
              <option value="LIVE">NSE live trades</option>
              <option value="PAPER">Simulation trades</option>
              <option value="RESEARCH">Research desk trades</option>
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            From
            <input type="date" value={start} min={opts?.first ?? undefined} max={opts?.last ?? undefined} onChange={(e) => setStart(e.target.value)} className={input} />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            To
            <input type="date" value={end} min={opts?.first ?? undefined} max={opts?.last ?? undefined} onChange={(e) => setEnd(e.target.value)} className={input} />
          </label>
          <div className="flex flex-col gap-1 text-xs text-slate-400">
            Bots
            <span className="flex flex-wrap gap-1">
              {(opts?.bots ?? []).map((b) => (
                book === "RESEARCH" ? null : <button key={b} type="button" onClick={() => setBots(toggle(bots, b))} className={chip(bots.includes(b))} aria-pressed={bots.includes(b)}>
                  Bot {b}
                </button>
              ))}
            </span>
          </div>
          <label className="flex flex-col gap-1 text-xs text-slate-400" title="A stock needs at least this many days played to be listed">
            Days at least
            <input type="number" min={0} max={60} value={minDays} onChange={(e) => setMinDays(Math.max(0, Math.min(60, Number(e.target.value) || 0)))} className={clsx(input, "w-20")} />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            P&amp;L
            <select
              value={basis}
              onChange={(e) => {
                const v = e.target.value as "gross" | "net";
                setBasis(v);
                setBacktestBasis(v);
              }}
              className={input}
            >
              <option value="gross">Before charges</option>
              <option value="net">After charges</option>
            </select>
          </label>
          {book ? null : <button type="button" onClick={() => setStarred(!starred)} className={clsx(chip(starred), "min-h-9 inline-flex items-center gap-1")} aria-pressed={starred}>
            <Star size={13} aria-hidden /> Starred runs only
          </button>}
        </div>
        {book ? null : <StrategyPick all={opts?.strategies ?? []} picked={strategies} onChange={setStrategies} />}
        {(opts?.sources ?? []).length > 1 ? (
          <div>
            <div className="mb-1 text-xs text-slate-400">Started from (none ticked = all)</div>
            <div className="flex flex-wrap gap-1">
              {(opts?.sources ?? []).map((s) => (
                <button key={s.code} type="button" onClick={() => setSources(toggle(sources, s.code))} className={chip(sources.includes(s.code))} aria-pressed={sources.includes(s.code)}>
                  {s.label}
                </button>
              ))}
            </div>
          </div>
        ) : null}
        {runs.length ? (
          <p className="text-xs text-sky-200">
            Only the {runs.length} run(s) ticked on the Backtests tab: {runs.map((r) => `#${r}`).join(", ")}.{" "}
            <button type="button" onClick={() => setRuns([])} className="underline">
              Use every run
            </button>
          </p>
        ) : null}
        <p className="text-xs text-slate-500">
          {book
            ? "Each bot's closed trades of this book. A stock traded by two bots on one day counts once for each."
            : <>{data ? `${data.runs.length} of ${runCount} backtests match.` : null} A stock-day played by several runs of the same strategy counts once (the newest
          run); different strategies count apart. Days a run did not finish and trades closed by Stop are left out.</>}
        </p>
      </section>

      {error ? <p className="rounded-md bg-rose-500/10 px-3 py-2 text-sm text-rose-200">{error}</p> : null}
      {armNote ? <p className="text-xs text-accentSky">{armNote}</p> : null}

      {data ? (
        <section className="space-y-2 rounded-xl border border-white/10 p-3">
          <ul className="list-disc space-y-1 pl-5 text-sm text-slate-200">
            {data.summary.answer.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
          <div className="flex flex-wrap items-center gap-2 pt-1 text-xs">
            {(
              [
                ["good", `Strong and good (${data.summary.counts.STRONG + data.summary.counts.GOOD})`],
                ["steady", `Made money ${book ? "on every bot" : "in every run"} (${data.summary.steady})`],
                ["lost", `Lost money (${data.summary.counts.AVOID})`],
                ["all", `All (${data.rows.length})`],
              ] as [Show, string][]
            ).map(([k, label]) => (
              <button key={k} type="button" onClick={() => setShow(k)} className={chip(show === k)} aria-pressed={show === k}>
                {label}
              </button>
            ))}
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search a stock" className={clsx(input, "w-40")} aria-label="Search a stock" />
            <button type="button" onClick={csv} className="ml-auto inline-flex min-h-9 items-center gap-1 rounded-md border border-white/10 px-2 text-slate-300 hover:bg-white/5">
              <Download size={13} aria-hidden /> CSV
            </button>
          </div>
          <TickBar ticks={ticks} onArm={(list) => armSeveral(list, book ? `Best stocks (${BOOK_WORD[book]})` : "Best stocks (backtests)")} />
          <div className="overflow-x-auto">
            <table className="w-full min-w-[1100px] text-sm">
              <thead className="whitespace-nowrap text-left text-[11px] uppercase tracking-wider text-slate-500">
                <tr>
                  <TickHead ticks={ticks} symbols={sorted.map((r) => r.symbol)} />
                  <SortTh label="#" k="rank" sort={sort} onSort={onSort} num />
                  <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                  <th className="px-2 pb-2 font-medium">Verdict</th>
                  <SortTh label="Green days" k="green_pct" sort={sort} onSort={onSort} num title="Days the stock made money, of the days it was played" />
                  <th className="px-2 pb-2 font-medium">Day by day</th>
                  <SortTh label="Trades" k="trades" sort={sort} onSort={onSort} num />
                  <SortTh label="Win %" k="win_rate" sort={sort} onSort={onSort} num />
                  <SortTh label="P&L" k="pnl" sort={sort} onSort={onSort} num />
                  <SortTh label="Per day" k="per_day" sort={sort} onSort={onSort} num />
                  <SortTh label="Avg %/trade" k="avg_return_pct" sort={sort} onSort={onSort} num title="Average P&L per trade in % of qty × entry price (comparable across sizes)" />
                  <SortTh label="Profit factor" k="profit_factor" sort={sort} onSort={onSort} num />
                  <SortTh label="Worst day" k="worst_day" sort={sort} onSort={onSort} num />
                  <SortTh label="Red streak" k="red_streak" sort={sort} onSort={onSort} num title="Most losing days in a row" />
                  <SortTh label={book ? "Bots won" : "Runs won"} k="runs_green" sort={sort} onSort={onSort} num title="Backtests (or bots) in which this stock made money, of those that traded it" />
                  <th className="px-2 pb-2 font-medium" title="Strategies in which this stock made money">Strategies won</th>
                  <th className="px-2 pb-2 text-right font-medium">Arm</th>
                </tr>
              </thead>
              <tbody>
                {sorted.map((r) => {
                  const v = VERDICT[r.verdict];
                  return (
                    <tr key={r.symbol} className="border-t border-white/5">
                      <TickCell ticks={ticks} symbol={r.symbol} />
                      <td className="px-2 py-1.5 text-slate-500">{r.rank}</td>
                      <td className="px-2 py-1.5 font-semibold text-slate-100">
                        <GrowwLink symbol={r.symbol} />
                      </td>
                      <td className="whitespace-nowrap px-2 py-1.5">
                        <span title={v.hint} className={clsx("rounded px-1.5 py-0.5 text-[11px] font-semibold ring-1 ring-inset", v.cls)}>
                          {v.text}
                        </span>
                        {r.steady ? (
                          <span title={book ? "Made money on every bot that traded it" : "Made money in every backtest and strategy that traded it"} className="ml-1 rounded bg-emerald-500/10 px-1.5 py-0.5 text-[11px] text-emerald-300">
                            {book ? "every bot" : "every run"}
                          </span>
                        ) : null}
                      </td>
                      <td className="whitespace-nowrap px-2 py-1.5 text-slate-200">
                        {r.green_days} of {r.days} <span className="text-slate-500">({pct(r.green_pct, 0)})</span>
                      </td>
                      <td className="px-2 py-1.5">
                        <DayStrip daily={r.daily} />
                      </td>
                      <td className="px-2 py-1.5 text-slate-300">{r.trades}</td>
                      <td className="px-2 py-1.5 text-slate-300">{pct(r.win_rate, 0)}</td>
                      <td className={clsx("whitespace-nowrap px-2 py-1.5 font-semibold", tone(r.pnl))}>{money(r.pnl, true)}</td>
                      <td className={clsx("whitespace-nowrap px-2 py-1.5", tone(r.per_day))}>{money(r.per_day, true)}</td>
                      <td className={clsx("px-2 py-1.5", tone(r.avg_return_pct ?? 0))}>{r.avg_return_pct == null ? "—" : `${r.avg_return_pct.toFixed(2)}%`}</td>
                      <td className="px-2 py-1.5 text-slate-300">{r.profit_factor == null ? (r.pnl > 0 ? "no loss" : "—") : r.profit_factor.toFixed(2)}</td>
                      <td className={clsx("whitespace-nowrap px-2 py-1.5", tone(r.worst_day))}>{money(r.worst_day, true)}</td>
                      <td className="px-2 py-1.5 text-slate-300">{r.red_streak}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 text-slate-300">
                        {r.runs_green} of {r.runs}
                      </td>
                      <td
                        className="whitespace-nowrap px-2 py-1.5 text-slate-300"
                        title={Object.entries(r.by_strategy).map(([k, p]) => `${stratLabel.get(k) ?? k}: ${money(p, true)}`).join("\n")}
                      >
                        {r.strategies_green} of {r.strategies}
                      </td>
                      <td className="px-2 py-1.5 text-right">
                        {armed.has(r.symbol) ? (
                          <span className="text-xs text-emerald-300" title={(armed.get(r.symbol) ?? []).join(", ")}>
                            armed
                          </span>
                        ) : (
                          <button
                            type="button"
                            disabled={arming === r.symbol}
                            onClick={() => arm(r.symbol, "Best stocks (backtests)")}
                            className="min-h-8 rounded-md border border-emerald-400/40 px-2 text-xs font-semibold text-emerald-300 hover:bg-emerald-500/10 disabled:opacity-50"
                          >
                            Arm
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {!sorted.length ? <p className="py-4 text-center text-sm text-slate-400">No stock matches. Try &quot;All&quot; or widen the dates.</p> : null}
          </div>
        </section>
      ) : null}
    </main>
  );
}
