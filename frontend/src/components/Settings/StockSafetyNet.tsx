"use client";

import { useMemo, useState } from "react";
import clsx from "clsx";
import { Loader2, ShieldCheck, Wand2 } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { inr, smaApi, type ArmTarget, type SafetyNetJudge, type StockNetBest, type StockNetRow } from "@/lib/smaApi";

const JUDGES: { key: SafetyNetJudge; title: string }[] = [
  { key: "BALANCED", title: "Good and steady (beats holding in both halves of the days)" },
  { key: "MOST", title: "Most profit" },
  { key: "SAFEST", title: "Smallest loss on the worst day" },
];

const VERDICT: Record<StockNetRow["verdict"], { text: string; tone: string }> = {
  NET: { text: "Use a net", tone: "bg-profit/15 text-profit ring-profit/40" },
  TIME: { text: "Close at a time", tone: "bg-sky-500/15 text-sky-300 ring-sky-500/40" },
  HOLD: { text: "Hold to the close", tone: "bg-slate-500/15 text-slate-300 ring-slate-500/40" },
  AVOID: { text: "Lost either way", tone: "bg-loss/15 text-loss ring-loss/40" },
  FEW: { text: "Too few days", tone: "bg-amber-500/15 text-amber-300 ring-amber-500/40" },
};

/** The most the per-trade net's second step can sit above the first (backend target_net.MAX_AT2). */
const AT2_MAX = 20;

const signed = (v: number) => `${v < 0 ? "-" : v > 0 ? "+" : ""}${inr(Math.abs(v), 0)}`;
const money = (v: number) => <span className={clsx("tabular-nums", v > 0 ? "text-profit" : v < 0 ? "text-loss" : "text-slate-300")}>{signed(v)}</span>;

type Show = "ALL" | StockNetRow["verdict"];

/**
 * Stock-wise safety net (backend stock_net.py): for each stock, the loss quit, net start, keep % and exit time that
 * made the most on its own past P&L, against holding to the close. Read-only apart from "Use on this stock", which
 * saves the numbers as that stock's own per-trade safety net and loss limit on a practice bot (the usual stock
 * settings route). No order is placed.
 */
export function StockSafetyNet() {
  const [bot, setBot] = useState(1);
  const [source, setSource] = useState<"replay" | "market">("replay");
  const [last, setLast] = useState(5);
  const [runs, setRuns] = useState("");
  const [scope, setScope] = useState<"ARMED" | "ALL">("ARMED");
  const [judge, setJudge] = useState<SafetyNetJudge>("BALANCED");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<StockNetBest | null>(null);
  const [show, setShow] = useState<Show>("ALL");
  const [saved, setSaved] = useState<Record<string, string>>({});
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [bulk, setBulk] = useState(false);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setData(await smaApi.stockNetBest({ source, runs: source === "replay" ? runs.replace(/\s+/g, "") : undefined, last, bot, scope, judge }));
      setSaved({});
      setTicked(new Set());
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not work it out");
    } finally {
      setBusy(false);
    }
  };

  const rows = useMemo(() => (data?.rows ?? []).filter((r) => show === "ALL" || r.verdict === show), [data, show]);
  const live = data?.mode === "LIVE";

  /** A row whose numbers can be put on the stock: a net that beat holding, on a practice bot, not saved yet. */
  const usable = (r: StockNetRow) => Boolean(r.pick && !live && r.pick.diff > 0 && saved[r.symbol] !== "Saved");
  const ruleText = (rule: NonNullable<StockNetRow["pick"]>["rule"]) =>
    `net from +${inr(rule.start, 0)}, keep ${rule.keep} %` +
    (rule.start2 > 0 ? `, then ${rule.keep2} % from +${inr(rule.start2, 0)}` : "") +
    `; loss limit ${rule.stop > 0 ? inr(rule.stop, 0) : "none"}`;
  const NOTE = "The numbers were found on the stock's whole day; the bot applies them to each trade, which is the same when it trades the stock once a day.";

  const use = async (r: StockNetRow) => {
    if (!data || !r.pick) return;
    const rule = r.pick.rule;
    const text =
      `Put these on ${r.symbol} as its own settings on Bot ${data.bot} (practice)?\n\n` +
      `• Safety net on every trade: starts at +${inr(rule.start)}, keeps ${rule.keep} % of the best` +
      (rule.start2 > 0 ? `, then ${rule.keep2} % from +${inr(rule.start2)}` : "") +
      `\n• Loss limit per trade: ${rule.stop > 0 ? inr(rule.stop) : "none"}\n\n` + NOTE;
    if (!window.confirm(text)) return;
    await saveOne(r);
  };

  const useTicked = async () => {
    if (!data) return;
    const list = (data.rows ?? []).filter((r) => ticked.has(r.symbol) && usable(r));
    if (!list.length) return;
    const lines = list.map((r) => `• ${r.symbol}: ${ruleText(r.pick!.rule)}`).join("\n");
    const text = `Put each stock's own numbers on it as its own settings on Bot ${data.bot} (practice)? ${list.length} stock(s):\n\n${lines}\n\n${NOTE}`;
    if (!window.confirm(text)) return;
    setBulk(true);
    try {
      for (const r of list) await saveOne(r);
    } finally {
      setBulk(false);
    }
    setTicked(new Set());
  };

  const saveOne = async (r: StockNetRow) => {
    if (!data || !r.pick) return;
    const rule = r.pick.rule;
    try {
      await smaApi.saveStockConfigOn(data.bot as ArmTarget, r.symbol, {
        target_net: true,
        target_net_start: "RS",
        target_net_start_rs: rule.start,
        target_net_keep: rule.keep,
        target_net_at2: rule.start2 > 0 && rule.start > 0 ? Math.min(AT2_MAX, Math.round((rule.start2 / rule.start) * 100) / 100) : 0,
        target_net_keep2: rule.start2 > 0 ? rule.keep2 : 75,
        trade_loss_rs: rule.stop,
      });
      setSaved((s) => ({ ...s, [r.symbol]: "Saved" }));
    } catch (e: unknown) {
      setSaved((s) => ({ ...s, [r.symbol]: e instanceof Error ? e.message : "Could not save" }));
    }
  };

  const select = "min-h-9 rounded-md border border-slate-700 bg-black/30 px-2 text-xs text-slate-100 disabled:opacity-50";
  return (
    <SettingsCard
      id="stock-safety-net"
      icon={<ShieldCheck size={16} />}
      title={
        <>
          Stock-wise safety net: best numbers <NewTag id="stock-safety-net" />
        </>
      }
      tier="advanced"
      summary="For each stock, from your past backtests: the loss quit, the profit that starts the net, the % to keep and the best time to close it, next to simply holding it to the close."
      help={
        <>
          The card above finds one safety net for all the bots&apos; day together. This reads each stock on its own. For every past day
          it takes the stock&apos;s P&amp;L minute by minute (its closed trades plus its open trade, before charges) and plays many sets
          of numbers on it: a loss at which to quit the stock, a profit from which a net opens, and the share of the best profit the
          net keeps. It also tries closing the stock at one fixed time every day. Each is set against holding to the close, with the
          worst day of each. A stock needs at least 5 days with P&amp;L. It is an estimate: closing a stock early would also have
          changed whether the bot entered it again that day. Nothing here places an order.
        </>
      }
    >
      <div className="flex flex-wrap items-end gap-3 text-xs text-slate-300">
        <label className="flex flex-col gap-1">
          Bot
          <select className={select} value={bot} disabled={busy} onChange={(e) => setBot(Number(e.target.value))}>
            {[1, 2, 3, 4, 5].map((n) => (
              <option key={n} value={n}>
                Bot {n}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          Read
          <select className={select} value={source} disabled={busy} onChange={(e) => setSource(e.target.value as "replay" | "market")}>
            <option value="replay">Backtest runs</option>
            <option value="market">The bots&apos; market days (last 30)</option>
          </select>
        </label>
        {source === "replay" ? (
          <>
            <label className="flex flex-col gap-1">
              Which runs
              <select className={select} value={runs ? -1 : last} disabled={busy} onChange={(e) => (Number(e.target.value) === -1 ? setRuns(runs || " ") : (setRuns(""), setLast(Number(e.target.value))))}>
                {[1, 3, 5, 10, 20].map((n) => (
                  <option key={n} value={n}>
                    This bot&apos;s latest {n === 1 ? "run" : `${n} runs`}
                  </option>
                ))}
                <option value={-1}>Type run numbers…</option>
              </select>
            </label>
            {runs ? (
              <label className="flex flex-col gap-1">
                Run numbers (from the Backtests tab)
                <input className={`${select} w-44`} value={runs.trim()} placeholder="e.g. 412, 415" disabled={busy} onChange={(e) => setRuns(e.target.value || " ")} />
              </label>
            ) : null}
          </>
        ) : null}
        <label className="flex flex-col gap-1">
          Stocks
          <select className={select} value={scope} disabled={busy} onChange={(e) => setScope(e.target.value as "ARMED" | "ALL")}>
            <option value="ARMED">Armed on this bot now</option>
            <option value="ALL">Every stock in the records</option>
          </select>
        </label>
        <label className="flex flex-col gap-1">
          Best by
          <select className={select} value={judge} disabled={busy} onChange={(e) => setJudge(e.target.value as SafetyNetJudge)}>
            {JUDGES.map((j) => (
              <option key={j.key} value={j.key}>
                {j.title}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          onClick={() => void run()}
          disabled={busy || (source === "replay" && Boolean(runs) && !runs.trim())}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-100 ring-1 ring-inset ring-slate-600 hover:bg-white/5 disabled:opacity-50"
        >
          {busy ? <Loader2 size={14} className="animate-spin" /> : <Wand2 size={14} />} Work it out
        </button>
      </div>
      {busy ? <p className="mt-2 text-xs text-slate-400">Reading each stock&apos;s days: about half a second a stock.</p> : null}
      {error ? <p className="mt-2 text-xs text-loss">{error}</p> : null}

      {data ? (
        <div className="mt-4 text-xs text-slate-300">
          <ul className="list-disc space-y-1 pl-5">
            {data.answer.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <p className="mt-2 text-slate-400">
            Read: {data.source === "replay" ? `backtest run${data.runs.length === 1 ? "" : "s"} ${data.runs.map((r) => `#${r}`).join(", ")}` : "the bots' market days"}
            {data.missing.length ? ` · no P&L in these records for: ${data.missing.join(", ")}` : ""}
            {data.left_out ? ` · ${data.left_out} more stock(s) not shown` : ""}
          </p>
          <div className="mt-3 grid gap-2 sm:grid-cols-3">
            <Tile label="Holding every stock to the close" value={money(data.totals.hold)} />
            <Tile label="Each stock on its own best choice" value={money(data.totals.best)} />
            <Tile label="Difference" value={money(data.totals.diff)} />
          </div>
          <label className="mt-3 flex items-center gap-2">
            Show
            <select className={select} value={show} onChange={(e) => setShow(e.target.value as Show)}>
              <option value="ALL">Every stock ({data.rows.length})</option>
              {(Object.keys(VERDICT) as StockNetRow["verdict"][]).map((v) => (
                <option key={v} value={v}>
                  {VERDICT[v].text} ({data.rows.filter((r) => r.verdict === v).length})
                </option>
              ))}
            </select>
          </label>
          {live ? <p className="mt-2 text-amber-300">Bot {data.bot} is LIVE: &quot;Use on this stock&quot; is off here. Set a LIVE bot&apos;s stock settings by hand in Settings → Strategy.</p> : null}
          {!live ? (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <span className="text-slate-400">Tick:</span>
              <button type="button" disabled={bulk} onClick={() => setTicked(new Set(rows.filter(usable).map((r) => r.symbol)))} className="min-h-8 rounded-md px-2 text-[11px] font-semibold text-slate-200 ring-1 ring-inset ring-slate-600 hover:bg-white/5 disabled:opacity-40">
                All shown that beat holding
              </button>
              <button type="button" disabled={bulk} onClick={() => setTicked(new Set(rows.filter((r) => usable(r) && r.verdict === "NET").map((r) => r.symbol)))} className="min-h-8 rounded-md px-2 text-[11px] font-semibold text-slate-200 ring-1 ring-inset ring-slate-600 hover:bg-white/5 disabled:opacity-40">
                Only &quot;Use a net&quot;
              </button>
              <button type="button" disabled={bulk || !ticked.size} onClick={() => setTicked(new Set())} className="min-h-8 rounded-md px-2 text-[11px] font-semibold text-slate-200 ring-1 ring-inset ring-slate-600 hover:bg-white/5 disabled:opacity-40">
                None
              </button>
              <button
                type="button"
                disabled={bulk || !(data.rows ?? []).some((r) => ticked.has(r.symbol) && usable(r))}
                onClick={() => void useTicked()}
                className="inline-flex min-h-8 items-center gap-1.5 rounded-md px-3 text-[11px] font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10 disabled:opacity-40"
              >
                {bulk ? <Loader2 size={12} className="animate-spin" /> : null}
                Use on all ticked stocks ({(data.rows ?? []).filter((r) => ticked.has(r.symbol) && usable(r)).length})
              </button>
              <NewTag id="stock-net-use-ticked" />
            </div>
          ) : null}
          <div className="mt-2 overflow-x-auto">
            <table className="w-full text-xs" data-table-id="stock-safety-net">
              <thead className="whitespace-nowrap text-[11px] uppercase text-slate-500 [&_th]:px-2 [&_th]:pb-2 [&_th]:text-right">
                <tr>
                  <th className="!text-left">
                    <input
                      type="checkbox"
                      aria-label="Tick every stock shown that beat holding"
                      disabled={live || bulk || !rows.some(usable)}
                      checked={rows.some(usable) && rows.filter(usable).every((r) => ticked.has(r.symbol))}
                      onChange={(e) => setTicked(e.target.checked ? new Set(rows.filter(usable).map((r) => r.symbol)) : new Set())}
                    />
                  </th>
                  <th className="!text-left">Stock</th>
                  <th className="!text-left">Answer</th>
                  <th>Days</th>
                  <th title="Its P&L held to the close, added over the days">Held to close</th>
                  <th title="The worst single day when held">Worst day</th>
                  <th title="Quit the stock for the day at this loss">Loss quit</th>
                  <th title="The net opens once the stock's P&L for the day reaches this">Net from</th>
                  <th title="The share of the day's best P&L the net keeps">Keep</th>
                  <th title="A second, higher step">Then from → keep</th>
                  <th title="The total with the net, and against holding">With the net</th>
                  <th title="The worst single day with the net">Worst day</th>
                  <th title="Days the net closed the stock early">Closed early</th>
                  <th title="The one time of day at which closing it every day made the most">Best exit time</th>
                  <th title="The total closing at that time, and against holding">At that time</th>
                  <th>Use</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const p = r.pick;
                  return (
                    <tr key={r.symbol} className="border-t border-slate-800/70 [&>td]:whitespace-nowrap [&>td]:px-2 [&>td]:py-1.5 [&>td]:text-right" title={r.why}>
                      <td className="!text-left">
                        <input
                          type="checkbox"
                          aria-label={`Tick ${r.symbol}`}
                          disabled={!usable(r) || bulk}
                          checked={ticked.has(r.symbol) && usable(r)}
                          onChange={(e) =>
                            setTicked((t) => {
                              const n = new Set(t);
                              if (e.target.checked) n.add(r.symbol);
                              else n.delete(r.symbol);
                              return n;
                            })
                          }
                        />
                      </td>
                      <td className="whitespace-nowrap !text-left font-semibold text-slate-100">
                        {r.symbol}
                        {r.armed ? <span className="ml-1.5 text-[10px] font-normal text-profit">armed</span> : null}
                      </td>
                      <td className="whitespace-nowrap !text-left">
                        <span className={clsx("rounded-md px-1.5 py-0.5 text-[11px] font-semibold ring-1 ring-inset", VERDICT[r.verdict].tone)}>{VERDICT[r.verdict].text}</span>
                      </td>
                      <td className="tabular-nums">{r.days}</td>
                      <td>{money(r.hold.total)}</td>
                      <td>{money(r.hold.worst)}</td>
                      <td className="tabular-nums">{p ? (p.rule.stop > 0 ? `-${inr(p.rule.stop, 0)}` : "none") : "—"}</td>
                      <td className="tabular-nums">{p ? `+${inr(p.rule.start, 0)}` : "—"}</td>
                      <td className="tabular-nums">{p ? `${p.rule.keep} %` : "—"}</td>
                      <td className="whitespace-nowrap tabular-nums">{p && p.rule.start2 > 0 ? `+${inr(p.rule.start2, 0)} → ${p.rule.keep2} %` : "—"}</td>
                      <td className="whitespace-nowrap">
                        {p ? (
                          <>
                            {money(p.total)} <span className="text-slate-500">({signed(p.diff)})</span>
                          </>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td>{p ? money(p.worst) : "—"}</td>
                      <td className="tabular-nums">{p ? `${p.closed_early} of ${r.days}` : "—"}</td>
                      <td className="tabular-nums">{r.time ? r.time.at : "—"}</td>
                      <td className="whitespace-nowrap">
                        {r.time ? (
                          <>
                            {money(r.time.total)} <span className="text-slate-500">({signed(r.time.diff)})</span>
                          </>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="whitespace-nowrap">
                        {saved[r.symbol] ? (
                          <span className={saved[r.symbol] === "Saved" ? "text-profit" : "text-loss"}>{saved[r.symbol]}</span>
                        ) : (
                          <button
                            type="button"
                            disabled={!p || live || p.diff <= 0 || bulk}
                            onClick={() => void use(r)}
                            title={p && p.diff > 0 ? "Save as this stock's own per-trade safety net and loss limit (asks first)" : "Only offered where the net beat holding"}
                            aria-label={`Use on this stock: ${r.symbol}`}
                            className="min-h-8 rounded-md px-2 text-[11px] font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10 disabled:opacity-40"
                          >
                            Use on this stock
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-slate-400">
            Hover a row for the reason. &quot;Use on this stock&quot; saves the net and the loss limit as that stock&apos;s own per-trade settings on
            the bot (Settings → Strategy → 5. Stop-loss and target shows them); the best exit time is for you to read, since a bot
            has one square-off time for all its stocks.
          </p>
        </div>
      ) : null}
    </SettingsCard>
  );
}

function Tile({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-slate-800 p-2.5">
      <div className="text-[11px] text-slate-400">{label}</div>
      <div className="mt-0.5 text-sm font-semibold">{value}</div>
    </div>
  );
}
