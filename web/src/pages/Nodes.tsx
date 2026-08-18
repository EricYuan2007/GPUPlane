import { useState } from "react";
import { api, fmtAgo, fmtMb, shortId, type Node, type NodeSnapshot } from "../api";
import { StatusBadge } from "../components/StatusBadge";
import { Empty, usePoll } from "../components/common";

function SnapshotPanel({ nodeId }: { nodeId: string }) {
  const snap = usePoll(() => api.get<NodeSnapshot>(`/nodes/${nodeId}/snapshot`), 5000, [nodeId]);
  const names = Object.keys(snap?.metrics ?? {}).sort();
  return (
    <div className="grid grid-cols-2 gap-2 p-3 md:grid-cols-4">
      {names.map((n) => (
        <div key={n} className="rounded bg-black/30 px-2 py-1.5">
          <div className="mono text-[10px] text-[--color-dim]">{n}</div>
          <div className="mono text-[13px]">
            {n.includes("_mb") ? fmtMb(snap!.metrics[n].value)
              : n.includes("percent") || n.includes("utilization") ? `${snap!.metrics[n].value.toFixed(1)}%`
              : snap!.metrics[n].value.toFixed(1)}
          </div>
        </div>
      ))}
      {!names.length && <div className="text-[12px] text-[--color-dim]">no metrics reported yet</div>}
    </div>
  );
}

export function Nodes() {
  const nodes = usePoll(() => api.get<Node[]>("/nodes"), 5000);
  const [open, setOpen] = useState<string | null>(null);

  return (
    <div className="flex flex-col gap-3">
      {nodes?.map((n) => (
        <div key={n.id} className="rounded border border-[--color-border] bg-[--color-panel]">
          <button className="flex w-full items-center gap-3 px-3 py-2.5 text-left"
            onClick={() => setOpen(open === n.id ? null : n.id)}>
            <span className="text-[--color-dim]">{open === n.id ? "▾" : "▸"}</span>
            <span className="font-semibold">{n.name}</span>
            <StatusBadge status={n.status} />
            {n.busy && <span className="rounded bg-blue-500/15 px-1.5 py-0.5 text-[10px] text-blue-300">busy</span>}
            <span className="mono text-[11px] text-[--color-dim]">{n.id}</span>
            <span className="flex-1" />
            <span className="text-[12px] text-[--color-dim]">
              {n.hardware.gpus.map((g) => `gpu${g.index}: ${g.model}`).join(" · ") || "no GPU"}
              {" · "}{n.hardware.cpu_cores}c · {fmtMb(n.hardware.mem_mb)} · {n.hardware.os?.split("-")[0]}
            </span>
            <span className="text-[11px] text-[--color-dim]">hb {fmtAgo(n.last_heartbeat_at)}</span>
          </button>
          {open === n.id && (
            <div className="border-t border-[--color-border]">
              <div className="grid grid-cols-2 gap-3 p-3 text-[12px] md:grid-cols-4">
                <div><span className="text-[--color-dim]">agent</span> v{n.agent_version}</div>
                <div><span className="text-[--color-dim]">driver</span> {n.hardware.driver_version || "-"}</div>
                <div><span className="text-[--color-dim]">cuda</span> {n.hardware.cuda_version || "-"}</div>
                <div><span className="text-[--color-dim]">labels</span> {n.labels.join(", ") || "-"}</div>
              </div>
              {n.slots.length > 0 && (
                <div className="px-3 pb-2">
                  <div className="mb-1 text-[10px] uppercase text-[--color-dim]">gpu slots</div>
                  <div className="flex gap-2">
                    {n.slots.map((s) => (
                      <span key={s.id} className={`mono rounded border px-2 py-1 text-[11px] ${s.owner_job_id
                        ? "border-blue-500/40 text-blue-300" : "border-[--color-border] text-[--color-dim]"}`}>
                        gpu{s.gpu_index} {s.owner_job_id ? `→ ${shortId(s.owner_job_id)}` : "free"}
                      </span>
                    ))}
                  </div>
                </div>
              )}
              <SnapshotPanel nodeId={n.id} />
            </div>
          )}
        </div>
      ))}
      {nodes?.length === 0 && (
        <Empty>no nodes registered — run <span className="mono">gpuctl agent</span> on a GPU host</Empty>
      )}
    </div>
  );
}
