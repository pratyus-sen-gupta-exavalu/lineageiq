import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, ArrowRight, CheckCircle2, Link2, Loader2, Plus, RotateCcw, Save, Scissors, Search, Sparkles, Trash2, Wand2, X } from "lucide-react";
import { api, type Job, type SessionInfo, type SessionMap, type SessionPair } from "@/lib/api";
import { useColors } from "@/lib/config";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ColumnChips } from "@/components/ColumnChips";
import { CardBadge, MethodTag, SystemName, cardinality } from "@/components/mapping";
import { cn } from "@/lib/utils";

type Row = {
  key: string; group_id: string; sources: string[]; targets: string[]; transform: string; selected: boolean;
  origin: string; method: string; confidence: number; reason: string; suggested_status: string; saved: string; mark: boolean;
};
type Filter = "all" | "ticked" | "unticked" | "review" | "multi";
const FILTERS: [Filter, string][] = [["all", "All"], ["ticked", "Ticked"], ["unticked", "Not ticked"], ["review", "Needs review"], ["multi", "1:N · N:1 · N:M"]];
const sig = (r: Pick<Row, "sources" | "targets" | "transform" | "selected">) =>
  JSON.stringify([[...r.sources].sort(), [...r.targets].sort(), r.transform.trim(), r.selected]);
const complete = (r: Row) => r.sources.length > 0 && r.targets.length > 0;
let seq = 0;

/** Level 1 of the IntelliMap: which tables feed which tables (1:1, 1:N, N:1, N:M). Approving it opens the
 *  column mapping, one block per ticked table mapping. */
export function TableStep({ session, pair, systems, doc, job, onStarted, onReload, onApproved }: {
  session: SessionInfo; pair: SessionPair; systems: Record<string, string>; doc: SessionMap; job: Job | undefined; onStarted: (j: Job) => void;
  onReload: () => void; onApproved: (text: string) => void | Promise<void>;
}) {
  const colors = useColors();
  const [rows, setRows] = useState<Row[]>([]);
  const [filter, setFilter] = useState<Filter>("all");
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const sid = session.session_id;

  useEffect(() => {
    setRows(doc.tables.rows.map((r) => ({
      key: `t${seq++}`, group_id: r.group_id, sources: r.sources, targets: r.targets, transform: r.transform, selected: r.selected,
      origin: r.origin, method: r.method, confidence: r.confidence, reason: r.reason, suggested_status: r.suggested_status, saved: sig(r), mark: false,
    })).sort((a, b) => Number(b.selected) - Number(a.selected) || b.confidence - a.confidence));
  }, [doc]);

  const name = useMemo(() => new Map([...doc.tables.sources, ...doc.tables.targets].map((t) => [t.id, t.name])), [doc]);
  const used = useMemo(() => new Set(rows.filter((r) => r.selected && complete(r)).flatMap((r) => [...r.sources, ...r.targets])), [rows]);
  const targetUse = useMemo(() => {
    const m = new Map<string, number>();
    rows.filter((r) => r.selected && complete(r)).forEach((r) => r.targets.forEach((t) => m.set(t, (m.get(t) ?? 0) + 1)));
    return m;
  }, [rows]);
  const changed = (r: Row) => sig(r) !== r.saved;
  const unsaved = rows.filter(changed).length + (doc.tables.rows.length - rows.filter((r) => r.saved).length);
  const ticked = rows.filter((r) => r.selected && complete(r)).length;
  const marked = rows.filter((r) => r.mark);
  const auto = doc.thresholds.auto;
  const running = job?.state === "running";
  const suggesting = running && job?.kind === "suggest" && job?.pair === pair.id;

  const update = (key: string, patch: Partial<Row>) => setRows((rs) => rs.map((r) => (r.key === key ? { ...r, ...patch } : r)));
  const edit = (r: Row, patch: Partial<Row>) => {
    const next = { ...r, ...patch };
    update(r.key, { ...patch, method: "manual", confidence: 1, origin: "user", selected: complete(next) });
  };
  const addRow = (sources: string[] = [], targets: string[] = []) =>
    setRows((rs) => [{ key: `t${seq++}`, group_id: "", sources, targets, transform: "", selected: sources.length > 0 && targets.length > 0,
      origin: "user", method: "manual", confidence: 1, reason: "Mapped in IntelliMap", suggested_status: "", saved: "", mark: false }, ...rs]);
  const split = (r: Row) => setRows((rs) => rs.flatMap((x) => x.key !== r.key ? [x] : r.sources.flatMap((s) => r.targets.map((t) => ({
    ...r, key: `t${seq++}`, group_id: "", sources: [s], targets: [t], origin: "user", method: "manual", confidence: 1, saved: "", mark: false,
    reason: `Split from a ${cardinality(r.sources.length, r.targets.length)} table mapping`,
  })))));
  const merge = () => {
    if (marked.length < 2) return;
    const [first, ...rest] = marked;
    const gone = new Set(rest.map((r) => r.key));
    setRows((rs) => rs.filter((r) => !gone.has(r.key)).map((r) => r.key !== first.key ? r : {
      ...r, sources: [...new Set(marked.flatMap((m) => m.sources))], targets: [...new Set(marked.flatMap((m) => m.targets))], mark: false,
      origin: "user", method: "manual", confidence: 1, selected: true, transform: marked.map((m) => m.transform).filter(Boolean).join("; "),
      reason: `Merged ${marked.length} table mappings`,
    }));
  };
  const tickWhere = (fn: (r: Row) => boolean, on: boolean) => setRows((rs) => rs.map((r) => (complete(r) && fn(r) ? { ...r, selected: on } : r)));
  const visible = (r: Row) => {
    if (filter === "ticked" && !(r.selected && complete(r))) return false;
    if (filter === "unticked" && r.selected && complete(r)) return false;
    if (filter === "review" && r.suggested_status !== "needs-review") return false;
    if (filter === "multi" && cardinality(r.sources.length, r.targets.length) === "1:1") return false;
    if (q && !`${[...r.sources, ...r.targets].map((t) => name.get(t) ?? t).join(" ")} ${r.transform}`.toLowerCase().includes(q.toLowerCase())) return false;
    return true;
  };

  const suggest = async () => { setBusy("suggest"); setMsg(null); try { onStarted(await api.suggest(sid, pair.id)); } catch (e) { setMsg({ ok: false, text: String(e) }); } finally { setBusy(""); } };
  const save = async (approve: boolean) => {
    setBusy(approve ? "approve" : "draft"); setMsg(null);
    try {
      const res = await api.saveTables(sid, pair.id, rows.filter(complete).map((r) => ({
        group_id: r.group_id, sources: r.sources, targets: r.targets, transform: r.transform, selected: r.selected })), approve);
      if (approve) await onApproved(`Table mapping approved: ${res.ticked} table mapping(s). Now map the columns inside each one${res.column_suggestions ? ` (${res.column_suggestions} same-name column suggestion(s) added)` : ""}.`);
      else { setMsg({ ok: true, text: `Draft saved: ${res.ticked} of ${res.tables} table mappings ticked.` }); onReload(); }
    } catch (e) { setMsg({ ok: false, text: String(e) }); } finally { setBusy(""); }
  };

  const shown = rows.filter(visible);
  const freeSources = doc.tables.sources.filter((t) => !used.has(t.id));
  const freeTargets = doc.tables.targets.filter((t) => !used.has(t.id));
  const chip = (id: string, label: string, color: string, onClick: () => void, title: string) =>
    <button key={id} onClick={onClick} title={title} className="rounded border bg-background px-1.5 py-0.5 font-mono hover:border-primary" style={{ borderLeft: `3px solid ${color}` }}>{label}</button>;

  return (
    <Card><CardContent className="p-0">
      <div className="flex flex-wrap items-center gap-3 border-b px-4 py-3">
        <div>
          <div className="text-sm font-semibold">Step 1 of 2 · Table mapping</div>
          <div className="text-xs text-muted-foreground">Which {pair.source}{systems[pair.source] ? ` (${systems[pair.source]})` : ""} tables feed which {pair.target}{systems[pair.target] ? ` (${systems[pair.target]})` : ""} tables. Once approved, you map the columns inside each one.</div>
        </div>
        <Button size="sm" variant="outline" disabled={running || !!busy} onClick={suggest}>
          {suggesting || busy === "suggest" ? <Loader2 className="animate-spin" /> : <Sparkles />}{suggesting ? `${job?.step ?? "Working"}…` : busy === "suggest" ? "Starting…" : rows.length ? "Regenerate suggestions" : "Suggest mappings"}</Button>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <div className="relative"><Search className="absolute left-2 top-2 h-4 w-4 text-muted-foreground" /><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter tables" className="h-8 w-44 pl-8" /></div>
          <div className="flex rounded-md border p-0.5">
            {FILTERS.map(([f, l]) => <button key={f} onClick={() => setFilter(f)} className={cn("rounded px-2 py-1 text-xs", filter === f ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground")}>{l}</button>)}
          </div>
          <Button size="sm" variant="outline" onClick={() => tickWhere((r) => r.confidence >= auto && r.origin === "suggested", true)} title={`Tick every suggestion with confidence ≥ ${auto.toFixed(2)}`}><Wand2 />Tick ≥ {auto.toFixed(2)}</Button>
          <Button size="sm" variant="outline" onClick={() => tickWhere(() => true, false)}>Untick all</Button>
          <Button size="sm" variant="ghost" onClick={onReload} disabled={!unsaved} title="Discard unsaved changes"><RotateCcw />Undo changes</Button>
          <Button size="sm" onClick={() => addRow()}><Plus />Add table mapping</Button>
        </div>
      </div>
      {msg && <div className={cn("flex items-center justify-between gap-3 border-b px-4 py-2 text-sm", msg.ok ? "bg-emerald-50 text-emerald-900" : "bg-red-50 text-red-800")}>
        <span>{msg.text}</span><button onClick={() => setMsg(null)} aria-label="Dismiss"><X className="h-4 w-4" /></button></div>}
      {marked.length > 0 && (
        <div className="flex items-center gap-3 border-b bg-sky-50 px-4 py-3 text-sm text-sky-900">
          <Link2 className="h-4 w-4" />{marked.length} row(s) marked.
          <Button size="sm" disabled={marked.length < 2} onClick={merge}>Merge into one {cardinality(new Set(marked.flatMap((r) => r.sources)).size, new Set(marked.flatMap((r) => r.targets)).size)} table mapping</Button>
          <button className="text-xs hover:underline" onClick={() => setRows((rs) => rs.map((r) => ({ ...r, mark: false })))}>clear</button>
        </div>)}

      <div className="max-h-[60vh] overflow-auto">
        <table className="w-full text-sm">
          <thead className="sticky top-0 z-10 bg-muted/90 backdrop-blur"><tr className="text-left text-[11px] uppercase tracking-wide text-muted-foreground">
            <th className="w-9 px-4 py-2.5" /><th className="w-[26%] px-3 py-2.5">{pair.source} tables</th><th className="w-5" /><th className="w-[26%] px-3 py-2.5">{pair.target} tables</th>
            <th className="px-3 py-2.5">Type</th><th className="px-3 py-2.5">Note</th><th className="w-[1%] px-3 py-2.5">Method</th><th className="px-3 py-2.5">Why</th><th className="w-24 px-3 py-2.5" />
          </tr></thead>
          <tbody>
            {shown.map((r) => {
              const c = cardinality(r.sources.length, r.targets.length);
              const dup = r.selected && r.targets.some((t) => (targetUse.get(t) ?? 0) > 1);
              return (
                <tr key={r.key} className={cn("border-t align-top", changed(r) && "bg-amber-50/60", r.mark && "bg-sky-50")}>
                  <td className="px-4 py-2.5"><input type="checkbox" className="mt-1 h-4 w-4 accent-primary" checked={r.selected && complete(r)} disabled={!complete(r)}
                    onChange={(e) => update(r.key, { selected: e.target.checked })} aria-label="Include this table mapping" /></td>
                  <td className="px-3 py-2.5"><ColumnChips noun="tables" cols={doc.tables.sources} value={r.sources} color={colors.system(pair.source)} used={used}
                    placeholder="pick source table(s)" onChange={(v) => edit(r, { sources: v })} /></td>
                  <td className="pt-2.5 text-muted-foreground"><ArrowRight className="h-3.5 w-3.5" /></td>
                  <td className="px-3 py-2.5"><ColumnChips noun="tables" cols={doc.tables.targets} value={r.targets} color={colors.system(pair.target)} used={used}
                    placeholder="pick target table(s)" onChange={(v) => edit(r, { targets: v })} /></td>
                  <td className="px-3 py-2.5"><div className="flex items-center gap-1 pt-0.5">{complete(r) && <CardBadge c={c} noun="table" />}
                    {dup && <span title="A target table here is also fed by another ticked row"><AlertTriangle className="h-3.5 w-3.5 text-amber-600" /></span>}</div></td>
                  <td className="px-3 py-2.5"><input value={r.transform} onChange={(e) => update(r.key, { transform: e.target.value })}
                    placeholder={c === "1:1" ? "optional" : "e.g. union of regions"} className="h-7 w-full min-w-[120px] rounded border bg-background px-2 text-xs outline-none focus:ring-2 focus:ring-ring" /></td>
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
            {!shown.length && <tr><td colSpan={9} className="px-4 py-6 text-center text-xs text-muted-foreground">
              {suggesting ? <span className="inline-flex items-center gap-2"><Loader2 className="h-4 w-4 animate-spin" />{job?.step}…</span>
                : rows.length ? "No table mappings match the filter." : <>No table mappings yet. Click <b>Suggest mappings</b> or <b>Add table mapping</b>.</>}</td></tr>}
          </tbody>
        </table>
        {filter === "all" && !q && (freeSources.length > 0 || freeTargets.length > 0) && (
          <div className="space-y-1.5 border-t border-dashed px-4 py-3 text-xs text-muted-foreground">
            {freeSources.length > 0 && <div className="flex flex-wrap items-center gap-1.5"><span className="mr-1">{pair.source} tables not mapped:</span>
              {freeSources.slice(0, 40).map((t) => chip(t.id, t.name, colors.system(pair.source), () => addRow([t.id], []), `${t.full ?? t.name}: start a table mapping from this table`))}
              {freeSources.length > 40 && <span>+{freeSources.length - 40} more (use the picker)</span>}</div>}
            {freeTargets.length > 0 && <div className="flex flex-wrap items-center gap-1.5"><span className="mr-1">{pair.target} tables not mapped:</span>
              {freeTargets.slice(0, 40).map((t) => chip(t.id, t.name, colors.system(pair.target), () => addRow([], [t.id]), `${t.full ?? t.name}: start a table mapping to this table`))}
              {freeTargets.length > 40 && <span>+{freeTargets.length - 40} more (use the picker)</span>}</div>}
          </div>)}
      </div>

      <div className="sticky bottom-0 flex flex-wrap items-center gap-3 border-t bg-card/95 px-4 py-3 backdrop-blur">
        <span className="text-sm"><b>{ticked}</b> table mapping(s) ticked{unsaved > 0 && <> · <span className="text-amber-700">unsaved changes</span></>}</span>
        <div className="ml-auto flex gap-2">
          <Button variant="outline" disabled={!!busy} onClick={() => save(false)}>{busy === "draft" ? <Loader2 className="animate-spin" /> : <Save />}Save draft</Button>
          <Button disabled={!!busy || ticked === 0} onClick={() => save(true)}>{busy === "approve" ? <Loader2 className="animate-spin" /> : <CheckCircle2 />}Approve {ticked} table mapping(s) &amp; map columns</Button>
        </div>
      </div>
    </CardContent></Card>
  );
}
