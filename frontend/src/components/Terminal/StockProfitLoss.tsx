"use client";

/**
 * The run analysis page's "Profit and loss trades" card: for each stock, or each share-price range, how many trades
 * ended in profit and in loss, what the winners made, what the losers lost and what is left. One order for the chart
 * and the table. Display only (backend run_analysis._tally).
 */

import clsx from "clsx";
import { ArrowDown, ArrowUp, Download } from "lucide-react";
import { useMemo, useState } from "react";
import { C, Legend, Tip, money, useWidth } from "@/components/PnlDashboard/charts";
import { Card, Tile, tone } from "@/components/Terminal/runAnalysisParts";
import { NewTag } from "@/components/ui/NewTag";
import { saveFile } from "@/lib/chartTable";
import type { RunAnalysis, TradeTally } from "@/lib/smaApi";

type Row = TradeTally & { key: string; name: string; order: number; stocks?: number; up?: number; down?: number };
type SortKey = "name" | "price" | "trades" | "wins" | "losses" | "winPct" | "profit" | "loss" | "pnl" | "stocks";
type Measure = "money" | "count";

const rs = (v: number) => `₹${v.toLocaleString("en-IN", { maximumFractionDigits: v < 100 ? 2 : 0 })}`;
const winPct = (r: TradeTally) => (r.trades ? (r.wins / r.trades) * 100 : 0);
const pctText = (v: number) => `${Math.round(v)}%`;
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
const bandName = (from: number, to: number | null) => (to == null ? `${rs(from)} and above` : from === 0 ? `Under ${rs(to)}` : `${rs(from)} to ${rs(to)}`);
const sortValue = (r: Row, k: SortKey) => (k === "winPct" ? winPct(r) : k === "name" ? r.order : (r[k] ?? 0));

/** One row per stock or price range: losers run left from the middle line, winners right. */
function Butterfly({ rows, measure }: { rows: Row[]; measure: Measure }) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const rowH = 24;
  const height = rows.length * rowH + 4;
  const nameW = w < 520 ? 92 : 128;
  const labelW = w < 420 ? 44 : 72;
  const left = (r: Row) => (measure === "money" ? Math.abs(r.loss) : r.losses);
  const right = (r: Row) => (measure === "money" ? r.profit : r.wins);
  const max = Math.max(1, ...rows.map((r) => Math.max(left(r), right(r))));
  const half = (w - nameW - labelW * 2) / 2;
  const mid = nameW + labelW + half;
  const text = (v: number, sign: string) =>
    v === 0 ? "" : measure === "count" ? String(v) : w < 420 ? `${sign}${v >= 1e5 ? `${(v / 1e5).toFixed(1)}L` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}k` : v.toFixed(0)}` : `${sign}₹${Math.round(v).toLocaleString("en-IN")}`;
  const hit = hover != null ? rows[hover] : null;
  return (
    <div ref={ref} className="relative w-full min-w-0">
      <svg width={w} height={height} className="block select-none" role="img" aria-label="Losing trades on the left, winning trades on the right, for each row. The table below has the same numbers." onPointerLeave={() => setHover(null)}>
        {rows.map((r, i) => {
          const y = 2 + i * rowH;
          const lw = (left(r) / max) * half;
          const rw = (right(r) / max) * half;
          return (
            <g key={r.key} onPointerEnter={() => setHover(i)}>
              <rect x={0} y={y} width={w} height={rowH} rx={3} fill={hover === i ? "rgb(148 163 184 / 0.12)" : "transparent"} />
              <text x={4} y={y + 16} fontSize="12" fontWeight="600" fill="currentColor" className="text-slate-200">
                {r.name.length > (w < 520 ? 12 : 18) ? `${r.name.slice(0, w < 520 ? 11 : 17)}…` : r.name}
              </text>
              {lw > 0 ? <rect x={mid - 1 - Math.max(2, lw)} y={y + 6} width={Math.max(2, lw)} height={12} rx={3} fill={C.loss} /> : null}
              {rw > 0 ? <rect x={mid + 1} y={y + 6} width={Math.max(2, rw)} height={12} rx={3} fill={C.profit} /> : null}
              <text x={mid - lw - 7} y={y + 16} textAnchor="end" fontSize="11" fill="currentColor" className="text-slate-300">
                {text(left(r), "−")}
              </text>
              <text x={mid + rw + 7} y={y + 16} fontSize="11" fill="currentColor" className="text-slate-300">
                {text(right(r), "+")}
              </text>
            </g>
          );
        })}
        <line x1={mid} x2={mid} y1={0} y2={height} stroke={C.axis} strokeWidth={1} />
      </svg>
      {hit && hover != null ? (
        <div className="pointer-events-none absolute inset-x-0" style={{ top: hover * rowH > height - 130 ? Math.max(0, hover * rowH - 130) : (hover + 1) * rowH - 4 }}>
          <Tip x={mid - 90} w={w * 2}>
            <div className="font-semibold text-slate-100">{hit.name}</div>
            <div>{plural(hit.wins, "trade")} in profit: <span className="text-profit">{money(hit.profit)}</span></div>
            <div>{plural(hit.losses, "trade")} in loss: <span className="text-loss">{money(hit.loss)}</span></div>
            <div>Total P&amp;L: <span className={tone(hit.pnl)}>{money(hit.pnl)}</span></div>
          </Tip>
        </div>
      ) : null}
    </div>
  );
}

function Switch<T extends string>({ label, value, options, onPick }: { label: string; value: T; options: [T, string][]; onPick: (v: T) => void }) {
  return (
    <div role="group" aria-label={label} className="inline-flex overflow-hidden rounded-md border border-slate-600 text-xs">
      {options.map(([v, words]) => (
        <button key={v} type="button" aria-pressed={value === v} onClick={() => onPick(v)} className={clsx("px-2.5 py-1", value === v ? "bg-accentSky font-semibold text-on-accent" : "text-slate-300 hover:bg-white/5")}>
          {words}
        </button>
      ))}
    </div>
  );
}

export function StockProfitLoss({ data }: { data: RunAnalysis }) {
  const [group, setGroup] = useState<"stock" | "price">("stock");
  const [measure, setMeasure] = useState<Measure>("money");
  const [find, setFind] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; down: boolean }>({ key: "pnl", down: true });
  const t = data.totals;
  const up = data.stocks.filter((x) => x.pnl > 0).length;
  const down = data.stocks.filter((x) => x.pnl < 0).length;

  const all = useMemo<Row[]>(() => {
    if (group === "price")
      return data.price_bands.map((b, i) => ({ ...b, key: String(b.from), name: bandName(b.from, b.to), order: i, up: b.stocks_up, down: b.stocks_down }));
    const names = data.stocks.map((x) => x.symbol).sort();
    return data.stocks.map((x) => ({ ...x, key: x.symbol, name: x.symbol, order: names.indexOf(x.symbol) }));
  }, [data, group]);
  const rows = useMemo(() => {
    const q = find.trim().toUpperCase();
    const keep = group === "stock" && q ? all.filter((r) => r.name.includes(q)) : all;
    const way = sort.down ? -1 : 1;
    return [...keep].sort((a, b) => way * (sortValue(a, sort.key) - sortValue(b, sort.key)) || a.order - b.order);
  }, [all, find, group, sort]);
  const sum = (k: "trades" | "wins" | "losses" | "flat" | "profit" | "loss" | "pnl") => rows.reduce((s, r) => s + r[k], 0);
  const total = { trades: sum("trades"), wins: sum("wins"), losses: sum("losses"), flat: sum("flat"), profit: sum("profit"), loss: sum("loss"), pnl: sum("pnl") };
  const pick = (g: "stock" | "price") => {
    setGroup(g);
    setSort(g === "stock" ? { key: "pnl", down: true } : { key: "name", down: false });
  };
  const cols: { key: SortKey; label: string; left?: boolean }[] = [
    { key: "name", label: group === "stock" ? "Stock" : "Share price", left: true },
    group === "stock" ? { key: "price", label: "Price" } : { key: "stocks", label: "Stocks" },
    { key: "trades", label: "Trades" },
    { key: "wins", label: "In profit" },
    { key: "losses", label: "In loss" },
    { key: "winPct", label: "Win %" },
    { key: "profit", label: "Profit amount" },
    { key: "loss", label: "Loss amount" },
    { key: "pnl", label: "Total P&L" },
  ];
  const csv = () => {
    const head = [group === "stock" ? "stock" : "share_price", ...(group === "stock" ? ["average_price", "lowest_price", "highest_price"] : ["stocks", "stocks_in_profit", "stocks_in_loss"]), "trades", "in_profit", "in_loss", "at_zero", "win_pct", "profit_amount", "loss_amount", "total_pnl", "best_trade", "worst_trade"];
    const body = rows.map((r) => [`"${r.name}"`, ...(group === "stock" ? [r.price, r.price_low, r.price_high] : [r.stocks, r.up, r.down]), r.trades, r.wins, r.losses, r.flat, winPct(r).toFixed(1), r.profit, r.loss, r.pnl, r.best, r.worst].map((v) => v ?? ""));
    saveFile(`run-${data.run.id}-profit-loss-${group === "stock" ? "stocks" : "share-price"}.csv`, [head, ...body].map((r) => r.join(",")).join("\n"), "text/csv");
  };
  const num = "whitespace-nowrap px-2 py-1 text-right font-mono tabular-nums";

  return (
    <Card
      id="winloss"
      title={
        <span className="flex items-center gap-2">
          Profit and loss trades, stock by stock <NewTag id="bt-analysis-winloss" />
        </span>
      }
      right={
        <button type="button" onClick={csv} className="inline-flex items-center gap-1 text-xs text-accentSky">
          <Download className="h-3.5 w-3.5" aria-hidden /> CSV
        </button>
      }
    >
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        <Tile label="Trades in profit" value={t.wins} cls="text-profit" sub={`${pctText(winPct(t))} of ${plural(t.trades, "trade")}`} />
        <Tile label="Trades in loss" value={t.losses} cls="text-loss" sub={`${pctText(t.trades ? (t.losses / t.trades) * 100 : 0)}${t.flat ? ` · ${t.flat} ended at ₹0` : ""}`} />
        <Tile label="Profit amount" value={money(t.profit)} cls="text-profit" sub="all winning trades added up" />
        <Tile label="Loss amount" value={money(t.loss)} cls="text-loss" sub={<>total P&amp;L: <span className={tone(t.pnl)}>{money(t.pnl)}</span></>} />
      </div>
      <p className="text-xs text-slate-400">
        {plural(data.stocks.length, "stock")} traded: {up} ended in profit, {down} in loss. {data.basis === "net" ? "After" : "Before"} charges.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Switch label="Group by" value={group} onPick={pick} options={[["stock", "By stock"], ["price", "By share price"]]} />
        <Switch label="The chart shows" value={measure} onPick={setMeasure} options={[["money", "Chart: amount"], ["count", "Chart: number of trades"]]} />
        {group === "stock" ? (
          <input value={find} onChange={(e) => setFind(e.target.value)} placeholder="Find a stock" aria-label="Find a stock" className="w-32 rounded border border-white/15 bg-black/30 px-2 py-1 text-xs text-slate-100" />
        ) : (
          <span className="text-xs text-slate-400">The price each trade was entered at.</span>
        )}
      </div>
      {rows.length ? (
        <>
          <Legend items={[{ name: measure === "money" ? "Loss amount" : "Trades in loss", color: C.loss, box: true }, { name: measure === "money" ? "Profit amount" : "Trades in profit", color: C.profit, box: true }]} />
          <div className="max-h-[420px] overflow-y-auto overflow-x-hidden" tabIndex={0} aria-label="Profit and loss chart">
            <Butterfly rows={rows} measure={measure} />
          </div>
          <div className="max-h-[460px] overflow-auto">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-surface text-slate-400">
                <tr>
                  {cols.map((c) => (
                    <th key={c.key} className={clsx("whitespace-nowrap px-2 py-1 font-normal", !c.left && "text-right")} aria-sort={sort.key === c.key ? (sort.down ? "descending" : "ascending") : "none"}>
                      <button type="button" className="inline-flex items-center gap-1 hover:text-slate-200" onClick={() => setSort((s) => ({ key: c.key, down: s.key === c.key ? !s.down : c.key !== "name" && c.key !== "loss" }))}>
                        {c.label}
                        {sort.key === c.key ? sort.down ? <ArrowDown className="h-3 w-3" aria-hidden /> : <ArrowUp className="h-3 w-3" aria-hidden /> : null}
                      </button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.key} className="border-t border-white/5">
                    <td className="whitespace-nowrap px-2 py-1 font-semibold text-slate-200">{r.name}</td>
                    {group === "stock" ? (
                      <td className={num} title={r.price_low != null && r.price_high != null ? `Average entry price. Lowest ${rs(r.price_low)}, highest ${rs(r.price_high)}` : undefined}>
                        {r.price != null ? rs(r.price) : "—"}
                      </td>
                    ) : (
                      <td className={num}>
                        {r.stocks} <span className="font-sans text-slate-400">({r.up} up, {r.down} down)</span>
                      </td>
                    )}
                    <td className={num}>{r.trades}</td>
                    <td className={clsx(num, "text-profit")}>{r.wins}</td>
                    <td className={clsx(num, "text-loss")}>{r.losses}</td>
                    <td className={num}>{pctText(winPct(r))}</td>
                    <td className={clsx(num, tone(r.profit))} title={r.best != null ? `Best trade ${money(r.best)}` : undefined}>{money(r.profit)}</td>
                    <td className={clsx(num, tone(r.loss))} title={r.worst != null ? `Worst trade ${money(r.worst)}` : undefined}>{money(r.loss)}</td>
                    <td className={clsx(num, "font-semibold", tone(r.pnl))}>{money(r.pnl)}</td>
                  </tr>
                ))}
              </tbody>
              <tfoot className="sticky bottom-0 bg-surface font-semibold">
                <tr className="border-t border-white/20">
                  <td className="px-2 py-1 text-slate-200">Total</td>
                  <td className={num} />
                  <td className={num}>{total.trades}</td>
                  <td className={clsx(num, "text-profit")}>{total.wins}</td>
                  <td className={clsx(num, "text-loss")}>{total.losses}</td>
                  <td className={num}>{pctText(total.trades ? (total.wins / total.trades) * 100 : 0)}</td>
                  <td className={clsx(num, tone(total.profit))}>{money(total.profit)}</td>
                  <td className={clsx(num, tone(total.loss))}>{money(total.loss)}</td>
                  <td className={clsx(num, tone(total.pnl))}>{money(total.pnl)}</td>
                </tr>
              </tfoot>
            </table>
          </div>
        </>
      ) : (
        <p className="text-sm text-slate-500">{find ? "No stock with that name in this run." : "No closed trades in this run."}</p>
      )}
    </Card>
  );
}
