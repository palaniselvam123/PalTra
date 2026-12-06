"use client";

/**
 * Fixed stocks + auto-arm (backend exact_arm.py; owner's request, 6 Dec 2026): keep the stocks you back-tested armed on
 * their own bot, and let the Trend quality auto-arm add more stocks that meet the conditions on ANOTHER bot with a copy
 * of the same settings. The fixed stocks' P&L then stays exactly what they make alone: the auto-arm never picks them,
 * and nothing the extra stocks do (loss limit, trade cap, hand-offs) reaches them. "Check" lists what still has to
 * change. Arming and settings only, PAPER bots only: no order is placed from here.
 */
import clsx from "clsx";
import { CheckCircle2, Loader2, Pin, XCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { resolveScanSymbols, type ScanList } from "@/components/Scalp/ScanLists";
import {
  smaApi, type ArmTarget, type BotSummary, type Desk, type ExactArmCheck, type ReplayRun, type ScalpAlerts,
} from "@/lib/smaApi";
import { lastClosedWeekdays } from "@/lib/tradingDays";

const BOTS = [1, 2, 3, 4, 5] as const;
const DESK_OF: Record<number, Desk> = { 1: "live", 2: "bot2", 3: "bot3", 4: "bot4", 5: "bot5" };
const DAY_CHOICES = [1, 3, 5, 10, 20] as const;
const MAX_DAY_CHOICES = [3, 5, 10, 15, 20] as const;
type FixedFrom = "list" | "run";
type PickBy = "ready" | "trend";

function cleanNames(text: string): string[] {
  const out: string[] = [];
  for (const raw of text.replace(/[,;\n]/g, " ").split(/\s+/)) {
    const name = raw.trim().toUpperCase();
    if (name && !out.includes(name)) out.push(name);
  }
  return out;
}

export function FixedAutoArm({ lists, armed, minutes }: { lists: ScanList[]; armed: Iterable<string>; minutes: number }) {
  const [bots, setBots] = useState<BotSummary[]>([]);
  const [runs, setRuns] = useState<ReplayRun[]>([]);
  const [alerts, setAlerts] = useState<ScalpAlerts | null>(null);
  const [fixedBot, setFixedBot] = useState(1);
  const [extraBot, setExtraBot] = useState(4);
  const [from, setFrom] = useState<FixedFrom>("run");
  const [runId, setRunId] = useState<number | null>(null);
  const [typed, setTyped] = useState("");
  const [pickBy, setPickBy] = useState<PickBy>("ready");
  const [maxDay, setMaxDay] = useState(10);
  const [days, setDays] = useState(5);
  const [check, setCheck] = useState<ExactArmCheck | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [b, r, a] = await Promise.all([smaApi.bots(), smaApi.replayRuns(100), smaApi.scalpAlerts()]);
    setBots(b);
    setRuns(r.filter((x) => x.status === "FINISHED" && (x.symbols?.length ?? 0) > 0));
    setAlerts(a);
    if (a.arm_exclude?.length) setTyped((t) => t || a.arm_exclude!.join(", "));
  }, []);
  useEffect(() => {
    load().catch((e) => setError(e instanceof Error ? e.message : "Could not load the bots"));
  }, [load]);

  const run = runs.find((r) => r.id === runId) ?? null;
  const botOf = (n: number) => bots.find((b) => b.bot === n);
  const fixed = useMemo(() => {
    if (from === "run") return (run?.symbols ?? []).map((s) => s.toUpperCase());
    return cleanNames(typed);
  }, [from, run, typed]);

  const doCheck = useCallback(async () => {
    setError(null);
    try {
      setCheck(await smaApi.exactArmCheck(fixedBot, extraBot, fixed, from === "run" ? runId : null));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not check");
    }
  }, [fixedBot, extraBot, fixed, from, runId]);
  useEffect(() => {
    if (fixed.length) void doCheck();
  }, [doCheck, fixed.length]);

  const act = async (key: string, work: () => Promise<string>) => {
    setBusy(key);
    setError(null);
    setNote(null);
    try {
      setNote(await work());
      await load();
      await doCheck();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That did not work");
    } finally {
      setBusy(null);
    }
  };

  const fixBot = botOf(fixedBot);
  const extra = botOf(extraBot);
  const liveRefused = (n: number) => botOf(n)?.mode === "LIVE";

  const copySettings = () =>
    act("copy", async () => {
      if (liveRefused(extraBot)) throw new Error(`Bot ${extraBot} is LIVE: switch it to PAPER first.`);
      if (!window.confirm(`Replace Bot ${extraBot}'s strategy settings with Bot ${fixedBot}'s? Its Trade list stays.`)) return "Not copied.";
      const got = await smaApi.copySettings(DESK_OF[fixedBot], DESK_OF[extraBot], false);
      return `Copied: ${got.changed.length} setting(s) changed on Bot ${extraBot}.`;
    });
  const unlockWallet = () => act("wallet", async () => {
    await smaApi.walletLock(false);
    return "Practice wallet unlocked.";
  });
  const armFixed = () =>
    act("arm", async () => {
      if (liveRefused(fixedBot)) throw new Error(`Bot ${fixedBot} is LIVE: arm its stocks by hand from the terminal.`);
      const have = new Set((fixBot?.armed ?? []).map((s) => s.toUpperCase()));
      const todo = fixed.filter((s) => !have.has(s));
      for (const s of todo) await smaApi.setTradeSymbolOn(fixedBot as ArmTarget, s, true, "Fixed stocks", false);
      return todo.length ? `Armed ${todo.length} fixed stock(s) on Bot ${fixedBot}.` : "All fixed stocks were already armed.";
    });
  const saveAutoArm = () =>
    act("save", async () => {
      if (extraBot === fixedBot) throw new Error("Pick another bot for the extra stocks.");
      if (liveRefused(extraBot)) throw new Error(`Bot ${extraBot} is LIVE: the auto-arm only arms PAPER bots.`);
      await smaApi.saveScalpAlerts({
        arm_exclude: fixed, arm_strong_on: true, arm_strong_bot: extraBot, arm_strong_ready: pickBy === "ready",
        arm_max_day: maxDay,
      });
      return `Saved: the Trend quality auto-arm adds extra stocks to Bot ${extraBot} and never picks your ${fixed.length} fixed stocks.`;
    });
  const backtestBoth = () =>
    act("backtest", async () => {
      if (!fixed.length) throw new Error("Pick the fixed stocks first.");
      if (extraBot === fixedBot) throw new Error("Pick another bot for the extra stocks.");
      if (liveRefused(fixedBot) || liveRefused(extraBot)) throw new Error("Backtests need both bots in PAPER.");
      const range = from === "run" && run ? [run.start_date, run.end_date] : (() => {
        const d = lastClosedWeekdays(days);
        return [d[0], d[d.length - 1]];
      })();
      const universe = (await resolveScanSymbols(lists, armed)).filter((s) => !fixed.includes(s.toUpperCase()));
      if (!universe.length) throw new Error("The card's stock lists have no stocks besides the fixed ones.");
      const a = await smaApi.replayStart(range[0], "09:15", 300, range[1], fixed, fixedBot, false, true, undefined,
        { run_note: "Fixed stocks (fixed stocks + auto-arm)" });
      const b = await smaApi.replayAutoArm({
        date: range[0], end_date: range[1], universe: universe.slice(0, 250), source: "TREND", first: "09:30", last: "14:30",
        every_min: 5, minutes, bot: extraBot, speed: 300, play_handoffs: true, max_day: maxDay,
        ready_strong: pickBy === "ready", exclude: fixed,
      });
      return `Started: fixed stocks on Bot ${fixedBot} (run #${a.run_id ?? "…"}) and extra stocks on Bot ${extraBot} ` +
        `(run #${b.run_id ?? "…"}), ${range[0]} to ${range[1]}. Watch them in the terminal's Backtests tab; the fixed ` +
        `stocks' run is the one to compare with your earlier backtest.`;
    });

  const sel = "h-8 rounded-md border border-slate-700 bg-surface2 px-2 text-xs text-slate-100";
  const btn = "inline-flex h-8 items-center gap-1 rounded-md border border-violet-400/40 px-3 text-xs text-violet-200 disabled:opacity-50";
  const failing = new Set((check?.items ?? []).filter((i) => !i.ok).map((i) => i.key));

  return (
    <section id="trend-fixed-arm" className="mb-4 rounded-xl border border-violet-400/30 bg-violet-400/[0.04] p-4 text-xs">
      <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
        <Pin size={15} className="text-violet-300" aria-hidden /> Fixed stocks + auto-arm <NewTag id="trend-fixed-arm" />
      </h3>
      <p className="mt-1 max-w-4xl leading-relaxed text-slate-300">
        Keep the stocks you back-tested on their own bot, and let the auto-arm add more stocks that meet the conditions on
        another bot with the same settings. The fixed stocks then make exactly what they make alone: the auto-arm never
        picks them, and the extra stocks&apos; loss limit, trade cap and hand-offs never reach them. PAPER bots only; no
        order is placed from here.
      </p>

      <div className="mt-3 flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-slate-400">Fixed stocks from
          <select className={sel} value={from} onChange={(e) => setFrom(e.target.value as FixedFrom)}>
            <option value="run">A backtest run</option>
            <option value="list">Typed / a bot&apos;s Trade list</option>
          </select>
        </label>
        {from === "run" ? (
          <label className="flex flex-col gap-1 text-slate-400">Backtest run
            <select className={clsx(sel, "max-w-[22rem]")} value={runId ?? ""} onChange={(e) => {
              const id = Number(e.target.value) || null;
              setRunId(id);
              const r = runs.find((x) => x.id === id);
              const b = Number(r?.settings?.bot ?? 0);
              if (b >= 1 && b <= 4) setFixedBot(b);
            }}>
              <option value="">Pick a run…</option>
              {runs.map((r) => (
                <option key={r.id} value={r.id}>
                  #{r.id} · Bot {String(r.settings?.bot ?? 1)} · {r.start_date}{r.end_date !== r.start_date ? ` → ${r.end_date}` : ""} ·{" "}
                  {r.symbols.length} stocks
                </option>
              ))}
            </select>
          </label>
        ) : (
          <label className="flex flex-col gap-1 text-slate-400">Fixed stocks
            <span className="flex gap-1">
              <input className={clsx(sel, "w-72")} value={typed} onChange={(e) => setTyped(e.target.value)}
                placeholder="SBIN, TCS, …" aria-label="Fixed stocks" />
              <button type="button" className={btn} onClick={() => setTyped((fixBot?.armed ?? []).join(", "))}>
                Use Bot {fixedBot}&apos;s Trade list
              </button>
            </span>
          </label>
        )}
        <label className="flex flex-col gap-1 text-slate-400">Fixed stocks on
          <select className={sel} value={fixedBot} onChange={(e) => setFixedBot(Number(e.target.value))}>
            {BOTS.slice(0, 4).map((n) => <option key={n} value={n}>{botOf(n)?.name || `Bot ${n}`} ({botOf(n)?.mode ?? "PAPER"})</option>)}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-slate-400">Extra stocks on
          <select className={sel} value={extraBot} onChange={(e) => setExtraBot(Number(e.target.value))}>
            {BOTS.map((n) => (
              <option key={n} value={n} disabled={n === fixedBot}>{botOf(n)?.name || `Bot ${n}`} ({botOf(n)?.mode ?? "PAPER"})</option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-slate-400">Arm an extra stock when
          <select className={sel} value={pickBy} onChange={(e) => setPickBy(e.target.value as PickBy)}>
            <option value="ready">Strong trend and the bot would trade it now</option>
            <option value="trend">Strong trend (the Alerts tab&apos;s rule)</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-slate-400">At most a day
          <select className={sel} value={maxDay} onChange={(e) => setMaxDay(Number(e.target.value))}>
            {MAX_DAY_CHOICES.map((n) => <option key={n} value={n}>{n} stocks</option>)}
          </select>
        </label>
        {from !== "run" && (
          <label className="flex flex-col gap-1 text-slate-400">Backtest
            <select className={sel} value={days} onChange={(e) => setDays(Number(e.target.value))}>
              {DAY_CHOICES.map((n) => <option key={n} value={n}>Last {n} trading day{n > 1 ? "s" : ""}</option>)}
            </select>
          </label>
        )}
      </div>
      <p className="mt-2 text-slate-500">
        {fixed.length ? `${fixed.length} fixed stock(s): ${fixed.slice(0, 12).join(", ")}${fixed.length > 12 ? " …" : ""}` : "No fixed stocks picked yet."}
        {extra && ` · Bot ${extraBot} has ${extra.armed.length} armed now.`}
      </p>

      {check && (
        <div className="mt-3 rounded-lg border border-slate-800 p-3">
          <p className={clsx("font-semibold", check.ok ? "text-profit" : "text-amber-300")}>
            {check.ok_live ? "Ready: the fixed stocks will make exactly what they make alone."
              : check.ok ? "Backtests will match exactly. For live trading, change the items marked live."
              : `${check.to_change} thing(s) to change for an exact match:`}
          </p>
          <ul className="mt-2 space-y-1">
            {check.items.map((i) => (
              <li key={i.key} className="flex gap-2">
                {i.ok ? <CheckCircle2 size={14} className="mt-0.5 shrink-0 text-profit" aria-label="ok" />
                  : <XCircle size={14} className="mt-0.5 shrink-0 text-loss" aria-label="to change" />}
                <span>
                  <b className="text-slate-200">{i.title}</b>
                  {i.live_only && <span className="ml-1 rounded bg-slate-700/50 px-1 text-[10px] text-slate-300">live</span>}
                  <span className="text-slate-400"> — {i.now}</span>
                  {!i.ok && <span className="block text-slate-300">{i.fix}</span>}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className={btn} disabled={!!busy || !fixed.length} onClick={() => void doCheck()}>Check again</button>
        {failing.has("same_settings") && (
          <button type="button" className={btn} disabled={!!busy} onClick={() => void copySettings()}>
            {busy === "copy" && <Loader2 size={13} className="animate-spin" />} Copy Bot {fixedBot}&apos;s settings to Bot {extraBot}
          </button>
        )}
        {failing.has("wallet") && (
          <button type="button" className={btn} disabled={!!busy} onClick={() => void unlockWallet()}>
            {busy === "wallet" && <Loader2 size={13} className="animate-spin" />} Unlock the wallet
          </button>
        )}
        {failing.has("fixed_armed") && (
          <button type="button" className={btn} disabled={!!busy || !fixed.length} onClick={() => void armFixed()}>
            {busy === "arm" && <Loader2 size={13} className="animate-spin" />} Arm the fixed stocks on Bot {fixedBot}
          </button>
        )}
        <button type="button" className={btn} disabled={!!busy || !fixed.length} onClick={() => void saveAutoArm()}>
          {busy === "save" && <Loader2 size={13} className="animate-spin" />} Save the auto-arm (live)
        </button>
        <button type="button" disabled={!!busy || !fixed.length} onClick={() => void backtestBoth()}
          className="inline-flex h-8 items-center gap-1 rounded-md bg-violet-500 px-3 text-xs font-medium text-white disabled:opacity-50">
          {busy === "backtest" && <Loader2 size={13} className="animate-spin" />} Backtest both
        </button>
      </div>
      {alerts?.arm_strong_on && alerts.arm_exclude?.length ? (
        <p className="mt-2 text-slate-500">
          Live now: the auto-arm adds strong-trend stocks to Bot {alerts.arm_strong_bot} and keeps {alerts.arm_exclude.length} fixed
          stock(s) out.
        </p>
      ) : null}
      {note && <p className="mt-2 text-profit">{note}</p>}
      {error && <p className="mt-2 text-loss">{error}</p>}
    </section>
  );
}
