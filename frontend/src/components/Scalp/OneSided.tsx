"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import { Download, Loader2, RefreshCw, Scale } from "lucide-react";
import { api, type OneSidedKind, type OneSidedLive, type OneSidedPast, type OneSidedPastRow, type OneSidedRow } from "@/lib/api";
import { Explain } from "@/components/ui/Explain";
import { FilterRow, NumberFilter, SelectFilter, TextFilter, matchesText } from "@/components/ui/tableTools";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { Pager, usePaged } from "@/components/ui/pagination";
import { GrowwLink } from "@/components/ui/growwLink";
import { NewTag } from "@/components/ui/NewTag";
import { TickBar, TickCell, TickHead, useTicks } from "@/components/Scalp/TickArm";
import { GuideBar } from "./GuideBar";
import { OneWay } from "./OneWay";
import { OneSidedBacktest } from "./OneSidedBacktest";
import { ArmCell, clock, csv, pct, tone } from "./oneSidedParts";

const POLL_MS = 30_000;
const STORE = "scalp.onesided.v1";
const DAY_CHOICES = [5, 10, 20, 30, 60];

type Props = {
  armed: Map<string, string[]>;
  arming: string | null;
  onArm: (symbol: string) => void;
  onArmMany?: (symbols: string[]) => void;
  paused?: boolean;
};

type View = "live" | "past";
/** What "one-sided" means: the price keeps going one way, or one side holds the waiting orders. */
type What = "price" | "orders";
type Group = "ALL" | "LOCKED" | "ONLY" | "NEAR" | "HEAVY";
type Side = "ALL" | "BUY" | "SELL";

const GROUP_OF: Record<OneSidedKind, Group> = {
  LOCKED_UP: "LOCKED", LOCKED_DOWN: "LOCKED", ONLY_BUYERS: "ONLY", ONLY_SELLERS: "ONLY",
  NEAR_UP: "NEAR", NEAR_DOWN: "NEAR", HEAVY_BUY: "HEAVY", HEAVY_SELL: "HEAVY",
};
const GROUPS: { value: Group; label: string }[] = [
  { value: "ALL", label: "Every group" },
  { value: "LOCKED", label: "Locked at a circuit" },
  { value: "ONLY", label: "Only one side waiting" },
  { value: "NEAR", label: "Near a circuit" },
  { value: "HEAVY", label: "One side heavy" },
];

const qty = (v: number | null | undefined) =>
  v == null ? "—" : v >= 1e7 ? `${(v / 1e7).toFixed(2)}Cr` : v >= 1e5 ? `${(v / 1e5).toFixed(2)}L` : v.toLocaleString("en-IN");
function KindChip({ kind, label }: { kind: OneSidedKind; label: string }) {
  const up = kind.endsWith("UP") || kind.endsWith("BUYERS") || kind === "HEAVY_BUY";
  const group = GROUP_OF[kind];
  return (
    <span
      className={clsx(
        "rounded-md px-1.5 py-0.5 text-xs font-semibold ring-1 ring-inset",
        group === "LOCKED" || group === "ONLY"
          ? up
            ? "bg-profit/15 text-profit ring-profit/40"
            : "bg-loss/15 text-loss ring-loss/40"
          : up
            ? "bg-accentSky/10 text-accentSky ring-accentSky/40"
            : "bg-accentViolet/10 text-accentViolet ring-accentViolet/40"
      )}
    >
      {label}
    </span>
  );
}

/**
 * One-sided stocks, two meanings: the price moves one way all day (OneWay.tsx, shown first), or the waiting orders are
 * on one side: locked at or near a circuit, only buyers (sellers) waiting, or one side holding most of them. Live from the Most active scan's last pass, and past days from its saved scans with what the price
 * did after. Read-only; Arm only puts a stock on a bot's Trade list.
 */
export function OneSided({ armed, arming, onArm, onArmMany, paused = false }: Props) {
  const [what, setWhat] = useState<What>("price");
  const [us, setUs] = useState(false); // "Price moves one way" on US stocks (waiting orders are NSE only)
  const [view, setView] = useState<View>("live");
  const [heavy, setHeavy] = useState(90);
  const [near, setNear] = useState(2);
  const [group, setGroup] = useState<Group>("ALL");
  const [side, setSide] = useState<Side>("ALL");
  const [query, setQuery] = useState("");
  const [days, setDays] = useState(10);
  const [day, setDay] = useState("");

  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(STORE) || "null");
      if (saved?.what === "orders") setWhat("orders");
      setUs(saved?.us === true);
      if (saved?.view === "live" || saved?.view === "past") setView(saved.view);
      if (typeof saved?.heavy === "number") setHeavy(saved.heavy);
      if (typeof saved?.near === "number") setNear(saved.near);
      if (DAY_CHOICES.includes(saved?.days)) setDays(saved.days);
    } catch {
      /* private mode or an old value */
    }
  }, []);
  useEffect(() => {
    try {
      localStorage.setItem(STORE, JSON.stringify({ what, us, view, heavy, near, days }));
    } catch {
      /* private mode */
    }
  }, [what, us, view, heavy, near, days]);

  const heavyQ = Math.max(55, Math.min(100, heavy || 90));
  const nearQ = Math.max(0.1, Math.min(20, near || 2));
  const keep = useCallback(
    (kind: OneSidedKind, s: "BUY" | "SELL", symbol: string) =>
      (group === "ALL" || GROUP_OF[kind] === group) && (side === "ALL" || s === side) && matchesText(query, symbol),
    [group, side, query]
  );

  return (
    <section className="rounded-xl border border-slate-800 bg-card p-4">
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          <Scale size={15} className="text-accentSky" />
          {what === "price" ? "One-sided stocks: the price moves one way all day" : "One-sided orders: locked at a circuit, or one side holding the orders"}
          <NewTag id={what === "price" ? "scalp-one-way" : "scalp-one-sided"} />
        </h2>
        <div className="ml-auto inline-flex rounded-md ring-1 ring-inset ring-slate-700" role="group" aria-label="Live or past days">
          {(["live", "past"] as View[]).map((v) => (
            <button
              key={v}
              type="button"
              aria-pressed={view === v}
              onClick={() => setView(v)}
              className={clsx("min-h-9 px-3 text-xs font-semibold", view === v ? "bg-accentSky text-on-accent" : "text-slate-300 hover:bg-white/5")}
            >
              {v === "live" ? "Live now" : "Past days"}
            </button>
          ))}
        </div>
      </div>
      <div className="mb-2 flex flex-wrap items-center gap-2" role="group" aria-label="What one-sided means">
        {(
          [
            ["price", "Price moves one way"],
            ["orders", "Waiting orders"],
          ] as [What, string][]
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            aria-pressed={what === id}
            onClick={() => setWhat(id)}
            className={clsx(
              "min-h-9 rounded-md px-3 text-xs font-semibold ring-1 ring-inset",
              what === id ? "bg-accentSky/15 text-accentSky ring-accentSky/50" : "text-slate-300 ring-slate-700 hover:bg-white/5"
            )}
          >
            {label}
          </button>
        ))}
        {what === "price" ? (
          <span className="ml-2 inline-flex flex-wrap items-center gap-2" role="group" aria-label="Market to read">
            <span className="text-xs text-slate-400">Market</span>
            {[false, true].map((m) => (
              <button
                key={String(m)}
                type="button"
                aria-pressed={us === m}
                onClick={() => setUs(m)}
                className={clsx(
                  "min-h-9 rounded-md px-3 text-xs font-semibold ring-1 ring-inset",
                  us === m ? "bg-accentSky text-on-accent ring-accentSky" : "text-slate-300 ring-slate-600 hover:bg-white/5"
                )}
              >
                {m ? "US stocks" : "NSE stocks"}
              </button>
            ))}
            <NewTag id="one-way-us" />
          </span>
        ) : null}
      </div>
      {what === "price" ? (
        <OneWay key={us ? "us" : "nse"} us={us} view={view} days={days} setDays={setDays} dayChoices={DAY_CHOICES} armed={armed} arming={arming} onArm={onArm} onArmMany={onArmMany} paused={paused} />
      ) : (
        <>
      <GuideBar lesson="buyers-sellers" terms={["one_sided", "circuit", "orders_waiting", "arm"]} className="mb-2" />
      <Explain
        className="mb-3"
        lead="Stocks where nearly every waiting order is on one side, the extreme being a stock locked at its upper or lower circuit. Read from the Most active scan; nothing here places an order."
      >
        Groups, strongest first: Locked = only buyers (sellers) waiting and the price at the upper (lower) circuit; Only one
        side waiting = no orders at all on the other side, but the circuit price is not known or the price is not at it;
        Near a circuit = the price within the % you set of it; One side heavy = buyers (sellers) hold at least the % you set of
        the waiting quantity. Elsewhere on this page a book with no orders on one side reads as &quot;unknown&quot; (often a bad
        quote); here it is shown. Live now reads the Most active scan&apos;s last pass (it scans by itself every few minutes while
        NSE is open). Past days reads its saved scans (kept from 2 Nov 2026): when each stock first went one-sided, how long
        it stayed, and the price move after, signed the way the orders pointed (+ = up after buyers, down after sellers): 30
        and 60 minutes later, at the day&apos;s last scan and at the next saved day&apos;s last scan. Circuit prices are read from
        Groww&apos;s quote when it gives them; scans saved before this tab have none. A locked stock may not fill: an order can sit
        in the queue until the lock breaks. Arm puts a stock on a bot&apos;s Trade list; it orders only on that bot&apos;s signal.
      </Explain>

      <FilterRow status={null}>
        <SelectFilter label="Show" value={group} onChange={(v) => setGroup(v as Group)} options={GROUPS} className="w-48" />
        <SelectFilter
          label="Side"
          value={side}
          onChange={(v) => setSide(v as Side)}
          options={[
            { value: "ALL", label: "Buyers and sellers" },
            { value: "BUY", label: "Buyers ↑" },
            { value: "SELL", label: "Sellers ↓" },
          ]}
          className="w-40"
        />
        <NumberFilter label="One side heavy at" value={heavy} onChange={setHeavy} suffix="%" step={1} min={55} max={100} className="w-36" />
        <NumberFilter label="Near a circuit within" value={near} onChange={setNear} suffix="%" step={0.5} min={0.1} max={20} className="w-36" />
        {view === "past" ? (
          <>
            <SelectFilter
              label="Days"
              value={String(days)}
              onChange={(v) => {
                setDays(Number(v));
                setDay("");
              }}
              options={DAY_CHOICES.map((d) => ({ value: String(d), label: `Last ${d} saved days` }))}
              className="w-40"
            />
          </>
        ) : null}
        <TextFilter value={query} onChange={setQuery} />
      </FilterRow>

      {view === "live" ? (
        <LiveView heavy={heavyQ} near={nearQ} keep={keep} armed={armed} arming={arming} onArm={onArm} onArmMany={onArmMany} paused={paused} />
      ) : (
        <>
          <PastView heavy={heavyQ} near={nearQ} days={days} day={day} setDay={setDay} keep={keep} armed={armed} arming={arming} onArm={onArm} onArmMany={onArmMany} />
          <OneSidedBacktest heavy={heavyQ} near={nearQ} />
        </>
      )}
        </>
      )}
    </section>
  );
}

type Keep = (kind: OneSidedKind, side: "BUY" | "SELL", symbol: string) => boolean;
type LiveKey = "symbol" | "kind" | "ltp" | "change" | "buy" | "sell" | "share" | "circuit" | "value" | "rvol" | "read";

function LiveView({
  heavy, near, keep, armed, arming, onArm, onArmMany, paused,
}: { heavy: number; near: number; keep: Keep; paused: boolean } & Omit<Props, "paused">) {
  const [data, setData] = useState<OneSidedLive | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setData(await api.oneSided({ heavy, near }));
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not read the scan");
    }
  }, [heavy, near]);
  useEffect(() => {
    void load();
    const id = setInterval(() => void load(), data?.running ? 5_000 : POLL_MS);
    return () => clearInterval(id);
  }, [load, data?.running]);

  const scanNow = async () => {
    setBusy(true);
    try {
      await api.scalpActiveScan();
      await load();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not start the scan");
    } finally {
      setBusy(false);
    }
  };

  const ticks = useTicks();
  const filtered = useMemo(
    () => (data?.rows ?? []).filter((r) => keep(r.kind, r.side, r.symbol) && ticks.shows(r.symbol)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [data?.rows, keep, ticks.only, ticks.ticked]
  );
  const rank: Record<OneSidedKind, number> = {
    LOCKED_UP: 0, LOCKED_DOWN: 0, ONLY_BUYERS: 1, ONLY_SELLERS: 1, NEAR_UP: 2, NEAR_DOWN: 2, HEAVY_BUY: 3, HEAVY_SELL: 3,
  };
  const { sorted: rows, sort, onSort } = useSort<OneSidedRow, LiveKey>(filtered, (r, k) => {
    switch (k) {
      case "symbol": return r.symbol;
      case "kind": return -rank[r.kind];
      case "ltp": return r.ltp;
      case "change": return r.change_pct;
      case "buy": return r.buy_qty;
      case "sell": return r.sell_qty;
      case "share": return r.buy_pct;
      case "circuit": return r.side === "BUY" ? r.to_upper_pct : r.to_lower_pct;
      case "value": return r.value_cr;
      case "rvol": return r.rvol;
      case "read": return r.read_at;
    }
  });
  const paged = usePaged(rows, "scalp.onesided.live.pageSize");
  const counts = useMemo(() => {
    const out: Record<Group, number> = { ALL: 0, LOCKED: 0, ONLY: 0, NEAR: 0, HEAVY: 0 };
    for (const r of data?.rows ?? []) {
      out.ALL += 1;
      out[GROUP_OF[r.kind]] += 1;
    }
    return out;
  }, [data?.rows]);

  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
        <span aria-live="polite">
          {data
            ? data.running
              ? "The Most active scan is running…"
              : data.as_of
                ? `Most active scan of ${clock(data.as_of)}: ${data.scanned} stocks read, ${counts.ALL} one-sided (${counts.LOCKED} locked, ${counts.ONLY} one side only, ${counts.NEAR} near a circuit, ${counts.HEAVY} heavy)`
                : "No Most active scan yet today."
            : "Loading…"}
        </span>
        {data?.auto ? (
          <span className="text-slate-500">· auto scan {data.auto.on ? `every ${data.auto.every_min} min` : "off"} (Most active tab)</span>
        ) : null}
        <button
          type="button"
          onClick={() => void scanNow()}
          disabled={busy || data?.running || paused || data?.connected === false}
          title={paused ? "Scans are paused at the top of the page" : data?.connected === false ? "Log in to Groww first (Settings → Broker keys)" : undefined}
          className="ml-auto inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
        >
          {busy || data?.running ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} Scan now
        </button>
      </div>
      {data?.closed_day ? (
        <p className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
          No stock&apos;s price changed on the day of this scan, so the market was closed (a holiday). Its leftover orders are not shown.
        </p>
      ) : null}
      {data && !data.closed_day && data.scanned > 0 && data.with_circuit === 0 ? (
        <p className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
          Groww&apos;s quote gave no circuit prices in this scan, so a locked stock shows as &quot;Only buyers / sellers waiting&quot; and
          nothing shows as near a circuit.
        </p>
      ) : null}
      {error ? <p className="mb-2 text-xs text-loss">{error}</p> : null}
      {data?.error && !error ? (
        <p className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">{data.error}</p>
      ) : null}
      {rows.length === 0 ? (
        <p className="py-4 text-center text-xs text-slate-500">
          {data?.as_of ? "No one-sided stock matches these filters in the last scan." : "Nothing to show until the Most active scan has run."}
        </p>
      ) : (
        <div className="overflow-x-auto" ref={paged.anchor}>
          {onArmMany ? <TickBar ticks={ticks} onArm={onArmMany} /> : null}
          <Pager p={paged} className="mb-2" />
          <table className="w-full text-sm">
            <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-2">
              <tr>
                {onArmMany ? <TickHead ticks={ticks} symbols={rows.map((r) => r.symbol)} /> : null}
                <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                <SortTh label="Group" k="kind" sort={sort} onSort={onSort} text title="Strongest first: locked, one side only, near a circuit, heavy" />
                <SortTh label="Price" k="ltp" sort={sort} onSort={onSort} num />
                <SortTh label="Day move" k="change" sort={sort} onSort={onSort} num title="vs yesterday's close" />
                <SortTh label="Buy waiting" k="buy" sort={sort} onSort={onSort} num title="Total buy quantity waiting (Groww)" />
                <SortTh label="Sell waiting" k="sell" sort={sort} onSort={onSort} num title="Total sell quantity waiting (Groww)" />
                <SortTh label="Buyers %" k="share" sort={sort} onSort={onSort} num title="Buy quantity ÷ all waiting quantity" />
                <SortTh label="Circuit" k="circuit" sort={sort} onSort={onSort} num title="Upper / lower circuit and how far the price is from the one on its side" />
                <SortTh label="Money ₹ cr" k="value" sort={sort} onSort={onSort} num />
                <SortTh label="Vol vs usual" k="rvol" sort={sort} onSort={onSort} num />
                <SortTh label="Read" k="read" sort={sort} onSort={onSort} text title="When this stock's order book was read" />
                <th className="px-1 pb-2 text-right font-medium">Arm</th>
              </tr>
            </thead>
            <tbody>
              {paged.shown.map((r) => (
                <tr key={r.symbol} className="whitespace-nowrap border-t border-slate-800/70 [&>td]:px-2">
                  {onArmMany ? <TickCell ticks={ticks} symbol={r.symbol} /> : null}
                  <td className="py-1.5 font-semibold text-slate-100">
                    <GrowwLink symbol={r.symbol} />
                  </td>
                  <td className="py-1.5">
                    <KindChip kind={r.kind} label={r.label} />
                  </td>
                  <td className="py-1.5 text-right tabular-nums">{r.ltp?.toFixed(2) ?? "—"}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums", tone(r.change_pct))}>{pct(r.change_pct)}</td>
                  <td className="py-1.5 text-right tabular-nums">{qty(r.buy_qty)}</td>
                  <td className="py-1.5 text-right tabular-nums">{qty(r.sell_qty)}</td>
                  <td className="py-1.5 text-right tabular-nums">{r.buy_pct == null ? "—" : `${r.buy_pct.toFixed(1)}%`}</td>
                  <td
                    className="py-1.5 text-right tabular-nums text-slate-300"
                    title={r.upper_circuit || r.lower_circuit ? `Upper ${r.upper_circuit ?? "—"} (${pct(r.to_upper_pct)} away) · lower ${r.lower_circuit ?? "—"} (${pct(r.to_lower_pct)} away)` : "Groww gave no circuit price"}
                  >
                    {r.side === "BUY"
                      ? r.upper_circuit != null ? `↑ ${r.upper_circuit.toFixed(2)} · ${Math.abs(r.to_upper_pct ?? 0).toFixed(2)}%` : "—"
                      : r.lower_circuit != null ? `↓ ${r.lower_circuit.toFixed(2)} · ${Math.abs(r.to_lower_pct ?? 0).toFixed(2)}%` : "—"}
                  </td>
                  <td className="py-1.5 text-right tabular-nums">{r.value_cr == null ? "—" : r.value_cr.toFixed(1)}</td>
                  <td className="py-1.5 text-right tabular-nums">{r.rvol == null ? "—" : `${r.rvol.toFixed(1)}×`}</td>
                  <td className="py-1.5 text-[11px] text-slate-500">{clock(r.read_at) ?? "—"}</td>
                  <ArmCell symbol={r.symbol} armedOn={armed.get(r.symbol.toUpperCase()) ?? []} arming={arming === r.symbol} onArm={() => onArm(r.symbol)} />
                </tr>
              ))}
            </tbody>
          </table>
          <Pager p={paged} className="mt-2" />
        </div>
      )}
    </div>
  );
}

type PastKey = "day" | "symbol" | "kind" | "first" | "minutes" | "price" | "a30" | "a60" | "close" | "best" | "worst" | "next";

function PastView({
  heavy, near, days, day, setDay, keep, armed, arming, onArm, onArmMany,
}: { heavy: number; near: number; days: number; day: string; setDay: (d: string) => void; keep: Keep } & Omit<Props, "paused">) {
  const [data, setData] = useState<OneSidedPast | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    setBusy(true);
    api
      .oneSidedPast({ days, heavy, near, day: day || undefined })
      .then((d) => {
        if (live) {
          setData(d);
          setError(null);
        }
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "Could not read the saved scans"))
      .finally(() => live && setBusy(false));
    return () => {
      live = false;
    };
  }, [days, heavy, near, day]);

  const ticks = useTicks();
  const filtered = useMemo(
    () => (data?.rows ?? []).filter((r) => keep(r.kind, r.side, r.symbol) && ticks.shows(r.symbol)),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [data?.rows, keep, ticks.only, ticks.ticked]
  );
  const { sorted: rows, sort, onSort } = useSort<OneSidedPastRow, PastKey>(filtered, (r, k) => {
    switch (k) {
      case "day": return r.day;
      case "symbol": return r.symbol;
      case "kind": return r.kind;
      case "first": return `${r.day} ${r.first_at}`;
      case "minutes": return r.minutes;
      case "price": return r.price;
      case "a30": return r.after_30;
      case "a60": return r.after_60;
      case "close": return r.close_pct;
      case "best": return r.best_pct;
      case "worst": return r.worst_pct;
      case "next": return r.next_day_pct;
    }
  });
  const paged = usePaged(rows, "scalp.onesided.past.pageSize");
  const dayList = data?.days ?? [];

  const download = () =>
    csv(
      `one-sided-${day || `last-${days}-days`}.csv`,
      ["day", "symbol", "side", "group", "first_at", "last_at", "minutes", "scans", "price", "buyers_pct", "after_30_pct", "after_60_pct", "close_pct", "best_pct", "worst_pct", "next_day", "next_day_pct"],
      rows.map((r) => [r.day, r.symbol, r.side, r.label, r.first_at, r.last_at, r.minutes, r.scans, r.price, r.buy_pct, r.after_30, r.after_60, r.close_pct, r.best_pct, r.worst_pct, r.next_day ?? "", r.next_day_pct])
    );

  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
        <label className="inline-flex items-center gap-1.5">
          Day
          <select
            value={day}
            onChange={(e) => setDay(e.target.value)}
            className="min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100"
          >
            <option value="">All of these days</option>
            {dayList.map((d) => (
              <option key={d.day} value={d.day}>
                {d.day} ({d.stocks})
              </option>
            ))}
          </select>
        </label>
        {busy ? <Loader2 size={14} className="animate-spin" aria-label="Reading the saved scans" /> : null}
        <span aria-live="polite">{data ? `${filtered.length} shown of ${data.rows.length} one-sided stock-days` : null}</span>
        <button
          type="button"
          onClick={download}
          disabled={!rows.length}
          className="ml-auto inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
        >
          <Download size={14} /> CSV
        </button>
      </div>
      {error ? <p className="mb-2 text-xs text-loss">{error}</p> : null}
      {data?.answer?.length ? (
        <ul className="mb-3 list-disc space-y-0.5 pl-5 text-xs text-slate-300">
          {data.answer.map((a) => (
            <li key={a}>{a}</li>
          ))}
          {(data.left_out ?? []).map((d) => (
            <li key={d.day} className="text-slate-500">
              {d.day} left out: {d.why}.
            </li>
          ))}
        </ul>
      ) : null}
      {data?.summary?.length ? (
        <div className="mb-3 overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-2 [&_th]:pb-2 [&_th]:font-medium">
              <tr>
                <th className="text-left">Group</th>
                <th className="text-right">Times</th>
                <th className="text-right" title="Ended the day the way the orders pointed">Kept going to the close</th>
                <th className="text-right">Avg 60 min after</th>
                <th className="text-right">Avg at the close</th>
                <th className="text-right" title="Kept going the way the orders pointed by the next saved day's last scan">Next day kept going</th>
                <th className="text-right">Avg next day</th>
              </tr>
            </thead>
            <tbody>
              {data.summary.map((s) => (
                <tr key={s.kind} className="whitespace-nowrap border-t border-slate-800/70 [&>td]:px-2 [&>td]:py-1.5">
                  <td>
                    <KindChip kind={s.kind} label={s.label} />
                  </td>
                  <td className="text-right tabular-nums">{s.count}</td>
                  <td className="text-right tabular-nums">{s.kept_going_pct == null ? "—" : `${s.kept_going_pct}%`}</td>
                  <td className={clsx("text-right tabular-nums", tone(s.avg_after_60))}>{pct(s.avg_after_60)}</td>
                  <td className={clsx("text-right tabular-nums", tone(s.avg_close_pct))}>{pct(s.avg_close_pct)}</td>
                  <td className="text-right tabular-nums">{s.next_day_up_pct == null ? "—" : `${s.next_day_up_pct}%`}</td>
                  <td className={clsx("text-right tabular-nums", tone(s.avg_next_day_pct))}>{pct(s.avg_next_day_pct)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {rows.length === 0 ? (
        <p className="py-4 text-center text-xs text-slate-500">{busy ? "Reading the saved scans…" : "No one-sided stock matches these filters."}</p>
      ) : (
        <div className="overflow-x-auto" ref={paged.anchor}>
          {onArmMany ? <TickBar ticks={ticks} onArm={onArmMany} /> : null}
          <Pager p={paged} className="mb-2" />
          <table className="w-full text-sm">
            <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-2">
              <tr>
                {onArmMany ? <TickHead ticks={ticks} symbols={[...new Set(rows.map((r) => r.symbol))]} /> : null}
                <SortTh label="Day" k="day" sort={sort} onSort={onSort} text />
                <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                <SortTh label="Strongest group" k="kind" sort={sort} onSort={onSort} text />
                <SortTh label="First seen" k="first" sort={sort} onSort={onSort} text title="The first saved scan it was one-sided in, to the last" />
                <SortTh label="Lasted" k="minutes" sort={sort} onSort={onSort} num title="Minutes from the first to the last one-sided read, and how many scans" />
                <SortTh label="Price then" k="price" sort={sort} onSort={onSort} num />
                <SortTh label="30 min" k="a30" sort={sort} onSort={onSort} num title="Move 30 minutes after the first read, + = the way the orders pointed" />
                <SortTh label="60 min" k="a60" sort={sort} onSort={onSort} num />
                <SortTh label="Close" k="close" sort={sort} onSort={onSort} num title="At the day's last saved scan" />
                <SortTh label="Best" k="best" sort={sort} onSort={onSort} num />
                <SortTh label="Worst" k="worst" sort={sort} onSort={onSort} num />
                <SortTh label="Next day" k="next" sort={sort} onSort={onSort} num title="At the next saved day's last scan" />
                <th className="px-1 pb-2 text-right font-medium">Arm</th>
              </tr>
            </thead>
            <tbody>
              {paged.shown.map((r) => (
                <tr key={`${r.day}-${r.symbol}-${r.side}`} className="whitespace-nowrap border-t border-slate-800/70 [&>td]:px-2">
                  {onArmMany ? <TickCell ticks={ticks} symbol={r.symbol} /> : null}
                  <td className="py-1.5 text-slate-400">{r.day}</td>
                  <td className="py-1.5 font-semibold text-slate-100">
                    <GrowwLink symbol={r.symbol} />
                  </td>
                  <td className="py-1.5">
                    <KindChip kind={r.kind} label={r.label} />
                  </td>
                  <td className="py-1.5 tabular-nums">
                    {r.first_at}
                    {r.last_at !== r.first_at ? <span className="text-slate-500"> → {r.last_at}</span> : null}
                  </td>
                  <td className="py-1.5 text-right tabular-nums">
                    {r.minutes} min<span className="ml-1 text-[11px] text-slate-500">({r.scans})</span>
                  </td>
                  <td className="py-1.5 text-right tabular-nums">{r.price.toFixed(2)}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums", tone(r.after_30))}>{pct(r.after_30)}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums", tone(r.after_60))}>{pct(r.after_60)}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums font-semibold", tone(r.close_pct))}>{pct(r.close_pct)}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums", tone(r.best_pct))}>{pct(r.best_pct)}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums", tone(r.worst_pct))}>{pct(r.worst_pct)}</td>
                  <td className={clsx("py-1.5 text-right tabular-nums", tone(r.next_day_pct))} title={r.next_day ? `Last scan of ${r.next_day}` : undefined}>
                    {pct(r.next_day_pct)}
                  </td>
                  <ArmCell symbol={r.symbol} armedOn={armed.get(r.symbol.toUpperCase()) ?? []} arming={arming === r.symbol} onArm={() => onArm(r.symbol)} />
                </tr>
              ))}
            </tbody>
          </table>
          <Pager p={paged} className="mt-2" />
        </div>
      )}
    </div>
  );
}
