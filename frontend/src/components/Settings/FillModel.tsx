"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { smaApi, type FillModelView } from "@/lib/smaApi";
import { NewTag } from "@/components/ui/NewTag";

/** bps → ₹ on an order of ₹1 lakh (1 bps = ₹10). */
const rs = (bps: number | null | undefined) => (bps == null ? "-" : `₹${(bps * 10).toFixed(0)}`);
const qty = (n: number | null | undefined) =>
  n == null ? "-" : n >= 100000 ? `${(n / 100000).toFixed(1)}L` : n >= 1000 ? `${(n / 1000).toFixed(1)}K` : String(n);

/**
 * Realistic fills for backtests (fill_model.py): a backtest fills every order at the last traded price, a real order
 * pays the spread, moves the price when it is big, and a stop slips. This card learns those costs per stock from this
 * server's own records and, switched on, new backtests fill with them. Backtests only: nothing is ordered.
 */
export function FillModel() {
  const [view, setView] = useState<FillModelView | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [find, setFind] = useState("");
  const [open, setOpen] = useState(false);

  const load = useCallback(() => {
    smaApi
      .fillModel()
      .then(setView)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!view?.running) return;
    const poll = setInterval(load, 2000);
    return () => clearInterval(poll);
  }, [view?.running, load]);

  const learn = async () => {
    setBusy(true);
    setNote(null);
    try {
      setView(await smaApi.fillModelLearn());
    } catch (err) {
      setNote(err instanceof Error ? err.message : "Could not start");
    } finally {
      setBusy(false);
    }
  };

  const toggle = async (on: boolean) => {
    setBusy(true);
    setNote(null);
    try {
      setView(await smaApi.fillModelSet(on));
      setNote(
        on
          ? "Saved: backtests started from now on fill with these costs. Runs already saved keep their own result."
          : "Saved: new backtests fill at the plain price again."
      );
    } catch (err) {
      setNote(err instanceof Error ? err.message : "Could not save");
    } finally {
      setBusy(false);
    }
  };

  const rows = useMemo(() => {
    const all = Object.entries(view?.stocks ?? {}).sort(([a], [b]) => a.localeCompare(b));
    const want = find.trim().toUpperCase();
    return want ? all.filter(([name]) => name.includes(want)) : all;
  }, [view?.stocks, find]);

  const d = view?.defaults;
  const learned = view?.learned_at ? new Date(view.learned_at) : null;
  const cell = "px-2 py-1.5 text-right font-mono";
  return (
    <SettingsCard
      id="fill-model"
      title={
        <>
          Backtests: realistic fills <NewTag id="fill-model" />
        </>
      }
      tier="advanced"
      status={view ? { on: Boolean(view.on) } : null}
      summary="A backtest fills every order at the last traded price. A real order pays the spread, a big order moves the price, and a stop slips. Learn those costs from your own records and let new backtests pay them, so their P&L is closer to live."
      help={
        <>
          <p>
            <b>Learn</b> reads three things already saved on this server, nothing from Groww: the per-second prices the
            bots record (the spread of each stock), your LIVE fills (what an entry, an exit and a stop really paid
            against the price the bot saw, or against a backtest of the same trade) and the saved Most active scans (how
            many shares usually wait to buy and to sell).
          </p>
          <p className="mt-2">
            With <b>Use in backtests</b> on, every new backtest pays on each order: half the spread (or what your LIVE
            fills really paid, when that is more), plus more for a big order (its size against the shares traded a
            minute and against the quantity waiting). A stop-loss fills from its trigger less the whole spread; when the
            stock gaps through the stop, it fills where the stock opened. So entries and exits come out a little worse
            than before, and stops usually a little better than the old &quot;price at the next 10-second step&quot;.
          </p>
          <p className="mt-2">
            The run keeps the costs it played with, so Resume gives the same trades, and its detail shows what they cost
            in ₹. The Strategy lab, the research desk and practice / LIVE trading do not use it. The big-order part uses
            fixed textbook shapes; the spread, LIVE gaps, stop slip and waiting quantity are your own.
          </p>
        </>
      }
    >
      <div className="mt-3 flex flex-wrap items-center gap-3 text-sm text-slate-200">
        <label className="flex min-h-9 items-center gap-2">
          <input
            type="checkbox"
            checked={Boolean(view?.on)}
            disabled={!view || busy || (!view.learned_at && !view.on)}
            onChange={(e) => void toggle(e.target.checked)}
            className="accent-emerald-400"
          />
          Use in backtests
        </label>
        <button
          type="button"
          onClick={() => void learn()}
          disabled={!view || busy || view.running}
          className="min-h-9 rounded-md bg-accentSky px-3 text-sm font-semibold text-on-accent disabled:opacity-50"
        >
          {view?.running ? "Learning…" : learned ? "Learn again" : "Learn from my records"}
        </button>
        <span className="text-xs text-slate-400">
          {learned ? `Learned ${learned.toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })}` : "Not learned yet"}
        </span>
      </div>
      {view?.error ? <p className="mt-2 text-xs text-rose-300">Learning failed: {view.error}</p> : null}
      {note ? (
        <p className="mt-2 text-xs text-slate-300" role="status">
          {note}
        </p>
      ) : null}

      {learned && d ? (
        <>
          <ul className="mt-3 list-disc space-y-1 pl-5 text-xs text-slate-300">
            {(view?.answer ?? []).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <div className="mt-3 grid gap-2 sm:grid-cols-3">
            {(
              [
                ["One entry or exit", Math.max((d.spread ?? 0) / 2, d.entry ?? 0), "half the usual spread, or what LIVE entries paid"],
                ["One stop-loss", Math.max(d.spread ?? 0, d.stop ?? 0), "the usual spread, or what LIVE stops slipped"],
                ["In and out", Math.max((d.spread ?? 0) / 2, d.entry ?? 0) + Math.max((d.spread ?? 0) / 2, d.exit ?? 0), "a usual round trip, before the size cost"],
              ] as const
            ).map(([label, bps, hint]) => (
              <div key={label} className="rounded-lg border border-white/10 bg-black/20 px-3 py-2">
                <div className="text-[11px] text-slate-400">{label}, on ₹1 lakh</div>
                <div className="font-mono text-base font-semibold text-slate-100">{rs(bps)}</div>
                <div className="text-[11px] text-slate-400">{hint}</div>
              </div>
            ))}
          </div>
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
            className="mt-3 min-h-8 rounded-md px-2 text-xs font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10"
          >
            {open ? "Hide" : "Show"} each stock ({Object.keys(view?.stocks ?? {}).length})
          </button>
          {open ? (
            <div className="mt-2">
              <input
                value={find}
                onChange={(e) => setFind(e.target.value)}
                placeholder="Find a stock"
                aria-label="Find a stock"
                className="mb-2 min-h-9 w-48 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100"
              />
              <div className="max-h-96 overflow-auto rounded-lg border border-white/10">
                <table className="w-full text-xs text-slate-200">
                  <thead className="sticky top-0 bg-slate-900 text-[11px] text-slate-400">
                    <tr>
                      <th className="px-2 py-1.5 text-left">Stock</th>
                      <th className={cell} title="The gap between the best buy and sell price, on ₹1 lakh. A dash = the usual one is used.">Spread</th>
                      <th className={cell} title="What LIVE entries paid over the price the bot saw, on ₹1 lakh">Entry</th>
                      <th className={cell} title="What LIVE exits lost against the price the bot saw, on ₹1 lakh">Exit</th>
                      <th className={cell} title="How far past its trigger a LIVE stop filled, on ₹1 lakh">Stop slip</th>
                      <th className={cell} title="Shares usually waiting to buy / to sell in the saved Most active scans">Waiting buy / sell</th>
                      <th className={cell} title="LIVE fills read: entries / exits / stops">LIVE fills</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map(([name, r]) => (
                      <tr key={name} className="border-t border-white/5">
                        <td className="px-2 py-1.5 font-semibold">{name}</td>
                        <td className={cell}>{rs(r.spread)}</td>
                        <td className={cell}>{rs(r.entry)}</td>
                        <td className={cell}>{rs(r.exit)}</td>
                        <td className={cell}>{rs(r.stop)}</td>
                        <td className={cell}>
                          {qty(r.wait_buy)} / {qty(r.wait_sell)}
                        </td>
                        <td className={cell}>
                          {r.entry_n} / {r.exit_n} / {r.stop_n}
                        </td>
                      </tr>
                    ))}
                    {rows.length === 0 ? (
                      <tr>
                        <td colSpan={7} className="px-2 py-3 text-center text-slate-400">
                          {find ? "No stock matches." : "No stock has records yet; every stock uses the usual costs above."}
                        </td>
                      </tr>
                    ) : null}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}
        </>
      ) : null}
    </SettingsCard>
  );
}
