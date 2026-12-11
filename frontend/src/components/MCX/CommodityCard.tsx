"use client";

import clsx from "clsx";
import { CheckCircle2, Clock, LineChart, Newspaper, XCircle } from "lucide-react";
import type { McxCommodity } from "@/lib/api";
import { inr, lakh, rupees, STAGE_WORDS } from "./format";

const GROUP_WORDS: Record<string, string> = { BULLION: "Bullion", ENERGY: "Energy", BASE: "Base metal" };

function day(iso: string | null): string {
  if (!iso) return "";
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });
}

/** One commodity: its contract, price and lot, what the rules read on the last candle, and the open trade. */
export function CommodityCard({
  c,
  selected,
  busy,
  onChart,
  onClose,
}: {
  c: McxCommodity;
  selected: boolean;
  busy: boolean;
  onChart: () => void;
  onClose: (id: number) => void;
}) {
  const r = c.read;
  const p = c.position;
  const k = c.contract;
  const bias = r?.bias;
  return (
    <section
      className={clsx(
        "flex min-w-0 flex-col gap-3 rounded-card border bg-surface p-4",
        selected ? "border-accentSky/60" : "border-border"
      )}
      aria-label={`${c.name} (${c.symbol})`}
    >
      <header className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="flex flex-wrap items-baseline gap-x-2 text-sm font-semibold">
            {c.name}
            <span className="font-mono text-xs font-normal text-slate-500">{c.symbol}</span>
            <span className="text-[11px] font-normal text-slate-500">{GROUP_WORDS[c.group] ?? c.group}</span>
          </h3>
          <p className="mt-0.5 text-[11px] text-slate-400">
            {k.trading_symbol ? (
              <>
                <span className="font-mono">{k.trading_symbol}</span> · expires {day(k.expiry)}
                {k.days_left != null ? ` (${k.days_left} days)` : ""}
                {k.next_symbol && k.roll_on ? ` · moves to ${day(k.next_expiry)} on ${day(k.roll_on)}` : ""}
              </>
            ) : (
              "Simulated contract (Groww's contract list is read on Groww's feed)"
            )}
          </p>
          {k.note ? <p className="text-[11px] text-amber-300">{k.note}</p> : null}
        </div>
        <div className="shrink-0 text-right">
          <div className="font-mono text-lg tabular-nums text-slate-100">{c.price != null ? inr(c.price) : "—"}</div>
          <div className="text-[11px] text-slate-500">₹ per {c.unit}</div>
        </div>
      </header>

      <p className="text-[11px] text-slate-400">
        1 lot = {c.lot_text} · a ₹1 move is ₹{inr(c.multiplier, 0)} a lot
        {c.lot_value != null ? ` · lot value ${lakh(c.lot_value)} · margin about ${lakh(c.margin_lot)} (${c.margin_pct}%)` : ""}
      </p>
      {c.stale ? (
        <p className="flex items-center gap-1.5 text-xs text-amber-300">
          <Clock size={12} aria-hidden /> No new minute from Groww for {Math.round((c.bar_age_sec ?? 0) / 60)} minutes (MCX
          holiday or a feed problem): no new trades.
        </p>
      ) : null}

      <div className="rounded-md bg-white/[0.03] p-3">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span
            className={clsx(
              "rounded-full px-2 py-0.5 font-semibold ring-1 ring-inset",
              bias === "LONG" ? "text-profit ring-profit/40" : bias === "SHORT" ? "text-loss ring-loss/40" : "text-slate-400 ring-white/15"
            )}
          >
            {bias === "LONG" ? "Points up" : bias === "SHORT" ? "Points down" : "No direction yet"}
          </span>
          {r?.at ? <span className="text-slate-500">{r.candle_minutes}-min candle closed {r.at}</span> : null}
          {r?.atr != null ? <span className="text-slate-500">ATR {inr(r.atr)}</span> : null}
        </div>
        {r?.state ? <p className="mt-1.5 text-xs text-slate-300">{r.state}</p> : null}
        {r?.trigger ? <p className="mt-1 text-xs font-semibold text-accentSky">{r.trigger}</p> : null}
        {r?.checks?.length ? (
          <ul className="mt-2 space-y-1">
            {r.checks.map((x) => (
              <li key={x.key} className="flex items-start gap-1.5 text-xs">
                {x.ok ? (
                  <CheckCircle2 size={13} className="mt-0.5 shrink-0 text-profit" aria-label="passes" />
                ) : (
                  <XCircle size={13} className="mt-0.5 shrink-0 text-loss" aria-label="fails" />
                )}
                <span className={x.ok ? "text-slate-300" : "text-slate-400"}>
                  <span className="font-semibold">{x.label}:</span> {x.text}
                </span>
              </li>
            ))}
          </ul>
        ) : null}
        <p className="mt-2 text-xs text-slate-200">{r?.verdict ?? "Waiting for the first pass"}</p>
        {r?.pending ? (
          <p className="mt-1 text-[11px] text-amber-300">
            A refused {r.pending.side === "LONG" ? "buy" : "sell"} is kept for {r.pending.left} more candle
            {r.pending.left === 1 ? "" : "s"}: it enters if the checks agree in time.
          </p>
        ) : null}
        {r?.idle ? <p className="mt-1 text-[11px] text-slate-500">Not trading now: {r.idle}.</p> : null}
      </div>

      {p ? (
        <div className={clsx("rounded-md p-3 ring-1 ring-inset", p.direction === "LONG" ? "ring-profit/30" : "ring-loss/30")}>
          <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
            <span className={clsx("font-semibold", p.direction === "LONG" ? "text-profit" : "text-loss")}>
              {p.direction === "LONG" ? "Long" : "Short"} {p.lots} lot{p.lots === 1 ? "" : "s"} @ {inr(p.entry_price)}
            </span>
            <span className={clsx("font-mono text-sm", (p.open_pnl ?? 0) >= 0 ? "text-profit" : "text-loss")}>
              {rupees(p.open_pnl, true)}
              {p.r_now != null ? <span className="ml-1 text-[11px] text-slate-400">({p.r_now >= 0 ? "+" : ""}{p.r_now}R)</span> : null}
            </span>
          </div>
          <dl className="mt-1.5 grid grid-cols-3 gap-2 text-[11px]">
            <div>
              <dt className="text-slate-500">Stop ({STAGE_WORDS[p.stop_stage] ?? p.stop_stage})</dt>
              <dd className="font-mono text-slate-200">{inr(p.stop_price)}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Target</dt>
              <dd className="font-mono text-slate-200">{p.target_price != null ? inr(p.target_price) : "none"}</dd>
            </div>
            <div>
              <dt className="text-slate-500">Best so far</dt>
              <dd className="font-mono text-slate-200">{inr(p.best_price)}</dd>
            </div>
          </dl>
          <button
            type="button"
            disabled={busy}
            onClick={() => onClose(p.id)}
            className="mt-2 rounded px-2 py-1 text-[11px] font-semibold text-slate-200 ring-1 ring-inset ring-white/15 hover:bg-white/5 disabled:opacity-50"
          >
            Close at the last price
          </button>
        </div>
      ) : null}

      <div className="mt-auto flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={onChart}
          aria-pressed={selected}
          className={clsx(
            "flex min-h-8 items-center gap-1 rounded-md px-2 text-xs font-semibold ring-1 ring-inset",
            selected ? "bg-accentSky/15 text-accentSky ring-accentSky/50" : "text-slate-300 ring-white/15 hover:bg-white/5"
          )}
        >
          <LineChart size={13} aria-hidden /> Chart
        </button>
        <span className="text-[11px] text-slate-500">{c.trades_today} trade{c.trades_today === 1 ? "" : "s"} today</span>
        {c.news.length ? (
          <span
            className={clsx("flex items-center gap-1 text-[11px]", c.news.some((n) => n.now) ? "text-amber-300" : "text-slate-500")}
            title={c.news.map((n) => `${n.from}–${n.until} IST: ${n.label}`).join("\n")}
          >
            <Newspaper size={12} aria-hidden />
            {c.news.some((n) => n.now) ? "News pause now: no entries " : "News pause "}
            {c.news.map((n) => `${n.from}–${n.until}`).join(", ")} IST
          </span>
        ) : null}
      </div>
    </section>
  );
}
