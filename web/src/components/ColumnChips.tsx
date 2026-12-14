import { useEffect, useMemo, useRef, useState } from "react";
import { Plus, Search, X } from "lucide-react";
import type { MapCol } from "@/lib/api";
import { cn } from "@/lib/utils";

/** One side of a mapping row: the chosen columns as chips, plus a searchable picker to add more.
 *  One chip = 1 column; several chips on a side make the row 1:N, N:1 or N:M. */
export function ColumnChips({ cols, value, onChange, placeholder, color, disabled, used, noun = "columns" }: {
  cols: (MapCol & { full?: string })[]; value: string[]; onChange: (v: string[]) => void; placeholder: string; color: string;
  disabled?: boolean; used?: Set<string>; noun?: string;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const box = useRef<HTMLDivElement>(null);
  const byId = useMemo(() => new Map(cols.map((c) => [c.id, c])), [cols]);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const options = cols.filter((c) => !value.includes(c.id) && (!q || `${c.name} ${c.full ?? ""}`.toLowerCase().includes(q.toLowerCase())));
  const add = (id: string) => { onChange([...value, id]); setQ(""); };

  return (
    <div ref={box} className="relative flex min-h-8 flex-wrap items-center gap-1">
      {value.map((id) => (
        <span key={id} className="inline-flex max-w-full items-center gap-1 rounded-md border bg-background py-0.5 pl-1.5 pr-1 font-mono text-xs"
          style={{ borderLeft: `3px solid ${color}` }} title={byId.get(id)?.full ?? (byId.get(id)?.dtype ? `${byId.get(id)?.name} · ${byId.get(id)?.dtype}` : undefined)}>
          <span className="truncate">{byId.get(id)?.name ?? id.split(".").pop()}</span>
          {!disabled && <button className="rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground" aria-label="Remove"
            onClick={() => onChange(value.filter((x) => x !== id))}><X className="h-3 w-3" /></button>}
        </span>
      ))}
      {!disabled && (
        <button onClick={() => setOpen((o) => !o)} className={cn("inline-flex items-center gap-1 rounded-md border border-dashed px-1.5 py-0.5 text-xs text-muted-foreground hover:border-primary hover:text-primary",
          !value.length && "w-full justify-start py-1")}>
          <Plus className="h-3 w-3" />{value.length ? "add" : placeholder}
        </button>
      )}
      {open && (
        <div className="absolute left-0 top-full z-30 mt-1 w-72 rounded-md border bg-card p-1 shadow-lg">
          <div className="relative mb-1"><Search className="absolute left-2 top-2 h-3.5 w-3.5 text-muted-foreground" />
            <input autoFocus value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${noun}`}
              onKeyDown={(e) => { if (e.key === "Enter" && options[0]) add(options[0].id); if (e.key === "Escape") setOpen(false); }}
              className="h-8 w-full rounded border bg-background pl-7 pr-2 text-xs outline-none focus:ring-2 focus:ring-ring" /></div>
          <div className="max-h-56 overflow-auto">
            {options.map((c) => (
              <button key={c.id} onClick={() => add(c.id)} title={c.full} className="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-xs hover:bg-muted">
                <span className="font-mono">{c.name}</span>
                {c.dtype && <span className="text-[10px] text-muted-foreground">{c.dtype.toLowerCase()}</span>}
                {used?.has(c.id) && <span className="ml-auto text-[10px] text-muted-foreground">mapped</span>}
              </button>
            ))}
            {!options.length && <div className="px-2 py-2 text-xs text-muted-foreground">No more {noun}</div>}
          </div>
        </div>
      )}
    </div>
  );
}
