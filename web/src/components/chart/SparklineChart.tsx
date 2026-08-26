/** Compact live sparkline (dashboard cards) — ChartPanel without chrome. */

import { ChartPanel } from "./ChartPanel";
import type { ChartSeries } from "./chartTypes";

export function SparklineChart({ series, height = 60, className = "" }: {
  series: ChartSeries[];
  height?: number;
  className?: string;
}) {
  return (
    <ChartPanel
      compact
      series={series}
      height={height}
      defaultSmoothing={0.6}
      className={className}
    />
  );
}
