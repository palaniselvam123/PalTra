"use client";

import {
  ColorType,
  createChart,
  LineStyle,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import type { McxChart as Chart } from "@/lib/api";

type Api = {
  chart: IChartApi;
  candles: ISeriesApi<"Candlestick">;
  fast: ISeriesApi<"Line">;
  slow: ISeriesApi<"Line">;
  trend: ISeriesApi<"Line">;
  vwap: ISeriesApi<"Line">;
  st: ISeriesApi<"Line">;
};

const inr = (v: number) => v.toLocaleString("en-IN", { maximumFractionDigits: v >= 1000 ? 0 : 2 });

/** The MCX desk's candles with its lines (fast / slow average, trend EMA, VWAP, Supertrend), its practice trades and
 *  the open trade's entry, stop and target. Times arrive as India wall clock. */
export function McxChart({ chart, show }: { chart: Chart | null; show: { trend: boolean; vwap: boolean; st: boolean } }) {
  const root = useRef<HTMLDivElement>(null);
  const api = useRef<Api | null>(null);
  const lines = useRef<IPriceLine[]>([]);
  const fitted = useRef<string | null>(null);

  useEffect(() => {
    if (!root.current) return;
    const instance = createChart(root.current, {
      height: 380,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#94a3b8" },
      grid: { vertLines: { color: "rgba(255,255,255,0.04)" }, horzLines: { color: "rgba(255,255,255,0.04)" } },
      timeScale: { timeVisible: true, secondsVisible: false, borderColor: "rgba(255,255,255,0.1)" },
      rightPriceScale: { borderColor: "rgba(255,255,255,0.1)" },
      autoSize: true,
    });
    const candles = instance.addCandlestickSeries({
      upColor: "#10B981",
      downColor: "#EF4444",
      borderVisible: false,
      wickUpColor: "#10B981",
      wickDownColor: "#EF4444",
    });
    const line = (color: string, style: LineStyle = LineStyle.Solid, width: 1 | 2 = 2) =>
      instance.addLineSeries({ color, lineWidth: width, lineStyle: style, priceLineVisible: false, lastValueVisible: false });
    api.current = {
      chart: instance,
      candles,
      fast: line("#38BDF8"),
      slow: line("#F59E0B"),
      trend: line("#A78BFA", LineStyle.Dashed, 1),
      vwap: line("#64748B", LineStyle.Dotted, 2),
      st: line("#22C55E", LineStyle.Solid, 1),
    };
    return () => {
      instance.remove();
      api.current = null;
      lines.current = [];
      fitted.current = null;
    };
  }, []);

  useEffect(() => {
    const a = api.current;
    if (!a) return;
    const rows = chart?.candles ?? [];
    const t = (v: number) => v as UTCTimestamp;
    a.candles.setData(rows.map((r) => ({ time: t(r.time), open: r.open, high: r.high, low: r.low, close: r.close })));
    const series = (key: "fast" | "slow" | "trend" | "vwap") =>
      rows.filter((r) => r[key] != null).map((r) => ({ time: t(r.time), value: r[key] as number }));
    a.fast.setData(series("fast"));
    a.slow.setData(series("slow"));
    a.trend.setData(show.trend ? series("trend") : []);
    a.vwap.setData(show.vwap ? series("vwap") : []);
    a.st.setData(
      show.st
        ? rows
            .filter((r) => r.st != null)
            .map((r) => ({ time: t(r.time), value: r.st as number, color: (r.st_dir ?? 0) > 0 ? "#22C55E" : "#EF4444" }))
        : []
    );
    const span = (chart?.candle_minutes ?? 1) * 60;
    const first = rows[0]?.time ?? 0;
    const markers: SeriesMarker<Time>[] = (chart?.markers ?? [])
      .filter((m) => m.time >= first)
      .map((m) => {
        const buy = (m.kind === "entry") === (m.side === "LONG");
        return {
          time: t(m.time - (m.time % span)),
          position: buy ? "belowBar" : "aboveBar",
          color: m.kind === "entry" ? (buy ? "#10B981" : "#EF4444") : "#64748B",
          shape: buy ? "arrowUp" : "arrowDown",
          text:
            m.kind === "entry"
              ? `${m.side === "LONG" ? "Buy" : "Sell"}${m.lots ? ` ${m.lots}` : ""} ${m.price != null ? inr(m.price) : ""}`
              : `${m.reason ?? "Exit"}${m.pnl != null ? ` ${m.pnl >= 0 ? "+" : "−"}₹${inr(Math.abs(m.pnl))}` : ""}`,
        } as SeriesMarker<Time>;
      })
      .sort((x, y) => (x.time as number) - (y.time as number));
    a.candles.setMarkers(markers);
    for (const l of lines.current) a.candles.removePriceLine(l);
    lines.current = [];
    const lv = chart?.levels;
    if (lv) {
      const add = (price: number | null, color: string, title: string, style = LineStyle.Dashed) => {
        if (price == null) return;
        lines.current.push(a.candles.createPriceLine({ price, color, lineWidth: 1, lineStyle: style, axisLabelVisible: true, title }));
      };
      add(lv.entry, "#94A3B8", "Entry", LineStyle.Dotted);
      add(lv.stop, "#EF4444", "Stop");
      add(lv.target, "#10B981", "Target");
    }
    const key = `${chart?.symbol}-${chart?.candle_minutes}`;
    if (rows.length && fitted.current !== key) {
      a.chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, rows.length - 120), to: rows.length + 3 });
      fitted.current = key;
    }
  }, [chart, show.trend, show.vwap, show.st]);

  return <div ref={root} className="h-[380px] w-full" aria-label={chart ? `${chart.symbol} chart` : "Chart"} />;
}
