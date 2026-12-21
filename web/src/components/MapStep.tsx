import { useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ArrowLeft, ArrowRight, CheckCircle2, Link2, Loader2, Plus, RotateCcw, Save, Scissors, Search, Sparkles, Trash2, Wand2, X } from "lucide-react";
import { api, type Job, type MapTablePair, type SessionInfo, type SessionMap } from "@/lib/api";
import { useColors } from "@/lib/config";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ColumnChips } from "@/components/ColumnChips";
import { CardBadge, MethodTag, SystemName, cardinality } from "@/components/mapping";
import { TableStep } from "@/components/TableStep";
import { cn } from "@/lib/utils";

type Row = {
  key: string; tp: string; group_id: string; sources: string[]; targets: string[]; transform: string; selected: boolean;
  origin: string; method: string; confidence: number; reason: string; suggested_status: string; saved: string; mark: boolean;
};
type Filter = "all" | "ticked" | "unticked" | "review" | "multi" | "changed";
const FILTERS: [Filter, string][] = [["all", "All"], ["ticked", "Ticked"], ["unticked", "Not ticked"], ["review", "Needs review"], ["multi", "1:N · N:1 · N:M"], ["changed", "Unsaved"]];

const sig = (r: Pick<Row, "sources" | "targets" | "transform" | "selected">) =>
  JSON.stringify([[...r.sources].sort(), [...r.targets].sort(), r.transform.trim(), r.selected]);
const complete = (r: Row) => r.sources.length > 0 && r.targets.length > 0;
let seq = 0;

export function MapStep({ session, systems, version, job, onStarted, onChange, header }: {
  session: SessionInfo; systems: Record<string, string>; version: number; job: Job | undefined; onStarted: (j: Job) => void; onChange: () => void | Promise<void>;
  header?: React.ReactNode;
}) {
  const colors = useColors();
  const [active, setActive] = useState(() => (session.pairs.find((p) => !p.from_base) ?? session.pairs[0])?.id ?? "");
  const [doc, setDoc] = useState<SessionMap | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [filter, setFilter] = useState<Filter>("all");
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const sid = session.session_id;
  const [pname, setPname] = useState("");
  const savedName = session.pairs.find((p) => p.id === active)?.name ?? "";
  // reset the box only when the part changes or its saved name does, never on a background refresh (that erased what was being typed)
  useEffect(() => { setPname(savedName); }, [active, savedName]);

  const wanted = useRef(active);   // the part whose mappings are being loaded: an answer for any other part is ignored
  const load = (pid: string) => { wanted.current = pid; return api.sessionMap(sid, pid).then((d) => {
    if (wanted.current !== pid) return;
    setDoc(d);
    setRows(d.groups.flatMap((g) => g.rows.map((r) => ({
      key: `r${seq++}`, tp: g.id, group_id: r.group_id, sources: r.sources, targets: r.targets, transform: r.transform, selected: r.selected,
      origin: r.origin, method: r.method, confidence: r.confidence, reason: r.reason, suggested_status: r.suggested_status,
      saved: sig(r), mark: false,
    }))));
  }).catch((e) => { if (wanted.current === pid) setMsg({ ok: false, text: String(e) }); }); };
  // another part (or another draft): drop the old part's mappings at once instead of showing them under the new tab
  useEffect(() => { setDoc(null); setRows([]); }, [active, sid]);
  useEffect(() => { if (active) load(active); }, [active, version, sid]); // eslint-disable-line react-hooks/exhaustive-deps

  const tps = useMemo(() => new Map((doc?.groups ?? []).map((g) => [g.id, g])), [doc]);
  const colName = useMemo(() => {
    const m = new Map<string, string>();
    doc?.groups.forEach((g) => [...g.source.cols, ...g.target.cols].forEach((c) => m.set(c.id, c.name)));
    return m;
  }, [doc]);
  // a target fed by two ticked rows is usually a mistake (but may be intended): flag it
  const targetUse = useMemo(() => {
    const m = new Map<string, number>();
    rows.filter((r) => r.selected && complete(r)).forEach((r) => r.targets.forEach((t) => m.set(t, (m.get(t) ?? 0) + 1)));
    return m;
  }, [rows]);
  const usedCols = useMemo(() => new Set(rows.filter((r) => r.selected).flatMap((r) => [...r.sources, ...r.targets])), [rows]);

  const pair = session.pairs.find((p) => p.id === active);
  const changed = (r: Row) => sig(r) !== r.saved;
  const unsaved = rows.filter(changed).length;
  const ticked = rows.filter((r) => r.selected && complete(r)).length;
  const marked = rows.filter((r) => r.mark);
  const auto = doc?.thresholds.auto ?? 0.9;
  const running = job?.state === "running";
  const suggesting = running && job?.kind === "suggest" && job?.pair === active;

  const update = (key: string, patch: Partial<Row>) => setRows((rs) => rs.map((r) => (r.key === key ? { ...r, ...patch } : r)));
  const edit = (r: Row, patch: Partial<Row>) => {
    const next = { ...r, ...patch };
    // changing the columns of a row makes it the user's own mapping
    const cols = patch.sources !== undefined || patch.targets !== undefined;
    update(r.key, { ...patch, ...(cols ? { method: "manual", confidence: 1, origin: "user", selected: complete(next) } : {}) });
  };
  const addRow = (tp: string, sources: string[] = [], targets: string[] = []) =>
    setRows((rs) => [...rs, { key: `r${seq++}`, tp, group_id: "", sources, targets, transform: "", selected: sources.length > 0 && targets.length > 0,
      origin: "user", method: "manual", confidence: 1, reason: "Mapped in IntelliMap", suggested_status: "", saved: "", mark: false }]);
  const split = (r: Row) => setRows((rs) => rs.flatMap((x) => x.key !== r.key ? [x] : r.sources.flatMap((s) => r.targets.map((t) => ({
    ...r, key: `r${seq++}`, group_id: "", sources: [s], targets: [t], origin: "user", method: "manual", confidence: 1, saved: "", mark: false,
    reason: `Split from a ${cardinality(r.sources.length, r.targets.length)} mapping`,
  })))));
  const merge = () => {
    if (marked.length < 2) return;
    if (new Set(marked.map((r) => r.tp)).size > 1) { setMsg({ ok: false, text: "Rows can be merged only within one table pair." }); return; }
    const [first, ...rest] = marked;
    const sources = [...new Set(marked.flatMap((r) => r.sources))], targets = [...new Set(marked.flatMap((r) => r.targets))];
    const gone = new Set(rest.map((r) => r.key));
    setRows((rs) => rs.filter((r) => !gone.has(r.key)).map((r) => r.key !== first.key ? r : {
      ...r, sources, targets, mark: false, origin: "user", method: "manual", confidence: 1, selected: true,
      transform: marked.map((m) => m.transform).filter(Boolean).join("; "), reason: `Merged ${marked.length} rows`,
    }));
  };
  const tickWhere = (fn: (r: Row) => boolean, on: boolean) => setRows((rs) => rs.map((r) => (complete(r) && fn(r) ? { ...r, selected: on } : r)));

  const visible = (r: Row) => {
    if (filter === "ticked" && !(r.selected && complete(r))) return false;
    if (filter === "unticked" && r.selected && complete(r)) return false;
    if (filter === "review" && r.suggested_status !== "needs-review") return false;
    if (filter === "multi" && cardinality(r.sources.length, r.targets.length) === "1:1") return false;
    if (filter === "changed" && !changed(r)) return false;
    if (q) {
      const tp = tps.get(r.tp);
      const s = `${[...r.sources, ...r.targets].map((c) => colName.get(c) ?? "").join(" ")} ${tp?.source.name} ${tp?.target.name} ${r.transform}`.toLowerCase();
      if (!s.includes(q.toLowerCase())) return false;
    }
    return true;
  };

  const switchPair = (pid: string) => {
    if (pid === active) return;
    if (unsaved && !window.confirm(`${unsaved} unsaved change(s) on ${pair?.label} will be lost. Switch anyway?`)) return;
    setMsg(null); setActive(pid);
  };
  const suggest = async () => { setBusy("suggest"); setMsg(null); try { onStarted(await api.suggest(sid, active)); } catch (e) { setMsg({ ok: false, text: String(e) }); } finally { setBusy(""); } };
  const save = async (approve: boolean) => {
    setBusy(approve ? "approve" : "draft"); setMsg(null);
    try {
      const res = await api.saveGroups(sid, active, rows.filter(complete).map((r) => ({
        group_id: r.group_id, sources: r.sources, targets: r.targets, transform: r.transform, selected: r.selected })), approve);
      if (!approve) setMsg({ ok: true, text: `Draft saved: ${res.ticked} of ${res.groups} mappings ticked. Nothing is in the lineage until you approve and save it.` });
      await onChange();
    } catch (e) { setMsg({ ok: false, text: String(e) }); } finally { setBusy(""); }
  };
  const blocked = session.pairs.filter((p) => !p.tables_approved);
  const saveName = async () => {
    setBusy("name"); setMsg(null);
    try { await api.namePair(sid, active, pname.trim()); await onChange(); setMsg({ ok: true, text: pname.trim() ? `Named “${pname.trim()}”.` : "Name cleared." }); }
    catch (e) { setMsg({ ok: false, text: String(e).replace(/^Error: \d+ /, "") }); } finally { setBusy(""); }
  };
  // Approve: with every table mapping approved it goes to the preview; otherwise it saves this part and moves on to the next one
  const approve = async () => {
    if (!blocked.length) { await save(true); return; }
    setBusy("approve"); setMsg(null);
    try {
      await api.saveGroups(sid, active, rows.filter(complete).map((r) => ({ group_id: r.group_id, sources: r.sources, targets: r.targets, transform: r.transform, selected: r.selected })), false);
      const next = blocked[0];
      await onChange(); setActive(next.id);
      setMsg({ ok: true, text: `Column mapping of ${pair?.label} saved. Next: approve the table mapping of ${next.label}, then its columns.` });
    } catch (e) { setMsg({ ok: false, text: String(e).replace(/^Error: \d+ /, "") }); } finally { setBusy(""); }
  };
  const reopenTables = async () => {
    if (unsaved && !window.confirm(`${unsaved} unsaved column change(s) will be lost. Go back to the table mapping?`)) return;
    setBusy("reopen");
    try { await api.reopenTables(sid, active); setMsg(null); await Promise.all([load(active), onChange()]); } catch (e) { setMsg({ ok: false, text: String(e) }); } finally { setBusy(""); }
  };

  const tablePair = (g: MapTablePair) => {
    const all = rows.filter((r) => r.tp === g.id);
    const rs = all.filter(visible);
    if (!rs.length && (q || filter !== "all")) return null;
    const free = (ids: string[]) => ids.filter((id) => !usedCols.has(id));
    const fs = free(g.unmapped_sources), ft = free(g.unmapped_targets);
    return (
      <div key={g.id} className="border-b last:border-b-0">
        <div className="sticky top-0 z-10 flex flex-wrap items-center gap-2 bg-muted/70 px-4 py-3 text-xs backdrop-blur">
          <span className="h-2 w-2 rounded-sm" style={{ background: colors.system(pair!.source) }} /><span className="font-mono font-semibold" title={g.source.full}>{g.source.name}</span>
          <ArrowRight className="h-3.5 w-3.5 text-muted-foreground" />
          <span className="h-2 w-2 rounded-sm" style={{ background: colors.system(pair!.target) }} /><span className="font-mono font-semibold" title={g.target.full}>{g.target.name}</span>
          {g.via && <span className="text-muted-foreground">via {g.via}</span>}
          <span className="ml-auto text-muted-foreground">{all.filter((r) => r.selected && complete(r)).length} of {all.filter(complete).length} ticked</span>
          <button className="text-primary hover:underline" onClick={() => tickWhere((r) => r.tp === g.id, true)}>tick all</button>
          <button className="text-primary hover:underline" onClick={() => addRow(g.id)}><Plus className="inline h-3 w-3" /> add mapping</button>
        </div>
        <table className="w-full text-sm">
          <thead><tr className="text-left text-[11px] uppercase tracking-wide text-muted-foreground">
            <th className="w-9 px-4 py-2.5" /><th className="w-[24%] px-3 py-2.5">{pair!.source} columns</th><th className="w-5" /><th className="w-[24%] px-3 py-2.5">{pair!.target} columns</th>
            <th className="px-3 py-2.5">Type</th><th className="px-3 py-2.5">Transformation</th><th className="w-[1%] px-3 py-2.5">Method</th><th className="px-3 py-2.5">Why</th><th className="w-24 px-3 py-2.5" />
          </tr></thead>
          <tbody>
            {rs.map((r) => {
              const c = cardinality(r.sources.length, r.targets.length);
              const dup = r.selected && r.targets.some((t) => (targetUse.get(t) ?? 0) > 1);
              return (
                <tr key={r.key} className={cn("border-t align-top", changed(r) && "bg-amber-50/60", r.mark && "bg-sky-50")}>
                  <td className="px-4 py-2.5"><input type="checkbox" className="mt-1 h-4 w-4 accent-primary" checked={r.selected && complete(r)} disabled={!complete(r)}
                    onChange={(e) => update(r.key, { selected: e.target.checked })} aria-label="Include this mapping in the lineage" /></td>
                  <td className="px-3 py-2.5"><ColumnChips cols={g.source.cols} value={r.sources} color={colors.system(pair!.source)} used={usedCols}
                    placeholder="pick source column(s)" onChange={(v) => edit(r, { sources: v })} /></td>
                  <td className="pt-2.5 text-muted-foreground"><ArrowRight className="h-3.5 w-3.5" /></td>
                  <td className="px-3 py-2.5"><ColumnChips cols={g.target.cols} value={r.targets} color={colors.system(pair!.target)} used={usedCols}
                    placeholder="pick target column(s)" onChange={(v) => edit(r, { targets: v })} /></td>
                  <td className="px-3 py-2.5"><div className="flex items-center gap-1 pt-0.5">{complete(r) && <CardBadge c={c} />}
                    {dup && <span title="A target column here is also fed by another ticked row"><AlertTriangle className="h-3.5 w-3.5 text-amber-600" /></span>}</div></td>
                  <td className="px-3 py-2.5"><input value={r.transform} onChange={(e) => update(r.key, { transform: e.target.value })}
                    placeholder={c === "1:1" ? "optional" : "e.g. qty * unit_price"} className="h-7 w-full min-w-[120px] rounded border bg-background px-2 text-xs outline-none focus:ring-2 focus:ring-ring" /></td>
                  <td className="px-3 py-2.5">{r.method ? <MethodTag label={colors.methodLabel(r.method)} color={colors.method(r.method)}
                    confidence={r.origin !== "user" ? r.confidence : undefined} band={colors.band(r.confidence)} /> : null}</td>
                  <td className="max-w-[260px] px-3 py-2.5 text-xs text-muted-foreground"><div className="line-clamp-1" title={r.reason}>
                    {r.origin === "base" && <Badge variant="secondary" className="mr-1" title="Saved in the version being edited">saved</Badge>}
                    {r.suggested_status === "needs-review" && <Badge variant="warning" className="mr-1">review</Badge>}{r.reason}</div></td>
                  <td className="px-3 py-2.5"><div className="flex justify-end gap-0.5">
                    <button title="Mark for merging (pick 2 or more rows, then Merge)" onClick={() => update(r.key, { mark: !r.mark })}
                      className={cn("rounded p-1 hover:bg-muted", r.mark ? "text-sky-700" : "text-muted-foreground")}><Link2 className="h-3.5 w-3.5" /></button>
                    {c !== "1:1" && complete(r) && <button title="Split into 1:1 rows" onClick={() => split(r)} className="rounded p-1 text-muted-foreground hover:bg-muted"><Scissors className="h-3.5 w-3.5" /></button>}
                    {r.origin === "user" && <button title="Delete this row" onClick={() => setRows((rs) => rs.filter((x) => x.key !== r.key))} className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-red-600"><Trash2 className="h-3.5 w-3.5" /></button>}
                  </div></td>
                </tr>);
            })}
            {!rs.length && <tr><td colSpan={9} className="px-4 py-4 text-xs text-muted-foreground">No mappings yet. Use <b>add mapping</b> or click an unmapped column below.</td></tr>}
          </tbody>
        </table>
        {(fs.length > 0 || ft.length > 0) && filter === "all" && !q && (
          <div className="flex flex-wrap items-center gap-1.5 border-t border-dashed px-4 py-3 text-xs text-muted-foreground">
            <span className="mr-1">Not mapped yet:</span>
            {fs.map((id) => <button key={id} onClick={() => addRow(g.id, [id], [])} title="Start a mapping from this column" className="rounded border bg-background px-1.5 py-0.5 font-mono hover:border-primary" style={{ borderLeft: `3px solid ${colors.system(pair!.source)}` }}>{colName.get(id)}</button>)}
            {ft.map((id) => <button key={id} onClick={() => addRow(g.id, [], [id])} title="Start a mapping to this column" className="rounded border bg-background px-1.5 py-0.5 font-mono hover:border-primary" style={{ borderLeft: `3px solid ${colors.system(pair!.target)}` }}>{colName.get(id)}</button>)}
          </div>)}
      </div>
    );
  };

  /** The name a pair tab shows when the pair has no name of its own: the lineage name for a single part, or the new part of an
   *  added-to lineage (named when it was started); the saved part of such a lineage keeps its system names. */
  const tabName = (p: { from_base: boolean }) => session.pairs.length === 1 || (session.extends ? !p.from_base : p.from_base && session.pairs.filter((x) => x.from_base).length === 1) ? session.lineage_name : "";

  return (
    <div className="space-y-2">
      {session.pairs.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {session.pairs.map((p) => (
            <button key={p.id} onClick={() => switchPair(p.id)} className={cn("max-w-full rounded-md border bg-card px-2.5 py-1 text-left text-xs transition hover:border-primary/50", p.id === active && "border-primary ring-1 ring-primary")}>
              <div className="flex items-center gap-1.5" title={`${p.source} → ${p.target}`}>
                {(p.name || tabName(p)) ? <><span className="flex shrink-0 items-center gap-0.5"><span className="h-2 w-2 rounded-full" style={{ background: colors.system(p.source) }} /><ArrowRight className="h-3 w-3 text-muted-foreground" /><span className="h-2 w-2 rounded-full" style={{ background: colors.system(p.target) }} /></span><span className="font-semibold">{p.name || tabName(p)}</span></>
                : <><SystemName name={p.source} detail={systems[p.source]} color={colors.system(p.source)} /><ArrowRight className="h-3 w-3 shrink-0 text-muted-foreground" />
                <SystemName name={p.target} detail={systems[p.target]} color={colors.system(p.target)} /></>}
                {p.from_base && <Badge variant="secondary" className="px-1.5 py-0 text-[10px]">saved in version {session.base_revision}</Badge>}</div>
              <div className="text-[11px] text-muted-foreground">{p.tables_approved
                ? <>{p.tables_ticked} table mapping(s) · {p.ticked} of {p.groups} column mappings ticked{p.needs_review ? ` · ${p.needs_review} to review` : ""}</>
                : <span className="text-amber-700">Step 1: table mapping to approve</span>}</div>
            </button>))}
        </div>)}

      {pair && session.pairs.length > 1 && (
        <div className="flex flex-wrap items-end gap-2 rounded-lg border bg-card px-4 py-3">
          <div className="w-80 space-y-1"><label className="text-xs text-muted-foreground" htmlFor="pname">Name this lineage ({pair.source}<ArrowRight className="mx-1 inline h-3 w-3" />{pair.target})</label>
            <Input id="pname" value={pname} maxLength={120} onChange={(e) => setPname(e.target.value)} placeholder="e.g. Oracle to Unity Catalog sales lineage" className="h-8"
              onKeyDown={(e) => { if (e.key === "Enter" && !busy) saveName(); }} /></div>
          <Button size="sm" variant="outline" disabled={!!busy || pname.trim() === savedName} onClick={saveName}>{busy === "name" ? <Loader2 className="animate-spin" /> : <Save />}Save name</Button>
        </div>)}

      {running && <div className="flex items-center gap-2 rounded-lg border bg-muted/40 px-4 py-3 text-xs text-muted-foreground">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />{job?.step ?? "Working"}… reading the systems and suggesting mappings can take a minute or two. You can name the lineage meanwhile.</div>}

      {header}

      {msg && <div className={cn("flex items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm", msg.ok ? "border-emerald-200 bg-emerald-50 text-emerald-900" : "border-red-200 bg-red-50 text-red-800")}>
        <span>{msg.text}</span><button onClick={() => setMsg(null)} aria-label="Dismiss"><X className="h-4 w-4" /></button></div>}

      {pair && doc && !doc.tables.approved && (
        <TableStep session={session} pair={pair} systems={systems} doc={doc} job={job} onStarted={onStarted} onReload={() => load(active)}
          onApproved={async (text) => { await Promise.all([load(active), onChange()]); setMsg({ ok: true, text }); }} />
      )}

      {pair && !doc && !msg && (
        <div className="flex items-center justify-center gap-2 rounded-xl border bg-card p-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading mappings…</div>
      )}

      {pair && doc && doc.tables.approved && (
        <Card><CardContent className="p-0">
          <div className="flex items-center gap-3 border-b bg-muted/30 px-4 py-2 text-xs">
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
            <span className="shrink-0">Step 1 · Table mapping approved: <b>{doc.groups.length}</b> table mapping(s)</span>
            <span className="min-w-0 flex-1 truncate text-muted-foreground">{doc.groups.slice(0, 3).map((g) => `${g.source.name} → ${g.target.name}`).join(" · ")}{doc.groups.length > 3 ? " · …" : ""}</span>
            <Button size="sm" variant="outline" className="h-7 shrink-0" disabled={!!busy} onClick={reopenTables}>{busy === "reopen" ? <Loader2 className="animate-spin" /> : <ArrowLeft />}Edit table mapping</Button>
          </div>
          <div className="flex flex-wrap items-center gap-3 border-b px-4 py-3">
            <div className="text-sm font-semibold">Step 2 of 2 · Column mapping</div>
            <Button size="sm" variant="outline" disabled={running || !!busy} onClick={suggest}>
              {suggesting || busy === "suggest" ? <Loader2 className="animate-spin" /> : <Sparkles />}{suggesting ? `${job?.step ?? "Working"}…` : busy === "suggest" ? "Starting…" : rows.length ? "Regenerate suggestions" : "Suggest mappings"}</Button>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <div className="relative"><Search className="absolute left-2 top-2 h-4 w-4 text-muted-foreground" /><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter columns or tables" className="h-8 w-52 pl-8" /></div>
              <div className="flex rounded-md border p-0.5">
                {FILTERS.map(([f, l]) => <button key={f} onClick={() => setFilter(f)} className={cn("rounded px-2 py-1 text-xs", filter === f ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground")}>{l}</button>)}
              </div>
              <Button size="sm" variant="outline" onClick={() => tickWhere((r) => r.confidence >= auto && r.origin === "suggested", true)} title={`Tick every suggestion with confidence ≥ ${auto.toFixed(2)}`}><Wand2 />Tick ≥ {auto.toFixed(2)}</Button>
              <Button size="sm" variant="outline" onClick={() => tickWhere(() => true, false)}>Untick all</Button>
              <Button size="sm" variant="ghost" onClick={() => load(active)} disabled={!unsaved} title="Discard unsaved changes"><RotateCcw />Undo changes</Button>
            </div>
          </div>
          {marked.length > 0 && (
            <div className="flex items-center gap-3 border-b bg-sky-50 px-4 py-3 text-sm text-sky-900">
              <Link2 className="h-4 w-4" />{marked.length} row(s) marked.
              <Button size="sm" disabled={marked.length < 2} onClick={merge}>Merge into one {cardinality(new Set(marked.flatMap((r) => r.sources)).size, new Set(marked.flatMap((r) => r.targets)).size)} mapping</Button>
              <button className="text-xs hover:underline" onClick={() => setRows((rs) => rs.map((r) => ({ ...r, mark: false })))}>clear</button>
            </div>)}

          <div className="max-h-[60vh] overflow-auto">
            {suggesting && !rows.length && <div className="flex items-center justify-center gap-2 p-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />{job?.step}…</div>}
            {doc.groups.map(tablePair)}
            {!doc.groups.length && <div className="p-8 text-center text-sm text-muted-foreground">No table mapping is ticked. Use <b>Edit table mapping</b> to pick which tables feed which.</div>}
            {doc.orphans.length > 0 && <div className="border-t px-4 py-3 text-xs text-amber-700">{doc.orphans.length} saved mapping(s) span tables that are no longer linked; they are kept but not shown.</div>}
          </div>

          <div className="sticky bottom-0 flex flex-wrap items-center gap-3 border-t bg-card/95 px-4 py-3 backdrop-blur">
            <span className="text-sm"><b>{ticked}</b> ticked{unsaved > 0 && <> · <span className="text-amber-700">{unsaved} unsaved</span></>}</span>
            <div className="ml-auto flex gap-2">
              <Button variant="outline" disabled={!!busy} onClick={() => save(false)}>{busy === "draft" ? <Loader2 className="animate-spin" /> : <Save />}Save draft</Button>
              {blocked.length > 0 && <span className="self-center text-xs text-amber-700">Still to do: table mapping of {blocked.map((p) => p.label).join(", ")}</span>}
              <Button disabled={!!busy || ticked === 0} onClick={approve}>{busy === "approve" ? <Loader2 className="animate-spin" /> : <CheckCircle2 />}
                {blocked.length ? `Approve ${ticked} & continue to ${blocked[0].label}` : `Approve ${ticked} & preview`}</Button>
            </div>
          </div>
        </CardContent></Card>
      )}
    </div>
  );
}
