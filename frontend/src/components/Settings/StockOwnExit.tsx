"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import clsx from "clsx";
import { GraduationCap, Loader2, Square, Wand2 } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { SettingsCard } from "@/components/Settings/SettingsCard";
import { smaApi, type ArmTarget, type OwnExitRow, type OwnExitView } from "@/lib/smaApi";

const POLL_MS = 3000;
const DAY_CHOICES = [20, 30, 40, 60];
/** A learned exit older than this many days gets a "learn again" note (backend own_exit.STALE_DAYS). */
const STALE_DAYS = 30;
/** The pullback lengths shown as "comes back after N candles" columns. */
const BACK_AFTER = [2, 3, 4, 5];

const VERDICT: Record<OwnExitRow["verdict"], { text: string; tone: string }> = {
  USE: { text: "Use", tone: "bg-profit/15 text-profit ring-profit/40" },
  KEEP_COMMON: { text: "Keep the bot's exit", tone: "bg-slate-500/15 text-slate-300 ring-slate-500/40" },
  FEW: { text: "Too little history", tone: "bg-amber-500/15 text-amber-300 ring-amber-500/40" },
};

type Show = "ALL" | OwnExitRow["verdict"];

const DETAIL_KEY = "settings.ownExit.detail";

/** Why a stock was not offered, in one plain line (grouped from the server's `why`, which also carries the numbers). */
const reasonOf = (r: OwnExitRow): string => {
  if (r.error) return "Could not be read (no candles)";
  if (r.verdict === "USE") return "The learned exit clearly beat both other ways";
  if (r.verdict === "FEW") return "Too little history to learn from";
  const w = r.why || "";
  if (w.startsWith("Too few unseen") || w.startsWith("The learned exit closed only")) return "Too few test trades to judge";
  if (w.includes("lost money")) return "The learned exit lost money on the test days";
  if (w.includes("holding")) return "Just holding did as well or better";
  if (w.includes("common setting")) return "Your bot's exit now did as well or better (or the lead was too small to trust)";
  if (w.includes("too many trades")) return "It closed too many trades that then came back";
  return w || "Not offered";
};

const shortDay = (iso: string | null | undefined) => {
  if (!iso) return "";
  const d = new Date(`${iso.slice(0, 10)}T00:00:00`);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
};
const daysSince = (iso: string | null | undefined) => {
  if (!iso) return 0;
  const d = new Date(`${iso.slice(0, 10)}T00:00:00`);
  return Number.isNaN(d.getTime()) ? 0 : Math.floor((Date.now() - d.getTime()) / 86400000);
};
const pct = (v: number | null | undefined, digits = 2) => {
  if (v == null || !Number.isFinite(v)) return <span className="text-slate-500">-</span>;
  return <span className={clsx("tabular-nums", v > 0 ? "text-profit" : v < 0 ? "text-loss" : "text-slate-300")}>{`${v > 0 ? "+" : ""}${v.toFixed(digits)}%`}</span>;
};

/** "2 of: long · deep · sharp turn (V) · slow turn (U)". */
const closesWhen = (need: number | null) => `${need && need > 1 ? need : "any 1"} of: long · deep · sharp turn (V) · slow turn (U)`;

const closesTitle = (r: OwnExitRow) =>
  r.usual
    ? `Long: the pullback has lasted ${r.usual.n} candles or more. Deep: it is ${r.usual.d} ATR or more below the trade's best close (ATR = the stock's usual candle size). ` +
      `Sharp turn (V): SMA 9 is moving ${r.usual.t} ATR a candle or more against the trade. Slow turn (U): SMA 9 has moved against the trade ${r.usual.u} candles in a row or more.`
    : "";

/**
 * Each stock's own exit (backend own_exit.py): a job reads each armed stock's past days, learns how long and how
 * deep it usually pulls back before it carries on, and checks on days it did not learn from whether closing only
 * beyond that beat the bot's common counter exit and beat holding. "Use on this stock" saves the learned levels as
 * that stock's own setting on a practice bot (the usual stock settings route). No order is placed.
 */
export function StockOwnExit() {
  const [bot, setBot] = useState(1);
  const [days, setDays] = useState(40);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<OwnExitView | null>(null);
  const [show, setShow] = useState<Show>("ALL");
  /** Off = the simple table (answer, why, the three results); on = every number. Kept per browser. */
  const [detail, setDetail] = useState(false);
  useEffect(() => {
    try {
      setDetail(localStorage.getItem(DETAIL_KEY) === "1");
    } catch {
      /* private mode */
    }
  }, []);
  const pickDetail = (on: boolean) => {
    setDetail(on);
    try {
      localStorage.setItem(DETAIL_KEY, on ? "1" : "0");
    } catch {
      /* private mode */
    }
  };
  /** Per stock: what the last button press did ("Saved", "Removed" or the error text). */
  const [note, setNote] = useState<Record<string, string>>({});
  /** Per stock: the learn date of the exit it holds now, where a button here changed it since the last load. */
  const [held, setHeld] = useState<Record<string, string | null>>({});

  const load = useCallback(async (rows = true) => {
    try {
      const v = await smaApi.ownExit(rows);
      setData((cur) => (rows || !cur ? v : { ...cur, status: v.status, done: v.done, total: v.total, errors: v.errors, mode: v.mode }));
      if (rows) setHeld({});
      return v;
    } catch {
      return null;
    }
  }, []);
  useEffect(() => {
    void load().then((v) => {
      if (v?.params?.bot) setBot(v.params.bot);
      if (v?.params?.days && DAY_CHOICES.includes(v.params.days)) setDays(v.params.days);
    });
  }, [load]);
  useEffect(() => {
    if (data?.status !== "RUNNING") return;
    const id = setInterval(async () => {
      const v = await load(false);
      if (v && v.status !== "RUNNING") void load();
    }, POLL_MS);
    return () => clearInterval(id);
  }, [data?.status, load]);

  const running = data?.status === "RUNNING";
  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      setData(await smaApi.ownExitStart({ bot, symbols: [], days }));
      setNote({});
      setHeld({});
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not start");
    } finally {
      setBusy(false);
    }
  };
  const stop = async () => {
    try {
      setData(await smaApi.ownExitStop());
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Could not stop");
    }
  };

  const all = useMemo(() => data?.rows ?? [], [data]);
  const rows = useMemo(() => all.filter((r) => show === "ALL" || r.verdict === show), [all, show]);
  const live = data?.mode === "LIVE";
  const jobBot = data?.params?.bot ?? bot;
  const asof = data?.params?.asof ?? null;
  const stale = !running && all.length > 0 && daysSince(asof) > STALE_DAYS;
  const inUse = (r: OwnExitRow) => (r.symbol in held ? held[r.symbol] : r.in_use_asof);
  const usable = (r: OwnExitRow) => r.verdict === "USE" && Boolean(r.profile);
  const passed = all.filter((r) => usable(r) && inUse(r) !== asof);
  const testFrom = all.map((r) => r.test_from).filter((d): d is string => Boolean(d)).sort()[0] ?? null;
  const noCandles = all.filter((r) => r.error).length;
  const useCount = all.filter((r) => r.verdict === "USE").length;
  /** The stocks not offered, grouped by the plain reason, biggest group first. */
  const notOffered = useMemo(() => {
    const groups = new Map<string, string[]>();
    for (const r of all) {
      if (r.verdict === "USE" && !r.error) continue;
      const k = reasonOf(r);
      groups.set(k, [...(groups.get(k) ?? []), r.symbol]);
    }
    return [...groups.entries()].sort((a, b) => b[1].length - a[1].length);
  }, [all]);
  const example = all.find((r) => r.verdict === "USE" && r.usual && r.test) ?? null;
  const signed = (v: number | null | undefined) => (v == null ? "-" : `${v > 0 ? "+" : ""}${v.toFixed(2)}%`);

  const save = async (r: OwnExitRow) => {
    try {
      await smaApi.saveStockConfigOn(jobBot as ArmTarget, r.symbol, { own_exit: true, own_exit_profile: r.profile });
      setNote((s) => ({ ...s, [r.symbol]: "Saved" }));
      setHeld((s) => ({ ...s, [r.symbol]: asof }));
    } catch (e: unknown) {
      setNote((s) => ({ ...s, [r.symbol]: e instanceof Error ? e.message : "Could not save" }));
    }
  };
  const replaced = (name: string) =>
    `While this is on, ${name} counter-candle exit and SMA 9 turn / bend / V-turn / deceleration exits are not used; the stop, targets and other exits stay. ` +
    `What follows those exits does not follow this one: no reverse on exit, no counter-candle re-entry, no hand-off to Bot 2 after a losing V-turn, and the buyers / sellers hold on the counter-candle exit is not read. ` +
    `You can change that with the tick box under Settings → Strategy → 3. When to exit → Each stock's own exit.`;
  const use = async (r: OwnExitRow) => {
    if (!usable(r) || live || !r.usual) return;
    const text =
      `Save this as ${r.symbol}'s own exit on Bot ${jobBot} (practice)?\n\n` +
      `• A trade in ${r.symbol} is closed when ${closesWhen(r.need)}\n` +
      `• Long = a pullback of ${r.usual.n} candles or more; deep = ${r.usual.d} ATR or more (ATR = the stock's usual candle size)\n` +
      `• Read on ${r.minutes}-minute candles\n\n` +
      replaced(`${r.symbol}'s`);
    if (!window.confirm(text)) return;
    await save(r);
  };
  const useAll = async () => {
    if (live || !passed.length) return;
    const text =
      `Save the learned exit on Bot ${jobBot} (practice) for these ${passed.length} stock(s)?\n\n${passed.map((r) => r.symbol).join(", ")}\n\n` +
      replaced("each of these stocks'");
    if (!window.confirm(text)) return;
    setBusy(true);
    try {
      for (const r of passed) await save(r);
    } finally {
      setBusy(false);
    }
  };
  const remove = async (r: OwnExitRow) => {
    if (!window.confirm(`Remove ${r.symbol}'s learned exit from Bot ${jobBot}? Its trades then close by the bot's usual exits again.`)) return;
    try {
      await smaApi.saveStockConfigOn(jobBot as ArmTarget, r.symbol, { own_exit_profile: "" });
      setNote((s) => ({ ...s, [r.symbol]: "Removed" }));
      setHeld((s) => ({ ...s, [r.symbol]: null }));
    } catch (e: unknown) {
      setNote((s) => ({ ...s, [r.symbol]: e instanceof Error ? e.message : "Could not remove" }));
    }
  };

  const select = "min-h-9 rounded-md border border-slate-700 bg-black/30 px-2 text-xs text-slate-100 disabled:opacity-50";
  const btn = "inline-flex min-h-9 items-center gap-1.5 rounded-md px-3 text-xs font-semibold text-slate-100 ring-1 ring-inset ring-slate-600 hover:bg-white/5 disabled:opacity-50";
  const rowBtn = "min-h-8 rounded-md px-2 text-[11px] font-semibold text-accentSky ring-1 ring-inset ring-accentSky/40 hover:bg-accentSky/10 disabled:opacity-40";
  return (
    <SettingsCard
      id="stock-own-exit"
      icon={<GraduationCap size={16} />}
      title={
        <>
          Each stock&apos;s own exit (learned from its candles) <NewTag id="stock-own-exit" />
        </>
      }
      tier="advanced"
      summary="Learns how long and how deep each armed stock normally pulls back before it carries on, and closes a trade only when a pullback goes beyond that."
      help={
        <>
          One number of counter candles does not fit every stock. Some dip for two candles and carry on; others dip for five and
          still carry on. This reads each armed stock&apos;s past days of 1-minute candles (today is never read) and measures every
          pullback inside a trend: how many candles it lasted, how deep it went, and how sharply (a V) or slowly (a U) SMA 9 turned.
          From the pullbacks the stock came back from, it works out that stock&apos;s usual. Depth is counted in ATRs (ATR = the
          stock&apos;s usual candle size), so a cheap and a costly stock are read the same way. Then comes the check: it learns from
          the first two thirds of the days only, and on the last third (days it has not seen) it compares three ways of closing a
          trade: the learned exit, your bot&apos;s common counter exit, and simply holding to the SMA cross. Only a stock where the
          learned exit beat both gets &quot;Use on this stock&quot;. That saves the learned levels as the stock&apos;s own setting on
          a practice bot and turns the switch on for it. A stock with little history borrows a little from the other stocks read
          with it. Results are before charges, with a simple stop. Nothing here places an order.
        </>
      }
    >
      <div className="flex flex-wrap items-end gap-3 text-xs text-slate-300">
        <label className="flex flex-col gap-1">
          Bot
          <select className={select} value={bot} disabled={busy || running} onChange={(e) => setBot(Number(e.target.value))}>
            {[1, 2, 3, 4, 5].map((n) => (
              <option key={n} value={n}>
                Bot {n}
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1">
          Days to learn from
          <select className={select} value={days} disabled={busy || running} onChange={(e) => setDays(Number(e.target.value))}>
            {DAY_CHOICES.map((n) => (
              <option key={n} value={n}>
                Last {n} trading days
              </option>
            ))}
          </select>
        </label>
        <button type="button" onClick={() => void start()} disabled={busy || running} className={btn}>
          {busy || running ? <Loader2 size={14} className="animate-spin" /> : <Wand2 size={14} />} Learn the armed stocks
        </button>
        {running ? (
          <button type="button" onClick={() => void stop()} className={btn}>
            <Square size={13} /> Stop
          </button>
        ) : null}
      </div>
      {running ? (
        <p className="mt-2 text-xs text-slate-400" role="status">
          Reading {data?.done ?? 0} of {data?.total ?? 0} stocks… The first time takes a few seconds a stock, since its past days are downloaded once and kept.
        </p>
      ) : null}
      {error ? <p className="mt-2 text-xs text-loss">{error}</p> : null}
      {data?.status === "FAILED" ? <p className="mt-2 text-xs text-loss">The last run did not finish. {data.errors[data.errors.length - 1]?.error ?? ""}</p> : null}
      {data?.status === "DONE" && data.params.stopped ? <p className="mt-2 text-xs text-amber-300">The last run was stopped early: only the stocks read by then are listed.</p> : null}

      {data && all.length ? (
        <div className="mt-4 text-xs text-slate-300">
          <ul className="list-disc space-y-1 pl-5">
            {data.answer.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <p className="mt-2 text-slate-400">
            Read: {data.params.bot_name || `Bot ${jobBot}`}, the last {data.params.days ?? days} trading days{asof ? `, learned on ${shortDay(asof)}` : ""}
            {testFrom ? ` · days it did not learn from: ${shortDay(testFrom)} onwards` : ""}
          </p>
          {stale ? <p className="mt-2 text-amber-300">Learned more than {STALE_DAYS} days ago: learn again, a stock&apos;s habits change.</p> : null}
          {noCandles ? <p className="mt-2 text-amber-300">{noCandles} stock(s) could not be read (hover the row for why). If Groww is not logged in, log in (Settings → Account → Broker keys) and learn again.</p> : null}
          {live ? (
            <p className="mt-2 text-amber-300">
              Bot {jobBot} is LIVE: prove it on a practice bot first, then Copy settings. &quot;Use on this stock&quot; is off here.
            </p>
          ) : null}
          <div className="mt-3 rounded-lg border border-slate-800 p-3">
            <p className="font-semibold text-slate-100">
              How to read this <NewTag id="own-exit-simple" />
            </p>
            <ol className="mt-1 list-decimal space-y-1 pl-5">
              <li>Every stock dips a little against a trade and then carries on. &quot;Normal dip&quot; is how long and how deep this stock usually dips before it carries on.</li>
              <li>The learned exit waits through a normal dip and closes the trade only when the dip is bigger than normal.</li>
              <li>
                Then a test on days it had not seen: the same trades closed three ways. <b>Learned exit</b>, <b>your bot&apos;s exit now</b>, and <b>just hold</b>. The numbers are the average
                result per trade (a share of the trade&apos;s value, before charges).
              </li>
              <li>Answer &quot;Use&quot; only when the learned exit clearly beat both of the other two.</li>
            </ol>
            {example?.usual && example.test ? (
              <p className="mt-2 text-slate-400">
                Example, {example.symbol}: it normally comes back from dips shorter than {example.usual.n} candles. On {example.test.trades} test trades the learned exit made{" "}
                {signed(example.test.own_avg)} a trade, your bot&apos;s exit now {signed(example.test.common_avg)}, just holding {signed(example.test.hold_avg)}. Learned is clearly best, so: Use.
              </p>
            ) : null}
          </div>
          {notOffered.length ? (
            <div className="mt-3 rounded-lg border border-slate-800 p-3">
              <p className="font-semibold text-slate-100">
                Why only {useCount} of {all.length} got &quot;Use&quot;
              </p>
              <p className="mt-1">
                The test is strict on purpose. A small lead (say +0.09% against +0.05%) can be luck, so it does not pass; the lead must be bigger than the normal swing between trades.
                For the other {all.length - useCount} your bot&apos;s usual exits are already as good, so nothing changes for them:
              </p>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {notOffered.map(([why, names]) => (
                  <li key={why}>
                    <b>{names.length}</b> · {why}: <span className="text-slate-400">{names.join(", ")}</span>
                  </li>
                ))}
              </ul>
              <p className="mt-1 text-slate-400">To get more stocks through: learn from more days (60), or learn again after a few more weeks of history.</p>
            </div>
          ) : null}
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <label className="flex items-center gap-2">
              Show
              <select className={select} value={show} onChange={(e) => setShow(e.target.value as Show)}>
                <option value="ALL">Every stock ({all.length})</option>
                {(Object.keys(VERDICT) as OwnExitRow["verdict"][]).map((v) => (
                  <option key={v} value={v}>
                    {VERDICT[v].text} ({all.filter((r) => r.verdict === v).length})
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              onClick={() => void useAll()}
              disabled={live || busy || running || !passed.length}
              title="Save the learned exit for every stock whose answer is Use (asks first)"
              className={btn}
            >
              Use on all that passed ({passed.length})
            </button>
            <label className="flex min-h-9 items-center gap-2">
              <input type="checkbox" checked={detail} onChange={(e) => pickDetail(e.target.checked)} />
              Show every number
            </label>
          </div>
          <div className="mt-2 overflow-x-auto">
            <table className="w-full text-xs" data-table-id="stock-own-exit">
              <thead className="whitespace-nowrap text-[11px] uppercase text-slate-500 [&_th]:px-2 [&_th]:pb-2 [&_th]:text-right">
                <tr>
                  <th className="!text-left">Stock</th>
                  <th className="!text-left">Answer</th>
                  <th className="!text-left" title="Why this stock got its answer">Why</th>
                  {detail ? <th title="The candle size its exits are read on">Candle</th> : null}
                  {detail
                    ? BACK_AFTER.map((n) => (
                        <th key={n} title={`Of the dips that lasted ${n} candles or more, how often the stock went on to a new best price for the trade`}>
                          Came back after {n}
                        </th>
                      ))
                    : null}
                  <th className="!text-left" title="The dips this stock normally comes back from: shorter and shallower than this. ATR = the stock's usual candle size">
                    Normal dip
                  </th>
                  {detail ? (
                    <th className="!text-left" title="How many of the four signs must be true to close the trade">
                      Closes when
                    </th>
                  ) : null}
                  <th title="Average result per trade with the learned exit, on the test days (days it did not learn from), before charges">Test: learned exit</th>
                  <th title="The same trades closed by the bot's exit as it is set now (its common counter exit)">Test: bot&apos;s exit now</th>
                  <th title="The same trades simply held to the SMA cross or the end of the day">Test: just hold</th>
                  <th title="How many trades the test days had">Test trades</th>
                  {detail ? <th title="Trades closed that then went on to a better price: the learned exit against the bot's exit now">Closed too early</th> : null}
                  {detail ? <th title="Trading days read, and dips found in them">History</th> : null}
                  <th className="!text-left">Use</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const using = inUse(r);
                  const eps = r.episodes.recovered + r.episodes.reversed + r.episodes.open;
                  return (
                    <tr key={r.symbol} className="border-t border-slate-800/70 [&>td]:whitespace-nowrap [&>td]:px-2 [&>td]:py-1.5 [&>td]:text-right" title={r.error || r.why}>
                      <td className="!text-left font-semibold text-slate-100">
                        {r.symbol}
                        {using ? <span className="ml-1.5 text-[10px] font-normal text-profit">in use · {shortDay(using)}</span> : null}
                      </td>
                      <td className="!text-left">
                        {r.error ? (
                          <span className="text-amber-300">No candles</span>
                        ) : (
                          <span className={clsx("rounded-md px-1.5 py-0.5 text-[11px] font-semibold ring-1 ring-inset", VERDICT[r.verdict].tone)} title={r.why}>
                            {VERDICT[r.verdict].text}
                          </span>
                        )}
                      </td>
                      <td className="max-w-[22rem] !whitespace-normal !text-left text-slate-400" title={r.error || r.why}>
                        {reasonOf(r)}
                      </td>
                      {detail ? <td className="tabular-nums">{r.minutes}-min</td> : null}
                      {(detail ? BACK_AFTER : []).map((n) => {
                        const s = r.survival.find((x) => x.n === n);
                        const v = s ? (s.shrunk_pct ?? s.pct) : null;
                        return (
                          <td key={n} className="tabular-nums" title={s ? `${s.recovered} of ${s.reached} pullbacks this long came back${s.pct != null ? ` (${Math.round(s.pct)}% as counted)` : ""}` : "No pullbacks this long"}>
                            {v == null ? <span className="text-slate-500">-</span> : `${Math.round(v)}%`}
                          </td>
                        );
                      })}
                      <td className="!text-left tabular-nums" title={r.usual ? `It normally comes back from dips shorter than ${r.usual.n} candles and less than ${r.usual.d} × its usual candle size (ATR) deep` : ""}>
                        {r.usual ? (detail ? `under ${r.usual.n} candles · ${r.usual.d} ATR` : `up to ${r.usual.n} candles`) : <span className="text-slate-500">-</span>}
                      </td>
                      {detail ? (
                        <td className="!text-left" title={closesTitle(r)}>
                          {r.usual ? closesWhen(r.need) : <span className="text-slate-500">-</span>}
                        </td>
                      ) : null}
                      <td>{pct(r.test?.own_avg)}</td>
                      <td title={`The common exit now: ${r.common}`}>{pct(r.test?.common_avg)}</td>
                      <td>{pct(r.test?.hold_avg)}</td>
                      <td className="tabular-nums">{r.test ? r.test.trades : <span className="text-slate-500">-</span>}</td>
                      {detail ? (
                      <td className="tabular-nums" title={r.test ? `The learned exit closed ${r.test.own_fired} trade(s), ${r.test.own_false} too early. The common exit closed ${r.test.common_fired}, ${r.test.common_false} too early.` : ""}>
                        {r.test ? `${r.test.own_false} own · ${r.test.common_false} common` : <span className="text-slate-500">-</span>}
                      </td>
                      ) : null}
                      {detail ? (
                        <td className="tabular-nums" title={`${r.episodes.recovered} came back, ${r.episodes.reversed} ended in a reversal, ${r.episodes.open} still open at the day's end`}>
                          {r.sessions} days · {eps} dips
                        </td>
                      ) : null}
                      <td className="!text-left">
                        <span className="inline-flex items-center gap-1.5">
                          {usable(r) ? (
                            <button
                              type="button"
                              disabled={live || busy || using === asof}
                              onClick={() => void use(r)}
                              title={using === asof ? "This learned exit is already saved for the stock" : "Save as this stock's own exit on the practice bot (asks first)"}
                              aria-label={`Use on this stock: ${r.symbol}`}
                              className={rowBtn}
                            >
                              Use on this stock
                            </button>
                          ) : null}
                          {using ? (
                            <button
                              type="button"
                              disabled={live || busy}
                              onClick={() => void remove(r)}
                              title="Take the learned exit off this stock (asks first)"
                              aria-label={`Remove: ${r.symbol}`}
                              className="min-h-8 rounded-md px-2 text-[11px] font-semibold text-slate-100 ring-1 ring-inset ring-slate-600 hover:bg-white/5 disabled:opacity-40"
                            >
                              Remove
                            </button>
                          ) : null}
                          {note[r.symbol] ? (
                            <span className={note[r.symbol] === "Saved" || note[r.symbol] === "Removed" ? "text-profit" : "text-loss"}>{note[r.symbol]}</span>
                          ) : !usable(r) && !using ? (
                            <span className="text-slate-500">-</span>
                          ) : null}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <div className="mt-2 space-y-1 text-slate-400">
            <p>
              Hover the Why cell for the exact numbers. &quot;Show every number&quot; adds the rest: &quot;Came back after 3&quot; = of the dips that lasted 3 candles
              or more, how often the stock still went on to a new best price. &quot;Use on this stock&quot; saves the learned exit as that stock&apos;s own setting (Settings → Strategy →
              3. When to exit → Each stock&apos;s own exit shows it in words and can clear it).
            </p>
            {testFrom ? (
              <p>
                To see it with real trades, backtest the days from {shortDay(testFrom)}
                {asof ? ` to ${shortDay(asof)}` : ""} twice, with the switch on and off, and compare the two runs. A backtest of days before{" "}
                {shortDay(testFrom)} does not use the learned exit, since it was learned from those days.
              </p>
            ) : null}
            <p>
              The test days were used once to accept or turn down each stock, so they are a fair but slightly kind check. Practice days
              after the learn date are the real proof. Results are before charges, with a simple stop, on normal candles (not Heikin Ashi).
            </p>
          </div>
        </div>
      ) : data && !running && data.status === "DONE" ? (
        <p className="mt-3 text-xs text-slate-400">No stocks were read. Arm some stocks on the bot first.</p>
      ) : null}
    </SettingsCard>
  );
}
