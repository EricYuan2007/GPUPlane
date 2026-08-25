/** API client + shared types (mirrors gpuctl_common.models). */

export const TOKEN_KEY = "gpuctl_token";

export function getToken(): string {
  return localStorage.getItem(TOKEN_KEY) ?? "";
}

export function setToken(t: string) {
  localStorage.setItem(TOKEN_KEY, t);
}

export function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(`/api/v1${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${getToken()}`,
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) {
    clearToken();
    window.dispatchEvent(new Event("gpuctl:unauthorized"));
    throw new ApiError(401, "UNAUTHORIZED", "token missing or invalid");
  }
  if (!r.ok) {
    let code = "ERROR";
    let message = `${r.status}`;
    try {
      const j = await r.json();
      code = j?.error?.code ?? code;
      message = j?.error?.message ?? message;
    } catch { /* non-json */ }
    throw new ApiError(r.status, code, message);
  }
  return (await r.json()) as T;
}

export const api = {
  get: <T>(path: string) => req<T>("GET", path),
  post: <T>(path: string, body?: unknown) => req<T>("POST", path, body),
  patch: <T>(path: string, body?: unknown) => req<T>("PATCH", path, body),
  put: <T>(path: string, body?: unknown) => req<T>("PUT", path, body),
  del: <T>(path: string) => req<T>("DELETE", path),
};

/** Stream SSE over fetch so bearer credentials stay out of URLs and access logs. */
export async function streamSse(
  path: string, onMessage: (data: string) => void, signal: AbortSignal,
): Promise<void> {
  const response = await fetch(`/api/v1${path}`, {
    headers: { Authorization: `Bearer ${getToken()}` }, signal,
  });
  if (!response.ok || !response.body) {
    throw new ApiError(response.status, "SSE_ERROR", `stream failed: ${response.status}`);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (!signal.aborted) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const frames = buffer.split("\n\n");
    buffer = frames.pop() ?? "";
    for (const frame of frames) {
      const data = frame.split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      if (data) onMessage(data);
    }
  }
}

// ---------------------------------------------------------------- types

export interface GpuInfo { index: number; model: string; vram_mb: number; uuid: string }
export interface HardwareInfo {
  gpus: GpuInfo[]; cpu_model: string; cpu_cores: number; mem_mb: number;
  disk_total_mb: number; cuda_version: string; driver_version: string; os: string;
}
export interface GpuSlot { id: string; node_id: string; gpu_index: number; model: string; vram_mb: number; owner_job_id: string | null }
export interface Node {
  id: string; name: string; status: "ONLINE" | "OFFLINE" | "UNHEALTHY";
  agent_version: string; labels: string[]; hardware: HardwareInfo;
  last_heartbeat_at: number | null; created_at: number;
  slots: GpuSlot[]; busy: boolean;
}
export interface Job {
  id: string; name: string; type: string; status: string; priority: number;
  runner: string; working_dir: string; command: string[]; env: Record<string, string>;
  resources: { gpu: number; cpu_only: boolean };
  node_selector: { node?: string | null; labels?: string[] } | null;
  attempt: number; max_attempts: number;
  project_id: string | null; experiment_id: string | null; node_id: string | null;
  watch_dirs: string[]; tb_dir: string | null; tags: Record<string, string>;
  created_at: number; started_at: number | null; finished_at: number | null;
  exit_code: number | null; failure_reason: string; cancel_requested: boolean;
}
export interface RunSummary {
  status: string;
  progress: { step?: number; max_steps?: number; epoch?: number; percent?: number };
  latest: Record<string, number | null>;   // null = last value non-finite (NaN/Inf, JSON-unsafe)
  trend: Record<string, string>;
  best: Record<string, { value: number; step: number | null; checkpoint_id: string | null }>;
  health: { warnings?: Array<{ type: string; severity: string; ts: number; message: string }> };
  updated_at: number;
}
export interface Run {
  id: string; job_id: string | null; attempt: number | null; node_id: string | null;
  project_id: string | null; experiment_id: string | null; name: string;
  source: "job" | "sdk" | "import"; status: string;
  config: Record<string, unknown>;
  env_snapshot: Record<string, unknown> | null;
  created_at: number; started_at: number | null; finished_at: number | null;
  summary: RunSummary | null;
}
export interface EventItem {
  id: string; ts: number; type: string; severity: string;
  run_id: string | null; job_id: string | null; node_id: string | null;
  step: number | null; message: string; context: Record<string, unknown>;
}
export interface Checkpoint {
  id: string; run_id: string; step: number | null; epoch: number | null;
  path: string; size_bytes: number; fingerprint: string;
  metadata: Record<string, unknown>; created_at: number;
}
export interface LogLine { stream: string; seq: number; ts: number; line: string }
export interface MetricsResp { series: Record<string, [number, number | null, number | null][]> }
export interface NodeMetricsResp { series: Record<string, [number, number][]> }
export interface NodeSnapshot { node_id: string; metrics: Record<string, { value: number; ts: number }> }

/** POST /runs/metrics:query — one call for N runs (overlay charts), replacing N+1 GETs. */
export function queryMetricsBatch(req: {
  run_ids: string[];
  names?: string[];
  step_from?: number;
  step_to?: number;
  limit?: number;
}): Promise<Record<string, MetricsResp>> {
  return api.post("/runs/metrics:query", req);
}

export interface MetricPointMsg {
  run_id: string;
  name: string;
  ts: number;
  step: number | null;
  value: number | null;
}

/** Live metric points for one run (SSE). Pair with a step-watermark poll for gap repair. */
export function streamMetrics(
  runId: string,
  names: string[] | undefined,
  onMessage: (pt: MetricPointMsg) => void,
  signal: AbortSignal,
): Promise<void> {
  const q = names?.length ? `?names=${names.map(encodeURIComponent).join(",")}` : "";
  return streamSse(`/runs/${runId}/metrics/stream${q}`, (data) => {
    onMessage(JSON.parse(data) as MetricPointMsg);
  }, signal);
}

export interface WhoamiResp { name: string | null; scope: string; can_write: boolean }
export interface Project {
  id: string; name: string; description: string; created_at: number; run_count: number;
}
export interface Experiment {
  id: string; project_id: string; name: string; description: string;
  created_at: number; run_count: number;
}
export interface MetricDefinition {
  name: string; display_name: string; direction: "minimize" | "maximize";
  scope: string; is_primary: boolean; unit: string; created_at: number;
  primary_scope: "global" | "project" | "experiment" | null;
  primary_scope_id: string | null; primary_inherited: boolean;
}
export interface Evaluation {
  id: string; checkpoint_id: string; job_id: string | null; run_id: string | null;
  suite: string; dataset: string; dataset_version: string;
  metrics: Record<string, number>; status: string; runtime_s: number | null; created_at: number;
}
export interface CheckpointRecommendation {
  metric: string; direction: string; checkpoint_id: string; run_id: string;
  step: number | null; value: number;
  tied_checkpoint_ids: string[];
  source: "evaluation" | "training_fallback";
}
export interface FailureExplanation {
  run_id: string | null; job_id: string | null; status: string | null;
  exit_code: number | null; likely_cause: string;
  evidence: string[];
  suggested_fixes: string[];
  next_actions: { tool: string; args: Record<string, unknown>; reason: string }[];
}

// ---------------------------------------------------------------- formatting

export function fmtTs(ms: number | null | undefined): string {
  if (!ms) return "-";
  const d = new Date(ms);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function fmtAgo(ms: number | null | undefined): string {
  if (!ms) return "-";
  const s = Math.max(0, (Date.now() - ms) / 1000);
  if (s < 60) return `${Math.floor(s)}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function fmtBytes(bytes: number | null | undefined): string {
  if (bytes == null) return "-";
  if (bytes >= 1 << 30) return `${(bytes / (1 << 30)).toFixed(2)} GB`;
  if (bytes >= 1 << 20) return `${(bytes / (1 << 20)).toFixed(1)} MB`;
  if (bytes >= 1 << 10) return `${(bytes / (1 << 10)).toFixed(1)} KB`;
  return `${bytes} B`;
}

export function fmtMb(mb: number | null | undefined): string {
  if (mb == null) return "-";
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${Math.round(mb)} MB`;
}

export function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 13) + "…" : "-";
}
