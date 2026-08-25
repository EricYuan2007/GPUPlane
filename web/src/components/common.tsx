import { useEffect, useState, type ReactNode } from "react";

export function StatCard({ label, value, sub }: { label: string; value: ReactNode; sub?: string }) {
  return (
    <div className="rounded-lg border border-(--color-border) bg-(--color-panel) px-3 py-2">
      <div className="text-xs uppercase tracking-wide text-(--color-dim)">{label}</div>
      <div className="mt-0.5 text-lg font-semibold">{value}</div>
      {sub && <div className="text-xs text-(--color-tertiary)">{sub}</div>}
    </div>
  );
}

export interface PollResult<T> {
  data: T | null;
  error: string | null;
  /** true until the first successful response */
  loading: boolean;
}

/** Poll helper with error/loading visibility (prefer this in new code). */
export function usePollResult<T>(fn: () => Promise<T>, ms: number, deps: unknown[] = []): PollResult<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        const result = await fn();
        if (alive) { setData(result); setError(null); setLoading(false); }
      } catch (e) {
        if (alive) { setError(e instanceof Error ? e.message : String(e)); setLoading(false); }
      } finally {
        if (alive) timer = setTimeout(tick, ms);
      }
    };
    void tick();
    return () => { alive = false; if (timer) clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return { data, error, loading };
}

/** Poll helper: calls fn every `ms`, returns latest value. Silently keeps stale
 *  data on error — use usePollResult when the page should surface failures. */
export function usePoll<T>(fn: () => Promise<T>, ms: number, deps: unknown[] = []): T | null {
  return usePollResult(fn, ms, deps).data;
}

/** Slim banner shown when a page-level poll is failing (server unreachable etc.). */
export function ErrorBanner({ error }: { error: string | null }) {
  if (!error) return null;
  return (
    <div className="rounded border border-(--color-danger)/40 bg-(--color-danger)/10 px-3 py-1.5 text-xs text-(--color-danger)">
      connection problem: {error} — showing last known data
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="rounded border border-dashed border-(--color-border) p-6 text-center text-(--color-dim)">
      {children}
    </div>
  );
}

/** First-load placeholder while a poll has not returned yet. */
export function Loading({ label = "loading…" }: { label?: string }) {
  return <div className="p-6 text-center text-xs text-(--color-tertiary)">{label}</div>;
}
