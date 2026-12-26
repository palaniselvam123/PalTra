import {
  Activity,
  Bot,
  CandlestickChart,
  FileBarChart,
  Flame,
  Gauge,
  Globe,
  GraduationCap,
  Layers,
  LayoutDashboard,
  LineChart,
  Map as MapIcon,
  Newspaper,
  Radar,
  Settings,
  Sparkles,
  Zap,
  type LucideIcon,
} from "lucide-react";

/**
 * Every page of the app, in one place. The menu bar, the phone side menu and the
 * "All pages" page (/site-map) are all drawn from this list, so a page added here
 * shows in all three.
 */
export type SitePage = {
  href: string;
  label: string;
  icon: LucideIcon;
  /** One plain line: what the page is for. */
  about: string;
  /** Parts of the page that have their own link (tabs, sub-pages). */
  parts?: { href: string; label: string; about?: string }[];
};

export type SiteGroup = {
  id: string;
  label: string;
  about: string;
  pages: SitePage[];
};

/** The pages used every day (owner's order). They sit in the menu bar itself. */
export const MAIN_PAGES: SitePage[] = [
  {
    href: "/terminal",
    label: "SMA Terminal",
    icon: Activity,
    about: "The bots: start and stop them, the stocks they trade, the chart, today's trades and backtests.",
    parts: [
      { href: "/terminal/?desk=research", label: "Research desk", about: "A second practice bot that runs next to the live one." },
      { href: "/terminal/?desk=mcx", label: "MCX desk", about: "The same bot, strategies and chart on MCX commodity futures. Practice money only." },
      { href: "/terminal/charts", label: "All charts", about: "Many stocks' charts on one screen, as many as you pick." },
      { href: "/terminal/compare", label: "Compare backtests", about: "Up to 8 backtest runs side by side." },
      { href: "/terminal/best-stocks", label: "Best stocks across backtests", about: "The stocks that made money on every day and strategy." },
    ],
  },
  {
    href: "/scalp",
    label: "Scalp",
    icon: Gauge,
    about: "Scans that find stocks worth trading, and tests of an idea on past days. Nothing here places an order.",
    parts: [
      { href: "/scalp/#morning", label: "09:30 Morning" },
      { href: "/scalp/#carry", label: "Carry-over" },
      { href: "/scalp/#active", label: "Most active" },
      { href: "/scalp/#onesided", label: "One-sided" },
      { href: "/scalp/#trend", label: "Trend quality" },
      { href: "/scalp/#cross", label: "Cross scan" },
      { href: "/scalp/#turning", label: "Turning" },
      { href: "/scalp/#high52", label: "52-week high" },
      { href: "/scalp/#monitor", label: "Monitor" },
      { href: "/scalp/#second", label: "Second candle" },
      { href: "/scalp/#entrytime", label: "Entry time" },
      { href: "/scalp/#trendhold", label: "Trend hold" },
      { href: "/scalp/#backtest", label: "Backtest" },
      { href: "/scalp/#lab", label: "Strategy lab" },
      { href: "/scalp/#walkforward", label: "Walk-forward" },
      { href: "/scalp/#sideways", label: "Sideways test" },
      { href: "/scalp/#morningtest", label: "Morning test" },
      { href: "/scalp/#afterclose", label: "After the close" },
      { href: "/scalp/#history", label: "History" },
      { href: "/scalp/#alerts", label: "Alerts" },
    ],
  },
  {
    href: "/settings",
    label: "Settings",
    icon: Settings,
    about: "Each bot's strategy, the all-bots limits, alerts and news, and the broker keys.",
    parts: [
      { href: "/settings/#strategy", label: "Strategy" },
      { href: "/settings/#bots", label: "Bots" },
      { href: "/settings/#alerts", label: "Alerts & news" },
      { href: "/settings/#account", label: "Account" },
    ],
  },
  {
    href: "/news",
    label: "News",
    icon: Newspaper,
    about: "News and results for the stocks the bots trade, your watch lists and every F&O stock.",
    parts: [
      { href: "/news/?tab=quarterly", label: "Quarterly results" },
    ],
  },
  {
    href: "/",
    label: "Dashboard",
    icon: LayoutDashboard,
    about: "The bots' P&L minute by minute: when in the day it is best, to pick a time to close everything.",
  },
];

/** The rest, grouped. Each group is one menu in the bar. */
export const MENU_GROUPS: SiteGroup[] = [
  {
    id: "markets",
    label: "Markets",
    about: "Charts and market data",
    pages: [
      { href: "/chart", label: "Charts", icon: LineChart, about: "A price chart of any stock with indicators and candle patterns." },
      { href: "/movers", label: "Movers", icon: Zap, about: "Today's biggest gainers and losers." },
      { href: "/options", label: "Options", icon: Layers, about: "Option chain of an index or stock, with a practice book." },
      {
        href: "/mcx",
        label: "MCX",
        icon: Flame,
        about: "Auto-trades gold, silver, crude oil and other MCX futures. Practice money only.",
        parts: [
          { href: "/terminal/?desk=mcx", label: "MCX desk (SMA terminal)", about: "Commodities with the stock bots' strategies, chart, settings and blotter." },
          { href: "/mcx/scan", label: "MCX scanner", about: "Every commodity's trend, crosses and what a move costs for one lot." },
        ],
      },
      { href: "/us", label: "US", icon: Globe, about: "The SMA cross on US stocks. Practice money only." },
      { href: "/scanner", label: "Scanner", icon: Radar, about: "The ORB desk's stock scanner." },
    ],
  },
  {
    id: "orb",
    label: "ORB desk",
    about: "The opening-range bot and manual trades",
    pages: [
      { href: "/orb", label: "ORB desk", icon: Bot, about: "The opening-range-breakout bot, its chart and virtual account." },
      { href: "/trade", label: "Trade", icon: CandlestickChart, about: "Place a trade by hand. Practice orders unless you switch to Groww." },
      { href: "/reports", label: "Reports", icon: FileBarChart, about: "Every trade with its costs, holding time and exit reason." },
    ],
  },
  {
    id: "help",
    label: "Help",
    about: "Guides and what changed",
    pages: [
      { href: "/learn", label: "Learn", icon: GraduationCap, about: "The app's own guides, read inside the app." },
      { href: "/whats-new", label: "What's new", icon: Sparkles, about: "Every new feature, newest first, with a link to it." },
      { href: "/site-map", label: "All pages", icon: MapIcon, about: "Every page of the app on one page." },
    ],
  },
];

/** Every page, main ones first (the phone strip and older callers use this flat list). */
export const ALL_PAGES: SitePage[] = [...MAIN_PAGES, ...MENU_GROUPS.flatMap((g) => g.pages)];

/** The current page's link: "/" only on the dashboard, others also on their sub-pages. */
export function isActive(pathname: string | null, href: string): boolean {
  const path = (pathname ?? "/").replace(/\/+$/, "") || "/";
  if (href === "/") return path === "/";
  return path === href || path.startsWith(`${href}/`);
}
