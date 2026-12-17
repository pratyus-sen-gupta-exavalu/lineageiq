import { useEffect, useState } from "react";
import { ArrowRight, Database, Loader2, Workflow, X } from "lucide-react";
import { takeAdd } from "@/lib/addTo";
import { api, type ConnectionsDoc, type Info, type Job, type SessionsDoc } from "@/lib/api";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { AppSettingsPanel } from "@/components/SettingsForms";
import { ConnectSetup, type Chosen, type Kind } from "@/components/ConnectSetup";
import { LineageBuilder } from "@/components/LineageBuilder";

const MATCH: Record<Kind, (n: string) => boolean> = {
  databricks: () => false, oracle: (n) => /oracle/i.test(n), sourcedb: () => true, powerbi: (n) => /power\s*bi/i.test(n), tableau: (n) => /tableau/i.test(n),
  other: (n) => !/oracle|power\s*bi|tableau|databricks/i.test(n),
};

function Step({ n, title, children }: { n: number; title: string; children?: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2">
      <span className="flex h-5 w-5 items-center justify-center rounded-full bg-primary text-[10px] font-semibold text-primary-foreground">{n}</span>
      <span className="text-sm font-semibold">{title}</span>{children}
    </div>
  );
}

/** "+ Create lineage", all on one tab: 1 configure source and target side by side -> Next -> Map tables ->
 *  Map columns -> Preview -> name it and Save -> the Lineage Explorer (Saved lineage) opens on it. */
export default function CreateLineagePage({ status, doc, loading, version, job, onStarted, onChange, goto, onSaved }: {
  status: Info | null; doc: SessionsDoc | null; loading: boolean; version: number; job: Job | undefined;
  onStarted: (j: Job) => void; onChange: () => void | Promise<void>; goto: (tab: string) => void; onSaved: (lineageId: string) => void;
}) {
  const [cons, setCons] = useState<ConnectionsDoc | null>(null);
  const [pending, setPending] = useState<Chosen | null>(null);
  const [dSrc, setDSrc] = useState("");
  const [dTgt, setDTgt] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [flow, setFlow] = useState<"" | "new" | "existing">("");   // chosen first; nothing else is shown until then
  const [presetId, setPresetId] = useState("");   // "Add lineage" on a saved lineage
  useEffect(() => { const id = takeAdd(); if (id) { setPresetId(id); setFlow("existing"); } }, []);
  const [startedId, setStartedId] = useState("");   // the lineage this tab started (new, or an existing one being extended)
  const [starting, setStarting] = useState(false);
  const demo = status?.mode === "demo";
  const ready = !!status?.connection?.saved && !!status?.connected && !status?.loading;
  const s = doc?.session;

  useEffect(() => { if (!demo) api.connections().then(setCons).catch(() => setCons(null)); }, [version, demo]);
  useEffect(() => {
    if (!demo || !doc) return;
    setDSrc((x) => x || doc.sources.find((y) => y.configured)?.system || ""); setDTgt((x) => x || doc.targets.find((y) => y.configured)?.system || "");
  }, [demo, doc]);

  /** source / target are system names; "" is the Databricks side. */
  const start = async (source: string, target: string, lineageId = "", lineageName = "") => {
    setStarting(true); setMsg(null);
    try {
      const d = await api.startSession(lineageId ? { lineage_id: lineageId, name: lineageName, source, target } : { name: lineageName, source, target });
      if (d.session) setStartedId(d.session.lineage_id);
      await onChange();   // the builder opens once the screen has the new draft, never the start screen in between
      setPending(null); setFlow(""); setPresetId("");
    }
    catch (e) { setPending(null); setMsg({ ok: false, text: String(e).replace(/^Error: \d+ /, "") }); } finally { setStarting(false); }
  };
  // Next was clicked: once the saved connection is live, start the lineage with the chosen systems
  useEffect(() => {
    if (!pending || !ready || !doc || s || starting) return;
    // Databricks is one side (""); the other is the connection's source database, or the chosen target system
    if (pending.ucSide === "both") { start("Databricks", "Databricks", "", pending.lineageName); return; }   // Unity Catalog to Unity Catalog
    const src = pending.ucSide === "source" ? "" : doc.sources.find((x) => x.configured)?.system;   // one source database per connection
    const tgt = pending.ucSide === "target" ? "" : doc.targets.find((x) => x.configured && MATCH[pending.targetKind](x.system))?.system;
    if (src === undefined || tgt === undefined) { setPending(null); setMsg({ ok: false, text: "The connection saved, but that source or target was not found in it. Check its settings." }); return; }
    start(src, tgt, pending.lineageId, pending.lineageName);
  }, [pending, ready, doc, s, starting]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="space-y-3">
      {msg && <div className={cn("flex items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm", msg.ok ? "border-emerald-200 bg-emerald-50 text-emerald-900" : "border-red-200 bg-red-50 text-red-800")}>
        <span className="break-words">{msg.text}</span><button onClick={() => setMsg(null)} aria-label="Dismiss"><X className="h-4 w-4" /></button></div>}

      {loading && !s && !pending && !starting ? (
        <Card><CardContent className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />{status?.loading ? "Connecting and reading metadata…" : "Loading…"}</CardContent></Card>
      ) : s && (s.is_new || s.lineage_id === startedId) ? (
        <div className="space-y-2">
          <Step n={2} title="Build the lineage"><span className="text-xs text-muted-foreground">Map tables<ArrowRight className="mx-1 inline h-3 w-3" />Map columns<ArrowRight className="mx-1 inline h-3 w-3" />Preview<ArrowRight className="mx-1 inline h-3 w-3" />name it and Save</span></Step>
          <LineageBuilder session={s} systems={doc?.systems ?? {}} version={version} job={job} onStarted={onStarted} onChange={onChange}
            onDone={(text, lineageId) => { if (lineageId) onSaved(lineageId); else setMsg({ ok: true, text }); }} />
        </div>
      ) : s ? (
        <Card><CardContent className="flex flex-wrap items-center gap-3 p-4">
          <Step n={2} title="Lineage" />
          <span className="text-sm">You are editing <b>{s.lineage_name}</b>. Save or discard it before creating another lineage.</span>
          <Button size="sm" onClick={() => goto("saved")}>Continue editing</Button>
        </CardContent></Card>
      ) : pending || starting ? (
        <Card><CardContent className="flex items-center gap-2 p-4 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" />Connecting and reading metadata…</CardContent></Card>
      ) : (
        <div className="space-y-2">
          <Step n={1} title="Create lineage" />
          {demo ? (
            <Card><CardContent className="space-y-3 p-4">
              <Badge variant="secondary" className="w-fit"><Database className="mr-1 h-3 w-3" />Demo data</Badge>
              <div className="flex flex-wrap items-end gap-3">
                {([["Source", doc?.sources ?? [], dSrc, setDSrc], ["Target", doc?.targets ?? [], dTgt, setDTgt]] as const).map(([l, opts, v, set]) => (
                  <div key={l} className="w-56 space-y-1.5"><Label className="text-xs text-muted-foreground">{l}</Label>
                    <Select value={v || undefined} onValueChange={set}><SelectTrigger><SelectValue placeholder={`Pick a ${l.toLowerCase()}`} /></SelectTrigger>
                      <SelectContent>{opts.map((x) => <SelectItem key={x.system} value={x.system} disabled={!x.configured}>{x.system}</SelectItem>)}</SelectContent></Select></div>))}
              </div>
              {dSrc && dTgt && <div className="flex justify-end"><Button onClick={() => start(dSrc, dTgt)}><Workflow />Next<ArrowRight /></Button></div>}
            </CardContent></Card>
          ) : (
            <div className="space-y-4">
              <div className="grid gap-3 sm:grid-cols-2" role="radiogroup" aria-label="Create lineage">
                {([["new", "Create new lineage", "Pick a source and a target, then map tables and columns."],
                  ["existing", "Create from existing lineage", "Start from a saved lineage and add the side it is missing."]] as const).map(([id, title, desc]) => (
                  <button key={id} type="button" role="radio" aria-checked={flow === id} onClick={() => setFlow(id)}
                    className={cn("rounded-lg border bg-card p-4 text-left transition", flow === id ? "border-primary ring-1 ring-primary" : "hover:border-primary/50")}>
                    <div className="flex items-center gap-2 text-sm font-semibold">
                      <span className={cn("flex h-4 w-4 items-center justify-center rounded-full border", flow === id && "border-primary")}>{flow === id && <span className="h-2 w-2 rounded-full bg-primary" />}</span>{title}</div>
                    <div className="mt-1 pl-6 text-xs text-muted-foreground">{desc}</div>
                  </button>))}
              </div>
              {flow && <ConnectSetup key={flow} flow={flow} presetId={presetId} cons={cons} lineages={doc?.lineages ?? []} onChange={onChange} onNext={setPending} />}
            </div>
          )}
        </div>
      )}

      <AppSettingsPanel onSaved={onChange} />
    </div>
  );
}
