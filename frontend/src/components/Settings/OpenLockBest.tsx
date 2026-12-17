"use client";

import { useEffect, useState } from "react";
import { BestNumbersPanel } from "@/components/Settings/SafetyNetBest";
import { inr, smaApi, type OpenLockRule, type OpenPnlReplayRun } from "@/lib/smaApi";

/** The lock's numbers in plain words: "from +₹5,000 keep 70 % · from +₹10,000 keep 75 %". */
export function lockText(r: OpenLockRule): string {
  const parts = [`from +${inr(r.start)} keep ${r.keep} %`];
  if (r.start2 > 0) parts.push(`from +${inr(r.start2)} keep ${r.keep2} %`);
  return parts.join(" · ");
}

/** The open P&L log's desk key for a terminal desk: "1"-"5" or "research". */
function deskKey(desk: string): string {
  if (desk === "research") return "research";
  if (desk === "live") return "1";
  return desk.replace("bot", "") || "1";
}

/**
 * "Find the best numbers" for the open-profit lock (open_lock_best.py): many sets of the start, keep % and a second step
 * played on this bot's own open trades of past days, minute by minute, against the days as they were played.
 * "Use these" fills the four boxes above; Save applies. Read-only: nothing is saved or ordered by it.
 */
export function OpenLockBest({ desk, onUse }: { desk: string; onUse: (rule: OpenLockRule) => void }) {
  const key = deskKey(desk);
  const bot = key === "research" ? 0 : Number(key);
  const [source, setSource] = useState<"market" | "replay">("replay");
  const [runs, setRuns] = useState<OpenPnlReplayRun[]>([]);
  const [run, setRun] = useState<number | null>(null);
  const [days, setDays] = useState(30);

  useEffect(() => {
    if (!bot || bot > 4) {
      setRuns([]);
      setRun(null);
      setSource("market");
      return;
    }
    smaApi
      .openPnlReplays(bot)
      .then((r) => {
        setRuns(r.runs);
        setRun(r.runs[0]?.run_id ?? null);
        if (!r.runs.length) setSource("market");
      })
      .catch(() => setRuns([]));
  }, [bot]);

  const label = bot ? `Bot ${bot}` : "the Research desk";
  return (
    <div className="mt-3">
      <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
        <span>Work it out on</span>
        <select
          aria-label="Days to work the lock out on"
          value={source}
          onChange={(e) => setSource(e.target.value as "market" | "replay")}
          className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100"
        >
          {runs.length ? <option value="replay">a backtest run of {label}</option> : null}
          <option value="market">{label}&apos;s market days</option>
        </select>
        {source === "replay" ? (
          <select
            aria-label="Backtest run"
            value={run ?? ""}
            onChange={(e) => setRun(Number(e.target.value) || null)}
            className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100"
          >
            {runs.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                #{r.run_id} · {r.first === r.last ? r.first : `${r.first} → ${r.last}`} · {r.days} day{r.days === 1 ? "" : "s"}
              </option>
            ))}
          </select>
        ) : (
          <select
            aria-label="Market days to read"
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-xs text-slate-100"
          >
            {[10, 20, 30, 60, 90].map((d) => (
              <option key={d} value={d}>
                last {d} days
              </option>
            ))}
          </select>
        )}
      </div>
      <BestNumbersPanel<OpenLockRule>
        tag="open-lock-best"
        what="the open profit that starts the lock, the % of the best kept, and a second step with a higher %"
        on={`${label}'s own open trades of ${source === "replay" ? "that backtest run" : "those market days"} (from its open P&L log)`}
        against="the days as they were played"
        useNote=" above"
        ready={source === "market" || Boolean(run)}
        load={(judge) =>
          smaApi.findOpenLock({
            desk: key,
            source,
            run: source === "replay" ? (run ?? undefined) : undefined,
            days: source === "market" ? days : undefined,
            judge,
          })
        }
        describe={lockText}
        columns={[
          { head: "Lock from", cell: (r) => inr(r.start) },
          { head: "Keep", cell: (r) => `${r.keep} %` },
          { head: "Then from", cell: (r) => (r.start2 > 0 ? inr(r.start2) : "—") },
          { head: "Keep", cell: (r) => (r.start2 > 0 ? `${r.keep2} %` : "—") },
        ]}
        onUse={onUse}
      />
      <p className="mt-1 text-[11px] text-slate-500">
        An estimate on the P&amp;L logged once a minute: the bot looks on every pass, and after a lock it could have taken other
        trades than the log shows. A run already played with the lock on shows its effect in the days themselves.
      </p>
    </div>
  );
}
