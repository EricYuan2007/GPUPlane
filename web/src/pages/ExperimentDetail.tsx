import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  api, fmtAgo, shortId, type Experiment, type MetricDefinition, type MetricsResp, type Run,
} from "../api";
import { MultiMetricChart, type OverlaySeries } from "../components/MultiMetricChart";
import { DataTable, type Column } from "../components/DataTable";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { Empty, usePoll } from "../components/common";
import { Button, CardSection, SELECT } from "../components/ui";

const COLORS = ["#4cc38a", "#5ea6ff", "#f2cc60", "#ff7a90", "#b58cff", "#5ed4d4", "#ffa561", "#8fd460"];

/** best value of `metric` recorded in the run's summary */
function bestOf(run: Run, metric: string): { value: number; step: number | null } | null {
  const b = run.summary?.best?.[metric];
  return b ? { value: b.value, step: b.step } : null;
}

export function ExperimentDetail() {
  const { id = "" } = useParams<{ id: string }>();
  const nav = useNavigate();
  const [primaryTick, setPrimaryTick] = useState(0);
  const exp = usePoll(() => api.get<Experiment>(`/experiments/${id}`), 15000, [id]);
  const runs = usePoll(() => api.get<Run[]>(`/experiments/${id}/runs`), 10000, [id]) ?? [];
  const defs = usePoll(
    () => api.get<MetricDefinition[]>(`/metric-definitions?experiment_id=${id}`),
    30000, [id, primaryTick],
  ) ?? [];

  const metricNames = useMemo(() => {
    const names = new Set<string>();
    for (const r of runs) for (const n of Object.keys(r.summary?.latest ?? {})) names.add(n);
    return [...names].sort();
  }, [runs]);

  const primaryDef = defs.find((d) => d.is_primary);
  const primary = primaryDef?.name;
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
  const pickedIds = useMemo(
    () => runs.filter((r) => isPicked(r.id)).map((r) => r.id),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [runs, picked]);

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

  const colorOf = (rid: string) => {
    const idx = pickedIds.indexOf(rid);
    return idx >= 0 ? COLORS[idx % COLORS.length] : "#555";
  };

  const columns: Column<Run>[] = [
    { key: "pick", header: "", className: "w-8",
      cell: (r) => (
        <input type="checkbox" checked={isPicked(r.id)} onChange={() => toggle(r.id)}
          onClick={(e) => e.stopPropagation()} title="include in chart" />
      ) },
    { key: "run", header: "run", cell: (r) => {
      const best = bestOf(r, effectiveMetric);
      const isBest = sorted[0]?.id === r.id && best != null && runs.length > 1;
      return (
        <span>
          <span className="mr-1.5 inline-block h-2 w-2 rounded-full" style={{ background: colorOf(r.id) }} />
          <span className="font-medium">{r.name || shortId(r.id)}</span>
          {isBest && (
            <span className="ml-2 rounded bg-(--color-accent) px-1 text-(--color-surface-0) text-[10px] font-semibold">best</span>
          )}
        </span>
      );
    } },
    { key: "status", header: "status",
      cell: (r) => <StatusBadge status={r.summary?.status ?? r.status} /> },
    { key: "source", header: "source", className: "text-xs text-(--color-dim)", cell: (r) => r.source },
    { key: "best", header: `best ${effectiveMetric || "metric"}`, className: "mono text-right",
      headerClassName: "text-right",
      cell: (r) => bestOf(r, effectiveMetric)?.value.toPrecision(5) ?? "-" },
    { key: "step", header: "@step", className: "mono text-right text-(--color-dim)",
      headerClassName: "text-right",
      cell: (r) => bestOf(r, effectiveMetric)?.step ?? "-" },
    { key: "created", header: "created", className: "text-right text-xs text-(--color-dim)",
      headerClassName: "text-right",
      cell: (r) => fmtAgo(r.created_at) },
  ];

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        breadcrumbs={[{ label: "Experiments", to: "/experiments" }, { label: exp?.name ?? shortId(id) }]}
        title={exp?.name ?? shortId(id)}
        subtitle={exp?.description}
        id={id}
        actions={pickedIds.length >= 2 && (
          <Button variant="primary"
            onClick={() => nav(`/compare?runs=${pickedIds.join(",")}`)}>
            compare selected ({pickedIds.length}) →
          </Button>
        )} />

      <CardSection title="compare"
        extra={<>
          <select value={effectiveMetric} onChange={(e) => setMetric(e.target.value)} className={SELECT}>
            {metricNames.map((n) => <option key={n} value={n}>{n}{n === primary ? " ★" : ""}</option>)}
            {!metricNames.length && <option value="">no metrics</option>}
          </select>
          <span className="text-xs text-(--color-tertiary)">
            {direction === "maximize" ? "higher is better" : "lower is better"} · table sorted by best {effectiveMetric || "-"}
          </span>
          {effectiveMetric && (effectiveMetric !== primary || primaryDef?.primary_inherited) && (
            <Button variant="ghost" onClick={async () => {
              await api.put("/primary-metric", {
                metric: effectiveMetric, project_id: null, experiment_id: id,
              });
              setPrimaryTick((tick) => tick + 1);
            }}>
              set experiment primary
            </Button>
          )}
          {primaryDef?.primary_scope === "experiment" && (
            <Button variant="ghost" onClick={async () => {
              await api.put("/primary-metric", {
                metric: null, project_id: null, experiment_id: id,
              });
              setPrimaryTick((tick) => tick + 1);
            }}>
              inherit project/global
            </Button>
          )}
        </>}>
        {overlay.length > 0 && effectiveMetric
          ? <MultiMetricChart series={overlay} />
          : <Empty>{effectiveMetric ? "no data for this metric" : "runs have not logged metrics yet"}</Empty>}
      </CardSection>

      <CardSection title={`runs (${runs.length})`}>
        <DataTable rows={sorted} columns={columns} keyFn={(r) => r.id}
          onRowClick={(r) => nav(`/runs/${r.id}`)}
          empty={<Empty>no runs in this experiment yet</Empty>} />
      </CardSection>
    </div>
  );
}
