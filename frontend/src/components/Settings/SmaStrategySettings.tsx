"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import clsx from "clsx";
import { StrategyConfigPanel } from "@/components/Terminal/StrategyConfigPanel";
import { CopySettings } from "@/components/Settings/CopySettings";
import { SettingsTransfer } from "@/components/Settings/SettingsTransfer";
import { PinToggle } from "@/components/ui/PinToggle";
import { usePinned } from "@/lib/usePinned";
import { BacktestBook } from "@/components/Settings/BacktestBook";
import { DESKS, deskBot, setDesk, setSettingsBook, smaApi, type BotSummary, type Desk, type SettingsBook, type SmaConfig } from "@/lib/smaApi";

/**
 * The SMA terminal's strategy settings (entry, filters, gap mode, exits,
 * stop, flip, limits), moved here from the terminal so its screen shows the
 * strategy only. Live desk or research desk, each with its own settings.
 */
export function SmaStrategySettings() {
  const [desk, pickDesk] = useState<Desk>("live");
  const [config, setConfig] = useState<SmaConfig | null>(null);
  // The desk the shown settings belong to. While another desk loads, the old form stays on screen
  // (dimmed) so the page keeps its height and scroll position.
  const [configDesk, setConfigDesk] = useState<Desk>("live");
  const wanted = useRef<Desk>("live");
  const [error, setError] = useState<string | null>(null);
  // Live settings or this bot's Backtest copy (backtest_settings.py): the same form, saved to one or the other.
  const [book, setBook] = useState<SettingsBook>("live");
  const [configBook, setConfigBook] = useState<SettingsBook>("live");
  const wantedBook = useRef<SettingsBook>("live");
  // Leaving the page puts every settings route back on the live bot.
  useEffect(() => () => setSettingsBook("live"), []);
  const [bots, setBots] = useState<BotSummary[]>([]);
  const [name, setName] = useState("");
  const [nameNote, setNameNote] = useState<string | null>(null);
  // The bot tabs can be frozen under the menu bar and the section links while the long form scrolls.
  const [tabsPinned, setTabsPinned] = usePinned("settings-bot-tabs");
  const [navPinned] = usePinned("navbar");
  const [sectionsPinned] = usePinned("settings-sections");
  const [tabsTop, setTabsTop] = useState(0);
  useEffect(() => {
    const header = document.querySelector("header");
    const sections = document.querySelector('nav[aria-label="Settings sections"]');
    const measure = () =>
      setTabsTop(
        (navPinned && header ? header.getBoundingClientRect().height : 0) +
          (sectionsPinned && sections ? sections.getBoundingClientRect().height : 0)
      );
    measure();
    const watcher = new ResizeObserver(measure);
    if (header) watcher.observe(header);
    if (sections) watcher.observe(sections);
    return () => watcher.disconnect();
  }, [navPinned, sectionsPinned]);
  useEffect(() => {
    smaApi.bots().then(setBots).catch(() => undefined);
  }, []);
  useEffect(() => {
    setName(config?.bot_name ?? "");
    setNameNote(null);
  }, [config]);

  const load = useCallback(() => {
    const asked = wanted.current;
    const askedBook = wantedBook.current;
    smaApi
      .config()
      .then((cfg) => {
        // A slower answer for a desk (or tab) you have already left is dropped.
        if (asked !== wanted.current || askedBook !== wantedBook.current) return;
        setConfig(cfg);
        setConfigDesk(asked);
        setConfigBook(askedBook);
        setError(null);
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : "The SMA terminal did not answer."));
  }, []);

  useEffect(() => {
    const asked = new URLSearchParams(window.location.search).get("desk");
    const chosen: Desk = (DESKS as string[]).includes(asked ?? "") ? (asked as Desk) : "live";
    setDesk(chosen);
    pickDesk(chosen);
    wanted.current = chosen;
    load();
  }, [load]);

  // A link to a section (#risk, #trade-alerts …) is followed once this form has its full height,
  // otherwise the target would slide down as the settings load.
  const followedHash = useRef(false);
  useEffect(() => {
    if (!config || followedHash.current) return;
    followedHash.current = true;
    const target = window.location.hash.slice(1);
    if (target) requestAnimationFrame(() => document.getElementById(target)?.scrollIntoView());
  }, [config]);

  const chooseBook = (next: SettingsBook) => {
    if (next === book) return;
    setSettingsBook(next);
    setBook(next);
    wantedBook.current = next;
    load();
  };

  const choose = (next: Desk) => {
    if (next === desk) return;
    if ((next === "research" || next === "mcx") && book !== "live") {
      // The research and MCX desks have no backtest copy.
      setSettingsBook("live");
      setBook("live");
      wantedBook.current = "live";
    }
    setDesk(next);
    pickDesk(next);
    wanted.current = next;
    const url = new URL(window.location.href);
    if (next !== "live") url.searchParams.set("desk", next);
    else url.searchParams.delete("desk");
    window.history.replaceState(null, "", url.toString());
    load();
  };

  return (
    <section id="sma-strategy" aria-label="SMA terminal strategy" className="terminal-dark scroll-mt-20 rounded-xl">
      <div
        style={tabsPinned ? { top: tabsTop } : undefined}
        className={clsx(
          "mb-2 flex flex-wrap items-center justify-between gap-2",
          tabsPinned && "sticky z-[9] -mx-1 bg-base/95 px-1 py-1.5 backdrop-blur"
        )}
      >
        <div>
          <h2 className="text-base font-semibold text-slate-100">How this bot trades</h2>
          <p className="text-xs text-slate-400">
            Pick a bot, then set when it enters, the checks, when it exits, the stop, the size and the daily limits. Press Save at
            the bottom; the bot uses the new settings from its next trade.
          </p>
        </div>
        <div className="flex min-w-0 max-w-full items-center gap-2">
        <PinToggle pinned={tabsPinned} onChange={setTabsPinned} what="the bot tabs" />
        <div role="group" aria-label="Desk" className="flex min-w-0 overflow-x-auto rounded-md ring-1 ring-inset ring-white/15 [&>button]:shrink-0">
          {DESKS.map((d) => (
            <button
              key={d}
              type="button"
              aria-pressed={desk === d}
              onClick={() => choose(d)}
              className={clsx(
                "min-h-9 px-3 text-xs first:rounded-l-md last:rounded-r-md",
                desk === d ? "bg-sky-500/25 font-semibold text-sky-100" : "text-slate-300 hover:bg-white/5"
              )}
            >
              {(() => {
                const b = d === "research" || d === "mcx" ? null : bots.find((x) => x.bot === (d === "live" ? 1 : Number(d.slice(3))));
                const label = d === "research" ? "Research" : d === "mcx" ? "MCX" : b?.name ?? (d === "live" ? "Bot 1" : `Bot ${d.slice(3)}`);
                return (
                  <span className="flex items-center gap-1.5">
                    {b?.status === "RUNNING" ? <span aria-hidden title="Running" className="h-1.5 w-1.5 rounded-full bg-emerald-400" /> : null}
                    {label}
                    {d === "research" || d === "mcx" ? (
                      <span className="rounded bg-white/10 px-1 text-[10px] font-semibold text-slate-300">practice</span>
                    ) : b ? (
                      <span
                        className={clsx(
                          "rounded px-1 text-[10px] font-semibold",
                          b.mode === "LIVE" ? "bg-rose-500/20 text-rose-200" : "bg-emerald-500/15 text-emerald-200"
                        )}
                      >
                        {b.mode}
                      </span>
                    ) : null}
                  </span>
                );
              })()}
            </button>
          ))}
        </div>
        </div>
      </div>
      {error ? (
        <p role="alert" className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-sm text-rose-200">
          {error}
        </p>
      ) : null}
      {config && desk !== "research" && desk !== "mcx" ? (
        <BacktestBook
          bot={deskBot(desk) ?? 1}
          botName={bots.find((x) => x.bot === (deskBot(desk) ?? 1))?.name ?? `Bot ${deskBot(desk) ?? 1}`}
          live={(bots.find((x) => x.bot === (deskBot(desk) ?? 1))?.mode ?? "PAPER") === "LIVE"}
          book={book}
          onBook={chooseBook}
          onChanged={load}
        />
      ) : null}
      {config && desk !== "research" && desk !== "mcx" && book === "live" ? (
        <form
          className="mb-2 flex flex-wrap items-end gap-2"
          onSubmit={async (e) => {
            e.preventDefault();
            const next = name.trim();
            if (!next) return;
            try {
              await smaApi.saveConfig({ bot_name: next });
              setNameNote("Saved.");
              smaApi.bots().then(setBots).catch(() => undefined);
              load();
            } catch (err: unknown) {
              setNameNote(err instanceof Error ? err.message : "Could not save the name");
            }
          }}
        >
          <label className="flex flex-col gap-1 text-xs text-slate-400">
            Bot name
            <input
              value={name}
              maxLength={24}
              placeholder="e.g. Scalper"
              onChange={(e) => setName(e.target.value)}
              className="min-h-9 w-48 rounded-md border border-white/15 bg-black/30 px-2 text-sm text-slate-100"
            />
          </label>
          <button type="submit" className="min-h-9 rounded-md px-3 text-xs font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10">
            Save name
          </button>
          {nameNote ? <span className="text-xs text-slate-400">{nameNote}</span> : null}
        </form>
      ) : config && book === "backtest" ? null : config ? (
        // Same height as the name form, so switching to Research does not shift the page.
        <p className="mb-2 flex min-h-[3.75rem] items-end text-xs text-slate-400">
          {desk === "mcx"
            ? "The MCX desk trades MCX commodity futures with practice money. Quantity is in lots, times run to MCX's evening close, and checks that read NSE data (Most active, Nifty, 52-week high) have nothing to read here."
            : "The research desk always trades practice money next to the live bots; it has no name of its own."}
        </p>
      ) : null}
      {config && desk !== "mcx" && book === "live" ? (
        <div className="mb-2">
          <CopySettings key={desk} to={desk} bots={bots} onCopied={load} />
          <SettingsTransfer bots={bots} onImported={load} />
        </div>
      ) : null}
      {config ? (
        <div
          aria-busy={configDesk !== desk || configBook !== book}
          className={clsx(
            "transition-opacity",
            (configDesk !== desk || configBook !== book) && "pointer-events-none opacity-50",
            configBook === "backtest" && "rounded-lg ring-2 ring-sky-500/40"
          )}
        >
          <StrategyConfigPanel key={`${configDesk}-${configBook}`} config={config} onChanged={load} wide />
        </div>
      ) : error ? null : (
        <p className="text-sm text-slate-400">Loading the strategy settings…</p>
      )}
      <p className="mt-2 text-xs text-slate-400">
        <a href={desk === "research" || desk === "mcx" ? `/terminal/?desk=${desk}` : "/terminal/"} className="text-sky-300 underline-offset-2 hover:underline">
          Back to the terminal
        </a>
      </p>
    </section>
  );
}
