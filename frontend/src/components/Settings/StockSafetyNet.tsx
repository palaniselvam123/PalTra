"use client";

import { Fragment, useMemo, useState } from "react";
import clsx from "clsx";
import { ChevronDown, ChevronRight, Download, Loader2, ShieldCheck, Wand2 } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { inr, smaApi, type ArmTarget, type SafetyNetJudge, type StockNetBest, type StockNetDay, type StockNetRow } from "@/lib/smaApi";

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

const signed = (v: number) => `${v < 0 ? "-" : v > 0 ? "+" : ""}${inr(Math.abs(v), 0)}`;
const money = (v: number) => <span className={clsx("tabular-nums", v > 0 ? "text-profit" : v < 0 ? "text-loss" : "text-slate-300")}>{signed(v)}</span>;

type Show = "ALL" | StockNetRow["verdict"];

/**
 * Stock-wise safety net (backend stock_net.py): for each stock, the loss quit, net start, keep % and exit time that
 * made the most on its own past P&L, against holding to the close. Read-only apart from "Use on this stock", which
 * saves the numbers as that stock's own day net and day loss on a practice bot (stock_day_net.py: the stock closes and
 * stops for the day, the rule measured here; the usual stock settings route). No order is placed.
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
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (sym: string) =>
    setOpen((o) => {
      const n = new Set(o);
      if (n.has(sym)) n.delete(sym);
      else n.add(sym);
      return n;
    });

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setData(await smaApi.stockNetBest({ source, runs: source === "replay" ? runs.replace(/\s+/g, "") : undefined, last, bot, scope, judge }));
      setSaved({});
      setTicked(new Set());
      setOpen(new Set());
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not work it out");
    } finally {
      setBusy(false);
    }
  };

  const rows = useMemo(() => (data?.rows ?? []).filter((r) => show === "ALL" || r.verdict === show), [data, show]);
  const live = data?.mode === "LIVE";

  /** A row whose numbers can be put on the stock: a net that beat holding, on a practice bot, not saved yet. */
  const usable = (r: StockNetRow) => Boolean(r.pick && !live && r.pick.diff > 0 && !saved[r.symbol]?.startsWith("Saved"));
  const ruleText = (rule: NonNullable<StockNetRow["pick"]>["rule"]) =>
    `net from +${inr(rule.start, 0)}, keep ${rule.keep} %` +
    (rule.start2 > 0 ? `, then ${rule.keep2} % from +${inr(rule.start2, 0)}` : "") +
    `; loss limit ${rule.stop > 0 ? inr(rule.stop, 0) : "none"}`;
  const NOTE =
    "When either is reached the bot closes the stock and does not trade it again that day: the same rule this card measured. " +
    "The per-trade safety net and loss limit this card saved before are switched off for the stock.";

  const use = async (r: StockNetRow) => {
    if (!data || !r.pick) return;
    const rule = r.pick.rule;
    const text =
      `Put these on ${r.symbol} as its own settings on Bot ${data.bot} (practice)?\n\n` +
      `• Stock's day net: once ${r.symbol}'s day profit reaches +${inr(rule.start)}, keep ${rule.keep} % of its best day` +
      (rule.start2 > 0 ? `, then ${rule.keep2} % from +${inr(rule.start2)}` : "") +
      `\n• Stock's day loss: ${rule.stop > 0 ? inr(rule.stop) : "none"}\n\n` + NOTE;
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
    const values = {
      stock_day_net: true,
      stock_day_net_start: rule.start,
      stock_day_net_keep: rule.keep,
      stock_day_net_start2: rule.start2 > 0 ? rule.start2 : 0,
      stock_day_net_keep2: rule.start2 > 0 ? rule.keep2 : 75,
      stock_day_loss: rule.stop,
    };
    try {
      await smaApi.saveStockConfigOn(data.bot as ArmTarget, r.symbol, {
        // The stock's whole day, as this card measures it (backend stock_day_net.py): closed and done for the day.
        ...values,
        // The per-trade net and loss limit this card used to save measured one trade only: switched off.
        target_net: false,
        trade_loss_rs: 0,
      });
      // Note the days these numbers were learned from (stock_net_learned.py), shown next to the stock in Settings.
      const days = (r.day_rows ?? []).map((d) => d.day).sort();
      let note = "";
      if (days.length) {
        try {
          await smaApi.noteStockNetLearned({
            bot: data.bot,
            symbol: r.symbol,
            first: days[0],
            last: days[days.length - 1],
            days: r.days,
            source: data.source,
            runs: data.runs,
            values,
          });
        } catch {
          note = " (the learned-from days were not noted)";
        }
      }
      setSaved((s) => ({ ...s, [r.symbol]: "Saved" + note }));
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
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <span className="text-slate-400">Day by day:</span>
              <button
                type="button"
                onClick={() => setOpen(new Set(rows.filter((r) => r.day_rows?.length).map((r) => r.symbol)))}
                className="min-h-8 rounded-md px-2 text-[11px] font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5"
              >
                Open all
              </button>
              <button
                type="button"
                onClick={() => setOpen(new Set())}
                className="min-h-8 rounded-md px-2 text-[11px] font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5"
              >
                Close all
              </button>
              <NewTag id="stock-net-days" />
              <span className="text-slate-500">or click a stock&apos;s name.</span>
            </div>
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
                    <Fragment key={r.symbol}>
                    <tr className="border-t border-slate-800/70 [&>td]:whitespace-nowrap [&>td]:px-2 [&>td]:py-1.5 [&>td]:text-right" title={r.why}>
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
                        <button
                          type="button"
                          onClick={() => toggle(r.symbol)}
                          aria-expanded={open.has(r.symbol)}
                          disabled={!r.day_rows?.length}
                          title={r.day_rows?.length ? "Show this stock's P&L day by day" : undefined}
                          className="inline-flex min-h-8 items-center gap-1 rounded-md pr-1 hover:text-accentSky disabled:hover:text-slate-100"
                        >
                          {r.day_rows?.length ? (
                            open.has(r.symbol) ? <ChevronDown size={13} aria-hidden /> : <ChevronRight size={13} aria-hidden />
                          ) : null}
                          {r.symbol}
                        </button>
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
                          <span className={saved[r.symbol].startsWith("Saved") ? "text-profit" : "text-loss"}>{saved[r.symbol]}</span>
                        ) : (
                          <button
                            type="button"
                            disabled={!p || live || p.diff <= 0 || bulk}
                            onClick={() => void use(r)}
                            title={p && p.diff > 0 ? "Save as this stock's own day net and day loss: closed and done for the day, as measured here (asks first)" : "Only offered where the net beat holding"}
                            aria-label={`Use on this stock: ${r.symbol}`}
                            className="min-h-8 rounded-md px-2 text-[11px] font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10 disabled:opacity-40"
                          >
                            Use on this stock
                          </button>
                        )}
                      </td>
                    </tr>
                    {open.has(r.symbol) && r.day_rows?.length ? (
                      <tr className="bg-white/[0.02]">
                        <td colSpan={16} className="px-2 pb-3 pt-1">
                          <StockDays row={r} />
                        </td>
                      </tr>
                    ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-slate-400">
            Hover a row for the reason. &quot;Use on this stock&quot; saves the numbers as that stock&apos;s own day net and day loss on the
            bot: when the stock&apos;s day P&amp;L falls back to the net, or reaches the loss, the bot closes it and does not trade it again
            that day, the same rule this table measures (Settings → Strategy → 5. Stop-loss and target shows them). The numbers are
            the best on these past days, so expect a little less on new days. The best exit time is for you to read, since a bot has
            one square-off time for all its stocks.
          </p>
        </div>
      ) : null}
    </SettingsCard>
  );
}

const dayLabel = (iso: string) => {
  const d = new Date(`${iso}T00:00:00Z`);
  return d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
};

/** One stock's days (stock_net.day_rows): held to the close, the day's best / worst and when, with the picked net,
 * at the best exit time, plus bars of each day and a CSV. Display only. */
function StockDays({ row }: { row: StockNetRow }) {
  const days: StockNetDay[] = row.day_rows ?? [];
  const pick = row.pick;
  const at = row.time?.at;
  const top = Math.max(1, ...days.flatMap((d) => [Math.abs(d.close), Math.abs(d.net ?? 0)]));
  const csv = () => {
    const head = ["day", "held_to_close", "best", "best_at", "worst", "worst_at", "with_net", "net_closed_at", "closed_by", `at_${at ?? "time"}`];
    const lines = days.map((d) =>
      [d.day, d.close, d.best, d.best_at, d.low, d.low_at, d.net ?? "", d.net_at ?? "", d.net_kind ?? "", d.at_time ?? ""].join(","),
    );
    const blob = new Blob([[head.join(","), ...lines].join("\n")], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `stock-net-${row.symbol}-days.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
  const sum = (f: (d: StockNetDay) => number | null) => days.reduce((a, d) => a + (f(d) ?? 0), 0);
  const bar = (v: number, tone: string) => (
    <span className="relative inline-block h-2 w-24 align-middle" aria-hidden>
      <span className="absolute inset-y-0 left-1/2 w-px bg-slate-600" />
      <span
        className={clsx("absolute inset-y-0", tone)}
        style={v >= 0 ? { left: "50%", width: `${(v / top) * 50}%` } : { right: "50%", width: `${(-v / top) * 50}%` }}
      />
    </span>
  );
  return (
    <div className="sticky left-0 w-fit max-w-[calc(100vw-4rem)] rounded-lg border border-slate-800 p-2">
      <div className="mb-1.5 flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
        <span className="font-semibold text-slate-200">{row.symbol}, day by day</span>
        <span>
          {days.length} day(s), before charges.{pick ? " With the net = the numbers in this row played on that day." : " No net picked for this stock."}
          {at ? ` At ${at} = closing it at that time every day.` : ""}
        </span>
        <button
          type="button"
          onClick={csv}
          className="ml-auto inline-flex min-h-8 items-center gap-1 rounded-md px-2 font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5"
        >
          <Download size={12} aria-hidden /> CSV
        </button>
      </div>
      <div className="overflow-x-auto">
        <table className="w-auto text-xs" data-table-id="stock-safety-net-days">
          <thead className="whitespace-nowrap text-[10px] uppercase text-slate-500 [&_th]:px-2 [&_th]:pb-1 [&_th]:text-right">
            <tr>
              <th className="!text-left">Day</th>
              <th>Held to close</th>
              <th className="!text-left" aria-label="Held to close as a bar" />
              <th title="The day's highest P&L and when">Day&apos;s best</th>
              <th title="The day's lowest P&L and when">Day&apos;s worst</th>
              <th>With the net</th>
              <th className="!text-left" aria-label="With the net as a bar" />
              <th title="When the net or the loss quit closed it">Closed early</th>
              <th>{at ? `At ${at}` : "At the best time"}</th>
            </tr>
          </thead>
          <tbody>
            {days.map((d) => {
              const diff = d.net != null ? d.net - d.close : null;
              return (
                <tr key={d.day} className="border-t border-slate-800/60 [&>td]:whitespace-nowrap [&>td]:px-2 [&>td]:py-1 [&>td]:text-right">
                  <td className="!text-left text-slate-200">{dayLabel(d.day)}</td>
                  <td>{money(d.close)}</td>
                  <td className="!text-left">{bar(d.close, d.close >= 0 ? "bg-profit/70" : "bg-loss/70")}</td>
                  <td>
                    {money(d.best)} <span className="text-slate-500">{d.best_at}</span>
                  </td>
                  <td>
                    {money(d.low)} <span className="text-slate-500">{d.low_at}</span>
                  </td>
                  <td>
                    {d.net != null ? (
                      <>
                        {money(d.net)}
                        {diff != null && Math.abs(diff) >= 0.5 ? <span className="ml-1 text-slate-500">({signed(diff)})</span> : null}
                      </>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="!text-left">{d.net != null ? bar(d.net, d.net >= 0 ? "bg-sky-400/70" : "bg-loss/50") : null}</td>
                  <td className="tabular-nums">
                    {d.net_kind ? (
                      <span className={d.net_kind === "loss" ? "text-loss" : "text-slate-200"}>
                        {d.net_at} · {d.net_kind === "loss" ? "loss quit" : "net"}
                      </span>
                    ) : d.net != null ? (
                      <span className="text-slate-500">held</span>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td>{d.at_time != null ? money(d.at_time) : "—"}</td>
                </tr>
              );
            })}
          </tbody>
          <tfoot className="border-t border-slate-700 font-semibold [&_td]:px-2 [&_td]:py-1 [&_td]:text-right">
            <tr>
              <td className="!text-left text-slate-300">Total</td>
              <td>{money(sum((d) => d.close))}</td>
              <td />
              <td />
              <td />
              <td>{pick ? money(sum((d) => d.net)) : "—"}</td>
              <td />
              <td className="tabular-nums text-slate-300">{pick ? `${days.filter((d) => d.net_kind).length} of ${days.length}` : "—"}</td>
              <td>{at ? money(sum((d) => d.at_time)) : "—"}</td>
            </tr>
          </tfoot>
        </table>
      </div>
    </div>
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
