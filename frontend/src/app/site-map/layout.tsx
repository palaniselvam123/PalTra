import type { Metadata } from "next";

// The browser tab names the page ("All pages · PalTra", from the root layout's title template).
export const metadata: Metadata = { title: "All pages" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
