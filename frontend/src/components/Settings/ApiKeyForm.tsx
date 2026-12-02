"use client";

import { useEffect, useState } from "react";
import { CardHeader } from "@/components/Settings/SettingsCard";
import { CheckCircle2, XCircle, Loader2, LogIn } from "lucide-react";
import { api } from "@/lib/api";
import { istStamp, markIst } from "@/lib/format";
import { AutoLoginRow } from "./AutoLoginRow";
import { NewTag } from "@/components/ui/NewTag";

type CredentialStatus = {
  broker: string;
  configured: boolean;
  token_valid: boolean;
  token_expires_at: string | null;
};

const BROKERS = ["groww", "groww_scan", "zerodha", "angelone"] as const;

export function ApiKeyForm() {
  const [broker, setBroker] = useState<(typeof BROKERS)[number]>("groww");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [totpSecret, setTotpSecret] = useState("");
  const [status, setStatus] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [testResult, setTestResult] = useState<string | null>(null);
  const [testOk, setTestOk] = useState<boolean | null>(null);
  const [loggingIn, setLoggingIn] = useState(false);
  const [loginResult, setLoginResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [saved, setSaved] = useState<CredentialStatus | null>(null);
  const [check, setCheck] = useState<"loading" | "ok" | "error">("loading");

  // Without this the form always renders blank, so stored credentials look
  // lost after every refresh — the fields are write-only by design (the API
  // never returns a decrypted key), so the badge is the only evidence.
  // A failed check must not say the keys are missing.
  const refreshSaved = (which: string) =>
    api
      .getCredentialStatus(which)
      .then((row) => {
        setSaved(row);
        setCheck("ok");
      })
      .catch(() => setCheck("error"));

  useEffect(() => {
    refreshSaved(broker);
  }, [broker]);

  const save = async () => {
    setStatus("saving");
    try {
      await api.saveCredentials({ broker, api_key: apiKey, api_secret: apiSecret, totp_secret: totpSecret });
      setStatus("saved");
      await refreshSaved(broker);
    } catch {
      setStatus("error");
    }
  };

  const testConnection = async () => {
    setTestResult(null);
    setTestOk(null);
    try {
      const res = await api.testTotp(broker);
      setTestOk(true);
      setTestResult(`TOTP secret valid — sample code ${res.sample_code}`);
    } catch (e: any) {
      setTestOk(false);
      setTestResult(e.message ?? "Test failed");
    }
  };

  const doLogin = async () => {
    setLoggingIn(true);
    setLoginResult(null);
    try {
      const res = await api.login(broker);
      setLoginResult({
        ok: true,
        message:
          broker === "groww_scan"
            ? `Scans key connected. Token valid until ${markIst(istStamp(res.token_expires_at, true))}. The Scalp scans now download with it.`
            : `Connected. Token valid until ${markIst(istStamp(res.token_expires_at, true))}. You can now switch the data source to LIVE NSE.`,
      });
      await refreshSaved(broker);
    } catch (e: any) {
      setLoginResult({ ok: false, message: e.message ?? "Login failed" });
    } finally {
      setLoggingIn(false);
    }
  };

  return (
    <section id="broker-keys" aria-labelledby="broker-keys-title" className="terminal-dark scroll-mt-24 rounded-xl border border-white/10 bg-[#151921] p-4 sm:p-5 space-y-4">
      <CardHeader
        id="broker-keys"
        title="Broker keys (Groww)"
        tier="start"
        status={
          check === "loading"
            ? { on: false, text: "Checking…" }
            : check === "error"
              ? { on: false, text: "Could not check" }
              : saved?.configured
                ? { on: true, text: saved.token_valid ? "Keys saved · connected" : "Keys saved" }
                : { on: false, text: "Not set up" }
        }
        summary="Your Groww API key, secret and TOTP secret. They let the app read live prices and your balance; orders stay on the practice book until you switch a bot to LIVE yourself. Saved encrypted and never shown again."
        help={
          <>
            Get the key and secret from Groww&apos;s API settings and the TOTP secret from its two-step login QR code. Press
            Save, then Connect Live Data: the status chip turns green when the session works. Without keys the desk runs on
            made-up (simulated) prices, which is fine for learning the screens but not for judging a strategy. Groww is the only
            broker with a live connection; Zerodha and Angel One keys are stored but not used yet.
          </>
        }
      />

      {check === "error" && (
        <div className="text-[11px] text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-md px-3 py-2">
          The key check did not answer. This does not mean the keys are missing, and you do not need to type them
          again. Market status can still show Groww as connected.
        </div>
      )}
      {saved?.configured && (
        <div className="text-[11px] text-slate-400 bg-base border border-border rounded-md px-3 py-2 space-y-0.5">
          <div>
            Credentials for <span className="text-slate-200">{saved.broker}</span> are stored and encrypted. The
            fields below stay blank on purpose — a saved key is never sent back to the browser. Fill in only the
            ones you want to replace: a box left empty keeps what is saved.
          </div>
          <div>
            Broker session:{" "}
            {saved.token_valid ? (
              <span className="text-profit">active</span>
            ) : (
              <span className="text-amber-400">not connected — click Connect Live Data</span>
            )}
            {saved.token_expires_at && (
              <span className="text-slate-500">
                {" "}
                · token expires {markIst(istStamp(saved.token_expires_at, true))}
              </span>
            )}
          </div>
        </div>
      )}

      <div className="grid grid-cols-2 gap-3">
        <label className="text-xs text-slate-400 flex flex-col gap-1">
          <span className="inline-flex items-center gap-1">
            Broker <NewTag id="set-scan-key" />
          </span>
          <select
            value={broker}
            onChange={(e) => setBroker(e.target.value as any)}
            className="bg-base border border-border rounded-md px-2 py-1.5 text-sm text-slate-200"
          >
            {BROKERS.map((b) => (
              <option key={b} value={b}>
                {b === "groww"
                  ? "Groww (live trading: SMA terminal, prices, orders)"
                  : b === "groww_scan"
                    ? "Groww (Scalp scans only)"
                    : b === "zerodha"
                      ? "Zerodha (KiteConnect)"
                      : "Angel One (SmartAPI)"}
              </option>
            ))}
          </select>
        </label>
        <div className="text-xs text-slate-400 self-end">
          {broker === "groww_scan" ? (
            <>
              A second Groww API key just for the Scalp page&apos;s scans (Most active, Trend quality, Cross scan and the
              rest) and the backtests&apos; past candles (replays, stock ranking, pick backtests). The bots, prices and LIVE
              orders keep the main Groww key. With none saved or not logged in, they use the main key. Needs no static IP
              (it never places orders).
            </>
          ) : broker === "groww" ? (
            <>The main key: the SMA terminal&apos;s bots, prices, balance and LIVE orders (needs the static IP on Groww).</>
          ) : null}
        </div>
        <label className="text-xs text-slate-400 flex flex-col gap-1">
          API Key
          <input
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            className="bg-base border border-border rounded-md px-2 py-1.5 text-sm text-slate-200"
          />
        </label>
        <label className="text-xs text-slate-400 flex flex-col gap-1">
          API Secret
          <input
            type="password"
            value={apiSecret}
            onChange={(e) => setApiSecret(e.target.value)}
            className="bg-base border border-border rounded-md px-2 py-1.5 text-sm text-slate-200"
          />
        </label>
        <label className="text-xs text-slate-400 flex flex-col gap-1 col-span-2">
          TOTP Secret Key (QR secret)
          <input
            type="password"
            value={totpSecret}
            onChange={(e) => setTotpSecret(e.target.value)}
            className="bg-base border border-border rounded-md px-2 py-1.5 text-sm text-slate-200"
          />
        </label>
      </div>

      <div className="flex items-center gap-3">
        <button
          onClick={save}
          disabled={status === "saving"}
          className="px-3 py-1.5 rounded-md bg-bot/20 text-bot text-xs font-medium hover:bg-bot/30 transition flex items-center gap-1.5"
        >
          {status === "saving" && <Loader2 size={13} className="animate-spin" />}
          Save Credentials
        </button>
        <button
          onClick={testConnection}
          className="px-3 py-1.5 rounded-md border border-border text-xs font-medium text-slate-300 hover:bg-white/5 transition"
        >
          Test Connection
        </button>
        <button
          onClick={doLogin}
          disabled={loggingIn}
          className="px-3 py-1.5 rounded-md bg-profit/20 text-profit text-xs font-medium hover:bg-profit/30 transition flex items-center gap-1.5"
        >
          {loggingIn ? <Loader2 size={13} className="animate-spin" /> : <LogIn size={13} />}
          Connect Live Data
        </button>
        {status === "saved" && <span className="text-xs text-profit">Saved</span>}
        {status === "error" && <span className="text-xs text-loss">Failed to save</span>}
      </div>

      {loginResult && (
        <div className={`flex items-start gap-1.5 text-xs ${loginResult.ok ? "text-profit" : "text-loss"}`}>
          {loginResult.ok ? <CheckCircle2 size={13} className="mt-0.5 shrink-0" /> : <XCircle size={13} className="mt-0.5 shrink-0" />}
          <span>{loginResult.message}</span>
        </div>
      )}

      {(broker === "groww" || broker === "groww_scan") && saved?.configured ? <AutoLoginRow onLoggedIn={() => refreshSaved(broker)} /> : null}

      {testResult && (
        <div className={`flex items-center gap-1.5 text-xs ${testOk ? "text-profit" : "text-loss"}`}>
          {testOk ? <CheckCircle2 size={13} /> : <XCircle size={13} />}
          {testResult}
        </div>
      )}
    </section>
  );
}
