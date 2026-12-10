"use client";

import { Explain } from "@/components/ui/Explain";
import { useCallback, useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import {
  AlertTriangle,
  ArrowDownRight,
  ArrowUpRight,
  History,
  CalendarDays,
  Clock,
  Loader2,
  RefreshCw,
  Search,
  Send,
  SlidersHorizontal,
  Zap,
} from "lucide-react";
import { Navbar } from "@/components/Navbar";
import { NumberFilter, TextFilter, matchesText } from "@/components/ui/tableTools";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { useTradingState } from "@/hooks/useTradingState";
import {
  api,
  type AlertScanResponse,
  type FastMoverRow,
  type FastMoversResponse,
  type MoverRow,
  type MoversResponse,
  type PriceAtResponse,
  type RecorderStatus,
} from "@/lib/api";
import { istDay } from "@/lib/format";
import { useArming } from "@/components/Scalp/useArming";

const REFRESH_MS = 15_000;

type Query = {
  since: string;
  at: string;
  minPrice?: number;
  maxPrice?: number;
  minPct?: number;
  maxPct?: number;
};

export default function MoversPage() {
  const { connected, summary, summaryLoad, killSwitchActive, killSwitch, resetKillSwitch, feed, setFeed, bot } =
    useTradingState();

  const [recorder, setRecorder] = useState<RecorderStatus | null>(null);
  const [movers, setMovers] = useState<MoversResponse | null>(null);
  const [fast, setFast] = useState<FastMoversResponse | null>(null);
  // Arm a mover on any SMA bot from here: which bot, then quantity / stop / trail / target.
  // Arming only puts it on that bot's Trade list; it orders on the bot's next SMA cross.
  const { armed, arming, armNote, arm, loadDesks, dialogs } = useArming(
    (symbol) =>
      [...(movers?.gainers ?? []), ...(movers?.losers ?? [])].find((m) => m.symbol === symbol)?.last_price ??
      fast?.movers.find((f) => f.symbol === symbol)?.last_price ??
      null
  );
  useEffect(() => {
    loadDesks();
  }, [loadDesks]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // "as it stood at" — the whole reason the prices are recorded.
  // The window is edited freely and applied on Query, so a half-typed "1" in
  // the From box never fires a request for 01:00.
  const [fromTime, setFromTime] = useState("09:15");
  const [toTime, setToTime] = useState("");
  // Prices span ~₹20 to ~₹47,000, so a linear slider spends 99% of its travel
  // on names nobody is filtering for. Discrete stops keep every position useful.
  const PRICE_STOPS = [0, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000];
  const PCT_MIN = -10;
  const PCT_MAX = 10;

  const [priceIdx, setPriceIdx] = useState<[number, number]>([0, PRICE_STOPS.length - 1]);
  const [pctRange, setPctRange] = useState<[number, number]>([PCT_MIN, PCT_MAX]);
  const [window_, setWindow_] = useState<Query>({ since: "09:15", at: "" });
  const asOf = window_.at;
  // Empty means today. Any past date is answered from stored broker history.
  const [day, setDay] = useState("");
  const [availableDays, setAvailableDays] = useState<any>(null);
  // Peak scans the whole session for each symbol's fastest window. "Right now"
  // is the useful question live; reviewing a past morning needs the other one.
  const [peak, setPeak] = useState(false);
  // Fast-mover thresholds. The API defaults (0.1%/min, 0.75% from open) are
  // strict on a quiet day, so both are adjustable here; alerts keep their own.
  const [minSpeed, setMinSpeed] = useState(0.1);
  const [minMove, setMinMove] = useState(0.75);
  const [top, setTop] = useState(15);

  // Point-in-time lookup
  const [lookupSymbol, setLookupSymbol] = useState("RELIANCE");
  const [lookupTime, setLookupTime] = useState("11:00");
  const [fetching, setFetching] = useState<string | null>(null);
  const [lookup, setLookup] = useState<PriceAtResponse | null>(null);

  const [alerts, setAlerts] = useState<AlertScanResponse | null>(null);

  const refresh = useCallback(() => {
    api.moversRecorder().then(setRecorder).catch(() => {});
    api
      .movers({
        top,
        at: window_.at || undefined,
        since: window_.since || undefined,
        min_price: window_.minPrice,
        max_price: window_.maxPrice,
        min_pct: window_.minPct,
        max_pct: window_.maxPct,
        day: day || undefined,
      })
      .then((m) => {
        setMovers(m);
        setError(null);
      })
      .catch((e) => setError(String(e?.message ?? e)));
    api
      .moversFast({
        day: day || undefined,
        peak: peak || undefined,
        until: peak ? "11:00" : undefined,
        min_speed: minSpeed,
        min_move: minMove,
      })
      .then(setFast)
      .catch(() => {});
    api.moversDays().then((d: any) => setAvailableDays(d.available)).catch(() => {});
  }, [window_, day, peak, top, minSpeed, minMove]);

  useEffect(() => {
    refresh();
    const id = setInterval(refresh, REFRESH_MS);
    return () => clearInterval(id);
  }, [refresh]);

  // A whole-universe fetch takes minutes, so it reports progress rather than
  // spinning silently; the rankings reload once it lands.
  const fetchWholeDay = async () => {
    setFetching("Starting…");
    try {
      await api.moversFetchDay(day || istDay(), "5m");
      for (;;) {
        await new Promise((r) => setTimeout(r, 3000));
        const st = await api.moversFetchDayStatus();
        setFetching(`${st.done}/${st.total}…`);
        if (!st.running) break;
      }
      refresh();
    } catch (e: any) {
      setError(String(e?.message ?? e));
    } finally {
      setFetching(null);
    }
  };

  // Times are applied only here, so the tables always match the boxes that
  // were actually submitted rather than whatever was mid-keystroke.
  // "FROM OPEN" is only true for a window that starts at the open; a 10:00
  // start measures from 10:00 and the header has to say so.
  const windowed = !!movers?.window_start_ist && movers.window_start_ist !== "09:15";
  const fromLabel = windowed ? `From ${movers!.window_start_ist}` : "From open";
  const openLabel = windowed ? `At ${movers!.window_start_ist}` : "Open";
  const emptyMsg = (dir: "above" | "below") =>
    windowed
      ? `No stock is ${dir} its ${movers!.window_start_ist} price in this window.`
      : `No stock is ${dir} its open yet.`;

  const runQuery = () =>
    setWindow_({
      since: fromTime.trim(),
      at: toTime.trim(),
      // Only send an edge that was actually moved. Sending the slider's own
      // extremes would filter on 0 and 50000 and quietly drop anything priced
      // outside the widget's range rather than outside the user's intent.
      minPrice: priceIdx[0] > 0 ? PRICE_STOPS[priceIdx[0]] : undefined,
      maxPrice: priceIdx[1] < PRICE_STOPS.length - 1 ? PRICE_STOPS[priceIdx[1]] : undefined,
      minPct: pctRange[0] > PCT_MIN ? pctRange[0] : undefined,
      maxPct: pctRange[1] < PCT_MAX ? pctRange[1] : undefined,
    });

  const resetFilters = () => {
    setFromTime("09:15");
    setToTime("");
    setPriceIdx([0, PRICE_STOPS.length - 1]);
    setPctRange([PCT_MIN, PCT_MAX]);
    setWindow_({ since: "09:15", at: "" });
  };

  const [moverTab, setMoverTab] = useState<"gainers" | "losers">("gainers");

  const filtersOn =
    priceIdx[0] > 0 ||
    priceIdx[1] < PRICE_STOPS.length - 1 ||
    pctRange[0] > PCT_MIN ||
    pctRange[1] < PCT_MAX;

  const runLookup = async () => {
    setBusy(true);
    try {
      setLookup(await api.moversPriceAt({ symbol: lookupSymbol.trim().toUpperCase(), at: lookupTime, day: day || undefined }));
    } catch (e: any) {
      setError(String(e?.message ?? e));
    } finally {
      setBusy(false);
    }
  };

  const runAlertScan = async (dryRun: boolean) => {
    setBusy(true);
    try {
      setAlerts(await api.moversAlertScan({ dry_run: dryRun }));
    } catch (e: any) {
      setError(String(e?.message ?? e));
    } finally {
      setBusy(false);
    }
  };

  const widen = async () => {
    setBusy(true);
    try {
      await api.moversWidenUniverse();
      await api.moversFlush();
      refresh();
    } catch (e: any) {
      setError(String(e?.message ?? e));
    } finally {
      setBusy(false);
    }
  };

  const store = recorder?.store;

  return (
    <div className="min-h-screen bg-base text-slate-100">
      <Navbar
        connected={connected}
        totalPnl={summaryLoad === "ok" ? summary.total_pnl : null}
        killSwitchActive={killSwitchActive}
        onKillSwitch={killSwitch}
        onResetKillSwitch={resetKillSwitch}
        feed={feed}
        onFeedChanged={setFeed}
        botRunning={bot?.enabled ?? false}
      />

      <main className="mx-auto max-w-7xl px-4 py-6 space-y-6">
        <header className="space-y-1">
          <h1 className="flex items-center gap-2 text-xl font-semibold">
            <Zap size={20} className="text-bot" />
            Morning Movers
          </h1>
          <Explain lead="Today's biggest moves from the session open, kept on disk so the morning can be examined in the evening.">
            Every tracked stock&apos;s price is recorded once a minute while the market is open. Ranking is by move
            from the session open; &quot;fast&quot; is how much of that move arrived in the last few minutes.
          </Explain>
        </header>

        {dialogs}
        {armNote && (
          <p role="status" className="rounded-lg border border-accentSky/30 bg-accentSky/10 px-4 py-2 text-sm text-accentSky">
            {armNote}
          </p>
        )}

        {error && (
          <div className="flex items-start gap-2 rounded-lg border border-loss/40 bg-loss/10 px-4 py-3 text-sm text-loss">
            <AlertTriangle size={16} className="mt-0.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* ---- recorder state ---- */}
        <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Stat
            label="Recorder"
            value={recorder?.running ? "Running" : "Stopped"}
            tone={recorder?.running ? "good" : "warn"}
            sub={recorder ? `every ${recorder.interval_sec}s · session ${recorder.session}` : "—"}
          />
          <Stat
            label="Prices on disk"
            value={store ? store.points.toLocaleString() : "—"}
            sub={store ? `${store.symbols} symbols` : "—"}
          />
          <Stat
            label="Latest recorded"
            value={store?.last_time_ist ?? "—"}
            sub={store?.last ?? "no data yet"}
          />
          <Stat
            label="Feed"
            value={recorder?.source ?? "—"}
            tone={recorder?.source === "live" ? "good" : "warn"}
            sub={recorder?.source === "simulated" ? "synthetic prices — not NSE" : "real NSE quotes"}
          />
        </section>

        <div className="flex flex-wrap items-center gap-2">
          <button onClick={refresh} className={btn}>
            <RefreshCw size={14} /> Refresh
          </button>
          <button onClick={widen} disabled={busy} className={btn}>
            Track full universe
          </button>
          <div className="flex items-center gap-1 text-sm">
            <span className="text-slate-400">Show top</span>
            {[15, 25, 50].map((n) => (
              <button
                key={n}
                onClick={() => setTop(n)}
                className={clsx(
                  "rounded-md border px-2 py-1 text-xs",
                  top === n
                    ? "border-bot bg-bot/15 text-bot"
                    : "border-slate-700 bg-slate-800/60 text-slate-300 hover:bg-slate-700/60",
                )}
              >
                {n}
              </button>
            ))}
          </div>
          <div className="ml-auto flex flex-wrap items-center gap-2 text-sm">
            <CalendarDays size={14} className="text-slate-500" />
            <label htmlFor="movers-day" className="text-slate-400">Day</label>
            <input
              id="movers-day"
              type="date"
              value={day}
              onChange={(e) => {
                setDay(e.target.value);
                // A past session is over: "what is moving now" has no answer
                // there, so default to "what moved fast that morning".
                if (e.target.value) setPeak(true);
              }}
              className={input + " w-40"}
            />
            {day && (
              <button onClick={() => setDay("")} className="text-xs text-slate-400 underline">
                today
              </button>
            )}
            <span className="mx-1 text-slate-700">|</span>
            <Clock size={14} className="text-slate-500" />
            <label className="text-slate-400">From</label>
            <input
              value={fromTime}
              onChange={(e) => setFromTime(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && runQuery()}
              placeholder="09:15"
              className={input + " w-20"}
            />
            <label className="text-slate-400">to</label>
            <input
              value={toTime}
              onChange={(e) => setToTime(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && runQuery()}
              placeholder="15:30"
              className={input + " w-20"}
            />
            <button
              onClick={runQuery}
              className="rounded bg-sky-600 px-3 py-1 text-xs font-medium text-white hover:bg-sky-500"
            >
              Query
            </button>
            {(window_.since !== "09:15" || window_.at || filtersOn) && (
              <button onClick={resetFilters} className="text-xs text-slate-400 underline">
                reset
              </button>
            )}
          </div>
        </div>

        {movers && movers.origin === "broker_history_5m" && movers.symbols_tracked > 0 && (
          <div className="flex items-start gap-2 rounded-lg border border-sky-500/40 bg-sky-500/10 px-4 py-3 text-sm text-sky-300">
            <History size={16} className="mt-0.5 shrink-0" />
            <span>
              Showing <strong>{movers.day}</strong> from stored broker history at{" "}
              {movers.resolution_min}-minute resolution.{" "}
              {!movers.live_coverage?.covered
                ? "The live minute record does not cover this day."
                : movers.live_coverage.in_session === false
                ? `The recorder only ran ${movers.live_coverage.first_ist}–${movers.live_coverage.last_ist}, after the close, so it saw only frozen quotes — history answered instead.`
                : `The live minute record for this day only runs ${movers.live_coverage.first_ist}–${movers.live_coverage.last_ist}, so history answered instead.`}{" "}
              Percentages are from the true session open.
            </span>
          </div>
        )}

        <section className="rounded-xl border border-slate-800 bg-card p-4">
          <div className="mb-3 flex items-center gap-2 text-sm font-semibold">
            <SlidersHorizontal size={15} className="text-slate-500" />
            Filters
            <span className="font-normal text-slate-500">
              {movers
                ? `${movers.symbols_after_filter ?? movers.symbols_tracked} of ${movers.symbols_tracked} symbols pass`
                : ""}
            </span>
            {filtersOn && (
              <span className="rounded bg-sky-500/15 px-2 py-0.5 text-xs font-normal text-sky-300">
                active
              </span>
            )}
          </div>
          <div className="grid gap-5 md:grid-cols-2">
            <RangeSlider
              label="Price"
              value={priceIdx}
              min={0}
              max={PRICE_STOPS.length - 1}
              step={1}
              onChange={setPriceIdx}
              format={(i) =>
                i === 0
                  ? "any"
                  : i === PRICE_STOPS.length - 1
                  ? "any"
                  : `₹${PRICE_STOPS[i].toLocaleString("en-IN")}`
              }
              hint={
                movers?.price_range
                  ? `data spans ₹${movers.price_range.min.toFixed(0)} – ₹${movers.price_range.max.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`
                  : undefined
              }
            />
            <RangeSlider
              label="Move"
              value={pctRange}
              min={PCT_MIN}
              max={PCT_MAX}
              step={0.25}
              onChange={setPctRange}
              format={(v) => (v === PCT_MIN || v === PCT_MAX ? "any" : `${v > 0 ? "+" : ""}${v}%`)}
              hint={
                movers?.pct_range
                  ? `data spans ${movers.pct_range.min.toFixed(2)}% – ${movers.pct_range.max > 0 ? "+" : ""}${movers.pct_range.max.toFixed(2)}%`
                  : undefined
              }
            />
          </div>
          <div className="mt-3 flex items-center gap-3">
            <button
              onClick={runQuery}
              className="rounded bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-500"
            >
              Apply filters
            </button>
            <span className="text-xs text-slate-500">
              Filters narrow the ranking, not the recording — the totals beside each table are
              after filtering.
            </span>
          </div>
        </section>

        {movers && movers.empty_reason && (
          <div className="flex items-start justify-between gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-300">
            <div className="flex items-start gap-2">
              <AlertTriangle size={16} className="mt-0.5 shrink-0" />
              <span>{movers.empty_reason}</span>
            </div>
            <button
              onClick={fetchWholeDay}
              disabled={fetching !== null}
              className="shrink-0 rounded border border-amber-500/50 px-3 py-1 text-xs font-medium hover:bg-amber-500/20 disabled:opacity-50"
            >
              {fetching ?? "Fetch this day"}
            </button>
          </div>
        )}

        {movers && movers.origin !== "broker_history_5m" && !movers.baseline_is_session_open && movers.symbols_tracked > 0 && (
          <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-300">
            <AlertTriangle size={16} className="mt-0.5 shrink-0" />
            <span>
              The recorder was not running at the 09:15 open, so these percentages are measured
              from the first price it observed
              {movers.gainers[0]?.first_time_ist ? ` (${movers.gainers[0].first_time_ist})` : ""} —
              not from the session open.
            </span>
          </div>
        )}

        {/* ---- fast movers ---- */}
        <section className="rounded-xl border border-slate-800 bg-card p-4">
          <div className="mb-1 flex flex-wrap items-center gap-3">
            <h2 className="flex items-center gap-2 text-sm font-semibold">
              <Zap size={15} className="text-bot" />
              {peak ? "Moved fastest that morning" : "Moving fast right now"}
            </h2>
            <label className="flex cursor-pointer items-center gap-1.5 text-xs text-slate-400">
              <input
                type="checkbox"
                checked={peak}
                onChange={(e) => setPeak(e.target.checked)}
                className="accent-bot"
              />
              Peak of the session (to 11:00)
            </label>
            <NumberFilter label="Min speed (% per minute)" value={minSpeed} onChange={setMinSpeed} min={0} max={0.5} step={0.01} suffix="%/min" className="w-48" />
            <NumberFilter label="Min move from open (%)" value={minMove} onChange={setMinMove} min={0} max={5} step={0.05} suffix="%" className="w-48" />
          </div>
          <p className="mb-3 text-xs text-slate-500">
            {peak
              ? `Each symbol's fastest ${fast?.window_min ?? 10}-minute stretch up to 11:00, and when it happened. Measuring "right now" on a finished session only ever describes the last few minutes before the close.`
              : `Rate of change over the last ${fast?.window_min ?? 10} minutes, not the size of the move. A stock up 3% over two hours does not appear here; one that did it in ten minutes does.`}
          </p>
          {!fast || fast.movers.length === 0 ? (
            <Empty>
              {peak
                ? `Nothing reached ${fast?.min_speed_pct_per_min ?? minSpeed}%/min while at least ${fast?.min_move_pct ?? minMove}% from the open during that session.`
                : `Nothing is moving faster than ${fast?.min_speed_pct_per_min ?? minSpeed}%/min while at least ${fast?.min_move_pct ?? minMove}% from the open right now.`}
              {" "}Lower Min speed or Min move from open to see slower stocks.
            </Empty>
          ) : (
            <FastTable rows={fast.movers} windowMin={fast.window_min} peak={peak} armed={armed} arming={arming} onArm={(s) => arm(s, "Movers")} />
          )}
        </section>

        {/* ---- gainers / losers ---- */}
        <section className="rounded-xl border border-slate-800 bg-card p-4">
          <div className="mb-3 flex items-center gap-1 border-b border-slate-800">
            <button
              onClick={() => setMoverTab("gainers")}
              className={clsx(
                "flex items-center gap-1.5 border-b-2 px-3 py-2 text-sm font-semibold transition-colors",
                moverTab === "gainers"
                  ? "border-profit text-profit"
                  : "border-transparent text-slate-500 hover:text-slate-300",
              )}
            >
              <ArrowUpRight size={15} />
              Top {top} gainers
              <span className="font-normal text-slate-500">{movers?.gainers_total ?? 0}</span>
            </button>
            <button
              onClick={() => setMoverTab("losers")}
              className={clsx(
                "flex items-center gap-1.5 border-b-2 px-3 py-2 text-sm font-semibold transition-colors",
                moverTab === "losers"
                  ? "border-loss text-loss"
                  : "border-transparent text-slate-500 hover:text-slate-300",
              )}
            >
              <ArrowDownRight size={15} />
              Top {top} losers
              <span className="font-normal text-slate-500">{movers?.losers_total ?? 0}</span>
            </button>
          </div>
          {moverTab === "gainers" ? (
            <MoverTable
              rows={movers?.gainers ?? []}
              total={movers?.gainers_total ?? 0}
              requested={top}
              tracked={movers?.symbols_tracked ?? 0}
              fromLabel={fromLabel}
              openLabel={openLabel}
              emptyText={emptyMsg("above")}
              armed={armed}
              arming={arming}
              onArm={(s) => arm(s, "Movers")}
            />
          ) : (
            <MoverTable
              rows={movers?.losers ?? []}
              total={movers?.losers_total ?? 0}
              requested={top}
              tracked={movers?.symbols_tracked ?? 0}
              fromLabel={fromLabel}
              openLabel={openLabel}
              emptyText={emptyMsg("below")}
              armed={armed}
              arming={arming}
              onArm={(s) => arm(s, "Movers")}
            />
          )}
        </section>

        {/* ---- point-in-time lookup ---- */}
        <section className="rounded-xl border border-slate-800 bg-card p-4">
          <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold">
            <Search size={15} className="text-bot" /> What was it at…
          </h2>
          <p className="mb-3 text-xs text-slate-500">
            The same question the chatbot answers. Answered from the minute record or stored
            history where available; otherwise the day is fetched from Groww on the spot and kept,
            so the next ask is instant.
          </p>
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Symbol">
              <input
                value={lookupSymbol}
                onChange={(e) => setLookupSymbol(e.target.value)}
                className={input + " w-40 uppercase"}
              />
            </Field>
            <Field label="Time (IST)">
              <input
                value={lookupTime}
                onChange={(e) => setLookupTime(e.target.value)}
                placeholder="11:00"
                className={input + " w-28"}
              />
            </Field>
            <button onClick={runLookup} disabled={busy} className={btnPrimary}>
              {busy ? <Loader2 size={14} className="animate-spin" /> : <Search size={14} />}
              {busy ? "Fetching…" : "Look up"}
            </button>
          </div>

          {lookup && (
            <div className="mt-4 rounded-lg border border-slate-800 bg-base/60 p-4 text-sm">
              {lookup.found ? (
                <div className="space-y-1">
                  <div className="text-lg font-semibold tabular-nums">
                    <StockCell symbol={lookup.symbol} name={lookup.name} /> — ₹{lookup.price?.toFixed(2)}
                  </div>
                  <div className="text-slate-400">
                    recorded at {lookup.recorded_at_ist} IST on {lookup.day}
                    {lookup.recorded_at_ist !== lookup.asked_for && (
                      <span className="ml-1 text-amber-400">
                        (asked for {lookup.asked_for} — nearest recorded minute shown)
                      </span>
                    )}
                  </div>
                  {lookup.origin && (
                    <div className="text-xs text-slate-500">
                      from{" "}
                      {lookup.origin === "live_minute_record"
                        ? "the live minute record"
                        : "stored broker history"}
                      {lookup.resolution_min ? ` · ${lookup.resolution_min}-minute resolution` : ""}
                      {lookup.fetched_now && (
                        <span className="ml-1 text-bot">· fetched from Groww just now and cached</span>
                      )}
                    </div>
                  )}
                  {lookup.pct_from_open != null && (
                    <div className="text-slate-400">
                      <Pct value={lookup.pct_from_open} /> from the session open of ₹
                      {lookup.open_price?.toFixed(2)}
                    </div>
                  )}
                </div>
              ) : (
                <div className="space-y-2">
                  <div className="flex items-start gap-2 text-amber-400">
                    <AlertTriangle size={15} className="mt-0.5 shrink-0" />
                    <span>{lookup.reason}</span>
                  </div>
                  {/* What IS available, so the next attempt can succeed. */}
                  {(lookup.live_points || lookup.history_bars) && (
                    <div className="pl-6 text-xs text-slate-500">
                      Available for {lookup.symbol} on {lookup.day}:
                      {lookup.live_points ? (
                        <span className="ml-1">
                          live minute record {lookup.live_first_ist}–{lookup.live_last_ist}
                        </span>
                      ) : null}
                      {lookup.history_bars ? (
                        <span className="ml-1">
                          {lookup.live_points ? "· " : ""}broker history {lookup.history_first_ist}–
                          {lookup.history_last_ist}
                        </span>
                      ) : null}
                    </div>
                  )}
                  {lookup.in_history_universe === false && lookup.in_live_universe === false && (
                    <div className="pl-6 text-xs text-slate-500">
                      Try a symbol from the tracked universe — the tables above list the ones with
                      prices.
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </section>

        {availableDays && (
          <p className="text-xs text-slate-500">
            Queryable: live minute record for{" "}
            {availableDays.live_minute_days?.length
              ? availableDays.live_minute_days.join(", ")
              : "no days yet"}
            {availableDays.history_range?.length === 2 &&
              ` · broker history ${availableDays.history_range[0]} to ${availableDays.history_range[1]} at 5-minute resolution`}
          </p>
        )}

        {/* ---- alerts ---- */}
        <section className="rounded-xl border border-slate-800 bg-card p-4">
          <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold">
            <Send size={15} className="text-bot" /> Fast-mover alerts
          </h2>
          <p className="mb-3 text-xs text-slate-500">
            A dry run shows exactly what would be sent without sending it. Each symbol alerts at most
            once per direction per day, so a stock hovering at the threshold cannot spam the channel.
          </p>
          <div className="flex flex-wrap gap-2">
            <button onClick={() => runAlertScan(true)} disabled={busy} className={btn}>
              Dry run
            </button>
            <button onClick={() => runAlertScan(false)} disabled={busy} className={btnPrimary}>
              <Send size={14} /> Send alerts
            </button>
          </div>

          {alerts && (
            <div className="mt-4 space-y-2 text-sm">
              <div className="text-slate-400">
                {alerts.candidates} fast mover{alerts.candidates === 1 ? "" : "s"} ·{" "}
                {alerts.alerted} to alert · {alerts.already_alerted_today} already alerted today
                {alerts.dry_run && <span className="ml-2 text-amber-400">DRY RUN — nothing sent</span>}
              </div>
              {alerts.results.map((r) => (
                <div key={r.symbol + r.direction} className="rounded-lg border border-slate-800 bg-base/60 p-3">
                  <pre className="whitespace-pre-wrap font-sans text-xs text-slate-300">{r.message}</pre>
                  <div className="mt-2 text-xs text-slate-500">
                    {typeof r.delivery === "string" ? (
                      r.delivery
                    ) : (
                      <DeliveryBadge delivery={r.delivery} />
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </main>
    </div>
  );
}

/* ---------- small presentational pieces ---------- */

const btn =
  "inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/60 px-3 py-1.5 text-sm hover:bg-slate-700/60 disabled:opacity-50";
const btnPrimary =
  "inline-flex items-center gap-1.5 rounded-lg bg-bot px-3 py-1.5 text-sm font-medium text-slate-900 hover:brightness-110 disabled:opacity-50";
const input =
  "rounded-lg border border-slate-700 bg-base px-2 py-1.5 text-sm outline-none focus:border-bot";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1">
      <span className="text-xs text-slate-500">{label}</span>
      {children}
    </label>
  );
}

function Stat({
  label,
  value,
  sub,
  tone,
}: {
  label: string;
  value: string;
  sub?: string;
  tone?: "good" | "warn";
}) {
  return (
    <div className="rounded-xl border border-slate-800 bg-card p-4">
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div
        className={clsx(
          "mt-1 text-lg font-semibold",
          tone === "good" && "text-profit",
          tone === "warn" && "text-amber-400",
        )}
      >
        {value}
      </div>
      {sub && <div className="mt-0.5 text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

function RangeSlider({
  label,
  value,
  min,
  max,
  step,
  onChange,
  format,
  hint,
}: {
  label: string;
  value: [number, number];
  min: number;
  max: number;
  step: number;
  onChange: (v: [number, number]) => void;
  format: (v: number) => string;
  hint?: string;
}) {
  // Two native range inputs rather than a drag library: they are keyboard
  // accessible for free. The handles are clamped so the low one can never pass
  // the high one, which would otherwise produce an empty range that reads as
  // "nothing matched" instead of "these bounds are inverted".
  const [lo, hi] = value;
  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between text-xs">
        <span className="font-medium text-slate-300">{label}</span>
        <span className="tabular-nums text-slate-400">
          {format(lo)} <span className="text-slate-600">to</span> {format(hi)}
        </span>
      </div>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={lo}
        onChange={(e) => onChange([Math.min(Number(e.target.value), hi), hi])}
        className="w-full accent-sky-500"
        aria-label={`${label} minimum`}
      />
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={hi}
        onChange={(e) => onChange([lo, Math.max(Number(e.target.value), lo)])}
        className="w-full accent-sky-500"
        aria-label={`${label} maximum`}
      />
      {hint && <p className="mt-0.5 text-[11px] text-slate-600">{hint}</p>}
    </div>
  );
}

/** The bots a stock is armed on, and a button that asks which bot to arm it on. */
function ArmCell({
  symbol,
  armedOn,
  arming,
  onArm,
}: {
  symbol: string;
  armedOn: string[];
  arming: boolean;
  onArm: () => void;
}) {
  return (
    <span className="inline-flex items-center justify-end gap-1.5">
      {armedOn.length ? (
        <span className="text-[11px] font-semibold text-profit" title={`${symbol} is armed on ${armedOn.join(", ")}`}>
          {armedOn.join(" · ")}
        </span>
      ) : null}
      <button
        type="button"
        disabled={arming}
        onClick={onArm}
        aria-label={`Arm ${symbol} on a bot`}
        title="Arm on a bot (asks which)"
        className="min-h-9 rounded-md px-2.5 text-xs font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10 disabled:opacity-50"
      >
        {arming ? "…" : "Arm"}
      </button>
    </span>
  );
}

function StockCell({ symbol, name }: { symbol: string; name?: string }) {
  // The symbol always shows — it is what the rest of the app (lookup, chat,
  // orders) keys on — with the company name in front when the instrument
  // master resolved one. An unresolved name silently falls back to the
  // symbol alone rather than showing an empty string before the bracket.
  return name ? (
    <>
      <span className="font-medium">{name}</span>{" "}
      <span className="text-slate-500">({symbol})</span>
    </>
  ) : (
    <span className="font-medium">{symbol}</span>
  );
}

function MoverTable({
  rows,
  total,
  requested,
  tracked,
  emptyText,
  fromLabel = "From open",
  openLabel = "Open",
  armed,
  arming,
  onArm,
}: {
  /** Stock → the SMA bots it is armed on. */
  armed: Map<string, string[]>;
  arming: string | null;
  onArm: (symbol: string) => void;
  fromLabel?: string;
  openLabel?: string;
  rows: MoverRow[];
  total: number;
  requested: number;
  tracked: number;
  emptyText: string;
}) {
  const [query, setQuery] = useState("");
  const found = useMemo(() => rows.filter((m) => matchesText(query, m.symbol, m.name)), [rows, query]);
  const { sorted: list, sort, onSort } = useSort<MoverRow, MoverKey>(found, (m, k) => {
    switch (k) {
      case "symbol":
        return m.symbol;
      case "pct":
        return m.pct_from_open;
      case "price":
        return m.last_price;
      case "high":
        return m.high_price;
      case "low":
        return m.low_price;
      case "open":
        return m.open_price;
      case "volume":
        return m.volume;
      case "at":
        return m.last_time_ist;
    }
  });
  // A short list can mean a quiet day or a small universe. Those call for
  // different responses, so say which it is rather than just showing fewer rows.
  const short = rows.length < requested;
  return (
    <div>
      <p className="mb-2 text-xs text-slate-500">
        showing {rows.length} of {total}
      </p>
      {short && rows.length > 0 && (
        <p className="mb-2 text-xs text-slate-500">
          {total < requested && tracked < requested * 2
            ? `Only ${tracked} symbols have prices for this day — use "Track full universe" for a wider list.`
            : `Only ${total} moved this way today.`}
        </p>
      )}
      {rows.length === 0 ? (
        <Empty>{emptyText}</Empty>
      ) : (
        <>
          <div className="mb-3 flex flex-wrap items-end gap-3">
            <TextFilter value={query} onChange={setQuery} />
            {query ? <span className="pb-2 text-xs text-slate-500">{list.length} of {rows.length} match</span> : null}
          </div>
          {list.length === 0 ? (
            <Empty>No stock here matches &quot;{query}&quot;.</Empty>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-xs uppercase text-slate-500">
                  <tr>
                    <Th>#</Th>
                    <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                    <SortTh label={fromLabel} k="pct" sort={sort} onSort={onSort} num />
                    <SortTh label="Price" k="price" sort={sort} onSort={onSort} num />
                    <SortTh label="High" k="high" sort={sort} onSort={onSort} num />
                    <SortTh label="Low" k="low" sort={sort} onSort={onSort} num />
                    <SortTh label={openLabel} k="open" sort={sort} onSort={onSort} num />
                    <SortTh label="Volume" k="volume" sort={sort} onSort={onSort} num />
                    <SortTh label="At" k="at" sort={sort} onSort={onSort} num text />
                    <Th right>Arm</Th>
                  </tr>
                </thead>
                <tbody>
                  {list.map((m, i) => (
                    <tr key={m.symbol} className="border-t border-slate-800/70">
                      <Td className="tabular-nums text-slate-500">{i + 1}</Td>
                      <Td>
                        <StockCell symbol={m.symbol} name={m.name} />
                      </Td>
                      <Td right>
                        <Pct value={m.pct_from_open} />
                      </Td>
                      <Td right className="tabular-nums">{m.last_price.toFixed(2)}</Td>
                      <Td right className="tabular-nums text-profit/80">{m.high_price.toFixed(2)}</Td>
                      <Td right className="tabular-nums text-loss/80">{m.low_price.toFixed(2)}</Td>
                      <Td right className="tabular-nums text-slate-400">{m.open_price.toFixed(2)}</Td>
                      <Td right className="tabular-nums">{vol(m.volume)}</Td>
                      <Td right className="text-slate-400">{m.last_time_ist}</Td>
                      <Td right>
                        <ArmCell symbol={m.symbol} armedOn={armed.get(m.symbol.toUpperCase()) ?? []} arming={arming === m.symbol} onArm={() => onArm(m.symbol)} />
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}

type MoverKey = "symbol" | "pct" | "price" | "high" | "low" | "open" | "volume" | "at";
type FastKey = "symbol" | "speed" | "window" | "pct" | "winVol" | "volume" | "price" | "at";

/** The fast-movers table: click a column to sort it, type to find a stock. */
function FastTable({
  rows,
  windowMin,
  peak,
  armed,
  arming,
  onArm,
}: {
  rows: FastMoverRow[];
  windowMin: number;
  peak: boolean;
  armed: Map<string, string[]>;
  arming: string | null;
  onArm: (symbol: string) => void;
}) {
  const [query, setQuery] = useState("");
  const found = useMemo(() => rows.filter((f) => matchesText(query, f.symbol, f.name)), [rows, query]);
  const { sorted: list, sort, onSort } = useSort<FastMoverRow, FastKey>(found, (f, k) => {
    switch (k) {
      case "symbol":
        return f.symbol;
      case "speed":
        return f.speed_pct_per_min;
      case "window":
        return f.window_move_pct;
      case "pct":
        return f.pct_from_open;
      case "winVol":
        return f.window_volume;
      case "volume":
        return f.volume;
      case "price":
        return f.last_price;
      case "at":
        return f.last_time_ist;
    }
  });
  return (
    <>
      <div className="mb-3 flex flex-wrap items-end gap-3">
        <TextFilter value={query} onChange={setQuery} />
        {query ? <span className="pb-2 text-xs text-slate-500">{list.length} of {rows.length} match</span> : null}
      </div>
      {list.length === 0 ? (
        <Empty>No stock here matches &quot;{query}&quot;.</Empty>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-xs uppercase text-slate-500">
              <tr>
                <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
                <SortTh label="Speed" k="speed" sort={sort} onSort={onSort} num />
                <SortTh label={peak ? "Best window" : `Last ${windowMin}m`} k="window" sort={sort} onSort={onSort} num />
                <SortTh label="From open" k="pct" sort={sort} onSort={onSort} num />
                <SortTh label={peak ? "Vol in window" : `Vol ${windowMin}m`} k="winVol" sort={sort} onSort={onSort} num />
                <SortTh label="Volume" k="volume" sort={sort} onSort={onSort} num />
                <SortTh label="Price" k="price" sort={sort} onSort={onSort} num />
                <SortTh label={peak ? "Peaked at" : "At"} k="at" sort={sort} onSort={onSort} num text />
                <Th right>Arm</Th>
              </tr>
            </thead>
            <tbody>
              {list.map((f) => (
                <tr key={f.symbol} className="border-t border-slate-800/70">
                  <Td>
                    <StockCell symbol={f.symbol} name={f.name} />
                  </Td>
                  <Td right>
                    <Pct value={f.speed_pct_per_min} suffix="%/min" digits={3} />
                  </Td>
                  <Td right>
                    <Pct value={f.window_move_pct} />
                  </Td>
                  <Td right>
                    <Pct value={f.pct_from_open} />
                  </Td>
                  <Td right className="tabular-nums">{vol(f.window_volume)}</Td>
                  <Td right className="tabular-nums text-slate-400">{vol(f.volume)}</Td>
                  <Td right className="tabular-nums">{f.last_price.toFixed(2)}</Td>
                  <Td right className="text-slate-400">{f.last_time_ist}</Td>
                  <Td right>
                    <ArmCell symbol={f.symbol} armedOn={armed.get(f.symbol.toUpperCase()) ?? []} arming={arming === f.symbol} onArm={() => onArm(f.symbol)} />
                  </Td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

/** Shares traded, short Indian style: 8,450 · 1.2 L · 3.4 Cr; "—" when not recorded. */
function vol(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  if (v >= 1e7) return `${(v / 1e7).toFixed(1)} Cr`;
  if (v >= 1e5) return `${(v / 1e5).toFixed(1)} L`;
  return Math.round(v).toLocaleString("en-IN");
}

function Pct({ value, suffix = "%", digits = 2 }: { value: number; suffix?: string; digits?: number }) {
  return (
    <span className={clsx("tabular-nums", value > 0 ? "text-profit" : value < 0 ? "text-loss" : "text-slate-400")}>
      {value > 0 ? "+" : ""}
      {value.toFixed(digits)}
      {suffix}
    </span>
  );
}

function DeliveryBadge({ delivery }: { delivery: any }) {
  if (!delivery) return <span>—</span>;
  const ok = delivery.delivery_confirmed;
  const accepted = delivery.ok;
  return (
    <span className={clsx(ok ? "text-profit" : accepted ? "text-amber-400" : "text-loss")}>
      {delivery.provider ?? "no provider"} · {delivery.classification ?? "—"}
      {accepted && !ok && " (accepted, delivery unconfirmed)"}
      {delivery.error && ` · ${delivery.error}`}
      {delivery.skipped_reason && ` · ${delivery.skipped_reason}`}
    </span>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <div className="rounded-lg border border-dashed border-slate-800 px-4 py-6 text-center text-sm text-slate-500">{children}</div>;
}

function Th({ children, right }: { children: React.ReactNode; right?: boolean }) {
  return <th className={clsx("pb-2 font-medium", right ? "text-right" : "text-left")}>{children}</th>;
}

function Td({
  children,
  right,
  className,
}: {
  children: React.ReactNode;
  right?: boolean;
  className?: string;
}) {
  return <td className={clsx("py-1.5", right && "text-right", className)}>{children}</td>;
}
