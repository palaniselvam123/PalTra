import type { Metadata } from "next";

// The browser tab names the page ("MCX scanner · PalTra", from the root layout's title template).
export const metadata: Metadata = { title: "MCX scanner" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
