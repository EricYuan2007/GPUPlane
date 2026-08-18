import { useEffect, useRef } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";

interface Props {
  /** series points [ts_ms, step|null, value|null]; null value = non-finite gap; x-axis uses step when present */
  points: [number, number | null, number | null][];
  height?: number;
  color?: string;
  label?: string;
}

const AX = {
  stroke: "#7d8a9e",
  grid: { stroke: "#1c2432", width: 1 },
  ticks: { stroke: "#232b3a" },
  font: "11px ui-monospace, monospace",
};

/** Single-metric uPlot line chart; updates via setData on point changes. */
export function MetricChart({ points, height = 220, color = "#4cc38a", label }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const chart = useRef<uPlot | null>(null);

  useEffect(() => {
    if (!root.current) return;
    const xs = points.map((p, i) => p[1] ?? i);
    const ys = points.map((p) => p[2]);
    const opts: uPlot.Options = {
      width: root.current.clientWidth,
      height,
      legend: { show: false },
      cursor: { show: true },
      scales: { x: { time: false } },
      axes: [
        { ...AX, values: (_u, splits) => splits.map((v) => (Number.isInteger(v) ? String(v) : v.toFixed(1))) },
        { ...AX, size: 56 },
      ],
      series: [
        { label: "step" },
        { label: label ?? "value", stroke: color, width: 1.5, points: { show: points.length < 60 } },
      ],
    };
    chart.current = new uPlot(opts, [xs, ys], root.current);
    const ro = new ResizeObserver(() => {
      if (root.current && chart.current) {
        chart.current.setSize({ width: root.current.clientWidth, height });
      }
    });
    ro.observe(root.current);
    return () => {
      ro.disconnect();
      chart.current?.destroy();
      chart.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    chart.current?.setData([points.map((p, i) => p[1] ?? i), points.map((p) => p[2])]);
  }, [points]);

  return <div ref={root} className="w-full" />;
}
