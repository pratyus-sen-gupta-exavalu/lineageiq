import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AlertTriangle, ArrowRight, CheckCircle2, Link2, Table2, Columns3, FlaskConical, Loader2 } from "lucide-react";
import { api, lineageScope, type Dashboard } from "@/lib/api";
import { useColors } from "@/lib/config";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

function Kpi({ icon: Icon, label, value, sub, tone }: { icon: React.ElementType; label: string; value: string; sub: string; tone?: "warn" | "good" }) {
  return (
    <Card>
      <CardContent className="p-4">
        <div className="flex items-center justify-between text-muted-foreground">
          <span className="text-xs font-medium">{label}</span>
          <Icon className={`h-4 w-4 ${tone === "warn" ? "text-amber-600" : tone === "good" ? "text-emerald-600" : ""}`} />
        </div>
        <div className="mt-2 text-2xl font-semibold tracking-tight">{value}</div>
        <div className="mt-0.5 text-xs text-muted-foreground">{sub}</div>
      </CardContent>
    </Card>
  );
}

function Meter({ pct }: { pct: number }) {
  return <div className="mt-2 h-1.5 w-full rounded-full bg-secondary"><div className="h-1.5 rounded-full bg-emerald-500" style={{ width: `${pct}%` }} /></div>;
}


export default function DashboardPage({ version, shown, goto }: { version: number; shown?: string | null; goto: (t: string) => void }) {
  const [d, setD] = useState<Dashboard | null>(null);
  const colors = useColors();
  const [err, setErr] = useState("");
  useEffect(() => { setD(null); }, [shown]);   // another lineage: no numbers of the previous one while the new ones load
  useEffect(() => {
    let live = true;
    setErr("");
    api.dashboard(lineageScope(shown)).then((x) => { if (live) setD(x); }).catch((e) => { if (live) setErr(String(e).replace(/^Error: \d+ /, "")); });
    return () => { live = false; };
  }, [version, shown]);
  if (!d) return err
    ? <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800">Could not load the dashboard: {err}</div>
    : <div className="flex items-center justify-center gap-2 p-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading dashboard…</div>;
  const k = d.kpis;
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-6">
        <Kpi icon={Table2} label="Tables" value={String(k.tables)} sub="across 3 systems" />
        <Kpi icon={Columns3} label="Columns" value={String(k.columns)} sub="incl. measures" />
        <Kpi icon={Link2} label="Live column links" value={String(k.live_links)} sub={`avg confidence ${k.avg_confidence.toFixed(2)}`} />
        <Kpi icon={AlertTriangle} label="Waiting for review" value={String(k.pending_review)} sub="human decision needed" tone={k.pending_review ? "warn" : "good"} />
        <Card><CardContent className="p-4">
          <div className="flex items-center justify-between text-muted-foreground"><span className="text-xs font-medium">Visuals traced to source</span><CheckCircle2 className="h-4 w-4 text-emerald-600" /></div>
          <div className="mt-2 text-2xl font-semibold tracking-tight">{k.visual_trace_pct}%</div>
          <div className="text-xs text-muted-foreground">{k.visuals_traced} of {k.visuals} visuals</div><Meter pct={k.visual_trace_pct} />
        </CardContent></Card>
        <Card><CardContent className="p-4">
          <div className="flex items-center justify-between text-muted-foreground"><span className="text-xs font-medium">Source columns in use</span><CheckCircle2 className="h-4 w-4 text-emerald-600" /></div>
          <div className="mt-2 text-2xl font-semibold tracking-tight">{k.source_usage_pct}%</div>
          <div className="text-xs text-muted-foreground">of {k.source_columns} source columns reach reports</div><Meter pct={k.source_usage_pct} />
        </CardContent></Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader><CardTitle className="text-sm">Estate by system</CardTitle><CardDescription>Tables and columns discovered</CardDescription></CardHeader>
          <CardContent><div className="h-56">
            <ResponsiveContainer><BarChart data={d.estate} margin={{ left: -15, top: 5 }}>
              <CartesianGrid vertical={false} stroke="#e2e8f0" /><XAxis dataKey="system" tickLine={false} axisLine={false} fontSize={12} /><YAxis tickLine={false} axisLine={false} fontSize={12} />
              <Tooltip cursor={{ fill: "#f1f5f9" }} /><Legend iconType="circle" wrapperStyle={{ fontSize: 12 }} />
              <Bar dataKey="tables" name="Tables" fill="#334155" radius={[4, 4, 0, 0]} /><Bar dataKey="columns" name="Columns" fill="#94a3b8" radius={[4, 4, 0, 0]} />
            </BarChart></ResponsiveContainer></div></CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle className="text-sm">How links were found</CardTitle><CardDescription>Live column links by method</CardDescription></CardHeader>
          <CardContent><div className="h-56">
            <ResponsiveContainer><BarChart data={d.links_by_method} layout="vertical" margin={{ left: 10 }}>
              <CartesianGrid horizontal={false} stroke="#e2e8f0" /><XAxis type="number" tickLine={false} axisLine={false} fontSize={12} allowDecimals={false} />
              <YAxis type="category" dataKey="method" tickLine={false} axisLine={false} fontSize={12} width={78} />
              <Tooltip cursor={{ fill: "#f1f5f9" }} />
              <Bar dataKey="links" name="Links" radius={[0, 4, 4, 0]}>{d.links_by_method.map((m) => <Cell key={m.method} fill={colors.method(m.method)} />)}</Bar>
            </BarChart></ResponsiveContainer></div></CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle className="text-sm">Confidence of live links</CardTitle><CardDescription>Auto-accepted at the threshold, 1.00 = declared</CardDescription></CardHeader>
          <CardContent><div className="h-56">
            <ResponsiveContainer><BarChart data={d.confidence} margin={{ left: -15, top: 5 }}>
              <CartesianGrid vertical={false} stroke="#e2e8f0" /><XAxis dataKey="bucket" tickLine={false} axisLine={false} fontSize={11} /><YAxis tickLine={false} axisLine={false} fontSize={12} allowDecimals={false} />
              <Tooltip cursor={{ fill: "#f1f5f9" }} /><Bar dataKey="links" name="Links" fill="#0f766e" radius={[4, 4, 0, 0]} />
            </BarChart></ResponsiveContainer></div></CardContent>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader className="flex-row items-start justify-between space-y-0">
            <div><CardTitle className="text-sm">Needs your decision</CardTitle><CardDescription>Highest-confidence links still waiting for review: edit the lineage to accept or reject them</CardDescription></div>
            <Button variant="outline" size="sm" onClick={() => goto("saved")}>Saved lineage<ArrowRight /></Button>
          </CardHeader>
          <CardContent>
            {d.pending.length === 0 ? <div className="rounded-lg bg-emerald-50 px-4 py-3 text-sm text-emerald-800">Nothing waiting. Every link is accepted or rejected.</div> : (
              <div className="divide-y">{d.pending.map((p) => (
                <div key={p.map_id} className="flex items-center gap-3 py-2.5 text-sm">
                  <div className="min-w-0 flex-1"><div className="truncate font-mono text-xs">{p.source}</div><div className="truncate font-mono text-xs text-muted-foreground">→ {p.target}</div></div>
                  <Badge variant="outline">{p.method}</Badge><Badge variant="warning">{p.confidence.toFixed(2)}</Badge>
                </div>))}</div>)}
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle className="text-sm">Sample-data evidence</CardTitle><CardDescription>Values compared when matching is on</CardDescription></CardHeader>
          <CardContent className="space-y-2 text-sm">
            <div className="flex items-center gap-2"><FlaskConical className="h-4 w-4 text-muted-foreground" />{d.sample_data.columns_profiled} columns profiled</div>
            {Object.entries(d.sample_data.evidence).length === 0 && <div className="text-xs text-muted-foreground">Turn on Sample-data matching and refresh to compare values.</div>}
            {Object.entries(d.sample_data.evidence).map(([k2, v]) => <div key={k2} className="flex justify-between"><span className="capitalize text-muted-foreground">{k2.replace("-", " ")}</span><span className="font-medium">{v}</span></div>)}
          </CardContent>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader><CardTitle className="text-sm">Flow between systems</CardTitle><CardDescription>Live column links by direction</CardDescription></CardHeader>
          <CardContent><div className="space-y-2">{d.flows.map((f, i) => (
            <div key={i} className="flex items-center gap-2 text-sm">
              <Badge variant="outline" style={{ borderColor: colors.system(f.src) }}>{f.src}</Badge><ArrowRight className="h-3.5 w-3.5 text-muted-foreground" />
              <Badge variant="outline" style={{ borderColor: colors.system(f.tgt) }}>{f.tgt}</Badge><span className="ml-auto font-medium">{f.links}</span>
            </div>))}</div></CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle className="text-sm">Source columns not reaching reports</CardTitle><CardDescription>{d.unused_total} source columns have no downstream use yet</CardDescription></CardHeader>
          <CardContent><div className="flex flex-wrap gap-1.5">{d.unused_source_columns.map((u, i) => <Badge key={i} variant="secondary" className="font-mono">{u.table}.{u.column}</Badge>)}
            {d.unused_total === 0 && <span className="text-sm text-muted-foreground">All source columns are used downstream.</span>}</div></CardContent>
        </Card>
      </div>
    </div>
  );
}
