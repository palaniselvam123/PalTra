"use client";

import clsx from "clsx";
import { FlaskConical, Loader2 } from "lucide-react";
import { useState } from "react";
import { StatTile } from "@/components/ui";
import { api, type McxBacktest as Result } from "@/lib/api";
import { CHECK_WORDS, GUARD_WORDS, inr, REASON_WORDS, rupees, wallDay, wallTime } from "./format";

const DAYS = [5, 10, 20, 30];

function Equity({ points }: { points: Result["equity"] }) {
  if (points.length < 2) return null;
  const w = 640;
  const h = 150;
  const values = [0, ...points.map((p) => p.net)];
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo || 1;
  const x = (i: number) => (i / (values.length - 1)) * (w - 8) + 4;
  const y = (v: number) => h - 6 - ((v - lo) / span) * (h - 12);
  const path = values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const last = values[values.length - 1];
  return (
    <figure className="mt-3">
      <svg viewBox={`0 0 ${w} ${h}`} className="h-36 w-full" role="img" aria-label={`Running total after charges, ending ${rupees(last, true)}`}>
        <line x1={0} x2={w} y1={y(0)} y2={y(0)} stroke="rgba(148,163,184,0.35)" strokeDasharray="4 4" />
        <path d={path} fill="none" stroke={last >= 0 ? "#10B981" : "#EF4444"} strokeWidth={2} />
      </svg>
      <figcaption className="text-[11px] text-slate-500">Running total after charges, trade by trade (dashed line: ₹0).</figcaption>
    </figure>
  );
}

function Table({ title, head, rows }: { title: string; head: string[]; rows: (string | number)[][] }) {
  if (!rows.length) return null;
  return (
    <div className="min-w-0">
      <h4 className="text-xs font-semibold text-slate-300">{title}</h4>
      <div className="mt-1 overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-left text-slate-500">
            <tr>
              {head.map((h, i) => (
                <th key={h} className={clsx("py-1 pr-3 font-medium", i ? "text-right" : "")}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5 font-mono tabular-nums">
            {rows.map((r, i) => (
              <tr key={i}>
                {r.map((v, j) => (
                  <td key={j} className={clsx("py-1 pr-3", j ? "text-right" : "font-sans text-slate-200")}>
                    {v}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** "Test on past days": the saved settings over the last N weekdays. Read-only. */
export function McxBacktest({ feed }: { feed: "groww" | "simulated" }) {
  const [days, setDays] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [res, setRes] = useState<Result | null>(null);
  const [showTrades, setShowTrades] = useState(false);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setRes(await api.mcxBacktest(days));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  const t = res?.totals;
  const refusedChecks = Object.entries(res?.refused.checks ?? {}).sort((a, b) => b[1] - a[1]);
  const refusedGuards = Object.entries(res?.refused.guards ?? {}).sort((a, b) => b[1] - a[1]);

  return (
    <section className="rounded-card border border-border bg-surface p-4">
      <h2 className="flex items-center gap-2 text-sm font-semibold">
        <FlaskConical size={14} aria-hidden /> Test on past days
      </h2>
      <p className="mt-1 text-xs text-slate-400">
        Plays the saved settings over past days with the desk&apos;s own rules: entries at the minute after a candle
        closes, stops and targets checked every minute, the square-off, the day&apos;s limits and charges.{" "}
        {feed === "groww"
          ? "Uses Groww's 1-minute candles of the contract the desk trades today."
          : "The desk is on simulated prices, so this uses simulated days: it shows how the rules behave, not what the market did."}{" "}
        Save settings first.
      </p>
      <div className="mt-3 flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-xs text-slate-400">
          Days
          <select
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="min-h-10 rounded-md border border-border bg-base px-2 text-sm text-slate-100"
          >
            {DAYS.map((d) => (
              <option key={d} value={d}>
                Last {d} weekdays
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          disabled={busy}
          onClick={run}
          className="flex min-h-10 items-center gap-1.5 rounded-md px-3 text-sm font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
        >
          {busy ? <Loader2 size={14} className="animate-spin" aria-hidden /> : null}
          {busy ? "Testing…" : "Run the test"}
        </button>
      </div>
      {error ? (
        <p role="alert" className="mt-2 text-xs text-loss">
          {error}
        </p>
      ) : null}
      {res && t ? (
        <div className="mt-4 space-y-4">
          <p className="text-xs text-slate-400">
            {res.rule} on {res.candle_minutes}-minute candles · {res.symbols.join(", ")} · {res.days[0]} to{" "}
            {res.days[res.days.length - 1]} · {res.feed === "groww" ? "Groww prices" : "simulated prices"} · run {res.ran_at}
          </p>
          {res.notes.map((n) => (
            <p key={n} className="text-[11px] text-slate-500">
              {n}
            </p>
          ))}
          <div className="grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-4 xl:grid-cols-8">
            <StatTile label="Net after charges" value={rupees(t.net, true)} tone="auto" numericValue={t.net} />
            <StatTile label="Trades" value={t.trades} sub={`${t.signals} signals`} />
            <StatTile label="Win rate" value={t.win_rate != null ? `${t.win_rate}%` : "—"} sub={`${t.wins} won · ${t.losses} lost`} />
            <StatTile label="Profit factor" value={t.profit_factor ?? "—"} sub="won ÷ lost" />
            <StatTile label="Average R" value={t.avg_r != null ? `${t.avg_r}R` : "—"} />
            <StatTile label="Biggest drop" value={rupees(-t.max_drawdown)} tone="auto" numericValue={-t.max_drawdown} />
            <StatTile label="Charges" value={rupees(t.charges)} />
            <StatTile label="Green · red days" value={`${t.green_days} · ${t.red_days}`} sub={`${t.days_traded} days traded`} />
          </div>
          <Equity points={res.equity} />
          <div className="grid gap-4 lg:grid-cols-3">
            <Table
              title="By commodity"
              head={["Commodity", "Trades", "Win %", "Net ₹", "Avg R"]}
              rows={res.by_symbol.map((r) => [r.symbol, r.trades, r.win_rate, inr(r.net, 0), r.avg_r ?? "—"])}
            />
            <Table
              title="By exit"
              head={["Exit", "Trades", "Win %", "Net ₹"]}
              rows={res.by_reason.map((r) => [REASON_WORDS[r.reason] ?? r.reason, r.trades, r.win_rate, inr(r.net, 0)])}
            />
            <Table
              title="Signals not taken"
              head={["Why", "Times"]}
              rows={[
                ...refusedChecks.map(([k, n]) => [`Check: ${CHECK_WORDS[k] ?? k}`, n] as (string | number)[]),
                ...refusedGuards.map(([k, n]) => [GUARD_WORDS[k] ?? k, n] as (string | number)[]),
              ]}
            />
          </div>
          <Table
            title="By day"
            head={["Day", "Trades", "Win %", "Net ₹"]}
            rows={res.by_day.map((r) => [r.day, r.trades, r.win_rate, inr(r.net, 0)])}
          />
          <div>
            <button
              type="button"
              aria-expanded={showTrades}
              onClick={() => setShowTrades((v) => !v)}
              className="text-xs font-medium text-accentSky underline-offset-2 hover:underline"
            >
              {showTrades ? "Hide" : "Show"} the {res.trades.length} trades
            </button>
            {showTrades ? (
              <Table
                title=""
                head={["Commodity", "Side", "Lots", "In", "Entry", "Out", "Exit", "Why out", "Net ₹", "R"]}
                rows={res.trades.map((x) => [
                  x.symbol,
                  x.direction === "LONG" ? "Long" : "Short",
                  x.lots,
                  `${wallDay(x.entry_at)} ${wallTime(x.entry_at)}`,
                  inr(x.entry_price),
                  wallTime(x.exit_at),
                  inr(x.exit_price),
                  REASON_WORDS[x.reason] ?? x.reason,
                  inr(x.net, 0),
                  x.r ?? "—",
                ])}
              />
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}
