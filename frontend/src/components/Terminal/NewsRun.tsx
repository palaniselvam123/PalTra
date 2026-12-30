"use client";

/**
 * A news backtest's result on the run detail (backend news_picks.result): what each tag made (High positive, Medium
 * negative, ...), then every headline with its own trade, or why it was not traded. Display only.
 */
import clsx from "clsx";
import { ExternalLink } from "lucide-react";
import { useMemo, useState } from "react";

import { Badge } from "./ui";
import { NewTag } from "@/components/ui/NewTag";
import type { NewsRunResult, NewsTagCode } from "@/lib/smaApi";

export const NEWS_TAGS: { code: NewsTagCode; label: string }[] = [
  { code: "HIGH_POSITIVE", label: "High positive" },
  { code: "HIGH_NEGATIVE", label: "High negative" },
  { code: "MEDIUM_POSITIVE", label: "Medium positive" },
  { code: "MEDIUM_NEGATIVE", label: "Medium negative" },
  { code: "LOW_POSITIVE", label: "Low positive" },
  { code: "LOW_NEGATIVE", label: "Low negative" },
];

export function newsTagLabel(code: string): string {
  return NEWS_TAGS.find((t) => t.code === code)?.label ?? code.replace(/_/g, " ").toLowerCase();
}

/** "high positive, high negative" for a run's one-line name. */
export function newsTagsText(tags: string[] | undefined): string {
  return tags?.length ? tags.map((t) => newsTagLabel(t).toLowerCase()).join(", ") : "all tags";
}

export function NewsTagBadge({ tag }: { tag: string }) {
  return (
    <Badge color={tag.endsWith("POSITIVE") ? "green" : "red"} className="normal-case tracking-normal">
      {newsTagLabel(tag)}
    </Badge>
  );
}

const rs = (v: number | null | undefined) =>
  v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
const tone = (v: number | null | undefined) => (v == null || v === 0 ? "text-slate-300" : v > 0 ? "text-emerald-300" : "text-rose-300");
const day = (iso: string) => new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "UTC" });

export function newsClock(at: string): string {
  const d = new Date(at);
  return Number.isNaN(d.getTime())
    ? at
    : d.toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
}

const EXITS: Record<string, string> = {
  NEWS_HOLD_OVER: "hold time over", EOD_SQUARE_OFF: "end of day", KILL_SWITCH: "day's limit hit", MA_CROSS: "averages crossed",
  ATR_SL_HIT: "stop-loss", TSL_HIT: "trailing stop", SMART_SL_HIT: "smart stop", ST_SL_HIT: "Supertrend stop", VWAP_SL_HIT: "VWAP stop",
  PLAN_SL_HIT: "stop-loss", TARGET_HIT: "target", COLOUR_TURN: "candle colour turned", COUNTER_CANDLES: "counter candles",
  TARGET_NET: "profit safety net", NET_SL_HIT: "profit safety net", TRADE_LOSS_LIMIT: "trade loss limit",
};
const exitWord = (code: string | null) => (code ? EXITS[code] ?? code.replace(/_/g, " ").toLowerCase() : "");

export function NewsHeadline({ title, url }: { title: string; url?: string | null }) {
  return url ? (
    <a href={url} target="_blank" rel="noreferrer" className="text-slate-200 underline-offset-2 hover:underline">
      {title} <ExternalLink size={11} aria-hidden className="inline align-baseline text-slate-400" />
    </a>
  ) : (
    <span className="text-slate-200">{title}</span>
  );
}

export function NewsRun({ news }: { news: NewsRunResult }) {
  const [tag, setTag] = useState("ALL");
  const [show, setShow] = useState("ALL");
  const rows = useMemo(
    () =>
      news.headlines.filter(
        (h) =>
          (tag === "ALL" || h.tag === tag) &&
          (show === "ALL" || (show === "WON" && h.trades > 0 && h.gross > 0) || (show === "LOST" && h.trades > 0 && h.gross <= 0) || (show === "IDLE" && !h.trades && !h.open)),
      ),
    [news.headlines, tag, show],
  );
  const best = [...news.tags].filter((t) => t.traded > 0).sort((a, b) => b.net - a.net);
  const select = "min-h-8 rounded border border-white/10 bg-white/5 px-1.5 text-slate-200";
  return (
    <section className="mb-4 px-2" aria-label="News result">
      <h3 className="mb-1 text-xs uppercase tracking-wider text-slate-400">
        Which news made money <NewTag id="news-backtest" />
      </h3>
      {best.length ? (
        <p className="mb-2 text-sm text-slate-200">
          {best[0].net > 0 ? (
            <>
              Best: <b>{best[0].label}</b> news, <span className={clsx("font-mono font-semibold", tone(best[0].net))}>{rs(best[0].net)}</span> after charges on {best[0].traded}{" "}
              trade{best[0].traded === 1 ? "" : "s"}.
            </>
          ) : (
            <>No kind of news made money after charges in these days.</>
          )}
          {best.length > 1 && best[best.length - 1].net < 0 ? (
            <>
              {" "}
              Worst: <b>{best[best.length - 1].label}</b>, <span className={clsx("font-mono font-semibold", tone(best[best.length - 1].net))}>{rs(best[best.length - 1].net)}</span>.
            </>
          ) : null}
          {best.some((t) => t.traded < 20) ? <span className="text-slate-400"> Under 20 trades of a kind is too few to trust: run more days.</span> : null}
        </p>
      ) : (
        <p className="mb-2 text-sm text-slate-400">No headline has been traded yet.</p>
      )}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] whitespace-nowrap text-left text-xs" data-table-id="news-run-tags">
          <thead className="uppercase tracking-wider text-slate-400">
            <tr className="[&_th]:px-2 [&_th]:py-1.5 [&_th]:font-medium">
              <th>Tag</th>
              <th className="text-right">Headlines</th>
              <th className="text-right">Traded</th>
              <th className="text-right">Win %</th>
              <th className="text-right" title="Before charges">P&amp;L</th>
              <th className="text-right">After charges</th>
              <th className="text-right" title="Average result of a trade in % of its value, before charges">Average a trade</th>
              <th className="text-right" title="Before charges">Best</th>
              <th className="text-right" title="Before charges">Worst</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5 font-mono">
            {news.tags.map((t) => (
              <tr key={t.tag} className="[&_td]:px-2 [&_td]:py-1.5">
                <td>
                  <NewsTagBadge tag={t.tag} />
                </td>
                <td className="text-right text-slate-300">{t.headlines}</td>
                <td className="text-right text-slate-300">{t.traded}</td>
                <td className="text-right text-slate-300">{t.win_pct == null ? "—" : `${t.win_pct.toFixed(0)}%`}</td>
                <td className={clsx("text-right", tone(t.gross))}>{rs(t.gross)}</td>
                <td className={clsx("text-right font-semibold", tone(t.net))}>{rs(t.net)}</td>
                <td className={clsx("text-right", tone(t.avg_pct))}>{t.avg_pct == null ? "—" : `${t.avg_pct > 0 ? "+" : ""}${t.avg_pct.toFixed(2)}%`}</td>
                <td className={clsx("text-right", tone(t.best))}>{rs(t.best)}</td>
                <td className={clsx("text-right", tone(t.worst))}>{rs(t.worst)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {news.other ? (
        <p className="mt-1 text-xs text-slate-400">
          Another {news.other.trades} trade{news.other.trades === 1 ? " was" : "s were"} not opened by the news (the bot&apos;s own signals or armed stocks):{" "}
          <span className={clsx("font-mono", tone(news.other.net))}>{rs(news.other.net)}</span> after charges.
        </p>
      ) : null}

      <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
        <h4 className="uppercase tracking-wider text-slate-400">Every headline</h4>
        <label className="flex items-center gap-1 text-slate-400">
          Tag
          <select value={tag} onChange={(e) => setTag(e.target.value)} className={select}>
            <option value="ALL">all</option>
            {news.tags.map((t) => (
              <option key={t.tag} value={t.tag}>
                {t.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1 text-slate-400">
          Show
          <select value={show} onChange={(e) => setShow(e.target.value)} className={select}>
            <option value="ALL">all</option>
            <option value="WON">in profit</option>
            <option value="LOST">at a loss</option>
            <option value="IDLE">not traded</option>
          </select>
        </label>
        <span className="text-slate-400">{rows.length} shown</span>
      </div>
      <div className="mt-1 max-h-[480px] overflow-auto">
        <table className="w-full min-w-[960px] text-left text-xs" data-table-id="news-run-headlines">
          <thead className="uppercase tracking-wider text-slate-400">
            <tr className="[&_th]:px-2 [&_th]:py-1.5 [&_th]:font-medium">
              <th>News out</th>
              <th>Stock</th>
              <th>Tag</th>
              <th>Trade</th>
              <th className="text-right" title="Before charges">P&amp;L</th>
              <th className="text-right">After charges</th>
              <th>Headline</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5">
            {rows.map((h) => (
              <tr key={`${h.day}${h.symbol}`} className="align-top [&_td]:px-2 [&_td]:py-1.5">
                <td className="whitespace-nowrap font-mono text-slate-300">{newsClock(h.news_at)}</td>
                <td className="font-mono font-semibold text-amber-300">{h.symbol}</td>
                <td className="whitespace-nowrap">
                  <NewsTagBadge tag={h.tag} />
                </td>
                <td className="min-w-[170px] text-slate-300">
                  {h.entry ? (
                    <>
                      <span className={h.side === "LONG" ? "text-sky-300" : "text-violet-300"}>{h.side === "LONG" ? "Bought" : "Sold short"}</span> {day(h.day)} {h.entry}
                      {h.exit ? ` → ${h.exit}` : " (open)"} {h.exit_reason ? <span className="text-slate-400">{exitWord(h.exit_reason)}</span> : null}
                    </>
                  ) : (
                    <span className="text-slate-400">
                      Not traded: {(h.note ?? "").replace(/^not ordered: /, "")}
                    </span>
                  )}
                </td>
                <td className={clsx("text-right font-mono", tone(h.trades ? h.gross : null))}>{h.trades ? rs(h.gross) : "—"}</td>
                <td className={clsx("text-right font-mono font-semibold", tone(h.trades ? h.net : null))}>{h.trades ? rs(h.net) : "—"}</td>
                <td className="min-w-[260px] max-w-md">
                  <NewsHeadline title={h.title} url={h.url} /> <span className="text-slate-400">{h.source}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {news.left_out.length ? (
        <details className="mt-2 text-xs">
          <summary className="min-h-8 cursor-pointer text-slate-300">{news.left_out.length} more headline{news.left_out.length === 1 ? "" : "s"} left out, and why</summary>
          <ul className="mt-1 max-h-60 space-y-1 overflow-auto text-slate-400">
            {news.left_out.map((h, i) => (
              <li key={`${h.day}${h.symbol}${i}`}>
                <span className="font-mono">{newsClock(h.news_at)}</span> <b className="text-slate-300">{h.symbol}</b> {newsTagLabel(h.tag).toLowerCase()}: {h.why}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}
