import { useEffect, useRef, useState } from "react";
import { ArrowRight, CheckCircle2, Circle, Loader2, Plus } from "lucide-react";
import { api, type ConnectionsDoc, type LineageInfo, type TestResult } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { cn } from "@/lib/utils";
import { takeAdd } from "@/lib/addTo";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { CONNECTION_SECTIONS, FieldInput, Msg } from "@/components/SettingsForms";

export type Kind = "databricks" | "oracle" | "sourcedb" | "powerbi" | "tableau" | "other";
/** Which connection form a system name uses (the backend's pair config names the systems; unknown targets use "Other tool"). */
const kindOf = (name: string): Kind => (/oracle/i.test(name) ? "oracle" : /power\s*bi/i.test(name) ? "powerbi" : /tableau/i.test(name) ? "tableau" : "other");
const HUB = "Databricks";
const UC = "databricks";   // the dropdown id of "Databricks / Unity Catalog"
const UC_OPTION = { id: UC, label: "Databricks / Unity Catalog" };
const NEW = "__new__";
/** What Next hands on: which side is Databricks, the other side's kind, and new lineage vs adding to a saved one. */
export interface Chosen { ucSide: "source" | "target"; targetKind: Kind; mode: "new" | "add"; lineageId: string; lineageName: string }

/** Step 1 of Create lineage: a Source and a Target dropdown side by side, each offering every system
 *  including Databricks / Unity Catalog. Exactly one side must be Databricks. Once both are connected, choose
 *  "Create new lineage" or "Add to existing lineage" and click Next. */
export function ConnectSetup({ cons, lineages, onChange, onNext }: {
  cons: ConnectionsDoc | null; lineages: LineageInfo[]; onChange: () => void; onNext: (c: Chosen) => void;
}) {
  const cfg = useConfig();
  // the choices come from the backend: the source databases it can read, and the configured Databricks -> Target pairs
  const SOURCES = [UC_OPTION, ...cfg.source_databases];
  const TARGETS = [UC_OPTION, ...cfg.pairs.filter((p) => p.source === HUB && p.target !== HUB).map((p) => ({ id: kindOf(p.target) as string, label: p.target }))];
  const [sel, setSel] = useState<string>("");
  const [name, setName] = useState("");
  const [vals, setVals] = useState<Record<string, Record<string, string>>>({});
  const [saved, setSaved] = useState<Record<string, Record<string, string>>>({});
  const [ok, setOk] = useState<Record<string, boolean>>({});
  const [msg, setMsg] = useState<Record<string, TestResult | null>>({});
  const [src, setSrc] = useState<string>("");   // "databricks", "oracle" or a SQL engine id
  const srcKind: Kind | "" = !src ? "" : src === UC ? "databricks" : src === "oracle" ? "oracle" : "sourcedb";
  const [tgt, setTgt] = useState<string>("");     // "databricks" or a target kind
  const tgtKind = tgt as Kind | "";
  const [mode, setMode] = useState<"new" | "add">("new");
  const [lineageId, setLineageId] = useState("");
  const preset = useRef<LineageInfo | null>(null);   // "Add lineage" on a saved lineage: survives the connection load that follows
  const [lineageName, setLineageName] = useState("");   // required before mapping: the new lineage, or the new part of an existing one
  const [busy, setBusy] = useState("");
  const [mask, setMask] = useState("••••••••");
  const [secrets, setSecrets] = useState<string[]>([]);
  const [err, setErr] = useState("");

  useEffect(() => { if (cons) { setMask(cons.mask); setSecrets(cons.secrets); setSel((s) => s || cons.active || NEW); } }, [cons]);
  useEffect(() => {
    if (!sel || !cons) return;
    setMsg({}); setErr("");
    if (sel === NEW) { setName(""); setVals({}); setSaved({}); setOk({}); setSrc(""); setTgt(""); return; }
    const c = cons.connections.find((x) => x.id === sel);
    api.connection(sel).then((d) => {
      setName(d.name); setVals(d.sections); setSaved(d.sections);
      setOk({ databricks: true, oracle: !!c?.systems.oracle, sourcedb: !!c?.systems.sourcedb, powerbi: !!c?.systems.powerbi, tableau: !!c?.systems.tableau, other: !!c?.systems.other });
      const s0 = c?.systems.oracle ? "oracle" : c?.systems.sourcedb ? d.sections.sourcedb?.SRCDB_ENGINE || "postgresql" : "";
      const t0 = TARGETS.find((t) => t.id !== UC && c?.systems[t.id as keyof typeof c.systems])?.id ?? "";
      // a saved connection with only one side set: Databricks is the other side
      setSrc(s0 || (t0 ? UC : "")); setTgt(t0 || (s0 ? UC : ""));
      if (preset.current) { applyPreset(preset.current); preset.current = null; }
    }).catch((e) => setErr(String(e)));
  }, [sel, cons]);

  const applyPreset = (l: LineageInfo) => {
    setMode("add"); setLineageId(l.lineage_id);
    if (l.source && !l.target) { setSrc(UC); setTgt((t) => (t === UC ? "" : t)); } else if (l.target && !l.source) { setTgt(UC); setSrc((x) => (x === UC ? "" : x)); }
  };
  // "Add lineage" on a saved lineage: open in add mode with Databricks already on the side it has
  useEffect(() => {
    if (!cons || !lineages.length) return;
    const id = takeAdd(); const l = id ? lineages.find((x) => x.lineage_id === id) : null;
    if (!l) return;
    preset.current = l; setSel(cons.active || NEW); applyPreset(l);
  }, [cons, lineages]); // eslint-disable-line react-hooks/exhaustive-deps

  const set = (sec: string, k: string, v: string) => { setVals((s) => ({ ...s, [sec]: { ...s[sec], [k]: v } })); setOk((o) => ({ ...o, [sec]: false })); setMsg((m) => ({ ...m, [sec]: null })); };
  const test = async (sec: string) => {
    setBusy(`test-${sec}`); setMsg((m) => ({ ...m, [sec]: null }));
    try { const r = await api.testConnection(sec, vals[sec] ?? {}, sel && sel !== NEW ? sel : undefined); setMsg((m) => ({ ...m, [sec]: r })); setOk((o) => ({ ...o, [sec]: r.ok })); }
    catch (e) { setMsg((m) => ({ ...m, [sec]: { ok: false, message: String(e).replace(/^Error: \d+ /, "") } })); setOk((o) => ({ ...o, [sec]: false })); }
    finally { setBusy(""); }
  };

  const pickSource = (id: string) => { setSrc(id); if (id !== "oracle" && id !== UC) { set("sourcedb", "SRCDB_ENGINE", id); setOk((o) => ({ ...o, sourcedb: false })); } };
  const bothUC = src === UC && tgt === UC, noUC = !!src && !!tgt && src !== UC && tgt !== UC;
  const rule = bothUC ? "Databricks to Databricks lineage is already available in Databricks. Pick a different system on one side."
    : noUC ? "Databricks / Unity Catalog must be one side of every lineage. Set Source or Target to Databricks / Unity Catalog." : "";
  const connected = !!srcKind && !!tgtKind && !!ok[srcKind] && !!ok[tgtKind] && !rule;
  const ucSide: "source" | "target" = src === UC ? "source" : "target";
  // a saved lineage can be extended with the side it lacks: its Databricks -> Target part, or its Source -> Databricks part
  const extendable = lineages.filter((l) => !l.deleted && !l.draft && l.versions > 0 && (ucSide === "source" ? !!l.source && !l.target : !l.source && !!l.target));
  const canAdd = !!cons && sel === cons.active && extendable.length > 0;
  const ready = connected && !!name.trim() && !!lineageName.trim() && (mode === "new" || (canAdd && !!lineageId));
  useEffect(() => { if (mode === "add" && !canAdd) setMode("new"); if (lineageId && !extendable.some((l) => l.lineage_id === lineageId)) setLineageId(""); }, [mode, canAdd, lineageId, extendable.length]); // eslint-disable-line react-hooks/exhaustive-deps
  const next = async () => {
    if (!srcKind || !tgtKind) return;
    setBusy("next"); setErr("");
    try {
      // one source database per connection: the one not picked is cleared (Databricks as the source leaves them alone)
      const v2 = srcKind === "databricks" ? vals : { ...vals, ...(srcKind === "oracle" ? { sourcedb: { ...vals.sourcedb, SRCDB_HOST: "", SRCDB_URL: "" } } : { oracle: { ...vals.oracle, ORACLE_DSN: "" } }) };
      const all = Object.values(v2).reduce((a, s) => ({ ...a, ...s }), {} as Record<string, string>);
      if (sel === NEW) await api.createConnection(name.trim(), all);
      else {
        if (JSON.stringify(v2) !== JSON.stringify(saved)) await api.updateConnection(sel, name.trim(), all);
        if (cons?.active !== sel) await api.activateConnection(sel);
      }
      onChange(); onNext({ ucSide, targetKind: tgtKind, mode, lineageId: mode === "add" ? lineageId : "", lineageName: lineageName.trim() });
    } catch (e) { setErr(String(e).replace(/^Error: \d+ /, "")); } finally { setBusy(""); }
  };

  const side = (title: string, opts: { id: string; label: string }[], value: string, setValue: (k: string) => void, kind: Kind | "") => {
    const S = CONNECTION_SECTIONS.find((x) => x.id === kind);
    return (
      <Card className="self-start"><CardContent className="space-y-4 p-5">
        <div className="flex items-center gap-2"><span className="text-sm font-semibold">{title}</span>
          {kind && ok[kind] && <Badge variant="success"><CheckCircle2 className="mr-1 h-3 w-3" />Connected</Badge>}</div>
        <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">Database</Label>
          <Select value={value || undefined} onValueChange={setValue}>
            <SelectTrigger><SelectValue placeholder={`Select ${title.toLowerCase()} database`} /></SelectTrigger>
            <SelectContent>{opts.map((o) => <SelectItem key={o.id} value={o.id}>{o.label}</SelectItem>)}</SelectContent></Select></div>
        {S && <div className="space-y-3 border-t pt-3">
          <p className="text-xs text-muted-foreground">{S.desc}</p>
          <div className="grid gap-3 sm:grid-cols-2">{S.fields.map((f) => (
            <FieldInput key={f.key} f={f} value={vals[S.id]?.[f.key] ?? ""} onChange={(v) => set(S.id, f.key, v)} secret={secrets.includes(f.key)} mask={mask}
              choices={cfg.setting_choices[f.key]} />))}</div>
          <Button size="sm" variant="outline" onClick={() => test(S.id)} disabled={!!busy}>
            {busy === `test-${S.id}` && <Loader2 className="animate-spin" />}Test &amp; connect</Button>
          <Msg m={msg[S.id]} />
        </div>}
      </CardContent></Card>);
  };

  // two small nodes: the two connections to make, each with its state
  const srcLabel = SOURCES.find((o) => o.id === src)?.label, tgtLabel = TARGETS.find((o) => o.id === tgt)?.label;
  const pill = (label: string, on: boolean) => (
    <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs", on ? "border-emerald-300 bg-emerald-50 text-emerald-800" : "bg-card text-muted-foreground")}>
      {on ? <CheckCircle2 className="h-3.5 w-3.5" /> : <Circle className="h-3.5 w-3.5" />}{label}
    </span>);
  const arrow = <ArrowRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />;
  const choice = (id: "new" | "add", title: string, desc: string, disabled = false) => (
    <button type="button" disabled={disabled} onClick={() => setMode(id)}
      className={cn("flex-1 rounded-lg border bg-card p-3 text-left transition", mode === id ? "border-primary ring-1 ring-primary" : "hover:border-primary/50", disabled && "cursor-not-allowed opacity-50")}>
      <div className="flex items-center gap-2 text-sm font-semibold">
        <span className={cn("flex h-4 w-4 items-center justify-center rounded-full border", mode === id && "border-primary")}>{mode === id && <span className="h-2 w-2 rounded-full bg-primary" />}</span>{title}</div>
      <div className="mt-1 text-xs text-muted-foreground">{desc}</div>
    </button>);
  return (
    <div className="space-y-5">
      <div className="flex flex-col items-center gap-2">
        <div className="flex flex-wrap items-center justify-center gap-2">
          {pill(srcLabel ? `${srcLabel} (source)` : "Source", !!srcKind && !!ok[srcKind])}{arrow}
          {pill(tgtLabel ? `${tgtLabel} (target)` : "Target", !!tgtKind && !!ok[tgtKind])}
        </div>
        <span className="text-xs text-muted-foreground">Databricks / Unity Catalog must be the source or the target. Connect both, then click Next.</span>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <div className="w-64 space-y-1.5"><Label className="text-xs text-muted-foreground">Saved connection</Label>
          <Select value={sel || undefined} onValueChange={(v) => { preset.current = null; setSel(v); }}><SelectTrigger><SelectValue placeholder="Pick a connection" /></SelectTrigger>
            <SelectContent>{(cons?.connections ?? []).map((c) => <SelectItem key={c.id} value={c.id}>{c.name}</SelectItem>)}
              <SelectItem value={NEW}><span className="inline-flex items-center gap-1.5"><Plus className="h-3.5 w-3.5" />New connection…</span></SelectItem></SelectContent></Select></div>
        <div className="w-64 space-y-1.5"><Label className="text-xs text-muted-foreground">Connection name</Label>
          <Input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="e.g. Sales workspace" /></div>
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-2">
        {side("Source", SOURCES, src, pickSource, srcKind)}
        {side("Target", TARGETS, tgt, setTgt, tgtKind)}
      </div>

      {rule && <div className="rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-900">{rule}</div>}
      {err && <div className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-800">{err}</div>}

      {connected && <div className="space-y-3">
        <div className="text-sm font-semibold">What do you want to do?</div>
        <div className="flex flex-wrap gap-3">
          {choice("new", "Create new lineage", ucSide === "source" ? "Start a new lineage from Databricks to the target. Name and save it; add the source side later."
            : "Start a new lineage from the source into Databricks. Name and save it; add the target side later.")}
          {choice("add", "Add to existing lineage", canAdd ? "Add the side a saved lineage is missing. The saved one stays as it is; the result is a new lineage."
            : cons && sel !== cons.active ? "Available once this connection is the active one." : "No saved lineage is missing this side yet.", !canAdd)}
        </div>
        {mode === "add" && canAdd && <div className="w-80 space-y-1.5"><Label className="text-xs text-muted-foreground">Saved lineage to add to</Label>
          <Select value={lineageId || undefined} onValueChange={setLineageId}><SelectTrigger><SelectValue placeholder="Pick a saved lineage" /></SelectTrigger>
            <SelectContent>{extendable.map((l) => <SelectItem key={l.lineage_id} value={l.lineage_id}>{l.name}</SelectItem>)}</SelectContent></Select></div>}
        <div className="w-96 max-w-full space-y-1.5">
          <Label className="text-xs text-muted-foreground">{mode === "add" ? "Name for the combined lineage (required)" : "Lineage name (required)"}</Label>
          <Input value={lineageName} onChange={(e) => setLineageName(e.target.value)} maxLength={120}
            placeholder={mode === "add" ? "e.g. Oracle to Power BI sales lineage" : "e.g. Oracle to Unity Catalog sales lineage"} /></div>
      </div>}

      {ready && <div className="flex justify-end">
        <Button onClick={next} disabled={!!busy}>{busy === "next" ? <Loader2 className="animate-spin" /> : null}Next<ArrowRight /></Button></div>}
    </div>
  );
}
