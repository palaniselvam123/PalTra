"use client";

import { usePinned } from "@/lib/usePinned";
import { PinToggle } from "@/components/ui/PinToggle";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { WalletChip } from "@/components/Wallet/WalletChip";
import { AlertTriangle, ArrowRightLeft, Ban, CandlestickChart, ChevronDown, LineChart, ListChecks, Loader2, Moon, ScanSearch, Search, Sun } from "lucide-react";
import { OpenPnlLog } from "@/components/Terminal/OpenPnlLog";
import { ArmLog } from "@/components/Terminal/ArmLog";
import { LiveMissed } from "@/components/Terminal/LiveMissed";
import { HandoffTrail } from "@/components/Terminal/HandoffTrail";
import { ScanArm } from "@/components/Terminal/ScanArm";
import { useTheme } from "@/hooks/useTheme";
import { useTitle } from "@/lib/useTitle";
import clsx from "clsx";
import { inr, smaApi, px, type BotSummary, type CloseWait, type Desk, type ReplayInfo, type SmaConfig, type SmaState, type StockRegime } from "@/lib/smaApi";
import { StatusBar } from "./StatusBar";
import { DeskNav, PhoneNav } from "@/components/Layout/MainNav";
import { serverBadge } from "@/components/ServerAccent";
import { useServerRole } from "@/hooks/useServerRole";
import { Skeleton } from "./ui";
import { StockCard } from "./StockCard";
import { ControlBar } from "./ControlBar";
import { ReviewCards } from "./ReviewCard";
import { ownSummary } from "./StrategyConfigPanel";
import { ArmPrompt } from "./ArmPrompt";
import { inTab, type TerminalTab } from "./SectionTabs";
import { TRADE_LIST_MAX } from "@/lib/limits";
import { NewTag } from "@/components/ui/NewTag";

const DEFAULTS = ["KIRLOSFER", "ANTELOPUS"];
const ARM_LIMIT = TRADE_LIST_MAX;
// The research desk shares the live bot's Groww quota, so it arms fewer stocks.
const RESEARCH_ARM_LIMIT = 10;
// The MCX desk can arm every commodity it knows.
const MCX_ARM_LIMIT = 14;

/** "Armed now: 3 up · 2 down · 5 choppy" from each armed stock's trend read (display only). */
function RegimeSummary({
  armed,
  bookBySymbol,
}: {
  armed: string[];
  bookBySymbol: Map<string, { regime?: StockRegime | null }>;
}) {
  const reads = armed.map((s) => ({ s, r: bookBySymbol.get(s)?.regime ?? null }));
  const up = reads.filter((x) => x.r?.phase === "BULL").map((x) => x.s);
  const down = reads.filter((x) => x.r?.phase === "BEAR").map((x) => x.s);
  const chop = reads.filter((x) => x.r?.phase === "CHOP" && !x.r?.phase_early).map((x) => x.s);
  const none = reads.filter((x) => !x.r?.phase || (x.r.phase === "CHOP" && x.r.phase_early)).length;
  if (!armed.length || up.length + down.length + chop.length + none === 0) return null;
  const list = (names: string[]) => (names.length ? names.join(", ") : "none");
  return (
    <p className="px-2 pb-1 text-xs text-slate-400" aria-label="Armed stocks by trend phase">
      Armed now:{" "}
      <span className="font-semibold text-sky-300" title={`Strong up phase: ${list(up)}`}>{up.length} up ↑</span> ·{" "}
      <span className="font-semibold text-violet-300" title={`Strong down phase: ${list(down)}`}>{down.length} down ↓</span> ·{" "}
      <span className="font-semibold text-amber-300" title={`Choppy: ${list(chop)}`}>{chop.length} choppy</span>
      {none ? <span title="Not enough of today's candles have closed to tell"> · {none} too early to tell</span> : null}
    </p>
  );
}

/** Stocks a panic / square-off / exit could not close, or that take no new order, because a LIVE order's state on
 * Groww is unknown (or its stop cancel is not confirmed). Shown in red under the header, each stock named, until it
 * clears: a halt line must never make a panic that left a position open look done. */
function CloseWaits({ waits }: { waits?: CloseWait[] }) {
  if (!waits?.length) return null;
  return (
    <div role="alert" className="border-t border-rose-500/50 bg-rose-500/15 px-4 py-2 text-xs text-rose-200">
      <div className="flex items-center gap-1.5 font-semibold text-rose-100">
        <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden />
        {waits.some((w) => w.held && w.close)
          ? `Not closed: ${waits.filter((w) => w.held && w.close).map((w) => w.symbol).join(", ")}. Check ${waits.length > 1 ? "them" : "it"} on Groww now.`
          : `Order state unknown: ${waits.map((w) => w.symbol).join(", ")}. Check on Groww.`}
      </div>
      <ul className="mt-1 space-y-1">
        {waits.map((w) => (
          <li key={w.symbol}>
            <span className="font-semibold text-rose-100">{w.symbol}</span>
            {w.held && w.qty ? ` (${w.side} ${w.qty})` : ""}
            {w.held && w.close ? ` — ${w.close} could not close it. ` : w.held ? " — held. " : " — "}
            {w.why} <span className="font-semibold">{w.check}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** A panic's answer: the stocks it could not close, in words (empty when it closed everything). */
function notClosedText(rows: { bot?: number; not_closed?: CloseWait[] }[]): string {
  const parts = rows.flatMap((r) =>
    (r.not_closed ?? [])
      .filter((w) => w.held)
      .map((w) => `${r.bot ? `Bot ${r.bot} ` : ""}${w.symbol}`),
  );
  return parts.length
    ? `Panic could NOT close ${parts.join(", ")}: an order's state on Groww is unknown or its stop cancel is not confirmed. Check ${parts.length > 1 ? "them" : "it"} on Groww now.`
    : "";
}

function chipNote(note: string, symbol: string): string {
  return note.replace(new RegExp(`^${symbol}\\s+`, "i"), "").trim();
}
const SAVED_KEY = "sma.symbols";
// Stocks taken off the list with Remove, so a default does not come back.
const HIDDEN_KEY = "sma.symbols.hidden";
const FOLD_KEY = "sma.stocks.folded";

type Hit = { symbol: string; name: string };
/** One stock of a pasted list ("SBIN, TCS, INFY"): the exact NSE match, else the closest one, else none. */
type ListHit = { typed: string; symbol: string | null; name: string; exact: boolean };
/** A search box holding two or more names (comma, space, semicolon or new line between them) is a list. */
const listTokens = (q: string) =>
  Array.from(new Set(q.toUpperCase().split(/[\s,;]+/).map((t) => t.trim()).filter(Boolean))).slice(0, 60);

function deskOrigin(): string {
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host !== "localhost" && host !== "127.0.0.1") return window.location.origin;
  }
  return process.env.NEXT_PUBLIC_API_BASE || "http://localhost:8000";
}

type Props = {
  state: SmaState | null;
  config: SmaConfig | null;
  connected: boolean;
  loadNote?: string | null;
  onChanged: () => void;
  /** A page-level alert shown right under the sticky header. */
  notice?: ReactNode;
  /** The bot this page drives: live desk or the paper-only research desk. */
  desk?: Desk;
  /** The section tabs, shown above the page's sections. */
  tabs?: ReactNode;
  /** Which section is in view: the stock list shows on Watchlist, Force order on Live (both on All). */
  tab?: TerminalTab;
  /** This desk's replay, shown small in the top strip while it runs. */
  replay?: ReplayInfo | null;
  onReplay?: (info: ReplayInfo) => void;
  onDeskChange?: (desk: Desk) => void;
};

/** Light / dark, shared with the rest of the desk (saved in this browser). */
export function ThemeToggle() {
  const { theme, toggle } = useTheme();
  const light = theme === "light";
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={light ? "Switch to the dark theme" : "Switch to the light theme"}
      title={light ? "Dark theme" : "Light theme"}
      className="flex min-h-10 min-w-10 shrink-0 items-center justify-center rounded-md text-slate-300 ring-1 ring-inset ring-white/15 hover:bg-white/5"
    >
      {light ? <Moon size={15} aria-hidden /> : <Sun size={15} aria-hidden />}
    </button>
  );
}

/**
 * Main desk, bots 2-4 and the research desk. Each browser (or `?desk=` link)
 * keeps its own choice. A red dot marks a bot trading LIVE.
 */
function DeskSwitch({ desk, onChange }: { desk: Desk; onChange: (desk: Desk) => void }) {
  const [bots, setBots] = useState<BotSummary[]>([]);
  useEffect(() => {
    let stop = false;
    const pull = () =>
      smaApi
        .bots()
        .then((rows) => !stop && setBots(rows))
        .catch(() => undefined);
    pull();
    const id = setInterval(pull, 15000);
    return () => {
      stop = true;
      clearInterval(id);
    };
  }, []);
  const byNo = new Map(bots.map((b) => [b.bot, b]));
  const options: { id: Desk; label: string; title: string; live: boolean }[] = [
    ...(["live", "bot2", "bot3", "bot4", "bot5"] as const).map((id, i) => {
      const info = byNo.get(i + 1);
      const name = info?.name ?? (i === 0 ? "Bot 1" : `Bot ${i + 1}`);
      return {
        id,
        label: name,
        live: info?.mode === "LIVE",
        title: `${name}: ${info?.mode ?? "PAPER"} · ${info?.status?.toLowerCase() ?? "…"}${
          info
            ? ` · ${info.armed.length} armed · today ${(info.gross_today ?? info.net_today) >= 0 ? "+" : ""}₹${(info.gross_today ?? info.net_today).toFixed(2)} before charges`
            : ""
        }`,
      };
    }),
    {
      id: "research",
      label: "Research",
      live: false,
      title: "A paper-only bot on today's live prices, with its own settings and book. Never sends an order.",
    },
    {
      id: "mcx",
      label: "MCX",
      live: false,
      title: "The same bot on MCX commodity futures (gold, silver, crude oil…), practice money only, 09:00 to 23:30 IST. Never sends an order.",
    },
  ];
  return (
    <span role="group" aria-label="Bot" className="inline-flex max-w-full shrink-0 overflow-x-auto rounded-md ring-1 ring-inset ring-white/15">
      {options.map((o) => (
        <button
          key={o.id}
          type="button"
          aria-pressed={desk === o.id}
          title={o.title}
          onClick={() => desk !== o.id && onChange(o.id)}
          className={clsx(
            "flex min-h-9 items-center gap-1.5 whitespace-nowrap px-2.5 text-xs font-semibold first:rounded-l-md last:rounded-r-md",
            desk === o.id
              ? o.id === "research"
                ? "bg-teal-600/30 text-teal-100"
                : o.id === "mcx"
                ? "bg-amber-600/30 text-amber-100"
                : "bg-white/10 text-slate-100"
              : "text-slate-400 hover:bg-white/5 hover:text-slate-200"
          )}
        >
          {o.live ? <span aria-label="LIVE" className="h-1.5 w-1.5 rounded-full bg-rose-500" /> : null}
          {o.label}
        </button>
      ))}
    </span>
  );
}

export function Header({ state, config, connected, loadNote, onChanged, notice, desk = "live", onDeskChange, replay, onReplay, tabs, tab = "all" }: Props) {
  // The browser tab names the desk: "Bot 3 · SMA Terminal · PalTra".
  const deskName = desk === "research" ? "Research" : desk === "mcx" ? "MCX" : state?.bot_name || (desk === "live" ? "Bot 1" : `Bot ${desk.slice(3)}`);
  useTitle(`${deskName} · SMA Terminal · PalTra`);
  const badge = serverBadge(useServerRole()?.role);
  // The stock list shows the armed (and held) stocks only, unless switched off; kept per browser.
  const [armedOnly, setArmedOnly] = useState(true);
  useEffect(() => {
    try {
      setArmedOnly(localStorage.getItem("sma.watch.armedOnly") !== "0");
    } catch {
      /* private window */
    }
  }, []);
  const chooseArmedOnly = (on: boolean) => {
    setArmedOnly(on);
    try {
      localStorage.setItem("sma.watch.armedOnly", on ? "1" : "0");
    } catch {
      /* private window */
    }
  };
  const armLimit = desk === "research" ? RESEARCH_ARM_LIMIT : desk === "mcx" ? MCX_ARM_LIMIT : ARM_LIMIT;
  const deskBot: 1 | 2 | 3 | 4 | 5 | null =
    desk === "live" ? 1 : desk === "bot2" ? 2 : desk === "bot3" ? 3 : desk === "bot4" ? 4 : desk === "bot5" ? 5 : null;
  const [copyBots, setCopyBots] = useState<BotSummary[]>([]);
  // Where the sticky header ends (the nav's 44 px + its own height, which changes with
  // review cards and notices), so a bar further down (the trade blotter's) can pin under it.
  const headerRef = useRef<HTMLElement>(null);
  // Frozen (sticky) by default; the pin button unfreezes it so it scrolls away with the page.
  const [pinned, setPinned] = usePinned("terminal-header");
  useEffect(() => {
    const el = headerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const root = document.documentElement;
    const note = () => root.style.setProperty("--sma-header-bottom", pinned ? `${44 + el.offsetHeight}px` : "0px");
    note();
    const watch = new ResizeObserver(note);
    watch.observe(el);
    return () => {
      watch.disconnect();
      root.style.removeProperty("--sma-header-bottom");
    };
  }, [pinned]);
  useEffect(() => {
    if (!deskBot) return;
    smaApi.bots().then(setCopyBots).catch(() => {});
  }, [deskBot]);
  const [symbol, setSymbol] = useState(config?.symbol ?? "");
  const [saved, setSaved] = useState<string[]>([]);
  const [hidden, setHidden] = useState<string[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<Hit[]>([]);
  const [searching, setSearching] = useState(false);
  const [open, setOpen] = useState(false);
  // A pasted list of stocks: each one's match, and the ones ticked to arm.
  const [listHits, setListHits] = useState<ListHit[]>([]);
  const [listTicked, setListTicked] = useState<Set<string>>(new Set());
  const [listNote, setListNote] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [folded, setFolded] = useState(false);
  const [pnlLog, setPnlLog] = useState(false);
  const [armLog, setArmLog] = useState(false);
  const [missed, setMissed] = useState(false);
  const [handoffs, setHandoffs] = useState(false);
  const [scanArm, setScanArm] = useState(false);
  const searchRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (config?.symbol) setSymbol(config.symbol);
  }, [config?.symbol]);

  useEffect(() => {
    try {
      const raw = localStorage.getItem(SAVED_KEY);
      const parsed = raw ? (JSON.parse(raw) as unknown) : [];
      if (Array.isArray(parsed)) {
        setSaved(parsed.filter((s) => typeof s === "string" && /^[A-Z0-9][A-Z0-9&_-]*$/.test(s)).slice(0, 24));
      }
    } catch {
      /* a private browser can refuse storage */
    }
    try {
      const raw = localStorage.getItem(HIDDEN_KEY);
      const parsed = raw ? (JSON.parse(raw) as unknown) : [];
      if (Array.isArray(parsed)) setHidden(parsed.filter((s) => typeof s === "string" && /^[A-Z0-9][A-Z0-9&_-]*$/.test(s)));
    } catch {
      /* ignore */
    }
    try {
      setFolded(localStorage.getItem(FOLD_KEY) === "1");
    } catch {
      /* ignore */
    }
  }, []);

  const toggleFold = () => {
    setFolded((was) => {
      const next = !was;
      try {
        localStorage.setItem(FOLD_KEY, next ? "1" : "0");
      } catch {
        /* ignore */
      }
      if (next) setOpen(false);
      return next;
    });
  };

  useEffect(() => {
    const q = query.trim();
    if (q.length < 1) {
      setHits([]);
      setListHits([]);
      return;
    }
    const tokens = listTokens(q);
    if (desk === "mcx") {
      // The MCX desk arms commodities, not NSE stocks: the list comes with its state, nothing is looked up.
      const all = state?.mcx?.supported ?? [];
      if (tokens.length >= 2) {
        const found = tokens.map((typed): ListHit => {
          const hit = all.find((c) => c.symbol === typed);
          return { typed, symbol: hit?.symbol ?? null, name: hit ? `${hit.name} · 1 lot = ${hit.lot_text}` : "", exact: !!hit };
        });
        setHits([]);
        setListHits(found);
        setListTicked(new Set(found.filter((h) => h.symbol).map((h) => h.symbol as string)));
      } else {
        setListHits([]);
        setHits(
          all
            .filter((c) => c.symbol.includes(q.toUpperCase()) || c.name.toUpperCase().includes(q.toUpperCase()))
            .map((c) => ({ symbol: c.symbol, name: `${c.name} · 1 lot = ${c.lot_text}` }))
        );
      }
      setOpen(true);
      return;
    }
    if (tokens.length >= 2) {
      // A list: look each name up (exact NSE symbol first, else the closest match, left unticked).
      setHits([]);
      const id = setTimeout(() => {
        setSearching(true);
        setListNote(null);
        Promise.all(
          tokens.map(async (typed): Promise<ListHit> => {
            try {
              const res = await fetch(`${deskOrigin()}/api/instruments/search?q=${encodeURIComponent(typed)}&limit=5`);
              const rows = res.ok ? ((await res.json()) as Hit[]) : [];
              const exact = rows.find((h) => h.symbol.toUpperCase() === typed);
              const pick = exact ?? rows[0];
              return { typed, symbol: pick?.symbol.toUpperCase() ?? null, name: pick?.name ?? "", exact: !!exact };
            } catch {
              return { typed, symbol: null, name: "", exact: false };
            }
          })
        )
          .then((found) => {
            setListHits(found);
            setListTicked(new Set(found.filter((h) => h.exact && h.symbol).map((h) => h.symbol as string)));
            setOpen(true);
          })
          .finally(() => setSearching(false));
      }, 400);
      return () => clearTimeout(id);
    }
    setListHits([]);
    const id = setTimeout(() => {
      setSearching(true);
      fetch(`${deskOrigin()}/api/instruments/search?q=${encodeURIComponent(q)}&limit=8`)
        .then(async (res) => {
          if (!res.ok) throw new Error("Search is unavailable");
          return (await res.json()) as Hit[];
        })
        .then((rows) => {
          setHits(rows);
          setOpen(true);
        })
        .catch(() => {
          setHits([]);
          setOpen(true);
        })
        .finally(() => setSearching(false));
    }, 200);
    return () => clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, desk, state?.mcx?.supported]);

  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      if (searchRef.current && !searchRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const storeHidden = (list: string[]) => {
    try {
      localStorage.setItem(HIDDEN_KEY, JSON.stringify(list));
    } catch {
      /* storage full or blocked */
    }
  };

  const remember = (next: string) => {
    const cleaned = next.trim().toUpperCase();
    if (!cleaned) return;
    // Picking a removed stock again brings it back.
    setHidden((prev) => {
      if (!prev.includes(cleaned)) return prev;
      const list = prev.filter((s) => s !== cleaned);
      storeHidden(list);
      return list;
    });
    if (DEFAULTS.includes(cleaned)) return;
    setSaved((prev) => {
      const list = [cleaned, ...prev.filter((s) => s !== cleaned)].slice(0, 24);
      try {
        localStorage.setItem(SAVED_KEY, JSON.stringify(list));
      } catch {
        /* storage full or blocked */
      }
      return list;
    });
  };

  const quoted = state != null && state.ltp > 0;
  const ltp = quoted ? state.ltp : null;
  const changePct = quoted ? state?.day_change_pct : null;
  const live = (state?.mode ?? config?.trading_mode) === "LIVE";
  const running = state?.bot_status === "RUNNING";

  const armedList = (config?.trade_symbols ?? []).map((s) => s.toUpperCase());
  const armed = new Set(armedList);
  const books = state?.books ?? [];
  const bookBySymbol = new Map(books.map((book) => [book.symbol.toUpperCase(), book]));
  const openBooks = books.filter((b) => (b.direction === "LONG" || b.direction === "SHORT") && b.qty > 0);
  const openCount = openBooks.length;
  // Open P&L before charges (the screens' basis); the net fields stand in on an older server.
  const openOf = (b: (typeof books)[number]) => (b.open_gross !== undefined ? b.open_gross : b.open_net) ?? null;
  const openNet = state?.open_gross_total ?? state?.open_net_total ?? openBooks.reduce((sum, b) => sum + (openOf(b) ?? 0), 0);
  const signed = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${inr(Math.abs(v))}`;
  // Armed first, then the rest, each alphabetically. A held stock is never
  // dropped; a removed one stays off unless it is armed, held or on the chart.
  const chartSymbol = (config?.symbol ?? "").toUpperCase();
  const symbols = Array.from(
    new Set([
      ...armedList,
      ...books.map((book) => book.symbol.toUpperCase()),
      ...(chartSymbol ? [chartSymbol] : []),
      ...[...DEFAULTS, ...saved].filter((s) => !hidden.includes(s)),
    ])
  )
    .slice(0, 24)
    .sort((a, b) => Number(armed.has(b)) - Number(armed.has(a)) || a.localeCompare(b))
    // "Armed only": the Trade list and anything still held; the chart's stock and the saved extras stay off.
    .filter((s) => !armedOnly || armed.has(s) || (bookBySymbol.get(s)?.direction ?? "FLAT") !== "FLAT");

  /** Put a stock on the chart. From the search box (`askArm`), a stock not yet armed then asks to arm it. */
  const applySymbol = async (next: string, askArm = false) => {
    const cleaned = next.trim().toUpperCase();
    if (!cleaned) return;
    setBusy(true);
    setError(null);
    try {
      await smaApi.saveConfig({ symbol: cleaned });
      setSymbol(cleaned);
      remember(cleaned);
      setQuery("");
      setHits([]);
      setOpen(false);
      onChanged();
      if (askArm && !armed.has(cleaned)) toggleTrade(cleaned);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not change symbol");
    } finally {
      setBusy(false);
    }
  };

  const switchMode = async (mode: "PAPER" | "LIVE", confirmLive = false) => {
    setBusy(true);
    setError(null);
    try {
      await smaApi.setMode(mode, confirmLive);
      setConfirm(false);
      onChanged();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Mode change refused");
    } finally {
      setBusy(false);
    }
  };

  // Arming asks for the stock's quantity, stop, trail and target first (ArmPrompt).
  const [armAsk, setArmAsk] = useState<string | null>(null);

  const toggleTrade = async (next: string) => {
    const cleaned = next.trim().toUpperCase();
    if (!cleaned) return;
    const turningOn = !armed.has(cleaned);
    if (turningOn && armedList.length >= armLimit) {
      setError(`Trade is limited to ${armLimit} stocks at once. Turn one off before adding another.`);
      return;
    }
    if (turningOn) {
      setError(null);
      setArmAsk(cleaned);
      return;
    }
    await setTrade(cleaned, false);
  };

  /** Arm or unarm. Arming saves the prompt's changes (`save`) just before. */
  const setTrade = async (cleaned: string, turningOn: boolean, save?: () => Promise<void>, autoQty?: boolean) => {
    if (turningOn && live) {
      const ok = window.confirm(
        `Arm ${cleaned} for live SMA orders? The bot can buy or sell it while this chart stays on ${symbol || "the stock you are viewing"}.`
      );
      if (!ok) return;
    }
    setBusy(true);
    setError(null);
    try {
      if (save) await save();
      await smaApi.setTradeSymbol(cleaned, turningOn, turningOn ? "Manual" : null, autoQty);
      remember(cleaned);
      onChanged();
    } catch (e: unknown) {
      if (save) throw e; // the prompt shows it
      setError(e instanceof Error ? e.message : "Could not change the trade button");
    } finally {
      setBusy(false);
    }
  };

  /** Arm every ticked stock of a pasted list with the bot's own settings (no per-stock prompt). */
  const armList = async () => {
    const wanted = Array.from(listTicked).filter((s) => !armed.has(s));
    if (!wanted.length) {
      setListNote("Every ticked stock is already armed.");
      return;
    }
    const room = Math.max(0, armLimit - armedList.length);
    const take = wanted.slice(0, room);
    const skipped = wanted.slice(room);
    if (!take.length) {
      setListNote(`Trade is limited to ${armLimit} stocks at once; unarm some first.`);
      return;
    }
    if (live && !window.confirm(`Arm ${take.length} stocks for LIVE SMA orders (real money)?\n${take.join(", ")}`)) return;
    setBusy(true);
    setListNote(null);
    const failed: string[] = [];
    for (const name of take) {
      try {
        await smaApi.setTradeSymbol(name, true, "Manual");
        remember(name);
      } catch (e: unknown) {
        failed.push(`${name}: ${e instanceof Error ? e.message : "could not arm"}`);
      }
    }
    setBusy(false);
    onChanged();
    const done = take.length - failed.length;
    setListNote(
      [
        `Armed ${done} of ${wanted.length}.`,
        skipped.length ? `Not armed (limit of ${armLimit}): ${skipped.join(", ")}.` : "",
        failed.length ? `Refused: ${failed.join("; ")}` : "",
      ]
        .filter(Boolean)
        .join(" ")
    );
  };

  const isHeld = (s: string) => {
    const dir = bookBySymbol.get(s)?.direction;
    return dir === "LONG" || dir === "SHORT";
  };
  const shownSelected = symbols.filter((s) => selected.has(s));
  const select = (s: string, on: boolean) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (on) next.add(s);
      else next.delete(s);
      return next;
    });

  /** Unarm each stock in turn. Open positions stay open; only new orders stop. */
  const unarm = async (names: string[]) => {
    const targets = names.filter((s) => armed.has(s));
    if (!targets.length) return [] as string[];
    const failed: string[] = [];
    for (const name of targets) {
      try {
        await smaApi.setTradeSymbol(name, false);
      } catch (e: unknown) {
        failed.push(`${name}: ${e instanceof Error ? e.message : "could not unarm"}`);
      }
    }
    return failed;
  };

  const bulkUnarm = async (names: string[]) => {
    setBusy(true);
    setError(null);
    try {
      // Unarmed stocks stay on the list; only Remove takes them off.
      names.forEach(remember);
      const failed = await unarm(names);
      if (failed.length) setError(failed.join(" · "));
      setSelected(new Set());
      onChanged();
    } finally {
      setBusy(false);
    }
  };

  const bulkCopyTo = async (toBot: 1 | 2 | 3 | 4 | 5, names: string[]) => {
    if (!deskBot || toBot === deskBot || !names.length) return;
    setBusy(true);
    setError(null);
    try {
      const res = await smaApi.copyTradeSymbols(deskBot, toBot, names);
      const notes: string[] = [];
      if (res.added.length) notes.push(`Copied ${res.added.length} to Bot ${toBot}: ${res.added.join(", ")}`);
      for (const s of res.skipped) notes.push(`${s.symbol}: ${s.why}`);
      setError(notes.length ? notes.join(" · ") : null);
      setSelected(new Set());
      onChanged();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Copy refused");
    } finally {
      setBusy(false);
    }
  };

  /** Unarm, then drop from this list. The chart stock and held stocks stay. */
  const remove = async (names: string[]) => {
    const kept = names.filter((s) => s === chartSymbol || isHeld(s));
    const going = names.filter((s) => !kept.includes(s));
    setBusy(true);
    setError(null);
    try {
      const failed = await unarm(going);
      const failedNames = failed.map((f) => f.split(":")[0]);
      const gone = going.filter((s) => !failedNames.includes(s));
      setSaved((prev) => {
        const list = prev.filter((s) => !gone.includes(s));
        try {
          localStorage.setItem(SAVED_KEY, JSON.stringify(list));
        } catch {
          /* ignore */
        }
        return list;
      });
      setHidden((prev) => {
        const list = Array.from(new Set([...prev, ...gone]));
        storeHidden(list);
        return list;
      });
      setSelected((prev) => new Set([...prev].filter((s) => !gone.includes(s))));
      const notes = [...failed];
      if (kept.length) {
        notes.push(`Kept ${kept.join(", ")}: on the chart or holding a position.`);
      }
      if (notes.length) setError(notes.join(" · "));
      onChanged();
    } finally {
      setBusy(false);
    }
  };

  const forceOrder = async (symbols: string[]) => {
    // The ControlBar dialog has already named the stocks and, in LIVE, had CONFIRM typed.
    const targets = symbols.map((s) => s.trim().toUpperCase()).filter(Boolean);
    if (!targets.length) return;
    setBusy(true);
    setError(null);
    const failed: string[] = [];
    for (const target of targets) {
      // One after the other: each order gets the bot's own checks and its own answer.
      try {
        await smaApi.forceOrder(target);
      } catch (e: unknown) {
        failed.push(`${target}: ${e instanceof Error ? e.message : "Force order failed"}`);
      }
    }
    onChanged();
    if (failed.length) setError(failed.join(" · "));
    setBusy(false);
  };

  const toggleBot = async () => {
    setBusy(true);
    setError(null);
    try {
      if (running) await smaApi.pause();
      else await smaApi.start();
      onChanged();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Bot command failed");
    } finally {
      setBusy(false);
    }
  };

  const resetTrades = async () => {
    const used = state?.trades_today ?? 0;
    const cap = state?.max_trades ?? config?.max_trades_per_day ?? 0;
    const money = live ? "REAL Groww orders" : "practice trades";
    if (
      !window.confirm(
        `Reset today's trade count from ${used} to 0?\n\nThe bot may then place up to ${cap} more ${money} today. ` +
          "Today's trades, P&L and the daily loss limit are kept. A loss-limit or panic stop stays locked."
      )
    )
      return;
    setBusy(true);
    setError(null);
    try {
      await smaApi.resetTrades();
      onChanged();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Reset failed");
    } finally {
      setBusy(false);
    }
  };

  const toggleSeconds = async () => {
    setBusy(true);
    setError(null);
    try {
      await smaApi.setTickFeed(!state?.second_ticks);
      onChanged();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not change the per-second prices");
    } finally {
      setBusy(false);
    }
  };

  const panicAll = async () => {
    setBusy(true);
    setError(null);
    try {
      const rows = await smaApi.killAllBots();
      const left = notClosedText(rows ?? []);
      if (left) setError(left);
      onChanged();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Panic all failed");
    } finally {
      setBusy(false);
    }
  };

  const panic = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await smaApi.kill();
      const left = notClosedText(r ? [r] : []);
      if (left) setError(left);
      onChanged();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Kill switch failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {armAsk ? (
        <ArmPrompt
          symbol={armAsk}
          deskName={state?.bot_name || (desk === "research" ? "Research" : undefined)}
          live={live}
          price={bookBySymbol.get(armAsk)?.ltp ?? (state?.symbol?.toUpperCase() === armAsk ? state?.ltp : null)}
          walletAuto={!live && desk !== "research" && desk !== "mcx"}
          onArm={(save, opts) => setTrade(armAsk, true, save, opts?.autoQty)}
          onClose={() => setArmAsk(null)}
        />
      ) : null}
      <div
        className={clsx(
          pinned ? "sticky top-0" : "relative",
          "z-40 flex h-11 items-stretch gap-1 border-b border-white/10 bg-[#131722]/95 px-2 backdrop-blur sm:gap-2 sm:px-4"
        )}
      >
        <a href="/" className="mr-1 flex min-h-10 min-w-10 shrink-0 items-center gap-2 py-2 pr-2" aria-label="PalTra home">
          <span className="grad-brand grid h-7 w-7 place-items-center rounded-full text-white">
            <CandlestickChart size={14} aria-hidden />
          </span>
        </a>
        <DeskNav kind="hard" className="hidden xl:flex" />
        <PhoneNav kind="hard" className="flex min-w-0 flex-1 xl:hidden" />
      </div>
      <header
        ref={headerRef}
        aria-label="SMA terminal"
        className={clsx(
          pinned ? "sticky top-11" : "relative",
          "z-30 bg-[#131722]",
          live ? "border-2 border-rose-500 shadow-[0_0_0_1px_rgba(244,63,94,0.25)]" : "border-b border-white/10"
        )}
      >
        <div className="mx-auto flex w-full min-w-0 flex-col gap-2 px-3 py-2 sm:px-4">
          <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-1">
            <span className="flex min-w-0 flex-wrap items-center gap-2">
              <h1 className="sr-only truncate text-sm font-semibold tracking-tight text-slate-100 sm:not-sr-only sm:inline">
                SMA × ATR Terminal
              </h1>
              {badge && (
                <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-semibold ring-1 ring-inset ${badge.className}`} title="Which server this page is on">
                  {badge.text}
                </span>
              )}
              {onDeskChange ? <DeskSwitch desk={desk} onChange={onDeskChange} /> : null}
              <ThemeToggle />
              <PinToggle pinned={pinned} onChange={setPinned} what="the terminal header" />
              <WalletChip />
            </span>
            <div className="flex shrink-0 items-baseline gap-2 text-sm">
              {config?.symbol ? <span className="font-semibold text-amber-300">{config.symbol}</span> : null}
              <span className="font-mono text-slate-100">{px(ltp)}</span>
              <span
                className={clsx(
                  "font-mono text-xs",
                  changePct == null ? "text-slate-400" : changePct >= 0 ? "text-emerald-400" : "text-rose-400"
                )}
              >
                {changePct == null ? "" : `${changePct >= 0 ? "+" : ""}${changePct.toFixed(2)}%`}
              </span>
            </div>
          </div>
          <div className="flex min-w-0 flex-col gap-2 xl:flex-row xl:items-center">
          <div className="min-w-0 xl:flex-1">
          <StatusBar
            state={state}
            config={config}
            connected={connected}
            busy={busy}
            onModeClick={() => (live ? switchMode("PAPER") : setConfirm(true))}
            onResetTrades={state?.mode === "REPLAY" ? undefined : resetTrades}
            onToggleSeconds={state?.mode === "REPLAY" ? undefined : toggleSeconds}
            replay={replay}
            onReplay={onReplay}
          />
          </div>
          {/* Start/Pause and Panic stay in reach while the page scrolls. */}
          <div className="shrink-0">
          <ControlBar
            part="pinned"
            state={state}
            live={live}
            running={running}
            busy={busy}
            symbol={(symbol || config?.symbol || "").toUpperCase()}
            symbolArmed={armed.has((symbol || config?.symbol || "").toUpperCase())}
            armedSymbols={armedList}
            onToggleBot={toggleBot}
            onForce={forceOrder}
            onPanic={panic}
            onPanicAll={desk === "research" || desk === "mcx" ? undefined : panicAll}
            botName={state?.bot_name}
          />
          </div>
          </div>
        </div>
        {(error || state?.halt_reason || state?.last_error) && (
          <div role="alert" className="border-t border-rose-500/30 bg-rose-500/10 px-4 py-1.5 text-xs text-rose-300">
            {error || state?.halt_reason || state?.last_error}
          </div>
        )}
        <CloseWaits waits={state?.close_waits} />
        {/* A 1-minute review stays in reach until it is answered or ends. */}
        <ReviewCards state={state} onChanged={onChanged} />
        {/* The section tabs stay pinned with the header, under the square-off / halt line. */}
        {tabs ? <div className="border-t border-white/10 px-3 py-1.5 sm:px-4">{tabs}</div> : null}
      </header>

      <div className="mx-auto flex w-full min-w-0 flex-col gap-2 px-3 pt-3 sm:px-4">
        {notice}
        <div className={clsx(!inTab(tab, "live") && "hidden")}>
        <ControlBar
          part="rest"
          state={state}
          live={live}
          running={running}
          busy={busy}
          symbol={(symbol || config?.symbol || "").toUpperCase()}
          symbolArmed={armed.has((symbol || config?.symbol || "").toUpperCase())}
          armedSymbols={armedList}
          onToggleBot={toggleBot}
          onForce={forceOrder}
          onPanic={panic}
          onPanicAll={desk === "research" || desk === "mcx" ? undefined : panicAll}
          botName={state?.bot_name}
        />
        </div>
        <div ref={searchRef} className={clsx("relative min-w-0", !inTab(tab, "watchlist") && "hidden")}>
          <div className="rounded-xl border border-white/10 bg-[#1E222D]">
            <h2 className={clsx("flex items-center", !folded && "border-b border-white/10")}>
              <button
                type="button"
                aria-expanded={!folded}
                aria-controls="stock-list-body"
                onClick={toggleFold}
                title={folded ? "Show the stock list" : "Shrink the stock list to one line"}
                className="flex min-h-11 w-full min-w-0 flex-1 items-center gap-2 rounded-xl px-3 py-1.5 text-left hover:bg-white/[0.03]"
              >
                <ChevronDown
                  size={16}
                  aria-hidden
                  className={clsx("shrink-0 text-slate-400 transition-transform", folded && "-rotate-90")}
                />
                <span className="shrink-0 text-sm font-semibold text-slate-100">{desk === "mcx" ? "Commodities" : "Stocks"}</span>
                {openCount > 0 ? (
                  // Every open position and its live net, in the bar's empty middle.
                  <span className="flex min-w-0 flex-1 items-center gap-x-3 overflow-hidden whitespace-nowrap pl-2 font-mono text-xs" aria-label="Open positions">
                    <span className={clsx("shrink-0 font-semibold", openNet >= 0 ? "text-emerald-300" : "text-rose-300")} title="Unrealized P&L of every open position, before charges">
                      Open {signed(openNet)}
                    </span>
                    <span className="hidden min-w-0 items-center gap-x-3 overflow-hidden sm:flex">
                      {openBooks.map((b) => (
                        <span key={b.symbol} className="shrink-0" title={`${b.symbol} ${b.direction} ${b.qty}${b.entry_price ? ` @ ${px(b.entry_price)}` : ""}`}>
                          <span className="font-sans text-slate-200">{b.symbol}</span>{" "}
                          <span className={b.direction === "LONG" ? "text-sky-300" : "text-violet-300"}>{b.direction === "LONG" ? "L" : "S"}</span>
                          <span className="text-slate-500">×{b.qty}</span>{" "}
                          <span className={(openOf(b) ?? 0) >= 0 ? "text-emerald-300" : "text-rose-300"}>
                            {openOf(b) == null ? "—" : signed(openOf(b) ?? 0)}
                          </span>
                        </span>
                      ))}
                    </span>
                  </span>
                ) : null}
                <span className="ml-auto shrink-0 text-xs font-normal text-slate-400">
                  <span className="font-semibold text-emerald-300">{armedList.length}</span>
                  {folded ? " armed" : ` of ${armLimit} armed for trading`}
                  {folded ? null : <NewTag id="fifty-stocks" />}
                  {folded && openCount > 0 ? (
                    <>
                      {" · "}
                      <span className="font-semibold text-amber-300">{openCount}</span> open
                    </>
                  ) : null}
                </span>
              </button>
              {desk === "mcx" ? (
                <a
                  href="/mcx/scan/"
                  title="MCX scanner: every commodity's trend, crosses and what a move costs"
                  className="mr-2 inline-flex h-8 shrink-0 items-center gap-1 rounded-md border border-white/10 px-2 text-xs font-normal text-slate-300 hover:bg-white/5"
                >
                  <ScanSearch size={14} aria-hidden /> <span className="hidden md:inline">MCX scanner</span>
                </a>
              ) : (
                <>
                <button
                  type="button"
                  onClick={() => setPnlLog(true)}
                  title="P&L through the day: closed + open P&L, saved every minute"
                  aria-label="P&L log: P&L through the day"
                  className="mr-2 inline-flex h-8 shrink-0 items-center gap-1 rounded-md border border-white/10 px-2 text-xs font-normal text-slate-300 hover:bg-white/5"
                >
                  <LineChart size={14} aria-hidden /> <span className="hidden md:inline">P&amp;L log</span>
                </button>
                <button
                  type="button"
                  onClick={() => setArmLog(true)}
                  title="Arm log: when each stock was armed on or taken off this desk"
                  aria-label="Arm log"
                  className="mr-2 inline-flex h-8 shrink-0 items-center gap-1 rounded-md border border-white/10 px-2 text-xs font-normal text-slate-300 hover:bg-white/5"
                >
                  <ListChecks size={14} aria-hidden /> <span className="hidden md:inline">Arm log</span>
                </button>
                <button
                  type="button"
                  onClick={() => setMissed(true)}
                  title="Missed entries: every trade the bot was asked to take and did not, with the reasons (VWAP, RSI, wallet…)"
                  aria-label="Missed entries"
                  className="mr-2 inline-flex h-8 shrink-0 items-center gap-1 rounded-md border border-white/10 px-2 text-xs font-normal text-slate-300 hover:bg-white/5"
                >
                  <Ban size={14} aria-hidden /> <span className="hidden md:inline">Missed</span>
                </button>
                <button
                  type="button"
                  onClick={() => setHandoffs(true)}
                  title="Hand-offs: which stocks went to Bot 2 (choppy), Bot 3 (trend) or Bot 5, when and why"
                  aria-label="Hand-offs"
                  className="mr-2 inline-flex h-8 shrink-0 items-center gap-1 rounded-md border border-white/10 px-2 text-xs font-normal text-slate-300 hover:bg-white/5"
                >
                  <ArrowRightLeft size={14} aria-hidden /> <span className="hidden md:inline">Hand-offs</span>
                </button>
                <button
                  type="button"
                  onClick={() => setScanArm(true)}
                  title="Scan & arm: run the Trend quality scan and arm what it finds on a bot, now or at set times"
                  aria-label="Scan & arm"
                  className="mr-2 inline-flex h-8 shrink-0 items-center gap-1 rounded-md border border-white/10 px-2 text-xs font-normal text-slate-300 hover:bg-white/5"
                >
                  <ScanSearch size={14} aria-hidden /> <span className="hidden md:inline">Scan &amp; arm</span>
                </button>
                </>
              )}
            </h2>
            {scanArm && (
              <ScanArm
                defaultBot={desk === "research" ? 3 : ((deskBot ?? 1) as 1 | 2 | 3 | 4 | 5)}
                onClose={() => setScanArm(false)}
              />
            )}
            {handoffs && <HandoffTrail bot={desk === "research" ? undefined : deskBot ?? 1} onClose={() => setHandoffs(false)} />}
            {missed && (
              <LiveMissed
                desk={desk === "research" ? "research" : String(deskBot ?? 1)}
                deskName={state?.bot_name || (desk === "research" ? "Research" : undefined)}
                onClose={() => setMissed(false)}
              />
            )}
            {armLog && (
              <ArmLog
                desk={desk === "research" ? "research" : String(deskBot ?? 1)}
                deskName={state?.bot_name || (desk === "research" ? "Research" : undefined)}
                onClose={() => setArmLog(false)}
              />
            )}
            {pnlLog && (
              <OpenPnlLog
                desk={desk === "research" ? "research" : String(deskBot ?? 1)}
                deskName={state?.bot_name || (desk === "research" ? "Research" : undefined)}
                onClose={() => setPnlLog(false)}
                startOnReplay={state?.mode === "REPLAY"}
              />
            )}
            {folded && armedList.length > 0 && (
              <p className="-mt-1 truncate px-3 pb-2 pl-9 text-xs text-slate-400" title={armedList.join(", ")}>
                {armedList.map((s, i) => {
                  const dir = bookBySymbol.get(s)?.direction;
                  return (
                    <span key={s}>
                      {i > 0 && ", "}
                      <span className={dir === "LONG" ? "text-sky-300" : dir === "SHORT" ? "text-violet-300" : "text-slate-300"}>
                        {s}
                      </span>
                    </span>
                  );
                })}
              </p>
            )}
            <div id="stock-list-body" hidden={folded}>
            <div className="relative border-b border-white/5">
            <form
              className="flex items-center gap-2 px-3 py-1.5"
              onSubmit={(e) => {
                e.preventDefault();
                const typed = query.trim().toUpperCase();
                if (listTokens(typed).length >= 2) return; // a list: use the ticks and Arm ticked
                if (typed) applySymbol(typed, true);
              }}
            >
              <Search size={14} className="shrink-0 text-slate-400" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value.toUpperCase())}
                onFocus={() => hits.length > 0 && setOpen(true)}
                placeholder={desk === "mcx" ? "Find a commodity: GOLDM, SILVERM, CRUDEOIL" : "Find a stock, or paste several: SBIN, TCS, INFY"}
                className="min-w-0 flex-1 bg-transparent py-1 text-sm uppercase text-slate-100 outline-none placeholder:normal-case placeholder:text-slate-400"
                aria-label="Find an NSE stock"
              />
              {searching && <Loader2 size={14} className="shrink-0 animate-spin text-slate-400" />}
            </form>
            {open && listHits.length > 0 && (
              <div className="absolute left-3 top-full z-40 mt-1 w-[min(32rem,calc(100vw-2rem))] rounded-xl border border-white/10 bg-[#1E222D] shadow-xl">
                <div className="flex flex-wrap items-center gap-2 border-b border-white/10 px-3 py-2 text-xs text-slate-300">
                  <label className="flex min-h-8 cursor-pointer items-center gap-2">
                    <input
                      type="checkbox"
                      className="h-4 w-4 accent-emerald-400"
                      checked={listHits.some((h) => h.symbol) && listHits.every((h) => !h.symbol || listTicked.has(h.symbol))}
                      onChange={(e) =>
                        setListTicked(e.target.checked ? new Set(listHits.flatMap((h) => (h.symbol ? [h.symbol] : []))) : new Set())
                      }
                      aria-label="Select every stock in the list"
                    />
                    Select all
                  </label>
                  <span className="text-slate-500">
                    {listHits.filter((h) => h.exact).length} of {listHits.length} found
                  </span>
                  <button
                    type="button"
                    disabled={busy || listTicked.size === 0}
                    onClick={() => void armList()}
                    className="ml-auto inline-flex min-h-8 items-center gap-1.5 rounded-md bg-profit/15 px-3 font-semibold text-profit ring-1 ring-inset ring-profit/40 hover:bg-profit/25 disabled:opacity-40"
                  >
                    {busy ? <Loader2 size={12} className="animate-spin" /> : null}
                    Arm ticked ({listTicked.size})
                  </button>
                </div>
                {listNote && <p className="border-b border-white/10 px-3 py-1.5 text-xs text-accentSky">{listNote}</p>}
                <ul className="max-h-80 overflow-y-auto">
                  {listHits.map((h) => (
                    <li key={h.typed} className="flex items-center gap-2 px-3 py-1.5 text-sm hover:bg-white/[0.04]">
                      <input
                        type="checkbox"
                        className="h-4 w-4 accent-emerald-400"
                        disabled={!h.symbol}
                        checked={!!h.symbol && listTicked.has(h.symbol)}
                        onChange={(e) =>
                          setListTicked((prev) => {
                            const next = new Set(prev);
                            if (!h.symbol) return next;
                            if (e.target.checked) next.add(h.symbol);
                            else next.delete(h.symbol);
                            return next;
                          })
                        }
                        aria-label={`Tick ${h.symbol ?? h.typed}`}
                      />
                      {h.symbol ? (
                        <button
                          type="button"
                          onClick={() => applySymbol(h.symbol as string)}
                          title="Show it on the chart"
                          className="font-semibold text-[#FBBF24] hover:underline"
                        >
                          {h.symbol}
                        </button>
                      ) : (
                        <span className="font-semibold text-slate-500 line-through">{h.typed}</span>
                      )}
                      <span className="min-w-0 flex-1 truncate text-xs text-slate-400">
                        {!h.symbol ? "no NSE match" : h.exact ? h.name : `closest to “${h.typed}”: ${h.name}`}
                      </span>
                      {h.symbol && armed.has(h.symbol) ? <span className="text-[11px] font-semibold text-profit">armed</span> : null}
                    </li>
                  ))}
                </ul>
                <p className="border-t border-white/10 px-3 py-1.5 text-[11px] text-slate-500">
                  Each stock is armed with this bot&apos;s own quantity, stop and target. A stock another LIVE bot trades is refused.
                </p>
              </div>
            )}
            {open && query.trim() && !searching && hits.length === 0 && listHits.length === 0 && listTokens(query).length < 2 && (
              <div className="absolute left-3 top-full z-40 mt-1 w-56 rounded-xl border border-white/10 bg-[#1E222D] px-3 py-2 text-xs text-slate-400 shadow-xl">
                No NSE match
              </div>
            )}
            {open && hits.length > 0 && (
              <div className="absolute left-3 top-full z-40 mt-1 max-h-72 w-[min(24rem,calc(100vw-2rem))] overflow-y-auto rounded-xl border border-white/10 bg-[#1E222D] shadow-xl">
                {hits.map((hit) => (
                  <button
                    key={hit.symbol}
                    type="button"
                    disabled={busy}
                    onClick={() => applySymbol(hit.symbol, true)}
                    className="flex w-full flex-col px-3 py-2 text-left hover:bg-white/[0.04]"
                  >
                    <span className="text-sm font-semibold text-[#FBBF24]">{hit.symbol}</span>
                    <span className="truncate text-xs text-slate-400">{hit.name}</span>
                  </button>
                ))}
              </div>
            )}
            </div>
            {!config?.symbol && loadNote && <p className="px-3 py-2 text-sm text-amber-200">The stock list did not load.</p>}
            {!config ? (
              <ul aria-busy="true" aria-label="Loading stocks" className="grid grid-cols-1 gap-2 p-2 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
                {[0, 1, 2].map((i) => (
                  <li key={i} className="space-y-2 rounded-lg bg-[#1E222D] p-3 ring-1 ring-inset ring-white/10">
                    <Skeleton className="h-5 w-28" />
                    <Skeleton className="h-4 w-48" />
                    <Skeleton className="h-11 w-full" />
                  </li>
                ))}
              </ul>
            ) : (
            <>
            <div className="flex flex-wrap items-center gap-2 border-b border-white/5 px-3 py-1.5 text-xs text-slate-300">
              <label className="flex min-h-9 cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-sky-400"
                  checked={symbols.length > 0 && shownSelected.length === symbols.length}
                  ref={(el) => {
                    if (el) el.indeterminate = shownSelected.length > 0 && shownSelected.length < symbols.length;
                  }}
                  onChange={(e) => setSelected(e.target.checked ? new Set(symbols) : new Set())}
                  aria-label="Select every stock"
                />
                {shownSelected.length ? `${shownSelected.length} selected` : "Select"}
              </label>
              {shownSelected.length > 0 && (
                <>
                  <button
                    type="button"
                    disabled={busy || !shownSelected.some((s) => armed.has(s))}
                    onClick={() => bulkUnarm(shownSelected)}
                    className="min-h-9 rounded-md px-2.5 font-semibold text-amber-200 ring-1 ring-inset ring-amber-400/40 hover:bg-amber-500/10 disabled:opacity-40"
                  >
                    Unarm selected
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => remove(shownSelected)}
                    className="min-h-9 rounded-md px-2.5 font-semibold text-rose-200 ring-1 ring-inset ring-rose-400/40 hover:bg-rose-500/10 disabled:opacity-40"
                  >
                    Remove selected
                  </button>
                  {deskBot ? (
                    <select
                      disabled={busy}
                      value=""
                      onChange={(e) => {
                        const to = Number(e.target.value) as 1 | 2 | 3 | 4 | 5;
                        if (to) bulkCopyTo(to, shownSelected);
                      }}
                      title="Copy the ticked stocks to another bot's Trade list. The source bot keeps them."
                      className="min-h-9 rounded-md border border-sky-400/40 bg-transparent px-2 font-semibold text-sky-200 hover:bg-sky-500/10 disabled:opacity-40"
                    >
                      <option value="" className="bg-[#131722]">
                        Copy to…
                      </option>
                      {([1, 2, 3, 4, 5] as const)
                        .filter((n) => n !== deskBot)
                        .map((n) => {
                          const b = copyBots.find((x) => x.bot === n);
                          const label = b?.name ? `Bot ${n} · ${b.name}` : `Bot ${n}`;
                          return (
                            <option key={n} value={n} className="bg-[#131722]">
                              {label}
                            </option>
                          );
                        })}
                    </select>
                  ) : null}
                  <button
                    type="button"
                    onClick={() => setSelected(new Set())}
                    className="min-h-9 rounded-md px-2 text-slate-400 hover:text-slate-200"
                  >
                    Clear
                  </button>
                </>
              )}
              <label
                className="ml-auto flex min-h-9 items-center gap-1.5 text-slate-300"
                title="On: only the stocks on the Trade list (and any still held). Off: also the chart's stock and the stocks you looked up."
              >
                <input type="checkbox" checked={armedOnly} onChange={(e) => chooseArmedOnly(e.target.checked)} className="accent-emerald-400" />
                Armed only
              </label>
              <button
                type="button"
                disabled={busy || armedList.length === 0}
                onClick={() => bulkUnarm(armedList)}
                title="Stop new orders on every stock. Open positions stay open until their stop, a cross or square-off."
                className="min-h-9 rounded-md px-2.5 font-semibold text-amber-200 ring-1 ring-inset ring-amber-400/40 hover:bg-amber-500/10 disabled:opacity-40"
              >
                Unarm all{armedList.length ? ` (${armedList.length})` : ""}
              </button>
            </div>
            <RegimeSummary armed={[...armed]} bookBySymbol={bookBySymbol} />
            <div className="relative overflow-x-auto px-1 pb-1 sm:px-2">
            <table className="w-full text-left" aria-label="Stocks">
              <thead className="text-xs font-medium uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="w-8 py-1.5 sm:w-10"><span className="sr-only">Select</span></th>
                  <th className="py-1.5 pr-2">Stock</th>
                  <th className="py-1.5 pr-2 text-right">LTP</th>
                  <th className="py-1.5 pr-2 text-right">Chg</th>
                  <th className="py-1.5 pr-2" title="Choppy or trending now on the bot's own candle (the Trend quality card's arithmetic). Display only.">Trend</th>
                  <th className="hidden py-1.5 pr-2 text-right sm:table-cell">Today</th>
                  <th className="py-1.5 pr-1">Trade</th>
                  <th className="py-1.5 pr-1"><span className="sr-only">Chart</span></th>
                  <th className="py-1.5 pr-1"><span className="sr-only">Remove</span></th>
                </tr>
              </thead>
              <tbody>
              {/* Armed stocks first (display order only). */}
              {[...symbols].sort((a, b) => Number(armed.has(b)) - Number(armed.has(a))).map((s) => {
                const book = bookBySymbol.get(s);
                const side = book?.direction === "LONG" || book?.direction === "SHORT" ? book.direction : "FLAT";
                const onChart = Boolean(config?.symbol) && symbol === s;
                const ltpOf = book?.ltp != null && book.ltp > 0 ? book.ltp : onChart ? ltp : null;
                return (
                  <StockCard
                    key={s}
                    busy={busy}
                    armLimitReached={armedList.length >= armLimit}
                    onToggleArmed={() => toggleTrade(s)}
                    onShowOnChart={() => applySymbol(s)}
                    selected={selected.has(s)}
                    onSelect={(on) => select(s, on)}
                    onRemove={() => remove([s])}
                    stock={{
                      symbol: s,
                      ltp: ltpOf,
                      changePct: onChart ? changePct ?? null : null,
                      side,
                      qty: book?.qty ?? 0,
                      note: chipNote(book?.note || "", s),
                      stopOff: book?.stop_active === false,
                      armed: armed.has(s),
                      onChart,
                      openNet: book ? openOf(book) : null,
                      closedNet: book?.closed_gross ?? book?.closed_net ?? 0,
                      closedTrades: book?.closed_trades ?? 0,
                      dayNet: book?.day_gross ?? book?.day_net,
                      reject: book?.last_reject ?? null,
                      ownStrategy: ownSummary(config?.stock_settings?.[s] as Record<string, unknown> | undefined),
                      rejectAt: book?.last_reject_at ?? null,
                      source: config?.trade_sources?.[s] ?? null,
                      regime: book?.regime ?? null,
                    }}
                  />
                );
              })}
            </tbody>
            </table>
            </div>
            </>
            )}
            </div>
          </div>
        </div>

      </div>
      {confirm && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/70 p-4">
          <div className="w-full max-w-md rounded-xl border border-[#EF5350]/40 bg-[#1E222D] p-4 sm:p-6">
            <div className="flex gap-3">
              <AlertTriangle className="mt-0.5 text-[#EF5350]" size={20} />
              <div>
                <h2 className="text-xl font-semibold text-slate-100">
                  Enable LIVE REAL MONEY{state?.bot_name ? ` for ${state.bot_name}` : ""}?
                </h2>
                <p className="mt-2 text-sm leading-relaxed text-slate-400">
                  Orders will be sent to Groww as NSE MIS limit orders with a 0.20% protection buffer,
                  plus an exchange stop-loss. This uses the Groww login already saved on the desk.
                  Paper mode stays the default until you confirm. Only this bot switches; a stock another
                  LIVE bot trades cannot be armed here.
                </p>
              </div>
            </div>
            <div className="mt-5 flex justify-end gap-2">
              <button
                className="rounded-md px-3 py-1.5 text-sm text-slate-300 hover:bg-white/5"
                onClick={() => setConfirm(false)}
              >
                Cancel
              </button>
              <button
                disabled={busy}
                className="rounded-md bg-[#EF5350] px-3 py-1.5 text-sm font-semibold text-white"
                onClick={() => switchMode("LIVE", true)}
              >
                Confirm LIVE
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
