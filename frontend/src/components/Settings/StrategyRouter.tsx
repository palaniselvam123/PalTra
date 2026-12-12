"use client";

import { useCallback, useEffect, useState } from "react";
import clsx from "clsx";
import { Loader2, Route } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { money } from "@/lib/format";
import { smaApi, type ArmTarget, type RouterProposal, type RouterView } from "@/lib/smaApi";

const KIND_WORDS: Record<string, string> = {
  GAP: "Gap day",
  TREND: "Trending morning",
  CHOP: "Choppy morning",
  UNKNOWN: "Not known yet",
};

const ACTION_WORDS: Record<RouterProposal["action"], string> = {
  MOVE: "Move it",
  UNARM: "Take it off",
  KEEP: "Keep it where it is",
  NO_BOT: "No bot plays the best strategy now",
};

const field = "min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100";

/**
 * Stock-to-strategy router (strategy_router.py): which strategy suits which stock on which kind of day, learned from
 * the saved backtests and checked walk-forward. It only proposes; a move arms and unarms through the usual routes,
 * PAPER bots only.
 */
export function StrategyRouter() {
  const [view, setView] = useState<RouterView | null>(null);
  const [decideAt, setDecideAt] = useState("09:45");
  const [basis, setBasis] = useState<"gross" | "net">("gross");
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const poll = useCallback(() => {
    smaApi
      .router()
      .then(setView)
      .catch(() => undefined);
  }, []);
  useEffect(() => {
    poll();
  }, [poll]);
  useEffect(() => {
    if (view?.status !== "RUNNING") return;
    const t = setInterval(poll, 2000);
    return () => clearInterval(t);
  }, [view?.status, poll]);

  const start = async () => {
    setNote(null);
    try {
      setView(await smaApi.routerRun({ decide_at: decideAt, basis }));
    } catch (err: unknown) {
      setNote(err instanceof Error ? err.message : "Could not start");
    }
  };

  const result = view?.result ?? null;
  const check = result?.check;

  const move = async (p: RouterProposal, to: number | null) => {
    const from = p.on.map((r) => r.bot);
    const live = from.some((b) => (result?.bots.find((x) => x.bot === b)?.mode ?? "PAPER") !== "PAPER") ||
      (to !== null && p.target_modes[String(to)] !== "PAPER");
    if (live) {
      setNote("A LIVE bot is involved: the router only moves stocks between practice (PAPER) bots. Move it by hand if you want.");
      return;
    }
    const words = to === null ? `Take ${p.symbol} off Bot ${from.join(", ")}?` : `Arm ${p.symbol} on Bot ${to} and take it off Bot ${from.join(", ")}?`;
    if (!window.confirm(`${words} No order is placed; an open trade stays with its bot until it closes.`)) return;
    setBusy(p.symbol);
    try {
      if (to !== null) await smaApi.setTradeSymbolOn(to as ArmTarget, p.symbol, true, "Router");
      for (const b of from) if (b !== to) await smaApi.setTradeSymbolOn(b as ArmTarget, p.symbol, false);
      setNote(to === null ? `${p.symbol} taken off.` : `${p.symbol} moved to Bot ${to}.`);
    } catch (err: unknown) {
      setNote(err instanceof Error ? err.message : "Could not move it");
    } finally {
      setBusy(null);
    }
  };

  return (
    <SettingsCard
      id="strategy-router"
      title={
        <>
          Which bot for which stock (router) <NewTag id="strategy-router" />
        </>
      }
      status={result ? { on: result.can_move, text: check?.verdict === "USE" ? "Proven" : "Not proven yet" } : null}
      summary="Learns from your saved backtests which strategy makes money on which stock on which kind of day (gap, trending or choppy morning), checks it on days it never saw, then proposes where each armed stock should go. It only proposes; moving is your choice, practice bots only."
      help={
        <>
          Every backtest you have run is a record of what one strategy (a bot&apos;s settings) did on each stock on each day. The
          router reads each stock&apos;s morning up to the decision time from the saved candles: a gap of 1% or more, a morning that
          moved 0.4% or more in a fairly straight line (trending), or anything else (choppy). For each stock and kind of day it
          averages what each strategy made from the decision time on, leaning on the stock&apos;s other days and the strategy&apos;s
          other stocks when there are only a few. To check it is not learning noise, it goes day by day: each day&apos;s pick is
          made only from the days before, and set against simply using the strategy that was best overall. Only when its picks
          clearly beat that, in both halves of the days, does it say &quot;Proven&quot; and offer the Move buttons. A strategy only
          counts once a bot plays exactly those settings now. Backtest the same stocks and days with two or more bots to give it
          more to learn from.
        </>
      }
    >
      <div className="mt-3 space-y-3">
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            Decide at (IST)
            <input aria-label="Decide at (IST)" value={decideAt} onChange={(e) => setDecideAt(e.target.value)} className={clsx(field, "w-24")} />
          </label>
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            P&amp;L
            <select aria-label="P&L basis" value={basis} onChange={(e) => setBasis(e.target.value as "gross" | "net")} className={field}>
              <option value="gross">Before charges</option>
              <option value="net">After charges</option>
            </select>
          </label>
          <button
            type="button"
            onClick={start}
            disabled={view?.status === "RUNNING"}
            className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
          >
            {view?.status === "RUNNING" ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Route className="h-3.5 w-3.5" aria-hidden />}
            Work it out from my backtests
          </button>
          {note ? <span className="text-xs text-slate-400">{note}</span> : null}
          {view?.status === "FAILED" ? <span className="text-xs text-rose-300">{view.error}</span> : null}
        </div>

        {result && check ? (
          <>
            <div className={clsx("rounded-lg border p-3 text-sm", check.verdict === "USE" ? "border-emerald-500/40 bg-emerald-500/5" : "border-amber-500/40 bg-amber-500/5")}>
              <div className="font-semibold text-slate-100">{check.verdict === "USE" ? "Proven on days it never saw" : "Not proven yet"}</div>
              <p className="mt-1 text-slate-300">{check.why}</p>
              <p className="mt-1 text-xs text-slate-400">
                Read {result.runs} backtest run(s): {result.stocks} stock(s) over {result.days} day(s), decided at {result.decide_at}. Days:{" "}
                {Object.entries(result.kinds).map(([k, n]) => `${KIND_WORDS[k] ?? k} ${n}`).join(" · ") || "none"}.
              </p>
              {check.scored ? (
                <p className="mt-1 text-xs text-slate-400">
                  On {check.scored} stock-day(s) checked: router {money(check.router)} · always the best overall {money(check.base)} · an average
                  strategy {money(check.average)} · the best in hindsight {money(check.hindsight)}
                  {check.halves ? ` · gain in each half ${money(check.halves[0])} / ${money(check.halves[1])}` : ""}
                  {check.t != null ? ` · t = ${check.t}` : ""}.
                </p>
              ) : null}
            </div>

            {result.bots.length ? (
              <p className="text-xs text-slate-400">
                Bots now: {result.bots.map((b) => `Bot ${b.bot}${b.mode === "LIVE" ? " (LIVE)" : ""}: ${b.label}`).join(" · ")}
              </p>
            ) : null}

            {result.proposals.length ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[760px] text-left text-xs">
                  <caption className="mb-1 text-left text-xs font-semibold text-slate-200">Your armed stocks</caption>
                  <thead className="text-slate-400">
                    <tr>
                      <th className="py-1 pr-3 font-medium">Stock</th>
                      <th className="py-1 pr-3 font-medium">Today</th>
                      <th className="py-1 pr-3 font-medium">On now</th>
                      <th className="py-1 pr-3 font-medium">Best for it</th>
                      <th className="py-1 pr-3 text-right font-medium">Expected a day</th>
                      <th className="py-1 pr-3 text-right font-medium">More than now</th>
                      <th className="py-1 font-medium">Proposal</th>
                    </tr>
                  </thead>
                  <tbody className="text-slate-300">
                    {result.proposals.map((p) => (
                      <tr key={p.symbol} className="border-t border-slate-800 align-top">
                        <td className="py-1 pr-3 font-semibold">{p.symbol}</td>
                        <td className="py-1 pr-3">{KIND_WORDS[p.kind] ?? p.kind}</td>
                        <td className="py-1 pr-3">
                          {p.on.map((r) => (
                            <div key={r.bot}>
                              Bot {r.bot}: {r.estimate == null ? "not backtested on it" : `${money(r.estimate)} (${r.days} day(s))`}
                            </div>
                          ))}
                        </td>
                        <td className="py-1 pr-3">
                          {p.pick_label}
                          {p.days ? <span className="text-slate-500"> · {p.days} day(s)</span> : null}
                        </td>
                        <td className="py-1 pr-3 text-right tabular-nums">{money(p.estimate)}</td>
                        <td className={clsx("py-1 pr-3 text-right tabular-nums", (p.gain ?? 0) > 0 ? "text-emerald-300" : "text-slate-400")}>
                          {p.gain == null ? "—" : money(p.gain)}
                        </td>
                        <td className="py-1">
                          <div>{ACTION_WORDS[p.action]}{p.action === "MOVE" ? ` to Bot ${p.targets.join(" or ")}` : ""}</div>
                          {result.can_move && (p.action === "MOVE" || p.action === "UNARM") ? (
                            <div className="mt-1 flex flex-wrap gap-1">
                              {p.action === "MOVE"
                                ? p.targets.map((b) => (
                                    <button
                                      key={b}
                                      type="button"
                                      disabled={busy === p.symbol}
                                      onClick={() => move(p, b)}
                                      className="min-h-8 rounded px-2 font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
                                    >
                                      Move to Bot {b}
                                    </button>
                                  ))
                                : (
                                    <button
                                      type="button"
                                      disabled={busy === p.symbol}
                                      onClick={() => move(p, null)}
                                      className="min-h-8 rounded px-2 font-semibold text-amber-300 ring-1 ring-inset ring-amber-400/40 hover:bg-amber-500/10 disabled:opacity-50"
                                    >
                                      Take it off
                                    </button>
                                  )}
                            </div>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="text-xs text-slate-500">No stock is armed on Bots 1-5.</p>
            )}

            {result.strategies.length ? (
              <details className="text-xs text-slate-400">
                <summary className="cursor-pointer text-slate-300">Each strategy in your backtests ({result.strategies.length})</summary>
                <ul className="mt-1 space-y-0.5">
                  {result.strategies.slice(0, 20).map((s) => (
                    <li key={s.strategy}>
                      {s.label}: {money(s.per_day)} a stock-day over {s.stock_days}
                      {s.bots.length ? ` · played by Bot ${s.bots.join(", ")} now` : " · no bot plays it now"}
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
          </>
        ) : view?.status !== "RUNNING" ? (
          <p className="text-xs text-slate-500">Press the button to read your saved backtests. Nothing is armed, moved or ordered by it.</p>
        ) : null}
      </div>
    </SettingsCard>
  );
}
