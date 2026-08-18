import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, fmtTs, shortId, type Job } from "../api";
import { StatusBadge } from "../components/StatusBadge";
import { Empty, usePoll } from "../components/common";

const STATUS_TABS = ["", "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "LOST"];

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

  const input = "w-full rounded border border-[--color-border] bg-black/30 px-2 py-1.5 text-[13px] outline-none focus:border-[--color-accent]";
  return (
    <div className="mb-4 grid grid-cols-2 gap-3 rounded border border-[--color-border] bg-[--color-panel] p-4 md:grid-cols-4">
      <label className="text-xs text-[--color-dim]">name
        <input className={input} value={name} onChange={(e) => setName(e.target.value)} placeholder="my-run" /></label>
      <label className="col-span-2 text-xs text-[--color-dim]">command
        <input className={`${input} mono`} value={command} onChange={(e) => setCommand(e.target.value)} placeholder="python train.py --epochs 10" /></label>
      <label className="text-xs text-[--color-dim]">working dir
        <input className={`${input} mono`} value={dir} onChange={(e) => setDir(e.target.value)} placeholder="/path/to/project" /></label>
      <label className="text-xs text-[--color-dim]">gpus
        <input type="number" min={0} className={input} value={gpu} disabled={cpuOnly}
          onChange={(e) => setGpu(parseInt(e.target.value) || 0)} /></label>
      <label className="flex items-end gap-2 pb-2 text-xs text-[--color-dim]">
        <input type="checkbox" checked={cpuOnly} onChange={(e) => setCpuOnly(e.target.checked)} /> cpu only</label>
      <label className="text-xs text-[--color-dim]">priority
        <input type="number" className={input} value={priority} onChange={(e) => setPriority(parseInt(e.target.value) || 0)} /></label>
      <label className="text-xs text-[--color-dim]">project
        <input className={input} value={project} onChange={(e) => setProject(e.target.value)} /></label>
      <label className="text-xs text-[--color-dim]">experiment
        <input className={input} value={experiment} onChange={(e) => setExperiment(e.target.value)} placeholder="optional" /></label>
      <label className="text-xs text-[--color-dim]">watch dirs (comma)
        <input className={input} value={watchDirs} onChange={(e) => setWatchDirs(e.target.value)} /></label>
      <label className="text-xs text-[--color-dim]">tb dir
        <input className={input} value={tbDir} onChange={(e) => setTbDir(e.target.value)} placeholder="optional override" /></label>
      <label className="col-span-2 text-xs text-[--color-dim]">env (KEY=VAL per line)
        <textarea className={`${input} mono`} rows={2} value={envText} onChange={(e) => setEnvText(e.target.value)} /></label>
      <div className="col-span-2 flex items-end justify-between gap-3 md:col-span-4">
        <span className="text-xs text-red-400">{error}</span>
        <button disabled={busy} onClick={submit}
          className="rounded bg-[--color-accent] px-4 py-1.5 text-sm font-semibold text-black hover:opacity-90 disabled:opacity-50">
          {busy ? "submitting…" : "Submit job"}
        </button>
      </div>
    </div>
  );
}

export function Jobs() {
  const [status, setStatus] = useState("");
  const [showSubmit, setShowSubmit] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const nav = useNavigate();
  const jobs = usePoll(
    () => api.get<Job[]>(`/jobs?limit=200${status ? `&status=${status}` : ""}`),
    4000, [status, epoch]);

  const act = async (id: string, action: "cancel" | "retry") => {
    await api.post(`/jobs/${id}/${action}`).catch(() => {});
    setEpoch((e) => e + 1);
  };

  return (
    <div>
      <div className="mb-3 flex items-center gap-2">
        {STATUS_TABS.map((s) => (
          <button key={s || "all"} onClick={() => setStatus(s)}
            className={`rounded border px-2.5 py-1 text-xs ${status === s
              ? "border-[--color-accent] text-[--color-accent]"
              : "border-[--color-border] text-[--color-dim] hover:text-[--color-fg]"}`}>
            {s || "ALL"}
          </button>
        ))}
        <div className="flex-1" />
        <button onClick={() => setShowSubmit(!showSubmit)}
          className="rounded bg-[--color-accent] px-3 py-1.5 text-xs font-semibold text-black">
          {showSubmit ? "close" : "+ submit job"}
        </button>
      </div>

      {showSubmit && <SubmitForm onDone={() => { setShowSubmit(false); setEpoch((e) => e + 1); }} />}

      <div className="overflow-x-auto rounded border border-[--color-border] bg-[--color-panel]">
        <table className="w-full text-left text-[13px]">
          <thead className="text-[11px] uppercase text-[--color-dim]">
            <tr className="border-b border-[--color-border]">
              <th className="px-2 py-2">id</th><th className="px-2 py-2">name</th>
              <th className="px-2 py-2">status</th><th className="px-2 py-2">pri</th>
              <th className="px-2 py-2">att</th><th className="px-2 py-2">command</th>
              <th className="px-2 py-2">created</th><th className="px-2 py-2">duration</th>
              <th className="px-2 py-2"></th>
            </tr>
          </thead>
          <tbody>
            {jobs?.map((j) => (
              <tr key={j.id} className="cursor-pointer border-t border-[--color-border] hover:bg-[--color-panel2]"
                onClick={() => nav(`/jobs/${j.id}`)}>
                <td className="mono px-2 py-1.5 text-[12px] text-[--color-accent]">{shortId(j.id)}</td>
                <td className="px-2 py-1.5">{j.name}</td>
                <td className="px-2 py-1.5"><StatusBadge status={j.status} pulse /></td>
                <td className="px-2 py-1.5 text-[--color-dim]">{j.priority}</td>
                <td className="px-2 py-1.5 text-[--color-dim]">{j.attempt}/{j.max_attempts}</td>
                <td className="mono max-w-[280px] truncate px-2 py-1.5 text-[11px] text-[--color-dim]">{j.command.join(" ")}</td>
                <td className="px-2 py-1.5 text-[12px] text-[--color-dim]">{fmtTs(j.created_at)}</td>
                <td className="px-2 py-1.5 text-[12px] text-[--color-dim]">
                  {j.started_at ? `${Math.round(((j.finished_at ?? Date.now()) - j.started_at) / 1000)}s` : "-"}
                </td>
                <td className="px-2 py-1.5" onClick={(e) => e.stopPropagation()}>
                  <div className="flex gap-1">
                    {(j.status === "RUNNING" || j.status === "QUEUED") && (
                      <button onClick={() => act(j.id, "cancel")}
                        className="rounded border border-amber-500/40 px-2 py-0.5 text-[11px] text-amber-300 hover:bg-amber-500/10">
                        cancel</button>
                    )}
                    {(j.status === "FAILED" || j.status === "CANCELLED" || j.status === "LOST") && (
                      <button onClick={() => act(j.id, "retry")}
                        className="rounded border border-[--color-accent] px-2 py-0.5 text-[11px] text-[--color-accent] hover:bg-[--color-panel2]">
                        retry</button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {jobs?.length === 0 && <Empty>no jobs</Empty>}
      </div>
      <div className="mt-2 text-[11px] text-[--color-dim]">
        tip: <span className="mono">gpuctl job submit -- python train.py</span> works too — <Link to="/" className="text-[--color-accent]">dashboard</Link>
      </div>
    </div>
  );
}
