import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  api, fmtAgo, shortId, type Experiment, type MetricDefinition, type MetricsResp, type Run,
} from "../api";
import { MultiMetricChart, type OverlaySeries } from "../components/MultiMetricChart";
import { StatusBadge } from "../components/StatusBadge";
import { Empty, usePoll } from "../components/common";

const COLORS = ["#4cc38a", "#5ea6ff", "#f2cc60", "#ff7a90", "#b58cff", "#5ed4d4", "#ffa561", "#8fd460"];

/** best value of `metric` recorded in the run's summary */
function bestOf(run: Run, metric: string): { value: number; step: number | null } | null {
  const b = run.summary?.best?.[metric];
  return b ? { value: b.value, step: b.step } : null;
}

export function ExperimentDetail() {
  const { id } = useParams<{ id: string }>();
  const exp = usePoll(() => api.get<Experiment>(`/experiments/${id}`), 15000, [id]);
  const runs = usePoll(() => api.get<Run[]>(`/experiments/${id}/runs`), 10000, [id]) ?? [];
  const defs = usePoll(() => api.get<MetricDefinition[]>("/metric-definitions"), 30000, []) ?? [];

  const metricNames = useMemo(() => {
    const names = new Set<string>();
    for (const r of runs) for (const n of Object.keys(r.summary?.latest ?? {})) names.add(n);
    return [...names].sort();
  }, [runs]);

  const primary = defs.find((d) => d.is_primary)?.name;
  const [metric, setMetric] = useState("");
  const effectiveMetric = metric || (primary && metricNames.includes(primary) ? primary : metricNames[0] ?? "");
  const direction = defs.find((d) => d.name === effectiveMetric)?.direction ?? "minimize";

  const [picked, setPicked] = useState<Set<string> | null>(null); // null = all
  const isPicked = (rid: string) => picked === null || picked.has(rid);
  const toggle = (rid: string) => {
    const base = picked === null ? new Set(runs.map((r) => r.id)) : new Set(picked);
    if (base.has(rid)) base.delete(rid); else base.add(rid);
    setPicked(base);
  };

  const [overlay, setOverlay] = useState<OverlaySeries[]>([]);
  useEffect(() => {
    if (!effectiveMetric) { setOverlay([]); return; }
    let alive = true;
    const selected = runs.filter((r) => isPicked(r.id));
    Promise.all(selected.map((r) =>
      api.get<MetricsResp>(`/runs/${r.id}/metrics?names=${encodeURIComponent(effectiveMetric)}`)
        .then((m) => ({ run: r, points: m.series[effectiveMetric] ?? [] }))))
      .then((rows) => {
        if (!alive) return;
        setOverlay(rows.map(({ run, points }, i) => ({
          label: run.name || shortId(run.id),
          color: COLORS[i % COLORS.length],
          points,
        })));
      })
      .catch(() => {});
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runs, effectiveMetric, picked]);

  const sorted = useMemo(() => {
    const val = (r: Run) => bestOf(r, effectiveMetric)?.value;
    return [...runs].sort((a, b) => {
      const va = val(a); const vb = val(b);
      if (va == null && vb == null) return b.created_at - a.created_at;
      if (va == null) return 1;
      if (vb == null) return -1;
      return direction === "maximize" ? vb - va : va - vb;
    });
  }, [runs, effectiveMetric, direction]);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-baseline gap-3">
        <Link to="/experiments" className="text-xs text-[--color-dim] hover:text-[--color-fg]">← experiments</Link>
        <h2 className="text-lg font-semibold">{exp?.name ?? shortId(id)}</h2>
        {exp?.description && <span className="text-xs text-[--color-dim]">{exp.description}</span>}
      </div>

      <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
        <div className="mb-2 flex items-center gap-3">
          <h3 className="text-xs font-semibold uppercase text-[--color-dim]">compare</h3>
          <select value={effectiveMetric} onChange={(e) => setMetric(e.target.value)}
            className="rounded border border-[--color-border] bg-black/30 px-2 py-1 text-xs outline-none">
            {metricNames.map((n) => <option key={n} value={n}>{n}{n === primary ? " ★" : ""}</option>)}
            {!metricNames.length && <option value="">no metrics</option>}
          </select>
          <span className="text-[11px] text-[--color-dim]">
            {direction === "maximize" ? "higher is better" : "lower is better"} · table sorted by best {effectiveMetric || "-"}
          </span>
        </div>
        {overlay.length > 0 && effectiveMetric
          ? <MultiMetricChart series={overlay} />
          : <Empty>{effectiveMetric ? "no data for this metric" : "runs have not logged metrics yet"}</Empty>}
      </div>

      <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
        <h3 className="mb-2 text-xs font-semibold uppercase text-[--color-dim]">runs ({runs.length})</h3>
        <table className="w-full text-[12px]">
          <thead className="text-[10px] uppercase text-[--color-dim]">
            <tr>
              <th className="py-1 text-left" /><th className="text-left">run</th>
              <th className="text-left">status</th><th className="text-left">source</th>
              <th className="text-right">best {effectiveMetric || "metric"}</th>
              <th className="text-right">@step</th><th className="text-right">created</th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((r, i) => {
              const best = bestOf(r, effectiveMetric);
              const isBest = i === 0 && best != null && runs.length > 1;
              return (
                <tr key={r.id} className="border-t border-[--color-border]">
                  <td className="py-1.5 pr-2">
                    <input type="checkbox" checked={isPicked(r.id)} onChange={() => toggle(r.id)}
                      title="include in chart" />
                  </td>
                  <td className="py-1.5">
                    <span className="mr-1.5 inline-block h-2 w-2 rounded-full"
                      style={{ background: COLORS[runs.filter((x) => isPicked(x.id)).findIndex((x) => x.id === r.id) % COLORS.length] ?? "#555" }} />
                    <Link to={`/runs/${r.id}`} className="text-[--color-accent] hover:underline">
                      {r.name || shortId(r.id)}
                    </Link>
                    {isBest && <span className="ml-2 rounded bg-[--color-accent] px-1 text-[10px] font-semibold text-black">best</span>}
                  </td>
                  <td className="py-1.5"><StatusBadge status={r.summary?.status ?? r.status} /></td>
                  <td className="py-1.5 text-[--color-dim]">{r.source}</td>
                  <td className="mono py-1.5 text-right">{best ? best.value.toPrecision(5) : "-"}</td>
                  <td className="mono py-1.5 text-right text-[--color-dim]">{best?.step ?? "-"}</td>
                  <td className="py-1.5 text-right text-[--color-dim]">{fmtAgo(r.created_at)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {!runs.length && <Empty>no runs in this experiment yet</Empty>}
      </div>
    </div>
  );
}
