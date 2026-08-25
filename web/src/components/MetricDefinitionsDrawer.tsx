/**
 * Metric definitions drawer — direction editing + primary metric selection with
 * the full inheritance chain (experiment overrides project overrides global).
 * Lives in a Drawer so the Experiments page stays a workspace, not a settings dump.
 */

import { useState } from "react";
import { api, type Experiment, type MetricDefinition, type Project } from "../api";
import { Empty, usePoll } from "./common";
import { Drawer, SegmentedControl, SELECT } from "./ui";

type Scope = "global" | "project" | "experiment";

const SCOPES = [
  { value: "global", label: "global" },
  { value: "project", label: "project" },
  { value: "experiment", label: "experiment" },
] as const;

function scopeQuery(scope: Scope, projectId: string, experimentId: string): string {
  if (scope === "project" && projectId) return `?project_id=${projectId}`;
  if (scope === "experiment" && experimentId) return `?experiment_id=${experimentId}`;
  return "";
}

/** Metric metadata editor plus scoped primary selection (per scope tab). */
function MetricDefTable({ defs, scope, projectId, experimentId, onSaved }: {
  defs: MetricDefinition[];
  scope: Scope;
  projectId: string;
  experimentId: string;
  onSaved: () => void;
}) {
  const [busy, setBusy] = useState("");
  const scopeIds = {
    project_id: scope === "project" ? projectId : null,
    experiment_id: scope === "experiment" ? experimentId : null,
  };
  const saveDirection = async (d: MetricDefinition, direction: MetricDefinition["direction"]) => {
    setBusy(d.name);
    try {
      await api.patch(`/metric-definitions/${encodeURIComponent(d.name)}`, { direction });
      onSaved();
    } finally {
      setBusy("");
    }
  };
  const selectPrimary = async (d: MetricDefinition) => {
    setBusy(d.name);
    try {
      await api.put("/primary-metric", { metric: d.name, ...scopeIds });
      onSaved();
    } finally {
      setBusy("");
    }
  };
  const scopedPrimary = defs.find((d) => d.is_primary);
  const clearOverride = async () => {
    if (scope === "global") return;
    setBusy("__clear__");
    try {
      await api.put("/primary-metric", { metric: null, ...scopeIds });
      onSaved();
    } finally {
      setBusy("");
    }
  };
  return (
    <>
      {scope !== "global" && scopedPrimary && !scopedPrimary.primary_inherited && (
        <div className="mb-2 text-right">
          <button
            type="button"
            className="text-xs text-(--color-info) hover:underline disabled:opacity-50"
            disabled={busy !== ""}
            onClick={clearOverride}
          >
            clear {scope} override → inherit {scope === "experiment" ? "project/global" : "global"}
          </button>
        </div>
      )}
      <table className="w-full text-xs">
        <thead className="text-(--color-tertiary) uppercase">
          <tr>
            <th className="py-1 text-left">metric</th>
            <th className="text-left">direction</th>
            <th className="text-center">primary</th>
          </tr>
        </thead>
        <tbody>
          {defs.map((d) => (
            <tr key={d.name} className="h-8 border-t border-(--color-border-subtle)">
              <td className="mono py-1">
                {d.name}
                {d.is_primary && d.primary_inherited && (
                  <span className="ml-1.5 text-[10px] text-(--color-tertiary)">
                    (inherited from {d.primary_scope})
                  </span>
                )}
              </td>
              <td className="py-1">
                <select
                  value={d.direction}
                  disabled={busy === d.name}
                  onChange={(e) =>
                    saveDirection(d, e.target.value as MetricDefinition["direction"])}
                  className="cursor-pointer rounded border border-(--color-border) bg-black/30 px-1.5 py-0.5 text-xs outline-none focus:border-(--color-accent)"
                >
                  <option value="minimize">minimize ↓</option>
                  <option value="maximize">maximize ↑</option>
                </select>
              </td>
              <td className="py-1 text-center">
                <input
                  type="radio"
                  name={`primary-${scope}`}
                  checked={d.is_primary}
                  disabled={busy === d.name || d.is_primary}
                  onChange={() => selectPrimary(d)}
                  title={
                    d.primary_inherited
                      ? `inherited from ${d.primary_scope} — selecting overrides at ${scope} scope`
                      : "primary metric drives every best/checkpoint decision"
                  }
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!defs.length && <Empty>no metrics reported yet — definitions appear once runs log metrics</Empty>}
    </>
  );
}

export function MetricDefinitionsDrawer({ open, onClose, defaultScope, defaultProjectId, defaultExperimentId }: {
  open: boolean;
  onClose: () => void;
  defaultScope?: Scope;
  defaultProjectId?: string;
  defaultExperimentId?: string;
}) {
  const [scope, setScope] = useState<Scope>(defaultScope ?? "global");
  const [projectId, setProjectId] = useState(defaultProjectId ?? "");
  const [experimentId, setExperimentId] = useState(defaultExperimentId ?? "");
  const [tick, setTick] = useState(0);
  const refresh = () => setTick((t) => t + 1);

  const projects = usePoll(() => api.get<Project[]>("/projects"), 60000, []) ?? [];
  const experiments = usePoll(() => api.get<Experiment[]>("/experiments"), 60000, []) ?? [];
  const defs = usePoll(
    () => api.get<MetricDefinition[]>("/metric-definitions" + scopeQuery(scope, projectId, experimentId)),
    30000,
    [scope, projectId, experimentId, tick],
  ) ?? [];

  return (
    <Drawer open={open} onClose={onClose} title="metric definitions"
      footer={
        <p className="text-xs text-(--color-tertiary)">
          the primary metric drives every “best” decision — run ranking, checkpoint
          recommendation, compare sorting. experiment overrides project, project overrides global.
        </p>
      }>
      <div className="mb-3 flex flex-col gap-2">
        <SegmentedControl options={SCOPES} value={scope} onChange={setScope} />
        {scope === "project" && (
          <select className={SELECT} value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">select project…</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        )}
        {scope === "experiment" && (
          <select className={SELECT} value={experimentId} onChange={(e) => setExperimentId(e.target.value)}>
            <option value="">select experiment…</option>
            {experiments.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
        )}
      </div>
      {(scope === "global" || (scope === "project" && projectId) || (scope === "experiment" && experimentId))
        ? (
          <MetricDefTable
            defs={defs}
            scope={scope}
            projectId={projectId}
            experimentId={experimentId}
            onSaved={refresh}
          />
        )
        : <Empty>pick a {scope} to edit its metric definitions</Empty>}
    </Drawer>
  );
}
