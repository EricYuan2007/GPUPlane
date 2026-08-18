const COLORS: Record<string, string> = {
  CREATED: "bg-zinc-500/15 text-zinc-400 border-zinc-500/40",
  QUEUED: "bg-zinc-500/15 text-zinc-300 border-zinc-500/40",
  DISPATCHING: "bg-blue-500/15 text-blue-300 border-blue-500/40",
  RUNNING: "bg-green-500/15 text-green-300 border-green-500/40",
  SUCCEEDED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  FAILED: "bg-red-500/15 text-red-300 border-red-500/40",
  CANCELLED: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  LOST: "bg-purple-500/15 text-purple-300 border-purple-500/40",
  IMPORTED: "bg-cyan-500/15 text-cyan-300 border-cyan-500/40",
  ONLINE: "bg-green-500/15 text-green-300 border-green-500/40",
  OFFLINE: "bg-zinc-500/15 text-zinc-400 border-zinc-500/40",
  UNHEALTHY: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  info: "bg-blue-500/15 text-blue-300 border-blue-500/40",
  warning: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  critical: "bg-red-500/15 text-red-300 border-red-500/40",
};

export function StatusBadge({ status, pulse }: { status: string; pulse?: boolean }) {
  const cls = COLORS[status] ?? COLORS.CREATED;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded border px-1.5 py-0.5 text-[11px] font-medium ${cls}`}>
      {(status === "RUNNING" || pulse) && (
        <span className="h-1.5 w-1.5 rounded-full bg-current animate-pulse-dot" />
      )}
      {status}
    </span>
  );
}
