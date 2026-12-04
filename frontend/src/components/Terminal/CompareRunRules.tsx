"use client";

/**
 * Compare page, Stock by stock, under the candles: what each compared run traded on, in the Settings page's own plain
 * words ("What's switched on", `activeRules`), read from the settings each run saved, with that stock's own settings on
 * top. A rule only some runs had is marked. Display only: nothing is saved or ordered.
 */
import { useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import { NewTag } from "@/components/ui/NewTag";
import { RULE_GROUPS, activeRules, type Rule } from "@/components/Terminal/StrategyConfigPanel";
import { runName } from "@/lib/liveBook";
import { smaApi, type SmaConfig } from "@/lib/smaApi";

let defaultsCache: Promise<Partial<SmaConfig>> | null = null;

/** Every strategy field's default (a run saved before a setting existed played it at its default). */
function defaults(): Promise<Partial<SmaConfig>> {
  if (!defaultsCache) defaultsCache = smaApi.configDefaults().catch(() => ((defaultsCache = null), {}));
  return defaultsCache;
}

/** The stock's own settings saved in the run (`stock_settings`: an object or JSON text, keyed by symbol). */
export function stockOwn(settings: Record<string, unknown> | undefined, symbol: string): Record<string, unknown> {
  let raw = settings?.stock_settings as unknown;
  if (typeof raw === "string") {
    try {
      raw = JSON.parse(raw);
    } catch {
      return {};
    }
  }
  if (!raw || typeof raw !== "object") return {};
  const own = (raw as Record<string, unknown>)[symbol.toUpperCase()];
  return own && typeof own === "object" ? (own as Record<string, unknown>) : {};
}

/** The settings a run traded `symbol` with: defaults, then the run's saved settings, then the stock's own. */
export function runConfig(base: Partial<SmaConfig>, settings: Record<string, unknown> | undefined, symbol: string): SmaConfig {
  const { stock_settings: _skip, ...saved } = settings ?? {};
  void _skip;
  return { ...base, ...saved, ...stockOwn(settings, symbol) } as SmaConfig;
}

type RunRules = { id: number; place: number; rules: Rule[]; own: number };

export function CompareRunRules({
  symbol,
  runs,
}: {
  symbol: string;
  runs: { id: number; place: number; settings?: Record<string, unknown> }[];
}) {
  const [base, setBase] = useState<Partial<SmaConfig> | null>(null);
  const [open, setOpen] = useState(true);

  useEffect(() => {
    let stop = false;
    defaults().then((d) => !stop && setBase(d));
    return () => {
      stop = true;
    };
  }, []);

  const list: RunRules[] = useMemo(
    () =>
      base == null
        ? []
        : runs.map((r) => ({
            id: r.id,
            place: r.place,
            rules: activeRules(runConfig(base, r.settings, symbol)),
            own: Object.keys(stockOwn(r.settings, symbol)).length,
          })),
    [base, runs, symbol]
  );

  // A rule's text, counted over the runs: one every run has is plain, one only some have is marked.
  const shared = useMemo(() => {
    const count = new Map<string, number>();
    for (const r of list) for (const t of new Set(r.rules.map((x) => x.text))) count.set(t, (count.get(t) ?? 0) + 1);
    return (text: string) => (count.get(text) ?? 0) >= list.length;
  }, [list]);

  if (!runs.length) return null;
  return (
    <details open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)} className="mb-3 rounded-lg border border-white/10 bg-white/[0.02] p-2 text-xs">
      <summary className="cursor-pointer font-semibold text-slate-200">
        What each run traded {symbol} on <NewTag id="cmp-run-rules" link={false} />
        <span className="ml-2 font-normal text-slate-400">the rules switched on in each run&apos;s saved settings, in the Settings page&apos;s words</span>
      </summary>
      {base == null ? (
        <p className="mt-2 text-slate-400">Reading the settings…</p>
      ) : (
        <div className={clsx("mt-2 grid gap-3", list.length > 1 && "lg:grid-cols-2")}>
          {list.map((r) => (
            <div key={r.id} className="rounded-md border border-white/10 p-2">
              <p className="mb-1 flex items-center gap-1.5 font-semibold text-slate-100">
                <span aria-hidden className="h-2.5 w-2.5 rounded-sm" style={{ background: `var(--s${(r.place % 8) + 1})` }} />
                {runName(r.id)}
                {r.own ? <span className="font-normal text-slate-400">· {symbol} had {r.own} setting(s) of its own (included)</span> : null}
              </p>
              {RULE_GROUPS.map((g) => {
                const rows = r.rules.filter((x) => x.group === g.id);
                if (!rows.length) return null;
                return (
                  <div key={g.id} className="mb-1">
                    <p className="text-[11px] uppercase tracking-wide text-slate-400">{g.title}</p>
                    <ul className="ml-4 list-disc text-slate-300">
                      {rows.map((x) => (
                        <li key={x.key + x.text} className={clsx(!shared(x.text) && "text-amber-300")}>
                          {x.text}
                          {!shared(x.text) && list.length > 1 ? <span className="ml-1 text-amber-300">(not in every run)</span> : null}
                        </li>
                      ))}
                    </ul>
                  </div>
                );
              })}
            </div>
          ))}
        </div>
      )}
      {list.length > 1 ? <p className="mt-2 text-slate-400">Amber = a rule only some of the runs had (or had with other numbers).</p> : null}
    </details>
  );
}
