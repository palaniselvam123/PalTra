"use client";

import clsx from "clsx";
import { AlertTriangle, Flame, FlaskConical, Play, Power, Square } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Navbar } from "@/components/Navbar";
import { CommodityCard } from "@/components/MCX/CommodityCard";
import { McxBacktest } from "@/components/MCX/McxBacktest";
import { McxChart } from "@/components/MCX/McxChart";
import { draftOf, McxSettings, type McxDraft } from "@/components/MCX/McxSettings";
import { inr, istTime, lakh, REASON_WORDS, rupees, STAGE_WORDS } from "@/components/MCX/format";
import { Explain } from "@/components/ui/Explain";
import { StatTile } from "@/components/ui";
import { NewTag } from "@/components/ui/NewTag";
import { useTradingState } from "@/hooks/useTradingState";
import { api, type McxChart as Chart, type McxState, type McxTrade } from "@/lib/api";

const REFRESH_MS = 5_000;
const BUTTON = "flex min-h-10 items-center gap-1.5 rounded-md px-3 text-sm font-semibold ring-1 ring-inset disabled:opacity-50";

export default function McxDeskPage() {
  const { connected, summary, summaryLoad, killSwitchActive, killSwitch, resetKillSwitch, feed, setFeed, bot } =
    useTradingState();
  const [st, setSt] = useState<McxState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [symbol, setSymbol] = useState<string | null>(null);
  const [chart, setChart] = useState<Chart | null>(null);
  const [draft, setDraft] = useState<McxDraft | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [lines, setLines] = useState({ trend: true, vwap: true, st: false });

  const load = useCallback(async () => {
    try {
      const s = await api.mcxState();
      setSt(s);
      setError(null);
      setDraft((d) => d ?? draftOf(s.config));
      setSymbol((cur) => (cur && s.commodities.some((c) => c.symbol === cur) ? cur : (s.commodities[0]?.symbol ?? null)));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    load();
    const id = window.setInterval(() => document.visibilityState === "visible" && load(), REFRESH_MS);
    return () => window.clearInterval(id);
  }, [load]);

  useEffect(() => {
    if (!symbol) return;
    let stop = false;
    const get = () =>
      api
        .mcxChart(symbol)
        .then((c) => !stop && setChart(c))
        .catch(() => undefined);
    get();
    const id = window.setInterval(() => document.visibilityState === "visible" && get(), REFRESH_MS * 2);
    return () => {
      stop = true;
      window.clearInterval(id);
    };
  }, [symbol]);

  const act = async (what: () => Promise<unknown>, done?: string) => {
    setBusy(true);
    try {
      await what();
      if (done) setNote(done);
      await load();
    } catch (e) {
      setNote(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const save = () =>
    draft &&
    act(async () => {
      const saved = await api.mcxSaveConfig(draft);
      setDraft(draftOf(saved));
    }, "Settings saved. The next pass reads them.");

  const m = st?.market;
  const k = st?.kpis;
  const sim = st?.feed === "simulated";
  const changed = Boolean(st && draft && JSON.stringify(draftOf(st.config)) !== JSON.stringify(draft));
  const marginShare = k && k.margin_limit > 0 ? Math.round((100 * k.margin_used) / k.margin_limit) : 0;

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

      <main className="mx-auto max-w-7xl space-y-4 px-4 py-6">
        <header className="space-y-1">
          <h1 className="flex items-center gap-2 text-xl font-semibold">
            <Flame size={20} className="text-amber-400" aria-hidden />
            MCX commodities desk
            <NewTag id="mcx-desk" />
          </h1>
          <Explain lead="Auto-trades gold, silver, crude oil, natural gas and base-metal futures on MCX with practice money.">
            Each commodity trades its nearest futures contract and moves to the next month a few days before expiry.
            A trade opens on a closed candle when the entry rule fires and every ticked check agrees (trend, ADX, VWAP,
            Supertrend, a higher timeframe), sized so the stop risks a set amount of rupees. The stop sits ATR × N
            away, moves to breakeven at +1R and trails behind the best price after that; the target is R × N. Entries
            pause around the US data releases that move these markets, the day stops at a loss limit, and everything is
            squared off before the MCX close: 23:30 IST while the US is on summer time, 23:55 IST in US winter time.
          </Explain>
        </header>

        <p className="flex items-start gap-2 rounded-lg border border-accentSky/30 bg-accentSky/10 px-4 py-2 text-sm text-accentSky">
          <FlaskConical size={16} className="mt-0.5 shrink-0" aria-hidden />
          Practice only: every fill is booked on this desk at the last price. No order goes to Groww or any broker.
          Prices come from Groww&apos;s MCX feed (read-only) when the desk is logged in to Groww, else from a simulator.
        </p>

        <div className="flex flex-wrap items-center gap-3">
          {m ? (
            <span
              className={clsx(
                "rounded-full px-3 py-1 text-xs font-semibold ring-1 ring-inset",
                m.open ? "text-profit ring-profit/40" : "text-slate-400 ring-white/15"
              )}
            >
              {m.open
                ? `MCX open · closes ${m.close_ist} IST${m.minutes_to_close != null ? ` (${Math.round(m.minutes_to_close)} min)` : ""}`
                : `MCX closed · opens ${m.next_open_ist.slice(5)} IST`}
            </span>
          ) : null}
          {m ? (
            <span className="text-xs text-slate-400" title="Entries stop and trades square off this many minutes before the close (Settings → 5).">
              India {m.ist.slice(11)} · New York {m.ny.slice(11)} · entries {m.entries_from_ist}–{m.entries_until_ist} · square-off{" "}
              {m.square_off_ist}
            </span>
          ) : null}
          {st ? (
            <span
              className={clsx(
                "rounded-full px-3 py-1 text-xs font-semibold ring-1 ring-inset",
                sim ? "text-amber-300 ring-amber-300/40" : "text-profit ring-profit/40"
              )}
              title={st.feed_note ?? (sim ? "Simulated prices" : "Groww's MCX prices, read-only")}
            >
              {sim ? `Simulated prices${st.session_rules ? "" : " (trades any time)"}` : "Groww MCX prices"}
            </span>
          ) : null}
          <div className="ml-auto flex items-center gap-2">
            {st?.running ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => act(() => api.mcxRun(false), "Desk stopped. Open trades keep their stops until they close.")}
                className={clsx(BUTTON, "text-slate-200 ring-white/20 hover:bg-white/5")}
              >
                <Square size={14} aria-hidden /> Stop
              </button>
            ) : (
              <button
                type="button"
                disabled={busy || !st}
                onClick={() => act(() => api.mcxRun(true), "Desk started.")}
                className={clsx(BUTTON, "text-profit ring-profit/40 hover:bg-profit/10")}
              >
                <Play size={14} aria-hidden /> Start
              </button>
            )}
            <button
              type="button"
              disabled={busy || !st}
              onClick={() => {
                if (window.confirm("Stop the MCX desk and close every open practice trade at the last price?"))
                  act(() => api.mcxCloseAll(), "Desk stopped and practice trades closed.");
              }}
              className={clsx(BUTTON, "text-loss ring-loss/40 hover:bg-loss/10")}
            >
              <Power size={14} aria-hidden /> Close all
            </button>
          </div>
        </div>

        {st?.feed_note && sim ? <p className="text-xs text-slate-400">{st.feed_note}</p> : null}
        {error || st?.error ? (
          <div role="alert" className="flex items-start gap-2 rounded-lg border border-loss/40 bg-loss/10 px-4 py-3 text-sm text-loss">
            <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden />
            <span>{error || st?.error}</span>
          </div>
        ) : null}
        {st?.halted ? (
          <div role="status" className="flex items-start gap-2 rounded-lg border border-amber-400/40 bg-amber-400/10 px-4 py-3 text-sm text-amber-300">
            <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden />
            <span>{st.halted.reason}</span>
          </div>
        ) : null}
        {st?.paused_until ? (
          <p role="status" className="text-sm text-amber-300">
            New entries paused until {st.paused_until} IST after losing trades in a row.
          </p>
        ) : null}
        {st?.wait_note ? <p className="text-xs text-slate-400">{st.wait_note}</p> : null}
        {note ? (
          <p role="status" className="text-xs text-slate-400">
            {note}
          </p>
        ) : null}

        {k ? (
          <div className="grid grid-cols-2 gap-x-6 gap-y-3 rounded-card border border-border bg-surface p-4 sm:grid-cols-4 xl:grid-cols-8">
            <StatTile label="Day P&L" value={rupees(k.day_net, true)} tone="auto" numericValue={k.day_net} sub="closed after charges + open" />
            <StatTile label="Closed today" value={rupees(k.closed_net, true)} tone="auto" numericValue={k.closed_net} sub={`charges ${rupees(k.charges)}`} />
            <StatTile label="Open P&L" value={rupees(k.open_pnl, true)} tone="auto" numericValue={k.open_pnl} />
            <StatTile label="Trades today" value={`${k.trades}${draft ? ` / ${draft.max_trades_per_day}` : ""}`} sub={`${k.wins} won · ${k.losses} lost`} />
            <StatTile label="Win rate" value={k.win_rate != null ? `${k.win_rate}%` : "—"} />
            <StatTile label="Average R" value={k.avg_r != null ? `${k.avg_r}R` : "—"} sub="result ÷ money at risk" />
            <StatTile label="Margin in use" value={lakh(k.margin_used)} sub={`${marginShare}% of the ${lakh(k.margin_limit)} limit`} />
            <StatTile label="Practice capital" value={lakh(k.capital)} sub={k.day} />
          </div>
        ) : null}

        {st && !st.commodities.length ? (
          <p className="rounded-card border border-border bg-surface p-4 text-sm text-slate-400">
            No commodity picked. Tick some under Settings below.
          </p>
        ) : null}
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {(st?.commodities ?? []).map((c) => (
            <CommodityCard
              key={c.symbol}
              c={c}
              selected={c.symbol === symbol}
              busy={busy}
              onChart={() => setSymbol(c.symbol)}
              onClose={(id) => act(() => api.mcxCloseTrade(id), "Trade closed.")}
            />
          ))}
        </div>

        <section className="rounded-card border border-border bg-surface p-4">
          <div className="mb-2 flex flex-wrap items-center gap-3">
            <h2 className="text-sm font-semibold">
              {chart?.symbol ?? symbol ?? "Chart"}
              {chart?.contract ? <span className="ml-2 font-mono text-xs font-normal text-slate-400">{chart.contract}</span> : null}
            </h2>
            <div className="ml-auto flex flex-wrap items-center gap-3 text-xs text-slate-300">
              {(
                [
                  ["trend", "Trend EMA"],
                  ["vwap", "VWAP"],
                  ["st", "Supertrend"],
                ] as const
              ).map(([key, label]) => (
                <label key={key} className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={lines[key]}
                    onChange={(e) => setLines({ ...lines, [key]: e.target.checked })}
                    className="accent-[#38BDF8]"
                  />
                  {label}
                </label>
              ))}
            </div>
          </div>
          <McxChart chart={chart} show={lines} />
          <p className="mt-1 text-[11px] text-slate-500">
            {chart ? `${chart.candle_minutes}-minute candles, India time. ` : ""}Blue: fast average · amber: slow average ·
            violet dashed: trend EMA · grey dotted: VWAP · green / red: Supertrend. Arrows mark this desk&apos;s practice trades; the open trade shows its
            entry, stop and target.
          </p>
        </section>

        <div className="grid gap-4 lg:grid-cols-2">
          <TradeTable title="Open practice trades" rows={st?.positions ?? []} open busy={busy} onClose={(id) => act(() => api.mcxCloseTrade(id), "Trade closed.")} />
          <TradeTable title="Today's trades" rows={st?.trades ?? []} />
        </div>

        <section className="rounded-card border border-border bg-surface p-4">
          <h2 className="text-sm font-semibold">Desk log</h2>
          <ul className="mt-2 max-h-56 space-y-1 overflow-auto text-xs">
            {(st?.events ?? []).map((e, i) => (
              <li key={i} className={clsx(e.level === "WARN" ? "text-amber-300" : "text-slate-300")}>
                <span className="font-mono text-slate-500">{e.at}</span> {e.text}
              </li>
            ))}
            {!st?.events.length ? <li className="text-slate-500">Nothing yet{st?.last_pass ? ` (last pass ${st.last_pass})` : ""}.</li> : null}
          </ul>
        </section>

        <McxBacktest feed={st?.feed ?? "simulated"} />

        <section className="rounded-card border border-border bg-surface p-4">
          <h2 className="flex items-center gap-2 text-sm font-semibold">
            Settings
            {changed ? <span className="text-xs font-normal text-amber-300">not saved yet</span> : null}
          </h2>
          <p className="mb-3 mt-1 text-xs text-slate-400">Times are India time. Money is practice rupees.</p>
          {draft && st ? (
            <McxSettings
              draft={draft}
              setDraft={setDraft}
              supported={st.supported}
              busy={busy}
              onSave={save}
              onReset={() => setDraft(draftOf(st.config))}
            />
          ) : null}
        </section>
      </main>
    </div>
  );
}

function TradeTable({
  title,
  rows,
  open,
  busy,
  onClose,
}: {
  title: string;
  rows: McxTrade[];
  open?: boolean;
  busy?: boolean;
  onClose?: (id: number) => void;
}) {
  return (
    <section className="min-w-0 rounded-card border border-border bg-surface p-4">
      <h2 className="text-sm font-semibold">{title}</h2>
      <div className="mt-2 overflow-x-auto">
        <table className="w-full text-xs">
          <thead className="text-left text-slate-500">
            <tr>
              <th className="py-1 pr-2 font-medium">Commodity</th>
              <th className="py-1 pr-2 font-medium">Side</th>
              <th className="py-1 pr-2 text-right font-medium">Lots</th>
              <th className="py-1 pr-2 text-right font-medium">Entry</th>
              <th className="py-1 pr-2 text-right font-medium">{open ? "Last" : "Exit"}</th>
              <th className="py-1 pr-2 text-right font-medium">{open ? "Stop" : "Why out"}</th>
              <th className="py-1 pr-2 text-right font-medium">{open ? "P&L" : "Net"}</th>
              {open ? <th className="py-1" /> : <th className="py-1 text-right font-medium">Time (IST)</th>}
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5 font-mono tabular-nums">
            {rows.map((r) => {
              const pnl = open ? r.open_pnl : r.net;
              return (
                <tr key={r.id} title={r.entry_note?.why ?? undefined}>
                  <td className="py-1.5 pr-2 font-sans font-semibold text-slate-100">
                    {r.symbol}
                    {r.feed === "simulated" ? <span className="ml-1 text-[10px] font-normal text-amber-300">sim</span> : null}
                  </td>
                  <td className={clsx("py-1.5 pr-2 font-sans", r.direction === "LONG" ? "text-profit" : "text-loss")}>
                    {r.direction === "LONG" ? "Long" : "Short"}
                  </td>
                  <td className="py-1.5 pr-2 text-right">{r.lots}</td>
                  <td className="py-1.5 pr-2 text-right">{inr(r.entry_price)}</td>
                  <td className="py-1.5 pr-2 text-right">{inr(open ? r.last : r.exit_price)}</td>
                  <td className="py-1.5 pr-2 text-right font-sans text-slate-400">
                    {open
                      ? `${inr(r.stop_price)} · ${STAGE_WORDS[r.stop_stage] ?? r.stop_stage}`
                      : r.status === "OPEN"
                        ? "open"
                        : (REASON_WORDS[r.exit_reason ?? ""] ?? r.exit_reason ?? "")}
                  </td>
                  <td className={clsx("py-1.5 pr-2 text-right", pnl == null ? "" : pnl >= 0 ? "text-profit" : "text-loss")}>
                    {rupees(pnl, true)}
                    {!open && r.r_multiple != null ? <span className="ml-1 text-[10px] text-slate-500">{r.r_multiple}R</span> : null}
                  </td>
                  {open ? (
                    <td className="py-1.5 text-right">
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => onClose?.(r.id)}
                        className="rounded px-2 py-1 font-sans text-[11px] font-semibold text-slate-200 ring-1 ring-inset ring-white/15 hover:bg-white/5 disabled:opacity-50"
                      >
                        Close
                      </button>
                    </td>
                  ) : (
                    <td className="py-1.5 text-right font-sans text-slate-400">
                      {istTime(r.opened_at)}
                      {r.closed_at ? `–${istTime(r.closed_at)}` : ""}
                    </td>
                  )}
                </tr>
              );
            })}
            {!rows.length ? (
              <tr>
                <td colSpan={8} className="py-3 text-center font-sans text-slate-500">
                  None.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </section>
  );
}
