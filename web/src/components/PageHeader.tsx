import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { StatusBadge } from "./StatusBadge";

export interface Crumb {
  label: string;
  to?: string;
}

/** Uniform page header: breadcrumbs row, then title + status + copyable id + actions. */
export function PageHeader({ breadcrumbs, title, subtitle, status, id, actions }: {
  breadcrumbs?: Crumb[];
  title: ReactNode;
  subtitle?: ReactNode;
  status?: string;
  id?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="mb-4">
      {breadcrumbs && breadcrumbs.length > 0 && (
        <nav className="mb-1 flex items-center gap-1.5 text-xs text-(--color-tertiary)">
          {breadcrumbs.map((c, i) => (
            <span key={i} className="flex items-center gap-1.5">
              {i > 0 && <span>›</span>}
              {c.to
                ? <Link to={c.to} className="hover:text-(--color-fg)">{c.label}</Link>
                : <span>{c.label}</span>}
            </span>
          ))}
        </nav>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">{title}</h1>
        {status && <StatusBadge status={status} pulse />}
        {id && (
          <button
            className="mono cursor-copy text-xs text-(--color-tertiary) hover:text-(--color-fg)"
            title="click to copy"
            onClick={() => navigator.clipboard.writeText(id).catch(() => {})}
          >
            {id}
          </button>
        )}
        {subtitle && <span className="text-xs text-(--color-dim)">{subtitle}</span>}
        {actions && <div className="ml-auto flex items-center gap-2">{actions}</div>}
      </div>
    </div>
  );
}
