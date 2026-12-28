"use client";

import DayCapTick from "@/components/Terminal/DayCapTick";
import WithArmedTick from "@/components/Scalp/WithArmedTick";
import PriceBasisPick from "@/components/Terminal/PriceBasisPick";
import { priceBasis } from "@/lib/priceBasis";
import { useState } from "react";
import { History, Loader2 } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { resolveScanSymbols, type ScanList } from "@/components/Scalp/ScanLists";
import { smaApi, type AutoArmBody } from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { lastClosedWeekdays } from "@/lib/tradingDays";
import { PICK_TIMES } from "@/lib/pickWindow";
import { PickPriceRange, priceRangeText, usePriceRange } from "./PickPriceRange";
import { TRADE_LIST_MAX } from "@/lib/limits";

const DAYS = [1, 2, 3, 5, 10, 15, 20, 30];
const STEPS = [1, 2, 3, 5, 10, 15, 30];
// The longest range one replay run takes (replay.MAX_RANGE_DAYS).
const MAX_SPAN = 90;

type Props = {
  bot: number;
  live: boolean;
  lists: ScanList[];
  side: "BOTH" | "LONG" | "SHORT";
  armed: Map<string, string[]>;
  /** The live scan's "fresh cross within" choice, played the same way here. */
  crossWithin?: number;
  /** The bot's signal is a plain SMA side (the "fresh cross" choice applies). */
  plainSma?: boolean;
};

/**
 * The Bot-ready scan on past days (backend auto_arm.READY): each old day is played like a live one. Every few minutes
 * the same question is asked of every stock ("would this bot trade it right now?"); the first time the answer is yes
 * the stock is armed on the replayed bot, which then trades it by its own rules. Practice money only: nothing is armed
 * for real and no order is sent.
 */
export function BotReadyBacktest({ bot, live, lists, side, armed, crossWithin = 0, plainSma = false }: Props) {
  const [enterNow, setEnterNow] = useState(true);
  const [dayCap, setDayCap] = useState(true);
  // Off here: an armed stock is traded as it is, not asked whether the bot is ready for it.
  const [withArmed, setWithArmed] = useState(false);
  const [days, setDays] = useState(5);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [first, setFirst] = useState("09:30");
  const [last, setLast] = useState("14:30");
  const [every, setEvery] = useState(5);
  const [maxDay, setMaxDay] = useState(10);
  // Sent every time (0 = no bound), so the Scalp alerts' own auto-arm price range never applies here by default.
  const [price, setPrice] = usePriceRange("sma.botready.price");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);

  // Bot 5 has no replay player of its own (replays play Bots 1-4).
  const playable = bot >= 1 && bot <= 4;

  const run = async () => {
    setBusy(true);
    setNote(null);
    try {
      if (days === -1) {
        const span = (Date.parse(to) - Date.parse(from)) / 86_400_000;
        if (!from || !to || !(span >= 0)) throw new Error("Pick a From date on or before the To date.");
        if (span > MAX_SPAN) throw new Error(`At most ${MAX_SPAN} calendar days (about 60 trading days) in one run.`);
        if (to > lastClosedWeekdays(1)[0]) throw new Error("The To date cannot be after the last finished trading day.");
      }
      if (first > last) throw new Error("The first time must be before the last.");
      const range = days === -1 ? [from, to] : lastClosedWeekdays(days);
      const universe = await resolveScanSymbols(lists, armed.keys());
      if (!universe.length) throw new Error("No stocks in the picked lists.");
      const body: AutoArmBody & { speed: number } = {
        date: range[0],
        end_date: range[range.length - 1],
        universe: universe.slice(0, 250),
        source: "READY",
        first,
        last,
        every_min: every,
        minutes: 5,
        play_handoffs: true,
        day_cap: dayCap,
        with_armed: withArmed,
        price_basis: priceBasis(),
        max_day: maxDay,
        side: side === "LONG" ? "UP" : side === "SHORT" ? "DOWN" : "BOTH",
        bot,
        speed: 300,
        price_min: price[0],
        price_max: price[1],
        ready_enter: enterNow,
        ready_cross: plainSma ? crossWithin : 0,
      };
      const g = await gateBacktest(bot, {
        label: `Bot-ready backtest, ${range[0]} → ${range[range.length - 1]}, ${universe.length} stocks`,
        queue: { path: "/api/replay/auto-arm", payload: body },
      });
      if (g !== "go") {
        setNote({ ok: g === "queued", text: gateNote(g, bot) ?? "" });
        return;
      }
      const info = await smaApi.replayAutoArm(body);
      const extra = info.notes?.length ? ` Note: ${info.notes.join(" ")}` : "";
      setNote({
        ok: true,
        text: `Started on Bot ${bot}: ${range[0]} → ${range[range.length - 1]}, ${universe.length} stocks${priceRangeText(price) ? ` (${priceRangeText(price)})` : ""}. It first loads the old candles (a few minutes for a long list), then plays each day. The trades, and each day's stocks with the minute they became ready, land in the terminal's Backtests tab.${extra}`,
      });
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start the backtest" });
    } finally {
      setBusy(false);
    }
  };

  const select = "min-h-9 rounded-md border border-slate-700 bg-black/30 px-2 text-xs text-slate-100";
  return (
    <div className="mt-3 rounded-lg border border-slate-800 bg-black/20 p-3 text-xs text-slate-300">
      <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
        <History size={14} className="text-accentSky" /> Test it on past days (backtest) <NewTag id="bot-ready-backtest" />
      </h3>
      <p className="mt-1 max-w-4xl text-slate-400">
        The scan above only reads this moment. This plays old days the same way: every few minutes it asks the same question of every
        stock in the lists and arms a stock on Bot {bot} the first time the bot would trade it. With &quot;Enter as soon as a stock is
        armed&quot; ticked the trade opens that same minute, on the side the bot&apos;s own reading gave; unticked, the stock waits for the
        bot&apos;s next signal. The bot&apos;s own stop and exits close it.{plainSma && crossWithin > 0 ? ` Only a fresh SMA cross counts (within ${crossWithin} candles, as set above).` : ""} Practice
        money only; nothing is armed for real.
      </p>
      <div className="mt-3 flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1">
          <span className="text-slate-400">Days</span>
          <select className={select} value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {DAYS.map((n) => (
              <option key={n} value={n}>
                Last {n} trading day{n === 1 ? "" : "s"}
              </option>
            ))}
            <option value={-1}>Pick dates…</option>
          </select>
        </label>
        {days === -1 ? (
          <>
            <label className="flex flex-col gap-1">
              <span className="text-slate-400">From</span>
              <input type="date" className={select} value={from} onChange={(e) => setFrom(e.target.value)} />
            </label>
            <label className="flex flex-col gap-1">
              <span className="text-slate-400">To</span>
              <input type="date" className={select} value={to} onChange={(e) => setTo(e.target.value)} />
            </label>
          </>
        ) : null}
        <label className="flex flex-col gap-1">
          <span className="text-slate-400">Scan from</span>
          <select className={select} value={first} onChange={(e) => setFirst(e.target.value)}>
            {PICK_TIMES.filter((t) => t <= "15:00").map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-slate-400">Last scan at</span>
          <select className={select} value={last} onChange={(e) => setLast(e.target.value)}>
            {PICK_TIMES.filter((t) => t <= "15:15").map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-slate-400">Scan every</span>
          <select className={select} value={every} onChange={(e) => setEvery(Number(e.target.value))}>
            {STEPS.map((n) => (
              <option key={n} value={n}>
                {n} min
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-slate-400">Arm at most (a day)</span>
          <input
            type="number"
            min={1}
            max={TRADE_LIST_MAX}
            value={maxDay}
            onChange={(e) => setMaxDay(Math.min(TRADE_LIST_MAX, Math.max(1, Math.round(Number(e.target.value)) || 1)))}
            className={`${select} w-20`}
          />
        </label>
        <PickPriceRange value={price} onChange={setPrice} what="when the scan first asks that day" className={select} />
        <label className="flex min-h-9 items-center gap-2">
          <input type="checkbox" checked={enterNow} onChange={(e) => setEnterNow(e.target.checked)} className="accent-[#26A69A]" />
          Enter as soon as a stock is armed <NewTag id="bot-ready-enter" />
        </label>
        <WithArmedTick bot={bot} on={withArmed} onChange={setWithArmed} />
        <DayCapTick on={dayCap} onChange={setDayCap} />
        <PriceBasisPick />
        <button
          type="button"
          onClick={() => void run()}
          disabled={busy || live || !playable}
          className="flex min-h-9 items-center gap-2 rounded-md border border-slate-600 px-3 text-xs font-semibold text-slate-100 hover:bg-slate-800 disabled:opacity-50"
        >
          {busy ? <Loader2 size={13} className="animate-spin" /> : <History size={13} />} Backtest past days
        </button>
      </div>
      {live ? <p className="mt-2 text-amber-300">Bot {bot} is LIVE, and a LIVE bot cannot run a backtest. Pick a practice bot above.</p> : null}
      {!playable ? <p className="mt-2 text-amber-300">Backtests play Bots 1 to 4. Pick one of them above.</p> : null}
      {note ? (
        <p className={`mt-2 ${note.ok ? "text-profit" : "text-loss"}`} role="status">
          {note.text}{" "}
          {note.ok ? (
            <a className="text-accentSky underline" href={`/terminal/?desk=${bot === 1 ? "live" : `bot${bot}`}`}>
              Open the terminal
            </a>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}
