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
import { ScanListPicker, resolveScanSymbols, useScanLists } from "@/components/Scalp/ScanLists";
import { smaApi, type CrossPickBody } from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { PICK_TIMES } from "@/lib/pickWindow";
import { lastClosedWeekdays } from "@/lib/tradingDays";

const BOTS = [1, 2, 3, 4];
const DAY_CHOICES = [1, 5, 10, 15, 20, 30];
const TIMES = PICK_TIMES.filter((t) => t <= "15:00");
const SIZES = [1, 2, 3, 5, 10, 15] as const;
const STEPS = [5, 10, 15, 30, 60] as const;

/**
 * Cross scan backtest (backend cross_picks.py), one click: each day's saved Cross scans, or the same scan worked out from
 * that day's candles when none was saved; the chosen bot trades each stock only from the minute it was listed. Practice
 * money only; nothing is armed, no order is sent.
 */
export function CrossScanBacktest({ armed }: { armed: Map<string, string[]> }) {
  const init = lastClosedWeekdays(10);
  const [from, setFrom] = useState(init[0]);
  const [to, setTo] = useState(init[init.length - 1]);
  const [source, setSource] = useState<CrossPickBody["source"]>("BOTH");
  const [lists, setLists] = useScanLists("scalp.lists.crossBacktest", ["fno"]);
  const [first, setFirst] = useState("09:30");
  const [last, setLast] = useState("14:30");
  const [every, setEvery] = useState<CrossPickBody["every_min"]>(30);
  const [state, setState] = useState<CrossPickBody["state"]>("APPROACHING");
  const [side, setSide] = useState<CrossPickBody["side"]>("BOTH");
  const [within, setWithin] = useState(0);
  const [minutes, setMinutes] = useState<CrossPickBody["minutes"]>(5);
  const [topN, setTopN] = useState(10);
  const [qty, setQty] = useState(0);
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

  const run = async () => {
    setBusy(true);
    setNote(null);
    try {
      if (!from || !to || from > to) throw new Error("Pick a From date on or before the To date.");
      if (first > last) throw new Error("The first scan time must be before the last.");
      const universe = source === "SAVED" ? [] : await resolveScanSymbols(lists, armed.keys());
      const body: CrossPickBody = {
        date: from,
        end_date: to,
        universe,
        source,
        first,
        last,
        every_min: every,
        state,
        side,
        within_min: state === "CROSSED" ? 0 : within,
        minutes,
        top_n: topN,
        qty,
        price_min: priceMin,
        price_max: priceMax,
        bot,
        play_handoffs: playHandoffs,
        day_cap: dayCap,
        with_armed: withArmed,
        price_basis: priceBasis(),
      };
      const g = await gateBacktest(bot, { label: `Cross scan backtest, ${from} → ${to}`, queue: { path: "/api/replay/cross-scans", payload: body } });
      if (g !== "go") {
        setNote({ ok: g === "queued", text: gateNote(g, bot) ?? "" });
        return;
      }
      const got = await smaApi.replayCrossScans(body);
      const saved = got.saved_days ?? 0;
      const made = got.candle_days ?? 0;
      setNote({
        ok: true,
        text: `Started on Bot ${bot}: ${from} → ${to}. ${saved} day(s) use your saved Cross scans${made ? `, ${made} day(s) are worked out from the candles` : ""}. The run builds up in the terminal's Backtests tab; its Armed log lists each day's stocks, the minute each one was found and why.`,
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
  const times = (value: string, set: (v: string) => void) => (
    <select value={value} onChange={(e) => set(e.target.value)} className={select}>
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
          <FlaskConical size={14} aria-hidden className="text-accentSky" /> Backtest the Cross scan on past days <NewTag id="cross-scan-backtest" link={false} />
        </span>
      </summary>
      <div className="mt-3 space-y-3">
        <ResumePickRuns kinds={["CROSS"]} label="Cross scan" />
        <p className="max-w-3xl text-xs text-slate-400">
          What would the bot have made on the stocks the Cross scan listed? Each stock is traded only from the minute it was
          listed, so nothing is known in advance. A saved scan counts from the minute after it finished. The bot then waits for
          its own signal and uses its own settings, so a stock can get no trade, or one the other way. Practice money only —
          nothing is armed and no order is sent.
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
            Which scans
            <select value={source} onChange={(e) => setSource(e.target.value as typeof source)} className={select}>
              <option value="BOTH">My saved scans; work out the days without one</option>
              <option value="SAVED">My saved scans only</option>
              <option value="CANDLES">Work out every day from the candles</option>
            </select>
          </label>
          {source !== "SAVED" ? (
            <div className={field}>
              Stocks to scan (days worked out)
              <ScanListPicker value={lists} onChange={setLists} />
            </div>
          ) : null}
        </div>

        <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
          <label className={field}>
            Scans from
            {times(first, setFirst)}
          </label>
          <label className={field}>
            to
            {times(last, setLast)}
          </label>
          {source !== "SAVED" ? (
            <label className={field} title="How often a day without a saved scan is scanned. More often finds stocks sooner but takes longer to work out.">
              Scan every
              <select value={every} onChange={(e) => setEvery(Number(e.target.value) as typeof every)} className={select}>
                {STEPS.map((m) => (
                  <option key={m} value={m}>
                    {m} min
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <label className={field} title="Saved scans on another candle size are not used. Pick the size the bot trades on, or its crosses will not match the scan's.">
            Candle
            <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value) as typeof minutes)} className={select}>
              {SIZES.map((m) => (
                <option key={m} value={m}>
                  {m} min
                </option>
              ))}
            </select>
          </label>
          <label className={field} title="A bot trades a cross that happens after the stock is listed. One that has just crossed waits for its next signal.">
            Stocks
            <select value={state} onChange={(e) => setState(e.target.value as typeof state)} className={select}>
              <option value="APPROACHING">About to cross</option>
              <option value="CROSSED">Just crossed</option>
              <option value="ANY">Both</option>
            </select>
          </label>
          <label className={field}>
            Direction
            <select value={side} onChange={(e) => setSide(e.target.value as typeof side)} className={select}>
              <option value="BOTH">Both</option>
              <option value="BULLISH">Bullish</option>
              <option value="BEARISH">Bearish</option>
            </select>
          </label>
          {state !== "CROSSED" ? (
            <label className={field} title="0 = any">
              Crossing within (min)
              <input type="number" min={0} max={240} value={within} onChange={(e) => setWithin(Math.max(0, Math.min(240, Math.floor(Number(e.target.value) || 0))))} className={clsx(select, "w-20")} />
            </label>
          ) : null}
          <label className={field} title="The first stocks found each day; within one scan the soonest cross comes first">
            Stocks a day at most
            <input type="number" min={1} max={50} value={topN} onChange={(e) => setTopN(Math.max(1, Math.min(50, Math.floor(Number(e.target.value) || 1))))} className={clsx(select, "w-16")} />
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
          The day&apos;s list fills from the first scan on, so with a small number most stocks come from the first scan. Set
          &ldquo;Crossing within&rdquo; to keep only the stocks closest to a cross.
        </p>
        {source !== "SAVED" ? (
          <p className="text-[11px] text-slate-400">
            Days worked out use Bot 1&apos;s SMA periods, like the scan&apos;s own default. The first run on new days downloads every
            stock&apos;s candles, so it takes longer; they are kept for the next run.
          </p>
        ) : null}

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
