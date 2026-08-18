import { useState } from "react";
import { Link } from "react-router-dom";
import { api, fmtMb, shortId, type Node, type NodeSnapshot } from "../api";
import { Empty, ErrorBanner, Loading, usePoll, usePollResult } from "../components/common";
import { NodeCard } from "../components/NodeCard";
import { PageHeader } from "../components/PageHeader";

function SnapshotPanel({ nodeId }: { nodeId: string }) {
  const snap = usePoll(() => api.get<NodeSnapshot>(`/nodes/${nodeId}/snapshot`), 5000, [nodeId]);
  const names = Object.keys(snap?.metrics ?? {}).sort();
  return (
    <div className="grid grid-cols-2 gap-2 p-3 md:grid-cols-4">
      {names.map((n) => (
        <div key={n} className="rounded bg-black/30 px-2 py-1.5">
          <div className="mono text-xs text-(--color-tertiary)">{n}</div>
          <div className="mono text-sm">
            {n.includes("_mb") ? fmtMb(snap!.metrics[n].value)
              : n.includes("percent") || n.includes("utilization") ? `${snap!.metrics[n].value.toFixed(1)}%`
              : snap!.metrics[n].value.toFixed(1)}
          </div>
        </div>
      ))}
      {!names.length && <div className="text-xs text-(--color-dim)">no metrics reported yet</div>}
    </div>
  );
}

function NodeDetail({ node }: { node: Node }) {
  return (
    <div>
      <div className="grid grid-cols-2 gap-3 p-3 text-sm md:grid-cols-4">
        <div><span className="text-(--color-dim)">agent</span> v{node.agent_version}</div>
        <div><span className="text-(--color-dim)">driver</span> {node.hardware.driver_version || "-"}</div>
        <div><span className="text-(--color-dim)">cuda</span> {node.hardware.cuda_version || "-"}</div>
        <div><span className="text-(--color-dim)">labels</span> {node.labels.join(", ") || "-"}</div>
      </div>
      {node.slots.length > 0 && (
        <div className="px-3 pb-2">
          <div className="mb-1 text-xs uppercase text-(--color-tertiary)">gpu slots</div>
          <div className="flex flex-wrap gap-2">
            {node.slots.map((s) => (
              <span key={s.id} className={`mono rounded border px-2 py-1 text-xs ${s.owner_job_id
                ? "border-(--color-info)/40 text-(--color-info)" : "border-(--color-border) text-(--color-dim)"}`}>
                gpu{s.gpu_index}{" "}
                {s.owner_job_id
                  ? <Link to={`/jobs/${s.owner_job_id}`} className="hover:underline">→ {shortId(s.owner_job_id)}</Link>
                  : "free"}
              </span>
            ))}
          </div>
        </div>
      )}
      <SnapshotPanel nodeId={node.id} />
    </div>
  );
}

export function Nodes() {
  const nodesR = usePollResult(() => api.get<Node[]>("/nodes"), 5000);
  const [open, setOpen] = useState<string | null>(null);
  const nodes = nodesR.data;

  return (
    <div className="flex flex-col gap-3">
      <PageHeader title="Nodes" subtitle={`${nodes?.filter((n) => n.status === "ONLINE").length ?? 0} online`} />
      <ErrorBanner error={nodesR.error} />
      {nodesR.loading && !nodes && <Loading />}
      <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
        {nodes?.map((n) => (
          <NodeCard key={n.id} node={n} expanded={open === n.id}
            onToggle={() => setOpen(open === n.id ? null : n.id)}>
            <NodeDetail node={n} />
          </NodeCard>
        ))}
      </div>
      {nodes?.length === 0 && (
        <Empty>no nodes registered — run <span className="mono">gpuctl agent</span> on a GPU host</Empty>
      )}
    </div>
  );
}
