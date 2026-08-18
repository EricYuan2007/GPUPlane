import { useEffect, useRef } from "react";

/** Tiny inline sparkline for node cards (no axes). */
export function Sparkline({ values, width = 120, height = 28, color = "#4cc38a", max }: {
  values: number[]; width?: number; height?: number; color?: string; max?: number;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const ctx = c.getContext("2d");
    if (!ctx) return;
    const dpr = window.devicePixelRatio || 1;
    c.width = width * dpr;
    c.height = height * dpr;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);
    if (values.length < 2) return;
    const hi = max ?? Math.max(...values, 1e-9);
    const stepX = width / (values.length - 1);
    ctx.beginPath();
    values.forEach((v, i) => {
      const x = i * stepX;
      const y = height - (Math.min(v, hi) / hi) * (height - 2) - 1;
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.2;
    ctx.stroke();
    ctx.lineTo(width, height);
    ctx.lineTo(0, height);
    ctx.closePath();
    ctx.fillStyle = color + "22";
    ctx.fill();
  }, [values, width, height, color, max]);
  return <canvas ref={ref} style={{ width, height }} />;
}
