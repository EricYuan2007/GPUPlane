import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  api, fmtAgo, shortId, type Experiment, type MetricDefinition, type Project, type Run,
} from "../api";
import { Empty, ErrorBanner, Loading, usePoll, usePollResult } from "../components/common";
import { DataTable, type Column } from "../components/DataTable";
import { FilterBar } from "../components/FilterBar";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { Button } from "../components/ui";

const STATUS_OPTIONS = ["RUNNING", "QUEUED", "SUCCEEDED", "FAILED", "CANCELLED", "LOST", "IMPORTED"]
  .map((s) => ({ value: s, label: s.toLowerCase() }));

/** W&B-style runs table: search/filter/sort, checkbox-compare, URL-persisted filters. */
export function Runs() {
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const status = params.get("status") ?? "";
  const project = params.get("project") ?? "";
  const experiment = params.get("experiment") ?? "";
  const setParam = (k: string, v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set(k, v); else next.delete(k);
    if (k === "project") next.delete("experiment");
    setParams(next, { replace: true });
  };

  const runsQ = useMemo(() => {
    const p = new URLSearchParams({ limit: "500" });
    if (status) p.set("status", status);
    if (project) p.set("project_id", project);
    if (experiment) p.set("experiment_id", experiment);
    return `/runs?${p}`;
  }, [status, project, experiment]);

  const runsR = usePollResult(() => api.get<Run[]>(runsQ), 5000, [runsQ]);
  const projects = usePoll(() => api.get<Project[]>("/projects"), 30000) ?? [];
  const experiments = usePoll(() => api.get<Experiment[]>("/experiments"), 30000) ?? [];
  const defsPath = experiment
    ? `/metric-definitions?experiment_id=${experiment}`
    : project ? `/metric-definitions?project_id=${project}` : "/metric-definitions";
  const defs = usePoll(
    () => api.get<MetricDefinition[]>(defsPath), 30000, [defsPath],
  ) ?? [];
  const primary = defs.find((d) => d.is_primary)?.name ?? null;

  const projName = useMemo(() => new Map(projects.map((p) => [p.id, p.name])), [projects]);
  const expName = useMemo(() => new Map(experiments.map((e) => [e.id, e.name])), [experiments]);

  const rows = useMemo(() => {
    let rs = runsR.data ?? [];
    const needle = q.trim().toLowerCase();
    if (needle) {
      rs = rs.filter((r) => (r.name || "").toLowerCase().includes(needle)
        || r.id.toLowerCase().includes(needle));
    }
    return rs;
  }, [runsR.data, q]);

  const [selected, setSelected] = useState<Set<string>>(new Set());
  const toggle = (id: string) => {
    setSelected((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  };

  const bestVal = (r: Run) => primary ? r.summary?.best?.[primary]?.value ?? null : null;

  const columns: Column<Run>[] = [
    { key: "id", header: "id", className: "mono text-xs",
      cell: (r) => <span className="text-(--color-accent)">{shortId(r.id)}</span> },
    { key: "name", header: "name",
      cell: (r) => <span className="font-medium">{r.name || "—"}</span> },
    { key: "status", header: "status", cell: (r) => <StatusBadge status={r.status} /> },
    { key: "group", header: "project / experiment", className: "text-xs text-(--color-dim)",
      cell: (r) => `${projName.get(r.project_id ?? "") ?? "—"} / ${expName.get(r.experiment_id ?? "") ?? "—"}` },
    { key: "step", header: "step", className: "mono text-xs",
      sort: (a, b) => (a.summary?.progress?.step ?? -1) - (b.summary?.progress?.step ?? -1),
      cell: (r) => r.summary?.progress?.step ?? "—" },
    { key: "progress", header: "progress", className: "w-28",
      cell: (r) => {
        const pct = r.summary?.progress?.percent;
        if (pct == null) return <span className="text-(--color-tertiary)">—</span>;
        const clamped = Math.max(0, Math.min(100, pct));
        return (
          <span className="flex items-center gap-1.5">
            <span className="h-1.5 w-14 overflow-hidden rounded-full bg-(--color-border)">
              <span
                className={`block h-full rounded-full ${r.status === "RUNNING" ? "bg-(--color-accent)" : "bg-(--color-dim)"}`}
                style={{ width: `${clamped}%` }}
              />
            </span>
            <span className="mono text-xs text-(--color-dim)">{Math.round(clamped)}%</span>
          </span>
        );
      } },
    { key: "best", header: primary ? `best ${primary}` : "best", className: "mono text-xs",
      sort: (a, b) => (bestVal(a) ?? Infinity) - (bestVal(b) ?? Infinity),
      cell: (r) => {
        const b = primary ? r.summary?.best?.[primary] : null;
        return b ? b.value.toPrecision(5) : "—";
      } },
    { key: "latest", header: "latest", className: "mono text-xs text-(--color-dim)",
      cell: (r) => {
        const v = primary ? r.summary?.latest?.[primary] : null;
        return v != null ? v.toPrecision(5) : "—";
      } },
    { key: "updated", header: "updated", className: "text-xs text-(--color-dim)",
      cell: (r) => fmtAgo(r.summary?.updated_at ?? r.created_at) },
    { key: "created", header: "created", className: "text-xs text-(--color-dim)",
      sort: (a, b) => a.created_at - b.created_at,
      cell: (r) => fmtAgo(r.created_at) },
  ];

  return (
    <div>
      <PageHeader title="Runs" subtitle={primary ? `primary metric: ${primary}` : undefined}
        actions={selected.size > 0 && (
          <>
            <span className="text-xs text-(--color-dim)">{selected.size} selected</span>
            <Button variant="primary" disabled={selected.size < 2}
              onClick={() => nav(`/compare?runs=${[...selected].join(",")}`)}>
              compare →
            </Button>
            <Button onClick={() => setSelected(new Set())}>clear</Button>
          </>
        )} />
      <ErrorBanner error={runsR.error} />
      <FilterBar
        search={q} onSearch={(v) => setParam("q", v)} searchPlaceholder="search name / id…"
        filters={[
          { key: "status", label: "status", value: status, options: STATUS_OPTIONS,
            onChange: (v) => setParam("status", v) },
          { key: "project", label: "project", value: project,
            options: projects.map((p) => ({ value: p.id, label: p.name })),
            onChange: (v) => setParam("project", v) },
          { key: "experiment", label: "experiment", value: experiment,
            options: experiments
              .filter((e) => !project || e.project_id === project)
              .map((e) => ({ value: e.id, label: e.name })),
            onChange: (v) => setParam("experiment", v) },
        ]}
        count={rows.length} />
      {runsR.loading && !runsR.data
        ? <Loading />
        : (
          <DataTable rows={rows} columns={columns} keyFn={(r) => r.id}
            selectable selected={selected} onSelect={toggle}
            onRowClick={(r) => nav(`/runs/${r.id}`)}
            sortDefault={{ key: "created", dir: "desc" }}
            empty={<Empty>no runs match — submit a job or adjust filters</Empty>} />
        )}
      {rows.length > 0 && (
        <div className="mt-2 text-xs text-(--color-tertiary)">
          tick checkboxes, then “compare →” for an overlay chart
          {primary ? "" : " · set a primary metric on the Experiments page to enable best-value sorting"}
        </div>
      )}
    </div>
  );
}
