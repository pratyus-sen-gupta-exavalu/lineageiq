import type { Cardinality } from "@/lib/api";
import { cn } from "@/lib/utils";

export const cardinality = (s: number, t: number): Cardinality => (s <= 1 ? (t <= 1 ? "1:1" : "1:N") : t <= 1 ? "N:1" : "N:M");

/** The 1:1 / 1:N / N:1 / N:M badge of a mapping row (of columns or of tables). */
export function CardBadge({ c, noun = "column" }: { c: Cardinality; noun?: string }) {
  const title = {
    "1:1": `One ${noun} to one ${noun}`, "1:N": `One ${noun} feeds several ${noun}s`,
    "N:1": `Several ${noun}s are combined into one`, "N:M": `Several ${noun}s feed several ${noun}s`,
  }[c];
  return <span className={cn("rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold", c === "1:1" ? "bg-slate-100 text-slate-600" : "bg-sky-100 text-sky-800")} title={title}>{c}</span>;
}

/** A system with its readable name, e.g. "Databricks · Serverless Starter Warehouse · workspace". */
export function SystemName({ name, detail, color }: { name: string; detail?: string; color?: string }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5">
      {color && <span className="h-2 w-2 shrink-0 rounded-sm" style={{ background: color }} />}
      <span className="font-medium">{name}</span>
      {detail && <span className="truncate font-normal text-muted-foreground" title={detail}>({detail})</span>}
    </span>
  );
}

/** The method of a mapping row and its confidence, on one compact line. */
export function MethodTag({ label, color, confidence, band }: { label: string; color: string; confidence?: number; band?: string }) {
  const tone = band === "success" ? "text-emerald-700" : band === "warning" ? "text-amber-700" : band === "destructive" ? "text-red-700" : "text-muted-foreground";
  return (
    <span className="inline-flex max-w-[150px] items-center gap-1 whitespace-nowrap rounded border px-1.5 py-0.5 text-[10px] leading-none" style={{ borderColor: color }} title={label}>
      <span className="truncate">{label}</span>
      {confidence !== undefined && <span className={cn("font-mono font-semibold", tone)}>{confidence.toFixed(2)}</span>}
    </span>
  );
}
