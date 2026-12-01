import type { Metadata } from "next";

// The browser tab names the page ("Compare backtests · PalTra", from the root layout's title template).
export const metadata: Metadata = { title: "Compare backtests" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
