"use client";

import DayCapTick from "@/components/Terminal/DayCapTick";
import WithArmedTick from "@/components/Scalp/WithArmedTick";
import PriceBasisPick from "@/components/Terminal/PriceBasisPick";
import { priceBasis } from "@/lib/priceBasis";
import Link from "next/link";
import clsx from "clsx";
import { FlaskConical, Loader2 } from "lucide-react";
import { useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { ResumePickRuns } from "@/components/Scalp/ResumePickRuns";
import { smaApi, type OneSidedPickBody } from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { PICK_TIMES } from "@/lib/pickWindow";
import { lastClosedWeekdays } from "@/lib/tradingDays";

const BOTS = [1, 2, 3, 4];
const DAY_CHOICES = [1, 5, 10, 15, 20, 30];
const TIMES = PICK_TIMES.filter((t) => t <= "15:00");
const GROUPS: { kinds: string[]; label: string }[] = [
  { kinds: ["LOCKED_UP", "LOCKED_DOWN"], label: "Locked at a circuit" },
  { kinds: ["ONLY_BUYERS", "ONLY_SELLERS"], label: "Only one side waiting" },
  { kinds: ["NEAR_UP", "NEAR_DOWN"], label: "Near a circuit" },
  { kinds: ["HEAVY_BUY", "HEAVY_SELL"], label: "One side heavy" },
];

/**
 * One-sided backtest (backend one_sided_picks.py): each past day's stocks that went one-sided in the saved Most active
 * scans, traded by a bot from the minute after that read. Practice money only; nothing is armed, no order is sent.
 * `heavy` / `near` start from the tab's own filters.
 */
export function OneSidedBacktest({ heavy, near }: { heavy: number; near: number }) {
  const init = lastClosedWeekdays(10);
  const [from, setFrom] = useState(init[0]);
  const [to, setTo] = useState(init[init.length - 1]);
  const [first, setFirst] = useState("09:15");
  const [last, setLast] = useState("14:30");
  const [groups, setGroups] = useState<Set<number>>(() => new Set([0, 1, 2, 3]));
  const [side, setSide] = useState<OneSidedPickBody["side"]>("BOTH");
  const [enter, setEnter] = useState<OneSidedPickBody["enter"]>("WAIT");
  const [topN, setTopN] = useState(10);
  const [qty, setQty] = useState(0);
  const [minValue, setMinValue] = useState(0);
  const [priceMin, setPriceMin] = useState(0);
  const [priceMax, setPriceMax] = useState(0);
  const [bot, setBot] = useState(1);
  const [playHandoffs, setPlayHandoffs] = useState(true);
  const [dayCap, setDayCap] = useState(true);
  const [withArmed, setWithArmed] = useState(true);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string; lines?: string[] } | null>(null);

  const lastDays = (n: number) => {
    const r = lastClosedWeekdays(n);
    setFrom(r[0]);
    setTo(r[r.length - 1]);
  };
  const flip = (i: number) =>
    setGroups((cur) => {
      const next = new Set(cur);
      if (next.has(i)) next.delete(i);
      else next.add(i);
      return next;
    });

  const run = async () => {
    setBusy(true);
    setNote(null);
    try {
      if (!from || !to || from > to) throw new Error("Pick a From date on or before the To date.");
      if (first > last) throw new Error("The first scan time must be before the last.");
      if (!groups.size) throw new Error("Tick at least one group.");
      const body: OneSidedPickBody = {
        date: from,
        end_date: to,
        first,
        last,
        groups: [...groups].sort().flatMap((i) => GROUPS[i].kinds),
        side,
        heavy: Math.max(55, Math.min(100, heavy)),
        near: Math.max(0.1, Math.min(20, near)),
        top_n: topN,
        qty,
        min_value_cr: minValue,
        price_min: priceMin,
        price_max: priceMax,
        enter,
        bot,
        play_handoffs: playHandoffs,
        day_cap: dayCap,
        with_armed: withArmed,
        price_basis: priceBasis(),
      };
      const g = await gateBacktest(bot, { label: `One-sided backtest, ${from} → ${to}`, queue: { path: "/api/replay/one-sided", payload: body } });
      if (g !== "go") {
        setNote({ ok: g === "queued", text: gateNote(g, bot) ?? "" });
        return;
      }
      const got = await smaApi.replayOneSided(body);
      setNote({
        ok: true,
        text: `Started on Bot ${bot}: ${from} → ${to}, ${got.days_with_picks ?? 0} day(s) with one-sided stocks. The run builds up in the terminal's Backtests tab; its Armed log lists each day's stocks, the minute each one went one-sided and why.`,
        lines: got.notes,
      });
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start the backtest" });
    } finally {
      setBusy(false);
    }
  };

  const select = "rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200";
  const field = "flex flex-col gap-1";
  const times = (value: string, set: (v: string) => void, label: string) => (
    <select value={value} onChange={(e) => set(e.target.value)} className={select} aria-label={label}>
      {TIMES.map((t) => (
        <option key={t} value={t}>
          {t}
        </option>
      ))}
    </select>
  );
  return (
    <details className="mt-4 rounded-lg border border-slate-800 p-3">
      <summary className="cursor-pointer text-sm font-semibold text-slate-200">
        <span className="inline-flex items-center gap-2">
          <FlaskConical size={14} aria-hidden className="text-accentSky" /> Backtest the one-sided stocks on past days <NewTag id="scalp-one-sided-backtest" link={false} />
        </span>
      </summary>
      <div className="mt-3 space-y-3">
        <ResumePickRuns kinds={["ONESIDED"]} label="One-sided" />
        <p className="max-w-3xl text-xs text-slate-400">
          What would a bot have made on the stocks that went one-sided? Each day&apos;s saved Most active scans are read in
          order, and each stock is traded only from the minute after the scan that first found it one-sided, so nothing is
          known in advance. The bot uses its own settings: stop, exits and square-off. Practice money only — nothing is armed
          and no order is sent.
        </p>

        <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
          <label className={field}>
            From
            <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} className={select} />
          </label>
          <label className={field}>
            To
            <input type="date" value={to} onChange={(e) => setTo(e.target.value)} className={select} />
          </label>
          <div className="flex flex-wrap items-center gap-1 self-end">
            {DAY_CHOICES.map((d) => (
              <button key={d} type="button" onClick={() => lastDays(d)} className="rounded px-1.5 py-1 text-[11px] text-slate-300 ring-1 ring-inset ring-slate-700 hover:bg-white/5">
                Last {d}
              </button>
            ))}
          </div>
          <label className={field}>
            Scans from
            {times(first, setFirst, "Scans from")}
          </label>
          <label className={field}>
            to
            {times(last, setLast, "Scans to")}
          </label>
        </div>

        <fieldset className="flex flex-wrap items-center gap-3 text-xs text-slate-300">
          <legend className="mb-1 text-xs text-slate-400">Groups that count</legend>
          {GROUPS.map((g, i) => (
            <label key={g.label} className="flex min-h-9 items-center gap-1.5">
              <input type="checkbox" checked={groups.has(i)} onChange={() => flip(i)} className="accent-violet-400" />
              {g.label}
            </label>
          ))}
          <span className="text-[11px] text-slate-400">
            One side heavy at {heavy}% and near a circuit within {near}%, from the filters above.
          </span>
        </fieldset>

        <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
          <label className={field}>
            Side
            <select value={side} onChange={(e) => setSide(e.target.value as typeof side)} className={select}>
              <option value="BOTH">Buyers or sellers</option>
              <option value="BUY">Buyers only</option>
              <option value="SELL">Sellers only</option>
            </select>
          </label>
          <label className={field} title="Wait: the stock is armed and the bot trades its own next signal. At once: the bot enters the minute after the read, with the orders or against them.">
            Entry
            <select value={enter} onChange={(e) => setEnter(e.target.value as typeof enter)} className={select}>
              <option value="WAIT">Arm it; the bot waits for its own signal</option>
              <option value="WITH">Enter at once, the orders&apos; way</option>
              <option value="AGAINST">Enter at once, against the orders (fade)</option>
            </select>
          </label>
          <label className={field} title="The first stocks found each day; within one scan the strongest group comes first, then the most money traded">
            Stocks a day at most
            <input type="number" min={1} max={50} value={topN} onChange={(e) => setTopN(Math.max(1, Math.min(50, Math.floor(Number(e.target.value) || 1))))} className={clsx(select, "w-16")} />
          </label>
          <label className={field} title="Money traded so far that day in the scan. 0 = any.">
            Money traded at least (₹ cr)
            <input type="number" min={0} value={minValue} onChange={(e) => setMinValue(Math.max(0, Number(e.target.value) || 0))} className={clsx(select, "w-24")} />
          </label>
          <label className={field} title="The last price in the scan. 0 = no lower bound.">
            Price from (₹)
            <input type="number" min={0} value={priceMin} onChange={(e) => setPriceMin(Math.max(0, Number(e.target.value) || 0))} className={clsx(select, "w-24")} />
          </label>
          <label className={field} title="The last price in the scan. 0 = no upper bound.">
            Price to (₹)
            <input type="number" min={0} value={priceMax} onChange={(e) => setPriceMax(Math.max(0, Number(e.target.value) || 0))} className={clsx(select, "w-24")} />
          </label>
        </div>

        <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
          <label className={field}>
            Trade them on
            <select value={bot} onChange={(e) => setBot(Number(e.target.value))} className={select}>
              {BOTS.map((b) => (
                <option key={b} value={b}>
                  Bot {b}&apos;s settings
                </option>
              ))}
            </select>
          </label>
          <label className={field} title="Shares for every stock; 0 = the bot's own quantity">
            Qty each (0 = bot&apos;s own)
            <input type="number" min={0} value={qty} onChange={(e) => setQty(Math.max(0, Math.floor(Number(e.target.value) || 0)))} className={clsx(select, "w-24")} />
          </label>
          <label className="flex min-h-9 items-center gap-1.5 self-end text-xs text-slate-200">
            <input type="checkbox" checked={playHandoffs} onChange={(e) => setPlayHandoffs(e.target.checked)} className="accent-violet-400" />
            Play hand-offs (Bot 2 / Bot 3)
          </label>
          <WithArmedTick bot={bot} on={withArmed} onChange={setWithArmed} />
          <DayCapTick on={dayCap} onChange={setDayCap} />
          <PriceBasisPick />
        </div>
        <p className="text-[11px] text-slate-400">
          A stock locked at a circuit can hardly be traded in real life (nobody is on the other side), so the backtest&apos;s
          fill there is kinder than live. Most active scans were saved from 2 Nov 2026; earlier days have nothing to read.
        </p>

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
