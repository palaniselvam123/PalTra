"use client";

/**
 * Keeps the readings above the chart from moving the chart (owner's report: the screen shook when hovering). The bot's
 * note for one candle can be one line and for the next seven, so the chart below was pushed down, the mouse then sat on
 * another candle (or on the text above the chart, which ends the hover), a shorter note pulled the chart back up, and so
 * on. The box only grows, never shrinks, for as long as the same stock and candle size are shown (`resetKey`); leaving
 * the chart does not shrink it either, since the mouse resting at the chart's top edge would start the loop again. Very
 * long notes scroll inside the box (at most `maxVh` of the screen) instead of pushing the chart far down. Display only.
 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

const useIsoLayout = typeof window === "undefined" ? useEffect : useLayoutEffect;

export function SteadyHeight({ resetKey, children, maxVh = 40 }: { resetKey: string; children: ReactNode; maxVh?: number }) {
  const inner = useRef<HTMLDivElement>(null);
  const [floor, setFloor] = useState(0);

  useIsoLayout(() => {
    setFloor(0);
    const el = inner.current;
    if (!el) return;
    const grow = () => setFloor((f) => Math.max(f, Math.ceil(el.getBoundingClientRect().height)));
    grow();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(grow);
    ro.observe(el);
    return () => ro.disconnect();
  }, [resetKey]);

  const cap = typeof window !== "undefined" ? (window.innerHeight * maxVh) / 100 : undefined;
  return (
    <div
      style={{ minHeight: floor ? (cap ? Math.min(floor, cap) : floor) : undefined, maxHeight: `${maxVh}vh` }}
      className="overflow-y-auto overscroll-contain"
    >
      <div ref={inner}>{children}</div>
    </div>
  );
}
