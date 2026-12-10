import type { Metadata } from "next";

// The browser tab names the page ("Best stocks across backtests · PalTra", from the root layout's title template).
export const metadata: Metadata = { title: "Best stocks across backtests" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
