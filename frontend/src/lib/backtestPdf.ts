/**
 * One backtest (replay run) as a PDF: settings, totals, day-wise P&L and
 * every trade. Built in the browser; jsPDF loads only when asked for.
 */
import { GAP_GROUP_WORDS, TREND_GROUP_WORDS, gapGroup, gapShort, trendGroup, trendShort, trendText, type GapGroup, type TrendGroup } from "./trendAtEntry";
import { istStamp } from "@/lib/format";
import { pnlAtPrice, type MarketRead, type ReplayRun, type TradeRow } from "@/lib/smaApi";

/** The PDF's built-in font has no ₹, ≥ or arrows; spell them out. */
export function pdfText(value: string): string {
  return value
    .replace(/₹\s?/g, "Rs ")
    .replace(/≥/g, ">=")
    .replace(/≤/g, "<=")
    .replace(/→/g, "to")
    .replace(/↑/g, " up")
    .replace(/↓/g, " down")
    .replace(/—/g, "-")
    .replace(/−/g, "-");
}

export function pdfMoney(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "-";
  const sign = value > 0 ? "+" : value < 0 ? "-" : "";
  return `${sign}Rs ${Math.abs(value).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function price(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "-";
  return value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function signedPts(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "-";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}`;
}

function day(iso: string): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso;
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-IN", {
    timeZone: "UTC",
    weekday: "short",
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

/** Stocks named in the header line; the rest are counted ("and N more"), every stock is in the tables. */
const SUBTITLE_STOCKS = 30;

const GREEN: [number, number, number] = [4, 120, 87];
const RED: [number, number, number] = [190, 18, 60];
const INK: [number, number, number] = [15, 23, 42];
const MUTED: [number, number, number] = [100, 116, 139];

export type BacktestPdfInput = {
  run: ReplayRun;
  trades: TradeRow[];
  strategy: string;
  settings: [string, string][];
  reasons: Record<string, string>;
  /** A live or simulation book summary reuses this layout with its own words. */
  title?: string;
  subtitle?: string;
  note?: string;
  settingsHead?: [string, string];
  fileName?: string;
  /** Share of a trade's value blocked as intraday margin (the practice wallet's setting, 20 = 5x leverage). */
  marginPct?: number;
  /** Scalp-pick runs (auto-arm, strong-trend, Most active picks): the rule the stocks were picked by, at the end. */
  pickRule?: [string, string][];
  /** The stocks picked each day, with the minute each was armed and why (the replay bar's armed list). */
  pickLog?: { day: string; time: string; symbol: string; source: string; side: string; why: string }[];
  /** Each trade's latest saved Most active read before its entry, by trade id (volume vs usual, money traded). */
  marketReads?: Record<string, MarketRead>;
  /** P&L before charges (default, the screens' basis) or after charges (the backtest switch). */
  basis?: "gross" | "net";
};

/** "2.3× usual / ₹45 cr / read 09:52" for a trade's Most active read at entry, or "-" without one. */
export function marketReadText(read: MarketRead | null | undefined): string {
  if (!read || (read.rvol == null && read.value_cr == null)) return "-";
  const parts = [
    read.rvol == null ? "vol n/a" : `${read.rvol.toFixed(1)}x usual`,
    read.value_cr == null ? "money n/a" : `Rs ${read.value_cr >= 100 ? read.value_cr.toFixed(0) : read.value_cr.toFixed(1)} cr`,
    `read ${new Date(read.time * 1000).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" })}`,
  ];
  return parts.join("\n");
}

/** The full amount a trade would have cost bought outright: qty x entry price. */
export function tradeValue(trade: Pick<TradeRow, "qty" | "entry_price">): number | null {
  const entry = trade.entry_price;
  if (entry == null || !Number.isFinite(entry) || !trade.qty) return null;
  return Math.abs(Number(trade.qty) * entry);
}

/**
 * The most margin blocked at the same moment across the trades: each trade blocks `marginPct` % of its value from
 * its entry to its exit, and the trades that overlap in time add up (an open trade counts to the end).
 */
export function peakMargin(trades: TradeRow[], marginPct: number): { peak: number; count: number; at: string | null } {
  const events: { at: number; delta: number; open: boolean; stamp: string }[] = [];
  for (const r of trades) {
    const value = tradeValue(r);
    const start = r.entry_time ? Date.parse(r.entry_time) : NaN;
    if (value == null || !Number.isFinite(start)) continue;
    const end = r.exit_time ? Date.parse(r.exit_time) : Number.POSITIVE_INFINITY;
    const margin = (value * marginPct) / 100;
    events.push({ at: start, delta: margin, open: true, stamp: r.entry_time ?? "" });
    events.push({ at: end, delta: -margin, open: false, stamp: r.exit_time || "" });
  }
  // Exits before entries at the same instant, so a reverse does not double count.
  events.sort((a, b) => a.at - b.at || Number(a.open) - Number(b.open));
  let now = 0;
  let count = 0;
  let peak = 0;
  let peakCount = 0;
  let at: string | null = null;
  for (const e of events) {
    now += e.delta;
    count += e.open ? 1 : -1;
    if (now > peak + 1e-9) {
      peak = now;
      peakCount = count;
      at = e.stamp;
    }
  }
  return { peak, count: peakCount, at };
}

export async function downloadBacktestPdf({
  run,
  trades,
  strategy,
  settings,
  reasons,
  title,
  subtitle,
  note,
  settingsHead,
  fileName,
  marginPct = 20,
  pickRule,
  pickLog,
  marketReads,
  basis = "gross",
}: BacktestPdfInput): Promise<void> {
  const pnlHead = `P&L (${basis === "net" ? "after" : "before"} charges)`;
  const [{ jsPDF }, { autoTable }] = await Promise.all([import("jspdf"), import("jspdf-autotable")]);
  const doc = new jsPDF({ orientation: "landscape", unit: "pt", format: "a4" });
  const width = doc.internal.pageSize.getWidth();
  const margin = 36;
  const t = run.totals;
  const tone = (value: number | null | undefined) => (value == null || value === 0 ? INK : value > 0 ? GREEN : RED);
  const after = () => (doc as unknown as { lastAutoTable: { finalY: number } }).lastAutoTable.finalY;

  // What the run would have made had every trade closed at its max high, its
  // max low, its best price or its worst price (before charges).
  const ranged = trades.filter((r) => r.max_high != null && r.max_low != null);
  const sum = (pick: (r: TradeRow) => number | null) => ranged.reduce((acc, r) => acc + (pick(r) ?? 0), 0);
  const atHigh = sum((r) => pnlAtPrice(r, r.max_high));
  const atLow = sum((r) => pnlAtPrice(r, r.max_low));
  const best = sum((r) => Math.max(pnlAtPrice(r, r.max_high) ?? 0, pnlAtPrice(r, r.max_low) ?? 0));
  const worst = sum((r) => Math.min(pnlAtPrice(r, r.max_high) ?? 0, pnlAtPrice(r, r.max_low) ?? 0));
  const rangeNote = ranged.length === trades.length ? "" : ` (${ranged.length} of ${trades.length} trades have a range)`;
  const rangeRows: [string, string][] = ranged.length
    ? [
        [`All closed at max high, before charges${rangeNote}`, pdfMoney(atHigh)],
        ["All closed at max low", pdfMoney(atLow)],
        ["Best case (each at its best price)", pdfMoney(best)],
        ["Worst case (each at its worst price)", pdfMoney(worst)],
      ]
    : [["Max high / low amounts", "not recorded for these trades"]];
  const rangeTone: Record<string, number> = {
    [`All closed at max high, before charges${rangeNote}`]: atHigh,
    "All closed at max low": atLow,
    "Best case (each at its best price)": best,
    "Worst case (each at its worst price)": worst,
  };

  // Capital: the biggest trade bought outright, what the intraday margin took of it, and the most blocked at once.
  const pct = Number.isFinite(marginPct) && marginPct > 0 ? marginPct : 20;
  const valued = trades.filter((r) => tradeValue(r) != null);
  const biggest = valued.reduce<TradeRow | null>((top, r) => (top == null || (tradeValue(r) ?? 0) > (tradeValue(top) ?? 0) ? r : top), null);
  const biggestValue = biggest ? tradeValue(biggest) ?? 0 : 0;
  const peak = peakMargin(trades, pct);
  const capitalRows: [string, string][] = biggest
    ? [
        [
          "Largest trade, full value",
          `${pdfMoney(biggestValue).replace("+", "")} (${biggest.symbol} ${biggest.qty} x ${price(biggest.entry_price)})`,
        ],
        [`Largest trade, ${pct}% intraday margin`, pdfMoney((biggestValue * pct) / 100).replace("+", "")],
        [
          `Most margin blocked at once (${pct}%)`,
          `${pdfMoney(peak.peak).replace("+", "")}${peak.count > 1 ? ` (${peak.count} trades open)` : ""}${peak.at ? ` at ${pdfText(istStamp(peak.at))}` : ""}`,
        ],
      ]
    : [];

  doc.setFont("helvetica", "bold");
  doc.setFontSize(18);
  doc.setTextColor(...INK);
  const heading = title ?? `Backtest #${run.id}`;
  doc.text(pdfText(heading), margin, 48);
  doc.setFont("helvetica", "normal");
  doc.setFontSize(10);
  doc.setTextColor(...MUTED);
  const range = run.end_date !== run.start_date ? `${day(run.start_date)} to ${day(run.end_date)}` : day(run.start_date);
  // Header lines wrap and push the next one down (a long stock list used to print over the lines below it).
  const textWidth = width - margin * 2;
  let hy = 66;
  const lines = (text: string, gap = 13) => {
    const wrapped = doc.splitTextToSize(pdfText(text), textWidth) as string[];
    doc.text(wrapped, margin, hy);
    hy += wrapped.length * gap;
  };
  const shown = run.symbols.slice(0, SUBTITLE_STOCKS);
  const more = run.symbols.length - shown.length;
  lines(
    subtitle ??
      `${range} · from ${run.start_time} · ${run.status.toLowerCase()} · ${run.days_done}/${run.days_total} days · ${run.symbols.length} stock${
        run.symbols.length === 1 ? "" : "s"
      }: ${shown.join(", ")}${more > 0 ? ` and ${more} more` : ""}`
  );
  lines(
    `${note ?? "Practice replay on Groww 1-minute candles. No order was sent."} Generated ${new Date().toLocaleString("en-IN", {
      timeZone: "Asia/Kolkata",
      dateStyle: "medium",
      timeStyle: "short",
    })} IST.`
  );
  hy += 6;
  doc.setTextColor(...INK);
  doc.setFont("helvetica", "bold");
  lines(strategy);
  hy += 2;

  // Totals first; the settings the run used are on the last page.
  autoTable(doc, {
    startY: hy,
    margin: { left: margin, right: margin },
    theme: "grid",
    head: [["Result", ""]],
    body: [
      ["Trades", `${t.trades} (${t.wins} won, ${t.losses} lost)`],
      ["Win rate", `${t.win_rate.toFixed(1)}%`],
      ["Total profit", pdfMoney(t.profit)],
      ["Total loss", pdfMoney(t.loss)],
      [pnlHead, pdfMoney(t.net)],
      ["Max drawdown", pdfMoney(t.max_drawdown)],
      ["Green / red days", `${t.green_days} / ${t.red_days}`],
      ...rangeRows,
      ...capitalRows,
    ],
    styles: { fontSize: 9, cellPadding: 4 },
    headStyles: { fillColor: [30, 41, 59] },
    columnStyles: { 0: { fontStyle: "bold", cellWidth: 260 } },
    didParseCell: (cell) => {
      if (cell.section !== "body" || cell.column.index !== 1) return;
      const label = String(cell.row.raw instanceof Array ? cell.row.raw[0] : "");
      if (label.startsWith("P&L")) cell.cell.styles.textColor = tone(t.net);
      if (label === "Total profit") cell.cell.styles.textColor = GREEN;
      if (label === "Total loss" || label === "Max drawdown") cell.cell.styles.textColor = RED;
      if (label in rangeTone) cell.cell.styles.textColor = tone(rangeTone[label]);
    },
  });
  let y = after() + 22;

  const stocks = run.stocks ?? [];
  if (stocks.length > 1) {
    doc.setFont("helvetica", "bold");
    doc.setFontSize(12);
    doc.text("By stock", margin, y);
    autoTable(doc, {
      startY: y + 6,
      margin: { left: margin, right: margin },
      theme: "striped",
      head: [["Stock", "Trades", "Won", "Lost", "Win %", "Profit", "Loss", "Gross", "Charges", "P&L", "Max DD"]],
      body: stocks.map((s) => [
        s.symbol,
        s.totals.trades,
        s.totals.wins,
        s.totals.losses,
        s.totals.trades ? `${s.totals.win_rate.toFixed(1)}%` : "-",
        pdfMoney(s.totals.profit),
        pdfMoney(s.totals.loss),
        pdfMoney(s.totals.gross),
        pdfMoney(s.totals.charges).replace("+", ""),
        pdfMoney(s.totals.net),
        pdfMoney(s.totals.max_drawdown),
      ]),
      styles: { fontSize: 8.5, cellPadding: 3.5 },
      headStyles: { fillColor: [30, 41, 59] },
      columnStyles: Object.fromEntries([1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((i) => [i, { halign: "right" as const }])),
      didParseCell: (cell) => {
        if (cell.section === "head" && cell.column.index > 0) cell.cell.styles.halign = "right";
        if (cell.section !== "body") return;
        const s = stocks[cell.row.index];
        if (cell.column.index === 0) cell.cell.styles.fontStyle = "bold";
        if (cell.column.index === 9) cell.cell.styles.textColor = tone(s.totals.net);
        if (cell.column.index === 5) cell.cell.styles.textColor = GREEN;
        if (cell.column.index === 6) cell.cell.styles.textColor = RED;
      },
    });
    y = after() + 22;
  }

  // Closed trades by the trend when each opened (stock_regime at entry), worked out from the trades themselves.
  const byTrend = new Map<TrendGroup, { trades: number; wins: number; pnl: number }>();
  for (const r of trades) {
    if (r.exit_price == null) continue;
    const g = trendGroup(r.entry_regime, r.direction);
    const cur = byTrend.get(g) ?? { trades: 0, wins: 0, pnl: 0 };
    cur.trades += 1;
    cur.wins += (r.net_pnl ?? 0) > 0 ? 1 : 0;
    cur.pnl += r.net_pnl ?? 0;
    byTrend.set(g, cur);
  }
  const trendRows = (Object.keys(TREND_GROUP_WORDS) as TrendGroup[]).filter((g) => byTrend.has(g));
  if (trendRows.length && !(trendRows.length === 1 && trendRows[0] === "UNKNOWN")) {
    doc.setFont("helvetica", "bold");
    doc.setFontSize(12);
    doc.text("By trend at entry", margin, y);
    autoTable(doc, {
      startY: y + 6,
      margin: { left: margin, right: margin },
      theme: "striped",
      head: [["When it opened", "Trades", "Won", "Win %", pnlHead]],
      body: trendRows.map((g) => {
        const v = byTrend.get(g)!;
        return [TREND_GROUP_WORDS[g], v.trades, v.wins, v.trades ? `${((100 * v.wins) / v.trades).toFixed(0)}%` : "-", pdfMoney(v.pnl)];
      }),
      styles: { fontSize: 8.5, cellPadding: 3.5 },
      headStyles: { fillColor: [30, 41, 59] },
      columnStyles: Object.fromEntries([1, 2, 3, 4].map((i) => [i, { halign: "right" as const }])),
      didParseCell: (cell) => {
        if (cell.section === "head" && cell.column.index > 0) cell.cell.styles.halign = "right";
        if (cell.section === "body" && cell.column.index === 4) cell.cell.styles.textColor = tone(byTrend.get(trendRows[cell.row.index])!.pnl);
      },
    });
    y = after() + 22;
  }

  // The same trades by trending / fading at entry (the Trend quality card's SMA gap rule), when the run kept it.
  const byGap = new Map<GapGroup, { trades: number; wins: number; pnl: number }>();
  for (const r of trades) {
    if (r.exit_price == null) continue;
    const g = gapGroup(r.entry_regime, r.direction);
    const cur = byGap.get(g) ?? { trades: 0, wins: 0, pnl: 0 };
    cur.trades += 1;
    cur.wins += (r.net_pnl ?? 0) > 0 ? 1 : 0;
    cur.pnl += r.net_pnl ?? 0;
    byGap.set(g, cur);
  }
  const gapRows = (Object.keys(GAP_GROUP_WORDS) as GapGroup[]).filter((g) => byGap.has(g));
  if (gapRows.some((g) => g !== "UNKNOWN")) {
    if (y > doc.internal.pageSize.getHeight() - 120) {
      doc.addPage();
      y = 48;
    }
    doc.setFont("helvetica", "bold");
    doc.setFontSize(12);
    doc.text("By trending / fading at entry", margin, y);
    autoTable(doc, {
      startY: y + 6,
      margin: { left: margin, right: margin },
      theme: "striped",
      head: [["SMA gap when it opened", "Trades", "Won", "Win %", pnlHead]],
      body: gapRows.map((g) => {
        const v = byGap.get(g)!;
        return [GAP_GROUP_WORDS[g], v.trades, v.wins, v.trades ? `${((100 * v.wins) / v.trades).toFixed(0)}%` : "-", pdfMoney(v.pnl)];
      }),
      styles: { fontSize: 8.5, cellPadding: 3.5 },
      headStyles: { fillColor: [30, 41, 59] },
      columnStyles: Object.fromEntries([1, 2, 3, 4].map((i) => [i, { halign: "right" as const }])),
      didParseCell: (cell) => {
        if (cell.section === "head" && cell.column.index > 0) cell.cell.styles.halign = "right";
        if (cell.section === "body" && cell.column.index === 4) cell.cell.styles.textColor = tone(byGap.get(gapRows[cell.row.index])!.pnl);
      },
    });
    doc.setFont("helvetica", "normal");
    doc.setFontSize(8);
    doc.text("Fading = the gap between SMA fast and slow had shrunk under half its widest today since the SMAs went that way.", margin, after() + 12);
    y = after() + 30;
  }

  const handoffs = [...(run.handoff_trail ?? [])].reverse();
  if (handoffs.length) {
    if (y > doc.internal.pageSize.getHeight() - 80) {
      doc.addPage();
      y = 48;
    }
    doc.setFont("helvetica", "bold");
    doc.setFontSize(12);
    doc.text(`Hand-offs (${handoffs.length})`, margin, y);
    autoTable(doc, {
      startY: y + 6,
      margin: { left: margin, right: margin },
      theme: "striped",
      head: [["When", "Stock", "From", "To", "Why", "Trend then", "Result"]],
      body: handoffs.map((h) => [
        h.at ? `${day(h.day)} ${h.at.slice(11, 16)}` : day(h.day),
        h.symbol,
        `Bot ${h.from_bot}`,
        h.to_bot === 2 ? "Bot 2 (choppy)" : h.to_bot === 3 ? "Bot 3 (trend)" : `Bot ${h.to_bot}`,
        pdfText(h.kind_words + (h.why ? ` - ${h.why}` : "")),
        pdfText(trendText(h.regime, null) || "-"),
        pdfText(`${h.moved ? "Moved" : "Not moved"}${h.result ? `: ${h.result}` : ""}`),
      ]),
      styles: { fontSize: 7.5, cellPadding: 3 },
      headStyles: { fillColor: [30, 41, 59] },
    });
    y = after() + 22;
  }

  const days = run.days ?? [];
  doc.setFont("helvetica", "bold");
  doc.setFontSize(12);
  doc.text("Day-wise P&L", margin, y);
  autoTable(doc, {
    startY: y + 6,
    margin: { left: margin, right: margin },
    theme: "striped",
    head: [["Date", "Trades", "Won", "Lost", "Profit", "Loss", "Gross", "Charges", "P&L", "Cumulative"]],
    body: days.length
      ? days.map((d) => [
          day(d.date),
          d.trades,
          d.wins,
          d.losses,
          pdfMoney(d.profit),
          pdfMoney(d.loss),
          pdfMoney(d.gross),
          pdfMoney(d.charges).replace("+", ""),
          pdfMoney(d.net),
          pdfMoney(d.cumulative),
        ])
      : [[{ content: "No closed trades yet.", colSpan: 10 }]],
    styles: { fontSize: 8.5, cellPadding: 3.5 },
    headStyles: { fillColor: [30, 41, 59] },
    columnStyles: Object.fromEntries([1, 2, 3, 4, 5, 6, 7, 8, 9].map((i) => [i, { halign: "right" as const }])),
    didParseCell: (cell) => {
      if (cell.section === "head" && cell.column.index > 0) cell.cell.styles.halign = "right";
      if (cell.section !== "body" || !days.length) return;
      const d = days[cell.row.index];
      if (cell.column.index === 8) cell.cell.styles.textColor = tone(d.net);
      if (cell.column.index === 9) cell.cell.styles.textColor = tone(d.cumulative);
      if (cell.column.index === 4) cell.cell.styles.textColor = GREEN;
      if (cell.column.index === 5) cell.cell.styles.textColor = RED;
    },
  });
  y = after() + 22;

  const rows = [...trades].sort((a, b) => a.id - b.id);
  if (y > doc.internal.pageSize.getHeight() - 80) {
    doc.addPage();
    y = 48;
  }
  doc.setFont("helvetica", "bold");
  doc.setFontSize(12);
  doc.text(`Trades (${rows.length})`, margin, y);
  autoTable(doc, {
    startY: y + 6,
    margin: { left: margin, right: margin },
    theme: "striped",
    head: [["Trade ID", "Stock", "Side", "Qty", "Entry time", "Entry", "Full value", `Margin ${pct}%`, "Exit time", "Exit", "Max high (P&L there)", "Max low (P&L there)", "Points", "Exit reason", "Trend at entry", "Vol vs usual / money at entry", "Charges", pnlHead]],
    body: rows.length
      ? rows.map((r) => [
          r.trade_ref || `#${r.id}`,
          r.symbol,
          r.direction === "LONG" ? "Long" : r.direction === "SHORT" ? "Short" : r.direction,
          r.qty,
          pdfText(istStamp(r.entry_time)),
          price(r.entry_price),
          tradeValue(r) == null ? "-" : price(tradeValue(r)),
          tradeValue(r) == null ? "-" : price(((tradeValue(r) ?? 0) * pct) / 100),
          pdfText(r.exit_time ? istStamp(r.exit_time) : "open"),
          price(r.exit_price),
          r.max_high == null ? "-" : `${price(r.max_high)}\n${pdfMoney(pnlAtPrice(r, r.max_high))}`,
          r.max_low == null ? "-" : `${price(r.max_low)}\n${pdfMoney(pnlAtPrice(r, r.max_low))}`,
          signedPts(r.points),
          r.exit_price == null ? "Open" : reasons[r.exit_reason || ""] ?? (r.exit_reason || "Closed"),
          [(trendShort(r.entry_regime, r.direction) ?? "-").replace(/ [↑↓]/, ""), gapShort(r.entry_regime, r.direction)?.replace(/ [▲▼]/, "")]
            .filter(Boolean)
            .join("\n"),
          marketReadText(marketReads?.[String(r.id)]),
          r.brokerage_and_taxes == null ? "-" : pdfMoney(r.brokerage_and_taxes).replace("+", ""),
          pdfMoney(r.net_pnl),
        ])
      : [[{ content: "No closed trades.", colSpan: 18 }]],
    styles: { fontSize: 7.5, cellPadding: 3 },
    headStyles: { fillColor: [30, 41, 59] },
    columnStyles: Object.fromEntries([0, 3, 5, 6, 7, 9, 10, 11, 12, 16, 17].map((i) => [i, { halign: "right" as const }])),
    didParseCell: (cell) => {
      if (cell.section === "head" && [0, 3, 5, 6, 7, 9, 10, 11, 12, 16, 17].includes(cell.column.index)) cell.cell.styles.halign = "right";
      if (cell.section !== "body" || !rows.length) return;
      const r = rows[cell.row.index];
      if (cell.column.index === 17 || cell.column.index === 2) cell.cell.styles.textColor = tone(r.net_pnl);
      if (cell.column.index === 12) cell.cell.styles.textColor = tone(r.points);
      if (cell.column.index === 10) cell.cell.styles.textColor = tone(pnlAtPrice(r, r.max_high));
      if (cell.column.index === 11) cell.cell.styles.textColor = tone(pnlAtPrice(r, r.max_low));
    },
  });

  // The settings the run used, on a page of their own at the end (owner's request), then how its stocks were picked.
  if (settings.length) {
    doc.addPage();
    doc.setFont("helvetica", "bold");
    doc.setFontSize(12);
    doc.setTextColor(...INK);
    doc.text(settingsHead?.[0] === "Setting" || !settingsHead ? "Settings this run used" : pdfText(settingsHead[0]), margin, 48);
    autoTable(doc, {
      startY: 56,
      margin: { left: margin, right: margin },
      theme: "grid",
      head: [settingsHead ?? ["Setting", "Value"]],
      body: settings.map(([k, v]) => [pdfText(k), pdfText(v)]),
      styles: { fontSize: 8.5, cellPadding: 3.5 },
      headStyles: { fillColor: [30, 41, 59] },
      columnStyles: { 0: { fontStyle: "bold", cellWidth: 200 } },
    });
  }
  if (pickRule?.length || pickLog?.length) {
    // How the stocks were picked (Scalp-pick runs): the rule, then each day's armed stocks with their minute.
    let py = after() + 24;
    if (py > doc.internal.pageSize.getHeight() - 100) {
      doc.addPage();
      py = 48;
    }
    doc.setFont("helvetica", "bold");
    doc.setFontSize(12);
    doc.setTextColor(...INK);
    doc.text("How the stocks were picked", margin, py);
    if (pickRule?.length) {
      autoTable(doc, {
        startY: py + 6,
        margin: { left: margin, right: margin },
        theme: "grid",
        head: [["Setting", "Value"]],
        body: pickRule.map(([k, v]) => [pdfText(k), pdfText(v)]),
        styles: { fontSize: 8, cellPadding: 3 },
        headStyles: { fillColor: [30, 41, 59] },
        columnStyles: { 0: { cellWidth: 200 } },
      });
      py = after() + 18;
    }
    if (pickLog?.length) {
      if (py > doc.internal.pageSize.getHeight() - 80) {
        doc.addPage();
        py = 48;
      }
      doc.setFont("helvetica", "bold");
      doc.setFontSize(12);
      doc.setTextColor(...INK);
      doc.text(`Stocks armed each day (${pickLog.length})`, margin, py);
      autoTable(doc, {
        startY: py + 6,
        margin: { left: margin, right: margin },
        theme: "striped",
        head: [["Day", "Armed at", "Stock", "Found by", "Side", "Why"]],
        body: pickLog.map((r) => [pdfText(day(r.day)), r.time || "-", r.symbol, pdfText(r.source || "-"), r.side || "-", pdfText(r.why || "-")]),
        styles: { fontSize: 7.5, cellPadding: 3 },
        headStyles: { fillColor: [30, 41, 59] },
      });
    }
  }

  const pages = doc.getNumberOfPages();
  for (let i = 1; i <= pages; i += 1) {
    doc.setPage(i);
    doc.setFont("helvetica", "normal");
    doc.setFontSize(8);
    doc.setTextColor(...MUTED);
    doc.text(pdfText(`PalTra · ${heading} · page ${i} of ${pages}`), margin, doc.internal.pageSize.getHeight() - 18);
  }
  doc.save(fileName ?? `backtest-${run.id}-${run.start_date}${run.end_date !== run.start_date ? `_to_${run.end_date}` : ""}.pdf`);
}
