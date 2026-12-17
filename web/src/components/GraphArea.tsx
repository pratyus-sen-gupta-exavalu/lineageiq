import { useEffect, useState } from "react";
import { Columns3, Layers, Table2 } from "lucide-react";
import { api, type Scope, type Trace, type ViewDoc } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { cn } from "@/lib/utils";
import { LineageGraph } from "@/components/LineageGraph";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";

export function Radios<T extends string>({ value, onChange, options }: { value: T; onChange: (v: T) => void; options: [T, string][] }) {
  return (
    <RadioGroup value={value} onValueChange={(v) => onChange(v as T)} className="flex gap-4">
      {options.map(([v, l]) => (
        <div key={v} className="flex items-center gap-1.5"><RadioGroupItem id={`r-${v}`} value={v} /><Label htmlFor={`r-${v}`} className="cursor-pointer font-normal">{l}</Label></div>
      ))}
    </RadioGroup>
  );
}

/** A small segmented control. */
export function Segments<T extends string>({ value, onChange, options }: { value: T; onChange: (v: T) => void; options: [T, string, React.ElementType?][] }) {
  return (
    <div className="flex rounded-md border p-0.5">
      {options.map(([v, l, Icon]) => (
        <button key={v} onClick={() => onChange(v)} className={cn("flex items-center gap-1.5 rounded px-2.5 py-1 text-xs",
          value === v ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground")}>
          {Icon && <Icon className="h-3.5 w-3.5" />}{l}</button>))}
    </div>
  );
}

export const Empty = ({ children }: { children: React.ReactNode }) =>
  <div className="rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">{children}</div>;

type ViewType = "system" | "table" | "column";

/** A lineage in three view types: systems, tables, or the column-level graph. `scope` picks which lineage. */
export function GraphArea({ version, scope, height }: { version: number; scope: Scope; height?: number }) {
  const cfg = useConfig();
  const h = height ?? cfg.graph.height;
  const key = JSON.stringify(scope ?? null);
  const [type, setType] = useState<ViewType>("column");
  const [review, setReview] = useState(false);
  const [hops, setHops] = useState(cfg.graph.default_hops);
  const [view, setView] = useState<ViewDoc | null>(null);
  const [focus, setFocus] = useState("");
  const [over, setOver] = useState<Trace | null>(null);
  const [error, setError] = useState("");

  // another lineage or view type: drop the old picture at once; a plain refresh keeps it until the new one is there
  useEffect(() => { setView(null); setOver(null); }, [type, key]);
  useEffect(() => {
    if (type !== "column") return;
    let live = true;   // an answer that arrives after the choice changed again is ignored
    setError("");
    api.view(review, scope).then((v) => { if (live) { setView(v); setFocus((f) => (f === "all" || v.payload.cards.some((c) => c.id === f) ? f : v.default_focus ?? "all")); } })
      .catch((e) => { if (live) setError(String(e)); });
    return () => { live = false; };
  }, [type, review, version, key]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (type === "column") return;
    let live = true;
    setError("");
    api.overview(type, review, scope).then((o) => { if (live) setOver(o); }).catch((e) => { if (live) { setError(String(e)); setOver({ start: "", level: "table", cards: [], edges: [] }); } });
    return () => { live = false; };
  }, [type, review, version, key]); // eslint-disable-line react-hooks/exhaustive-deps

  const cards = [...(view?.payload.cards ?? [])].sort((a, b) => a.system.localeCompare(b.system) || a.subtitle.localeCompare(b.subtitle) || a.title.localeCompare(b.title));
  return (
    <div className="flex h-full flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Segments value={type} onChange={setType} options={[["system", "System view", Layers], ["table", "Table view", Table2], ["column", "Column view", Columns3]]} />
        {type === "column" && <>
          <Select value={focus} onValueChange={setFocus}><SelectTrigger className="h-8 w-72"><SelectValue placeholder="Pick an asset" /></SelectTrigger>
            <SelectContent><SelectItem value="all">All assets</SelectItem>{cards.map((c) => <SelectItem key={c.id} value={c.id}>{c.title} · {c.subtitle || c.system}</SelectItem>)}</SelectContent></Select>
          <div className="flex items-center gap-1.5"><span className="text-xs text-muted-foreground">Hops</span>
            <Select value={String(hops)} onValueChange={(v) => setHops(Number(v))}><SelectTrigger className="h-8 w-20"><SelectValue /></SelectTrigger>
              <SelectContent>{cfg.graph.hop_options.map((x) => <SelectItem key={x} value={String(x)}>{x >= 99 ? "All" : x}</SelectItem>)}</SelectContent></Select></div>
        </>}
        <div className="ml-auto flex items-center gap-2"><Switch id="rv" checked={review} onCheckedChange={setReview} /><Label htmlFor="rv" className="cursor-pointer text-xs font-normal">Show links waiting for review</Label></div>
      </div>
      {error && <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">{error}</div>}
      <div className="min-h-0 flex-1">
        {type === "column"
          ? (focus ? <iframe key={`${focus}-${hops}-${review}-${version}-${key}`} title="Lineage graph" src={api.viewUrl(focus === "all" ? null : focus, hops, review, scope)}
              className="w-full rounded-xl border bg-[#16191d]" style={{ height: h }} /> : <Empty>Loading…</Empty>)
          : !over ? <Empty>Loading…</Empty>
          : over.cards.length ? <LineageGraph trace={over} height={h} />
          : <Empty>No lineage between tables yet.</Empty>}
      </div>
    </div>
  );
}
