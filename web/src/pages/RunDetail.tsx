import { useMemo } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  api, fmtAgo, fmtBytes, fmtTs, shortId,
  type Checkpoint, type EventItem, type MetricsResp, type Run, type RunSummary,
} from "../api";
import { MetricChart } from "../components/MetricChart";
import { StatusBadge } from "../components/StatusBadge";
import { Empty, StatCard, usePoll } from "../components/common";

const TABS = ["Overview", "Metrics", "Events", "Checkpoints"] as const;

const CHART_COLORS = ["#4cc38a", "#5ea6ff", "#f2cc60", "#ff7a90", "#b58cff", "#5ed4d4", "#ffa561", "#8fd460"];

function Overview({ run, summary }: { run: Run; summary: RunSummary | null }) {
  const p = summary?.progress ?? {};
  return (
    <div className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatCard label="status" value={<StatusBadge status={summary?.status ?? run.status} />} />
        <StatCard label="step" value={p.step ?? "-"}
          sub={p.max_steps ? `of ${p.max_steps} (${p.percent ?? 0}%)` : undefined} />
        <StatCard label="epoch" value={p.epoch ?? "-"} />
        <StatCard label="updated" value={fmtAgo(summary?.updated_at)} />
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
          <h3 className="mb-2 text-xs font-semibold uppercase text-[--color-dim]">latest / trend / best</h3>
          <table className="w-full text-[12px]">
            <thead className="text-[10px] uppercase text-[--color-dim]">
              <tr><th className="py-1 text-left">metric</th><th className="text-right">latest</th>
                <th className="text-right">trend</th><th className="text-right">best</th><th className="text-right">@step</th></tr>
            </thead>
            <tbody>
              {Object.entries(summary?.latest ?? {}).map(([name, v]) => {
                const best = summary?.best?.[name];
                const trend = summary?.trend?.[name];
                return (
                  <tr key={name} className="border-t border-[--color-border]">
                    <td className="mono py-1">{name}</td>
                    <td className="mono py-1 text-right">
                      {v == null ? <span className="text-red-400">non-finite</span> : v.toPrecision(5)}
                    </td>
                    <td className={`py-1 text-right ${trend === "decreasing" ? "text-[--color-accent]" : trend === "increasing" ? "text-amber-300" : "text-[--color-dim]"}`}>
                      {trend ?? "-"}</td>
                    <td className="mono py-1 text-right">{best ? best.value.toPrecision(5) : "-"}</td>
                    <td className="mono py-1 text-right text-[--color-dim]">{best?.step ?? "-"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {!Object.keys(summary?.latest ?? {}).length && <Empty>no metrics yet</Empty>}
        </div>

        <div className="flex flex-col gap-4">
          <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
            <h3 className="mb-2 text-xs font-semibold uppercase text-[--color-dim]">health</h3>
            {(summary?.health?.warnings ?? []).length === 0
              ? <div className="text-[12px] text-[--color-accent]">no warnings</div>
              : summary?.health?.warnings?.map((w, i) => (
                <div key={i} className="py-0.5 text-[12px] text-amber-300">⚠ {w}</div>
              ))}
          </div>
          <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
            <h3 className="mb-2 text-xs font-semibold uppercase text-[--color-dim]">config</h3>
            <pre className="mono scroll-thin max-h-40 overflow-auto text-[11px] text-[--color-dim]">
              {JSON.stringify(run.config, null, 2)}
            </pre>
          </div>
          {run.env_snapshot && (
            <div className="rounded border border-[--color-border] bg-[--color-panel] p-3">
              <h3 className="mb-2 text-xs font-semibold uppercase text-[--color-dim]">env snapshot</h3>
              <pre className="mono scroll-thin max-h-40 overflow-auto text-[11px] text-[--color-dim]">
                {JSON.stringify(run.env_snapshot, null, 2)}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function Metrics({ run }: { run: Run }) {
  const live = run.status === "RUNNING";
  const data = usePoll(
    () => api.get<MetricsResp>(`/runs/${run.id}/metrics`),
    live ? 5000 : 60000, [run.id, live]);
  const names = Object.keys(data?.series ?? {}).sort();
  return (
    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
      {names.map((name, i) => (
        <div key={name} className="rounded border border-[--color-border] bg-[--color-panel] p-3">
          <div className="mb-1 flex items-baseline gap-2">
            <span className="mono text-[12px] font-semibold" style={{ color: CHART_COLORS[i % CHART_COLORS.length] }}>{name}</span>
            <span className="mono text-[11px] text-[--color-dim]">
              {data?.series[name]?.length ?? 0} pts{live && " · auto-refresh"}
            </span>
          </div>
          <MetricChart points={data?.series[name] ?? []} color={CHART_COLORS[i % CHART_COLORS.length]} label={name} />
        </div>
      ))}
      {!names.length && <Empty>no metrics — log with the SDK or write TensorBoard events</Empty>}
    </div>
  );
}

function Events({ run }: { run: Run }) {
  const events = usePoll(() => api.get<EventItem[]>(`/events?run_id=${run.id}&limit=100`), 5000, [run.id]);
  return (
    <div className="rounded border border-[--color-border] bg-[--color-panel] p-2">
      {events?.map((e) => (
        <div key={e.id} className="flex items-center gap-2 border-b border-[--color-border] py-1.5 text-[12px] last:border-0">
          <StatusBadge status={e.severity} />
          <span className="mono w-44 shrink-0 text-[10px] text-[--color-dim]">{e.type}</span>
          <span className="flex-1">{e.message}</span>
          {e.step != null && <span className="mono text-[10px] text-[--color-dim]">step {e.step}</span>}
          <span className="text-[10px] text-[--color-dim]">{fmtTs(e.ts)}</span>
        </div>
      ))}
      {events?.length === 0 && <Empty>no events</Empty>}
    </div>
  );
}

function Checkpoints({ run }: { run: Run }) {
  const ckpts = usePoll(() => api.get<Checkpoint[]>(`/runs/${run.id}/checkpoints`), 8000, [run.id]);
  return (
    <div className="overflow-x-auto rounded border border-[--color-border] bg-[--color-panel]">
      <table className="w-full text-left text-[12px]">
        <thead className="text-[10px] uppercase text-[--color-dim]">
          <tr className="border-b border-[--color-border]">
            <th className="px-2 py-2">id</th><th className="px-2 py-2">step</th><th className="px-2 py-2">epoch</th>
            <th className="px-2 py-2">size</th><th className="px-2 py-2">path</th><th className="px-2 py-2">registered</th>
          </tr>
        </thead>
        <tbody>
          {ckpts?.map((c) => (
            <tr key={c.id} className="border-t border-[--color-border]">
              <td className="mono px-2 py-1.5 text-[--color-accent]">{shortId(c.id)}</td>
              <td className="mono px-2 py-1.5">{c.step ?? "-"}</td>
              <td className="mono px-2 py-1.5">{c.epoch ?? "-"}</td>
              <td className="px-2 py-1.5">{fmtBytes(c.size_bytes)}</td>
              <td className="mono max-w-[420px] truncate px-2 py-1.5 text-[--color-dim]">{c.path}</td>
              <td className="px-2 py-1.5 text-[--color-dim]">{fmtTs(c.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {ckpts?.length === 0 && <Empty>no checkpoints discovered</Empty>}
    </div>
  );
}

export function RunDetail() {
  const { id = "" } = useParams();
  // tab lives in the URL (?tab=Metrics) so views are shareable/bookmarkable
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get("tab") ?? "Overview";
  const tab: (typeof TABS)[number] = (TABS as readonly string[]).includes(tabParam)
    ? (tabParam as (typeof TABS)[number]) : "Overview";
  const setTab = (t: (typeof TABS)[number]) =>
    setSearchParams(t === "Overview" ? {} : { tab: t }, { replace: true });
  const run = usePoll(() => api.get<Run>(`/runs/${id}`), 5000, [id]);
  const summary = usePoll(() => api.get<RunSummary>(`/runs/${id}/summary`), 5000, [id]);
  const merged = useMemo(() => summary ?? run?.summary ?? null, [summary, run]);

  if (!run) return <div className="text-[--color-dim]">loading…</div>;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center gap-3">
        {run.job_id && <Link to={`/jobs/${run.job_id}`} className="text-[--color-dim] hover:text-[--color-fg]">← job</Link>}
        <h1 className="text-lg font-semibold">{run.name || run.id}</h1>
        <StatusBadge status={run.status} pulse />
        <span className="mono text-[11px] text-[--color-dim]">{run.source}</span>
        <span className="mono text-[12px] text-[--color-dim]">{run.id}</span>
      </div>

      <div className="flex gap-1 border-b border-[--color-border]">
        {TABS.map((t) => (
          <button key={t} onClick={() => setTab(t)}
            className={`px-3 py-1.5 text-sm ${tab === t
              ? "border-b-2 border-[--color-accent] text-[--color-fg]"
              : "text-[--color-dim] hover:text-[--color-fg]"}`}>
            {t}
          </button>
        ))}
      </div>

      {tab === "Overview" && <Overview run={run} summary={merged} />}
      {tab === "Metrics" && <Metrics run={run} />}
      {tab === "Events" && <Events run={run} />}
      {tab === "Checkpoints" && <Checkpoints run={run} />}
    </div>
  );
}
