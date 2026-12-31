"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import Link from "next/link";
import { Download, FlaskConical, History, Loader2 } from "lucide-react";
import {
  DAY_PICK_PATH, smaApi,
  type DayPickBody, type OneWayPickFields, type PickHistoryKind, type PickHistoryRow, type PickHistoryView, type TurnPickFields,
} from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { PICK_TIMES } from "@/lib/pickWindow";
import { priceBasis } from "@/lib/priceBasis";
import { lastClosedWeekdays } from "@/lib/tradingDays";
import { ResumePickRuns } from "@/components/Scalp/ResumePickRuns";
import { ScanListPicker, resolveScanSymbols, type ScanList } from "@/components/Scalp/ScanLists";
import { StopScan } from "@/components/Scalp/StopScan";
import { TickBar, TickCell, TickHead, useTicks } from "@/components/Scalp/TickArm";
import WithArmedTick from "@/components/Scalp/WithArmedTick";
import DayCapTick from "@/components/Terminal/DayCapTick";
import PriceBasisPick from "@/components/Terminal/PriceBasisPick";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { GrowwLink } from "@/components/ui/growwLink";
import { NewTag } from "@/components/ui/NewTag";
import { Pager, usePaged } from "@/components/ui/pagination";
import { FilterRow, SelectFilter, TextFilter, matchesText } from "@/components/ui/tableTools";
import { ArmCell, csv, pct, tone } from "./oneSidedParts";

const POLL_MS = 2_000;
const BOTS = [1, 2, 3, 4];
const DAY_CHOICES = [1, 5, 10, 15, 20, 30];
const STEPS = [5, 10, 15, 30, 60] as const;
const TIMES = PICK_TIMES.filter((t) => t <= "15:00");
const BOX = "min-h-9 max-w-full rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100";
const FIELD = "flex min-w-0 max-w-full flex-col gap-1";

type Way = "ALL" | "LONG" | "SHORT";
type SortKey = "day" | "at" | "symbol" | "way" | "price" | "m30" | "m60" | "close" | "best" | "worst" | "mark" | "fact";

const TEXT = {
  turn: {
    title: "Past days: which stocks turned, and what happened next",
    up: "Turning up ↑",
    down: "Turning down ↓",
    saved: "My saved Turning scans",
    fact: "V · cross in",
    factTitle: "How sharp the V on the average was, and the minutes to the cross that the scan expected then",
    mark: "Crossed at",
    markTitle: "When the two averages crossed the way it was turning, later that day",
    with: "Enter at once, the way it is turning",
    against: "Enter at once, against the turn (with the old trend)",
    first: "09:45",
    tag: "turning-history",
  },
  oneway: {
    title: "Could you have caught them? The list as it stood during those days",
    up: "Going up ↑",
    down: "Going down ↓",
    saved: "My saved Most active scans",
    fact: "Move then · given back",
    factTitle: "The move since the open when it was found, and how much of it had been given back",
    mark: "Lost half",
    markTitle: "When half of the move since the open was gone again, later that day",
    with: "Enter at once, the way it is going",
    against: "Enter at once, the other way (a bet that it turns back)",
    first: "10:00",
    tag: "one-way-history",
  },
} as const;

type Props = {
  kind: PickHistoryKind;
  /** The rule itself, from the tab's own choices above. */
  fields: TurnPickFields | OneWayPickFields;
  /** Those choices in plain words, so it is clear what will be read. */
  using: string;
  lists: ScanList[];
  setLists: (next: ScanList[]) => void;
  armed: Map<string, string[]>;
  arming: string | null;
  onArm: (symbol: string) => void;
  onArmMany?: (symbols: string[]) => void;
  paused?: boolean;
};

const shortDay = (iso: string) =>
  new Date(`${iso}T00:00:00+05:30`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "Asia/Kolkata" });

/**
 * Past days of the Turning list and of the one-way price list (backend pick_history.py), and the same stocks traded by a
 * bot (turn_picks.py / one_way_picks.py). Each stock counts from the first minute the list would have shown it, read only
 * on the candles closed by then. Practice money only: nothing is armed and no order is sent.
 */
export function PastPicks({ kind, fields, using, lists, setLists, armed, arming, onArm, onArmMany, paused = false }: Props) {
  const t = TEXT[kind];
  const init = lastClosedWeekdays(10);
  const [from, setFrom] = useState(init[0]);
  const [to, setTo] = useState(init[init.length - 1]);
  const [first, setFirst] = useState<string>(t.first);
  const [last, setLast] = useState("14:30");
  const [every, setEvery] = useState<DayPickBody["every_min"]>(15);
  const [source, setSource] = useState<DayPickBody["source"]>("CANDLES");
  const [priceMin, setPriceMin] = useState(0);
  const [priceMax, setPriceMax] = useState(0);
  const [view, setView] = useState<PickHistoryView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (rows: boolean) => {
    try {
      const got = await smaApi.pickHistory(kind, rows);
      // While it works only the progress is asked for: the finished list on screen stays.
      setView((old) => (rows || !got.report || !old?.report || old.report.finished_at !== got.report.finished_at ? got : { ...got, report: old.report }));
      return got;
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not read the past days");
      return null;
    }
  }, [kind]);
  useEffect(() => {
    void load(true);
  }, [load]);
  const running = view?.status === "RUNNING";
  useEffect(() => {
    if (!running) return;
    const id = setInterval(() => {
      void load(false).then((got) => {
        if (got && got.status !== "RUNNING") void load(true);
      });
    }, POLL_MS);
    return () => clearInterval(id);
  }, [running, load]);

  const lastDays = (n: number) => {
    const r = lastClosedWeekdays(n);
    setFrom(r[0]);
    setTo(r[r.length - 1]);
  };
  /** The part both buttons send. Throws in plain words. */
  const ask = async (): Promise<DayPickBody & (TurnPickFields | OneWayPickFields)> => {
    if (!from || !to || from > to) throw new Error("Pick a From date on or before the To date.");
    if (first > last) throw new Error("The first time must be before the last.");
    const universe = source === "SAVED" ? [] : await resolveScanSymbols(lists, armed.keys());
    return { date: from, end_date: to, universe, source, first, last, every_min: every, price_min: priceMin, price_max: priceMax, ...fields };
  };
  const show = async () => {
    setBusy(true);
    setError(null);
    try {
      setView({ ...(await smaApi.pickHistoryStart(kind, await ask())), report: view?.report ?? null });
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not start");
    } finally {
      setBusy(false);
    }
  };

  const times = (value: string, set: (v: string) => void, label: string) => (
    <select value={value} onChange={(e) => set(e.target.value)} className={BOX} aria-label={label}>
      {TIMES.map((x) => (
        <option key={x} value={x}>
          {x}
        </option>
      ))}
    </select>
  );

  return (
    <section aria-label={t.title} className="rounded-lg border border-slate-800 p-3">
      <h3 className="mb-1 flex flex-wrap items-center gap-2 text-sm font-semibold text-slate-100">
        <History size={15} aria-hidden className="text-accentSky" /> {t.title} <NewTag id={t.tag} />
      </h3>
      <p className="mb-3 max-w-3xl text-xs text-slate-400">
        Each past day is read again the way this list would have read it at that moment, using only the candles that had closed by
        then. So nothing here knows the future. A stock counts once a day, from the first time it is found. Reading with:{" "}
        <span className="text-slate-300">{using}</span>.
      </p>

      <div className="mb-3 flex flex-wrap items-end gap-3 text-xs text-slate-400">
        <label className={FIELD}>
          From
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} className={BOX} />
        </label>
        <label className={FIELD}>
          To
          <input type="date" value={to} onChange={(e) => setTo(e.target.value)} className={BOX} />
        </label>
        <div className="flex flex-wrap items-center gap-1 self-end">
          {DAY_CHOICES.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => lastDays(d)}
              className="min-h-9 rounded-md px-2 text-xs text-slate-300 ring-1 ring-inset ring-slate-700 hover:bg-white/5"
            >
              Last {d}
            </button>
          ))}
        </div>
        <label className={FIELD}>
          Look from
          {times(first, setFirst, "Look from")}
        </label>
        <label className={FIELD}>
          to
          {times(last, setLast, "Look to")}
        </label>
        {source !== "SAVED" ? (
          <label className={FIELD} title="How often a day is read. More often finds stocks sooner and takes longer.">
            Every
            <select value={every} onChange={(e) => setEvery(Number(e.target.value) as typeof every)} className={BOX}>
              {STEPS.map((m) => (
                <option key={m} value={m}>
                  {m} min
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <label className={FIELD}>
          Read from
          <select value={source} onChange={(e) => setSource(e.target.value as typeof source)} className={BOX}>
            <option value="CANDLES">Each day&apos;s candles</option>
            <option value="SAVED">{t.saved} only</option>
            <option value="BOTH">{t.saved}, else the candles</option>
          </select>
        </label>
        {source !== "SAVED" ? (
          <div className={FIELD}>
            Stocks
            <ScanListPicker value={lists} onChange={setLists} />
          </div>
        ) : null}
        <label className={FIELD} title="The price when the stock is found. 0 = any.">
          Price from (₹)
          <input type="number" min={0} value={priceMin} onChange={(e) => setPriceMin(Math.max(0, Number(e.target.value) || 0))} className={clsx(BOX, "w-24")} />
        </label>
        <label className={FIELD} title="The price when the stock is found. 0 = any.">
          Price to (₹)
          <input type="number" min={0} value={priceMax} onChange={(e) => setPriceMax(Math.max(0, Number(e.target.value) || 0))} className={clsx(BOX, "w-24")} />
        </label>
      </div>
      {kind === "turn" && source !== "CANDLES" ? (
        <p className="mb-2 text-xs text-slate-400">
          Turning scans are saved from now on, each time one finishes. Only scans made with the same choices are used.
        </p>
      ) : null}

      <div className="mb-3 flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => void show()}
          disabled={busy || running || paused}
          title={paused ? "Scans are paused at the top of the page" : undefined}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky px-3 text-xs font-semibold text-on-accent hover:opacity-90 disabled:opacity-50"
        >
          {busy || running ? <Loader2 size={14} aria-hidden className="animate-spin" /> : <History size={14} aria-hidden />} Show these days
        </button>
        <StopScan running={running} stop={() => smaApi.pickHistoryStop(kind)} onStopped={() => void load(false)} />
        <span aria-live="polite" className="text-xs text-slate-400">
          {running
            ? `Working it out: ${view?.done ?? 0} of ${view?.total ?? 0} stocks`
            : view?.report
              ? null
              : "Nothing worked out yet. The first time on new days takes longer, because the candles are downloaded."}
        </span>
      </div>
      {error ? <p className="mb-2 text-xs text-loss">{error}</p> : null}
      {!running && view?.note ? <p className="mb-2 text-xs text-amber-300">{view.note}</p> : null}
      {view?.report?.rows ? <PastTable kind={kind} view={view} armed={armed} arming={arming} onArm={onArm} onArmMany={onArmMany} /> : null}
      <BotBacktest kind={kind} ask={ask} days={`${from} → ${to}`} />
    </section>
  );
}

function PastTable({
  kind, view, armed, arming, onArm, onArmMany,
}: { kind: PickHistoryKind; view: PickHistoryView } & Pick<Props, "armed" | "arming" | "onArm" | "onArmMany">) {
  const t = TEXT[kind];
  const report = view.report!;
  const all = useMemo(() => report.rows ?? [], [report.rows]);
  const [day, setDay] = useState("");
  const [way, setWay] = useState<Way>("ALL");
  const [query, setQuery] = useState("");
  const ticks = useTicks();
  useEffect(() => {
    if (day && !report.days.includes(day)) setDay("");
  }, [report.days, day]);
  const mark = (r: PickHistoryRow) => (kind === "turn" ? r.crossed_at : r.reversed_at) ?? null;
  const filtered = useMemo(
    () => all.filter((r) => (!day || r.day === day) && (way === "ALL" || r.way === way) && matchesText(query, r.symbol) && ticks.shows(r.symbol)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [all, day, way, query, ticks.only, ticks.ticked]
  );
  const { sorted: rows, sort, onSort } = useSort<PickHistoryRow, SortKey>(filtered, (r, k) => {
    switch (k) {
      case "day": return `${r.day} ${r.at}`;
      case "at": return r.at;
      case "symbol": return r.symbol;
      case "way": return r.way;
      case "price": return r.price;
      case "m30": return r.after_30;
      case "m60": return r.after_60;
      case "close": return r.close_pct;
      case "best": return r.best_pct;
      case "worst": return r.worst_pct;
      case "mark": return mark(r);
      case "fact": return kind === "turn" ? r.v_sharp ?? null : Math.abs(r.move_pct ?? 0);
    }
  });
  const paged = usePaged(rows, `scalp.past.${kind}.pageSize`);
  const right = filtered.filter((r) => r.close_pct > 0).length;
  const average = filtered.length ? filtered.reduce((a, r) => a + r.close_pct, 0) / filtered.length : 0;
  const save = () =>
    csv(
      `${kind === "turn" ? "turning" : "one-way"}-past-days.csv`,
      ["day", "found_at", "symbol", "way", "price", "after_30_min_pct", "after_1_hour_pct", "by_15_15_pct", "best_pct", "best_at", "worst_pct",
        kind === "turn" ? "averages_crossed_at" : "lost_half_at", "why"],
      rows.map((r) => [r.day, r.at, r.symbol, r.way === "LONG" ? "up" : "down", r.price, r.after_30, r.after_60, r.close_pct, r.best_pct, r.best_at, r.worst_pct, mark(r), r.why])
    );
  const dayCount = useMemo(() => all.reduce((m, r) => m.set(r.day, (m.get(r.day) ?? 0) + 1), new Map<string, number>()), [all]);
  return (
    <div className="mb-3">
      <p className="mb-1 text-xs text-slate-400">
        {shortDay(report.days[0])} to {shortDay(report.days[report.days.length - 1])} · {String(report.params.read)} stocks · worked out{" "}
        {new Date(report.finished_at).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" })}
        {view.failed && view.status === "DONE" ? ` · ${view.failed} stock(s) could not be read` : ""}
      </p>
      <ul className="mb-3 list-disc space-y-0.5 pl-5 text-xs text-slate-300">
        {report.answer.map((a) => (
          <li key={a}>{a}</li>
        ))}
      </ul>
      <FilterRow status={null}>
        <SelectFilter
          label="Day"
          value={day}
          onChange={setDay}
          options={[{ value: "", label: "All of these days" }, ...[...report.days].reverse().map((d) => ({ value: d, label: `${shortDay(d)} (${dayCount.get(d) ?? 0})` }))]}
          className="w-44"
        />
        <SelectFilter
          label="Direction"
          value={way}
          onChange={(v) => setWay(v as Way)}
          options={[{ value: "ALL", label: "Both ways" }, { value: "LONG", label: t.up }, { value: "SHORT", label: t.down }]}
          className="w-40"
        />
        <TextFilter value={query} onChange={setQuery} />
      </FilterRow>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
        <span aria-live="polite">
          {filtered.length} shown
          {filtered.length ? (
            <>
              : {right} kept going until 15:15 ({Math.round((right / filtered.length) * 100)}%), on average{" "}
              <span className={clsx("font-semibold", tone(average))}>{pct(average)}</span>
            </>
          ) : null}
        </span>
        <button
          type="button"
          onClick={save}
          disabled={!rows.length}
          className="ml-auto inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
        >
          <Download size={14} aria-hidden /> CSV
        </button>
      </div>
      {rows.length === 0 ? (
        <p className="py-4 text-center text-xs text-slate-400">No stock matches.</p>
      ) : (
        <div className="overflow-x-auto" ref={paged.anchor}>
          {onArmMany ? <TickBar ticks={ticks} onArm={onArmMany} /> : null}
          <Pager p={paged} noun="rows" className="mb-2" />
          <table className="w-full text-sm">
            <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-1.5">
              <tr>
                {onArmMany ? <TickHead ticks={ticks} symbols={[...new Set(rows.map((r) => r.symbol))]} /> : null}
                <SortTh label="Day" k="day" sort={sort} onSort={onSort} text />
                <SortTh label="Found at" k="at" sort={sort} onSort={onSort} text title="The first time the list showed it that day. The moves are counted from the next price." />
                <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                <SortTh label="Direction" k="way" sort={sort} onSort={onSort} text />
                <SortTh label={t.fact} k="fact" sort={sort} onSort={onSort} num title={t.factTitle} />
                <SortTh label="Price then" k="price" sort={sort} onSort={onSort} num />
                <SortTh label="30 min" k="m30" sort={sort} onSort={onSort} num title="+ = it kept going that way" />
                <SortTh label="1 hour" k="m60" sort={sort} onSort={onSort} num title="+ = it kept going that way" />
                <SortTh label="By 15:15" k="close" sort={sort} onSort={onSort} num title="+ = it kept going that way" />
                <SortTh label="Best" k="best" sort={sort} onSort={onSort} num title="The furthest it went that way, and when" />
                <SortTh label="Worst" k="worst" sort={sort} onSort={onSort} num title="The furthest it went against that way" />
                <SortTh label={t.mark} k="mark" sort={sort} onSort={onSort} num title={t.markTitle} />
                <th className="px-1 pb-2 text-right font-medium">Arm</th>
              </tr>
            </thead>
            <tbody>
              {paged.shown.map((r) => (
                <tr key={`${r.day}-${r.symbol}`} className="whitespace-nowrap border-t border-slate-800/70 [&>td]:px-1.5" title={r.why}>
                  {onArmMany ? <TickCell ticks={ticks} symbol={r.symbol} /> : null}
                  <td className="py-1.5 text-slate-400">{shortDay(r.day)}</td>
                  <td className="py-1.5 tabular-nums text-slate-200">{r.at}</td>
                  <td className="py-1.5 font-semibold text-slate-100">
                    <GrowwLink symbol={r.symbol} />
                  </td>
                  <td className={clsx("py-1.5 font-semibold", r.way === "LONG" ? "text-profit" : "text-loss")}>{r.way === "LONG" ? t.up : t.down}</td>
                  <td className="py-1.5 text-right tabular-nums text-slate-300">
                    {kind === "turn"
                      ? [r.v_sharp != null ? r.v_sharp.toFixed(2) : null, r.minutes_to_cross != null ? `~${Math.round(r.minutes_to_cross)} min` : null].filter(Boolean).join(" · ") || "—"
                      : `${pct(r.move_pct)} · ${r.back_share?.toFixed(0)}%`}
                  </td>
                  <td className="py-1.5 text-right tabular-nums">{r.price.toFixed(2)}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums", tone(r.after_30))}>{pct(r.after_30)}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums", tone(r.after_60))}>{pct(r.after_60)}</td>
                  <td className={clsx("py-1.5 text-right font-semibold tabular-nums", tone(r.close_pct))}>{pct(r.close_pct)}</td>
                  <td className="py-1.5 text-right tabular-nums">
                    {pct(r.best_pct)} <span className="text-xs text-slate-400">{r.best_at}</span>
                  </td>
                  <td className="py-1.5 text-right tabular-nums">{pct(r.worst_pct)}</td>
                  <td className="py-1.5 text-right tabular-nums">{mark(r) ?? "—"}</td>
                  <ArmCell symbol={r.symbol} armedOn={armed.get(r.symbol.toUpperCase()) ?? []} arming={arming === r.symbol} onArm={() => onArm(r.symbol)} />
                </tr>
              ))}
            </tbody>
          </table>
          <Pager p={paged} noun="rows" className="mt-2" />
        </div>
      )}
    </div>
  );
}

/** The same stocks on the same days, traded by a bot from the minute each was found. Practice money. */
function BotBacktest({ kind, ask, days }: { kind: PickHistoryKind; ask: () => Promise<DayPickBody & (TurnPickFields | OneWayPickFields)>; days: string }) {
  const t = TEXT[kind];
  const name = kind === "turn" ? "Turning" : "One-way price";
  const [enter, setEnter] = useState<NonNullable<DayPickBody["enter"]>>("WAIT");
  const [topN, setTopN] = useState(10);
  const [qty, setQty] = useState(0);
  const [bot, setBot] = useState(1);
  const [playHandoffs, setPlayHandoffs] = useState(true);
  const [dayCap, setDayCap] = useState(true);
  const [withArmed, setWithArmed] = useState(true);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string; lines?: string[] } | null>(null);

  const run = async () => {
    setBusy(true);
    setNote(null);
    try {
      const body = {
        ...(await ask()), enter, top_n: topN, qty, bot, play_handoffs: playHandoffs, day_cap: dayCap, with_armed: withArmed, price_basis: priceBasis(),
      };
      const g = await gateBacktest(bot, { label: `${name} backtest, ${days}`, queue: { path: DAY_PICK_PATH[kind], payload: body } });
      if (g !== "go") {
        setNote({ ok: g === "queued", text: gateNote(g, bot) ?? "" });
        return;
      }
      const got = await smaApi.replayDayPicks(kind, body);
      setNote({
        ok: true,
        text: `Started on Bot ${bot}: ${days}. The run builds up in the terminal's Backtests tab; its Armed log lists each day's stocks, the minute each one was found and why.`,
        lines: got.saved_days ? got.notes : undefined,
      });
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start the backtest" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="rounded-lg border border-slate-800 p-3">
      <summary className="cursor-pointer text-sm font-semibold text-slate-200">
        <span className="inline-flex items-center gap-2">
          <FlaskConical size={14} aria-hidden className="text-accentSky" /> Backtest these days with a bot
        </span>
      </summary>
      <div className="mt-3 space-y-3">
        <ResumePickRuns kinds={[kind === "turn" ? "TURN" : "ONEWAY"]} label={name} />
        <p className="max-w-3xl text-xs text-slate-400">
          Trades the stocks of the days and choices above with a bot&apos;s own settings: its stop, exits and square-off. Each stock is
          traded only from the minute it was found. Practice money only: nothing is armed and no order is sent.
        </p>
        <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
          <label className={FIELD}>
            Trade them on
            <select value={bot} onChange={(e) => setBot(Number(e.target.value))} className={BOX}>
              {BOTS.map((b) => (
                <option key={b} value={b}>
                  Bot {b}&apos;s settings
                </option>
              ))}
            </select>
          </label>
          <label className={FIELD}>
            Entry
            <select value={enter} onChange={(e) => setEnter(e.target.value as typeof enter)} className={BOX}>
              <option value="WAIT">Wait for the bot&apos;s own signal</option>
              <option value="WITH">{t.with}</option>
              <option value="AGAINST">{t.against}</option>
            </select>
          </label>
          <label className={FIELD} title={`The first stocks found each day; at the same time ${kind === "turn" ? "the soonest cross" : "the biggest move"} comes first`}>
            Stocks a day at most
            <input type="number" min={1} max={50} value={topN} onChange={(e) => setTopN(Math.max(1, Math.min(50, Math.floor(Number(e.target.value) || 1))))} className={clsx(BOX, "w-20")} />
          </label>
          <label className={FIELD} title="Shares for every stock; 0 = the bot's own quantity">
            Qty each (0 = bot&apos;s own)
            <input type="number" min={0} value={qty} onChange={(e) => setQty(Math.max(0, Math.floor(Number(e.target.value) || 0)))} className={clsx(BOX, "w-24")} />
          </label>
          <label className="flex min-h-9 items-center gap-1.5 self-end text-xs text-slate-200">
            <input type="checkbox" checked={playHandoffs} onChange={(e) => setPlayHandoffs(e.target.checked)} className="accent-violet-400" />
            Play hand-offs (Bot 2 / Bot 3)
          </label>
          <WithArmedTick bot={bot} on={withArmed} onChange={setWithArmed} />
          <DayCapTick on={dayCap} onChange={setDayCap} />
          <PriceBasisPick />
        </div>
        <button
          type="button"
          disabled={busy}
          onClick={() => void run()}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky/15 px-3 text-xs font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/25 disabled:opacity-40"
        >
          {busy ? <Loader2 size={13} aria-hidden className="animate-spin" /> : <FlaskConical size={13} aria-hidden />} Run the backtest
        </button>
        {note ? (
          <div role="status" className={clsx("text-xs", note.ok ? "text-accentSky" : "text-amber-300")}>
            <p>
              {note.text}{" "}
              {note.ok ? (
                <Link href={bot === 1 ? "/terminal/" : `/terminal/?desk=bot${bot}`} className="font-semibold underline-offset-2 hover:underline">
                  Open Bot {bot} →
                </Link>
              ) : null}
            </p>
            {note.lines?.length ? (
              <ul className="mt-1 list-disc pl-5 text-slate-400">
                {note.lines.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </div>
    </details>
  );
}
