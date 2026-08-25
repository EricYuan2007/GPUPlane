import { useEffect, useRef } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";

export interface OverlaySeries {
  label: string;
  color: string;
  /** points [ts_ms, step|null, value|null] */
  points: [number, number | null, number | null][];
}

interface Props {
  series: OverlaySeries[];
  height?: number;
}

const AX = {
  stroke: "#7d8a9e",
  grid: { stroke: "#1c2432", width: 1 },
  ticks: { stroke: "#232b3a" },
  font: "11px ui-monospace, monospace",
};

/** Multi-run overlay: aligns each series on the union of steps (null = no point). */
function align(series: OverlaySeries[]): [number[], ...((number | null)[])[]] {
  const useSteps = series.every((s) => s.points.every((p) => p[1] != null));
  const xValues = new Set<number>();
  for (const s of series) for (const p of s.points) xValues.add(useSteps ? p[1]! : p[0]);
  const xs = [...xValues].sort((a, b) => a - b);
  const ys = series.map((s) => {
    const byX = new Map(s.points.map((p) => [useSteps ? p[1]! : p[0], p[2]]));
    return xs.map((x) => byX.get(x) ?? null);
  });
  return [xs, ...ys];
}

export function MultiMetricChart({ series, height = 260 }: Props) {
  const root = useRef<HTMLDivElement>(null);
  const chart = useRef<uPlot | null>(null);
  const signature = series.map((s) => `${s.label}:${s.color}`).join("|");

  useEffect(() => {
    if (!root.current) return;
    const opts: uPlot.Options = {
      width: root.current.clientWidth,
      height,
      legend: { show: true, live: true },
      cursor: { show: true },
      scales: { x: { time: false } },
      axes: [
        { ...AX, values: (_u, splits) => splits.map((v) => (Number.isInteger(v) ? String(v) : v.toFixed(1))) },
        { ...AX, size: 56 },
      ],
      series: [
        { label: "step" },
        ...series.map((s): uPlot.Series => ({
          label: s.label, stroke: s.color, width: 1.5, points: { show: false }, spanGaps: true,
        })),
      ],
    };
    chart.current = new uPlot(opts, align(series) as uPlot.AlignedData, root.current);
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
  }, [height, signature]);

  useEffect(() => {
    chart.current?.setData(align(series) as uPlot.AlignedData);
  }, [series]);

  return <div ref={root} className="w-full" />;
}
