"use client";

import clsx from "clsx";
import { ArrowLeft, ChevronLeft, ChevronRight, Maximize2, Minimize2, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChartWallCell, StockPick, type WallPin } from "@/components/Terminal/ChartWallCell";
import { ThemeToggle } from "@/components/Terminal/Header";
import { BAR_MINUTES } from "@/components/Terminal/StrategyChart";
import { NewTag } from "@/components/ui/NewTag";
import { WALL_COUNTS, wallColumns, wallSlots } from "@/lib/chartWall";
import {
  DESKS,
  deskBot,
  initialDesk,
  replayBotOf,
  setDesk,
  setReplayRouting,
  smaApi,
  type ChartPayload,
  type Desk,
  type ReplayInfo,
  type SmaState,
  type TradeRow,
} from "@/lib/smaApi";

const KEY = "sma.chartwall.v1";
const DESK_NAMES: Record<Desk, string> = {
  live: "Bot 1",
  bot2: "Bot 2",
  bot3: "Bot 3",
  bot4: "Bot 4",
  bot5: "Bot 5",
  research: "Research",
  mcx: "MCX",
};
/** A stock the bot does not watch: Groww's history is asked this often. */
const OUTSIDE_EVERY_MS = 60_000;
const OUTSIDE_DAYS = 4;

type Saved = {
  count: number;
  /** The candle size of every chart (0 = each bot's own), and the ones changed on their own. */
  bar: number;
  bars: Record<string, number>;
  /** Per desk: the boxes whose stock was picked by hand. */
  picks: Record<string, Record<number, string>>;
};
const FRESH: Saved = { count: 4, bar: 0, bars: {}, picks: {} };

function readSaved(): Saved {
  try {
    const got = JSON.parse(localStorage.getItem(KEY) || "null") as Partial<Saved> | null;
    if (!got || typeof got !== "object") return FRESH;
    return {
      count: (WALL_COUNTS as readonly number[]).includes(Number(got.count)) ? Number(got.count) : FRESH.count,
      bar: Number(got.bar) || 0,
      bars: got.bars && typeof got.bars === "object" ? got.bars : {},
      picks: got.picks && typeof got.picks === "object" ? got.picks : {},
    };
  } catch {
    return FRESH;
  }
}

function istDay(back = 0): string {
  return new Date(Date.now() - back * 86_400_000).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
}

const replayOn = (info: ReplayInfo | null) => !!info && ["LOADING", "PLAYING", "PAUSED"].includes(info.status);
const CONTROL = "h-8 rounded-md border border-white/15 bg-black/30 px-2 text-xs font-semibold text-slate-100";
const BUTTON = "flex h-8 items-center gap-1 rounded-md px-2 text-xs text-slate-300 ring-1 ring-inset ring-white/10 hover:bg-white/5 disabled:opacity-40";

/**
 * Many stocks' charts on one screen: the terminal's own chart in every box (zoom, scroll, hover, candle size,
 * indicators, measure, full screen), as many boxes as picked in the menu.
 *
 * It follows a desk's stocks live, or that bot's backtest while one plays. `?date=` (with `&run=`) shows a past day in
 * every box; `&symbols=A,B` says which stocks. Read-only: nothing is ordered, armed or closed from here.
 */
export default function ChartWallPage() {
  const [ready, setReady] = useState(false);
  const [desk, setDeskName] = useState<Desk>("live");
  const [saved, setSaved] = useState<Saved>(FRESH);
  const [asked, setAsked] = useState<string[]>([]);
  const [day, setDay] = useState("");
  const [runId, setRunId] = useState<number | null>(null);
  const [runCandles, setRunCandles] = useState<{ all: number; own: Record<string, number> } | null>(null);
  const [page, setPage] = useState(0);
  const [width, setWidth] = useState(1440);
  const [isFull, setIsFull] = useState(false);
  const [state, setState] = useState<SmaState | null>(null);
  const [charts, setCharts] = useState<Record<string, ChartPayload>>({});
  const [outside, setOutside] = useState<Record<string, boolean>>({});
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [trades, setTrades] = useState<TradeRow[]>([]);
  const [replay, setReplay] = useState<ReplayInfo | null>(null);
  const [follow, setFollow] = useState(true);
  const [note, setNote] = useState<string | null>(null);

  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    const first = initialDesk();
    setDesk(first);
    setDeskName(first);
    setSaved(readSaved());
    setAsked(
      (q.get("symbols") ?? "")
        .toUpperCase()
        .split(",")
        .map((s) => s.replace(/[^A-Z0-9&_-]/g, ""))
        .filter(Boolean)
    );
    const date = q.get("date") ?? "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(date)) {
      setDay(date);
      if (/^\d+$/.test(q.get("run") ?? "")) setRunId(Number(q.get("run")));
    }
    setReady(true);
    const size = () => setWidth(window.innerWidth);
    const full = () => setIsFull(Boolean(document.fullscreenElement));
    size();
    window.addEventListener("resize", size);
    document.addEventListener("fullscreenchange", full);
    return () => {
      window.removeEventListener("resize", size);
      document.removeEventListener("fullscreenchange", full);
      setReplayRouting(false);
    };
  }, []);

  const save = useCallback((change: (old: Saved) => Saved) => {
    setSaved((old) => {
      const next = change(old);
      try {
        localStorage.setItem(KEY, JSON.stringify(next));
      } catch {
        /* private window: this page only */
      }
      return next;
    });
  }, []);

  // Which stocks fill the boxes: the ones in the address, the backtest's, else the desk's held, then armed ones.
  const following = !day && follow && replayOn(replay);
  const stocks = useMemo(() => {
    const up = (list: string[]) => Array.from(new Set(list.map((s) => s.toUpperCase()))).filter(Boolean);
    if (following && replay?.symbols?.length) return up(replay.symbols);
    const books = state?.books ?? [];
    const held = books.filter((b) => b.direction !== "FLAT").map((b) => b.symbol);
    const mine = up([...held, ...(state?.trade_symbols ?? []), ...books.map((b) => b.symbol)]);
    return asked.length ? up([...asked, ...(day ? [] : mine)]) : mine;
  }, [state?.books, state?.trade_symbols, replay?.symbols, following, asked, day]);
  // Held stocks come first when the page opens; a trade opening later must not move the boxes around.
  const order = useRef<{ key: string; list: string[] }>({ key: "", list: [] });
  const orderKey = `${desk}|${following}|${day}|${asked.join()}`;
  const ordered = useMemo(() => {
    const before = order.current.key === orderKey ? order.current.list : [];
    const list = [...before.filter((s) => stocks.includes(s)), ...stocks.filter((s) => !before.includes(s))];
    order.current = { key: orderKey, list };
    return list;
  }, [stocks, orderKey]);
  // A backtest or a past day has its own stocks, so boxes picked by hand are kept apart.
  const pickKey = day || following ? `${desk}.past` : desk;
  const picks = useMemo(() => saved.picks[pickKey] ?? {}, [saved.picks, pickKey]);
  const slots = useMemo(() => wallSlots(ordered, picks, saved.count), [ordered, picks, saved.count]);
  const pages = Math.max(1, slots.length / saved.count);
  const at = Math.min(page, pages - 1);
  const shown = useMemo(() => slots.slice(at * saved.count, (at + 1) * saved.count), [slots, at, saved.count]);

  // ---- the data: the desk's state every 2 s, and the charts on screen in turn, two at a time ----
  const wanted = useRef<string[]>([]);
  wanted.current = Array.from(new Set(shown.filter((s): s is string => Boolean(s))));
  const needs = useRef<Record<string, { count: number; interval: number | null }>>({});
  const readAt = useRef<Record<string, number>>({});
  const outsideRef = useRef<Record<string, boolean>>({});
  const native = useRef<Record<string, number>>({});
  const stateRef = useRef<SmaState | null>(null);
  const epoch = useRef(0);
  const dayRef = useRef(day);
  dayRef.current = day;
  const followRef = useRef(follow);
  followRef.current = follow;
  const routed = useRef(false);

  const clear = useCallback(() => {
    epoch.current += 1;
    readAt.current = {};
    outsideRef.current = {};
    native.current = {};
    stateRef.current = null;
    setCharts({});
    setOutside({});
    setProblems({});
    setState(null);
  }, []);

  const readChart = useCallback(async (symbol: string, turn: number) => {
    readAt.current[symbol] = Date.now();
    const need = needs.current[symbol] ?? { count: 400, interval: null };
    if (!outsideRef.current[symbol]) {
      const got = await smaApi.chart(need.count, symbol, need.interval);
      if (turn !== epoch.current) return;
      if (need.interval == null && got.candle_minutes) native.current[symbol] = Number(got.candle_minutes);
      if (got.candles.length || routed.current) {
        // A backtest answers without candles for a moment on a new day: the last chart stays.
        setCharts((old) => (got.candles.length || !old[symbol] ? { ...old, [symbol]: got } : old));
        return;
      }
      outsideRef.current[symbol] = true;
      setOutside((old) => ({ ...old, [symbol]: true }));
    }
    const size = need.interval ?? native.current[symbol] ?? stateRef.current?.candle_minutes ?? 1;
    const got = await smaApi.history(symbol, `${istDay(OUTSIDE_DAYS)}T09:15`, `${istDay()}T${stateRef.current?.desk === "mcx" ? "23:59" : "15:30"}`, size);
    if (turn !== epoch.current) return;
    setCharts((old) => ({ ...old, [symbol]: { ...got, candle_minutes: size } }));
  }, []);

  useEffect(() => {
    if (!ready) return;
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    let n = 0;
    let stateAt = 0;
    const pass = async () => {
      if (document.hidden || dayRef.current) return;
      if (Date.now() - stateAt >= 1900) {
        stateAt = Date.now();
        if (replayBotOf() != null) {
          try {
            const info = await smaApi.replayInfo();
            if (stop) return;
            setReplay(info);
            const on = followRef.current && replayOn(info);
            if (on !== routed.current) {
              routed.current = on;
              setReplayRouting(on);
              clear();
            }
          } catch {
            /* the backtest's status is optional here */
          }
        }
        const turn = epoch.current;
        try {
          const next = await smaApi.state();
          if (stop || turn !== epoch.current) return;
          stateRef.current = next;
          setState(next);
          setNote(null);
        } catch (err: unknown) {
          if (!stop) setNote(routed.current ? "The backtest is loading its candles…" : err instanceof Error ? err.message : "The desk did not answer.");
        }
        if (n % 5 === 0) smaApi.trades().then((rows) => !stop && setTrades(rows)).catch(() => undefined);
        n += 1;
      }
      const turn = epoch.current;
      const names = wanted.current;
      const every = Math.max(2000, names.length * 500);
      const due = names
        .filter((s) => Date.now() - (readAt.current[s] ?? 0) >= (outsideRef.current[s] ? OUTSIDE_EVERY_MS : every))
        .sort((a, b) => (readAt.current[a] ?? 0) - (readAt.current[b] ?? 0));
      const worker = async () => {
        while (due.length && !stop && turn === epoch.current) {
          const symbol = due.shift() as string;
          try {
            await readChart(symbol, turn);
          } catch (err: unknown) {
            // Its last chart stays, and it is asked again in turn; a box that never got one says why.
            const why = err instanceof Error ? err.message : "The candles did not load.";
            if (!stop && turn === epoch.current && !routed.current) setProblems((old) => (old[symbol] === why ? old : { ...old, [symbol]: why }));
          }
        }
      };
      await Promise.all([worker(), worker()]);
    };
    const loop = async () => {
      await pass();
      if (!stop) timer = setTimeout(loop, 400);
    };
    loop();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [ready, clear, readChart]);

  // A past day: every box loads that day by itself; the trades of the run are read once, and the desk's stocks once.
  useEffect(() => {
    if (!ready || !day) return;
    let stop = false;
    routed.current = false;
    setReplayRouting(false);
    clear();
    smaApi.state().then((s) => !stop && setState(s)).catch(() => undefined);
    if (runId != null) {
      smaApi.tradeBook("REPLAY", runId).then((b) => !stop && setTrades(b.rows)).catch(() => undefined);
      smaApi
        .replayRun(runId)
        .then((run) => {
          if (stop) return;
          const s = run.settings as Record<string, unknown>;
          const per = (s.stock_settings && typeof s.stock_settings === "object" ? s.stock_settings : {}) as Record<string, { candle_minutes?: number } | undefined>;
          const own: Record<string, number> = {};
          for (const [name, v] of Object.entries(per)) if (Number(v?.candle_minutes) > 0) own[name] = Number(v?.candle_minutes);
          setRunCandles({ all: Number(s.candle_minutes) || 1, own });
          if (Array.isArray(run.symbols)) setAsked((old) => (old.length ? old : run.symbols));
        })
        .catch(() => undefined);
    } else smaApi.trades().then((rows) => !stop && setTrades(rows)).catch(() => undefined);
    return () => {
      stop = true;
    };
  }, [ready, day, runId, clear]);

  const pickDesk = (next: Desk) => {
    setDesk(next);
    routed.current = false;
    setReplayRouting(false);
    clear();
    setReplay(null);
    setTrades([]);
    setAsked([]);
    setRunId(null);
    setRunCandles(null);
    setPage(0);
    setDeskName(next);
    window.history.replaceState(null, "", `${window.location.pathname}?desk=${next}`);
  };
  const pickDay = (next: string) => {
    setRunId(null);
    setRunCandles(null);
    setDay(next);
    clear();
  };

  const onPick = useCallback(
    (slot: number, symbol: string | null) =>
      save((old) => {
        const mine: Record<number, string> = { ...(old.picks[pickKey] ?? {}) };
        // A stock sits in one box: taking it from another hand-picked box frees that one.
        for (const [k, v] of Object.entries(mine)) if (v === symbol) delete mine[Number(k)];
        if (symbol) mine[slot] = symbol;
        else delete mine[slot];
        return { ...old, picks: { ...old.picks, [pickKey]: mine } };
      }),
    [save, pickKey]
  );
  const onBar = useCallback((symbol: string, minutes: number) => save((old) => ({ ...old, bars: { ...old.bars, [symbol]: minutes } })), [save]);
  const onLiveBars = useCallback((symbol: string, count: number, interval: number | null) => {
    const old = needs.current[symbol];
    needs.current[symbol] = { count, interval };
    if (old && (old.interval !== interval || old.count < count)) readAt.current[symbol] = 0;
  }, []);

  const mode = following ? "REPLAY" : (state?.mode ?? "PAPER").toUpperCase();
  const deskTrades = useMemo(() => {
    const bot = deskBot(desk);
    return trades.filter((t) => {
      const own = (t.mode ?? "PAPER").toUpperCase();
      if (day && runId != null) return own === "REPLAY" && t.run_id === runId;
      if (following) return own === "REPLAY" && (replay?.run_id == null || t.run_id === replay.run_id);
      if (desk === "research") return own === "RESEARCH";
      if (desk === "mcx") return own === "MCX";
      return own === mode && (t.bot ?? 1) === bot;
    });
  }, [trades, day, runId, following, replay?.run_id, desk, mode]);
  const pins = useMemo(() => {
    const out: Record<string, WallPin> = {};
    if (day) for (const s of slots) if (s) out[s] = { seq: Number(day.replaceAll("-", "")) * 10 + 1, date: day, runId, symbol: s };
    return out;
  }, [day, runId, slots]);

  const cols = wallColumns(saved.count, width);
  const rows = Math.ceil(saved.count / cols);
  const handPicked = Object.keys(picks).length > 0;
  const clock = replay?.clock
    ? new Date(replay.clock).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })
    : null;

  return (
    <div className="terminal-dark flex h-[100dvh] w-full min-w-0 flex-col overflow-hidden bg-[#131722] text-slate-200">
      <header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-white/10 px-2 py-1.5">
        <h1 className="sr-only">All charts on one screen</h1>
        <a href={desk === "live" ? "/terminal/" : `/terminal/?desk=${desk}`} className={BUTTON}>
          <ArrowLeft size={14} aria-hidden /> Terminal
        </a>
        <select aria-label="Whose stocks" title="Whose stocks" value={desk} onChange={(e) => pickDesk(e.target.value as Desk)} className={CONTROL}>
          {DESKS.map((d) => (
            <option key={d} value={d}>
              {DESK_NAMES[d]}
            </option>
          ))}
        </select>
        <label className="flex items-center gap-1.5 text-xs text-slate-300">
          Show
          <select
            aria-label="Show this many charts"
            value={saved.count}
            onChange={(e) => {
              const next = Number(e.target.value);
              setPage(Math.floor((at * saved.count) / next));
              save((old) => ({ ...old, count: next }));
            }}
            className={CONTROL}
          >
            {WALL_COUNTS.map((c) => (
              <option key={c} value={c}>
                {c} {c === 1 ? "chart" : "charts"}
              </option>
            ))}
          </select>
        </label>
        <NewTag id="chart-wall" />
        <label className="flex items-center gap-1.5 text-xs text-slate-300">
          Candles
          <select
            aria-label="Candle size of every chart"
            title="Sets every chart's candle size. Each chart can still have its own."
            value={saved.bar}
            onChange={(e) => save((old) => ({ ...old, bar: Number(e.target.value), bars: {} }))}
            className={CONTROL}
          >
            <option value={0}>Bot&apos;s own</option>
            {BAR_MINUTES.map((m) => (
              <option key={m} value={m}>
                {m < 60 ? `${m} min` : `${m / 60} hour${m > 60 ? "s" : ""}`}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-xs text-slate-300">
          Day
          <input
            type="date"
            aria-label="Past day (empty = live)"
            title="A past day in every chart. Empty = live."
            max={istDay()}
            value={day}
            onChange={(e) => pickDay(e.target.value)}
            className={CONTROL}
          />
        </label>
        {day ? (
          <button type="button" onClick={() => pickDay("")} className={BUTTON}>
            Back to live
          </button>
        ) : null}
        {pages > 1 ? (
          <span className="flex items-center gap-1 text-xs text-slate-300">
            <button type="button" aria-label="Previous stocks" disabled={at === 0} onClick={() => setPage(at - 1)} className={BUTTON}>
              <ChevronLeft size={14} aria-hidden />
            </button>
            <span className="whitespace-nowrap">
              Page {at + 1} of {pages}
            </span>
            <button type="button" aria-label="Next stocks" disabled={at >= pages - 1} onClick={() => setPage(at + 1)} className={BUTTON}>
              <ChevronRight size={14} aria-hidden />
            </button>
          </span>
        ) : null}
        {handPicked ? (
          <button
            type="button"
            onClick={() => save((old) => ({ ...old, picks: { ...old.picks, [pickKey]: {} } }))}
            title="Forget the stocks picked by hand and show the desk's own stocks in order"
            className={BUTTON}
          >
            <RotateCcw size={13} aria-hidden /> Reset stocks
          </button>
        ) : null}
        <span
          className={clsx(
            "rounded px-2 py-1 text-xs font-semibold ring-1 ring-inset",
            following || day ? "text-violet-200 ring-violet-400/35" : mode === "LIVE" ? "text-rose-200 ring-rose-400/40" : "text-slate-300 ring-white/15"
          )}
        >
          {day ? `${day}${runId != null ? ` · run ${runId}` : ""}` : following ? `Backtest${clock ? ` · ${clock}` : ""}` : mode}
        </span>
        {!day && replayOn(replay) ? (
          <button type="button" aria-pressed={follow} onClick={() => setFollow((on) => !on)} className={BUTTON}>
            {follow ? "Show live instead" : "Follow the backtest"}
          </button>
        ) : null}
        <span className="ml-auto flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              if (document.fullscreenElement) document.exitFullscreen().catch(() => undefined);
              else document.documentElement.requestFullscreen?.().catch(() => undefined);
            }}
            className={BUTTON}
          >
            {isFull ? <Minimize2 size={14} aria-hidden /> : <Maximize2 size={14} aria-hidden />}
            {isFull ? "Exit full screen" : "Full screen"}
          </button>
          <ThemeToggle />
        </span>
      </header>
      {note ? (
        <p role="status" className="shrink-0 bg-amber-500/10 px-3 py-1 text-xs text-amber-100">
          {note}
        </p>
      ) : null}
      <main
        className="grid min-h-0 flex-1 gap-1 overflow-y-auto p-1"
        style={{
          gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`,
          gridTemplateRows: `repeat(${rows}, minmax(${cols === 1 && rows > 1 ? "55dvh" : "190px"}, 1fr))`,
        }}
      >
        {!ready
          ? null
          : shown.map((symbol, i) => {
              const slot = at * saved.count + i;
              return (
                <div key={slot} className="min-h-0 min-w-0">
                  {symbol ? (
                    <ChartWallCell
                      key={`${desk}|${following}|${day}|${saved.count}|${symbol}`}
                      slot={slot}
                      symbol={symbol}
                      stocks={ordered}
                      canType={desk !== "mcx" && !following}
                      chart={charts[symbol] ?? null}
                      state={state}
                      trades={deskTrades}
                      pin={pins[symbol] ?? null}
                      botCandle={day ? runCandles?.own[symbol] ?? runCandles?.all ?? state?.candle_minutes ?? null : native.current[symbol] ?? null}
                      bar={saved.bars[symbol] ?? saved.bar}
                      live={!day && !following}
                      outside={Boolean(outside[symbol])}
                      problem={problems[symbol] ?? null}
                      onPick={onPick}
                      onBar={onBar}
                      onLiveBars={onLiveBars}
                    />
                  ) : (
                    <div className="flex h-full flex-col items-center justify-center gap-2 rounded border border-dashed border-white/10 text-center text-xs text-slate-400">
                      <span>{ordered.length ? "No more stocks on this list" : "This desk has no stocks yet"}</span>
                      <StockPick symbol={null} stocks={ordered} canType={desk !== "mcx" && !following} slot={slot} onPick={(s) => onPick(slot, s)} />
                    </div>
                  )}
                </div>
              );
            })}
      </main>
    </div>
  );
}
