import { useEffect, useState } from "react";
import { api, lineageScope, type Impact, type NodeOption } from "@/lib/api";
import { useColors } from "@/lib/config";
import { LineageGraph } from "@/components/LineageGraph";
import { NodePicker } from "@/components/NodePicker";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

export default function ImpactPage({ version, shown }: { version: number; shown?: string | null }) {
  const colors = useColors();
  const [opts, setOpts] = useState<NodeOption[]>([]);
  const [col, setCol] = useState("");
  const [imp, setImp] = useState<Impact | null>(null);
  const starts = colors.impactStart;

  useEffect(() => { setImp(null); }, [shown]);   // another lineage: not the previous one's impact
  useEffect(() => {
    let live = true;
    api.nodes("column", "", lineageScope(shown)).then((o) => {
      if (!live) return;
      const src = o.filter((x) => starts.includes(x.system));
      setOpts(src);
      setCol((c) => (src.some((x) => x.id === c) ? c : src[0]?.id ?? ""));
    }).catch(() => { if (live) setOpts([]); });
    return () => { live = false; };
  }, [version, shown]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!col) return;
    let live = true;
    api.impact(col, lineageScope(shown)).then((x) => { if (live) setImp(x); }).catch(() => { if (live) setImp(null); });
    return () => { live = false; };
  }, [col, version, shown]);

  const c = imp?.counts;
  return (
    <div className="space-y-4">
      <Card><CardContent className="grid gap-4 p-4 lg:grid-cols-[1fr_auto_auto_auto]">
        <div className="space-y-2"><Label className="text-xs text-muted-foreground">If this {starts.join(" / ")} column changes…</Label><NodePicker options={opts} value={col} onChange={setCol} placeholder="Pick a source column" /></div>
        {([["Reports items affected", c?.affected], ["Visuals", c?.visuals], ["Measures / columns", c?.measures_columns]] as const).map(([l, v]) => (
          <div key={l} className="rounded-lg bg-secondary px-5 py-2"><div className="text-xs text-muted-foreground">{l}</div><div className="text-2xl font-semibold">{v ?? "–"}</div></div>))}
      </CardContent></Card>
      {opts.length === 0 && <div className="rounded-xl border border-dashed p-10 text-center text-sm text-muted-foreground">No {starts.join(" / ")} columns collected yet. Add the source connection in Settings and refresh.</div>}
      <div className="grid gap-4 lg:grid-cols-[1fr_320px]">
        {imp && imp.trace.cards.length > 1 ? <LineageGraph trace={imp.trace} height={520} /> : <div className="rounded-xl border border-dashed p-10 text-center text-sm text-muted-foreground">Nothing downstream of this column yet.</div>}
        <Card><CardHeader><CardTitle className="text-sm">Affected downstream</CardTitle><CardDescription>Visuals, measures and report columns</CardDescription></CardHeader>
          <CardContent className="p-2">
            {imp && imp.affected.length === 0 && <div className="p-3 text-sm text-muted-foreground">No reporting items depend on this column.</div>}
            {imp && imp.affected.length > 0 && <Table><TableHeader><TableRow><TableHead>Type</TableHead><TableHead>Name</TableHead></TableRow></TableHeader>
              <TableBody>{imp.affected.map((a) => <TableRow key={a.node_id}><TableCell><Badge variant="secondary">{a.node_type.replace(/^pbi_/, "")}</Badge></TableCell><TableCell className="text-xs">{a.name}</TableCell></TableRow>)}</TableBody></Table>}
          </CardContent></Card>
      </div>
    </div>
  );
}
