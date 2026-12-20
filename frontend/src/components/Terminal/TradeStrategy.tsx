"use client";

import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { ExternalLink, Loader2, X } from "lucide-react";
import { activeRules, RULE_GROUPS } from "./StrategyConfigPanel";
import { settingLabel } from "@/lib/settingLabels";
import { smaApi, type SmaConfig, type TradeRow } from "@/lib/smaApi";
import { deskForBot, formValues, handToSettings } from "@/lib/tradeStrategyHandover";
import { NewTag } from "@/components/ui/NewTag";

type BotNo = 1 | 2 | 3 | 4 | 5;
const BOTS: BotNo[] = [1, 2, 3, 4, 5];

function shown(v: unknown): string {
  if (v === true) return "On";
  if (v === false) return "Off";
  if (v == null || v === "") return "—";
  if (Array.isArray(v)) return v.length ? v.join(", ") : "—";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

/** Same value, whatever its type on the page (5 vs "5", [1,3] vs "1,3", null vs ""). */
function same(a: unknown, b: unknown): boolean {
  const norm = (v: unknown) => {
    if (v == null || v === "") return "";
    if (Array.isArray(v)) return v.join(",");
    if (typeof v === "number" || (typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v)))) return String(Number(v));
    if (typeof v === "object") return JSON.stringify(v);
    return String(v);
  };
  return norm(a) === norm(b);
}

/**
 * The settings a trade entered with (TradeLog.strategy, or its backtest run's), every rule that was on in plain words,
 * what differs from a bot's settings now, and "Open in Settings": the values go into that bot's Settings form (a new
 * tab); nothing is saved until Save there. Display only: no order, no save from here.
 */
export function TradeStrategy({
  trade,
  settings,
  onClose,
}: {
  trade: TradeRow;
  settings: Record<string, unknown>;
  onClose: () => void;
}) {
  const own = Math.min(5, Math.max(1, Number(trade.bot ?? 1) || 1)) as BotNo;
  const [bot, setBot] = useState<BotNo>(own);
  const [now, setNow] = useState<SmaConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [onlyDiff, setOnlyDiff] = useState(true);
  const values = useMemo(() => formValues(settings), [settings]);
  const id = trade.trade_ref || `#${trade.id}`;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    let live = true;
    setNow(null);
    setError(null);
    smaApi
      .configOn(bot)
      .then((cfg) => live && setNow(cfg))
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "Could not read the bot's settings"));
    return () => {
      live = false;
    };
  }, [bot]);

  const keys = Object.keys(values).filter((k) => k !== "qty" || values.qty != null);
  const rows = keys.map((key) => ({
    key,
    then: (values as Record<string, unknown>)[key],
    now: now ? (now as unknown as Record<string, unknown>)[key] : undefined,
  }));
  const differ = now ? rows.filter((r) => !same(r.then, r.now)) : [];
  const listed = onlyDiff && now ? differ : rows;
  const rules = useMemo(() => (now ? activeRules({ ...now, ...values } as SmaConfig) : []), [now, values]);
  const mode = (now?.trading_mode || "PAPER").toUpperCase();
  const entered = (trade.entry_time || "").replace("T", " ").slice(0, 16);

  const open = () =>
    handToSettings({
      desk: deskForBot(bot),
      note: `trade ${id} (${trade.symbol}${entered ? `, ${entered}` : ""})`,
      settings: values,
    });

  return createPortal(
    <div
      className="terminal-dark fixed inset-0 z-[100] flex items-center justify-center bg-black/50 p-4"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Strategy of trade ${id}`}
        className="max-h-[92vh] w-full max-w-3xl overflow-y-auto rounded-xl border border-border bg-surface p-4 text-sm shadow-xl"
      >
        <div className="mb-1 flex items-start gap-2">
          <h2 className="mr-auto font-semibold text-slate-100">
            Strategy of trade {id}
            <span className="font-normal text-slate-400">
              {" "}
              · {trade.symbol} · {trade.direction === "LONG" ? "Buy" : "Sell"} · Bot {own}
              {entered ? ` · entered ${entered}` : ""}
            </span>{" "}
            <NewTag id="trade-strategy" />
          </h2>
          <button type="button" aria-label="Close" onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-white/5">
            <X size={16} />
          </button>
        </div>
        <p className="mb-3 text-xs text-slate-400">
          The settings this trade entered with, saved on the trade at its entry (the stock&apos;s own settings included). Nothing
          here places an order or saves anything.
        </p>

        <div className="mb-3 rounded-lg border border-white/10 bg-black/20 p-3">
          <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
            <label className="flex items-center gap-1.5 text-slate-300">
              Compare with and use on
              <select
                value={bot}
                onChange={(e) => setBot(Number(e.target.value) as BotNo)}
                className="min-h-9 rounded-md border border-white/15 bg-black/40 px-2 text-sm text-slate-100"
              >
                {BOTS.map((b) => (
                  <option key={b} value={b}>
                    Bot {b}
                    {b === own ? " (this trade's bot)" : ""}
                  </option>
                ))}
              </select>
            </label>
            {now ? (
              <span className={mode === "LIVE" ? "font-semibold text-rose-300" : "text-slate-400"}>
                {mode === "LIVE" ? "LIVE bot" : "PAPER bot"}
              </span>
            ) : null}
          </div>
          {error ? <p className="text-xs text-rose-300">{error}</p> : null}
          {!now && !error ? (
            <p className="flex items-center gap-1.5 text-xs text-slate-400">
              <Loader2 size={14} className="animate-spin" /> Reading Bot {bot}&apos;s settings…
            </p>
          ) : null}
          {now ? (
            <p className="text-xs text-slate-300">
              {differ.length === 0
                ? `Bot ${bot} already has these settings.`
                : `${differ.length} setting${differ.length === 1 ? "" : "s"} differ from Bot ${bot} now.`}
              {" "}A setting added to the app after this trade was booked is not on it and stays as it is.
            </p>
          ) : null}
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={!now || differ.length === 0}
              onClick={open}
              className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky px-3 text-sm font-semibold text-on-accent disabled:opacity-40"
            >
              <ExternalLink size={14} aria-hidden /> Open in Settings to use it on Bot {bot}
            </button>
            <span className="text-xs text-slate-400">
              Opens Bot {bot}&apos;s Settings in a new tab with these values in the form. Check them and press Save there to
              keep them{mode === "LIVE" ? " (Save asks before changing a LIVE bot)" : ""}. The Trade list, PAPER / LIVE and
              the bot&apos;s name stay. They go on the whole bot, every stock.
            </span>
          </div>
        </div>

        {rules.length ? (
          <details className="mb-3" open>
            <summary className="cursor-pointer text-xs font-semibold uppercase tracking-wider text-slate-400">
              What was switched on ({rules.length})
            </summary>
            <div className="mt-2 grid gap-2 sm:grid-cols-2">
              {RULE_GROUPS.map((g) => {
                const list = rules.filter((r) => r.group === g.id);
                if (!list.length) return null;
                return (
                  <div key={g.id}>
                    <div className="text-xs font-semibold text-slate-300">{g.title}</div>
                    <ul className="ml-4 list-disc text-xs text-slate-300">
                      {list.map((r) => (
                        <li key={r.key}>{r.text}</li>
                      ))}
                    </ul>
                  </div>
                );
              })}
            </div>
          </details>
        ) : null}

        <div className="mb-1 flex items-center gap-2">
          <h3 className="mr-auto text-xs font-semibold uppercase tracking-wider text-slate-400">Settings</h3>
          <label className="flex items-center gap-1.5 text-xs text-slate-300">
            <input type="checkbox" checked={onlyDiff} onChange={(e) => setOnlyDiff(e.target.checked)} />
            Only the ones that differ
          </label>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-slate-400">
                <th className="px-2 py-1 font-medium">Setting</th>
                <th className="px-2 py-1 font-medium">This trade</th>
                <th className="px-2 py-1 font-medium">Bot {bot} now</th>
              </tr>
            </thead>
            <tbody>
              {listed.map((r) => {
                const diff = now ? !same(r.then, r.now) : false;
                return (
                  <tr key={r.key} className="border-t border-white/5">
                    <td className="px-2 py-1 text-slate-300">{r.key === "qty" ? "Quantity (shares)" : settingLabel(r.key)}</td>
                    <td className={diff ? "px-2 py-1 font-mono font-semibold text-amber-300" : "px-2 py-1 font-mono text-slate-200"}>
                      {shown(r.then)}
                    </td>
                    <td className="px-2 py-1 font-mono text-slate-400">{now ? shown(r.now) : "…"}</td>
                  </tr>
                );
              })}
              {listed.length === 0 ? (
                <tr>
                  <td colSpan={3} className="px-2 py-2 text-slate-400">
                    Nothing differs.
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </div>
    </div>,
    document.body
  );
}
