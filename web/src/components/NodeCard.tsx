import { type ReactNode } from "react";
import { api, fmtAgo, fmtMb, shortId, type Node, type NodeMetricsResp } from "../api";
import { usePoll } from "./common";
import { Sparkline } from "./Sparkline";
import { StatusBadge } from "./StatusBadge";

/** Horizontal utilization bar: green <60%, amber <85%, red above. */
export function Meter({ label, pct, detail }: { label: string; pct: number | null; detail: string }) {
  const p = pct == null ? 0 : Math.min(100, Math.max(0, pct));
  const color = pct == null ? "#555" : p < 60 ? "#4cc38a" : p < 85 ? "#e5c07b" : "#e06c75";
  return (
    <div>
      <div className="flex items-baseline justify-between text-xs uppercase text-(--color-tertiary)">
        <span>{label}</span>
        <span className="mono normal-case">{detail}</span>
      </div>
      <div className="mt-0.5 h-1.5 overflow-hidden rounded bg-black/40">
        <div className="h-full rounded transition-all" style={{ width: `${p}%`, background: color }} />
      </div>
    </div>
  );
}

/** Fleet node card shared by Dashboard and Nodes: per-GPU sparkline + VRAM
 *  meter, CPU/mem row, heartbeat. `children` renders as an expandable detail
 *  area (Nodes page passes slot chips + snapshot). */
export function NodeCard({ node, expanded, onToggle, children }: {
  node: Node;
  expanded?: boolean;
  onToggle?: () => void;
  children?: ReactNode;
}) {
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
    <div className="rounded-lg border border-(--color-border) bg-(--color-panel)">
      <div className={`p-3 ${onToggle ? "cursor-pointer" : ""}`} onClick={onToggle}>
        <div className="flex items-center gap-2">
          {onToggle && <span className="text-xs text-(--color-tertiary)">{expanded ? "▾" : "▸"}</span>}
          <span className="font-semibold">{node.name}</span>
          <StatusBadge status={node.status} />
          {node.busy && <span className="rounded bg-(--color-info)/15 px-1.5 py-0.5 text-xs text-(--color-info)">busy</span>}
          <span className="ml-auto mono text-xs text-(--color-tertiary)">{shortId(node.id)}</span>
        </div>
        <div className="mt-1 text-xs text-(--color-dim)">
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
                  <div className="text-xs uppercase text-(--color-tertiary)">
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
              <div className="text-xs uppercase text-(--color-tertiary)">
                cpu {cpuUtil != null ? `${cpuUtil.toFixed(0)}%` : "—"}
              </div>
              <Sparkline values={sparkOf("cpu.utilization")} max={100} color="#5ea6ff" />
            </div>
            <div className="flex-1 pb-0.5">
              <Meter label="mem" pct={memPct}
                detail={memUsed != null ? `${fmtMb(memUsed)} / ${fmtMb(node.hardware.mem_mb)}` : "—"} />
            </div>
            <div className="pb-0.5 text-xs text-(--color-tertiary)">hb {fmtAgo(node.last_heartbeat_at)}</div>
          </div>
        </div>
      </div>
      {expanded && children && (
        <div className="border-t border-(--color-border)">{children}</div>
      )}
    </div>
  );
}
