import { useCallback, useEffect, useRef, useState } from "react";
import { Activity, BarChart3, Download, GitBranch, Loader2, Network, Plus, Terminal, Waypoints, X } from "lucide-react";
import { api, type Info, type SessionsDoc } from "@/lib/api";
import { ConfigContext, type UiConfig } from "@/lib/config";
import { ActivityBar } from "@/components/ActivityBar";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import CreateLineagePage from "@/pages/CreateLineagePage";
import LineageExplorerPage from "@/pages/LineageExplorerPage";
import DashboardPage from "@/pages/DashboardPage";
import ImpactPage from "@/pages/ImpactPage";
import ExportPage from "@/pages/ExportPage";
import ApiConsolePage from "@/pages/ApiConsolePage";

function NoData({ info, goto }: { info: Info | null; goto: (t: string) => void }) {
  return (
    <div className="mx-auto mt-6 max-w-xl rounded-xl border bg-card p-8 text-center">
      <div className="text-base font-semibold">{info?.loading ? "Loading lineage…" : "No saved lineage yet"}</div>
      <ol className="mx-auto mt-3 max-w-sm list-decimal space-y-1 pl-5 text-left text-sm text-muted-foreground">
        <li><b>+ Create lineage</b>: pick or add a saved connection (one Databricks workspace and Unity Catalog, plus Oracle and Power BI / Tableau / another tool)</li>
        <li>Pick the source and target systems, name the lineage, map the tables, then the columns, preview and save</li>
        <li>View, edit or delete it in <b>Saved lineage</b>, search it in <b>Search lineage</b>, and explore it here</li>
      </ol>
      <div className="mt-5 flex justify-center"><Button onClick={() => goto("create")}><Plus />Create lineage</Button></div>
    </div>
  );
}

/** Shown while the server state is still being read, so a page never claims "nothing saved" before it knows. */
function Loading({ what = "Loading…" }: { what?: string }) {
  return <div className="mx-auto mt-6 flex max-w-xl items-center justify-center gap-2 rounded-xl border bg-card p-8 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />{what}</div>;
}

const ALL = "__all__";
/** Which saved lineage Dashboard, Impact and Export show: all of them together, or one. */
function LineagePicker({ doc, shown, setShown }: { doc: SessionsDoc | null; shown: string | null; setShown: (v: string | null) => void }) {
  const saved = (doc?.lineages ?? []).filter((l) => l.versions > 0);
  return (
    <div className="mb-2 flex items-center gap-2 text-xs text-muted-foreground">
      <span>Lineage</span>
      <Select value={shown ?? ALL} onValueChange={(v) => setShown(v === ALL ? null : v)}>
        <SelectTrigger className="h-8 w-64"><SelectValue /></SelectTrigger>
        <SelectContent><SelectItem value={ALL}>All saved lineages ({saved.length})</SelectItem>
          {saved.map((l) => <SelectItem key={l.lineage_id} value={l.lineage_id}>{l.name}</SelectItem>)}</SelectContent>
      </Select>
    </div>
  );
}

export default function App() {
  const [cfg, setCfg] = useState<UiConfig | null>(null);
  const [info, setInfo] = useState<Info | null>(null);
  const [tab, setTab] = useState("create");
  const [sub, setSub] = useState("saved");   // Lineage explorer: saved | search
  const [version, setVersion] = useState(0); // bumps after refresh / settings / review decisions so pages reload
  const [sessions, setSessions] = useState<SessionsDoc | null>(null);
  const [shown, setShown] = useState<string | null>(null); // the saved lineage Dashboard / Impact / Export show (null: all)
  const [openId, setOpenId] = useState<string | null>(null); // a lineage just saved: Saved lineage opens it in the explorer
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false); // the first look at the server's state is complete
  const looks = useRef(0);

  /** Read the server's state: status and the lineages together, applied in one go. A slower, older answer never replaces a newer one,
   *  and the page never sees "loading finished" with the lineage list still missing. */
  const load = useCallback(async () => {
    const id = ++looks.current;
    try {
      const i = await api.status();
      const s = i.connected && !i.loading ? await api.sessions().catch(() => null) : i.connected ? undefined : null;
      if (id !== looks.current) return i;   // a newer look is under way: its answer wins
      setInfo(i);
      if (s !== undefined) setSessions(s);
      setLoaded(true);
      return i;
    } catch (e) { if (id === looks.current) { setError(String(e)); setLoaded(true); } }
  }, []);

  useEffect(() => {
    api.config().then(setCfg).catch((e) => setError(String(e)));
    load();
  }, [load]);

  // poll while the server is loading or a refresh job runs
  const running = info?.job.state === "running" || info?.loading;
  useEffect(() => {
    if (!running || !cfg) return;
    const t = setInterval(async () => {
      const i = await load();
      if (i && i.job.state !== "running" && !i.loading) { setVersion((v) => v + 1); if (i.job.state === "error") setError(i.job.error); }
    }, cfg.refresh_poll_ms);
    return () => clearInterval(t);
  }, [running, cfg, load]);

  /** Something changed on the server: pages reload, and this resolves once the lineage list is fresh, so a button keeps
   *  its spinner until the screen shows the result. */
  const changed = useCallback(async () => { setVersion((v) => v + 1); await load(); }, [load]);
  // "saved" and "search" are the two parts of the Lineage explorer tab
  const goto = (t: string) => { if (t === "saved" || t === "search") { setSub(t); setTab("explorer"); } else setTab(t); };

  if (!cfg) return <div className="p-8 text-sm text-muted-foreground">{error || "Starting…"}</div>;
  const job = info?.job;
  const saved = !!info?.connection?.saved;
  const anySaved = !!sessions?.lineages.some((l) => l.versions > 0);
  const waiting = !loaded || !!info?.loading;   // still reading: show that, not "nothing saved"
  const body = (el: React.ReactNode) => (waiting ? <Loading what="Loading lineage…" /> : !anySaved ? <NoData info={info} goto={goto} /> : <><LineagePicker doc={sessions} shown={shown} setShown={setShown} />{el}</>);
  const started = (j: import("@/lib/api").Job) => setInfo((i) => (i ? { ...i, job: j } : i));
  const ready = !!info?.connected && !info?.loading;
  // a lineage picked for Dashboard etc. that was deleted meanwhile falls back to all
  if (shown && sessions && !sessions.lineages.some((l) => l.lineage_id === shown)) setShown(null);
  const current = (tab === "explorer" && !saved) ? "create" : tab;

  return (
    <ConfigContext.Provider value={cfg}>
      <ActivityBar />
      <div className="min-h-screen">
        <header className="sticky top-0 z-30 border-b bg-card/90 backdrop-blur">
          <div className="container flex h-14 items-center gap-4">
            <div className="flex items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-primary-foreground"><Waypoints className="h-5 w-5" /></div>
              <div className="leading-tight"><div className="text-[15px] font-semibold tracking-tight">{cfg.app.name}</div><div className="text-[11px] text-muted-foreground">{cfg.app.tagline}</div></div>
            </div>
            <div className="ml-auto flex items-center gap-4">
              {info && (
                <div className="hidden items-center gap-1.5 lg:flex">
                  <Badge variant={info.connected ? "success" : "destructive"} title={info.connected ? "Connected" : "Not connected"}>{info.connection?.name ?? (info.connected ? "Connected" : "Not connected")}</Badge>
                  <Badge variant="secondary" title="Unity Catalog this connection works in">{info.catalog}</Badge>
                  <Badge variant="outline">LLM: {info.llm}{info.llm_model ? ` · ${info.llm_model}` : ""}</Badge>
                  <Badge variant="outline">auto ≥ {info.auto_threshold.toFixed(2)} · review ≥ {info.review_threshold.toFixed(2)}</Badge>
                </div>)}
            </div>
          </div>
          {job?.state === "running" && (
            <div className="relative h-5 bg-secondary text-[11px] text-muted-foreground">
              <div className="absolute inset-y-0 left-0 bg-primary/15 transition-all" style={{ width: `${Math.round(job.progress * 100)}%` }} />
              <div className="container relative flex h-full items-center">{job.step}… {Math.round(job.progress * 100)}%</div>
            </div>)}
        </header>

        <main className="container py-3">
          {error && <div className="mb-2 flex items-start justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-2.5 text-sm text-red-800"><span className="break-words">{error}</span><button onClick={() => setError("")} aria-label="Dismiss"><X className="h-4 w-4" /></button></div>}
          <Tabs value={current} onValueChange={setTab}>
            <TabsList>
              <TabsTrigger value="create"><Plus />Create lineage</TabsTrigger>
              {saved && <TabsTrigger value="explorer"><Network />Lineage explorer</TabsTrigger>}
              <TabsTrigger value="dashboard"><BarChart3 />Dashboard</TabsTrigger>
              <TabsTrigger value="impact"><Activity />Impact analysis</TabsTrigger>
              <TabsTrigger value="export"><Download />Export</TabsTrigger>
              <TabsTrigger value="api"><Terminal />API console</TabsTrigger>
            </TabsList>
            <TabsContent value="create"><CreateLineagePage status={info} doc={ready ? sessions : null} loading={waiting} version={version} job={job} onStarted={started} onChange={changed} goto={goto}
              onSaved={(id) => { setOpenId(id); goto("saved"); }} /></TabsContent>
            {saved && <TabsContent value="explorer">{ready
              ? <LineageExplorerPage sub={sub} setSub={setSub} doc={sessions} version={version} job={job} onStarted={started} onChange={changed} goto={goto} openId={openId} onOpened={() => setOpenId(null)} />
              : waiting ? <Loading what="Loading lineage…" /> : <NoData info={info} goto={goto} />}</TabsContent>}
            <TabsContent value="dashboard">{body(<DashboardPage version={version} shown={shown} goto={goto} />)}</TabsContent>
            <TabsContent value="impact">{body(<ImpactPage version={version} shown={shown} />)}</TabsContent>
            <TabsContent value="export">{body(<ExportPage version={version} shown={shown} />)}</TabsContent>
            <TabsContent value="api"><ApiConsolePage /></TabsContent>
          </Tabs>
          <footer className="mt-10 flex items-center gap-1.5 text-xs text-muted-foreground"><GitBranch className="h-3 w-3" />{cfg.app.name} {cfg.app.version} · column-level lineage across {cfg.systems.map((s) => s.name).join(", ")}</footer>
        </main>
      </div>
    </ConfigContext.Provider>
  );
}
