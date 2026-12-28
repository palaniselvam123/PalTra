"use client";

import { NewTag } from "@/components/ui/NewTag";
import { useEffect, useState } from "react";
import clsx from "clsx";
import { BellRing } from "lucide-react";
import { smaApi, type ScalpAlertCheck, type ScalpAlerts } from "@/lib/smaApi";

/**
 * The Scalp page's two Telegram alerts (backend/scalp_alerts.py): a strong up / down trend with 6-7 checks passed
 * (after each Trend quality scan) and buyers or sellers holding most of the waiting orders (after each Most active
 * scan). Alerts only: nothing is armed or ordered.
 */
export function ScalpAlertsCard() {
  const [view, setView] = useState<ScalpAlerts | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    smaApi
      .scalpAlerts()
      .then(setView)
      .catch((e) => setError(e instanceof Error ? e.message : "Could not load the alert settings"));
  }, []);

  const save = async (patch: Partial<Omit<ScalpAlerts, "recent" | "max_names" | "auto_arm" | "desk_link">> & { confirm_live?: boolean }) => {
    setBusy(true);
    setError(null);
    try {
      setView(await smaApi.saveScalpAlerts(patch));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save");
    } finally {
      setBusy(false);
    }
  };

  // "Force order when armed": with a LIVE bot allowed it means a real Groww order the moment a stock is armed, so it
  // asks for LIVE typed first (the server refuses it without confirm_live).
  const setForce = (key: "arm_strong_force" | "arm_pressure_force", on: boolean) => {
    if (!on || !view?.arm_live) {
      void save({ [key]: on });
      return;
    }
    const typed = window.prompt(
      "\"Also arm a LIVE bot\" is on: with this ticked, a LIVE bot places a real Groww order the moment a stock is auto-armed. Type LIVE to turn it on."
    );
    if ((typed ?? "").trim().toUpperCase() === "LIVE") void save({ [key]: true, confirm_live: true });
  };

  const box = "rounded-lg border p-3";
  const select = "h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-200";
  const time = (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });

  return (
    <section className="mb-4 rounded-xl border border-slate-800 bg-card p-4">
      <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold">
        <BellRing size={15} className="text-bot" /> Telegram alerts and auto-arm: strong trend, and buyers or sellers in control
      </h2>
      <p className="mb-3 max-w-3xl text-xs text-slate-500">
        Each stock alerts at most once a day per alert, during market hours only, to the Telegram set up on Settings. Information
        only: nothing is ordered. Tick &quot;Also arm them&quot; to put the same stocks on a bot&apos;s Trade list by themselves (a PAPER bot
        only; the bot then trades them on its own next signal). They ride on the scans, so keep the scan running (its Auto scan /
        Auto re-scan switch). Test the auto-arm on past days in the Backtest tab, &quot;Auto-arm replay&quot;.
      </p>
      {error ? <p className="mb-2 text-xs font-semibold text-amber-300">{error}</p> : null}
      {!view ? (
        <p className="text-xs text-slate-500">{error ? "" : "Loading…"}</p>
      ) : (
        <div className="grid gap-3 lg:grid-cols-2">
          <div className={clsx(box, view.strong_on ? "border-emerald-400/40 bg-emerald-400/[0.04]" : "border-slate-800")}>
            <label className="flex min-h-9 items-center gap-2 text-sm font-semibold text-slate-100">
              <input type="checkbox" checked={view.strong_on} disabled={busy} onChange={(e) => void save({ strong_on: e.target.checked })} className="accent-[#26A69A]" />
              Strong up or down trend
              <span className={clsx("ml-auto text-xs font-normal", view.strong_on ? "text-emerald-300" : "text-slate-500")}>{view.strong_on ? "On" : "Off"}</span>
            </label>
            <p className="mt-1 text-xs leading-relaxed text-slate-400">
              After each <b>Trend quality</b> scan: a stock that passes the strong-trend checklist. The message gives the price, how
              many of the 7 checks passed and which one it missed.
            </p>
            <div className="mt-2 flex flex-wrap items-end gap-3 text-xs text-slate-400">
              <label className="flex flex-col gap-1">
                Checks that must pass
                <select className={select} value={view.strong_min_checks} disabled={busy} onChange={(e) => void save({ strong_min_checks: Number(e.target.value) })}>
                  <option value={6}>6 of 7 (or all 7)</option>
                  <option value={7}>All 7 only</option>
                </select>
              </label>
              <label className="flex flex-col gap-1">
                Direction
                <select className={select} value={view.strong_side} disabled={busy} onChange={(e) => void save({ strong_side: e.target.value as ScalpAlerts["strong_side"] })}>
                  <option value="BOTH">Up and down</option>
                  <option value="UP">Up only</option>
                  <option value="DOWN">Down only</option>
                </select>
              </label>
            </div>
            <ArmRow
              label="Trend quality"
              on={view.arm_strong_on}
              bot={view.arm_strong_bot}
              busy={busy}
              today={view.auto_arm?.today.strong ?? []}
              onChange={(on, bot) => void save({ arm_strong_on: on, arm_strong_bot: bot })}
              force={Boolean(view.arm_strong_force)}
              onForce={(on) => setForce("arm_strong_force", on)}
            />
            {view.arm_strong_on ? <StackCondition view={view} busy={busy} select={select} save={save} /> : null}
            {view.arm_strong_on ? <ReadyCondition view={view} busy={busy} save={save} /> : null}
            <LastCheck row={view.last?.strong} scan="Trend quality" />
          </div>
          <div className={clsx(box, view.pressure_on ? "border-emerald-400/40 bg-emerald-400/[0.04]" : "border-slate-800")}>
            <label className="flex min-h-9 items-center gap-2 text-sm font-semibold text-slate-100">
              <input type="checkbox" checked={view.pressure_on} disabled={busy} onChange={(e) => void save({ pressure_on: e.target.checked })} className="accent-[#26A69A]" />
              Buyers or sellers in control
              <span className={clsx("ml-auto text-xs font-normal", view.pressure_on ? "text-emerald-300" : "text-slate-500")}>{view.pressure_on ? "On" : "Off"}</span>
            </label>
            <p className="mt-1 text-xs leading-relaxed text-slate-400">
              After each <b>Most active</b> scan: a stock where buyers (or sellers) hold at least this share of the orders waiting in
              the order book, of the shares actually traded (executed), or both. The message gives the price, the shares, the
              day&apos;s move and volume vs usual. The auto-arm below follows the same rule.
            </p>
            <div className="mt-2 flex flex-wrap items-end gap-3 text-xs text-slate-400">
              <label className="flex flex-col gap-1">
                <span className="flex items-center gap-1">
                  Judge by
                  <NewTag id="alert-executed-basis" />
                </span>
                <select
                  className={select}
                  value={view.pressure_basis ?? "WAITING"}
                  disabled={busy}
                  title="Waiting orders = the order book's buy vs sell quantity. Executed = the shares that traded at market over the Most active card's window (its Executed column, estimated). Both = both on the same side."
                  onChange={(e) => void save({ pressure_basis: e.target.value as NonNullable<ScalpAlerts["pressure_basis"]> })}
                >
                  <option value="WAITING">Waiting orders</option>
                  <option value="EXECUTED">Executed volume</option>
                  <option value="BOTH">Both (same side)</option>
                </select>
              </label>
              {(view.pressure_basis ?? "WAITING") !== "WAITING" ? (
                <label className="flex flex-col gap-1">
                  Executed share at least (50-95)
                  <span className="flex items-center gap-1">
                    <input
                      key={view.pressure_flow_pct}
                      type="number"
                      min={50}
                      max={95}
                      step={1}
                      defaultValue={view.pressure_flow_pct ?? 60}
                      disabled={busy}
                      onBlur={(e) => {
                        const v = Math.min(95, Math.max(50, Number(e.target.value) || 60));
                        if (v !== view.pressure_flow_pct) void save({ pressure_flow_pct: v });
                      }}
                      className={clsx(select, "w-20")}
                    />
                    %
                  </span>
                </label>
              ) : null}
              <label className={clsx("flex flex-col gap-1", view.pressure_basis === "EXECUTED" && "opacity-50")}>
                Waiting share at least (type any number, 50-95)
                <span className="flex items-center gap-1">
                  <input
                    key={view.pressure_pct}
                    type="number"
                    min={50}
                    max={95}
                    step={1}
                    defaultValue={view.pressure_pct}
                    disabled={busy}
                    onBlur={(e) => {
                      const v = Math.min(95, Math.max(50, Number(e.target.value) || 70));
                      if (v !== view.pressure_pct) void save({ pressure_pct: v });
                    }}
                    className={clsx(select, "w-20")}
                  />
                  %
                </span>
              </label>
              <label className="flex flex-col gap-1">
                Who
                <select className={select} value={view.pressure_side} disabled={busy} onChange={(e) => void save({ pressure_side: e.target.value as ScalpAlerts["pressure_side"] })}>
                  <option value="BOTH">Buyers or sellers</option>
                  <option value="BUY">Buyers only</option>
                  <option value="SELL">Sellers only</option>
                </select>
              </label>
              <label className="flex flex-col gap-1">
                Money traded at least (₹ crore, 0 = any)
                <input
                  type="number"
                  min={0}
                  step={10}
                  defaultValue={view.pressure_min_value_cr}
                  disabled={busy}
                  onBlur={(e) => {
                    const v = Math.max(0, Number(e.target.value) || 0);
                    if (v !== view.pressure_min_value_cr) void save({ pressure_min_value_cr: v });
                  }}
                  className={clsx(select, "w-28")}
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="flex items-center gap-1">
                  Vol vs usual at least (×, 0 = any)
                  <NewTag id="alert-min-rvol" />
                </span>
                <input
                  type="number"
                  min={0}
                  max={100}
                  step={0.5}
                  defaultValue={view.pressure_min_rvol ?? 0}
                  disabled={busy}
                  title="Today's volume so far against the usual volume by this time on earlier sessions (the Most active card's 'Vol vs usual'). 2 = twice the usual. A stock whose volume vs usual is not known yet is left out while this is set."
                  onBlur={(e) => {
                    const v = Math.min(100, Math.max(0, Number(e.target.value) || 0));
                    if (v !== (view.pressure_min_rvol ?? 0)) void save({ pressure_min_rvol: v });
                  }}
                  className={clsx(select, "w-28")}
                />
              </label>
            </div>
            <ArmRow
              label="Most active"
              on={view.arm_pressure_on}
              bot={view.arm_pressure_bot}
              busy={busy}
              today={view.auto_arm?.today.pressure ?? []}
              onChange={(on, bot) => void save({ arm_pressure_on: on, arm_pressure_bot: bot })}
              force={Boolean(view.arm_pressure_force)}
              onForce={(on) => setForce("arm_pressure_force", on)}
            />
            <LastCheck row={view.last?.pressure} scan="Most active" />
          </div>
          {view.desk_link && (view.arm_strong_on || view.arm_pressure_on) ? (
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400 lg:col-span-2">
              <span className="font-semibold text-slate-200">Arm on</span>
              <NewTag id="auto-arm-desk" />
              <select
                className={select}
                value={view.arm_on ?? "here"}
                disabled={busy}
                aria-label="Which server's bots auto-arm fills"
                onChange={(e) => void save({ arm_on: e.target.value as "here" | "desk" })}
              >
                <option value="here">This backtest server&apos;s bots</option>
                <option value="desk">The main desk&apos;s bots</option>
              </select>
              {(view.arm_on ?? "here") === "desk"
                ? "The stocks go on the main desk's Trade list (the bot picked above, on the desk). A LIVE desk bot is armed only with \"Also arm a LIVE bot\" ticked."
                : "The stocks go on this backtest server's own practice bots, not the main desk's."}
            </div>
          ) : null}
          {view.arm_strong_on || view.arm_pressure_on ? (
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400 lg:col-span-2">
              Auto-arm at most
              <input
                key={view.arm_max_day}
                type="number"
                min={1}
                max={50}
                defaultValue={view.arm_max_day}
                disabled={busy}
                onBlur={(e) => {
                  const v = Math.min(50, Math.max(1, Math.round(Number(e.target.value)) || 10));
                  if (v !== view.arm_max_day) void save({ arm_max_day: v });
                }}
                className={clsx(select, "w-16")}
              />
              stocks a day from each scan.
              <label className="flex items-center gap-2">
                When more pass than fit, take
                <select
                  value={view.arm_order ?? "STRONG"}
                  disabled={busy}
                  onChange={(e) => void save({ arm_order: e.target.value as "STRONG" | "AZ" })}
                  className={select}
                >
                  <option value="STRONG">the strongest first</option>
                  <option value="AZ">A to Z</option>
                </select>
              </label>
              <NewTag id="arm-order" /> A stock already on the bot&apos;s list stays as it is; nothing is ever taken off.
            </div>
          ) : null}
          {view.arm_strong_on || view.arm_pressure_on ? (
            <LiveArmRow
              on={view.arm_live}
              max={view.arm_live_max_day}
              busy={busy}
              onToggle={(on) => {
                if (!on) return void save({ arm_live: false });
                const typed = window.prompt(
                  "Also arm a LIVE bot?\n\nWhen the bot picked above is LIVE, auto-armed stocks go on its Trade list and the bot " +
                    "trades them with REAL Groww orders on its next signal, at the bot's own quantity. Set a small quantity on that bot first.\n\n" +
                    `At most ${view.arm_live_max_day} stocks a day from each scan go on a LIVE bot.\n\nType LIVE to turn it on.`
                );
                if ((typed ?? "").trim().toUpperCase() === "LIVE") void save({ arm_live: true, confirm_live: true });
              }}
              onMax={(v) => void save({ arm_live_max_day: v })}
            />
          ) : null}
          {view.arm_strong_on || view.arm_pressure_on ? (
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400 lg:col-span-2">
              Only stocks priced from ₹
              <PriceBox value={view.arm_price_min} disabled={busy} label="Lowest price" onSave={(v) => void save({ arm_price_min: v })} />
              to ₹
              <PriceBox value={view.arm_price_max} disabled={busy} label="Highest price" onSave={(v) => void save({ arm_price_max: v })} />
              <span>
                (0 = no limit). Read on the scan&apos;s last price; the auto-arm replay uses the price at the arm minute.
                {view.arm_price_min || view.arm_price_max
                  ? ` Now: ${view.arm_price_min ? `₹${view.arm_price_min}` : "any"} to ${view.arm_price_max ? `₹${view.arm_price_max}` : "any"}.`
                  : ""}
              </span>
            </div>
          ) : null}
          {view.auto_arm?.recent.length ? (
            <div className="lg:col-span-2">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">Auto-arm since the server started</p>
              <ul className="mt-1 space-y-1 text-xs">
                {view.auto_arm.recent.map((r, i) => (
                  <li key={`${r.at}-${i}`} className="text-slate-300">
                    <span className="tabular-nums text-slate-500">{time(r.at)}</span> {r.source === "strong" ? "Trend quality" : "Most active"} →{" "}
                    {r.bot_name ?? `Bot ${r.bot}`}
                    {r.live ? <span className="ml-1 rounded bg-rose-600 px-1 text-[10px] font-bold text-white">LIVE</span> : null}:{" "}
                    {r.error ? <span className="text-amber-300">{r.error}</span> : <b>{r.armed.join(", ") || "nothing new"}</b>}
                    {r.skipped.length ? <span className="text-slate-500"> · not armed: {r.skipped.map((x) => `${x.symbol} (${x.why})`).join("; ")}</span> : null}
                    {r.forced?.length ? (
                      <span className="text-slate-400">
                        {" "}
                        · force order:{" "}
                        {r.forced.map((x) => `${x.symbol} ${x.placed ? "✓" : "✗"} ${x.note}`).join("; ")}
                      </span>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {view.recent.length ? (
            <div className="lg:col-span-2">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">Alerts (kept through restarts)</p>
              <ul className="mt-1 flex flex-wrap gap-1.5 text-xs">
                {view.recent.map((r, i) => (
                  <li key={`${r.at}-${r.symbol}-${i}`} className="rounded-md border border-slate-800 px-2 py-1 text-slate-300">
                    <span className="tabular-nums text-slate-500">{time(r.at)}</span> <b>{r.symbol}</b>{" "}
                    {r.kind === "strong" ? `${r.side === "UP" ? "▲" : "▼"} ${r.passed} of ${r.of} checks` : `${r.side === "BUY" ? "buyers" : "sellers"} ${r.pct?.toFixed(0)}%`}
                    {r.price != null ? ` · ₹${r.price.toFixed(2)}` : ""}
                    {r.failed ? <span className="text-amber-300"> · not sent: {r.failed}</span> : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      )}
    </section>
  );
}

/** What the last scan in market hours found for this alert and whether Telegram took it (scalp_alerts.last). */
function LastCheck({ row, scan }: { row?: ScalpAlertCheck; scan: string }) {
  if (!row) {
    return (
      <p className="mt-2 text-xs text-slate-500">
        No {scan} scan has finished in market hours on this server since this was added. The alert only reads scans made here while
        NSE is open.
      </p>
    );
  }
  const at = new Date(row.at).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
  const tail = !row.on
    ? "the alert was off, so nothing was sent"
    : row.error
      ? `Telegram did NOT take it: ${row.error}`
      : row.new
        ? `${row.new} new sent to Telegram`
        : row.matched
          ? "all of them already sent earlier today"
          : "nothing to send";
  return (
    <p className={clsx("mt-2 text-xs", row.error ? "font-semibold text-amber-300" : "text-slate-400")}>
      Last {scan} scan {at}: {row.rows} stocks read, {row.matched} met the thresholds · {tail}.
    </p>
  );
}

/** A ₹ box saved when it loses focus (0 = no bound). */
function PriceBox({ value, label, disabled, onSave }: { value: number; label: string; disabled: boolean; onSave: (v: number) => void }) {
  return (
    <input
      key={value}
      type="number"
      min={0}
      step="any"
      inputMode="decimal"
      aria-label={label}
      defaultValue={value || 0}
      disabled={disabled}
      onBlur={(e) => {
        const v = Math.max(0, Number(e.target.value) || 0);
        if (v !== value) onSave(v);
      }}
      className="min-h-9 w-24 rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200"
    />
  );
}

/** "Also arm a LIVE bot" (backend auto_arm.py `arm_live`): off by default; turning it on asks for LIVE typed and sends confirm_live. */
/** Trend quality auto-arm: also need the three SMAs stacked the trend's way and both gaps widening (backend
 * scalp_alerts.stack_refusal, auto_arm.candidates; the auto-arm replay reads the same from the candles). */
function StackCondition({
  view,
  busy,
  select,
  save,
}: {
  view: ScalpAlerts;
  busy: boolean;
  select: string;
  save: (patch: Partial<ScalpAlerts>) => Promise<void>;
}) {
  const third = view.arm_strong_third ?? 50;
  const widen = view.arm_strong_widen ?? 0;
  const on = Boolean(view.arm_strong_stack) || widen > 0;
  return (
    <div id="scalp-arm-stack" className="mt-2 rounded-md border border-slate-800 p-2 text-xs text-slate-400">
      <label className="flex items-center gap-2 font-semibold text-slate-200">
        <input
          type="checkbox"
          checked={on}
          disabled={busy}
          onChange={(e) => void save(e.target.checked ? { arm_strong_stack: true } : { arm_strong_stack: false, arm_strong_widen: 0 })}
          className="accent-[#26A69A]"
        />
        Arm only when the three SMAs are stacked the trend&apos;s way
        <NewTag id="arm-stack-widen" />
      </label>
      <p className="mt-1 leading-relaxed">
        The three lines are the scan&apos;s fast and slow SMA plus this third one, put in order shortest to longest (for a bot on
        SMA 9 / 50, pick 21 to read 9 / 21 / 50). Up trend: shortest above middle above longest. Down trend: the other way
        round. Read on the Trend quality scan&apos;s candles; each pass reads SMA {third} by itself while this is on. The alert
        itself is not changed.
      </p>
      {on ? (
        <div className="mt-2 flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1">
            Third SMA
            <select className={select} value={third} disabled={busy} onChange={(e) => void save({ arm_strong_third: Number(e.target.value) })}>
              {[21, 30, 50, 100, 200].map((n) => (
                <option key={n} value={n}>
                  SMA {n}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            Both gaps widening for at least
            <select className={select} value={widen} disabled={busy} onChange={(e) => void save({ arm_strong_stack: true, arm_strong_widen: Number(e.target.value) })}>
              <option value={0}>Not checked (stacked is enough)</option>
              {[1, 2, 3, 4, 5, 6, 8, 10].map((n) => (
                <option key={n} value={n}>
                  {n} candle{n === 1 ? "" : "s"}
                </option>
              ))}
            </select>
          </label>
        </div>
      ) : null}
    </div>
  );
}

/** Trend quality auto-arm: only stocks the bot would trade at once (backend scalp_alerts.arm_strong_ready,
 * StrategyEngine.ready_refusal). Owner's request: a 7 / 7 stock armed and then waiting for the bot's own rules. */
function ReadyCondition({
  view,
  busy,
  save,
}: {
  view: ScalpAlerts;
  busy: boolean;
  save: (patch: Partial<ScalpAlerts>) => Promise<void>;
}) {
  const on = view.arm_strong_ready !== false;
  const waiting = view.auto_arm?.waiting ?? [];
  return (
    <div id="scalp-arm-ready" className="mt-2 rounded-md border border-slate-800 p-2 text-xs text-slate-400">
      <label className="flex items-center gap-2 font-semibold text-slate-200">
        <input
          type="checkbox"
          checked={on}
          disabled={busy}
          onChange={(e) => void save({ arm_strong_ready: e.target.checked })}
          className="accent-[#26A69A]"
        />
        Arm only when Bot {view.arm_strong_bot} would trade it straight away
        <NewTag id="arm-strong-ready" />
      </label>
      <p className="mt-1 leading-relaxed">
        Before a strong stock is armed, the bot is asked whether it would trade it right now: its own entry signal (the
        three-SMA entry with its gaps widening, when that entry is on; else the SMAs pointing the trend&apos;s way) and every
        entry check you have ticked on it (VWAP, volume, CVD, Supertrend, candle colour, waiting orders…). Only a stock
        that passes them all is armed, so arming means trading. One that fails is not armed and is asked again at the next
        Trend quality pass. Nothing is ordered by the check itself. The auto-arm backtest reads the same.
      </p>
      {on && waiting.length ? (
        <div className="mt-2">
          <p className="font-semibold text-slate-300">Strong but not armed yet ({waiting.length}):</p>
          <ul className="mt-1 space-y-0.5">
            {waiting.slice(0, 15).map((w) => (
              <li key={w.symbol}>
                <b className="text-slate-200">{w.symbol}</b> {w.side === "DOWN" ? "↓" : "↑"} · {w.at.slice(11, 16)} · {w.why}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

function LiveArmRow({
  on,
  max,
  busy,
  onToggle,
  onMax,
}: {
  on: boolean;
  max: number;
  busy: boolean;
  onToggle: (on: boolean) => void;
  onMax: (v: number) => void;
}) {
  return (
    <div
      id="scalp-auto-arm-live"
      className={clsx("rounded-md border px-2 py-2 text-xs lg:col-span-2", on ? "border-rose-500/60 bg-rose-500/[0.07]" : "border-slate-800")}
    >
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex min-h-9 items-center gap-2 font-semibold text-slate-200">
          <input type="checkbox" checked={on} disabled={busy} onChange={(e) => onToggle(e.target.checked)} className="accent-rose-500" />
          Also arm a LIVE bot
        </label>
        <NewTag id="tq-auto-arm-live-bot" />
        {on ? <span className="rounded bg-rose-600 px-1.5 py-0.5 text-[10px] font-bold text-white">REAL ORDERS</span> : <span className="text-slate-500">Off: PAPER bots only</span>}
        {on ? (
          <label className="flex items-center gap-1.5 text-slate-300">
            at most
            <input
              key={max}
              type="number"
              min={1}
              max={10}
              defaultValue={max}
              disabled={busy}
              aria-label="Most stocks a day on a LIVE bot"
              onBlur={(e) => {
                const v = Math.min(10, Math.max(1, Math.round(Number(e.target.value)) || 3));
                if (v !== max) onMax(v);
              }}
              className="h-9 w-14 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-200"
            />
            stocks a day from each scan on a LIVE bot
          </label>
        ) : null}
      </div>
      <p className="mt-1 text-slate-400">
        Off, a LIVE bot is never armed by itself. On, when the bot picked above is LIVE, the stocks the scan picks go on its Trade list
        and it trades them with <b>real Groww orders</b> on its next signal, at the bot&apos;s own quantity (set it small to test). A stock
        another LIVE bot trades is skipped. Nothing is ever taken off the list.
      </p>
    </div>
  );
}

/** "Also arm them on Bot N" under an alert (backend auto_arm.py). PAPER bots unless "Also arm a LIVE bot" is ticked. */
function ArmRow({
  label,
  on,
  bot,
  busy,
  today,
  onChange,
  force,
  onForce,
}: {
  label: string;
  on: boolean;
  bot: number;
  busy: boolean;
  today: string[];
  onChange: (on: boolean, bot: number) => void;
  /** "Force order when armed" (backend auto_arm.py `arm_strong_force` / `arm_pressure_force`). */
  force: boolean;
  onForce: (on: boolean) => void;
}) {
  return (
    <div className={clsx("mt-3 rounded-md border px-2 py-2 text-xs", on ? "border-sky-400/40 bg-sky-400/[0.05]" : "border-slate-800")}>
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex min-h-9 items-center gap-2 font-semibold text-slate-200">
          <input type="checkbox" checked={on} disabled={busy} onChange={(e) => onChange(e.target.checked, bot)} className="accent-[#38BDF8]" />
          Also arm them on
        </label>
        <NewTag id="tq-auto-arm" />
        <select
          value={bot}
          disabled={busy}
          onChange={(e) => onChange(on, Number(e.target.value))}
          aria-label={`Bot to arm from ${label}`}
          className="h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-200"
        >
          {[1, 2, 3, 4, 5].map((n) => (
            <option key={n} value={n}>
              Bot {n}
            </option>
          ))}
        </select>
        <span className={on ? "text-sky-300" : "text-slate-500"}>{on ? "On" : "Off"}</span>
      </div>
      <p className="mt-1 text-slate-400">
        Same thresholds as the alert above (the alert itself can be on or off). After each {label} scan in market hours, each new
        stock goes on that bot&apos;s Trade list, once a day. A LIVE bot is armed only with &quot;Also arm a LIVE bot&quot; ticked below.
      </p>
      <label className="mt-2 flex min-h-9 items-center gap-2 font-semibold text-slate-200">
        <input type="checkbox" checked={force} disabled={busy} onChange={(e) => onForce(e.target.checked)} className="accent-[#38BDF8]" />
        Force order when armed <NewTag id="auto-arm-force" link={false} />
      </label>
      <p className="text-slate-400">
        The bot enters at once on each stock it is armed with, instead of waiting for its next signal. The side follows the
        bot&apos;s entry rule: SMA entry reads the SMA lines (fast above slow buys, below sells), candle colour entry reads the last
        closed colour candle (green buys, red sells; no colour, no order). Entry checks are skipped like the terminal&apos;s Force
        order; market hours, the cut-off, caps and the loss limit still apply, and a bot that is not running places nothing.
      </p>
      {on && today.length ? <p className="mt-1 text-slate-300">Armed today: {today.join(", ")}</p> : null}
    </div>
  );
}
