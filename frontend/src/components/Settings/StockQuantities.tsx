"use client";

import { useEffect, useMemo, useState } from "react";
import { X } from "lucide-react";
import { NewTag } from "@/components/ui/NewTag";
import { api } from "@/lib/api";
import { currentDesk, currentSettingsBook, smaApi, type SmaConfig } from "@/lib/smaApi";

const box = "min-h-9 rounded-md border border-slate-700 bg-surface2 px-2 text-sm text-slate-100";
const QTY_MAX = 100_000;
const whole = (text: string) => (/^\d+$/.test(text.trim()) ? Number(text.trim()) : NaN);
const rupees = (v: number) =>
  v >= 1e7 ? `₹${(v / 1e7).toFixed(2)} crore` : v >= 1e5 ? `₹${(v / 1e5).toFixed(2)} lakh` : `₹${Math.round(v).toLocaleString("en-IN")}`;

/** "BOSCHLTD 500, MRF 2" (commas or new lines between stocks): the pairs, and the parts that are not one. */
export function readPairs(text: string): { pairs: [string, number][]; bad: string[] } {
  const pairs: [string, number][] = [];
  const bad: string[] = [];
  for (const part of text.toUpperCase().split(/[\n;,]+/).map((p) => p.trim()).filter(Boolean)) {
    const m = part.match(/^(\S+?)(?:\s*[:=]\s*|\s+)(\d+)$/);
    if (m && Number(m[2]) >= 1 && Number(m[2]) <= QTY_MAX) pairs.push([m[1], Number(m[2])]);
    else bad.push(part);
  }
  return { pairs, bad };
}

/** Each stock's own quantity as one list (backend stock_qty.py). Saves by itself, apart from the form's Save. */
export function StockQuantities({ config, qty, onSaved }: { config: SmaConfig | null; qty: number; onSaved: () => void }) {
  const mcx = currentDesk() === "mcx";
  const unit = mcx ? "lots" : "shares";
  const saved = useMemo(() => {
    const out: Record<string, number> = {};
    for (const [name, own] of Object.entries(config?.stock_settings ?? {})) if (own?.qty != null) out[name] = Number(own.qty);
    return out;
  }, [config]);
  const armed = useMemo(() => (config?.trade_symbols ?? []).map((s) => s.toUpperCase()), [config]);
  const typed = new Set(config?.qty_list ?? []);
  // Edits not saved yet: text in a stock's box ("" = the bot's quantity).
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [name, setName] = useState("");
  const [amount, setAmount] = useState("");
  const [hits, setHits] = useState<{ symbol: string; name: string }[]>([]);
  const [prices, setPrices] = useState<Record<string, number>>({});
  const [msg, setMsg] = useState<{ text: string; ok: boolean } | null>(null);
  const [busy, setBusy] = useState(false);

  const rows = Array.from(new Set([...Object.keys(saved), ...Object.keys(edits)])).sort();
  const textOf = (s: string) => edits[s] ?? (saved[s] != null ? String(saved[s]) : "");
  const changes: Record<string, number | null> = {};
  const wrong: string[] = [];
  for (const [s, text] of Object.entries(edits)) {
    const n = text.trim() === "" ? null : whole(text);
    if (n !== null && !(n >= 1 && n <= QTY_MAX)) wrong.push(s);
    else if (n !== (saved[s] ?? null)) changes[s] = n;
  }
  const changed = Object.keys(changes).length;

  const list = rows.join(",");
  useEffect(() => {
    if (mcx || !list) return;
    let on = true;
    const id = setTimeout(() => {
      const names = list.split(",");
      const parts = Array.from({ length: Math.ceil(names.length / 50) }, (_, i) => names.slice(i * 50, i * 50 + 50));
      Promise.all(parts.map((p) => smaApi.walletSize(p)))
        .then((all) => on && setPrices(Object.fromEntries(all.flatMap((a) => a.rows).filter((r) => r.price).map((r) => [r.symbol, Number(r.price)]))))
        .catch(() => undefined); // no price = no rupee figure
    }, 400);
    return () => {
      on = false;
      clearTimeout(id);
    };
  }, [list, mcx]);

  const query = name.trim();
  const pasted = /[\n;,]/.test(query) || /\s\d+$/.test(query);
  useEffect(() => {
    if (mcx || pasted || query.length < 2) {
      setHits([]);
      return;
    }
    let on = true;
    const id = setTimeout(() => {
      api.searchInstruments(query, 6).then((r) => on && setHits(r)).catch(() => on && setHits([]));
    }, 250);
    return () => {
      on = false;
      clearTimeout(id);
    };
  }, [query, pasted, mcx]);

  /** The exact NSE name, or null; a lookup that fails leaves the check to the server's Save. */
  const exact = async (symbol: string): Promise<boolean> => {
    if (mcx) return true;
    try {
      return (await api.searchInstruments(symbol, 15)).some((h) => h.symbol.toUpperCase() === symbol);
    } catch {
      return true;
    }
  };

  const add = async () => {
    setMsg(null);
    const { pairs, bad } = pasted ? readPairs(query) : readPairs(`${query} ${amount.trim()}`);
    if (!query) return setMsg({ ok: false, text: "Type a stock name first." });
    if (bad.length)
      return setMsg({
        ok: false,
        text: pasted
          ? `Could not read: ${bad.slice(0, 5).join(", ")}. Write each stock with its quantity, like BOSCHLTD 500, MRF 2.`
          : `Type a quantity from 1 to ${QTY_MAX.toLocaleString("en-IN")} for ${query.toUpperCase()}, digits only.`,
      });
    setBusy(true);
    const found = await Promise.all(pairs.map(async ([s]) => exact(s)));
    setBusy(false);
    const unknown = pairs.filter((_, i) => !found[i]).map(([s]) => s);
    if (unknown.length)
      return setMsg({ ok: false, text: `Not an NSE stock name: ${unknown.slice(0, 5).join(", ")}. Type the name and pick it from the suggestions.` });
    setEdits((cur) => ({ ...cur, ...Object.fromEntries(pairs.map(([s, n]) => [s, String(n)])) }));
    setName("");
    setAmount("");
    setHits([]);
  };

  const save = async () => {
    const live = (config?.trading_mode ?? "PAPER").toUpperCase() === "LIVE" && currentSettingsBook() === "live";
    const lines = Object.entries(changes).map(([s, n]) => `${s}: ${n == null ? `the bot's quantity (${qty})` : `${n} ${unit}`}`);
    if (
      live &&
      !window.confirm(
        `This bot is LIVE (real money). Its next orders will use:\n\n${lines.slice(0, 20).join("\n")}${lines.length > 20 ? `\nand ${lines.length - 20} more` : ""}\n\nSave?`
      )
    )
      return;
    setBusy(true);
    setMsg(null);
    try {
      await smaApi.saveStockQuantities(changes, live);
      setEdits({});
      setMsg({ ok: true, text: `Saved ${changed} stock${changed === 1 ? "" : "s"}. New trades use these quantities.` });
      onSaved();
    } catch (e: unknown) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : "Not saved" });
    } finally {
      setBusy(false);
    }
  };

  const missing = armed.filter((s) => !rows.includes(s));
  const drop = (s: string) =>
    setEdits((cur) => {
      if (saved[s] != null) return { ...cur, [s]: "" };
      const { [s]: _gone, ...rest } = cur;
      return rest;
    });

  return (
    <div id="sma-stock-qty" className="mt-3 rounded-lg border border-white/10 p-3 text-sm text-slate-300">
      <p className="font-medium text-slate-200">
        Own quantity for some stocks <NewTag id="set-stock-qty" />
      </p>
      <p className="mt-1 text-xs text-slate-400">
        Stocks in this list use the quantity you type here. Every other stock uses the bot&apos;s quantity ({qty.toLocaleString("en-IN")} {unit}).
      </p>

      <div className="mt-2 flex flex-wrap items-end gap-2">
        <label className="relative min-w-0 flex-1 basis-40 text-xs text-slate-400">
          {mcx ? "Commodity" : "Stock"}
          <input
            value={name}
            onChange={(e) => setName(e.target.value.toUpperCase())}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void add();
              }
            }}
            placeholder={mcx ? "GOLDM" : "BOSCHLTD, or paste: BOSCHLTD 500, MRF 2"}
            autoComplete="off"
            className={`${box} mt-1 w-full`}
          />
        </label>
        {!pasted ? (
          <label className="w-24 text-xs text-slate-400">
            Quantity
            <input
              inputMode="numeric"
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  void add();
                }
              }}
              className={`${box} mt-1 w-full`}
            />
          </label>
        ) : null}
        <button type="button" onClick={() => void add()} disabled={busy} className="min-h-9 rounded-md border border-sky-500/40 px-3 text-sm font-semibold text-sky-300 hover:bg-sky-500/10 disabled:opacity-60">
          Add
        </button>
      </div>
      {hits.length && !hits.some((h) => h.symbol === query) ? (
        <div className="mt-1 flex flex-wrap gap-1" aria-label="Matching stocks">
          {hits.map((h) => (
            <button
              key={h.symbol}
              type="button"
              title={h.name}
              onClick={() => {
                setName(h.symbol);
                setHits([]);
              }}
              className="min-h-8 rounded-md border border-white/15 px-2 text-xs text-slate-200 hover:bg-white/5"
            >
              {h.symbol}
            </button>
          ))}
        </div>
      ) : null}

      {rows.length ? (
        <table data-no-resize className="mt-3 w-full text-left text-sm">
          <thead className="text-xs text-slate-400">
            <tr>
              <th className="py-1 pr-2 font-normal">Stock</th>
              <th className="py-1 pr-2 font-normal">Quantity</th>
              {!mcx ? <th className="py-1 pr-2 text-right font-normal">One trade</th> : null}
              <th className="py-1 font-normal">
                <span className="sr-only">Remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((s) => {
              const text = textOf(s);
              const n = text.trim() === "" ? qty : whole(text);
              const off = text.trim() === "";
              return (
                <tr key={s} className="border-t border-white/5">
                  <td className="py-1 pr-2">
                    <span className="font-medium text-slate-100">{s}</span>
                    <span className="block text-[11px] text-slate-400">
                      {[
                        armed.includes(s) ? "armed" : "not armed",
                        s in changes ? "not saved yet" : saved[s] != null && !typed.has(s) ? "set when armed or in the stock's settings" : null,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  </td>
                  <td className="py-1 pr-2">
                    <input
                      aria-label={`Quantity for ${s}`}
                      aria-invalid={wrong.includes(s)}
                      inputMode="numeric"
                      value={text}
                      placeholder={`${qty}`}
                      onChange={(e) => setEdits((cur) => ({ ...cur, [s]: e.target.value }))}
                      className={`${box} w-20 sm:w-24 ${wrong.includes(s) ? "border-rose-500" : ""}`}
                    />
                  </td>
                  {!mcx ? (
                    <td className="py-1 pr-2 text-right text-xs text-slate-300">
                      {prices[s] && Number.isFinite(n) ? rupees(prices[s] * n) : "—"}
                      {off ? <span className="block text-[11px] text-slate-400">the bot&apos;s quantity</span> : null}
                    </td>
                  ) : null}
                  <td className="py-1 text-right">
                    {off && saved[s] != null ? (
                      <button
                        type="button"
                        onClick={() =>
                          setEdits((cur) => {
                            const { [s]: _gone, ...rest } = cur;
                            return rest;
                          })
                        }
                        aria-label={`Undo ${s}`}
                        className="min-h-8 text-xs text-sky-300 hover:underline sm:px-2"
                      >
                        Undo
                      </button>
                    ) : (
                      <button type="button" onClick={() => drop(s)} aria-label={`Remove ${s}`} className="inline-flex min-h-8 min-w-8 items-center justify-center text-xs text-slate-300 hover:underline sm:px-2">
                        <X size={14} aria-hidden className="sm:hidden" />
                        <span className="hidden sm:inline">Remove</span>
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      ) : (
        <p className="mt-2 text-xs text-slate-400">No stock has its own quantity yet.</p>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void save()}
          disabled={busy || !changed || wrong.length > 0}
          className="min-h-9 rounded-md bg-accentSky px-4 text-sm font-semibold text-on-accent disabled:opacity-60"
        >
          {busy ? "Working…" : "Save quantities"}
        </button>
        {missing.length ? (
          <button
            type="button"
            onClick={() => setEdits((cur) => ({ ...cur, ...Object.fromEntries(missing.map((s) => [s, ""])) }))}
            className="min-h-9 rounded-md border border-white/15 px-3 text-sm text-slate-300 hover:bg-white/5"
          >
            Show the {missing.length} other armed {missing.length === 1 ? "stock" : "stocks"}
          </button>
        ) : null}
        {changed ? <span className="text-xs text-amber-300">{changed} not saved yet</span> : null}
      </div>
      {wrong.length ? (
        <p className="mt-2 text-xs text-rose-300">
          {wrong.join(", ")}: type a whole number from 1 to {QTY_MAX.toLocaleString("en-IN")}, digits only.
        </p>
      ) : null}
      {msg ? (
        <p role="status" className={`mt-2 text-xs ${msg.ok ? "text-emerald-300" : "text-rose-300"}`}>
          {msg.text}
        </p>
      ) : null}
      <p className="mt-2 text-xs text-slate-400">
        Used for new trades only. Typing another quantity when you arm a stock (Arm, or Arm ticked on the Scalp page) replaces the one here.
      </p>
    </div>
  );
}
