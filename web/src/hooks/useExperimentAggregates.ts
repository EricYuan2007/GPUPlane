/** Derived aggregates for the Experiments list page: status counts, best primary, last activity. */

import { useMemo } from "react";
import {
  api,
  type Experiment,
  type MetricDefinition,
  type Project,
  type Run,
} from "../api";
import { usePoll } from "../components/common";

export interface ExperimentRow {
  experiment: Experiment;
  project: Project | null;
  /** RUNNING/SUCCEEDED/FAILED/… → count */
  statusCounts: Record<string, number>;
  /** best value of the effective primary metric across the experiment's runs */
  bestPrimary: { value: number; step: number | null } | null;
  /** latest run update (summary.updated_at, falling back to created_at) */
  lastActivity: number;
}

export interface ExperimentAggregates {
  projects: Project[];
  rows: ExperimentRow[];
  primary: string | null;
  direction: "minimize" | "maximize";
  loading: boolean;
}

export function useExperimentAggregates(projectId: string, tick: number): ExperimentAggregates {
  const projects = usePoll(() => api.get<Project[]>("/projects"), 10000, [tick]) ?? [];
  const experiments = usePoll(
    () => api.get<Experiment[]>("/experiments" + (projectId ? `?project_id=${projectId}` : "")),
    10000,
    [tick, projectId],
  ) ?? [];
  const runs = usePoll(
    () => api.get<Run[]>("/runs?limit=500" + (projectId ? `&project_id=${projectId}` : "")),
    8000,
    [tick, projectId],
  ) ?? [];
  const defsPath = "/metric-definitions" + (projectId ? `?project_id=${projectId}` : "");
  const defs = usePoll(
    () => api.get<MetricDefinition[]>(defsPath),
    30000,
    [tick, defsPath],
  ) ?? [];

  const primaryDef = defs.find((d) => d.is_primary) ?? null;
  const primary = primaryDef?.name ?? null;
  const direction = primaryDef?.direction ?? "minimize";

  const rows = useMemo<ExperimentRow[]>(() => {
    const projectById = new Map(projects.map((p) => [p.id, p]));
    const byExperiment = new Map<string, Run[]>();
    for (const r of runs) {
      if (!r.experiment_id) continue;
      const list = byExperiment.get(r.experiment_id) ?? [];
      list.push(r);
      byExperiment.set(r.experiment_id, list);
    }
    return experiments.map((experiment) => {
      const expRuns = byExperiment.get(experiment.id) ?? [];
      const statusCounts: Record<string, number> = {};
      let bestPrimary: ExperimentRow["bestPrimary"] = null;
      let lastActivity = experiment.created_at;
      for (const r of expRuns) {
        const status = r.summary?.status ?? r.status;
        statusCounts[status] = (statusCounts[status] ?? 0) + 1;
        lastActivity = Math.max(lastActivity, r.summary?.updated_at ?? r.created_at);
        if (primary) {
          const b = r.summary?.best?.[primary];
          if (b) {
            const better =
              bestPrimary == null ||
              (direction === "maximize" ? b.value > bestPrimary.value : b.value < bestPrimary.value);
            if (better) bestPrimary = { value: b.value, step: b.step };
          }
        }
      }
      return {
        experiment,
        project: projectById.get(experiment.project_id) ?? null,
        statusCounts,
        bestPrimary,
        lastActivity,
      };
    });
  }, [experiments, projects, runs, primary, direction]);

  return {
    projects,
    rows,
    primary,
    direction,
    loading: !experiments.length && !projects.length && !runs.length,
  };
}
