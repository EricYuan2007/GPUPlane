import { useEffect, useState, type ReactNode } from "react";
import { INPUT, SELECT } from "./ui";

export interface FilterDef {
  key: string;
  label: string;
  value: string;
  options: { value: string; label: string }[];
  onChange: (v: string) => void;
}

interface Props {
  search?: string;
  searchPlaceholder?: string;
  onSearch?: (s: string) => void;
  filters?: FilterDef[];
  count?: number;
  /** right-aligned extra actions (e.g. compare/submit buttons) */
  extra?: ReactNode;
}

/** Search + select filters toolbar used by list pages. Filter values are owned
 *  by the page (usually URL search params); the search input debounces locally. */
export function FilterBar({ search, searchPlaceholder = "search…", onSearch, filters, count, extra }: Props) {
  const [text, setText] = useState(search ?? "");
  useEffect(() => { setText(search ?? ""); }, [search]);
  useEffect(() => {
    if (!onSearch) return;
    const t = setTimeout(() => onSearch(text), 200);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);

  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {onSearch && (
        <input value={text} onChange={(e) => setText(e.target.value)}
          placeholder={searchPlaceholder} className={`${INPUT} w-56`} />
      )}
      {filters?.map((f) => (
        <select key={f.key} value={f.value} onChange={(e) => f.onChange(e.target.value)}
          className={SELECT} title={f.label}>
          <option value="">{f.label}: all</option>
          {f.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      ))}
      {count !== undefined && (
        <span className="text-xs text-(--color-tertiary)">{count} items</span>
      )}
      {extra && <div className="ml-auto flex items-center gap-2">{extra}</div>}
    </div>
  );
}
