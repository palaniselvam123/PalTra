"use client";

import clsx from "clsx";
import { Check, FlaskConical, Loader2, Play, RotateCcw, Square, Trash2, Wand2 } from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ScanListPicker, resolveScanSymbols, useScanLists, type ScanList } from "@/components/Scalp/ScanLists";
import { SortTh, useSort } from "@/components/Terminal/sortable";
import { num, pct } from "@/lib/format";
import { labEntryTime, labIsUs, labMoney as money, labTime, setLabMarket } from "@/lib/labCurrency";
import {
  ApiError,
  smaApi,
  type LabAutoArmBody,
  type StrategyLabCapital,
  type StrategyLabChoice,
  type StrategyLabJob,
  type StrategyLabJudge,
  type StrategyLabNumberValue,
  type StrategyLabRecommend,
  type StrategyLabResult,
  type StrategyLabRules,
  type StrategyLabStop,
  type StrategyLabView,
  type UsScanList,
} from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";
import { lastClosedWeekdays } from "@/lib/tradingDays";
import { NewTag } from "@/components/ui/NewTag";
import { handToWalkForward, plainChanges } from "@/lib/walkForwardHandover";
import { settingLabel } from "@/lib/settingLabels";
import { GuideBar } from "./GuideBar";
import { LabIndicators, isIndicatorRule } from "./LabIndicators";
import { LabNumbers } from "./LabNumbers";
import { DEFAULT_LAB_ARM, LabArmedList, LabAutoArmPick } from "./LabAutoArmPick";
import { TRADE_LIST_MAX } from "@/lib/limits";

/**
 * Strategy lab (backend strategy_lab.py): tick the entry checks, exits and stop and watch the P&L change at once.
 * One run reads the picked stocks' past days (candles cached) into a table of base trades (SMA crosses) with every
 * rule's answer already in it; each click then re-adds that table on the server in milliseconds. "What each rule
 * adds" toggles every rule one at a time against the current choice. Practice money, read-only, nothing is armed;
 * the replay is the proof, this is the sieve. No order path.
 */
const POLL_MS = 2500;
const DAYS = [1, 2, 3, 5, 10, 15, 20, 30];
const BOTS = [1, 2, 3, 4];
const LAB_CANDLES = [1, 2, 3, 5, 10, 15];
// Every 5 minutes up to 10:30 (owner's request: skip the opening candles, e.g. enter only from 09:45), then every 15.
const TIMES = [
  ...Array.from({ length: 15 }, (_, k) => 9 * 60 + 20 + k * 5),
  ...Array.from({ length: 20 }, (_, k) => 10 * 60 + 45 + k * 15),
].map((m) => `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`);
const EMPTY: StrategyLabChoice = { entries: [], exits: ["cross"], stop: "ATR", targets: [], entry_from: "09:20", entry_to: "15:30", qty: 0, symbols: [], margin_pct: 20, source: "CROSS", stack_gap: 0.05, stack_fresh: 0, trade_loss_rs: 0, fib_pull: false, hold_days: 0 };
const STACK_GAPS = [0, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5];
/** Sent as the stock list when every stock is unticked: matches no stock, so nothing is traded. */
const NO_STOCK = "-";
const US_STORE = "sma.lab.us.v1";
const US_LAB_LISTS: readonly [UsScanList, string][] = [
  ["sp100", "S&P 100"],
  ["funds", "Index funds (SPY, QQQ, DIA, IWM)"],
  ["desk", "US desk's stocks"],
];
const parseUsTickers = (text: string) =>
  Array.from(new Set(text.toUpperCase().split(/[\s,;]+/).map((x) => x.trim()).filter((x) => /^[A-Z][A-Z0-9.\-]{0,9}$/.test(x))));
/** The last `n` weekdays before today in New York (a US day is read once it has closed; today never counts). */
function lastNyWeekdays(n: number): string[] {
  const ny = new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  const d = new Date(`${ny}T12:00:00Z`);
  const out: string[] = [];
  while (out.length < n) {
    d.setUTCDate(d.getUTCDate() - 1);
    const wd = d.getUTCDay();
    if (wd !== 0 && wd !== 6) out.unshift(d.toISOString().slice(0, 10));
  }
  return out;
}

const sameChoice = (a: StrategyLabChoice, b: StrategyLabChoice) =>
  JSON.stringify([a.entries, a.exits, a.stop, a.targets, a.entry_from, a.entry_to, a.qty, a.symbols ?? [], a.margin_pct ?? 20, a.source ?? "CROSS", a.stack_gap ?? 0.05, a.stack_fresh ?? 0, a.trade_loss_rs ?? 0, a.stack_widen ?? null, Boolean(a.fib_pull), a.hold_days ?? 0]) ===
  JSON.stringify([b.entries, b.exits, b.stop, b.targets, b.entry_from, b.entry_to, b.qty, b.symbols ?? [], b.margin_pct ?? 20, b.source ?? "CROSS", b.stack_gap ?? 0.05, b.stack_fresh ?? 0, b.trade_loss_rs ?? 0, b.stack_widen ?? null, Boolean(b.fib_pull), b.hold_days ?? 0]);

const hhmm = (ts: number) => labTime(ts);

export function StrategyLab({ armed, onArmMany }: { armed: Map<string, string[]>; onArmMany?: (symbols: string[]) => void }) {
  const [lists, setLists] = useScanLists("sma.lab.lists", ["armed"]);
  const [days, setDays] = useState(10);
  const [bot, setBot] = useState(1);
  const [label, setLabel] = useState("");
  const [minutes, setMinutes] = useState(0);
  // Which stocks: the picked lists all day, or each day only the Trend quality auto-arm's picks (the lists = what it reads).
  const [pickBy, setPickBy] = useState<"LISTS" | "AUTOARM">("LISTS");
  // NSE stocks or US stocks (Alpaca's prices, New York's clock, dollars; read-only), kept per browser.
  const [market, setMarket] = useState<"NSE" | "US">("NSE");
  const [usLists, setUsLists] = useState<UsScanList[]>(["sp100"]);
  const [usTyped, setUsTyped] = useState("");
  const [usDollars, setUsDollars] = useState(1000);
  useEffect(() => {
    try {
      const raw = JSON.parse(localStorage.getItem(US_STORE) || "{}");
      if (raw.market === "US") setMarket("US");
      if (Array.isArray(raw.lists)) setUsLists(raw.lists.filter((x: unknown) => US_LAB_LISTS.some(([k]) => k === x)));
      if (typeof raw.typed === "string") setUsTyped(raw.typed);
      if (Number(raw.dollars) >= 10) setUsDollars(Number(raw.dollars));
    } catch {
      /* private mode */
    }
  }, []);
  useEffect(() => {
    try {
      localStorage.setItem(US_STORE, JSON.stringify({ market, lists: usLists, typed: usTyped, dollars: usDollars }));
    } catch {
      /* private mode */
    }
  }, [market, usLists, usTyped, usDollars]);
  const [armRule, setArmRule] = useState<LabAutoArmBody>(DEFAULT_LAB_ARM);
  const [view, setView] = useState<StrategyLabView | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [job, setJob] = useState<StrategyLabJob | null>(null);
  const [choice, setChoice] = useState<StrategyLabChoice>(EMPTY);
  const [result, setResult] = useState<StrategyLabResult | null>(null);
  const [rec, setRec] = useState<StrategyLabRecommend | null>(null);
  const [judge, setJudge] = useState<StrategyLabJudge>("ROC");
  const [recFor, setRecFor] = useState<StrategyLabChoice | null>(null);
  const [busy, setBusy] = useState(false);
  const [evaluating, setEvaluating] = useState(false);
  const [recBusy, setRecBusy] = useState(false);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  // "Backtest this in the replay": every other strategy setting back to its default first (off = only the switches).
  const [resetFirst, setResetFirst] = useState(false);
  const [applyBot, setApplyBot] = useState(0); // 0 = the run's own bot
  const [show, setShow] = useState<"pick" | "stocks" | "days" | "trades" | "reasons">("stocks");
  // Every stock's P&L with the same rules but all stocks in (the Stocks tab shows it for unticked ones too).
  const [allStocks, setAllStocks] = useState<StrategyLabResult["per_stock"] | null>(null);
  const latest = useRef(0);
  // A re-read from the Numbers panel keeps the ticked rules: the new run opens on them instead of the bot's own.
  const keepChoice = useRef<StrategyLabChoice | null>(null);

  const rules: StrategyLabRules | null = view?.rules ?? null;
  // Rules this run was read without (older runs): greyed and left out of "What does each rule add?".
  const missingRules = useMemo(() => new Set(result?.missing ?? []), [result]);

  const loadView = useCallback(async () => {
    try {
      setView(await smaApi.strategyLab());
    } catch {
      /* the server may be waking up */
    }
  }, []);
  useEffect(() => {
    void loadView();
  }, [loadView]);
  useEffect(() => {
    if (!view?.running) return;
    const id = setInterval(() => void loadView(), POLL_MS);
    return () => clearInterval(id);
  }, [view?.running, loadView]);

  // A finished run opens itself once.
  const lastDone = useRef<string | null>(null);
  useEffect(() => {
    const done = view?.jobs.find((j) => j.status === "DONE" || j.status === "STOPPED");
    if (!done || view?.running) return;
    if (openId === null && lastDone.current !== done.id) {
      lastDone.current = done.id;
      setOpenId(done.id);
    }
  }, [view, openId]);

  // Opening a run: its own choice (the bot's switches) evaluated by the server.
  useEffect(() => {
    if (!openId) {
      setJob(null);
      setResult(null);
      setRec(null);
      return;
    }
    let alive = true;
    setEvaluating(true);
    smaApi
      .strategyLabJob(openId)
      .then((v) => {
        if (!alive) return;
        setJob(v.job);
        const kept = keepChoice.current;
        keepChoice.current = null;
        setChoice(kept ?? { ...EMPTY, ...(v.job.choice ?? {}) });
        setResult(v.result);
        setAllStocks(v.result.per_stock);
        setRec(null);
        setRecFor(null);
        if (kept) void evaluateRef.current(kept);
      })
      .catch((e: unknown) => alive && setNote({ ok: false, text: e instanceof Error ? e.message : "Could not open the run" }))
      .finally(() => alive && setEvaluating(false));
    return () => {
      alive = false;
    };
  }, [openId]);

  // Every change of the choice is evaluated at once; the last answer wins.
  const evaluate = useCallback(
    async (next: StrategyLabChoice) => {
      if (!openId) return;
      const mine = ++latest.current;
      setEvaluating(true);
      try {
        const filtered = (next.symbols ?? []).length > 0;
        const [v, all] = await Promise.all([
          smaApi.strategyLabEvaluate(openId, next),
          filtered ? smaApi.strategyLabEvaluate(openId, { ...next, symbols: [] }) : Promise.resolve(null),
        ]);
        if (mine === latest.current) {
          setResult(v);
          setAllStocks(all ? all.per_stock : v.per_stock);
        }
      } catch (e: unknown) {
        if (mine === latest.current) setNote({ ok: false, text: e instanceof Error ? e.message : "Could not evaluate" });
      } finally {
        if (mine === latest.current) setEvaluating(false);
      }
    },
    [openId]
  );
  const evaluateRef = useRef(evaluate);
  evaluateRef.current = evaluate;
  const change = (next: StrategyLabChoice) => {
    setChoice(next);
    void evaluate(next);
  };
  const toggle = (kind: "entries" | "exits" | "targets", name: string) => {
    const set = new Set(choice[kind]);
    if (set.has(name)) set.delete(name);
    else set.add(name);
    change({ ...choice, [kind]: Array.from(set) });
  };
  const setAll = (kind: "entries" | "exits" | "targets", names: string[]) => change({ ...choice, [kind]: names });

  const run = async () => {
    if (market === "US") return runUs();
    const range = lastClosedWeekdays(days);
    setBusy(true);
    setNote(null);
    try {
      const symbols = (await resolveScanSymbols(lists as ScanList[], armed.keys())).slice(0, 250);
      if (!symbols.length) throw new Error("No stocks in the picked lists.");
      const auto = pickBy === "AUTOARM";
      const v = await smaApi.strategyLabStart({
        symbols, date: range[0], end_date: range[range.length - 1], bot, label, minutes: minutes || undefined,
        auto_arm: auto ? armRule : undefined,
      });
      setView(v);
      setOpenId(null);
      lastDone.current = null;
      setNote({
        ok: true,
        text: `${auto ? `Finding each day's auto-arm picks among ${symbols.length} stock(s), then reading their trades from the arm minute; ` : "Reading "}${auto ? "" : `${symbols.length} stock(s), `}${range[0]} → ${range[range.length - 1]}, with Bot ${bot}'s numbers${minutes ? ` on ${minutes}-minute candles` : ""}. The first read of a day downloads its candles (a second or two a stock); days read before come from the cache.`,
      });
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start" });
    } finally {
      setBusy(false);
    }
  };
  /** A US read: the ticked US lists and typed tickers, the last N New York weekdays before today, whole shares of the
   * dollar amount. The server drops US holidays. */
  const runUs = async () => {
    const range = lastNyWeekdays(days);
    setBusy(true);
    setNote(null);
    try {
      const typed = parseUsTickers(usTyped);
      if (!typed.length && !usLists.length) throw new Error("Tick a US list or type some tickers (for example AAPL, MSFT).");
      const v = await smaApi.strategyLabStart({
        symbols: typed, us_lists: usLists, market: "US", dollars: usDollars,
        date: range[0], end_date: range[range.length - 1], bot, label, minutes: minutes || undefined,
      });
      setView(v);
      setOpenId(null);
      lastDone.current = null;
      setNote({
        ok: true,
        text: `Reading ${v.job.symbols.length} US stock(s), ${range[0]} → ${range[range.length - 1]} (New York dates), with Bot ${bot}'s strategy${minutes ? ` on ${minutes}-minute candles` : ""} and $${usDollars.toLocaleString("en-US")} a trade. The first read of a day downloads its bars from Alpaca; days read before come from the cache.`,
      });
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start" });
    } finally {
      setBusy(false);
    }
  };
  // The Numbers panel: the same stocks, days, bot and candle read again with the lab's numbers ({} = the bot's own).
  const rereadWith = async (numbers: Record<string, StrategyLabNumberValue>) => {
    if (!job) return;
    if (job.pick && !job.arm_body) {
      setNote({ ok: false, text: "This auto-arm run was read before the lab kept its pick settings: start it again from the form above." });
      return;
    }
    setBusy(true);
    setNote(null);
    try {
      const n = Object.keys(numbers).length;
      const v = await smaApi.strategyLabStart({
        symbols: job.symbols,
        date: job.first,
        end_date: job.last,
        bot: job.bot,
        label: job.label || (n ? `lab numbers (${n})` : ""),
        minutes: job.minutes || undefined,
        auto_arm: job.arm_body ?? undefined,
        numbers,
        ...(job.market === "US" ? { market: "US" as const, dollars: job.us_dollars } : {}),
      });
      keepChoice.current = choice;
      setView(v);
      setOpenId(null);
      lastDone.current = null;
      setNote({ ok: true, text: n ? `Reading the same ${job.symbols.length} stock(s) and days again with ${n} lab number(s). Bot ${job.bot}'s Settings are not changed.` : `Reading the same stocks and days again with Bot ${job.bot}'s own numbers.` });
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start" });
    } finally {
      setBusy(false);
    }
  };
  const stop = async () => {
    try {
      setView(await smaApi.strategyLabStop());
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not stop" });
    }
  };
  const resume = async (j: StrategyLabJob, force = false) => {
    setBusy(true);
    try {
      const v = await smaApi.strategyLabResume(j.id, force);
      setView(v);
      setOpenId(null);
      lastDone.current = null;
      const left = v.job.left ?? j.left ?? 0;
      setNote({ ok: true, text: `Carrying on from where it stopped: ${left} stock(s) left to read; the ${(j.read?.length ?? 0).toLocaleString("en-IN")} already read are kept.` });
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Could not resume";
      if (!force && e instanceof ApiError && e.status === 409 && /settings changed/i.test(msg)) {
        if (window.confirm(`${msg}\n\nOK = resume anyway with the settings now. Cancel = leave it.`)) {
          setBusy(false);
          return resume(j, true);
        }
      }
      setNote({ ok: false, text: msg });
    } finally {
      setBusy(false);
    }
  };
  const remove = async (id: string) => {
    if (!window.confirm("Delete this run's table? The cached candles stay, so running it again is quick.")) return;
    try {
      setView(await smaApi.strategyLabDelete(id));
      if (openId === id) setOpenId(null);
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not delete" });
    }
  };
  const recommend = async () => {
    if (!openId) return;
    setRecBusy(true);
    try {
      setRec(await smaApi.strategyLabRecommend(openId, choice, judge));
      setRecFor(choice);
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not work out the rules" });
    } finally {
      setRecBusy(false);
    }
  };
  const useBest = () => {
    if (!rec) return;
    change({ ...choice, ...rec.best.choice });
  };

  /** Save this choice's switches on a bot, no replay: the bot then trades them on its next signals (PAPER or LIVE as it
   * is). A LIVE bot asks first; a backtest playing on that bot is stopped only when the person says so. */
  const applyToBot = async () => {
    if (!job) return;
    const target = applyBot || job.bot;
    const what = resetFirst
      ? `Reset Bot ${target}'s other strategy settings to their defaults, then put on these switches and the numbers the lab read (SMAs, stop, filter ranges, quantity, candle).`
      : `Save these switches on Bot ${target} (its numbers and every other setting stay as they are).`;
    const text = `${what}\n\nNo replay starts and no order is placed: the bot uses them from its next signal on its armed stocks. The Trade list, PAPER/LIVE, name and per-stock settings stay; the old settings stay in Settings → Strategy → Saved strategies & history.`;
    if (!window.confirm(text)) return;
    setBusy(true);
    const body = { ...choice, reset: resetFirst, to_bot: target };
    const send = (extra: { confirm_live?: boolean; stop_replay?: boolean }) => smaApi.strategyLabApply(job.id, { ...body, ...extra });
    try {
      let extra: { confirm_live?: boolean; stop_replay?: boolean } = {};
      for (let i = 0; i < 3; i++) {
        try {
          await send(extra);
          refreshNotPlayed(job.id);
          setNote({
            ok: true,
            text: `${resetFirst ? "Reset and saved" : "Saved"} on Bot ${target}. No replay started. Arm the stocks (the Stocks tab's Arm ticked) and Start the bot in the terminal; it trades them on its next signals.`,
          });
          return;
        } catch (e: unknown) {
          const msg = e instanceof Error ? e.message : "";
          if (/is LIVE/i.test(msg) && !extra.confirm_live) {
            if (!window.confirm(`Bot ${target} is LIVE: its next trades use real money with these settings. Change its settings?`)) return;
            extra = { ...extra, confirm_live: true };
          } else if (/backtest is playing/i.test(msg) && !extra.stop_replay) {
            if (!window.confirm(`Bot ${target}'s backtest is playing and reads its settings each day. Stop that backtest and save?`)) return;
            extra = { ...extra, stop_replay: true };
          } else throw e;
        }
      }
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not save on the bot" });
    } finally {
      setBusy(false);
    }
  };

  /** "Will a backtest match this?" again from the bot's settings now (after they were changed here). */
  const refreshNotPlayed = (id: string) => {
    smaApi
      .strategyLabNotPlayed(id)
      .then((v) => setJob((cur) => (cur && cur.id === id ? { ...cur, not_played: v.not_played } : cur)))
      .catch(() => undefined);
  };

  /** Save this choice's switches on the bot and start the real replay on the same stocks and days. */
  const backtest = async () => {
    if (!job || !result) return;
    const target = job.bot as 1 | 2 | 3 | 4;
    const picked = (choice.symbols ?? []).filter((x) => x !== NO_STOCK);
    const stocks = picked.length ? picked : job.symbols;
    const what = resetFirst
      ? `Reset Bot ${target}'s other strategy settings to their defaults, then put on these switches and the numbers the lab read (SMAs, stop, filter ranges, quantity, candle). The Trade list, PAPER/LIVE, name and per-stock settings stay.`
      : `Save these switches on Bot ${target} (its numbers and every other setting stay as they are).`;
    const which = job.pick
      ? `the auto-arm backtest (the same Trend quality rule arms each stock at its minute among the run's ${job.symbols.length} stock(s))`
      : `${stocks.length} stock(s)${picked.length ? " (the ticked ones)" : ""}`;
    const text = `${what}\n\nThen replay ${which}, ${job.first} → ${job.last}, through the real bot? Practice money; no order is sent. The old settings stay in Settings → Strategy → Saved strategies & history.`;
    if (!window.confirm(text)) return;
    setBusy(true);
    try {
      // The lab writes these settings on the bot before it replays, and a playing backtest reads the bot's settings
      // each day, so this one cannot wait in the queue: stop the other or cancel.
      const g = await gateBacktest(target, {
        label: `Strategy lab backtest, ${job.first} → ${job.last}`,
        noQueue:
          "The Strategy lab saves these settings on the bot before it replays, and the backtest playing now reads the bot's settings each day, so this one cannot wait in the queue: stop the other one, or cancel and try when it has finished.",
      });
      if (g !== "go") {
        setNote({ ok: false, text: gateNote(g, target) ?? "" });
        return;
      }
      await smaApi.strategyLabApply(job.id, { ...choice, reset: resetFirst, stop_replay: true });
      refreshNotPlayed(job.id);
      if (job.pick) {
        // Auto-arm picks: the real auto-arm backtest with the same rule, so the bot arms each stock at its minute.
        const r = job.pick as Record<string, unknown>;
        await smaApi.replayAutoArm({
          date: job.first, end_date: job.last, universe: job.symbols, source: "TREND",
          first: String(r.first), last: String(r.last), every_min: Number(r.every_min), minutes: Number(r.minutes),
          candles: r.candles === "HA" ? "HA" : "NORMAL", skip_candles: Number(r.skip_candles ?? 0),
          min_checks: Number(r.min_checks), side: r.side as "BOTH" | "UP" | "DOWN", stack: Boolean(r.stack),
          widen: Number(r.widen ?? 0), third: Number(r.third ?? 50), max_day: Number(r.max_day),
          price_min: Number(r.price_min ?? 0), price_max: Number(r.price_max ?? 0), force_strong: false, force_pressure: false,
          bot: target, speed: 300, play_handoffs: true, origin: "strategy_lab",
          day_cap: false, // the lab counts every trade, so its proof does too
        });
      } else await smaApi.replayStart(job.first, "09:15", 300, job.last, stocks, target, false, true, "strategy_lab", { day_cap: false });
      setNote({
        ok: true,
        text: `${resetFirst ? "Reset and saved" : "Saved"} on Bot ${target} and started the replay. Its trades build up in the terminal's Backtests tab; compare them with the lab's ${result.totals.trades} trade(s) and ${money(result.totals.gross, true)}.`,
      });
    } catch (e: unknown) {
      setNote({ ok: false, text: e instanceof Error ? e.message : "Could not start the replay" });
    } finally {
      setBusy(false);
    }
  };

  const exportCsv = () => {
    if (!result?.trades) return;
    const head = ["symbol", "day", "side", "entry_time", "entry_price", "exit_time", "exit_price", "reason", "qty", "gross", "net", "charges", "best", "worst"];
    const rows = result.trades.map((t) =>
      [t.symbol, t.day, t.side, hhmm(t.entry_ts), t.entry_price, hhmm(t.exit_ts), t.exit_price, t.reason, t.qty, t.gross, t.net, t.charges, t.best, t.worst].join(",")
    );
    const blob = new Blob([[head.join(","), ...rows].join("\n")], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `strategy-lab-${job?.first ?? ""}-${job?.last ?? ""}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  const select = "rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200";
  setLabMarket(job?.market); // every number and time below in the open run's currency and clock
  const usRun = labIsUs();
  const current = view?.current;
  const running = Boolean(view?.running);
  const recStale = rec && recFor && !sameChoice(recFor, choice);

  return (
    <section className="space-y-4 rounded-xl border border-slate-800 bg-card p-4">
      <div>
        <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold">
          <FlaskConical size={15} className="text-accentSky" /> Strategy lab: which checks and exits make money?
        </h2>
        <p className="max-w-3xl text-xs text-slate-500">
          One run reads your stocks&apos; past days once and keeps every SMA cross as a trade with every rule&apos;s answer already
          worked out. Then tick a check, an exit or a stop and the P&amp;L changes at once — no replay. It works on closed candles
          (stops on the minute&apos;s high / low), so it is a sieve, not the bot: find the switches that help here, then press
          &quot;Backtest this in the replay&quot; to prove them through the real bot. Practice money; nothing is armed, no order is sent.
        </p>
          <GuideBar lesson="scalp-strategy-lab" terms={["cross", "backtest", "stop", "trail", "target", "vwap", "rsi", "adx", "bollinger", "supertrend", "ema", "macd", "cvd", "slope", "pnl_before", "profit_factor", "drawdown"]} className="mt-2" />
      </div>

      {/* Run */}
      <div className="flex flex-wrap items-center gap-2 text-xs" role="radiogroup" aria-label="Market to read">
        <span className="text-slate-400">Market</span>
        {(["NSE", "US"] as const).map((m) => (
          <button
            key={m}
            type="button"
            role="radio"
            aria-checked={market === m}
            disabled={running}
            onClick={() => setMarket(m)}
            className={clsx(
              "min-h-9 rounded-md px-3 font-semibold ring-1 ring-inset",
              market === m ? "bg-accentSky text-on-accent ring-accentSky" : "text-slate-300 ring-slate-600 hover:bg-slate-800"
            )}
          >
            {m === "NSE" ? "NSE stocks" : "US stocks"}
          </button>
        ))}
        <NewTag id="lab-us-stocks" />
        {market === "US" && (
          <span className="max-w-xl text-slate-500">
            The bot&apos;s strategy on US stocks: Alpaca&apos;s 1-minute bars (the key saved on the US desk page), New York time,
            dollars and US charges. For reading only: a US run cannot be put on a bot or replayed.
          </span>
        )}
      </div>
      <div className="flex flex-wrap items-end gap-3 text-xs text-slate-400">
        {market === "US" ? (
          <>
            <div className="flex flex-col gap-1">
              <span>US stocks</span>
              <span className="flex flex-wrap gap-2">
                {US_LAB_LISTS.map(([k, text]) => (
                  <label key={k} className="inline-flex items-center gap-1 text-slate-300">
                    <input
                      type="checkbox"
                      checked={usLists.includes(k)}
                      disabled={running}
                      onChange={(e) => setUsLists((cur) => (e.target.checked ? [...cur, k] : cur.filter((x) => x !== k)))}
                    />
                    {text}
                  </label>
                ))}
              </span>
            </div>
            <label className="flex flex-col gap-1">
              Tickers (optional)
              <input value={usTyped} onChange={(e) => setUsTyped(e.target.value)} className={clsx(select, "w-48")} placeholder="AAPL, MSFT, NVDA" disabled={running} />
            </label>
            <label className="flex flex-col gap-1">
              $ a trade
              <input
                type="number"
                min={10}
                step={100}
                value={usDollars}
                onChange={(e) => setUsDollars(Math.max(10, Number(e.target.value) || 1000))}
                className={clsx(select, "w-24")}
                disabled={running}
                title="Each trade buys or sells whole shares of this many dollars."
              />
            </label>
          </>
        ) : (
        <>
        <div className="flex flex-col gap-1">
          <span>
            Which stocks <NewTag id="lab-auto-arm" />
          </span>
          <span role="group" aria-label="Which stocks" className="inline-flex overflow-hidden rounded-md border border-slate-700">
            {(
              [
                ["LISTS", "The lists, all day"],
                ["AUTOARM", "Auto-arm: Trend quality picks"],
              ] as const
            ).map(([key, text]) => (
              <button
                key={key}
                type="button"
                aria-pressed={pickBy === key}
                disabled={running}
                onClick={() => setPickBy(key)}
                className={clsx("min-h-8 px-2", pickBy === key ? "bg-accentSky text-on-accent font-semibold" : "text-slate-300 hover:bg-white/5")}
              >
                {text}
              </button>
            ))}
          </span>
        </div>
        <label className="flex flex-col gap-1">
          {pickBy === "AUTOARM" ? "Stocks the rule reads" : "Stocks"}
          <ScanListPicker value={lists as ScanList[]} onChange={setLists} disabled={running} />
        </label>
        </>
        )}
        <label className="flex flex-col gap-1">
          Last
          <select value={days} onChange={(e) => setDays(Number(e.target.value))} className={select} disabled={running}>
            {DAYS.map((d) => (
              <option key={d} value={d}>
                {d} trading day{d === 1 ? "" : "s"}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          {market === "US" ? "Strategy from" : "Numbers from"}
          <select value={bot} onChange={(e) => setBot(Number(e.target.value))} className={select} disabled={running}>
            {BOTS.map((b) => (
              <option key={b} value={b}>
                Bot {b}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          Candle
          <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} className={select} disabled={running} title="The candle every stock is read on. Bot's own = the bot's candle setting.">
            <option value={0}>Bot&apos;s own</option>
            {LAB_CANDLES.map((m) => (
              <option key={m} value={m}>
                {m} minute{m === 1 ? "" : "s"}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          Name (optional)
          <input value={label} onChange={(e) => setLabel(e.target.value)} className={clsx(select, "w-40")} placeholder="e.g. Nifty 50, 5-min" maxLength={60} />
        </label>
        {running ? (
          <button type="button" onClick={stop} className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-rose-600/80 px-3 text-xs font-semibold text-white hover:bg-rose-600">
            <Square size={13} /> Stop
          </button>
        ) : (
          <button type="button" onClick={run} disabled={busy} className="inline-flex min-h-9 items-center gap-1.5 rounded-md bg-accentSky px-3 text-xs font-semibold text-slate-900 hover:bg-sky-300 disabled:opacity-50">
            {busy ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />} Read the days
          </button>
        )}
        {running && current && (
          <span className="inline-flex items-center gap-1.5 text-slate-300">
            <Loader2 size={13} className="animate-spin" />{" "}
            {current.phase === "load"
              ? `Reading candles: ${current.done} of ${current.total} stocks`
              : current.phase === "pick"
                ? `Finding the auto-arm picks: day ${current.done} of ${current.total}`
                : `${current.done} of ${current.total} stocks, ${current.trades.toLocaleString("en-IN")} trades so far`}
          </span>
        )}
      </div>
      {pickBy === "AUTOARM" && market === "NSE" && <LabAutoArmPick value={armRule} onChange={setArmRule} disabled={running} />}
      {note && <p className={clsx("text-xs", note.ok ? "text-accentSky" : "text-amber-300")}>{note.text}</p>}

      {/* Runs */}
      {view && view.jobs.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-slate-500">Runs:</span>
          {view.jobs.map((j) => (
            <span key={j.id} className={clsx("inline-flex items-center gap-1 rounded-md border px-2 py-1", openId === j.id ? "border-accentSky text-accentSky" : "border-slate-700 text-slate-300")}>
              <button type="button" onClick={() => j.status !== "RUNNING" && setOpenId(j.id)} className="hover:underline" title={`${j.symbols.length} stocks, Bot ${j.bot}, ${j.trades} trades, ${j.status}`}>
                {j.label || `${j.symbols.length} stocks`} · {j.first === j.last ? j.first : `${j.first} → ${j.last}`} · Bot {j.bot}
                {j.minutes ? ` · ${j.minutes}-min` : ""}
                {j.pick ? " · auto-arm picks" : ""}
                {j.market === "US" ? " · US" : ""}
                {j.status !== "DONE" && (
                  <span className={clsx("ml-1", j.status === "INTERRUPTED" ? "text-amber-300" : "text-slate-500")} title={j.why ?? undefined}>
                    ({j.status.toLowerCase()}{j.resumable && j.left ? `, ${j.left} left` : ""})
                  </span>
                )}
              </button>
              {j.resumable && !running && (
                <button
                  type="button"
                  onClick={() => resume(j)}
                  disabled={busy}
                  className="inline-flex items-center gap-0.5 rounded px-1 text-amber-300 hover:bg-amber-500/10 hover:text-amber-200 disabled:opacity-50"
                  title={`${j.why ?? "It stopped before every stock was read."} Resume reads only the ${j.left} stock(s) left; the ones read are kept.`}
                  aria-label={`Resume this run (${j.left} stocks left)`}
                >
                  <RotateCcw size={12} /> Resume <NewTag id="lab-resume" link={false} />
                </button>
              )}
              {j.status !== "RUNNING" && (
                <button type="button" onClick={() => remove(j.id)} className="text-slate-500 hover:text-rose-300" aria-label="Delete this run">
                  <Trash2 size={12} />
                </button>
              )}
            </span>
          ))}
        </div>
      )}

      {job && rules && (
        <>
          {job.errors.length > 0 && (
            <p className="text-xs text-amber-300">
              {job.errors.length} stock(s) could not be read: {job.errors.slice(0, 6).map((e) => `${e.symbol} (${e.error})`).join("; ")}
              {job.errors.length > 6 ? " …" : ""}
            </p>
          )}

          {job.picks ? <LabArmedList picks={job.picks} /> : null}

          {/* Rules */}
          <BestFound
            rec={rec}
            stale={Boolean(recStale)}
            judge={judge}
            onJudge={(j) => setJudge(j)}
            busy={recBusy}
            onFind={recommend}
            onUse={useBest}
          />
          <NotPlayed job={job} />
          {usRun ? (
            <p className="rounded-md bg-sky-500/10 px-3 py-2 text-xs text-sky-200 ring-1 ring-inset ring-sky-400/30">
              US stocks: times are New York time, money is dollars ({money(job.us_dollars ?? 1000)} a trade, whole shares) and the
              charges are the SEC fee and FINRA&apos;s fee on the sell. {result?.us_off?.length ?? 0} rules read NSE&apos;s own clock
              or Groww&apos;s executed volume (the opening range, fresh trend, executed volume, smart stop, staged stop plan, day
              high / low target), so they are greyed below. Entries start 09:35; the cut-off and square-off sit as far before the
              16:00 close as the bot&apos;s are before 15:30. &quot;Enter between&quot; shows New York times.
            </p>
          ) : missingRules.size ? (
            <p className="rounded-md bg-amber-500/10 px-3 py-2 text-xs text-amber-200 ring-1 ring-inset ring-amber-400/30">
              This run was read before the lab knew {missingRules.size} of its rules (greyed below), so they are left out of
              &quot;What does each rule add?&quot;. Press &quot;Read the days&quot; again with the same stocks and days to
              include them (the candles are cached, so it is quick).
            </p>
          ) : null}
          <EntrySource
            choice={choice}
            gaps={rules.stack_gaps ?? STACK_GAPS}
            lines={result?.stack_lines ?? null}
            widen={result?.stack_widen ?? null}
            widens={result?.stack_widens ?? null}
            stale={Boolean(result?.stack_missing)}
            select={select}
            onChange={change}
          />
          <LabIndicators
            catalog={rules.indicators ?? []}
            entries={choice.entries}
            exits={choice.exits}
            missing={missingRules}
            onToggle={toggle}
            onUse={(entries) => change({ ...choice, entries })}
            onClear={() => change({ ...choice, entries: choice.entries.filter((n) => !isIndicatorRule(n)), exits: choice.exits.filter((n) => !isIndicatorRule(n)) })}
            rec={rec?.indicators ?? null}
            stale={Boolean(recStale)}
            busy={recBusy}
            onFind={recommend}
          />
          <div className="grid gap-3 lg:grid-cols-[1fr_1fr_auto]">
            {/* The chart indicators have their own card above: these two boxes list the bot's own rules, and their
                Select all / Clear leave the indicator ticks alone. */}
            <RuleBox title="Checks before entering" hint="A trade is taken only when every ticked check agrees at the signal candle." kind="entry" missing={missingRules} rules={rules.entries.filter((r) => !isIndicatorRule(r.name))} picked={choice.entries.filter((n) => !isIndicatorRule(n))} onToggle={(n) => toggle("entries", n)} onAll={() => setAll("entries", [...rules.entries.map((r) => r.name).filter((n) => !isIndicatorRule(n)), ...choice.entries.filter(isIndicatorRule)])} onNone={() => setAll("entries", choice.entries.filter(isIndicatorRule))} />
            <RuleBox title="Exits" hint="The trade ends at the earliest ticked exit, the stop, a target or the square-off." kind="exit" missing={missingRules} rules={rules.exits.filter((r) => !isIndicatorRule(r.name))} picked={choice.exits.filter((n) => !isIndicatorRule(n))} onToggle={(n) => toggle("exits", n)} onAll={() => setAll("exits", [...rules.exits.map((r) => r.name).filter((n) => !isIndicatorRule(n)), ...choice.exits.filter(isIndicatorRule)])} onNone={() => setAll("exits", choice.exits.filter(isIndicatorRule))} />
            <div className="space-y-3 rounded-lg border border-slate-800 bg-base/60 p-3 text-xs">
              <div>
                <div className="mb-1 font-semibold text-slate-200">Stop</div>
                {rules.stops.map((r) => (
                  <label key={r.name} className="flex items-center gap-2 py-0.5 text-slate-300">
                    <input
                      type="radio"
                      name="lab-stop"
                      checked={choice.stop === r.name}
                      disabled={missingRules.has(`stop:${r.name}`) && choice.stop !== r.name}
                      onChange={() => change({ ...choice, stop: r.name as StrategyLabStop })}
                    />
                    <RuleLabel id={`stop:${r.name}`} label={r.label} missing={missingRules} />
                  </label>
                ))}
                <label
                  className="mt-2 block text-slate-300"
                  title="The bot's loss limit per trade: a trade closes once its loss before charges (points against it × quantity) reaches this amount; a winner is never touched. Works next to the stop above; whichever comes first closes. 0 = off."
                >
                  <span className="flex items-center gap-1">
                    Loss limit per trade (₹) <NewTag id="lab-trade-loss" />
                  </span>
                  <input
                    type="number"
                    min={0}
                    step={500}
                    value={choice.trade_loss_rs ?? 0}
                    disabled={missingRules.has("loss_limit") && !(choice.trade_loss_rs ?? 0)}
                    onChange={(e) => change({ ...choice, trade_loss_rs: Math.max(0, Number(e.target.value) || 0) })}
                    className={clsx(select, "mt-0.5 w-28")}
                  />
                  <span className="ml-1 text-slate-500">0 = off</span>
                  {missingRules.has("loss_limit") ? <span className="block text-amber-300/90">read the days again to test it</span> : null}
                </label>
                <HoldPick choice={choice} rules={rules} missing={missingRules.has("hold")} onChange={change} />
              </div>
              <div>
                <div className="mb-1 font-semibold text-slate-200">Targets</div>
                {rules.targets.map((r) => (
                  <label key={r.name} className="flex items-center gap-2 py-0.5 text-slate-300">
                    <input
                      type="checkbox"
                      checked={choice.targets.includes(r.name)}
                      disabled={missingRules.has(`target:${r.name}`) && !choice.targets.includes(r.name)}
                      onChange={() => toggle("targets", r.name)}
                    />
                    <RuleLabel id={`target:${r.name}`} label={r.label} missing={missingRules} />
                    {r.name === "fib" ? <NewTag id="lab-fibonacci" /> : null}
                  </label>
                ))}
                {(rules.pulls ?? []).length ? (
                  <>
                    <div className="mb-1 mt-3 font-semibold text-slate-200">How the entry is placed</div>
                    {(rules.pulls ?? []).map((r) => (
                      <label key={r.name} className="flex items-center gap-2 py-0.5 text-slate-300" title="The order waits at the Fibonacci level of the last swing instead of going at the next open; dropped if the price breaks the swing's start, the SMAs cross back or the wait runs out.">
                        <input
                          type="checkbox"
                          checked={Boolean(choice.fib_pull)}
                          disabled={missingRules.has(`pull:${r.name}`) && !choice.fib_pull}
                          onChange={() => change({ ...choice, fib_pull: !choice.fib_pull })}
                        />
                        <RuleLabel id={`pull:${r.name}`} label={r.label} missing={missingRules} />
                        <NewTag id="lab-fibonacci" />
                      </label>
                    ))}
                  </>
                ) : null}
              </div>
              <div className="space-y-1">
                <div className="font-semibold text-slate-200">Enter between</div>
                <div className="flex items-center gap-1">
                  <select value={choice.entry_from} onChange={(e) => change({ ...choice, entry_from: e.target.value })} className={select}>
                    {TIMES.map((t) => (
                      <option key={t} value={t}>
                        {labEntryTime(t)}
                      </option>
                    ))}
                  </select>
                  <span className="text-slate-500">and</span>
                  <select value={choice.entry_to} onChange={(e) => change({ ...choice, entry_to: e.target.value })} className={select}>
                    {TIMES.map((t) => (
                      <option key={t} value={t}>
                        {labEntryTime(t)}
                      </option>
                    ))}
                  </select>
                </div>
                <label className="flex items-center gap-2 text-slate-300">
                  Qty per trade
                  <input
                    type="number"
                    min={0}
                    value={choice.qty ?? 0}
                    onChange={(e) => change({ ...choice, qty: Math.max(0, Number(e.target.value) || 0) })}
                    className={clsx(select, "w-20")}
                    title="0 = the bot's own quantity"
                  />
                </label>
                <label className="flex items-center gap-2 text-slate-300" title="The intraday margin blocked per trade, % of its value (20% = 5x, Groww MIS). Only changes the capital figures.">
                  Margin %
                  <input
                    type="number"
                    min={1}
                    max={100}
                    value={choice.margin_pct ?? 20}
                    onChange={(e) => change({ ...choice, margin_pct: Math.min(100, Math.max(1, Number(e.target.value) || 20)) })}
                    className={clsx(select, "w-16")}
                  />
                </label>
              </div>
            </div>
          </div>

          {job && <LabNumbers job={job} rules={rules} choice={choice} busy={busy || Boolean(view?.running)} onRead={(n) => void rereadWith(n)} />}

          {/* Totals */}
          {result && (
            <div className={clsx("space-y-3 transition-opacity", evaluating && "opacity-60")}>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-8">
                <Tile label="P&L before charges" value={money(result.totals.gross, true)} tone={result.totals.gross} />
                <Tile label="After charges" value={money(result.totals.net, true)} tone={result.totals.net} />
                <Tile label="Trades" value={`${result.totals.trades.toLocaleString("en-IN")} of ${result.base_trades.toLocaleString("en-IN")}`} />
                <Tile label="Winning trades" value={pct(result.totals.win_pct)} />
                <Tile label="Profit factor" value={result.totals.profit_factor == null ? "—" : num(result.totals.profit_factor)} />
                <Tile label="Green days" value={`${result.totals.green_days} of ${result.totals.days} (${pct(result.totals.green_pct, 0)})`} />
                <Tile label="Per trade" value={money(result.totals.per_trade, true)} tone={result.totals.per_trade} />
                <Tile label="Biggest drop" value={money(result.totals.drawdown)} tone={result.totals.drawdown} />
              </div>
              {result.capital && <CapitalRow cap={result.capital} />}
              <p className="text-xs text-slate-500">
                Skipped: {result.skipped.refused} refused by a check, {result.skipped.in_position} while already in a trade, {result.skipped.outside_window} outside the entry hours
                {result.skipped.stock_cap ? `, ${result.skipped.stock_cap} over the per-stock cap` : ""}
                {result.skipped.unticked ? `, ${result.skipped.unticked.toLocaleString("en-IN")} on unticked stocks` : ""}. Best trade {money(result.totals.best_trade, true)}, worst{" "}
                {money(result.totals.worst_trade, true)}; best day {money(result.totals.best_day, true)}, worst {money(result.totals.worst_day, true)}.
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" onClick={recommend} disabled={recBusy} className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-accentSky ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50">
                  {recBusy ? <Loader2 size={13} className="animate-spin" /> : <Wand2 size={13} />} What does each rule add?
                </button>
                {!usRun && (
                <>
                <button type="button" onClick={backtest} disabled={busy} className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10 disabled:opacity-50">
                  <Play size={13} /> Backtest this in the replay
                </button>
                <span className="inline-flex items-center gap-1">
                  <select
                    value={applyBot || job?.bot || 1}
                    onChange={(e) => setApplyBot(Number(e.target.value))}
                    className={select}
                    disabled={busy}
                    aria-label="Bot to apply the lab's settings to"
                  >
                    {[1, 2, 3, 4, 5].map((b) => (
                      <option key={b} value={b}>
                        Bot {b}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={applyToBot}
                    disabled={busy}
                    title="Save these switches on the picked bot without a replay. The Reset tick box applies too. Nothing is armed and no order is placed."
                    className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-accentSky ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
                  >
                    <Check size={13} /> Apply to bot <NewTag id="lab-apply-bot" link={false} />
                  </button>
                </span>
                <button
                  type="button"
                  disabled={busy}
                  title="The lab chose these rules on the same days it shows the result for. Walk-forward replays them through the real bot next to the bot as it is now and judges only days the choice never saw. Opens the Walk-forward tab with these rules, stocks and days filled in; nothing starts until you press Start there."
                  onClick={() =>
                    handToWalkForward({
                      from: `Strategy lab run${job.label ? ` "${job.label}"` : ""}`,
                      bot: Math.min(4, job.bot),
                      symbols: ((choice.symbols ?? []).filter((x) => x !== NO_STOCK).length ? (choice.symbols ?? []).filter((x) => x !== NO_STOCK) : job.symbols).slice(0, TRADE_LIST_MAX),
                      date: job.first,
                      end_date: job.last,
                      sets: [{ label: "The lab's rules", changes: plainChanges(result.settings as Record<string, unknown>) }],
                    })
                  }
                  className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-200 ring-1 ring-inset ring-slate-600 hover:bg-slate-800 disabled:opacity-50"
                >
                  Test walk-forward <NewTag id="walk-forward" link={false} />
                </button>
                <label
                  className="inline-flex items-center gap-1.5 text-xs text-slate-300"
                  title="Off: only the lab's switches change on the bot; its other settings (entry mode, pullbacks, smart stop, hand-offs…) stay and play in the replay too. On: every other strategy setting goes back to its default first and the lab's numbers are put on, so the replay trades only what the lab tested. The Trade list, PAPER/LIVE, name, per-stock settings and the bot's daily limits (max daily loss, max trades a day) stay."
                >
                  <input type="checkbox" checked={resetFirst} onChange={(e) => setResetFirst(e.target.checked)} disabled={busy} />
                  Reset the bot&apos;s other settings first <NewTag id="lab-replay-reset" />
                </label>
                </>
                )}
                <button type="button" onClick={exportCsv} disabled={!result.trades?.length} className="min-h-9 rounded-md px-3 text-xs text-slate-300 ring-1 ring-inset ring-slate-700 hover:bg-slate-800 disabled:opacity-50">
                  CSV
                </button>
              </div>

              {rec && (
                <div className="space-y-2 rounded-lg border border-slate-800 bg-base/60 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="font-semibold text-slate-200">What each rule adds on top of the choice above {recStale && <span className="font-normal text-amber-300">(the choice changed since; press the button again)</span>}</div>
                    {rec.best.steps.length > 0 ? (
                      <button type="button" onClick={useBest} className="rounded-md px-2 py-1 text-xs font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10">
                        Use the best found: {money(rec.best.totals.net, true)} after charges, {rec.best.totals.trades} trades
                        {rec.best.totals.roc != null ? `, ${pct(rec.best.totals.roc)} return on ${money(rec.best.totals.peak_margin ?? 0)} margin` : ""}
                      </button>
                    ) : (
                      <span className="text-slate-500">No single change beats this choice.</span>
                    )}
                  </div>
                  {rec.best.steps.length > 0 && (
                    <p className="text-xs text-slate-500">
                      Found by changing one rule at a time{rec.judge === "ROC" ? " (judged by return on margin, after charges)" : " (judged by P&L after charges)"}:{" "}
                      {rec.best.steps
                        .map((s) =>
                          rec.judge === "ROC" && s.roc_after != null
                            ? `${s.kind === "stop" ? "stop → " : ""}${ruleLabel(rules, s.kind, s.name)} (${s.roc_before == null ? "—" : pct(s.roc_before)} → ${pct(s.roc_after)}, ${money(s.net_after, true)})`
                            : `${s.kind === "stop" ? "stop → " : ""}${ruleLabel(rules, s.kind, s.name)} (${money(s.net_before, true)} → ${money(s.net_after, true)})`
                        )
                        .join("; ")}
                      .
                    </p>
                  )}
                  <div className="overflow-x-auto">
                    <table className="min-w-full text-xs">
                      <thead className="text-left text-slate-500">
                        <tr>
                          <th className="px-2 py-1">Rule</th>
                          <th className="px-2 py-1">Now</th>
                          <th className="px-2 py-1 text-right">P&L if changed</th>
                          <th className="px-2 py-1 text-right">Adds (after charges)</th>
                          <th className="px-2 py-1 text-right" title="The most margin in use at one moment with this change (the Margin % box)">Margin</th>
                          <th className="px-2 py-1 text-right" title="P&L after charges ÷ that margin">Return on margin (after charges)</th>
                          <th className="px-2 py-1 text-right">Trades</th>
                          <th className="px-2 py-1 text-right">Win %</th>
                          <th className="px-2 py-1 text-right">Profit factor</th>
                          <th className="px-2 py-1 text-right">Green days</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rec.rows.map((r) => (
                          <tr key={`${r.kind}:${r.name}`} className="border-t border-slate-800/60">
                            <td className="px-2 py-1 text-slate-200">
                              <span className="mr-1 rounded px-1 text-[10px] uppercase text-slate-500 ring-1 ring-inset ring-slate-500/40">{r.kind}</span>
                              {r.label}
                            </td>
                            <td className="px-2 py-1 text-slate-400">{r.kind === "stop" ? "—" : r.on ? "on → off" : "off → on"}</td>
                            <td className={clsx("px-2 py-1 text-right tabular-nums", r.net_changed >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(r.net_changed, true)}</td>
                            <td className={clsx("px-2 py-1 text-right font-semibold tabular-nums", r.delta_net > 0 ? "text-emerald-300" : r.delta_net < 0 ? "text-rose-300" : "text-slate-400")}>{money(r.delta_net, true)}</td>
                            <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.capital_changed == null ? "—" : money(r.capital_changed)}</td>
                            <td className={clsx("px-2 py-1 text-right tabular-nums", r.roc_changed == null ? "text-slate-500" : r.roc_changed >= 0 ? "text-emerald-300" : "text-rose-300")}>
                              {r.roc_changed == null ? "—" : pct(r.roc_changed)}
                            </td>
                            <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.trades_changed}</td>
                            <td className="px-2 py-1 text-right tabular-nums text-slate-300">{pct(r.win_pct_changed)}</td>
                            <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.profit_factor_changed == null ? "—" : num(r.profit_factor_changed)}</td>
                            <td className="px-2 py-1 text-right tabular-nums text-slate-300">{pct(r.green_pct_changed, 0)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className="text-xs text-slate-500">
                    &quot;Adds&quot; is the P&amp;L with only that rule changed minus the P&amp;L now. A rule that adds money by removing trades is only as good as the trades it leaves: check the trade count and the green days too.
                  </p>
                </div>
              )}

              <Equity days={result.per_day} />

              <div className="flex flex-wrap gap-1 text-xs">
                {(["pick", "stocks", "days", "reasons", "trades"] as const).map((k) => (
                  <button key={k} type="button" onClick={() => setShow(k)} className={clsx("inline-flex items-center gap-1 rounded-md px-2 py-1", show === k ? "bg-slate-700 text-slate-100" : "text-slate-400 hover:text-slate-200")}>
                    {k === "pick"
                      ? `Stocks (${stockCount(choice, result.universe ?? [])} of ${(result.universe ?? []).length} ticked)`
                      : k === "stocks"
                        ? "By stock"
                        : k === "days"
                          ? "By day"
                          : k === "reasons"
                            ? "By exit reason"
                            : "Trades"}
                    {k === "pick" ? <NewTag id="lab-stocks-capital" link={false} /> : null}
                  </button>
                ))}
              </div>
              {show === "pick" && (
                <StockPicker
                  universe={result.universe ?? []}
                  perStock={allStocks ?? result.per_stock}
                  picked={choice.symbols ?? []}
                  armed={armed}
                  onChange={(symbols) => change({ ...choice, symbols })}
                  onArmMany={usRun ? undefined : onArmMany}
                />
              )}
              {show === "stocks" && <StockTable rows={result.per_stock} pairs={result.per_stock_day ?? []} />}
              {show === "days" && <DayTable rows={result.per_day} pairs={result.per_stock_day ?? []} />}
              {show === "reasons" && <ReasonTable rows={result.by_reason} />}
              {show === "trades" && <TradeTable rows={result.trades ?? []} cut={result.trades_cut ?? 0} />}
            </div>
          )}
        </>
      )}
      {!job && !running && view && view.jobs.length === 0 && (
        <p className="text-xs text-slate-500">No run yet. Pick the stocks and the days and press &quot;Read the days&quot;.</p>
      )}
    </section>
  );
}

/** Hold a buy for N trading days (delivery) instead of squaring it off the same day (backend strategy_lab HOLD_DAYS). */
function HoldPick({
  choice,
  rules,
  missing,
  onChange,
}: {
  choice: StrategyLabChoice;
  rules: StrategyLabRules;
  missing: boolean;
  onChange: (c: StrategyLabChoice) => void;
}) {
  const holds = rules.holds ?? [];
  if (!holds.length) return null;
  const n = choice.hold_days ?? 0;
  return (
    <label
      className="mt-3 block text-slate-300"
      title="Delivery instead of intraday: a buy that nothing closed by the square-off is kept and sold at the close of the Nth trading day after its entry day, unless the ATR stop from the entry (with a stop picked) or the opposite SMA cross (with the SMA cross exit ticked) comes first. On the entry day every ticked exit, stop and target still works. Sells are never held (a cash short cannot be carried overnight). A held buy pays delivery charges and blocks its whole value, not the intraday margin. Its P&L counts on its entry day. The bots and backtests still square off the same day: this is for testing the idea."
    >
      <span className="flex items-center gap-1 font-semibold text-slate-200">
        Hold for <NewTag id="lab-hold-days" />
      </span>
      <select
        value={String(n)}
        disabled={missing && !n}
        onChange={(e) => onChange({ ...choice, hold_days: Number(e.target.value) || 0 })}
        className={"mt-0.5 w-full rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200"}
        aria-label="Hold for"
      >
        {holds.map((h) => (
          <option key={h.name} value={h.name}>
            {h.label}
          </option>
        ))}
      </select>
      {missing ? (
        <span className="block text-amber-300/90">read the days again to test it</span>
      ) : n ? (
        <span className="mt-0.5 block text-slate-500">
          Buys only, sold at the day&apos;s close; the stop overnight is the ATR stop from the entry. Lab only: the bots still square off the same day.
        </span>
      ) : null}
    </label>
  );
}

function ruleLabel(rules: StrategyLabRules, kind: string, name: string): string {
  const list =
    kind === "entry" ? rules.entries : kind === "exit" ? rules.exits : kind === "target" ? rules.targets : kind === "pull" ? (rules.pulls ?? []) : kind === "hold" ? (rules.holds ?? []) : rules.stops;
  return list.find((r) => r.name === name)?.label ?? name;
}

/** The best set of rules found, shown next to the rule ticks: its P&L after charges, trades, the capital it needs
 * and the return on it, with "Use it" and a "Judge by" switch (P&L or return on capital). */
function BestFound({
  rec,
  stale,
  judge,
  onJudge,
  busy,
  onFind,
  onUse,
}: {
  rec: StrategyLabRecommend | null;
  stale: boolean;
  judge: StrategyLabJudge;
  onJudge: (j: StrategyLabJudge) => void;
  busy: boolean;
  onFind: () => void;
  onUse: () => void;
}) {
  const best = rec?.best;
  const now = rec?.now;
  const better = Boolean(best && best.steps.length);
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3 text-xs">
      <span className="inline-flex items-center gap-1 font-semibold text-slate-200">
        Best found <NewTag id="lab-best-capital" link={false} />
      </span>
      <label className="inline-flex items-center gap-1 text-slate-400">
        Judge by
        <select
          value={judge}
          onChange={(e) => onJudge(e.target.value as StrategyLabJudge)}
          className="rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200"
          title="Return on margin: P&L after charges ÷ the most margin in use at one moment, so a set that makes a little less with far less money can win. P&L: the most rupees after charges."
        >
          <option value="ROC">Return on margin (after charges)</option>
          <option value="NET">P&amp;L after charges</option>
        </select>
      </label>
      {rec && best && now ? (
        <>
          <span className="text-slate-300">
            {better ? "Best" : "Now (nothing beats it)"}:{" "}
            <b className={clsx("tabular-nums", best.totals.net >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(best.totals.net, true)}</b> after charges ·{" "}
            {best.totals.trades} trades · margin <b className="tabular-nums text-slate-200">{money(best.totals.peak_margin ?? 0)}</b> · return on margin{" "}
            <b className={clsx("tabular-nums", (best.totals.roc ?? 0) >= 0 ? "text-emerald-300" : "text-rose-300")}>{best.totals.roc == null ? "—" : pct(best.totals.roc)}</b>
          </span>
          {better ? (
            <span className="text-slate-500">
              (now {money(now.net, true)}, {now.roc == null ? "—" : pct(now.roc)} on {money(now.peak_margin ?? 0)} margin)
            </span>
          ) : null}
          {better && best.holds != null ? (
            <span className={best.holds ? "text-emerald-300" : "text-amber-300"} title="The run's days are split in two. A set that is better in both halves is less likely to be luck.">
              {best.holds ? "Better in both halves of the days." : "Not better in both halves of the days: may be luck."}
            </span>
          ) : null}
          {stale || rec.judge !== judge ? <span className="text-amber-300">The ticks or Judge by changed: find it again.</span> : null}
          {better && !stale && rec.judge === judge ? (
            <button type="button" onClick={onUse} className="rounded-md px-2 py-1 font-semibold text-emerald-300 ring-1 ring-inset ring-emerald-400/40 hover:bg-emerald-500/10">
              Use it
            </button>
          ) : null}
        </>
      ) : (
        <span className="text-slate-500">Not worked out yet for these ticks.</span>
      )}
      <button
        type="button"
        onClick={onFind}
        disabled={busy}
        className="inline-flex items-center gap-1 rounded-md px-2 py-1 font-semibold text-accentSky ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10 disabled:opacity-50"
      >
        {busy ? <Loader2 size={12} className="animate-spin" /> : <Wand2 size={12} />} {rec ? "Find again" : "Find the best"}
      </button>
    </div>
  );
}

/** Rules added to the lab from the Settings pages (fresh trend, opening range, executed volume, smaller candles, exit
 * candle, smart stop, staged plan, ATR / day level / safety-net targets): shown with a New tag. */
const NEWER_RULES = new Set([
  "entry:fresh", "entry:or_volume", "entry:or_vwap", "entry:or_spread", "entry:or_break", "entry:flow", "entry:small_colour",
  "exit:exit_candle", "exit:flow_exit", "stop:SMART", "stop:PLAN", "target:atr", "target:day_level", "target:net",
]);

/** A rule's label, greyed with a note when the run was read before the lab knew it (no answer in its trades). */
/** What opens the trades the lab tests: the SMA cross, or the bot's "Enter on three SMAs with widening gaps" with its
 * "each gap at least" level (backend strategy_lab._stack_signals, the same candles as stack_entry.call). */
function EntrySource({
  choice,
  gaps,
  lines,
  widen,
  widens,
  stale,
  select,
  onChange,
}: {
  choice: StrategyLabChoice;
  gaps: number[];
  lines: number[] | null;
  widen: number | null;
  widens: number[] | null;
  stale: boolean;
  select: string;
  onChange: (c: StrategyLabChoice) => void;
}) {
  const source = choice.source ?? "CROSS";
  const picked = choice.stack_widen ?? widen ?? 2;
  const names = lines && lines.length === 3 ? `SMA ${[...lines].sort((a, b) => a - b).join(" / ")}` : "the three SMAs";
  return (
    <div className="flex flex-wrap items-end gap-3 rounded-lg border border-slate-800 bg-base/60 p-3 text-xs text-slate-300">
      <div className="flex flex-col gap-1">
        <span className="flex items-center gap-1 font-semibold text-slate-200">
          Opens trades on <NewTag id="lab-stack-entry" />
        </span>
        <select
          value={source}
          onChange={(e) => onChange({ ...choice, source: e.target.value as "CROSS" | "STACK" })}
          className={select}
          aria-label="What opens trades"
        >
          <option value="CROSS">SMA cross</option>
          <option value="STACK">3 SMAs stacked, gaps widening</option>
        </select>
      </div>
      {source === "STACK" ? (
        <div className="flex flex-col gap-1">
          <span className="flex items-center gap-1 font-semibold text-slate-200">
            Both gaps widened for <NewTag id="lab-stack-widen" />
          </span>
          <select
            value={String(picked)}
            disabled={!widens}
            onChange={(e) => onChange({ ...choice, stack_widen: Number(e.target.value) })}
            className={select}
            aria-label="Both gaps widened for N candles in a row"
            title={widens ? undefined : "This run was read before this choice: read the days again to try other counts"}
          >
            {(widens ?? [picked]).includes(picked) ? null : <option value={String(picked)}>{picked} candles in a row</option>}
            {(widens ?? [picked]).map((n) => (
              <option key={n} value={String(n)}>
                {n} candle{n === 1 ? "" : "s"} in a row{n === widen ? " (the bot's)" : ""}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {source === "STACK" ? (
        <div className="flex flex-col gap-1">
          <span className="font-semibold text-slate-200">Each gap at least</span>
          <select
            value={String(choice.stack_gap ?? 0.05)}
            onChange={(e) => onChange({ ...choice, stack_gap: Number(e.target.value) })}
            className={select}
            aria-label="Each gap at least, %"
          >
            {gaps.map((g) => (
              <option key={g} value={String(g)}>
                {g ? `${g}%` : "any gap"}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {source === "STACK" ? (
        <label className="flex flex-col gap-1">
          <span className="flex items-center gap-1 font-semibold text-slate-200">
            <input
              type="checkbox"
              checked={(choice.stack_fresh ?? 0) > 0}
              onChange={(e) => onChange({ ...choice, stack_fresh: e.target.checked ? 6 : 0 })}
            />
            Only a fresh line-up <NewTag id="set-stack-fresh" />
          </span>
          <select
            value={String(choice.stack_fresh ?? 0)}
            disabled={!(choice.stack_fresh ?? 0)}
            onChange={(e) => onChange({ ...choice, stack_fresh: Number(e.target.value) })}
            className={select}
            aria-label="Lined up within the last N candles"
          >
            {!(choice.stack_fresh ?? 0) ? <option value="0">not checked</option> : null}
            {[1, 2, 3, 4, 5, 6, 8, 10, 15, 20, 30].map((n) => (
              <option key={n} value={String(n)}>
                lined up within {n} candle{n === 1 ? "" : "s"}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      <p className="max-w-2xl flex-1 leading-relaxed text-slate-400">
        {source === "STACK" ? (
          <>
            Buys when {names} are lined up shortest above middle above longest (sells the other way round) and both gaps
            between them have widened {picked} candle(s) in a row, with each gap at least the % picked. Each widening run
            is entered once, at the first candle that meets the gap; no SMA cross is needed. Same candles as the bot&apos;s
            &quot;Enter on three SMAs with widening gaps&quot;. The lines are the bot&apos;s own (Settings); the candles in a row are picked here;
            &quot;Backtest this in the replay&quot; turns that entry on with &quot;Only this opens trades&quot;.
          </>
        ) : (
          <>Every SMA fast / slow cross on a closed candle opens a trade (the bot&apos;s usual entry).</>
        )}
      </p>
      {source === "STACK" && stale ? (
        <p className="basis-full rounded-md bg-amber-500/10 px-3 py-2 text-amber-200 ring-1 ring-inset ring-amber-400/30">
          This run was read before the lab knew this entry, so it has no three-SMA trades. Press &quot;Read the days&quot;
          again with the same stocks and days (the candles are cached, so it is quick).
        </p>
      ) : null}
    </div>
  );
}

/** The bot's settings that are on but the lab cannot play: why a backtest of the same bot gives other trades. */
function NotPlayed({ job }: { job: StrategyLabJob }) {
  const rows = job.not_played;
  if (rows === undefined) {
    return (
      <p className="rounded-md bg-slate-800/40 px-3 py-2 text-xs text-slate-400">
        Read the days again to see which of this bot&apos;s settings the lab cannot play (this run was read before that check).
      </p>
    );
  }
  const show = (v: unknown) => (v === true ? "on" : v === false ? "off" : String(v));
  return (
    <div
      className={`rounded-md px-3 py-2 text-xs ring-1 ring-inset ${rows.length ? "bg-amber-500/10 text-amber-200 ring-amber-400/30" : "bg-emerald-500/10 text-emerald-200 ring-emerald-400/30"}`}
    >
      <p className="font-semibold">
        Will a backtest match this? <NewTag id="lab-not-played" />
      </p>
      {rows.length ? (
        <>
          <p className="mt-1">
            Bot {job.bot} has {rows.length} setting{rows.length === 1 ? "" : "s"} on right now that the lab cannot play. A
            backtest of this bot uses them, so its trades and profit will differ from the numbers here:
          </p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {rows.map((r) => (
              <li key={r.field}>
                <span className="font-medium">{settingLabel(r.field)}</span>: {show(r.value)}
                {r.stocks.length ? ` (only ${r.stocks.slice(0, 6).join(", ")}${r.stocks.length > 6 ? ` and ${r.stocks.length - 6} more` : ""})` : ""}
              </li>
            ))}
          </ul>
          <p className="mt-1">
            To get the same trades in both, tick &quot;Reset the bot&apos;s other settings first&quot; and press
            &quot;Backtest this in the replay&quot;: the bot is then set to exactly what the lab tested.
          </p>
        </>
      ) : (
        <p className="mt-1">
          Every setting Bot {job.bot} has on right now is one the lab plays, so a backtest of the same stocks and days should
          take the same trades.
        </p>
      )}
      <p className="mt-1 opacity-80">
        Small differences always remain: the lab fills at the next candle&apos;s open, the backtest follows the price every 10
        seconds. A backtest also plays hand-offs to other bots, forced orders when a stock is auto-armed, the daily loss
        limit and the wallet; the lab does not.
      </p>
    </div>
  );
}

function RuleLabel({ id, label, missing }: { id: string; label: string; missing: Set<string> }) {
  return (
    <span className={missing.has(id) ? "text-slate-500" : undefined}>
      {label}
      {NEWER_RULES.has(id) ? (
        <>
          {" "}
          <NewTag id="lab-more-rules" link={false} />
        </>
      ) : null}
      {missing.has(id) ? <span className="text-amber-300/90"> · read the days again</span> : null}
    </span>
  );
}

function RuleBox({
  title,
  hint,
  kind,
  missing,
  rules,
  picked,
  onToggle,
  onAll,
  onNone,
}: {
  title: string;
  hint: string;
  kind: "entry" | "exit";
  missing: Set<string>;
  rules: { name: string; label: string }[];
  picked: string[];
  onToggle: (name: string) => void;
  onAll: () => void;
  onNone: () => void;
}) {
  return (
    <div className="rounded-lg border border-slate-800 bg-base/60 p-3 text-xs">
      <div className="mb-1 flex items-center justify-between gap-2">
        <div className="font-semibold text-slate-200">
          {title} <span className="font-normal text-slate-500">({picked.length} of {rules.length})</span>
        </div>
        <div className="flex gap-2 text-accentSky">
          <button type="button" onClick={onAll} className="hover:underline">
            Select all
          </button>
          <button type="button" onClick={onNone} className="hover:underline">
            Clear
          </button>
        </div>
      </div>
      <p className="mb-2 text-slate-500">{hint}</p>
      <div className="grid gap-x-3 sm:grid-cols-2">
        {rules.map((r) => (
          <label key={r.name} className="flex items-center gap-2 py-0.5 text-slate-300">
            <input
              type="checkbox"
              checked={picked.includes(r.name)}
              disabled={missing.has(`${kind}:${r.name}`) && !picked.includes(r.name)}
              onChange={() => onToggle(r.name)}
            />
            <RuleLabel id={`${kind}:${r.name}`} label={r.label} missing={missing} />
          </label>
        ))}
      </div>
    </div>
  );
}

function Tile({ label, value, tone }: { label: string; value: string; tone?: number }) {
  return (
    <div className="rounded-lg border border-slate-800 bg-base/60 px-2 py-1.5">
      <div className="text-[10px] uppercase tracking-wide text-slate-500">{label}</div>
      <div className={clsx("text-sm font-semibold tabular-nums", tone == null ? "text-slate-100" : tone > 0 ? "text-emerald-300" : tone < 0 ? "text-rose-300" : "text-slate-100")}>{value}</div>
    </div>
  );
}

/** The running total of P&L before charges, day by day, as plain SVG. */
function Equity({ days }: { days: StrategyLabResult["per_day"] }) {
  const W = 720;
  const H = 120;
  const pad = { l: 8, r: 8, t: 8, b: 18 };
  const points = useMemo(() => {
    if (!days.length) return [];
    const values = [0, ...days.map((d) => d.cum_gross)];
    const lo = Math.min(...values);
    const hi = Math.max(...values);
    const span = hi - lo || 1;
    const x = (i: number) => pad.l + (i / Math.max(1, days.length)) * (W - pad.l - pad.r);
    const y = (v: number) => pad.t + (1 - (v - lo) / span) * (H - pad.t - pad.b);
    return values.map((v, i) => ({ x: x(i), y: y(v), v, day: i === 0 ? "" : days[i - 1].day }));
  }, [days]);
  if (points.length < 2) return null;
  const zero = points[0].y;
  const path = points.map((p, i) => `${i ? "L" : "M"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const last = points[points.length - 1];
  return (
    <div className="rounded-lg border border-slate-800 bg-base/60 p-2">
      <div className="mb-1 text-[10px] uppercase tracking-wide text-slate-500">Running total before charges, day by day</div>
      <svg viewBox={`0 0 ${W} ${H}`} className="h-28 w-full" role="img" aria-label="Running total of P&L by day">
        <line x1={pad.l} x2={W - pad.r} y1={zero} y2={zero} stroke="rgb(148 163 184 / 0.4)" strokeDasharray="3 3" />
        <path d={path} fill="none" stroke={last.v >= 0 ? "rgb(52 211 153)" : "rgb(251 113 133)"} strokeWidth={1.8} />
        {points.slice(1).map((p) => (
          <circle key={p.day} cx={p.x} cy={p.y} r={2.2} fill={p.v >= 0 ? "rgb(52 211 153)" : "rgb(251 113 133)"}>
            <title>
              {p.day}: {money(p.v, true)}
            </title>
          </circle>
        ))}
        {/* The day labels take the text colour of the card (light and dark themes); one day shows one label. */}
        <text x={points[1].x} y={H - 4} fontSize={9} fill="currentColor" className="text-slate-500">
          {days[0].day}
        </text>
        {days.length > 1 ? (
          <text x={last.x} y={H - 4} fontSize={9} fill="currentColor" className="text-slate-500" textAnchor="end">
            {days[days.length - 1].day}
          </text>
        ) : null}
      </svg>
    </div>
  );
}

type Pair = NonNullable<StrategyLabResult["per_stock_day"]>[number];

/** Rows that open: a set of open keys plus Open all / Close all. */
function useOpenRows() {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (k: string) =>
    setOpen((was) => {
      const next = new Set(was);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });
  return { open, toggle, setAll: (keys: string[]) => setOpen(new Set(keys)) };
}

function OpenAllBar({ any, count, onOpen, onClose, what }: { any: boolean; count: number; onOpen: () => void; onClose: () => void; what: string }) {
  if (!any) return null;
  return (
    <div className="mb-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
      <span>
        Click a row to see its {what}. <NewTag id="lab-nested-rows" link={false} />
      </span>
      <button type="button" onClick={onOpen} className="rounded px-1.5 py-0.5 text-accentSky ring-1 ring-inset ring-sky-400/40 hover:bg-sky-500/10">
        Open all ({count})
      </button>
      <button type="button" onClick={onClose} className="rounded px-1.5 py-0.5 text-slate-300 ring-1 ring-inset ring-slate-700 hover:bg-slate-800">
        Close all
      </button>
    </div>
  );
}

/** The inner rows under an opened day (its stocks) or stock (its days). */
function PairRows({ rows, label, cols }: { rows: Pair[]; label: (p: Pair) => string; cols: number }) {
  return (
    <tr className="bg-slate-900/40">
      <td colSpan={cols} className="px-2 py-1">
        <table className="ml-5 text-xs">
          <thead className="text-left text-slate-500">
            <tr>
              <th className="px-2 py-0.5 font-normal">{label === pairDay ? "Day" : "Stock"}</th>
              <th className="px-2 py-0.5 text-right font-normal">Trades</th>
              <th className="px-2 py-0.5 text-right font-normal">Won</th>
              <th className="px-2 py-0.5 text-right font-normal">Before charges</th>
              <th className="px-2 py-0.5 text-right font-normal">After charges</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((p) => (
              <tr key={`${p.symbol}:${p.day}`} className="border-t border-slate-800/40">
                <td className="px-2 py-0.5 text-slate-300">{label(p)}</td>
                <td className="px-2 py-0.5 text-right tabular-nums text-slate-400">{p.trades}</td>
                <td className="px-2 py-0.5 text-right tabular-nums text-slate-400">{p.wins}</td>
                <td className={clsx("px-2 py-0.5 text-right tabular-nums", p.gross >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(p.gross, true)}</td>
                <td className={clsx("px-2 py-0.5 text-right tabular-nums", p.net >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(p.net, true)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </td>
    </tr>
  );
}

const pairDay = (p: Pair) => p.day;
const pairStock = (p: Pair) => p.symbol;

function groupPairs(pairs: Pair[], key: (p: Pair) => string): Map<string, Pair[]> {
  const out = new Map<string, Pair[]>();
  for (const p of pairs) {
    const k = key(p);
    const list = out.get(k);
    if (list) list.push(p);
    else out.set(k, [p]);
  }
  return out;
}

type StockKey = "symbol" | "trades" | "win_pct" | "gross" | "net" | "days" | "green_days" | "per_trade";

function StockTable({ rows, pairs }: { rows: StrategyLabResult["per_stock"]; pairs: Pair[] }) {
  const { sorted, sort, onSort } = useSort<StrategyLabResult["per_stock"][number], StockKey>(rows, (r, k) => r[k]);
  const byStock = useMemo(() => {
    const m = groupPairs(pairs, pairStock);
    m.forEach((list) => list.sort((a, b) => a.day.localeCompare(b.day)));
    return m;
  }, [pairs]);
  const { open, toggle, setAll } = useOpenRows();
  if (!rows.length) return <p className="text-xs text-slate-500">No trades with this choice.</p>;
  return (
    <>
    <OpenAllBar any={byStock.size > 0} count={rows.length} what="days" onOpen={() => setAll(rows.map((r) => r.symbol))} onClose={() => setAll([])} />
    <div className="max-h-[32rem] overflow-auto rounded-lg border border-slate-800">
      <table className="min-w-full text-xs">
        <thead className="sticky top-0 bg-card text-left text-slate-500">
          <tr>
            <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
            <SortTh label="Trades" k="trades" sort={sort} onSort={onSort} num />
            <SortTh label="Win %" k="win_pct" sort={sort} onSort={onSort} num />
            <SortTh label="Before charges" k="gross" sort={sort} onSort={onSort} num />
            <SortTh label="After charges" k="net" sort={sort} onSort={onSort} num />
            <SortTh label="Per trade" k="per_trade" sort={sort} onSort={onSort} num />
            <SortTh label="Days" k="days" sort={sort} onSort={onSort} num />
            <SortTh label="Green days" k="green_days" sort={sort} onSort={onSort} num />
          </tr>
        </thead>
        <tbody>
          {sorted.map((r) => (
            <Fragment key={r.symbol}>
            <tr
              className={clsx("border-t border-slate-800/60", byStock.has(r.symbol) && "cursor-pointer hover:bg-slate-800/40")}
              onClick={() => byStock.has(r.symbol) && toggle(r.symbol)}
              aria-expanded={byStock.has(r.symbol) ? open.has(r.symbol) : undefined}
            >
              <td className="px-2 py-1 font-semibold text-slate-200">
                {byStock.has(r.symbol) ? <span className="mr-1 inline-block w-3 text-slate-500">{open.has(r.symbol) ? "▾" : "▸"}</span> : null}
                {r.symbol}
              </td>
              <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.trades}</td>
              <td className="px-2 py-1 text-right tabular-nums text-slate-300">{pct(r.win_pct)}</td>
              <td className={clsx("px-2 py-1 text-right tabular-nums", r.gross >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(r.gross, true)}</td>
              <td className={clsx("px-2 py-1 text-right tabular-nums", r.net >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(r.net, true)}</td>
              <td className="px-2 py-1 text-right tabular-nums text-slate-300">{money(r.per_trade, true)}</td>
              <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.days}</td>
              <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.green_days}</td>
            </tr>
            {open.has(r.symbol) && byStock.get(r.symbol) ? <PairRows rows={byStock.get(r.symbol) ?? []} label={pairDay} cols={8} /> : null}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
    </>
  );
}

function DayTable({ rows, pairs }: { rows: StrategyLabResult["per_day"]; pairs: Pair[] }) {
  const byDay = useMemo(() => {
    const m = groupPairs(pairs, pairDay);
    m.forEach((list) => list.sort((a, b) => b.gross - a.gross));
    return m;
  }, [pairs]);
  const { open, toggle, setAll } = useOpenRows();
  if (!rows.length) return <p className="text-xs text-slate-500">No trades with this choice.</p>;
  return (
    <>
    <OpenAllBar any={byDay.size > 0} count={rows.length} what="stocks" onOpen={() => setAll(rows.map((r) => r.day))} onClose={() => setAll([])} />
    <div className="max-h-[32rem] overflow-auto rounded-lg border border-slate-800">
      <table className="min-w-full text-xs">
        <thead className="sticky top-0 bg-card text-left text-slate-500">
          <tr>
            <th className="px-2 py-1">Day</th>
            <th className="px-2 py-1 text-right">Trades</th>
            <th className="px-2 py-1 text-right">Before charges</th>
            <th className="px-2 py-1 text-right">After charges</th>
            <th className="px-2 py-1 text-right">Running total</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <Fragment key={r.day}>
            <tr
              className={clsx("border-t border-slate-800/60", byDay.has(r.day) && "cursor-pointer hover:bg-slate-800/40")}
              onClick={() => byDay.has(r.day) && toggle(r.day)}
              aria-expanded={byDay.has(r.day) ? open.has(r.day) : undefined}
            >
              <td className="px-2 py-1 text-slate-200">
                {byDay.has(r.day) ? <span className="mr-1 inline-block w-3 text-slate-500">{open.has(r.day) ? "▾" : "▸"}</span> : null}
                {r.day}
                {byDay.has(r.day) ? <span className="ml-1 text-slate-500">({byDay.get(r.day)?.length} stocks)</span> : null}
              </td>
              <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.trades}</td>
              <td className={clsx("px-2 py-1 text-right tabular-nums", r.gross >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(r.gross, true)}</td>
              <td className={clsx("px-2 py-1 text-right tabular-nums", r.net >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(r.net, true)}</td>
              <td className={clsx("px-2 py-1 text-right tabular-nums", r.cum_gross >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(r.cum_gross, true)}</td>
            </tr>
            {open.has(r.day) && byDay.get(r.day) ? <PairRows rows={byDay.get(r.day) ?? []} label={pairStock} cols={5} /> : null}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
    </>
  );
}

function ReasonTable({ rows }: { rows: StrategyLabResult["by_reason"] }) {
  if (!rows.length) return <p className="text-xs text-slate-500">No trades with this choice.</p>;
  return (
    <div className="overflow-auto rounded-lg border border-slate-800">
      <table className="min-w-full text-xs">
        <thead className="bg-card text-left text-slate-500">
          <tr>
            <th className="px-2 py-1">How the trade ended</th>
            <th className="px-2 py-1 text-right">Trades</th>
            <th className="px-2 py-1 text-right">Winning</th>
            <th className="px-2 py-1 text-right">Before charges</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.reason} className="border-t border-slate-800/60">
              <td className="px-2 py-1 text-slate-200">{r.reason}</td>
              <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.trades}</td>
              <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.trades ? pct((r.wins / r.trades) * 100, 0) : "—"}</td>
              <td className={clsx("px-2 py-1 text-right tabular-nums", r.gross >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(r.gross, true)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function TradeTable({ rows, cut }: { rows: StrategyLabResult["trades"] & {}; cut: number }) {
  if (!rows.length) return <p className="text-xs text-slate-500">No trades with this choice.</p>;
  return (
    <div className="space-y-1">
      {cut > 0 && <p className="text-xs text-slate-500">Showing the last {rows.length.toLocaleString("en-IN")} trades; {cut.toLocaleString("en-IN")} earlier ones are in the totals (the CSV has these too).</p>}
      <div className="max-h-96 overflow-auto rounded-lg border border-slate-800">
        <table className="min-w-full text-xs">
          <thead className="sticky top-0 bg-card text-left text-slate-500">
            <tr>
              <th className="px-2 py-1">Day</th>
              <th className="px-2 py-1">Stock</th>
              <th className="px-2 py-1">Side</th>
              <th className="px-2 py-1">In</th>
              <th className="px-2 py-1">Out</th>
              <th className="px-2 py-1">Why</th>
              <th className="px-2 py-1 text-right">Qty</th>
              <th className="px-2 py-1 text-right">Before charges</th>
              <th className="px-2 py-1 text-right">After</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((t, i) => (
              <tr key={`${t.symbol}-${t.entry_ts}-${i}`} className="border-t border-slate-800/60">
                <td className="px-2 py-1 text-slate-400">{t.day}</td>
                <td className="px-2 py-1 font-semibold text-slate-200">{t.symbol}</td>
                <td className={clsx("px-2 py-1", t.side === "LONG" ? "text-emerald-300" : "text-rose-300")}>{t.side}</td>
                <td className="px-2 py-1 tabular-nums text-slate-300">
                  {hhmm(t.entry_ts)} @ {t.entry_price.toFixed(2)}
                </td>
                <td className="px-2 py-1 tabular-nums text-slate-300">
                  {t.held_days ? `${new Date(t.exit_ts * 1000).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "Asia/Kolkata" })} ` : ""}
                  {hhmm(t.exit_ts)} @ {t.exit_price.toFixed(2)}
                </td>
                <td className="px-2 py-1 text-slate-400">
                  {t.reason}
                  {t.held_days ? <span className="ml-1 text-amber-300">· held {t.held_days} day{t.held_days > 1 ? "s" : ""}</span> : null}
                </td>
                <td className="px-2 py-1 text-right tabular-nums text-slate-300">{t.qty}</td>
                <td className={clsx("px-2 py-1 text-right tabular-nums", t.gross >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(t.gross, true)}</td>
                <td className={clsx("px-2 py-1 text-right tabular-nums", t.net >= 0 ? "text-emerald-300" : "text-rose-300")}>{money(t.net, true)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** How many of the run's stocks the choice keeps (empty list = all). */
function stockCount(choice: StrategyLabChoice, universe: { symbol: string }[]): number {
  const picked = (choice.symbols ?? []).filter((x) => x !== NO_STOCK);
  if (!(choice.symbols ?? []).length) return universe.length;
  return universe.filter((u) => picked.includes(u.symbol)).length;
}

/** The money the kept trades needed: the most in use at one moment, its margin and the return on it. */
function CapitalRow({ cap }: { cap: StrategyLabCapital }) {
  const when = cap.peak_at ? cap.peak_at.slice(0, 16).replace("T", " ") : null;
  const busiest = cap.per_day.length ? cap.per_day.reduce((a, b) => (b.peak_value > a.peak_value ? b : a)) : null;
  return (
    <div className="space-y-1">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
        <Tile label="Capital needed (full value)" value={money(cap.peak_value)} />
        <Tile label={`Margin blocked (${num(cap.margin_pct, 0)}%)`} value={money(cap.peak_margin)} />
        <Tile label="Return on full value (before charges)" value={cap.return_pct == null ? "—" : pct(cap.return_pct)} tone={cap.return_pct ?? undefined} />
        <Tile label="Return on margin (before charges)" value={cap.return_on_margin_pct == null ? "—" : pct(cap.return_on_margin_pct)} tone={cap.return_on_margin_pct ?? undefined} />
        <Tile label="Largest trade" value={money(cap.max_trade_value)} />
        <Tile label="Average trade" value={money(cap.avg_trade_value)} />
      </div>
      <p className="text-xs text-slate-500">
        Capital = qty × entry price of the trades open at the same moment, at its most{when ? ` (${when}, ${cap.peak_open} trade(s) open)` : ""}
        {busiest ? `; busiest day ${busiest.day}` : ""}. Margin is what an intraday (MIS) account blocks for that: the money you need in the
        account. Returns are the P&amp;L before charges against it.
      </p>
    </div>
  );
}

type PickKey = "symbol" | "signals" | "trades" | "gross" | "net" | "win_pct" | "per_trade";

/**
 * The run's stocks with tick boxes: only ticked stocks count in every number above (re-worked at once), the replay
 * button replays only them, and Arm ticked arms them through the usual arm prompt. The P&L columns are each stock's
 * with the same rules and every stock in, so an unticked stock still shows what it would add.
 */
function StockPicker({
  universe,
  perStock,
  picked,
  armed,
  onChange,
  onArmMany,
}: {
  universe: { symbol: string; signals: number }[];
  perStock: StrategyLabResult["per_stock"];
  picked: string[];
  armed: Map<string, string[]>;
  onChange: (symbols: string[]) => void;
  onArmMany?: (symbols: string[]) => void;
}) {
  const [query, setQuery] = useState("");
  const [topN, setTopN] = useState(20);
  const all = universe.map((u) => u.symbol);
  const ticked = useMemo(() => new Set(picked.length ? picked.filter((x) => x !== NO_STOCK) : all), [picked, all]);
  const stat = useMemo(() => new Map(perStock.map((r) => [r.symbol, r])), [perStock]);
  const rows = useMemo(
    () =>
      universe.map((u) => {
        const st = stat.get(u.symbol);
        return { symbol: u.symbol, signals: u.signals, trades: st?.trades ?? 0, gross: st?.gross ?? 0, net: st?.net ?? 0, win_pct: st?.win_pct ?? 0, per_trade: st?.per_trade ?? 0 };
      }),
    [universe, stat]
  );
  const shown = useMemo(() => {
    const q = query.trim().toUpperCase();
    return q ? rows.filter((r) => r.symbol.includes(q)) : rows;
  }, [rows, query]);
  const { sorted, sort, onSort } = useSort<(typeof rows)[number], PickKey>(shown, (r, k) => r[k]);
  const set = (next: Iterable<string>) => {
    const list = Array.from(new Set(next));
    // all ticked = no filter; none ticked = a list that matches nothing
    onChange(list.length === all.length ? [] : list.length ? list : [NO_STOCK]);
  };
  const flip = (symbol: string) => {
    const next = new Set(ticked);
    if (next.has(symbol)) next.delete(symbol);
    else next.add(symbol);
    set(next);
  };
  const byPnl = [...rows].sort((a, b) => b.gross - a.gross);
  const btn = "rounded-md px-2 py-1 ring-1 ring-inset ring-slate-700 hover:bg-white/5";
  const tickedList = all.filter((s) => ticked.has(s));
  const shownAll = shown.length > 0 && shown.every((r) => ticked.has(r.symbol));
  return (
    <div className="space-y-2 text-xs">
      <p className="text-slate-500">
        The run read {universe.length} stock(s). Only the ticked ones count in every number above, in &quot;Backtest this in the replay&quot; and in
        Arm ticked. The P&amp;L columns are each stock&apos;s with these rules, ticked or not.
      </p>
      <div className="flex flex-wrap items-center gap-1.5">
        <button type="button" className={btn} onClick={() => set(all)}>Tick all</button>
        <button type="button" className={btn} onClick={() => set([])}>Untick all</button>
        <button type="button" className={btn} onClick={() => set(all.filter((s) => !ticked.has(s)))}>Invert</button>
        <button type="button" className={btn} onClick={() => set(rows.filter((r) => r.gross > 0).map((r) => r.symbol))}>Only winners</button>
        <button type="button" className={btn} onClick={() => set(rows.filter((r) => r.gross < 0).map((r) => r.symbol))}>Only losers</button>
        <button type="button" className={btn} onClick={() => set(rows.filter((r) => r.trades > 0).map((r) => r.symbol))}>Only with trades</button>
        <button type="button" className={btn} onClick={() => set(rows.filter((r) => armed.has(r.symbol)).map((r) => r.symbol))}>Only armed now</button>
        <span className="inline-flex items-center gap-1">
          <button type="button" className={btn} onClick={() => set(byPnl.slice(0, topN).map((r) => r.symbol))}>Top</button>
          <select value={topN} onChange={(e) => setTopN(Number(e.target.value))} className="rounded border border-slate-700 bg-base px-1.5 py-1 text-xs text-slate-200" aria-label="How many top stocks">
            {[5, 10, 20, 30, 50, 100].map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
          </select>
          <span className="text-slate-500">by P&amp;L</span>
        </span>
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search stock"
          className="ml-auto rounded border border-slate-700 bg-base px-2 py-1 text-xs text-slate-200"
        />
        {query ? (
          <button type="button" className={btn} onClick={() => set(shownAll ? tickedList.filter((s) => !shown.some((r) => r.symbol === s)) : [...tickedList, ...shown.map((r) => r.symbol)])}>
            {shownAll ? "Untick" : "Tick"} the {shown.length} found
          </button>
        ) : null}
        {onArmMany ? (
          <button
            type="button"
            disabled={!tickedList.length}
            onClick={() => onArmMany(tickedList)}
            className="rounded-md bg-emerald-600 px-2.5 py-1 font-semibold text-white disabled:opacity-40"
            title="Opens the usual Arm ticked prompt: pick the bot, quantity and stop. Nothing is ordered."
          >
            Arm ticked ({tickedList.length})
          </button>
        ) : null}
      </div>
      <div className="max-h-96 overflow-auto rounded-lg border border-slate-800">
        <table className="min-w-full text-xs">
          <thead className="sticky top-0 bg-card text-left text-slate-500">
            <tr>
              <th className="w-8 px-2 py-1">
                <input
                  type="checkbox"
                  aria-label="Tick every stock shown"
                  checked={shownAll}
                  onChange={() => set(shownAll ? tickedList.filter((s) => !shown.some((r) => r.symbol === s)) : [...tickedList, ...shown.map((r) => r.symbol)])}
                />
              </th>
              <SortTh label="Stock" k="symbol" sort={sort} onSort={onSort} text />
              <SortTh label="Signals" k="signals" sort={sort} onSort={onSort} num title="SMA crosses the run found (before any check)" />
              <SortTh label="Trades" k="trades" sort={sort} onSort={onSort} num />
              <SortTh label="Win %" k="win_pct" sort={sort} onSort={onSort} num />
              <SortTh label="Before charges" k="gross" sort={sort} onSort={onSort} num />
              <SortTh label="After charges" k="net" sort={sort} onSort={onSort} num />
              <SortTh label="Per trade" k="per_trade" sort={sort} onSort={onSort} num />
            </tr>
          </thead>
          <tbody>
            {sorted.map((r) => (
              <tr key={r.symbol} onClick={() => flip(r.symbol)} className={clsx("cursor-pointer border-t border-slate-800/60 hover:bg-white/[0.03]", !ticked.has(r.symbol) && "opacity-50")}>
                <td className="px-2 py-1">
                  <input type="checkbox" checked={ticked.has(r.symbol)} onChange={() => flip(r.symbol)} onClick={(e) => e.stopPropagation()} aria-label={`Tick ${r.symbol}`} />
                </td>
                <td className="px-2 py-1 font-semibold text-slate-200">
                  {r.symbol}
                  {armed.has(r.symbol) ? <span className="ml-1 rounded px-1 text-[10px] font-normal text-emerald-300 ring-1 ring-inset ring-emerald-400/40">armed</span> : null}
                </td>
                <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.signals}</td>
                <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.trades}</td>
                <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.trades ? pct(r.win_pct) : "—"}</td>
                <td className={clsx("px-2 py-1 text-right tabular-nums", r.gross > 0 ? "text-emerald-300" : r.gross < 0 ? "text-rose-300" : "text-slate-400")}>{money(r.gross, true)}</td>
                <td className={clsx("px-2 py-1 text-right tabular-nums", r.net > 0 ? "text-emerald-300" : r.net < 0 ? "text-rose-300" : "text-slate-400")}>{money(r.net, true)}</td>
                <td className="px-2 py-1 text-right tabular-nums text-slate-300">{r.trades ? money(r.per_trade, true) : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
