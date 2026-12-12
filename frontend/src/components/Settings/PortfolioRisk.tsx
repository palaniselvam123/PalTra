"use client";

import { useCallback, useEffect, useState } from "react";
import clsx from "clsx";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { NewTag } from "@/components/ui/NewTag";
import { money } from "@/lib/format";
import { smaApi, type PortfolioRiskView } from "@/lib/smaApi";

const input = "min-h-9 w-32 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100";

type Key =
  | "max_gross_rs"
  | "max_net_rs"
  | "max_positions"
  | "max_stock_rs"
  | "max_together"
  | "together_corr"
  | "max_sector_rs"
  | "max_sector_positions"
  | "risk_per_trade_rs"
  | "risk_max_x"
  | "vol_budget_rs";
const FIELDS: { key: Key; label: string; hint: string }[] = [
  { key: "max_gross_rs", label: "Money in open trades (₹)", hint: "All bots together: shares × price of every open trade. Example: 2500000 = ₹25 lakh." },
  { key: "max_net_rs", label: "Bought minus sold short (₹)", hint: "How one-sided the bots may be. A trade that brings them back toward balance is always allowed." },
  { key: "max_positions", label: "Open trades at once", hint: "Across all the bots." },
  { key: "max_stock_rs", label: "Money in one stock (₹)", hint: "The same stock held by several bots is added up." },
  { key: "max_together", label: "Trades that move together", hint: "At most this many open trades that rise and fall with a new one, the new one included. Example: 4." },
  { key: "max_sector_rs", label: "Money in one sector (₹)", hint: "Banks, IT, pharma… added up across the bots. A stock not on the sector map is in no sector." },
  { key: "max_sector_positions", label: "Open trades in one sector", hint: "Across all the bots. Example: 3." },
];

const SIZE_FIELDS: { key: Key; label: string; hint: string }[] = [
  { key: "risk_per_trade_rs", label: "₹ each trade risks", hint: "The quantity is set so the distance to the bot's own stop at entry costs about this much. Example: 1000 = a calm stock gets more shares, a jumpy one fewer. 0 = each bot's own quantity." },
  { key: "risk_max_x", label: "…never more than × the bot's quantity", hint: "A very calm stock with a tight stop could ask for a huge order: the shares are capped at this many times the bot's own quantity. Example: 3." },
  { key: "vol_budget_rs", label: "Usual day swing of all trades (₹)", hint: "How much the open trades together usually move in a day, counting how alike the stocks move (a short of a stock that moves with a long cancels some of it). A new trade is cut to the shares that fit. Example: 20000. 0 = not checked." },
];

/** A bar of how much of a limit is used (no limit = no bar). */
function Used({ label, value, limit, rs = true }: { label: string; value: number; limit: number; rs?: boolean }) {
  const share = limit > 0 ? Math.min(1, Math.abs(value) / limit) : 0;
  const show = (v: number) => (rs ? money(v) : String(v));
  return (
    <div className="min-w-[10rem] flex-1">
      <div className="flex justify-between text-xs text-slate-400">
        <span>{label}</span>
        <span className="tabular-nums text-slate-200">
          {show(value)}
          {limit > 0 ? ` of ${show(limit)}` : ""}
        </span>
      </div>
      {limit > 0 ? (
        <div className="mt-1 h-1.5 rounded bg-slate-800" role="img" aria-label={`${label}: ${Math.round(share * 100)}% of the limit used`}>
          <div className={clsx("h-1.5 rounded", share >= 0.9 ? "bg-rose-500" : share >= 0.7 ? "bg-amber-400" : "bg-emerald-500")} style={{ width: `${share * 100}%` }} />
        </div>
      ) : null}
    </div>
  );
}

/**
 * Portfolio risk (portfolio_risk.py): limits on what all the bots hold together, checked before every new entry.
 * It only ever refuses an entry; no trade is closed or changed by it.
 */
export function PortfolioRisk() {
  const [view, setView] = useState<PortfolioRiskView | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [on, setOn] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const fill = (v: PortfolioRiskView) => {
    setOn(v.on);
    setForm(Object.fromEntries([...FIELDS, ...SIZE_FIELDS].map((f) => f.key).concat("together_corr").map((k) => [k, String(v[k as Key])])));
  };
  const load = useCallback((first: boolean) => {
    smaApi
      .portfolioRisk()
      .then((v) => {
        setView(v);
        if (first) fill(v);
      })
      .catch(() => undefined);
  }, []);
  useEffect(() => {
    load(true);
    const poll = setInterval(() => load(false), 15000);
    return () => clearInterval(poll);
  }, [load]);

  const save = async () => {
    const n = (k: Key) => {
      const v = Number(form[k]);
      return Number.isFinite(v) && v >= 0 ? v : 0;
    };
    setBusy(true);
    try {
      const v = await smaApi.portfolioRiskSave({
        on,
        max_gross_rs: n("max_gross_rs"),
        max_net_rs: n("max_net_rs"),
        max_positions: Math.round(n("max_positions")),
        max_stock_rs: n("max_stock_rs"),
        max_together: Math.round(n("max_together")),
        together_corr: Math.min(0.99, Math.max(0.3, n("together_corr") || 0.7)),
        max_sector_rs: n("max_sector_rs"),
        max_sector_positions: Math.round(n("max_sector_positions")),
        risk_per_trade_rs: n("risk_per_trade_rs"),
        risk_max_x: Math.min(20, Math.max(1, n("risk_max_x") || 3)),
        vol_budget_rs: n("vol_budget_rs"),
      });
      setView(v);
      fill(v);
      setNote(v.on ? "Saved. New entries are sized and checked from now on; open trades are left alone." : "Saved: off.");
    } catch (err: unknown) {
      setNote(err instanceof Error ? err.message : "Could not save");
    } finally {
      setBusy(false);
    }
  };

  const recent = view?.recent ?? [];
  return (
    <SettingsCard
      id="portfolio-risk"
      title={
        <>
          All bots: portfolio risk <NewTag id="portfolio-risk" />
        </>
      }
      status={view ? { on: view.on } : null}
      summary="All the bots as one account: every trade can risk the same ₹ to its stop, the open trades together keep within a usual day swing, and limits on money in open trades, how one-sided they are, one stock, one sector and trades that move together. A new entry is cut or refused; no trade is ever closed by it."
      help={
        <>
          Each bot has its own caps, but five bots can each be inside theirs while together they hold ten stocks that all rise and
          fall as one. These limits look at Bots 1 to 5 as one account, before every new entry. Practice trades are counted
          against practice trades and LIVE against LIVE. A box left at 0 is not checked. &quot;Move together&quot; is worked out
          from each stock&apos;s 5-minute moves over the last few sessions; a short in a stock that moves the opposite way counts
          as the same bet. A refused entry reads &quot;portfolio risk: …&quot; on the stock&apos;s signal line; the stock stays
          flat and the bot carries on. With &quot;₹ each trade risks&quot; set, the shares follow the distance to the bot&apos;s own
          stop at entry (its ATR stop, or the trailing stop&apos;s first distance), so a jumpy stock gets fewer shares. The day swing
          is each stock&apos;s usual day move from its 5-minute moves, added up with how alike they move; a trade that would push it
          past the budget is cut to the shares that fit. Sizing happens first, then the swing, then the limits; the practice
          wallet and the bot&apos;s own caps still apply, and a stock still belongs to one LIVE bot. Hand-offs and Force orders
          are checked too. Backtests, the research desk and the MCX desk are not covered.
        </>
      }
    >
      <div className="mt-3 space-y-3">
        <label className="flex min-h-9 items-center gap-2 text-sm text-slate-300">
          <input type="checkbox" checked={on} onChange={(e) => setOn(e.target.checked)} className="accent-[#10B981]" />
          Check these limits before every new entry
        </label>
        <div className="flex flex-wrap items-end gap-3">
          {FIELDS.map((f) => (
            <label key={f.key} className="flex flex-col gap-1 text-xs text-slate-400" title={f.hint}>
              {f.label}
              <input inputMode="decimal" value={form[f.key] ?? ""} onChange={(e) => setForm((s) => ({ ...s, [f.key]: e.target.value }))} className={input} />
            </label>
          ))}
          <label className="flex flex-col gap-1 text-xs text-slate-400" title="How alike two stocks' moves must be to count as moving together. 1 = identical, 0 = unrelated. 0.7 is a sensible start.">
            …counted from a likeness of
            <input inputMode="decimal" value={form.together_corr ?? ""} onChange={(e) => setForm((s) => ({ ...s, together_corr: e.target.value }))} className={input} />
          </label>
          <button type="button" disabled={busy} onClick={save} className="min-h-9 rounded-md px-3 text-xs font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50">
            Save
          </button>
          {note ? <span className="text-xs text-slate-400">{note}</span> : null}
        </div>
        <div className="flex flex-wrap items-end gap-3">
          {SIZE_FIELDS.map((f) => (
            <label key={f.key} className="flex flex-col gap-1 text-xs text-slate-400" title={f.hint}>
              {f.label}
              <input inputMode="decimal" value={form[f.key] ?? ""} onChange={(e) => setForm((s) => ({ ...s, [f.key]: e.target.value }))} className={input} />
            </label>
          ))}
        </div>
        <p className="text-xs text-slate-500">0 in a box = that limit is not checked.</p>

        {(view?.books ?? []).map((b) => (
          <div key={b.mode} className="space-y-2 rounded-lg border border-slate-800 bg-base/60 p-3">
            <div className="text-xs font-semibold text-slate-200">
              Held now · {b.mode === "LIVE" ? "LIVE" : "practice"} trades of all bots
            </div>
            <div className="flex flex-wrap gap-4">
              <Used label="Money in open trades" value={b.gross} limit={view?.max_gross_rs ?? 0} />
              <Used label={b.net >= 0 ? "More bought than sold" : "More sold than bought"} value={Math.abs(b.net)} limit={view?.max_net_rs ?? 0} />
              <Used label="Open trades" value={b.positions} limit={view?.max_positions ?? 0} rs={false} />
              {b.swing != null ? <Used label="Usual day swing" value={b.swing} limit={view?.vol_budget_rs ?? 0} /> : null}
            </div>
            {b.sectors.length ? (
              <p className="text-xs text-slate-400">
                By sector: {b.sectors.slice(0, 6).map((r) => `${r.sector} ${money(r.value)} (${r.positions})`).join(" · ")}
              </p>
            ) : null}
            {b.largest.length ? (
              <p className="text-xs text-slate-400">
                Most money in: {b.largest.slice(0, 5).map((r) => `${r.symbol} ${money(r.value)}`).join(" · ")}
              </p>
            ) : (
              <p className="text-xs text-slate-500">No open trades.</p>
            )}
            {b.together.length ? (
              <p className="text-xs text-slate-400">
                Moving together: {b.together.slice(0, 8).map((p) => `${p.a} & ${p.b} (${p.corr > 0 ? "+" : ""}${p.corr.toFixed(2)})`).join(" · ")}
              </p>
            ) : null}
          </div>
        ))}

        {recent.length ? (
          <div className="overflow-x-auto">
            <div className="mb-1 text-xs font-semibold text-slate-200">Entries it refused or resized ({view?.refused_today ?? 0} refused today)</div>
            <table className="w-full min-w-[560px] text-left text-xs">
              <thead className="text-slate-400">
                <tr>
                  <th className="py-1 pr-3 font-medium">Time</th>
                  <th className="py-1 pr-3 font-medium">Bot</th>
                  <th className="py-1 pr-3 font-medium">Stock</th>
                  <th className="py-1 pr-3 font-medium">Side</th>
                  <th className="py-1 pr-3 text-right font-medium">Value</th>
                  <th className="py-1 font-medium">Why</th>
                </tr>
              </thead>
              <tbody className="text-slate-300">
                {recent.slice(0, 15).map((r, i) => (
                  <tr key={`${r.at}-${i}`} className="border-t border-slate-800 align-top">
                    <td className="py-1 pr-3 tabular-nums">{new Date(r.at * 1000).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false })}</td>
                    <td className="py-1 pr-3">Bot {r.bot}{r.mode === "LIVE" ? " · LIVE" : ""}</td>
                    <td className="py-1 pr-3">{r.symbol}</td>
                    <td className="py-1 pr-3">{r.side === "LONG" ? "Buy" : "Sell"}</td>
                    <td className="py-1 pr-3 text-right tabular-nums">{money(r.value)}</td>
                    <td className="py-1 text-slate-400">
                      {r.kind === "sized" ? <span className="mr-1 text-sky-300">Resized:</span> : null}
                      {r.why}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </div>
    </SettingsCard>
  );
}
