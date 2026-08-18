import { Link, useParams } from "react-router-dom";
import { api, fmtTs, shortId, type Job, type Run } from "../api";
import { LogView } from "../components/LogView";
import { StatusBadge } from "../components/StatusBadge";
import { Empty, usePoll } from "../components/common";

function Field({ k, v, mono }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <div className="flex gap-2 border-b border-[--color-border] py-1 text-[12px] last:border-0">
      <span className="w-32 shrink-0 text-[--color-dim]">{k}</span>
      <span className={`flex-1 break-all ${mono ? "mono" : ""}`}>{v}</span>
    </div>
  );
}

export function JobDetail() {
  const { id = "" } = useParams();
  const job = usePoll(() => api.get<Job>(`/jobs/${id}`), 3000, [id]);
  const runs = usePoll(() => api.get<Run[]>(`/jobs/${id}/runs`), 5000, [id]);

  if (!job) return <div className="text-[--color-dim]">loading…</div>;
  const running = job.status === "RUNNING" || job.status === "DISPATCHING";

  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3">
        <Link to="/jobs" className="text-[--color-dim] hover:text-[--color-fg]">← jobs</Link>
        <h1 className="text-lg font-semibold">{job.name}</h1>
        <StatusBadge status={job.status} pulse />
        <span className="mono text-[12px] text-[--color-dim]">{job.id}</span>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
          <Field k="command" v={job.command.join(" ")} mono />
          <Field k="working_dir" v={job.working_dir} mono />
          <Field k="resources" v={job.resources.cpu_only ? "cpu-only" : `gpu × ${job.resources.gpu}`} />
          <Field k="attempt" v={`${job.attempt} / ${job.max_attempts}`} />
          <Field k="priority" v={job.priority} />
          <Field k="node" v={job.node_id ?? "-"} mono />
        </div>
        <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
          <Field k="created" v={fmtTs(job.created_at)} />
          <Field k="started" v={fmtTs(job.started_at)} />
          <Field k="finished" v={fmtTs(job.finished_at)} />
          <Field k="exit_code" v={job.exit_code ?? "-"} mono />
          <Field k="failure_reason" v={job.failure_reason || "-"} />
          <Field k="env" v={Object.entries(job.env).map(([k, v]) => `${k}=${v}`).join(" ") || "-"} mono />
        </div>
      </div>

      <section>
        <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-[--color-dim]">Runs</h2>
        <div className="rounded border border-[--color-border] bg-[--color-panel]">
          <table className="w-full text-left text-[13px]">
            <tbody>
              {runs?.map((r) => (
                <tr key={r.id} className="border-t border-[--color-border] first:border-0 hover:bg-[--color-panel2]">
                  <td className="px-2 py-1.5">
                    <Link to={`/runs/${r.id}`} className="mono text-[12px] text-[--color-accent] hover:underline">{shortId(r.id)}</Link>
                  </td>
                  <td className="px-2 py-1.5">{r.name}</td>
                  <td className="px-2 py-1.5"><StatusBadge status={r.status} /></td>
                  <td className="px-2 py-1.5 text-[12px] text-[--color-dim]">attempt {r.attempt}</td>
                  <td className="px-2 py-1.5 text-[12px] text-[--color-dim]">{fmtTs(r.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {runs?.length === 0 && <Empty>no runs yet</Empty>}
        </div>
      </section>

      <section>
        <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-[--color-dim]">
          Logs {running && <span className="ml-1 text-[--color-accent]">● live</span>}
        </h2>
        <LogView jobId={job.id} running={running} />
      </section>
    </div>
  );
}
