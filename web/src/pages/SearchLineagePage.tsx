import { useEffect, useMemo, useState } from "react";
import { Columns3, Table2 } from "lucide-react";
import { api, lineageScope, type Direction, type NodeOption, type SessionsDoc, type Trace, type TraceEdge } from "@/lib/api";
import { useColors } from "@/lib/config";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { LineageGraph } from "@/components/LineageGraph";
import { Empty, Radios } from "@/components/GraphArea";

type Hit = NodeOption & { level: "table" | "column" };
const ALL = "__all__";

/** Object types by node type; BI-tool nodes (Tableau, other tools) are named after their system. */
const TYPE_NAMES: Record<string, string> = {
  oracle_table: "Table", uc_table: "Table", oracle_column: "Column", uc_column: "Column",
  pbi_dataset: "Power BI semantic model", pbi_report: "Power BI report", pbi_table: "Power BI table", pbi_column: "Power BI column",
  pbi_measure: "Power BI measure", pbi_visual: "Power BI visual",
};
const typeName = (h: Hit) => TYPE_NAMES[h.type]
  ?? (h.type === "bi_table" ? `${h.system} data source` : h.type === "bi_container" ? `${h.system} workbook` : h.type === "bi_column" ? `${h.system} field`
  : h.level === "table" ? "Table" : "Column");

/** Search lineage by object type and name, then trace the picked object upstream / downstream. */
export default function SearchLineagePage({ doc, version, q, setQ }: { doc: SessionsDoc | null; version: number; q: string; setQ: (v: string) => void }) {
  const colors = useColors();
  const [lineage, setLineage] = useState(ALL);
  const [kind, setKind] = useState("Table");
  const [all, setAll] = useState<Hit[]>([]);
  const [pick, setPick] = useState<Hit | null>(null);
  const [direction, setDirection] = useState<Direction>("both");
  const [review, setReview] = useState(false);
  const [trace, setTrace] = useState<Trace | null>(null);
  const [edge, setEdge] = useState<TraceEdge | null>(null);
  const scope = lineageScope(lineage === ALL ? null : lineage);
  const saved = (doc?.lineages ?? []).filter((l) => l.versions > 0);

  useEffect(() => {
    let live = true;
    setPick(null);
    Promise.all([api.nodes("table", "", scope), api.nodes("column", "", scope)]).then(([t, c]) => {
      if (live) setAll([...t.map((x) => ({ ...x, level: "table" as const })), ...c.map((x) => ({ ...x, level: "column" as const }))]);
    }).catch(() => { if (live) setAll([]); });
    return () => { live = false; };
  }, [version, lineage]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!pick) { setTrace(null); return; }
    let live = true;
    api.trace(pick.id, pick.level, direction, review, scope).then((t) => { if (live) { setTrace(t); setEdge(null); } }).catch(() => { if (live) setTrace(null); });
    return () => { live = false; };
  }, [pick, direction, review, version]); // eslint-disable-line react-hooks/exhaustive-deps

  // object types present, tables first, then columns, then the rest alphabetically
  const kinds = useMemo(() => {
    const n = new Map<string, number>();
    all.forEach((h) => n.set(typeName(h), (n.get(typeName(h)) ?? 0) + 1));
    const rank = (k: string) => (k === "Table" ? 0 : k === "View" ? 1 : k === "Column" ? 2 : 3);
    return [...n.entries()].sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]));
  }, [all]);
  useEffect(() => { if (kinds.length && kind !== ALL && !kinds.some(([k]) => k === kind)) setKind(kinds[0][0]); }, [kinds]); // eslint-disable-line react-hooks/exhaustive-deps

  const hits = useMemo(() => {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    return all.filter((h) => (kind === ALL || typeName(h) === kind) && words.every((w) => `${h.label} ${h.system}`.toLowerCase().includes(w))).slice(0, 300);
  }, [all, q, kind]);
  const name = (id: string) => trace?.cards.flatMap((c) => c.rows.map((r) => ({ id: r.id, n: `${c.name}.${r.name}` })).concat({ id: c.id, n: c.name })).find((x) => x.id === id)?.n ?? id;

  return (
    <div className="space-y-3">
      <Card><CardContent className="flex flex-wrap items-end gap-3 p-3">
        <div className="w-56 space-y-1"><Label className="text-xs text-muted-foreground">Object type</Label>
          <Select value={kind} onValueChange={(v) => { setKind(v); setPick(null); }}><SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
            <SelectContent><SelectItem value={ALL}>Any type</SelectItem>{kinds.map(([k, n]) => <SelectItem key={k} value={k}>{k} <span className="text-muted-foreground">({n})</span></SelectItem>)}</SelectContent></Select></div>
        {q && <button className="mb-1 text-xs text-muted-foreground hover:text-foreground" onClick={() => setQ("")}>Clear search “{q}” ✕</button>}
        <div className="w-64 space-y-1"><Label className="text-xs text-muted-foreground">Lineage</Label>
          <Select value={lineage} onValueChange={setLineage}><SelectTrigger className="h-8"><SelectValue /></SelectTrigger>
            <SelectContent><SelectItem value={ALL}>All saved lineages</SelectItem>{saved.map((l) => <SelectItem key={l.lineage_id} value={l.lineage_id}>{l.name}</SelectItem>)}</SelectContent></Select></div>
      </CardContent></Card>

      {!saved.length ? <Empty>Nothing saved yet for this connection. Save a lineage first, then search it here.</Empty> :
      <div className="grid gap-3 lg:grid-cols-[320px_1fr]">
        <Card className="self-start"><CardContent className="p-0">
          <div className="border-b px-3 py-2 text-[11px] text-muted-foreground">{hits.length}{hits.length === 300 ? "+" : ""} {kind === ALL ? "object(s)" : kind.toLowerCase() + "(s)"}{q && <> matching “<b className="text-foreground">{q}</b>”</>}</div>
          <div className="max-h-[62vh] overflow-auto py-1">
            {hits.map((h) => (
              <button key={h.id} onClick={() => setPick(h)} className={cn("flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs hover:bg-muted", pick?.id === h.id && "bg-primary/10")}>
                {h.level === "table" ? <Table2 className="h-3.5 w-3.5 shrink-0 text-muted-foreground" /> : <Columns3 className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />}
                <span className="min-w-0 flex-1 leading-tight" title={h.label}>
                  <span className="block truncate font-mono font-medium">{h.label.split(".").pop()}</span>
                  {h.label.includes(".") && <span className="block truncate text-[10px] text-muted-foreground">{h.label.split(".").slice(0, -1).join(".")}</span>}
                </span>
                <span className="shrink-0 rounded px-1 text-[10px] text-white" style={{ background: colors.system(h.system) }}>{h.system}</span>
              </button>))}
            {!hits.length && <div className="p-4 text-center text-xs text-muted-foreground">Nothing matches.</div>}
          </div>
        </CardContent></Card>

        <div className="min-w-0 space-y-3">
          <Card><CardContent className="flex flex-wrap items-center gap-x-5 gap-y-2 p-3">
            <div className="min-w-0 text-sm">{pick ? <>Lineage of <b className="font-mono">{pick.label}</b> <Badge variant="outline" className="ml-1">{typeName(pick)}</Badge></> : <span className="text-muted-foreground">Pick an object on the left</span>}</div>
            <div className="ml-auto flex flex-wrap items-center gap-4">
              <Radios value={direction} onChange={setDirection} options={[["upstream", "Upstream"], ["downstream", "Downstream"], ["both", "Both"]]} />
              <div className="flex items-center gap-2"><Switch id="rev" checked={review} onCheckedChange={setReview} /><Label htmlFor="rev" className="cursor-pointer text-xs font-normal">Include links awaiting review</Label></div>
            </div>
          </CardContent></Card>
          {!pick ? <Empty>Choose an object type, type part of a name, then click a result to see where it comes from and where it goes.</Empty>
            : trace && trace.cards.length > 0 ? <LineageGraph trace={trace} onEdge={setEdge} height={540} /> : <Empty>No lineage found for this object.</Empty>}
          {edge && (
            <Card><CardContent className="flex flex-wrap items-center gap-3 p-3 text-sm">
              <span className="font-mono text-xs">{name(edge.source)}</span><span className="text-muted-foreground">→</span><span className="font-mono text-xs">{name(edge.target)}</span>
              <Badge variant="outline">{edge.method}</Badge><Badge variant={edge.confidence >= 1 ? "success" : "warning"}>{edge.confidence.toFixed(2)}</Badge><Badge variant="secondary">{edge.status}</Badge>
              {edge.reason && <span className="text-muted-foreground">{edge.reason}</span>}
            </CardContent></Card>)}
          {trace && trace.edges.length > 0 && (
            <Card><CardContent className="max-h-80 overflow-auto p-1">
              <Table><TableHeader><TableRow><TableHead>From</TableHead><TableHead>To</TableHead><TableHead>Relationship</TableHead><TableHead>Method</TableHead><TableHead>Confidence</TableHead></TableRow></TableHeader>
                <TableBody>{trace.edges.map((e, i) => (
                  <TableRow key={i}><TableCell className="py-1.5 font-mono text-xs">{name(e.source)}</TableCell><TableCell className="py-1.5 font-mono text-xs">{name(e.target)}</TableCell>
                    <TableCell className="py-1.5 text-xs">{e.relationship}</TableCell><TableCell className="py-1.5 text-xs">{e.method}</TableCell><TableCell className="py-1.5 text-xs">{e.confidence.toFixed(2)}</TableCell></TableRow>))}</TableBody></Table>
            </CardContent></Card>)}
        </div>
      </div>}
    </div>
  );
}
