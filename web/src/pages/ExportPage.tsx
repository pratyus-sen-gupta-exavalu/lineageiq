import { useEffect, useState } from "react";
import { Download, FileJson, FileText, Info as InfoIcon, ShieldCheck, Library } from "lucide-react";
import { api, lineageScope, type Direction, type Level, type NodeOption } from "@/lib/api";
import { Radios } from "@/components/GraphArea";
import { NodePicker } from "@/components/NodePicker";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

const FORMATS: Record<string, { icon: React.ElementType; text: string }> = {
  json: { icon: FileJson, text: "Property graph: nodes, edges, method and confidence. The canonical export for other tools." },
  openlineage: { icon: FileJson, text: "OpenLineage run events with column-lineage facets, for Marquez, OpenMetadata and other catalogs that ingest OpenLineage." },
  pdf: { icon: FileText, text: "Page 1 is the lineage diagram, the pages after it list every link with method, confidence and status." },
  purview: { icon: ShieldCheck, text: "Atlas entity payload for the Purview bulk-entity API: one lineage process per link, with column mappings at column level." },
  collibra: { icon: Library, text: "Custom technical lineage batch (metadata.json + lineage.json) as a zip, for the lineage harvester or Edge." },
};

export default function ExportPage({ version, shown }: { version: number; shown?: string | null }) {
  const [level, setLevel] = useState<Level>("column");
  const [format, setFormat] = useState("json");
  const [meta, setMeta] = useState<{ levels: Record<string, string>; formats: { id: string; label: string }[] } | null>(null);
  useEffect(() => { api.exportFormats().then(setMeta); }, []);
  const [scope, setScope] = useState<"all" | "node">("all");
  const [direction, setDirection] = useState<Direction>("both");
  const [opts, setOpts] = useState<NodeOption[]>([]);
  const [node, setNode] = useState("");
  const [busy, setBusy] = useState(false);
  const [notes, setNotes] = useState<string[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    api.nodes(level, "", lineageScope(shown)).then((o) => { if (live) { setOpts(o); setNode((c) => (o.some((x) => x.id === c) ? c : o[o.length - 1]?.id ?? "")); } }).catch(() => { if (live) setOpts([]); });
    return () => { live = false; };
  }, [level, version, shown]);

  const download = async () => {
    setBusy(true); setError(""); setNotes([]);
    try {
      const r = await fetch(api.exportUrl(level, format, scope === "node" ? node : undefined, direction, lineageScope(shown)));
      if (!r.ok) throw new Error(await r.text());
      const n = r.headers.get("X-Export-Notes");
      setNotes(n ? n.split(" | ") : []);
      const name = /filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") ?? "")?.[1] ?? `lineage.${format}`;
      const url = URL.createObjectURL(await r.blob());
      const a = Object.assign(document.createElement("a"), { href: url, download: name });
      document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  const F = FORMATS[format] ?? FORMATS.json;
  const label = meta?.formats.find((f) => f.id === format)?.label ?? format;

  return (
    <div className="mx-auto grid max-w-4xl gap-4">
      <Card>
        <CardHeader><CardTitle className="text-base">Export lineage</CardTitle><CardDescription>Choose the level first, then the file format.</CardDescription></CardHeader>
        <CardContent className="space-y-6">
          <section className="space-y-2.5">
            <div className="flex items-center gap-2"><span className="flex h-5 w-5 items-center justify-center rounded-full bg-primary text-[11px] font-semibold text-primary-foreground">1</span><Label className="text-sm font-semibold">Lineage level</Label></div>
            <Radios value={level} onChange={setLevel} options={Object.entries(meta?.levels ?? { table: "Object level", column: "Column level" }) as ["table" | "column", string][]} />
          </section>
          <section className="space-y-2.5">
            <div className="flex items-center gap-2"><span className="flex h-5 w-5 items-center justify-center rounded-full bg-primary text-[11px] font-semibold text-primary-foreground">2</span><Label className="text-sm font-semibold">File format</Label></div>
            <div className="max-w-sm"><Select value={format} onValueChange={setFormat}><SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>{(meta?.formats ?? []).map((f) => <SelectItem key={f.id} value={f.id}>{f.label}</SelectItem>)}</SelectContent></Select></div>
            <div className="flex max-w-xl items-start gap-2.5 rounded-lg bg-secondary px-3.5 py-2.5 text-sm text-muted-foreground"><F.icon className="mt-0.5 h-4 w-4 shrink-0" />{F.text}</div>
          </section>
          <section className="space-y-2.5">
            <div className="flex items-center gap-2"><span className="flex h-5 w-5 items-center justify-center rounded-full bg-muted text-[11px] font-semibold text-muted-foreground">3</span><Label className="text-sm font-semibold">Scope <span className="font-normal text-muted-foreground">(optional)</span></Label></div>
            <Radios value={scope} onChange={setScope} options={[["all", "Whole estate"], ["node", "Around one item"]]} />
            {scope === "node" && (
              <div className="grid max-w-2xl gap-3 sm:grid-cols-[1fr_auto]"><NodePicker options={opts} value={node} onChange={setNode} />
                <Radios value={direction} onChange={setDirection} options={[["upstream", "Upstream"], ["downstream", "Downstream"], ["both", "Both"]]} /></div>)}
          </section>
          <div className="flex items-center gap-3 border-t pt-4"><Button onClick={download} disabled={busy || (scope === "node" && !node)}><Download />{busy ? "Preparing…" : `Export ${label.split(" ")[0]}`}</Button>
            <span className="text-xs text-muted-foreground">Only accepted and auto-accepted links are exported.</span></div>
          {error && <div className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-2 text-sm text-red-800">{error}</div>}
          {notes.length > 0 && <div className="space-y-1 rounded-lg border bg-amber-50/60 px-3.5 py-2.5 text-xs text-amber-900">{notes.map((n, i) => <div key={i} className="flex gap-2"><InfoIcon className="mt-0.5 h-3.5 w-3.5 shrink-0" />{n}</div>)}</div>}
        </CardContent>
      </Card>
    </div>
  );
}
