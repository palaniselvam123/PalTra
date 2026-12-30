"use client";

import { Explain } from "@/components/ui/Explain";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import clsx from "clsx";
import Link from "next/link";
import { ArrowDown, ArrowUp, BellRing, BookOpen, Crosshair, FlaskConical, Gauge, HelpCircle, Loader2, Pause, Play, RefreshCw } from "lucide-react";
import { Navbar } from "@/components/Navbar";
import { useTradingState } from "@/hooks/useTradingState";
import { api, type ScalpMonitorResponse, type ScalpRow } from "@/lib/api";
import { replayStartBody, smaApi } from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { useArming } from "@/components/Scalp/useArming";
import { useServerRole } from "@/hooks/useServerRole";
import { lastClosedWeekdays } from "@/lib/tradingDays";
import { ScalpPickBacktest } from "@/components/Scalp/ScalpPickBacktest";
import { TrendPickBacktest } from "@/components/Scalp/TrendPickBacktest";
import { AutoArmReplay } from "@/components/Scalp/AutoArmReplay";
import { StockRanking } from "@/components/Scalp/StockRanking";
import { StrategyLab } from "@/components/Scalp/StrategyLab";
import { ScanHistory } from "@/components/Scalp/ScanHistory";
import { MostActive } from "@/components/Scalp/MostActive";
import { ChopScan } from "@/components/Scalp/ChopScan";
import { TrendMarketSwitch } from "@/components/Scalp/TrendMarketSwitch";
import { CrossScan } from "@/components/Scalp/CrossScan";
import { MorningScan } from "@/components/Scalp/MorningScan";
import { CarryScan } from "@/components/Scalp/CarryScan";
import { CloseOrders } from "@/components/Scalp/CloseOrders";
import { TurnScan } from "@/components/Scalp/TurnScan";
import { BotScan } from "@/components/Scalp/BotScan";
import { MorningStudy } from "@/components/Scalp/MorningStudy";
import { SecondCandle } from "@/components/Scalp/SecondCandle";
import { OneWayEntry } from "@/components/Scalp/OneWayEntry";
import { ToolScore } from "@/components/Scalp/ToolScore";
import { TrendHold } from "@/components/Scalp/TrendHold";
import { WalkForward } from "@/components/Scalp/WalkForward";
import { High52Scan } from "@/components/Scalp/High52Scan";
import { OneSided } from "@/components/Scalp/OneSided";
import { RegimeStudy } from "@/components/Scalp/RegimeStudy";
import type { ScanStatus } from "@/components/Scalp/scanStatus";
import { Pager, usePaged } from "@/components/ui/pagination";
import { ColumnHint, inOrder, useColumnOrder } from "@/components/ui/columnOrder";
import { FilterField, FilterRow, NumberFilter, SelectFilter, TextFilter, Toggle, matchesText } from "@/components/ui/tableTools";
import { GrowwLink } from "@/components/ui/growwLink";
import { GuideBar } from "@/components/Scalp/GuideBar";
import { NewCountChip } from "@/components/ui/NewTag";
import { ScalpAlertsCard } from "@/components/Scalp/ScalpAlertsCard";

/** 1 to 30 trading days, one at a time. */
const BACKTEST_DAYS = Array.from({ length: 30 }, (_, i) => i + 1);
const MAX_BACKTEST_STOCKS = 24;

const REFRESH_MS = 10_000;

type SortKey =
  | "score"
  | "symbol"
  | "ltp"
  | "ready"
  | "change_pct"
  | "atr_pct"
  | "spread_pct"
  | "volume_ratio"
  | "value_cr"
  | "move_1m_pct"
  | "move_5m_pct"
  | "vwap_dist_pct";

type MonitorCol = SortKey | "terminal";
const MONITOR_COLUMNS: readonly MonitorCol[] = [
  "symbol",
  "score",
  "ltp",
  "change_pct",
  "atr_pct",
  "spread_pct",
  "volume_ratio",
  "value_cr",
  "move_1m_pct",
  "move_5m_pct",
  "vwap_dist_pct",
  "ready",
  "terminal",
];

/** What each group of tabs is for, in the order a trading day uses them. */
const TAB_GROUPS = [
  { id: "open", label: "1. At the open", when: "09:15 to 10:00", hint: "What is starting strong this morning?" },
  { id: "now", label: "2. During the day", when: "10:00 to 15:00", hint: "Which stocks are worth trading right now?" },
  { id: "test", label: "3. Test an idea", when: "after 15:30", hint: "Would this have made money on past days? Practice money only." },
  { id: "back", label: "4. Look back", when: "any time", hint: "What did the scans say earlier, and were they right?" },
] as const;

/**
 * Every tab in plain words: the question it answers, when to use it, and what to do with the answer.
 * Display only: this text drives the grouped tab bar and the "Which one do I use?" list.
 */
const TABS = [
  { id: "morning", group: "open", label: "09:30 Morning", ask: "Which stocks started the day strongly?", use: "Run once at 09:30. Five quick checks on the first 15 minutes; 4 of 5 passed = a likely runner.", next: "Arm the runners, or watch them in During the day." },
  { id: "carry", group: "open", label: "Carry-over", ask: "Is yesterday's trend still going today?", use: "Run in the first hour. Shows stocks that kept yesterday's direction and the ones that turned.", next: "Arm the ones marked Continued if you trade with the trend." },
  { id: "active", group: "now", label: "Most active", ask: "Where is the money and the volume right now?", use: "The busiest stocks today: most money traded, volume far above normal. Scans by itself every few minutes.", next: "Tick the busy ones that also trend, then Arm ticked." },
  { id: "botready", group: "now", label: "Bot-ready", ask: "Which stocks would my bot trade right now?", use: "Reads the bot's own saved settings (its entry and every check you ticked) and lists the stocks that pass them all at this moment. No conditions are set here.", next: "Arm the ready ones, or let it arm them by itself." },
  { id: "trend", group: "now", label: "Trend quality", ask: "Is this stock trending cleanly or just chopping around?", use: "Marks each stock Trending, Mixed or Choppy and flags a strong up or down trend.", next: "Trade the trending ones; skip or hand off the choppy ones." },
  { id: "onesided", group: "now", label: "One-sided", ask: "Which stocks have the price moving one way all day?", use: "Price moves one way: stocks that kept going up, or kept going down, without turning back far, so far today or on past days. Waiting orders: stocks locked at a circuit, or with nearly all the orders on one side.", next: "Look at the small price line, then the chart. A stock that has gone one way so far can still turn, so arm only the ones you would trade." },
  { id: "cross", group: "now", label: "Cross scan", ask: "Which stocks are about to give the bot a signal?", use: "Lists stocks whose two average lines are about to cross (the bot's entry signal), soonest first.", next: "Arm them before the cross so the bot catches it." },
  { id: "turning", group: "now", label: "Turning", ask: "Which stocks are starting to reverse?", use: "Finds candles going against the current trend before the averages cross: an early warning.", next: "Watch them; arm if you trade reversals." },
  { id: "high52", group: "now", label: "52-week high", ask: "Which stocks are at their highest price of the year?", use: "Stocks breaking, or close to, their 52-week high or low.", next: "A new high with volume is a strong-trend candidate to arm." },
  { id: "monitor", group: "now", label: "Monitor", ask: "Which stocks are easy and cheap to scalp right now?", use: "Live score of every stock: moves enough each minute, tight spread, plenty of money flowing.", next: "Arm the ones marked Scalp-ready." },
  { id: "second", group: "test", label: "Second candle", ask: "Does buying a green second candle (selling a red one) work?", use: "Tests on past days one simple opening rule: read the day's 2nd candle, trade its colour.", next: "If the numbers look good, switch the bot to 'Enter on: Second candle' in Settings." },
  { id: "toolscore", group: "test", label: "Tool score", ask: "Which tool finds the stocks that go one way all day?", use: "Takes the stocks Trend quality, Most active, One-sided, Cross scan, news and your bots' lists picked on past days, and shows how many really went one way, how many candles were left and the profit or loss.", next: "Use the tools that beat \"any stock at the same time\" and made money after charges; paper trade them before real money." },
  { id: "entrytime", group: "test", label: "Entry time", ask: "At what time, or after how many candles, should I enter a one-way day?", use: "Tries every entry time and candle count with the price, moving averages and Heikin Ashi candles on past days, and shows how often the day really went one way and the profit for your quantity.", next: "Trust only a set-up that also made money on the unseen days, and paper trade it before real money." },
  { id: "trendhold", group: "test", label: "Trend hold", ask: "Does a strong trend or strong phase keep going to the end of the day?", use: "Picks stocks the moment Trend quality reads them strong (7 of 7, 6 of 7…) or in a strong phase on past days, holds them to the close and shows how far they went, as a table and price lines.", next: "If strong reads keep going, arm them on a trend bot and hold; if they fade, book early." },
  { id: "backtest", group: "test", label: "Backtest", ask: "Would my bot have made money on these stocks?", use: "Replays past days with your bot's real settings on the stocks a scan would have picked, and ranks the stocks.", next: "Keep the stocks and pick times that won; drop the rest." },
  { id: "lab", group: "test", label: "Strategy lab", ask: "Which checks and exits actually help?", use: "Switch each rule on and off and see at once how the profit changes. Much faster than a backtest.", next: "Use the best set, then prove it with a Backtest." },
  { id: "walkforward", group: "test", label: "Walk-forward", ask: "Will this setting still work next month, or was it luck?", use: "Tries the settings you tick on real backtests, picks the best on one stretch of days and trades the next stretch with it, again and again. Only days the choice never saw count, and it says how likely the result is luck.", next: "Use a setting only when the answer is 'Likely to hold up'. Otherwise keep the bot as it is." },
  { id: "sideways", group: "test", label: "Sideways test", ask: "Which stocks trend and which stay sideways?", use: "Reads past days per stock and suggests the right bot: trend bot, chop bot or the main one.", next: "Arm each stock on the bot it suggests." },
  { id: "morningtest", group: "test", label: "Morning test", ask: "Does a strong morning lead to a strong day?", use: "Checks on past days whether stocks up (or down) by mid-morning kept going until the close.", next: "Decide whether to hold morning winners or book early." },
  { id: "afterclose", group: "back", label: "After the close", ask: "Was today's end-of-day jump real buying, or short sellers buying back?", use: "Run after 15:30 (best after 18:00). Shows buy orders still waiting vs sell orders, the last hour, delivery % and F&O open interest, and says which it looks like.", next: "Real demand = a candidate for tomorrow. Short sellers buying back = the jump often fades; be careful chasing it." },
  { id: "history", group: "back", label: "History", ask: "What did a scan show earlier, and was it right?", use: "Every saved scan with its time. 'Check accuracy' shows how the stocks moved afterwards.", next: "Trust the scans that were right most often." },
  { id: "alerts", group: "back", label: "Alerts", ask: "Which alerts should come to my Telegram?", use: "Switches for the alerts: a strong up or down trend, buyers or sellers in control, and scalp-ready stocks.", next: "Turn on the ones you want; each stock alerts once a day." },
] as const;

type TabId = (typeof TABS)[number]["id"];
const TAB_STORE = "scalp.tab";
const isTab = (v: string | null | undefined): v is TabId => TABS.some((t) => t.id === v);

export default function ScalpPage() {
  const { connected, summary, summaryLoad, killSwitchActive, killSwitch, resetKillSwitch, feed, setFeed, bot } =
    useTradingState();

  const [data, setData] = useState<ScalpMonitorResponse | null>(null);

  // Sub-tabs: one scanner at a time. Every tab stays mounted, so scans, polls and pop-ups keep running.
  const [tab, setTab] = useState<TabId>("monitor");
  useEffect(() => {
    const fromHash = window.location.hash.replace("#", "");
    let saved: string | null = null;
    try {
      saved = localStorage.getItem(TAB_STORE);
    } catch {
      /* private mode */
    }
    const first = isTab(fromHash) ? fromHash : isTab(saved) ? saved : null;
    if (first) setTab(first);
  }, []);
  const chooseTab = useCallback((next: TabId) => {
    setTab(next);
    try {
      localStorage.setItem(TAB_STORE, next);
    } catch {
      /* private mode */
    }
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${next}`);
  }, []);
  const [crossStatus, setCrossStatus] = useState<ScanStatus | null>(null);
  const [trendStatus, setTrendStatus] = useState<ScanStatus | null>(null);
  const [morningStatus, setMorningStatus] = useState<ScanStatus | null>(null);
  const [high52Status, setHigh52Status] = useState<ScanStatus | null>(null);
  const [activeStatus, setActiveStatus] = useState<ScanStatus | null>(null);
  const onCrossStatus = useCallback((st: ScanStatus) => setCrossStatus(st), []);
  const onTrendStatus = useCallback((st: ScanStatus) => setTrendStatus(st), []);
  const onMorningStatus = useCallback((st: ScanStatus) => setMorningStatus(st), []);
  const [carryStatus, setCarryStatus] = useState<ScanStatus | null>(null);
  const onCarryStatus = useCallback((st: ScanStatus) => setCarryStatus(st), []);
  const [turnStatus, setTurnStatus] = useState<ScanStatus | null>(null);
  const onTurnStatus = useCallback((st: ScanStatus) => setTurnStatus(st), []);
  const onHigh52Status = useCallback((st: ScanStatus) => setHigh52Status(st), []);
  const [sidewaysStatus, setSidewaysStatus] = useState<ScanStatus | null>(null);
  const onSidewaysStatus = useCallback((st: ScanStatus) => setSidewaysStatus(st), []);
  const [morningTestStatus, setMorningTestStatus] = useState<ScanStatus | null>(null);
  const onMorningTestStatus = useCallback((st: ScanStatus) => setMorningTestStatus(st), []);
  const [secondStatus, setSecondStatus] = useState<ScanStatus | null>(null);
  const onSecondStatus = useCallback((st: ScanStatus) => setSecondStatus(st), []);
  const [entryStatus, setEntryStatus] = useState<ScanStatus | null>(null);
  const onEntryStatus = useCallback((st: ScanStatus) => setEntryStatus(st), []);
  const [toolScoreStatus, setToolScoreStatus] = useState<ScanStatus | null>(null);
  const onToolScoreStatus = useCallback((st: ScanStatus) => setToolScoreStatus(st), []);
  const [trendHoldStatus, setTrendHoldStatus] = useState<ScanStatus | null>(null);
  const onTrendHoldStatus = useCallback((st: ScanStatus) => setTrendHoldStatus(st), []);
  const onActiveStatus = useCallback((st: ScanStatus) => setActiveStatus(st), []);
  const cols = useColumnOrder<MonitorCol>("scalp.cols.monitor", MONITOR_COLUMNS);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [minAtr, setMinAtr] = useState(0.08);
  const [maxSpread, setMaxSpread] = useState(0.05);
  const [minValue, setMinValue] = useState(5);
  const [readyOnly, setReadyOnly] = useState(false);
  const [query, setQuery] = useState("");
  const [minScore, setMinScore] = useState(0);
  const [bias, setBias] = useState<"ALL" | "LONG" | "SHORT">("ALL");
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: "score", desc: true });
  // LTP range: blank = no limit on that side.
  const [ltpMin, setLtpMin] = useState("");
  const [ltpMax, setLtpMax] = useState("");

  // Arm a stock on any SMA bot from here: which bot, then quantity / stop / trail / target (useArming).
  const { armed, arming, armNote, arm, armSeveral, loadDesks, dialogs } = useArming(
    (symbol) => (data?.rows ?? []).find((r) => r.symbol === symbol)?.ltp ?? null
  );

  // Scanner server (scans only, never trades) or a desk whose scans moved there (SCANS=off).
  const role = useServerRole();
  const onScanner = role?.role === "scanner";
  const scansMoved = role?.role === "desk" && !role.scans_enabled;

  // The scanner's Arm opens this page on the desk with ?arm=SYMBOL&from=…: open the arm prompt once.
  const armHandled = useRef(false);
  useEffect(() => {
    if (!role || onScanner || armHandled.current) return;
    armHandled.current = true;
    const params = new URLSearchParams(window.location.search);
    const symbol = (params.get("arm") ?? "").trim().toUpperCase();
    if (!/^[A-Z0-9&_-]{1,30}$/.test(symbol)) return;
    window.history.replaceState(null, "", window.location.pathname);
    arm(symbol, params.get("from") || "Scanner server");
  }, [role, onScanner, arm]);

  // "Backtest these": replay the ticked stocks over past days with the bot.
  const [picked, setPicked] = useState<Set<string>>(new Set());
  // "Show ticked only": the table keeps just the ticked stocks (a hand-picked watch list of the monitor).
  const [pickedOnly, setPickedOnly] = useState(false);
  const [btDays, setBtDays] = useState(10);
  const [btBusy, setBtBusy] = useState(false);
  const [btNote, setBtNote] = useState<{ ok: boolean; text: string } | null>(null);

  const [alertScore, setAlertScore] = useState(60);
  const [alertCooldown, setAlertCooldown] = useState(30);
  const [preview, setPreview] = useState<{ symbol: string; message: string }[] | null>(null);
  const [alertBusy, setAlertBusy] = useState(false);

  // "Pause scans": stops every Scalp scan on both servers (desk + SMA terminal) until resumed.
  const [paused, setPaused] = useState(false);
  const [pauseBusy, setPauseBusy] = useState(false);
  const [pauseNote, setPauseNote] = useState<string | null>(null);
  useEffect(() => {
    Promise.allSettled([api.scalpPauseStatus(), smaApi.scansPauseStatus()]).then((res) => {
      setPaused(res.some((r) => r.status === "fulfilled" && r.value.paused));
    });
  }, []);
  const togglePause = async () => {
    const next = !paused;
    setPauseBusy(true);
    setPauseNote(null);
    const res = await Promise.allSettled([api.scalpPause(next), smaApi.scansPause(next)]);
    const failed = res.filter((r) => r.status === "rejected").length;
    setPaused(next || res.some((r) => r.status === "fulfilled" && r.value.paused));
    if (failed)
      setPauseNote(
        failed === 2 ? "Neither server answered; press again to retry." : "One of the two servers did not answer; press again to retry."
      );
    setPauseBusy(false);
  };

  const refresh = useCallback(() => {
    setLoading(true);
    api
      .scalpMonitor({ min_atr_pct: minAtr, max_spread_pct: maxSpread, min_value_cr: minValue, top: 500 })
      .then((next) => {
        setData(next);
        setError(null);
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
    loadDesks();
  }, [minAtr, maxSpread, minValue, loadDesks]);

  useEffect(() => {
    refresh();
    if (paused) return;
    const id = setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      refresh();
    }, REFRESH_MS);
    return () => clearInterval(id);
  }, [refresh, paused]);

  useEffect(() => {
    if (!data) return;
    setAlertScore(data.alerts.min_score);
    setAlertCooldown(data.alerts.cooldown_minutes);
    // Only on first load; afterwards the inputs belong to the user.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data === null]);

  // While the pointer or keyboard focus is in the list, rows keep their places (values still update),
  // so a refresh never moves the row you are reading. They re-sort when you leave the list.
  const [holdOrder, setHoldOrder] = useState(false);
  const order = useRef<string[]>([]);

  const sorted = useMemo(() => {
    let list = data?.rows ?? [];
    if (readyOnly) list = list.filter((r) => r.ready);
    if (query.trim()) list = list.filter((r) => matchesText(query, r.symbol));
    if (pickedOnly && picked.size > 0) list = list.filter((r) => picked.has(r.symbol));
    if (minScore > 0) list = list.filter((r) => r.score >= minScore);
    if (bias !== "ALL") list = list.filter((r) => r.bias === bias);
    const lo = ltpMin.trim() === "" ? null : Number(ltpMin);
    const hi = ltpMax.trim() === "" ? null : Number(ltpMax);
    if ((lo != null && Number.isFinite(lo)) || (hi != null && Number.isFinite(hi))) {
      list = list.filter(
        (r) =>
          r.ltp != null &&
          (lo == null || !Number.isFinite(lo) || r.ltp >= lo) &&
          (hi == null || !Number.isFinite(hi) || r.ltp <= hi)
      );
    }
    const dir = sort.desc ? -1 : 1;
    return [...list].sort((a, b) => {
      if (sort.key === "symbol") return dir * a.symbol.localeCompare(b.symbol);
      if (sort.key === "ready") return dir * (Number(a.ready) - Number(b.ready)) || b.score - a.score;
      const av = a[sort.key] as number | null;
      const bv = b[sort.key] as number | null;
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      return dir * (av - bv);
    });
  }, [data, readyOnly, bias, sort, ltpMin, ltpMax, query, minScore, pickedOnly, picked]);

  const rows = useMemo(() => {
    if (!holdOrder || order.current.length === 0) return sorted;
    const place = new Map(order.current.map((s, i) => [s, i]));
    // Rows already shown keep their place; new ones go to the end in sorted order.
    return [...sorted].sort((a, b) => (place.get(a.symbol) ?? Infinity) - (place.get(b.symbol) ?? Infinity));
  }, [sorted, holdOrder]);
  useEffect(() => {
    order.current = rows.map((r) => r.symbol);
  }, [rows]);
  const paged = usePaged(rows, "scalp.monitor.pageSize");

  const pick = (symbol: string, on: boolean) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (on) next.add(symbol);
      else next.delete(symbol);
      return next;
    });

  const backtest = async () => {
    const symbols = Array.from(picked).slice(0, MAX_BACKTEST_STOCKS);
    if (!symbols.length) return;
    const days = lastClosedWeekdays(btDays);
    setBtBusy(true);
    setBtNote(null);
    try {
      const args = [days[0], "09:15", 300, days[days.length - 1], symbols, 1, false, true, "scalp_arm"] as const;
      const label = `replay of ${symbols.length} stock(s), ${days.length === 1 ? days[0] : `${days[0]} → ${days[days.length - 1]}`}`;
      const g = await gateBacktest(1, { label, queue: { path: "/api/replay/start", payload: replayStartBody(...args) } });
      if (g !== "go") {
        setBtNote({ ok: g === "queued", text: gateNote(g, 1) ?? "" });
        return;
      }
      await smaApi.replayStart(...args);
      setBtNote({
        ok: true,
        text: `Backtest started: ${symbols.join(", ")} · ${days.length === 1 ? days[0] : `${days[0]} → ${days[days.length - 1]}`}. It replays your SMA settings (each stock's own, if set) on Groww's past candles — practice money, no orders. A day takes a few minutes; results build up in the SMA terminal's Backtests tab.`,
      });
    } catch (e: unknown) {
      setBtNote({ ok: false, text: e instanceof Error ? e.message : "Could not start the backtest" });
    } finally {
      setBtBusy(false);
    }
  };

  const saveAlerts = async (enabled: boolean) => {
    setAlertBusy(true);
    try {
      const status = await api.scalpAlerts({ enabled, min_score: alertScore, cooldown_minutes: alertCooldown });
      setData((prev) => (prev ? { ...prev, alerts: status } : prev));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setAlertBusy(false);
    }
  };

  const showPreview = async () => {
    setAlertBusy(true);
    try {
      setPreview((await api.scalpAlertPreview()).messages);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setAlertBusy(false);
    }
  };

  const header = (key: SortKey, label: string, right = true, title?: string) => (
    <th
      {...cols.dragProps(key)}
      className={clsx(
        "whitespace-nowrap pb-2 font-medium",
        right ? "text-right" : "text-left",
        !right && key !== "symbol" && "pl-3",
        cols.dragProps(key).className
      )}
      title={title}
    >
      <button
        type="button"
        onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : key !== "symbol" && key !== "spread_pct" }))}
        className={clsx("inline-flex items-center gap-0.5 hover:text-slate-200", sort.key === key && "text-slate-200")}
      >
        {label}
        {sort.key === key ? sort.desc ? <ArrowDown size={11} /> : <ArrowUp size={11} /> : null}
      </button>
    </th>
  );

  const simulated = data && data.source !== "live";
  const alerts = data?.alerts;
  const tabTimes: Record<TabId, ScanStatus | null> = {
    monitor: data ? { when: data.as_of, running: false } : null,
    cross: crossStatus,
    morning: morningStatus,
    turning: turnStatus,
    botready: null,
    carry: carryStatus,
    trend: trendStatus,
    high52: high52Status,
    active: activeStatus,
    onesided: activeStatus,
    backtest: null,
    lab: null,
    sideways: sidewaysStatus,
    morningtest: morningTestStatus,
    second: secondStatus,
    entrytime: entryStatus,
    toolscore: toolScoreStatus,
    trendhold: trendHoldStatus,
    walkforward: null,
    afterclose: null,
    history: null,
    alerts: alerts?.last_run ? { when: alerts.last_run, running: false } : null,
  };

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

      <main className="w-full space-y-4 px-4 py-6 lg:px-6">
        <header className="space-y-1">
          <h1 className="flex items-center gap-2 text-xl font-semibold">
            <Gauge size={20} className="text-bot" /> Scalp scanners
          </h1>
          <Explain lead="Which streaming stocks are worth scalping right now. Watch only — nothing here places an order.">
            A stock scores well with enough movement per minute (ATR), a tight bid/ask spread, enough money traded
            today, and something happening in the last few minutes.
          </Explain>
        </header>

        {onScanner ? (
          <section className="rounded-xl border border-violet-500/40 bg-violet-500/10 p-4 text-sm text-violet-300">
            <span className="font-semibold">Scanner server.</span> Scans and alerts run here on their own machine and
            Groww key; this server never sends an order. Arm puts the stock on a bot of the{" "}
            <a href={`${role.desk_url}/scalp/`} target="_blank" rel="noopener noreferrer" className="underline">
              main desk
            </a>{" "}
            (a LIVE bot asks first); the bot orders there on its next SMA cross.
          </section>
        ) : null}

        {scansMoved ? (
          <section className="rounded-xl border border-violet-500/40 bg-violet-500/10 p-4 text-sm text-violet-300">
            <span className="font-semibold">Scans are off on this server</span> so the bots keep it and Groww to
            themselves.{" "}
            {role.scanner_url ? (
              <>
                Run them on the{" "}
                <a href={`${role.scanner_url}/scalp/`} target="_blank" rel="noopener noreferrer" className="underline">
                  scanner server
                </a>
                .
              </>
            ) : (
              "Run them on the scanner server."
            )}{" "}
            Arm still works here.
          </section>
        ) : (
        <section
          className={clsx(
            "flex flex-wrap items-center gap-x-3 gap-y-2",
            // Paused is a state the owner must notice: a full amber banner. Running is the normal state: one quiet row.
            paused ? "rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-sm" : "text-xs"
          )}
          role={paused ? "status" : undefined}
          aria-label="Pause or resume every scan"
        >
          <button
            type="button"
            onClick={() => void togglePause()}
            disabled={pauseBusy}
            className={clsx(
              "inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold ring-1 ring-inset disabled:opacity-50",
              paused
                ? "bg-amber-500/20 text-amber-300 ring-amber-500/50 hover:bg-amber-500/30"
                : "text-slate-200 ring-slate-700 hover:bg-white/5"
            )}
          >
            {pauseBusy ? <Loader2 size={14} className="animate-spin" /> : paused ? <Play size={14} /> : <Pause size={14} />}
            {paused ? "Resume scans" : "Pause all scans"}
          </button>
          <span className={paused ? "text-amber-300" : "text-slate-500"}>
            {paused
              ? "Scans are paused: no Cross scan, Trend quality, most-active scan, monitor scoring or Scalp alerts, so the bots get the server and Groww to themselves. A restart or deploy resumes them."
              : "Scans compete with the bots for the server and Groww. Pause them while the bots need every second."}
          </span>
          {pauseNote && <span className="text-xs text-loss">{pauseNote}</span>}
        </section>
        )}

        {dialogs}

        <ScalpTabs tab={tab} onTab={chooseTab} times={tabTimes} />

        <div hidden={tab !== "monitor"} className="space-y-4">
          <section className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-slate-800 bg-card p-4 text-sm">
            <span
              className={clsx(
                "rounded px-2 py-0.5 text-xs font-semibold",
                simulated ? "bg-amber-500/15 text-amber-300" : "bg-profit/15 text-profit"
              )}
            >
              {data ? (simulated ? "SIMULATED prices" : "LIVE NSE") : "…"}
            </span>
            {data?.paused ? (
              <span className="text-amber-300">
                {scansMoved
                  ? "Monitor off here — it runs on the scanner server."
                  : "Monitor paused — press Resume scans above to score stocks again."}
              </span>
            ) : data && (
              <span className="text-slate-400">
                <span className="font-semibold text-profit">{data.ready}</span> of {data.universe} streaming stocks
                scalp-ready · {data.market_open ? "market open" : "market closed"} · Last scan{" "}
                {new Date(data.as_of).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, timeZone: "Asia/Kolkata" })} IST
              </span>
            )}
            <button
              type="button"
              onClick={refresh}
              disabled={loading}
              className="ml-auto inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-700 hover:bg-white/5"
            >
              {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} Refresh
            </button>
          </section>
          <GuideBar lesson="scalp-monitor" terms={["scalp_ready", "atr_pct_min", "spread", "value_cr", "bias", "ltp", "arm", "paper", "fno"]} note="Scalp-ready = a stock that moves enough each minute, is cheap to trade (tight spread) and has plenty of money flowing." className="mb-2" />
          {simulated && (
            <p className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
              The desk is on the simulated feed, so these prices are invented and alerts are off. Switch the data source
              to LIVE NSE (top bar) for real readings.
            </p>
          )}
          {error && (
            <p role="alert" className="rounded-lg border border-loss/40 bg-loss/10 px-3 py-2 text-sm text-loss">
              {error}
            </p>
          )}
          {(data?.notes ?? []).map((note) => (
            <p key={note} className="text-xs text-slate-500">
              {note}
            </p>
          ))}
          <section className="rounded-xl border border-slate-800 bg-card p-4">
            <FilterRow>
              <NumberFilter label="Min ATR %/min" value={minAtr} onChange={setMinAtr} min={0} max={0.5} step={0.01} suffix="%" />
              <NumberFilter label="Max spread" value={maxSpread} onChange={setMaxSpread} min={0.01} max={2} step={0.01} suffix="%" />
              <NumberFilter label="Min traded today" value={minValue} onChange={setMinValue} min={0} max={200} step={1} prefix="₹" suffix="cr" />
              <NumberFilter label="Min score" value={minScore} onChange={setMinScore} min={0} max={100} step={1} />
              <TextFilter value={query} onChange={setQuery} />
              <div className="w-44">
                <div className="mb-1 block whitespace-nowrap text-[11px] font-medium text-slate-400">LTP range ₹</div>
                <div className="flex min-h-9 items-stretch rounded-md border border-slate-700 bg-base">
                  <input
                    type="number"
                    inputMode="decimal"
                    min={0}
                    placeholder="min"
                    aria-label="Lowest LTP"
                    value={ltpMin}
                    onChange={(e) => setLtpMin(e.target.value)}
                    className="w-1/2 bg-transparent px-2 py-1 text-sm tabular-nums text-slate-100 outline-none"
                  />
                  <span aria-hidden className="flex items-center text-slate-600">–</span>
                  <input
                    type="number"
                    inputMode="decimal"
                    min={0}
                    placeholder="max"
                    aria-label="Highest LTP"
                    value={ltpMax}
                    onChange={(e) => setLtpMax(e.target.value)}
                    className="w-1/2 bg-transparent px-2 py-1 text-sm tabular-nums text-slate-100 outline-none"
                  />
                  {ltpMin || ltpMax ? (
                    <button
                      type="button"
                      onClick={() => {
                        setLtpMin("");
                        setLtpMax("");
                      }}
                      className="px-2 text-slate-400 hover:text-slate-200"
                      aria-label="Clear the LTP range"
                    >
                      ×
                    </button>
                  ) : null}
                </div>
              </div>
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
              <FilterField label="Options">
                <Toggle label="Scalp-ready only" checked={readyOnly} onChange={setReadyOnly} />
              </FilterField>
            </FilterRow>

            {armNote && <p className="mb-2 text-xs text-accentSky">{armNote}</p>}

            <div className="mb-3 flex flex-wrap items-center gap-2 rounded-lg border border-accentViolet/30 bg-accentViolet/[0.06] px-3 py-2 text-xs text-slate-300">
              <FlaskConical size={14} className="text-accentViolet" />
              <span>
                {picked.size
                  ? `${picked.size} ticked`
                  : "Tick stocks below to arm them together, or to test how the bot would have traded them"}
              </span>
              {picked.size > 0 && (
                <button type="button" onClick={() => setPicked(new Set())} className="text-slate-400 hover:text-slate-200">
                  Clear
                </button>
              )}
              {picked.size > 0 && (
                <label className="flex items-center gap-1 text-slate-300" title="Keep only the ticked stocks in the table (the other filters still apply)">
                  <input type="checkbox" checked={pickedOnly} onChange={(e) => setPickedOnly(e.target.checked)} className="accent-emerald-400" />
                  Show ticked only
                </label>
              )}
              <label className="ml-auto flex items-center gap-1.5 text-slate-400">
                over the last
                <select
                  value={btDays}
                  onChange={(e) => setBtDays(Number(e.target.value))}
                  className="rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200"
                >
                  {BACKTEST_DAYS.map((d) => (
                    <option key={d} value={d}>
                      {d} trading day{d === 1 ? "" : "s"}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                disabled={picked.size === 0}
                onClick={() => armSeveral(Array.from(picked), "Scalp monitor")}
                title="Arm every ticked stock on one bot with the same quantity, stop loss, trail and target; then backtest them there if you like."
                className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-profit/15 px-3 font-semibold text-profit ring-1 ring-inset ring-profit/40 hover:bg-profit/25 disabled:opacity-40"
              >
                <Crosshair size={13} /> Arm ticked
              </button>
              <button
                type="button"
                disabled={btBusy || picked.size === 0}
                onClick={backtest}
                title="Replays the ticked stocks on Groww's past 1-minute candles with your SMA settings. Practice money only; nothing is armed and no order is sent."
                className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentViolet/15 px-3 font-semibold text-accentViolet ring-1 ring-inset ring-accentViolet/40 hover:bg-accentViolet/25 disabled:opacity-40"
              >
                {btBusy ? <Loader2 size={13} className="animate-spin" /> : <FlaskConical size={13} />} Backtest selected
              </button>
            </div>
            {btNote && (
              <p className={clsx("mb-3 text-xs", btNote.ok ? "text-accentViolet" : "text-amber-300")}>
                {btNote.text}{" "}
                {btNote.ok && (
                  <Link href="/terminal" className="font-semibold text-accentSky underline-offset-2 hover:underline">
                    Open the SMA terminal →
                  </Link>
                )}
              </p>
            )}

            <div ref={paged.anchor}>
              <Pager p={paged} className="mb-2" />
            </div>
            <ColumnHint moved={cols.moved} onReset={cols.reset} cols={cols} />
            <div
              className="h-[min(75vh,820px)] min-h-[320px] overflow-auto rounded-lg [overflow-anchor:none]"
              onPointerEnter={() => setHoldOrder(true)}
              onPointerLeave={() => setHoldOrder(false)}
              onFocus={() => setHoldOrder(true)}
              onBlur={(e) => {
                if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setHoldOrder(false);
              }}
            >
            {!data ? (
              <Empty>Loading…</Empty>
            ) : rows.length === 0 ? (
              <Empty>
                {data.universe === 0
                  ? "No stocks are streaming. Add stocks to the watchlist on the ORB desk page, or track the full universe on Movers."
                  : "No stock passes these filters. Lower Min ATR or Min traded, or raise Max spread."}
              </Empty>
            ) : (
              <div>
                <table className="w-full text-sm">
                  <thead className="sticky top-0 z-10 bg-card text-xs uppercase text-slate-500 shadow-[0_1px_0_rgba(148,163,184,0.15)]">
                    <tr>
                      <th className="w-7 pb-2">
                        <input
                          type="checkbox"
                          aria-label="Tick every stock shown"
                          className="accent-violet-400"
                          checked={rows.length > 0 && rows.every((r) => picked.has(r.symbol))}
                          onChange={(e) =>
                            setPicked(e.target.checked ? new Set(rows.slice(0, MAX_BACKTEST_STOCKS).map((r) => r.symbol)) : new Set())
                          }
                        />
                      </th>
                      {inOrder(cols.order, {
                        symbol: header("symbol", "Stock", false),
                        score: header("score", "Score", true, "0–100: movement 35, volume spike 25, 5-minute move 20, money traded 20; cut by a wide spread"),
                        ltp: header("ltp", "LTP", true, "Last traded price"),
                        change_pct: header("change_pct", "Day"),
                        atr_pct: header("atr_pct", "ATR/min", true, "Wilder ATR(14) on closed 1-minute candles, as % of price"),
                        spread_pct: header("spread_pct", "Spread", true, "Ask minus bid, as % of price"),
                        volume_ratio: header("volume_ratio", "Vol ×", true, "Last closed minute against the 20 before it"),
                        value_cr: header("value_cr", "₹ cr", true, "Money traded today"),
                        move_1m_pct: header("move_1m_pct", "1m"),
                        move_5m_pct: header("move_5m_pct", "5m"),
                        vwap_dist_pct: header("vwap_dist_pct", "vs VWAP"),
                        ready: header("ready", "Status", false, "Ready stocks first (then by score)"),
                        terminal: (
                          <th {...cols.dragProps("terminal")} className={clsx("pb-2 text-right font-medium", cols.dragProps("terminal").className)}>
                            Terminal
                          </th>
                        ),
                      })}
                    </tr>
                  </thead>
                  <tbody>
                    {paged.shown.map((r) => (
                      <Row
                        key={r.symbol}
                        order={cols.order}
                        row={r}
                        armedOn={armed.get(r.symbol.toUpperCase()) ?? []}
                        arming={arming === r.symbol}
                        onArm={() => arm(r.symbol, "Scalp monitor")}
                        picked={picked.has(r.symbol)}
                        onPick={(on) => pick(r.symbol, on)}
                      />
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            </div>
            <Pager p={paged} className="mt-2" />
            <p className="mt-2 text-[11px] text-slate-500" aria-live="polite">
              {rows.length} stock{rows.length === 1 ? "" : "s"} shown
              {holdOrder ? " · order held while you point at the list; it re-sorts when you move away" : ""}
            </p>
            <p className="mt-3 text-[11px] leading-snug text-slate-500">
              The list is every stock the desk is streaming. Readings use closed 1-minute candles; LTP, spread and the
              1-minute move use the live quote. Bias is LONG when price is above VWAP and up over 5 minutes, SHORT when
              below and down. “Arm” adds the stock to the SMA terminal&apos;s Trade list — the bot still waits for its
              SMA cross and filters.
            </p>
          </section>
        </div>
        <div hidden={tab !== "cross"}>
          <CrossScan armed={armed} arming={arming} onArm={(s) => arm(s, "Cross scan")} onArmMany={(list) => armSeveral(list, "Cross scan")} paused={paused} onStatus={onCrossStatus} />
        </div>
        <div hidden={tab !== "morning"}>
          <MorningScan armed={armed} arming={arming} onArm={(s) => arm(s, "09:30 Morning")} onArmMany={(list) => armSeveral(list, "09:30 Morning")} paused={paused} onStatus={onMorningStatus} />
        </div>
        <div hidden={tab !== "botready"}>
          <BotScan armed={armed} arming={arming} onArm={(s) => arm(s, "Bot-ready scan")} onArmMany={(list) => armSeveral(list, "Bot-ready scan")} paused={paused} />
        </div>
        <div hidden={tab !== "turning"}>
          <TurnScan armed={armed} arming={arming} onArm={(s) => arm(s, "Turning")} onArmMany={(list) => armSeveral(list, "Turning")} paused={paused} onStatus={onTurnStatus} />
        </div>
        <div hidden={tab !== "carry"}>
          <CarryScan armed={armed} arming={arming} onArm={(s) => arm(s, "Carry-over")} onArmMany={(list) => armSeveral(list, "Carry-over")} paused={paused} onStatus={onCarryStatus} />
        </div>
        <div hidden={tab !== "trend"}>
          <TrendMarketSwitch
            nse={<ChopScan armed={armed} arming={arming} onArm={(s) => arm(s, "Trend quality")} onArmMany={(list) => armSeveral(list, "Trend quality")} paused={paused} onStatus={onTrendStatus} />}
            us={<ChopScan key="us" market="US" armed={armed} arming={arming} onArm={() => undefined} paused={paused} />}
          />
        </div>
        <div hidden={tab !== "onesided"}>
          <OneSided armed={armed} arming={arming} onArm={(s) => arm(s, "One-sided")} onArmMany={(list) => armSeveral(list, "One-sided")} paused={paused} />
        </div>
        <div hidden={tab !== "high52"}>
          <High52Scan armed={armed} arming={arming} onArm={(s) => arm(s, "52-week high")} onArmMany={(list) => armSeveral(list, "52-week high")} paused={paused} onStatus={onHigh52Status} />
        </div>
        <div hidden={tab !== "active"}>
          <MostActive
            watching={new Set((data?.rows ?? []).map((r) => r.symbol))}
            armed={armed}
            arming={arming}
            onArm={(s) => arm(s, "Most active")}
            onWatched={refresh}
            paused={paused}
            onStatus={onActiveStatus}
            onArmMany={(list) => armSeveral(list, "Most active")}
          />
        </div>
        <div hidden={tab !== "backtest"}>
          <div className="space-y-4">
            <AutoArmReplay armed={armed} />
            <TrendPickBacktest armed={armed} />
            <StockRanking armed={armed} arming={arming} onArm={(s) => arm(s, "Stock ranking")} onArmMany={(list) => armSeveral(list, "Stock ranking")} />
            <ScalpPickBacktest universe={(data?.rows ?? []).map((r) => r.symbol)} minAtr={minAtr} minValue={minValue} />
          </div>
        </div>
        <div hidden={tab !== "lab"}>
          <StrategyLab armed={armed} onArmMany={(list) => armSeveral(list, "Strategy lab")} />
        </div>
        <div hidden={tab !== "sideways"}>
          <RegimeStudy armed={armed} arming={arming} onArm={(s) => arm(s, "Sideways test")} onArmMany={(list) => armSeveral(list, "Sideways test")} paused={paused} onStatus={onSidewaysStatus} />
        </div>
        <div hidden={tab !== "second"}>
          <SecondCandle armed={armed} arming={arming} onArm={(s) => arm(s, "Second candle test")} onArmMany={(list) => armSeveral(list, "Second candle test")} paused={paused} onStatus={onSecondStatus} />
        </div>
        <div hidden={tab !== "toolscore"}>
          <ToolScore armed={armed} onStatus={onToolScoreStatus} />
        </div>
        <div hidden={tab !== "entrytime"}>
          <OneWayEntry armed={armed} onStatus={onEntryStatus} />
        </div>
        <div hidden={tab !== "trendhold"}>
          <TrendHold armed={armed} onArm={(s) => arm(s, "Trend hold test")} onArmMany={(list) => armSeveral(list, "Trend hold test")} onStatus={onTrendHoldStatus} />
        </div>
        <div hidden={tab !== "walkforward"}>
          <WalkForward />
        </div>
        <div hidden={tab !== "morningtest"}>
          <MorningStudy armed={armed} arming={arming} onArm={(s) => arm(s, "Morning test")} onArmMany={(list) => armSeveral(list, "Morning test")} paused={paused} onStatus={onMorningTestStatus} />
        </div>
        <div hidden={tab !== "afterclose"}>
          {tab === "afterclose" && <CloseOrders armed={armed} arming={arming} onArm={(s) => arm(s, "After the close")} onArmMany={(list) => armSeveral(list, "After the close")} paused={paused} />}
        </div>
        <div hidden={tab !== "history"}>{tab === "history" && <ScanHistory armed={armed} arming={arming} onArm={(s) => arm(s, "Scan history")} onArmMany={(list) => armSeveral(list, "Scan history")} />}</div>
        <div hidden={tab !== "alerts"}>
          <ScalpAlertsCard />
          <section className="rounded-xl border border-slate-800 bg-card p-4">
            <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold">
              <BellRing size={15} className="text-bot" /> Telegram scalp alerts
            </h2>
            <p className="mb-3 max-w-3xl text-xs text-slate-500">
              Once a minute during market hours on LIVE prices, sends a Telegram when a stock is scalp-ready and scores
              at least the minimum. Each stock alerts at most once per cooldown. Watch only — no order is placed. Uses
              the alert channel set up on Settings. Turns off again if the server restarts.
            </p>
            <GuideBar lesson="scalp-alerts" terms={["scalp_ready", "paper"]} className="mb-2" />
            <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
              <label className="flex flex-col gap-1">
                Min score
                <input
                  type="number"
                  min={0}
                  max={100}
                  value={alertScore}
                  onChange={(e) => setAlertScore(Number(e.target.value))}
                  className="w-20 rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200"
                />
              </label>
              <label className="flex flex-col gap-1">
                Cooldown (min)
                <input
                  type="number"
                  min={1}
                  max={600}
                  value={alertCooldown}
                  onChange={(e) => setAlertCooldown(Number(e.target.value))}
                  className="w-20 rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200"
                />
              </label>
              <button
                type="button"
                disabled={alertBusy}
                onClick={() => saveAlerts(!alerts?.enabled)}
                className={clsx(
                  "min-h-9 rounded-md px-3 text-xs font-semibold",
                  alerts?.enabled ? "bg-loss/20 text-loss hover:bg-loss/30" : "bg-profit/20 text-profit hover:bg-profit/30"
                )}
              >
                {alerts?.enabled ? "Turn alerts off" : "Turn alerts on"}
              </button>
              {alerts?.enabled && (
                <button
                  type="button"
                  disabled={alertBusy}
                  onClick={() => saveAlerts(true)}
                  className="min-h-9 rounded-md px-3 text-xs text-slate-300 ring-1 ring-inset ring-slate-700 hover:bg-white/5"
                >
                  Save settings
                </button>
              )}
              <button
                type="button"
                disabled={alertBusy}
                onClick={showPreview}
                className="min-h-9 rounded-md px-3 text-xs text-slate-300 ring-1 ring-inset ring-slate-700 hover:bg-white/5"
              >
                Preview (no send)
              </button>
            </div>
            {alerts && (
              <p className="mt-2 text-xs text-slate-500">
                {alerts.enabled ? (
                  <span className="font-semibold text-profit">On</span>
                ) : (
                  <span className="font-semibold text-slate-400">Off</span>
                )}
                {alerts.last_run && ` · last check ${new Date(alerts.last_run).toLocaleTimeString("en-IN")}`}
                {alerts.sent_today.length > 0 && ` · sent today: ${alerts.sent_today.join(", ")}`}
                {alerts.last_error && <span className="text-amber-300"> · {alerts.last_error}</span>}
              </p>
            )}
            {preview && (
              <div className="mt-3 space-y-2">
                {preview.length === 0 ? (
                  <p className="text-xs text-slate-500">Nothing would be sent right now.</p>
                ) : (
                  preview.map((p) => (
                    <pre key={p.symbol} className="whitespace-pre-wrap rounded-lg border border-slate-800 bg-base/60 p-3 font-sans text-xs text-slate-300">
                      {p.message}
                    </pre>
                  ))
                )}
              </div>
            )}
          </section>
        </div>
      </main>
    </div>
  );
}

function Row({
  order,
  row: r,
  armedOn,
  arming,
  onArm,
  picked,
  onPick,
}: {
  order: readonly MonitorCol[];
  row: ScalpRow;
  /** The desks this stock is armed on. */
  armedOn: string[];
  arming: boolean;
  onArm: () => void;
  picked: boolean;
  onPick: (on: boolean) => void;
}) {
  return (
    <tr className={clsx("border-t border-slate-800/70", r.ready && "bg-profit/[0.04]", picked && "bg-accentViolet/[0.08]")}>
      {inOrder(["pick" as const, ...order], {
        pick: (
          <td className="py-1.5">
            <input
              type="checkbox"
              aria-label={`Tick ${r.symbol} for a backtest`}
              className="accent-violet-400"
              checked={picked}
              onChange={(e) => onPick(e.target.checked)}
            />
          </td>
        ),
        symbol: (
          <td className="py-1.5 font-semibold text-amber-300"><GrowwLink symbol={r.symbol} /></td>
        ),
        score: (
          <td className="py-1.5 text-right">
            <ScoreBar value={r.score} />
          </td>
        ),
        ltp: (
          <td className="py-1.5 text-right tabular-nums">{r.ltp == null ? "—" : r.ltp.toFixed(2)}</td>
        ),
        change_pct: (
          <td className="py-1.5 text-right">
            <Pct value={r.change_pct} />
          </td>
        ),
        atr_pct: (
          <td className="py-1.5 text-right tabular-nums">{r.atr_pct == null ? "—" : `${r.atr_pct.toFixed(3)}%`}</td>
        ),
        spread_pct: (
          <td className="py-1.5 text-right tabular-nums">{r.spread_pct == null ? "—" : `${r.spread_pct.toFixed(3)}%`}</td>
        ),
        volume_ratio: (
          <td
            className={clsx(
              "py-1.5 text-right tabular-nums",
              r.volume_ratio != null && r.volume_ratio >= 2 ? "font-semibold text-accentSky" : ""
            )}
          >
            {r.volume_ratio == null ? "—" : `${r.volume_ratio.toFixed(1)}×`}
          </td>
        ),
        value_cr: (
          <td className="py-1.5 text-right tabular-nums">{r.value_cr == null ? "—" : r.value_cr.toFixed(1)}</td>
        ),
        move_1m_pct: (
          <td className="py-1.5 text-right">
            <Pct value={r.move_1m_pct} />
          </td>
        ),
        move_5m_pct: (
          <td className="py-1.5 text-right">
            <Pct value={r.move_5m_pct} />
          </td>
        ),
        vwap_dist_pct: (
          <td className="py-1.5 text-right">
            <Pct value={r.vwap_dist_pct} />
          </td>
        ),
        ready: (
          <td className="max-w-[16rem] py-1.5 pl-3 text-xs">
            {r.ready ? (
              <span className="inline-flex items-center gap-1.5">
                <span className="rounded bg-profit/15 px-1.5 py-0.5 font-semibold text-profit">READY</span>
                {r.bias !== "NONE" && (
                  <span className={r.bias === "LONG" ? "text-profit" : "text-loss"}>{r.bias}</span>
                )}
              </span>
            ) : (
              <span className="block truncate text-slate-500" title={r.reasons.join("; ")}>
                {r.reasons[0]}
                {r.reasons.length > 1 ? ` +${r.reasons.length - 1}` : ""}
              </span>
            )}
          </td>
        ),
        terminal: (
          <td className="py-1.5 text-right">
            <span className="inline-flex items-center justify-end gap-1.5">
              {armedOn.length ? (
                <span className="text-[11px] font-semibold text-profit" title={`Armed on ${armedOn.join(", ")}`}>
                  {armedOn.join(" · ")}
                </span>
              ) : null}
              <button
                type="button"
                disabled={arming}
                onClick={onArm}
                title="Arm on a bot (asks which)"
                className="min-h-8 rounded-md px-2.5 text-xs font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10 disabled:opacity-50"
              >
                {arming ? "…" : "Arm"}
              </button>
            </span>
          </td>
        ),
      })}
    </tr>
  );
}

function ScoreBar({ value }: { value: number }) {
  return (
    <span className="inline-flex items-center justify-end gap-1.5">
      <span className="h-1.5 w-12 overflow-hidden rounded-full bg-slate-800">
        <span
          className={clsx("block h-full", value >= 60 ? "bg-profit" : value >= 35 ? "bg-amber-400" : "bg-slate-500")}
          style={{ width: `${Math.max(0, Math.min(value, 100))}%` }}
        />
      </span>
      <span className="w-7 text-right tabular-nums">{value.toFixed(0)}</span>
    </span>
  );
}

function Pct({ value }: { value: number | null }) {
  if (value == null) return <span className="text-slate-500">—</span>;
  return (
    <span className={clsx("tabular-nums", value > 0 ? "text-profit" : value < 0 ? "text-loss" : "text-slate-400")}>
      {value > 0 ? "+" : ""}
      {value.toFixed(2)}%
    </span>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex h-full min-h-[160px] items-center justify-center rounded-lg border border-dashed border-slate-800 px-4 py-6 text-center text-sm text-slate-500">
      {children}
    </div>
  );
}

const shortTime = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });

/** The Scalp page's tabs, grouped by when they are used; under them, the open tab in plain words. */
function ScalpTabs({ tab, onTab, times }: { tab: TabId; onTab: (t: TabId) => void; times: Record<TabId, ScanStatus | null> }) {
  const [choosing, setChoosing] = useState(false);
  const current = TABS.find((t) => t.id === tab) ?? TABS[0];
  const group = TAB_GROUPS.find((g) => g.id === current.group) ?? TAB_GROUPS[0];
  return (
    <nav aria-label="Scalp tools" className="rounded-xl border border-border bg-surface p-2 shadow-card">
      <div
        className="grid gap-2 lg:grid-cols-2 2xl:grid-cols-4"
        onKeyDown={(e) => {
          // Arrow keys walk every tab in order (across the four boxes); Home / End jump to the first / last.
          const step = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
          if (!(e.target as HTMLElement).matches('[role="tab"]') || (!step && e.key !== "Home" && e.key !== "End")) return;
          e.preventDefault();
          const order = TAB_GROUPS.flatMap((g) => TABS.filter((t) => t.group === g.id));
          const at = Math.max(0, order.findIndex((t) => t.id === tab));
          const next = order[e.key === "Home" ? 0 : e.key === "End" ? order.length - 1 : (at + step + order.length) % order.length];
          onTab(next.id);
          requestAnimationFrame(() => document.getElementById(`scalp-tab-${next.id}`)?.focus());
        }}
      >
        {TAB_GROUPS.map((g) => {
          const here = g.id === current.group;
          return (
          <div key={g.id} className={clsx("rounded-lg border p-2.5", here ? "border-accentSky/60 bg-accentSky/[0.06]" : "border-border")}>
            <h2 id={`scalp-group-${g.id}`} className="flex flex-wrap items-baseline gap-x-2 px-0.5">
              <span className={clsx("text-xs font-bold uppercase tracking-wide", here ? "text-accentSky" : "text-slate-200")}>{g.label}</span>
              <span className="text-xs font-normal text-slate-400">{g.when}</span>
            </h2>
            <p className="px-0.5 text-xs leading-snug text-slate-400">{g.hint}</p>
            <div role="tablist" aria-labelledby={`scalp-group-${g.id}`} className="mt-2 flex flex-wrap gap-1.5">
              {TABS.filter((t) => t.group === g.id).map((t) => {
                const on = tab === t.id;
                const st = times[t.id];
                return (
                  <button
                    key={t.id}
                    id={`scalp-tab-${t.id}`}
                    type="button"
                    role="tab"
                    aria-selected={on}
                    tabIndex={on ? 0 : -1}
                    onClick={() => onTab(t.id)}
                    title={`${t.ask} ${st?.when ? `Last scan ${new Date(st.when).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })} IST` : ""}`}
                    className={clsx(
                      "inline-flex min-h-11 items-center gap-1.5 rounded-lg border px-3 text-sm font-semibold transition-colors sm:min-h-9",
                      // The open tab is the one filled thing in the bar, so it is found at a glance.
                      on
                        ? "border-accentSky bg-accentSky text-on-accent shadow-sm"
                        : "border-border bg-surface2 text-slate-300 hover:border-accentSky/50 hover:text-slate-100"
                    )}
                  >
                    {t.label}
                    <NewCountChip match={(href) => href.startsWith("/scalp") && href.endsWith(`#${t.id}`)} />
                    {st?.running ? (
                      <span className={clsx("inline-flex items-center gap-1 text-[11px] font-normal", on ? "opacity-80" : "text-accentSky")}>
                        <Loader2 size={11} className="animate-spin" aria-hidden /> scanning
                      </span>
                    ) : st?.when ? (
                      <span className={clsx("text-[11px] font-normal tabular-nums", on ? "opacity-80" : "text-slate-400")}>
                        <span className="sr-only">last scan </span>
                        {shortTime(st.when)}
                      </span>
                    ) : null}
                  </button>
                );
              })}
            </div>
          </div>
          );
        })}
      </div>
      <div id="scalp-tab-about" aria-live="polite" className="mt-2 rounded-lg border border-sky-400/25 bg-sky-400/[0.05] p-3">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:gap-3">
          <div className="min-w-0 sm:flex-1">
            <p className="text-base font-semibold text-slate-100">
              {current.label}: <span className="font-normal text-slate-200">{current.ask}</span>
            </p>
            <p className="mt-1 text-xs leading-relaxed text-slate-300">
              <b className="text-slate-200">What it does:</b> {current.use}
            </p>
            <p className="text-xs leading-relaxed text-slate-300">
              <b className="text-slate-200">Then:</b> {current.next}{" "}
              <span className="text-slate-400">
                · Best used {group.when}. Nothing here places an order; Arm only puts a stock on a bot&apos;s list.
              </span>
            </p>
          </div>
          <div className="flex shrink-0 flex-wrap gap-2" aria-live="off">
          <button
            type="button"
            aria-expanded={choosing}
            onClick={() => setChoosing((v) => !v)}
            className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-xs font-semibold text-amber-300 ring-1 ring-inset ring-amber-400/40 hover:bg-amber-500/10 sm:min-h-9"
          >
            <HelpCircle size={13} aria-hidden /> {choosing ? "Hide the list" : "Which one do I use?"}
          </button>
          <Link
            href="/learn/?lesson=scalp-start-here"
            className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-xs font-semibold text-sky-300 ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 sm:min-h-9"
            title="A short guide to every tab, in plain words (PDF on the Learn page)"
          >
            <BookOpen size={13} aria-hidden /> Start here (guide)
          </Link>
          </div>
        </div>
        {choosing ? (
          <div className="mt-3 grid gap-3 border-t border-white/10 pt-3 md:grid-cols-2 2xl:grid-cols-4">
            {TAB_GROUPS.map((g) => (
              <div key={g.id}>
                <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-400">
                  {g.label} <span className="font-normal normal-case text-slate-500">· {g.when}</span>
                </p>
                <ul className="mt-1 space-y-1">
                  {TABS.filter((t) => t.group === g.id).map((t) => (
                    <li key={t.id}>
                      <button
                        type="button"
                        onClick={() => {
                          onTab(t.id);
                          setChoosing(false);
                        }}
                        className={clsx(
                          "w-full rounded-md px-2 py-1.5 text-left text-xs leading-snug hover:bg-white/5",
                          t.id === tab ? "bg-accentSky/10 text-slate-100" : "text-slate-300"
                        )}
                      >
                        {t.ask} <span className="font-semibold text-accentSky">→ {t.label}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        ) : null}
      </div>
    </nav>
  );
}
