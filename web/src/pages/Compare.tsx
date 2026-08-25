import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  api, fmtAgo, shortId, type MetricDefinition, type MetricsResp, type Run,
} from "../api";
import { Empty, Loading, usePoll } from "../components/common";
import { DataTable, type Column } from "../components/DataTable";
import { MultiMetricChart, type OverlaySeries } from "../components/MultiMetricChart";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { SELECT } from "../components/ui";

const COLORS = ["#4cc38a", "#5ea6ff", "#f2cc60", "#ff7a90", "#b58cff", "#5ed4d4", "#ffa561", "#8fd460"];

/** /compare?runs=a,b,c — shareable multi-run overlay + best-value table. */
export function Compare() {
  const [params] = useSearchParams();
  const ids = useMemo(() => (params.get("runs") ?? "").split(",").filter(Boolean), [params]);

  const [runs, setRuns] = useState<Run[]>([]);
  useEffect(() => {
    let alive = true;
    Promise.all(ids.map((id) => api.get<Run>(`/runs/${id}`).catch(() => null)))
      .then((rs) => { if (alive) setRuns(rs.filter((r): r is Run => r !== null)); });
    return () => { alive = false; };
  }, [ids]);

  const defsPath = useMemo(() => {
    if (!runs.length) return "/metric-definitions";
    const projectId = runs[0].project_id;
    const experimentId = runs[0].experiment_id;
    const sameProject = projectId != null && runs.every((r) => r.project_id === projectId);
    const sameExperiment = sameProject && experimentId != null
      && runs.every((r) => r.experiment_id === experimentId);
    if (sameExperiment) return `/metric-definitions?experiment_id=${experimentId}`;
    if (sameProject) return `/metric-definitions?project_id=${projectId}`;
    return "/metric-definitions";
  }, [runs]);
  const defs = usePoll(
    () => api.get<MetricDefinition[]>(defsPath), 30000, [defsPath],
  ) ?? [];
  const primary = defs.find((d) => d.is_primary)?.name;

  const metricNames = useMemo(() => {
    const names = new Set<string>();
    for (const r of runs) for (const n of Object.keys(r.summary?.latest ?? {})) names.add(n);
    return [...names].sort();
  }, [runs]);

  const [metric, setMetric] = useState("");
  const effectiveMetric = metric || (primary && metricNames.includes(primary) ? primary : metricNames[0] ?? "");
  const direction = defs.find((d) => d.name === effectiveMetric)?.direction ?? "minimize";

  const [overlay, setOverlay] = useState<OverlaySeries[]>([]);
  useEffect(() => {
    if (!effectiveMetric || !runs.length) { setOverlay([]); return; }
    let alive = true;
    Promise.all(runs.map((r) =>
      api.get<MetricsResp>(`/runs/${r.id}/metrics?names=${encodeURIComponent(effectiveMetric)}`)
        .then((m) => ({ run: r, points: m.series[effectiveMetric] ?? [] }))))
      .then((rows) => {
        if (!alive) return;
        setOverlay(rows.map(({ run, points }, i) => ({
          label: run.name || shortId(run.id), color: COLORS[i % COLORS.length], points,
        })));
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [runs, effectiveMetric]);

  const sorted = useMemo(() => {
    const val = (r: Run) => r.summary?.best?.[effectiveMetric]?.value;
    return [...runs].sort((a, b) => {
      const va = val(a); const vb = val(b);
      if (va == null && vb == null) return b.created_at - a.created_at;
      if (va == null) return 1;
      if (vb == null) return -1;
      return direction === "maximize" ? vb - va : va - vb;
    });
  }, [runs, effectiveMetric, direction]);

  const columns: Column<Run>[] = [
    { key: "run", header: "run",
      cell: (r) => {
        const i = sorted.findIndex((x) => x.id === r.id);
        const best = r.summary?.best?.[effectiveMetric];
        return (
          <span className="flex items-center gap-2">
            <span className="inline-block h-2 w-2 rounded-full"
              style={{ background: COLORS[runs.findIndex((x) => x.id === r.id) % COLORS.length] }} />
            <Link to={`/runs/${r.id}`} className="text-(--color-accent) hover:underline">
              {r.name || shortId(r.id)}
            </Link>
            {i === 0 && best != null && runs.length > 1 && (
              <span className="rounded bg-(--color-accent) px-1 text-xs font-semibold text-black">best</span>
            )}
          </span>
        );
      } },
    { key: "status", header: "status", cell: (r) => <StatusBadge status={r.status} /> },
    { key: "best", header: `best ${effectiveMetric || "metric"}`, className: "mono text-xs",
      cell: (r) => r.summary?.best?.[effectiveMetric]?.value.toPrecision(5) ?? "—" },
    { key: "step", header: "@step", className: "mono text-xs text-(--color-dim)",
      cell: (r) => r.summary?.best?.[effectiveMetric]?.step ?? "—" },
    { key: "created", header: "created", className: "text-xs text-(--color-dim)",
      cell: (r) => fmtAgo(r.created_at) },
  ];

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        breadcrumbs={[{ label: "Runs", to: "/runs" }, { label: "Compare" }]}
        title="Compare runs" subtitle={`${ids.length} selected`} />
      {!ids.length && <Empty>no runs selected — pick runs on the <Link to="/runs" className="text-(--color-accent)">Runs page</Link></Empty>}
      {ids.length > 0 && !runs.length && <Loading />}
      {runs.length > 0 && (
        <>
          <div className="rounded-lg border border-(--color-border) bg-(--color-panel) p-3">
            <div className="mb-2 flex items-center gap-3">
              <span className="text-xs font-semibold uppercase text-(--color-dim)">metric</span>
              <select value={effectiveMetric} onChange={(e) => setMetric(e.target.value)} className={SELECT}>
                {metricNames.map((n) => <option key={n} value={n}>{n}{n === primary ? " ★" : ""}</option>)}
                {!metricNames.length && <option value="">no metrics</option>}
              </select>
              <span className="text-xs text-(--color-tertiary)">
                {direction === "maximize" ? "higher is better" : "lower is better"}
              </span>
            </div>
            {overlay.length > 0 && effectiveMetric
              ? <MultiMetricChart series={overlay} />
              : <Empty>no data for this metric</Empty>}
          </div>
          <DataTable rows={sorted} columns={columns} keyFn={(r) => r.id} />
        </>
      )}
    </div>
  );
}
