import { useEffect, useState } from "react";
import { CheckCircle2, ChevronDown, ChevronRight, Database, Gauge, KeyRound, Loader2, Save, Sparkles, Trash2, XCircle } from "lucide-react";
import { api, type SettingsDoc, type TestResult } from "@/lib/api";
import { useConfig } from "@/lib/config";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

type Field = { key: string; label: string; help?: string; kind?: "text" | "choice" | "range" | "number" | "provider" };
type Section = { id: string; title: string; desc: string; icon: React.ElementType; testable: boolean; fields: Field[] };

/** The systems of a connection. Databricks (with its one Unity Catalog) is required; the rest are optional. */
export const CONNECTION_SECTIONS: Section[] = [
  { id: "databricks", title: "Databricks / Unity Catalog", desc: "The lineage works inside this one Unity Catalog: its tables and columns are read live from information_schema, never copied. Saved lineages are kept in a fixed place in Databricks. The token needs the sql, unity-catalog and pipelines scopes.", icon: Database, testable: true,
    fields: [{ key: "DATABRICKS_HOST", label: "Workspace URL", help: "Base URL only; any /browse/... part is dropped on save." }, { key: "DATABRICKS_TOKEN", label: "Personal access token" },
      { key: "DATABRICKS_WAREHOUSE_ID", label: "SQL warehouse ID" }, { key: "LINEAGEIQ_CATALOG", label: "Unity Catalog", help: "The catalog this connection's lineage covers." },
      { key: "UC_SCHEMAS", label: "Schema", help: "Pick the schema by name. Blank = all schemas." }] },
  { id: "oracle", title: "Oracle (source)", desc: "Source system columns, so lineage reaches back to the source.", icon: Database, testable: true,
    fields: [{ key: "ORACLE_DSN", label: "DSN", help: "host:port/service" }, { key: "ORACLE_USER", label: "User" }, { key: "ORACLE_PASSWORD", label: "Password" }, { key: "ORACLE_SCHEMAS", label: "Schemas", help: "Comma-separated." }] },
  { id: "sourcedb", title: "Database (source)", desc: "Any SQL database: its schemas, tables, columns and keys are read through SQLAlchemy with a read-only account. Needs the engine's Python driver on the server.", icon: Database, testable: true,
    fields: [{ key: "SRCDB_HOST", label: "Host" }, { key: "SRCDB_PORT", label: "Port", help: "Blank = the engine's default." }, { key: "SRCDB_DATABASE", label: "Database" },
      { key: "SRCDB_USER", label: "User" }, { key: "SRCDB_PASSWORD", label: "Password" }, { key: "SRCDB_SCHEMAS", label: "Schemas", help: "Comma-separated; blank = all." },
      { key: "SRCDB_URL", label: "Or a full SQLAlchemy URL", help: "Replaces the fields above, e.g. postgresql+psycopg2://user:pass@host/db" }] },
  { id: "powerbi", title: "Power BI (target)", desc: "Reports, semantic models and visuals.", icon: Database, testable: true,
    fields: [{ key: "PBI_TENANT_ID", label: "Azure tenant ID" }, { key: "PBI_CLIENT_ID", label: "App (client) ID" }, { key: "PBI_CLIENT_SECRET", label: "Client secret" },
      { key: "PBI_WORKSPACES", label: "Workspace IDs", help: "Comma-separated; blank = all." }, { key: "PBI_COLLECTOR", label: "Collector", kind: "choice" }] },
  { id: "tableau", title: "Tableau (target)", desc: "Data sources (published or in workbooks), their fields and the Databricks columns they read, via the Metadata API. Read-only.", icon: Database, testable: true,
    fields: [{ key: "TABLEAU_SERVER", label: "Server URL", help: "e.g. https://10ax.online.tableau.com" }, { key: "TABLEAU_SITE", label: "Site", help: "The site's content URL; blank for the default site." },
      { key: "TABLEAU_PAT_NAME", label: "Personal access token name" }, { key: "TABLEAU_PAT_SECRET", label: "Personal access token secret" },
      { key: "TABLEAU_FILE", label: "Or a metadata file", help: "CSV/JSON export instead of a connection: container, table_name, column_name, data_type, source_table, source_column." }] },
  { id: "other", title: "Other tool (target)", desc: "Any other BI or downstream tool: read live with the built-in MicroStrategy extractor, or described in a metadata file (Looker, Qlik …).", icon: Database, testable: true,
    fields: [{ key: "OTHER_SYSTEM_NAME", label: "System name", help: "Shown in the lineage, e.g. Looker." },
      { key: "OTHER_COLLECTOR", label: "How it is read", kind: "choice", help: "file = a metadata file; microstrategy = connect to MicroStrategy." },
      { key: "MSTR_URL", label: "MicroStrategy URL", help: "e.g. https://env.example.com/MicroStrategyLibrary" }, { key: "MSTR_USER", label: "User" }, { key: "MSTR_PASSWORD", label: "Password" },
      { key: "MSTR_PROJECT_ID", label: "Project ID", help: "The project to read." }, { key: "MSTR_LOGIN_MODE", label: "Login mode", help: "1 = standard (default), 16 = LDAP …" },
      { key: "OTHER_METADATA_FILE", label: "Metadata file", help: "CSV or JSON, one row per column: container, table_name, column_name, data_type, source_table (catalog.schema.table), source_column." }] },
];

const APP_SECTIONS: Section[] = [
  { id: "llm", title: "LLM for column matching", desc: "Used only for column pairs the rules could not settle. Answers are cached.", icon: Sparkles, testable: true,
    fields: [{ key: "LLM_PROVIDER", label: "Provider", kind: "provider" }, { key: "LLM_MODEL", label: "Model", help: "Blank = the provider default." },
      { key: "GROQ_API_KEY", label: "Groq API key" }, { key: "OPENAI_API_KEY", label: "OpenAI API key" }, { key: "GEMINI_API_KEY", label: "Gemini API key" }] },
  { id: "matching", title: "Matching", desc: "At or above auto-accept a suggestion is pre-ticked; between the two it waits for review; below it is dropped.", icon: Gauge, testable: false,
    fields: [{ key: "AUTO_THRESHOLD", label: "Auto-accept at confidence", kind: "range" }, { key: "REVIEW_THRESHOLD", label: "Suggest from", kind: "range" },
      { key: "SAMPLE_MATCHING", label: "Sample-data matching", kind: "choice", help: "Compares a few hundred values per column. Only counts, patterns and hashed sketches are stored." },
      { key: "SAMPLE_ROWS", label: "Rows to sample", kind: "number" }, { key: "SAMPLE_EXCLUDE", label: "Extra columns to skip", help: "Comma-separated name fragments; ssn, password, card are always skipped." }] },
];
const KEY_FOR: Record<string, string> = { groq: "GROQ_API_KEY", openai: "OPENAI_API_KEY", gemini: "GEMINI_API_KEY" };

export function Msg({ m }: { m: TestResult | null | undefined }) {
  if (!m) return null;
  return <div className={cn("flex items-start gap-2 rounded-md px-3 py-2 text-xs", m.ok ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800")}>
    {m.ok ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" /> : <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />}<span className="break-words">{m.message}</span></div>;
}

export function FieldInput({ f, value, onChange, secret, mask, placeholder, choices, range }: {
  f: Field; value: string; onChange: (v: string) => void; secret: boolean; mask: string; placeholder?: string;
  choices?: string[]; range?: [number, number, number];
}) {
  let input: React.ReactNode;
  if (f.kind === "choice" || f.kind === "provider") input = (
    <Select value={value || choices?.[0]} onValueChange={onChange}><SelectTrigger><SelectValue /></SelectTrigger>
      <SelectContent>{(choices ?? []).map((c) => <SelectItem key={c} value={c}>{c}</SelectItem>)}</SelectContent></Select>);
  else if (f.kind === "range") {
    const [min, max, step] = range ?? [0, 1, 0.01];
    input = <div className="flex items-center gap-3"><input type="range" className="h-2 w-full accent-[hsl(var(--primary))]" min={min} max={max} step={step} value={value || String(min)}
      onChange={(e) => onChange(Number(e.target.value).toFixed(2))} /><span className="w-10 text-sm tabular-nums">{Number(value || min).toFixed(2)}</span></div>;
  } else input = <Input type={secret ? "password" : f.kind === "number" ? "number" : "text"} value={value} autoComplete="off" placeholder={placeholder}
    onChange={(e) => onChange(e.target.value)} onFocus={(e) => { if (secret && value === mask) e.currentTarget.select(); }} />;
  return <div className="space-y-1.5"><Label className="text-xs text-muted-foreground">{f.label}{secret && <KeyRound className="ml-1 inline h-3 w-3" />}</Label>{input}
    {f.help && <p className="text-[11px] text-muted-foreground">{f.help}</p>}</div>;
}

/** A new connection (id null) or a saved one: name, the systems' settings with a Test per system, Save. */
export function ConnectionForm({ id, onSaved, onDeleted, onCancel }: {
  id: string | null; onSaved: (id: string, text: string) => void; onDeleted?: () => void; onCancel?: () => void;
}) {
  const cfg = useConfig();
  const [name, setName] = useState("");
  const [vals, setVals] = useState<Record<string, Record<string, string>>>({});
  const [saved, setSaved] = useState<Record<string, Record<string, string>>>({});
  const [mask, setMask] = useState("••••••••");
  const [secrets, setSecrets] = useState<string[]>([]);
  const [msg, setMsg] = useState<Record<string, TestResult | null>>({});
  const [busy, setBusy] = useState("");
  const [open, setOpen] = useState<Record<string, boolean>>({ databricks: true });

  useEffect(() => {
    api.connections().then((d) => { setMask(d.mask); setSecrets(d.secrets); });
    if (id) api.connection(id).then((c) => { setName(c.name); setVals(c.sections); setSaved(c.sections); });
    else { setName(""); setVals({}); setSaved({}); }
    setMsg({});
  }, [id]);

  const set = (sec: string, k: string, v: string) => setVals((s) => ({ ...s, [sec]: { ...s[sec], [k]: v } }));
  const all = () => Object.values(vals).reduce((a, s) => ({ ...a, ...s }), {} as Record<string, string>);
  const test = async (sec: string) => {
    setBusy(`test-${sec}`); setMsg((m) => ({ ...m, [sec]: null }));
    try { setMsg((m) => ({ ...m, [sec]: null })); const r = await api.testConnection(sec, vals[sec] ?? {}, id ?? undefined); setMsg((m) => ({ ...m, [sec]: r })); }
    catch (e) { setMsg((m) => ({ ...m, [sec]: { ok: false, message: String(e) } })); } finally { setBusy(""); }
  };
  const save = async () => {
    setBusy("save"); setMsg((m) => ({ ...m, _: null }));
    try {
      if (id) { await api.updateConnection(id, name, all()); onSaved(id, `Saved “${name}”.`); }
      else { const r = await api.createConnection(name, all()); onSaved(r.id, `Connection “${name}” saved and selected.`); }
    } catch (e) { setMsg((m) => ({ ...m, _: { ok: false, message: String(e).replace(/^Error: \d+ /, "") } })); } finally { setBusy(""); }
  };
  const remove = async () => {
    if (!id || !window.confirm(`Delete the connection “${name}”? Its saved lineages stay in Databricks; adding the connection again shows them.`)) return;
    setBusy("delete");
    try { await api.deleteConnection(id); onDeleted?.(); } catch (e) { setMsg((m) => ({ ...m, _: { ok: false, message: String(e) } })); } finally { setBusy(""); }
  };
  const dirty = (sec: string) => JSON.stringify(vals[sec] ?? {}) !== JSON.stringify(saved[sec] ?? {});

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-end gap-3">
        <div className="w-72 space-y-1.5"><Label className="text-xs text-muted-foreground">Connection name</Label>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Sales workspace" maxLength={120} /></div>
        <Button onClick={save} disabled={!!busy || !name.trim()}>{busy === "save" ? <Loader2 className="animate-spin" /> : <Save />}{id ? "Save connection" : "Save connection"}</Button>
        {onCancel && <Button variant="ghost" onClick={onCancel} disabled={!!busy}>Cancel</Button>}
        {id && <Button variant="ghost" className="ml-auto text-muted-foreground hover:text-red-600" onClick={remove} disabled={!!busy}><Trash2 />Delete connection</Button>}
      </div>
      <Msg m={msg._} />
      <div className="grid gap-2 lg:grid-cols-2">
        {CONNECTION_SECTIONS.map((S) => {
          const isOpen = open[S.id] ?? false;
          return (
            <Card key={S.id} className="self-start">
              <button className="flex w-full items-center gap-2 px-4 py-2.5 text-left" onClick={() => setOpen((o) => ({ ...o, [S.id]: !isOpen }))}>
                {isOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}<S.icon className="h-4 w-4" />
                <span className="text-sm font-semibold">{S.title}</span>{S.id === "databricks" && <Badge variant="secondary">required</Badge>}
                {dirty(S.id) && <Badge variant="warning">unsaved</Badge>}
                {msg[S.id] && (msg[S.id]!.ok ? <CheckCircle2 className="ml-auto h-4 w-4 text-emerald-600" /> : <XCircle className="ml-auto h-4 w-4 text-red-600" />)}
              </button>
              {isOpen && <CardContent className="space-y-3 pt-0">
                <p className="text-xs text-muted-foreground">{S.desc}</p>
                <div className="grid gap-3 sm:grid-cols-2">{S.fields.map((f) => (
                  <FieldInput key={f.key} f={f} value={vals[S.id]?.[f.key] ?? ""} onChange={(v) => set(S.id, f.key, v)} secret={secrets.includes(f.key)} mask={mask}
                    choices={cfg.setting_choices[f.key]} placeholder={f.key === "LINEAGEIQ_SCHEMA" ? "lineage_metadata" : undefined} />))}</div>
                {S.testable && <Button size="sm" variant="outline" onClick={() => test(S.id)} disabled={!!busy}>{busy === `test-${S.id}` && <Loader2 className="animate-spin" />}Test {S.title.split(" (")[0]}</Button>}
                <Msg m={msg[S.id]} />
              </CardContent>}
            </Card>);
        })}
      </div>
    </div>
  );
}

/** App-wide settings (all connections): the LLM and the matching thresholds, saved to .env. */
export function AppSettingsPanel({ onSaved }: { onSaved: () => void | Promise<void> }) {
  const cfg = useConfig();
  const [open, setOpen] = useState(false);
  const [doc, setDoc] = useState<SettingsDoc | null>(null);
  const [vals, setVals] = useState<Record<string, Record<string, string>>>({});
  const [msg, setMsg] = useState<Record<string, TestResult | null>>({});
  const [busy, setBusy] = useState("");

  useEffect(() => { if (open && !doc) api.settings().then((d) => { setDoc(d); setVals(d.sections); }); }, [open, doc]);
  const set = (sec: string, k: string, v: string) => setVals((s) => ({ ...s, [sec]: { ...s[sec], [k]: v } }));
  const save = async (sec: string) => {
    if (!doc) return;
    setBusy(`save-${sec}`);
    try {
      const shown: Record<string, string> = { ...(vals[sec] ?? {}) };
      for (const f of APP_SECTIONS.find((x) => x.id === sec)?.fields ?? []) {
        if (!shown[f.key] && f.kind && doc.effective[f.key] != null) shown[f.key] = String(doc.effective[f.key]);
      }
      await api.saveSettings(shown);
      const d = await api.settings(); setDoc(d); setVals(d.sections);
      setMsg((m) => ({ ...m, [sec]: { ok: true, message: "Saved." } })); await onSaved();
    } catch (e) { setMsg((m) => ({ ...m, [sec]: { ok: false, message: String(e) } })); } finally { setBusy(""); }
  };
  const test = async (sec: string) => {
    setBusy(`test-${sec}`);
    try { setMsg((m) => ({ ...m, [sec]: null })); setMsg((m) => ({ ...m, [sec]: null })); const r = await api.testSettings(sec, vals[sec]); setMsg((m) => ({ ...m, [sec]: r })); }
    catch (e) { setMsg((m) => ({ ...m, [sec]: { ok: false, message: String(e) } })); } finally { setBusy(""); }
  };
  const provider = vals.llm?.LLM_PROVIDER || doc?.effective.LLM_PROVIDER || "groq";

  return (
    <Card>
      <button className="flex w-full items-center gap-2 px-4 py-2.5 text-left" onClick={() => setOpen((o) => !o)}>
        {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}<Sparkles className="h-4 w-4" />
        <span className="text-sm font-semibold">Matching &amp; AI</span><span className="text-xs text-muted-foreground">for every connection</span>
      </button>
      {open && <CardContent className="pt-0">{!doc ? <div className="text-sm text-muted-foreground">Loading…</div> :
        <div className="grid gap-4 lg:grid-cols-2">
          {APP_SECTIONS.map((S) => (
            <div key={S.id} className="space-y-3 rounded-lg border p-3">
              <CardHeader className="p-0"><CardTitle className="flex items-center gap-2 text-sm"><S.icon className="h-4 w-4" />{S.title}</CardTitle><CardDescription>{S.desc}</CardDescription></CardHeader>
              <div className="grid gap-3 sm:grid-cols-2">{S.fields.map((f) => {
                if (S.id === "llm" && f.key.endsWith("_API_KEY") && KEY_FOR[provider] !== f.key) return null;
                const eff = doc.effective[f.key] ?? "";
                return <FieldInput key={f.key} f={f} value={vals[S.id]?.[f.key] || (f.kind ? eff : "")} onChange={(v) => set(S.id, f.key, v)}
                  secret={doc.secrets.includes(f.key)} mask={doc.mask} range={cfg.setting_ranges[f.key]}
                  choices={f.kind === "provider" ? Object.keys(doc.llm_model_defaults) : cfg.setting_choices[f.key]}
                  placeholder={f.key === "LLM_MODEL" ? doc.llm_model_defaults[provider] : eff || undefined} />;
              })}</div>
              <div className="flex gap-2">
                <Button size="sm" onClick={() => save(S.id)} disabled={!!busy}>{busy === `save-${S.id}` && <Loader2 className="animate-spin" />}Save</Button>
                {S.testable && <Button size="sm" variant="outline" onClick={() => test(S.id)} disabled={!!busy}>{busy === `test-${S.id}` && <Loader2 className="animate-spin" />}Test</Button>}
              </div>
              <Msg m={msg[S.id]} />
            </div>))}
        </div>}
      </CardContent>}
    </Card>
  );
}
