import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api, fmtAgo, fmtMb, fmtTs, shortId, type EventItem, type Job, type Node, type NodeMetricsResp } from "../api";
import { Sparkline } from "../components/Sparkline";
import { StatusBadge } from "../components/StatusBadge";
import { Empty, usePoll } from "../components/common";

/** Horizontal utilization bar: green <60%, amber <85%, red above. */
function Meter({ label, pct, detail }: { label: string; pct: number | null; detail: string }) {
  const p = pct == null ? 0 : Math.min(100, Math.max(0, pct));
  const color = pct == null ? "#555" : p < 60 ? "#4cc38a" : p < 85 ? "#e5c07b" : "#e06c75";
  return (
    <div>
      <div className="flex items-baseline justify-between text-[10px] uppercase text-[--color-dim]">
        <span>{label}</span>
        <span className="mono normal-case">{detail}</span>
      </div>
      <div className="mt-0.5 h-1.5 overflow-hidden rounded bg-black/40">
        <div className="h-full rounded transition-all" style={{ width: `${p}%`, background: color }} />
      </div>
    </div>
  );
}

function NodeCard({ node }: { node: Node }) {
  const gpuNames = node.hardware.gpus.flatMap((g) => [`gpu${g.index}.utilization`, `gpu${g.index}.mem_used_mb`]);
  const names = [...gpuNames, "cpu.utilization", "mem.used_mb"].join(",");
  const metrics = usePoll(
    () => api.get<NodeMetricsResp>(`/nodes/${node.id}/metrics?names=${names}&window_s=300`),
    5000, [node.id]);
  const series = metrics?.series ?? {};
  const lastOf = (n: string) => {
    const s = series[n];
    return s && s.length ? s[s.length - 1][1] : null;
  };
  const sparkOf = (n: string) => series[n]?.map((p) => p[1]) ?? [];
  const cpuUtil = lastOf("cpu.utilization");
  const memUsed = lastOf("mem.used_mb");
  const memPct = memUsed != null && node.hardware.mem_mb ? (100 * memUsed) / node.hardware.mem_mb : null;

  return (
    <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
      <div className="flex items-center gap-2">
        <span className="font-semibold">{node.name}</span>
        <StatusBadge status={node.status} />
        <span className="ml-auto mono text-[11px] text-[--color-dim]">{shortId(node.id)}</span>
      </div>
      <div className="mt-1 text-xs text-[--color-dim]">
        {node.hardware.gpus.length
          ? node.hardware.gpus.map((g) => `${g.model} ${fmtMb(g.vram_mb)}`).join(" · ")
          : "no GPU"}
        {" · "}{node.hardware.cpu_cores}c / {fmtMb(node.hardware.mem_mb)}
      </div>
      <div className="mt-2 flex flex-col gap-2">
        {node.hardware.gpus.map((g) => {
          const util = lastOf(`gpu${g.index}.utilization`);
          const vramUsed = lastOf(`gpu${g.index}.mem_used_mb`);
          const vramPct = vramUsed != null && g.vram_mb ? (100 * vramUsed) / g.vram_mb : null;
          return (
            <div key={g.index} className="flex items-end gap-3">
              <div>
                <div className="text-[10px] uppercase text-[--color-dim]">
                  gpu{g.index} util {util != null ? `${util.toFixed(0)}%` : "—"}
                </div>
                <Sparkline values={sparkOf(`gpu${g.index}.utilization`)} max={100} />
              </div>
              <div className="flex-1 pb-0.5">
                <Meter label="vram" pct={vramPct}
                  detail={vramUsed != null ? `${fmtMb(vramUsed)} / ${fmtMb(g.vram_mb)}` : "—"} />
              </div>
            </div>
          );
        })}
        <div className="flex items-end gap-3">
          <div>
            <div className="text-[10px] uppercase text-[--color-dim]">
              cpu {cpuUtil != null ? `${cpuUtil.toFixed(0)}%` : "—"}
            </div>
            <Sparkline values={sparkOf("cpu.utilization")} max={100} color="#5ea6ff" />
          </div>
          <div className="flex-1 pb-0.5">
            <Meter label="mem" pct={memPct}
              detail={memUsed != null ? `${fmtMb(memUsed)} / ${fmtMb(node.hardware.mem_mb)}` : "—"} />
          </div>
          <div className="pb-0.5 text-[11px] text-[--color-dim]">hb {fmtAgo(node.last_heartbeat_at)}</div>
        </div>
      </div>
    </div>
  );
}

function JobRow({ job }: { job: Job }) {
  return (
    <tr className="border-t border-[--color-border] hover:bg-[--color-panel2]">
      <td className="px-2 py-1.5">
        <Link to={`/jobs/${job.id}`} className="mono text-[12px] text-[--color-accent] hover:underline">{shortId(job.id)}</Link>
      </td>
      <td className="px-2 py-1.5">{job.name}</td>
      <td className="px-2 py-1.5"><StatusBadge status={job.status} pulse /></td>
      <td className="px-2 py-1.5 text-[--color-dim]">{job.attempt}/{job.max_attempts}</td>
      <td className="px-2 py-1.5 mono text-[11px] text-[--color-dim]">{job.command.join(" ").slice(0, 60)}</td>
      <td className="px-2 py-1.5 text-[--color-dim] text-[12px]">{fmtTs(job.created_at)}</td>
    </tr>
  );
}

export function Dashboard() {
  const nodes = usePoll(() => api.get<Node[]>("/nodes"), 5000);
  const running = usePoll(() => api.get<Job[]>("/jobs?status=RUNNING"), 4000);
  const queued = usePoll(() => api.get<Job[]>("/jobs?status=QUEUED"), 4000);
  const events = usePoll(() => api.get<EventItem[]>("/events?limit=20"), 5000);
  const [showAll, setShowAll] = useState(false);
  const shownEvents = useMemo(() => (showAll ? events : events?.slice(0, 8)) ?? [], [events, showAll]);

  return (
    <div className="flex flex-col gap-4">
      <section>
        <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-[--color-dim]">Nodes</h2>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
          {nodes?.map((n) => <NodeCard key={n.id} node={n} />)}
          {nodes?.length === 0 && <Empty>no agents connected — start one with `gpuctl agent`</Empty>}
        </div>
      </section>

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <section>
          <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-[--color-dim]">
            Running ({running?.length ?? 0})
          </h2>
          <div className="rounded border border-[--color-border] bg-[--color-panel]">
            <table className="w-full text-left text-[13px]">
              <tbody>
                {running?.map((j) => <JobRow key={j.id} job={j} />)}
              </tbody>
            </table>
            {running?.length === 0 && <Empty>idle</Empty>}
          </div>
          <h2 className="mb-2 mt-4 text-xs font-semibold uppercase tracking-wide text-[--color-dim]">
            Queue ({queued?.length ?? 0})
          </h2>
          <div className="rounded border border-[--color-border] bg-[--color-panel]">
            <table className="w-full text-left text-[13px]">
              <tbody>
                {queued?.map((j) => <JobRow key={j.id} job={j} />)}
              </tbody>
            </table>
            {queued?.length === 0 && <Empty>queue empty</Empty>}
          </div>
        </section>

        <section>
          <h2 className="mb-2 text-xs font-semibold uppercase tracking-wide text-[--color-dim]">Events</h2>
          <div className="rounded border border-[--color-border] bg-[--color-panel] p-2">
            {shownEvents.map((e) => (
              <div key={e.id} className="flex items-center gap-2 border-b border-[--color-border] py-1.5 text-[12px] last:border-0">
                <StatusBadge status={e.severity} />
                <span className="mono text-[10px] text-[--color-dim]">{e.type}</span>
                <span className="flex-1 truncate">{e.message}</span>
                <span className="text-[10px] text-[--color-dim]">{fmtAgo(e.ts)}</span>
              </div>
            ))}
            {events?.length === 0 && <Empty>no events</Empty>}
            {(events?.length ?? 0) > 8 && (
              <button onClick={() => setShowAll(!showAll)} className="mt-1 text-[11px] text-[--color-accent] hover:underline">
                {showAll ? "show less" : `show all ${events?.length}`}
              </button>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
