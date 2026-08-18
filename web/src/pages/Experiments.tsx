import { useState } from "react";
import { Link } from "react-router-dom";
import { api, fmtAgo, shortId, type Experiment, type MetricDefinition, type Project } from "../api";
import { Empty, usePoll } from "../components/common";

const INPUT = "rounded border border-[--color-border] bg-black/30 px-2 py-1 text-sm outline-none focus:border-[--color-accent]";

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
      <button className="rounded bg-[--color-accent] px-3 text-xs font-semibold text-black">create</button>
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
      <button className="rounded bg-[--color-accent] px-3 text-xs font-semibold text-black">create</button>
    </form>
  );
}

/** direction / is_primary editor backed by PUT /metric-definitions/{name}. */
function MetricDefTable({ defs, onSaved }: { defs: MetricDefinition[]; onSaved: () => void }) {
  const [busy, setBusy] = useState("");
  const save = async (d: MetricDefinition, patch: Partial<MetricDefinition>) => {
    setBusy(d.name);
    try {
      await api.put(`/metric-definitions/${encodeURIComponent(d.name)}`, { ...d, ...patch, name: d.name });
      onSaved();
    } finally {
      setBusy("");
    }
  };
  return (
    <table className="w-full text-[12px]">
      <thead className="text-[10px] uppercase text-[--color-dim]">
        <tr>
          <th className="py-1 text-left">metric</th><th className="text-left">display</th>
          <th className="text-left">direction</th><th className="text-center">primary</th>
        </tr>
      </thead>
      <tbody>
        {defs.map((d) => (
          <tr key={d.name} className="border-t border-[--color-border]">
            <td className="mono py-1.5">{d.name}</td>
            <td className="py-1.5 text-[--color-dim]">{d.display_name || "-"}</td>
            <td className="py-1.5">
              <select
                value={d.direction}
                disabled={busy === d.name}
                onChange={(e) => save(d, { direction: e.target.value as MetricDefinition["direction"] })}
                className={INPUT + " py-0.5 text-xs"}
              >
                <option value="minimize">minimize ↓</option>
                <option value="maximize">maximize ↑</option>
              </select>
            </td>
            <td className="py-1.5 text-center">
              <input
                type="radio" name="primary-metric" checked={d.is_primary}
                disabled={busy === d.name || d.is_primary}
                onChange={() => save(d, { is_primary: true })}
                title="primary metric drives checkpoint recommendation"
              />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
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
  const defs = usePoll(() => api.get<MetricDefinition[]>("/metric-definitions"), 30000, [tick]) ?? [];

  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
          <h3 className="mb-2 text-xs font-semibold uppercase text-[--color-dim]">projects</h3>
          <table className="mb-2 w-full text-[12px]">
            <tbody>
              <tr className={selected === "" ? "bg-[--color-panel2]" : ""}>
                <td className="py-1">
                  <button className="text-[--color-accent] hover:underline" onClick={() => setSelected("")}>
                    (all projects)
                  </button>
                </td>
                <td className="text-right text-[--color-dim]" />
              </tr>
              {projects.map((p) => (
                <tr key={p.id} className={`border-t border-[--color-border] ${selected === p.id ? "bg-[--color-panel2]" : ""}`}>
                  <td className="py-1">
                    <button className="hover:underline" onClick={() => setSelected(p.id)}>{p.name}</button>
                    <span className="ml-2 mono text-[10px] text-[--color-dim]">{shortId(p.id)}</span>
                  </td>
                  <td className="py-1 text-right text-[--color-dim]">{p.run_count} runs · {fmtAgo(p.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!projects.length && <Empty>no projects yet</Empty>}
          <div className="mt-2"><NewProjectForm onCreated={refresh} /></div>
        </div>

        <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
          <h3 className="mb-2 text-xs font-semibold uppercase text-[--color-dim]">experiments</h3>
          <table className="mb-2 w-full text-[12px]">
            <tbody>
              {experiments.map((e) => (
                <tr key={e.id} className="border-t border-[--color-border]">
                  <td className="py-1">
                    <Link to={`/experiments/${e.id}`} className="text-[--color-accent] hover:underline">
                      {e.name}
                    </Link>
                    <span className="ml-2 mono text-[10px] text-[--color-dim]">{shortId(e.id)}</span>
                  </td>
                  <td className="py-1 text-right text-[--color-dim]">{e.run_count} runs · {fmtAgo(e.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!experiments.length && <Empty>no experiments {selected ? "in this project" : "yet"}</Empty>}
          {selected && <div className="mt-2"><NewExperimentForm projectId={selected} onCreated={refresh} /></div>}
          {!selected && <div className="text-[11px] text-[--color-dim]">select a project to add an experiment</div>}
        </div>
      </div>

      <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
        <h3 className="mb-2 text-xs font-semibold uppercase text-[--color-dim]">
          metric definitions <span className="normal-case text-[--color-dim]">(direction + primary drive checkpoint recommendation)</span>
        </h3>
        <MetricDefTable defs={defs} onSaved={refresh} />
        {!defs.length && <Empty>no metrics reported yet — definitions appear once runs log metrics</Empty>}
      </div>
    </div>
  );
}
