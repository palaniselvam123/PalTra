"use client";

import clsx from "clsx";
import type { ReactNode } from "react";
import type { McxConfig, McxState } from "@/lib/api";

export type McxDraft = Omit<McxConfig, "running">;

export function draftOf(c: McxConfig): McxDraft {
  const { running: _r, ...rest } = c;
  return rest;
}

const INPUT =
  "min-h-9 rounded-md border border-border bg-base px-2 text-sm text-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-400";
const CANDLES = [1, 3, 5, 10, 15, 30, 60];
const GROUPS: { id: string; label: string }[] = [
  { id: "BULLION", label: "Bullion" },
  { id: "ENERGY", label: "Energy" },
  { id: "BASE", label: "Base metals" },
];

function Group({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  return (
    <fieldset className="rounded-md border border-border p-3">
      <legend className="px-1 text-sm font-semibold text-slate-100">{title}</legend>
      <p className="mb-2 text-xs text-slate-400">{hint}</p>
      <div className="flex flex-wrap items-end gap-3">{children}</div>
    </fieldset>
  );
}

/** Every desk setting, grouped. Nothing is saved until Save. */
export function McxSettings({
  draft,
  setDraft,
  supported,
  busy,
  onSave,
  onReset,
}: {
  draft: McxDraft;
  setDraft: (d: McxDraft) => void;
  supported: McxState["supported"];
  busy: boolean;
  onSave: () => void;
  onReset: () => void;
}) {
  const set = <K extends keyof McxDraft>(key: K, value: McxDraft[K]) => setDraft({ ...draft, [key]: value });
  const num = (key: keyof McxDraft, label: string, hint?: string, step = "1", width = "w-24") => (
    <label className="flex flex-col gap-1 text-xs text-slate-400" title={hint}>
      {label}
      <input
        type="number"
        step={step}
        value={String(draft[key] ?? "")}
        onChange={(e) => set(key, Number(e.target.value) as never)}
        className={clsx(INPUT, width)}
      />
    </label>
  );
  const tick = (key: keyof McxDraft, label: ReactNode) => (
    <label className="flex min-h-9 items-center gap-2 text-sm text-slate-300">
      <input type="checkbox" checked={Boolean(draft[key])} onChange={(e) => set(key, e.target.checked as never)} className="accent-[#10B981]" />
      {label}
    </label>
  );
  const pick = <K extends keyof McxDraft>(key: K, label: string, options: { value: string | number; label: string }[]) => (
    <label className="flex flex-col gap-1 text-xs text-slate-400">
      {label}
      <select
        value={String(draft[key])}
        onChange={(e) => {
          const raw = e.target.value;
          set(key, (typeof draft[key] === "number" ? Number(raw) : raw) as McxDraft[K]);
        }}
        className={INPUT}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
  const toggleSymbol = (s: string) => {
    const has = draft.symbols.includes(s);
    set("symbols", has ? draft.symbols.filter((x) => x !== s) : [...draft.symbols, s].slice(0, 8));
  };

  return (
    <div className="space-y-3">
      <Group title="Commodities" hint="Up to 8. Minis (GOLDM, SILVERM, CRUDEOILM, NATGASMINI) need far less money a lot.">
        {GROUPS.map((g) => (
          <div key={g.id} className="flex flex-wrap items-center gap-2">
            <span className="w-24 text-xs text-slate-500">{g.label}</span>
            {supported
              .filter((s) => s.group === g.id)
              .map((s) => (
                <label
                  key={s.symbol}
                  className={clsx(
                    "flex min-h-8 cursor-pointer items-center gap-1.5 rounded-md px-2 text-xs ring-1 ring-inset",
                    draft.symbols.includes(s.symbol) ? "bg-accentSky/10 text-accentSky ring-accentSky/40" : "text-slate-300 ring-white/15"
                  )}
                  title={`${s.name}: 1 lot = ${s.lot_text}`}
                >
                  <input type="checkbox" checked={draft.symbols.includes(s.symbol)} onChange={() => toggleSymbol(s.symbol)} className="accent-[#38BDF8]" />
                  {s.symbol}
                </label>
              ))}
          </div>
        ))}
      </Group>

      <Group title="Prices" hint="Auto reads Groww's MCX prices with the desk's Groww login (read-only) and falls back to simulated prices.">
        {pick("feed_pref", "Feed", [
          { value: "AUTO", label: "Auto (Groww when logged in)" },
          { value: "SIMULATED", label: "Simulated always" },
        ])}
        {tick("sim_any_hour", "Simulated prices trade at any hour (ignore MCX session times)")}
      </Group>

      <Group title="1. When to enter" hint="Read on closed candles only. A refused signal can still enter a few candles later if the checks agree.">
        {pick("candle_minutes", "Candle", CANDLES.map((c) => ({ value: c, label: `${c} min` })))}
        {pick("entry_rule", "Enter on", [
          { value: "MA_CROSS", label: "Moving-average cross" },
          { value: "SUPERTREND", label: "Supertrend turns" },
          { value: "BREAKOUT", label: "Breakout of the last N candles" },
        ])}
        {draft.entry_rule === "MA_CROSS" ? (
          <>
            {pick("ma_type", "Average", [
              { value: "EMA", label: "EMA" },
              { value: "SMA", label: "SMA" },
            ])}
            {num("ma_fast", "Fast")}
            {num("ma_slow", "Slow")}
          </>
        ) : null}
        {draft.entry_rule === "BREAKOUT" ? num("breakout_candles", "Candles (high / low)") : null}
        {draft.entry_rule === "SUPERTREND" || draft.use_st ? (
          <>
            {num("st_period", "Supertrend ATR")}
            {num("st_mult", "Supertrend factor", undefined, "0.1")}
          </>
        ) : null}
        {num("late_entry_candles", "Late entry within (candles)", "0 = only on the signal candle")}
        {tick("allow_short", "Allow shorts (sell first)")}
      </Group>

      <Group title="2. Checks before entering" hint="Every ticked check must agree, or the signal is refused (and kept for a late entry).">
        <div className="flex items-end gap-2">
          {tick("use_trend", "Trend EMA")}
          {num("trend_ma", "length", undefined, "1", "w-20")}
        </div>
        <div className="flex items-end gap-2">
          {tick("use_adx", "ADX at least")}
          {num("adx_min", "ADX", undefined, "1", "w-20")}
        </div>
        {tick("use_vwap", "On the right side of today's VWAP")}
        {draft.entry_rule !== "SUPERTREND" ? tick("use_st", "Supertrend agrees") : null}
        <div className="flex items-end gap-2">
          {tick("use_htf", "Higher timeframe agrees")}
          {pick("htf_minutes", "candle", [
            { value: 30, label: "30 min" },
            { value: 60, label: "60 min" },
          ])}
          {num("htf_ma", "EMA", undefined, "1", "w-20")}
        </div>
        <div className="flex flex-wrap items-end gap-2">
          {tick("use_news_guard", "News guard")}
          {num("news_guard_min", "± minutes", undefined, "1", "w-20")}
          <label className="flex flex-col gap-1 text-xs text-slate-400" title="New York times, every weekday. EIA reports are added for crude (Wed) and natural gas (Thu).">
            US data times (New York)
            <input value={draft.news_times} onChange={(e) => set("news_times", e.target.value)} className={clsx(INPUT, "w-36")} placeholder="08:30, 10:00" />
          </label>
        </div>
      </Group>

      <Group title="3. Exits" hint="R = the money at risk between the entry and the first stop. The stop only ever tightens.">
        {num("atr_period", "ATR period")}
        {num("atr_mult", "Stop × ATR", undefined, "0.1")}
        {num("target_r", "Target (R, 0 = none)", undefined, "0.1")}
        {num("breakeven_r", "Breakeven at (R, 0 = off)", undefined, "0.1")}
        {num("trail_start_r", "Trail from (R, 0 = off)", undefined, "0.1")}
        {num("trail_atr", "Trail × ATR", undefined, "0.1")}
        {tick("exit_on_opposite", "Exit on an opposite signal")}
        {tick("reverse_on_signal", "…and open the other way")}
      </Group>

      <Group title="4. Size and the day's limits" hint="Practice capital. Margins are estimates; Groww's real margin can differ.">
        {pick("size_mode", "Size by", [
          { value: "RISK", label: "₹ risked per trade" },
          { value: "FIXED", label: "Fixed lots" },
        ])}
        {draft.size_mode === "RISK" ? num("risk_per_trade", "₹ risk a trade", undefined, "500", "w-28") : num("fixed_lots", "Lots")}
        {num("max_lots", "Max lots")}
        {num("capital", "Capital ₹", undefined, "10000", "w-32")}
        {num("max_margin_pct", "Max margin in use %")}
        {num("max_positions", "Max open trades")}
        {num("max_trades_per_day", "Trades a day")}
        {num("max_trades_per_symbol", "…per commodity")}
        {num("daily_loss_limit", "Day loss limit ₹ (0 = off)", undefined, "1000", "w-28")}
        {num("daily_profit_target", "Day profit target ₹ (0 = off)", undefined, "1000", "w-28")}
        {num("loss_streak_max", "Pause after losses in a row (0 = off)")}
        {num("loss_streak_pause_min", "Pause minutes")}
      </Group>

      <Group title="5. Session (India time)" hint="MCX trades 09:00–23:30 IST in US summer time and 09:00–23:55 IST in US winter time.">
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Entries from
          <input value={draft.entry_start} onChange={(e) => set("entry_start", e.target.value)} className={clsx(INPUT, "w-24")} placeholder="09:15" />
        </label>
        {num("entry_stop_before_min", "Stop entries before the close (min)")}
        {num("square_off_before_min", "Square off before the close (min)")}
        {num("roll_days", "Move to the next month (days before expiry)")}
      </Group>

      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy || !draft.symbols.length}
          onClick={onSave}
          className="min-h-10 rounded-md px-4 text-sm font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
        >
          Save settings
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={onReset}
          className="min-h-10 rounded-md px-4 text-sm text-slate-300 ring-1 ring-inset ring-white/15 hover:bg-white/5 disabled:opacity-50"
        >
          Undo changes
        </button>
      </div>
    </div>
  );
}
