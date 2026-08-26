/**
 * useLiveMetrics — one batch fetch + live tail for N runs × M metrics.
 *
 * 1. initial load: POST /runs/metrics:query (one round trip)
 * 2. live tail: SSE per RUNNING run, buffered and flushed to state every 1s
 * 3. gap repair: every 5s re-query with step_from = min watermark (the pubsub
 *    drops oldest under pressure; dedupe-merge makes overlaps harmless)
 * 4. terminal runs stop streaming and polling
 */

import { useEffect, useRef, useState } from "react";
import { queryMetricsBatch, streamMetrics, type MetricPointMsg } from "../api";
import type { MetricPoint } from "../components/chart/chartTypes";

export interface LiveMetricsState {
  /** runId → metric name → points sorted by (step, ts), deduped */
  data: Record<string, Record<string, MetricPoint[]>>;
  loading: boolean;
  error: string | null;
}

const EMPTY: LiveMetricsState = { data: {}, loading: false, error: null };

type Store = Record<string, Record<string, MetricPoint[]>>;

function mergeInto(store: Store, runId: string, name: string, points: MetricPoint[]): Store {
  const existing = store[runId]?.[name] ?? [];
  if (!points.length) return store;
  const seen = new Set(existing.map((p) => `${p[0]}:${p[1]}`));
  const fresh = points.filter((p) => !seen.has(`${p[0]}:${p[1]}`));
  if (!fresh.length) return store;
  const merged = [...existing, ...fresh].sort((a, b) => (a[1] ?? 0) - (b[1] ?? 0) || a[0] - b[0]);
  return { ...store, [runId]: { ...store[runId], [name]: merged } };
}

export function useLiveMetrics(
  runIds: string[],
  names: string[],
  opts?: { runningIds?: string[]; enabled?: boolean },
): LiveMetricsState {
  const enabled = opts?.enabled ?? true;
  const [state, setState] = useState<LiveMetricsState>(EMPTY);
  const storeRef = useRef<Store>({});
  const pendingRef = useRef<MetricPointMsg[]>([]);
  const watermarkRef = useRef<Record<string, number>>({}); // runId → max step seen

  const runKey = runIds.join(",");
  const nameKey = names.join(",");
  const runningKey = (opts?.runningIds ?? []).join(",");

  useEffect(() => {
    if (!enabled || !runIds.length || !names.length) {
      setState(EMPTY);
      storeRef.current = {};
      return;
    }
    let alive = true;
    const aborts: AbortController[] = [];
    const runs = runKey.split(",");
    const metricNames = nameKey.split(",");
    const running = new Set(runningKey ? runningKey.split(",") : []);

    setState({ data: {}, loading: true, error: null });
    storeRef.current = {};
    watermarkRef.current = {};
    pendingRef.current = [];

    const flush = () => {
      if (!alive || !pendingRef.current.length) return;
      let store = storeRef.current;
      for (const m of pendingRef.current) {
        store = mergeInto(store, m.run_id, m.name, [[m.ts, m.step, m.value]]);
        if (m.step != null) {
          watermarkRef.current[m.run_id] = Math.max(watermarkRef.current[m.run_id] ?? -1, m.step);
        }
      }
      pendingRef.current = [];
      storeRef.current = store;
      setState((s) => ({ ...s, data: store }));
    };

    const applyBatch = (resp: Record<string, { series: Record<string, MetricPoint[]> }>) => {
      let store = storeRef.current;
      for (const [runId, r] of Object.entries(resp)) {
        for (const [name, points] of Object.entries(r.series)) {
          store = mergeInto(store, runId, name, points);
          for (const p of points) {
            if (p[1] != null) {
              watermarkRef.current[runId] = Math.max(watermarkRef.current[runId] ?? -1, p[1]);
            }
          }
        }
      }
      storeRef.current = store;
      if (alive) setState((s) => ({ ...s, data: store, loading: false }));
    };

    // 1. initial batch
    queryMetricsBatch({ run_ids: runs, names: metricNames })
      .then(applyBatch)
      .catch((e) => alive && setState((s) => ({ ...s, loading: false, error: String(e) })));

    // 2. SSE per running run
    for (const runId of runs) {
      if (!running.has(runId)) continue;
      const ac = new AbortController();
      aborts.push(ac);
      streamMetrics(runId, metricNames, (pt) => {
        pendingRef.current.push(pt);
      }, ac.signal).catch(() => {});
    }
    const flushTimer = setInterval(flush, 1000);

    // 3. watermark poll (gap repair) while anything is running
    const pollTimer = running.size
      ? setInterval(() => {
          const live = runs.filter((r) => running.has(r));
          const wms = live.map((r) => watermarkRef.current[r]).filter((w) => w != null);
          const stepFrom = wms.length === live.length && wms.length ? Math.min(...wms) : undefined;
          queryMetricsBatch({ run_ids: live, names: metricNames, step_from: stepFrom })
            .then(applyBatch)
            .catch(() => {});
        }, 5000)
      : null;

    return () => {
      alive = false;
      aborts.forEach((a) => a.abort());
      clearInterval(flushTimer);
      if (pollTimer) clearInterval(pollTimer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runKey, nameKey, runningKey, enabled]);

  return state;
}
