/**
 * ChartPanel — the standard metric panel for the whole console.
 *
 * Features: custom crosshair tooltip (step + relative + wall time, per-series
 * smoothed & raw values), TensorBoard-style EMA smoothing (raw trace faded
 * underneath), drag-to-zoom with double-click / ⟲ reset, step | relative |
 * wall x-axis modes, and an HTML legend (click = toggle, ⌃/⌥/⌘-click =
 * isolate, hover = highlight). `compact` strips all chrome for sparklines.
 */

import { useMemo, useRef, useState, type ReactNode } from "react";
import type uPlot from "uplot";
import { RangeInput, SegmentedControl } from "../ui";
import type { ChartSeries, XMode } from "./chartTypes";
import {
  alignForUplot,
  computeEma,
  downsampleLttb,
  fmtClock,
  fmtDuration,
  fmtNum,
  fmtVal,
} from "./chartUtils";
import { UplotChart, type UplotHandle } from "./UplotChart";

const MAX_POINTS = 1500;

const X_MODES = [
  { value: "step", label: "step", title: "training step" },
  { value: "relative", label: "relative", title: "seconds since first point" },
  { value: "wall", label: "wall", title: "wall-clock time" },
] as const;

export interface ChartPanelProps {
  title?: ReactNode;
  series: ChartSeries[];
  height?: number;
  /** strip toolbar/legend/tooltip — used by dashboard sparklines */
  compact?: boolean;
  xMode?: XMode;
  onXModeChange?: (m: XMode) => void;
  smoothing?: number;
  onSmoothingChange?: (v: number) => void;
  defaultXMode?: XMode;
  defaultSmoothing?: number;
  className?: string;
}

export function ChartPanel({
  title,
  series,
  height = 260,
  compact = false,
  xMode: xModeProp,
  onXModeChange,
  smoothing: smoothingProp,
  onSmoothingChange,
  defaultXMode = "step",
  defaultSmoothing = 0,
  className = "",
}: ChartPanelProps) {
  const [xModeInner, setXModeInner] = useState<XMode>(defaultXMode);
  const [smoothInner, setSmoothInner] = useState(defaultSmoothing);
  const xMode = xModeProp ?? xModeInner;
  const smoothing = smoothingProp ?? smoothInner;
  const setXMode = (m: XMode) => (onXModeChange ? onXModeChange(m) : setXModeInner(m));
  const setSmoothing = (v: number) => (onSmoothingChange ? onSmoothingChange(v) : setSmoothInner(v));

  const chartRef = useRef<UplotHandle>(null);
  const plotRef = useRef<HTMLDivElement>(null);
  const [cursor, setCursor] = useState<{ idx: number; left: number; top: number } | null>(null);
  const [hidden, setHidden] = useState<Record<string, boolean>>({});

  const aligned = useMemo(() => {
    const ds = series.map((s) => ({
      ...s,
      points: s.points.length > MAX_POINTS ? downsampleLttb(s.points, MAX_POINTS) : s.points,
    }));
    return alignForUplot(ds, xMode);
  }, [series, xMode]);

  /**
   * Build uPlot data + series config. `aligned.data` is [xs, raw(series0),
   * raw(series1), …]; when smoothing is on, each run contributes TWO uPlot
   * series (smoothed main + faded raw), so cfg/mainIdx track the mapping.
   */
  const built = useMemo(() => {
    const xs = aligned.data[0] as number[];
    const yArrays: (number | null)[][] = [];
    const cfg: uPlot.Series[] = [];
    const mainIdx: number[] = [];
    const few = xs.length < 60;
    series.forEach((s, si) => {
      const rawArr = (aligned.data[1 + si] as (number | null)[]) ?? [];
      if (smoothing > 0) {
        mainIdx.push(cfg.length);
        yArrays.push(computeEma(rawArr, smoothing));
        cfg.push({ label: s.label, stroke: s.color, width: 2, spanGaps: true, points: { show: false } });
        yArrays.push(rawArr);
        cfg.push({
          label: `${s.label} (raw)`,
          stroke: s.color,
          alpha: 0.3,
          width: 1,
          spanGaps: true,
          points: { show: false },
        });
      } else {
        mainIdx.push(cfg.length);
        yArrays.push(rawArr);
        cfg.push({ label: s.label, stroke: s.color, width: 1.5, spanGaps: true, points: { show: few } });
      }
    });
    return { data: [xs, ...yArrays] as uPlot.AlignedData, cfg, mainIdx };
  }, [aligned, smoothing, series]);

  const hiddenFlags = useMemo(() => {
    const flags: boolean[] = [];
    series.forEach((s) => {
      const h = !!hidden[s.id];
      flags.push(h);
      if (smoothing > 0) flags.push(h); // raw twin shares visibility
    });
    return flags;
  }, [hidden, series, smoothing]);

  const toggle = (id: string, isolate: boolean) =>
    setHidden((prev) => {
      if (isolate) {
        const onlyThisVisible = series.every((s) => (s.id === id ? !prev[id] : prev[s.id]));
        if (onlyThisVisible && !prev[id]) {
          // already isolated → restore all
          return {};
        }
        return Object.fromEntries(series.map((s) => [s.id, s.id !== id]));
      }
      return { ...prev, [id]: !prev[id] };
    });

  const tooltip = cursor && cursor.idx != null ? renderTooltip() : null;

  function renderTooltip() {
    const idx = cursor!.idx;
    const { steps, tss, minTs } = aligned.meta;
    const ts = tss[idx];
    const rows = series
      .map((s, si) => {
        const mi = built.mainIdx[si];
        const smoothedV = built.data[1 + mi]?.[idx];
        const rawArr =
          smoothing > 0 ? (built.data[1 + mi + 1] as (number | null)[]) : null;
        const rawV = rawArr ? rawArr[idx] : smoothedV;
        if (hidden[s.id]) return null;
        return { s, smoothedV, rawV };
      })
      .filter(Boolean) as { s: ChartSeries; smoothedV: number | null; rawV: number | null }[];
    if (rows.length === 0) return null;

    const plotW = plotRef.current?.clientWidth ?? 800;
    const flip = cursor!.left > plotW * 0.55;
    return (
      <div
        className="pointer-events-none absolute z-10 min-w-44 max-w-72 rounded-md border border-(--color-border) bg-(--color-panel2) px-2.5 py-1.5 shadow-lg shadow-black/40"
        style={{
          left: flip ? undefined : cursor!.left + 14,
          right: flip ? plotW - cursor!.left + 14 : undefined,
          top: Math.max(4, Math.min(cursor!.top, (plotRef.current?.clientHeight ?? 300) - 40)),
          transform: "translateY(-50%)",
        }}
      >
        <div className="mono mb-1 border-b border-(--color-border-subtle) pb-1 text-xs text-(--color-dim)">
          {steps[idx] != null && <span>step {fmtNum(steps[idx]!)}</span>}
          {ts != null && (
            <span>
              {steps[idx] != null ? " · " : ""}
              +{fmtDuration((ts - minTs) / 1000)} · {fmtClock(ts)}
            </span>
          )}
        </div>
        {rows.map(({ s, smoothedV, rawV }) => (
          <div key={s.id} className="flex items-baseline gap-1.5 py-px">
            <span
              className="inline-block h-2 w-2 shrink-0 translate-y-px rounded-full"
              style={{ background: s.color }}
            />
            <span className="truncate text-xs text-(--color-dim)">{s.label}</span>
            <span className="mono ml-auto pl-2 text-xs font-semibold text-(--color-fg)">
              {fmtVal(smoothedV)}
            </span>
            {smoothing > 0 && rawV != null && rawV !== smoothedV && (
              <span className="mono text-[10px] text-(--color-tertiary)">({fmtVal(rawV)})</span>
            )}
          </div>
        ))}
      </div>
    );
  }

  const chart = (
    <div ref={plotRef} className="relative">
      <UplotChart
        ref={chartRef}
        data={built.data}
        series={built.cfg}
        xMode={xMode}
        height={height}
        hidden={hiddenFlags}
        onCursor={compact ? undefined : (idx, left, top) => {
          setCursor(idx == null ? null : { idx, left, top });
        }}
      />
      {!compact && tooltip}
    </div>
  );

  if (compact) return <div className={className}>{chart}</div>;

  return (
    <div className={`rounded-lg border border-(--color-border) bg-(--color-panel) ${className}`}>
      <div className="flex flex-wrap items-center gap-2 border-b border-(--color-border-subtle) px-3 py-1.5">
        {title && <h3 className="mono text-sm font-semibold text-(--color-fg)">{title}</h3>}
        <div className="ml-auto flex items-center gap-3">
          <SegmentedControl options={X_MODES} value={xMode} onChange={setXMode} />
          <span title="EMA smoothing (0 = raw)">
            <RangeInput value={smoothing} onChange={setSmoothing} min={0} max={0.95} step={0.01} />
          </span>
          <button
            type="button"
            title="reset zoom (or double-click the chart)"
            onClick={() => chartRef.current?.resetZoom()}
            className="rounded border border-(--color-border) px-1.5 py-0.5 text-xs text-(--color-dim) hover:text-(--color-fg) hover:bg-(--color-panel2)"
          >
            ⟲
          </button>
        </div>
      </div>
      <div className="px-2 pt-2">{chart}</div>
      {series.length > 0 && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 px-3 pb-2 pt-1">
          {series.map((s, si) => (
            <button
              key={s.id}
              type="button"
              onClick={(e) => toggle(s.id, e.ctrlKey || e.metaKey || e.altKey)}
              onMouseEnter={() => chartRef.current?.focus(built.mainIdx[si])}
              onMouseLeave={() => chartRef.current?.focus(null)}
              title="click: show/hide · ctrl-click: isolate"
              className={`flex items-center gap-1.5 rounded px-1 py-0.5 text-xs transition-opacity hover:bg-(--color-panel2) ${
                hidden[s.id] ? "opacity-40 line-through" : ""
              }`}
            >
              <span className="h-2 w-2 rounded-full" style={{ background: s.color }} />
              <span className="text-(--color-dim)">{s.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
