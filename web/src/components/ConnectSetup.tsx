import { useEffect, useRef, useState } from "react";
import { ArrowRight, CheckCircle2, Circle, Info, Loader2, Plus } from "lucide-react";
import { api, type ConnectionsDoc, type LineageInfo, type TestResult } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { CONNECTION_SECTIONS, FieldInput, Msg } from "@/components/SettingsForms";

export type Kind = "databricks" | "oracle" | "sourcedb" | "powerbi" | "tableau" | "other";
/** Which connection form a system name uses (the backend's pair config names the systems; unknown targets use "Other tool"). */
const kindOf = (name: string): Kind => (/oracle/i.test(name) ? "oracle" : /power\s*bi/i.test(name) ? "powerbi" : /tableau/i.test(name) ? "tableau" : "other");
const HUB = "Databricks";
const UC = "databricks";   // the dropdown id of "Databricks / Unity Catalog"
const UC_OPTION = { id: UC, label: "Databricks / Unity Catalog" };
const NEW = "__new__";
const LIN = "lin:";   // a saved lineage picked in a dropdown: "lin:<lineage id>"
const OTHER = "other:";   // a BI tool from the catalogue: "other:Looker"
/** What Next hands on: which side is Databricks, the other side's kind, and new lineage vs adding to a saved one. */
export interface Chosen { ucSide: "source" | "target" | "both"; targetKind: Kind; mode: "new" | "add"; lineageId: string; lineageName: string }

/** Step 1 of Create lineage, after "Create new lineage" or "Create from existing lineage" was chosen.
 *  new: a Source and a Target dropdown side by side, each offering every system including Databricks / Unity Catalog.
 *  existing: pick a saved lineage first; the side it lacks is then configured the same way. */
export function ConnectSetup({ flow, presetId, cons, lineages, onChange, onNext }: {
  flow: "new" | "existing"; presetId?: string; cons: ConnectionsDoc | null; lineages: LineageInfo[]; onChange: () => void; onNext: (c: Chosen) => void;
}) {
  const cfg = useConfig();
  // the choices come from the backend: the source databases it can read, and the configured Databricks -> Target pairs
  const SOURCES = [UC_OPTION, ...cfg.source_databases];
  // BI tools: the configured pairs' targets (Power BI, Tableau), a catalogue of other tools, and any tool the user names
  const TARGETS = [UC_OPTION, ...cfg.pairs.filter((p) => p.source === HUB && p.target !== HUB && kindOf(p.target) !== "other").map((p) => ({ id: kindOf(p.target) as string, label: p.target })),
    ...(cfg.bi_tools ?? []).map((t) => ({ id: `${OTHER}${t}`, label: t })), { id: "other", label: "Other tool (name it yourself)" }];
  const [sel, setSel] = useState<string>("");
  const [name, setName] = useState("");
  const [vals, setVals] = useState<Record<string, Record<string, string>>>({});
  const [saved, setSaved] = useState<Record<string, Record<string, string>>>({});
  const [ok, setOk] = useState<Record<string, boolean>>({});
  const [msg, setMsg] = useState<Record<string, TestResult | null>>({});
  const [src, setSrc] = useState<string>("");   // "databricks", "oracle" or a SQL engine id
  const srcKind: Kind | "" = !src ? "" : src === UC || src.startsWith(LIN) ? "databricks" : src === "oracle" ? "oracle" : "sourcedb";
  const [tgt, setTgt] = useState<string>("");     // "databricks" or a target kind
  const tgtKind = (tgt.startsWith(OTHER) ? "other" : tgt.startsWith(LIN) ? "databricks" : tgt) as Kind | "";
  const mode: "new" | "add" = flow === "existing" ? "add" : "new";
  const lin = (id: string) => (id.startsWith(LIN) ? lineages.find((l) => l.lineage_id === id.slice(LIN.length)) : undefined);
  const srcLin = lin(src), tgtLin = lin(tgt);
  const lineageId = (srcLin ?? tgtLin)?.lineage_id ?? "";
  const preset = useRef<LineageInfo | null>(null);   // "Add lineage" on a saved lineage: survives the connection load that follows
  const [lineageName, setLineageName] = useState("");   // required before mapping: the new lineage, or the new part of an existing one
  const [busy, setBusy] = useState("");
  const [mask, setMask] = useState("••••••••");
  const [secrets, setSecrets] = useState<string[]>([]);
  const [err, setErr] = useState("");
  const [schemas, setSchemas] = useState<string[]>([]);
  const ALL = "__all__";
  // the schema list of the Unity Catalog, by name, once the Databricks connection works
  const ucOn = src === UC || tgt === UC || !!srcLin || !!tgtLin;
  const [schemaMsg, setSchemaMsg] = useState("");
  const loadSchemas = () => { setSchemaMsg("Loading schemas…"); return api.connectionSchemas(vals.databricks ?? {}, sel && sel !== NEW ? sel : undefined)
    .then((r) => { setSchemas(r.schemas); setSchemaMsg(r.schemas.length ? "" : "No schemas found in this catalog."); })
    .catch((e) => { setSchemas([]); setSchemaMsg(String(e).replace(/^Error: \d+ /, "").slice(0, 200)); }); };
  useEffect(() => { if (ucOn && sel && vals.databricks?.DATABRICKS_HOST) loadSchemas(); }, [ucOn, sel, ok.databricks, vals.databricks?.DATABRICKS_HOST, vals.databricks?.LINEAGEIQ_CATALOG]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (cons) { setMask(cons.mask); setSecrets(cons.secrets); setSel((s) => s || cons.active || NEW); } }, [cons]);
  useEffect(() => {
    if (!sel || !cons) return;
    setMsg({}); setErr("");
    if (sel === NEW) { setName(""); setVals({}); setSaved({}); setOk({}); setSrc(""); setTgt(""); return; }
    const c = cons.connections.find((x) => x.id === sel);
    api.connection(sel).then((d) => {
      setName(d.name); setVals(d.sections); setSaved(d.sections);
      setOk({ databricks: true, oracle: !!c?.systems.oracle, sourcedb: !!c?.systems.sourcedb, powerbi: !!c?.systems.powerbi, tableau: !!c?.systems.tableau, other: !!c?.systems.other });
      if (preset.current) { applyPreset(preset.current); preset.current = null; }
    }).catch((e) => setErr(String(e)));
  }, [sel, cons]);

  // a saved lineage is the starting point on the side it is open: its end (Source) or its start (Target)
  const applyPreset = (l: LineageInfo) => {
    if (l.source && !l.target) { setSrc(LIN + l.lineage_id); setTgt((t) => (t === UC || t.startsWith(LIN) ? "" : t)); }
    else { setTgt(LIN + l.lineage_id); setSrc((x) => (x === UC || x.startsWith(LIN) ? "" : x)); }
  };
  // "Add lineage" on a saved lineage opens this flow with that lineage already chosen
  useEffect(() => {
    const l = flow === "existing" && presetId && cons && !lineageId ? lineages.find((x) => x.lineage_id === presetId) : undefined;
    if (l) { preset.current = l; setSel((x) => cons?.active || x || NEW); applyPreset(l); }
  }, [presetId, cons, lineages, flow]); // eslint-disable-line react-hooks/exhaustive-deps

  const set = (sec: string, k: string, v: string) => { setVals((s) => ({ ...s, [sec]: { ...s[sec], [k]: v } })); setOk((o) => ({ ...o, [sec]: false })); setMsg((m) => ({ ...m, [sec]: null })); };
  const test = async (sec: string) => {
    setBusy(`test-${sec}`); setMsg((m) => ({ ...m, [sec]: null }));
    try { const r = await api.testConnection(sec, vals[sec] ?? {}, sel && sel !== NEW ? sel : undefined); setMsg((m) => ({ ...m, [sec]: r })); setOk((o) => ({ ...o, [sec]: r.ok })); }
    catch (e) { setMsg((m) => ({ ...m, [sec]: { ok: false, message: String(e).replace(/^Error: \d+ /, "") } })); setOk((o) => ({ ...o, [sec]: false })); }
    finally { setBusy(""); }
  };

  const pickSource = (id: string) => {
    setSrc(id);
    if (id.startsWith(LIN)) { setSel((x) => cons?.active || x || NEW); setTgt((t) => (t === UC || t.startsWith(LIN) ? "" : t)); }
    else if (id !== "oracle" && id !== UC) { set("sourcedb", "SRCDB_ENGINE", id === "other_sql" ? "" : id); setOk((o) => ({ ...o, sourcedb: false })); }
  };
  // a catalogue tool fills in the system name; "Other tool" leaves it for the user to type
  const pickTarget = (id: string) => {
    setTgt(id);
    if (id.startsWith(LIN)) { setSel((x) => cons?.active || x || NEW); setSrc((x) => (x === UC || x.startsWith(LIN) ? "" : x)); }
    else if (id.startsWith(OTHER)) { set("other", "OTHER_SYSTEM_NAME", id.slice(OTHER.length)); setVals((x) => ({ ...x, other: { ...x.other, OTHER_COLLECTOR: id.slice(OTHER.length) === "MicroStrategy" ? "microstrategy" : "file" } })); }
    else if (id === "other") { if (cfg.bi_tools?.includes(vals.other?.OTHER_SYSTEM_NAME ?? "")) set("other", "OTHER_SYSTEM_NAME", ""); setVals((x) => ({ ...x, other: { ...x.other, OTHER_COLLECTOR: "file" } })); }
  };
  const srcUC = src === UC || !!srcLin, tgtUC = tgt === UC || !!tgtLin;
  const bothUC = srcUC && tgtUC && !srcLin && !tgtLin, noUC = !!src && !!tgt && !srcUC && !tgtUC;
  // a saved lineage that ends at a reporting tool is an endpoint; one that starts at a source cannot get another source
  const endpoint = srcLin?.target ? `“${srcLin.name}” ends at ${srcLin.target}, a reporting tool. It is an endpoint, so no target can be added.`
    : tgtLin?.source ? `“${tgtLin.name}” already starts at ${tgtLin.source}, so no source can be added.` : "";
  const rule = endpoint || (noUC ? "Databricks / Unity Catalog must be one side of every lineage. Set Source or Target to Databricks / Unity Catalog." : "")
    || (mode === "add" && !lineageId && src && tgt ? "Pick a saved lineage as the starting point in Source or Target." : "");
  const connected = !!srcKind && !!tgtKind && !!ok[srcKind] && !!ok[tgtKind] && !rule;
  const ucSide: "source" | "target" | "both" = srcLin ? "source" : tgtLin ? "target" : bothUC ? "both" : src === UC ? "source" : "target";
  const onActive = !!cons && sel === cons.active;
  const ready = connected && !!lineageName.trim() && (mode === "new" || (!!lineageId && onActive));
  const next = async () => {
    if (!srcKind || !tgtKind) return;
    setBusy("next"); setErr("");
    try {
      // one source database per connection: the one not picked is cleared (Databricks as the source leaves them alone)
      const v2 = srcKind === "databricks" ? vals : { ...vals, ...(srcKind === "oracle" ? { sourcedb: { ...vals.sourcedb, SRCDB_HOST: "", SRCDB_URL: "" } } : { oracle: { ...vals.oracle, ORACLE_DSN: "" } }) };
      const all = Object.values(v2).reduce((a, s) => ({ ...a, ...s }), {} as Record<string, string>);
      // the connection is named after its catalog and workspace; there is nothing to type
      const host = (vals.databricks?.DATABRICKS_HOST ?? "").replace(/^https?:\/\//, "").split(".")[0];
      const connName = name.trim() || [vals.databricks?.LINEAGEIQ_CATALOG, host].filter(Boolean).join(" · ") || "Connection";
      if (sel === NEW) await api.createConnection(connName, all);
      else {
        if (JSON.stringify(v2) !== JSON.stringify(saved)) await api.updateConnection(sel, connName, all);
        if (cons?.active !== sel) await api.activateConnection(sel);
      }
      onChange(); onNext({ ucSide, targetKind: tgtKind, mode, lineageId: mode === "add" ? lineageId : "", lineageName: lineageName.trim() });
    } catch (e) { setErr(String(e).replace(/^Error: \d+ /, "")); } finally { setBusy(""); }
  };

  type Opt = { id: string; label: string; group?: string };
  const grouped = (opts: Opt[]) => [...new Set(opts.map((o) => o.group ?? ""))].map((g) => (
    <SelectGroup key={g}>{g && <SelectLabel>{g}</SelectLabel>}{opts.filter((o) => (o.group ?? "") === g).map((o) => <SelectItem key={o.id} value={o.id}>{o.label}</SelectItem>)}</SelectGroup>));
  const side = (title: string, opts: Opt[], value: string, setValue: (k: string) => void, kind: Kind | "", disabled = false, info = "") => {
    const S = CONNECTION_SECTIONS.find((x) => x.id === kind);
    return (
      <Card className="self-start"><CardContent className="space-y-4 p-5">
        <div className="flex items-center gap-2"><span className="text-sm font-semibold">{title}</span>
          {kind && ok[kind] && <Badge variant="success"><CheckCircle2 className="mr-1 h-3 w-3" />Connected</Badge>}</div>
        {info && <p className="flex items-start gap-1.5 text-xs text-muted-foreground" title={info}><Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-600" /><span>{info}</span></p>}
        <div className="space-y-1.5">
          <Select value={value || undefined} onValueChange={setValue} disabled={disabled}>
            <SelectTrigger aria-label={title}><SelectValue placeholder={disabled ? "Not available for this lineage" : `Select ${title.toLowerCase()}`} /></SelectTrigger>
            <SelectContent>{grouped(opts)}</SelectContent></Select></div>
        {S && <div className="space-y-3 border-t pt-3">
          <p className="text-xs text-muted-foreground">{S.desc}</p>
          <div className="grid gap-3 sm:grid-cols-2">{S.fields.filter((f) => f.key !== "UC_SCHEMAS" && !(S.id === "other" && ((vals.other?.OTHER_COLLECTOR || "file") === "microstrategy" ? f.key === "OTHER_METADATA_FILE" : f.key.startsWith("MSTR_")))).map((f) => (
            <FieldInput key={f.key} f={f} value={vals[S.id]?.[f.key] ?? ""} onChange={(v) => set(S.id, f.key, v)} secret={secrets.includes(f.key)} mask={mask}
              choices={cfg.setting_choices[f.key]} />))}</div>
          {S.id === "databricks" && <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">Schema</Label>
            <Select value={vals.databricks?.UC_SCHEMAS || ALL} onValueChange={(v) => setVals((x) => ({ ...x, databricks: { ...x.databricks, UC_SCHEMAS: v === ALL ? "" : v } }))}>
              <SelectTrigger><SelectValue placeholder="All schemas" /></SelectTrigger>
              <SelectContent><SelectItem value={ALL}>All schemas</SelectItem>
                {[...new Set([...(vals.databricks?.UC_SCHEMAS ? [vals.databricks.UC_SCHEMAS] : []), ...schemas])].map((n) => <SelectItem key={n} value={n}>{n}</SelectItem>)}</SelectContent></Select>
            <p className="text-[11px] text-muted-foreground">{schemaMsg || "Only this schema's tables are used. Blank = all schemas."}
              {!schemaMsg.startsWith("Loading") && schemaMsg && <button type="button" className="ml-1 underline" onClick={loadSchemas}>Retry</button>}</p></div>}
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
  // saved lineage names appear only in "Create from existing lineage"; they are offered in both dropdowns
  const path = (l: LineageInfo) => `${l.source || "Databricks"} → ${l.target || "Databricks"}`;
  const savedOpts: Opt[] = mode === "add" ? lineages.filter((l) => !l.deleted && !l.draft && l.versions > 0 && (l.source || l.target))
    .map((l) => ({ id: LIN + l.lineage_id, label: `${l.name} · ${path(l)}`, group: "Saved lineages" })) : [];
  const sys = (o: Opt[]) => (mode === "add" ? o.map((x) => ({ ...x, group: "Systems" })) : o);
  const srcOpts: Opt[] = tgtLin ? SOURCES.filter((o) => o.id !== UC) : [...savedOpts, ...sys(SOURCES)];
  const tgtOpts: Opt[] = srcLin ? TARGETS.filter((o) => o.id !== UC) : [...savedOpts, ...sys(TARGETS)];
  // one line saying why each side can (or cannot) be what is picked; only in "Create from existing lineage"
  const srcInfo = mode !== "add" ? "" : srcLin ? (srcLin.target ? `“${srcLin.name}” ends at ${srcLin.target}, a reporting tool, so it cannot be a source.`
      : `“${srcLin.name}” can be the source: it ends at Databricks, so a target can be added after it.`)
    : tgtLin ? `A source database can be added before “${tgtLin.name}”, which starts at Databricks.`
    : "Pick a saved lineage that ends at Databricks (to add a target after it), or a source database. Reporting tools cannot be sources.";
  const tgtInfo = mode !== "add" ? "" : tgtLin ? (tgtLin.source ? `“${tgtLin.name}” already starts at ${tgtLin.source}, so it cannot take another source.`
      : `“${tgtLin.name}” can be the target: it starts at Databricks, so a source can be added before it.`)
    : srcLin ? (srcLin.target ? `No target can be added: “${srcLin.name}” ends at a reporting tool, which is an endpoint.` : `Pick the reporting tool to add after “${srcLin.name}”.`)
    : "Pick a saved lineage that starts at Databricks (to add a source before it), or a reporting tool.";
  const showSetup = true;
  return (
    <div className="space-y-5">
      {showSetup && <>
      <div className="flex flex-col items-center gap-2">
        <div className="flex flex-wrap items-center justify-center gap-2">
          {pill(srcLabel ? `${srcLabel} (source)` : "Source", !!srcKind && !!ok[srcKind])}{arrow}
          {pill(tgtLabel ? `${tgtLabel} (target)` : "Target", !!tgtKind && !!ok[tgtKind])}
        </div>
        <span className="text-xs text-muted-foreground">Databricks / Unity Catalog must be the source, the target, or both. Connect both, then click Next.</span>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <div className="w-64 space-y-1.5"><Label className="text-xs text-muted-foreground">Saved connection</Label>
          <Select value={sel || undefined} onValueChange={(v) => { preset.current = null; setSel(v); }}><SelectTrigger><SelectValue placeholder="Pick a connection" /></SelectTrigger>
            <SelectContent>{(cons?.connections ?? []).map((c) => <SelectItem key={c.id} value={c.id}>{c.name}</SelectItem>)}
              <SelectItem value={NEW}><span className="inline-flex items-center gap-1.5"><Plus className="h-3.5 w-3.5" />New connection…</span></SelectItem></SelectContent></Select></div>
      </div>

      <div className="w-96 max-w-full space-y-1.5">
        <Label className="text-xs text-muted-foreground">{mode === "add" ? "Lineage name (required)" : "Lineage name (required)"}</Label>
        <Input value={lineageName} onChange={(e) => setLineageName(e.target.value)} maxLength={120}
          placeholder={mode === "add" ? "e.g. Oracle to Power BI sales lineage" : "e.g. Oracle to Unity Catalog sales lineage"} /></div>

      {rule && <div className="rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-900">{rule}</div>}
      {mode === "add" && !src && !tgt && <div className="text-xs text-muted-foreground">Pick a saved lineage in Source (to add a target after it) or in Target (to add a source before it).</div>}
      {mode === "add" && cons && !onActive && <div className="rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-900">Saved lineages belong to the active connection. Pick it to extend one.</div>}
      {err && <div className="rounded-md bg-red-50 px-3 py-2 text-xs text-red-800">{err}</div>}

      <div className="grid items-start gap-4 lg:grid-cols-2">
        {side("Source", srcOpts, src, pickSource, srcKind, !!tgtLin?.source, srcInfo)}
        {side("Target", tgtOpts, tgt, pickTarget, tgtKind, !!srcLin?.target, tgtInfo)}
      </div>

      {ready && <div className="flex justify-end">
        <Button onClick={next} disabled={!!busy}>{busy === "next" ? <Loader2 className="animate-spin" /> : null}Next<ArrowRight /></Button></div>}
      </>}
    </div>
  );
}
