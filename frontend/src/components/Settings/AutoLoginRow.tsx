"use client";

/**
 * Automatic Groww login each morning (backend app/services/auto_login.py): Groww's token ends at 06:00 IST, and with
 * the keys saved the server logs in again by itself at the time set here. Shows the last login, the next one and the
 * last error; "Log in now" runs the same login at once. Never places an order.
 */
import { CheckCircle2, Loader2, RefreshCw, XCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { NewTag } from "@/components/ui/NewTag";
import { api, type AutoLoginView } from "@/lib/api";

const when = (iso: string | null | undefined) => {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false });
};

export function AutoLoginRow({ onLoggedIn }: { onLoggedIn?: () => void }) {
  const [view, setView] = useState<AutoLoginView | null>(null);
  const [at, setAt] = useState("06:05");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = () =>
    api
      .autoLogin()
      .then((v) => {
        setView(v);
        setAt(v.at);
      })
      .catch(() => setView(null));
  useEffect(() => {
    load();
  }, []);

  const save = async (body: { on?: boolean; at?: string }) => {
    setErr(null);
    try {
      const v = await api.saveAutoLogin(body);
      setView(v);
      setAt(v.at);
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "Could not save");
    }
  };
  const now = async () => {
    setBusy(true);
    setErr(null);
    try {
      const v = await api.autoLoginNow();
      setView(v);
      if (!v.last_error) onLoggedIn?.();
    } catch (e: unknown) {
      setErr(e instanceof Error ? e.message : "Login failed");
    } finally {
      setBusy(false);
    }
  };

  if (!view) return null;
  return (
    <div className="rounded-lg border border-white/10 p-3 text-xs text-slate-300 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={view.on} onChange={(e) => save({ on: e.target.checked })} className="accent-[#26A69A]" />
          Log in to Groww by itself every morning at
        </label>
        <input
          type="time"
          min="06:01"
          max="09:00"
          value={at}
          onChange={(e) => setAt(e.target.value)}
          onBlur={() => at !== view.at && save({ at })}
          aria-label="Morning login time (IST)"
          className="min-h-8 rounded-md border border-white/10 bg-surface px-2 text-xs text-slate-100"
        />
        <span className="text-slate-500">IST</span>
        <NewTag id="set-auto-login" />
        <button
          type="button"
          onClick={now}
          disabled={busy}
          className="ml-auto inline-flex min-h-8 items-center gap-1 rounded-md border border-white/10 px-2 text-slate-200 hover:bg-white/5"
        >
          {busy ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />} Log in now
        </button>
      </div>
      <p className="text-slate-400">
        Groww ends the day&apos;s token at 06:00 IST. With your keys saved, the server logs in again by itself at this
        time (every day, weekends too; the Scalp scans&apos; key too when one is saved), tries again every 5 minutes if Groww says no (the scans&apos; key waits longer after each no), and sends one critical alert after 3
        failures. Pressing Connect Live Data counts as the day&apos;s login. It never places an order.
      </p>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        <span className={view.done_today ? "inline-flex items-center gap-1 text-profit" : "inline-flex items-center gap-1 text-amber-300"}>
          {view.done_today ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
          {view.done_today ? "Logged in today" : "Not logged in since 06:00 today"}
        </span>
        <span>
          Last login: {when(view.last_ok)}
          {view.last_ok_source ? ` (${view.last_ok_source === "auto" ? "by itself" : view.last_ok_source === "button" ? "Log in now" : "Connect Live Data"})` : ""}
        </span>
        <span>Next: {!view.on ? "off" : view.done_today ? when(view.next_at) : view.running ? "within a minute" : "when the server checks next"}</span>
      </div>
      {view.scan_keys ? (
        <p className={view.scan_last_error ? "text-loss" : "text-slate-400"}>
          Scans key: {view.scan_done_today ? `logged in ${when(view.scan_last_ok)}` : "not logged in since 06:00 today"}
          {view.scan_last_error ? ` · last try failed: ${view.scan_last_error} (the scans use the main key meanwhile)` : ""}
          {view.scan_last_error && view.scan_next_at && view.on ? ` · next try ${when(view.scan_next_at)}` : ""}
        </p>
      ) : null}
      {view.last_error && view.done_today ? (
        <p className="text-slate-400">
          An extra login at {when(view.last_try)} was refused by Groww ({view.last_error}). Nothing to do: the login from{" "}
          {when(view.last_ok)} is still in use.
        </p>
      ) : view.last_error ? (
        <p className="text-loss">
          Last try {when(view.last_try)} failed{view.fails > 1 ? ` (${view.fails} in a row)` : ""}: {view.last_error}
        </p>
      ) : null}
      {err ? <p className="text-loss">{err}</p> : null}
    </div>
  );
}
