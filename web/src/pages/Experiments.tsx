import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api, fmtAgo } from "../api";
import { Empty } from "../components/common";
import { DataTable, type Column } from "../components/DataTable";
import { MetricDefinitionsDrawer } from "../components/MetricDefinitionsDrawer";
import { PageHeader } from "../components/PageHeader";
import { fmtVal } from "../components/chart/chartUtils";
import { Button, CardSection, INPUT } from "../components/ui";
import { useExperimentAggregates, type ExperimentRow } from "../hooks/useExperimentAggregates";

const STATUS_TONE: Record<string, string> = {
  RUNNING: "text-(--color-success)",
  SUCCEEDED: "text-(--color-info)",
  IMPORTED: "text-(--color-info)",
  FAILED: "text-(--color-danger)",
  CANCELLED: "text-(--color-tertiary)",
  LOST: "text-(--color-warning)",
};

function StatusChips({ counts }: { counts: Record<string, number> }) {
  const entries = Object.entries(counts).filter(([, n]) => n > 0);
  if (!entries.length) return <span className="text-(--color-tertiary)">—</span>;
  return (
    <span className="flex flex-wrap gap-x-2">
      {entries.map(([status, n]) => (
        <span key={status} className={`mono text-xs ${STATUS_TONE[status] ?? "text-(--color-dim)"}`}
          title={status}>
          {status === "RUNNING" && (
            <span className="mr-1 inline-block h-1.5 w-1.5 rounded-full bg-current animate-pulse-dot" />
          )}
          {n} {status.toLowerCase()}
        </span>
      ))}
    </span>
  );
}

function NewProjectForm({ onCreated }: { onCreated: () => void }) {
  const [name, setName] = useState("");
  return (
    <form
      className="flex gap-2"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!name.trim()) return;
        await api.post("/projects", { name: name.trim() });
        setName("");
        onCreated();
      }}
    >
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="new project…"
        className={INPUT + " flex-1"} />
      <Button variant="primary">create</Button>
    </form>
  );
}

function NewExperimentForm({ projectId, projects, onCreated }: {
  projectId: string;
  projects: { id: string; name: string }[];
  onCreated: () => void;
}) {
  const [name, setName] = useState("");
  const [pid, setPid] = useState(projectId);
  const effectivePid = projectId || pid;
  return (
    <form
      className="flex gap-2"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!name.trim() || !effectivePid) return;
        await api.post("/experiments", { project_id: effectivePid, name: name.trim() });
        setName("");
        onCreated();
      }}
    >
      {!projectId && (
        <select className={INPUT + " cursor-pointer"} value={pid} onChange={(e) => setPid(e.target.value)}>
          <option value="">project…</option>
          {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
        </select>
      )}
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="new experiment…"
        className={INPUT + " flex-1"} />
      <Button variant="primary" disabled={!effectivePid}>create</Button>
    </form>
  );
}

export function Experiments() {
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const selected = params.get("project") ?? "";
  const q = params.get("q") ?? "";
  const [tick, setTick] = useState(0);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const refresh = () => setTick((t) => t + 1);

  const { projects, rows, primary, direction } = useExperimentAggregates(selected, tick);

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!needle) return rows;
    return rows.filter((r) =>
      r.experiment.name.toLowerCase().includes(needle) ||
      (r.project?.name ?? "").toLowerCase().includes(needle));
  }, [rows, q]);

  const setParam = (key: string, value: string) => {
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      if (value) next.set(key, value); else next.delete(key);
      return next;
    }, { replace: true });
  };

  const columns: Column<ExperimentRow>[] = [
    {
      key: "name", header: "experiment",
      sort: (a, b) => a.experiment.name.localeCompare(b.experiment.name),
      cell: (r) => (
        <span>
          <Link to={`/experiments/${r.experiment.id}`}
            className="font-medium text-(--color-accent) hover:underline">
            {r.experiment.name}
          </Link>
          {r.experiment.description && (
            <div className="max-w-72 truncate text-xs text-(--color-tertiary)">
              {r.experiment.description}
            </div>
          )}
        </span>
      ),
    },
    {
      key: "project", header: "project", className: "text-xs text-(--color-dim)",
      sort: (a, b) => (a.project?.name ?? "").localeCompare(b.project?.name ?? ""),
      cell: (r) => r.project?.name ?? "—",
    },
    {
      key: "runs", header: "runs",
      sort: (a, b) => a.experiment.run_count - b.experiment.run_count,
      cell: (r) => <StatusChips counts={r.statusCounts} />,
    },
    {
      key: "best",
      header: primary ? `best ${primary} ${direction === "maximize" ? "↑" : "↓"}` : "best",
      className: "mono text-right", headerClassName: "text-right",
      sort: (a, b) => (a.bestPrimary?.value ?? Infinity) - (b.bestPrimary?.value ?? Infinity),
      cell: (r) =>
        r.bestPrimary
          ? (
            <span title={`at step ${r.bestPrimary.step ?? "?"}`}>
              {fmtVal(r.bestPrimary.value)}
              {r.bestPrimary.step != null && (
                <span className="ml-1 text-xs text-(--color-tertiary)">@{r.bestPrimary.step}</span>
              )}
            </span>
          )
          : <span className="text-(--color-tertiary)">—</span>,
    },
    {
      key: "activity", header: "last activity", className: "text-right text-xs text-(--color-dim)",
      headerClassName: "text-right",
      sort: (a, b) => a.lastActivity - b.lastActivity,
      cell: (r) => fmtAgo(r.lastActivity),
    },
    {
      key: "created", header: "created", className: "text-right text-xs text-(--color-tertiary)",
      headerClassName: "text-right",
      sort: (a, b) => a.experiment.created_at - b.experiment.created_at,
      cell: (r) => fmtAgo(r.experiment.created_at),
    },
  ];

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="Experiments"
        subtitle={primary
          ? `ranked by ${primary} (${direction}) · click an experiment for its workspace`
          : "projects group experiments; experiments group runs"}
        actions={
          <Button variant="ghost" onClick={() => setDrawerOpen(true)}>
            ⚙ metric definitions
          </Button>
        }
      />

      <div className="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          onClick={() => setParam("project", "")}
          className={`rounded-full border px-2.5 py-0.5 text-xs transition-colors ${
            selected === ""
              ? "border-(--color-accent)/50 bg-(--color-accent)/10 text-(--color-accent)"
              : "border-(--color-border) text-(--color-dim) hover:text-(--color-fg)"
          }`}
        >
          all projects
        </button>
        {projects.map((p) => (
          <button
            key={p.id}
            type="button"
            onClick={() => setParam("project", p.id)}
            className={`rounded-full border px-2.5 py-0.5 text-xs transition-colors ${
              selected === p.id
                ? "border-(--color-accent)/50 bg-(--color-accent)/10 text-(--color-accent)"
                : "border-(--color-border) text-(--color-dim) hover:text-(--color-fg)"
            }`}
          >
            {p.name} <span className="text-(--color-tertiary)">· {p.run_count}</span>
          </button>
        ))}
        <input
          value={q}
          onChange={(e) => setParam("q", e.target.value)}
          placeholder="search experiments…"
          className={INPUT + " ml-auto w-52"}
        />
      </div>

      <DataTable
        rows={filtered}
        columns={columns}
        keyFn={(r) => r.experiment.id}
        sortDefault={{ key: "activity", dir: "desc" }}
        onRowClick={(r) => nav(`/experiments/${r.experiment.id}`)}
        empty={<Empty>no experiments {selected ? "in this project" : "yet"} — create one below</Empty>}
      />

      <CardSection title="create">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <NewProjectForm onCreated={refresh} />
          <NewExperimentForm projectId={selected} projects={projects} onCreated={refresh} />
        </div>
      </CardSection>

      <MetricDefinitionsDrawer
        open={drawerOpen}
        onClose={() => {
          setDrawerOpen(false);
          refresh();
        }}
        defaultScope={selected ? "project" : "global"}
        defaultProjectId={selected}
      />
    </div>
  );
}
