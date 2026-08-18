import { useMemo, useState, type ReactNode } from "react";
import { Empty } from "./common";

export interface Column<T> {
  key: string;
  header: ReactNode;
  cell: (row: T) => ReactNode;
  /** comparator enables header-click sorting for this column */
  sort?: (a: T, b: T) => number;
  className?: string;
  headerClassName?: string;
}

interface Props<T> {
  rows: T[];
  columns: Column<T>[];
  keyFn: (row: T) => string;
  empty?: ReactNode;
  selectable?: boolean;
  selected?: Set<string>;
  onSelect?: (id: string) => void;
  onRowClick?: (row: T) => void;
  sortDefault?: { key: string; dir: "asc" | "desc" };
}

/** Compact generic table: sortable headers, optional selection checkboxes, row click. */
export function DataTable<T>({ rows, columns, keyFn, empty, selectable, selected, onSelect,
  onRowClick, sortDefault }: Props<T>) {
  const [sort, setSort] = useState(sortDefault ?? null);
  const sorted = useMemo(() => {
    if (!sort) return rows;
    const col = columns.find((c) => c.key === sort.key);
    if (!col?.sort) return rows;
    const dir = sort.dir === "asc" ? 1 : -1;
    return [...rows].sort((a, b) => dir * col.sort!(a, b));
  }, [rows, columns, sort]);

  const toggleSort = (key: string) => {
    setSort((s) => !s || s.key !== key ? { key, dir: "desc" }
      : s.dir === "desc" ? { key, dir: "asc" } : null);
  };

  return (
    <div className="overflow-x-auto rounded-lg border border-(--color-border) bg-(--color-panel)">
      <table className="w-full text-left text-sm">
        <thead className="text-xs uppercase tracking-wide text-(--color-dim)">
          <tr className="border-b border-(--color-border)">
            {selectable && <th className="w-8 px-2 py-1.5" />}
            {columns.map((c) => (
              <th key={c.key}
                className={`px-2 py-1.5 font-medium ${c.sort ? "cursor-pointer select-none hover:text-(--color-fg)" : ""} ${c.headerClassName ?? ""}`}
                onClick={c.sort ? () => toggleSort(c.key) : undefined}>
                {c.header}
                {sort?.key === c.key && <span className="ml-1">{sort.dir === "asc" ? "▲" : "▼"}</span>}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sorted.map((row) => {
            const id = keyFn(row);
            return (
              <tr key={id}
                className={`h-8 border-t border-(--color-border-subtle) first:border-0 hover:bg-(--color-panel2) ${onRowClick ? "cursor-pointer" : ""}`}
                onClick={onRowClick ? () => onRowClick(row) : undefined}>
                {selectable && (
                  <td className="px-2" onClick={(e) => e.stopPropagation()}>
                    <input type="checkbox" checked={selected?.has(id) ?? false}
                      onChange={() => onSelect?.(id)} />
                  </td>
                )}
                {columns.map((c) => (
                  <td key={c.key} className={`px-2 py-1 ${c.className ?? ""}`}>{c.cell(row)}</td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
      {rows.length === 0 && (empty ?? <Empty>no data</Empty>)}
    </div>
  );
}
