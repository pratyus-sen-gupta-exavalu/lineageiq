import { activity } from "./activity";

export type Level = "table" | "column";
export type Direction = "upstream" | "downstream" | "both";

export interface Job { state: "idle" | "running" | "done" | "error"; step: string; progress: number; started: number | null; finished: number | null; error: string; kind?: string; pair?: string }
export interface Info {
  mode: string; connected: boolean; store_error: string; has_data: boolean; loading: boolean; needs_setup: boolean;
  catalog: string; schema: string; llm: string; llm_model: string; auto_threshold: number; review_threshold: number;
  sample_matching: boolean; pbi_collector: string; configured: Record<string, boolean>;
  last_run: Record<string, number> | null; job: Job; sync?: { pending: string[]; error: string };
  /** Databricks metadata is read live from information_schema: pending | reading | ready | error */
  live: string;
  connection: { id: string; name: string; saved: boolean };
}
export interface MapCol { id: string; name: string; dtype: string }
export type Cardinality = "1:1" | "1:N" | "N:1" | "N:M";
export interface PairCfg { id: string; source: string; target: string; label: string; description: string }
export interface SessionPair extends PairCfg {
  name: string; default_label: string;   // name = what the user called this part of the lineage ("" = default)
  from_base: boolean; groups: number; ticked: number; needs_review: number;
  tables_approved: boolean; table_groups: number; tables_ticked: number;
}
export interface SessionInfo {
  session_id: string; version: number; base_version: number | null; status: "draft" | "preview" | "saved"; note: string;
  created_at: string; pairs: SessionPair[]; review_count: number;
  lineage_id: string; lineage_name: string; source: string; target: string; is_new: boolean; extends: boolean; base_revision: number;
}
/** A named lineage: Source -> Databricks -> Target. */
export interface LineageInfo {
  lineage_id: string; name: string; source: string; target: string; created_at: string; deleted: boolean;
  versions: number; latest_version: number | null; revision: number; saved_at: string; saved_by: string;
  groups: number; edges: number; draft: boolean;
}
export interface VersionInfo {
  version: number; revision: number; lineage_id: string; name: string; session_id: string; base_version: number | null;
  pairs: { id: string; label: string }[]; saved_at: string; saved_by: string; groups: number; edges: number; snapshot_path: string;
}
export interface SystemChoice { system: string; configured: boolean }
export interface SessionsDoc {
  session: SessionInfo | null; lineages: LineageInfo[]; latest_version: number;
  sources: SystemChoice[]; targets: SystemChoice[]; drift: string[];
  thresholds: { auto: number; review: number };
  /** readable names per system: Oracle service and schemas, Databricks warehouse and catalog, Power BI workspaces… */
  systems: Record<string, string>;
}
export interface GroupRow {
  group_id: string; sources: string[]; targets: string[]; cardinality: Cardinality; transform: string; method: string;
  confidence: number; reason: string; suggested_status: string; selected: boolean; origin: "suggested" | "user" | "base";
}
export interface MapTablePair {
  id: string; via: string; source: { id: string; name: string; full?: string; cols: MapCol[] }; target: { id: string; name: string; full?: string; cols: MapCol[] };
  rows: GroupRow[]; unmapped_sources: string[]; unmapped_targets: string[];
}
export interface TableMapping { approved: boolean; rows: GroupRow[]; sources: (MapCol & { full?: string })[]; targets: (MapCol & { full?: string })[] }
export interface SessionMap {
  session: SessionInfo; pair: SessionPair; tables: TableMapping; groups: MapTablePair[]; orphans: GroupRow[];
  thresholds: { auto: number; review: number };
}
export interface SaveRow { group_id: string; sources: string[]; targets: string[]; transform: string; selected: boolean }
export interface SettingsDoc { sections: Record<string, Record<string, string>>; mask: string; secrets: string[]; llm_model_defaults: Record<string, string>; effective: Record<string, string> }
export interface TestResult { ok: boolean; message: string }
export interface ViewDoc {
  default_focus: string | null;
  payload: { cards: { id: string; title: string; subtitle: string; system: string }[]; mode: "working" | "preview" | "saved" | "all" | "none"; version: number | null; editable: boolean };
}
export interface LinkRow {
  source_system: string; source_table: string; source_column: string; tgt_system: string; tgt_table: string; tgt_column: string;
  method: string; confidence: number; status: string; reason: string | null;
}
export interface Impact {
  node: string; level: Level; affected: { node_id: string; name: string; node_type: string; system: string }[];
  counts: { affected: number; visuals: number; measures_columns: number }; trace: Trace;
}
export interface Dashboard {
  kpis: {
    tables: number; columns: number; live_links: number; pending_review: number; visual_trace_pct: number; visuals: number;
    visuals_traced: number; source_usage_pct: number; source_columns: number; avg_confidence: number;
  };
  estate: { system: string; tables: number; columns: number }[];
  links_by_method: { method: string; links: number }[];
  confidence: { bucket: string; links: number }[];
  status: { status: string; links: number }[];
  flows: { src: string; tgt: string; links: number }[];
  unused_source_columns: { table: string; column: string }[];
  unused_total: number;
  pending: { map_id: string; source: string; target: string; method: string; confidence: number }[];
  sample_data: { columns_profiled: number; evidence: Record<string, number> };
}
export interface NodeOption { id: string; label: string; system: string; type: string }
export interface Card { id: string; name: string; system: string; type: string; rows: { id: string; name: string; type: string }[]; detail?: string; tables?: number }
export interface TraceEdge {
  source: string; target: string; source_card: string; target_card: string; method: string; confidence: number;
  status: string; reason: string; relationship: string; label?: string;
}
export interface Trace { start: string; level: Level; cards: Card[]; edges: TraceEdge[] }

const base = "";
const json = (body: unknown, method = "POST"): RequestInit => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
/** What a graph call looks at: one saved lineage, one saved version, a draft's preview; nothing = every saved lineage. */
export type Scope = { lineage?: string | null; version?: number | null; session?: string | null } | null | undefined;
const v = (s?: Scope) => (!s ? "" : s.session ? `&session=${encodeURIComponent(s.session)}` : s.version ? `&version=${s.version}`
  : s.lineage ? `&lineage=${encodeURIComponent(s.lineage)}` : "");
export interface ConnectionSummary {
  id: string; name: string; host: string; catalog: string; schema: string; warehouse_id: string; active: boolean;
  systems: Record<"oracle" | "sourcedb" | "powerbi" | "tableau" | "other", boolean>;
}
export interface ConnectionsDoc { connections: ConnectionSummary[]; active: string; mask: string; secrets: string[]; sections: Record<string, string[]> }
export interface ConnectionDoc extends ConnectionSummary { sections: Record<string, Record<string, string>> }

// the app polls these while it loads or a job runs: they are not something the user is waiting for
const background = (url: string, init?: RequestInit) => /^\/api\/(status|refresh|health)(\?|$)/.test(url) && (!init?.method || init.method === "GET");

async function j<T>(url: string, init?: RequestInit): Promise<T> {
  const quiet = background(url, init);
  const change = !!init?.method && init.method !== "GET";
  if (!quiet) activity.begin();
  let ok = false;
  try {
    const r = await fetch(base + url, init);
    if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
    const out = await r.json();
    ok = true;
    return out;
  } finally { if (!quiet) activity.end(ok && change); }
}

export const api = {
  status: () => j<Info>("/api/status"),
  config: () => j<import("./config").UiConfig>("/api/config"),
  settings: () => j<SettingsDoc>("/api/settings"),
  saveSettings: (values: Record<string, string>) =>
    j<{ written: string[]; status: Info }>("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values }) }),
  testSettings: (section: string, values: Record<string, string>) =>
    j<TestResult>(`/api/settings/test/${section}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values }) }),
  startRefresh: (sample?: boolean) =>
    j<Job>("/api/refresh", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ sample_matching: sample ?? null }) }),
  refreshStatus: () => j<Job & { last_run: Record<string, number> | null }>("/api/refresh"),
  view: (includeReview: boolean, version?: Scope) => j<ViewDoc>(`/api/view?include_review=${includeReview}${v(version)}`),
  viewUrl: (focus: string | null, hops: number, includeReview: boolean, version?: Scope) =>
    `/api/view/html?hops=${hops}&include_review=${includeReview}${v(version)}` + (focus ? `&focus=${encodeURIComponent(focus)}` : "&focus=all"),
  links: (version?: Scope) => j<LinkRow[]>(`/api/links?_=1${v(version)}`),
  impact: (node: string, version?: Scope) => j<Impact>(`/api/impact?node=${encodeURIComponent(node)}${v(version)}`),
  exportFormats: () => j<{ levels: Record<string, string>; formats: { id: string; label: string }[] }>("/api/export/formats"),
  dashboard: (version?: Scope) => j<Dashboard>(`/api/dashboard?_=1${v(version)}`),
  nodes: (level: Level, q = "", version?: Scope) => j<NodeOption[]>(`/api/nodes?options=true&level=${level}&q=${encodeURIComponent(q)}${v(version)}`),
  trace: (node: string, level: Level, direction: Direction, includeReview: boolean, version?: Scope) =>
    j<Trace>(`/api/trace?node=${encodeURIComponent(node)}&level=${level}&direction=${direction}&include_review=${includeReview}${v(version)}`),
  overview: (level: "table" | "system", includeReview: boolean, version?: Scope) =>
    j<Trace>(`/api/overview?level=${level}&include_review=${includeReview}${v(version)}`),
  // lineage versions: map -> preview -> save
  sessions: () => j<SessionsDoc>("/api/sessions"),
  startSession: (body: { lineage_id: string; name?: string; source?: string; target?: string } | { name: string; source: string; target: string }) => j<SessionsDoc>("/api/sessions", json(body)),
  lineages: () => j<LineageInfo[]>("/api/lineages"),
  versions: (lineage?: string) => j<VersionInfo[]>(`/api/versions${lineage ? `?lineage=${encodeURIComponent(lineage)}` : ""}`),
  deleteLineage: (id: string) => j<{ deleted: string; name: string }>(`/api/lineages/${encodeURIComponent(id)}`, { method: "DELETE" }),
  connections: () => j<ConnectionsDoc>("/api/connections"),
  connection: (id: string) => j<ConnectionDoc>(`/api/connections/${id}`),
  createConnection: (name: string, values: Record<string, string>) => j<{ id: string }>("/api/connections", json({ name, values })),
  updateConnection: (id: string, name: string, values: Record<string, string>) => j<{ changed: string[] }>(`/api/connections/${id}`, json({ name, values }, "PUT")),
  deleteConnection: (id: string) => j(`/api/connections/${id}`, { method: "DELETE" }),
  activateConnection: (id: string) => j<{ active: string; status: Info }>(`/api/connections/${id}/activate`, { method: "POST" }),
  connectionSchemas: (values: Record<string, string>, id?: string) =>
    j<{ schemas: string[] }>(`/api/connections/schemas${id ? `?connection=${id}` : ""}`, json({ values })),
  testConnection: (section: string, values: Record<string, string>, id?: string) =>
    j<TestResult>(`/api/connections/test/${section}${id ? `?connection=${id}` : ""}`, json({ values })),
  sessionMap: (sid: string, pid: string) => j<SessionMap>(`/api/sessions/${sid}/pairs/${pid}`),
  suggest: (sid: string, pid: string) => j<Job>(`/api/sessions/${sid}/pairs/${pid}/suggest`, { method: "POST" }),
  saveGroups: (sid: string, pid: string, rows: SaveRow[], approve: boolean) =>
    j<{ groups: number; ticked: number; status: string }>(`/api/sessions/${sid}/pairs/${pid}`, json({ rows, approve }, "PUT")),
  saveTables: (sid: string, pid: string, rows: SaveRow[], approve: boolean) =>
    j<{ tables: number; ticked: number; approved: boolean; column_suggestions: number }>(`/api/sessions/${sid}/pairs/${pid}/tables`, json({ rows, approve }, "PUT")),
  reopenTables: (sid: string, pid: string) => j(`/api/sessions/${sid}/pairs/${pid}/tables/reopen`, { method: "POST" }),
  namePair: (sid: string, pid: string, name: string) => j<{ pair_id: string; name: string }>(`/api/sessions/${sid}/pairs/${pid}/name`, json({ name }, "PUT")),
  setStep: (sid: string, step: "draft" | "preview") => j(`/api/sessions/${sid}/step`, json({ step })),
  saveVersion: (sid: string, name: string, as_new: boolean) =>
    j<{ version: number; lineage_id: string; name: string; revision: number; groups: number; edges: number; snapshot_path: string; saved_by: string }>(
      `/api/sessions/${sid}/save`, json({ name, as_new })),
  discardSession: (sid: string) => j(`/api/sessions/${sid}`, { method: "DELETE" }),
  exportUrl: (level: Level, format: string, node?: string, direction?: Direction, version?: Scope) =>
    `/api/export?level=${level}&format=${format}${v(version)}` + (node ? `&node=${encodeURIComponent(node)}&direction=${direction ?? "both"}` : ""),
};

/** The scope of one saved lineage (by id), or of every saved lineage together (no id). */
export const lineageScope = (id?: string | null): Scope => (id ? { lineage: id } : null);
