"use client";

/**
 * News backtest (backend news_events.py + news_picks.py): read past news with the minute it came out, tag it (High
 * positive, Medium negative, ...), and let a bot trade the ticked kinds on those days. Practice money only: nothing is
 * armed and no order is sent. The result, per tag and per headline, is on the run in the terminal's Backtests tab.
 */
import clsx from "clsx";
import { FlaskConical, Loader2, Search, Square } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ResumePickRuns } from "@/components/Scalp/ResumePickRuns";
import { ScanListPicker, resolveScanSymbols, useScanLists, type ScanList } from "@/components/Scalp/ScanLists";
import WithArmedTick from "@/components/Scalp/WithArmedTick";
import DayCapTick from "@/components/Terminal/DayCapTick";
import { NEWS_TAGS, NewsHeadline, NewsTagBadge, newsClock } from "@/components/Terminal/NewsRun";
import PriceBasisPick from "@/components/Terminal/PriceBasisPick";
import { NewTag } from "@/components/ui/NewTag";
import type { NewsWatchList } from "@/lib/api";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { DAY_CLOSE, UNTIL_TIMES } from "@/lib/pickWindow";
import { priceBasis } from "@/lib/priceBasis";
import { smaApi, type NewsPickBody, type NewsReadView, type NewsTagCode } from "@/lib/smaApi";
import { lastClosedWeekdays } from "@/lib/tradingDays";

const card = "terminal-dark rounded-xl border border-white/10 p-4";
const input = "min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100";
const label = "flex flex-col gap-1 text-xs text-slate-400";
const DAY_CHOICES = [1, 5, 10, 20, 30];
const LAST_TIMES = ["10:00", "11:00", "12:00", "13:00", "14:00", "14:30", "14:45", "15:00"];
const DELAYS = [0, 1, 2, 3, 5, 10, 15, 30];
const HOLDS = [0, 5, 10, 15, 30, 45, 60, 90, 120, 180];
const SHOWN = 100;

type Trade = Pick<NewsPickBody, "enter" | "overnight" | "session" | "last" | "delay" | "hold_min" | "only" | "max_move" | "max_against" | "top_n" | "qty" | "price_min" | "price_max" | "bot" | "play_handoffs" | "day_cap"> & {
  tags: NewsTagCode[];
  until: string;
  with_armed: boolean;
};
const START: Trade = {
  tags: ["HIGH_POSITIVE", "HIGH_NEGATIVE", "MEDIUM_POSITIVE", "MEDIUM_NEGATIVE"],
  enter: "WITH", overnight: true, session: true, last: "14:45", delay: 1, hold_min: 0, only: true, max_move: 0, max_against: 0,
  top_n: 10, qty: 0, price_min: 0, price_max: 0, until: DAY_CLOSE, bot: 1, play_handoffs: false, day_cap: true, with_armed: false,
};

function typedSymbols(text: string): string[] {
  return Array.from(new Set(text.split(/[\s,;]+/).map((s) => s.trim().toUpperCase()).filter(Boolean)));
}

function Tick({ on, onChange, children, title }: { on: boolean; onChange: (v: boolean) => void; children: React.ReactNode; title?: string }) {
  return (
    <label className="flex min-h-9 items-center gap-1.5 text-xs text-slate-200" title={title}>
      <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked)} className="accent-sky-500" />
      <span>{children}</span>
    </label>
  );
}

function Num({ text, value, max, step = 1, onChange, title, width = "w-24" }: { text: string; value: number; max: number; step?: number; onChange: (v: number) => void; title?: string; width?: string }) {
  return (
    <label className={label} title={title}>
      {text}
      <input
        type="number"
        min={0}
        max={max}
        step={step}
        value={value}
        onChange={(e) => {
          const v = Math.max(0, Math.min(max, Number(e.target.value) || 0));
          onChange(step >= 1 ? Math.floor(v) : v);
        }}
        className={clsx(input, width)}
      />
    </label>
  );
}

export function NewsBacktest({ lists, armed }: { lists: NewsWatchList[]; armed: string[] }) {
  const init = lastClosedWeekdays(10);
  const [from, setFrom] = useState(init[0]);
  const [to, setTo] = useState(init[init.length - 1]);
  const [useList, setUseList] = useState(true);
  const [scan, setScan] = useScanLists("news.backtest.lists", ["fno"] as ScanList[]);
  const [typed, setTyped] = useState("");
  const [google, setGoogle] = useState(false);
  const [t, setT] = useState<Trade>(START);
  const [view, setView] = useState<NewsReadView | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string; lines?: string[] } | null>(null);
  const [more, setMore] = useState(false);
  const alive = useRef(true);
  const set = <K extends keyof Trade>(key: K, value: Trade[K]) => setT((cur) => ({ ...cur, [key]: value }));

  /** Follow the read until it ends. */
  const follow = useCallback(async (): Promise<NewsReadView | null> => {
    let misses = 0;
    while (alive.current) {
      try {
        const v = await smaApi.newsBacktest();
        misses = 0;
        if (!alive.current) return null;
        setView(v);
        if (v.status !== "READING") return v;
      } catch (e) {
        if (++misses >= 5) throw e;
      }
      await new Promise((done) => setTimeout(done, 1200));
    }
    return null;
  }, []);

  // A read still going (or the last one) shows again when the page is opened.
  useEffect(() => {
    alive.current = true;
    smaApi
      .newsBacktest()
      .then((v) => {
        if (!alive.current || v.status === "IDLE") return;
        setView(v);
        if (v.status === "READING") void follow().catch(() => undefined);
      })
      .catch(() => undefined);
    return () => {
      alive.current = false;
    };
  }, [follow]);

  const lastDays = (n: number) => {
    const r = lastClosedWeekdays(n);
    setFrom(r[0]);
    setTo(r[r.length - 1]);
  };

  const stocks = async (): Promise<string[]> => {
    const own = typedSymbols(typed);
    const fromLists = useList ? await resolveScanSymbols(scan, armed) : [];
    const names = Array.from(new Set([...own, ...fromLists]));
    if (!names.length) throw new Error("Pick the stocks: tick a list or type names.");
    return names;
  };

  /** Read the news of the chosen days and stocks; null when it did not finish. */
  const readNews = async (universe: string[]): Promise<NewsReadView | null> => {
    if (!from || !to || from > to) throw new Error("Pick a From date on or before the To date.");
    setMore(false);
    setView(await smaApi.newsBacktestRead({ date: from, end_date: to, universe, google }));
    const v = await follow();
    if (!v) return null;
    if (v.status === "ERROR") throw new Error(v.error ?? "The news could not be read.");
    if (v.status === "STOPPED") return null;
    return v;
  };

  const showNews = async () => {
    setBusy(true);
    setNote(null);
    try {
      await readNews(await stocks());
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "The news could not be read" });
    } finally {
      setBusy(false);
    }
  };

  const run = async () => {
    setBusy(true);
    setNote(null);
    try {
      if (!t.tags.length) throw new Error("Tick at least one kind of news.");
      if (!t.overnight && !t.session) throw new Error("Tick news before the open, news during the day, or both.");
      const universe = await stocks();
      const v = await readNews(universe);
      if (!v) return;
      const failed = Object.keys(v.failed ?? {}).sort();
      if (failed.length) {
        throw new Error(
          `The backtest was not started: NSE did not give its filings for ${failed.length} day(s) (${failed.slice(0, 4).join(", ")}). Press Run again in a few minutes; the days already read are kept.`,
        );
      }
      if (!t.tags.some((x) => (v.counts?.[x] ?? 0) > 0)) throw new Error("There is no news of the ticked kinds in those days for those stocks. Tick more kinds, or pick more days or stocks.");
      const { until, ...rest } = t;
      const body: NewsPickBody = { date: from, end_date: to, universe, google, ...rest, until: until === DAY_CLOSE ? null : until, price_basis: priceBasis() };
      const g = await gateBacktest(t.bot, { label: `News backtest, ${from} → ${to}`, queue: { path: "/api/replay/news", payload: body } });
      if (g !== "go") {
        setNote({ ok: g === "queued", text: gateNote(g, t.bot) ?? "" });
        return;
      }
      const got = await smaApi.replayNews(body);
      setNote({
        ok: true,
        text: `Started on Bot ${t.bot}: ${from} → ${to}, news on ${got.stocks_with_news ?? 0} stock(s). Open the run in the Backtests tab to see which kind of news made money.`,
        lines: got.notes,
      });
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start the backtest" });
    } finally {
      setBusy(false);
    }
  };

  const reading = view?.status === "READING";
  const items = useMemo(() => (view?.items ?? []).filter((i) => t.tags.includes(i.tag)), [view, t.tags]);
  const failedDays = Object.keys(view?.failed ?? {}).sort();
  const filings = Object.values(view?.days ?? {}).reduce((a, d) => a + d.filings, 0);
  const progress = view?.total ? Math.min(100, Math.round(((view.done ?? 0) / view.total) * 100)) : 0;
  const wait = t.enter === "WAIT";

  return (
    <div className="space-y-4">
      <section className={card} aria-label="News backtest">
        <h2 className="text-base font-semibold text-slate-100">
          News backtest <NewTag id="news-backtest" />
        </h2>
        <p className="mt-1 max-w-3xl text-xs text-slate-400">
          Which news is worth trading? This reads the news of past days with the minute it came out, gives each headline a tag
          (High positive, Medium negative…), and lets a bot trade the kinds you tick. A headline is never traded before it was
          out. Good news is bought and bad news is sold short. Practice money only: nothing is armed and no order is sent.
        </p>
        <div className="mt-3">
          <ResumePickRuns kinds={["NEWS"]} label="News" />
        </div>

        <h3 className="mt-2 text-sm font-semibold text-slate-200">1. Days and stocks</h3>
        <div className="mt-2 flex flex-wrap items-end gap-3">
          <label className={label}>
            From
            <input type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} className={input} />
          </label>
          <label className={label}>
            To
            <input type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} className={input} />
          </label>
          <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Quick days">
            {DAY_CHOICES.map((d) => (
              <button key={d} type="button" onClick={() => lastDays(d)} className="min-h-9 rounded-md px-2 text-xs text-slate-300 ring-1 ring-inset ring-white/15 hover:bg-white/5">
                Last {d}
              </button>
            ))}
          </div>
        </div>
        <div className="mt-2 flex flex-wrap items-end gap-3">
          <Tick on={useList} onChange={setUseList}>
            Use a list
          </Tick>
          {useList ? <ScanListPicker value={scan} onChange={setScan} disabled={busy} /> : null}
          <label className={clsx(label, "min-w-[220px] flex-1")}>
            {useList ? "And these stocks" : "These stocks"} (names, with commas or spaces)
            <input value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="SBIN, INFY, TATASTEEL" className={input} />
          </label>
          {lists.length ? (
            <label className={label}>
              Add a watch list
              <select
                value=""
                onChange={(e) => {
                  const l = lists.find((x) => String(x.id) === e.target.value);
                  if (l) setTyped((cur) => Array.from(new Set([...typedSymbols(cur), ...l.symbols])).join(", "));
                }}
                className={input}
              >
                <option value="">Choose…</option>
                {lists.map((l) => (
                  <option key={l.id} value={l.id}>
                    {l.name} ({l.symbols.length})
                  </option>
                ))}
              </select>
            </label>
          ) : null}
        </div>
        <Tick on={google} onChange={setGoogle} title="One request per stock and week, at most 250 in one read. Best with a short list of stocks.">
          Also read newspaper headlines (Google News). Slower: pick up to about 50 stocks. Without it, only the companies&apos; own NSE filings are read.
        </Tick>

        <h3 className="mt-4 text-sm font-semibold text-slate-200">2. Which news</h3>
        <fieldset className="mt-2 flex flex-wrap gap-2">
          <legend className="sr-only">Tags to trade</legend>
          {NEWS_TAGS.map((x) => {
            const on = t.tags.includes(x.code);
            const good = x.code.endsWith("POSITIVE");
            const n = view?.status === "DONE" ? view.counts?.[x.code] : undefined;
            return (
              <label
                key={x.code}
                className={clsx(
                  "flex min-h-9 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-xs font-semibold ring-1 ring-inset",
                  on ? (good ? "bg-emerald-500/10 text-emerald-300 ring-emerald-400/50" : "bg-rose-500/10 text-rose-300 ring-rose-400/50") : "text-slate-400 ring-white/15",
                )}
              >
                <input
                  type="checkbox"
                  checked={on}
                  onChange={() => set("tags", on ? t.tags.filter((c) => c !== x.code) : NEWS_TAGS.map((y) => y.code).filter((c) => c === x.code || t.tags.includes(c)))}
                  className={good ? "accent-emerald-500" : "accent-rose-500"}
                />
                {x.label}
                {n != null ? <span className="font-mono font-normal">{n}</span> : null}
              </label>
            );
          })}
        </fieldset>
        <div className="mt-2 flex flex-wrap items-end gap-x-4 gap-y-1">
          <Tick on={t.overnight} onChange={(v) => set("overnight", v)} title="Out after the last session closed (evenings, weekends, holidays) and up to 09:20. Traded at 09:20, the first minute the bots order.">
            News before the open (traded at 09:20)
          </Tick>
          <Tick on={t.session} onChange={(v) => set("session", v)}>
            News during the day
          </Tick>
          {t.session ? (
            <label className={label}>
              up to
              <select value={t.last} onChange={(e) => set("last", e.target.value)} className={input}>
                {LAST_TIMES.map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
          ) : null}
        </div>

        <h3 className="mt-4 text-sm font-semibold text-slate-200">3. How to trade it</h3>
        <div className="mt-2 flex flex-wrap items-end gap-3">
          <label className={label}>
            Entry
            <select value={t.enter} onChange={(e) => set("enter", e.target.value as Trade["enter"])} className={input}>
              <option value="WITH">With the news: good → buy, bad → sell</option>
              <option value="AGAINST">Against the news: good → sell, bad → buy</option>
              <option value="WAIT">Only arm it; the bot waits for its own signal</option>
            </select>
          </label>
          <label className={label} title="Counted from the next whole minute after the news. The live bot looks for news once a minute, so 1 is close to real life.">
            Order after
            <select value={t.delay} onChange={(e) => set("delay", Number(e.target.value))} className={input}>
              {DELAYS.map((d) => (
                <option key={d} value={d}>
                  {d === 0 ? "the next minute" : `${d} min`}
                </option>
              ))}
            </select>
          </label>
          {!wait ? (
            <label className={label} title="The bot's own stop, target and exits can close it sooner.">
              Close after
              <select value={t.hold_min} onChange={(e) => set("hold_min", Number(e.target.value))} className={input}>
                {HOLDS.map((h) => (
                  <option key={h} value={h}>
                    {h === 0 ? "the bot's own exits" : `${h} min`}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <label className={label}>
            Trade until
            <select value={t.until} onChange={(e) => set("until", e.target.value)} className={input}>
              {UNTIL_TIMES.map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>
          <Num text="Stocks a day at most" value={t.top_n} max={50} onChange={(v) => set("top_n", Math.max(1, v))} title="In the order the news came out" />
          <Num text="Qty each (0 = bot's own)" value={t.qty} max={1_000_000} onChange={(v) => set("qty", v)} width="w-28" />
          <Num text="Skip if already moved % (0 = off)" value={t.max_move} max={50} step={0.1} onChange={(v) => set("max_move", v)} title="Leave out a stock whose price already moved more than this the news' way before it could be traded" width="w-32" />
          <Num text="Price from ₹ (0 = any)" value={t.price_min} max={1_000_000} onChange={(v) => set("price_min", v)} width="w-28" />
          <Num text="Price to ₹ (0 = any)" value={t.price_max} max={1_000_000} onChange={(v) => set("price_max", v)} width="w-28" />
        </div>
        <div className="mt-2 flex flex-wrap items-end gap-x-4 gap-y-1">
          <label className={label}>
            Trade it on
            <select value={t.bot} onChange={(e) => set("bot", Number(e.target.value))} className={input}>
              {[1, 2, 3, 4].map((b) => (
                <option key={b} value={b}>
                  Bot {b}&apos;s settings
                </option>
              ))}
            </select>
          </label>
          {!wait ? (
            <Tick on={t.only} onChange={(v) => set("only", v)} title="The bot's own signals can still close a trade, but only the news opens one, so the result is the news' own.">
              Only the news opens trades
            </Tick>
          ) : null}
          {!wait ? (
            <div className="flex flex-wrap items-center gap-1.5">
              <Tick
                on={t.max_against > 0}
                onChange={(v) => set("max_against", v ? 0.3 : 0)}
                title="Compares the price just before the order with the price 15 minutes earlier (at the open: with yesterday's close). A buy is skipped when the price fell by this much, a sell when it rose by this much."
              >
                Skip if the price is going the other way
              </Tick>
              {t.max_against > 0 ? (
                <label className="flex items-center gap-1.5 text-xs text-slate-400">
                  by
                  <input
                    type="number"
                    min={0.05}
                    max={50}
                    step={0.05}
                    defaultValue={t.max_against}
                    onChange={(e) => {
                      const v = Number(e.target.value);
                      if (v > 0) set("max_against", Math.min(50, v));
                    }}
                    onBlur={(e) => {
                      e.target.value = String(t.max_against);
                    }}
                    aria-label="Skip when the price went the other way by at least this %"
                    className={clsx(input, "w-20")}
                  />
                  % or more in 15 minutes
                </label>
              ) : null}
              <NewTag id="news-skip-against" />
            </div>
          ) : null}
          <Tick on={t.play_handoffs} onChange={(v) => set("play_handoffs", v)}>
            Play hand-offs (Bot 2 / Bot 3)
          </Tick>
          <WithArmedTick bot={t.bot} on={t.with_armed} onChange={(v) => set("with_armed", v)} />
          <DayCapTick on={t.day_cap} onChange={(v) => set("day_cap", v)} />
          <PriceBasisPick />
        </div>
        <p className="mt-2 max-w-3xl text-xs text-slate-400">
          A stock is traded on its first ticked headline of the day, once a day. The order skips the bot&apos;s entry checks, like
          the live news entries; the stop, target, exits, trade limits and square-off are the bot&apos;s own. Tags come from the
          app&apos;s word rules, not from AI.
        </p>

        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={busy || reading}
            onClick={() => void run()}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-sky-600 px-4 text-sm font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
          >
            {busy ? <Loader2 size={14} aria-hidden className="animate-spin" /> : <FlaskConical size={14} aria-hidden />} Run the backtest
          </button>
          <button
            type="button"
            disabled={busy || reading}
            onClick={() => void showNews()}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-sm text-slate-200 ring-1 ring-inset ring-white/20 hover:bg-white/5 disabled:opacity-50"
          >
            <Search size={14} aria-hidden /> Show the news first
          </button>
          {reading ? (
            <button
              type="button"
              onClick={() => void smaApi.newsBacktestStop().catch(() => undefined)}
              className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-sm text-rose-300 ring-1 ring-inset ring-rose-400/40 hover:bg-rose-500/10"
            >
              <Square size={12} aria-hidden /> Stop
            </button>
          ) : null}
        </div>
        {reading ? (
          <div className="mt-3 max-w-xl" role="status">
            <div className="h-1.5 overflow-hidden rounded bg-white/10">
              <div className="h-full bg-sky-500 transition-[width]" style={{ width: `${progress}%` }} />
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Reading the news: {view?.step} ({view?.done ?? 0} of {view?.total ?? 0}). Days read once are kept, so the next run is faster.
            </p>
          </div>
        ) : null}
        {note ? (
          <div role="status" className={clsx("mt-3 text-sm", note.ok ? "text-sky-300" : "text-amber-300")}>
            <p>
              {note.text}{" "}
              {note.ok ? (
                <Link href={t.bot === 1 ? "/terminal/" : `/terminal/?desk=bot${t.bot}`} className="font-semibold underline underline-offset-2">
                  Open Bot {t.bot} →
                </Link>
              ) : null}
            </p>
            {note.lines?.map((l) => (
              <p key={l} className="mt-1 text-xs text-slate-400">
                {l}
              </p>
            ))}
          </div>
        ) : null}
      </section>

      {view?.status === "DONE" ? (
        <section className={card} aria-label="News found">
          <h3 className="text-sm font-semibold text-slate-100">
            News found, {view.start} to {view.end}
          </h3>
          <p className="mt-1 text-xs text-slate-400">
            {filings.toLocaleString("en-IN")} NSE filings were read for the whole market.{" "}
            {Object.values(view.days ?? {}).reduce((a, d) => a + d.yours, 0).toLocaleString("en-IN")} items were about your {view.stocks} stocks;{" "}
            {(view.counts?.NEUTRAL ?? 0).toLocaleString("en-IN")} of those have no clear direction and are never traded. The reading starts five days
            early, so weekend news counts on the first morning.
          </p>
          {failedDays.length ? (
            <p className="mt-2 text-xs text-amber-300">
              NSE did not answer for {failedDays.length} day(s): {failedDays.slice(0, 6).join(", ")} ({view.failed?.[failedDays[0]]}). Try again in a few minutes; a backtest does not start while a
              day is missing.
            </p>
          ) : null}
          {view.notes?.map((n) => (
            <p key={n} className="mt-1 text-xs text-amber-200">
              {n}
            </p>
          ))}
          {items.length ? (
            <div className="mt-2 overflow-x-auto">
              <table className="w-full min-w-[760px] text-left text-xs" data-table-id="news-backtest-found">
                <thead className="uppercase tracking-wider text-slate-400">
                  <tr className="[&_th]:px-2 [&_th]:py-1.5 [&_th]:font-medium">
                    <th>News out</th>
                    <th>Stock</th>
                    <th>Tag</th>
                    <th>Headline</th>
                    <th>Words that gave the tag</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/5">
                  {items.slice(0, more ? undefined : SHOWN).map((i, n) => (
                    <tr key={`${i.symbol}${i.at}${n}`} className="align-top [&_td]:px-2 [&_td]:py-1.5">
                      <td className="whitespace-nowrap font-mono text-slate-300">{newsClock(i.at)}</td>
                      <td className="font-mono font-semibold text-amber-300">{i.symbol}</td>
                      <td className="whitespace-nowrap">
                        <NewsTagBadge tag={i.tag} />
                      </td>
                      <td className="max-w-xl">
                        <NewsHeadline title={i.detail ? (i.detail.length > 220 ? `${i.detail.slice(0, 220)}…` : i.detail) : i.title} url={i.url} />
                        <span className="block text-slate-400">
                          {i.source}
                          {i.detail ? ` · ${i.title}` : ""}
                        </span>
                      </td>
                      <td className="max-w-[220px] text-slate-400">{i.words}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {items.length > SHOWN && !more ? (
                <button type="button" onClick={() => setMore(true)} className="mt-2 min-h-9 rounded-md px-3 text-xs text-slate-200 ring-1 ring-inset ring-white/20 hover:bg-white/5">
                  Show all {items.length}
                </button>
              ) : null}
              {view.more ? <p className="mt-1 text-xs text-slate-400">{view.more} older headlines are not listed here; the backtest still trades them.</p> : null}
            </div>
          ) : (
            <p className="mt-2 text-sm text-slate-400">No news of the ticked kinds.</p>
          )}
        </section>
      ) : null}
    </div>
  );
}
