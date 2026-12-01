"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { Map as MapIcon, Search } from "lucide-react";
import { Navbar } from "@/components/Navbar";
import { useTradingState } from "@/hooks/useTradingState";
import { MAIN_PAGES, MENU_GROUPS, type SitePage } from "@/lib/siteMap";

/** Every page of the app on one page, with what each is for and a link to each of its parts. Display only. */
export default function SiteMap() {
  const { connected, summary, summaryLoad, killSwitchActive, killSwitch, resetKillSwitch, feed, setFeed, bot } =
    useTradingState();
  const [find, setFind] = useState("");
  const groups = useMemo(() => {
    const all = [{ id: "main", label: "Every day", about: "The pages in the menu bar", pages: MAIN_PAGES }, ...MENU_GROUPS];
    const q = find.trim().toLowerCase();
    if (!q) return all;
    const hit = (p: SitePage) =>
      `${p.label} ${p.about} ${(p.parts ?? []).map((x) => `${x.label} ${x.about ?? ""}`).join(" ")}`.toLowerCase().includes(q);
    return all.map((g) => ({ ...g, pages: g.pages.filter(hit) })).filter((g) => g.pages.length);
  }, [find]);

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
      <main className="mx-auto max-w-7xl px-4 py-6">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="flex items-center gap-2 text-xl font-semibold text-slate-100">
              <MapIcon size={20} aria-hidden className="text-accentSky" /> All pages
            </h1>
            <p className="mt-1 text-sm text-slate-400">Every page of the app, what it is for, and a link to each part of it.</p>
          </div>
          <div className="relative w-full sm:w-72">
            <label htmlFor="site-map-find" className="sr-only">
              Find a page
            </label>
            <Search size={14} aria-hidden className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-500" />
            <input
              id="site-map-find"
              type="search"
              value={find}
              onChange={(e) => setFind(e.target.value)}
              placeholder="Find a page…"
              autoComplete="off"
              className="min-h-10 w-full rounded-md border border-border bg-surface py-1.5 pl-8 pr-3 text-sm text-slate-100 outline-none"
            />
          </div>
        </div>

        <p aria-live="polite" className="sr-only">
          {groups.reduce((n, g) => n + g.pages.length, 0)} pages shown
        </p>
        {groups.length === 0 ? (
          <p className="mt-8 rounded-card border border-border bg-surface p-6 text-sm text-slate-400">No page matches “{find}”.</p>
        ) : null}

        {groups.map((g) => (
          <section key={g.id} aria-labelledby={`map-${g.id}`} className="mt-8">
            <h2 id={`map-${g.id}`} className="text-sm font-semibold uppercase tracking-wide text-slate-400">
              {g.label} <span className="ml-1 font-normal normal-case tracking-normal text-slate-500">· {g.about}</span>
            </h2>
            <ul className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {g.pages.map((p) => {
                const Icon = p.icon;
                return (
                  <li key={p.href} className="flex flex-col rounded-card border border-border bg-surface p-4 shadow-card">
                    <Link href={p.href} prefetch={false} className="group flex items-start gap-3">
                      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-accentSky/10 text-accentSky">
                        <Icon size={18} aria-hidden />
                      </span>
                      <span className="min-w-0">
                        <span className="block text-base font-semibold text-slate-100 group-hover:underline">{p.label}</span>
                        <span className="mt-0.5 block text-sm leading-snug text-slate-400">{p.about}</span>
                      </span>
                    </Link>
                    {p.parts?.length ? (
                      <ul className="mt-3 flex flex-wrap gap-1.5 border-t border-border pt-3" aria-label={`Parts of ${p.label}`}>
                        {p.parts.map((x) => (
                          <li key={x.href}>
                            <a
                              href={x.href}
                              title={x.about}
                              className="inline-flex min-h-8 items-center rounded-full border border-border px-2.5 text-xs font-medium text-slate-300 hover:bg-white/[0.05] hover:text-slate-100"
                            >
                              {x.label}
                            </a>
                          </li>
                        ))}
                      </ul>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
      </main>
    </div>
  );
}
