"use client";

import clsx from "clsx";
import { ListOrdered, Loader2, Play, Square, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ScanListPicker, resolveScanSymbols, useScanLists, type ScanList } from "@/components/Scalp/ScanLists";
import { TickBar, TickCell, TickHead, useTicks } from "@/components/Scalp/TickArm";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { GrowwLink } from "@/components/ui/growwLink";
import { NewTag } from "@/components/ui/NewTag";
import {
  smaApi, type ReplayRun, type StockRankJob, type StockRankDay, type StockRankMatch, type StockRankRow, type StockRankVerdict, type StockRankView,
} from "@/lib/smaApi";
import { lastClosedWeekdays } from "@/lib/tradingDays";
import { GuideBar } from "./GuideBar";
import { PickPriceRange, priceRangeText, usePriceRange } from "./PickPriceRange";
import { TRADE_LIST_MAX } from "@/lib/limits";

const DAYS = [5, 10, 15, 20, 30, 45, 60];
const BOTS = [1, 2, 3, 4];
/** A replay plays at most TRADE_LIST_MAX stocks (backend stock_rank.MAX_BATCH), so a batch is never bigger. */
const BATCHES = [10, 15, 20, 24, 30, 40, 50];
const EARLIER = [
  { value: 0, label: "This test only" },
  { value: 30, label: "+ the bot's backtests of the last 30 days" },
  { value: 60, label: "+ the bot's backtests of the last 60 days" },
  { value: 90, label: "+ the bot's backtests of the last 90 days" },
];
const VERDICT: Record<StockRankVerdict, { text: string; cls: string; help: string }> = {
  STRONG: { text: "Strong", cls: "bg-emerald-500/15 text-emerald-300", help: "won at least 1.5× what it lost and was green on 55%+ of its days" },
  GOOD: { text: "Good", cls: "bg-sky-500/15 text-sky-300", help: "won at least 1.2× what it lost" },
  WEAK: { text: "Weak", cls: "bg-slate-500/15 text-slate-300", help: "in profit, but only just" },
  AVOID: { text: "Avoid", cls: "bg-rose-500/15 text-rose-300", help: "lost money with this strategy" },
  FEW: { text: "Too few", cls: "bg-amber-500/15 text-amber-300", help: "under 5 trades or 3 days: not enough to judge" },
};
const ORDER: Record<StockRankVerdict, number> = { STRONG: 5, GOOD: 4, WEAK: 3, AVOID: 1, FEW: 0 };
type Key = "rank" | "symbol" | "verdict" | "trades" | "win_rate" | "green_pct" | "gross" | "net" | "per_trade" | "avg_return_pct" | "profit_factor" | "worst_trade" | "best_pct";
type Show = "ALL" | "KEEP" | StockRankVerdict;
/** Which stocks of a ranking with fixed stocks: all, only the new ones, only the fixed ones, or the fixed ones plus the
 * strong and good new ones. */
type Group = "ALL" | "NEW" | "FIXED" | "FIXED_BEST";
const GROUPS: { value: Group; label: string }[] = [
  { value: "ALL", label: "All stocks" },
  { value: "NEW", label: "New stocks only (not in your fixed run)" },
  { value: "FIXED", label: "Your fixed stocks only" },
  { value: "FIXED_BEST", label: "Your fixed stocks + strong and good new ones" },
];
const keep = (r: StockRankRow) => r.verdict === "STRONG" || r.verdict === "GOOD";

const money = (v: number | null | undefined) =>
  v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
const tone = (v: number | null | undefined) => (v == null || v === 0 ? "text-slate-300" : v > 0 ? "text-emerald-400" : "text-rose-400");

/**
 * Which stocks does my strategy win on? (backend stock_rank.py): the chosen bot's own strategy backtested on many stocks
 * over the same days, in batches, then every stock ranked by how often and how much it made. Practice money only.
 */
export function StockRanking({
  armed,
  arming,
  onArm,
  onArmMany,
}: {
  armed: Map<string, string[]>;
  arming?: string | null;
  onArm?: (symbol: string) => void;
  onArmMany?: (symbols: string[]) => void;
}) {
  const [lists, setLists] = useScanLists("sma.stockrank.lists", ["fno"]);
  const [days, setDays] = useState(10);
  const [bot, setBot] = useState(1);
  const [batch, setBatch] = useState(24);
  // Test only stocks priced inside this range now (LTP); the fixed run's stocks are always kept.
  const [startPrice, setStartPrice] = usePriceRange("sma.stockrank.startprice");
  const [playHandoffs, setPlayHandoffs] = useState(true);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [items, setItems] = useState<StockRankJob[]>([]);
  const [running, setRunning] = useState<number | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);
  const [earlier, setEarlier] = useState(0);
  const [view, setView] = useState<StockRankView | null>(null);
  // Your fixed stocks (a finished backtest): batch 1 replays exactly them on that run's settings and days.
  const [fixedRun, setFixedRun] = useState<number | null>(null);
  const [runs, setRuns] = useState<ReplayRun[]>([]);
  useEffect(() => {
    smaApi
      .replayRuns(200)
      .then((all) => setRuns(all.filter((r) => r.status === "FINISHED" && r.symbols.length > 0 && r.symbols.length <= TRADE_LIST_MAX && !r.settings?.scalp_pick)))
      .catch(() => setRuns([]));
  }, []);
  const ref = runs.find((r) => r.id === fixedRun) ?? null;

  const loadList = useCallback(async () => {
    try {
      const got = await smaApi.stockRanks();
      setItems(got.items);
      setRunning(got.running);
      setOpenId((cur) => cur ?? got.running ?? got.items[0]?.id ?? null);
    } catch {
      /* optional */
    }
  }, []);
  const loadView = useCallback(async (id: number, extra: number) => {
    try {
      setView(await smaApi.stockRank(id, extra));
    } catch {
      setView(null);
    }
  }, []);

  useEffect(() => {
    void loadList();
  }, [loadList]);
  useEffect(() => {
    if (openId == null) setView(null);
    else void loadView(openId, earlier);
  }, [openId, earlier, loadView]);
  useEffect(() => {
    if (running == null) return;
    const timer = setInterval(() => {
      void loadList();
      if (openId != null) void loadView(openId, earlier);
    }, 8000);
    return () => clearInterval(timer);
  }, [running, openId, earlier, loadList, loadView]);

  const start = async () => {
    const range = ref ? [ref.start_date, ref.end_date] : lastClosedWeekdays(days);
    setBusy(true);
    setNote(null);
    try {
      const universe = (await resolveScanSymbols(lists as ScanList[], armed.keys())).slice(0, 250);
      if (!universe.length && !ref) throw new Error("No stocks in the picked lists.");
      const job = await smaApi.stockRankStart({
        date: range[0],
        end_date: range[range.length - 1],
        universe,
        bot,
        batch,
        play_handoffs: playHandoffs,
        lists,
        ...(ref ? { fixed_run: ref.id } : {}),
        price_min: startPrice[0],
        price_max: startPrice[1],
      });
      const priced = job.price_note ? ` ${priceRangeText(startPrice)}: ${job.price_note}.` : "";
      setOpenId(job.id);
      setRunning(job.id);
      setNote({
        ok: true,
        text: ref
          ? `Started: batch 1 replays run #${ref.id}'s ${ref.symbols.length} fixed stocks, then ${job.universe - ref.symbols.length} other stocks in ${job.runs.length - 1} batch(es), all with run #${ref.id}'s own settings on ${job.start_date} → ${job.end_date} (Bot ${job.bot}). The match check shows once batch 1 has finished.${priced}`
          : `Started: ${job.universe} stocks on Bot ${bot}'s settings, ${range[0]} → ${range[range.length - 1]}, in ${job.runs.length} batch(es) of up to ${batch}, one after another at full speed. The table fills in as each batch finishes.${priced}`,
      });
      void loadList();
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start" });
    } finally {
      setBusy(false);
    }
  };

  const resume = async (id: number) => {
    setBusy(true);
    setNote(null);
    try {
      const job = await smaApi.stockRankResume(id);
      const left = job.runs.filter((r) => r.status === "WAITING").length;
      setRunning(job.id);
      setNote({ ok: true, text: `Resumed: ${left} batch(es) left to play on Bot ${job.bot}'s settings. The finished batches are kept.` });
      void loadList();
      void loadView(job.id, earlier);
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not resume" });
    } finally {
      setBusy(false);
    }
  };

  const select = "rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200";
  const done = view ? view.runs.filter((r) => r.status === "DONE").length : 0;
  // Batches that ended without a result, and why (each batch's own note), so the card says it instead of hiding it.
  const unfinished = view ? view.runs.filter((r) => ["SKIPPED", "INTERRUPTED", "STOPPED", "ERROR"].includes(r.status)) : [];
  const canResume =
    !!view && view.id !== running && ["STOPPED", "INTERRUPTED", "ERROR"].includes(view.status) && unfinished.length > 0;
  const unfinishedWhy =
    Array.from(new Set(unfinished.map((r) => (r.note || r.status.toLowerCase()).replace(/^not started: /, "")))).join("; ") ||
    "no reason recorded";
  return (
    <section className="space-y-3 rounded-xl border border-slate-800 bg-card p-4">
      <div>
        <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold">
          <ListOrdered size={15} className="text-accentSky" /> Which stocks does my strategy win on?
        </h2>
        <p className="max-w-3xl text-xs text-slate-500">
          Backtests a bot&apos;s own settings on every stock you pick, over the same past days, then ranks the stocks: how
          often each one made money (winning trades, green days) and how much (₹ before charges, average return per trade).
          Keep the strong ones and arm them; re-run it every week or two, since a stock that worked last month may not this
          month. Practice money only — nothing is armed until you press Arm, and no order is sent.
        </p>
          <GuideBar lesson="scalp-backtest" terms={["backtest", "win_pct", "green_days", "profit_factor", "per_trade", "drawdown", "pnl_before", "arm"]} className="mt-2" />
      </div>

      <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
        <label className="flex flex-col gap-1">
          <span className="flex items-center gap-1.5">
            Your fixed stocks <NewTag id="rank-fixed-batch" link={false} />
          </span>
          <select
            value={fixedRun ?? ""}
            onChange={(e) => setFixedRun(e.target.value ? Number(e.target.value) : null)}
            className={clsx(select, "max-w-[20rem]")}
            title="Batch 1 replays exactly this backtest's stocks with its own saved settings and days, and checks every trade matches; the other stocks are then tested with the same strategy"
          >
            <option value="">None (rank the lists only)</option>
            {runs.map((r) => (
              <option key={r.id} value={r.id}>
                Run #{r.id} · Bot {String(r.settings?.bot ?? 1)} · {r.symbols.length} stocks · {r.start_date}
                {r.end_date !== r.start_date ? ` → ${r.end_date}` : ""}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          {ref ? "Other stocks to test" : "Stocks"}
          <ScanListPicker value={lists as ScanList[]} onChange={setLists} />
        </label>
        <label className="flex flex-col gap-1">
          <span className="flex items-center gap-1.5">
            Last <NewTag id="replay-90-days" link={false} />
          </span>
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} className={select} disabled={!!ref}>
            {DAYS.map((d) => (
              <option key={d} value={d}>
                {d} trading days
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          Strategy of
          <select value={bot} onChange={(e) => setBot(Number(e.target.value))} className={select} disabled={!!ref}>
            {BOTS.map((b) => (
              <option key={b} value={b}>
                Bot {b}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1" title="How many stocks each backtest run plays at once">
          Stocks per run
          <select value={batch} onChange={(e) => setBatch(Number(e.target.value))} className={select}>
            {BATCHES.map((b) => (
              <option key={b} value={b}>
                {b}
              </option>
            ))}
          </select>
        </label>
        <label
          className="flex min-h-9 items-center gap-1.5 self-end text-xs text-slate-200"
          title="A stock the bot's own settings hand to Bot 2 or Bot 3 stays in the backtest and trades on that bot's settings (marked 'as Bot 2' / 'as Bot 3'). The live Trade lists are not touched."
        >
          <input type="checkbox" checked={playHandoffs} onChange={(e) => setPlayHandoffs(e.target.checked)} className="accent-violet-400" />
          Play hand-offs (Bot 2 / Bot 3)
        </label>
        <PickPriceRange
          value={startPrice}
          onChange={setStartPrice}
          what={ref ? "now (your fixed stocks are always tested)" : "now"}
          className={select}
        />
        <button
          type="button"
          disabled={busy || running != null}
          onClick={() => void start()}
          className="inline-flex min-h-9 items-center gap-1.5 self-end rounded-md bg-accentSky/15 px-3 font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/25 disabled:opacity-40"
        >
          {busy ? <Loader2 size={13} className="animate-spin" /> : <ListOrdered size={13} />} Rank the stocks
        </button>
        {running != null && (
          <button
            type="button"
            onClick={() => void smaApi.stockRankStop().then(() => setTimeout(() => void loadList(), 1500))}
            className="inline-flex min-h-9 items-center gap-1.5 self-end rounded-md px-3 font-semibold text-rose-300 ring-1 ring-inset ring-rose-500/40 hover:bg-rose-500/10"
          >
            <Square size={12} /> Stop
          </button>
        )}
      </div>
      {ref && (
        <p className="max-w-4xl rounded-md border border-accentSky/30 bg-accentSky/5 px-3 py-2 text-xs text-slate-300">
          Batch 1 replays run #{ref.id}&apos;s {ref.symbols.length} stocks ({ref.symbols.slice(0, 8).join(", ")}
          {ref.symbols.length > 8 ? " …" : ""}). Every batch uses that run&apos;s own saved settings, its days ({ref.start_date} →{" "}
          {ref.end_date}) and its bot, whatever the bot is set to now. So the fixed stocks should take the same trades at the
          same times for the same P&amp;L, and every other stock is tested with exactly that strategy. The stocks in your
          lists are tested after them; a stock in both is tested once, in batch 1. For an exact match the practice wallet
          should be as it was for that run (unlocked if you can).
        </p>
      )}
      <p className="text-[11px] text-slate-500">
        The backtests use this server&apos;s copy of the bot settings: on the backtest server, press Sync from desk first if you
        changed them on the main desk. A full F&amp;O list over 10 days is about 10 runs and can take an hour or more.
      </p>
      {note && <p className={clsx("text-xs", note.ok ? "text-accentSky" : "text-amber-300")}>{note.text}</p>}

      {items.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
          <label className="flex items-center gap-2">
            Ranking
            <select value={openId ?? ""} onChange={(e) => setOpenId(e.target.value ? Number(e.target.value) : null)} className={select}>
              {items.map((c) => (
                <option key={c.id} value={c.id}>
                  #{c.id} · Bot {c.bot} · {c.universe} stocks · {c.start_date} → {c.end_date}
                  {c.id === running ? " · running" : ` · ${c.status.toLowerCase()}`}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2" title="Count the bot's other finished backtests too (a stock-day played twice counts once, the newest)">
            Count
            <select value={earlier} onChange={(e) => setEarlier(Number(e.target.value))} className={select}>
              {EARLIER.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </label>
          {openId != null && openId !== running && (
            <button
              type="button"
              onClick={() => {
                if (!window.confirm("Forget this ranking? Its backtest runs stay in the Backtests tab.")) return;
                void smaApi.stockRankDelete(openId).then(() => {
                  setOpenId(null);
                  void loadList();
                });
              }}
              className="inline-flex min-h-8 items-center gap-1 rounded px-2 text-slate-400 hover:bg-white/5 hover:text-rose-300"
            >
              <Trash2 size={12} /> Forget
            </button>
          )}
        </div>
      )}

      {view && (
        <>
          <p className="text-xs text-slate-500">
            Bot {view.bot}&apos;s settings{view.play_handoffs ? " with hand-offs to Bot 2 / Bot 3 played" : ""} · {view.start_date} →{" "}
            {view.end_date}
            {view.price_note ? ` · ${priceRangeText([view.price_min ?? 0, view.price_max ?? 0])}: ${view.price_note}` : ""} · {done} of{" "}
            {view.runs.length} batch(es) done · {view.runs_used} backtest run(s) counted · P&amp;L before
            charges unless marked.
            {unfinished.length > 0 && (
              <span className="text-amber-300">
                {" "}
                {unfinished.length} batch(es) did not finish: {unfinishedWhy}. Their stocks are not in the table yet
                {canResume ? "; press Resume to play them." : "; rank them again."}
              </span>
            )}
          </p>
          {view.status === "INTERRUPTED" && view.note && <p className="text-xs text-amber-300">{view.note}</p>}
          {canResume && (
            <button
              type="button"
              disabled={busy || running != null}
              onClick={() => void resume(view.id)}
              title="Play only the batches that did not finish, on the same days, bot and settings. The finished batches stay."
              className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky/15 px-3 text-xs font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/25 disabled:opacity-40"
            >
              {busy ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />} Resume ({unfinished.length} batch(es) left)
              <NewTag id="rank-resume" link={false} />
            </button>
          )}
          {view.ref_run ? <MatchBox view={view} /> : null}
          <ul className="list-disc space-y-0.5 pl-5 text-sm text-slate-200">
            {view.answer.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <RankTable rows={view.rows} armed={armed} arming={arming} onArm={onArm} onArmMany={onArmMany} />
        </>
      )}
    </section>
  );
}

function MatchBox({ view }: { view: StockRankView }) {
  const first = view.runs.find((r) => r.fixed);
  const m: StockRankMatch | undefined = view.match;
  if (!m) {
    return (
      <p className="text-xs text-slate-400">
        Match check: run #{view.ref_run}&apos;s fixed stocks are compared trade by trade once batch 1 has finished
        {first ? ` (batch 1 is ${first.status.toLowerCase()})` : ""}.
      </p>
    );
  }
  const exact = m.matched === m.total;
  return (
    <div className={clsx("rounded-lg border p-3 text-xs", exact ? "border-emerald-500/40 bg-emerald-500/5" : "border-amber-500/40 bg-amber-500/5")}>
      <p className={clsx("font-semibold", exact ? "text-emerald-300" : "text-amber-300")}>
        {exact ? "✓ " : ""}Match with run #{view.ref_run}: {m.matched} of {m.total} fixed stocks trade for trade
      </p>
      <p className="mt-1 text-slate-300">{m.answer}</p>
      <details className="mt-2" open={!exact}>
        <summary className="cursor-pointer text-slate-400">Each fixed stock</summary>
        <div className="mt-2 overflow-x-auto">
          <table className="w-full min-w-[640px]">
            <thead className="text-[10px] text-slate-400">
              <tr>
                <th className="px-2 py-1 text-left font-medium">Stock</th>
                <th className="px-2 py-1 text-right font-medium">Trades in run #{view.ref_run}</th>
                <th className="px-2 py-1 text-right font-medium">Trades here</th>
                <th className="px-2 py-1 text-right font-medium">P&amp;L in run #{view.ref_run}</th>
                <th className="px-2 py-1 text-right font-medium">P&amp;L here</th>
                <th className="px-2 py-1 text-left font-medium">Same?</th>
              </tr>
            </thead>
            <tbody>
              {m.rows.map((r) => (
                <tr key={r.symbol} className="border-t border-slate-800">
                  <td className="px-2 py-1 font-semibold text-slate-100">{r.symbol}</td>
                  <td className="px-2 py-1 text-right font-mono">{r.ref_trades}</td>
                  <td className="px-2 py-1 text-right font-mono">{r.trades}</td>
                  <td className={clsx("px-2 py-1 text-right font-mono", tone(r.ref_net))}>{money(r.ref_net)}</td>
                  <td className={clsx("px-2 py-1 text-right font-mono", tone(r.net))}>{money(r.net)}</td>
                  <td className={clsx("px-2 py-1", r.same ? "text-emerald-300" : "text-amber-300")}>
                    {r.same ? "same trades" : r.diff}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
      <p className="mt-2 text-[11px] text-slate-500">
        P&amp;L after charges. A difference usually means a shared rule saw other money than in that run: the practice
        wallet (locked, a different balance), or the bot&apos;s daily loss limit / trade cap reached by other trades.
      </p>
    </div>
  );
}

function RankTable({
  rows,
  armed,
  arming,
  onArm,
  onArmMany,
}: {
  rows: StockRankRow[];
  armed: Map<string, string[]>;
  arming?: string | null;
  onArm?: (symbol: string) => void;
  onArmMany?: (symbols: string[]) => void;
}) {
  const [show, setShow] = useState<Show>("ALL");
  const [group, setGroup] = useState<Group>("ALL");
  const [query, setQuery] = useState("");
  const [bestMin, setBestMin] = useState("");
  const [price, setPrice] = usePriceRange("sma.stockrank.price");
  const ticks = useTicks();
  const bestFloor = bestMin.trim() === "" ? null : Number(bestMin);
  const hasFixed = rows.some((r) => r.fixed);
  const shown = useMemo(
    () =>
      rows.filter(
        (r) =>
          (!hasFixed ||
            group === "ALL" ||
            (group === "NEW" && !r.fixed) ||
            (group === "FIXED" && r.fixed) ||
            (group === "FIXED_BEST" && (r.fixed || keep(r)))) &&
          (show === "ALL" || (show === "KEEP" ? keep(r) : r.verdict === show)) &&
          (!query || r.symbol.includes(query.trim().toUpperCase())) &&
          (bestFloor == null || !Number.isFinite(bestFloor) || (r.best_pct ?? -Infinity) >= bestFloor) &&
          (!price[0] || (r.last_price ?? 0) >= price[0]) &&
          (!price[1] || (r.last_price != null && r.last_price <= price[1])) &&
          ticks.shows(r.symbol)
      ),
    [rows, show, group, hasFixed, query, bestFloor, price, ticks]
  );
  const { sorted, sort, onSort } = useSort<StockRankRow, Key>(shown, (r, k) =>
    k === "verdict" ? ORDER[r.verdict] : ((r[k] as number | string | null) ?? null)
  );
  const select = "rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200";
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
        {hasFixed ? (
          <label className="flex items-center gap-2">
            <span className="flex items-center gap-1.5">
              Stocks <NewTag id="rank-new-stocks" link={false} />
            </span>
            <select value={group} onChange={(e) => setGroup(e.target.value as Group)} className={select}>
              {GROUPS.map((g) => (
                <option key={g.value} value={g.value}>
                  {g.label}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <label className="flex items-center gap-2">
          Show
          <select value={show} onChange={(e) => setShow(e.target.value as Show)} className={select}>
            <option value="ALL">All stocks</option>
            <option value="KEEP">Strong and good (the ones to keep)</option>
            {(Object.keys(VERDICT) as StockRankVerdict[]).map((v) => (
              <option key={v} value={v}>
                {VERDICT[v].text} only
              </option>
            ))}
          </select>
        </label>
        <label
          className="flex items-center gap-2"
          title="Keep only stocks with at least one trade that made this % of the money in it (qty × entry price). 4-5% finds the strong one-way days, like a big trending move."
        >
          <span className="flex items-center gap-1.5">
            Best trade at least <NewTag id="rank-best-trade" link={false} />
          </span>
          <input
            type="number"
            min={0}
            step={0.5}
            value={bestMin}
            onChange={(e) => setBestMin(e.target.value)}
            placeholder="any"
            aria-label="Best trade at least, % of the money in it"
            className="min-h-8 w-16 rounded border border-slate-700 bg-base px-2 text-right text-xs text-slate-200"
          />
          %
        </label>
        <div className="flex items-end gap-2">
          <PickPriceRange value={price} onChange={setPrice} what="(the entry price of its latest trade in the test)" className={select} />
        </div>
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Find a stock"
          className="min-h-8 w-40 rounded border border-slate-700 bg-base px-2 text-xs text-slate-200"
        />
        <span>{shown.length} shown</span>
      </div>
      {onArmMany ? <TickBar ticks={ticks} onArm={onArmMany} /> : null}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[1150px] text-xs">
          <thead className="text-[10px] text-slate-400">
            <tr>
              {onArmMany ? <TickHead ticks={ticks} symbols={sorted.map((r) => r.symbol)} /> : null}
              <SortTh label="#" k="rank" sort={sort} onSort={onSort} num />
              <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
              <SortTh label="Verdict" k="verdict" sort={sort} onSort={onSort} />
              <SortTh label="Trades" k="trades" sort={sort} onSort={onSort} num />
              <SortTh label="Winning trades" k="win_rate" sort={sort} onSort={onSort} num />
              <SortTh label="Green days" k="green_pct" sort={sort} onSort={onSort} num />
              <SortTh label="P&L" k="gross" sort={sort} onSort={onSort} num title="Before charges" />
              <SortTh label="After charges" k="net" sort={sort} onSort={onSort} num />
              <SortTh label="Per trade" k="per_trade" sort={sort} onSort={onSort} num />
              <SortTh label="Avg return / trade" k="avg_return_pct" sort={sort} onSort={onSort} num title="P&L of each trade in % of the money in it (qty × entry price), averaged" />
              <SortTh label="Won ÷ lost" k="profit_factor" sort={sort} onSort={onSort} num title="Profit factor: money made on winning trades ÷ money lost on losing ones (above 1 = in profit)" />
              <SortTh label="Best trade" k="best_pct" sort={sort} onSort={onSort} num title="The stock's biggest single trade: % of the money in it (qty × entry price), points, ₹ and when. Click the day to open that day's chart." />
              <SortTh label="Worst trade" k="worst_trade" sort={sort} onSort={onSort} num />
              {onArm ? <th className="px-2 text-right font-medium uppercase tracking-wider">Arm</th> : null}
            </tr>
          </thead>
          <tbody>
            {sorted.map((r) => {
              const on = armed.get(r.symbol) ?? [];
              return (
                <tr key={r.symbol} className="border-t border-slate-800">
                  {onArmMany ? <TickCell ticks={ticks} symbol={r.symbol} /> : null}
                  <td className="px-2 py-1 text-right font-mono text-slate-400">{r.rank}</td>
                  <td className="px-2 py-1 font-semibold text-slate-100">
                    <GrowwLink symbol={r.symbol} />
                    {r.fixed ? (
                      <span className="ml-1.5 rounded bg-accentSky/15 px-1 text-[10px] font-medium text-accentSky" title="One of your fixed stocks">
                        fixed
                      </span>
                    ) : null}
                  </td>
                  <td className="px-2 py-1">
                    <span title={VERDICT[r.verdict].help} className={clsx("rounded px-1.5 py-0.5 text-[11px] font-semibold", VERDICT[r.verdict].cls)}>
                      {VERDICT[r.verdict].text}
                    </span>
                  </td>
                  <td className="px-2 py-1 text-right font-mono text-slate-300">{r.trades}</td>
                  <td className="px-2 py-1 text-right font-mono text-slate-100">{r.win_rate.toFixed(0)}%</td>
                  <td className="px-2 py-1 text-right font-mono text-slate-100">
                    {r.green_days} of {r.days}
                  </td>
                  <td className={clsx("px-2 py-1 text-right font-mono", tone(r.gross))}>{money(r.gross)}</td>
                  <td className={clsx("px-2 py-1 text-right font-mono", tone(r.net))}>{money(r.net)}</td>
                  <td className={clsx("px-2 py-1 text-right font-mono", tone(r.per_trade))}>{money(r.per_trade)}</td>
                  <td className={clsx("px-2 py-1 text-right font-mono", tone(r.avg_return_pct))}>
                    {r.avg_return_pct == null ? "—" : `${r.avg_return_pct > 0 ? "+" : ""}${r.avg_return_pct.toFixed(2)}%`}
                  </td>
                  <td className="px-2 py-1 text-right font-mono text-slate-300">{r.profit_factor == null ? "no losses" : r.profit_factor.toFixed(2)}</td>
                  <td className="px-2 py-1 text-right">
                    <BestTrade row={r} />
                  </td>
                  <td className={clsx("px-2 py-1 text-right font-mono", tone(r.worst_trade))}>{money(r.worst_trade)}</td>
                  {onArm ? (
                    <td className="px-2 py-1 text-right">
                      <span className="inline-flex items-center justify-end gap-1.5">
                        {on.length ? <span className="text-[11px] font-semibold text-emerald-300">{on.join(" · ")}</span> : null}
                        <button
                          type="button"
                          disabled={arming === r.symbol}
                          onClick={() => onArm(r.symbol)}
                          title="Arm on a bot (asks which). Arming only: the bot orders on its own signal."
                          className="min-h-8 rounded-md px-2.5 text-xs font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
                        >
                          {arming === r.symbol ? "…" : "Arm"}
                        </button>
                      </span>
                    </td>
                  ) : null}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <DayPnl rows={sorted} />
    </div>
  );
}

/** A stock's biggest trade: % of the money in it, points and ₹, the side and when, the day linked to its chart. */
function BestTrade({ row }: { row: StockRankRow }) {
  if (row.best_pct == null) return <span className="text-slate-500">—</span>;
  const day = row.best_date
    ? new Date(`${row.best_date}T00:00:00`).toLocaleDateString("en-IN", { day: "2-digit", month: "short" })
    : null;
  const side = row.best_side === "SHORT" ? "sell" : row.best_side === "LONG" ? "buy" : "";
  const href = row.best_date
    ? `/terminal/chart/?symbol=${encodeURIComponent(row.symbol)}&date=${row.best_date}${row.best_run ? `&run=${row.best_run}` : ""}`
    : null;
  const pts = row.best_points ?? 0;
  return (
    <span className="inline-flex flex-col items-end whitespace-nowrap leading-tight">
      <span className={clsx("font-mono font-semibold", tone(row.best_pct))}>
        {row.best_pct > 0 ? "+" : ""}
        {row.best_pct.toFixed(1)}% · {pts > 0 ? "+" : pts < 0 ? "−" : ""}
        {Math.abs(pts).toLocaleString("en-IN", { maximumFractionDigits: 1 })} pts
      </span>
      <span className="text-[10px] text-slate-400">
        {money(row.best_rs)}
        {day ? " · " : ""}
        {href && day ? (
          <a href={href} target="_blank" rel="noreferrer" className="text-sky-300 underline-offset-2 hover:underline" title="Open that day's chart (new tab)">
            {day}
          </a>
        ) : null}
        {side ? ` ${side}` : ""}
        {row.best_entry ? ` ${row.best_entry}` : ""}
      </span>
    </span>
  );
}

/** The stocks shown in the table (every filter, the search and the ticks apply) added up day by day, after charges,
 * with a running total: what trading just those stocks would have made each day. */
function DayPnl({ rows }: { rows: StockRankRow[] }) {
  const [open, setOpen] = useState(true);
  const days = useMemo(() => {
    const by = new Map<string, StockRankDay & { stocks: number }>();
    for (const r of rows) {
      for (const [day, d] of Object.entries(r.by_day ?? {})) {
        const a = by.get(day) ?? { trades: 0, wins: 0, won: 0, lost: 0, gross: 0, net: 0, stocks: 0 };
        a.trades += d.trades;
        a.wins += d.wins;
        a.won += d.won;
        a.lost += d.lost;
        a.gross += d.gross;
        a.net += d.net;
        a.stocks += 1;
        by.set(day, a);
      }
    }
    let run = 0;
    return Array.from(by.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([day, d]) => {
        run += d.net;
        return { day, ...d, running: run };
      });
  }, [rows]);
  if (!rows.length) return null;
  const total = days.reduce(
    (t, d) => ({
      trades: t.trades + d.trades, wins: t.wins + d.wins, won: t.won + d.won, lost: t.lost + d.lost,
      gross: t.gross + d.gross, net: t.net + d.net,
    }),
    { trades: 0, wins: 0, won: 0, lost: 0, gross: 0, net: 0 }
  );
  const green = days.filter((d) => d.net > 0).length;
  let peak = 0;
  let drop = 0;
  for (const d of days) {
    peak = Math.max(peak, d.running);
    drop = Math.min(drop, d.running - peak);
  }
  const label = (day: string) =>
    new Date(`${day}T00:00:00`).toLocaleDateString("en-IN", { weekday: "short", day: "2-digit", month: "short", year: "numeric" });
  const cell = "px-2 py-1 text-right font-mono";
  return (
    <div className="space-y-2 rounded-lg border border-slate-800 p-3">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex items-center gap-2 text-xs font-semibold text-slate-200"
      >
        <span aria-hidden>{open ? "▾" : "▸"}</span> Day-wise P&amp;L of the {rows.length} stock{rows.length === 1 ? "" : "s"} shown
        <NewTag id="rank-new-stocks" link={false} />
      </button>
      <p className="text-xs text-slate-500">
        {days.length} days, {green} green. After charges {money(total.net)} ({money(total.gross)} before charges)
        {drop < 0 ? `, biggest drop of the running total ${money(drop)}` : ""}. Follows the filters above: pick &ldquo;New stocks
        only&rdquo; and &ldquo;Strong and good&rdquo; to see what the new stocks alone would have made. Each stock&apos;s trades come
        from its own batch, so the shared rules (wallet, daily loss limit, trade cap) were judged per batch, not on these stocks
        together; a backtest of just these stocks can differ a little.
      </p>
      {open ? (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[900px] text-xs">
            <thead className="text-[10px] uppercase tracking-wider text-slate-400">
              <tr>
                <th className="px-2 py-1 text-left font-medium">Day</th>
                <th className="px-2 py-1 text-right font-medium">Stocks</th>
                <th className="px-2 py-1 text-right font-medium">Trades</th>
                <th className="px-2 py-1 text-right font-medium">W / L</th>
                <th className="px-2 py-1 text-right font-medium">Profit</th>
                <th className="px-2 py-1 text-right font-medium">Loss</th>
                <th className="px-2 py-1 text-right font-medium">Gross</th>
                <th className="px-2 py-1 text-right font-medium">Charges</th>
                <th className="px-2 py-1 text-right font-medium">P&amp;L</th>
                <th className="px-2 py-1 text-right font-medium">Running total</th>
              </tr>
            </thead>
            <tbody>
              {days.map((d) => (
                <tr key={d.day} className="border-t border-slate-800">
                  <td className="px-2 py-1 text-slate-200">{label(d.day)}</td>
                  <td className={clsx(cell, "text-slate-300")}>{d.stocks}</td>
                  <td className={clsx(cell, "text-slate-300")}>{d.trades}</td>
                  <td className={clsx(cell, "text-slate-300")}>
                    {d.wins} / {d.trades - d.wins}
                  </td>
                  <td className={clsx(cell, tone(d.won))}>{money(d.won)}</td>
                  <td className={clsx(cell, tone(d.lost))}>{money(d.lost)}</td>
                  <td className={clsx(cell, tone(d.gross))}>{money(d.gross)}</td>
                  <td className={clsx(cell, "text-amber-300")}>{money(d.gross - d.net).replace(/^[+−]/, "")}</td>
                  <td className={clsx(cell, "font-semibold", tone(d.net))}>{money(d.net)}</td>
                  <td className={clsx(cell, tone(d.running))}>{money(d.running)}</td>
                </tr>
              ))}
              <tr className="border-t-2 border-slate-700 font-semibold">
                <td className="px-2 py-1 text-slate-200">Total</td>
                <td className={cell} />
                <td className={clsx(cell, "text-slate-200")}>{total.trades}</td>
                <td className={clsx(cell, "text-slate-200")}>
                  {total.wins} / {total.trades - total.wins}
                </td>
                <td className={clsx(cell, tone(total.won))}>{money(total.won)}</td>
                <td className={clsx(cell, tone(total.lost))}>{money(total.lost)}</td>
                <td className={clsx(cell, tone(total.gross))}>{money(total.gross)}</td>
                <td className={clsx(cell, "text-amber-300")}>{money(total.gross - total.net).replace(/^[+−]/, "")}</td>
                <td className={clsx(cell, tone(total.net))}>{money(total.net)}</td>
                <td className={cell} />
              </tr>
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}
