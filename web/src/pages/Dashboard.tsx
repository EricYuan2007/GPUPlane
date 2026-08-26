import { useMemo } from "react";
import { Link } from "react-router-dom";
import {
  api, fmtAgo, shortId, type EventItem, type Job, type MetricDefinition, type Node, type Run,
} from "../api";
import { ErrorBanner, Loading, StatCard, usePoll, usePollResult } from "../components/common";
import { SparklineChart } from "../components/chart/SparklineChart";
import { colorOf } from "../components/chart/palette";
import { fmtVal } from "../components/chart/chartUtils";
import { NodeCard } from "../components/NodeCard";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { CardSection } from "../components/ui";
import { useLiveMetrics } from "../hooks/useLiveMetrics";

function Kpis({ nodes, running, queued, alerts }: {
  nodes: Node[] | null; running: Job[] | null; queued: Job[] | null; alerts: EventItem[];
}) {
  const online = nodes?.filter((n) => n.status === "ONLINE").length ?? 0;
  const gpus = nodes?.flatMap((n) => n.slots) ?? [];
  const busyGpus = gpus.filter((s) => s.owner_job_id).length;
  const crit = alerts.filter((e) => e.severity === "critical").length;
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
      <StatCard label="nodes online" value={`${online}/${nodes?.length ?? 0}`} />
      <StatCard label="gpus busy" value={`${busyGpus}/${gpus.length}`} />
      <StatCard label="running" value={running?.length ?? 0} />
      <StatCard label="queued" value={queued?.length ?? 0} />
      <StatCard label="active alerts"
        value={<span className={crit ? "text-(--color-danger)" : alerts.length ? "text-(--color-warning)" : ""}>
          {alerts.length}</span>}
        sub={crit ? `${crit} critical` : alerts.length ? "warning" : "clear"} />
    </div>
  );
}

function Alerts({ events }: { events: EventItem[] }) {
  const crit = events.filter((e) => e.severity === "critical").length;
  const warn = events.filter((e) => e.severity === "warning").length;
  return (
    <CardSection title="alerts" className="min-h-24"
      extra={<>
        {(crit > 0 || warn > 0) && (
          <span className="text-xs">
            {crit > 0 && <span className="text-(--color-danger)">{crit} critical</span>}
            {crit > 0 && warn > 0 && <span className="text-(--color-tertiary)"> · </span>}
            {warn > 0 && <span className="text-(--color-warning)">{warn} warning</span>}
          </span>
        )}
        <Link to="/events" className="text-xs text-(--color-accent) hover:underline">all events →</Link>
      </>}>
      {events.length === 0
        ? <div className="py-2 text-center text-xs text-(--color-success)">no active warnings — fleet is quiet</div>
        : events.map((e) => (
          <div key={e.id} className="flex items-center gap-2 border-b border-(--color-border-subtle) py-1 text-sm last:border-0">
            <StatusBadge status={e.severity} />
            <span className="mono w-44 shrink-0 truncate text-xs text-(--color-tertiary)">{e.type}</span>
            <span className="flex-1 truncate">
              {e.run_id
                ? <Link to={`/runs/${e.run_id}`} className="hover:text-(--color-accent)">{e.message}</Link>
                : e.job_id
                  ? <Link to={`/jobs/${e.job_id}`} className="hover:text-(--color-accent)">{e.message}</Link>
                  : e.message}
            </span>
            <span className="text-xs text-(--color-tertiary)">{fmtAgo(e.ts)}</span>
          </div>
        ))}
    </CardSection>
  );
}

const MAX_LIVE_RUNS = 8;

function ActiveRuns({ runs }: { runs: Run[] | null }) {
  const active = useMemo(
    () => (runs ?? []).filter((r) => r.status === "RUNNING"),
    [runs]);
  const shown = active.slice(0, MAX_LIVE_RUNS);

  const defs = usePoll(() => api.get<MetricDefinition[]>("/metric-definitions"), 30000) ?? [];
  const primary = defs.find((d) => d.is_primary)?.name ?? null;

  const live = useLiveMetrics(
    shown.map((r) => r.id),
    primary ? [primary] : [],
    { runningIds: shown.map((r) => r.id), enabled: shown.length > 0 && !!primary },
  );

  return (
    <CardSection title={`active runs (${active.length})`}
      extra={<Link to="/runs" className="text-xs text-(--color-accent) hover:underline">all runs →</Link>}>
      {active.length === 0
        ? <div className="py-2 text-center text-xs text-(--color-tertiary)">idle — nothing training right now</div>
        : shown.map((r) => {
          const p = r.summary?.progress ?? {};
          const pct = p.percent != null ? Math.max(0, Math.min(100, p.percent)) : null;
          const latestPrimary = primary ? r.summary?.latest?.[primary] : null;
          const points = primary ? live.data[r.id]?.[primary] ?? [] : [];
          return (
            <div key={r.id}
              className="flex items-center gap-3 border-b border-(--color-border-subtle) py-1.5 text-sm last:border-0">
              <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: colorOf(r.id) }} />
              <Link to={`/runs/${r.id}`} className="min-w-0 shrink-0 truncate font-medium hover:text-(--color-accent)">
                {r.name || shortId(r.id)}
              </Link>
              {pct != null && (
                <span className="flex w-32 shrink-0 items-center gap-1.5">
                  <span className="h-1.5 w-full overflow-hidden rounded-full bg-(--color-border)">
                    <span className="block h-full rounded-full bg-(--color-accent) transition-[width] duration-500"
                      style={{ width: `${pct}%` }} />
                  </span>
                  <span className="mono text-xs text-(--color-dim)">{Math.round(pct)}%</span>
                </span>
              )}
              {p.step != null && (
                <span className="mono hidden shrink-0 text-xs text-(--color-dim) md:inline">
                  {p.step}{p.max_steps ? `/${p.max_steps}` : ""}
                </span>
              )}
              {latestPrimary != null && primary && (
                <span className="mono shrink-0 text-xs text-(--color-fg)" title={primary}>
                  {fmtVal(latestPrimary)}
                </span>
              )}
              <span className="ml-auto w-40 shrink-0">
                {points.length > 1 && (
                  <SparklineChart series={[{ id: r.id, label: r.name, color: colorOf(r.id), points }]} height={36} />
                )}
              </span>
              <span className="shrink-0 text-xs text-(--color-tertiary)">{fmtAgo(r.summary?.updated_at)}</span>
            </div>
          );
        })}
      {active.length > MAX_LIVE_RUNS && (
        <div className="pt-1 text-xs text-(--color-tertiary)">
          +{active.length - MAX_LIVE_RUNS} more — see <Link to="/runs?status=RUNNING" className="text-(--color-accent)">runs</Link>
        </div>
      )}
    </CardSection>
  );
}

function Queue({ jobs }: { jobs: Job[] | null }) {
  const queued = (jobs ?? []).slice(0, 5);
  return (
    <CardSection title={`queue (${jobs?.length ?? 0})`}
      extra={<Link to="/jobs" className="text-xs text-(--color-accent) hover:underline">jobs →</Link>}>
      {queued.length === 0
        ? <div className="py-2 text-center text-xs text-(--color-tertiary)">queue is empty</div>
        : queued.map((j, i) => (
          <div key={j.id}
            className="flex items-center gap-2 border-b border-(--color-border-subtle) py-1 text-sm last:border-0">
            <span className="mono w-5 text-center text-xs text-(--color-tertiary)">#{i + 1}</span>
            <Link to={`/jobs/${j.id}`} className="min-w-0 truncate font-medium hover:text-(--color-accent)">
              {j.name || shortId(j.id)}
            </Link>
            <span className="mono truncate text-xs text-(--color-tertiary)">{j.command.join(" ")}</span>
            <span className="ml-auto shrink-0 text-xs text-(--color-dim)">
              {j.resources.cpu_only ? "cpu" : `${j.resources.gpu} gpu`}
            </span>
          </div>
        ))}
    </CardSection>
  );
}

export function Dashboard() {
  const nodesR = usePollResult(() => api.get<Node[]>("/nodes"), 5000);
  const running = usePoll(() => api.get<Job[]>("/jobs?status=RUNNING"), 4000);
  const queued = usePoll(() => api.get<Job[]>("/jobs?status=QUEUED"), 4000);
  const events = usePoll(() => api.get<EventItem[]>("/events?limit=50"), 5000);
  const runs = usePoll(() => api.get<Run[]>("/runs?limit=100"), 5000);

  const alerts = useMemo(
    () => (events ?? []).filter((e) => e.severity !== "info").slice(0, 10),
    [events]);

  return (
    <div className="flex flex-col gap-4">
      <PageHeader title="Dashboard" subtitle="fleet at a glance" />
      <ErrorBanner error={nodesR.error} />
      <Kpis nodes={nodesR.data} running={running} queued={queued} alerts={alerts} />
      <Alerts events={alerts} />
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <ActiveRuns runs={runs} />
        <Queue jobs={queued} />
      </div>
      <CardSection title="fleet"
        extra={<Link to="/nodes" className="text-xs text-(--color-accent) hover:underline">nodes →</Link>}>
        {nodesR.loading && !nodesR.data && <Loading />}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {nodesR.data?.map((n) => <NodeCard key={n.id} node={n} />)}
        </div>
        {nodesR.data?.length === 0 && (
          <div className="py-2 text-center text-xs text-(--color-tertiary)">
            no agents connected — start one with `gpuctl agent`
          </div>
        )}
      </CardSection>
    </div>
  );
}
