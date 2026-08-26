/** Shared chart types for the GPUPlane console. */

/** One metric sample: [ts_ms, step|null, value|null]; null value = non-finite gap. */
export type MetricPoint = [number, number | null, number | null];

export interface ChartSeries {
  /** run / entity id — drives stable color via colorOf and legend toggle state */
  id: string;
  label: string;
  color: string;
  points: MetricPoint[];
}

/** X-axis coordinate mode. */
export type XMode = "step" | "relative" | "wall";
