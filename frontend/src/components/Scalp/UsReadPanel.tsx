"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { FilterField, SelectFilter } from "@/components/ui/tableTools";
import { smaApi, type UsOneWayPass, type UsScanList } from "@/lib/smaApi";
import { US_EVERY, US_LISTS, parseTickers } from "@/lib/usStocks";
import { StopScan } from "./StopScan";

const STORE = "scalp.oneway.us.v1";
const DAYS = [5, 10, 20, 30];

/** Which US stocks to read for "Price moves one way", and the button that reads them: the session now, or past days. */
export function UsReadPanel({ kind, state, paused, reload }: {
  kind: "live" | "past";
  state: UsOneWayPass | null;
  paused: boolean;
  reload: () => Promise<void>;
}) {
  const [lists, setLists] = useState<UsScanList[]>(["sp100"]);
  const [typed, setTyped] = useState("");
  const [every, setEvery] = useState<number>(0);
  const [days, setDays] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const live = kind === "live";
  const running = !!state?.running;

  useEffect(() => {
    try {
      const raw = JSON.parse(localStorage.getItem(STORE) ?? "{}");
      if (Array.isArray(raw.lists)) setLists(raw.lists.filter((x: unknown) => US_LISTS.some(([k]) => k === x)));
      if (typeof raw.typed === "string") setTyped(raw.typed);
      if (US_EVERY.includes(raw.every)) setEvery(raw.every);
      if (DAYS.includes(raw.days)) setDays(raw.days);
    } catch {
      /* private mode or an old value */
    }
    setReady(true);
  }, []);
  useEffect(() => {
    if (!ready) return;
    try {
      localStorage.setItem(STORE, JSON.stringify({ lists, typed, every, days }));
    } catch {
      /* private mode */
    }
  }, [ready, lists, typed, every, days]);

  const start = useCallback(async () => {
    setBusy(true);
    try {
      await smaApi.oneWayUsStart({ kind, lists, symbols: parseTickers(typed), days });
      setError(null);
      await reload();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not read US prices");
    } finally {
      setBusy(false);
    }
  }, [kind, lists, typed, days, reload]);

  // Again by itself, while this page is on screen and New York is open.
  const open = !!state?.us_market?.open;
  useEffect(() => {
    if (!live || !every || paused || !open) return;
    const id = setInterval(() => {
      if (!document.hidden) void start();
    }, every * 60_000);
    return () => clearInterval(id);
  }, [live, every, paused, open, start]);

  const m = state?.us_market;
  const none = !lists.length && !parseTickers(typed).length;
  return (
    <section className="mb-3 rounded-lg border border-slate-800 p-3" aria-label="US stocks to read">
      <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
        <FilterField label="US stocks">
          <span className="flex flex-wrap gap-x-3 gap-y-1">
            {US_LISTS.map(([k, text]) => (
              <label key={k} className="inline-flex min-h-9 items-center gap-1.5 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={lists.includes(k)}
                  onChange={(e) => setLists((now) => (e.target.checked ? [...now.filter((x) => x !== k), k] : now.filter((x) => x !== k)))}
                />
                {text}
              </label>
            ))}
          </span>
        </FilterField>
        <FilterField label="More tickers">
          <input
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="AAPL, MSFT, NVDA"
            aria-label="More US tickers, separated by commas"
            className="min-h-9 w-52 rounded-md border border-slate-700 bg-surface2 px-2 text-xs text-slate-100"
          />
        </FilterField>
        {live ? (
          <SelectFilter
            label="Scan again by itself"
            value={every}
            onChange={(v) => setEvery(Number(v))}
            options={US_EVERY.map((n) => ({ value: n, label: n ? `every ${n} min (page open)` : "Off" }))}
            className="w-48"
          />
        ) : (
          <SelectFilter label="Days to read" value={days} onChange={(v) => setDays(Number(v))} options={DAYS.map((d) => ({ value: d, label: `Last ${d} trading days` }))} className="w-44" />
        )}
        <span className="inline-flex items-center gap-2">
          <button
            type="button"
            onClick={() => void start()}
            disabled={busy || running || paused || none}
            title={paused ? "Scans are paused at the top of the page" : none ? "Tick a list or type some tickers first" : undefined}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky px-3 text-xs font-semibold text-on-accent hover:opacity-90 disabled:opacity-50"
          >
            {busy || running ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} {live ? "Scan now" : "Read the days"}
          </button>
          <StopScan running={running} stop={() => smaApi.scanStop(live ? "onewayus" : "onewayuspast")} onStopped={() => void reload()} />
        </span>
      </div>
      <p className="mt-2 text-xs text-slate-400" aria-live="polite">
        {running ? `Reading ${state?.done} of ${state?.total} stocks… ` : state?.as_of ? `Last read ${state.as_of.slice(0, 10)} ${state.as_of.slice(11, 16)} IST, ${state.asked - state.failed} of ${state.asked} stocks. ` : ""}
        {m
          ? m.open
            ? `US market open until ${m.close_ist} IST (${m.close_et} New York).`
            : `US market closed. Next open ${m.next_open_ist} IST.${live ? " A scan now reads the last session." : ""}`
          : ""}{" "}
        All times are IST.
      </p>
      {error || state?.error || state?.stopped ? <p className="mt-1 text-xs text-loss">{error ?? state?.error ?? state?.stopped}</p> : null}
    </section>
  );
}
