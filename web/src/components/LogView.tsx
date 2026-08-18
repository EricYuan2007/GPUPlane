import { useCallback, useEffect, useRef, useState } from "react";
import { api, sseUrl, type LogLine } from "../api";

const MAX_LINES = 5000;

interface Props {
  jobId: string;
  running: boolean;
}

/** Live log viewer: historical tail via REST + SSE append, pause/follow, stream filter. */
export function LogView({ jobId, running }: Props) {
  const [stream, setStream] = useState("combined");
  const [lines, setLines] = useState<LogLine[]>([]);
  const [paused, setPaused] = useState(false);
  const [follow, setFollow] = useState(true);
  const box = useRef<HTMLDivElement>(null);
  const pausedBuf = useRef<LogLine[]>([]);
  const pausedRef = useRef(false);
  pausedRef.current = paused;

  // history load
  useEffect(() => {
    setLines([]);
    api.get<{ lines: LogLine[] }>(`/jobs/${jobId}/logs?stream=${stream}&tail=500`)
      .then((r) => setLines(r.lines.slice(-MAX_LINES)))
      .catch(() => setLines([]));
  }, [jobId, stream]);

  // live SSE
  useEffect(() => {
    if (!running) return;
    const es = new EventSource(sseUrl(`/jobs/${jobId}/logs/stream?stream=${stream}&include_tail=0`));
    es.onmessage = (ev) => {
      const item: LogLine = { stream, seq: 0, ts: Date.now(), line: ev.data };
      if (pausedRef.current) {
        pausedBuf.current.push(item);
        return;
      }
      setLines((prev) => (prev.length >= MAX_LINES ? [...prev.slice(-MAX_LINES + 1), item] : [...prev, item]));
    };
    return () => es.close();
  }, [jobId, stream, running]);

  const resume = useCallback(() => {
    setPaused(false);
    if (pausedBuf.current.length) {
      setLines((prev) => [...prev, ...pausedBuf.current].slice(-MAX_LINES));
      pausedBuf.current = [];
    }
    setFollow(true);
  }, []);

  // auto-scroll
  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [lines, follow]);

  const onScroll = () => {
    const el = box.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 30;
    setFollow(atBottom);
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2 text-xs">
        {["combined", "stdout", "stderr"].map((s) => (
          <button key={s}
            onClick={() => setStream(s)}
            className={`rounded px-2 py-1 border ${stream === s
              ? "border-(--color-accent) text-(--color-accent) bg-(--color-panel2)"
              : "border-(--color-border) text-(--color-dim) hover:text-(--color-fg)"}`}>
            {s}
          </button>
        ))}
        <div className="flex-1" />
        {paused && (
          <button onClick={resume}
            className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-1 text-amber-300">
            resume ({pausedBuf.current.length} buffered)
          </button>
        )}
        <button onClick={() => (paused ? resume() : setPaused(true))}
          className="rounded border border-(--color-border) px-2 py-1 text-(--color-dim) hover:text-(--color-fg)">
          {paused ? "▶ resume" : "⏸ pause"}
        </button>
        <span className="text-(--color-dim)">{lines.length} lines</span>
      </div>
      <div ref={box} onScroll={onScroll}
        className="scroll-thin h-[480px] overflow-y-auto rounded border border-(--color-border) bg-black/40 p-2">
        <pre className="mono text-[12px] leading-[1.5] whitespace-pre-wrap break-all">
          {lines.map((l, i) => (
            <div key={i} className={l.stream === "stderr" ? "text-red-300/90" : undefined}>
              {l.line}
            </div>
          ))}
          {lines.length === 0 && <div className="text-(--color-dim)">no logs yet</div>}
        </pre>
      </div>
    </div>
  );
}
