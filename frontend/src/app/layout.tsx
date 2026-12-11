import type { Metadata, Viewport } from "next";
import "./globals.css";
import { ChatWidget } from "@/components/Chat/ChatWidget";
import { NotificationProvider } from "@/components/Notifications/NotificationProvider";
import { ServerAccent } from "@/components/ServerAccent";
import { ServerStatus } from "@/components/Layout/ServerStatus";
import { SkipLink } from "@/components/Layout/SkipLink";
import { TableResizer } from "@/components/Layout/TableResizer";
import { BacktestBusyHost } from "@/components/Layout/BacktestBusyHost";
import { TableColumns } from "@/components/Layout/TableColumns";

export const metadata: Metadata = {
  // Each route's layout names the page ("Scalp · PalTra"); the dashboard is plain "PalTra". The terminal's
  // Header and the stock chart page refine it in the browser (desk name, stock).
  title: { default: "PalTra", template: "%s · PalTra" },
  description: "NSE intraday trading desk — paper trading by default.",
};

/** Phones: the page is laid out at the device's width, may draw under a notch (the full-screen chart keeps its
 *  controls clear with env(safe-area-inset-*)), and the browser bar matches the theme. Zoom stays allowed. */
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: [
    { media: "(prefers-color-scheme: dark)", color: "#090C1E" },
    { media: "(prefers-color-scheme: light)", color: "#FFFFFF" },
  ],
};

/** Applies the stored theme before first paint.
 *
 *  Without this the page renders dark, React hydrates, and only then switches
 *  to light — a visible flash on every load for anyone using light mode. It is
 *  inline and synchronous on purpose: a deferred script would run too late to
 *  prevent that. Wrapped in try/catch because blocked localStorage must fall
 *  back to the default rather than break rendering. */
const themeScript = `
(function () {
  try {
    var t = localStorage.getItem('orb.theme');
    if (t !== 'light' && t !== 'dark') {
      t = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    }
    document.documentElement.setAttribute('data-theme', t);
    var s = localStorage.getItem('orb.server');
    if (s === 'backtest' || s === 'scanner') document.documentElement.setAttribute('data-server', s);
  } catch (e) {
    document.documentElement.setAttribute('data-theme', 'light');
  }
})();
`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" data-theme="light" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: themeScript }} />
      </head>
      <body className="bg-base text-slate-200 min-h-screen">
        <SkipLink />
        <ServerAccent />
        <TableResizer />
        <BacktestBusyHost />
        <TableColumns />
        <NotificationProvider>
          {children}
          <ChatWidget />
          <ServerStatus />
        </NotificationProvider>
      </body>
    </html>
  );
}
