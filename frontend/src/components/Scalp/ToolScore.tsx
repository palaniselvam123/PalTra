"use client";

import clsx from "clsx";
import { HelpCircle, Loader2, Play, Square, Target, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { ScanListPicker, resolveScanSymbols, useScanLists, type ScanList } from "@/components/Scalp/ScanLists";
import type { OnScanStatus } from "@/components/Scalp/scanStatus";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { GrowwLink } from "@/components/ui/growwLink";
import { InfoTip } from "@/components/ui/InfoTip";
import { NewTag } from "@/components/ui/NewTag";
import { TextFilter, matchesText } from "@/components/ui/tableTools";
import { smaApi, type ToolScoreOneWay, type ToolScorePick, type ToolScoreResult, type ToolScoreTool, type ToolScoreView } from "@/lib/smaApi";
import { GuideBar } from "./GuideBar";

/**
 * Tool score (backend tool_score.py): on past days, how many of each picking tool's stocks went one way all day, how
 * many candles were left, and what holding them earned, next to "any stock taken at the same time". Read-only
 * research on saved scans and candles; no order, nothing armed.
 */
const POLL_MS = 2000;
const PAGE = 50;
const SIZES = [1, 3, 5, 10, 15];
const TIMES = ["09:20", "09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00"];
const ALL_TOOLS = "";

type Choice = { minMove: number; maxBack: number; earliest: string; latest: string; topN: number; side: "BOTH" | "UP" | "DOWN"; amount: number; stop: number };
const DEFAULTS: Choice = { minMove: 1.5, maxBack: 33, earliest: "09:20", latest: "15:00", topN: 0, side: "BOTH", amount: 100000, stop: 0 };

const istDay = (d: Date) => d.toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
function lastWeekdays(n: number): [string, string] {
  const out: string[] = [];
  const d = new Date(Date.now() + 5.5 * 3600e3);
  while (out.length < n) {
    d.setUTCDate(d.getUTCDate() - 1);
    if (d.getUTCDay() !== 0 && d.getUTCDay() !== 6) out.push(d.toISOString().slice(0, 10));
  }
  return [out[out.length - 1], out[0]];
}
const dayText = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
const rs = (v: number | null | undefined) => (v == null ? "—" : `${v < 0 ? "−" : ""}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`);
const pc = (v: number | null | undefined, d = 2) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(d)}%`);
const share = (v: number | null | undefined) => (v == null ? "—" : `${Math.round(v)}%`);
const one = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(0));
const tone = (v: number | null | undefined) => (v == null || v === 0 ? "text-slate-300" : v > 0 ? "text-profit" : "text-loss");
const edge = (t: { hit_pct: number | null; fair_pct: number | null }) => (t.hit_pct == null || t.fair_pct == null ? null : t.hit_pct - t.fair_pct);
const VERDICT: Record<ToolScoreTool["verdict"], { label: string; cls: string }> = {
  GOOD: { label: "Worth using", cls: "bg-profit/15 text-profit" },
  FINDS: { label: "Finds them, loses money", cls: "bg-amber-500/15 text-amber-300" },
  LUCK: { label: "No better than chance", cls: "bg-loss/15 text-loss" },
  FEW: { label: "Too few yet", cls: "bg-slate-700/40 text-slate-300" },
  NONE: { label: "Nothing saved", cls: "bg-slate-700/40 text-slate-400" },
};

const TERMS = ["one_way", "tool_right", "tool_chance", "tool_found", "tool_left", "tool_gone", "pnl_after", "square_off"] as const;

export function ToolScore({ armed, onStatus }: { armed: Map<string, string[]>; onStatus?: OnScanStatus }) {
  const [lists, setLists] = useScanLists("sma.toolscore.lists", ["fno"]);
  const [[from, to], setRange] = useState<[string, string]>(() => lastWeekdays(10));
  const [minutes, setMinutes] = useState(5);
  const [news, setNews] = useState(true);
  const [c, setC] = useState<Choice>(DEFAULTS);
  const [view, setView] = useState<ToolScoreView | null>(null);
  const [res, setRes] = useState<ToolScoreResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [help, setHelp] = useState(false);
  const [tool, setTool] = useState(ALL_TOOLS);
  const [day, setDay] = useState("");
  const [query, setQuery] = useState("");
  const [result, setResult] = useState<"ALL" | "HIT" | "MISS">("ALL");
  const [onlyMissed, setOnlyMissed] = useState(false);

  const load = useCallback(async () => {
    try {
      const v = await smaApi.toolScore();
      setView(v);
      onStatus?.({ when: v.finished_at, running: v.status === "RUNNING" });
      return v;
    } catch {
      return null;
    }
  }, [onStatus]);
  useEffect(() => void load(), [load]);
  const running = view?.status === "RUNNING";
  useEffect(() => {
    if (!running) return;
    const id = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(id);
  }, [running, load]);

  // The tables follow the choices: worked out again on the server from what was read, no new read of the days.
  const ready = Boolean(view?.ready);
  const finished = view?.finished_at ?? "";
  useEffect(() => {
    if (!ready) return;
    let live = true;
    const id = setTimeout(() => {
      smaApi
        .toolScoreResult(c, { tool, day, result, symbol: query.trim() })
        .then((r) => {
          if (live) {
            setRes(r);
            setMsg(null);
          }
        })
        .catch((e) => live && setMsg(e instanceof Error ? e.message : String(e)));
    }, 250);
    return () => {
      live = false;
      clearTimeout(id);
    };
  }, [ready, finished, c, tool, day, result, query]);

  const run = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const symbols = await resolveScanSymbols(lists as ScanList[], armed.keys());
      if (!symbols.length) return setMsg("No stocks in the picked lists.");
      setView(await smaApi.toolScoreStart({ symbols: symbols.slice(0, 250), date: from, end_date: to, minutes, news }));
      if (symbols.length > 250) setMsg(`Only the first 250 of ${symbols.length} stocks are read.`);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const stop = () => smaApi.toolScoreStop().then(setView).catch((e) => setMsg(e instanceof Error ? e.message : String(e)));
  const set = (part: Partial<Choice>) => setC((now) => ({ ...now, ...part }));

  type TK = "name" | "per_day" | "hit_pct" | "fair_pct" | "edge" | "found_pct" | "avg_at" | "left" | "gone" | "win_pct" | "avg_pct" | "avg_best" | "avg_worst" | "net" | "green_days";
  const tools = useMemo(() => res?.tools ?? [], [res]);
  const byTool = useSort<ToolScoreTool, TK>(tools, (t, k) => (k === "edge" ? edge(t) : (t[k] as number | string | null)));
  const names = useMemo(() => new Map(tools.map((t) => [t.id, t.name])), [tools]);

  const ones = useMemo(
    () => (res?.one_way_rows ?? []).filter((r) => (!day || r.day === day) && (!onlyMissed || !r.found.length) && (!tool || r.found.some((f) => f.tool === tool)) && matchesText(query, r.symbol)),
    [res, day, onlyMissed, tool, query]
  );
  // The server filters the picks before it cuts the list, so a tool's own picks are never hidden behind the others'.
  const picks = useMemo(() => res?.rows ?? [], [res]);

  const select = "min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100";
  const label = "flex flex-col gap-1 text-xs text-slate-400";
  const td = "px-2 py-1.5 text-right tabular-nums";
  const box = "rounded-lg border border-border bg-surface2/40 p-3";
  const best = tools.filter((t) => ["GOOD", "FINDS", "LUCK"].includes(t.verdict)).sort((a, b) => (edge(b) ?? -99) - (edge(a) ?? -99))[0] ?? tools.find((t) => t.picks > 0);

  return (
    <section className="terminal-dark space-y-4 rounded-xl border border-border bg-surface p-3 shadow-card sm:p-4">
      <div className="max-w-3xl">
        <h2 className="flex flex-wrap items-center gap-2 text-lg font-semibold text-slate-100">
          <Target size={18} className="text-accentSky" aria-hidden /> Tool score <NewTag id="tool-score" />
        </h2>
        <p className="mt-0.5 text-sm text-slate-300">
          Which tool is best at finding the stocks that go one way all day? For each past day this takes the stocks every
          tool picked, looks at what they really did, and shows how many went one way, how many candles were left, and
          the profit or loss. Past days only; nothing is armed or ordered.
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setHelp((v) => !v)}
            aria-expanded={help}
            className="inline-flex min-h-8 items-center gap-1.5 rounded-md bg-accentSky px-2.5 text-xs font-semibold text-on-accent"
          >
            <HelpCircle size={13} aria-hidden /> How to read this page
          </button>
          <GuideBar terms={TERMS} />
        </div>
      </div>
      {help ? <HowToRead best={best} res={res} onClose={() => setHelp(false)} /> : null}

      <div className="flex flex-wrap items-end gap-3">
        <div className={label}>
          Stocks
          <ScanListPicker value={lists as ScanList[]} onChange={setLists} disabled={running} />
        </div>
        <label className={label}>
          From
          <input type="date" value={from} max={istDay(new Date())} onChange={(e) => setRange([e.target.value, to])} className={select} disabled={running} />
        </label>
        <label className={label}>
          To
          <input type="date" value={to} max={istDay(new Date())} onChange={(e) => setRange([from, e.target.value])} className={select} disabled={running} />
        </label>
        <div className="flex gap-1 text-xs text-slate-300">
          {[5, 10, 20, 30].map((n) => (
            <button key={n} type="button" disabled={running} onClick={() => setRange(lastWeekdays(n))} className="min-h-9 rounded-md px-2 ring-1 ring-inset ring-slate-700 hover:bg-white/5">
              Last {n}
            </button>
          ))}
        </div>
        <label className={label}>
          Count candles of
          <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} className={select} disabled={running}>
            {SIZES.map((m) => <option key={m} value={m}>{m} min</option>)}
          </select>
        </label>
        <label className="flex min-h-9 items-center gap-1.5 text-xs text-slate-300">
          <input type="checkbox" checked={news} onChange={(e) => setNews(e.target.checked)} disabled={running} /> Score news too
          <InfoTip label="About news">Reads NSE&apos;s company filings for those days. The first time takes longer; days already read are kept.</InfoTip>
        </label>
        {running ? (
          <button type="button" onClick={stop} className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-rose-600 px-3 text-sm font-semibold text-white">
            <Square size={13} aria-hidden /> Stop
          </button>
        ) : (
          <button type="button" onClick={run} disabled={busy} className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky px-3 text-sm font-semibold text-on-accent disabled:opacity-50">
            {busy ? <Loader2 size={13} className="animate-spin" aria-hidden /> : <Play size={13} aria-hidden />} Score the tools
          </button>
        )}
      </div>
      {running ? (
        <p role="status" className="text-xs text-slate-300">
          <Loader2 size={12} className="mr-1 inline animate-spin" aria-hidden />
          {view?.step || "Starting"} · {view?.done} of {view?.total}
        </p>
      ) : null}
      {msg || (view?.status === "ERROR" && view.error) ? <p role="alert" className="text-sm text-rose-300">{msg || view?.error}</p> : null}
      {view?.status === "STOPPED" ? <p className="text-xs text-amber-300">Stopped.{ready ? " The last finished score is shown below." : ""}</p> : null}
      {!ready && !running ? <p className="text-sm text-slate-400">Nothing scored yet. Pick the days and press Score the tools.</p> : null}

      {res && view ? (
        <>
          <div className={clsx(box, "flex flex-wrap items-end gap-3")}>
            <p className="basis-full text-xs text-slate-300">
              Scored {String(view.params.symbols ?? "")} stocks from {dayText(String(view.params.from ?? ""))} to {dayText(String(view.params.to ?? ""))}. Change these and the numbers follow at once:
            </p>
            <Num label="One way = moved at least" suffix="%" value={c.minMove} min={0.1} max={20} onChange={(v) => set({ minMove: v })} tip="From the 09:15 open to the close. 1.5% is what the One-sided tab uses." />
            <Num label="and gave back at most" suffix="%" value={c.maxBack} min={0} max={100} onChange={(v) => set({ maxBack: v })} tip="The biggest move back on the way, as a share of the whole move. A stock that made 3% and dipped 1% on the way gave back 33%." />
            <label className={label}>
              Picked from
              <select value={c.earliest} onChange={(e) => set({ earliest: e.target.value })} className={select}>{TIMES.map((t) => <option key={t}>{t}</option>)}</select>
            </label>
            <label className={label}>
              Picked by
              <select value={c.latest} onChange={(e) => set({ latest: e.target.value })} className={select}>{TIMES.map((t) => <option key={t}>{t}</option>)}</select>
            </label>
            <label className={label}>
              Way
              <select value={c.side} onChange={(e) => set({ side: e.target.value as Choice["side"] })} className={select}>
                <option value="BOTH">Up and down</option>
                <option value="UP">Up only (buy)</option>
                <option value="DOWN">Down only (sell)</option>
              </select>
            </label>
            <Num label="First picks a day (0 = all)" value={c.topN} min={0} max={100} whole onChange={(v) => set({ topN: v })} tip="Only the first N stocks each tool picked on a day, as if your list had room for N." />
            <Num label="Money a trade" suffix="₹" value={c.amount} min={1000} max={100000000} whole wide onChange={(v) => set({ amount: v })} tip="Full value of each trade. Shares = this ÷ the price." />
            <label className={label}>
              Stop-loss
              <select value={c.stop} onChange={(e) => set({ stop: Number(e.target.value) })} className={select}>
                <option value={0}>None: hold to 15:15</option>
                {view.stops.map((s) => <option key={s} value={s}>{s}% from entry</option>)}
              </select>
            </label>
          </div>

          <ul className="list-disc space-y-0.5 pl-5 text-sm text-slate-100">{res.answer.map((a) => <li key={a}>{a}</li>)}</ul>
          {res.notes.length ? <ul className="space-y-0.5 text-xs text-amber-300">{res.notes.map((n) => <li key={n}>{n}</li>)}</ul> : null}

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
            <Tile label="One-way stocks" value={`${res.one_way}`} sub={`${(res.one_way / Math.max(1, res.days.length)).toFixed(0)} a day on ${res.days.length} days`} tip="Every stock of your list that went one way all day, added up over the days." />
            <Tile label="How common" value={share(res.one_way_pct)} sub={`of ${res.stock_days.toLocaleString("en-IN")} stock-days`} tip="Out of 100 stocks on a day, about this many go one way. A stock-day is one stock on one day." />
            <Tile label="Usual move" value={res.avg_move == null ? "—" : `${res.avg_move.toFixed(1)}%`} sub="open to close" tip="The average move of the one-way stocks, up or down." />
            <Tile label="Candles their way" value={share(res.with_pct)} sub={`of ${one(res.candles)} ${res.minutes}-min candles`} tip="Even on a one-way day many candles go against it. This is why a stop that is too tight throws you out." />
            <Tile label="Found by no tool" value={`${res.nobody}`} sub={`of ${res.one_way}`} tip="One-way stocks that no tool picked with the right side, in the picking times you chose." />
          </div>

          <div>
            <h3 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-slate-100">
              The tools compared
              <InfoTip label="About the comparison">
                Look at &quot;Better than chance&quot; first. Late picks look right by themselves because most of the day is already over, so each tool is compared with any stock taken at the same time. Then look at P&amp;L.
              </InfoTip>
            </h3>
            <div className="mb-2"><ColumnHelp rows={TOOL_COLUMNS} /></div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[1320px] text-xs">
                <thead className="text-slate-400">
                  <tr>
                    <SortTh label="Tool" k="name" {...byTool} text />
                    <th className="px-2 py-1.5 text-left font-medium">Verdict</th>
                    <SortTh label="Picks a day" k="per_day" {...byTool} num title="Average number of different stocks it picked on a day" />
                    <SortTh label="Went one way" k="hit_pct" {...byTool} num title="Of its picks, how many went one way all day in the direction it said" />
                    <SortTh label="Any stock, same time" k="fair_pct" {...byTool} num title="What you would get by taking any stock at the same times, the way it had moved so far" />
                    <SortTh label="Better than chance" k="edge" {...byTool} num title="Went one way minus any stock at the same time, in points. The most honest number here." />
                    <SortTh label="Found of all" k="found_pct" {...byTool} num title="Of all the one-way stocks on the days it ran, how many it found" />
                    <SortTh label="Usual time" k="avg_at" {...byTool} num title="Average time of the pick" />
                    <SortTh label="Candles left" k="left" {...byTool} num title="Whole candles from the pick to 15:15, on average" />
                    <SortTh label="Already moved" k="gone" {...byTool} num title="How far the stock had already gone its way since the open when it was picked" />
                    <SortTh label="In profit" k="win_pct" {...byTool} num title="Picks that ended above zero before charges" />
                    <SortTh label="Average trade" k="avg_pct" {...byTool} num title="Average move from the pick to the exit, its way. Below it, what any stock taken at the same times made by 15:15 without a stop" />
                    <SortTh label="Best on the way" k="avg_best" {...byTool} num title="Average of the best profit each pick showed" />
                    <SortTh label="Worst on the way" k="avg_worst" {...byTool} num title="Average of the deepest loss each pick showed" />
                    <SortTh label="P&L after charges" k="net" {...byTool} num title="All its picks added up, after Groww charges" />
                    <SortTh label="Green days" k="green_days" {...byTool} num title="Days on which its picks together made money after charges" />
                  </tr>
                </thead>
                <tbody>
                  {byTool.sorted.map((t) => {
                    const e = edge(t);
                    return (
                      <tr key={t.id} className={clsx("border-t border-border/60", tool === t.id && "bg-accentSky/10")}>
                        <td className="px-2 py-1.5">
                          <span className="inline-flex items-center gap-1.5">
                            <button type="button" onClick={() => setTool(tool === t.id ? ALL_TOOLS : t.id)} aria-pressed={tool === t.id} className="min-w-44 text-left font-semibold text-slate-100 hover:underline">
                              {t.name}
                            </button>
                            <InfoTip label={`About ${t.name}`}>{t.about} Saved on {t.days_ran} of {res.days.length} days.</InfoTip>
                          </span>
                        </td>
                        <td className="px-2 py-1.5">
                          <span title={t.verdict_text} className={clsx("whitespace-nowrap rounded px-1.5 py-0.5 font-semibold", VERDICT[t.verdict].cls)}>{VERDICT[t.verdict].label}</span>
                        </td>
                        <td className={td}>{t.per_day ?? "—"}</td>
                        <td className={td}>
                          <HitBar hit={t.hit_pct} fair={t.fair_pct} />
                          <span className="font-semibold text-slate-100">{share(t.hit_pct)}</span> <span className="text-slate-400">({t.hits}/{t.picks})</span>
                        </td>
                        <td className={td}>{share(t.fair_pct)}</td>
                        <td className={clsx(td, "font-semibold", tone(e))}>{e == null ? "—" : `${e > 0 ? "+" : ""}${e.toFixed(0)}`}</td>
                        <td className={td}>{share(t.found_pct)} <span className="text-slate-400">({t.found}/{t.one_way})</span></td>
                        <td className={td}>{t.avg_at ?? "—"}</td>
                        <td className={td}>{one(t.left)}</td>
                        <td className={td}>{pc(t.gone, 1)}</td>
                        <td className={td}>{share(t.win_pct)}</td>
                        <td className={clsx(td, tone(t.avg_pct))}>{pc(t.avg_pct)}{t.fair_move != null ? <span className="block text-slate-400">any stock {pc(t.fair_move)}</span> : null}</td>
                        <td className={td}>{pc(t.avg_best)}</td>
                        <td className={td}>{pc(t.avg_worst)}</td>
                        <td className={clsx(td, "font-semibold", tone(t.net))} title={`Before charges ${rs(t.pnl)} · best day ${rs(t.best_day)} · worst day ${rs(t.worst_day)}`}>{t.picks ? rs(t.net) : "—"}</td>
                        <td className={td}>{t.days ? `${t.green_days} of ${t.days}` : "—"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Click a tool to show only its stocks below. 09:30 Morning, Turning, 52-week high and Carry-over do not save their lists, so they cannot be scored.
            </p>
          </div>

          <div className="grid grid-cols-1 items-start gap-3 lg:grid-cols-2">
            <Small title="Do two tools agreeing help?" tip="Stocks picked the same way by one, two or more different tools. Trend quality's own four lines count as one tool, and so do Most active's two. The trade starts when the last of them agreed." head={["Tools agreeing", "Stocks", "Went one way", "Any stock, same time", "Average trade", "P&L after charges"]}
              rows={res.agree.map((a) => [a.tools === 1 ? "1 or more" : `${a.tools} or more`, a.picks, share(a.hit_pct), share(a.fair_pct), pc(a.avg_pct), a.picks ? <span key="n" className={tone(a.net)}>{rs(a.net)}</span> : "—"])} />
            <Small title="Any stock, by the time you take it" tip="Every stock of the list taken at that time, the way it had moved so far. The later it is, the surer the direction, but the less is left to earn." head={["Taken at", "Right about the day", "Average to 15:15"]}
              rows={res.chance.map((t) => [t.at, share(t.hit_pct), <span key="a" className={tone(t.avg_pct)}>{pc(t.avg_pct)}</span>])} />
            {res.sources.length ? (
              <Small title="Armed stocks, by who armed them" tip="Every stock put on a bot's list on these days, by its source. The arm list has no side, so the way the stock had moved so far is used." head={["Armed by", "Stocks", "Went one way", "Any stock, same time", "Average trade", "P&L after charges"]}
                rows={res.sources.map((s) => [s.source, s.picks, share(s.hit_pct), share(s.fair_pct), pc(s.avg_pct), <span key="n" className={tone(s.net)}>{rs(s.net)}</span>])} />
            ) : null}
            <Small title="Day by day" tip="How many stocks went one way each day, and how many of them at least one tool found. Click a day to show only its stocks below." head={["Day", "One way", "Up", "Down", "Found by a tool"]}
              rows={[...res.days].reverse().map((d) => [
                <button key="d" type="button" onClick={() => setDay(day === d.day ? "" : d.day)} aria-pressed={day === d.day} className={clsx("hover:underline", day === d.day ? "font-semibold text-accentSky" : "text-slate-100")}>{dayText(d.day)}</button>,
                `${d.one_way} of ${d.stocks}`, <span key="u" className="text-profit">{d.up}</span>, <span key="w" className="text-loss">{d.down}</span>, `${d.found} (${d.one_way ? Math.round((d.found / d.one_way) * 100) : 0}%)`])} />
          </div>

          <div className="flex flex-wrap items-end gap-3">
            <label className={label}>
              Day
              <select value={day} onChange={(e) => setDay(e.target.value)} className={select}>
                <option value="">All days</option>
                {[...res.days].reverse().map((d) => <option key={d.day} value={d.day}>{dayText(d.day)}</option>)}
              </select>
            </label>
            <label className={label}>
              Tool
              <select value={tool} onChange={(e) => setTool(e.target.value)} className={select}>
                <option value="">All tools</option>
                {tools.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </label>
            <TextFilter value={query} onChange={setQuery} placeholder="Search stock" />
          </div>
          <OneWayTable rows={ones} names={names} onlyMissed={onlyMissed} setOnlyMissed={setOnlyMissed} minutes={res.minutes} />
          <PickTable rows={picks} names={names} result={result} setResult={setResult} total={res.row_count} />
        </>
      ) : null}
    </section>
  );
}

/* ---------- small pieces ---------- */
const TOOL_COLUMNS: [string, string][] = [
  ["Verdict", "The short answer. Worth using = finds more one-way stocks than chance and made money. Finds them, loses money = right stocks, but too late or too bumpy to hold. No better than chance = the list did not help. Too few yet = wait for more days."],
  ["Picks a day", "Average number of different stocks it picked on a day."],
  ["Went one way", "Of its picks, how many went one way all day in the direction it said."],
  ["Any stock, same time", "What you would get by taking any stock at the same times, the way it had moved so far."],
  ["Better than chance", "Went one way minus any stock at the same time, in points. The most honest number here."],
  ["Found of all", "Of all the one-way stocks on the days it ran, how many it found."],
  ["Usual time", "Average time of the pick."],
  ["Candles left", "Whole candles from the pick to 15:15, on average."],
  ["Already moved", "How far the stock had already gone its way since the open when it was picked."],
  ["In profit", "Picks that ended above zero before charges."],
  ["Average trade", "Average move from the pick to the exit, its way. Below it, what any stock taken at the same times made by 15:15 without a stop."],
  ["Best on the way", "Average of the best profit each pick showed."],
  ["Worst on the way", "Average of the deepest loss each pick showed."],
  ["P&L after charges", "All its picks added up, after Groww charges."],
  ["Green days", "Days on which its picks together made money after charges."],
];
const PICK_COLUMNS: [string, string][] = [
  ["Went one way?", "Yes = it went one way all day in the direction the tool said. The other way = it went one way, but against the pick. No = it turned around too much or hardly moved."],
  ["Whole day", "The stock's move from open to close."],
  ["Already moved", "How far it had gone its way since the open when it was picked."],
  ["Candles left", "Whole candles from the pick to 15:15."],
  ["Its way", "How many of those candles went the pick's way."],
  ["Candles to best", "Candles from the pick to its best price."],
  ["Trade", "From the pick to the exit."],
  ["Best", "The best profit this pick showed by 15:15, whatever your stop-loss. Hover it for the time."],
  ["Worst", "The deepest loss it showed by 15:15, whatever your stop-loss."],
  ["P&L after charges", "Profit or loss for your money a trade, after Groww charges."],
];

/** Every column of a table in simple words, behind one ⓘ button. */
function ColumnHelp({ rows }: { rows: [string, string][] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={clsx(open && "basis-full")}>
      <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)} className="inline-flex min-h-8 items-center gap-1.5 rounded-md px-3 text-xs text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5">
        <HelpCircle size={13} aria-hidden /> What each column means
      </button>
      {open ? (
        <dl className="mt-2 grid gap-x-6 gap-y-1.5 rounded-lg border border-border bg-surface2/40 p-3 text-xs md:grid-cols-2">
          {rows.map(([name, text]) => (
            <div key={name}>
              <dt className="inline font-semibold text-slate-100">{name}: </dt>
              <dd className="inline text-slate-300">{text}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </div>
  );
}

function Num({ label, value, onChange, min, max, suffix, tip, whole, wide }: { label: string; value: number; onChange: (v: number) => void; min: number; max: number; suffix?: string; tip: string; whole?: boolean; wide?: boolean }) {
  const [text, setText] = useState(String(value));
  const settle = () => {
    const n = Number(text);
    const v = text.trim() === "" || !Number.isFinite(n) ? value : Math.min(max, Math.max(min, whole ? Math.round(n) : n));
    setText(String(v));
    if (v !== value) onChange(v);
  };
  return (
    <div className="flex flex-col gap-1 text-xs text-slate-400">
      <span className="inline-flex items-center gap-1">{label}{suffix ? ` (${suffix})` : ""} <InfoTip label={`About: ${label}`}>{tip}</InfoTip></span>
      <input
        type="text" inputMode="decimal" aria-label={label} value={text} onChange={(e) => setText(e.target.value)} onBlur={settle}
        onKeyDown={(e) => e.key === "Enter" && settle()}
        className={clsx("min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm tabular-nums text-slate-100", wide ? "w-32" : "w-24")}
      />
    </div>
  );
}

function Tile({ label, value, sub, tip }: { label: string; value: string; sub: string; tip: string }) {
  return (
    <div className="rounded-lg border border-border bg-surface2/40 px-3 py-2">
      <div className="flex items-center gap-1 text-xs text-slate-400">{label} <InfoTip label={`About: ${label}`}>{tip}</InfoTip></div>
      <div className="text-xl font-semibold tabular-nums text-slate-100">{value}</div>
      <div className="text-xs text-slate-400">{sub}</div>
    </div>
  );
}

/** Filled = the tool's picks that went one way; the mark = any stock at the same time. */
function HitBar({ hit, fair }: { hit: number | null; fair: number | null }) {
  if (hit == null) return null;
  return (
    <span aria-hidden className="relative mr-2 inline-block h-2 w-20 rounded-sm bg-slate-700/50 align-middle">
      <span className={clsx("absolute inset-y-0 left-0 rounded-sm", fair != null && hit < fair ? "bg-loss" : "bg-profit")} style={{ width: `${Math.min(100, hit)}%` }} />
      {fair != null ? <span className="absolute -inset-y-0.5 w-0.5 bg-slate-100" style={{ left: `${Math.min(99, fair)}%` }} /> : null}
    </span>
  );
}

function Small({ title, tip, head, rows }: { title: string; tip: string; head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="min-w-0 rounded-lg border border-border bg-surface2/40 p-3">
      <h3 className="mb-1 flex items-center gap-1.5 text-sm font-semibold text-slate-100">{title} <InfoTip label={`About: ${title}`}>{tip}</InfoTip></h3>
      <div className="max-h-80 overflow-auto">
        <table className="w-full text-xs">
          <thead className="text-slate-400"><tr>{head.map((h, i) => <th key={h} className={clsx("px-2 py-1 font-medium", i ? "text-right" : "text-left")}>{h}</th>)}</tr></thead>
          <tbody>{rows.map((r, n) => <tr key={n} className="border-t border-border/60">{r.map((v, i) => <td key={i} className={clsx("px-2 py-1 tabular-nums text-slate-200", i ? "text-right" : "text-left")}>{v}</td>)}</tr>)}</tbody>
        </table>
      </div>
    </div>
  );
}

function download(name: string, head: string[], rows: (string | number | boolean | null)[][]) {
  const cell = (v: string | number | boolean | null) => (typeof v === "string" ? `"${v.replace(/"/g, "'")}"` : String(v ?? ""));
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([[head.join(","), ...rows.map((r) => r.map(cell).join(","))].join("\n")], { type: "text/csv" }));
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
}
const Side = ({ side }: { side: "UP" | "DOWN" }) => <span className={clsx("whitespace-nowrap", side === "UP" ? "text-profit" : "text-loss")}>{side === "UP" ? "Up ↑" : "Down ↓"}</span>;
const More = ({ shown, all, onMore }: { shown: number; all: number; onMore: () => void }) =>
  all > shown ? <button type="button" onClick={onMore} className="mt-2 min-h-8 rounded-md px-3 text-xs text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5">Show more ({shown} of {all})</button> : null;
const csvBtn = "min-h-8 rounded-md px-3 text-xs text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5";
const cellR = "px-2 py-1.5 text-right tabular-nums";

function OneWayTable({ rows, names, onlyMissed, setOnlyMissed, minutes }: { rows: ToolScoreOneWay[]; names: Map<string, string>; onlyMissed: boolean; setOnlyMissed: (v: boolean) => void; minutes: number }) {
  const [shown, setShown] = useState(PAGE);
  type K = "day" | "symbol" | "side" | "move" | "back" | "with" | "range" | "found";
  const s = useSort<ToolScoreOneWay, K>(rows, (r, k) => (k === "move" ? Math.abs(r.move) : k === "found" ? r.found.length : r[k]));
  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center gap-3">
        <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-100">
          Stocks that went one way ({rows.length})
          <InfoTip label="About this list">What really happened each day. &quot;Found by&quot; shows which tools picked the stock with the right side, and when. An empty one was missed by all of them.</InfoTip>
        </h3>
        <label className="flex items-center gap-1.5 text-xs text-slate-300"><input type="checkbox" checked={onlyMissed} onChange={(e) => setOnlyMissed(e.target.checked)} /> Only the ones no tool found</label>
        <button type="button" className={csvBtn} onClick={() => download("one-way-stocks.csv", ["day", "stock", "side", "move_pct", "given_back_pct", "candles", "candles_its_way", "range_pct", "open", "close", "found_by"], s.sorted.map((r) => [r.day, r.symbol, r.side, r.move, r.back, r.candles, r.with, r.range, r.open, r.close, r.found.map((f) => `${names.get(f.tool) ?? f.tool} ${f.at}`).join("; ")]))}>CSV</button>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[820px] text-xs">
          <thead className="text-slate-400">
            <tr>
              <SortTh label="Day" k="day" {...s} text />
              <SortTh label="Stock" k="symbol" {...s} text />
              <SortTh label="Way" k="side" {...s} text />
              <SortTh label="Move" k="move" {...s} num title="From the 09:15 open to the close" />
              <SortTh label="Gave back" k="back" {...s} num title="Biggest move back on the way, as a share of the whole move" />
              <SortTh label="Candles its way" k="with" {...s} num title={`${minutes}-minute candles that went the day's way, of all the day's candles`} />
              <SortTh label="High to low" k="range" {...s} num title="The day's whole range, % of the open" />
              <SortTh label="Found by" k="found" {...s} text />
            </tr>
          </thead>
          <tbody>
            {s.sorted.slice(0, shown).map((r) => (
              <tr key={`${r.day}${r.symbol}`} className="border-t border-border/60">
                <td className="whitespace-nowrap px-2 py-1.5 text-slate-300">{dayText(r.day)}</td>
                <td className="px-2 py-1.5 font-semibold text-slate-100"><GrowwLink symbol={r.symbol} /></td>
                <td className="px-2 py-1.5"><Side side={r.side} /></td>
                <td className={clsx(cellR, tone(r.move))}>{pc(r.move)}</td>
                <td className={cellR}>{share(r.back)}</td>
                <td className={cellR}>{r.with} of {r.candles}</td>
                <td className={cellR}>{r.range.toFixed(1)}%</td>
                <td className="px-2 py-1.5">
                  {r.found.length ? <span className="flex flex-wrap gap-1">{r.found.map((f) => <span key={f.tool} className="rounded bg-slate-700/40 px-1.5 py-0.5 text-slate-200">{names.get(f.tool) ?? f.tool} {f.at}</span>)}</span> : <span className="text-amber-300">No tool</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <More shown={shown} all={rows.length} onMore={() => setShown((n) => n + PAGE * 2)} />
    </div>
  );
}

function PickTable({ rows, names, result, setResult, total }: { rows: ToolScorePick[]; names: Map<string, string>; result: "ALL" | "HIT" | "MISS"; setResult: (v: "ALL" | "HIT" | "MISS") => void; total: number }) {
  const [shown, setShown] = useState(PAGE);
  type K = "day" | "symbol" | "tool" | "at" | "side" | "hit" | "day_move" | "left" | "with" | "to_best" | "gone" | "pct" | "best" | "worst" | "net";
  const s = useSort<ToolScorePick, K>(rows, (r, k) => (k === "hit" ? Number(r.hit) : k === "tool" ? names.get(r.tool) ?? r.tool : k === "with" ? (r.left ? r.with / r.left : 0) : r[k]));
  return (
    <div>
      <div className="mb-1 flex flex-wrap items-center gap-3">
        <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-100">
          Every pick ({total})
          <InfoTip label="About this list">One line for each stock a tool picked on a day. The trade starts in the first minute the pick could be used and ends at 15:15, or at your stop-loss.</InfoTip>
        </h3>
        <select aria-label="Which picks" value={result} onChange={(e) => setResult(e.target.value as "ALL" | "HIT" | "MISS")} className="min-h-8 rounded-md border border-slate-700 bg-surface2 px-2 text-xs text-slate-100">
          <option value="ALL">All picks</option>
          <option value="HIT">Went one way</option>
          <option value="MISS">Did not</option>
        </select>
        <button type="button" className={csvBtn} onClick={() => download("tool-picks.csv", ["day", "stock", "tool", "picked_at", "side", "why", "went_one_way", "day_move_pct", "already_moved_pct", "candles_left", "candles_its_way", "candles_to_best", "entry", "trade_pct", "stopped", "best_pct", "worst_pct", "qty", "pnl_before_charges", "pnl_after_charges"], s.sorted.map((r) => [r.day, r.symbol, names.get(r.tool) ?? r.tool, r.at, r.side, r.why, r.hit, r.day_move, r.gone, r.left, r.with, r.to_best, r.entry, r.pct, r.stopped, r.best, r.worst, r.qty, r.pnl, r.net]))}>CSV</button>
        {total > rows.length ? <span className="text-xs text-amber-300">The newest {rows.length} are listed. Choose a tool or a day to see the rest; all of them are counted above.</span> : null}
        <ColumnHelp rows={PICK_COLUMNS} />
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[1180px] text-xs">
          <thead className="text-slate-400">
            <tr>
              <SortTh label="Day" k="day" {...s} text />
              <SortTh label="Stock" k="symbol" {...s} text />
              <SortTh label="Tool" k="tool" {...s} text />
              <SortTh label="Picked at" k="at" {...s} num />
              <SortTh label="Way" k="side" {...s} text />
              <SortTh label="Went one way?" k="hit" {...s} text />
              <SortTh label="Whole day" k="day_move" {...s} num title="The stock's move from open to close" />
              <SortTh label="Already moved" k="gone" {...s} num title="How far it had gone its way since the open when it was picked" />
              <SortTh label="Candles left" k="left" {...s} num title="Whole candles from the pick to 15:15" />
              <SortTh label="Its way" k="with" {...s} num title="How many of those candles went the pick's way" />
              <SortTh label="Candles to best" k="to_best" {...s} num title="Candles from the pick to its best price" />
              <SortTh label="Trade" k="pct" {...s} num title="From the pick to the exit" />
              <SortTh label="Best" k="best" {...s} num />
              <SortTh label="Worst" k="worst" {...s} num />
              <SortTh label="P&L after charges" k="net" {...s} num />
            </tr>
          </thead>
          <tbody>
            {s.sorted.slice(0, shown).map((r) => (
              <tr key={`${r.day}${r.symbol}${r.tool}`} className="border-t border-border/60">
                <td className="whitespace-nowrap px-2 py-1.5 text-slate-300">{dayText(r.day)}</td>
                <td className="px-2 py-1.5 font-semibold text-slate-100"><GrowwLink symbol={r.symbol} /></td>
                <td className="px-2 py-1.5 text-slate-200" title={r.why}>{names.get(r.tool) ?? r.tool}{r.source ? <span className="text-slate-400"> · {r.source}</span> : null}</td>
                <td className={cellR}>{r.at}</td>
                <td className="px-2 py-1.5"><Side side={r.side} /></td>
                <td className="px-2 py-1.5">{r.hit ? <span className="font-semibold text-profit">Yes</span> : r.against ? <span className="text-loss">The other way</span> : <span className="text-slate-400">No</span>}</td>
                <td className={cellR}>{pc(r.day_move)}</td>
                <td className={cellR}>{pc(r.gone, 1)}</td>
                <td className={cellR}>{r.left}</td>
                <td className={cellR}>{r.with}</td>
                <td className={cellR}>{r.to_best}</td>
                <td className={clsx(cellR, tone(r.pct))}>{pc(r.pct)}{r.stopped ? <span className="text-slate-400"> stop</span> : null}</td>
                <td className={cellR} title={`at ${r.best_at}`}>{pc(r.best)}</td>
                <td className={cellR}>{pc(r.worst)}</td>
                <td className={clsx(cellR, "font-semibold", tone(r.net))}>{rs(r.net)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <More shown={shown} all={rows.length} onMore={() => setShown((n) => n + PAGE * 2)} />
    </div>
  );
}

/* ---------- "How to read this page" ---------- */
function HowToRead({ best, res, onClose }: { best?: ToolScoreTool; res: ToolScoreResult | null; onClose: () => void }) {
  const e = best ? edge(best) : null;
  const step = "text-sm leading-relaxed text-slate-200";
  return (
    <div className="max-w-3xl rounded-lg border border-accentSky/50 bg-accentSky/[0.06] p-4">
      <div className="flex items-start justify-between gap-3">
        <h3 className="text-base font-semibold text-slate-100">How to read this page</h3>
        <button type="button" onClick={onClose} aria-label="Close how to read this page" className="rounded p-1 text-slate-300 hover:bg-white/10"><X size={16} aria-hidden /></button>
      </div>
      <p className={clsx(step, "mt-1")}>
        A <b>one-way stock</b> keeps going up, or keeps going down, from morning to close without turning back far. If a
        tool finds these early, there is time to hold them. This page checks which tool really does.
      </p>
      <ol className={clsx(step, "mt-2 list-decimal space-y-1.5 pl-5")}>
        <li><b>Press Score the tools.</b> It reads the days you picked. The first time takes a few minutes.</li>
        <li><b>Look at &quot;Better than chance&quot; first.</b> +10 means: out of 100 picks, 10 more went one way than if you had taken any stock at the same time. Near 0 or below means the tool did not help.</li>
        <li><b>Then look at &quot;P&amp;L after charges&quot;.</b> A tool can find the right stocks but too late, after most of the move is over. &quot;Already moved&quot; shows how late it was, and &quot;Candles left&quot; how much of the day remained.</li>
        <li><b>Check the number of picks.</b> Under 30 picks or 5 days it says &quot;Too few yet&quot;. Do not trust it until there are more.</li>
        <li><b>Try a stop-loss, and an earlier &quot;Picked by&quot; time.</b> The numbers change at once, so you can see what helps.</li>
        <li><b>Open &quot;Only the ones no tool found&quot;</b> to see the good stocks you are missing today.</li>
      </ol>
      {best && res && e != null ? (
        <p className={clsx(step, "mt-3 rounded-md bg-surface2/60 p-3")}>
          <b>Your own numbers as an example.</b> {best.name} picked {best.picks} stocks. {best.hits} of them ({share(best.hit_pct)})
          went one way all day. Any stock taken at the same times gave {share(best.fair_pct)}, so this tool is {Math.abs(e).toFixed(0)} {e >= 0 ? "better" : "worse"} in
          every 100. It usually picked at {best.avg_at}, with about {one(best.left)} candles of {res.minutes} minutes left, and holding
          every pick {best.net >= 0 ? "made" : "lost"} {rs(Math.abs(best.net))} after charges.
        </p>
      ) : null}
      <p className={clsx(step, "mt-3")}>
        <b>Remember:</b> these are past days. A tool that did well on 30 days can still do badly next week. Try it with a
        practice (PAPER) bot before real money. Press the small ⓘ next to a heading, or &quot;What each column means&quot; above a table, to have any number explained.
      </p>
    </div>
  );
}
