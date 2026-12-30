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
  key_type?: "totp" | "approval" | null;
};

/** Groww has two kinds of API key; the values of one never work with the other's. */
const KINDS = {
  totp: {
    label: "TOTP key (recommended)",
    about: "The app logs in by itself every morning.",
    first: "TOTP token",
    second: "TOTP secret",
    firstHint: "The long text Groww shows as the token of your TOTP key.",
    secondHint: "The code of capital letters and digits shown next to it, not the 6-digit code that changes.",
  },
  approval: {
    label: "Approval key",
    about: "You approve it on Groww every day before the app can log in.",
    first: "API key",
    second: "API secret",
    firstHint: "The API key of an API key + secret pair.",
    secondHint: "The secret shown with that same API key.",
  },
} as const;
type Kind = keyof typeof KINDS;

const BROKERS = ["groww", "groww_scan", "zerodha", "angelone"] as const;

export function ApiKeyForm() {
  const [broker, setBroker] = useState<(typeof BROKERS)[number]>("groww");
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [totpSecret, setTotpSecret] = useState("");
  const [picked, setPicked] = useState<Kind | null>(null);
  const [sameKey, setSameKey] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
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

  const clearBoxes = () => {
    setApiKey("");
    setApiSecret("");
    setTotpSecret("");
    setSameKey(false);
  };

  useEffect(() => {
    // Values typed for one key must never be saved on the other one.
    clearBoxes();
    setPicked(null);
    setStatus("idle");
    setSaveError(null);
    setLoginResult(null);
    setTestResult(null);
    setSaved(null);
    refreshSaved(broker);
  }, [broker]);

  const isGroww = broker === "groww" || broker === "groww_scan";
  const savedKind = saved?.configured && saved.broker === broker ? saved.key_type ?? null : null;
  const kind: Kind = picked ?? savedKind ?? "totp";
  const words = KINDS[kind];
  const second = kind === "totp" ? totpSecret : apiSecret;
  const setSecond = kind === "totp" ? setTotpSecret : setApiSecret;
  const typed = { first: !!apiKey.trim(), second: !!second.trim() };
  const half = isGroww && typed.first !== typed.second;
  const missing = typed.first ? words.second : words.first;
  // Half a pair is only safe on top of a saved key of the same kind, and only when the person says it belongs to it.
  const canKeep = half && savedKind === kind;
  const canSave = !isGroww || (typed.first && typed.second) || (canKeep && sameKey);

  const save = async () => {
    setStatus("saving");
    setSaveError(null);
    setLoginResult(null);
    setTestResult(null);
    try {
      await api.saveCredentials(
        isGroww
          ? { broker, api_key: apiKey, api_secret: kind === "approval" ? apiSecret : "", totp_secret: kind === "totp" ? totpSecret : "", key_type: kind }
          : { broker, api_key: apiKey, api_secret: apiSecret, totp_secret: totpSecret },
      );
      setStatus("saved");
      clearBoxes();
      setPicked(null);
      await refreshSaved(broker);
    } catch (e: any) {
      setStatus("error");
      setSaveError(e?.message ?? null);
    }
  };

  const testConnection = async () => {
    setTestResult(null);
    setTestOk(null);
    try {
      await api.testTotp(broker);
      setTestOk(true);
      setTestResult("The saved TOTP secret can make a code. This does not ask Groww: only Connect Live Data checks the key.");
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
      const now = await api.getCredentialStatus(broker).catch(() => null);
      setLoginResult({
        ok: false,
        message: `${e.message ?? "Login failed"}${now?.token_valid ? " Today's earlier login is still in use." : ""}`,
      });
    } finally {
      setLoggingIn(false);
    }
  };

  return (
    <section id="broker-keys" aria-labelledby="broker-keys-title" className="terminal-dark scroll-mt-24 rounded-xl border border-white/10 bg-[#1E222D] p-4 sm:p-5 space-y-4">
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
        summary="Your Groww key and its secret. They let the app read live prices and your balance; orders stay on the practice book until you switch a bot to LIVE yourself. Saved encrypted and never shown again."
        help={
          <>
            On Groww&apos;s API keys page make a TOTP key and copy the token and the secret it shows. Both must come from the same
            key. Press Save, then Connect Live Data once (too many tries make Groww refuse logins for a while): the status chip turns green when the session works. Without keys the desk runs on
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
            fields below stay blank on purpose — a saved key is never sent back to the browser.{" "}
            {isGroww
              ? "To change the key, fill in both boxes from the same Groww key."
              : "Fill in only the ones you want to replace: a box left empty keeps what is saved."}
          </div>
          {savedKind && (
            <div>
              Saved now: <span className="text-slate-200">{savedKind === "totp" ? "a TOTP key" : "an approval key"}</span>
            </div>
          )}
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
        {isGroww ? (
          <>
            <fieldset id="groww-key-kind" className="col-span-2 space-y-1.5">
              <legend className="text-xs text-slate-400 inline-flex items-center gap-1 mb-1">
                Which kind of Groww key is it? <NewTag id="set-key-kind" />
              </legend>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {(Object.keys(KINDS) as Kind[]).map((k) => (
                  <label
                    key={k}
                    className={`flex items-start gap-2 rounded-md border px-3 py-2 text-xs cursor-pointer ${kind === k ? "border-sky-500 bg-sky-500/10" : "border-border"}`}
                  >
                    <input
                      type="radio"
                      name="groww-key-kind"
                      checked={kind === k}
                      onChange={() => {
                        clearBoxes();
                        setPicked(k);
                        setStatus("idle");
                        setSaveError(null);
                      }}
                      className="mt-0.5 accent-[#26A69A]"
                    />
                    <span>
                      <span className="block text-slate-200 font-medium">{KINDS[k].label}</span>
                      <span className="block text-slate-400">{KINDS[k].about}</span>
                      <span className="block text-slate-400">
                        Needs: {KINDS[k].first} + {KINDS[k].second}
                      </span>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
            {(
              [
                { id: "groww-key-first", label: words.first, hint: words.firstHint, value: apiKey, set: setApiKey },
                { id: "groww-key-second", label: words.second, hint: words.secondHint, value: second, set: setSecond },
              ] as const
            ).map((box) => (
              <div key={box.id} className="text-xs text-slate-400 flex flex-col gap-1 col-span-2 sm:col-span-1">
                <label htmlFor={box.id}>{box.label}</label>
                <input
                  id={box.id}
                  type="password"
                  autoComplete="new-password"
                  aria-describedby={`${box.id}-hint`}
                  value={box.value}
                  onChange={(e) => {
                    box.set(e.target.value);
                    setSameKey(false);
                    setStatus("idle");
                    setSaveError(null);
                  }}
                  className="bg-base border border-border rounded-md px-2 py-1.5 text-sm text-slate-200"
                />
                <span id={`${box.id}-hint`} className="text-[11px]">
                  {box.hint}
                </span>
              </div>
            ))}
            {half && (
              <div role="status" className="col-span-2 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300 space-y-1.5">
                <p>
                  <strong>The {missing} box is empty.</strong> The {words.first} and the {words.second} must come from the same Groww
                  key, or Groww refuses the login. Paste both.
                </p>
                {canKeep && (
                  <label className="flex items-start gap-2 cursor-pointer">
                    <input type="checkbox" checked={sameKey} onChange={(e) => setSameKey(e.target.checked)} className="mt-0.5 accent-[#26A69A]" />
                    Keep the saved {missing}: I am sure it belongs to this same key.
                  </label>
                )}
              </div>
            )}
          </>
        ) : (
          <>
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
          </>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-3">
        <button
          onClick={save}
          disabled={status === "saving" || !canSave}
          className="px-3 py-1.5 rounded-md bg-bot/20 text-bot text-xs font-medium hover:bg-bot/30 transition flex items-center gap-1.5 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          {status === "saving" && <Loader2 size={13} className="animate-spin" />}
          Save Credentials
        </button>
        {(!isGroww || savedKind === "totp") && (
          <button
            onClick={testConnection}
            className="px-3 py-1.5 rounded-md border border-border text-xs font-medium text-slate-300 hover:bg-white/5 transition"
          >
            Check TOTP secret
          </button>
        )}
        <button
          onClick={doLogin}
          disabled={loggingIn}
          className="px-3 py-1.5 rounded-md bg-profit/20 text-profit text-xs font-medium hover:bg-profit/30 transition flex items-center gap-1.5"
        >
          {loggingIn ? <Loader2 size={13} className="animate-spin" /> : <LogIn size={13} />}
          Connect Live Data
        </button>
        {status === "saved" && <span className="text-xs text-profit">{isGroww ? "Saved. Now press Connect Live Data once: only that checks the key with Groww." : "Saved"}</span>}
        {status === "error" && <span className="text-xs text-loss">{saveError || "Failed to save"}</span>}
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
