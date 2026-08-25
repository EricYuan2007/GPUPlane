/**
 * Low-level uPlot wrapper. Lifecycle contract (do NOT violate — rebuilding the
 * instance on every data push makes live charts flash):
 *
 *  - rebuild ONLY when the series signature (label/stroke/width/alpha) or xMode changes
 *  - pure data changes go through u.setData(data, /* keep zoom *\/ false)
 *  - visibility toggles go through u.setSeries(i, {show})
 */

import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";
import type { XMode } from "./chartTypes";
import { fmtNum, xTickFormatter } from "./chartUtils";

export interface UplotHandle {
  /** Reset x zoom to the full data domain. */
  resetZoom: () => void;
  /** Highlight one y-series (0-based among y-series); null clears. */
  focus: (idx: number | null) => void;
}

interface Props {
  data: uPlot.AlignedData;
  /** y-series config only; the x series is prepended internally */
  series: uPlot.Series[];
  xMode: XMode;
  height: number;
  /** per-y-series hidden flags; applied via setSeries, never rebuilds */
  hidden?: boolean[];
  /** cursor position callback: aligned-data index + px position inside the plot */
  onCursor?: (idx: number | null, left: number, top: number) => void;
}

const AX = {
  stroke: "#7d8a9e",
  grid: { stroke: "#1c2432", width: 1 },
  ticks: { stroke: "#232b3a" },
  font: "11px ui-monospace, monospace",
};

function signatureOf(series: uPlot.Series[]): string {
  return series.map((s) => `${s.label}:${s.stroke}:${s.width}:${s.alpha ?? 1}`).join("|");
}

export const UplotChart = forwardRef<UplotHandle, Props>(function UplotChart(
  { data, series, xMode, height, hidden, onCursor },
  ref,
) {
  const root = useRef<HTMLDivElement>(null);
  const chart = useRef<uPlot | null>(null);
  const signature = signatureOf(series);
  // keep latest in refs so the constructor closure never goes stale
  const latest = useRef({ data, onCursor });
  latest.current = { data, onCursor };
  /** true while the user has a drag-zoom active; live data keeps the view */
  const zoomed = useRef(false);

  useImperativeHandle(ref, () => ({
    resetZoom: () => {
      zoomed.current = false;
      const u = chart.current;
      if (u) u.setData(latest.current.data, true);
    },
    focus: (idx) => {
      const u = chart.current;
      if (!u) return;
      for (let i = 1; i < u.series.length; i++) {
        u.setSeries(i, { focus: idx == null ? false : i === idx + 1 });
      }
    },
  }), []);

  useEffect(() => {
    if (!root.current) return;
    const opts: uPlot.Options = {
      width: root.current.clientWidth,
      height,
      legend: { show: false },
      cursor: {
        show: true,
        drag: { x: true, y: false, setScale: true }, // drag = zoom; dblclick resets (built-in)
        focus: { prox: 30 },
      },
      scales: { x: { time: false } },
      axes: [
        { ...AX, values: xTickFormatter(xMode) },
        { ...AX, size: 56, values: (_u, splits) => splits.map((v) => (v == null ? null : fmtNum(v))) },
      ],
      series: [{ label: "x" }, ...series],
      hooks: {
        setCursor: [
          (u) => {
            const cb = latest.current.onCursor;
            if (cb) cb(u.cursor.idx ?? null, u.cursor.left ?? 0, u.cursor.top ?? 0);
          },
        ],
        // setSelect fires on a completed drag-zoom (not on dblclick reset)
        setSelect: [() => { zoomed.current = true; }],
      },
    };
    const u = new uPlot(opts, latest.current.data, root.current);
    chart.current = u;
    // uPlot's built-in dblclick handler resets the scale; mirror that in the flag
    // so live tails resume following after a dblclick reset
    const onDblClick = () => { zoomed.current = false; };
    u.over.addEventListener("dblclick", onDblClick);
    const ro = new ResizeObserver(() => {
      if (root.current && chart.current) {
        chart.current.setSize({ width: root.current.clientWidth, height });
      }
    });
    ro.observe(root.current);
    return () => {
      ro.disconnect();
      u.over.removeEventListener("dblclick", onDblClick);
      chart.current?.destroy();
      chart.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, xMode, height]);

  useEffect(() => {
    // live tails auto-follow (resetScales=true) until the user zooms; while
    // zoomed, data updates preserve the view (resetScales=false)
    chart.current?.setData(data, !zoomed.current);
  }, [data]);

  useEffect(() => {
    const u = chart.current;
    if (!u || !hidden) return;
    hidden.forEach((h, i) => u.setSeries(i + 1, { show: !h }));
  }, [hidden, signature]);

  return <div ref={root} className="w-full" />;
});
