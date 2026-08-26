import { Fragment, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  api, fmtAgo, fmtBytes, fmtTs, shortId,
  type Checkpoint, type CheckpointRecommendation, type Evaluation,
  type EventItem, type FailureExplanation, type Run, type RunSummary,
} from "../api";
import { ChartPanel } from "../components/chart/ChartPanel";
import { colorOf } from "../components/chart/palette";
import { LogView } from "../components/LogView";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { Empty, StatCard, usePoll } from "../components/common";
import { Badge, Button, CardSection, INPUT } from "../components/ui";
import { useAuthScope } from "../hooks/useAuthScope";
import { useLiveMetrics } from "../hooks/useLiveMetrics";

const TABS = ["Overview", "Metrics", "Events", "Checkpoints", "Evaluations"] as const;

/** Failure diagnosis card: likely cause + evidence + suggested fixes (read BEFORE retrying). */
function FailureCard({ run }: { run: Run }) {
  const explanation = usePoll(
    () =>
      api.get<FailureExplanation>(`/runs/${run.id}/failure`).catch(() => null),
    30000,
    [run.id],
  );
  if (!explanation) return null;
  return (
    <div className="rounded-lg border border-(--color-danger)/40 bg-(--color-danger)/10 px-4 py-3">
      <div className="flex items-center gap-2">
        <Badge variant="danger">failure diagnosis</Badge>
        <span className="font-semibold text-(--color-danger)">{explanation.likely_cause}</span>
        {explanation.exit_code != null && (
          <span className="mono text-xs text-(--color-dim)">exit code {explanation.exit_code}</span>
        )}
      </div>
      {explanation.evidence.length > 0 && (
        <ul className="mt-2 list-inside list-disc text-xs text-(--color-dim)">
          {explanation.evidence.map((e, i) => <li key={i}>{e}</li>)}
        </ul>
      )}
      {explanation.suggested_fixes.length > 0 && (
        <div className="mt-2">
          <div className="text-xs font-semibold uppercase text-(--color-warning)">suggested fixes</div>
          <ul className="mt-0.5 list-inside list-disc text-xs text-(--color-fg)">
            {explanation.suggested_fixes.map((f, i) => <li key={i}>{f}</li>)}
          </ul>
          <p className="mt-1 text-xs text-(--color-tertiary)">
            fix the config before retrying — an unchanged retry fails the same way
          </p>
        </div>
      )}
    </div>
  );
}

/** Live primary-metric chart for RUNNING runs (SSE-fed) + progress. */
function LiveOverview({ run, summary }: { run: Run; summary: RunSummary | null }) {
  const defs = usePoll(
    () =>
      api.get<{ name: string; is_primary: boolean }[]>(
        `/metric-definitions${run.experiment_id ? `?experiment_id=${run.experiment_id}` : ""}`,
      ),
    60000,
    [run.experiment_id],
  ) ?? [];
  const primary = defs.find((d) => d.is_primary)?.name
    ?? Object.keys(summary?.latest ?? {}).sort()[0]
    ?? null;

  const live = useLiveMetrics([run.id], primary ? [primary] : [], {
    runningIds: run.status === "RUNNING" ? [run.id] : [],
  });
  const points = primary ? live.data[run.id]?.[primary] ?? [] : [];
  const events = usePoll(
    () => api.get<EventItem[]>(`/events?run_id=${run.id}&limit=10`),
    5000,
    [run.id],
  ) ?? [];
  const [showLogs, setShowLogs] = useState(false);

  const pct = summary?.progress?.percent;
  const running = run.status === "RUNNING";
  return (
    <div className="flex flex-col gap-4">
      {running && (
        <div>
          <div className={`flex items-baseline gap-2 ${pct != null ? "mb-1" : ""}`}>
            {pct != null && <span className="text-lg font-semibold">{Math.round(pct)}%</span>}
            <span className="mono text-xs text-(--color-dim)">
              step {summary?.progress?.step ?? "?"}
              {summary?.progress?.max_steps ? ` / ${summary.progress.max_steps}` : ""}
              {summary?.progress?.epoch != null ? ` · epoch ${summary.progress.epoch}` : ""}
            </span>
            <span className="ml-auto text-xs text-(--color-success)">
              <span className="mr-1 inline-block h-1.5 w-1.5 rounded-full bg-current animate-pulse-dot" />
              live
            </span>
          </div>
          {pct != null && (
            <div className="h-2 overflow-hidden rounded-full bg-(--color-border)">
              <div
                className="h-full rounded-full bg-(--color-accent) transition-[width] duration-500"
                style={{ width: `${Math.max(0, Math.min(100, pct))}%` }}
              />
            </div>
          )}
        </div>
      )}

      {primary && (
        points.length > 0
          ? (
            <ChartPanel
              title={
                <span>
                  {primary}
                  {defs.find((d) => d.is_primary)?.name === primary && (
                    <span className="ml-1.5 text-(--color-warning)" title="primary metric">★</span>
                  )}
                </span>
              }
              series={[{ id: run.id, label: run.name || shortId(run.id), color: colorOf(run.id), points }]}
              defaultSmoothing={0.6}
            />
          )
          : <Empty>waiting for the first {primary} point…</Empty>
      )}

      {events.length > 0 && (
        <CardSection title="recent events">
          {events.slice(0, 10).map((e) => (
            <div key={e.id}
              className="flex items-center gap-2 border-b border-(--color-border-subtle) py-1 text-sm last:border-0">
              <StatusBadge status={e.severity} />
              <span className="mono w-40 shrink-0 truncate text-xs text-(--color-tertiary)">{e.type}</span>
              <span className="flex-1 truncate">{e.message}</span>
              <span className="text-xs text-(--color-tertiary)">{fmtAgo(e.ts)}</span>
            </div>
          ))}
        </CardSection>
      )}

      {run.job_id && (
        <CardSection
          title="logs"
          extra={
            <Button onClick={() => setShowLogs((v) => !v)}>
              {showLogs ? "hide" : "show live tail"}
            </Button>
          }
        >
          {showLogs
            ? <LogView jobId={run.job_id} running={run.status === "RUNNING"} />
            : <div className="text-xs text-(--color-tertiary)">collapsed — expand to tail stdout/stderr</div>}
        </CardSection>
      )}
    </div>
  );
}

function Overview({ run, summary }: { run: Run; summary: RunSummary | null }) {
  const p = summary?.progress ?? {};
  return (
    <div className="flex flex-col gap-4">
      {(run.status === "FAILED" || run.status === "LOST") && <FailureCard run={run} />}
      {run.status === "RUNNING" && <LiveOverview run={run} summary={summary} />}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <StatCard label="status" value={<StatusBadge status={summary?.status ?? run.status} />} />
        <StatCard label="step" value={p.step ?? "-"}
          sub={p.max_steps ? `of ${p.max_steps} (${p.percent ?? 0}%)` : undefined} />
        <StatCard label="epoch" value={p.epoch ?? "-"} />
        <StatCard label="updated" value={fmtAgo(summary?.updated_at)} />
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <CardSection title="latest / trend / best">
          <table className="w-full text-sm">
            <thead className="text-xs uppercase text-(--color-dim)">
              <tr><th className="py-1 text-left">metric</th><th className="text-right">latest</th>
                <th className="text-right">trend</th><th className="text-right">best</th><th className="text-right">@step</th></tr>
            </thead>
            <tbody>
              {Object.entries(summary?.latest ?? {}).map(([name, v]) => {
                const best = summary?.best?.[name];
                const trend = summary?.trend?.[name];
                return (
                  <tr key={name} className="border-t border-(--color-border-subtle)">
                    <td className="mono py-1">{name}</td>
                    <td className="mono py-1 text-right">
                      {v == null ? <span className="text-(--color-danger)">non-finite</span> : v.toPrecision(5)}
                    </td>
                    <td className={`py-1 text-right ${trend === "decreasing" ? "text-(--color-accent)" : trend === "increasing" ? "text-(--color-warning)" : "text-(--color-dim)"}`}>
                      {trend ?? "-"}</td>
                    <td className="mono py-1 text-right">{best ? best.value.toPrecision(5) : "-"}</td>
                    <td className="mono py-1 text-right text-(--color-dim)">{best?.step ?? "-"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {!Object.keys(summary?.latest ?? {}).length && <Empty>no metrics yet</Empty>}
        </CardSection>

        <div className="flex flex-col gap-4">
          <CardSection title="health">
            {(summary?.health?.warnings ?? []).length === 0
              ? <div className="text-sm text-(--color-success)">no warnings</div>
              : summary?.health?.warnings?.map((w, i) => (
                <div key={i} className="py-0.5 text-sm text-(--color-warning)">
                  ⚠ {w.message} <span className="text-xs text-(--color-dim)">({w.type})</span>
                </div>
              ))}
          </CardSection>
          <CardSection title="config">
            <pre className="mono scroll-thin max-h-40 overflow-auto text-xs text-(--color-dim)">
              {JSON.stringify(run.config, null, 2)}
            </pre>
          </CardSection>
          {run.env_snapshot && (
            <CardSection title="env snapshot">
              <pre className="mono scroll-thin max-h-40 overflow-auto text-xs text-(--color-dim)">
                {JSON.stringify(run.env_snapshot, null, 2)}
              </pre>
            </CardSection>
          )}
        </div>
      </div>
    </div>
  );
}

function Metrics({ run }: { run: Run }) {
  const live = run.status === "RUNNING";
  const names = useMemo(
    () => Object.keys(run.summary?.latest ?? {}).sort(),
    [run.summary],
  );
  const data = useLiveMetrics([run.id], names, { runningIds: live ? [run.id] : [] });
  return (
    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
      {names.map((name) => (
        <ChartPanel
          key={name}
          title={name}
          height={220}
          series={[{
            id: name,
            label: name,
            color: colorOf(name),
            points: data.data[run.id]?.[name] ?? [],
          }]}
          defaultSmoothing={0.6}
        />
      ))}
      {!names.length && <Empty>no metrics — log with the SDK or write TensorBoard events</Empty>}
    </div>
  );
}

function Events({ run }: { run: Run }) {
  const events = usePoll(() => api.get<EventItem[]>(`/events?run_id=${run.id}&limit=100`), 5000, [run.id]);
  return (
    <div className="rounded-lg border border-(--color-border) bg-(--color-panel) p-2">
      {events?.map((e) => (
        <div key={e.id} className="flex items-center gap-2 border-b border-(--color-border-subtle) py-1 text-sm last:border-0">
          <StatusBadge status={e.severity} />
          <span className="mono w-44 shrink-0 text-xs text-(--color-tertiary)">{e.type}</span>
          <span className="flex-1">{e.message}</span>
          {e.step != null && <span className="mono text-xs text-(--color-tertiary)">step {e.step}</span>}
          <span className="text-xs text-(--color-tertiary)">{fmtTs(e.ts)}</span>
        </div>
      ))}
      {events?.length === 0 && <Empty>no events</Empty>}
    </div>
  );
}

/** Best-checkpoint banner: run-level recommendation, plus experiment-level when grouped. */
function RecommendBanner({ run }: { run: Run }) {
  const [rec, setRec] = useState<CheckpointRecommendation | null>(null);
  const [expRec, setExpRec] = useState<CheckpointRecommendation | null>(null);
  // 404 (no primary metric / no evaluated checkpoints) is normal -> null
  usePoll(() =>
    api.get<CheckpointRecommendation>(`/checkpoints:recommend?run_id=${run.id}`)
      .then((r) => { setRec(r); return null; })
      .catch(() => { setRec(null); return null; }), 15000, [run.id]);
  usePoll(() => {
    if (!run.experiment_id) return Promise.resolve(null);
    return api.get<CheckpointRecommendation>(`/checkpoints:recommend?experiment_id=${run.experiment_id}`)
      .then((r) => { setExpRec(r); return null; })
      .catch(() => { setExpRec(null); return null; });
  }, 15000, [run.experiment_id]);

  if (!rec && !expRec) return null;
  const fmt = (r: CheckpointRecommendation) =>
    `${r.metric}=${r.value.toPrecision(5)}${r.step != null ? ` @ step ${r.step}` : ""} (${r.direction})`;
  const evidence = (r: CheckpointRecommendation) => r.source === "evaluation"
    ? "held-out evaluation"
    : "training metric fallback — evaluate before selecting";
  return (
    <div className="mb-3 flex flex-col gap-1 rounded-lg border border-(--color-accent)/40 bg-(--color-accent)/10 px-3 py-2 text-sm">
      {rec && (
        <div>
          <span className="font-semibold text-(--color-accent)">recommended for this run:</span>{" "}
          <span className="mono">{shortId(rec.checkpoint_id)}</span> {fmt(rec)}
          <span className={rec.source === "evaluation" ? "ml-2 text-(--color-dim)" : "ml-2 text-(--color-warning)"}>
            [{evidence(rec)}]
          </span>
        </div>
      )}
      {expRec && expRec.checkpoint_id !== rec?.checkpoint_id && (
        <div className="text-(--color-dim)">
          <span className="font-semibold">experiment best:</span>{" "}
          <span className="mono">{shortId(expRec.checkpoint_id)}</span> {fmt(expRec)}
          <span className={expRec.source === "evaluation" ? "ml-2" : "ml-2 text-(--color-warning)"}>
            [{evidence(expRec)}]
          </span>
          <Link to={`/runs/${expRec.run_id}`} className="ml-2 text-(--color-accent) hover:underline">(from another run)</Link>
        </div>
      )}
    </div>
  );
}

/** Inline evaluate form for one checkpoint row. */
function EvaluateForm({ ckpt, onDone }: { ckpt: Checkpoint; onDone: () => void }) {
  const [command, setCommand] = useState("");
  const [suite, setSuite] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <form className="flex flex-wrap items-center gap-2 py-1"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError("");
        try {
          const cmd = command.match(/(?:[^\s"]+|"[^"]*")+/g)?.map((s) => s.replace(/^"|"$/g, "")) ?? [];
          if (!cmd.length) throw new Error("command is empty");
          await api.post(`/checkpoints/${ckpt.id}/evaluations`, { command: cmd, suite });
          onDone();
        } catch (err) {
          setError(err instanceof Error ? err.message : String(err));
        } finally {
          setBusy(false);
        }
      }}>
      <input className={`${INPUT} mono flex-1`} value={command} onChange={(e) => setCommand(e.target.value)}
        placeholder='eval command, e.g. python eval.py  (gets GPUCTL_EVAL_CHECKPOINT)' />
      <input className={`${INPUT} w-32`} value={suite} onChange={(e) => setSuite(e.target.value)}
        placeholder="suite" />
      <Button variant="primary" disabled={busy}>{busy ? "queuing…" : "queue eval"}</Button>
      {error && <span className="text-xs text-(--color-danger)">{error}</span>}
    </form>
  );
}

function Checkpoints({ run }: { run: Run }) {
  const [epoch, setEpoch] = useState(0);
  const ckpts = usePoll(() => api.get<Checkpoint[]>(`/runs/${run.id}/checkpoints`), 8000, [run.id, epoch]);
  const evals = usePoll(() => api.get<Evaluation[]>(`/evaluations?run_id=${run.id}`), 8000, [run.id, epoch]) ?? [];
  const [evalFor, setEvalFor] = useState<string | null>(null);

  const evalsByCkpt = useMemo(() => {
    const m = new Map<string, Evaluation[]>();
    for (const e of evals) {
      m.set(e.checkpoint_id, [...(m.get(e.checkpoint_id) ?? []), e]);
    }
    return m;
  }, [evals]);

  return (
    <div>
      <RecommendBanner run={run} />
      <div className="overflow-x-auto rounded-lg border border-(--color-border) bg-(--color-panel)">
        <table className="w-full text-left text-sm">
          <thead className="text-xs uppercase text-(--color-dim)">
            <tr className="border-b border-(--color-border)">
              <th className="px-2 py-1.5">id</th><th className="px-2 py-1.5">step</th>
              <th className="px-2 py-1.5">epoch</th><th className="px-2 py-1.5">size</th>
              <th className="px-2 py-1.5">path</th><th className="px-2 py-1.5">evaluations</th>
              <th className="px-2 py-1.5">registered</th><th className="px-2 py-1.5" />
            </tr>
          </thead>
          <tbody>
            {ckpts?.map((c) => {
              const evs = evalsByCkpt.get(c.id) ?? [];
              return (
                <Fragment key={c.id}>
                  <tr className="h-8 border-t border-(--color-border-subtle) first:border-0">
                    <td className="mono px-2 py-1 text-xs text-(--color-accent)">{shortId(c.id)}</td>
                    <td className="mono px-2 py-1">{c.step ?? "-"}</td>
                    <td className="mono px-2 py-1">{c.epoch ?? "-"}</td>
                    <td className="px-2 py-1">{fmtBytes(c.size_bytes)}</td>
                    <td className="mono max-w-[420px] truncate px-2 py-1 text-(--color-dim)">{c.path}</td>
                    <td className="px-2 py-1 text-xs">
                      {evs.length === 0 ? <span className="text-(--color-tertiary)">—</span>
                        : evs.map((e) => (
                          <span key={e.id} className="mr-2">
                            <StatusBadge status={e.status} />
                          </span>
                        ))}
                    </td>
                    <td className="px-2 py-1 text-xs text-(--color-dim)">{fmtTs(c.created_at)}</td>
                    <td className="px-2 py-1">
                      <Button onClick={() => setEvalFor(evalFor === c.id ? null : c.id)}>
                        {evalFor === c.id ? "close" : "evaluate"}
                      </Button>
                    </td>
                  </tr>
                  {evalFor === c.id && (
                    <tr className="border-t border-(--color-border-subtle) bg-(--color-panel2)/40">
                      <td colSpan={8} className="px-2 py-1">
                        <EvaluateForm ckpt={c} onDone={() => { setEvalFor(null); setEpoch((e) => e + 1); }} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
        {ckpts?.length === 0 && <Empty>no checkpoints discovered</Empty>}
      </div>
    </div>
  );
}

function Evaluations({ run }: { run: Run }) {
  const evals = usePoll(() => api.get<Evaluation[]>(`/evaluations?run_id=${run.id}`), 8000, [run.id]);
  const ckpts = usePoll(() => api.get<Checkpoint[]>(`/runs/${run.id}/checkpoints`), 30000, [run.id]) ?? [];
  const stepOf = useMemo(() => new Map(ckpts.map((c) => [c.id, c.step])), [ckpts]);
  return (
    <div className="overflow-x-auto rounded-lg border border-(--color-border) bg-(--color-panel)">
      <table className="w-full text-left text-sm">
        <thead className="text-xs uppercase text-(--color-dim)">
          <tr className="border-b border-(--color-border)">
            <th className="px-2 py-1.5">id</th><th className="px-2 py-1.5">ckpt step</th>
            <th className="px-2 py-1.5">status</th><th className="px-2 py-1.5">metrics</th>
            <th className="px-2 py-1.5">suite</th><th className="px-2 py-1.5">runtime</th>
            <th className="px-2 py-1.5">created</th><th className="px-2 py-1.5">job</th>
          </tr>
        </thead>
        <tbody>
          {evals?.map((e) => (
            <tr key={e.id} className="h-8 border-t border-(--color-border-subtle) first:border-0">
              <td className="mono px-2 py-1 text-xs text-(--color-accent)">{shortId(e.id)}</td>
              <td className="mono px-2 py-1">{stepOf.get(e.checkpoint_id) ?? "—"}</td>
              <td className="px-2 py-1"><StatusBadge status={e.status} /></td>
              <td className="mono px-2 py-1 text-xs">
                {Object.entries(e.metrics).map(([k, v]) => `${k}=${v.toPrecision(4)}`).join("  ") || "—"}
              </td>
              <td className="px-2 py-1 text-xs text-(--color-dim)">{e.suite || "—"}</td>
              <td className="mono px-2 py-1 text-xs text-(--color-dim)">
                {e.runtime_s != null ? `${e.runtime_s.toFixed(0)}s` : "—"}
              </td>
              <td className="px-2 py-1 text-xs text-(--color-dim)">{fmtTs(e.created_at)}</td>
              <td className="px-2 py-1 text-xs">
                {e.job_id && <Link to={`/jobs/${e.job_id}`} className="mono text-(--color-accent) hover:underline">{shortId(e.job_id)}</Link>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {evals?.length === 0 && (
        <Empty>no evaluations yet — queue one from the Checkpoints tab</Empty>
      )}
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
  const [epoch, setEpoch] = useState(0);
  const run = usePoll(() => api.get<Run>(`/runs/${id}`), 5000, [id, epoch]);
  const summary = usePoll(() => api.get<RunSummary>(`/runs/${id}/summary`), 5000, [id, epoch]);
  const merged = useMemo(() => summary ?? run?.summary ?? null, [summary, run]);
  const { canWrite } = useAuthScope();

  const act = async (action: "cancel" | "retry") => {
    if (!run?.job_id) return;
    if (action === "cancel" && !window.confirm(`cancel job ${shortId(run.job_id)}? this kills the training process.`)) {
      return;
    }
    await api.post(`/jobs/${run.job_id}/${action}`).catch(() => {});
    setEpoch((e) => e + 1);
  };

  if (!run) return <div className="text-(--color-dim)">loading…</div>;
  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        breadcrumbs={[
          { label: "Runs", to: "/runs" },
          ...(run.experiment_id
            ? [{ label: "experiment", to: `/experiments/${run.experiment_id}` }]
            : []),
          { label: run.name || shortId(run.id) },
        ]}
        title={run.name || run.id}
        subtitle={run.source}
        status={run.status}
        id={run.id}
        actions={<>
          {canWrite && run.job_id && (run.status === "RUNNING" || run.status === "QUEUED") && (
            <Button variant="danger" onClick={() => act("cancel")}>cancel</Button>
          )}
          {canWrite && run.job_id && ["FAILED", "CANCELLED", "LOST", "SUCCEEDED"].includes(run.status) && (
            <Button
              variant="warn"
              title="retries the job as a new attempt — after OOM/NaN, fix the config first"
              onClick={() => act("retry")}
            >
              retry
            </Button>
          )}
          {run.experiment_id && (
            <Link to={`/experiments/${run.experiment_id}`}>
              <Button>experiment →</Button>
            </Link>
          )}
          {run.job_id && (
            <Link to={`/jobs/${run.job_id}`}>
              <Button>job →</Button>
            </Link>
          )}
          {run.node_id && (
            <Link to="/nodes">
              <Button>node →</Button>
            </Link>
          )}
        </>} />

      <div className="flex gap-1 border-b border-(--color-border)">
        {TABS.map((t) => (
          <button key={t} onClick={() => setTab(t)}
            className={`px-3 py-1.5 text-sm ${tab === t
              ? "border-b-2 border-(--color-accent) text-(--color-fg)"
              : "text-(--color-dim) hover:text-(--color-fg)"}`}>
            {t}
          </button>
        ))}
      </div>

      {tab === "Overview" && <Overview run={run} summary={merged} />}
      {tab === "Metrics" && <Metrics run={run} />}
      {tab === "Events" && <Events run={run} />}
      {tab === "Checkpoints" && <Checkpoints run={run} />}
      {tab === "Evaluations" && <Evaluations run={run} />}
    </div>
  );
}
