import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, fmtTs, shortId, type Job, type Run } from "../api";
import { LogView } from "../components/LogView";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { DataTable, type Column } from "../components/DataTable";
import { Empty, usePoll } from "../components/common";
import { Button, CardSection } from "../components/ui";

function Field({ k, v, mono }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <div className="flex gap-2 border-b border-(--color-border-subtle) py-1 text-xs last:border-0">
      <span className="w-32 shrink-0 text-(--color-dim)">{k}</span>
      <span className={`flex-1 break-all ${mono ? "mono" : ""}`}>{v}</span>
    </div>
  );
}

export function JobDetail() {
  const { id = "" } = useParams();
  const nav = useNavigate();
  const [epoch, setEpoch] = useState(0);
  const job = usePoll(() => api.get<Job>(`/jobs/${id}`), 3000, [id, epoch]);
  const runs = usePoll(() => api.get<Run[]>(`/jobs/${id}/runs`), 5000, [id, epoch]);

  if (!job) return <div className="text-(--color-dim)">loading…</div>;
  const running = job.status === "RUNNING" || job.status === "DISPATCHING";
  const cancellable = running || job.status === "QUEUED";
  const retryable = job.status === "SUCCEEDED" || job.status === "FAILED"
    || job.status === "CANCELLED" || job.status === "LOST";

  const act = async (action: "cancel" | "retry") => {
    const updated = await api.post<Job>(`/jobs/${job.id}/${action}`).catch(() => null);
    if (action === "retry" && updated && updated.id !== job.id) {
      nav(`/jobs/${updated.id}`);
      return;
    }
    setEpoch((e) => e + 1);
  };

  const runColumns: Column<Run>[] = [
    { key: "id", header: "id", className: "mono text-xs",
      cell: (r) => <span className="text-(--color-accent)">{shortId(r.id)}</span> },
    { key: "name", header: "name", cell: (r) => <span className="font-medium">{r.name}</span> },
    { key: "status", header: "status", cell: (r) => <StatusBadge status={r.status} pulse /> },
    { key: "attempt", header: "attempt", className: "text-xs text-(--color-dim)",
      cell: (r) => r.attempt },
    { key: "created", header: "created", className: "text-xs text-(--color-dim)",
      sort: (a, b) => a.created_at - b.created_at, cell: (r) => fmtTs(r.created_at) },
  ];

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        breadcrumbs={[{ label: "Jobs", to: "/jobs" }, { label: job.name }]}
        title={job.name}
        status={job.status}
        id={job.id}
        subtitle={job.command.join(" ")}
        actions={<>
          {job.node_id && (
            <Link to="/nodes"><Button>node →</Button></Link>
          )}
          {cancellable && (
            <Button variant="danger" onClick={() => act("cancel")}>cancel</Button>
          )}
          {retryable && (
            <Button variant="primary" onClick={() => act("retry")}>retry</Button>
          )}
        </>} />

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <CardSection title="spec">
          <Field k="command" v={job.command.join(" ")} mono />
          <Field k="working_dir" v={job.working_dir} mono />
          <Field k="resources" v={job.resources.cpu_only ? "cpu-only" : `gpu × ${job.resources.gpu}`} />
          <Field k="attempt" v={`${job.attempt} / ${job.max_attempts}`} />
          <Field k="priority" v={job.priority} />
          <Field k="node" v={job.node_id ?? "-"} mono />
          {job.project_id && <Field k="project" v={job.project_id} mono />}
          {job.experiment_id && <Field k="experiment" v={job.experiment_id} mono />}
        </CardSection>
        <CardSection title="lifecycle">
          <Field k="created" v={fmtTs(job.created_at)} />
          <Field k="started" v={fmtTs(job.started_at)} />
          <Field k="finished" v={fmtTs(job.finished_at)} />
          <Field k="exit_code" v={job.exit_code ?? "-"} mono />
          <Field k="failure_reason" v={job.failure_reason || "-"} />
        </CardSection>
      </div>

      <CardSection title="env">
        {Object.keys(job.env).length === 0
          ? <span className="text-xs text-(--color-tertiary)">no env vars</span>
          : <pre className="mono text-xs text-(--color-dim)">
              {Object.entries(job.env).map(([k, v]) => `${k}=${v}`).join("\n")}
            </pre>}
      </CardSection>

      <CardSection title="runs">
        <DataTable rows={runs ?? []} columns={runColumns} keyFn={(r) => r.id}
          onRowClick={(r) => nav(`/runs/${r.id}`)}
          sortDefault={{ key: "created", dir: "desc" }}
          empty={<Empty>no runs yet</Empty>} />
      </CardSection>

      <section>
        <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-(--color-dim)">
          Logs {running && <span className="ml-1 text-(--color-accent)">● live</span>}
        </h2>
        <LogView jobId={job.id} running={running} />
      </section>
    </div>
  );
}
