"use client";

import { useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import { Download, Loader2 } from "lucide-react";
import { smaApi, type ScanScoreRow, type ScanScores, type ScoreShare } from "@/lib/smaApi";
import { FilterRow, NumberFilter, SelectFilter, TextFilter, matchesText } from "@/components/ui/tableTools";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { Pager, usePaged } from "@/components/ui/pagination";
import { GrowwLink } from "@/components/ui/growwLink";
import { ArmCell, csv, pct, tone } from "./oneSidedParts";

type Key = "symbol" | "trend" | "hold" | "held" | "move" | "turn" | "reversed" | "after";
type Show = "ALL" | "FULL" | "STRONG";

const share = (s: ScoreShare, word: string) => (s.stocks ? `${s.yes} of ${s.stocks} ${word} (${Math.round((s.yes / s.stocks) * 100)}%)` : "no stocks");

/**
 * A saved Trend quality scan's Holds 1 hour and Reversal chance as they would have read at its own time, and what really
 * happened after it (past_scores.py). Read-only; Arm only puts a stock on a bot's Trade list.
 */
export function PastScores({
  runId, ready, title, fileBase, armed, arming, onArm,
}: {
  runId: number;
  /** The scan's day has closed, so what happened next is known. */
  ready: boolean;
  title: string;
  fileBase: string;
  armed: Map<string, string[]>;
  arming: string | null;
  onArm: (symbol: string) => void;
}) {
  const [data, setData] = useState<ScanScores | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [show, setShow] = useState<Show>("ALL");
  const [minHold, setMinHold] = useState(0);
  const [maxTurn, setMaxTurn] = useState(100);
  const [query, setQuery] = useState("");

  useEffect(() => {
    if (!ready) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const follow = async (first: boolean) => {
      try {
        const got = first ? await smaApi.scanScoresStart(runId) : await smaApi.scanScores(runId);
        if (!live) return;
        setData(got);
        setError(null);
        if (got.status === "RUNNING") timer = setTimeout(() => void follow(false), 1000);
      } catch (e) {
        if (!live) return;
        setError(e instanceof Error ? e.message : String(e));
      }
    };
    void follow(true);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [runId, ready]);

  const all = useMemo(() => data?.rows ?? [], [data]);
  const shown = useMemo(
    () =>
      all.filter(
        (r) =>
          (show === "ALL" || (show === "STRONG" ? r.strong : r.of > 0 && r.passed === r.of)) &&
          (minHold <= 0 || (r.hold_pct ?? -1) >= minHold) &&
          (maxTurn >= 100 || (r.turn_pct != null && r.turn_pct <= maxTurn)) &&
          matchesText(query, r.symbol)
      ),
    [all, show, minHold, maxTurn, query]
  );
  const { sorted, sort, onSort } = useSort<ScanScoreRow, Key>(shown, (r, k) => {
    switch (k) {
      case "symbol": return r.symbol;
      case "trend": return r.passed;
      case "hold": return r.hold_pct;
      case "held": return r.held == null ? null : r.held ? 1 : 0;
      case "move": return r.day_move_pct;
      case "turn": return r.turn_pct;
      case "reversed": return r.reversed == null ? null : r.reversed ? 1 : 0;
      case "after": return r.after_pct;
    }
  });
  const paged = usePaged(sorted, "scalp.pastscores.pageSize");

  if (!ready) return <p className="py-4 text-center text-xs text-slate-400">What happened next is known after 15:30 on the scan&apos;s day.</p>;
  const running = data?.status === "RUNNING";
  const sum = data?.summary;
  return (
    <div>
      <p className="mb-2 max-w-3xl text-xs text-slate-400">
        The scores each stock would have had at this scan, from the candles closed by then, and what happened after.{" "}
        <b className="text-slate-300">Held</b> = SMA 9 stayed on its side of SMA 21 for the next hour (5-minute candles).{" "}
        <b className="text-slate-300">Reversed</b> = the stock lost half of its move since the open before 15:15.
      </p>
      {data?.taught ? (
        <p className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
          Holds 1 hour was learnt from days up to {data.taught_to}, this one included, so it can look a little better here than it will live. Later days are the fair test.
        </p>
      ) : null}
      {error ? <p className="mb-2 text-xs text-loss" role="alert">{error}</p> : null}
      {running || (!data && !error) ? (
        <p className="mb-2 flex items-center gap-2 text-xs text-slate-400" aria-live="polite">
          <Loader2 size={14} className="animate-spin" /> Working out {data?.done ?? 0} of {data?.total ?? "…"} stocks
        </p>
      ) : null}
      {sum ? (
        <div className="mb-3 grid gap-2 md:grid-cols-3">
          <SummaryBox title="Holds 1 hour: how many held?" lines={sum.hold.map((b) => [b.label, share(b, "held")])} />
          <SummaryBox title="Reversal chance: how many reversed?" lines={sum.turn.map((b) => [b.label, share(b, "reversed")])} />
          <SummaryBox title="Without the scores" lines={[["Passed every check", share(sum.full, "held")], ["Already turned on SMA 9 / 21", `${sum.turned_already} stocks`]]} />
        </div>
      ) : null}
      {data?.status === "DONE" && data.errors?.length ? (
        <p className="mb-2 text-xs text-amber-300">
          {data.errors.length} stocks could not be worked out ({data.errors.slice(0, 5).map((e) => e.symbol).join(", ")}
          {data.errors.length > 5 ? "…" : ""}): {data.errors[0].error}
        </p>
      ) : null}
      {all.length ? (
        <>
          <FilterRow status={`${sorted.length} of ${all.length} stocks`}>
            <SelectFilter
              label="Show"
              value={show}
              onChange={(v) => setShow(v as Show)}
              options={[
                { value: "ALL", label: "All stocks" },
                { value: "STRONG", label: "Strong trend" },
                { value: "FULL", label: "Passed every check" },
              ]}
              className="w-44"
            />
            <NumberFilter label="Holds 1 hour at least" value={minHold} onChange={(v) => setMinHold(Math.max(0, Math.min(95, Math.round(v))))} suffix="%" step={5} min={0} max={95} className="w-44" />
            <NumberFilter label="Reversal chance at most (100 = any)" value={maxTurn} onChange={(v) => setMaxTurn(Math.max(0, Math.min(100, Math.round(v))))} suffix="%" step={5} min={0} max={100} className="w-56" />
            <TextFilter value={query} onChange={setQuery} />
          </FilterRow>
          <div className="overflow-x-auto" ref={paged.anchor}>
            <div className="mb-2 flex flex-wrap items-center gap-2">
              <Pager p={paged} />
              <button
                type="button"
                onClick={() =>
                  csv(
                    `${fileBase}-scores.csv`,
                    ["symbol", "trend", "checks_passed", "checks_of", "holds_1_hour_pct", "hold_note", "held", "crossed_at", "day_move_pct", "reversal_chance_pct", "reversal_note", "reversed", "reversed_at", "move_after_pct"],
                    sorted.map((r) => [r.symbol, r.trend_side, r.passed, r.of, r.hold_pct, r.hold_note, r.held == null ? null : r.held ? "yes" : "no", r.crossed_at, r.day_move_pct, r.turn_pct, r.turn_note, r.reversed == null ? null : r.reversed ? "yes" : "no", r.reversed_at, r.after_pct])
                  )
                }
                className="ml-auto inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5"
              >
                <Download size={14} /> CSV
              </button>
            </div>
            <table className="w-full text-sm" aria-label={`Scores and what happened, ${title}`}>
              <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-2">
                <tr>
                  <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                  <SortTh label="Trend" k="trend" sort={sort} onSort={onSort} text title="The scan's side and how many of its checks passed" />
                  <SortTh label="Holds 1 hour" k="hold" sort={sort} onSort={onSort} num title="How likely the trend was to last another hour" />
                  <SortTh label="Did it hold?" k="held" sort={sort} onSort={onSort} text />
                  <SortTh label="Move at the scan" k="move" sort={sort} onSort={onSort} num title="From the open to the scan" />
                  <SortTh label="Reversal chance" k="turn" sort={sort} onSort={onSort} num title="How likely it was to lose half of that move before 15:15" />
                  <SortTh label="Did it reverse?" k="reversed" sort={sort} onSort={onSort} text />
                  <SortTh label="After, to 15:15" k="after" sort={sort} onSort={onSort} num title="From the scan's price, + = the trend's way. Before charges" />
                  <th className="px-1 pb-2 text-right font-medium">Arm</th>
                </tr>
              </thead>
              <tbody>
                {paged.shown.map((r) => (
                  <tr key={r.symbol} className="whitespace-nowrap border-t border-slate-800/70 [&>td]:px-2">
                    <td className="py-1.5 font-semibold text-slate-100"><GrowwLink symbol={r.symbol} /></td>
                    <td className={clsx("py-1.5 font-semibold", r.trend_side === "BULLISH" ? "text-profit" : r.trend_side === "BEARISH" ? "text-loss" : "text-slate-500")}>
                      {r.strong ? "Strong " : ""}{r.trend_side === "BULLISH" ? "↑" : r.trend_side === "BEARISH" ? "↓" : "—"} {r.of ? `${r.passed}/${r.of}` : ""}
                    </td>
                    <Score value={r.hold_pct} note={r.hold_note} good={(v) => v >= 80} bad={(v) => v < 60} />
                    <Outcome good={r.held} yes="Held" no={`Turned ${r.crossed_at ?? ""}`} />
                    <td className={clsx("py-1.5 text-right tabular-nums", tone(r.day_move_pct))}>{pct(r.day_move_pct)}</td>
                    <Score value={r.turn_pct} note={r.turn_note} good={(v) => v <= 20} bad={(v) => v > 35} />
                    <Outcome good={r.reversed == null ? null : !r.reversed} yes="No, kept going" no={`Reversed ${r.reversed_at ?? ""}`} />
                    <td className={clsx("py-1.5 text-right font-semibold tabular-nums", tone(r.after_pct))}>{pct(r.after_pct)}</td>
                    <ArmCell symbol={r.symbol} armedOn={armed.get(r.symbol.toUpperCase()) ?? []} arming={arming === r.symbol} onArm={() => onArm(r.symbol)} />
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
    </div>
  );
}

function SummaryBox({ title, lines }: { title: string; lines: [string, string][] }) {
  return (
    <div className="rounded-lg border border-slate-800 p-2.5 text-xs">
      <h4 className="mb-1 font-semibold text-slate-200">{title}</h4>
      <dl className="space-y-0.5 text-slate-300">
        {lines.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-2"><dt className="text-slate-400">{k}</dt><dd className="text-right tabular-nums">{v}</dd></div>
        ))}
      </dl>
    </div>
  );
}

function Score({ value, note, good, bad }: { value: number | null; note: string | null; good: (v: number) => boolean; bad: (v: number) => boolean }) {
  return (
    <td className="py-1.5 text-right tabular-nums">
      {value == null ? (
        <span className="text-xs text-slate-500" title={note ?? undefined}>{note?.startsWith("already") ? "turned" : note ?? "—"}</span>
      ) : (
        <span className={clsx("font-semibold", good(value) ? "text-profit" : bad(value) ? "text-amber-300" : "text-slate-200")}>{value}%</span>
      )}
    </td>
  );
}

function Outcome({ good, yes, no }: { good: boolean | null; yes: string; no: string }) {
  return <td className={clsx("py-1.5", good == null ? "text-slate-500" : good ? "text-profit" : "text-loss")}>{good == null ? "—" : good ? yes : no}</td>;
}
