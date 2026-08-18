import { useEffect, useState, type ReactNode } from "react";

export function StatCard({ label, value, sub }: { label: string; value: ReactNode; sub?: string }) {
  return (
    <div className="rounded border border-[--color-border] bg-[--color-panel] px-3 py-2">
      <div className="text-[11px] uppercase tracking-wide text-[--color-dim]">{label}</div>
      <div className="mt-0.5 text-lg font-semibold">{value}</div>
      {sub && <div className="text-[11px] text-[--color-dim]">{sub}</div>}
    </div>
  );
}

/** Poll helper: calls fn every `ms`, returns latest value. */
export function usePoll<T>(fn: () => Promise<T>, ms: number, deps: unknown[] = []): T | null {
  const [v, setV] = useState<T | null>(null);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setInterval>;
    const tick = () => fn().then((r) => alive && setV(r)).catch(() => {});
    tick();
    timer = setInterval(tick, ms);
    return () => { alive = false; clearInterval(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return v;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded border border-dashed border-[--color-border] p-6 text-center text-[--color-dim]">{children}</div>;
}
