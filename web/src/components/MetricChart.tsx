import { ChartPanel } from "./chart/ChartPanel";

interface Props {
  /** series points [ts_ms, step|null, value|null]; null value = non-finite gap; x-axis uses step when present */
  points: [number, number | null, number | null][];
  height?: number;
  color?: string;
  label?: string;
}

/** Single-metric chart — thin wrapper over ChartPanel (tooltip, smoothing, zoom, x-modes). */
export function MetricChart({ points, height = 220, color = "#4cc38a", label }: Props) {
  return (
    <ChartPanel
      series={[{ id: label ?? "value", label: label ?? "value", color, points }]}
      height={height}
    />
  );
}
