import { useState } from "react";
import { Link } from "react-router-dom";
import { api, fmtAgo, shortId, type Experiment, type MetricDefinition, type Project } from "../api";
import { Empty, usePoll } from "../components/common";
import { PageHeader } from "../components/PageHeader";
import { Button, CardSection, INPUT, SELECT } from "../components/ui";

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

function NewExperimentForm({ projectId, onCreated }: { projectId: string; onCreated: () => void }) {
  const [name, setName] = useState("");
  return (
    <form
      className="flex gap-2"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!name.trim()) return;
        await api.post("/experiments", { project_id: projectId, name: name.trim() });
        setName("");
        onCreated();
      }}
    >
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="new experiment…"
        className={INPUT + " flex-1"} />
      <Button variant="primary">create</Button>
    </form>
  );
}

/** Metric metadata editor plus independently scoped primary selection. */
function MetricDefTable({ defs, projectId, onSaved }: {
  defs: MetricDefinition[]; projectId: string; onSaved: () => void;
}) {
  const [busy, setBusy] = useState("");
  const saveMetadata = async (d: MetricDefinition, patch: Partial<MetricDefinition>) => {
    setBusy(d.name);
    try {
      await api.patch(`/metric-definitions/${encodeURIComponent(d.name)}`, patch);
      onSaved();
    } finally {
      setBusy("");
    }
  };
  const selectPrimary = async (d: MetricDefinition) => {
    setBusy(d.name);
    try {
      await api.put("/primary-metric", {
        metric: d.name, project_id: projectId || null, experiment_id: null,
      });
      onSaved();
    } finally {
      setBusy("");
    }
  };
  const scopedPrimary = defs.find((d) => d.is_primary);
  const clearProjectOverride = async () => {
    if (!projectId) return;
    setBusy("__clear__");
    try {
      await api.put("/primary-metric", {
        metric: null, project_id: projectId, experiment_id: null,
      });
      onSaved();
    } finally {
      setBusy("");
    }
  };
  return (
    <>
      {projectId && scopedPrimary && !scopedPrimary.primary_inherited && (
        <div className="mb-2 text-right">
          <Button variant="ghost" onClick={clearProjectOverride} disabled={busy !== ""}>
            use inherited global default
          </Button>
        </div>
      )}
      <table className="w-full text-xs">
      <thead className="text-(--color-tertiary) uppercase">
        <tr>
          <th className="py-1 text-left">metric</th><th className="text-left">display</th>
          <th className="text-left">direction</th><th className="text-center">primary</th>
        </tr>
      </thead>
      <tbody>
        {defs.map((d) => (
          <tr key={d.name} className="h-8 border-t border-(--color-border-subtle)">
            <td className="mono py-1">{d.name}</td>
            <td className="py-1 text-(--color-dim)">{d.display_name || "-"}</td>
            <td className="py-1">
              <select
                value={d.direction}
                disabled={busy === d.name}
                onChange={(e) => saveMetadata(
                  d, { direction: e.target.value as MetricDefinition["direction"] },
                )}
                className={SELECT}
              >
                <option value="minimize">minimize ↓</option>
                <option value="maximize">maximize ↑</option>
              </select>
            </td>
            <td className="py-1 text-center">
              <input
                type="radio" name="primary-metric" checked={d.is_primary}
                disabled={busy === d.name || d.is_primary}
                onChange={() => selectPrimary(d)}
                title={d.primary_inherited
                  ? `inherited from ${d.primary_scope}`
                  : "primary metric drives checkpoint recommendation"}
              />
            </td>
          </tr>
        ))}
      </tbody>
      </table>
    </>
  );
}

export function Experiments() {
  const [selected, setSelected] = useState<string>("");
  const [tick, setTick] = useState(0);
  const refresh = () => setTick((t) => t + 1);
  const projects = usePoll(() => api.get<Project[]>("/projects"), 10000, [tick]) ?? [];
  const experiments = usePoll(
    () => api.get<Experiment[]>("/experiments" + (selected ? `?project_id=${selected}` : "")),
    10000, [tick, selected]) ?? [];
  const defsPath = "/metric-definitions" + (selected ? `?project_id=${selected}` : "");
  const defs = usePoll(
    () => api.get<MetricDefinition[]>(defsPath), 30000, [tick, defsPath],
  ) ?? [];

  return (
    <div className="flex flex-col gap-4">
      <PageHeader title="Experiments" subtitle="projects group experiments; experiments group runs" />

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <CardSection title="projects">
          <table className="mb-2 w-full text-xs">
            <tbody>
              <tr className={selected === "" ? "bg-(--color-panel2)" : ""}>
                <td className="py-1">
                  <button className="text-(--color-accent) hover:underline" onClick={() => setSelected("")}>
                    (all projects)
                  </button>
                </td>
                <td className="text-right text-(--color-dim)" />
              </tr>
              {projects.map((p) => (
                <tr key={p.id} className={`border-t border-(--color-border-subtle) ${selected === p.id ? "bg-(--color-panel2)" : ""}`}>
                  <td className="py-1">
                    <button className="hover:underline" onClick={() => setSelected(p.id)}>{p.name}</button>
                    <span className="ml-2 mono text-(--color-tertiary)">{shortId(p.id)}</span>
                  </td>
                  <td className="py-1 text-right text-(--color-dim)">{p.run_count} runs · {fmtAgo(p.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!projects.length && <Empty>no projects yet</Empty>}
          <div className="mt-2"><NewProjectForm onCreated={refresh} /></div>
        </CardSection>

        <CardSection title="experiments">
          <table className="mb-2 w-full text-xs">
            <tbody>
              {experiments.map((e) => (
                <tr key={e.id} className="h-8 border-t border-(--color-border-subtle)">
                  <td className="py-1">
                    <Link to={`/experiments/${e.id}`} className="text-(--color-accent) hover:underline">
                      {e.name}
                    </Link>
                    <span className="ml-2 mono text-(--color-tertiary)">{shortId(e.id)}</span>
                  </td>
                  <td className="py-1 text-right text-(--color-dim)">{e.run_count} runs · {fmtAgo(e.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!experiments.length && <Empty>no experiments {selected ? "in this project" : "yet"}</Empty>}
          {selected && <div className="mt-2"><NewExperimentForm projectId={selected} onCreated={refresh} /></div>}
          {!selected && <div className="text-xs text-(--color-tertiary)">select a project to add an experiment</div>}
        </CardSection>
      </div>

      <CardSection title={`metric definitions · ${selected ? "project" : "global default"}`}
        extra={<span className="text-xs normal-case text-(--color-tertiary)">experiment overrides project, project overrides global</span>}>
        <MetricDefTable defs={defs} projectId={selected} onSaved={refresh} />
        {!defs.length && <Empty>no metrics reported yet — definitions appear once runs log metrics</Empty>}
      </CardSection>
    </div>
  );
}
