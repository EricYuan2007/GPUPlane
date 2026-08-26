/** Small design-system primitives shared by every page (compact dark theme). */

import type { ButtonHTMLAttributes, ReactNode } from "react";

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <div className={`rounded-lg border border-(--color-border) bg-(--color-panel) ${className}`}>
      {children}
    </div>
  );
}

/** Card with a titled section header. */
export function CardSection({ title, extra, children, className = "" }: {
  title: ReactNode; extra?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <Card className={className}>
      <div className="flex items-center gap-2 border-b border-(--color-border-subtle) px-3 py-2">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-(--color-dim)">{title}</h3>
        {extra && <div className="ml-auto flex items-center gap-2">{extra}</div>}
      </div>
      <div className="p-3">{children}</div>
    </Card>
  );
}

type BtnVariant = "primary" | "ghost" | "danger" | "warn";

const BTN: Record<BtnVariant, string> = {
  primary: "bg-(--color-accent) text-black font-semibold hover:opacity-90 border-transparent",
  ghost: "border-(--color-border) text-(--color-dim) hover:text-(--color-fg) hover:bg-(--color-panel2)",
  danger: "border-(--color-danger)/40 text-(--color-danger) hover:bg-(--color-danger)/10",
  warn: "border-(--color-warning)/40 text-(--color-warning) hover:bg-(--color-warning)/10",
};

interface BtnProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: BtnVariant;
}

export function Button({ variant = "ghost", className = "", ...rest }: BtnProps) {
  return (
    <button
      className={`rounded border px-2.5 py-1 text-xs transition-colors disabled:opacity-50 ${BTN[variant]} ${className}`}
      {...rest}
    />
  );
}

type BadgeVariant = "success" | "warning" | "danger" | "info" | "neutral";

const BADGE: Record<BadgeVariant, string> = {
  success: "bg-(--color-success)/15 text-(--color-success) border-(--color-success)/40",
  warning: "bg-(--color-warning)/15 text-(--color-warning) border-(--color-warning)/40",
  danger: "bg-(--color-danger)/15 text-(--color-danger) border-(--color-danger)/40",
  info: "bg-(--color-info)/15 text-(--color-info) border-(--color-info)/40",
  neutral: "bg-zinc-500/15 text-zinc-400 border-zinc-500/40",
};

export function Badge({ variant = "neutral", pulse, children }: {
  variant?: BadgeVariant; pulse?: boolean; children: ReactNode;
}) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded border px-1.5 py-0.5 text-xs font-medium ${BADGE[variant]}`}>
      {pulse && <span className="h-1.5 w-1.5 rounded-full bg-current animate-pulse-dot" />}
      {children}
    </span>
  );
}

export const INPUT =
  "rounded border border-(--color-border) bg-black/30 px-2 py-1 text-sm outline-none focus:border-(--color-accent)";

export const SELECT = INPUT + " cursor-pointer";

/** W&B-style segmented toggle (e.g. step / relative / wall x-axis modes). */
export function SegmentedControl<T extends string>({ options, value, onChange, className = "" }: {
  options: readonly { value: T; label: ReactNode; title?: string }[];
  value: T;
  onChange: (v: T) => void;
  className?: string;
}) {
  return (
    <div className={`inline-flex overflow-hidden rounded border border-(--color-border) ${className}`}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          title={o.title}
          onClick={() => onChange(o.value)}
          className={`px-2 py-0.5 text-xs transition-colors ${
            o.value === value
              ? "bg-(--color-accent)/15 text-(--color-accent)"
              : "text-(--color-dim) hover:text-(--color-fg) hover:bg-(--color-panel2)"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** Compact labeled range slider (e.g. EMA smoothing). */
export function RangeInput({ value, onChange, min = 0, max = 1, step = 0.01, format, className = "" }: {
  value: number;
  onChange: (v: number) => void;
  min?: number;
  max?: number;
  step?: number;
  format?: (v: number) => string;
  className?: string;
}) {
  return (
    <span className={`inline-flex items-center gap-1.5 ${className}`}>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="h-1 w-20 cursor-pointer accent-(--color-accent)"
      />
      <span className="mono w-9 text-right text-xs text-(--color-dim)">
        {format ? format(value) : value.toFixed(2)}
      </span>
    </span>
  );
}

/** Right slide-over drawer (settings panels). Closes on backdrop click / Esc. */
export function Drawer({ open, onClose, title, children, footer }: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
}) {
  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-40"
      onKeyDown={(e) => e.key === "Escape" && onClose()}
    >
      <div className="absolute inset-0 bg-black/50" onClick={onClose} />
      <div className="absolute right-0 top-0 flex h-full w-[440px] max-w-full flex-col border-l border-(--color-border) bg-(--color-panel) shadow-2xl shadow-black/50">
        <div className="flex items-center border-b border-(--color-border-subtle) px-4 py-2.5">
          <h2 className="text-sm font-semibold">{title}</h2>
          <button
            type="button"
            onClick={onClose}
            className="ml-auto rounded border border-(--color-border) px-1.5 py-0.5 text-xs text-(--color-dim) hover:text-(--color-fg) hover:bg-(--color-panel2)"
          >
            ✕
          </button>
        </div>
        <div className="scroll-thin flex-1 overflow-y-auto p-4">{children}</div>
        {footer && <div className="border-t border-(--color-border-subtle) px-4 py-2">{footer}</div>}
      </div>
    </div>
  );
}
