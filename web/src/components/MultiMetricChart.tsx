import { ChartPanel } from "./chart/ChartPanel";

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

/** Multi-run overlay — thin wrapper over ChartPanel (tooltip, smoothing, zoom, x-modes). */
export function MultiMetricChart({ series, height = 260 }: Props) {
  return (
    <ChartPanel
      series={series.map((s) => ({ id: s.label, label: s.label, color: s.color, points: s.points }))}
      height={height}
    />
  );
}
