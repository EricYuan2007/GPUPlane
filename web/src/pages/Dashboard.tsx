import { useMemo } from "react";
import { Link } from "react-router-dom";
import {
  api, fmtAgo, shortId, type EventItem, type Job, type Node, type Run,
} from "../api";
import { ErrorBanner, Loading, StatCard, usePoll, usePollResult } from "../components/common";
import { NodeCard } from "../components/NodeCard";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { CardSection } from "../components/ui";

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
        value={<span className={crit ? "text-[--color-danger]" : alerts.length ? "text-[--color-warning]" : ""}>
          {alerts.length}</span>}
        sub={crit ? `${crit} critical` : alerts.length ? "warning" : "clear"} />
    </div>
  );
}

function Alerts({ events }: { events: EventItem[] }) {
  return (
    <CardSection title="alerts" className="min-h-24"
      extra={<Link to="/events" className="text-xs text-[--color-accent] hover:underline">all events →</Link>}>
      {events.length === 0
        ? <div className="py-2 text-center text-xs text-[--color-success]">no active warnings — fleet is quiet</div>
        : events.map((e) => (
          <div key={e.id} className="flex items-center gap-2 border-b border-[--color-border-subtle] py-1 text-sm last:border-0">
            <StatusBadge status={e.severity} />
            <span className="mono w-44 shrink-0 truncate text-xs text-[--color-tertiary]">{e.type}</span>
            <span className="flex-1 truncate">
              {e.run_id
                ? <Link to={`/runs/${e.run_id}`} className="hover:text-[--color-accent]">{e.message}</Link>
                : e.job_id
                  ? <Link to={`/jobs/${e.job_id}`} className="hover:text-[--color-accent]">{e.message}</Link>
                  : e.message}
            </span>
            <span className="text-xs text-[--color-tertiary]">{fmtAgo(e.ts)}</span>
          </div>
        ))}
    </CardSection>
  );
}

function ActiveRuns({ runs }: { runs: Run[] | null }) {
  const active = useMemo(
    () => (runs ?? []).filter((r) => r.status === "RUNNING"),
    [runs]);
  return (
    <CardSection title={`active runs (${active.length})`}
      extra={<Link to="/runs" className="text-xs text-[--color-accent] hover:underline">all runs →</Link>}>
      {active.length === 0
        ? <div className="py-2 text-center text-xs text-[--color-tertiary]">idle — nothing training right now</div>
        : active.map((r) => {
          const p = r.summary?.progress ?? {};
          return (
            <div key={r.id} className="flex items-center gap-2 border-b border-[--color-border-subtle] py-1 text-sm last:border-0">
              <Link to={`/runs/${r.id}`} className="mono text-xs text-[--color-accent] hover:underline">
                {shortId(r.id)}
              </Link>
              <span className="truncate font-medium">{r.name || "—"}</span>
              {p.step != null && (
                <span className="mono text-xs text-[--color-dim]">
                  step {p.step}{p.max_steps ? `/${p.max_steps}` : ""}{p.percent != null ? ` (${p.percent}%)` : ""}
                </span>
              )}
              <span className="ml-auto text-xs text-[--color-tertiary]">{fmtAgo(r.summary?.updated_at)}</span>
            </div>
          );
        })}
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
      <CardSection title="fleet"
        extra={<Link to="/nodes" className="text-xs text-[--color-accent] hover:underline">nodes →</Link>}>
        {nodesR.loading && !nodesR.data && <Loading />}
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {nodesR.data?.map((n) => <NodeCard key={n.id} node={n} />)}
        </div>
        {nodesR.data?.length === 0 && (
          <div className="py-2 text-center text-xs text-[--color-tertiary]">
            no agents connected — start one with `gpuctl agent`
          </div>
        )}
      </CardSection>
      <ActiveRuns runs={runs} />
    </div>
  );
}
