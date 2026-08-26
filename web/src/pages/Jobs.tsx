import { useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, fmtTs, shortId, type Job } from "../api";
import { Empty, ErrorBanner, Loading, usePollResult } from "../components/common";
import { DataTable, type Column } from "../components/DataTable";
import { FilterBar } from "../components/FilterBar";
import { PageHeader } from "../components/PageHeader";
import { StatusBadge } from "../components/StatusBadge";
import { Button, Card, INPUT } from "../components/ui";
import { useAuthScope } from "../hooks/useAuthScope";

const STATUS_OPTIONS = ["QUEUED", "DISPATCHING", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "LOST"]
  .map((s) => ({ value: s, label: s.toLowerCase() }));

function SubmitForm({ onDone }: { onDone: () => void }) {
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [dir, setDir] = useState("");
  const [gpu, setGpu] = useState(1);
  const [cpuOnly, setCpuOnly] = useState(false);
  const [priority, setPriority] = useState(100);
  const [envText, setEnvText] = useState("");
  const [project, setProject] = useState("default");
  const [experiment, setExperiment] = useState("");
  const [watchDirs, setWatchDirs] = useState("checkpoints");
  const [tbDir, setTbDir] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setError("");
    setBusy(true);
    try {
      // split command respecting simple quotes
      const cmd = command.match(/(?:[^\s"]+|"[^"]*")+/g)?.map((s) => s.replace(/^"|"$/g, "")) ?? [];
      if (!cmd.length) throw new Error("command is empty");
      const env: Record<string, string> = {};
      for (const line of envText.split("\n")) {
        const t = line.trim();
        if (!t) continue;
        const eq = t.indexOf("=");
        if (eq <= 0) throw new Error(`bad env line: ${t}`);
        env[t.slice(0, eq)] = t.slice(eq + 1);
      }
      await api.post<Job>("/jobs", {
        name: name || cmd[cmd[0] === "python" ? 1 : 0]?.replace(/\.py$/, "") || "job",
        command: cmd,
        working_dir: dir,
        env,
        type: "TRAIN",
        runner: "process",
        resources: { gpu: cpuOnly ? 0 : gpu, cpu_only: cpuOnly },
        priority,
        project: project || null,
        experiment: experiment || null,
        watch_dirs: watchDirs.split(",").map((s) => s.trim()).filter(Boolean),
        tb_dir: tbDir || null,
        tags: {},
      });
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const input = INPUT + " w-full";
  return (
    <Card className="mb-4 grid grid-cols-2 gap-3 p-4 md:grid-cols-4">
      <label className="text-xs text-(--color-dim)">name
        <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="my-run" /></label>
      <label className="col-span-2 text-xs text-(--color-dim)">command
        <input className={`${input} mono`} value={command} onChange={(e) => setCommand(e.target.value)} placeholder="python train.py --epochs 10" /></label>
      <label className="text-xs text-(--color-dim)">working dir
        <input className={`${input} mono`} value={dir} onChange={(e) => setDir(e.target.value)} placeholder="/path/to/project (on the agent host)" /></label>
      <label className="text-xs text-(--color-dim)">gpus
        <input type="number" min={0} className={input} value={gpu} disabled={cpuOnly}
          onChange={(e) => setGpu(parseInt(e.target.value) || 0)} /></label>
      <label className="flex items-end gap-2 pb-2 text-xs text-(--color-dim)">
        <input type="checkbox" checked={cpuOnly} onChange={(e) => setCpuOnly(e.target.checked)} /> cpu only</label>
      <label className="text-xs text-(--color-dim)">priority
        <input type="number" className={input} value={priority} onChange={(e) => setPriority(parseInt(e.target.value) || 0)} /></label>
      <label className="text-xs text-(--color-dim)">project
        <input className={input} value={project} onChange={(e) => setProject(e.target.value)} /></label>
      <label className="text-xs text-(--color-dim)">experiment
        <input className={input} value={experiment} onChange={(e) => setExperiment(e.target.value)} placeholder="optional" /></label>
      <label className="text-xs text-(--color-dim)">watch dirs (comma)
        <input className={input} value={watchDirs} onChange={(e) => setWatchDirs(e.target.value)} /></label>
      <label className="text-xs text-(--color-dim)">tb dir
        <input className={input} value={tbDir} onChange={(e) => setTbDir(e.target.value)} placeholder="optional override" /></label>
      <label className="col-span-2 text-xs text-(--color-dim)">env (KEY=VAL per line)
        <textarea className={`${input} mono`} rows={2} value={envText} onChange={(e) => setEnvText(e.target.value)} /></label>
      <div className="col-span-2 flex items-end justify-between gap-3 md:col-span-4">
        <span className="text-xs text-(--color-danger)">{error}</span>
        <Button variant="primary" disabled={busy} onClick={submit}>
          {busy ? "submitting…" : "submit job"}
        </Button>
      </div>
    </Card>
  );
}

export function Jobs() {
  const nav = useNavigate();
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const status = params.get("status") ?? "";
  const setParam = (k: string, v: string) => {
    const next = new URLSearchParams(params);
    if (v) next.set(k, v); else next.delete(k);
    setParams(next, { replace: true });
  };
  const [showSubmit, setShowSubmit] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const { canWrite } = useAuthScope();

  const jobsR = usePollResult(
    () => api.get<Job[]>(`/jobs?limit=500${status ? `&status=${status}` : ""}`),
    4000, [status, epoch]);

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const js = jobsR.data ?? [];
    if (!needle) return js;
    return js.filter((j) => j.name.toLowerCase().includes(needle)
      || j.id.toLowerCase().includes(needle)
      || j.command.join(" ").toLowerCase().includes(needle));
  }, [jobsR.data, q]);

  const act = async (id: string, action: "cancel" | "retry") => {
    if (action === "cancel"
      && !window.confirm(`cancel job ${shortId(id)}? this kills the training process.`)) {
      return;
    }
    await api.post(`/jobs/${id}/${action}`).catch(() => {});
    setEpoch((e) => e + 1);
  };

  const columns: Column<Job>[] = [
    { key: "id", header: "id", className: "mono text-xs",
      cell: (j) => <span className="text-(--color-accent)">{shortId(j.id)}</span> },
    { key: "name", header: "name", cell: (j) => <span className="font-medium">{j.name}</span> },
    { key: "status", header: "status", cell: (j) => <StatusBadge status={j.status} pulse /> },
    { key: "priority", header: "pri", className: "text-xs text-(--color-dim)",
      sort: (a, b) => a.priority - b.priority, cell: (j) => j.priority },
    { key: "attempt", header: "att", className: "text-xs text-(--color-dim)",
      cell: (j) => `${j.attempt}/${j.max_attempts}` },
    { key: "command", header: "command", className: "mono max-w-[280px] truncate text-xs text-(--color-dim)",
      cell: (j) => j.command.join(" ") },
    { key: "created", header: "created", className: "text-xs text-(--color-dim)",
      sort: (a, b) => a.created_at - b.created_at, cell: (j) => fmtTs(j.created_at) },
    { key: "duration", header: "duration", className: "text-xs text-(--color-dim)",
      cell: (j) => j.started_at
        ? `${Math.round(((j.finished_at ?? Date.now()) - j.started_at) / 1000)}s` : "-" },
    { key: "actions", header: "", cell: (j) => (
      <span className="flex gap-1" onClick={(e) => e.stopPropagation()}>
        {canWrite && (j.status === "RUNNING" || j.status === "QUEUED") && (
          <Button variant="warn" onClick={() => act(j.id, "cancel")}>cancel</Button>
        )}
        {canWrite && (j.status === "FAILED" || j.status === "CANCELLED" || j.status === "LOST" || j.status === "SUCCEEDED") && (
          <Button variant="primary" onClick={() => act(j.id, "retry")}>retry</Button>
        )}
      </span>
    ) },
  ];

  return (
    <div>
      <PageHeader title="Jobs" subtitle="scheduling queue"
        actions={canWrite && (
          <Button variant="primary" onClick={() => setShowSubmit(!showSubmit)}>
            {showSubmit ? "close" : "+ submit job"}
          </Button>
        )} />
      {showSubmit && canWrite && <SubmitForm onDone={() => { setShowSubmit(false); setEpoch((e) => e + 1); }} />}
      <ErrorBanner error={jobsR.error} />
      <FilterBar
        search={q} onSearch={(v) => setParam("q", v)} searchPlaceholder="search name / id / command…"
        filters={[{ key: "status", label: "status", value: status, options: STATUS_OPTIONS,
          onChange: (v) => setParam("status", v) }]}
        count={rows.length} />
      {jobsR.loading && !jobsR.data
        ? <Loading />
        : <DataTable rows={rows} columns={columns} keyFn={(j) => j.id}
            onRowClick={(j) => nav(`/jobs/${j.id}`)}
            sortDefault={{ key: "created", dir: "desc" }}
            empty={<Empty>no jobs</Empty>} />}
    </div>
  );
}
