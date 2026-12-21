"use client";

import { SAVE_BUTTON } from "@/components/Settings/BotsOverview";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import clsx from "clsx";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { NewTag } from "@/components/ui/NewTag";
import { inr, smaApi, type AllBotsGuard as Guard, type PnlDashRun, type SafetyNetAuto, type SafetyNetTry, type SafetyNetRule } from "@/lib/smaApi";
import { LevelBox, UnitSwitch, type LevelUnit } from "@/components/Settings/CapitalLevel";
import { SafetyNetBest, ruleText } from "@/components/Settings/SafetyNetBest";

const input = "min-h-9 w-28 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100";
const num = (v: string) => Math.max(0, Number(v) || 0);
/** ₹ → % of capital, 3 decimals; "0" without capital. */
const toPct = (rs: number, cap: number) => (cap > 0 ? String(Math.round((rs / cap) * 100 * 1000) / 1000) : "0");
const toRs = (pct: number, cap: number) => String(Math.round((pct * cap) / 100));
type Mode = "AUTO" | "STEPS";
type Rule = SafetyNetRule;

/**
 * All bots: a profit safety net on the day's live P&L (MTM = closed + open, before charges) of Bots 1-4, and a loss
 * quit (all_bots_guard.py). Automatic (the default choice here) works the numbers out from the bots' own last days:
 * once today is up 2 × a usual good day it may not end in a loss, from 8 × half the best is kept, and an optional
 * loss quit at 4 ×. "My own numbers" keeps the two typed steps. Either one panics every bot for the day, like the day
 * target. "Try it on past days" plays the net on the bots' market days or a backtest run (read-only).
 */
export function ProfitSafetyNet() {
  const [guard, setGuard] = useState<Guard | null>(null);
  const [on, setOn] = useState(false);
  const [mode, setMode] = useState<Mode>("AUTO");
  const [autoLoss, setAutoLoss] = useState(true);
  const [stop, setStop] = useState("");
  const [start, setStart] = useState("5000");
  const [keep, setKeep] = useState("70");
  const [start2, setStart2] = useState("10000");
  const [keep2, setKeep2] = useState("75");
  const [from, setFrom] = useState("");
  const [strongAt, setStrongAt] = useState("");
  const [strongRs, setStrongRs] = useState("");
  const [strongKeep, setStrongKeep] = useState("50");
  const [unit, setUnit] = useState<LevelUnit>("RS");
  const [stopPct, setStopPct] = useState("");
  const [startPct, setStartPct] = useState("");
  const [start2Pct, setStart2Pct] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback((fill: boolean) => {
    smaApi
      .allBotsGuard()
      .then((g) => {
        setGuard(g);
        if (fill) {
          setOn(Boolean(g.trail));
          // A net switched on with typed numbers stays on them; otherwise Automatic is offered first (the typed numbers
          // stay under "My own numbers").
          setMode(g.trail_mode === "AUTO" || !g.trail ? "AUTO" : "STEPS");
          setAutoLoss(g.auto_loss ?? true);
          setStop(String(g.stop || 0));
          setStart(String(g.trail_start ?? 5000));
          setKeep(String(g.trail_keep ?? 70));
          setStart2(String(g.trail_start2 ?? 0));
          setKeep2(String(g.trail_keep2 ?? 75));
          setFrom(g.trail_from ?? "");
          setStrongAt(g.trail_strong_at ?? "");
          setStrongRs(g.trail_strong_rs ? String(g.trail_strong_rs) : "");
          setStrongKeep(String(g.trail_strong_keep ?? 50));
          setUnit(g.unit ?? "RS");
          setStopPct(String(g.stop_pct || 0));
          setStartPct(String(g.trail_start_pct || 0));
          setStart2Pct(String(g.trail_start2_pct || 0));
        }
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    load(true);
    const poll = setInterval(() => load(false), 10000);
    return () => clearInterval(poll);
  }, [load]);

  const cap = guard?.capital ?? 0;

  /** Fill my own numbers given in ₹: both the ₹ and the % boxes (from the capital), so the unit picked keeps showing them. */
  const fillRs = (r: Rule) => {
    setOn(true);
    setMode("STEPS");
    setStop(String(r.stop));
    setStart(String(r.start));
    setKeep(String(r.keep));
    setStart2(String(r.start2));
    setKeep2(String(r.start2 > 0 ? r.keep2 : 75));
    setFrom(r.from ?? "");
    setStrongAt(r.strong_at ?? "");
    setStrongRs(r.strong_rs ? String(r.strong_rs) : "");
    setStrongKeep(String(r.strong_keep ?? 50));
    setStopPct(toPct(r.stop, cap));
    setStartPct(toPct(r.start, cap));
    setStart2Pct(toPct(r.start2, cap));
    // % of capital stays picked only while there is capital to read it against.
    if (unit === "PCT" && cap <= 0) setUnit("RS");
  };

  /** Switching ₹ ↔ % of capital carries the numbers across (from the capital), never leaving the new boxes empty. */
  const switchUnit = (u: LevelUnit) => {
    if (u === unit) return;
    if (cap > 0) {
      if (u === "PCT") {
        setStopPct(toPct(num(stop), cap));
        setStartPct(toPct(num(start), cap));
        setStart2Pct(toPct(num(start2), cap));
      } else {
        setStop(toRs(num(stopPct), cap));
        setStart(toRs(num(startPct), cap));
        setStart2(toRs(num(start2Pct), cap));
      }
    }
    setUnit(u);
  };

  const useMine = () => {
    fillRs({ stop: 4000, start: 5000, keep: 70, start2: 10000, keep2: 75 });
    setNote("Filled in: quit at -₹4,000; from +₹5,000 keep 70 %, from +₹10,000 keep 75 %. Press Save.");
  };

  /** "Find the best numbers" → "Use these": my own numbers (found in ₹), filled in the unit picked; Save applies them. */
  const useBest = (r: Rule) => {
    fillRs(r);
    setNote(`Filled in: ${ruleText(r)}. Press Save to apply.`);
  };

  /** The suggested emergency loss quit alone: only the loss box changes (Automatic reads it too). */
  const useLoss = (rs: number) => {
    setStop(String(rs));
    setStopPct(toPct(rs, cap));
    if (unit === "PCT" && cap <= 0) setUnit("RS");
    setNote(`Filled in: quit at -${inr(rs, 0)}. The other numbers are as they were. Press Save to apply.`);
  };

  const s1 = unit === "PCT" ? (num(startPct) * cap) / 100 : num(start);
  const k1 = Number(keep) || 70;
  const s2 = unit === "PCT" ? (num(start2Pct) * cap) / 100 : num(start2);
  const k2 = Number(keep2) || 75;
  const ownStop = unit === "PCT" ? (num(stopPct) * cap) / 100 : num(stop);

  const save = async () => {
    const pct = unit === "PCT";
    const a = pct ? num(startPct) : num(start);
    const b = pct ? num(start2Pct) : num(start2);
    if (on && mode === "STEPS" && a <= 0) return setNote("Set the profit that switches the safety net on.");
    if (mode === "STEPS" && b && b <= a) return setNote("The second step must start above the first (or 0 for none).");
    const hhmm = (x: string) => !x || (/^\d\d:\d\d$/.test(x) && x >= "09:15" && x <= "15:30");
    if (!hhmm(from.trim()) || !hhmm(strongAt.trim())) return setNote("Times must be HH:MM between 09:15 and 15:30, or empty for off.");
    const live = await smaApi.bots().then((x) => x.some((bot) => bot.mode === "LIVE")).catch(() => false);
    if (live && !window.confirm("A bot is LIVE. When the loss quit or the safety net is hit, every bot's real Groww positions are squared off. Save?"))
      return;
    setSaving(true);
    try {
      const g = await smaApi.saveProfitNet({
        stop: num(stop),
        trail: on,
        trail_mode: mode,
        auto_loss: autoLoss,
        unit,
        stop_pct: num(stopPct),
        trail_start_pct: num(startPct),
        trail_start2_pct: num(start2Pct),
        trail_start: num(start) || 5000,
        trail_keep: Math.min(99, Math.max(1, Number(keep) || 70)),
        trail_start2: num(start2),
        trail_keep2: Math.min(99, Math.max(1, Number(keep2) || 75)),
        trail_from: from.trim(),
        trail_strong_at: strongAt.trim(),
        trail_strong_rs: num(strongRs),
        trail_strong_keep: Math.min(99, Math.max(1, Number(strongKeep) || 50)),
      });
      setGuard(g);
      setNote(
        !on
          ? "Saved: safety net off."
          : mode === "AUTO" && !g.auto?.ready
            ? "Saved. The automatic net starts once it has enough days (see above); until then nothing closes."
            : "Saved. Watched every 5 s while NSE is open.",
      );
    } catch (err: unknown) {
      setNote(err instanceof Error ? err.message : "Could not save");
    } finally {
      setSaving(false);
    }
  };

  const total = guard?.total ?? 0;
  const auto = guard?.auto;
  const savedAuto = guard?.trail_mode === "AUTO";
  const example = (best: number) => (s2 && best >= s2 ? (best * k2) / 100 : (best * k1) / 100);
  const netNow = !guard?.trail
    ? "off"
    : guard.floor != null
      ? inr(guard.floor)
      : savedAuto
        ? auto?.ready && auto.start != null
          ? `not yet (from ${inr(auto.start)})`
          : "waiting for enough days"
        : `not yet (until ${inr(guard.trail_start)})`;
  const lossNow = guard?.effective?.stop ? `-${inr(guard.effective.stop)}` : "off";

  return (
    <SettingsCard
      id="all-bots-profit-net"
      title={
        <>
          All bots: profit safety net and loss quit <NewTag id="profit-safety-net" /> <NewTag id="auto-safety-net" />
        </>
      }
      tier="start"
      status={guard ? { on: Boolean(guard.trail || guard.effective?.stop), text: guard.trail ? (savedAuto ? "On · automatic" : "On") : undefined } : null}
      summary="Lets a good day run as far as it goes, and closes every bot before a good day turns into a loss. Automatic works the numbers out from your bots' own last 10 days, so there is nothing to type."
      help={
        <>
          The day&apos;s live P&amp;L (MTM) is today&apos;s closed trades plus the open trades of Bots 1-4, before charges. When a limit
          is hit, every bot is panic squared off (LIVE stops cancelled first) and stays stopped today, like the day target.
          <br />
          <br />
          <b>Automatic</b>: a usual good day is the middle value (median) of the best P&amp;L of your last 10 days with P&amp;L,
          counting the days that were up at some point (at least 3 are needed). Up to 2 × that, nothing happens: the day runs.
          From 2 × it, the day may not end in a loss: if the P&amp;L falls back to ₹0, every bot is closed. From 8 × it, half of the
          best is kept. The loss quit (tick box) closes everything if the day loses 4 × a usual good day. The numbers are worked
          out again every morning. Backtests size each replayed day from the run&apos;s own earlier days the same way.
          <br />
          <br />
          These multiples come from your own backtests (16 runs, about 300 days): this net closed 7 days early, 6 of them for
          more, 1 for a little less, and left every other day alone. Tighter nets (from 1.5 ×, or keeping 25-70 % of the best)
          cost lakhs against holding to the close, because your best days often dip first and climb later.
          <br />
          <br />
          <b>My own numbers</b>: once the profit reaches the first level, the net sits at the kept % of the best profit so far and
          only moves up; from the second level (0 = none) it keeps the second %. The loss quit here is the same setting as the
          day stop loss on the card above (saving here changes it there too). The best profit is kept for the day, also across a
          restart (read from the P&amp;L log).
        </>
      }
    >
      <label className="mt-3 flex min-h-9 items-center gap-2 text-sm font-semibold text-slate-100">
        <input type="checkbox" checked={on} onChange={(e) => setOn(e.target.checked)} className="h-4 w-4 accent-violet-400" />
        Safety net on
      </label>

      <div role="radiogroup" aria-label="How the safety net gets its numbers" className="mt-2 grid max-w-3xl gap-2 sm:grid-cols-2">
        <ModeChoice
          picked={mode === "AUTO"}
          onPick={() => setMode("AUTO")}
          title="Automatic (recommended)"
          text="Numbers from your bots' own last 10 days. Nothing to type."
        />
        <ModeChoice
          picked={mode === "STEPS"}
          onPick={() => setMode("STEPS")}
          title="My own numbers"
          text="Type the profit levels, the % of the best to keep and a loss quit."
        />
      </div>

      {mode === "AUTO" ? (
        <AutoPlan auto={auto} autoLoss={autoLoss} onAutoLoss={setAutoLoss} disabled={!on} ownStop={ownStop} />
      ) : (
        <>
          <UnitSwitch unit={unit} onChange={switchUnit} capital={cap} />
          <div className="mt-3 flex flex-wrap items-end gap-3">
            <LevelBox label="Quit at a loss of" unit={unit} rs={stop} pct={stopPct} onRs={setStop} onPct={setStopPct} capital={cap} />
            <LevelBox label="Once profit reaches" unit={unit} rs={start} pct={startPct} onRs={setStart} onPct={setStartPct} capital={cap} disabled={!on} />
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Keep (% of best)
              <input inputMode="decimal" value={keep} onChange={(e) => setKeep(e.target.value)} className={clsx(input, "w-20")} disabled={!on} />
            </label>
            <LevelBox label="From profit (0 = none)" unit={unit} rs={start2} pct={start2Pct} onRs={setStart2} onPct={setStart2Pct} capital={cap} disabled={!on} />
            <label className="flex flex-col gap-1 text-xs text-slate-400">
              Keep (% of best)
              <input inputMode="decimal" value={keep2} onChange={(e) => setKeep2(e.target.value)} className={clsx(input, "w-20")} disabled={!on || !s2} />
            </label>
            <button type="button" onClick={useMine} className="min-h-9 rounded-md px-3 text-xs text-slate-300 ring-1 ring-inset ring-white/15 hover:bg-white/5">
              Use -4,000 / 5,000 · 70 % / 10,000 · 75 %
            </button>
          </div>
          <NetOptions
            disabled={!on}
            from={from}
            onFrom={setFrom}
            strongAt={strongAt}
            onStrongAt={setStrongAt}
            strongRs={strongRs}
            onStrongRs={setStrongRs}
            strongKeep={strongKeep}
            onStrongKeep={setStrongKeep}
            earlyBest={guard?.strong_start_best ?? 0}
          />
          {on && s1 > 0 ? (
            <p className="mt-2 text-xs text-slate-400">
              Example: best {inr(s1)} → net {inr(example(s1))}
              {" · "}best {inr(s1 * 1.6)} → net {inr(example(s1 * 1.6))}
              {s2 ? (
                <>
                  {" · "}best {inr(s2 * 2)} → net {inr(example(s2 * 2))}
                </>
              ) : null}
            </p>
          ) : null}
        </>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button
          type="button"
          disabled={saving}
          onClick={save}
          data-bots-save className={SAVE_BUTTON}
        >
          Save
        </button>
        {note ? <p className="text-xs text-slate-400">{note}</p> : null}
      </div>

      {guard ? (
        <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-sm text-slate-300">
          <span>
            Live P&amp;L now:{" "}
            <span className={clsx("font-mono font-semibold", total > 0 ? "text-emerald-300" : total < 0 ? "text-rose-300" : "text-slate-200")}>
              {inr(total)}
            </span>
          </span>
          <span>
            Best today: <span className="font-mono">{inr(guard.peak ?? 0)}</span>
          </span>
          <span>
            Safety net: <span className="font-mono font-semibold text-amber-200">{netNow}</span>
          </span>
          <span>
            Loss quit: <span className="font-mono">{lossNow}</span>
          </span>
        </div>
      ) : null}
      {guard && guard.halted_bots.length > 0 && (guard.hit === "trail" || guard.hit === "stop") ? (
        <p role="status" className="mt-2 rounded-md border border-amber-400/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-100">
          {guard.reason} (Bots {guard.halted_bots.join(", ")}).
        </p>
      ) : null}

      <TryOnPastDays
        mode={mode}
        autoLoss={autoLoss}
        steps={{
          start: s1,
          keep: k1,
          start2: s2,
          keep2: k2,
          stop: ownStop,
          from: from.trim(),
          strong_at: strongAt.trim(),
          strong_rs: num(strongRs),
          strong_keep: Number(strongKeep) || 50,
        }}
        onUse={useBest}
        onLoss={useLoss}
      />
    </SettingsCard>
  );
}

/** The net's two options on "My own numbers" (all_bots_guard.net_extra). */
function NetOptions(p: {
  disabled: boolean;
  from: string;
  onFrom: (v: string) => void;
  strongAt: string;
  onStrongAt: (v: string) => void;
  strongRs: string;
  onStrongRs: (v: string) => void;
  strongKeep: string;
  onStrongKeep: (v: string) => void;
  earlyBest: number;
}) {
  const strongOn = Boolean(p.strongAt) && num(p.strongRs) > 0;
  return (
    <div className="mt-3 rounded-md border border-white/10 p-2 text-xs text-slate-300">
      <div className="flex items-center gap-1 font-semibold text-slate-100">
        Options <NewTag id="safety-net-options" link={false} />
      </div>
      <div className="mt-2 flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-slate-400">
          Close nothing before (HH:MM, empty = any time)
          <input value={p.from} onChange={(e) => p.onFrom(e.target.value)} placeholder="11:30" className={clsx(input, "w-24")} disabled={p.disabled} />
        </label>
        <label className="flex flex-col gap-1 text-slate-400">
          Strong start: if the best reaches (₹)
          <input inputMode="decimal" value={p.strongRs} onChange={(e) => p.onStrongRs(e.target.value)} placeholder="0 = off" className={clsx(input, "w-28")} disabled={p.disabled} />
        </label>
        <label className="flex flex-col gap-1 text-slate-400">
          by (HH:MM)
          <input value={p.strongAt} onChange={(e) => p.onStrongAt(e.target.value)} placeholder="10:30" className={clsx(input, "w-24")} disabled={p.disabled} />
        </label>
        <label className="flex flex-col gap-1 text-slate-400">
          then keep (% of best)
          <input inputMode="decimal" value={p.strongKeep} onChange={(e) => p.onStrongKeep(e.target.value)} className={clsx(input, "w-20")} disabled={p.disabled || !strongOn} />
        </label>
      </div>
      <p className="mt-1.5 text-slate-500">
        {p.from ? `Before ${p.from} the net closes nothing (the best still counts from the open; the loss quit still works). ` : ""}
        {strongOn
          ? `On a day whose best reaches ${inr(num(p.strongRs))} by ${p.strongAt}, the net keeps ${p.strongKeep} % of the best from then on instead of the % above. Today's best before ${p.strongAt}: ${inr(p.earlyBest)}.`
          : "Strong start off. A lower % lets strong days run; a higher % locks more of them."}
      </p>
    </div>
  );
}

function ModeChoice({ picked, onPick, title, text }: { picked: boolean; onPick: () => void; title: string; text: string }) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={picked}
      onClick={onPick}
      className={clsx(
        "rounded-lg px-3 py-2 text-left ring-1 ring-inset",
        picked ? "bg-accentSky/15 ring-accentSky/60" : "ring-white/15 hover:bg-white/5",
      )}
    >
      <span className={clsx("block text-sm font-semibold", picked ? "text-accentSky" : "text-slate-200")}>
        <span aria-hidden className="mr-1.5">{picked ? "●" : "○"}</span>
        {title}
      </span>
      <span className="mt-0.5 block text-xs text-slate-400">{text}</span>
    </button>
  );
}

/** The automatic numbers in plain words: a usual good day and what happens at 2 ×, 8 × and the loss quit. */
function AutoPlan({
  auto,
  autoLoss,
  onAutoLoss,
  disabled,
  ownStop,
}: {
  auto?: SafetyNetAuto;
  autoLoss: boolean;
  onAutoLoss: (v: boolean) => void;
  disabled: boolean;
  ownStop: number;
}) {
  if (!auto) return <p className="mt-3 text-xs text-slate-400">Reading your bots&apos; last days…</p>;
  const u = auto.usual ?? 0;
  return (
    <div className="mt-3 max-w-3xl rounded-lg border border-white/10 bg-black/20 p-3 text-sm text-slate-300">
      {auto.ready ? (
        <>
          <p>
            A usual good day for Bots 1-4: <b className="font-mono text-slate-100">{inr(u)}</b>{" "}
            <span className="text-xs text-slate-400">
              (the middle of the best P&amp;L of your last {auto.days.length} days; {auto.up_days} of them were up at some point)
            </span>
          </p>
          <ul className="mt-2 space-y-1.5">
            <li>
              <span className="font-semibold text-emerald-300">Up to {inr(auto.start ?? 0)}</span>: nothing happens, the day runs as far as it goes.
            </li>
            <li>
              <span className="font-semibold text-amber-200">Once today is up {inr(auto.start ?? 0)}</span> ({auto.start_x} × a usual good day): today can no
              longer end in a loss. If the P&amp;L falls back to ₹0, every bot is closed.
            </li>
            <li>
              <span className="font-semibold text-amber-200">Once today is up {inr(auto.start2 ?? 0)}</span> ({auto.big_x} ×): half of the best is kept. At a
              best of {inr((auto.start2 ?? 0) * 1.25)} it closes below {inr((auto.start2 ?? 0) * 1.25 * auto.keep2 / 100)}.
            </li>
          </ul>
          <label className="mt-2 flex min-h-9 items-center gap-2 text-sm">
            <input type="checkbox" checked={autoLoss} disabled={disabled} onChange={(e) => onAutoLoss(e.target.checked)} className="h-4 w-4 accent-violet-400" />
            Also quit if the day loses <b className="font-mono">{inr(auto.loss ?? 0)}</b> ({auto.loss_x} × a usual good day)
          </label>
          <p className="mt-1 text-xs text-slate-400">
            Worked out again every morning. A small loss is left alone on purpose: on your backtests most days that dipped came back.
          </p>
        </>
      ) : (
        <p>
          <b>Not ready yet.</b> It needs at least {auto.need_days} days that were up at some point among your last {auto.window} days
          with P&amp;L; it has {auto.up_days}. Until then the automatic net waits and nothing closes. Pick &quot;My own numbers&quot;
          to use typed numbers meanwhile.
        </p>
      )}
      {ownStop > 0 ? (
        <p className="mt-1 text-xs text-slate-400">
          Your ₹ loss quit of {inr(ownStop)} (the day stop loss card) still applies too; whichever is tighter closes first.
        </p>
      ) : null}
      {auto.days.length > 0 ? (
        <details className="mt-2 text-xs text-slate-400">
          <summary className="cursor-pointer text-sky-300">The days it read</summary>
          <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 font-mono">
            {auto.days.map((d) => (
              <li key={d.day}>
                {d.day}: best {inr(d.best)}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

/** The net played on past days (read-only): the bots' market days or one backtest run, against holding to the close. */
function TryOnPastDays({
  mode,
  autoLoss,
  steps,
  onUse,
  onLoss,
}: {
  mode: Mode;
  autoLoss: boolean;
  steps: Rule;
  onUse: (rule: Rule) => void;
  onLoss: (stop: number) => void;
}) {
  const [source, setSource] = useState<"market" | "replay">("replay");
  const [runs, setRuns] = useState<PnlDashRun[]>([]);
  const [run, setRun] = useState<number | null>(null);
  const [result, setResult] = useState<SafetyNetTry | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [everyDay, setEveryDay] = useState(false);
  const [played, setPlayed] = useState<string | null>(null);

  useEffect(() => {
    smaApi
      .pnlDashOptions()
      .then((o) => {
        const usable = o.runs.filter((r) => (r.days ?? 0) >= 5);
        setRuns(usable);
        setRun((cur) => cur ?? usable.find((r) => r.favorite)?.run_id ?? usable[0]?.run_id ?? null);
      })
      .catch(() => undefined);
  }, []);

  const resultRef = useRef<HTMLDivElement>(null);

  /** Play the net on the days. `picked` = a set from "Find the best numbers" (played as My own numbers at once, so its
   * day-by-day table shows without pressing Try it); else the numbers in the form. */
  const go = async (picked?: Rule) => {
    setBusy(true);
    setError(null);
    try {
      const out = await smaApi.tryProfitNet(
        picked
          ? { source, run: source === "replay" ? (run ?? undefined) : undefined, mode: "STEPS", ...picked }
          : mode === "AUTO"
          ? { source, run: source === "replay" ? (run ?? undefined) : undefined, mode, auto_loss: autoLoss }
          : {
              source,
              run: source === "replay" ? (run ?? undefined) : undefined,
              mode,
              start: steps.start,
              keep: steps.keep,
              start2: steps.start2,
              keep2: steps.keep2,
              stop: steps.stop,
              from: steps.from,
              strong_at: steps.strong_at,
              strong_rs: steps.strong_rs,
              strong_keep: steps.strong_keep,
            },
      );
      setResult(out);
      setPlayed(picked ? `the picked set: ${ruleText(picked)}` : null);
      if (picked) setTimeout(() => resultRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
    } catch (err: unknown) {
      setResult(null);
      setError(err instanceof Error ? err.message : "Could not try it");
    } finally {
      setBusy(false);
    }
  };

  const shown = useMemo(() => (result ? (everyDay ? result.rows : result.rows.filter((r) => r.kind)) : []), [result, everyDay]);
  const t = result?.totals;
  return (
    <section aria-labelledby="net-try-title" className="mt-4 max-w-4xl rounded-lg border border-white/10 p-3">
      <h3 id="net-try-title" className="text-sm font-semibold text-slate-100">
        Try it on past days
      </h3>
      <p className="mt-0.5 text-xs text-slate-400">
        Plays the numbers above ({mode === "AUTO" ? "automatic" : "your own"}, not saved) on each past day, minute by minute, against holding every trade
        to the close. Nothing is saved or ordered.
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-slate-300">
        <label className="flex items-center gap-1.5">
          <input type="radio" name="net-try-source" checked={source === "replay"} onChange={() => setSource("replay")} className="accent-violet-400" />
          A backtest run
        </label>
        <select
          aria-label="Backtest run"
          value={run ?? ""}
          onChange={(e) => {
            setRun(Number(e.target.value) || null);
            setSource("replay");
          }}
          className="min-h-9 max-w-xs rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100"
        >
          {runs.length === 0 ? <option value="">No backtest with 5+ days</option> : null}
          {runs.map((r) => (
            <option key={r.run_id} value={r.run_id}>
              {r.favorite ? "★ " : ""}#{r.run_id} · Bot {r.bot} · {r.first} to {r.last} · {r.days} days
            </option>
          ))}
        </select>
        <label className="ml-2 flex items-center gap-1.5">
          <input type="radio" name="net-try-source" checked={source === "market"} onChange={() => setSource("market")} className="accent-violet-400" />
          Your bots&apos; market days (Bots 1-4)
        </label>
        <button
          type="button"
          onClick={() => void go()}
          disabled={busy || (source === "replay" && !run)}
          className="min-h-9 rounded-md px-3 font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
        >
          {busy ? "Trying…" : "Try it"}
        </button>
      </div>
      {error ? <p className="mt-2 text-xs text-rose-300">{error}</p> : null}
      <SafetyNetBest
        source={source}
        run={run}
        onLoss={onLoss}
        onUse={(rule) => {
          onUse(rule);
          setEveryDay(true);
          void go(rule);
        }}
      />
      {result && t ? (
        <div className="mt-3 scroll-mt-24" ref={resultRef}>
          <h4 className="mb-1 text-sm font-semibold text-slate-100">
            Day by day{played ? `: ${played}` : result.mode === "AUTO" ? ": the automatic numbers" : ": the numbers in the form"}
          </h4>
          {t.judged === 0 ? (
            <p className="text-sm text-slate-300">
              No day could be judged: {result.mode === "AUTO" ? "the automatic net needs 3 earlier days that were up first." : "no day with P&L."}
            </p>
          ) : (
            <p className="text-sm text-slate-200">
              On {t.judged} days, holding every trade to the close made <b className="font-mono">{inr(t.hold)}</b>; with this net{" "}
              <b className="font-mono">{inr(t.with_net)}</b>{" "}
              <span className={clsx("font-mono font-semibold", t.diff > 0 ? "text-emerald-300" : t.diff < 0 ? "text-rose-300" : "text-slate-300")}>
                ({t.diff >= 0 ? "+" : ""}
                {inr(t.diff)})
              </span>
              . It closed {t.closed_early} day{t.closed_early === 1 ? "" : "s"} early: {t.better} for more, {t.worse} for less; the other days ran to the close.
              {t.waiting > 0 ? ` The first ${t.waiting} day${t.waiting === 1 ? "" : "s"} had too few earlier days to size the net and ran to the close.` : ""}
            </p>
          )}
          <label className="mt-2 flex items-center gap-1.5 text-xs text-slate-400">
            <input type="checkbox" checked={everyDay} onChange={(e) => setEveryDay(e.target.checked)} className="accent-violet-400" />
            Show every day (else only the days it closed early)
          </label>
          {shown.length > 0 ? (
            <div className="mt-2 overflow-x-auto">
              <table className="w-full min-w-[640px] text-left text-xs">
                <thead className="text-slate-400">
                  <tr>
                    <th className="py-1 pr-3 font-medium">Day</th>
                    {result.mode === "AUTO" ? <th className="py-1 pr-3 font-medium">Usual good day</th> : null}
                    <th className="py-1 pr-3 font-medium">Best</th>
                    <th className="py-1 pr-3 font-medium">Worst</th>
                    <th className="py-1 pr-3 font-medium">Held to the close</th>
                    <th className="py-1 pr-3 font-medium">With the net</th>
                    <th className="py-1 pr-3 font-medium">Closed at</th>
                  </tr>
                </thead>
                <tbody className="font-mono text-slate-200">
                  {shown.map((r) => {
                    const diff = r.result - r.close;
                    return (
                      <tr key={r.day} className="border-t border-white/5">
                        <td className="py-1 pr-3">{r.day}</td>
                        {result.mode === "AUTO" ? <td className="py-1 pr-3">{r.usual != null ? inr(r.usual) : "too few days"}</td> : null}
                        <td className="py-1 pr-3">{inr(r.best)}</td>
                        <td className="py-1 pr-3">{inr(r.low)}</td>
                        <td className="py-1 pr-3">{inr(r.close)}</td>
                        <td className={clsx("py-1 pr-3", diff > 0.5 ? "text-emerald-300" : diff < -0.5 ? "text-rose-300" : "")}>{inr(r.result)}</td>
                        <td className="py-1 pr-3 font-sans text-slate-400">
                          {r.kind === "net" ? `${r.closed_at} · net ${inr(r.net ?? 0)}` : r.kind === "loss" ? `${r.closed_at} · loss quit -${inr(r.loss ?? 0)}` : "held"}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="mt-2 text-xs text-slate-400">It closed no day early: every day ran to the close.</p>
          )}
          <p className="mt-2 text-[11px] text-slate-500">
            Before charges. Played on the P&amp;L logged once a minute; the live guard looks every 5 s, so a fast fall can close a little
            lower than shown.
          </p>
        </div>
      ) : null}
    </section>
  );
}
