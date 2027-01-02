"use client";

/**
 * The blotter's "Live results" tab: a bot's real days (NSE live, practice, research) with the Backtests tab's tools
 * (backend live_book.py). Each row is a day, a week, a month or the picked dates; it opens to the same day-wise and
 * stock-wise detail, the Analysis page, Compare, the PDF, notes and stars. Read-only: nothing here orders or changes a bot.
 */
import clsx from "clsx";
import { ChevronDown, ChevronRight, FileDown, LineChart, Loader2 } from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { BacktestBasisSwitch, useBacktestBasis } from "@/components/ui/BacktestBasisSwitch";
import { ColumnHint, inOrder, useColumnOrder } from "@/components/ui/columnOrder";
import { NewTag } from "@/components/ui/NewTag";
import { isAllBots, runName } from "@/lib/liveBook";
import { basisWords } from "@/lib/pnlBasis";
import { pctOf, pctText, useMarginPct } from "@/lib/runMoney";
import { deskBot, inr, smaApi, type LiveBookName, type LiveResultsQuery, type ReplayRun } from "@/lib/smaApi";
import { BestPairCell, QtyCell, useBestPairs } from "./BacktestRunExtras";
import { COMPARE_MAX, FavoriteStar, RunDetail, downloadRunPdf, shortDate, signed, strategyLabel } from "./BacktestRuns";
import { SortTh, useSort } from "./sortable";
import { Badge, Skeleton, pnlTone } from "./ui";

type By = LiveResultsQuery["by"];
type ColKey = "when" | "strategy" | "trades" | "qty" | "win" | "profit" | "loss" | "net" | "capital" | "best" | "actions";
const COLS: ColKey[] = ["when", "strategy", "trades", "qty", "win", "profit", "loss", "net", "capital", "best", "actions"];
const BY: { id: By; label: string }[] = [
  { id: "day", label: "Each day" },
  { id: "week", label: "Each week" },
  { id: "month", label: "Each month" },
  { id: "range", label: "Dates together" },
];
const FIRST: Record<By, number> = { day: 30, week: 12, month: 12, range: 1 };
const MOST: Record<By, number> = { day: 90, week: 26, month: 12, range: 1 };
const REFRESH_MS = 30_000;

const field = "min-h-9 rounded-md border border-slate-600 bg-surface px-2 text-sm text-slate-100";
const plus = (iso: string, days: number) => new Date(Date.parse(`${iso}T00:00:00Z`) + days * 86_400_000).toISOString().slice(0, 10);
const today = () => new Date(Date.now() + 19_800_000).toISOString().slice(0, 10);

export function LiveResults({ startBook }: { startBook: LiveBookName }) {
  const basis = useBacktestBasis();
  const marginPct = useMarginPct();
  const [book, setBook] = useState<LiveBookName>(startBook);
  const [bot, setBot] = useState<number>(() => deskBot() ?? 1);
  const [by, setBy] = useState<By>("day");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [limit, setLimit] = useState(FIRST.day);
  const [rows, setRows] = useState<ReplayRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);
  const [detail, setDetail] = useState<ReplayRun | null>(null);
  const [starred, setStarred] = useState(false);
  const [ticked, setTicked] = useState<number[]>([]);
  const [printing, setPrinting] = useState<number | null>(null);

  // "Dates together" needs both ends: the last month until picked.
  const from = by === "range" ? start || plus(end || today(), -30) : start;
  const to = by === "range" ? end || today() : end;
  const query = useMemo<LiveResultsQuery>(
    () => ({ bot: book === "RESEARCH" ? 0 : bot, book, by, start: from || undefined, end: to || undefined, limit }),
    [book, bot, by, from, to, limit]
  );

  const load = useCallback(
    () =>
      smaApi
        .liveResults(query)
        .then((r) => {
          setRows(r);
          setError(null);
        })
        .catch((e: unknown) => setError(e instanceof Error ? e.message : "The results did not load")),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [query, basis]
  );

  useEffect(() => {
    let stop = false;
    setRows(null);
    void load();
    const poll = setInterval(() => {
      if (!stop && !document.hidden) void load();
    }, REFRESH_MS);
    return () => {
      stop = true;
      clearInterval(poll);
    };
  }, [load]);

  const stampOfOpen = rows?.find((r) => r.id === openId)?.totals;
  const openStamp = stampOfOpen ? `${stampOfOpen.trades}|${stampOfOpen.net}` : "";
  useEffect(() => {
    if (openId == null) return setDetail(null);
    let stop = false;
    smaApi
      .replayRun(openId)
      .then((r) => !stop && setDetail(r))
      .catch((e: unknown) => !stop && setError(e instanceof Error ? e.message : "That did not open"));
    return () => {
      stop = true;
    };
  }, [openId, openStamp, basis]);

  const shown = useMemo(() => (rows ?? []).filter((r) => !starred || r.favorite), [rows, starred]);
  const cols = useColumnOrder<ColKey>("live.cols.runs", COLS);
  const pairs = useBestPairs(shown, basis, cols.order.includes("best"));
  const capitalOf = (r: ReplayRun) => ((r.capital?.peak_value ?? 0) * marginPct) / 100;
  const { sorted, sort, onSort } = useSort<ReplayRun, ColKey>(shown, (r, k) =>
    k === "when" ? r.start_date
    : k === "strategy" ? strategyLabel(r.settings)
    : k === "trades" ? r.totals.trades
    : k === "qty" ? (r.quantities?.[r.quantities.length - 1]?.qty ?? null)
    : k === "win" ? r.totals.win_rate
    : k === "profit" ? r.totals.profit
    : k === "loss" ? r.totals.loss
    : k === "capital" ? capitalOf(r)
    : k === "best" ? (pairs[r.id]?.best?.total ?? null)
    : r.totals.net
  );
  const sum = shown.reduce((a, r) => ({ net: a.net + r.totals.net, trades: a.trades + r.totals.trades, up: a.up + Number(r.totals.net > 0), down: a.down + Number(r.totals.net < 0) }), { net: 0, trades: 0, up: 0, down: 0 });

  const print = async (run: ReplayRun) => {
    setPrinting(run.id);
    try {
      await downloadRunPdf(run);
    } catch (e) {
      setError(e instanceof Error ? `The PDF failed: ${e.message}` : "The PDF failed");
    } finally {
      setPrinting(null);
    }
  };
  const drag = (k: ColKey) => cols.dragProps(k);
  const head = (k: ColKey, label: React.ReactNode, title?: string) => (
    <SortTh label={label} k={k} num={k !== "when" && k !== "strategy"} text={k === "when" || k === "strategy"} title={title} sort={sort} onSort={onSort} drag={drag(k)} />
  );
  const change = (next: () => void) => {
    next();
    setOpenId(null);
  };

  return (
    <div className="space-y-3 border-t border-white/10 px-2 py-3 sm:px-4">
      <p className="text-xs text-slate-400">
        The bots&apos; own trades with the same tools as a backtest: open a row for day-wise and stock-wise P&amp;L, press Analysis for the charts,
        the best day stop loss and target and the missed entries, or tick rows to compare. <NewTag id="live-results" />
      </p>
      <div className="flex flex-wrap items-end gap-2 text-xs text-slate-400">
        <label className="flex flex-col gap-1">
          Book
          <select value={book} onChange={(e) => change(() => setBook(e.target.value as LiveBookName))} className={field}>
            <option value="LIVE">NSE live (real orders)</option>
            <option value="PAPER">Simulation (practice)</option>
            <option value="RESEARCH">Research desk</option>
          </select>
        </label>
        {book !== "RESEARCH" ? (
          <label className="flex flex-col gap-1">
            Bot
            <select value={bot} onChange={(e) => change(() => setBot(Number(e.target.value)))} className={field}>
              {[1, 2, 3, 4, 5].map((n) => (
                <option key={n} value={n}>
                  Bot {n}
                </option>
              ))}
              <option value={0}>All bots together</option>
            </select>
          </label>
        ) : null}
        <label className="flex flex-col gap-1">
          Show
          <select
            value={by}
            onChange={(e) => {
              const v = e.target.value as By;
              change(() => {
                setBy(v);
                setLimit(FIRST[v]);
              });
            }}
            className={field}
          >
            {BY.map((b) => (
              <option key={b.id} value={b.id}>
                {b.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          From
          <input type="date" value={from} max={to || today()} onChange={(e) => change(() => setStart(e.target.value))} className={field} />
        </label>
        <label className="flex flex-col gap-1">
          To
          <input type="date" value={to} max={today()} onChange={(e) => change(() => setEnd(e.target.value))} className={field} />
        </label>
        {start || end ? (
          <button type="button" onClick={() => change(() => { setStart(""); setEnd(""); })} className="min-h-9 rounded-md px-2 text-sky-300 hover:underline">
            Clear dates
          </button>
        ) : null}
        <button
          type="button"
          aria-pressed={starred}
          onClick={() => setStarred((v) => !v)}
          className={clsx("min-h-9 rounded-md border px-2", starred ? "border-amber-400/60 bg-amber-500/15 text-amber-200" : "border-slate-600 text-slate-300 hover:bg-white/5")}
        >
          ★ Starred only
        </button>
        <span className="ml-auto">
          <BacktestBasisSwitch />
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        {ticked.length ? (
          <>
            <a
              href={ticked.length >= 2 ? `/terminal/compare/?runs=${ticked.join(",")}` : undefined}
              target="_blank"
              rel="noopener"
              aria-disabled={ticked.length < 2}
              className={clsx("inline-flex min-h-9 items-center rounded-md px-3 font-semibold", ticked.length >= 2 ? "bg-accentSky text-on-accent" : "border border-slate-600 text-slate-400")}
            >
              {ticked.length >= 2 ? `Compare ${ticked.length}` : "Tick one more to compare"}
            </a>
            {ticked.map((id) => (
              <button key={id} type="button" onClick={() => setTicked((t) => t.filter((x) => x !== id))} className="min-h-8 rounded-full border border-slate-600 px-2 text-slate-200 hover:bg-white/5">
                {runName(id)} ×
              </button>
            ))}
            <button type="button" onClick={() => setTicked([])} className="text-slate-400 hover:underline">
              Clear
            </button>
          </>
        ) : (
          <span className="text-slate-400">Tick two or more rows to compare them (rows of different bots too).</span>
        )}
        <a href={`/terminal/best-stocks/?book=${book}`} target="_blank" rel="noopener" className="ml-auto inline-flex min-h-9 items-center gap-1 rounded-md border border-emerald-500/40 px-3 font-semibold text-emerald-300 hover:bg-emerald-500/10">
          Best stocks of these trades <NewTag id="live-best-stocks" link={false} />
        </a>
      </div>

      {error ? <p role="alert" className="rounded-md bg-rose-500/10 px-3 py-2 text-xs text-rose-300">{error}</p> : null}
      {rows === null && !error ? <Skeleton className="h-32 w-full" /> : null}
      {rows && !shown.length ? (
        <p className="py-6 text-center text-sm text-slate-400">
          {starred && rows.length ? "No starred row here." : "No closed trades in this book for these dates."}
        </p>
      ) : null}
      {shown.length ? (
        <>
          {shown.length > 1 ? (
            <p className="text-xs text-slate-300">
              {shown.length} {by}s: <b className={clsx("font-mono", pnlTone(sum.net))}>{signed(sum.net)}</b> {basisWords(basis)} from {sum.trades} trades ·{" "}
              {sum.up} up, {sum.down} down
            </p>
          ) : null}
          <ColumnHint moved={cols.moved} onReset={cols.reset} cols={cols} />
          <div className="overflow-x-auto">
            <table className="w-full min-w-[940px] text-left text-xs">
              <thead className="border-b border-white/10 uppercase tracking-wider text-slate-400">
                <tr>
                  {inOrder(cols.order, {
                    when: head("when", "Days"),
                    strategy: head("strategy", "Strategy", "The settings most of these trades were entered with"),
                    trades: head("trades", "Trades"),
                    qty: head("qty", "Qty", "Shares per trade, smallest first (sorts by the largest)"),
                    win: head("win", "Win %"),
                    profit: head("profit", "Profit", "The winning trades added up"),
                    loss: head("loss", "Loss", "The losing trades added up"),
                    net: head("net", "P&L", `Profit + loss, ${basisWords(basis)}`),
                    capital: head("capital", "Capital", `The most money blocked at one moment (open trades' value × ${marginPct} % margin), and the P&L as % of it`),
                    best: head("best", "Best stop / target", `The day stop loss and day target that would have made the most (${basisWords(basis)}): the Best pair on the Analysis page`),
                    actions: <th {...drag("actions")} className={clsx("px-2 py-2", drag("actions").className)} />,
                  })}
                </tr>
              </thead>
              <tbody className="divide-y divide-white/5">
                {sorted.map((run) => {
                  const t = run.totals;
                  const on = openId === run.id;
                  const cap = capitalOf(run);
                  const cell = "whitespace-nowrap px-2 py-2 text-right align-top font-mono";
                  return (
                    <Fragment key={run.id}>
                      <tr className={clsx("cursor-pointer hover:bg-white/5", on && "bg-white/5")} onClick={() => setOpenId(on ? null : run.id)}>
                        {inOrder(cols.order, {
                          when: (
                            <td className="whitespace-nowrap px-2 py-2 align-top text-slate-100">
                              <span className="flex items-center gap-1.5">
                                <input
                                  type="checkbox"
                                  aria-label={`Tick ${runName(run.id)} to compare`}
                                  checked={ticked.includes(run.id)}
                                  disabled={!ticked.includes(run.id) && ticked.length >= COMPARE_MAX}
                                  onClick={(e) => e.stopPropagation()}
                                  onChange={() => setTicked((v) => (v.includes(run.id) ? v.filter((x) => x !== run.id) : [...v, run.id]))}
                                  className="h-4 w-4 accent-sky-500"
                                />
                                <FavoriteStar run={run} onChange={() => void load()} />
                                <button
                                  type="button"
                                  aria-expanded={on}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    setOpenId(on ? null : run.id);
                                  }}
                                  className="inline-flex items-center gap-1 font-semibold hover:underline"
                                >
                                  {on ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />}
                                  {shortDate(run.start_date)}
                                  {run.end_date !== run.start_date ? ` → ${shortDate(run.end_date)}` : ""}
                                </button>
                                {run.status === "RUNNING" ? <Badge color="amber">So far</Badge> : null}
                              </span>
                              <span className="mt-0.5 block pl-6 text-[11px] text-slate-400">
                                {run.symbols.length} stock{run.symbols.length === 1 ? "" : "s"}
                                {run.days_done > 1 ? ` · ${run.days_done} days: ${t.green_days} green, ${t.red_days} red` : ""}
                              </span>
                              {run.note ? <span className="mt-0.5 block max-w-[16rem] truncate pl-6 text-[11px] text-amber-200" title={run.note}>{run.note}</span> : null}
                            </td>
                          ),
                          strategy: (
                            <td className="max-w-[14rem] px-2 py-2 align-top text-slate-300">
                              {isAllBots(run.id) ? "Every bot, each with its own" : strategyLabel(run.settings)}
                            </td>
                          ),
                          trades: <td className={clsx(cell, "text-slate-200")}>{t.trades}</td>,
                          qty: <QtyCell run={run} />,
                          win: <td className={clsx(cell, "text-slate-200")}>{t.win_rate.toFixed(1)}%</td>,
                          profit: <td className={clsx(cell, "text-emerald-300")}>{signed(t.profit)}</td>,
                          loss: <td className={clsx(cell, "text-rose-300")}>{signed(t.loss)}</td>,
                          net: <td className={clsx(cell, "font-semibold", pnlTone(t.net))}>{signed(t.net)}</td>,
                          capital: (
                            <td className={clsx(cell, "text-slate-200")}>
                              {cap > 0 ? inr(cap) : "—"}
                              {cap > 0 ? <span className={clsx("block text-[11px]", pnlTone(t.net))}>{pctText(pctOf(t.net, cap))}</span> : null}
                            </td>
                          ),
                          best: <BestPairCell run={run} pair={pairs[run.id]} />,
                          actions: (
                            <td className="px-2 py-2 text-right align-top" onClick={(e) => e.stopPropagation()}>
                              <span className="inline-flex flex-col items-stretch gap-1">
                                <a
                                  href={`/terminal/run/?id=${run.id}`}
                                  target="_blank"
                                  rel="noopener"
                                  title="Charts, day high and low, best day stop loss and target, winners and losers, missed entries"
                                  className="inline-flex min-h-8 items-center gap-1 rounded-md border border-sky-500/40 px-2 font-semibold text-sky-300 hover:bg-sky-500/10"
                                >
                                  <LineChart size={13} aria-hidden /> Analysis
                                </a>
                                <button
                                  type="button"
                                  onClick={() => void print(run)}
                                  disabled={printing !== null}
                                  aria-label={`PDF of ${runName(run.id)}`}
                                  className="inline-flex min-h-8 items-center gap-1 rounded-md border border-slate-600 px-2 text-slate-200 hover:bg-white/5 disabled:opacity-60"
                                >
                                  {printing === run.id ? <Loader2 size={13} aria-hidden className="animate-spin" /> : <FileDown size={13} aria-hidden />} PDF
                                </button>
                              </span>
                            </td>
                          ),
                        })}
                      </tr>
                      {on ? (
                        <tr className="hidden bg-white/[0.02] sm:table-row">
                          <td colSpan={cols.order.length} className="whitespace-normal p-0">
                            <RunDetail run={detail?.id === run.id ? detail : null} settingsTitle="Settings most of these trades were entered with" />
                          </td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
          {openId != null ? (
            // On a phone the table scrolls sideways, so the opened row's detail sits under it at the screen's own width.
            <div className="sm:hidden">
              <RunDetail run={detail?.id === openId ? detail : null} settingsTitle="Settings most of these trades were entered with" />
            </div>
          ) : null}
          {by !== "range" && rows && rows.length >= limit && limit < MOST[by] ? (
            <button type="button" onClick={() => setLimit((n) => Math.min(MOST[by], n + FIRST[by]))} className="min-h-9 rounded-md border border-slate-600 px-3 text-xs text-slate-200 hover:bg-white/5">
              Show older
            </button>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
