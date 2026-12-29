"use client";

import DayCapTick from "./DayCapTick";
import PriceBasisPick from "./PriceBasisPick";
import { priceBasis } from "@/lib/priceBasis";
import { NewTag } from "@/components/ui/NewTag";
import { useEffect, useState, type FormEvent } from "react";
import { ChevronsLeft, ChevronsRight, History, Loader2, Pause, Play, Plus, RotateCcw, Square } from "lucide-react";
import clsx from "clsx";
import { money } from "@/lib/format";
import { MCX_REPLAY_BOT, smaApi, replayActive, replayStartBody, type ReplayInfo, type ResumableRun } from "@/lib/smaApi";
import { gateBacktest, gateNote } from "@/lib/backtestGate";

const HIDE_KEY = "replay.resumeHidden";
const SESSION_START = 9 * 60 + 15;
const SESSION_END = 15 * 60 + 30;
/** The minute a replayed day ends: 15:30 for stocks, MCX's close (23:30 / 23:55) for an MCX backtest (`session_end`). */
function endMinute(info: ReplayInfo | null | undefined): number {
  const m = /^(\d{2}):(\d{2})$/.exec(info?.session_end ?? "");
  return m ? Number(m[1]) * 60 + Number(m[2]) : SESSION_END;
}

/** "05 Oct" from YYYY-MM-DD. */
function shortDay(iso: string): string {
  const d = new Date(`${iso}T00:00:00+05:30`);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "Asia/Kolkata" });
}

/** The last finished weekday, as YYYY-MM-DD in IST. */
function lastTradingDay(): string {
  const fmt = (d: Date) =>
    new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(d);
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    weekday: "short",
    hourCycle: "h23",
  }).formatToParts(new Date());
  const hh = Number(parts.find((p) => p.type === "hour")?.value ?? 0);
  const mm = Number(parts.find((p) => p.type === "minute")?.value ?? 0);
  let d = new Date();
  // Today counts only after the close.
  if (hh * 60 + mm < SESSION_END) d = new Date(d.getTime() - 86_400_000);
  for (let i = 0; i < 7; i += 1) {
    const wd = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", weekday: "short" }).format(d);
    if (wd !== "Sat" && wd !== "Sun") break;
    d = new Date(d.getTime() - 86_400_000);
  }
  return fmt(d);
}

export function clockParts(iso: string | null): { label: string; minute: number } | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  const label = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    weekday: "short",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(d);
  const p = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(d);
  const n = (t: string) => Number(p.find((x) => x.type === t)?.value ?? 0);
  return { label, minute: n("hour") * 60 + n("minute") + n("second") / 60 };
}

/** How far the replay is, 0 to 1 (over every day of a multi-day run). */
export function replayProgress(info: ReplayInfo | null): number {
  if (!info) return 0;
  if (info.status === "FINISHED") return 1;
  const clock = clockParts(info.clock ?? null);
  const dayProgress = clock ? Math.min(1, Math.max(0, (clock.minute - SESSION_START) / (endMinute(info) - SESSION_START))) : 0;
  const daysTotal = info.days_total ?? 1;
  return daysTotal > 1 ? Math.min(1, ((info.day_index ?? 0) + dayProgress) / daysTotal) : dayProgress;
}

const hhmm = (minute: number) => `${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;

/**
 * Rewind / fast-forward on the replayed day: a slider from 09:15 to 15:30 (MCX: to its close) plus ± 5 / 15 minute buttons. Forward
 * fast-forwards on the same 10-second grid (same trades, only real time skipped); back replays the day from its
 * first candle up to there (its trades after that point go). The pause state is kept.
 */
export function ReplayScrub({ info, onChanged, compact = false }: { info: ReplayInfo; onChanged?: (info: ReplayInfo) => void; compact?: boolean }) {
  const [drag, setDrag] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const clock = clockParts(info.clock ?? null);
  const now = clock ? Math.round(clock.minute) : SESSION_START;
  const seeking = info.seeking ? clockParts(info.seeking) : null;
  const can = (info.status === "PLAYING" || info.status === "PAUSED") && !info.seeking;
  const value = drag ?? now;
  const seek = async (minute: number) => {
    const target = Math.min(endMinute(info) - 1, Math.max(SESSION_START, Math.round(minute)));
    setDrag(null);
    if (target === now || !can) return;
    setBusy(true);
    try {
      const next = await smaApi.replayControl("seek", undefined, hhmm(target));
      onChanged?.(next);
    } catch {
      /* the replay bar shows the error on its next poll */
    } finally {
      setBusy(false);
    }
  };
  const jump = (delta: number) => void seek(now + delta);
  const btn = "grid h-7 min-w-7 shrink-0 place-items-center rounded-md px-1 font-mono text-[10px] text-violet-100 ring-1 ring-inset ring-violet-300/40 hover:bg-violet-400/15 disabled:opacity-40";
  return (
    <span className={clsx("flex min-w-0 items-center gap-1", compact ? "w-full" : "w-full sm:w-auto sm:min-w-[260px] sm:flex-1")} role="group" aria-label="Rewind or fast-forward the replay">
      <button type="button" disabled={!can || busy} onClick={() => jump(-15)} className={btn} title="Back 15 minutes (the day replays to there)" aria-label="Back 15 minutes">
        <ChevronsLeft size={11} aria-hidden />15
      </button>
      <button type="button" disabled={!can || busy} onClick={() => jump(-5)} className={btn} title="Back 5 minutes" aria-label="Back 5 minutes">
        <ChevronsLeft size={11} aria-hidden />5
      </button>
      <input
        type="range"
        min={SESSION_START}
        max={endMinute(info) - 1}
        step={1}
        value={value}
        disabled={!can || busy}
        onChange={(e) => setDrag(Number(e.target.value))}
        onMouseUp={(e) => void seek(Number((e.target as HTMLInputElement).value))}
        onTouchEnd={(e) => void seek(Number((e.target as HTMLInputElement).value))}
        onKeyUp={(e) => {
          if (["ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"].includes(e.key)) void seek(Number((e.target as HTMLInputElement).value));
        }}
        aria-label="Replay time"
        aria-valuetext={`${hhmm(value)} IST`}
        title={seeking ? `Moving to ${hhmm(Math.round(seeking.minute))}…` : `${hhmm(value)} IST — drag left to rewind, right to fast-forward`}
        className="h-1.5 min-w-0 flex-1 cursor-pointer accent-violet-400 disabled:cursor-default"
      />
      <span className={clsx("w-11 shrink-0 text-center font-mono text-[11px]", seeking ? "text-amber-300" : "text-violet-100")} aria-live="off">
        {seeking ? `→${hhmm(Math.round(seeking.minute))}` : hhmm(value)}
      </span>
      <button type="button" disabled={!can || busy} onClick={() => jump(5)} className={btn} title="Forward 5 minutes (fast-forward)" aria-label="Forward 5 minutes">
        5<ChevronsRight size={11} aria-hidden />
      </button>
      <button type="button" disabled={!can || busy} onClick={() => jump(15)} className={btn} title="Forward 15 minutes (fast-forward)" aria-label="Forward 15 minutes">
        15<ChevronsRight size={11} aria-hidden />
      </button>
    </span>
  );
}

/** The replay in the terminal's top strip: replayed time, day, progress, pause and stop. */
export function ReplayChip({ info, onChanged }: { info: ReplayInfo; onChanged?: (info: ReplayInfo) => void }) {
  const [busy, setBusy] = useState(false);
  const clock = clockParts(info.clock ?? null);
  const short = clock ? clock.label.replace(/^\w+,?\s*/, "").replace(/\s*\d{4},?/, "").replace(/:\d{2}$/, "") : "—";
  const daysTotal = info.days_total ?? 1;
  const playing = info.status === "PLAYING";
  const act = async (action: "pause" | "play" | "stop") => {
    setBusy(true);
    try {
      const next = await smaApi.replayControl(action);
      onChanged?.(next);
    } catch {
      /* the replay bar below shows the error on its next poll */
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span className="min-w-0">
        <span className="block truncate font-mono text-xs text-violet-100">
          {info.status === "LOADING" ? (
            "Loading…"
          ) : info.finding ? (
            <span title={`Finding which stocks to arm: ${info.finding}. The day plays once they are found.`}>Finding stocks…</span>
          ) : (
            short
          )}
          {daysTotal > 1 ? <span className="ml-1 font-sans text-xs font-normal text-violet-300">D{Math.min((info.day_index ?? 0) + 1, daysTotal)}/{daysTotal}</span> : null}
        </span>
        <span className="mt-0.5 block h-1 w-full overflow-hidden rounded-full bg-black/40" aria-hidden>
          <span className="block h-full rounded-full bg-violet-400" style={{ width: `${replayProgress(info) * 100}%` }} />
        </span>
      </span>
      {info.status === "PLAYING" || info.status === "PAUSED" ? (
        <button
          type="button"
          disabled={busy}
          onClick={() => void act(playing ? "pause" : "play")}
          aria-label={playing ? "Pause replay" : "Play replay"}
          title={playing ? "Pause replay" : "Play replay"}
          className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-violet-100 ring-1 ring-inset ring-violet-300/40 hover:bg-violet-400/15 disabled:opacity-50"
        >
          {playing ? <Pause size={12} aria-hidden /> : <Play size={12} aria-hidden />}
        </button>
      ) : null}
      {info.status === "PLAYING" || info.status === "PAUSED" ? (
        <span className="hidden items-center gap-0.5 md:flex" role="group" aria-label="Replay back or forward">
          {[-5, 5].map((delta) => (
            <button
              key={delta}
              type="button"
              disabled={busy || Boolean(info.seeking)}
              onClick={() => {
                const minute = clock ? Math.round(clock.minute) + delta : null;
                if (minute == null) return;
                setBusy(true);
                smaApi
                  .replayControl("seek", undefined, hhmm(Math.min(endMinute(info) - 1, Math.max(SESSION_START, minute))))
                  .then((next) => onChanged?.(next))
                  .catch(() => undefined)
                  .finally(() => setBusy(false));
              }}
              title={delta < 0 ? "Back 5 minutes (the day replays to there)" : "Forward 5 minutes (fast-forward)"}
              aria-label={delta < 0 ? "Back 5 minutes" : "Forward 5 minutes"}
              className="grid h-7 min-w-7 shrink-0 place-items-center rounded-md px-1 font-mono text-[10px] text-violet-100 ring-1 ring-inset ring-violet-300/40 hover:bg-violet-400/15 disabled:opacity-40"
            >
              {delta < 0 ? <ChevronsLeft size={11} aria-hidden /> : null}5{delta > 0 ? <ChevronsRight size={11} aria-hidden /> : null}
            </button>
          ))}
        </span>
      ) : null}
      <button
        type="button"
        disabled={busy}
        onClick={() => void act("stop")}
        aria-label="Stop replay"
        title="Stop replay. Open replay positions close at the replay price."
        className="grid h-7 w-7 shrink-0 place-items-center rounded-md bg-white/10 text-white hover:bg-white/15 disabled:opacity-50"
      >
        <Square size={11} aria-hidden />
      </button>
    </span>
  );
}

type Props = {
  info: ReplayInfo | null;
  /** The desk is in LIVE mode: replay is refused. */
  live: boolean;
  armedCount: number;
  onChanged: (info: ReplayInfo) => void;
  /** The desk's bot: its settings and armed stocks are what a replay started here plays. */
  bot?: number;
  botName?: string;
  /** The replayed engine's per-stock lines (state.books[].note): why an armed stock has no order yet. */
  notes?: Record<string, string>;
  /** Auto-arm replay: each stock's P&L on the day being played (closed + open, before charges) and its open part. */
  pnl?: Record<string, StockPnl>;
};

type StockPnl = { day: number; open: number };

/** A signed rupee amount, green when up and red when down. */
function Pnl({ value }: { value: number }) {
  const cls = value > 0 ? "text-emerald-300" : value < 0 ? "text-rose-300" : "text-violet-200/70";
  return <span className={clsx("font-mono", cls)}>{money(value, true)}</span>;
}

/**
 * The run's closed P&L per stock on the days played before the one on screen (before charges), from the run detail.
 * Read once per replayed day (and once when the replay pauses or ends), never on a timer: the run detail is a heavy
 * call and every request on the backtest server shares the replay's event loop. Today's part comes from the live
 * books (`pnl[].day`), so the run figure follows the screen without polling.
 */
function useEarlierDays(info: ReplayInfo | null): { closed: Record<string, number>; live: boolean } | null {
  const [earlier, setEarlier] = useState<Record<string, number> | null>(null);
  const runId = info?.run_id ?? null;
  const date = info?.date ?? null;
  const playing = info?.status === "PLAYING";
  // Once the run has ended the books no longer stand for "this day", so the run detail gives every day, this one too.
  const live = info?.status === "PLAYING" || info?.status === "PAUSED";
  useEffect(() => {
    if (runId == null || !date) {
      setEarlier(null);
      return;
    }
    let gone = false;
    smaApi
      .replayRun(runId)
      .then((run) => {
        if (gone) return;
        setEarlier(
          Object.fromEntries(
            (run.stocks ?? []).map((s) => [s.symbol, (s.days ?? []).filter((d) => (live ? d.date < date : d.date <= date)).reduce((sum, d) => sum + d.gross, 0)]),
          ),
        );
      })
      .catch(() => undefined);
    return () => {
      gone = true;
    };
  }, [runId, date, playing, live]);
  return earlier == null ? null : { closed: earlier, live };
}

/** Practise on a past day's real Groww candles. Never sends an order. */
/**
 * Auto-arm replay (backend auto_arm.py): a stock is armed only at the minute the auto-arm would have armed it, so the
 * bar lists the stocks armed by the replay clock (with that minute and why) and counts the ones still to come.
 */
function AutoArmLine({ info, notes, pnl }: { info: ReplayInfo | null; notes?: Record<string, string>; pnl?: Record<string, StockPnl> }) {
  const earlier = useEarlierDays(info);
  if (!info || info.status === "LOADING") {
    return <span>Stocks are armed one by one at their own minute as the day plays · practice only — no orders reach Groww</span>;
  }
  if (info.finding) {
    return <span>Finding the next day&apos;s arm minutes — {info.finding} · practice only — no orders reach Groww</span>;
  }
  const picks = (info.date ? info.picks?.[info.date] : undefined) ?? [];
  const now = clockParts(info.clock ?? null)?.minute ?? 0;
  const minute = (at?: string | null) => {
    const [h, m] = String(at ?? "99:99").split(":").map(Number);
    return h * 60 + m;
  };
  const armed = picks.filter((p) => minute(p.at) <= now);
  const waiting = picks.filter((p) => minute(p.at) > now).sort((a, b) => minute(a.at) - minute(b.at));
  // Run so far = closed trades of the days played before this one (run detail) + this day's closed and open (books).
  const today = (symbol: string) => (earlier?.live ? (pnl?.[symbol]?.day ?? 0) : 0);
  const runOf = (symbol: string) => (earlier?.closed[symbol] ?? 0) + today(symbol);
  const dayTotal = armed.reduce((sum, p) => sum + (pnl?.[p.symbol]?.day ?? 0), 0);
  const todayTotal = earlier?.live ? Object.values(pnl ?? {}).reduce((sum, p) => sum + (p.day ?? 0), 0) : 0;
  const runTotal = earlier ? Object.values(earlier.closed).reduce((sum, v) => sum + v, 0) + todayTotal : null;
  const multi = (info.days?.length ?? 0) > 1;
  return (
    <div className="w-full">
      <p>
        {armed.length ? `Armed so far (${armed.length}):` : "Nothing armed yet"}
        {waiting.length ? ` · ${waiting.length} more later today (next ${waiting[0].symbol} at ${waiting[0].at})` : picks.length ? "" : " · no stock met the rule this day"}
        {" · "}practice only — no orders reach Groww
      </p>
      {pnl || runTotal != null ? (
        <p className="mt-0.5 font-semibold text-violet-50" title="Before charges, like the rest of the screens. Day = closed + open trades on the day being played; run = every day played so far.">
          {pnl ? (
            <>
              <NewTag id="autoarm-pnl" /> P&amp;L this day: <Pnl value={dayTotal} />
            </>
          ) : null}
          {runTotal != null && multi ? (
            <>
              {pnl ? " · " : ""}whole run so far: <Pnl value={runTotal} />
            </>
          ) : null}
          <span className="font-normal text-violet-200/70"> · before charges</span>
        </p>
      ) : null}
      {armed.length ? (
        <ul className="mt-0.5 max-h-28 space-y-0.5 overflow-y-auto">
          {armed.map((p) => (
            <li key={p.symbol} className="truncate" title={notes?.[p.symbol] ?? ""}>
              <b className="text-violet-50">{p.symbol}</b>
              {pnl?.[p.symbol] ? (
                <>
                  {" "}
                  <Pnl value={pnl[p.symbol].day} />
                </>
              ) : null}
              {multi && earlier ? (
                <span className="text-violet-200/70">
                  {" "}
                  (run <Pnl value={runOf(p.symbol)} />)
                </span>
              ) : null}{" "}
              armed {p.at}
              {p.why ? ` (${p.why})` : ""}
              {notes?.[p.symbol] ? <span className="text-violet-200/70"> · {notes[p.symbol]}</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export function ReplayBar({ info, live, armedCount, onChanged, bot = 1, botName, notes, pnl }: Props) {
  const [day, setDay] = useState(lastTradingDay);
  const [endDay, setEndDay] = useState(lastTradingDay);
  const [start, setStart] = useState("09:15");
  const [speed, setSpeed] = useState(60);
  // Replay as armed (arm log): each stock trades only while it was armed live that day.
  const [asArmed, setAsArmed] = useState(false);
  // Play the hand-offs (handoff_chain.py): a stock handed to Bot 2 / Bot 3 stays in the run on that bot's settings.
  const [playHandoffs, setPlayHandoffs] = useState(true);
  const [dayCap, setDayCap] = useState(true);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  // The MCX desk's backtests (backend mcx_replay.py): MCX's hours, no "as armed" log and no stock-bot hand-offs.
  const mcx = bot === MCX_REPLAY_BOT;
  // While a backtest plays, "New backtest" opens the start form under the bar (the busy question then asks).
  const [newOpen, setNewOpen] = useState(false);
  const active = replayActive(info);

  const run = async (fn: () => Promise<ReplayInfo>) => {
    setBusy(true);
    setMsg(null);
    try {
      onChanged(await fn());
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Replay request failed");
    } finally {
      setBusy(false);
    }
  };

  // A run a deploy (or Stop) cut short: offer to carry on from the first unfinished day.
  const [resumable, setResumable] = useState<ResumableRun | null>(null);
  useEffect(() => {
    if (active) return;
    let live = true;
    smaApi
      .replayResumable(bot)
      .then((runs) => {
        if (!live) return;
        let hidden: string[] = [];
        try {
          hidden = JSON.parse(localStorage.getItem(HIDE_KEY) ?? "[]");
        } catch {
          /* private window */
        }
        setResumable(runs.find((r) => !hidden.includes(String(r.id))) ?? null);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [active, bot, info?.status]);
  const hideResume = (id: number) => {
    try {
      const hidden: string[] = JSON.parse(localStorage.getItem(HIDE_KEY) ?? "[]");
      localStorage.setItem(HIDE_KEY, JSON.stringify([...hidden, String(id)].slice(-50)));
    } catch {
      /* private window */
    }
    setResumable(null);
  };

  /** Start (or resume) through the busy check: a bot already playing a backtest asks to stop it, queue this, or cancel. */
  const gated = async (label: string, queue: { path: string; payload: Record<string, unknown> }, fn: () => Promise<ReplayInfo>) => {
    setBusy(true);
    setMsg(null);
    setNote(null);
    try {
      const g = await gateBacktest(bot, { label, queue });
      if (g !== "go") {
        setNote(gateNote(g, bot));
        return;
      }
      onChanged(await fn());
      setNewOpen(false);
    } catch (err) {
      setMsg(err instanceof Error ? err.message : "Replay request failed");
    } finally {
      setBusy(false);
    }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    const args = [
      day,
      asArmed && !mcx ? "09:15" : start,
      speed,
      endDay && endDay !== day ? endDay : undefined,
      undefined,
      bot,
      asArmed && !mcx,
      playHandoffs && !mcx,
      "replay",
      { day_cap: dayCap, price_basis: priceBasis() },
    ] as const;
    const days = endDay && endDay !== day ? `${day} → ${endDay}` : day;
    void gated(
      `replay ${days}${asArmed && !mcx ? " as armed live" : ` of the ${armedCount} armed ${mcx ? "commodity(ies)" : "stock(s)"}`}`,
      { path: "/api/replay/start", payload: replayStartBody(...args) },
      () => smaApi.replayStart(...args),
    );
  };

  const startSection = (
      <section aria-label="Replay a past day" className="rounded-xl border border-violet-500/60 bg-violet-500/[0.10]">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="flex min-h-11 w-full items-center gap-2 rounded-t-xl bg-violet-700 px-3 text-left text-sm text-white hover:bg-violet-600"
        >
          <History size={16} aria-hidden />
          <span className="font-semibold">Replay past days</span>
          <NewTag id="replay-90-days" link={false} />
          <span className="hidden text-xs text-white sm:inline">
            — practise on real Groww candles from one day or a range up to 90 days. Practice money only.
          </span>
          <span className="ml-auto text-xs text-white/90 underline-offset-2 hover:underline">{open ? "Hide help" : "How it works"}</span>
        </button>
        {/* The dates and Start replay are always on screen; the header only folds the help text. */}
        <form onSubmit={submit} className="flex flex-wrap items-end gap-2 px-3 py-2">
            <label className="flex flex-col gap-0.5 text-xs font-medium uppercase tracking-wider text-slate-400">
              From
              <input
                type="date"
                value={day}
                onChange={(e) => {
                  setDay(e.target.value);
                  if (!endDay || endDay < e.target.value) setEndDay(e.target.value);
                }}
                className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 font-mono text-sm normal-case tracking-normal text-slate-100 [color-scheme:dark]"
              />
            </label>
            <label className="flex flex-col gap-0.5 text-xs font-medium uppercase tracking-wider text-slate-400">
              To
              <input
                type="date"
                value={endDay}
                min={day}
                onChange={(e) => setEndDay(e.target.value)}
                className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 font-mono text-sm normal-case tracking-normal text-slate-100 [color-scheme:dark]"
              />
            </label>
            <label className="flex flex-col gap-0.5 text-xs font-medium uppercase tracking-wider text-slate-400">
              Start (IST)
              <input
                type="time"
                value={start}
                min="09:15"
                max={mcx ? "23:15" : "15:14"}
                onChange={(e) => setStart(e.target.value)}
                className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 font-mono text-sm normal-case tracking-normal text-slate-100 [color-scheme:dark]"
              />
            </label>
            <label className="flex flex-col gap-0.5 text-xs font-medium uppercase tracking-wider text-slate-400">
              Speed
              <select
                value={speed}
                onChange={(e) => setSpeed(Number(e.target.value))}
                className="min-h-9 rounded-md border border-white/15 bg-black/30 px-2 text-sm normal-case tracking-normal text-slate-100"
              >
                <option value={1}>1× real time</option>
                <option value={10}>10×</option>
                <option value={60}>60× (1 candle / s)</option>
                <option value={300}>300×</option>
              </select>
            </label>
            {mcx ? null : (
            <>
            <label
              className="flex min-h-9 items-center gap-1.5 self-end text-xs text-slate-200"
              title="Replay the stocks this bot had armed on those days, each one only from the time it was armed live until it was taken off (see the Arm log). Starts at 09:15; the armed list on screen is not used."
            >
              <input
                type="checkbox"
                checked={asArmed}
                onChange={(e) => setAsArmed(e.target.checked)}
                className="accent-violet-400"
              />
              As armed live
            </label>
            <label
              className="flex min-h-9 items-center gap-1.5 self-end text-xs text-slate-200"
              title="When a hand-off moves a stock (a recovery or losing V-turn to Bot 2, a breakout to Bot 3), the stock stays in this backtest and trades from then on with that bot's settings, so you can see Bot 2 and Bot 3 at work. Their trades are marked 'as Bot 2' / 'as Bot 3'. The live Trade lists are not touched. Off: the stock leaves the backtest and really moves on the live lists (the old way)."
            >
              <input
                type="checkbox"
                checked={playHandoffs}
                onChange={(e) => setPlayHandoffs(e.target.checked)}
                className="accent-violet-400"
              />
              Play hand-offs (Bot 2 / Bot 3)
            </label>
            </>
            )}
            <DayCapTick on={dayCap} onChange={setDayCap} />
            <PriceBasisPick />
            <button
              type="submit"
              disabled={busy || live || (armedCount === 0 && !(asArmed && !mcx))}
              className="flex min-h-9 items-center gap-1.5 rounded-md bg-violet-500 px-3 text-sm font-semibold text-white hover:bg-violet-400 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? <Loader2 size={14} aria-hidden className="animate-spin" /> : <Play size={14} aria-hidden />}
              {endDay && endDay !== day ? "Start multi-day replay" : "Start replay"}
            </button>
            <p className="basis-full text-xs leading-snug text-slate-400">
              {live
                ? `Switch ${botName ?? "this bot"} to PAPER to replay its settings. `
                : mcx
                  ? armedCount === 0
                    ? "Arm at least one commodity in the Commodities panel first. "
                    : `Replays the ${armedCount} armed commodit${armedCount > 1 ? "ies" : "y"} with the MCX desk's settings, each day from 09:15 to MCX's close (23:30 or 23:55 IST). `
                : asArmed
                  ? `Replays the stocks ${botName ?? "this bot"} had armed on those days, each only while it was armed live (see the Arm log), from 09:15. `
                  : armedCount === 0
                  ? "Arm at least one stock in the Stocks panel first. "
                  : `Replays the ${armedCount} armed stock${armedCount > 1 ? "s" : ""} with ${botName ? `${botName}'s` : "your current"} settings. `}
              {open && mcx ? (
                <>
              The bot trades each MCX day as it would live (signals, checks, stop, target, your cut-off and square-off
              times), in lots with MCX&apos;s charges, then moves to the next weekday. A range is up to 90 days. Candles are
              Groww&apos;s 1-minute MCX candles of each commodity&apos;s current contract when the desk&apos;s Groww login serves MCX;
              without it the run plays simulated prices and says so. Each run is saved in the Backtests tab; its trades
              go to the REPLAY book and never touch the MCX desk&apos;s own book. Nothing is ever sent to Groww.
                </>
              ) : open ? (
                <>
              The bot trades each day as it would live (crosses, filters, stop, target, 15:00 cut-off, 15:15
              square-off), then moves to the next trading day; weekends and holidays are skipped. A range is up to 90
              days (about 60 trading days). Each run, with the settings it used, is saved in the Backtests tab of the trade blotter.
              Replay trades go to a separate REPLAY book and never touch today’s PAPER or LIVE results. Needs a Groww
              login for the candles; nothing is ever sent to Groww.
                </>
              ) : null}
            </p>
            {msg || (!active && info?.error) ? (
              <p role="alert" className="basis-full text-xs text-rose-300">
                {msg || info?.error}
              </p>
            ) : null}
            {note ? (
              <p role="status" className="basis-full text-xs text-sky-200">
                {note}
              </p>
            ) : null}
          </form>
        {resumable ? (
          <div role="status" className="flex flex-wrap items-center gap-2 border-t border-violet-400/20 px-3 py-1.5 text-xs">
            <RotateCcw size={13} aria-hidden className="text-slate-400" />
            <span className="text-slate-400">
              Run #{resumable.id} ({shortDay(resumable.start_date)} → {shortDay(resumable.end_date)}) stopped after day{" "}
              {resumable.days_done} of {resumable.days_total}
              {resumable.status === "INTERRUPTED" ? " when the server restarted" : ""}. Carry on from day {resumable.days_done + 1}
              {resumable.next_day ? ` (${shortDay(resumable.next_day)})` : ""}?
            </span>
            <span className="ml-auto flex gap-1.5">
              <button
                type="button"
                disabled={busy || live}
                onClick={() =>
                  void gated(
                    `resume run #${resumable.id} from day ${resumable.days_done + 1}`,
                    { path: "/api/replay/resume", payload: { run_id: resumable.id, speed } },
                    () => smaApi.replayResume(resumable.id, speed, resumable.bot),
                  )
                }
                className="inline-flex min-h-8 items-center gap-1 rounded-md px-2 text-xs font-semibold text-violet-300 ring-1 ring-inset ring-violet-400/40 hover:bg-violet-500/10 disabled:opacity-50"
                title={live ? "Switch this bot to PAPER to replay" : "Finished days keep their results; the unfinished day plays again from 09:15 with the run's saved settings"}
              >
                {busy ? <Loader2 size={13} aria-hidden className="animate-spin" /> : <Play size={13} aria-hidden />} Resume
              </button>
              <button
                type="button"
                onClick={() => hideResume(resumable.id)}
                className="min-h-8 rounded-md px-2 text-xs text-slate-400 hover:text-slate-200"
              >
                Not now
              </button>
            </span>
          </div>
        ) : null}
      </section>
  );
  if (!active) return startSection;

  const clock = clockParts(info?.clock ?? null);
  const autoArm = info?.pick_rule?.kind === "AUTOARM";
  const daysTotal = info?.days_total ?? 1;
  const multi = daysTotal > 1;
  const dayIndex = info?.day_index ?? 0;
  const progress = replayProgress(info);
  const playing = info?.status === "PLAYING";
  const lagging = playing && info && info.effective_speed > 0 && info.effective_speed < info.speed * 0.8;
  // Playing or paused, the bar shrinks: the top strip already shows the time, day, pause and stop.
  const compact = info?.status === "PLAYING" || info?.status === "PAUSED";

  return (
    <>
    <section
      aria-label="Replay"
      className={clsx(
        "rounded-xl bg-violet-500/[0.10]",
        compact ? "border border-violet-400/40 px-2 py-1" : "border-2 border-violet-400/60 px-3 py-2 shadow-[0_0_24px_rgba(139,92,246,0.15)]"
      )}
    >
      <div className={clsx("flex flex-wrap items-center gap-x-3", compact ? "gap-y-1" : "gap-y-2")}>
        <span className="rounded-md bg-violet-500 px-2 py-0.5 text-xs font-bold uppercase tracking-wider text-white">
          Replay
        </span>
        {info?.status === "LOADING" ? (
          <span className="flex items-center gap-2 text-sm text-violet-100">
            <Loader2 size={14} aria-hidden className="animate-spin" />
            {info.waiting
              ? `Not started yet, ${info.waiting}. It starts by itself once there is room`
              : info.pick_rule?.kind !== "AUTOARM"
              ? `Loading Groww candles… ${info.loaded}/${info.total} stocks`
              : info.finding
                ? `Finding the minute each stock would have been armed — ${info.finding} (stops once the day's picks are full). Trading starts once every arm minute is found; each stock then trades from its own minute`
                : `Downloading the candles of ${info.loaded}/${info.total} stocks to find the minute each one would have been armed — none is armed yet`}
          </span>
        ) : (
          <span className={clsx("font-mono text-violet-50", compact ? "text-xs" : "text-sm")} aria-live="off">
            {clock?.label ?? "—"} IST
          </span>
        )}
        {multi && info?.status !== "LOADING" ? (
          <span className="rounded-md bg-violet-400/20 px-2 py-0.5 text-xs font-semibold text-violet-100">
            Day {Math.min(dayIndex + 1, daysTotal)} of {daysTotal}
          </span>
        ) : null}
        {info?.status === "FINISHED" ? (
          <span className="text-xs font-semibold text-emerald-300">
            {multi ? "Run finished — results in the Backtests tab" : "Day finished"}
          </span>
        ) : null}
        {lagging ? (
          <span className="text-xs text-amber-300" title="The server is busy; the replay plays as fast as it can.">
            running at ~{Math.round(info!.effective_speed)}×
          </span>
        ) : null}
        <span className="ml-auto flex flex-wrap items-center gap-1.5">
          <span role="group" aria-label="Replay speed" className="inline-flex rounded-md ring-1 ring-inset ring-violet-300/30">
            {(info?.speeds ?? [1, 10, 60, 300]).map((s) => (
              <button
                key={s}
                type="button"
                aria-pressed={info?.speed === s}
                disabled={busy || info?.status === "LOADING" || info?.status === "FINISHED"}
                onClick={() => void run(() => smaApi.replayControl("speed", s))}
                className={clsx(
                  "min-h-9 min-w-10 px-2 font-mono text-xs first:rounded-l-md last:rounded-r-md disabled:opacity-50",
                  info?.speed === s ? "bg-violet-400/30 font-semibold text-white" : "text-violet-100 hover:bg-violet-400/10"
                )}
              >
                {s}×
              </button>
            ))}
          </span>
          {info?.status === "PLAYING" || info?.status === "PAUSED" ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => void run(() => smaApi.replayControl(playing ? "pause" : "play"))}
              className="flex min-h-9 items-center gap-1 rounded-md px-2.5 text-xs font-semibold text-violet-50 ring-1 ring-inset ring-violet-300/40 hover:bg-violet-400/15 disabled:opacity-50"
            >
              {playing ? <Pause size={13} aria-hidden /> : <Play size={13} aria-hidden />}
              {playing ? "Pause" : "Play"}
            </button>
          ) : null}
          <button
            type="button"
            aria-expanded={newOpen}
            onClick={() => setNewOpen((v) => !v)}
            title="Start another backtest on this bot: you are asked whether to stop this one, queue the new one, or cancel"
            className="flex min-h-9 items-center gap-1 rounded-md px-2.5 text-xs font-semibold text-violet-50 ring-1 ring-inset ring-violet-300/40 hover:bg-violet-400/15"
          >
            <Plus size={13} aria-hidden />
            New backtest
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void run(() => smaApi.replayControl("stop"))}
            title="End the replay. The chart stays on the replayed day; use Back to live on the chart for today. Open replay positions close at the replay price."
            className="flex min-h-9 items-center gap-1 rounded-md bg-white/10 px-2.5 text-xs font-semibold text-white hover:bg-white/15 disabled:opacity-50"
          >
            <Square size={12} aria-hidden />
            {info?.status === "FINISHED" ? "End replay" : "Stop replay"}
          </button>
        </span>
      </div>
      <div className={clsx("overflow-hidden rounded-full bg-black/40", compact ? "mt-1 h-1" : "mt-2 h-1.5")} aria-hidden>
        <div className="h-full rounded-full bg-violet-400 transition-[width]" style={{ width: `${progress * 100}%` }} />
      </div>
      {info && (info.status === "PLAYING" || info.status === "PAUSED") ? (
        <div className="mt-1 flex items-center gap-2">
          <ReplayScrub info={info} onChanged={onChanged} compact={compact} />
        </div>
      ) : null}
      <div className={clsx("mt-1 flex-wrap justify-between gap-x-3 text-xs text-violet-200/80", compact && !autoArm ? "hidden" : "flex")}>
        {autoArm ? (
          <AutoArmLine info={info} notes={notes} pnl={pnl} />
        ) : (
          <span>
            {info?.symbols.length ? `${info.symbols.join(", ")} · ` : ""}practice only — no orders reach Groww
          </span>
        )}
        <span>
          {info?.market === "MCX" ? `MCX · ${info.feed === "GROWW" ? "Groww candles" : "simulated prices"} · ` : ""}
          {multi && info?.date && info?.end_date ? `${info.days?.[0] ?? info.date} → ${info.end_date}` : `09:15 → ${info?.session_end ?? "15:30"}`}
        </span>
      </div>
      {info?.chain && Object.keys(info.chain.on_bot).length ? (
        <p className="mt-1 text-xs text-sky-200" title="Hand-offs played in this backtest: these stocks now trade with the named bot's settings.">
          Hand-offs:{" "}
          {Object.entries(info.chain.on_bot)
            .map(([name, n]) => `${name} → Bot ${n}`)
            .join(", ")}
          {info.chain.return_eod ? " (back on this bot each new day)" : ""}
        </p>
      ) : null}
      {msg || info?.error ? (
        <p role="alert" className="mt-1 text-xs text-amber-300">
          {msg || info?.error}
        </p>
      ) : null}
      {note && !newOpen ? (
        <p role="status" className="mt-1 text-xs text-sky-200">
          {note}
        </p>
      ) : null}
    </section>
    {newOpen ? <div className="mt-2">{startSection}</div> : null}
    </>
  );
}
