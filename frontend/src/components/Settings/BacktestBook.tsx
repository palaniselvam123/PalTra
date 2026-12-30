"use client";

import { useCallback, useEffect, useState } from "react";
import clsx from "clsx";
import { NewTag } from "@/components/ui/NewTag";
import { settingLabel } from "@/lib/settingLabels";
import { smaApi, type BacktestSettingsView, type SettingsBook } from "@/lib/smaApi";

/** How a stored value reads on screen. */
function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "not set";
  if (value === true) return "on";
  if (value === false) return "off";
  return String(value);
}

/**
 * Settings → the Live / Backtest switch of one bot (backend backtest_settings.py). Both tabs are the same form below;
 * Backtest saves the bot's own copy that its backtests read, Live the settings the bot trades with. Under the switch:
 * what differs between the two, and copy one onto the other.
 */
export function BacktestBook({
  bot,
  botName,
  live,
  book,
  onBook,
  onChanged,
}: {
  bot: number;
  botName: string;
  live: boolean;
  book: SettingsBook;
  onBook: (next: SettingsBook) => void;
  onChanged: () => void;
}) {
  const [view, setView] = useState<BacktestSettingsView | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [open, setOpen] = useState(false);

  const read = useCallback(() => {
    smaApi.backtestSettings(bot).then(setView).catch(() => setView(null));
  }, [bot]);
  useEffect(() => {
    read();
    setNote(null);
  }, [read, book]);
  // The form saves through its own routes: look again now and then so the list of differences follows it.
  useEffect(() => {
    const id = window.setInterval(read, 5000);
    return () => window.clearInterval(id);
  }, [read]);

  const diffs = view?.exists ? view.fields.length + view.stocks.length : 0;

  async function copy(to: SettingsBook) {
    const toLive = to === "live";
    const ask = toLive
      ? `Copy the Backtest settings onto ${botName}'s LIVE settings? The bot trades with them from its next trade.` +
        (live ? `\n\n${botName} is LIVE: this changes how it trades real money.` : "")
      : `Copy ${botName}'s live settings onto its Backtest settings? Backtests of ${botName} then play what the bot trades.`;
    if (!window.confirm(ask)) return;
    if (toLive && live && !window.confirm(`${botName} trades real money on Groww. Copy the backtest settings onto it?`)) return;
    setBusy(true);
    setNote(null);
    try {
      const out = await smaApi.copyBacktestSettings(bot, to, true, toLive && live);
      setNote(out.changed.length ? `Copied: ${out.changed.length} setting(s) changed.` : "Copied: they were already the same.");
      read();
      onChanged();
    } catch (e: unknown) {
      setNote(e instanceof Error ? e.message : "Could not copy");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!window.confirm(`Stop keeping separate Backtest settings for ${botName}? Its backtests then read the live settings again.`)) return;
    setBusy(true);
    try {
      await smaApi.removeBacktestSettings(bot);
      onBook("live");
      read();
    } catch (e: unknown) {
      setNote(e instanceof Error ? e.message : "Could not remove");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div id="backtest-settings" className="mb-3 rounded-lg border border-white/10 bg-white/[0.02] p-3">
      <div className="flex flex-wrap items-center gap-2">
        <div role="tablist" aria-label="Which settings" className="flex rounded-md ring-1 ring-inset ring-white/15">
          {(["live", "backtest"] as SettingsBook[]).map((b) => (
            <button
              key={b}
              type="button"
              role="tab"
              aria-selected={book === b}
              onClick={() => onBook(b)}
              className={clsx(
                "min-h-9 px-3 text-xs first:rounded-l-md last:rounded-r-md",
                book === b
                  ? b === "live"
                    ? "bg-rose-500/20 font-semibold text-rose-100"
                    : "bg-sky-500/25 font-semibold text-sky-100"
                  : "text-slate-300 hover:bg-white/5"
              )}
            >
              {b === "live" ? `Live settings${live ? " (LIVE, real money)" : " (practice)"}` : "Backtest settings"}
            </button>
          ))}
        </div>
        <NewTag id="set-backtest-settings" />
        {view?.exists ? (
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
            className={clsx(
              "min-h-9 rounded-md px-2 text-xs ring-1 ring-inset",
              diffs ? "text-amber-200 ring-amber-400/40 hover:bg-amber-500/10" : "text-emerald-200 ring-emerald-400/30"
            )}
          >
            {diffs ? `${diffs} difference${diffs === 1 ? "" : "s"} between Live and Backtest` : "Live and Backtest are the same"}
          </button>
        ) : null}
      </div>
      <p className="mt-2 text-xs text-slate-400">
        {book === "backtest"
          ? `You are changing ${botName}'s Backtest settings. Every backtest of ${botName} plays these; the live bot never reads them. The Trade list, PAPER / LIVE and the name always come from the live bot.`
          : view?.exists
            ? `You are changing the settings ${botName} trades with. Its backtests use the Backtest tab, not these.`
            : `${botName}'s backtests use these settings too. Open the Backtest tab to give its backtests settings of their own (it starts as a copy of these).`}
      </p>
      {view?.exists && open ? (
        <div className="mt-2 max-h-72 overflow-auto rounded border border-white/10">
          {diffs ? (
            <table className="w-full text-left text-xs">
              <thead className="text-slate-400">
                <tr>
                  <th className="px-2 py-1 font-medium">Setting</th>
                  <th className="px-2 py-1 font-medium">Live</th>
                  <th className="px-2 py-1 font-medium">Backtest</th>
                </tr>
              </thead>
              <tbody>
                {view.fields.map((d) => (
                  <tr key={d.field} className="border-t border-white/5">
                    <td className="px-2 py-1 text-slate-300">{settingLabel(d.field)}</td>
                    <td className="px-2 py-1 font-mono text-rose-100">{show(d.live)}</td>
                    <td className="px-2 py-1 font-mono text-sky-100">{show(d.backtest)}</td>
                  </tr>
                ))}
                {view.stocks.map((d) => (
                  <tr key={`${d.symbol}-${d.field}`} className="border-t border-white/5">
                    <td className="px-2 py-1 text-slate-300">
                      {d.symbol}: {settingLabel(d.field)}
                    </td>
                    <td className="px-2 py-1 font-mono text-rose-100">{show(d.live)}</td>
                    <td className="px-2 py-1 font-mono text-sky-100">{show(d.backtest)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <p className="px-2 py-2 text-xs text-slate-400">Every setting is the same on both tabs.</p>
          )}
        </div>
      ) : null}
      {view?.exists ? (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => copy("backtest")}
            className="min-h-9 rounded-md px-3 text-xs font-semibold text-sky-200 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
          >
            Copy Live → Backtest
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => copy("live")}
            className="min-h-9 rounded-md px-3 text-xs font-semibold text-rose-200 ring-1 ring-inset ring-rose-400/40 hover:bg-rose-500/10 disabled:opacity-50"
          >
            Copy Backtest → Live
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={remove}
            className="min-h-9 rounded-md px-3 text-xs text-slate-400 hover:text-slate-200"
          >
            Stop keeping separate backtest settings
          </button>
          {note ? <span className="text-xs text-slate-300">{note}</span> : null}
        </div>
      ) : null}
    </div>
  );
}
