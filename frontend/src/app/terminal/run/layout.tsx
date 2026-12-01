import type { Metadata } from "next";

// The browser tab names the page (the run number is added once it loads).
export const metadata: Metadata = { title: { absolute: "Backtest run analysis · PalTra" } };

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
