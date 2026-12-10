import type { Metadata } from "next";

// The browser tab names the page ("ORB desk · PalTra", from the root layout's title template).
export const metadata: Metadata = { title: "ORB desk" };

export default function Layout({ children }: { children: React.ReactNode }) {
  return children;
}
