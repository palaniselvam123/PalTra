"use client";

/**
 * Keeps the readings above the chart from moving the chart while the mouse is on it (owner's report: the screen shook
 * when hovering). The bot's note for one candle can be one line and for the next seven, so the chart below was pushed
 * down, the mouse then sat on another candle, its shorter note pulled the chart back up, and so on. While `active`
 * (the mouse is on the chart) the box only grows, never shrinks; it lets go once the mouse leaves. Very long notes
 * scroll inside the box (at most `maxVh` of the screen) instead of pushing the chart far down. Display only.
 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

const useIsoLayout = typeof window === "undefined" ? useEffect : useLayoutEffect;

export function SteadyHeight({ active, children, maxVh = 40 }: { active: boolean; children: ReactNode; maxVh?: number }) {
  const inner = useRef<HTMLDivElement>(null);
  const [floor, setFloor] = useState(0);

  useIsoLayout(() => {
    if (!active) {
      setFloor(0);
      return;
    }
    const el = inner.current;
    if (!el) return;
    const grow = () => setFloor((f) => Math.max(f, Math.ceil(el.getBoundingClientRect().height)));
    grow();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(grow);
    ro.observe(el);
    return () => ro.disconnect();
  }, [active]);

  return (
    <div
      style={{ minHeight: active && floor && typeof window !== "undefined" ? Math.min(floor, (window.innerHeight * maxVh) / 100) : undefined, maxHeight: `${maxVh}vh` }}
      className="overflow-y-auto overscroll-contain"
    >
      <div ref={inner}>{children}</div>
    </div>
  );
}
