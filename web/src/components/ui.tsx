/** Small design-system primitives shared by every page (compact dark theme). */

import type { ButtonHTMLAttributes, ReactNode } from "react";

export function Card({ children, className = "" }: { children: ReactNode; className?: string }) {
  return (
    <div className={`rounded-lg border border-[--color-border] bg-[--color-panel] ${className}`}>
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
      <div className="flex items-center gap-2 border-b border-[--color-border-subtle] px-3 py-2">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-[--color-dim]">{title}</h3>
        {extra && <div className="ml-auto flex items-center gap-2">{extra}</div>}
      </div>
      <div className="p-3">{children}</div>
    </Card>
  );
}

type BtnVariant = "primary" | "ghost" | "danger" | "warn";

const BTN: Record<BtnVariant, string> = {
  primary: "bg-[--color-accent] text-black font-semibold hover:opacity-90 border-transparent",
  ghost: "border-[--color-border] text-[--color-dim] hover:text-[--color-fg] hover:bg-[--color-panel2]",
  danger: "border-[--color-danger]/40 text-[--color-danger] hover:bg-[--color-danger]/10",
  warn: "border-[--color-warning]/40 text-[--color-warning] hover:bg-[--color-warning]/10",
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
  success: "bg-[--color-success]/15 text-[--color-success] border-[--color-success]/40",
  warning: "bg-[--color-warning]/15 text-[--color-warning] border-[--color-warning]/40",
  danger: "bg-[--color-danger]/15 text-[--color-danger] border-[--color-danger]/40",
  info: "bg-[--color-info]/15 text-[--color-info] border-[--color-info]/40",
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
  "rounded border border-[--color-border] bg-black/30 px-2 py-1 text-sm outline-none focus:border-[--color-accent]";

export const SELECT = INPUT + " cursor-pointer";
