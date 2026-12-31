"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import { Download, Loader2, RefreshCw } from "lucide-react";
import { api, type OneWayLive, type OneWayPast, type OneWayPastRow, type OneWayRow } from "@/lib/api";
import { Explain } from "@/components/ui/Explain";
import { FilterRow, NumberFilter, SelectFilter, TextFilter, matchesText } from "@/components/ui/tableTools";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { Pager, usePaged } from "@/components/ui/pagination";
import { GrowwLink } from "@/components/ui/growwLink";
import { TickBar, TickCell, TickHead, useTicks } from "@/components/Scalp/TickArm";
import { GuideBar } from "./GuideBar";
import { UsReadPanel } from "./UsReadPanel";
import { PastPicks } from "./PastPicks";
import { useScanLists } from "./ScanLists";
import { smaApi, type UsOneWayLive, type UsOneWayPast } from "@/lib/smaApi";
import { NewTag } from "@/components/ui/NewTag";
import { ArmCell, csv, pct, tone } from "./oneSidedParts";

const POLL_MS = 30_000;
const STORE = "scalp.oneway.v1";
const DEFAULT_MOVE = 1.5;
const DEFAULT_BACK = 33;

type Side = "ALL" | "UP" | "DOWN";
type Key = "day" | "symbol" | "side" | "move" | "back" | "share" | "first" | "last" | "value" | "rvol" | "next" | "turn";
type Row = OneWayRow & Partial<Pick<OneWayPastRow, "day" | "next_day" | "next_day_pct">>;

/** The day's price as a small line, so the shape can be checked at a glance. */
function PathLine({ row }: { row: Row }) {
  const low = Math.min(...row.path);
  const span = Math.max(...row.path) - low || 1;
  const points = row.path.map((p, i) => `${((i / Math.max(1, row.path.length - 1)) * 96 + 2).toFixed(1)},${(26 - ((p - low) / span) * 24).toFixed(1)}`).join(" ");
  return (
    <svg
      width={100}
      height={28}
      viewBox="0 0 100 28"
      role="img"
      aria-label={`${row.symbol} price from ${row.from_at} to ${row.to_at}: ${row.first_price.toFixed(2)} to ${row.last_price.toFixed(2)}`}
      className={row.side === "UP" ? "text-profit" : "text-loss"}
    >
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth={1.5} strokeLinejoin="round" />
    </svg>
  );
}

/** Past days: after waiting N candles, how many one-way stocks still reversed. The candle the market is on now is marked. */
function WaitTable({ wait, now }: { wait: NonNullable<OneWayLive["wait"]>; now: string | null }) {
  const at = now ? wait.rows.filter((r) => r.at <= now).at(-1)?.candles : undefined;
  return (
    <section className="mb-3 rounded-lg border border-slate-800 p-3" aria-label="How many candles should I wait?">
      <h3 className="mb-1 flex items-center gap-2 text-sm font-semibold text-slate-100">
        How many candles should I wait? <NewTag id="one-way-wait" />
      </h3>
      <p className="mb-2 max-w-3xl text-xs text-slate-400">
        Of the stocks that had gone one way until then, how many still reversed later (lost half of their move before 15:15). From{" "}
        {wait.days} past days of {wait.stocks} stocks, 5-minute candles, moved 1.5% or more and gave back at most a third.
      </p>
      <div className="overflow-x-auto">
        <table className="text-sm" data-no-resize>
          <tbody className="whitespace-nowrap [&_td]:px-2.5 [&_td]:py-1 [&_td]:text-center [&_td]:tabular-nums [&_th]:pr-3 [&_th]:text-left [&_th]:text-xs [&_th]:font-medium [&_th]:text-slate-400">
            <tr>
              <th scope="row">Candles waited</th>
              {wait.rows.map((r) => (
                <td key={r.candles} className={clsx("font-semibold text-slate-100", r.candles === at && "rounded-t bg-accentSky/15")}>
                  {r.candles}
                  <div className="text-[11px] font-normal text-slate-500">{r.at}</div>
                </td>
              ))}
            </tr>
            <tr>
              <th scope="row">Reversed later</th>
              {wait.rows.map((r) => (
                <td key={r.candles} className={clsx("font-semibold", turnTone(r.reversed_pct), r.candles === at && "bg-accentSky/15")}>{r.reversed_pct}%</td>
              ))}
            </tr>
            <tr>
              <th scope="row">Average move still left</th>
              {wait.rows.map((r) => (
                <td key={r.candles} className={clsx("text-slate-300", r.candles === at && "rounded-b bg-accentSky/15")}>{r.left_pct.toFixed(2)}%</td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>
      <p className="mt-2 max-w-3xl text-xs text-slate-400">
        Fewer reversals is not more profit: charges and slippage take about 0.18% a trade, about as much as the average move still left.
      </p>
    </section>
  );
}

const turnTone = (p: number) => (p <= 20 ? "text-profit" : p >= 35 ? "text-loss" : "text-amber-300");

/**
 * Stocks whose price keeps going one way (one_way.py): so far today, or all day on past days. Read from the prices in
 * the saved Most active scans. Read-only; Arm only puts a stock on a bot's Trade list.
 * `us`: the same for US stocks (one_way_us.py), read from Alpaca's 1-minute candles when asked; nothing can be armed.
 */
export function OneWay({
  view, days, setDays, dayChoices, armed, arming, onArm, onArmMany: armMany, paused, us = false,
}: {
  us?: boolean;
  view: "live" | "past";
  days: number;
  setDays: (d: number) => void;
  dayChoices: number[];
  armed: Map<string, string[]>;
  arming: string | null;
  onArm: (symbol: string) => void;
  onArmMany?: (symbols: string[]) => void;
  paused: boolean;
}) {
  const past = view === "past";
  const onArmMany = us ? undefined : armMany;
  const money = us ? "$" : "₹";
  const valueOf = (r: Row) => (us ? r.value_m ?? null : r.value_cr);
  const [move, setMove] = useState(DEFAULT_MOVE);
  const [back, setBack] = useState(DEFAULT_BACK);
  const [side, setSide] = useState<Side>("ALL");
  const [maxTurn, setMaxTurn] = useState(100); // live: reversal chance at most, 100 = any
  const [query, setQuery] = useState("");
  const [day, setDay] = useState("");
  const [nseLive, setLiveData] = useState<OneWayLive | null>(null);
  const [nsePast, setPastData] = useState<OneWayPast | null>(null);
  const [usLive, setUsLive] = useState<UsOneWayLive | null>(null);
  const [usPast, setUsPast] = useState<UsOneWayPast | null>(null);
  const liveData = us ? usLive : nseLive;
  const pastData = us ? usPast : nsePast;
  const [dayList, setDayList] = useState<OneWayPast["days"]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [lists, setLists] = useScanLists("scalp.lists.onewayPast", ["fno"]);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(STORE) || "null");
      if (typeof saved?.move === "number") setMove(saved.move);
      if (typeof saved?.back === "number") setBack(saved.back);
      if (typeof saved?.maxTurn === "number") setMaxTurn(saved.maxTurn);
    } catch {
      /* private mode or an old value */
    }
    setReady(true);
  }, []);
  useEffect(() => {
    if (!ready) return;
    try {
      localStorage.setItem(STORE, JSON.stringify({ move, back, maxTurn }));
    } catch {
      /* private mode */
    }
  }, [ready, move, back, maxTurn]);

  const moveQ = Math.max(0.1, Math.min(20, move || DEFAULT_MOVE));
  const backQ = Math.max(0, Math.min(100, Number.isFinite(back) ? back : DEFAULT_BACK));

  const loadLive = useCallback(async () => {
    try {
      if (us) setUsLive(await smaApi.oneWayUs({ move: moveQ, back: backQ }));
      else setLiveData(await api.oneWay({ move: moveQ, back: backQ }));
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not read today's scans");
    }
  }, [us, moveQ, backQ]);
  const loadUsPast = useCallback(async () => {
    try {
      const d = await smaApi.oneWayUsPast({ move: moveQ, back: backQ, day: day || undefined });
      setUsPast(d);
      if (!day) setDayList(d.days);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not read the past days");
    }
  }, [moveQ, backQ, day]);
  const pastRunning = !!usPast?.running;
  useEffect(() => {
    if (!ready || !past || !us) return;
    void loadUsPast();
    if (!pastRunning) return;
    const id = setInterval(() => void loadUsPast(), 3_000);
    return () => clearInterval(id);
  }, [ready, past, us, loadUsPast, pastRunning]);
  const running = !!liveData?.running;
  useEffect(() => {
    if (!ready || past) return;
    void loadLive();
    const id = setInterval(() => void loadLive(), running ? (us ? 3_000 : 5_000) : POLL_MS);
    return () => clearInterval(id);
  }, [ready, past, us, loadLive, running]);

  useEffect(() => {
    if (!ready || !past || us) return;
    let live = true;
    setBusy(true);
    api
      .oneWayPast({ days, move: moveQ, back: backQ, day: day || undefined })
      .then((d) => {
        if (!live) return;
        setPastData(d);
        if (!day) setDayList(d.days);
        setError(null);
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "Could not read the saved scans"))
      .finally(() => live && setBusy(false));
    return () => {
      live = false;
    };
  }, [ready, past, us, days, moveQ, backQ, day]);

  const scanNow = async () => {
    setBusy(true);
    try {
      await api.scalpActiveScan();
      await loadLive();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not start the scan");
    } finally {
      setBusy(false);
    }
  };

  const all: Row[] | undefined = past ? pastData?.rows : liveData?.rows;
  const ticks = useTicks();
  const filtered = useMemo(
    () => (all ?? []).filter((r) => (side === "ALL" || r.side === side) && (past || us || maxTurn >= 100 || (r.turn_pct != null && r.turn_pct <= maxTurn)) && matchesText(query, r.symbol) && ticks.shows(r.symbol)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [all, side, query, past, us, maxTurn, ticks.only, ticks.ticked]
  );
  const { sorted: rows, sort, onSort } = useSort<Row, Key>(filtered, (r, k) => {
    switch (k) {
      case "day": return r.day ?? null;
      case "symbol": return r.symbol;
      case "side": return r.side;
      case "move": return Math.abs(r.move_pct);
      case "back": return r.back_pct;
      case "share": return r.back_share;
      case "first": return r.first_price;
      case "last": return r.last_price;
      case "value": return valueOf(r);
      case "rvol": return r.rvol;
      case "turn": return r.turn_pct ?? null;
      case "next": return r.next_day_pct ?? null;
    }
  });
  const paged = usePaged(rows, `scalp.oneway.${view}.pageSize`);
  const ups = (all ?? []).filter((r) => r.side === "UP").length;

  const download = () =>
    csv(
      `one-way-${us ? "us-" : ""}${past ? day || (us ? "past-days" : `last-${days}-days`) : liveData?.day ?? "today"}.csv`,
      ["day", "symbol", "direction", "move_pct", "biggest_move_back_pct", "share_of_move_given_back_pct", "back_at", "from", "to", "first_price", "last_price", us ? "money_usd_million" : "money_cr", "vol_vs_usual", "next_day", "next_day_pct_same_way", "reversal_chance_pct"],
      rows.map((r) => [r.day ?? liveData?.day, r.symbol, r.side, r.move_pct, r.back_pct, r.back_share, r.back_at, r.from_at, r.to_at, r.first_price, r.last_price, valueOf(r), r.rvol, r.next_day, r.next_day_pct, r.turn_pct])
    );

  return (
    <div>
      <GuideBar lesson="scalp-most-active" terms={["one_way", "arm"]} className="mb-2" />
      <Explain
        className="mb-3"
        lead={
          past
            ? "Stocks whose price kept going up, or kept going down, for the whole day without turning back far."
            : "Stocks whose price has only gone one way so far today. A stock can still turn later" + (us ? "." : ", so look at the reversal chance.")
        }
      >
        A stock is listed when the price moved at least the % you set from the day&apos;s first scan to its last, and its biggest
        move back on the way was no more than the share you allow. Example: ₹100 to ₹104 with a worst dip of ₹1 is a 4% move with
        25% given back.{" "}
        {us ? (
          <>
            US prices come from Alpaca&apos;s 1-minute candles, one price every 5 minutes from the open, so a quick spike inside 5
            minutes is not seen. Past days lists finished New York days; next day is the move from this day&apos;s close to the next
            trading day&apos;s, + = it kept going the same way. The &quot;how many candles to wait&quot; table and the reversal chance were
            measured on NSE stocks, so they are not shown here. US stocks cannot be armed on a bot.
          </>
        ) : (
          <>
        Prices come from the saved Most active scans, about one every 5 minutes, so a quick spike between two
        scans is not seen, and the first price is the first scan&apos;s, not the exact open. Past days lists only days scanned from
        the open to the close; holidays are left out. Next day is the move from this day&apos;s last scan to the next trading
        day&apos;s, + = it kept going the same way. Arm puts a stock on a bot&apos;s Trade list; it orders only on that bot&apos;s signal.
          </>
        )}
      </Explain>

      {us ? <UsReadPanel kind={view} state={past ? usPast : usLive} paused={paused} reload={past ? loadUsPast : loadLive} /> : null}

      {!past && !us && nseLive?.wait ? <WaitTable wait={nseLive.wait} now={nseLive.market_open ? nseLive.to_at : null} /> : null}
      <FilterRow status={null}>
        <SelectFilter
          label="Direction"
          value={side}
          onChange={(v) => setSide(v as Side)}
          options={[
            { value: "ALL", label: "Up and down" },
            { value: "UP", label: "Up ↑" },
            { value: "DOWN", label: "Down ↓" },
          ]}
          className="w-36"
        />
        <NumberFilter label="Moved at least" value={move} onChange={setMove} suffix="%" step={0.5} min={0.1} max={20} className="w-36" />
        <NumberFilter label="Gave back at most (of move)" value={back} onChange={setBack} suffix="%" step={5} min={0} max={100} className="w-44" />
        {past && !us ? (
          <SelectFilter
            label="Days"
            value={String(days)}
            onChange={(v) => {
              setDays(Number(v));
              setDay("");
            }}
            options={dayChoices.map((d) => ({ value: String(d), label: `Last ${d} saved days` }))}
            className="w-40"
          />
        ) : null}
        {!us ? (
          <NumberFilter label={past ? "Reversal chance at most, for the second list (100 = any)" : "Reversal chance at most (100 = any)"} value={maxTurn} onChange={(v) => setMaxTurn(Math.max(0, Math.min(100, Math.round(v))))} suffix="%" step={5} min={0} max={100} className={past ? "w-80" : "w-56"} />
        ) : null}
        <TextFilter value={query} onChange={setQuery} />
      </FilterRow>

      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
        {past ? (
          <label className="inline-flex items-center gap-1.5">
            Day
            <select
              value={day}
              onChange={(e) => setDay(e.target.value)}
              className="min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100"
            >
              <option value="">All of these days</option>
              {[...dayList].reverse().map((d) => (
                <option key={d.day} value={d.day}>
                  {d.day} ({d.up} up, {d.down} down)
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <span aria-live="polite">
          {!all
            ? "Loading…"
            : past
              ? `${filtered.length} shown of ${all.length} (${ups} up, ${all.length - ups} down)`
              : liveData?.stocks
                ? `${us ? `US session of ${liveData.day},` : "Today"} ${liveData.from_at} to ${liveData.to_at}: ${all.length} of ${liveData.stocks} stocks have gone one way (${ups} up, ${all.length - ups} down)`
                : null}
        </span>
        {!past && !us && nseLive?.auto ? (
          <span className="text-slate-500">· auto scan {nseLive.auto.on ? `every ${nseLive.auto.every_min} min` : "off"} (Most active tab)</span>
        ) : null}
        {past && busy ? <Loader2 size={14} className="animate-spin" aria-label="Reading the saved scans" /> : null}
        <span className="ml-auto inline-flex gap-2">
          {!past && !us ? (
            <button
              type="button"
              onClick={() => void scanNow()}
              disabled={busy || running || paused || nseLive?.connected === false}
              title={paused ? "Scans are paused at the top of the page" : nseLive?.connected === false ? "Log in to Groww first (Settings → Broker keys)" : undefined}
              className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
            >
              {busy || running ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} Scan now
            </button>
          ) : null}
          <button
            type="button"
            onClick={download}
            disabled={!rows.length}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
          >
            <Download size={14} /> CSV
          </button>
        </span>
      </div>
      {error ? <p className="mb-2 text-xs text-loss">{error}</p> : null}
      {!past && (liveData?.note || liveData?.late_start) ? (
        <p className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
          {liveData.note ?? `Today's scans began at ${liveData.from_at}, so the moves are counted from then, not from the open.`}
        </p>
      ) : null}
      {past && pastData ? (
        <ul className="mb-3 list-disc space-y-0.5 pl-5 text-xs text-slate-300">
          {pastData.answer.map((a) => (
            <li key={a}>{a}</li>
          ))}
          {pastData.left_out.map((d) => (
            <li key={d.day} className="text-slate-500">
              {d.day} left out: {d.why}.
            </li>
          ))}
        </ul>
      ) : null}
      {rows.length === 0 ? (
        <p className="py-4 text-center text-xs text-slate-500">
          {!all || (past && busy) ? "Reading the prices…" : us && (past ? pastRunning : running) ? "Reading US prices…" : us && !(past ? usPast : usLive)?.as_of ? (past ? "Press Read the days to see past one-way days." : "Nothing read yet.") : "No stock matches. Try a smaller move, or allow more to be given back."}
        </p>
      ) : (
        <div className="overflow-x-auto" ref={paged.anchor}>
          {onArmMany ? <TickBar ticks={ticks} onArm={onArmMany} /> : null}
          <Pager p={paged} className="mb-2" />
          <table className="w-full text-sm">
            <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-2">
              <tr>
                {onArmMany ? <TickHead ticks={ticks} symbols={[...new Set(rows.map((r) => r.symbol))]} /> : null}
                {past ? <SortTh label="Day" k="day" sort={sort} onSort={onSort} text /> : null}
                <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                <SortTh label="Direction" k="side" sort={sort} onSort={onSort} text />
                <th className="pb-2 text-left font-medium">Price line</th>
                <SortTh label="Move" k="move" sort={sort} onSort={onSort} num title={us ? "From the open to the last price" : "From the first scan's price to the last scan's"} />
                <SortTh label="Biggest move back" k="back" sort={sort} onSort={onSort} num title="The furthest the price turned back from its best so far, % of the first price" />
                <SortTh label="Given back" k="share" sort={sort} onSort={onSort} num title="The biggest move back as a share of the whole move: smaller = cleaner" />
                {!past && !us ? (
                  <SortTh label="Reversal chance" k="turn" sort={sort} onSort={onSort} num title="How often stocks like this one, at this time, lost half of their move before 15:15 on past days: smaller = safer" />
                ) : null}
                <SortTh label="First price" k="first" sort={sort} onSort={onSort} num />
                <SortTh label={past ? "Last price" : "Price now"} k="last" sort={sort} onSort={onSort} num />
                <SortTh label={us ? "Money $ M" : "Money ₹ cr"} k="value" sort={sort} onSort={onSort} num />
                {us && past ? null : <SortTh label="Vol vs usual" k="rvol" sort={sort} onSort={onSort} num />}
                {past ? <SortTh label="Next day" k="next" sort={sort} onSort={onSort} num title="+ = kept going the same way by the end of the next trading day" /> : null}
                {us ? null : <th className="px-1 pb-2 text-right font-medium">Arm</th>}
              </tr>
            </thead>
            <tbody>
              {paged.shown.map((r) => (
                <tr key={`${r.day ?? ""}-${r.symbol}`} className="whitespace-nowrap border-t border-slate-800/70 [&>td]:px-2">
                  {onArmMany ? <TickCell ticks={ticks} symbol={r.symbol} /> : null}
                  {past ? <td className="py-1.5 text-slate-400">{r.day}</td> : null}
                  <td className="py-1.5 font-semibold text-slate-100">
                    {us ? r.symbol : <GrowwLink symbol={r.symbol} />}
                  </td>
                  <td className={clsx("py-1.5 font-semibold", r.side === "UP" ? "text-profit" : "text-loss")}>{r.side === "UP" ? "Up ↑" : "Down ↓"}</td>
                  <td className="py-1">
                    <PathLine row={r} />
                  </td>
                  <td className={clsx("py-1.5 text-right font-semibold tabular-nums", tone(r.move_pct))}>{pct(r.move_pct)}</td>
                  <td className="py-1.5 text-right tabular-nums">
                    {r.back_pct.toFixed(2)}%{r.back_at ? <span className="ml-1 text-[11px] text-slate-500">{r.back_at}</span> : null}
                  </td>
                  <td className="py-1.5 text-right tabular-nums">{r.back_share.toFixed(0)}%</td>
                  {!past && !us ? (
                    <td className={clsx("py-1.5 text-right font-semibold tabular-nums", r.turn_pct == null ? "text-slate-500" : turnTone(r.turn_pct))} title={r.turn_pct == null ? "Known from 09:30 to 14:50, when the scans began near the open" : undefined}>
                      {r.turn_pct == null ? "—" : `${r.turn_pct}%`}
                    </td>
                  ) : null}
                  <td className="py-1.5 text-right tabular-nums" title={`At ${r.from_at}`}>{us ? money : ""}{r.first_price.toFixed(2)}</td>
                  <td className="py-1.5 text-right tabular-nums" title={`At ${r.to_at}`}>{us ? money : ""}{r.last_price.toFixed(2)}</td>
                  <td className="py-1.5 text-right tabular-nums">{valueOf(r)?.toFixed(1) ?? "—"}</td>
                  {us && past ? null : <td className="py-1.5 text-right tabular-nums">{r.rvol == null ? "—" : `${r.rvol.toFixed(1)}×`}</td>}
                  {past ? (
                    <td className={clsx("py-1.5 text-right tabular-nums", tone(r.next_day_pct))} title={r.next_day ? us ? `Close of ${r.next_day}` : `Last scan of ${r.next_day}` : us ? "The next trading day was not read, or the stock split" : "The next trading day was not scanned from open to close"}>
                      {pct(r.next_day_pct)}
                    </td>
                  ) : null}
                  {us ? null : <ArmCell symbol={r.symbol} armedOn={armed.get(r.symbol.toUpperCase()) ?? []} arming={arming === r.symbol} onArm={() => onArm(r.symbol)} />}
                </tr>
              ))}
            </tbody>
          </table>
          <Pager p={paged} className="mt-2" />
        </div>
      )}
      {past && !us ? (
        <div className="mt-4">
          <p className="mb-2 max-w-3xl text-xs text-slate-400">
            The table above lists stocks that went one way <b>all day</b>, which nobody knows before the close. Below is what the
            Live list would have shown during those days, and what happened after.
          </p>
          <PastPicks
            kind="oneway"
            fields={{ side: side === "ALL" ? "BOTH" : side, min_move: moveQ, max_back: backQ, max_turn: maxTurn }}
            using={`moved at least ${moveQ}% ${side === "UP" ? "up" : side === "DOWN" ? "down" : "one way"}, gave back at most ${backQ}% of it${maxTurn < 100 ? `, reversal chance at most ${maxTurn}%` : ""}`}
            lists={lists}
            setLists={setLists}
            armed={armed}
            arming={arming}
            onArm={onArm}
            onArmMany={onArmMany}
            paused={paused}
          />
        </div>
      ) : null}
    </div>
  );
}
