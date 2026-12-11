"use client";

import { useCallback, useEffect, useState } from "react";
import clsx from "clsx";
import { ListChecks } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { inr, smaApi, type AllBotsGuard, type FastBotSettings, type HandoffReturn, type NewsEntrySettings } from "@/lib/smaApi";

/** The filled Save button every Bots-tab card uses, so it stands out from the other buttons. */
export const SAVE_BUTTON =
  "inline-flex min-h-10 items-center justify-center gap-1.5 rounded-md bg-accentSky px-5 text-sm font-bold text-on-accent shadow-md ring-1 ring-inset ring-black/10 hover:brightness-110 disabled:opacity-50";


type Item = { id: string; title: string; on: boolean; text: string };

const rs = (v: number) => inr(Math.abs(v), 0);

function items(g: AllBotsGuard | null, fast: FastBotSettings | null, back: HandoffReturn | null, news: NewsEntrySettings | null): Item[] {
  const out: Item[] = [];
  if (g) {
    const e = g.effective ?? { target: g.target, stop: g.stop, trail_start: g.trail_start, trail_start2: g.trail_start2 };
    const pct = g.unit === "PCT";
    out.push({
      id: "all-bots-guard",
      title: "Day target",
      on: e.target > 0,
      text: e.target > 0 ? `Close every bot at +${rs(e.target)} for the day${pct ? ` (${g.target_pct} % of capital)` : ""}` : "Not set",
    });
    const stop = e.stop > 0 ? e.stop : 0;
    const autoLoss = g.trail && g.trail_mode === "AUTO" && g.auto_loss && (e.auto_loss ?? 0) > 0 ? e.auto_loss ?? 0 : 0;
    const loss = stop > 0 && autoLoss > 0 ? Math.min(stop, autoLoss) : stop || autoLoss;
    out.push({
      id: "all-bots-guard",
      title: "Day stop loss / loss quit",
      on: loss > 0,
      text: loss > 0 ? `Close every bot at −${rs(loss)} for the day${autoLoss > 0 && loss === autoLoss ? " (automatic)" : ""}` : "Not set",
    });
    out.push({
      id: "all-bots-guard",
      title: "Square off all at",
      on: Boolean(g.squareoff),
      text: g.squareoff ? `Every bot closes at ${g.squareoff} IST` : "Not set (each bot's own square-off time)",
    });
    let net = "Off";
    if (g.trail) {
      if (g.trail_mode === "AUTO") net = "Automatic: numbers from the bots' own last 10 days";
      else {
        net = `From +${rs(e.trail_start)}, keep ${g.trail_keep} % of the best`;
        if (e.trail_start2 > 0) net += `; from +${rs(e.trail_start2)}, keep ${g.trail_keep2} %`;
        if (g.trail_from) net += `; closes nothing before ${g.trail_from}`;
        if (g.trail_strong_at && (g.trail_strong_rs ?? 0) > 0) net += `; strong start (+${rs(g.trail_strong_rs ?? 0)} by ${g.trail_strong_at}) keeps ${g.trail_strong_keep} %`;
      }
    }
    out.push({ id: "all-bots-profit-net", title: "Profit safety net", on: g.trail, text: net });
    const t = e.tsl;
    out.push({
      id: "all-bots-day-tsl",
      title: "Day trailing stop",
      on: Boolean(g.tsl),
      text: g.tsl
        ? t
          ? `Starts at −${rs(t.sl)}, moves up ${rs(t.move)} for every ${rs(t.step)} the best gains${g.tsl_stop != null ? ` · stop now ${g.tsl_stop < 0 ? "−" : "+"}${rs(g.tsl_stop)}` : ""}`
          : "On"
        : "Off",
    });
  }
  if (fast)
    out.push({
      id: "fast-mover-bot",
      title: "Fast movers → Bot 5",
      on: fast.on,
      text: fast.on ? `Bots ${fast.sources.join(", ")} hand fast movers to Bot 5${fast.keep_trade ? " (trade kept)" : ""}${fast.flip ? ", flipped" : ""}` : "Off",
    });
  if (back)
    out.push({
      id: "handoff-return",
      title: "Hand-offs back",
      on: back.on,
      text: back.on ? `At ${back.at}: ${back.mode === "BACK" ? "sent back to the bot they came from" : "unarmed from Bot 2 / Bot 3"}` : "Off",
    });
  if (news)
    out.push({
      id: "news-entries",
      title: "News entries",
      on: news.bot > 0,
      text: news.bot > 0 ? `Bot ${news.bot}${news.mode ? ` (${news.mode})` : ""} enters on ${news.impact.toLowerCase()}+ news, at most ${news.max_day} a day` : "Off",
    });
  return out;
}

const HIT: Record<string, string> = {
  target: "the day target",
  stop: "the stop loss",
  time: "the square-off time",
  trail: "the profit safety net",
  tsl: "the day trailing stop",
};

/**
 * Top of Settings → Bots: what is switched on across the tab's cards, in plain words, each with a link to its card.
 * Display only; it re-reads every 15 s and after a card's Save.
 */
export function BotsOverview() {
  const [g, setG] = useState<AllBotsGuard | null>(null);
  const [fast, setFast] = useState<FastBotSettings | null>(null);
  const [back, setBack] = useState<HandoffReturn | null>(null);
  const [news, setNews] = useState<NewsEntrySettings | null>(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    const [a, b, c, d] = await Promise.allSettled([smaApi.allBotsGuard(), smaApi.fastBot(), smaApi.handoffReturn(), smaApi.newsEntry()]);
    if (a.status === "fulfilled") setG(a.value);
    if (b.status === "fulfilled") setFast(b.value);
    if (c.status === "fulfilled") setBack(c.value);
    if (d.status === "fulfilled") setNews(d.value);
    setFailed([a, b, c, d].every((x) => x.status === "rejected"));
  }, []);

  useEffect(() => {
    void load();
    const poll = setInterval(() => void load(), 15000);
    // A card's Save (marked data-bots-save) is read again a moment later, once it has gone through.
    const timers: ReturnType<typeof setTimeout>[] = [];
    const onClick = (e: MouseEvent) => {
      if (!(e.target instanceof Element) || !e.target.closest("[data-bots-save]")) return;
      timers.push(setTimeout(() => void load(), 1500), setTimeout(() => void load(), 5000));
    };
    document.addEventListener("click", onClick);
    return () => {
      clearInterval(poll);
      timers.forEach(clearTimeout);
      document.removeEventListener("click", onClick);
    };
  }, [load]);

  const list = items(g, fast, back, news);
  const onCount = list.filter((i) => i.on).length;

  return (
    <section id="bots-overview" aria-labelledby="bots-overview-title" className="scroll-mt-24 rounded-xl border border-slate-800 p-4 sm:p-5">
      <h2 id="bots-overview-title" className="flex flex-wrap items-center gap-2 text-base font-semibold text-slate-100">
        <ListChecks size={16} /> What&apos;s switched on for all bots <NewTag id="bots-overview" />
        <span className="text-xs font-normal text-slate-400">
          {list.length ? `${onCount} of ${list.length} on` : failed ? "could not read the settings" : "reading…"}
        </span>
      </h2>
      {g?.hit ? (
        <p role="alert" className="mt-2 text-sm font-semibold text-loss">
          Tripped today: {HIT[g.hit] ?? g.hit} closed every bot. Today, all bots: {g.total < 0 ? "−" : "+"}
          {rs(g.total)}.
        </p>
      ) : null}
      {list.length ? (
        <ul className="mt-3 grid gap-2 sm:grid-cols-2">
          {list.map((i) => (
            <li key={i.title}>
              <a
                href={`#${i.id}`}
                className={clsx(
                  "flex h-full items-start gap-2 rounded-lg border p-2.5 text-sm hover:bg-white/5",
                  i.on ? "border-profit/40" : "border-slate-800",
                )}
              >
                <span
                  className={clsx(
                    "mt-0.5 shrink-0 rounded-md px-1.5 py-0.5 text-[11px] font-bold ring-1 ring-inset",
                    i.on ? "bg-profit/15 text-profit ring-profit/40" : "bg-slate-500/10 text-slate-400 ring-slate-500/30",
                  )}
                >
                  {i.on ? "On" : "Off"}
                </span>
                <span>
                  <span className="font-semibold text-slate-100">{i.title}</span>
                  <span className={clsx("block text-xs", i.on ? "text-slate-300" : "text-slate-500")}>{i.text}</span>
                </span>
              </a>
            </li>
          ))}
        </ul>
      ) : null}
      <p className="mt-2 text-xs text-slate-400">
        Click a line to go to its card. Each card has its own blue <span className="font-semibold text-slate-200">Save</span> button.
        The stock-wise safety net is saved per stock on the Strategy tab.
      </p>
    </section>
  );
}
