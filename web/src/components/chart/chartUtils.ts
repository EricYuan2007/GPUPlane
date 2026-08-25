/** Chart math: EMA smoothing, LTTB downsampling, uPlot alignment, tick formatting. */

import type uPlot from "uplot";
import type { ChartSeries, MetricPoint, XMode } from "./chartTypes";

/**
 * Debiased exponential moving average (TensorBoard semantics):
 * `s_t = w·s_{t-1} + (1-w)·x_t`, divided by `1 - w^t` so early points aren't
 * dragged toward zero. `weight` 0 → raw, 0.99 → very smooth. Null gaps reset
 * the accumulator so a resumed run doesn't blend across the gap.
 */
export function computeEma(values: (number | null)[], weight: number): (number | null)[] {
  if (weight <= 0) return values.slice();
  const out: (number | null)[] = new Array(values.length);
  let s = 0;
  let debias = 0;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (v == null || !Number.isFinite(v)) {
      out[i] = null;
      s = 0;
      debias = 0;
      continue;
    }
    s = weight * s + (1 - weight) * v;
    debias = weight * debias + (1 - weight);
    out[i] = s / debias;
  }
  return out;
}

/**
 * Largest-Triangle-Three-Buckets downsampling over valid (non-null) points.
 * Preserves first/last and visual extrema far better than naive decimation.
 */
export function downsampleLttb(points: MetricPoint[], threshold: number): MetricPoint[] {
  const valid = points.filter((p) => p[2] != null && Number.isFinite(p[2]));
  const n = valid.length;
  if (threshold >= n || threshold < 3) return points;

  const sampled: MetricPoint[] = [];
  const bucketSize = (n - 2) / (threshold - 2);
  let a = 0; // index of the previously selected point
  sampled.push(valid[a]);

  for (let i = 0; i < threshold - 2; i++) {
    // average of the next bucket = point C of the triangle
    const avgStart = Math.floor((i + 1) * bucketSize) + 1;
    const avgEnd = Math.min(Math.floor((i + 2) * bucketSize) + 1, n);
    let avgX = 0;
    let avgY = 0;
    const avgLen = avgEnd - avgStart || 1;
    for (let j = avgStart; j < avgEnd; j++) {
      avgX += valid[j][1] ?? j;
      avgY += valid[j][2]!;
    }
    avgX /= avgLen;
    avgY /= avgLen;

    // pick the point in the current bucket forming the largest triangle with A and C
    const rangeStart = Math.floor(i * bucketSize) + 1;
    const rangeEnd = Math.floor((i + 1) * bucketSize) + 1;
    const ax = valid[a][1] ?? a;
    const ay = valid[a][2]!;
    let maxArea = -1;
    let nextA = rangeStart;
    for (let j = rangeStart; j < rangeEnd && j < n; j++) {
      const x = valid[j][1] ?? j;
      const y = valid[j][2]!;
      const area = Math.abs((ax - avgX) * (y - ay) - (ax - x) * (avgY - ay));
      if (area > maxArea) {
        maxArea = area;
        nextA = j;
      }
    }
    a = nextA;
    sampled.push(valid[a]);
  }
  sampled.push(valid[n - 1]);
  return sampled;
}

/** Parallel metadata for the tooltip: for each aligned x index, a representative step and ts. */
export interface AlignedMeta {
  /** step per aligned x index (first non-null contributor) */
  steps: (number | null)[];
  /** ts_ms per aligned x index (first non-null contributor) */
  tss: (number | null)[];
  /** earliest ts across all series (relative-time zero) */
  minTs: number;
}

function xKey(p: MetricPoint, i: number, xMode: XMode, useSteps: boolean, minTs: number): number {
  switch (xMode) {
    case "step":
      return useSteps ? p[1]! : p[1] ?? i;
    case "relative":
      return (p[0] - minTs) / 1000;
    case "wall":
      return p[0] / 1000;
  }
}

/**
 * Align all series on the union of x values for the given mode.
 * "step" uses steps when EVERY point of every series has one, else per-series
 * point index. "relative"/"wall" derive x from timestamps (seconds).
 */
export function alignForUplot(
  series: ChartSeries[],
  xMode: XMode,
): { data: uPlot.AlignedData; meta: AlignedMeta } {
  const minTs = series.reduce((m, s) => Math.min(m, s.points[0]?.[0] ?? Infinity), Infinity);
  const useSteps =
    xMode === "step" &&
    series.length > 0 &&
    series.every((s) => s.points.length > 0 && s.points.every((p) => p[1] != null));

  const xSet = new Set<number>();
  for (const s of series) {
    for (let i = 0; i < s.points.length; i++) xSet.add(xKey(s.points[i], i, xMode, useSteps, minTs));
  }
  const xs = [...xSet].sort((a, b) => a - b);

  const steps: (number | null)[] = new Array(xs.length).fill(null);
  const tss: (number | null)[] = new Array(xs.length).fill(null);
  const ys = series.map((s) => {
    const byX = new Map<number, [number | null, number, number | null]>(); // x → [value, ts, step]
    for (let i = 0; i < s.points.length; i++) {
      const p = s.points[i];
      byX.set(xKey(p, i, xMode, useSteps, minTs), [p[2], p[0], p[1]]);
    }
    return xs.map((x, xi) => {
      const hit = byX.get(x);
      if (!hit) return null;
      if (steps[xi] == null) steps[xi] = hit[2];
      if (tss[xi] == null) tss[xi] = hit[1];
      return hit[0];
    });
  });

  return { data: [xs, ...ys] as uPlot.AlignedData, meta: { steps, tss, minTs } };
}

/* ---------------------------------- ticks ---------------------------------- */

/** Compact number: 12.3K / 4.5M / 1.2B, small numbers keep 3–4 significant digits. */
export function fmtNum(v: number): string {
  if (!Number.isFinite(v)) return "—";
  const a = Math.abs(v);
  if (a >= 1e9) return trim((v / 1e9).toFixed(2)) + "B";
  if (a >= 1e6) return trim((v / 1e6).toFixed(2)) + "M";
  if (a >= 1e3) return trim((v / 1e3).toFixed(1)) + "K";
  if (Number.isInteger(v)) return String(v);
  if (a < 0.01 && a > 0) return v.toExponential(1);
  return trim(v.toPrecision(3));
}

/** Precise value for tooltips: 6 significant digits, exponential for tiny/huge. */
export function fmtVal(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  const a = Math.abs(v);
  if (a !== 0 && (a < 1e-4 || a >= 1e7)) return v.toExponential(3);
  return trim(v.toPrecision(6));
}

/** Seconds → "3s", "12:34", "1:02:03". */
export function fmtDuration(sec: number): string {
  if (!Number.isFinite(sec)) return "—";
  const sign = sec < 0 ? "-" : "";
  const s = Math.abs(Math.round(sec));
  if (s < 60) return `${sign}${s}s`;
  const m = Math.floor(s / 60);
  const rs = s % 60;
  if (m < 60) return `${sign}${m}:${String(rs).padStart(2, "0")}`;
  const h = Math.floor(m / 60);
  return `${sign}${h}:${String(m % 60).padStart(2, "0")}:${String(rs).padStart(2, "0")}`;
}

/** ts_ms → "HH:MM:SS". */
export function fmtClock(tsMs: number): string {
  const d = new Date(tsMs);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/** X tick formatter for the active mode (x is: step | relative seconds | wall epoch seconds). */
export function xTickFormatter(xMode: XMode): (u: uPlot, splits: number[]) => (string | null)[] {
  return (_u, splits) =>
    splits.map((v) => {
      if (v == null) return null;
      switch (xMode) {
        case "step":
          return fmtNum(v);
        case "relative":
          return fmtDuration(v);
        case "wall":
          return fmtClock(v * 1000);
      }
    });
}

function trim(s: string): string {
  return s.includes(".") ? s.replace(/\.?0+$/, "") : s;
}
