"use client";

import { StopScan } from "@/components/Scalp/StopScan";
import { ScanListPicker, cleanLists, type ScanList } from "@/components/Scalp/ScanLists";
import { Explain } from "@/components/ui/Explain";
import { useCallback, useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import { Bot, Loader2, RefreshCw } from "lucide-react";
import { smaApi, type BotScan as BotScanData, type BotScanRow, type BotScanSettings } from "@/lib/smaApi";
import { FilterField, FilterRow, SelectFilter, TextFilter, matchesText } from "@/components/ui/tableTools";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { Pager, usePaged } from "@/components/ui/pagination";
import { GrowwLink } from "@/components/ui/growwLink";
import { TickBar, TickCell, TickHead, useTicks } from "@/components/Scalp/TickArm";
import { NewTag } from "@/components/ui/NewTag";
import { BotReadyBacktest } from "@/components/Scalp/BotReadyBacktest";

const POLL_MS = 3_000;
const IDLE_POLL_MS = 30_000;

type Props = {
  armed: Map<string, string[]>;
  arming: string | null;
  onArm: (symbol: string) => void;
  onArmMany?: (symbols: string[]) => void;
  paused?: boolean;
};

type Show = "READY" | "NOT" | "ALL";
type SortKey = "symbol" | "side" | "ready" | "price" | "why";

const clock = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" }) : "";

/**
 * The Bot-ready scan (backend bot_scan.py): which stocks would the picked bot trade right now? It has no conditions of
 * its own: it reads the bot's saved settings (its entry signal and every entry check ticked on it) and asks the bot's
 * own check, stock by stock. Arm only puts a stock on the bot's Trade list; nothing here places an order.
 */
export function BotScan({ armed, arming, onArm, onArmMany, paused = false }: Props) {
  const [data, setData] = useState<BotScanData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [show, setShow] = useState<Show>("READY");
  const [query, setQuery] = useState("");

  const load = useCallback(() => {
    smaApi
      .botScan()
      .then((d) => {
        setData(d);
      })
      .catch(() => {
        /* the terminal is not answering: the last view stays */
      });
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    const id = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      load();
    }, data?.running ? POLL_MS : IDLE_POLL_MS);
    return () => clearInterval(id);
  }, [data?.running, load]);

  const save = async (patch: Partial<BotScanSettings>) => {
    setBusy(true);
    setError(null);
    try {
      setData(await smaApi.botScanSettings(patch));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not save");
    } finally {
      setBusy(false);
    }
  };
  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      setData(await smaApi.botScanStart());
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not start the scan");
    } finally {
      setBusy(false);
    }
  };

  const s = data?.settings;
  const rules = data?.bot_rules;
  const all = useMemo(() => data?.rows ?? [], [data?.rows]);
  const ticks = useTicks();
  const filtered = useMemo(
    () =>
      all.filter((r) => {
        if (!matchesText(query, r.symbol) || !ticks.shows(r.symbol)) return false;
        if (s && s.side !== "BOTH" && r.ready && r.side !== s.side) return false;
        if (show === "READY") return r.ready;
        if (show === "NOT") return !r.ready;
        return true;
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [all, query, show, s?.side, ticks.only, ticks.ticked]
  );
  const { sorted: rows, sort, onSort } = useSort<BotScanRow, SortKey>(filtered, (r, k) => {
    switch (k) {
      case "symbol":
        return r.symbol;
      case "side":
        return r.side ?? "";
      case "ready":
        return r.ready ? 1 : 0;
      case "price":
        return r.price;
      case "why":
        return r.why ?? "";
    }
  });
  const paged = usePaged(rows, "scalp.botscan.pageSize");
  const select = "min-h-9 rounded-md border border-slate-700 bg-black/30 px-2 text-xs text-slate-100 disabled:opacity-50";
  const live = data?.bot_mode === "LIVE";
  // The rows on screen are the last pass's: say so when the bot picked now is another one.
  const stale = data && s && data.as_of && data.bot !== s.bot;

  return (
    <section className="rounded-xl border border-slate-800 bg-card p-4">
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          <Bot size={15} className="text-accentSky" /> Bot-ready — stocks your bot would trade right now <NewTag id="bot-ready-scan" />
        </h2>
        <button
          type="button"
          onClick={() => void start()}
          disabled={busy || data?.running || paused || !s}
          title={paused ? "Scans are paused at the top of the page" : undefined}
          className="ml-auto inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
        >
          {busy || data?.running ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} Scan now
        </button>
        <StopScan running={data?.running} stop={() => smaApi.botScanStop().then(() => undefined)} onStopped={load} />
      </div>
      <Explain
        className="mb-3"
        lead="This scan has no conditions of its own. Pick a bot, and it reads that bot's saved settings: how it enters, and every entry check you have ticked on it. Then it asks, stock by stock, 'would this bot enter this stock right now?' Ready = every one of them passes at this moment."
      >
        Change a tick on the bot in Settings and the next scan follows it; nothing is set here. The side is the one the
        bot&apos;s own signal points to. &quot;Why not&quot; names the first things that say no. Each stock needs one candle
        download (earlier days are kept), so a full F&amp;O scan takes a minute or two. Arm puts a stock on the bot&apos;s Trade
        list. The signal follows how the bot enters: an SMA bot is read on its SMAs (optionally only a fresh cross), a
        three-SMA bot on its stack, a candle colour bot on its last closed colour candle, a candle pattern bot on a pattern on
        its last closed candle, and a second candle bot on the day&apos;s Nth candle; then every ticked check (VWAP, RSI and so
        on) is read on the trade&apos;s side. Gap mode and &quot;executed volume only&quot; bots are not read. Normally an armed stock
        waits for the bot&apos;s own next signal; with &quot;Enter as soon as it is armed&quot; ticked below, a stock this scan arms is
        entered at once (practice bots only).
      </Explain>

      {s ? (
        <div className="mb-3 rounded-lg border border-slate-800 p-3 text-xs text-slate-300">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1">
              Bot whose settings are read
              <select className={select} value={s.bot} disabled={busy || data?.running} onChange={(e) => void save({ bot: Number(e.target.value) })}>
                {[1, 2, 3, 4, 5].map((n) => (
                  <option key={n} value={n}>
                    Bot {n}
                  </option>
                ))}
              </select>
            </label>
            <FilterField label="Stocks to scan">
              <ScanListPicker value={cleanLists(s.lists, ["fno"])} onChange={(next: ScanList[]) => void save({ lists: next.length ? next : ["fno"] })} disabled={busy} />
            </FilterField>
            <label className="flex flex-col gap-1">
              Side
              <select className={select} value={s.side} disabled={busy} onChange={(e) => void save({ side: e.target.value as BotScanSettings["side"] })}>
                <option value="BOTH">Buys and sells</option>
                <option value="LONG">Buys only</option>
                <option value="SHORT">Sells only</option>
              </select>
            </label>
          </div>
          {rules && rules.read === false ? (
            <p className="mt-3 text-amber-300">
              Bot {s.bot} enters in gap mode or on executed volume only, which this scan cannot read. Pick another bot, or change how it
              enters in Settings.
            </p>
          ) : null}
          {rules ? (
            <p className="mt-3 leading-relaxed">
              <b className="text-slate-100">
                Bot {s.bot} ({data?.bot_mode ?? "PAPER"}) needs, on {rules.candle}-minute candles:
              </b>{" "}
              <span className="text-slate-200">{rules.signal}</span>
              {rules.flip ? <span className="text-amber-300"> (flip is on: the order goes the other way)</span> : null}
              {rules.checks.length ? (
                <>
                  {" "}
                  <span className="text-slate-400">plus</span> {rules.checks.join(" · ")}
                </>
              ) : (
                <span className="text-slate-400"> (no entry check is ticked on this bot)</span>
              )}
              .{" "}
              <a href="/settings/#sma-strategy" className="text-sky-300 underline">
                Change them in Settings
              </a>
            </p>
          ) : null}
          <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-slate-800 pt-3">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={s.auto} disabled={busy} onChange={(e) => void save({ auto: e.target.checked })} className="accent-[#10B981]" />
              Scan by itself every
              <select className={select} value={s.every_min} disabled={busy || !s.auto} onChange={(e) => void save({ every_min: Number(e.target.value) })} aria-label="Minutes between automatic scans">
                {(data?.every_choices ?? [1, 2, 3, 5, 10, 15, 30]).map((n) => (
                  <option key={n} value={n}>
                    {n} min
                  </option>
                ))}
              </select>
              in market hours
            </label>
            {rules?.mode === "SMA" ? (
              <label className="flex items-center gap-2">
                SMA signal
                <select
                  className={select}
                  value={s.cross_within ?? 0}
                  disabled={busy}
                  onChange={(e) => void save({ cross_within: Number(e.target.value) })}
                  aria-label="How fresh the SMA cross must be"
                >
                  <option value={0}>SMAs on that side (any time)</option>
                  {[1, 2, 3, 5, 10, 15, 30].map((n) => (
                    <option key={n} value={n}>
                      Crossed within {n} candle{n === 1 ? "" : "s"}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={s.arm} disabled={busy} onChange={(e) => void save({ arm: e.target.checked })} className="accent-[#10B981]" />
              Arm the ready ones on Bot {s.bot} by itself, at most
              <input
                type="number"
                min={1}
                max={50}
                value={s.arm_max_day}
                disabled={busy || !s.arm}
                onChange={(e) => void save({ arm_max_day: Math.min(50, Math.max(1, Math.round(Number(e.target.value)) || 1)) })}
                className="min-h-9 w-16 rounded-md border border-slate-700 bg-black/30 px-2 text-xs text-slate-100 disabled:opacity-50"
                aria-label="Most stocks armed a day"
              />
              a day
            </label>
            <label className={clsx("flex items-center gap-2", (!s.arm || live) && "opacity-60")}>
              <input
                type="checkbox"
                checked={!!s.enter}
                disabled={busy || !s.arm || live}
                onChange={(e) => {
                  if (e.target.checked && !window.confirm(`Bot ${s.bot} (practice money) will enter a stock the moment this scan arms it, without waiting for its next signal. Turn it on?`)) return;
                  void save({ enter: e.target.checked });
                }}
                className="accent-[#10B981]"
              />
              Enter as soon as it is armed <NewTag id="bot-ready-enter" />
            </label>
          </div>
          {s.arm ? (
            <p className={clsx("mt-2", live ? "text-amber-300" : "text-slate-400")}>
              {live
                ? `Bot ${s.bot} is LIVE: this scan never auto-arms a LIVE bot. Use the Arm buttons in the table, which ask first.`
                : s.enter
                  ? `After each pass in market hours, ready stocks are put on Bot ${s.bot}'s Trade list (each stock once a day) and entered at once: the bot reads the stock once more at that moment and, with every condition still passing, opens the trade on its signal's side. The bot must be running; one that no longer passes stays armed and waits for the bot's own signal. Nothing is unarmed.`
                  : `After each pass in market hours, ready stocks are put on Bot ${s.bot}'s Trade list (each stock once a day). The bot then trades them on its own next signal. Tick "Enter as soon as it is armed" to trade them at once. Nothing is unarmed.`}
              {data?.armed_today.length ? ` Armed today: ${data.armed_today.join(", ")}.` : ""}
            </p>
          ) : null}
          {data?.recent[0]?.error ? <p className="mt-2 text-amber-300">Last auto-arm: {data.recent[0].error}</p> : null}
          {data?.recent[0]?.entered?.length ? (
            <p className="mt-2 text-slate-300">
              Last auto-arm ({clock(data.recent[0].at)}):{" "}
              {data.recent[0].entered.map((e) => `${e.symbol} ${e.placed ? "entered" : `not entered (${e.note})`}`).join(" · ")}
            </p>
          ) : null}
          <BotReadyBacktest bot={s.bot} live={live && data?.bot === s.bot} lists={cleanLists(s.lists, ["fno"])} side={s.side} armed={armed} crossWithin={s.cross_within ?? 0} plainSma={rules?.mode === "SMA"} />
        </div>
      ) : null}

      <FilterRow
        status={
          data
            ? data.running
              ? `Scanning ${data.done} of ${data.total}…`
              : data.as_of
                ? `${data.bot_name} · scanned ${clock(data.finished_at ?? data.as_of)} · ${data.ready} ready of ${data.rows.length}${data.failed ? ` · ${data.failed} not read` : ""}${data.source === "auto" ? " · auto" : ""}`
                : "No scan yet"
            : null
        }
      >
        <SelectFilter
          label="Show"
          value={show}
          onChange={(v) => setShow(v as Show)}
          options={[
            { value: "READY", label: "Ready to trade now" },
            { value: "NOT", label: "Not ready (with why)" },
            { value: "ALL", label: "Every stock read" },
          ]}
          className="w-48"
        />
        <TextFilter value={query} onChange={setQuery} />
      </FilterRow>

      {error && <p className="mb-2 text-xs text-loss">{error}</p>}
      {data?.error && !error && (
        <p className="mb-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">{data.error}</p>
      )}
      {stale ? (
        <p className="mb-2 text-xs text-amber-300">
          These rows are the last scan, made for {data?.bot_name}. Press Scan now to read Bot {s?.bot}.
        </p>
      ) : null}
      {rows.length === 0 ? (
        <p className="py-4 text-center text-xs text-slate-500">
          {data?.running
            ? "Scanning…"
            : data?.as_of
              ? show === "READY"
                ? "No stock passes every one of the bot's conditions right now. Show “Not ready (with why)” to see what each stock is missing."
                : "No stock matches these filters."
              : "Nothing is scanned until you press Scan now."}
        </p>
      ) : (
        <div className="overflow-x-auto" ref={paged.anchor}>
          {onArmMany ? <TickBar ticks={ticks} onArm={onArmMany} /> : null}
          <Pager p={paged} className="mb-2" />
          <table className="w-full text-sm">
            <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-2">
              <tr>
                {onArmMany ? <TickHead ticks={ticks} symbols={rows.map((r) => r.symbol)} /> : null}
                <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                <SortTh label="Side" k="side" sort={sort} onSort={onSort} text title="The side the bot's own entry signal points to" />
                <SortTh label="Ready" k="ready" sort={sort} onSort={onSort} text title="Every condition of the bot passes right now" />
                <SortTh label="Price" k="price" sort={sort} onSort={onSort} num />
                <SortTh label="Why not / what was read" k="why" sort={sort} onSort={onSort} text />
                <th className="px-1 pb-2 text-right font-medium">Arm</th>
              </tr>
            </thead>
            <tbody>
              {paged.shown.map((r) => {
                const armedOn = armed.get(r.symbol.toUpperCase()) ?? [];
                return (
                  <tr key={r.symbol} className={clsx("border-t border-slate-800/70 [&>td]:px-2", r.ready && "bg-profit/[0.04]")}>
                    {onArmMany ? <TickCell ticks={ticks} symbol={r.symbol} /> : null}
                    <td className="whitespace-nowrap py-1.5 font-semibold text-slate-100">
                      <GrowwLink symbol={r.symbol} />
                    </td>
                    <td className={clsx("whitespace-nowrap py-1.5 font-semibold", r.side === "LONG" ? "text-profit" : r.side === "SHORT" ? "text-loss" : "text-slate-500")}>
                      {r.side === "LONG" ? "▲ Buy" : r.side === "SHORT" ? "▼ Sell" : "—"}
                    </td>
                    <td className="whitespace-nowrap py-1.5">
                      {r.ready ? (
                        <span className="rounded-md bg-profit/15 px-1.5 py-0.5 text-[11px] font-semibold text-profit ring-1 ring-inset ring-profit/40">Ready</span>
                      ) : (
                        <span className="text-xs text-slate-400">{r.failed ? "Not read" : "Not yet"}</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap py-1.5 text-right tabular-nums">{r.price == null ? "—" : r.price.toFixed(2)}</td>
                    <td className="max-w-[36rem] py-1.5 text-xs text-slate-300">{r.ready ? r.signal : r.why}</td>
                    <td className="whitespace-nowrap py-1.5 text-right">
                      <span className="inline-flex items-center justify-end gap-1.5">
                        {armedOn.length ? (
                          <span className="text-[11px] font-semibold text-profit" title={`Armed on ${armedOn.join(", ")}`}>
                            {armedOn.join(" · ")}
                          </span>
                        ) : null}
                        <button
                          type="button"
                          disabled={arming === r.symbol}
                          onClick={() => onArm(r.symbol)}
                          aria-label={`Arm ${r.symbol} on a bot`}
                          title="Arm on a bot (asks which)"
                          className="min-h-9 rounded-md px-2.5 text-xs font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10 disabled:opacity-50"
                        >
                          {arming === r.symbol ? "…" : "Arm"}
                        </button>
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <Pager p={paged} className="mt-2" />
        </div>
      )}
    </section>
  );
}
