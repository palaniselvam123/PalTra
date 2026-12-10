"use client";

import { StopScan } from "@/components/Scalp/StopScan";
import { ActiveTrendTest } from "@/components/Scalp/ActiveTrendTest";
import { ActivePickBacktest } from "@/components/Scalp/ActivePickBacktest";
import { SavedScanBacktest } from "@/components/Scalp/SavedScanBacktest";
import { Explain } from "@/components/ui/Explain";
import { BestNow } from "@/components/Scalp/BestNow";
import { PressureTestView } from "@/components/Scalp/PressureTest";
import { ScanTradeTestView } from "@/components/Scalp/ScanTradeTest";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import clsx from "clsx";
import { Activity, ArrowDown, ArrowUp, ChevronLeft, ChevronRight, Download, Eye, FlaskConical, Flame, History, PlayCircle, Loader2, RefreshCw, Target } from "lucide-react";
import { ActiveAcrossDays } from "@/components/Scalp/ActiveAcrossDays";
import { api, usableShare, type ActiveHistoryResponse, type ActiveMissed, type ActiveSort, type ActiveStock, type ActiveStocksResponse, type DeliveryRow } from "@/lib/api";
import { saveFile } from "@/lib/chartTable";
import { FilterRow, NumberFilter, SelectFilter, TextFilter, matchesText } from "@/components/ui/tableTools";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { Pager, usePaged } from "@/components/ui/pagination";
import { ColumnHint, inOrder, useColumnOrder } from "@/components/ui/columnOrder";
import { DeliveryCells, DeliveryHead, DeliveryNote, useDelivery } from "./delivery";
import type { OnScanStatus } from "@/components/Scalp/scanStatus";
import { GrowwLink } from "@/components/ui/growwLink";
import { TickBar, TickCell, TickHead, useTicks } from "@/components/Scalp/TickArm";
import { smaApi, type ChopScanRow, type CrossScanMinutes, type FirstCandleRow, type ScanCheckRow, type ScanRunDetail } from "@/lib/smaApi";
import { GuideBar } from "./GuideBar";
import { NewCountChip, NewTag } from "@/components/ui/NewTag";
import { FIRST_PICKS, FirstCandleCells, FirstCandleControls, FirstCandleHead, firstPasses, type FirstPick } from "./FirstCandles";
import { qtyShort } from "@/lib/qtyShort";

const POLL_MS = 30_000;
const SORT_LABEL: Record<ActiveSort, string> = {
  value: "Money traded",
  rvol: "Volume vs usual",
  change: "Biggest move",
  pressure: "Buyer/seller imbalance (waiting)",
  flow: "Buyer/seller imbalance (executed)",
  speed: "Fastest move now (speed)",
  vwap: "Furthest from average price",
};
/** The same ranking as the server's SORTS (active_stocks.py), for a saved scan. */
const RANK_KEY: Record<ActiveSort, (r: ActiveStock) => number> = {
  value: (r) => r.value_cr,
  rvol: (r) => r.rvol ?? 0,
  change: (r) => Math.abs(r.change_pct ?? 0),
  pressure: (r) => Math.abs((r.buy_share ?? 0.5) - 0.5),
  flow: (r) => Math.abs((r.flow_buy ?? 50) - 50),
  speed: (r) => Math.abs(r.speed_pct_min ?? 0),
  vwap: (r) => Math.abs(r.vwap_dist_pct ?? 0),
};
type ColKey = "symbol" | "ltp" | "change" | "speed" | "value" | "rvol" | "buy" | "flow" | "vwap" | "bias";
type Col = "rank" | ColKey | "actions";
const COLUMNS: readonly Col[] = ["rank", "symbol", "ltp", "change", "speed", "value", "rvol", "buy", "flow", "vwap", "bias", "actions"];
/** Waiting orders vs executed volume: do they point the same way? (the Most active "Waiting vs executed" filter) */
type AgreePick = "ALL" | "AGREE" | "DISAGREE";
function leanOf(pct: number | null | undefined): -1 | 0 | 1 {
  if (pct == null) return 0;
  return pct > 50 ? 1 : pct < 50 ? -1 : 0;
}
function agreePasses(pick: AgreePick, r: ActiveStock): boolean {
  if (pick === "ALL") return true;
  const wait = leanOf(r.buy_share == null ? null : r.buy_share * 100);
  const done = leanOf(r.flow_buy);
  if (!wait || !done) return false;
  return pick === "AGREE" ? wait === done : wait !== done;
}
/** How many stocks the table shows after ranking (kept per browser); "All" = every stock the scan read. */
const TOP_CHOICES = [40, 100, 250] as const;
const TOP_KEY = "scalp.active.top";
function savedTop(): number {
  try {
    const n = Number(window.localStorage.getItem(TOP_KEY));
    return (TOP_CHOICES as readonly number[]).includes(n) ? n : 40;
  } catch {
    return 40;
  }
}

const clockIst = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" });

const CSV_HEAD = ["Rank", "Stock", "LTP", "Day %", "Speed %/min", "Traded Rs cr", "Vol vs usual", "Buyers %", "Buy qty", "Sell qty", "Executed buy %", "Executed window", "Executed buy % day", "vs avg %", "Avg price", "Bias"];
const num = (v: number | null | undefined, d = 2) => (v == null ? "" : v.toFixed(d));
function activeCsv(rows: ActiveStock[]): string {
  const lines = rows.map((r, i) =>
    [
      i + 1,
      r.symbol,
      num(r.ltp),
      num(r.change_pct),
      num(r.speed_pct_min, 3),
      num(r.value_cr, 1),
      num(r.rvol),
      r.buy_share == null ? "" : Math.round(r.buy_share * 100),
      r.buy_qty ?? "",
      r.sell_qty ?? "",
      num(r.flow_buy, 1),
      r.flow_from && r.flow_to ? `${r.flow_from}-${r.flow_to}` : "",
      num(r.flow_day_buy, 1),
      num(r.vwap_dist_pct),
      num(r.avg_price),
      r.bias === "NONE" ? "" : r.bias,
    ].join(",")
  );
  return [CSV_HEAD.join(","), ...lines].join("\n");
}

/** Trend quality filter on the stocks read (Read trend quality). */
type TrendPick = "ALL" | "STRONG" | "TRENDING" | "NOT_CHOPPY";
const TREND_PICKS: { value: TrendPick; label: string }[] = [
  { value: "ALL", label: "Any" },
  { value: "STRONG", label: "Strong trend" },
  { value: "TRENDING", label: "Trending" },
  { value: "NOT_CHOPPY", label: "Not choppy" },
];
const TQ_SIZES: CrossScanMinutes[] = [1, 3, 5, 15, 30, 60];
const TQ_MAX = 200;
const sleep = (ms: number) => new Promise((done) => setTimeout(done, ms));

function trendPasses(pick: TrendPick, row: ChopScanRow | undefined): boolean {
  if (pick === "ALL") return true;
  if (!row) return false;
  if (pick === "STRONG") return !!row.trend;
  if (pick === "TRENDING") return row.score === "TRENDING";
  return row.score !== "CHOPPY";
}

type Props = {
  /** Stocks already on the desk feed (shown in the monitor below). */
  watching: Set<string>;
  /** Stock → the SMA desks it is armed on. */
  armed: Map<string, string[]>;
  arming: string | null;
  onArm: (symbol: string) => void;
  /** Called after a stock is added to the desk feed, so the monitor reloads. */
  onWatched: () => void;
  /** Scans are paused from the top of the Scalp page. */
  paused?: boolean;
  /** Tells the page's tab bar when this scan last ran. */
  onStatus?: OnScanStatus;
  /** Arm the ticked stocks on one bot at once (the other Scalp tables' Arm ticked). */
  onArmMany?: (symbols: string[]) => void;
};

const pct = (v: number | null, digits = 2) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}%`);

/** The F&O stocks ranked by where traders are: money traded, volume against
 * usual, and buy vs sell quantity waiting. From Groww quotes; no orders. */
export function MostActive({ watching, armed, arming, onArm, onWatched, paused = false, onStatus, onArmMany }: Props) {
  const ticks = useTicks();
  const [priceMin, setPriceMin] = useState(0);
  const [priceMax, setPriceMax] = useState(0);
  const [minRvol, setMinRvol] = useState(0);
  // Trend quality of the stocks on screen (the Trend quality scan, run on just these stocks).
  const [tqMinutes, setTqMinutes] = useState<CrossScanMinutes>(5);
  const [tq, setTq] = useState<Map<string, ChopScanRow>>(new Map());
  const [tqBusy, setTqBusy] = useState(false);
  // "Clear trend columns" keeps them away until Read trend quality is pressed.
  const [tqHidden, setTqHidden] = useState(false);
  const [tqNote, setTqNote] = useState<string | null>(null);
  const [trendPick, setTrendPick] = useState<TrendPick>("ALL");
  const [fc, setFc] = useState<Map<string, FirstCandleRow>>(new Map());
  const [fcN, setFcN] = useState(3);
  const [fcLast, setFcLast] = useState(0);
  const [fcPick, setFcPick] = useState<FirstPick>("ALL");
  // A saved scan's accuracy check (the same check as the History tab's).
  const [detail, setDetail] = useState<ScanRunDetail | null>(null);
  const [checkNote, setCheckNote] = useState<string | null>(null);
  const cols = useColumnOrder<Col>("scalp.cols.active", COLUMNS);
  const [data, setData] = useState<ActiveStocksResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sort, setSort] = useState<ActiveSort>("value");
  const [top, setTopState] = useState<number>(40);
  useEffect(() => setTopState(savedTop()), []);
  const setTop = (n: number) => {
    setTopState(n);
    try {
      window.localStorage.setItem(TOP_KEY, String(n));
    } catch {
      /* per-browser convenience only */
    }
  };
  const [bias, setBias] = useState<"ALL" | "LONG" | "SHORT">("ALL");
  const [minValue, setMinValue] = useState(0);
  const [query, setQuery] = useState("");
  const [minSpeed, setMinSpeed] = useState(0);
  const [minFlow, setMinFlow] = useState(0);
  const [agree, setAgree] = useState<AgreePick>("ALL");
  const [scanning, setScanning] = useState(false);
  const [adding, setAdding] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  // History: any saved scan (kept on the server for about 90 days), shown in the same table.
  const [view, setView] = useState<"live" | "history" | "test" | "trade" | "pressure" | "backtest">("live");
  // A link straight to one view (/scalp/?view=pressure#active, from What's new) opens it.
  useEffect(() => {
    const asked = new URLSearchParams(window.location.search).get("view");
    if (asked === "history" || asked === "test" || asked === "trade" || asked === "pressure" || asked === "backtest") setView(asked);
  }, []);
  const [hist, setHist] = useState<ActiveHistoryResponse | null>(null);
  const [histDay, setHistDay] = useState("");
  const [runId, setRunId] = useState<number | null>(null);
  const [saved, setSaved] = useState<{
    id: number;
    as_of: string;
    total: number | null;
    failed: number | null;
    missed: ActiveMissed[] | null;
    rows: ActiveStock[];
  } | null>(null);
  const [histBusy, setHistBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const next = await api.scalpActive({
        sort,
        top,
        min_value_cr: minValue,
        ...(bias === "ALL" ? {} : { bias }),
      });
      setData(next);
      setError(null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not load the most active stocks");
    }
  }, [sort, bias, minValue, top]);

  useEffect(() => {
    load();
    const id = setInterval(load, POLL_MS);
    return () => clearInterval(id);
  }, [load]);

  // The saved days and that day's scans; the latest scan of the day opens first.
  useEffect(() => {
    if (view !== "history") return;
    let live = true;
    setHistBusy(true);
    api
      .scalpActiveHistory(histDay || undefined)
      .then((h) => {
        if (!live) return;
        setHist(h);
        setError(null);
        if (!histDay && h.day) setHistDay(h.day);
        setRunId((cur) => (cur != null && h.runs.some((r) => r.id === cur) ? cur : h.runs.length ? h.runs[h.runs.length - 1].id : null));
      })
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "Could not load the saved scans"))
      .finally(() => live && setHistBusy(false));
    return () => {
      live = false;
    };
  }, [view, histDay]);

  useEffect(() => {
    if (view !== "history" || runId == null) {
      setSaved(null);
      return;
    }
    let live = true;
    api
      .scalpActiveHistoryRun(runId)
      .then(
        (r) =>
          live && setSaved({ id: r.id, as_of: r.as_of, total: r.total, failed: r.failed, missed: r.meta?.missed ?? null, rows: r.rows.map((row) => ({ ...row, buy_share: usableShare(row.buy_share) })) })
      )
      .catch((e: unknown) => live && setError(e instanceof Error ? e.message : "Could not load that scan"));
    return () => {
      live = false;
    };
  }, [view, runId]);

  // The saved scan's accuracy check, and whether its day can be checked yet.
  const loadDetail = useCallback(async (id: number) => {
    try {
      setDetail(await smaApi.scanHistoryRun(id));
    } catch {
      setDetail(null);
    }
  }, []);
  useEffect(() => {
    setDetail(null);
    setCheckNote(null);
    if (view === "history" && saved?.id != null) void loadDetail(saved.id);
  }, [view, saved?.id, loadDetail]);
  const checking = !!detail?.checking.running && detail.checking.run_id === detail.id;
  useEffect(() => {
    if (!checking || !detail) return;
    const id = setTimeout(() => void loadDetail(detail.id), 4_000);
    return () => clearTimeout(id);
  }, [checking, detail, loadDetail]);
  const startCheck = async () => {
    if (!saved) return;
    setCheckNote(null);
    try {
      await smaApi.scanHistoryCheck(saved.id);
      setCheckNote("Checking — each stock's candles for that day are downloaded again; this takes a few minutes.");
      void loadDetail(saved.id);
    } catch (e: unknown) {
      setCheckNote(e instanceof Error ? e.message : "Could not start the check");
    }
  };
  const checkBy = useMemo(
    () => (detail?.check ? new Map(detail.check.rows.map((c) => [c.symbol, c])) : null),
    [detail?.check]
  );

  const runs = hist?.runs ?? [];
  const runAt = runs.findIndex((r) => r.id === runId);
  // A saved scan is filtered and ranked here the way the server ranks the live one.
  const source = useMemo(() => {
    if (view === "live") return data?.rows ?? [];
    const kept = (saved?.rows ?? []).filter((r) => r.value_cr >= minValue && (bias === "ALL" || r.bias === bias));
    return [...kept].sort((a, b) => RANK_KEY[sort](b) - RANK_KEY[sort](a)).slice(0, top);
  }, [view, data?.rows, saved, minValue, bias, sort, top]);

  // While a scan runs, check back sooner.
  useEffect(() => {
    if (!data?.running) return;
    const id = setTimeout(load, 5_000);
    return () => clearTimeout(id);
  }, [data, load]);

  const scanNow = async () => {
    setScanning(true);
    setNote(null);
    try {
      await api.scalpActiveScan();
      setNote("Scanning about 200 F&O stocks — this takes under a minute.");
      setTimeout(load, 3_000);
    } catch (e: unknown) {
      setNote(e instanceof Error ? e.message : "Could not start a scan");
    } finally {
      setScanning(false);
    }
  };

  const auto = data?.auto;
  const [autoBusy, setAutoBusy] = useState(false);
  const saveAuto = async (change: { on?: boolean; every_min?: number; flow_on?: boolean; flow_minutes?: number; flow_top?: number }) => {
    setAutoBusy(true);
    setNote(null);
    try {
      const next = await api.scalpActiveAuto(change);
      setData((d) => (d ? { ...d, auto: next } : d));
    } catch (e: unknown) {
      setNote(e instanceof Error ? e.message : "Could not change the auto scan");
    } finally {
      setAutoBusy(false);
    }
  };
  const every = auto?.every_min ?? 5;

  const watch = async (symbol: string) => {
    setAdding(symbol);
    setNote(null);
    try {
      await api.addToWatchlist(symbol);
      setNote(`${symbol} now streams on the desk. Its ATR, spread and score show in the monitor below within a few minutes.`);
      onWatched();
    } catch (e: unknown) {
      setNote(e instanceof Error ? e.message : "Could not add that stock");
    } finally {
      setAdding(null);
    }
  };

  const found = useMemo(
    () =>
      source.filter(
        (r) =>
          matchesText(query, r.symbol) &&
          (minSpeed <= 0 || Math.abs(r.speed_pct_min ?? 0) >= minSpeed) &&
          (priceMin <= 0 || r.ltp >= priceMin) &&
          (priceMax <= 0 || r.ltp <= priceMax) &&
          (minRvol <= 0 || (r.rvol ?? 0) >= minRvol) &&
          (minFlow <= 0 || (r.flow_buy != null && Math.max(r.flow_buy, 100 - r.flow_buy) >= minFlow)) &&
          agreePasses(agree, r) &&
          trendPasses(trendPick, tq.get(r.symbol)) &&
          firstPasses(fcPick, fc.get(r.symbol), fc.size > 0) &&
          ticks.shows(r.symbol)
      ),
    [source, query, minSpeed, priceMin, priceMax, minRvol, minFlow, agree, trendPick, tq, fcPick, fc, ticks]
  );

  // Show the trend score and phase from the last Trend quality scan as it is (no new scan); refreshed with each Most active scan.
  useEffect(() => {
    if (view !== "live" || tqBusy || tqHidden) return;
    let live = true;
    smaApi
      .chopScan()
      .then((scan) => {
        if (!live || scan.running || !scan.rows.length) return;
        setTq(new Map(scan.rows.map((row) => [row.symbol, row])));
        setTqNote(
          `Trend columns from the Trend quality scan${scan.as_of ? ` of ${clockIst(scan.as_of)} IST` : ""} on ${scan.minutes}-minute candles. "Read trend quality" reads the stocks shown again.`
        );
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view, data?.as_of, tqHidden]);

  // Read trend quality: run the Trend quality scan on the stocks the filters show (read-only, candles only).
  const readTrend = async () => {
    const symbols = found.map((r) => r.symbol).slice(0, TQ_MAX);
    if (!symbols.length) return;
    setTqBusy(true);
    setTqHidden(false);
    setTqNote(`Reading trend quality of ${symbols.length} stock${symbols.length === 1 ? "" : "s"} on ${tqMinutes}-minute candles…`);
    try {
      await smaApi.chopScanStart(symbols, tqMinutes, true);
      const want = new Set(symbols);
      for (let i = 0; i < 120; i += 1) {
        await sleep(3_000);
        const scan = await smaApi.chopScan();
        if (!scan.running) {
          setTq(new Map(scan.rows.filter((row) => want.has(row.symbol)).map((row) => [row.symbol, row])));
          setTqNote(
            scan.error
              ? `Trend quality: ${scan.error}`
              : `Trend quality read ${clockIst(new Date().toISOString())} IST on ${tqMinutes}-minute candles (${scan.rows.filter((row) => want.has(row.symbol)).length} stocks).`
          );
          return;
        }
        setTqNote(`Reading trend quality… ${scan.done} of ${scan.total}`);
      }
      setTqNote("Trend quality is still running; press the button again in a minute.");
    } catch (e: unknown) {
      setTqNote(e instanceof Error ? e.message : "Could not read trend quality");
    } finally {
      setTqBusy(false);
    }
  };
  const { sorted: rows, sort: colSort, onSort } = useSort<ActiveStock, ColKey>(found, (r, k) => {
    switch (k) {
      case "symbol":
        return r.symbol;
      case "ltp":
        return r.ltp;
      case "change":
        return r.change_pct;
      case "speed":
        return r.speed_pct_min ?? null;
      case "value":
        return r.value_cr;
      case "rvol":
        return r.rvol;
      case "buy":
        return r.buy_share;
      case "flow":
        return r.flow_buy ?? null;
      case "vwap":
        return r.vwap_dist_pct;
      case "bias":
        return r.bias;
    }
  });
  const asOf = data?.as_of ? clockIst(data.as_of) + " IST" : null;
  const deliv = useDelivery(rows.map((r) => r.symbol));

  useEffect(() => {
    onStatus?.({ when: data?.as_of ?? null, running: !!data?.running });
  }, [onStatus, data?.as_of, data?.running]);

  const paged = usePaged(rows, "scalp.active.pageSize");
  return (
    <section className="rounded-xl border border-slate-800 bg-card p-4">
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <h2 className="flex items-center gap-2 text-sm font-semibold">
          <Flame size={15} className="text-amber-400" /> Where traders are now — most active F&amp;O stocks
        </h2>
        <div className="grid w-full grid-cols-2 overflow-hidden rounded-md ring-1 ring-inset ring-slate-700 sm:ml-auto sm:inline-flex sm:w-auto sm:flex-wrap" role="group" aria-label="Live or saved scans">
          {(["live", "history", "trade", "test", "pressure", "backtest"] as const).map((v) => (
            <button
              key={v}
              type="button"
              onClick={() => setView(v)}
              aria-pressed={view === v}
              className={clsx(
                "inline-flex min-h-11 items-center justify-center gap-1.5 px-3 text-xs font-semibold sm:min-h-9 sm:justify-start",
                view === v ? "bg-accentSky/15 text-accentSky" : "text-slate-300 hover:bg-white/5"
              )}
            >
              {v === "live" ? <Flame size={13} /> : v === "history" ? <History size={13} /> : v === "test" || v === "pressure" || v === "trade" ? <FlaskConical size={13} /> : <PlayCircle size={13} />}
              {v === "live" ? "Live" : v === "history" ? "History" : v === "backtest" ? "Backtest" : (
                <>
                  <span className="sm:hidden">{v === "test" ? "Which column?" : v === "pressure" ? "Buyers / sellers" : "Trade a scan"}</span>
                  <span className="hidden sm:inline">
                    {v === "test" ? "Which column finds the trend?" : v === "pressure" ? "Buyers / sellers test" : "Trade a saved scan"}
                  </span>
                </>
              )}
              <NewCountChip
                match={(href) =>
                  href.startsWith("/scalp") && href.endsWith("#active") && (v === "live" ? !href.includes("view=") : href.includes(`view=${v}`))
                }
              />
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={scanNow}
          disabled={scanning || data?.running || data?.connected === false || paused}
          title={paused ? "Scans are paused at the top of the page" : undefined}
          className={clsx(
            "inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50",
            view !== "live" && "hidden"
          )}
        >
          {scanning || data?.running ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} Scan now
        </button>
        {view === "live" ? <StopScan running={data?.running} stop={() => api.scalpActiveStop()} onStopped={() => void load()} /> : null}
      </div>
        <GuideBar lesson="scalp-most-active" terms={["rvol", "value_cr", "vwap", "speed", "bias", "delivery", "strong_trend", "chop", "arm", "backtest"]} note="Where the money is trading right now: the busiest F&O stocks, ranked by the column you choose." className="mb-2" />
      {view === "test" ? (
        <ActiveTrendTest />
      ) : view === "trade" ? (
        <ScanTradeTestView />
      ) : view === "pressure" ? (
        <PressureTestView />
      ) : view === "backtest" ? (
        <div className="space-y-4">
          <SavedScanBacktest />
          <ActivePickBacktest armed={armed} />
        </div>
      ) : (
        <>
      {view === "live" ? <BestNow rows={found} tq={tq} reading={tqBusy} onRead={() => void readTrend()} armed={armed} arming={arming} onArm={onArm} /> : null}
      {view === "live" && auto ? (
        <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-md border border-border bg-surface2 px-3 py-2 text-xs text-slate-300">
          <label className="inline-flex min-h-9 items-center gap-2 font-semibold text-slate-200">
            <input
              type="checkbox"
              checked={auto.on}
              disabled={autoBusy}
              onChange={(e) => void saveAuto({ on: e.target.checked })}
              className="accent-[#10B981]"
            />
            Auto scan
          </label>
          <label className="inline-flex items-center gap-1.5">
            every
            <select
              value={auto.every_min}
              disabled={autoBusy}
              onChange={(e) => void saveAuto({ every_min: Number(e.target.value) })}
              className="min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100"
            >
              {auto.every_choices.map((m) => (
                <option key={m} value={m}>
                  {m} min
                </option>
              ))}
            </select>
          </label>
          <span className="text-slate-400">
            {!auto.on
              ? "Off: nothing is scanned until you press Scan now."
              : paused
                ? "Waiting: scans are paused at the top of the page."
                : auto.next_at
                  ? `The server scans by itself while the market is open; next at ${clockIst(auto.next_at)}.`
                  : "The server scans by itself while the market is open (09:15–15:30), no browser needed."}
          </span>
          {auto.on && auto.last_error ? <span className="text-amber-300">{auto.last_error}</span> : null}
          <span className="flex w-full flex-wrap items-center gap-x-2 gap-y-1.5 border-t border-slate-800 pt-1.5">
            <label className="inline-flex min-h-9 items-center gap-2 font-semibold text-slate-200">
              <input
                type="checkbox"
                checked={auto.flow_on ?? true}
                disabled={autoBusy}
                onChange={(e) => void saveAuto({ flow_on: e.target.checked })}
                className="accent-[#10B981]"
              />
              Read executed buy vs sell <NewTag id="active-executed" link={false} />
            </label>
            <label className="inline-flex items-center gap-1.5">
              for the busiest
              <select
                value={auto.flow_top ?? 60}
                disabled={autoBusy || auto.flow_on === false}
                onChange={(e) => void saveAuto({ flow_top: Number(e.target.value) })}
                className="min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100"
              >
                {[20, 40, 60, 100, 150, 250].map((n) => (
                  <option key={n} value={n}>
                    {n === 250 ? "all" : n} stocks
                  </option>
                ))}
              </select>
            </label>
            <label className="inline-flex items-center gap-1.5">
              over
              <select
                value={auto.flow_minutes ?? 15}
                disabled={autoBusy || auto.flow_on === false}
                onChange={(e) => void saveAuto({ flow_minutes: Number(e.target.value) })}
                className="min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100"
              >
                {(auto.flow_choices ?? [0, 1, 3, 5, 10, 15, 30, 60]).map((m) => (
                  <option key={m} value={m}>
                    {m === 0 ? "the whole day" : `the last ${m} min`}
                  </option>
                ))}
              </select>
            </label>
            <span className="text-slate-400">
              One 1-minute candle download per stock after the quotes (the bots go first on Groww). Estimated: the
              recorded seconds by the tick rule, else each candle&apos;s shape.
            </span>
          </span>
        </div>
      ) : null}
      <Explain className="mb-3" lead={`The most traded F&O stocks, ranked ${auto?.on ? `every ${every} minutes` : "on each Scan now"}. Market data only — nothing here places an order.`}>
        {auto?.on ? `Every ${every} minutes` : "On each Scan now"} while the market is open (Auto scan above sets how often), one Groww quote for each NSE stock that has futures. Ranked by money
        traded today, volume against its 20-day usual for this time of day, and how many shares buyers vs sellers have
        waiting. Speed is the price change since the previous scan, in % per minute. Every scan is saved: History shows
        any past scan (same filters, sorting and CSV). Watch adds a stock to the desk feed so the monitor below scores it
        for scalping.
      </Explain>

      {view === "history" && (hist?.days.length ?? 0) > 0 && (
        <ActiveAcrossDays days={hist?.days ?? []} armed={armed} arming={arming} onArm={onArm} onArmMany={onArmMany} />
      )}
      {view === "history" && (
        <div className="mb-3 flex flex-wrap items-end gap-2 rounded-lg border border-border bg-surface2/60 p-3 text-xs">
          <label className="flex flex-col gap-1 text-slate-400">
            Day
            <select
              value={histDay}
              onChange={(e) => {
                setHistDay(e.target.value);
                setRunId(null);
              }}
              className="min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100"
            >
              {(hist?.days ?? []).map((d) => (
                <option key={d.day} value={d.day}>
                  {d.day} ({d.runs} scans)
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-slate-400">
            Scan at
            <select
              value={runId ?? ""}
              onChange={(e) => setRunId(Number(e.target.value))}
              className="min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100"
            >
              {runs.map((r) => (
                <option key={r.id} value={r.id}>
                  {clockIst(r.as_of)} IST · {r.row_count} stocks
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            onClick={() => runAt > 0 && setRunId(runs[runAt - 1].id)}
            disabled={runAt <= 0}
            title="Earlier scan"
            aria-label="Earlier scan"
            className="inline-flex min-h-9 items-center rounded-md px-2 text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-40"
          >
            <ChevronLeft size={14} />
          </button>
          <button
            type="button"
            onClick={() => runAt >= 0 && runAt < runs.length - 1 && setRunId(runs[runAt + 1].id)}
            disabled={runAt < 0 || runAt >= runs.length - 1}
            title="Later scan"
            aria-label="Later scan"
            className="inline-flex min-h-9 items-center rounded-md px-2 text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-40"
          >
            <ChevronRight size={14} />
          </button>
          <button
            type="button"
            onClick={() => saved && saveFile(`most-active-${histDay}-${clockIst(saved.as_of).replace(":", "")}.csv`, activeCsv(rows), "text/csv;charset=utf-8")}
            disabled={!saved || rows.length === 0}
            className="ml-auto inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-40"
          >
            <Download size={13} /> CSV
          </button>
          {histBusy && <Loader2 size={14} className="animate-spin text-slate-400" />}
          <p className="w-full text-slate-500">
            {hist && hist.days.length === 0
              ? "No saved scans yet. Each scan is saved from now on (each Scan now and each auto scan while the market is open)."
              : `Saved scans are kept ${hist?.keep_days ?? 90} days. Filters, Rank by, column sorting and Find a stock work on the saved scan.`}
          </p>
        </div>
      )}

      <FilterRow
        status={
          view === "history"
            ? saved
              ? `Saved scan ${clockIst(saved.as_of)} IST on ${histDay} · ${saved.rows.length}${saved.total ? ` of ${saved.total}` : ""} stocks${saved.failed ? ` · ${saved.failed} failed` : ""}`
              : null
            : data
              ? `${asOf ? `Scanned ${asOf} · ${data.scanned} of ${data.universe} stocks` : "No scan yet"}${data.failed ? ` · ${data.failed} failed` : ""}`
              : null
        }
      >
        <SelectFilter
          label="Rank by"
          value={sort}
          onChange={(v) => setSort(v as ActiveSort)}
          options={(Object.keys(SORT_LABEL) as ActiveSort[]).map((k) => ({ value: k, label: SORT_LABEL[k] }))}
          className="w-40"
        />
        <SelectFilter
          label="Show top"
          value={String(top)}
          onChange={(v) => setTop(Number(v))}
          options={[
            { value: "40", label: "40" },
            { value: "100", label: "100" },
            { value: "250", label: "All" },
          ]}
          className="w-24"
        />
        <SelectFilter
          label="Bias"
          value={bias}
          onChange={(v) => setBias(v as "ALL" | "LONG" | "SHORT")}
          options={[
            { value: "ALL", label: "All" },
            { value: "LONG", label: "Long" },
            { value: "SHORT", label: "Short" },
          ]}
          className="w-28"
        />
        <NumberFilter label="Min traded today" value={minValue} onChange={setMinValue} min={0} max={500} step={5} prefix="₹" suffix="cr" />
        <NumberFilter label="Min speed, either way" value={minSpeed} onChange={setMinSpeed} min={0} max={1} step={0.01} suffix="%/m" />
        <NumberFilter label="Price from (0 = any)" value={priceMin} onChange={setPriceMin} min={0} max={50000} step={10} prefix="₹" />
        <NumberFilter label="Price to (0 = any)" value={priceMax} onChange={setPriceMax} min={0} max={50000} step={10} prefix="₹" />
        <NumberFilter
          label="Vol vs usual at least"
          value={minRvol}
          onChange={setMinRvol}
          min={0}
          max={10}
          step={0.1}
          suffix="×"
          hint="Volume so far against the 20-day usual for this time of day; 0 = any"
        />
        <NumberFilter
          label="Executed: one side at least"
          value={minFlow}
          onChange={setMinFlow}
          min={0}
          max={95}
          step={5}
          suffix="%"
          hint="Buyers or sellers did at least this share of the shares traded (the Executed column); 0 = any"
        />
        <SelectFilter
          label="Waiting vs executed"
          value={agree}
          onChange={(v) => setAgree(v as AgreePick)}
          options={[
            { value: "ALL", label: "Any" },
            { value: "AGREE", label: "Same side" },
            { value: "DISAGREE", label: "Opposite sides" },
          ]}
          className="w-36"
        />
        <SelectFilter
          label="Trend quality"
          value={trendPick}
          onChange={(v) => setTrendPick(v as TrendPick)}
          options={TREND_PICKS}
          className="w-36"
        />
        {fc.size > 0 && (
          <SelectFilter label="First candles" value={fcPick} onChange={(v) => setFcPick(v as FirstPick)} options={FIRST_PICKS} className="w-32" />
        )}
        <TextFilter value={query} onChange={setQuery} />
      </FilterRow>
      <MissedList
        missed={view === "history" ? saved?.missed ?? null : data?.missed ?? null}
        failed={view === "history" ? saved?.failed ?? 0 : data?.failed ?? 0}
        query={query}
      />

      <FirstCandleControls
        symbols={found.map((r) => r.symbol)}
        disabled={paused}
        at={view === "history" ? saved?.as_of ?? null : null}
        onRows={(rows, rule) => {
          setFc(rows);
          setFcN(rule.candle_no);
          setFcLast(rule.last_n);
        }}
      />
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
        <button
          type="button"
          onClick={() => void readTrend()}
          disabled={tqBusy || found.length === 0 || paused}
          title="Run the Trend quality scan (strong trend, crosses today, phase) on the stocks the filters show now. Read-only; it replaces the Trend quality tab's last result."
          className="inline-flex min-h-8 items-center gap-1.5 rounded-md px-3 font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
        >
          {tqBusy ? <Loader2 size={13} className="animate-spin" /> : <Activity size={13} />} Read trend quality
        </button>
        <label className="flex items-center gap-1">
          on
          <select
            value={tqMinutes}
            onChange={(e) => setTqMinutes(Number(e.target.value) as CrossScanMinutes)}
            className="min-h-8 rounded-md border border-slate-700 bg-surface2 px-1 text-xs text-slate-100"
          >
            {TQ_SIZES.map((m) => (
              <option key={m} value={m}>
                {m === 60 ? "1-hour" : `${m}-min`} candles
              </option>
            ))}
          </select>
        </label>
        {tq.size > 0 && (
          <button type="button" onClick={() => {
            setTq(new Map());
            setTqNote(null);
            setTqHidden(true);
          }} className="text-slate-500 hover:text-slate-300">
            Clear trend columns
          </button>
        )}
        {tqNote && <span className="text-accentSky">{tqNote}</span>}
        {view === "history" && saved && (
          <span className="ml-auto inline-flex flex-wrap items-center gap-2">
            {detail?.check ? (
              <span className="text-profit">Checked ✓</span>
            ) : null}
            <button
              type="button"
              onClick={() => void startCheck()}
              disabled={!detail?.can_check || checking || !!detail?.checking.running}
              title={detail?.can_check ? "Download that day's candles again and see what each stock did after the scan (its call = its Bias, else its day move)" : "Available after 15:30 on the scan's day"}
              className="inline-flex min-h-8 items-center gap-1.5 rounded-md px-3 font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
            >
              {checking ? <Loader2 size={13} className="animate-spin" /> : <Target size={13} />}
              {checking ? `Checking ${detail?.checking.done ?? 0}/${detail?.checking.total ?? 0}` : detail?.check ? "Check again" : "Check accuracy"}
            </button>
          </span>
        )}
      </div>
      {checkNote && <p className="mb-2 text-xs text-accentSky">{checkNote}</p>}
      {view === "history" && detail?.check && (
        <div className="mb-2 rounded-lg border border-border bg-surface2/60 p-2 text-xs text-slate-300">
          {detail.check.summary.map((g) => (
            <p key={g.key}>
              <span className="font-semibold text-slate-100">{g.label}</span> ({g.count}): went the call&apos;s way after 30 min{" "}
              {g.right_after_30_pct == null ? "—" : `${g.right_after_30_pct}%`} (avg {pct(g.avg_after_30_pct)}), at the close{" "}
              {g.right_close_pct == null ? "—" : `${g.right_close_pct}%`} (avg {pct(g.avg_close_pct)}), best on the way {pct(g.avg_best_pct)}
            </p>
          ))}
          {detail.check.error ? <p className="text-amber-300">{detail.check.error}</p> : null}
        </div>
      )}

      {note && <p className="mb-2 text-xs text-accentSky">{note}</p>}
      {error && <p className="mb-2 text-xs text-loss">{error}</p>}
      {view === "history" && rows.length === 0 ? (
        <p className="py-4 text-center text-xs text-slate-500">
          {histBusy ? "Loading…" : saved ? "No stock in this saved scan matches the filters." : "Pick a day and a scan."}
        </p>
      ) : view === "live" && data?.connected === false ? (
        <p className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
          Groww is not connected. Go to Settings and click Connect Live Data, then Scan now.
        </p>
      ) : view === "live" && data?.error && rows.length === 0 ? (
        <p className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">{data.error}</p>
      ) : rows.length === 0 ? (
        <p className="py-4 text-center text-xs text-slate-500">
          {data?.running
            ? "Scanning…"
            : data?.market_open
              ? auto?.on ? `Nothing yet. Click Scan now, or wait for the next auto scan (every ${every} min).` : "Nothing yet. Click Scan now."
              : "Scans run while the market is open (09:15–15:30). Click Scan now to read the last prices."}
        </p>
      ) : (
        <div className="overflow-x-auto" ref={paged.anchor}>
          {onArmMany ? <TickBar ticks={ticks} onArm={onArmMany} /> : null}
          <Pager p={paged} className="mb-2" />
          <ColumnHint moved={cols.moved} onReset={cols.reset} cols={cols} />
          <DeliveryNote day={deliv.day} error={deliv.error} />
          <table className="w-full text-sm">
            <thead className="whitespace-nowrap text-xs uppercase text-slate-500 [&_th]:px-2">
              <tr>
                {onArmMany ? <TickHead ticks={ticks} symbols={rows.map((r) => r.symbol)} /> : null}
                {inOrder(cols.order, {
                  rank: (
                    <th {...cols.dragProps("rank")} className={clsx("px-1 pb-2 text-left font-medium", cols.dragProps("rank").className)}>
                      #
                    </th>
                  ),
                  symbol: <SortTh label="Stock" k="symbol" sort={colSort} onSort={onSort} text drag={cols.dragProps("symbol")} />,
                  ltp: <SortTh label="LTP" k="ltp" sort={colSort} onSort={onSort} num drag={cols.dragProps("ltp")} />,
                  change: <SortTh label="Day" k="change" sort={colSort} onSort={onSort} num drag={cols.dragProps("change")} />,
                  speed: (
                    <SortTh
                      label="Speed"
                      k="speed"
                      sort={colSort}
                      onSort={onSort}
                      num
                      title="Price change since the previous scan, in % per minute (none on the day's first scan)"
                      drag={cols.dragProps("speed")}
                    />
                  ),
                  value: <SortTh label="₹ cr" k="value" sort={colSort} onSort={onSort} num title="Volume × average price today" drag={cols.dragProps("value")} />,
                  rvol: (
                    <SortTh
                      label="Vol vs usual"
                      k="rvol"
                      sort={colSort}
                      onSort={onSort}
                      num
                      title="Volume so far against the 20-day average scaled to the time of day"
                      drag={cols.dragProps("rvol")}
                    />
                  ),
                  buy: (
                    <SortTh
                      label="Buyers vs sellers"
                      k="buy"
                      sort={colSort}
                      onSort={onSort}
                      title="Total buy vs sell quantity waiting in the order book"
                      drag={cols.dragProps("buy")}
                    />
                  ),
                  flow: (
                    <SortTh
                      label={<>Executed buy vs sell <NewTag id="active-executed" link={false} /></>}
                      k="flow"
                      sort={colSort}
                      onSort={onSort}
                      title="Of the shares that actually traded over the last minutes (Auto scan row sets the window), the share bought vs sold at market. Estimated: Groww does not say which side started a trade."
                      drag={cols.dragProps("flow")}
                    />
                  ),
                  vwap: (
                    <SortTh
                      label="vs avg"
                      k="vwap"
                      sort={colSort}
                      onSort={onSort}
                      num
                      title="Price against Groww's average traded price today (VWAP)"
                      drag={cols.dragProps("vwap")}
                    />
                  ),
                  bias: <SortTh label="Bias" k="bias" sort={colSort} onSort={onSort} text drag={cols.dragProps("bias")} />,
                  actions: (
                    <th {...cols.dragProps("actions")} className={clsx("px-1 pb-2 text-right font-medium", cols.dragProps("actions").className)}>
                      Actions
                    </th>
                  ),
                })}
                <DeliveryHead />
                {tq.size > 0 && (
                  <>
                    <th className="pb-2 text-left font-medium" title="Strong trend, else the Trend quality score (trending / mixed / choppy)">Trend</th>
                    <th className="pb-2 text-right font-medium" title="Trend score 0-100: how many of the 7 strong-trend checks pass, and which way the SMAs point">Trend score</th>
                    <th className="pb-2 text-right font-medium" title="SMA crosses today on the chosen candle">Crosses</th>
                    <th className="pb-2 text-left font-medium" title="Trend phase now">Phase</th>
                  </>
                )}
                {fc.size > 0 && <FirstCandleHead last={fcLast} />}
                {checkBy && (
                  <>
                    <th className="pb-2 text-left font-medium" title="The call checked: the row's Bias, else its day move">Call</th>
                    <th className="pb-2 text-right font-medium">30 min</th>
                    <th className="pb-2 text-right font-medium">1 hour</th>
                    <th className="pb-2 text-right font-medium">At close</th>
                    <th className="pb-2 text-right font-medium" title="Best move on the way to the close">Best</th>
                  </>
                )}
              </tr>
            </thead>
            <tbody>
              {paged.shown.map((r, i) => (
                <ActiveRowView
                  key={r.symbol}
                  order={cols.order}
                  rank={paged.start + i + 1}
                  row={r}
                  watching={watching.has(r.symbol)}
                  adding={adding === r.symbol}
                  onWatch={() => watch(r.symbol)}
                  armedOn={armed.get(r.symbol.toUpperCase()) ?? []}
                  arming={arming === r.symbol}
                  onArm={() => onArm(r.symbol)}
                  tick={onArmMany ? <TickCell ticks={ticks} symbol={r.symbol} /> : null}
                  trend={tq.size > 0 ? tq.get(r.symbol) ?? null : undefined}
                  deliv={deliv.rows.get(r.symbol.toUpperCase())}
                  check={checkBy ? checkBy.get(r.symbol) ?? null : undefined}
                  first={fc.size > 0 ? fc.get(r.symbol) ?? null : undefined}
                  firstN={fcN}
                  firstLast={fcLast}
                />
              ))}
            </tbody>
          </table>
          <Pager p={paged} className="mt-2" />
        </div>
      )}
        </>
      )}
    </section>
  );
}

function ActiveRowView({
  order,
  rank,
  row,
  watching,
  adding,
  onWatch,
  armedOn,
  arming,
  onArm,
  tick,
  trend,
  check,
  deliv,
  first,
  firstN = 3,
  firstLast = 0,
}: {
  /** The stock's first candles (undefined = the columns are not shown). */
  first?: FirstCandleRow | null;
  firstN?: number;
  firstLast?: number;
  tick?: ReactNode;
  /** NSE's delivery % of the stock (latest published day). */
  deliv?: DeliveryRow;
  /** The stock's Trend quality row (undefined = the columns are not shown). */
  trend?: ChopScanRow | null;
  /** The saved scan's accuracy check for this stock (undefined = not checked). */
  check?: ScanCheckRow | null;
  order: readonly Col[];
  rank: number;
  row: ActiveStock;
  watching: boolean;
  adding: boolean;
  onWatch: () => void;
  armedOn: string[];
  arming: boolean;
  onArm: () => void;
}) {
  const share = row.buy_share;
  return (
    <tr className="whitespace-nowrap border-t border-slate-800/70 [&>td]:px-2">
      {tick}
      {inOrder(order, {
        rank: (
          <td className="py-1.5 pr-2 text-xs text-slate-500">{rank}</td>
        ),
        symbol: (
          <td className="py-1.5 pr-2 font-semibold text-slate-100"><GrowwLink symbol={row.symbol} /></td>
        ),
        ltp: (
          <td className="py-1.5 pr-2 text-right font-mono">{row.ltp.toFixed(2)}</td>
        ),
        change: (
          <td className={clsx("py-1.5 pr-2 text-right font-mono", (row.change_pct ?? 0) >= 0 ? "text-profit" : "text-loss")}>
            {pct(row.change_pct)}
          </td>
        ),
        speed: (
          <td
            className={clsx(
              "py-1.5 pr-2 text-right font-mono",
              row.speed_pct_min == null ? "text-slate-500" : row.speed_pct_min >= 0 ? "text-profit" : "text-loss",
              row.speed_pct_min != null && Math.abs(row.speed_pct_min) >= 0.1 && "font-semibold"
            )}
          >
            {row.speed_pct_min == null ? "—" : `${row.speed_pct_min > 0 ? "+" : ""}${row.speed_pct_min.toFixed(3)}%/m`}
          </td>
        ),
        value: (
          <td className="py-1.5 pr-2 text-right font-mono">{row.value_cr.toFixed(0)}</td>
        ),
        rvol: (
          <td
            className={clsx(
              "py-1.5 pr-2 text-right font-mono",
              row.rvol != null && row.rvol >= 2 ? "font-semibold text-amber-300" : "text-slate-300"
            )}
          >
            {row.rvol == null ? "—" : `${row.rvol.toFixed(1)}×`}
          </td>
        ),
        buy: (
          <td className="py-1.5 pr-2">
            {share == null ? (
              <span className="text-xs text-slate-500">—</span>
            ) : (
              <div title={`Waiting to buy ${row.buy_qty?.toLocaleString("en-IN")} shares · waiting to sell ${row.sell_qty?.toLocaleString("en-IN")} shares (Groww's bid / ask total)`}>
                <div className="flex items-center gap-1.5">
                  <div className="flex h-1.5 w-16 overflow-hidden rounded bg-loss/60">
                    <div className="h-full bg-profit" style={{ width: `${Math.round(share * 100)}%` }} />
                  </div>
                  <span className="font-mono text-xs text-slate-300">{Math.round(share * 100)}%</span>
                </div>
                <div className="mt-0.5 whitespace-nowrap font-mono text-[10px] text-slate-400">
                  B <span className="text-profit">{qtyShort(row.buy_qty)}</span> · S <span className="text-loss">{qtyShort(row.sell_qty)}</span>
                </div>
              </div>
            )}
          </td>
        ),
        flow: <FlowCell row={row} />,
        vwap: (
          <td className={clsx("py-1.5 pr-2 text-right font-mono", (row.vwap_dist_pct ?? 0) >= 0 ? "text-profit" : "text-loss")}>
            {pct(row.vwap_dist_pct)}
          </td>
        ),
        bias: (
          <td className="py-1.5 pr-2">
            {row.bias === "LONG" ? (
              <span className="inline-flex items-center gap-0.5 text-xs font-semibold text-profit">
                <ArrowUp size={12} /> Long
              </span>
            ) : row.bias === "SHORT" ? (
              <span className="inline-flex items-center gap-0.5 text-xs font-semibold text-loss">
                <ArrowDown size={12} /> Short
              </span>
            ) : (
              <span className="text-xs text-slate-500">—</span>
            )}
          </td>
        ),
        actions: (
          <td className="py-1.5 text-right">
            <div className="flex justify-end gap-1.5">
              <button
                type="button"
                onClick={onWatch}
                disabled={watching || adding}
                title={watching ? "Already streaming on the desk" : "Stream on the desk so the monitor below scores it"}
                className="inline-flex min-h-8 items-center gap-1 rounded-md px-2 text-xs text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5 disabled:opacity-50"
              >
                {adding ? <Loader2 size={12} className="animate-spin" /> : <Eye size={12} />}
                {watching ? "Watching" : "Watch"}
              </button>
              {armedOn.length ? (
                <span className="self-center text-[11px] font-semibold text-profit" title={`Armed on ${armedOn.join(", ")}`}>
                  {armedOn.join(" · ")}
                </span>
              ) : null}
              <button
                type="button"
                onClick={onArm}
                disabled={arming}
                title="Arm on a bot (asks which)"
                className="inline-flex min-h-8 items-center gap-1 rounded-md px-2 text-xs font-semibold text-accentViolet ring-1 ring-inset ring-violet-400/40 hover:bg-violet-500/10 disabled:opacity-50"
              >
                {arming ? <Loader2 size={12} className="animate-spin" /> : null}
                Arm
              </button>
            </div>
          </td>
        ),
      })}
      <DeliveryCells d={deliv} />
      {trend !== undefined && (
        <>
          <td className="py-1.5 text-xs">
            {trend == null ? (
              <span className="text-slate-500">—</span>
            ) : trend.trend ? (
              <span className={clsx("font-semibold", trend.trend === "STRONG_BULLISH" ? "text-profit" : "text-loss")}>
                Strong {trend.trend === "STRONG_BULLISH" ? "↑" : "↓"}
              </span>
            ) : (
              <span className={trend.score === "CHOPPY" ? "text-amber-300" : "text-slate-300"}>{trend.score.toLowerCase()}</span>
            )}
          </td>
          <td className="py-1.5 text-right font-mono text-xs">
            {trend?.trend_score == null ? (
              <span className="text-slate-500">—</span>
            ) : (
              <span className={trend.trend_side === "BULLISH" ? "text-profit" : trend.trend_side === "BEARISH" ? "text-loss" : "text-slate-300"}>
                {trend.trend_side === "BULLISH" ? "↑ " : trend.trend_side === "BEARISH" ? "↓ " : ""}
                {Math.round(trend.trend_score)}
              </span>
            )}
          </td>
          <td className="py-1.5 text-right font-mono text-xs">{trend?.crosses_today ?? "—"}</td>
          <td className="py-1.5 text-xs">
            {trend?.phase ? (
              <span className={trend.phase === "BULL" ? "text-profit" : trend.phase === "BEAR" ? "text-loss" : "text-slate-400"}>
                {trend.phase === "BULL" ? "up" : trend.phase === "BEAR" ? "down" : "choppy"}
              </span>
            ) : (
              <span className="text-slate-500">—</span>
            )}
          </td>
        </>
      )}
      {first !== undefined && <FirstCandleCells row={first} n={firstN} last={firstLast} />}
      {check !== undefined && (
        <>
          <td className="py-1.5 text-xs">
            {check?.side ? (
              <span className={check.side === "BULLISH" ? "text-profit" : "text-loss"}>{check.side === "BULLISH" ? "↑ up" : "↓ down"}</span>
            ) : (
              <span className="text-slate-500">—</span>
            )}
          </td>
          {[check?.after_30_pct, check?.after_60_pct, check?.close_pct, check?.best_pct].map((v, i) => (
            <td key={i} className={clsx("py-1.5 text-right font-mono text-xs", v == null ? "text-slate-500" : v >= 0 ? "text-profit" : "text-loss")}>
              {v == null ? "—" : pct(v)}
            </td>
          ))}
        </>
      )}
    </tr>
  );
}

/**
 * The stocks a Most active pass could not read (Groww refused or timed out on their quote), so they have no row in it:
 * a stock searched for and not found is explained here. Saved scans from before this was kept only have the count.
 */
function MissedList({ missed, failed, query }: { missed: ActiveMissed[] | null; failed: number; query: string }) {
  if (!failed && !missed?.length) return null;
  const q = query.trim().toUpperCase();
  const hit = q && missed ? missed.find((m) => m.symbol.toUpperCase() === q || m.symbol.toUpperCase().startsWith(q)) : undefined;
  return (
    <div className="mb-2 space-y-1 text-xs">
      {hit ? (
        <p className="rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-300">
          {hit.symbol} was not read in this scan ({hit.why}), so it has no row here. It is read again in the next scan.
        </p>
      ) : null}
      {missed?.length ? (
        <details className="text-slate-400">
          <summary className="cursor-pointer select-none hover:text-slate-200">
            Not read in this scan: {missed.length} stock{missed.length === 1 ? "" : "s"}{" "}
            <NewTag id="ma-missed" link={false} />
          </summary>
          <p className="mt-1 leading-5">
            {missed.map((m, i) => (
              <span key={m.symbol} title={m.why}>
                {i ? ", " : ""}
                <span className="text-slate-200">{m.symbol}</span>
              </span>
            ))}
          </p>
          <p className="mt-1 text-slate-500">
            Groww did not answer these stocks' quotes in this pass (hover a name for why). They are read again in the next scan.
          </p>
        </details>
      ) : (
        <p className="text-slate-500">
          {failed} stock{failed === 1 ? "" : "s"} could not be read in this scan; their names are kept only for scans saved from
          16 Nov 2026 on.
        </p>
      )}
    </div>
  );
}

/** Executed buy vs sell: the share bought at market over the scan's window (a bar like Buyers vs sellers). */
function FlowCell({ row }: { row: ActiveStock }) {
  const buy = row.flow_buy;
  if (buy == null) {
    return (
      <td className="py-1.5 pr-2">
        <span className="text-xs text-slate-500" title="Not read: the executed volume is read for the busiest stocks only (Auto scan row), or there was no volume yet">—</span>
      </td>
    );
  }
  const lead = buy >= 50 ? `Buyers ${buy.toFixed(0)}%` : `Sellers ${(100 - buy).toFixed(0)}%`;
  const day = row.flow_day_buy != null ? ` · whole day buyers ${row.flow_day_buy.toFixed(0)}%` : "";
  const when = row.flow_from && row.flow_to ? ` over ${row.flow_from}-${row.flow_to}` : "";
  return (
    <td className="py-1.5 pr-2">
      <div
        className="flex items-center gap-1.5"
        title={`${lead} of the shares traded${when} (estimated from ${row.flow_src ?? "candles"})${day}`}
      >
        <div className="flex h-1.5 w-16 overflow-hidden rounded bg-loss/60">
          <div className="h-full bg-profit" style={{ width: `${Math.round(buy)}%` }} />
        </div>
        <span className="font-mono text-xs text-slate-300">{Math.round(buy)}%</span>
        {row.flow_day_buy != null ? <span className="font-mono text-[11px] text-slate-500">day {Math.round(row.flow_day_buy)}%</span> : null}
      </div>
    </td>
  );
}
