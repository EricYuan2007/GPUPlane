/**
 * Experiment workspace (W&B-style): metric panels grid over selected runs with
 * live updates, global smoothing/x-mode state deep-linked in the URL, and the
 * runs table below sorted by the primary metric.
 */

import { useMemo, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  api, fmtAgo, shortId, type Experiment, type MetricDefinition, type Project, type Run,
} from "../api";
import { Empty, usePoll } from "../components/common";
import { ChartPanel } from "../components/chart/ChartPanel";
import { colorOf } from "../components/chart/palette";
import { fmtVal } from "../components/chart/chartUtils";
import type { ChartSeries, XMode } from "../components/chart/chartTypes";
import { DataTable, type Column } from "../components/DataTable";
import { MetricDefinitionsDrawer } from "../components/MetricDefinitionsDrawer";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { Button, CardSection, SELECT } from "../components/ui";
import { useLiveMetrics } from "../hooks/useLiveMetrics";

function bestOf(run: Run, metric: string): { value: number; step: number | null } | null {
  const b = run.summary?.best?.[metric];
  return b ? { value: b.value, step: b.step } : null;
}

function progressOf(run: Run): number | null {
  const p = run.summary?.progress?.percent;
  return p == null ? null : Math.max(0, Math.min(100, p));
}

export function ExperimentDetail() {
  const { id = "" } = useParams<{ id: string }>();
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const [drawerOpen, setDrawerOpen] = useState(false);

  const exp = usePoll(() => api.get<Experiment>(`/experiments/${id}`), 15000, [id]);
  const projects = usePoll(() => api.get<Project[]>("/projects"), 60000, []) ?? [];
  const runs = usePoll(() => api.get<Run[]>(`/experiments/${id}/runs`), 10000, [id]) ?? [];
  const defs = usePoll(
    () => api.get<MetricDefinition[]>(`/metric-definitions?experiment_id=${id}`),
    30000,
    [id, drawerOpen],
  ) ?? [];

  const project = projects.find((p) => p.id === exp?.project_id) ?? null;
  const primaryDef = defs.find((d) => d.is_primary) ?? null;
  const primary = primaryDef?.name ?? null;

  /* ------------------------------- URL state ------------------------------ */

  const metricNames = useMemo(() => {
    const names = new Set<string>();
    for (const d of defs) names.add(d.name);
    for (const r of runs) for (const n of Object.keys(r.summary?.latest ?? {})) names.add(n);
    return [...names].sort();
  }, [defs, runs]);

  const metricsParam = params.get("metrics");
  const metricsList = useMemo(() => {
    if (metricsParam) return metricsParam.split(",").filter(Boolean);
    return primary && metricNames.includes(primary) ? [primary] : metricNames.slice(0, 1);
  }, [metricsParam, primary, metricNames]);

  const runsParam = params.get("runs");
  const picked = useMemo(
    () => (runsParam ? new Set(runsParam.split(",").filter(Boolean)) : null),
    [runsParam],
  );
  const isPicked = (rid: string) => picked === null || picked.has(rid);

  const xMode = (params.get("x") ?? "step") as XMode;
  const smoothing = Number(params.get("smooth") ?? "0.6");

  const setParam = (key: string, value: string | null) => {
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      if (value == null || value === "") next.delete(key);
      else next.set(key, value);
      return next;
    }, { replace: true });
  };

  const setMetricsList = (list: string[]) => setParam("metrics", list.length ? list.join(",") : null);
  const toggleRun = (rid: string) => {
    const base = picked === null ? new Set(runs.map((r) => r.id)) : new Set(picked);
    if (base.has(rid)) base.delete(rid); else base.add(rid);
    const all = base.size === runs.length;
    setParam("runs", all ? null : [...base].join(","));
  };

  /* ------------------------------ live metrics ----------------------------- */

  const pickedIds = useMemo(
    () => runs.filter((r) => isPicked(r.id)).map((r) => r.id),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [runs, picked],
  );
  const runningIds = useMemo(
    () => runs.filter((r) => isPicked(r.id) && (r.summary?.status ?? r.status) === "RUNNING").map((r) => r.id),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [runs, picked],
  );
  const live = useLiveMetrics(pickedIds, metricsList, { runningIds: runningIds });

  const seriesFor = (metric: string): ChartSeries[] =>
    runs
      .filter((r) => isPicked(r.id))
      .map((r) => ({
        id: r.id,
        label: r.name || shortId(r.id),
        color: colorOf(r.id),
        points: live.data[r.id]?.[metric] ?? [],
      }))
      .filter((s) => s.points.length > 0);

  /* --------------------------------- table -------------------------------- */

  const direction = primaryDef?.direction ?? "minimize";
  const sorted = useMemo(() => {
    const val = (r: Run) => (primary ? bestOf(r, primary)?.value : undefined);
    return [...runs].sort((a, b) => {
      const va = val(a);
      const vb = val(b);
      if (va == null && vb == null) return b.created_at - a.created_at;
      if (va == null) return 1;
      if (vb == null) return -1;
      return direction === "maximize" ? vb - va : va - vb;
    });
  }, [runs, primary, direction]);

  const columns: Column<Run>[] = [
    {
      key: "pick", header: "", className: "w-8",
      cell: (r) => (
        <input
          type="checkbox"
          checked={isPicked(r.id)}
          onChange={() => toggleRun(r.id)}
          onClick={(e) => e.stopPropagation()}
          title="include in charts"
        />
      ),
    },
    {
      key: "run", header: "run",
      cell: (r) => {
        const best = primary ? bestOf(r, primary) : null;
        const isBest = sorted[0]?.id === r.id && best != null && runs.length > 1;
        return (
          <span>
            <span
              className="mr-1.5 inline-block h-2 w-2 rounded-full"
              style={{ background: colorOf(r.id) }}
            />
            <span className="font-medium">{r.name || shortId(r.id)}</span>
            {isBest && (
              <span className="ml-2 rounded bg-(--color-accent) px-1 text-[10px] font-semibold text-black">
                best
              </span>
            )}
          </span>
        );
      },
    },
    {
      key: "status", header: "status",
      cell: (r) => <StatusBadge status={r.summary?.status ?? r.status} />,
    },
    {
      key: "best", header: primary ? `best ${primary}` : "best",
      className: "mono text-right", headerClassName: "text-right",
      cell: (r) => {
        const b = primary ? bestOf(r, primary) : null;
        return b ? fmtVal(b.value) : "-";
      },
    },
    {
      key: "latest", header: "latest", className: "mono text-right text-(--color-dim)",
      headerClassName: "text-right",
      cell: (r) => {
        const v = primary ? r.summary?.latest?.[primary] : null;
        return v != null ? fmtVal(v) : "-";
      },
    },
    {
      key: "progress", header: "progress", className: "w-32",
      cell: (r) => {
        const pct = progressOf(r);
        const step = r.summary?.progress?.step;
        const max = r.summary?.progress?.max_steps;
        if (pct == null) return <span className="text-(--color-tertiary)">—</span>;
        return (
          <span className="flex items-center gap-2" title={max ? `step ${step ?? "?"} / ${max}` : ""}>
            <span className="h-1.5 w-16 overflow-hidden rounded-full bg-(--color-border)">
              <span className="block h-full rounded-full bg-(--color-accent)" style={{ width: `${pct}%` }} />
            </span>
            <span className="mono text-xs text-(--color-dim)">{Math.round(pct)}%</span>
          </span>
        );
      },
    },
    { key: "source", header: "source", className: "text-xs text-(--color-dim)", cell: (r) => r.source },
    {
      key: "created", header: "created", className: "text-right text-xs text-(--color-dim)",
      headerClassName: "text-right",
      cell: (r) => fmtAgo(r.created_at),
    },
  ];

  /* --------------------------------- render -------------------------------- */

  const addable = metricNames.filter((n) => !metricsList.includes(n));
  const primaryFirst = [
    ...(primary && metricsList.includes(primary) ? [primary] : []),
    ...metricsList.filter((m) => m !== primary),
  ];

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        breadcrumbs={[
          { label: "Experiments", to: "/experiments" },
          ...(project
            ? [{ label: project.name, to: `/experiments?project=${project.id}` }]
            : []),
          { label: exp?.name ?? shortId(id) },
        ]}
        title={exp?.name ?? shortId(id)}
        subtitle={exp?.description}
        id={id}
        actions={
          <>
            <Button variant="ghost" onClick={() => setDrawerOpen(true)}>⚙ metrics</Button>
            {pickedIds.length >= 2 && (
              <Button variant="primary" onClick={() => nav(`/compare?runs=${pickedIds.join(",")}`)}>
                compare selected ({pickedIds.length}) →
              </Button>
            )}
          </>
        }
      />

      {/* metric panels */}
      {primaryFirst.length > 0 && (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {primaryFirst.map((metric) => {
            const def = defs.find((d) => d.name === metric);
            const isPrimary = metric === primary;
            const panel = (
              <ChartPanel
                key={metric}
                title={
                  <span className="flex items-center gap-2">
                    {metric}
                    {isPrimary && <span className="text-(--color-warning)" title="primary metric">★</span>}
                    {def && (
                      <span className="text-xs font-normal text-(--color-tertiary)">
                        {def.direction === "maximize" ? "higher is better ↑" : "lower is better ↓"}
                      </span>
                    )}
                    {metricsList.length > 1 && (
                      <button
                        type="button"
                        title="remove panel"
                        onClick={() => setMetricsList(metricsList.filter((m) => m !== metric))}
                        className="ml-1 rounded px-1 text-xs font-normal text-(--color-tertiary) hover:text-(--color-danger)"
                      >
                        ✕
                      </button>
                    )}
                  </span>
                }
                series={seriesFor(metric)}
                xMode={xMode}
                onXModeChange={(m) => setParam("x", m === "step" ? null : m)}
                smoothing={smoothing}
                onSmoothingChange={(v) => setParam("smooth", v === 0.6 ? null : String(v))}
              />
            );
            return isPrimary && primaryFirst.length > 1
              ? <div key={metric} className="xl:col-span-2">{panel}</div>
              : <div key={metric}>{panel}</div>;
          })}
        </div>
      )}
      {primaryFirst.length === 0 && (
        <Empty>
          runs have not logged metrics yet — metrics appear once training scripts report them
        </Empty>
      )}

      <div className="flex items-center gap-2">
        {addable.length > 0 && (
          <select
            className={SELECT}
            value=""
            onChange={(e) => {
              if (e.target.value) setMetricsList([...metricsList, e.target.value]);
            }}
          >
            <option value="">+ add metric panel…</option>
            {addable.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        )}
        {runningIds.length > 0 && (
          <span className="text-xs text-(--color-success)">
            <span className="mr-1 inline-block h-1.5 w-1.5 rounded-full bg-current animate-pulse-dot" />
            live — {runningIds.length} running
          </span>
        )}
      </div>

      <CardSection title={`runs (${sorted.length})`}>
        <DataTable
          rows={sorted}
          columns={columns}
          keyFn={(r) => r.id}
          onRowClick={(r) => nav(`/runs/${r.id}`)}
          empty={<Empty>no runs in this experiment yet</Empty>}
        />
      </CardSection>

      <MetricDefinitionsDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        defaultScope="experiment"
        defaultExperimentId={id}
      />
    </div>
  );
}
