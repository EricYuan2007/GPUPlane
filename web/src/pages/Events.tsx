import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, fmtTs, streamSse, type EventItem } from "../api";
import { ErrorBanner, Loading, usePollResult } from "../components/common";
import { FilterBar } from "../components/FilterBar";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { Button } from "../components/ui";

const TYPES = [
  "RUN_STARTED", "RUN_FINISHED", "JOB_QUEUED", "JOB_DISPATCHED", "JOB_LOST",
  "JOB_CANCELLED", "JOB_REQUEUED", "JOB_DISPATCH_FAILED", "PROCESS_EXITED",
  "CHECKPOINT_CREATED", "EVALUATION_FINISHED", "LOSS_NAN", "LOSS_SPIKE",
  "OVERFITTING_SUSPECTED", "OOM", "GPU_UNDERUTILIZED", "DISK_LOW",
  "AGENT_DISCONNECTED", "AGENT_RECONNECTED", "CUSTOM",
].map((t) => ({ value: t, label: t.toLowerCase().replaceAll("_", " ") }));

const SEVERITIES = ["info", "warning", "critical"].map((s) => ({ value: s, label: s }));
const LIMITS = ["50", "100", "200", "500"].map((l) => ({ value: l, label: `last ${l}` }));

const MAX_ROWS = 1000;

/** Global event log: filtered polling by default, SSE prepend in live mode. */
export function Events() {
  const [params, setParams] = useSearchParams();
  const severity = params.get("severity") ?? "";
  const type = params.get("type") ?? "";
  const entity = params.get("entity") ?? "";
  const limit = params.get("limit") ?? "100";
  const setParam = (k: string, v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set(k, v); else next.delete(k);
    setParams(next, { replace: true });
  };

  const [live, setLive] = useState(false);
  const [liveRows, setLiveRows] = useState<EventItem[]>([]);

  const query = useMemo(() => {
    const p = new URLSearchParams({ limit });
    if (severity) p.set("severity", severity);
    if (type) p.set("type", type);
    if (entity) {
      // entity id can be a run, job, or node id — the API filters per kind;
      // try all three and merge client-side
    }
    return p.toString();
  }, [severity, type, limit, entity]);

  const poll = usePollResult(async () => {
    if (!entity) return api.get<EventItem[]>(`/events?${query}`);
    // entity filter: the API takes one of run_id/job_id/node_id — query the
    // three and merge by id (entity ids are namespaced by prefix anyway)
    const [byRun, byJob, byNode] = await Promise.all([
      api.get<EventItem[]>(`/events?${query}&run_id=${entity}`),
      api.get<EventItem[]>(`/events?${query}&job_id=${entity}`),
      api.get<EventItem[]>(`/events?${query}&node_id=${entity}`),
    ]);
    const seen = new Map<string, EventItem>();
    for (const e of [...byRun, ...byJob, ...byNode]) seen.set(e.id, e);
    return [...seen.values()].sort((a, b) => b.ts - a.ts);
  }, live ? 60000 : 5000, [query, entity, live]);

  // live mode: SSE stream, prepend new events
  const liveRef = useRef<typeof liveRows>([]);
  liveRef.current = liveRows;
  useEffect(() => {
    if (!live) return;
    setLiveRows([]);
    const q = severity ? `?severity=${severity}` : "";
    const controller = new AbortController();
    void streamSse(`/events/stream${q}`, (data) => {
      try {
        const e = JSON.parse(data) as EventItem;
        if (type && e.type !== type) return;
        if (entity && e.run_id !== entity && e.job_id !== entity && e.node_id !== entity) return;
        setLiveRows((prev) => [e, ...prev].slice(0, MAX_ROWS));
      } catch { /* heartbeat / non-json */ }
    }, controller.signal).catch(() => { /* poll fallback remains active */ });
    return () => controller.abort();
  }, [live, severity, type, entity]);

  const rows = live ? liveRows : (poll.data ?? []);

  return (
    <div>
      <PageHeader title="Events" subtitle="everything the detectors and lifecycle emit"
        actions={(
          <Button variant={live ? "primary" : "ghost"} onClick={() => setLive(!live)}>
            {live ? "● live" : "○ live"}
          </Button>
        )} />
      <ErrorBanner error={poll.error} />
      <FilterBar
        filters={[
          { key: "severity", label: "severity", value: severity, options: SEVERITIES,
            onChange: (v) => setParam("severity", v) },
          { key: "type", label: "type", value: type, options: TYPES,
            onChange: (v) => setParam("type", v) },
          { key: "limit", label: "limit", value: limit, options: LIMITS,
            onChange: (v) => setParam("limit", v) },
        ]}
        search={entity} onSearch={(v) => setParam("entity", v)}
        searchPlaceholder="filter by run / job / node id…"
        count={rows.length} />
      {poll.loading && !poll.data && !live && <Loading />}
      <div className="rounded-lg border border-(--color-border) bg-(--color-panel)">
        {rows.map((e) => (
          <div key={e.id}
            className="flex h-8 items-center gap-2 border-b border-(--color-border-subtle) px-3 text-sm last:border-0">
            <StatusBadge status={e.severity} />
            <span className="mono w-48 shrink-0 truncate text-xs text-(--color-tertiary)">{e.type}</span>
            <span className="flex-1 truncate">
              {e.run_id
                ? <Link to={`/runs/${e.run_id}`} className="hover:text-(--color-accent)">{e.message}</Link>
                : e.job_id
                  ? <Link to={`/jobs/${e.job_id}`} className="hover:text-(--color-accent)">{e.message}</Link>
                  : e.message}
            </span>
            {e.node_id && (
              <Link to="/nodes" className="mono text-xs text-(--color-dim) hover:text-(--color-accent)">
                {e.node_id.slice(0, 12)}
              </Link>
            )}
            {e.step != null && <span className="mono text-xs text-(--color-tertiary)">step {e.step}</span>}
            <span className="text-xs text-(--color-tertiary)">{fmtTs(e.ts)}</span>
          </div>
        ))}
        {rows.length === 0 && (
          <div className="p-6 text-center text-xs text-(--color-tertiary)">
            {live ? "listening… new events appear here" : "no events match the filters"}
          </div>
        )}
      </div>
    </div>
  );
}
